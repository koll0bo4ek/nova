"""Память: сколько ест каждый процесс, «спящие» вкладки и диспетчер задач.

Как экономят память настоящие браузеры:
  * Каждая вкладка рисуется в отдельном процессе Chromium (renderer).
  * Фоновую вкладку можно «заморозить» (Frozen): её JavaScript и таймеры
    останавливаются, процессор не тратится.
  * Ещё глубже — «выгрузить» (Discarded): страница удаляется из памяти целиком,
    остаётся только адрес. При переключении на вкладку она загрузится заново.
"""

import ctypes
import os
import sys
import time
from ctypes import wintypes

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from PyQt6.QtWebEngineCore import QWebEnginePage

LS = QWebEnginePage.LifecycleState
STATE_NAMES = {LS.Active: "активна", LS.Frozen: "заморожена", LS.Discarded: "спит (выгружена)"}

# ----------------------------------------------------------------------------
# Память процессов через Windows API (ctypes вызывает функции из DLL Windows)
# ----------------------------------------------------------------------------

if sys.platform == "win32":
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class _PMC(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (n, ctypes.c_size_t) for n in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage",
                "PagefileUsage", "PeakPagefileUsage", "PrivateUsage")]

    class _PE32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
        ]

    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    _k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32)]
    _k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32)]


def process_memory(pid):
    """Сколько памяти (байт) процесс занял только для себя, без общих с другими библиотек."""
    if sys.platform != "win32" or not pid:
        return 0
    h = _k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return 0
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(pmc)
        if _k32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return pmc.PrivateUsage
        return 0
    finally:
        _k32.CloseHandle(h)


def child_pids(parent):
    """PID всех процессов, запущенных нашим (процессы Chromium)."""
    if sys.platform != "win32":
        return []
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)       # TH32CS_SNAPPROCESS
    if snap in (None, wintypes.HANDLE(-1).value):
        return []
    result = []
    try:
        e = _PE32()
        e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.th32ParentProcessID == parent:
                result.append(e.th32ProcessID)
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return result


def mb(n):
    return f"{n / 1024 / 1024:,.0f} МБ".replace(",", " ")


def total_memory():
    me = os.getpid()
    return process_memory(me) + sum(process_memory(p) for p in child_pids(me))


# ----------------------------------------------------------------------------
# Спящие вкладки
# ----------------------------------------------------------------------------

def set_lifecycle(view, target):
    """Перевести вкладку в состояние target, но не глубже, чем разрешает Chromium.

    recommendedState() говорит, насколько глубоко можно усыпить страницу прямо
    сейчас: например, вкладку, где играет музыка, Chromium выгружать не советует.
    """
    page = view.page()
    # Chromium разрешает усыплять по шагам: Active -> Frozen -> Discarded
    for _ in range(2):
        rec = page.recommendedState()
        step = target if target.value <= rec.value else rec
        if step.value <= page.lifecycleState().value:
            break
        page.setLifecycleState(step)


# Режим: через сколько минут заморозить, выгрузить и сколько фоновых вкладок держать живыми
MODES = {
    "max": ("Максимальная экономия", 1, 5, 2),
    "balanced": ("Обычный", 5, 20, 6),
    "custom": ("Свои значения", None, None, 100),
    "off": ("Не усыплять вкладки", None, None, None),
}

# Есть ли на странице текст, который пользователь ввёл и ещё не отправил
EDITED_JS = """
[...document.querySelectorAll('textarea,input,[contenteditable=""],[contenteditable=true]')].some(e =>
  e.isContentEditable ? e.innerText.trim().length > 0 :
  e.tagName === 'TEXTAREA' || /^(text|email|tel|url|number|password|date)$/.test(e.type) ?
    e.value !== e.defaultValue && e.value.trim() !== '' : false)
"""


def ram_is_low():
    """Памяти в компьютере осталось меньше 12%: тогда усыпляем вкладки раньше."""
    if sys.platform != "win32":
        return False

    class Status(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("load", wintypes.DWORD)] + [
            (n, ctypes.c_uint64) for n in ("total", "free", "p1", "p2", "p3", "p4", "p5")]
    s = Status()
    s.size = ctypes.sizeof(s)
    return bool(_k32.GlobalMemoryStatusEx(ctypes.byref(s))) and s.load >= 88


def limits(settings):
    """(минут до заморозки, минут до выгрузки, сколько вкладок держать) или None."""
    _, freeze, discard, live = MODES.get(settings["memory_mode"], MODES["max"])
    if live is None:
        return None
    return freeze or settings["freeze_min"], discard or settings["discard_min"], live


