"""Расширения: установка, включение, кнопка на панели и окно управления.

Расширение Chrome — это обычная папка с файлом manifest.json (имя, версия,
какие права нужны) и скриптами. Файл .crx из магазина — та же папка, сжатая в
zip, с цифровой подписью впереди. Запускает расширения сам Chromium, а этот
модуль готовит папку, спрашивает разрешение и помнит, что включено.

Движок понимает только современный формат Manifest V3.
"""

import base64
import ctypes
import hashlib
import io
import json
import re
import shutil
import struct
import sys
import tempfile
import zipfile
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QObject, QPoint, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import icons
from common import APP, HERE, JsonStore, elide

STORE_URL = "https://chromewebstore.google.com/category/extensions"
MAX_UNPACKED = 300 * 1024 * 1024        # защита от «zip-бомб»
SHIM = HERE / "assets" / "ext_shim.js"  # заглушки для API, которых нет в Qt
# Вызов этого API роняет Qt WebEngine 6.12 целиком, вместе с браузером
CRASHING = {"declarativeNetRequest", "declarativeNetRequestWithHostAccess", "declarativeNetRequestFeedback"}


class ExtensionError(Exception):
    """Понятная пользователю причина, почему расширение не поставилось."""


# ----------------------------------------------------------------------------
# Создание профиля
# ----------------------------------------------------------------------------

_native_buffers = []        # строки, на которые смотрит Qt: должны жить всё время работы


def create_profile(name, storage, cache, parent):
    """Создать профиль сразу с нужными папками. Возвращает (профиль, работают ли расширения).

    Обычный путь QWebEngineProfile(...) + setPersistentStoragePath(...) ломает
    расширения: при смене папки Qt пересоздаёт настройки профиля, а менеджер
    расширений продолжает смотреть на старые, и включение расширения роняет
    браузер. В Qt для этого есть QWebEngineProfileBuilder, но PyQt6 не даёт его
    создать. Поэтому вызываем его прямо из DLL через ctypes. Странные имена
    вида ??0...@@QEAA@XZ — так компилятор C++ записывает имена методов.
    """
    if sys.platform == "win32":
        try:
            return _build_native(name, storage, cache, parent), True
        except (OSError, AttributeError) as e:      # другая версия Qt: таких функций нет
            print("Расширения недоступны:", e, file=sys.stderr)
    profile = QWebEngineProfile(name, parent)
    profile.setPersistentStoragePath(storage)
    profile.setCachePath(cache)
    return profile, False


def _build_native(name, storage, cache, parent):
    import PyQt6
    dll = ctypes.WinDLL(str(Path(PyQt6.__file__).parent / "Qt6" / "bin" / "Qt6WebEngineCore.dll"))
    ptr = ctypes.c_void_p

    class QStr(ctypes.Structure):       # так QString устроена в памяти
        _fields_ = [("d", ptr), ("text", ptr), ("size", ctypes.c_ssize_t)]

    def qstring(s):
        buf = ctypes.create_unicode_buffer(s)
        q = QStr(None, ctypes.addressof(buf), len(s))
        _native_buffers.extend((buf, q))
        return ctypes.addressof(q)

    def func(symbol, result, *args):
        f = getattr(dll, symbol)
        f.restype, f.argtypes = result, list(args)
        return f

    cls = "QWebEngineProfileBuilder"
    # Сначала находим все функции, и только потом что-то вызываем
    create = func(f"??0{cls}@@QEAA@XZ", ptr, ptr)
    destroy = func(f"??1{cls}@@QEAA@XZ", None, ptr)
    set_storage = func(f"?setPersistentStoragePath@{cls}@@QEAAAEAV1@AEBVQString@@@Z", ptr, ptr, ptr)
    set_cache = func(f"?setCachePath@{cls}@@QEAAAEAV1@AEBVQString@@@Z", ptr, ptr, ptr)
    build = func(f"?createProfile@{cls}@@QEBAPEAVQWebEngineProfile@@AEBVQString@@PEAVQObject@@@Z",
                 ptr, ptr, ptr, ptr)

    memory = ctypes.create_string_buffer(64)        # место под сам объект builder
    builder = ctypes.addressof(memory)
    create(builder)
    try:
        set_storage(builder, qstring(storage))
        set_cache(builder, qstring(cache))
        result = build(builder, qstring(name), sip.unwrapinstance(parent))
    finally:
        destroy(builder)
    if not result:
        raise OSError("Qt не создал профиль")
    return sip.wrapinstance(result, QWebEngineProfile)


