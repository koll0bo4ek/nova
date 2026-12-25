"""Менеджер паролей.

Как это работает:
  1. В каждую страницу внедряется наш JavaScript. Он выполняется в отдельном
     «мире» (ApplicationWorld): у него тот же DOM, но сайт не видит наших
     переменных и не может притвориться нами.
  2. Когда пользователь отправляет форму с паролем, скрипт передаёт логин и
     пароль в Python через QWebChannel (мост между JS и Python).
  3. Python спрашивает «Сохранить пароль?» и шифрует его через Windows DPAPI.
     Расшифровать его сможет только твоя учётная запись Windows. Так же
     хранит пароли Chrome на Windows.
  4. На странице входа появляется кнопка 🔑, по ней пароль подставляется в форму.
"""

import base64
import ctypes
import json
import sys
import time
from ctypes import wintypes

from PyQt6.QtCore import QFile, QIODevice, QObject, Qt, pyqtSlot
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from PyQt6.QtWebEngineCore import QWebEngineScript

from common import JsonStore

AVAILABLE = sys.platform == "win32"
WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value

# ----------------------------------------------------------------------------
# Шифрование: Windows DPAPI
# ----------------------------------------------------------------------------

if AVAILABLE:
    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    _k32 = ctypes.WinDLL("kernel32")
    _k32.LocalFree.argtypes = [ctypes.c_void_p]
    _ENTROPY = b"nova-browser-passwords"


