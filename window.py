"""Окно браузера: вкладки, адресная строка, панели, меню и реакция на события страниц."""

import json
import re
import time
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QPoint, QSize, QStringListModel, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QCursor, QIcon, QKeySequence, QShortcut
from PyQt6.QtWebChannel import QWebChannel
from PyQt6.QtWebEngineCore import QWebEngineLoadingInfo, QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication, QCompleter, QDialog, QFileDialog, QFrame, QGraphicsDropShadowEffect,
    QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
    QMessageBox, QProgressBar, QPushButton, QSplitter, QStackedWidget, QToolButton,
    QVBoxLayout, QWidget,
)

import extensions
import icons
import memory
import passwords
import privacy
import reader
import themes
from common import (
    APP, DATA, SEARCH_ENGINES, app_icon, elide, engine,
    open_file, origin_of, pretty_url, round_menu, search_url, show_in_folder, stylesheet, to_url,
)
from downloads import DownloadsDialog, default_dir
from favicons import host_key
from panels import SidePane, TabSearch, VerticalTabs
from settings_dialog import PERMISSION_NAMES, SettingsDialog
from tabs import GROUP_COLORS, RIGHT, TabActions, TabBar, color_icon

LS = QWebEnginePage.LifecycleState
EDGE = 6        # ширина невидимой рамки, за которую можно тянуть окно


# ----------------------------------------------------------------------------
# Маленькие виджеты
# ----------------------------------------------------------------------------

class AddressBar(QLineEdit):
    """Адресная строка. Без фокуса показывает короткий адрес (github.com/...),
    а при клике — полный (https://github.com/...) и выделяет его."""
    focused = pyqtSignal()
    focusChanged = pyqtSignal(bool)

    def contextMenuEvent(self, e):
        menu = round_menu(QMenu(self))
        chosen = self.hasSelectedText()

        def add(text, slot, on=True):
            a = menu.addAction(text)
            a.setEnabled(on)
            a.triggered.connect(lambda _=False: slot())

        clip = QApplication.clipboard().text().strip()
        add("Вырезать", self.cut, chosen)
        add("Копировать", self.copy, chosen)
        add("Вставить", self.paste, bool(clip))
        add("Вставить и перейти", lambda: self.window().navigate(clip), bool(clip))
        add("Выделить всё", self.selectAll)
        menu.addSeparator()
        add("Копировать чистую ссылку", lambda: self.window().copy_link(QUrl(self.full)), bool(self.full))
        menu.exec(e.globalPos())

    def __init__(self):
        super().__init__(objectName="address")
        self.full = ""
        self.short = ""

    def set_url(self, full, short):
        self.full, self.short = full, short
        self.setText(full if self.hasFocus() else short)
        self.setCursorPosition(0)

    def focusInEvent(self, e):
        if self.text() == self.short:
            self.setText(self.full)
        super().focusInEvent(e)
        self.focused.emit()
        self.focusChanged.emit(True)
        QTimer.singleShot(0, self.selectAll)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.focusChanged.emit(False)
        if self.text() == self.full:
            self.setText(self.short)
            self.setCursorPosition(0)


class Prompt:
    """Вопрос в полоске под адресной строкой: «Сохранить пароль?», «Разрешить камеру?»."""

    def __init__(self, text, buttons, on_dismiss=None, key=None, transient=True):
        self.text = text
        self.buttons = buttons          # [(надпись, функция, главная_кнопка?)]
        self.on_dismiss = on_dismiss
        self.key = key
        self.transient = transient      # исчезает, когда вкладка переходит на другую страницу


class InfoBar(QWidget):
    def __init__(self, win):
        super().__init__(objectName="infobar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.win = win
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 6, 8, 6)
        self.label = QLabel()
        self.label.setTextFormat(Qt.TextFormat.PlainText)
        self.label.setWordWrap(True)
        lay.addWidget(self.label, 1)
        self.buttons = QHBoxLayout()
        lay.addLayout(self.buttons)
        close = win.tool("close", "Закрыть", lambda: win.resolve_prompt(None), size=12)
        lay.addWidget(close)
        self.hide()

    def show_prompt(self, prompt):
        self.label.setText(prompt.text)
        while self.buttons.count():
            self.buttons.takeAt(0).widget().deleteLater()
        for text, callback, primary in prompt.buttons:
            b = QPushButton(text)
            b.setProperty("primary", primary)
            b.clicked.connect(lambda _=False, cb=callback: self.win.resolve_prompt(cb))
            self.buttons.addWidget(b)
        self.show()


class WebView(QWebEngineView):
    """Одна вкладка."""

    def __init__(self, win, container=""):
        super().__init__()
        self.win = win
        self.container = "" if win.private else container      # id контейнера, см. privacy.py
        self.hosts = set()              # какие сайты здесь открывали (для «забывания»)
        self.reader_seen = set()        # статьи, которые уже открывались для чтения сами
        self.loading = False
        self.nav_url = QUrl()           # последний адрес, куда пошла страница
        self.opener = None              # адрес сайта, который открыл эту вкладку
        self.waiting_reveal = True
        self.progress = 0
        self.last_active = time.monotonic()
        self.pending_url = None         # ленивая вкладка: адрес есть, но ещё не загружали
        self.pending_title = ""
        self.pinned = False             # закреплённая вкладка
        self.group = None               # id группы вкладок
        self.edited = False             # введён текст, который нельзя потерять
        self.ad_exceptions = None
        self.has_password_form = False
        self.site_icon = ("", QIcon())  # сайт и его иконка, см. current_icon()
        self.prompts = []
        self.reader_source = None       # если вкладка в режиме чтения — исходный адрес
        self.reader_pending = None
        profile = win.nova.container_profile(self.container) if self.container else win.profile
        page = QWebEnginePage(profile, self)
        self.setPage(page)
        if passwords.AVAILABLE:
            # Мост JS <-> Python только для нашего изолированного «мира»
            self.bridge = passwords.PageBridge(self)
            self.channel = QWebChannel(page)
            self.channel.registerObject("nova", self.bridge)
            page.setWebChannel(self.channel, passwords.WORLD)

    def createWindow(self, wtype):
        # Сайт хочет открыть новое окно (target=_blank, Ctrl+клик, window.open).
        # Отдаём ему новую вкладку, Chromium сам загрузит в неё адрес.
        bg = wtype == QWebEnginePage.WebWindowType.WebBrowserBackgroundTab
        view = self.win.add_tab(QUrl(), background=True, after=self, container=self.container)
        if not bg:
            # Переходим на новую вкладку, только когда ясно, что это не реклама (on_navigation)
            view.opener = self.url()
            QTimer.singleShot(1500, view.reveal)
        return view

    def reveal(self):
        """Показать вкладку, которую открыл сайт."""
        if not sip.isdeleted(self) and self.waiting_reveal:
            self.waiting_reveal = False
            i = self.win.stack.indexOf(self)
            if i >= 0:
                self.win.tabbar.setCurrentIndex(i)

    def contextMenuEvent(self, e):
        request = self.lastContextMenuRequest()
        if request is not None:
            self.win.page_menu(self, request).exec(e.globalPos())

    def current_icon(self):
        """Иконка открытого сайта, которую мы запомнили по сигналу iconChanged.

        Метод Qt view.icon() вызывать нельзя: у вкладки, выгруженной из памяти,
        он аварийно завершает весь браузер."""
        site, icon = self.site_icon
        return icon if site and site == host_key(self.url()) else QIcon()

    def effective_url(self):
        return self.pending_url if self.pending_url is not None else self.url()


class HistoryDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("История — Nova")
        self.resize(760, 560)
        lay = QVBoxLayout(self)
        self.search = QLineEdit(placeholderText="Поиск по истории…")
        self.list = QListWidget()
        row = QHBoxLayout()
        clear = QPushButton("Очистить историю")
        close = QPushButton("Закрыть")
        row.addWidget(clear)
        row.addStretch(1)
        row.addWidget(close)
        lay.addWidget(self.search)
        lay.addWidget(self.list, 1)
        lay.addLayout(row)
        self.search.textChanged.connect(self.fill)
        self.list.itemActivated.connect(self.open)
        clear.clicked.connect(self.clear)
        close.clicked.connect(self.close)
        self.fill()

    def fill(self):
        q = self.search.text().lower()
        self.list.clear()
        for e in reversed(self.win.nova.history.data):
            if q and q not in e["title"].lower() and q not in e["url"].lower():
                continue
            when = time.strftime("%d.%m %H:%M", time.localtime(e["time"]))
            item = QListWidgetItem(f"{when}    {e['title']}\n                 {e['url']}")
            item.setData(Qt.ItemDataRole.UserRole, e["url"])
            self.list.addItem(item)
            if self.list.count() >= 500:
                break

    def open(self, item):
        self.win.add_tab(QUrl(item.data(Qt.ItemDataRole.UserRole)))

    def clear(self):
        if QMessageBox.question(self, APP, "Удалить всю историю?") == QMessageBox.StandardButton.Yes:
            self.win.nova.history.data.clear()
            self.win.nova.history.save()
            self.fill()


# ----------------------------------------------------------------------------
# Окно браузера
# ----------------------------------------------------------------------------