# ----------------------------------------------------------------------------
# Файлы расширений
# ----------------------------------------------------------------------------

def store_id(url):
    """ID расширения, если это его страница в магазине Chrome, иначе ""."""
    if url.scheme() != "https":
        return ""
    path = url.path()
    if url.host() == "chrome.google.com" and not path.startswith("/webstore/"):
        return ""
    if url.host() not in ("chromewebstore.google.com", "chrome.google.com"):
        return ""
    m = re.search(r"/detail/(?:[^/]+/)?([a-p]{32})(?:/|$)", path)
    return m.group(1) if m else ""


def id_from_key(key):
    """ID расширения = начало SHA-256 от открытого ключа, цифры 0-f записаны буквами a-p."""
    digest = hashlib.sha256(key).hexdigest()[:32]
    return "".join(chr(ord("a") + int(c, 16)) for c in digest)


def _fields(data):
    """Минимальный разбор protobuf: (номер поля, байты) для полей-строк."""
    pos = 0

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            b = data[pos]
            pos += 1
            value |= (b & 0x7F) << shift
            if not b & 0x80:
                return value
            shift += 7

    while pos < len(data):
        tag = varint()
        if tag & 7 == 2:
            size = varint()
            yield tag >> 3, data[pos:pos + size]
            pos += size
        elif tag & 7 == 0:
            varint()
        else:
            raise ValueError("неизвестное поле")


def split_crx(data):
    """.crx -> (zip-архив, открытый ключ автора)."""
    try:
        version, size = struct.unpack("<II", data[4:12])
        if version != 3:
            raise ExtensionError("Старый формат .crx не поддерживается.")
        header = list(_fields(data[12:12 + size]))
        signed = next(v for n, v in header if n == 10000)
        crx_id = next(v for n, v in _fields(signed) if n == 1)
        for n, proof in header:
            if n in (2, 3):
                key = next((v for k, v in _fields(proof) if k == 1), b"")
                if hashlib.sha256(key).digest()[:16] == crx_id:
                    return data[12 + size:], key
    except (struct.error, IndexError, StopIteration, ValueError):
        pass
    raise ExtensionError("Файл .crx повреждён.")


def read_manifest(folder):
    try:
        text = (Path(folder) / "manifest.json").read_text("utf-8-sig")
    except (OSError, ValueError):
        raise ExtensionError("Это не расширение: внутри нет файла manifest.json.")
    try:
        try:
            m = json.loads(text)
        except ValueError:              # Chrome разрешает строки-комментарии //
            m = json.loads(re.sub(r"(?m)^\s*//.*$", "", text))
    except ValueError:
        raise ExtensionError("Файл manifest.json повреждён.")
    if not isinstance(m, dict):
        raise ExtensionError("Файл manifest.json повреждён.")
    return m