def _dpapi(data, encrypt):
    buf = ctypes.create_string_buffer(data, len(data))
    src = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    ent_buf = ctypes.create_string_buffer(_ENTROPY, len(_ENTROPY))
    ent = _Blob(len(_ENTROPY), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out = _Blob()
    fn = _crypt32.CryptProtectData if encrypt else _crypt32.CryptUnprotectData
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN: никаких окон от Windows
    if not fn(ctypes.byref(src), None, ctypes.byref(ent), None, None, 0x1, ctypes.byref(out)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        _k32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def encrypt(text):
    return base64.b64encode(_dpapi(text.encode("utf-8"), True)).decode("ascii")


def decrypt(token):
    return _dpapi(base64.b64decode(token), False).decode("utf-8")


# ----------------------------------------------------------------------------
# Хранилище
# ----------------------------------------------------------------------------

class PasswordStore:
    def __init__(self):
        self.store = JsonStore("passwords.json", {"items": [], "never": []})
        self.store.data.setdefault("items", [])
        self.store.data.setdefault("never", [])

    @property
    def items(self):
        return self.store.data["items"]

    def find(self, origin):
        return [i for i in self.items if i["origin"] == origin]

    def get(self, origin, user):
        return next((i for i in self.items if i["origin"] == origin and i["user"] == user), None)

    def password(self, item):
        return decrypt(item["pw"])

    def save(self, origin, user, password):
        item = self.get(origin, user)
        if item is None:
            item = {"origin": origin, "user": user}
            self.items.append(item)
        item["pw"] = encrypt(password)
        item["time"] = time.time()
        self.store.save()

    def delete(self, item):
        self.items.remove(item)
        self.store.save()

    def is_never(self, origin):
        return origin in self.store.data["never"]

    def add_never(self, origin):
        self.store.data["never"].append(origin)
        self.store.save()


# ----------------------------------------------------------------------------
# JavaScript, который живёт в странице
# ----------------------------------------------------------------------------

BRIDGE_JS = r"""
(function () {
  if (!window.qt || !qt.webChannelTransport || window.__novaBridge) return;
  window.__novaBridge = true;
  new QWebChannel(qt.webChannelTransport, function (channel) {
    const nova = channel.objects.nova;
    self.__novaPicked = s => nova.elementPicked(s);     // см. PICKER_JS в privacy.py
    let reported = false;
    function scan() {
      if (!reported && document.querySelector('input[type=password]')) {
        reported = true;
        nova.passwordFormFound();
      }
    }
    scan();
    // Страницы меняются сотни раз в секунду: проверяем не чаще раза в полсекунды,
    // а когда поле нашлось, перестаём следить совсем.
    let timer = 0;
    const watch = new MutationObserver(() => {
      if (reported) { watch.disconnect(); return; }
      if (!timer) timer = setTimeout(() => { timer = 0; scan(); }, 500);
    });
    if (!reported) watch.observe(document.documentElement, {childList: true, subtree: true});

    function userFieldFor(pw) {
      const scope = pw.form || document;
      let user = null;
      for (const i of scope.querySelectorAll('input')) {
        const t = (i.type || 'text').toLowerCase();
        if (!['text', 'email', 'tel'].includes(t)) continue;
        if (i.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING) user = i;
      }
      return user;
    }
    function grab(scope) {
      const pw = (scope || document).querySelector('input[type=password]');
      if (!pw || !pw.value) return;
      const user = userFieldFor(pw);
      nova.credentialsSubmitted(location.origin, user ? user.value : '', pw.value);
    }
    document.addEventListener('submit', e => grab(e.target), true);
    document.addEventListener('click', e => {
      const b = e.target.closest && e.target.closest('button, input[type=submit]');
      if (b) grab(b.form || document);
    }, true);
    document.addEventListener('keydown', e => {
      if (e.key === 'Enter' && e.target.type === 'password') grab(e.target.form || document);
    }, true);
  });
})();
"""

FILL_JS = r"""
(function (user, pass) {
  const pw = document.querySelector('input[type=password]');
  if (!pw) return false;
  function set(el, v) {
    el.focus();
    el.value = v;
    el.dispatchEvent(new Event('input', {bubbles: true}));
    el.dispatchEvent(new Event('change', {bubbles: true}));
  }
  const scope = pw.form || document;
  let u = null;
  for (const i of scope.querySelectorAll('input')) {
    const t = (i.type || 'text').toLowerCase();
    if (['text', 'email', 'tel'].includes(t) &&
        (i.compareDocumentPosition(pw) & Node.DOCUMENT_POSITION_FOLLOWING)) u = i;
  }
  if (u && user) set(u, user);
  set(pw, pass);
  return true;
})(%s, %s);
"""


def bridge_script():
    """Скрипт, который Chromium будет вставлять в каждую страницу."""
    f = QFile(":/qtwebchannel/qwebchannel.js")
    f.open(QIODevice.OpenModeFlag.ReadOnly)
    source = bytes(f.readAll()).decode("utf-8") + "\n" + BRIDGE_JS
    f.close()
    s = QWebEngineScript()
    s.setName("nova-bridge")
    s.setSourceCode(source)
    s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    s.setWorldId(WORLD)
    s.setRunsOnSubFrames(False)
    return s


def fill(view, user, password):
    view.page().runJavaScript(FILL_JS % (json.dumps(user), json.dumps(password)), WORLD)


class PageBridge(QObject):
    """Объект, методы которого JavaScript может вызывать как nova.xxx()."""

    def __init__(self, view):
        super().__init__(view)
        self.view = view

    @pyqtSlot()
    def passwordFormFound(self):
        self.view.has_password_form = True
        self.view.win.update_key()

    @pyqtSlot(str)
    def elementPicked(self, selector):
        self.view.win.on_element_picked(self.view, selector)

    @pyqtSlot(str, str, str)
    def credentialsSubmitted(self, origin, user, password):
        self.view.win.on_credentials(self.view, origin, user, password)


# ----------------------------------------------------------------------------
# Окно «Пароли»
# ----------------------------------------------------------------------------

class PasswordsDialog(QDialog):
    def __init__(self, store, parent):
        super().__init__(parent)
        self.store = store
        self.revealed = set()
        self.setWindowTitle("Пароли — Nova")
        self.resize(760, 480)
        lay = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText="Поиск по сайтам и логинам…")
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Сайт", "Логин", "Пароль"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        hint = QLabel("Пароли зашифрованы через Windows DPAPI: открыть их можно только "
                      "под твоей учётной записью Windows.", objectName="hint")
        row = QHBoxLayout()
        for text, slot in (("Показать / скрыть", self.toggle), ("Копировать пароль", self.copy),
                           ("Удалить", self.delete)):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        row.addStretch(1)
        lay.addWidget(self.search)
        lay.addWidget(self.table, 1)
        lay.addWidget(hint)
        lay.addLayout(row)
        self.search.textChanged.connect(self.fill)
        self.fill()

    def fill(self):
        q = self.search.text().lower()
        self.shown = [i for i in self.store.items
                      if not q or q in i["origin"].lower() or q in i["user"].lower()]
        self.table.setRowCount(len(self.shown))
        for r, item in enumerate(self.shown):
            pw = self.store.password(item) if id(item) in self.revealed else "•" * 10
            for c, text in enumerate([item["origin"], item["user"] or "(без логина)", pw]):
                self.table.setItem(r, c, QTableWidgetItem(text))
        if not self.shown:
            self.table.setRowCount(1)
            self.table.setItem(0, 0, QTableWidgetItem("Сохранённых паролей пока нет"))

    def current(self):
        r = self.table.currentRow()
        return self.shown[r] if 0 <= r < len(self.shown) else None

    def toggle(self):
        item = self.current()
        if item:
            self.revealed ^= {id(item)}
            self.fill()

    def copy(self):
        item = self.current()
        if item:
            QGuiApplication.clipboard().setText(self.store.password(item))

    def delete(self):
        item = self.current()
        if item and QMessageBox.question(
                self, "Nova", f"Удалить пароль для {item['origin']}?") == QMessageBox.StandardButton.Yes:
            self.store.delete(item)
            self.fill()