class MainWindow(TabActions, QMainWindow):
    def __init__(self, nova, private=False, tabs=None):
        super().__init__()
        self.nova = nova
        self.private = private
        self.profile = nova.private_profile if private else nova.profile
        self.look = themes.look(private)
        self.accent = self.look["accent"]
        self.devtools = None
        self.dialogs = {}
        self.closed_tabs = []          # для Ctrl+Shift+T
        self.groups = {}               # id -> {"name", "color", "collapsed"}
        self.ext_popup = None
        self.page_fullscreen = False
        self.was_maximized = False
        self.printer = None
        self._last_nav = (None, 0.0)
        self._shown_view = None
        self._edge_cursor = False

        # Без системной рамки: вкладки живут прямо в заголовке окна, как в Chrome
        self.frameless = not nova.settings.data["system_frame"]
        if self.frameless:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
                                | Qt.WindowType.WindowMinMaxButtonsHint)

        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.app_icon = app_icon(self.accent)
        self.setWindowIcon(self.app_icon)
        self.resize(1280, 840)

        self.build_ui()
        self.build_actions()
        self.rebuild_bookmarks()
        self.update_engine()
        self.retheme()
        if nova.extensions is not None:
            nova.extensions.changed.connect(self.rebuild_extensions)
            nova.extensions.message.connect(self.on_extension_message)
        nova.downloads.started.connect(self.on_download_started)
        nova.downloads.finished.connect(self.on_download_finished)
        self.dl_btn.setVisible(bool(nova.downloads.items))
        QApplication.instance().installEventFilter(self)

        # tabs: список (url или None, заголовок[, закрепление и группа]).
        # Открытая вкладка грузится сразу, остальные — лениво.
        # Пустой список — окно без вкладок: их сейчас перенесут из другого окна.
        if tabs is None:
            tabs = [(None, "")]
        extras = [t[2] if len(t) > 2 else {} for t in tabs]
        first = next((n for n, x in enumerate(extras)
                      if not (x.get("group") or {}).get("collapsed")), 0)
        for n, t in enumerate(tabs):
            view = self.add_tab(t[0], background=True, lazy=n != first and t[0] is not None, title=t[1],
                                container=str(extras[n].get("container", "")))
            view.pinned = bool(extras[n].get("pinned"))
            g = extras[n].get("group")
            if g:
                view.group = str(g["id"])
                self.groups.setdefault(view.group, {
                    "name": str(g.get("name", "")), "collapsed": bool(g.get("collapsed")),
                    "color": g["color"] if g.get("color") in GROUP_COLORS else next(iter(GROUP_COLORS))})
        if tabs:
            view = self.stack.widget(first)
            self.apply_order()
            i = self.stack.indexOf(view)
            self.tabbar.setCurrentIndex(i)
            self.on_tab_changed(i)

    # --- оформление ----------------------------------------------------------

    def glyph(self, name, size=16, glyph_px=None, color=None, hover=None):
        """Иконка кнопки в цветах текущей темы."""
        c = self.look
        return icons.icon(name, color or c["icon"], hover or c["icon_hover"], c["icon_off"], size, glyph_px)

    def retheme(self):
        """Применить тему. Вызывается при создании окна и при каждой смене оформления."""
        c = self.look = themes.look(self.private)
        self.accent = c["accent"]
        css = stylesheet(c)
        self.setStyleSheet(css)
        self.address.completer().popup().setStyleSheet(css)
        for dlg in self.dialogs.values():
            dlg.setStyleSheet(css)
        for b in self.findChildren(QToolButton):
            if b.property("glyph"):
                b.setIcon(self.glyph(b.property("glyph"), b.property("glyph_size")))
        self.reload_icon, self.stop_icon = self.glyph("reload"), self.glyph("stop")
        self.pin_icon, self.star_icon = self.glyph("pin"), self.glyph("star")
        self.pin_on_icon = self.glyph("pin_on", color=self.accent, hover=self.accent)
        self.star_on_icon = self.glyph("star_on", color=self.accent, hover=self.accent)
        self.shield_on_icon = self.glyph("shield", color=self.accent, hover=self.accent)
        self.shield_icon = self.glyph("shield")
        if self.caption:
            self.caption[-1].setIcon(self.glyph("win_close", 10, hover="#ffffff"))
        self.tabbar.close_icon = self.glyph("close", glyph_px=10)
        self.tabbar.animate = self.nova.settings.data["animations"]
        self.tabbar.colors = QColor(self.look["bg"]), QColor(self.look["panel"])
        self.apply_tab_layout()
        self.update_frame()
        self.rebuild_extensions()
        if self.stack.count():
            self.refresh_tabs()
            self.sync_ui()

    def apply_tab_layout(self):
        """Вкладки сверху или сбоку. Сбоку — ряд вкладок прячем, а кнопки окна
        переезжают в панель с адресом."""
        s, compact = self.nova.settings.data, self.look["compact"]
        vertical = s["vertical_tabs"]
        place = self.nav.layout() if vertical else self.tabrow.layout()
        if self.caption and place.indexOf(self.caption[0]) < 0:
            for b in self.caption:
                place.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        self.tabrow.setVisible(not vertical)
        self.nav_drag.setVisible(vertical and self.frameless)
        self.vtabs.setVisible(vertical and not self.page_fullscreen)
        self.vtabs.set_narrow(s["vertical_narrow"])
        if vertical and self.caption:
            self.nav.layout().setContentsMargins(8, 0, 0, 0)
        else:
            self.nav.layout().setContentsMargins(8, *((2, 8, 3) if compact else (4, 8, 6)))

    def shows(self, button):
        return button not in self.nova.settings.data["hidden_buttons"]

    # --- построение интерфейса -------------------------------------------

    def tool(self, icon_name, tip, slot, size=16, object_name=None):
        b = QToolButton()
        if object_name:
            b.setObjectName(object_name)
        b.setIcon(self.glyph(icon_name, size))
        b.setProperty("glyph", icon_name)       # чтобы перекрасить при смене темы
        b.setProperty("glyph_size", size)
        b.setIconSize(QSize(size, size))
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.clicked.connect(lambda _=False: slot())
        return b

    def build_ui(self):
        self.root = QWidget(objectName="root")
        self.setCentralWidget(self.root)
        self.root_layout = col = QVBoxLayout(self.root)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)

        self.top = QWidget(objectName="top")
        top = QVBoxLayout(self.top)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(0)

        # Ряд вкладок (он же заголовок окна)
        self.tabrow = QWidget(objectName="tabrow")
        row = QHBoxLayout(self.tabrow)
        row.setContentsMargins(8, 0 if self.frameless else 6, 0, 0)
        row.setSpacing(2)
        self.tabbar = TabBar()
        self.tabbar.setExpanding(False)
        self.tabbar.setMovable(True)
        self.tabbar.setDocumentMode(True)
        self.tabbar.setDrawBase(False)
        self.tabbar.setUsesScrollButtons(True)
        self.tabbar.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabbar.setIconSize(QSize(16, 16))
        self.tabbar.currentChanged.connect(self.on_tab_changed)
        self.tabbar.tabMoved.connect(self.on_tab_moved)
        self.tabbar.middleClicked.connect(self.close_tab)
        self.tabbar.dropped.connect(self.on_tab_dropped)
        self.tabbar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabbar.customContextMenuRequested.connect(self.tab_menu_at)
        row.addWidget(self.tabbar, 0, Qt.AlignmentFlag.AlignBottom)
        newtab = self.tool("plus", "Новая вкладка (Ctrl+T)", self.new_tab, size=14, object_name="newtab")
        newtab_box = QVBoxLayout()                 # «+» по центру высоты вкладок
        newtab_box.setContentsMargins(0, 0, 0, 2)
        newtab_box.addStretch(1)
        newtab_box.addWidget(newtab)
        row.addLayout(newtab_box)
        self.drag_area = QWidget()             # пустое место: за него таскают окно
        row.addWidget(self.drag_area, 1)
        self.caption = []
        if self.frameless:
            self.min_btn = self.tool("min", "Свернуть", self.showMinimized, size=10, object_name="caption")
            self.max_btn = self.tool("max", "Развернуть", self.toggle_maximize, size=10, object_name="caption")
            close = self.tool("win_close", "Закрыть", self.close, size=10, object_name="caption_close")
            self.caption = [self.min_btn, self.max_btn, close]
            for b in self.caption:
                row.addWidget(b, 0, Qt.AlignmentFlag.AlignTop)
        top.addWidget(self.tabrow)

        # Панель навигации
        self.nav = QWidget(objectName="nav")
        nav = QHBoxLayout(self.nav)
        nav.setContentsMargins(8, 4, 8, 6)
        nav.setSpacing(2)
        self.back_btn = self.tool("back", "Назад (Alt+←)", lambda: self.current().back())
        self.fwd_btn = self.tool("forward", "Вперёд (Alt+→)", lambda: self.current().forward())
        self.reload_btn = self.tool("reload", "Обновить (F5)", self.reload_or_stop)
        # «Капсула» адресной строки: кнопка поисковика + само поле ввода.
        # Кнопка — отдельный виджет в общей рамке, поэтому стоит ровно по центру.
        self.address_box = QFrame(objectName="addressbox")
        box = QHBoxLayout(self.address_box)
        box.setContentsMargins(5, 0, 10, 0)
        box.setSpacing(4)
        self.engine_btn = QToolButton(objectName="engine")
        self.engine_btn.setIconSize(QSize(16, 16))
        self.engine_btn.setAutoRaise(True)
        self.engine_btn.clicked.connect(self.show_engine_menu)
        self.chip = QLabel(objectName="chip")     # имя контейнера
        self.chip.hide()
        self.address = AddressBar()
        self.address.returnPressed.connect(lambda: self.navigate(self.address.text()))
        self.address.focused.connect(self.refresh_completions)
        self.address.focusChanged.connect(self.on_address_focus)
        box.addWidget(self.engine_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addWidget(self.chip, 0, Qt.AlignmentFlag.AlignVCenter)
        box.addWidget(self.address, 1)
        esc = QShortcut(QKeySequence("Escape"), self.address)
        esc.setContext(Qt.ShortcutContext.WidgetShortcut)
        esc.activated.connect(self.cancel_address)
        self.completions = QStringListModel(self)
        comp = QCompleter(self.completions, self)
        comp.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        comp.setFilterMode(Qt.MatchFlag.MatchContains)
        comp.setMaxVisibleItems(8)
        comp.activated.connect(self.navigate)
        self.address.setCompleter(comp)
        self.reader_btn = self.tool("reader", "Режим чтения (F9), правая кнопка: открывать статьи так всегда",
                                    self.toggle_reader)
        self.reader_btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.reader_btn.customContextMenuRequested.connect(lambda _: self.reader_menu())
        self.key_btn = self.tool("key", "Подставить сохранённый пароль", self.show_key_menu)
        self.key_btn.hide()
        self.pin_btn = self.tool("pin", "", self.toggle_site_pin)
        self.shield_btn = self.tool("shield", "Блокировщик рекламы", self.show_shield_menu, object_name="shield")
        self.shield_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        # Кнопки расширений: закреплённые и общая «пазл» со списком
        self.ext_box = QWidget()
        self.ext_layout = QHBoxLayout(self.ext_box)
        self.ext_layout.setContentsMargins(0, 0, 0, 0)
        self.ext_layout.setSpacing(2)
        self.ext_btn = self.tool("puzzle", "Расширения", self.show_ext_menu)
        self.star_btn = self.tool("star", "Добавить в закладки (Ctrl+D)", self.toggle_bookmark)
        self.dl_btn = self.tool("download", "Загрузки (Ctrl+J)", self.show_downloads)
        self.menu_btn = self.tool("more", "Меню", self.show_menu)
        for w in (self.back_btn, self.fwd_btn, self.reload_btn):
            nav.addWidget(w)
        nav.addSpacing(6)
        nav.addWidget(self.address_box, 1)
        nav.addSpacing(6)
        for w in (self.shield_btn, self.reader_btn, self.key_btn, self.pin_btn, self.star_btn, self.ext_box,
                  self.ext_btn, self.dl_btn, self.menu_btn):
            nav.addWidget(w)
        self.nav_drag = QWidget()              # за что таскать окно, когда вкладки сбоку
        self.nav_drag.setFixedWidth(30)
        nav.addWidget(self.nav_drag)
        top.addWidget(self.nav)

        # Панель закладок
        self.bm_bar = QWidget(objectName="bookmarks")
        self.bm_layout = QHBoxLayout(self.bm_bar)
        self.bm_layout.setContentsMargins(8, 0, 8, 4)
        self.bm_layout.setSpacing(2)
        top.addWidget(self.bm_bar)

        # Полоска с вопросами (пароли, разрешения)
        self.infobar = InfoBar(self)
        top.addWidget(self.infobar)
        col.addWidget(self.top)

        # Тонкая полоска загрузки страницы
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(2)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        col.addWidget(self.progress)

        # Сами страницы: по одной WebView на вкладку
        self.stack = QStackedWidget()
        # Справа от страницы может быть вторая: два сайта рядом (см. panels.py)
        self.side = SidePane(self)
        self.side_active = False        # с какой из двух страниц сейчас работают
        self.area = QSplitter(Qt.Orientation.Horizontal)
        self.area.setHandleWidth(5)
        self.area.setChildrenCollapsible(False)
        self.area.addWidget(self.stack)
        self.area.addWidget(self.side)
        self.stack.setMinimumWidth(240)
        self.side.setMinimumWidth(240)
        self.vtabs = VerticalTabs(self)
        body = QHBoxLayout()
        body.setSpacing(0)
        body.addWidget(self.vtabs)
        body.addWidget(self.area, 1)
        col.addLayout(body, 1)
        QApplication.instance().focusChanged.connect(self.on_focus_changed)

        # Поиск по странице — плавающая панель в правом верхнем углу страницы
        self.find_bar = QFrame(self.stack, objectName="findbar")
        fl = QHBoxLayout(self.find_bar)
        fl.setContentsMargins(10, 4, 4, 4)
        fl.setSpacing(2)
        self.find_input = QLineEdit(placeholderText="Найти на странице")
        self.find_input.setFixedWidth(220)
        self.find_count = QLabel("", objectName="findcount")
        self.find_count.setMinimumWidth(70)
        fl.addWidget(self.find_input)
        fl.addWidget(self.find_count)
        fl.addWidget(self.tool("up", "Предыдущее (Shift+Enter)", lambda: self.find(True), size=12))
        fl.addWidget(self.tool("down", "Следующее (Enter)", self.find, size=12))
        fl.addWidget(self.tool("close", "Закрыть (Esc)", self.close_find, size=12))
        shadow = QGraphicsDropShadowEffect(self.find_bar)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QColor(0, 0, 0, 140))
        self.find_bar.setGraphicsEffect(shadow)
        self.find_input.textChanged.connect(lambda _: self.find())
        self.find_input.returnPressed.connect(lambda: self.find(bool(
            QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier)))
        esc = QShortcut(QKeySequence("Escape"), self.find_input)
        esc.setContext(Qt.ShortcutContext.WidgetShortcut)
        esc.activated.connect(self.close_find)
        self.find_bar.hide()

        # Всплывающая подсказка внизу слева (адрес ссылки под мышкой и т.п.)
        self.status = QLabel(self.stack, objectName="status")
        self.status.hide()
        self.status_timer = QTimer(self, singleShot=True, timeout=self.status.hide)

    def build_actions(self):
        def act(text, keys, slot):
            a = QAction(text, self)
            if keys:
                a.setShortcuts([QKeySequence(k) for k in keys])
            a.triggered.connect(lambda _=False: slot())
            self.addAction(a)          # горячая клавиша работает во всём окне
            return a

        m = self.menu = round_menu(QMenu(self))
        m.addAction(act("Новая вкладка", ["Ctrl+T"], self.new_tab))
        self.box_menu = round_menu(m.addMenu("Новая вкладка в контейнере"))
        self.box_menu.aboutToShow.connect(self.fill_box_menu)
        self.box_menu.menuAction().setVisible(not self.private)
        m.addAction(act("Новое окно", ["Ctrl+N"], lambda: self.nova.new_window()))
        m.addAction(act("Новое приватное окно", ["Ctrl+Shift+N"],
                        lambda: self.nova.new_window(private=True)))
        m.addSeparator()
        m.addAction(act("Два сайта рядом", ["Ctrl+Shift+X"], self.toggle_side))
        m.addAction(act("Вертикальные вкладки", ["Ctrl+Shift+E"], lambda: self.nova.set_setting(
            "vertical_tabs", not self.nova.settings.data["vertical_tabs"])))
        m.addAction(act("Найти вкладку", ["Ctrl+Shift+A"], self.show_tab_search))
        m.addSeparator()
        m.addAction(act("История", ["Ctrl+H"], self.show_history))
        m.addAction(act("Загрузки", ["Ctrl+J"], self.show_downloads))
        m.addAction(act("Пароли", [], self.show_passwords))
        m.addAction(act("Расширения", [], self.show_extensions))
        m.addAction(act("Добавить/убрать закладку", ["Ctrl+D"], self.toggle_bookmark))
        m.addAction(act("Закрепить/убрать сайт на панели", [], self.toggle_site_pin))
        m.addAction(act("Панель быстрого доступа и закладок", ["Ctrl+Shift+B"],
                        lambda: self.nova.set_setting("bookmarks_bar",
                                                      not self.nova.settings.data["bookmarks_bar"])))
        m.addSeparator()
        m.addAction(act("Найти на странице", ["Ctrl+F"], self.open_find))
        m.addAction(act("Режим чтения", ["F9"], self.toggle_reader))
        m.addAction(act("Скрыть элемент страницы", [], self.pick_element))
        zoom = round_menu(m.addMenu("Масштаб"))
        zoom.addAction(act("Увеличить", ["Ctrl++", "Ctrl+="], lambda: self.zoom(+0.1)))
        zoom.addAction(act("Уменьшить", ["Ctrl+-"], lambda: self.zoom(-0.1)))
        zoom.addAction(act("100%", ["Ctrl+0"], lambda: self.zoom(0)))
        m.addAction(act("Печать…", ["Ctrl+P"], self.print_page))
        m.addAction(act("Сохранить как PDF…", ["Ctrl+Shift+S"], self.save_pdf))
        m.addSeparator()
        more = round_menu(m.addMenu("Другие инструменты"))
        more.addAction(act("Диспетчер задач", ["Shift+Esc"], self.show_task_manager))
        more.addAction(act("Исходный код страницы", ["Ctrl+U"], self.view_source))
        more.addAction(act("Инструменты разработчика", ["F12", "Ctrl+Shift+I"], self.open_devtools))
        more.addAction(act("Во весь экран", ["F11"], self.toggle_fullscreen))
        more.addAction(act("Вернуть закрытую вкладку", ["Ctrl+Shift+T"], self.reopen_tab))
        m.addAction(act("Внешний вид", [], lambda: self.show_settings("Внешний вид")))
        m.addAction(act("Настройки", ["Ctrl+,"], self.show_settings))
        m.addSeparator()
        self.stats_action = m.addAction("")
        self.stats_action.setEnabled(False)
        m.addAction(act("О браузере Nova", [], self.about))

        # Горячие клавиши без пунктов меню
        act("", ["Ctrl+W", "Ctrl+F4"], lambda: self.close_view(self.current()))
        act("", ["F5", "Ctrl+R"], lambda: self.current().reload())
        act("", ["Ctrl+F5", "Ctrl+Shift+R"], lambda: self.current().page().triggerAction(
            QWebEnginePage.WebAction.ReloadAndBypassCache))
        act("", ["Alt+Left"], lambda: self.current().back())
        act("", ["Alt+Right"], lambda: self.current().forward())
        act("", ["Alt+Home"], self.go_home)
        act("", ["Ctrl+L", "Alt+D", "F6"], self.focus_address)
        act("", ["Ctrl+Tab", "Ctrl+PgDown"], lambda: self.switch_tab(+1))
        act("", ["Ctrl+Shift+Tab", "Ctrl+PgUp"], lambda: self.switch_tab(-1))
        for n in range(1, 10):
            act("", [f"Ctrl+{n}"], lambda n=n: self.tabbar.setCurrentIndex(
                self.tabbar.count() - 1 if n == 9 else n - 1))
        self.esc_action = act("", ["Escape"], self.on_escape)
        self.esc_action.setEnabled(False)   # включается только в полноэкранном режиме

    # --- своя рамка окна ---------------------------------------------------

    def update_frame(self):
        """Тонкая рамка вокруг окна, когда оно не развёрнуто на весь экран."""
        framed = self.frameless and not (self.isMaximized() or self.isFullScreen())
        m = 1 if framed else 0
        self.root_layout.setContentsMargins(m, m, m, m)
        self.root.setStyleSheet("" if framed else "#root { border: none; }")
        if self.frameless:
            maxed = self.isMaximized()
            self.max_btn.setProperty("glyph", "restore" if maxed else "max")
            self.max_btn.setIcon(self.glyph(self.max_btn.property("glyph"), 10))
            self.max_btn.setToolTip("Восстановить" if maxed else "Развернуть")

    def changeEvent(self, e):
        if e.type() == QEvent.Type.WindowStateChange:
            self.update_frame()
        super().changeEvent(e)

    def toggle_maximize(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def edges_at(self, pos):
        if not self.frameless or self.isMaximized() or self.isFullScreen():
            return Qt.Edge(0)
        e = Qt.Edge(0)
        if pos.x() < EDGE:
            e |= Qt.Edge.LeftEdge
        if pos.x() >= self.width() - EDGE:
            e |= Qt.Edge.RightEdge
        if pos.y() < EDGE:
            e |= Qt.Edge.TopEdge
        if pos.y() >= self.height() - EDGE:
            e |= Qt.Edge.BottomEdge
        return e

    def is_drag_area(self, widget, gpos):
        if widget in (self.drag_area, self.tabrow, self.top):
            return True
        if widget in (self.nav, self.nav_drag):
            return self.nova.settings.data["vertical_tabs"]
        if widget is self.tabbar:
            return self.tabbar.tabAt(self.tabbar.mapFromGlobal(gpos)) == -1
        return False

    def set_edge_cursor(self, edges):
        shapes = {
            Qt.Edge.LeftEdge: Qt.CursorShape.SizeHorCursor, Qt.Edge.RightEdge: Qt.CursorShape.SizeHorCursor,
            Qt.Edge.TopEdge: Qt.CursorShape.SizeVerCursor, Qt.Edge.BottomEdge: Qt.CursorShape.SizeVerCursor,
            Qt.Edge.TopEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.BottomEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeFDiagCursor,
            Qt.Edge.TopEdge | Qt.Edge.RightEdge: Qt.CursorShape.SizeBDiagCursor,
            Qt.Edge.BottomEdge | Qt.Edge.LeftEdge: Qt.CursorShape.SizeBDiagCursor,
        }
        shape = shapes.get(edges)
        if shape is not None:
            if self._edge_cursor:
                QApplication.changeOverrideCursor(QCursor(shape))
            else:
                QApplication.setOverrideCursor(QCursor(shape))
                self._edge_cursor = True
        elif self._edge_cursor:
            QApplication.restoreOverrideCursor()
            self._edge_cursor = False

    def eventFilter(self, obj, ev):
        """Смотрим на события мыши во всём окне (и над страницей тоже):
        у краёв — менять размер окна, на пустом месте у вкладок — перетаскивать."""
        t = ev.type()
        if t == QEvent.Type.Resize and obj is self.stack:
            self.place_overlays()
            return False
        if not self.frameless or t not in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
                                           QEvent.Type.MouseButtonDblClick):
            return False
        if not isinstance(obj, QWidget) or obj.window() is not self:
            return False
        gpos = ev.globalPosition().toPoint()
        edges = self.edges_at(self.mapFromGlobal(gpos))
        if t == QEvent.Type.MouseMove:
            if ev.buttons() == Qt.MouseButton.NoButton:
                self.set_edge_cursor(edges)
            return False
        if ev.button() != Qt.MouseButton.LeftButton:
            return False
        if t == QEvent.Type.MouseButtonPress:
            if edges:
                self.windowHandle().startSystemResize(edges)
                return True
            if self.is_drag_area(obj, gpos):
                self.windowHandle().startSystemMove()
                return True
        elif t == QEvent.Type.MouseButtonDblClick and self.is_drag_area(obj, gpos):
            self.toggle_maximize()
            return True
        return False

    # --- вкладки -----------------------------------------------------------

    def views(self):
        return [self.stack.widget(i) for i in range(self.stack.count())]

    def tab_view(self):
        """Страница открытой вкладки (без второй, которая рядом)."""
        return self.stack.currentWidget()

    def current(self):
        """Страница, с которой сейчас работают: к ней относятся адрес и кнопки."""
        return self.side.view if self.side_active and self.side.view is not None else self.tab_view()

    def all_views(self):
        return self.views() + ([self.side.view] if self.side.view is not None else [])

    def visible_views(self):
        return [v for v in (self.tab_view(), self.side.view) if v is not None]

    # --- два сайта рядом ---------------------------------------------------

    def on_focus_changed(self, _, now):
        if now is None or self.side.view is None or sip.isdeleted(self):
            return
        if self.side.isAncestorOf(now):
            self.activate_side(True)
        elif self.stack.isAncestorOf(now):
            self.activate_side(False)

    def activate_side(self, on):
        on = on and self.side.view is not None
        if on != self.side_active:
            self.side_active = on
            self.side.refresh()
            if self.current() is not None:
                self.sync_ui(force=True)

    def show_side(self, view):
        first = self.side.isHidden()
        view.pinned, view.group = False, None
        self.side.put(view)
        view.last_active = time.monotonic()
        if view.pending_url is not None:
            self.reload_tab(view)
        elif view.page().lifecycleState() != LS.Active:
            view.page().setLifecycleState(LS.Active)
        if first:
            half = max(1, self.area.width() // 2)
            self.area.setSizes([half, half])
        self.side.refresh()

    def open_side(self, view):
        """Показать вкладку справа от остальных. Страница при этом не перезагружается."""
        if self.stack.indexOf(view) < 0:
            return
        if self.side.view is not None:
            self.side_to_tab(focus=False)
        if self.stack.count() == 1:
            self.add_tab(background=True)
        self.detach_tab(view)
        self.show_side(view)
        self.sync_ui(force=True)

    def open_beside(self, url, container=""):
        """Открыть адрес справа."""
        self.open_side(self.add_tab(url, background=True, container=container))

    def toggle_side(self):
        if self.side.view is not None:
            self.side_to_tab()
        else:
            self.open_beside(None, self.tab_view().container)
            self.activate_side(True)
            self.focus_address()

    def take_side(self):
        self.side_active = False
        return self.side.take()

    def side_to_tab(self, focus=True):
        view = self.take_side()
        if view is None:
            return
        self.attach_tab(view, self.tabbar.count())
        if focus:
            self.tabbar.setCurrentIndex(self.stack.indexOf(view))
        self.sync_ui(force=True)

    def swap_sides(self):
        """Поменять местами левую и правую страницы."""
        right, left = self.take_side(), self.tab_view()
        i = self.stack.indexOf(left)
        self.attach_tab(right, i)
        right.pinned, right.group = left.pinned, left.group
        self.tabbar.setCurrentIndex(self.stack.indexOf(right))
        self.detach_tab(left)
        self.show_side(left)
        self.refresh_tabs()
        self.sync_ui(force=True)

    def close_side(self):
        view = self.take_side()
        if view is not None:
            self.drop_view(view)
            self.sync_ui(force=True)

    def close_view(self, view):
        if view is self.side.view:
            self.close_side()
        else:
            self.close_tab(self.stack.indexOf(view))

    def show_tab_search(self):
        TabSearch(self).show()

    def add_tab(self, url=None, background=False, after=None, lazy=False, title="", container=""):
        """url=None — стартовая страница; пустой QUrl() — ничего не грузить.
        after=вкладка — вставить сразу за ней (и в ту же группу), иначе в конец.
        lazy=True — только запомнить адрес, загрузить при первом открытии вкладки."""
        if container and self.nova.privacy.container(container) is None:
            container = ""                      # контейнер удалили
        view = WebView(self, container)
        if after is not None and self.stack.indexOf(after) < 0:
            after = self.tab_view()             # ссылка со второй страницы
        if url is None:
            url = self.nova.start_for(self.private)
        if lazy:
            view.pending_url = url
            view.pending_title = title
        self.connect_view(view)
        idx = self.tabbar.count()
        if after is not None:
            idx = self.stack.indexOf(after) + 1
            view.group = after.group
            if after.pinned:                    # новая вкладка встанет за всеми закреплёнными
                idx = sum(v.pinned for v in self.views())
        if not lazy and self.isVisible():
            self.tabbar.grow(id(view))
        self.attach_tab(view, idx)
        if self.nova.settings.data["zoom"] != 100:
            view.setZoomFactor(self.nova.settings.data["zoom"] / 100)
        self.set_base_color(view, url)
        if not lazy and not url.isEmpty():
            view.setUrl(url)
        self.update_tab(view)
        if not background:
            self.tabbar.setCurrentIndex(self.stack.indexOf(view))
        return view

    def attach_tab(self, view, idx):
        """Вставить готовую вкладку в это окно (новую или перенесённую из другого)."""
        view.win = self
        # Сначала стек, потом вкладка: currentChanged от вкладок должен
        # находить уже вставленную страницу.
        self.stack.insertWidget(idx, view)
        self.tabbar.insertTab(idx, "")
        self.refresh_tabs()

    def detach_tab(self, view):
        """Вынуть вкладку из окна, не закрывая страницу."""
        i = self.stack.indexOf(view)
        if self._shown_view is view:
            self._shown_view = None
            view.last_active = time.monotonic()
        self.stack.removeWidget(view)
        self.tabbar.removeTab(i)
        if self.tabbar.count():
            self.on_tab_changed(self.tabbar.currentIndex())
            self.refresh_tabs()

    def connect_view(self, view):
        """Подписка на события страницы. Обращаемся к view.win, а не к self:
        вкладку могут перенести в другое окно."""
        v, page = view, view.page()
        page.navigationRequested.connect(lambda r: v.win.on_navigation(v, r))
        view.titleChanged.connect(lambda t: v.win.on_title(v))
        view.iconChanged.connect(lambda ic: v.win.on_icon(v, ic))
        view.urlChanged.connect(lambda u: v.win.on_url(v))
        view.loadStarted.connect(lambda: v.win.on_load(v, True))
        view.loadProgress.connect(lambda p: v.win.on_progress(v, p))
        view.loadFinished.connect(lambda ok: v.win.on_load(v, False, ok))
        view.printFinished.connect(
            lambda ok: v.win.show_status("Отправлено на печать" if ok else "Не удалось напечатать", 3000))
        page.linkHovered.connect(lambda u: v.win.show_status(u) if u else v.win.status.hide())
        page.loadingChanged.connect(lambda info: v.win.on_loading(v, info))
        page.fullScreenRequested.connect(lambda r: v.win.on_fullscreen(v, r))
        page.findTextFinished.connect(lambda r: v.win.on_find_result(v, r))
        page.permissionRequested.connect(lambda p: v.win.on_permission(v, p))
        page.printRequested.connect(lambda: v.win.print_page())
        page.pdfPrintingFinished.connect(lambda path, ok: v.win.on_pdf(path, ok))
        page.lifecycleStateChanged.connect(lambda s: v.win.on_lifecycle(v))
        page.renderProcessTerminated.connect(lambda st, code: v.win.on_crash(v, st))
        page.audioMutedChanged.connect(lambda m: v.win.update_tab(v))
        page.recentlyAudibleChanged.connect(lambda a: v.win.update_tab(v))

    def new_tab(self):
        self.add_tab()
        self.focus_address()

    def tab_of_button(self, btn):
        for i in range(self.tabbar.count()):
            if self.tabbar.tabButton(i, RIGHT) is btn:
                return i
        return -1

    def close_tab(self, i):
        if i < 0 or i >= self.stack.count():
            return
        view = self.stack.widget(i)
        self.detach_tab(view)
        self.drop_view(view)
        if self.tabbar.count() == 0:
            if self.side.view is not None:          # осталась только страница справа
                self.side_to_tab()
            else:
                self.close()

    def drop_view(self, view):
        """Страница больше не нужна: запомнить адрес, забыть сайт, если просили, и удалить."""
        url = view.effective_url()
        if not self.private and not self.nova.is_start(url) and not url.isEmpty():
            self.closed_tabs.append((url, view.container))
        # Сайту, который «забываем», даём полсекунды стереть свои данные
        QTimer.singleShot(600 if self.nova.privacy.view_closed(view) else 0, view.deleteLater)

    def reopen_tab(self):
        if self.closed_tabs:
            url, container = self.closed_tabs.pop()
            self.add_tab(url, container=container)

    def switch_tab(self, step):
        # вкладки свёрнутых групп пропускаем
        idx = [i for i, v in enumerate(self.views()) if not self.is_folded(v)]
        here = self.tabbar.currentIndex()
        if here in idx:
            self.tabbar.setCurrentIndex(idx[(idx.index(here) + step) % len(idx)])

    def on_tab_changed(self, i):
        if i < 0 or i >= self.stack.count():
            return
        now = time.monotonic()
        if self._shown_view is not None:
            self._shown_view.last_active = now      # отсюда считается, сколько вкладка «простаивает»
        self.side_active = False
        self.stack.setCurrentIndex(i)
        v = self.tab_view()
        v.last_active = now
        self._shown_view = v
        if v.pending_url is not None:               # ленивая вкладка: грузим при первом открытии
            url, v.pending_url = v.pending_url, None
            v.setUrl(url)
        elif v.page().lifecycleState() != LS.Active:
            v.page().setLifecycleState(LS.Active)   # будим уснувшую вкладку
        if self.is_folded(v):                       # открыли вкладку из свёрнутой группы
            self.groups[v.group]["collapsed"] = False
            self.refresh_tabs()
        self.sync_ui(force=True)
        self.side.refresh()
        self.vtabs.schedule()
        self.place_overlays()

    def on_tab_moved(self, frm, to):
        w = self.stack.widget(frm)
        self.stack.removeWidget(w)
        self.stack.insertWidget(to, w)
        self.stack.setCurrentIndex(self.tabbar.currentIndex())

    # --- реакция на события страницы ---------------------------------------

    def tab_title(self, view):
        if view.pending_url is not None:
            return view.pending_title or view.pending_url.toString()
        if self.nova.is_start(view.url()) or view.url().isEmpty():
            return "Новая вкладка"
        return view.title() or view.url().toString()

    def on_title(self, view):
        if view not in self.all_views():
            return
        self.update_tab(view)
        if view is self.current():
            self.update_window_title()
        h = self.nova.history.data
        if not self.private and h and h[-1]["url"] == view.url().toString():
            self.nova.add_history(h[-1]["url"], view.title())

    def on_lifecycle(self, view):
        """Уснувшие вкладки рисуем бледнее и подписываем во всплывающей подсказке."""
        self.vtabs.schedule()
        i = self.stack.indexOf(view)
        if i < 0:
            return
        state = view.page().lifecycleState()
        title = self.tab_title(view)
        if view.pending_url is None and state != LS.Active:
            self.tabbar.setTabTextColor(i, QColor(self.look["sleep"]))
            note = ("выгружена из памяти, загрузится заново при открытии"
                    if state == LS.Discarded else "заморожена: скрипты остановлены, процессор не тратится")
            self.tabbar.setTabToolTip(i, f"{title}\n💤 Вкладка {note}")
        else:
            self.tabbar.setTabTextColor(i, QColor())
            self.tabbar.setTabToolTip(i, title)

    def update_tab_icon(self, view):
        i = self.stack.indexOf(view)
        if i >= 0:
            self.tabbar.setTabIcon(i, QIcon() if self.is_folded(view) else self.tab_icon(view))
            self.vtabs.schedule()

    def tab_icon(self, view):
        """Иконка слева на вкладке: стартовая — логотип Nova, сайт — его favicon,
        а если у сайта иконки нет — глобус."""
        url = view.effective_url()
        if self.nova.is_start(url):
            return self.app_icon
        if view.pending_url is None and not view.current_icon().isNull():
            return view.current_icon()
        return self.nova.favicons.icon(url)         # из кэша на диске (или глобус)

    def on_icon(self, view, icon):
        url = view.url()
        view.site_icon = (host_key(url), icon)
        self.update_tab_icon(view)
        if (icon.isNull() or self.private or view.reader_source is not None
                or url.scheme() not in ("http", "https")):
            return
        fav = self.nova.favicons
        fav.offer_icon(url, icon)                   # запомнить, чтобы показывать у ленивых вкладок
        if host_key(url) in self.nova.tile_hosts():
            fav.fetch_from_page(view)               # для плиток и закладок — найти покрупнее

    def on_navigation(self, view, request):
        """Вкладка собирается открыть новый адрес: готовим для него стили блокировщика."""
        if request.isMainFrame():
            if view.opener is not None:
                if self.nova.blocker.is_ad_window(request.url(), view.opener):
                    request.reject()
                    view.waiting_reveal = False
                    self.nova.blocker.blocked += 1
                    self.show_status(f"Закрыто рекламное окно: {elide(request.url().host(), 40)}", 3000)
                    QTimer.singleShot(0, lambda: None if sip.isdeleted(view) else view.win.close_view(view))
                    return
                if request.url().scheme() in ("http", "https"):
                    QTimer.singleShot(150, view.reveal)     # успеть закрыть, если сразу перенаправит
            view.edited = False
            self.set_base_color(view, request.url())
            self.nova.blocker.prepare(view, request.url())
            self.nova.privacy.prepare(view, request.url())
            view.nav_url = request.url()
            QTimer.singleShot(8000, lambda u=view.nav_url: self.check_https(view, u))

    def set_base_color(self, view, url):
        """Фон, пока страница ещё не нарисована. Для стартовой берём цвет темы, иначе новая
        вкладка вспыхивает белым. Сайтам оставляем белый: простые страницы без своего фона
        рассчитывают именно на него."""
        start = self.nova.is_start(url)
        color = QColor("#15121b" if self.private else self.look["bg"]) if start else QColor("white")
        if view.page().backgroundColor() != color:
            view.page().setBackgroundColor(color)

    def check_https(self, view, url):
        """Сайт 8 секунд не отвечает по https, который мы выбрали сами: пробуем http."""
        if not sip.isdeleted(view) and view.loading and view.progress <= 10 and view.nav_url == url:
            url = QUrl(url)
            url.setScheme("https")
            self.use_http(view, url)

    def on_loading(self, view, info):
        """Здесь, в отличие от loadFinished, виден точный адрес, который не открылся,
        и сбой отличается от остановки вручную."""
        E = QWebEngineLoadingInfo.ErrorDomain
        if info.status() == QWebEngineLoadingInfo.LoadStatus.LoadFailedStatus and \
                info.errorDomain() in (E.ConnectionErrorDomain, E.CertificateErrorDomain, E.InternalErrorDomain):
            url = QUrl(info.url())
            QTimer.singleShot(0, lambda: None if sip.isdeleted(view) else view.win.use_http(view, url))

    def use_http(self, view, url):
        plain = self.nova.privacy.http_fallback(url)
        if plain is not None:
            view.stop()
            view.setUrl(plain)
        return plain is not None

    def tidy_ads(self, view):
        if not sip.isdeleted(view):
            self.nova.blocker.tidy(view)

    def on_url(self, view):
        self.update_tab_icon(view)
        self.set_base_color(view, view.url())
        if view.url().scheme() in ("http", "https"):
            view.hosts.add(view.url().host().lower())
        QTimer.singleShot(500, lambda: self.tidy_ads(view))
        view.has_password_form = False
        self.offer_extension(view)
        if view is self.current():
            self.sync_ui()

    def on_load(self, view, started, ok=True):
        view.loading = started
        view.progress = 0 if not started else max(view.progress, 5)
        if started:
            view.has_password_form = False
            for p in [p for p in view.prompts if p.transient]:
                view.prompts.remove(p)
                if p.on_dismiss is not None:
                    p.on_dismiss()
            # Режим чтения включён, только если эта загрузка — наша страница для чтения
            view.reader_source, view.reader_pending = view.reader_pending, None
        else:
            if ok:
                self.nova.privacy.trying.discard(view.url().host().lower())
            self.auto_read(view, ok)
            for ms in (0, 2500):            # часть рекламы появляется уже после загрузки
                QTimer.singleShot(ms, lambda: self.tidy_ads(view))
        if not started and ok and view.url().scheme() in ("http", "https"):
            view.opener = None                  # страница открылась: дальше это обычная вкладка
        if not started and ok and not self.private and view.reader_source is None \
                and view.url().scheme() in ("http", "https"):
            self.nova.add_history(view.url().toString(), view.title())
        if view is self.current():
            self.sync_ui()

    def on_progress(self, view, p):
        view.progress = p
        if view is self.current() and view.loading:
            self.progress.setValue(p)

    def on_crash(self, view, status):
        if status == QWebEnginePage.RenderProcessTerminationStatus.NormalTerminationStatus:
            return
        self.push_prompt(view, Prompt("Процесс этой вкладки аварийно завершился.",
                                      [("Перезагрузить", view.reload, True)]))

    def update_window_title(self):
        suffix = " · приватно" if self.private else ""
        self.setWindowTitle(f"{self.tab_title(self.current())} — {APP}{suffix}")

    def sync_ui(self, force=False):
        """Обновить кнопки/адрес/заголовок под текущую вкладку."""
        v = self.current()
        if v is None:
            return
        box = self.nova.privacy.container(v.container)
        self.chip.setVisible(box is not None)
        if box:
            self.chip.setText(elide(box["name"], 16))
            self.chip.setStyleSheet(f"#chip {{ background: {box['color']}; }}")
        url = v.effective_url()
        shown = v.reader_source if v.reader_source is not None else url
        if force or not self.address.hasFocus():
            if self.nova.is_start(shown) or shown.isEmpty():
                self.address.set_url("", "")
            else:
                self.address.set_url(shown.toString(), pretty_url(shown))
        h = v.history()
        is_web = url.scheme() in ("http", "https")
        self.back_btn.setEnabled(h.canGoBack())
        self.fwd_btn.setVisible(h.canGoForward())          # «вперёд» — только когда есть куда
        self.reload_btn.setIcon(self.stop_icon if v.loading else self.reload_icon)
        self.reload_btn.setToolTip("Остановить" if v.loading else "Обновить (F5)")
        self.progress.setValue(v.progress if v.loading else 0)
        self.reader_btn.setVisible((is_web and self.shows("reader")) or v.reader_source is not None)
        self.star_btn.setVisible(is_web and self.shows("star"))
        self.pin_btn.setVisible(is_web and self.shows("pin"))
        self.dl_btn.setVisible(bool(self.nova.downloads.items) and self.shows("download"))
        self.update_shield()
        self.update_star()
        self.update_key()
        self.update_window_title()
        self.refresh_infobar()
        if self.find_bar.isVisible():
            self.find()

    def place_overlays(self):
        """Плавающие панели поверх страницы: поиск справа сверху, подсказка слева снизу."""
        if self.find_bar.isVisible():
            self.find_bar.adjustSize()
            self.find_bar.move(self.stack.width() - self.find_bar.width() - 16, 12)
            self.find_bar.raise_()
        if self.status.isVisible():
            self.status.move(8, self.stack.height() - self.status.height() - 8)
            self.status.raise_()

    def show_status(self, text, ms=0):
        fm = self.status.fontMetrics()
        self.status.setText(fm.elidedText(text, Qt.TextElideMode.ElideMiddle,
                                          int(self.stack.width() * 0.6)))
        self.status.adjustSize()
        self.status.show()
        self.place_overlays()
        if ms:
            self.status_timer.start(ms)
        else:
            self.status_timer.stop()

    # --- блокировщик рекламы -------------------------------------------------

    def update_shield(self):
        v = self.current()
        if v is None:
            return
        b = self.nova.blocker
        url = v.effective_url()
        is_web = url.scheme() in ("http", "https")
        on = b.active_on(url)
        n = b.counts[host_key(url)] if on else 0
        self.shield_btn.setVisible(is_web and self.shows("shield"))
        self.shield_btn.setIcon(self.shield_on_icon if on else self.shield_icon)
        self.shield_btn.setText(str(n) if n else "")
        self.shield_btn.setToolTip(f"Реклама и слежка: заблокировано {n}" if on
                                   else "Блокировка рекламы здесь выключена")

    # --- скрытие элементов и забывание сайта ----------------------------------

    def pick_element(self):
        v = self.current()
        if v.url().scheme() in ("http", "https") and v.reader_source is None and passwords.AVAILABLE:
            v.setFocus()
            self.nova.privacy.start_picker(v, self.accent)
        else:
            self.show_status("Скрывать элементы можно только на сайтах", 2500)

    def on_element_picked(self, view, selector):
        site = host_key(view.url())
        if not self.nova.privacy.hide(view, selector):
            return

        def undo():
            self.nova.privacy.unhide(site, selector)
            view.page().runJavaScript(privacy.SHOW_AGAIN_JS % json.dumps(selector), privacy.WORLD)

        view.prompts[:] = [p for p in view.prompts if p.key != "hidden"]
        self.push_prompt(view, Prompt(f"Элемент скрыт. На {elide(site, 40)} он больше не появится.",
                                      [("Вернуть", undo, False)], key="hidden"))

    def unhide_all(self, view):
        self.nova.privacy.unhide(host_key(view.url()))
        view.reload()

    def set_forget(self, site, on):
        sites = [x for x in self.nova.settings.data["forget_sites"] if x != site]
        self.nova.set_setting("forget_sites", sites + [site] if on else sites)

    def forget_now(self, view):
        """Стереть всё, что сайт хранит в браузере, и открыть его как в первый раз."""
        site = privacy.base_domain(view.effective_url().host())
        self.nova.privacy.forget(view, site)
        self.show_status(f"Данные {site} стёрты", 3000)
        QTimer.singleShot(700, lambda: None if sip.isdeleted(view) else view.reload())

    def copy_link(self, url):
        clean = privacy.clean_url(url)
        QApplication.clipboard().setText(clean.toString(QUrl.ComponentFormattingOption.FullyEncoded))
        self.show_status("Ссылка скопирована" + (", метки слежки убраны" if clean != url else ""), 2000)

    def show_shield_menu(self):
        nova, v = self.nova, self.current()
        s, site = nova.settings.data, host_key(v.effective_url())
        menu = round_menu(QMenu(self))
        info = menu.addAction(f"На этой странице: {nova.blocker.counts[site]} · всего: {nova.blocker.blocked}")
        info.setEnabled(False)
        menu.addSeparator()
        here = menu.addAction(f"Блокировать рекламу на {elide(site, 34)}")
        here.setCheckable(True)
        here.setChecked(site not in s["adblock_off"])
        here.setEnabled(s["blocker"])
        everywhere = menu.addAction("Блокировать рекламу на всех сайтах")
        everywhere.setCheckable(True)
        everywhere.setChecked(s["blocker"])
        one = menu.addAction(f"Не давать {elide(site, 30)} открывать другие сайты")
        one.setCheckable(True)
        one.setChecked(site in s["one_window_sites"])
        one.setEnabled(s["blocker"])
        menu.addSeparator()
        hide = menu.addAction("Скрыть элемент страницы…")
        n = len(nova.privacy.hidden_on(v.url()))
        show = menu.addAction(f"Вернуть скрытые элементы ({n})")
        show.setVisible(n > 0)
        menu.addSeparator()
        domain = privacy.base_domain(v.effective_url().host())
        forget = menu.addAction(f"Забывать {elide(domain, 30)} после закрытия")
        forget.setCheckable(True)
        forget.setChecked(domain in s["forget_sites"])
        forget.setVisible(not self.private)
        wipe = menu.addAction("Стереть данные сайта сейчас")
        menu.addSeparator()
        settings = menu.addAction("Настройки блокировщика…")
        chosen = menu.exec(self.shield_btn.mapToGlobal(QPoint(0, self.shield_btn.height() + 4)))
        if chosen is here:
            self.set_ads_blocked(v, site not in s["adblock_off"])
        elif chosen is everywhere:
            nova.set_setting("blocker", not s["blocker"])
            v.reload()
        elif chosen is one:
            sites = [x for x in s["one_window_sites"] if x != site]
            nova.set_setting("one_window_sites", sites if site in s["one_window_sites"] else sites + [site])
        elif chosen is settings:
            self.show_settings("Реклама")
        elif chosen is hide:
            self.pick_element()
        elif chosen is show:
            self.unhide_all(v)
        elif chosen is forget:
            self.set_forget(domain, domain not in s["forget_sites"])
        elif chosen is wipe:
            self.forget_now(v)

    def set_ads_blocked(self, view, off):
        """Добавить сайт в исключения (off=True) или убрать из них."""
        site = host_key(view.effective_url())
        sites = [x for x in self.nova.settings.data["adblock_off"] if x != site]
        self.nova.set_setting("adblock_off", sites + [site] if off else sites)
        view.reload()

    # --- поисковая система -------------------------------------------------

    def update_engine(self):
        name = self.nova.settings.data["search"]
        self.engine_btn.setIcon(self.nova.favicons.icon(engine(name)["site"]))
        self.engine_btn.setToolTip(f"Поиск: {name} — нажми, чтобы сменить")
        self.address.setPlaceholderText(f"Поиск в {name} или адрес сайта")

    def on_address_focus(self, focused):
        """Подсветка рамки «капсулы», когда в адресной строке курсор."""
        # не "focus": это имя занято самим Qt, и такое свойство не меняется
        self.address_box.setProperty("active", focused)
        self.address_box.style().unpolish(self.address_box)
        self.address_box.style().polish(self.address_box)

    def show_engine_menu(self):
        menu = round_menu(QMenu(self))
        current = self.nova.settings.data["search"]
        for name, e in SEARCH_ENGINES.items():
            a = menu.addAction(self.nova.favicons.icon(e["site"]), name)
            a.setCheckable(True)
            a.setChecked(name == current)
            a.triggered.connect(lambda _=False, n=name: self.nova.set_setting("search", n))
        menu.exec(self.address_box.mapToGlobal(QPoint(0, self.address_box.height() + 4)))

    # --- полоска с вопросами -----------------------------------------------

    def push_prompt(self, view, prompt):
        if prompt.key is not None and any(p.key == prompt.key for p in view.prompts):
            return
        view.prompts.append(prompt)
        if view in self.visible_views():       # вопрос от соседней страницы: переходим к ней
            self.activate_side(view is self.side.view)
        if view is self.current():
            self.refresh_infobar()

    def resolve_prompt(self, callback):
        v = self.current()
        if v is None or not v.prompts:
            self.infobar.hide()
            return
        prompt = v.prompts.pop(0)
        if callback is not None:
            callback()
        elif prompt.on_dismiss is not None:
            prompt.on_dismiss()
        self.refresh_infobar()

    def refresh_infobar(self):
        v = self.current()
        if v is not None and v.prompts:
            self.infobar.show_prompt(v.prompts[0])
        else:
            self.infobar.hide()

    # --- разрешения сайтов -------------------------------------------------

    def on_permission(self, view, perm):
        what = PERMISSION_NAMES.get(perm.permissionType().name, "доступ")
        host = perm.origin().host() or perm.origin().toString()

        def grant():
            if perm.isValid():
                perm.grant()

        def deny():
            if perm.isValid():
                perm.deny()

        self.push_prompt(view, Prompt(f"Сайт {host} запрашивает доступ: {what}",
                                      [("Разрешить", grant, True), ("Запретить", deny, False)],
                                      on_dismiss=deny))

    # --- пароли ------------------------------------------------------------

    def on_credentials(self, view, origin, user, password):
        nova = self.nova
        if (self.private or not nova.settings.data["passwords"] or not password
                or not origin.startswith(("http://", "https://"))):
            return
        store = nova.passwords
        if store.is_never(origin):
            return
        item = store.get(origin, user)
        if item and store.password(item) == password:
            return
        host = QUrl(origin).host()
        who = f" ({user})" if user else ""

        def save():
            store.save(origin, user, password)
            self.update_key()
            self.show_status("Пароль сохранён", 2500)

        if item:
            prompt = Prompt(f"Обновить сохранённый пароль для {host}{who}?",
                            [("Обновить", save, True)], key=("pw", origin, user), transient=False)
        else:
            prompt = Prompt(f"Сохранить пароль для {host}{who}?",
                            [("Сохранить", save, True),
                             ("Никогда для этого сайта", lambda: store.add_never(origin), False)],
                            key=("pw", origin, user), transient=False)
        self.push_prompt(view, prompt)

    def update_key(self):
        v = self.current()
        creds = []
        if v is not None and v.has_password_form and passwords.AVAILABLE:
            creds = self.nova.passwords.find(origin_of(v.url()))
        self.key_btn.setVisible(bool(creds))

    def show_key_menu(self):
        v = self.current()
        store = self.nova.passwords
        menu = round_menu(QMenu(self))
        for item in store.find(origin_of(v.url())):
            a = menu.addAction(f"Войти как {item['user'] or '(без логина)'}")
            a.triggered.connect(lambda _=False, it=item: passwords.fill(
                v, it["user"], store.password(it)))
        menu.addSeparator()
        menu.addAction("Управление паролями…").triggered.connect(self.show_passwords)
        menu.exec(self.key_btn.mapToGlobal(QPoint(0, self.key_btn.height())))

    # --- навигация ---------------------------------------------------------

    def navigate(self, text):
        url = to_url(text, self.nova.settings.data["search"])
        if url is None:
            return
        # Enter в подсказках адресной строки может прислать один адрес дважды
        last_url, last_time = self._last_nav
        if url == last_url and time.monotonic() - last_time < 0.5:
            return
        self._last_nav = (url, time.monotonic())
        if "://" not in text:
            url = self.nova.privacy.typed(url)
        self.current().setUrl(url)
        self.current().setFocus()

    def go_home(self):
        self.current().setUrl(self.nova.start_for(self.private))

    def reload_or_stop(self):
        v = self.current()
        v.stop() if v.loading else v.reload()

    def focus_address(self):
        self.address.setFocus()
        self.address.selectAll()

    def cancel_address(self):
        self.sync_ui(force=True)
        self.current().setFocus()

    def refresh_completions(self):
        seen, items = set(), []
        for e in self.nova.bookmarks.data + list(reversed(self.nova.history.data)):
            if e["url"] not in seen:
                seen.add(e["url"])
                items.append(e["url"])
            if len(items) >= 800:
                break
        self.completions.setStringList(items)

    # --- режим чтения ------------------------------------------------------

    def toggle_reader(self):
        v = self.current()
        if v.reader_source is not None:            # выйти из режима чтения
            v.setUrl(v.reader_source)
            return
        self.open_reader(v)

    def auto_read(self, view, ok):
        """Speedreader: если просили, статьи сразу открываются в режиме чтения."""
        s, url = self.nova.settings.data, view.url()
        if (ok and view.reader_source is None and url.scheme() in ("http", "https") and len(url.path()) > 1
                and url.toString() not in view.reader_seen
                and (s["auto_reader"] or host_key(url) in s["reader_sites"])):
            self.open_reader(view, auto=True)

    def reader_menu(self):
        """Правая кнопка по значку режима чтения."""
        v, s = self.current(), self.nova.settings.data
        site = host_key(v.reader_source or v.url())
        if not site:
            return
        menu = round_menu(QMenu(self))
        here = menu.addAction(f"Всегда открывать так статьи на {elide(site, 30)}")
        here.setCheckable(True)
        here.setChecked(site in s["reader_sites"])
        every = menu.addAction("Открывать так статьи на всех сайтах")
        every.setCheckable(True)
        every.setChecked(s["auto_reader"])
        chosen = menu.exec(self.reader_btn.mapToGlobal(QPoint(0, self.reader_btn.height() + 4)))
        if chosen is here:
            rest = [x for x in s["reader_sites"] if x != site]
            self.nova.set_setting("reader_sites", rest if site in s["reader_sites"] else rest + [site])
        elif chosen is every:
            self.nova.set_setting("auto_reader", not s["auto_reader"])
        if chosen is not None and (s["auto_reader"] or site in s["reader_sites"]):
            self.auto_read(v, True)

    def open_reader(self, v, auto=False):
        if v.url().scheme() not in ("http", "https"):
            return
        url = v.url()
        # Запоминаем, чтобы после выхода или кнопки «Назад» не открыть его снова
        v.reader_seen.add(url.toString())

        def done(result):
            data = reader.parse(result)
            if sip.isdeleted(v) or v.url() != url or v.reader_source is not None:
                return                              # успели уйти на другую страницу
            chosen = host_key(url) in self.nova.settings.data["reader_sites"]
            if auto and (data is None or data["length"] < 1500 or not (chosen or data.get("article"))):
                return                              # это не статья: оставляем как есть
            if data is None:
                self.show_status("На этой странице не нашлось статьи для режима чтения", 3000)
                return
            v.reader_pending = v.url()
            # baseUrl = адрес сайта, чтобы картинки с относительными адресами загрузились
            v.setHtml(reader.build_page(data, self.look["dark"]), v.url())

        v.page().runJavaScript(reader.EXTRACT_JS, passwords.WORLD, done)

    # --- печать и PDF ------------------------------------------------------

    def print_page(self):
        from PyQt6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        if QPrintDialog(printer, self).exec() != QDialog.DialogCode.Accepted:
            return
        self.printer = printer           # принтер должен жить, пока идёт печать
        self.current().print(printer)

    def save_pdf(self):
        v = self.current()
        name = re.sub(r'[\\/:*?"<>|]+', "_", self.tab_title(v)).strip()[:80] or "page"
        folder = default_dir(self.nova.settings.data)
        path, _ = QFileDialog.getSaveFileName(self, "Сохранить как PDF",
                                              str(Path(folder) / f"{name}.pdf"), "PDF (*.pdf)")
        if path:
            self.show_status("Сохраняю PDF…")
            v.page().printToPdf(path)

    def on_pdf(self, path, ok):
        if not ok:
            self.show_status("Не удалось сохранить PDF", 4000)
            return
        self.status.hide()
        self.push_prompt(self.current(), Prompt(
            f"PDF сохранён: {Path(path).name}",
            [("Открыть", lambda: open_file(path), True),
             ("Показать в папке", lambda: show_in_folder(path), False)]))

    # --- закладки ----------------------------------------------------------

    def open_url(self, url, new_tab=False):
        if new_tab:
            self.add_tab(QUrl(url))
        else:
            self.current().setUrl(QUrl(url))

    def toggle_bookmark(self):
        v = self.current()
        url = v.effective_url().toString()
        if self.nova.is_start(v.effective_url()) or not url:
            return
        bms = self.nova.bookmarks.data
        found = [b for b in bms if b["url"] == url]
        if found:
            bms.remove(found[0])
            self.show_status("Закладка удалена", 2000)
        else:
            bms.append({"title": self.tab_title(v), "url": url})
            self.show_status("Добавлено в закладки", 2000)
            self.grab_icon(v)
        self.nova.bookmarks_changed()

    def grab_icon(self, view):
        """Скачать иконку сайта покрупнее по ссылкам из самой страницы."""
        if view.pending_url is None:
            fav = self.nova.favicons
            fav.tried.add(host_key(view.url()))
            fav.offer_icon(view.url(), view.current_icon())
            fav.fetch_from_page(view)

    # --- панель быстрого доступа -------------------------------------------

    def toggle_site_pin(self, view=None):
        v = view or self.current()
        url = v.effective_url()
        if url.scheme() not in ("http", "https"):
            self.show_status("Закрепить можно только сайт", 2500)
            return
        on = not self.nova.is_site_pinned(url.toString())
        if on:
            self.grab_icon(v)
        self.nova.pin_site(url.toString(), self.tab_title(v), on)
        self.show_status("Сайт закреплён на панели" if on else "Сайт убран с панели", 2000)

    def pin_menu(self, btn, pos, url):
        pins = self.nova.pins.data
        i = next((n for n, p in enumerate(pins) if p["url"] == url), -1)
        menu = round_menu(QMenu(self))
        open_new = menu.addAction("Открыть в новой вкладке")
        menu.addSeparator()
        left = menu.addAction("Сдвинуть влево")
        left.setEnabled(i > 0)
        right = menu.addAction("Сдвинуть вправо")
        right.setEnabled(i < len(pins) - 1)
        menu.addSeparator()
        remove = menu.addAction("Убрать с панели")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen is open_new:
            self.open_url(url, new_tab=True)
        elif chosen is remove:
            self.nova.pin_site(url, "", False)
        elif chosen in (left, right) and chosen is not None:
            pins.insert(i + (1 if chosen is right else -1), pins.pop(i))
            self.nova.pins_changed()

    # --- расширения --------------------------------------------------------

    def ext_items(self):
        """Включённые расширения, у которых есть своё окошко. В приватном окне их нет."""
        store = self.nova.extensions
        if store is None or self.private:
            return []
        return [e for e in store.items() if e.isEnabled() and not e.actionPopupUrl().isEmpty()]

    def rebuild_extensions(self):
        while self.ext_layout.count():
            self.ext_layout.takeAt(0).widget().deleteLater()
        store = self.nova.extensions
        items = self.ext_items()
        for e in items:
            if store.is_pinned(e.id()):
                b = self.tool("puzzle", e.name(), lambda i=e.id(): self.open_ext_popup(i))
                b.setIcon(store.icon(e))
                b.clicked.disconnect()
                b.clicked.connect(lambda _=False, i=e.id(), btn=b: self.open_ext_popup(i, btn))
                self.ext_layout.addWidget(b)
        self.ext_box.setVisible(self.ext_layout.count() > 0)
        self.ext_btn.setVisible(store is not None and not self.private and bool(store.items()))

    def show_ext_menu(self):
        store = self.nova.extensions
        menu = round_menu(QMenu(self))
        for e in self.ext_items():
            a = menu.addAction(store.icon(e), elide(e.name(), 40).replace("&", "&&"))
            a.triggered.connect(lambda _=False, i=e.id(): self.open_ext_popup(i))
        menu.addSeparator()
        menu.addAction("Управление расширениями…").triggered.connect(lambda _=False: self.show_extensions())
        x = self.ext_btn.width() - menu.sizeHint().width()
        menu.exec(self.ext_btn.mapToGlobal(QPoint(x, self.ext_btn.height() + 4)))

    def open_ext_popup(self, ext_id, anchor=None):
        ext = self.nova.extensions.find(ext_id)
        if ext is not None:
            self.ext_popup = extensions.ExtensionPopup(self, ext, anchor or self.ext_btn)

    def on_extension_message(self, text):
        if self.isActiveWindow() or self.nova.windows[-1:] == [self]:
            self.show_status(text, 5000)

    def offer_extension(self, view):
        """Открыта страница расширения в магазине Chrome — предлагаем установить."""
        view.prompts[:] = [p for p in view.prompts if not (p.key and p.key[0] == "ext")]
        ext_id = extensions.store_id(view.url())
        store = self.nova.extensions
        if ext_id and store is not None and not self.private and store.find(ext_id) is None:
            self.push_prompt(view, Prompt(
                "Установить это расширение в Nova? Кнопка магазина здесь не сработает.",
                [("Установить", lambda: store.install_from_store(ext_id, view.win), True)],
                key=("ext", ext_id), transient=False))

    def show_extensions(self):
        if self.nova.extensions is None:
            QMessageBox.information(self, APP, "Эта версия Qt не поддерживает расширения.")
            return
        self.dialog("extensions", lambda: extensions.ExtensionsDialog(self.nova.extensions, self))

    def update_star(self):
        v = self.current()
        on = v is not None and any(b["url"] == v.effective_url().toString()
                                   for b in self.nova.bookmarks.data)
        self.star_btn.setIcon(self.star_on_icon if on else self.star_icon)
        pinned = v is not None and self.nova.is_site_pinned(v.effective_url().toString())
        self.pin_btn.setIcon(self.pin_on_icon if pinned else self.pin_icon)
        self.pin_btn.setToolTip("Убрать сайт с панели быстрого доступа" if pinned
                                else "Закрепить сайт на панели быстрого доступа")

    def rebuild_bookmarks(self):
        while self.bm_layout.count():
            item = self.bm_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        for pin in self.nova.pins.data:             # закреплённые сайты: только иконки
            b = QToolButton(objectName="pinned")
            b.setToolTip(f"{pin['title']}\n{pin['url']}")
            b.setAutoRaise(True)
            b.setIcon(self.nova.favicons.icon(pin["url"]))
            b.setIconSize(QSize(18, 18))
            b.clicked.connect(lambda _=False, u=pin["url"]: self.open_url(u))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, btn=b, u=pin["url"]: self.pin_menu(btn, pos, u))
            self.bm_layout.addWidget(b)
        if self.nova.pins.data and self.nova.bookmarks.data:
            self.bm_layout.addWidget(QFrame(objectName="barline"), 0, Qt.AlignmentFlag.AlignVCenter)
        for bm in self.nova.bookmarks.data:
            b = QToolButton()
            b.setText(elide(bm["title"], 26))
            b.setToolTip(f"{bm['title']}\n{bm['url']}")
            b.setAutoRaise(True)
            b.setIcon(self.nova.favicons.icon(bm["url"]))
            b.setIconSize(QSize(16, 16))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            b.clicked.connect(lambda _=False, u=bm["url"]: self.open_url(u))
            b.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            b.customContextMenuRequested.connect(
                lambda pos, btn=b, u=bm["url"]: self.bookmark_menu(btn, pos, u))
            self.bm_layout.addWidget(b)
        self.bm_layout.addStretch(1)
        self.bm_bar.setVisible(self.nova.settings.data["bookmarks_bar"]
                               and bool(self.nova.bookmarks.data or self.nova.pins.data))

    def bookmark_menu(self, btn, pos, url):
        menu = round_menu(QMenu(self))
        open_new = menu.addAction("Открыть в новой вкладке")
        pinned = self.nova.is_site_pinned(url)
        pin = menu.addAction("Убрать с панели быстрого доступа" if pinned
                             else "Закрепить на панели быстрого доступа")
        delete = menu.addAction("Удалить закладку")
        chosen = menu.exec(btn.mapToGlobal(pos))
        if chosen is open_new:
            self.open_url(url, new_tab=True)
        elif chosen is pin:
            title = next((b["title"] for b in self.nova.bookmarks.data if b["url"] == url), url)
            self.nova.pin_site(url, title, not pinned)
        elif chosen is delete:
            self.nova.bookmarks.data[:] = [b for b in self.nova.bookmarks.data if b["url"] != url]
            self.nova.bookmarks_changed()

    # --- загрузки ----------------------------------------------------------

    def on_download_started(self, d):
        self.dl_btn.setVisible(self.shows("download"))
        if self.isActiveWindow():
            self.show_status(f"Загрузка: {d.name}", 3000)

    def on_download_finished(self, d):
        if not self.isActiveWindow():
            return
        if d.state == "done":
            self.push_prompt(self.current(), Prompt(
                f"Скачано: {d.name}",
                [("Открыть", lambda: open_file(d.path), True),
                 ("Показать в папке", lambda: show_in_folder(d.path), False)]))
        elif d.state == "failed":
            self.show_status(f"Загрузка прервана: {d.name}", 5000)

    # --- окна-диалоги ------------------------------------------------------

    def dialog(self, key, factory):
        """Одно окно каждого вида на браузер: повторный вызов просто поднимает его."""
        dlg = self.dialogs.get(key)
        if dlg is None:
            dlg = self.dialogs[key] = factory()
            dlg.setStyleSheet(stylesheet(self.look))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        return dlg

    def show_history(self):
        self.dialog("history", lambda: HistoryDialog(self)).fill()

    def show_downloads(self):
        self.dialog("downloads", lambda: DownloadsDialog(
            self.nova.downloads, lambda: default_dir(self.nova.settings.data), self))

    def show_passwords(self):
        if not passwords.AVAILABLE:
            QMessageBox.information(self, APP, "Менеджер паролей работает только в Windows.")
            return
        self.dialog("passwords", lambda: passwords.PasswordsDialog(self.nova.passwords, self)).fill()

    def show_task_manager(self):
        self.dialog("tasks", lambda: memory.TaskManager(self.nova, self))

    def show_settings(self, section=None):
        dlg = self.dialog("settings", lambda: SettingsDialog(self.nova, self))
        if section:
            dlg.open_section(section)

    # --- меню и прочее -----------------------------------------------------

    def fill_box_menu(self):
        self.box_menu.clear()
        for c in self.nova.settings.data["containers"]:
            self.box_menu.addAction(color_icon(c["color"]), c["name"]).triggered.connect(
                lambda _=False, i=c["id"]: (self.add_tab(container=i), self.focus_address()))
        self.box_menu.addSeparator()
        self.box_menu.addAction("Настроить контейнеры…").triggered.connect(
            lambda _=False: self.show_settings("Контейнеры"))

    def page_menu(self, view, r):
        """Меню страницы по правой кнопке."""
        menu = round_menu(QMenu(self))
        A, page = QWebEnginePage.WebAction, view.page()
        link, picture, text = r.linkUrl(), r.mediaUrl(), r.selectedText().strip()
        is_web = view.url().scheme() in ("http", "https")

        def add(name, slot, on=True):
            a = menu.addAction(name)
            a.setEnabled(on)
            # отложенно: сначала закрывается меню
            a.triggered.connect(lambda _=False: QTimer.singleShot(0, slot))

        def act(name, action, on=True):
            add(name, lambda: page.triggerAction(action), on)

        for word in r.spellCheckerSuggestions()[:4]:
            add(word, lambda w=word: page.replaceMisspelledWord(w))
        if link.isValid() and link.scheme() in ("http", "https"):
            add("Открыть ссылку в новой вкладке",
                lambda: self.add_tab(link, background=True, after=view, container=view.container))
            add("Открыть ссылку рядом", lambda: self.open_beside(link, view.container))
            add("Копировать чистую ссылку", lambda: self.copy_link(link))
            act("Сохранить ссылку как файл", A.DownloadLinkToDisk)
            menu.addSeparator()
        if r.mediaType() == r.MediaType.MediaTypeImage:
            add("Открыть картинку в новой вкладке",
                lambda: self.add_tab(picture, after=view, container=view.container))
            act("Копировать картинку", A.CopyImageToClipboard)
            act("Сохранить картинку", A.DownloadImageToDisk)
            menu.addSeparator()
        elif r.mediaType() in (r.MediaType.MediaTypeVideo, r.MediaType.MediaTypeAudio):
            act("Включить / пауза", A.ToggleMediaPlayPause)
            act("Повторять по кругу", A.ToggleMediaLoop)
            act("Сохранить файл", A.DownloadMediaToDisk)
            menu.addSeparator()
        if r.isContentEditable():
            act("Отменить", A.Undo)
            act("Вырезать", A.Cut, bool(text))
            act("Копировать", A.Copy, bool(text))
            act("Вставить", A.Paste)
            act("Вставить без оформления", A.PasteAndMatchStyle)
            act("Выделить всё", A.SelectAll)
            menu.addSeparator()
        elif text:
            act("Копировать", A.Copy)
            engine_name = self.nova.settings.data["search"]
            add(f"Искать «{elide(' '.join(text.split()), 24)}» в {engine_name}", lambda: self.add_tab(
                search_url(engine_name, text), after=view, container=view.container))
            menu.addSeparator()
        if not (link.isValid() or text or r.isContentEditable()):
            add("Назад", view.back, view.history().canGoBack())
            add("Вперёд", view.forward, view.history().canGoForward())
            add("Обновить", view.reload)
            menu.addSeparator()
            add("Печать…", self.print_page)
            add("Сохранить как PDF…", self.save_pdf)
        if is_web:
            add("Скрыть элемент страницы…", self.pick_element)
        add("Исследовать элемент", lambda: (self.open_devtools(), page.triggerAction(A.InspectElement)))
        return menu

    def show_menu(self):
        self.stats_action.setText(
            f"Память: {memory.mb(memory.total_memory())} · рекламы заблокировано: "
            f"{self.nova.blocker.blocked}")
        x = self.menu_btn.width() - self.menu.sizeHint().width()
        self.menu.exec(self.menu_btn.mapToGlobal(QPoint(x, self.menu_btn.height() + 4)))

    def zoom(self, step):
        v = self.current()
        factor = self.nova.settings.data["zoom"] / 100 if step == 0 else min(5.0, max(0.25, v.zoomFactor() + step))
        v.setZoomFactor(factor)
        self.show_status(f"Масштаб {round(factor * 100)}%", 1500)

    def open_find(self):
        self.find_bar.show()
        self.place_overlays()
        self.find_input.setFocus()
        self.find_input.selectAll()
        if self.find_input.text():
            self.find()

    def find(self, backward=False):
        text = self.find_input.text()
        if backward:
            self.current().findText(text, QWebEnginePage.FindFlag.FindBackward)
        else:
            self.current().findText(text)
        if not text:
            self.find_count.setText("")

    def on_find_result(self, view, result):
        if view is not self.current() or not self.find_input.text():
            return
        n = result.numberOfMatches()
        self.find_count.setText(f"{result.activeMatch()} из {n}" if n else "нет совпадений")

    def close_find(self):
        self.find_bar.hide()
        self.current().findText("")
        self.current().setFocus()

    def view_source(self):
        url = self.current().url()
        if not url.isEmpty():
            self.add_tab(QUrl("view-source:" + url.toString()), after=self.current())

    def open_devtools(self):
        if self.devtools is None:
            self.devtools = QWebEngineView()
            self.devtools.setWindowTitle("Инструменты разработчика — Nova")
            self.devtools.setWindowIcon(self.windowIcon())
            self.devtools.resize(1100, 720)
        self.current().page().setDevToolsPage(self.devtools.page())
        self.devtools.show()
        self.devtools.raise_()

    def about(self):
        from PyQt6.QtCore import PYQT_VERSION_STR, QT_VERSION_STR
        from PyQt6.QtWebEngineCore import QWebEngineLoadingInfo, qWebEngineChromiumVersion
        QMessageBox.about(self, "О браузере Nova", (
            "<h2>Nova</h2>"
            "<p>Браузер на Python. Страницы рисует Chromium через Qt WebEngine, "
            "всё остальное написано в папке nova/.</p>"
            f"<p>Chromium {qWebEngineChromiumVersion()}<br>Qt {QT_VERSION_STR}<br>"
            f"PyQt {PYQT_VERSION_STR}</p><p>Данные: {DATA}</p>"))

    # --- полноэкранный режим -----------------------------------------------

    def on_fullscreen(self, view, request):
        # Видео на сайте (например, YouTube) просит полный экран
        request.accept()
        on = request.toggleOn()
        self.page_fullscreen = on
        self.top.setVisible(not on)
        self.vtabs.setVisible(not on and self.nova.settings.data["vertical_tabs"])
        self.side.head.setVisible(not on)
        if self.side.view is not None:          # на экране остаётся только страница с видео
            (self.stack if view is self.side.view else self.side).setVisible(not on)
        self.progress.setVisible(not on)
        if on:
            self.was_maximized = self.isMaximized()
            self.showFullScreen()
        elif self.was_maximized:
            self.showMaximized()
        else:
            self.showNormal()
        self.esc_action.setEnabled(on)

    def toggle_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized() if self.was_maximized else self.showNormal()
            self.esc_action.setEnabled(False)
        else:
            self.was_maximized = self.isMaximized()
            self.showFullScreen()
            self.esc_action.setEnabled(True)

    def on_escape(self):
        if self.page_fullscreen:
            self.current().page().triggerAction(QWebEnginePage.WebAction.ExitFullScreen)
        elif self.isFullScreen():
            self.toggle_fullscreen()

    # --- закрытие окна -----------------------------------------------------

    def closeEvent(self, e):
        QApplication.instance().removeEventFilter(self)
        QApplication.instance().focusChanged.disconnect(self.on_focus_changed)
        if self._edge_cursor:
            QApplication.restoreOverrideCursor()
        others = [w for w in self.nova.windows if w is not self and not w.private]
        if not others:
            self.nova.save_session(self)   # последнее обычное окно запоминает вкладки
        if self.devtools:
            self.devtools.close()
            self.devtools.deleteLater()
        for dlg in self.dialogs.values():
            dlg.close()
        if self in self.nova.windows:
            self.nova.windows.remove(self)
        # list(), а не any(): забыть нужно все сайты, а не только первый
        if True in [self.nova.privacy.view_closed(v) for v in self.unique_sites()]:
            self.hide()
            self.nova.privacy.wait(700)
        super().closeEvent(e)

    def unique_sites(self):
        seen = {}
        for v in self.all_views():
            seen.setdefault((v.container, privacy.base_domain(v.effective_url().host())), v)
        return seen.values()