def sleep_check(win, settings):
    rules = limits(settings)
    if rules is None:
        return
    freeze, discard, live = rules
    if ram_is_low():
        freeze, discard, live = min(freeze, 1), min(discard, 2), min(live, 1)
    now = time.monotonic()
    current = win.tab_view()
    # Закреплённые вкладки не трогаем: обычно это почта и мессенджеры
    views = [v for v in win.views() if v is not current and v.pending_url is None and not v.pinned
             and v.page().lifecycleState() != LS.Discarded]
    views.sort(key=lambda v: -v.last_active)            # недавние первыми
    for n, v in enumerate(views):
        idle = (now - v.last_active) / 60
        if idle < freeze:
            continue
        if v.page().lifecycleState() == LS.Active:
            freeze_view(v)                              # выгрузим в следующую проверку
        elif (idle >= discard or n >= live) and not v.edited:
            set_lifecycle(v, LS.Discarded)


def freeze_view(view):
    """Заморозить, но сперва узнать, нет ли недописанного текста: такую вкладку
    выгружать нельзя, иначе он пропадёт."""
    def done(edited):
        view.edited = bool(edited)
        if view not in view.win.visible_views():
            set_lifecycle(view, LS.Frozen)
    view.page().runJavaScript(EDITED_JS, 1, done)


# ----------------------------------------------------------------------------
# Диспетчер задач (Shift+Esc)
# ----------------------------------------------------------------------------

class TaskManager(QDialog):
    def __init__(self, nova, parent):
        super().__init__(parent)
        self.nova = nova
        self.setWindowTitle("Диспетчер задач — Nova")
        self.resize(820, 480)
        lay = QVBoxLayout(self)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Вкладка", "Состояние", "Процесс", "Память"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        self.total = QLabel()
        hint = QLabel("Вкладки одного сайта могут делить один процесс, тогда его память "
                      "показана у каждой из них. «Усыпить» выгружает вкладку из памяти, "
                      "при переключении на неё она загрузится заново.", objectName="hint")
        hint.setWordWrap(True)
        row = QHBoxLayout()
        sleep_btn = QPushButton("Усыпить вкладку")
        close_btn = QPushButton("Закрыть вкладку")
        row.addWidget(self.total, 1)
        row.addWidget(sleep_btn)
        row.addWidget(close_btn)
        lay.addWidget(self.table, 1)
        lay.addWidget(hint)
        lay.addLayout(row)
        sleep_btn.clicked.connect(self.sleep_selected)
        close_btn.clicked.connect(self.close_selected)
        self.rows = []
        self.timer = QTimer(self, interval=2000, timeout=self.refresh)
        self.refresh()

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):             # закрытое окно ничего не считает
        self.timer.stop()
        super().hideEvent(e)

    def refresh(self):
        selected = self.table.currentRow()
        self.rows = []
        renderer_pids = set()
        for win in self.nova.windows:
            for v in win.all_views():
                pid = v.page().renderProcessPid() if v.pending_url is None else 0
                state = "не загружена" if v.pending_url is not None else \
                    STATE_NAMES[v.page().lifecycleState()]
                if v in win.visible_views():
                    state = "открыта сейчас"
                renderer_pids.add(pid)
                self.rows.append((win, v, win.tab_title(v), state, pid, process_memory(pid)))
        me = os.getpid()
        others = [p for p in child_pids(me) if p not in renderer_pids]
        self.rows.append((None, None, "Браузер: интерфейс + ядро Chromium", "", me, process_memory(me)))
        self.rows.append((None, None, "Служебные процессы Chromium (GPU, сеть)", "",
                          len(others), sum(process_memory(p) for p in others)))

        self.table.setRowCount(len(self.rows))
        for r, (_, _, title, state, pid, mem) in enumerate(self.rows):
            pid_text = f"{pid} шт." if title.startswith("Служебные") else (str(pid) if pid else "—")
            for c, text in enumerate([title, state, pid_text, mb(mem) if mem else "—"]):
                item = QTableWidgetItem(text)
                if c == 3:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(r, c, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        if 0 <= selected < len(self.rows):
            self.table.selectRow(selected)
        self.total.setText(f"Всего: <b>{mb(total_memory())}</b>")

    def selected(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.rows) and self.rows[r][1] is not None:
            return self.rows[r][0], self.rows[r][1]
        return None, None

    def sleep_selected(self):
        win, v = self.selected()
        if v is not None and v not in win.visible_views():
            set_lifecycle(v, LS.Discarded)
            self.refresh()

    def close_selected(self):
        win, v = self.selected()
        if v is not None:
            win.close_view(v)
            self.refresh()