def localized(folder, manifest, key):
    """Имя может быть ссылкой вида __MSG_appName__ на перевод из папки _locales."""
    text = str(manifest.get(key, ""))
    m = re.fullmatch(r"__MSG_(.+)__", text)
    if not m:
        return text
    for lang in ("ru", str(manifest.get("default_locale", "en")), "en"):
        try:
            msgs = json.loads((Path(folder) / "_locales" / lang / "messages.json").read_text("utf-8-sig"))
            for k, v in msgs.items():
                if k.lower() == m.group(1).lower():
                    return str(v["message"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return text


def unpack(source, dest, expected_id=""):
    """Подготовить расширение (папка, .zip, .crx или байты) в папке dest."""
    key = b""
    if isinstance(source, (str, Path)) and Path(source).is_dir():
        read_manifest(source)           # не копируем случайную папку без manifest.json
        shutil.copytree(source, dest)
    else:
        try:
            data = source if isinstance(source, bytes) else Path(source).read_bytes()
        except OSError as e:
            raise ExtensionError(f"Не удалось прочитать файл: {e.strerror}")
        if data[:4] == b"Cr24":
            data, key = split_crx(data)
        if expected_id and (not key or id_from_key(key) != expected_id):
            raise ExtensionError("Магазин прислал не то расширение.")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                    raise ExtensionError("Расширение слишком большое.")
                z.extractall(dest)      # пути вида ../../ zipfile обезвреживает сам
        except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
            raise ExtensionError("Архив повреждён или это не расширение.")
    folder = Path(dest)
    if not (folder / "manifest.json").exists():     # архив с одной папкой внутри
        inner = [p for p in folder.iterdir() if (p / "manifest.json").exists()]
        if len(inner) == 1:
            folder = inner[0]
    manifest = read_manifest(folder)
    if manifest.get("manifest_version") != 3:
        raise ExtensionError("Это расширение старого формата (Manifest V2). "
                             "Современный Chromium такие больше не запускает.")
    perms = manifest.get("permissions")
    if CRASHING & {x for x in perms or [] if isinstance(x, str)} or "declarative_net_request" in manifest:
        raise ExtensionError("Это расширение блокирует запросы через declarativeNetRequest, а движок Qt "
                             "от этого аварийно завершается. Поэтому блокировщики рекламы и похожие "
                             "расширения Nova не ставит. Встроенный блокировщик рекламы включается "
                             "в «Настройки → Реклама».")
    # Служебная папка магазина: распакованным расширениям Chromium её не разрешает
    shutil.rmtree(folder / "_metadata", ignore_errors=True)
    if key:
        # С ключом у расширения будет тот же ID, что и в магазине
        manifest["key"] = base64.b64encode(key).decode()
    add_shim(folder, manifest)
    (folder / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), "utf-8")
    return folder, manifest


def add_shim(folder, manifest):
    """Подключить заглушки (assets/ext_shim.js) к фоновому скрипту и страницам расширения."""
    optional = manifest.get("optional_permissions")
    if isinstance(optional, list):
        manifest["optional_permissions"] = [x for x in optional if x not in CRASHING]
    shutil.copyfile(SHIM, folder / "nova-shim.js")
    bg = manifest.get("background")
    worker = bg.get("service_worker") if isinstance(bg, dict) else None
    if isinstance(worker, str) and not worker.endswith("nova-worker.js"):
        path = (folder / worker.lstrip("/")).resolve()
        if path.is_file() and path.is_relative_to(folder.resolve()):
            name = json.dumps("./" + path.name)
            code = (f'import "/nova-shim.js";\nimport {name};\n' if bg.get("type") == "module"
                    else f'importScripts("/nova-shim.js", {name});\n')
            path.with_name("nova-worker.js").write_text(code, "utf-8")
            bg["service_worker"] = path.with_name("nova-worker.js").relative_to(folder.resolve()).as_posix()
    tag = b'<script src="/nova-shim.js"></script>'
    for page in list(folder.rglob("*.html")) + list(folder.rglob("*.htm")):
        data = page.read_bytes()
        if tag in data:
            continue
        m = re.search(rb"<head(\s[^>]*)?>", data, re.I) or re.search(rb"<!doctype[^>]*>", data, re.I)
        at = m.end() if m else 0
        page.write_bytes(data[:at] + tag + data[at:])


PERMISSIONS = {
    "tabs": "видеть открытые вкладки", "history": "читать историю", "bookmarks": "читать закладки",
    "cookies": "читать cookies", "downloads": "управлять загрузками",
    "clipboardRead": "читать буфер обмена", "webRequest": "видеть сетевые запросы",
    "geolocation": "знать местоположение", "nativeMessaging": "общаться с программами на компьютере",
    "proxy": "менять настройки прокси", "scripting": "запускать скрипты на страницах",
    "declarativeNetRequest": "блокировать запросы", "debugger": "управлять страницами как отладчик",
}


def describe_permissions(manifest):
    """Список прав человеческим языком."""
    def strings(key):
        v = manifest.get(key, [])
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []

    sites = strings("host_permissions")
    scripts = manifest.get("content_scripts", [])
    for script in scripts if isinstance(scripts, list) else []:
        if isinstance(script, dict) and isinstance(script.get("matches"), list):
            sites += [x for x in script["matches"] if isinstance(x, str)]
    result = []
    if any(s == "<all_urls>" or "://*/" in s for s in sites):
        result.append("читать и менять данные на ВСЕХ сайтах, включая то, что ты вводишь")
    elif sites:
        hosts = sorted({s.split("://")[-1].split("/")[0] for s in sites})
        more = f" и ещё {len(hosts) - 5}" if len(hosts) > 5 else ""
        result.append("читать и менять данные на сайтах: " + ", ".join(hosts[:5]) + more)
    result += [PERMISSIONS[p] for p in strings("permissions") if p in PERMISSIONS]
    return result


# ----------------------------------------------------------------------------
# Менеджер
# ----------------------------------------------------------------------------

class ExtensionStore(QObject):
    changed = pyqtSignal()
    message = pyqtSignal(str)           # короткое сообщение для пользователя

    def __init__(self, profile, parent):
        super().__init__(parent)
        self.manager = profile.extensionManager()
        store = self.store = JsonStore("extensions.json", {})
        store.data.setdefault("disabled", [])
        store.data.setdefault("pinned", [])
        # Предохранитель: сюда пишем расширения, которые только что включили. Если
        # браузер упал и список не успел очиститься, при запуске их не включаем.
        self.suspects = list(store.data.get("starting", []))
        for ext_id in self.suspects:
            self._set_flag("disabled", ext_id, True)
        store.data["starting"] = []
        store.save()
        self.calm = QTimer(self, singleShot=True, interval=15_000, timeout=self.all_is_well)
        parent.aboutToQuit.connect(self.all_is_well)
        self.queue = []                 # [(временная папка, папка расширения)]
        self.current = None
        self.removing = {}              # id -> установка, которая ждёт удаления старой версии
        self.net = QNetworkAccessManager(self)
        self._manifests = {}
        m = self.manager
        m.loadFinished.connect(self.on_loaded)
        m.installFinished.connect(self.on_installed)
        m.uninstallFinished.connect(self.on_uninstalled)
        QTimer.singleShot(0, self.sync)
        if self.suspects:
            QTimer.singleShot(3000, lambda: self.message.emit(
                "В прошлый раз браузер упал сразу после включения расширений, поэтому они выключены"))

    def all_is_well(self):
        if self.store.data["starting"]:
            self.store.data["starting"] = []
            self.store.save()

    # --- список --------------------------------------------------------------

    def items(self):
        """Только установленные пользователем (встроенные PDF и Hangouts не показываем)."""
        return sorted((e for e in self.manager.extensions() if e.isInstalled()),
                      key=lambda e: e.name().lower())

    def find(self, ext_id):
        return next((e for e in self.items() if e.id() == ext_id), None)

    def manifest(self, ext):
        if ext.path() not in self._manifests:
            try:
                self._manifests[ext.path()] = read_manifest(ext.path())
            except ExtensionError:
                self._manifests[ext.path()] = {}
        return self._manifests[ext.path()]

    def icon(self, ext):
        m = self.manifest(ext)
        found = m.get("icons")
        if isinstance(found, dict) and found:
            try:
                size = max(found, key=int)
                path = (Path(ext.path()) / str(found[size]).lstrip("/")).resolve()
                if path.is_relative_to(Path(ext.path()).resolve()):
                    ic = QIcon(str(path))
                    if not ic.pixmap(16, 16).isNull():
                        return ic
            except ValueError:
                pass
        return icons.icon("puzzle")

    def options_url(self, ext):
        m = self.manifest(ext)
        ui = m.get("options_ui")
        page = (ui.get("page") if isinstance(ui, dict) else None) or m.get("options_page")
        return QUrl(f"chrome-extension://{ext.id()}/{str(page).lstrip('/')}") if page else None

    # --- включение и закрепление ----------------------------------------------

    def sync(self):
        """Chromium загружает расширения выключенными: включаем те, что должны работать."""
        for e in self.items():
            want = e.id() not in self.store.data["disabled"]
            if e.isLoaded() and e.isEnabled() != want:
                if want:
                    self._set_flag("starting", e.id(), True)
                    self.calm.start()
                self.manager.setExtensionEnabled(e, want)
        self.changed.emit()

    def _set_flag(self, key, ext_id, on):
        ids = self.store.data[key]
        if on and ext_id not in ids:
            ids.append(ext_id)
        elif not on and ext_id in ids:
            ids.remove(ext_id)
        self.store.save()

    def set_enabled(self, ext_id, on):
        self._set_flag("disabled", ext_id, not on)
        QTimer.singleShot(0, self.sync)

    def is_pinned(self, ext_id):
        return ext_id in self.store.data["pinned"]

    def set_pinned(self, ext_id, on):
        self._set_flag("pinned", ext_id, on)
        self.changed.emit()

    # --- установка и удаление ---------------------------------------------------

    def install(self, source, parent=None, expected_id="", confirm=True):
        """source — папка, .zip, .crx или скачанные байты."""
        temp = Path(tempfile.mkdtemp(prefix="nova_ext_"))
        try:
            folder, manifest = unpack(source, temp / "extension", expected_id)
        except (ExtensionError, OSError, shutil.Error) as e:
            shutil.rmtree(temp, ignore_errors=True)
            QMessageBox.warning(parent, APP, str(e)) if confirm else self.message.emit(str(e))
            return False
        name = localized(folder, manifest, "name")
        if confirm and not self.ask(parent, name, manifest):
            shutil.rmtree(temp, ignore_errors=True)
            return False
        self.queue.append((temp, folder))
        self.next_install()
        return True

    def ask(self, parent, name, manifest):
        rights = describe_permissions(manifest)
        box = QMessageBox(parent)
        box.setWindowTitle(APP)
        box.setIcon(QMessageBox.Icon.Question)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(f"Установить расширение «{elide(name, 80)}»?")
        box.setInformativeText("Оно сможет:\n" + "\n".join(f"• {r}" for r in rights) if rights
                               else "Особых прав оно не просит.")
        yes = box.addButton("Установить", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() is yes

    def next_install(self):
        if self.current is not None or not self.queue:
            return
        self.current = self.queue.pop(0)
        folder = self.current[1]
        key = read_manifest(folder).get("key")
        old = None
        if isinstance(key, str):
            try:
                old = self.find(id_from_key(base64.b64decode(key)))
            except ValueError:
                pass
        if old is not None:                     # обновление: сначала убираем старую версию
            self.removing[old.id()] = folder
            self.manager.uninstallExtension(old)
        else:
            self.manager.installExtension(str(folder))

    def on_installed(self, ext):
        if self.current is not None:
            shutil.rmtree(self.current[0], ignore_errors=True)
            self.current = None
        if ext.error():
            self.message.emit(f"Расширение не установилось: {ext.error()}")
        else:
            self._set_flag("disabled", ext.id(), False)
            self.message.emit(f"Расширение «{elide(ext.name(), 50)}» установлено")
        QTimer.singleShot(0, self.sync)
        QTimer.singleShot(0, self.next_install)

    def on_loaded(self, ext):
        QTimer.singleShot(0, self.sync)

    def remove(self, ext_id):
        e = self.find(ext_id)
        if e is not None:
            self.manager.uninstallExtension(e)

    def on_uninstalled(self, ext):
        folder = self.removing.pop(ext.id(), None)
        if folder is not None:
            QTimer.singleShot(0, lambda: self.manager.installExtension(str(folder)))
            return
        if ext.error():
            self.message.emit(f"Не удалось удалить расширение: {ext.error()}")
        else:
            self._set_flag("pinned", ext.id(), False)
            self._set_flag("disabled", ext.id(), False)
        QTimer.singleShot(0, self.sync)

    def install_from_store(self, ext_id, parent, confirm=True):
        """Скачать .crx из магазина Chrome — тем же адресом, каким это делает Chrome."""
        from PyQt6.QtWebEngineCore import qWebEngineChromiumVersion
        url = QUrl("https://clients2.google.com/service/update2/crx?response=redirect"
                   f"&prodversion={qWebEngineChromiumVersion()}&acceptformat=crx3"
                   f"&x=id%3D{ext_id}%26installsource%3Dondemand%26uc")
        self.message.emit("Скачиваю расширение…")
        reply = self.net.get(QNetworkRequest(url))
        reply.finished.connect(lambda: self.on_store_reply(reply, ext_id, parent, confirm))

    def on_store_reply(self, reply, ext_id, parent, confirm):
        ok = reply.error() == QNetworkReply.NetworkError.NoError
        data = bytes(reply.readAll()) if ok else b""
        reply.deleteLater()
        if parent is not None and sip.isdeleted(parent):
            parent = None                       # окно успели закрыть
        if not data:
            self.message.emit("Магазин не отдал это расширение (возможно, оно старого формата)")
            return
        self.install(data, parent, expected_id=ext_id, confirm=confirm)


# ----------------------------------------------------------------------------
# Окошко расширения (открывается кнопкой на панели)
# ----------------------------------------------------------------------------

class PopupView(QWebEngineView):
    def __init__(self, win):
        super().__init__()
        self.win = win

    def createWindow(self, wtype):              # ссылки из окошка открываем вкладкой
        return self.win.add_tab(QUrl(), after=self.win.current())


class ExtensionPopup(QFrame):
    """Страница popup.html расширения. Размер подгоняем под содержимое, как Chrome."""

    def __init__(self, win, ext, anchor):
        super().__init__(win, Qt.WindowType.Popup)
        self.setObjectName("extpopup")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.anchor = anchor
        lay = QVBoxLayout(self)
        lay.setContentsMargins(1, 1, 1, 1)
        self.view = PopupView(win)
        self.view.setPage(QWebEnginePage(win.profile, self.view))
        lay.addWidget(self.view)
        self.resize(340, 200)
        self.view.page().windowCloseRequested.connect(self.close)
        self.view.loadFinished.connect(lambda _: self.measure())
        self.timer = QTimer(self, interval=300, timeout=self.measure)   # окошко может вырасти
        self.timer.start()
        self.view.setUrl(ext.actionPopupUrl())
        self.place()
        self.show()

    def place(self):
        pos = self.anchor.mapToGlobal(QPoint(self.anchor.width() - self.width(),
                                             self.anchor.height() + 6))
        self.move(pos)

    def measure(self):
        self.view.page().runJavaScript(
            "(() => { const b = document.body; if (!b) return null;"
            " const r = b.getBoundingClientRect(), s = getComputedStyle(b);"
            " return [Math.max(r.width + parseFloat(s.marginLeft) + parseFloat(s.marginRight), b.scrollWidth),"
            "         Math.max(r.height + parseFloat(s.marginTop) + parseFloat(s.marginBottom),"
            "                  b.scrollHeight === innerHeight ? 0 : b.scrollHeight)]; })()",
            self.fit)

    def fit(self, size):
        if sip.isdeleted(self) or not size or not all(isinstance(x, (int, float)) for x in size):
            return
        w = max(120, min(800, round(size[0]))) + 2      # такие же пределы, как в Chrome
        h = max(40, min(600, round(size[1]))) + 2
        if (w, h) != (self.width(), self.height()):
            self.resize(w, h)
            self.place()


# ----------------------------------------------------------------------------
# Окно «Расширения»
# ----------------------------------------------------------------------------

class ExtensionsDialog(QDialog):
    def __init__(self, store, win):
        super().__init__(win)
        self.store = store
        self.win = win
        self.setWindowTitle("Расширения — Nova")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(12)
        lay.addWidget(QLabel("Расширения", objectName="section"))
        hint = QLabel("Открой страницу расширения в магазине Chrome, и Nova предложит его установить. "
                      "Подходят расширения формата Manifest V3. Движок Qt умеет не всё, что Chrome: "
                      "расширения, которые меняют вид страниц, обычно работают, а те, что управляют "
                      "вкладками, частично. Блокировщики рекламы не поддерживаются. В приватных окнах "
                      "расширения выключены.",
                      objectName="hint")
        hint.setWordWrap(True)
        lay.addWidget(hint)
        row = QHBoxLayout()
        for text, slot, primary in (("Магазин Chrome", self.open_store, True),
                                    ("Из файла (.crx, .zip)…", self.from_file, False),
                                    ("Из папки…", self.from_folder, False)):
            b = QPushButton(text)
            b.setProperty("primary", primary)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, f=slot: f())
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        lay.addWidget(self.area, 1)
        self.status = QLabel("", objectName="hint")
        lay.addWidget(self.status)
        store.changed.connect(self.fill)
        store.message.connect(self.status.setText)
        self.fill()

    def fill(self):
        box = QWidget(objectName="extlist")
        col = QVBoxLayout(box)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        items = self.store.items()
        for e in items:
            col.addWidget(self.card(e))
        if not items:
            empty = QLabel("Пока ничего не установлено.", objectName="hint")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(empty)
        col.addStretch(1)
        self.area.setWidget(box)

    def card(self, e):
        ext_id = e.id()
        card = QFrame(objectName="extcard")
        lay = QHBoxLayout(card)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(12)
        pic = QLabel()
        pic.setPixmap(self.store.icon(e).pixmap(QSize(32, 32)))
        pic.setFixedWidth(34)
        lay.addWidget(pic)
        version = self.store.manifest(e).get("version", "")
        text = QVBoxLayout()
        for s, style in ((f"{e.name()}  {version}", ""), (elide(e.error() or e.description(), 130), "hint")):
            label = QLabel(s, objectName=style)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            text.addWidget(label)
        checks = QHBoxLayout()
        on = QCheckBox("Включено")
        on.setChecked(ext_id not in self.store.store.data["disabled"])
        on.toggled.connect(lambda v: self.store.set_enabled(ext_id, v))
        checks.addWidget(on)
        if not e.actionPopupUrl().isEmpty():
            pin = QCheckBox("Кнопка на панели")
            pin.setChecked(self.store.is_pinned(ext_id))
            # отложенно: список перестраивается, а мы ещё внутри сигнала этой галочки
            pin.toggled.connect(lambda v: QTimer.singleShot(0, lambda: self.store.set_pinned(ext_id, v)))
            checks.addWidget(pin)
        checks.addStretch(1)
        text.addLayout(checks)
        lay.addLayout(text, 1)
        options = self.store.options_url(e)
        if options is not None:
            b = QPushButton("Параметры")
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False: self.win.add_tab(options))
            lay.addWidget(b)
        b = QPushButton("Удалить")
        b.setAutoDefault(False)
        b.clicked.connect(lambda _=False, n=e.name(): self.remove(ext_id, n))
        lay.addWidget(b)
        return card

    def remove(self, ext_id, name):
        if QMessageBox.question(self, APP, f"Удалить расширение «{elide(name, 80)}»?") \
                == QMessageBox.StandardButton.Yes:
            self.store.remove(ext_id)

    def open_store(self):
        self.win.add_tab(QUrl(STORE_URL))
        self.close()

    def from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Установить расширение", "",
                                              "Расширения (*.crx *.zip)")
        if path:
            self.store.install(path, self)

    def from_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Папка с расширением (где лежит manifest.json)")
        if path:
            self.store.install(path, self)
