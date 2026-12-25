"""Окно настроек (Ctrl+,): слева разделы, справа содержимое раздела."""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImageReader, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QButtonGroup, QCheckBox, QColorDialog, QComboBox,
    QDialog, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)
from PyQt6.QtWebEngineCore import QWebEnginePermission

import uuid

import blocker
import memory
import themes
from blocker import LISTS, MY_RULES
from common import DATA, SEARCH_ENGINES
from downloads import default_dir
from favicons import host_key
from tabs import color_icon

PERMISSION_NAMES = {
    "MediaAudioCapture": "микрофон",
    "MediaVideoCapture": "камера",
    "MediaAudioVideoCapture": "камера и микрофон",
    "DesktopVideoCapture": "показ экрана",
    "DesktopAudioVideoCapture": "показ экрана со звуком",
    "MouseLock": "захват указателя мыши",
    "Notifications": "уведомления",
    "Geolocation": "местоположение",
    "ClipboardReadWrite": "буфер обмена",
    "LocalFontsAccess": "шрифты компьютера",
}


def section(title, hint=None):
    page = QWidget()
    lay = QVBoxLayout(page)
    lay.setContentsMargins(24, 18, 24, 18)
    lay.setSpacing(12)
    lay.addWidget(QLabel(title, objectName="section"))
    if hint:
        h = QLabel(hint, objectName="hint")
        h.setWordWrap(True)
        lay.addWidget(h)
    return page, lay


def blocker_missing():
    return blocker.adblock is None


class ThemeCard(QAbstractButton):
    """Карточка темы: маленькое нарисованное окно браузера в её цветах."""

    def __init__(self, name, settings):
        super().__init__()
        self.name = name
        self.settings = settings
        self.setCheckable(True)
        self.setFixedSize(136, 96)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def draw(self, p, box, name):
        _, dark, bg, panel, hover, border, text, muted, accent = themes.theme_row(name, self.settings)
        p.fillRect(box, QColor(bg))
        p.fillRect(QRectF(box.x() + 8, box.y() + 7, 40, 10), QColor(panel))
        p.fillRect(QRectF(box.x(), box.y() + 17, box.width(), 18), QColor(panel))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(box.x() + 8, box.y() + 21, 84, 10), 5, 5)
        p.setBrush(QColor(accent))
        p.drawEllipse(QRectF(box.x() + 104, box.y() + 21, 10, 10))
        for n in range(3):
            p.setBrush(QColor(hover if dark else border))
            p.drawRoundedRect(QRectF(box.x() + 26 + n * 26, box.y() + 44, 16, 12), 3, 3)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = themes.look()
        frame = QRectF(2, 2, 132, 68)
        shape = QPainterPath()
        shape.addRoundedRect(frame, 8, 8)
        p.save()
        p.setClipPath(shape)
        if self.name == "auto":                 # пополам: светлая и тёмная
            self.draw(p, frame, "light")
            p.setClipRect(QRectF(68, 2, 70, 68), Qt.ClipOperation.IntersectClip)
            self.draw(p, frame, "nova")
        else:
            self.draw(p, frame, self.name)
        p.restore()
        active = self.isChecked()
        p.setPen(QPen(QColor(c["accent"] if active else c["line"] if self.underMouse() else c["border"]),
                      2 if active else 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(frame, 8, 8)
        title = {"auto": "Как в Windows", "custom": "Своя…"}.get(self.name) or themes.THEMES[self.name][0]
        p.setPen(QColor(c["text"] if active else c["muted"]))
        p.drawText(QRectF(0, 73, 136, 20), Qt.AlignmentFlag.AlignCenter, title)

    def enterEvent(self, e):
        self.update()

    def leaveEvent(self, e):
        self.update()


class SettingsDialog(QDialog):
    def __init__(self, nova, win):
        super().__init__(win)
        self.nova = nova
        self.win = win
        self.s = nova.settings.data
        self.setWindowTitle("Настройки — Nova")
        self.resize(900, 640)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.sidebar = QListWidget(objectName="sidebar")
        self.sidebar.setFixedWidth(200)
        self.pages = QStackedWidget()
        lay.addWidget(self.sidebar)
        lay.addWidget(self.pages, 1)
        self.sidebar.currentRowChanged.connect(self.pages.setCurrentIndex)

        for name, build in (("Основные", self.page_general), ("Внешний вид", self.page_look),
                            ("Реклама", self.page_ads), ("Память", self.page_memory),
                            ("Конфиденциальность", self.page_privacy),
                            ("Контейнеры", self.page_containers),
                            ("Разрешения сайтов", self.page_permissions),
                            ("Пароли", self.page_passwords), ("Загрузки", self.page_downloads)):
            self.sidebar.addItem(name)
            self.pages.addWidget(build())
        self.sidebar.setCurrentRow(0)

    def open_section(self, name):
        items = self.sidebar.findItems(name, Qt.MatchFlag.MatchExactly)
        if items:
            self.sidebar.setCurrentItem(items[0])

    def showEvent(self, e):
        self.fill_off_sites()           # список мог измениться через кнопку-щит
        self.show_lists()
        self.fill_hidden()
        self.forget_edit.setPlainText("\n".join(self.s["forget_sites"]))
        super().showEvent(e)

    # --- помощники ---------------------------------------------------------

    def save(self, key, value):
        self.s[key] = value
        self.nova.settings.save()
        self.nova.apply_settings()

    def check(self, text, key):
        cb = QCheckBox(text)
        cb.setChecked(self.s[key])
        cb.toggled.connect(lambda v: self.save(key, v))
        return cb

    # --- разделы -------------------------------------------------------------

    def page_general(self):
        page, lay = section("Основные")
        form = QFormLayout()
        start = QComboBox()
        start.addItems(["Восстанавливать вкладки прошлого сеанса", "Открывать стартовую страницу"])
        start.setCurrentIndex(0 if self.s["restore_session"] else 1)
        start.currentIndexChanged.connect(lambda i: self.save("restore_session", i == 0))
        engine = QComboBox()
        engine.addItems(SEARCH_ENGINES)
        engine.setCurrentText(self.s["search"])
        engine.currentTextChanged.connect(lambda t: self.save("search", t))
        form.addRow("При запуске:", start)
        form.addRow("Поисковая система:", engine)
        lay.addLayout(form)
        lay.addWidget(self.check("Обычная рамка окна Windows вместо вкладок в заголовке "
                                 "(для новых окон)", "system_frame"))
        lay.addStretch(1)
        return page

    def page_memory(self):
        page, lay = section(
            "Память",
            "Фоновые вкладки сначала замораживаются: их скрипты останавливаются. Потом они "
            "выгружаются из памяти и загружаются заново, когда ты на них переключишься. "
            "Не усыпляются закреплённые вкладки и те, где играет звук, а вкладки "
            "с недописанным текстом не выгружаются.")
        form = QFormLayout()
        mode = QComboBox()
        for key, (name, *_) in memory.MODES.items():
            mode.addItem(name, key)
        mode.setCurrentIndex(mode.findData(self.s["memory_mode"]))
        form.addRow("Режим:", mode)
        rows = []
        for key, text in (("freeze_min", "Заморозить через (мин):"),
                          ("discard_min", "Выгрузить из памяти через (мин):")):
            sp = QSpinBox()
            sp.setRange(1, 24 * 60)
            sp.setValue(self.s[key])
            sp.valueChanged.connect(lambda v, k=key: self.save(k, v))
            form.addRow(text, sp)
            rows.append(sp)
        lay.addLayout(form)
        about = QLabel(objectName="hint")
        about.setWordWrap(True)
        lay.addWidget(about)

        def show(_=0):
            key = mode.currentData()
            for sp in rows:
                form.setRowVisible(sp, key == "custom")
            _, freeze, discard, live = memory.MODES[key]
            about.setText({
                "max": f"Заморозка через {freeze} мин, выгрузка через {discard} мин. В памяти остаётся "
                       f"не больше {live} недавних фоновых вкладок. Скрипты сайтов работают чуть "
                       "медленнее, зато занимают меньше памяти (это действует после перезапуска).",
                "balanced": f"Заморозка через {freeze} мин, выгрузка через {discard} мин.",
                "off": "Все открытые вкладки всегда остаются в памяти.",
            }.get(key, ""))

        def changed(_):
            self.save("memory_mode", mode.currentData())
            show()

        mode.currentIndexChanged.connect(changed)
        show()
        lay.addWidget(self.check(
            "Вкладки одного сайта в одном процессе (экономнее, действует после перезапуска)",
            "share_processes"))
        tm = QPushButton("Открыть диспетчер задач (Shift+Esc)")
        tm.clicked.connect(self.win.show_task_manager)
        lay.addWidget(tm, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        return page

    # --- внешний вид ---------------------------------------------------------

    def choice(self, key, options, parse=lambda x: x):
        """Выпадающий список, который сразу сохраняет выбор."""
        box = QComboBox()
        for value, name in options:
            box.addItem(name, value)
        box.setCurrentIndex(max(0, box.findData(self.s[key])))
        box.currentIndexChanged.connect(lambda _: self.save(key, box.currentData()))
        return box

    def page_look(self):
        inner, lay = section("Внешний вид")
        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards = QButtonGroup(self)
        names = ["auto", *themes.THEMES, "custom"]
        for n, name in enumerate(names):
            card = ThemeCard(name, self.s)
            card.setChecked(name == self.s["theme"])
            card.clicked.connect(lambda _=False, k=name: self.pick_theme(k))
            self.cards.addButton(card)
            grid.addWidget(card, n // 4, n % 4)
        grid.setColumnStretch(4, 1)
        lay.addLayout(grid)

        lay.addWidget(QLabel("Цвет акцента"))
        row = QHBoxLayout()
        row.setSpacing(6)
        self.swatches = QButtonGroup(self)
        for color, name in {"": "Как в теме", **themes.ACCENTS}.items():
            b = QToolButton(objectName="swatch")
            b.setCheckable(True)
            b.setToolTip(name)
            b.setText("" if color else "A")
            if color:
                b.setStyleSheet(f"#swatch {{ background: {color}; }}")
            b.setChecked(color == self.s["accent"])
            b.clicked.connect(lambda _=False, c=color: self.save("accent", c))
            self.swatches.addButton(b)
            row.addWidget(b)
        other = QPushButton("Другой…")
        other.clicked.connect(self.pick_accent)
        row.addSpacing(6)
        row.addWidget(other)
        row.addStretch(1)
        lay.addLayout(row)

        form = QFormLayout()
        form.addRow("Углы:", self.choice("corners", [(k, v[0]) for k, v in themes.CORNERS.items()]))
        form.addRow("Шрифт интерфейса:", self.choice("ui_font", [(k, v[0]) for k, v in themes.FONT_SIZES.items()]))
        form.addRow("Масштаб сайтов (для новых вкладок):", self.choice(
            "zoom", [(z, f"{z}%") for z in (80, 90, 100, 110, 125, 150, 175)]))
        lay.addLayout(form)
        lay.addWidget(self.check("Вертикальные вкладки: список слева от страницы", "vertical_tabs"))
        lay.addWidget(self.check("Компактные панели", "compact"))
        lay.addWidget(self.check("Плавные анимации", "animations"))
        lay.addWidget(self.check("Показывать панель быстрого доступа и закладок", "bookmarks_bar"))
        lay.addWidget(self.check("Тёмная тема для всех сайтов (принудительно)", "force_dark"))

        lay.addWidget(QLabel("Кнопки на панели"))
        row = QHBoxLayout()
        for key, name in (("shield", "Блокировщик"), ("reader", "Чтение"), ("pin", "Закрепить"),
                          ("star", "Закладка"), ("download", "Загрузки")):
            cb = QCheckBox(name)
            cb.setChecked(key not in self.s["hidden_buttons"])
            cb.toggled.connect(lambda on, k=key: self.save(
                "hidden_buttons", [x for x in self.s["hidden_buttons"] if x != k] + ([] if on else [k])))
            row.addWidget(cb)
        row.addStretch(1)
        lay.addLayout(row)

        lay.addWidget(QLabel("Стартовая страница"))
        row = QHBoxLayout()
        self.start_bg = self.choice("start_bg", [("theme", "Фон как в теме"), ("gradient", "Градиент"),
                                                 ("image", "Своя картинка")])
        self.start_bg.activated.connect(self.start_bg_picked)
        image = QPushButton("Выбрать картинку…")
        image.clicked.connect(self.pick_image)
        row.addWidget(self.start_bg)
        row.addWidget(image)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(self.check("Плитки сайтов", "start_tiles"))
        lay.addWidget(self.check("Часы", "start_clock"))
        lay.addStretch(1)
        page = QScrollArea()
        page.setWidgetResizable(True)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner.setObjectName("extlist")          # прозрачный фон
        page.setWidget(inner)
        return page

    def pick_theme(self, name):
        if name == "custom":
            color = QColorDialog.getColor(QColor(self.s["custom_color"]), self, "Цвет фона")
            if color.isValid():
                self.s["custom_color"] = color.name()
        self.save("theme", name)

    def pick_accent(self):
        color = QColorDialog.getColor(QColor(themes.look()["accent"]), self, "Цвет акцента")
        if color.isValid():
            self.swatches.setExclusive(False)       # цвет не из списка: снимаем отметку
            for b in self.swatches.buttons():
                b.setChecked(False)
            self.swatches.setExclusive(True)
            self.save("accent", color.name())

    def start_bg_picked(self, _):
        if self.s["start_bg"] == "image" and not (DATA / "background.jpg").exists():
            self.pick_image()

    def pick_image(self):
        path, _ = QFileDialog.getOpenFileName(self, "Картинка для стартовой страницы", "",
                                              "Картинки (*.jpg *.jpeg *.png *.webp *.bmp)")
        if path and not self.set_image(path):
            QMessageBox.warning(self, "Nova", "Не удалось открыть эту картинку.")
        if not (DATA / "background.jpg").exists():
            self.start_bg.setCurrentIndex(0)

    def set_image(self, path):
        """Сохраняем уменьшенную копию: огромная фотография заняла бы лишнюю память."""
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        size = reader.size()
        if size.isValid() and max(size.width(), size.height()) > 1920:
            reader.setScaledSize(size.scaled(1920, 1920, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull() or not image.save(str(DATA / "background.jpg"), "JPG", 88):
            return False
        self.start_bg.setCurrentIndex(self.start_bg.findData("image"))
        self.save("start_bg", "image")
        return True

    # --- реклама ---------------------------------------------------------------

    def page_ads(self):
        page, lay = section(
            "Реклама",
            "Nova не даёт страницам скачивать рекламу и прячет пустые места от неё. Если сайт "
            "из-за этого сломался, выключи блокировку для него: кнопка-щит рядом с адресной строкой.")
        blocker = self.nova.blocker
        lay.addWidget(self.check("Блокировать рекламу", "blocker"))
        lay.addWidget(self.check("Убирать рекламу внутри роликов: YouTube и плееры на других сайтах", "block_video_ads"))
        lay.addWidget(self.check("Закрывать рекламные вкладки, которые сайты открывают по щелчку", "block_popups"))
        trackers = self.check("Блокировать счётчики и слежку", "block_trackers")
        trackers.toggled.connect(lambda _: self.rebuild_lists())
        lay.addWidget(trackers)
        notices = self.check("Прятать окна «Мы используем cookies»", "block_cookie_notices")
        notices.toggled.connect(lambda _: self.rebuild_lists())
        lay.addWidget(notices)
        row = QHBoxLayout()
        self.lists_label = QLabel(objectName="hint")
        self.lists_label.setWordWrap(True)
        update = QPushButton("Обновить списки")
        update.clicked.connect(blocker.lists.download)
        row.addWidget(self.lists_label, 1)
        row.addWidget(update)
        lay.addLayout(row)
        blocker.lists.status.connect(self.lists_label.setText)
        self.show_lists()

        lay.addWidget(QLabel("Сайты без блокировки (по одному в строке)"))
        self.off_edit = QPlainTextEdit()
        self.off_edit.setMaximumHeight(70)
        lay.addWidget(self.off_edit)
        lay.addWidget(QLabel("Свои правила (формат как в uBlock и AdGuard)"))
        self.rules_edit = QPlainTextEdit(placeholderText="||ads.example.com^\nexample.com##.banner")
        if MY_RULES.exists():
            self.rules_edit.setPlainText(MY_RULES.read_text("utf-8"))
        lay.addWidget(self.rules_edit, 1)
        apply = QPushButton("Сохранить")
        apply.clicked.connect(self.save_rules)
        lay.addWidget(apply, alignment=Qt.AlignmentFlag.AlignLeft)
        self.fill_off_sites()
        lay.addWidget(QLabel("Элементы, которые ты скрыл на сайтах"))
        self.hidden_list = QListWidget()
        self.hidden_list.setMaximumHeight(90)
        lay.addWidget(self.hidden_list)
        back = QPushButton("Вернуть выбранный")
        back.clicked.connect(self.unhide)
        lay.addWidget(back, alignment=Qt.AlignmentFlag.AlignLeft)
        self.fill_hidden()
        return page

    def fill_hidden(self):
        self.hidden_list.clear()
        for site, rules in sorted(self.nova.privacy.hidden.data.items()):
            for rule in rules:
                item = QListWidgetItem(f"{site}   {rule}")
                item.setData(Qt.ItemDataRole.UserRole, [site, rule])
                self.hidden_list.addItem(item)

    def unhide(self):
        item = self.hidden_list.currentItem()
        if item is not None:
            self.nova.privacy.unhide(*item.data(Qt.ItemDataRole.UserRole))
            self.fill_hidden()

    def fill_off_sites(self):
        self.off_edit.setPlainText("\n".join(self.s["adblock_off"]))

    def show_lists(self):
        age = self.nova.blocker.lists.age_days()
        if blocker_missing():
            text = "Не установлена библиотека adblock (py -m pip install adblock): работает только короткий список."
        elif age is None:
            text = "Списки фильтров ещё не скачаны."
        else:
            text = "Списки: " + ", ".join(LISTS[n][0].split(":")[0] for n in self.nova.blocker.lists.names()) + \
                   (". Обновлены сегодня." if age < 1 else f". Обновлены {int(age)} дн. назад.")
        self.lists_label.setText(text)

    def rebuild_lists(self):
        lists = self.nova.blocker.lists
        lists.download() if lists.age_days() is None else lists.build()

    def save_rules(self):
        sites = [host_key(x if "://" in x else "https://" + x)
                 for x in self.off_edit.toPlainText().split()]
        self.save("adblock_off", sorted({x for x in sites if x}))
        self.fill_off_sites()
        MY_RULES.parent.mkdir(parents=True, exist_ok=True)
        MY_RULES.write_text(self.rules_edit.toPlainText(), "utf-8")
        self.rebuild_lists()

    def page_privacy(self):
        page, lay = section("Конфиденциальность")
        for text, key in (
                ("Убирать из ссылок метки слежки (utm_source, fbclid, yclid…)", "clean_links"),
                ("Сначала открывать защищённую версию сайта (https)", "https_first"),
                ("Просить сайты не продавать мои данные (Global Privacy Control)", "gpc"),
                ("Не показывать сайтам адрес компьютера в домашней сети", "hide_local_ip"),
                ("Блокировать cookies чужих сайтов (может сломать вход через Google и похожий)",
                 "block_foreign_cookies"),
                ("Мешать узнавать компьютер по его параметрам (может мешать редакторам картинок и проверкам «я не робот»)",
                 "fingerprint"),
                ("Открывать все статьи сразу в режиме чтения", "auto_reader")):
            lay.addWidget(self.check(text, key))
        lay.addWidget(QLabel("Забывать эти сайты, когда закрыта их последняя вкладка (по одному в строке)"))
        self.forget_edit = QPlainTextEdit(placeholderText="example.com")
        self.forget_edit.setMaximumHeight(70)
        lay.addWidget(self.forget_edit)
        keep = QPushButton("Сохранить список")
        keep.clicked.connect(self.save_forget)
        lay.addWidget(keep, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(QLabel("Очистить данные браузера:"))
        self.clear_history = QCheckBox("История посещений")
        self.clear_cookies = QCheckBox("Cookies и данные сайтов (выйдешь из аккаунтов)")
        self.clear_cache = QCheckBox("Кэш (картинки и файлы сайтов)")
        self.clear_history.setChecked(True)
        self.clear_cache.setChecked(True)
        for cb in (self.clear_history, self.clear_cookies, self.clear_cache):
            lay.addWidget(cb)
        btn = QPushButton("Очистить")
        btn.clicked.connect(self.clear_data)
        lay.addWidget(btn, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        return page

    def save_forget(self):
        from privacy import base_domain
        hosts = [host_key(x if "://" in x else "https://" + x) for x in self.forget_edit.toPlainText().split()]
        self.save("forget_sites", sorted({base_domain(h) for h in hosts if h}))
        self.forget_edit.setPlainText("\n".join(self.s["forget_sites"]))

    # --- контейнеры ------------------------------------------------------------

    def page_containers(self):
        page, lay = section(
            "Контейнеры",
            "У каждого контейнера свои cookies, поэтому в соседних вкладках можно войти в один сайт "
            "под разными аккаунтами. Открыть: правая кнопка по вкладке → «Открыть в контейнере». "
            "Расширения в контейнерах не работают.")
        self.box_list = QListWidget()
        lay.addWidget(self.box_list, 1)
        row = QHBoxLayout()
        for text, slot in (("Добавить…", self.add_box), ("Переименовать…", self.rename_box),
                           ("Цвет…", self.color_box), ("Удалить…", self.remove_box)):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, f=slot: f())
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self.fill_boxes()
        return page

    def fill_boxes(self, row=0):
        self.box_list.clear()
        for c in self.s["containers"]:
            self.box_list.addItem(QListWidgetItem(color_icon(c["color"]), c["name"]))
        self.box_list.setCurrentRow(row)

    def picked_box(self):
        i = self.box_list.currentRow()
        return self.s["containers"][i] if 0 <= i < len(self.s["containers"]) else None

    def save_boxes(self):
        self.save("containers", self.s["containers"])
        self.fill_boxes(self.box_list.currentRow())

    def add_box(self):
        name, ok = QInputDialog.getText(self, "Новый контейнер", "Имя:")
        if ok and name.strip():
            used = [c["color"] for c in self.s["containers"]]
            color = min(themes.ACCENTS, key=used.count)
            self.s["containers"].append({"id": uuid.uuid4().hex, "name": name.strip()[:40], "color": color})
            self.save_boxes()

    def rename_box(self):
        box = self.picked_box()
        if box:
            name, ok = QInputDialog.getText(self, "Имя контейнера", "Имя:", text=box["name"])
            if ok and name.strip():
                box["name"] = name.strip()[:40]
                self.save_boxes()

    def color_box(self):
        box = self.picked_box()
        if box:
            color = QColorDialog.getColor(QColor(box["color"]), self, "Цвет контейнера")
            if color.isValid():
                box["color"] = color.name()
                self.save_boxes()

    def remove_box(self):
        box = self.picked_box()
        if box is None or QMessageBox.question(
                self, "Nova", f"Удалить контейнер «{box['name']}»? Его вкладки закроются, "
                              "а входы на сайты в нём пропадут.") != QMessageBox.StandardButton.Yes:
            return
        for w in list(self.nova.windows):
            for v in [v for v in w.all_views() if v.container == box["id"]]:
                if len(w.all_views()) == 1:
                    w.add_tab(background=True)
                w.close_view(v)
        self.s["containers"].remove(box)
        self.s["containers_trash"].append(box["id"])    # папку сотрём при следующем запуске
        self.save_boxes()

    def clear_data(self):
        for p in self.nova.profiles():
            self.clear_profile(p)
        QMessageBox.information(self, "Nova", "Готово.")

    def clear_profile(self, p):
        if self.clear_history.isChecked():
            self.nova.history.data.clear()
            self.nova.history.save()
            p.clearAllVisitedLinks()
        if self.clear_cookies.isChecked():
            p.cookieStore().deleteAllCookies()
        if self.clear_cache.isChecked():
            p.clearHttpCache()

    def page_permissions(self):
        page, lay = section(
            "Разрешения сайтов",
            "Здесь видно, каким сайтам ты разрешил или запретил камеру, микрофон, "
            "уведомления и т.д. После сброса сайт спросит снова.")
        self.perm_table = QTableWidget(0, 3)
        self.perm_table.setHorizontalHeaderLabels(["Сайт", "Что", "Решение"])
        self.perm_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.perm_table.verticalHeader().hide()
        self.perm_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.perm_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.perm_table.setShowGrid(False)
        reset = QPushButton("Сбросить выбранное")
        reset.clicked.connect(self.reset_permission)
        lay.addWidget(self.perm_table, 1)
        lay.addWidget(reset, alignment=Qt.AlignmentFlag.AlignLeft)
        self.fill_permissions()
        return page

    def fill_permissions(self):
        self.perms = [p for p in self.nova.profile.listAllPermissions()
                      if p.state() in (QWebEnginePermission.State.Granted,
                                       QWebEnginePermission.State.Denied)]
        self.perm_table.setRowCount(len(self.perms))
        for r, p in enumerate(self.perms):
            granted = p.state() == QWebEnginePermission.State.Granted
            cells = [p.origin().host() or p.origin().toString(),
                     PERMISSION_NAMES.get(p.permissionType().name, p.permissionType().name),
                     "разрешено" if granted else "запрещено"]
            for c, text in enumerate(cells):
                self.perm_table.setItem(r, c, QTableWidgetItem(text))

    def reset_permission(self):
        r = self.perm_table.currentRow()
        if 0 <= r < len(self.perms):
            self.perms[r].reset()
            self.fill_permissions()

    def page_passwords(self):
        page, lay = section(
            "Пароли",
            "Когда ты входишь на сайт, Nova предложит сохранить пароль. На странице входа "
            "появится кнопка 🔑: по ней логин и пароль подставятся в форму. "
            "В приватных окнах пароли не сохраняются.")
        lay.addWidget(self.check("Предлагать сохранять пароли", "passwords"))
        btn = QPushButton("Открыть менеджер паролей")
        btn.clicked.connect(self.win.show_passwords)
        lay.addWidget(btn, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        return page

    def page_downloads(self):
        page, lay = section("Загрузки")
        row = QHBoxLayout()
        self.dir_label = QLabel(default_dir(self.s))
        change = QPushButton("Изменить…")
        change.clicked.connect(self.choose_dir)
        row.addWidget(QLabel("Папка:"))
        row.addWidget(self.dir_label, 1)
        row.addWidget(change)
        lay.addLayout(row)
        lay.addWidget(self.check("Всегда спрашивать, куда сохранять файл", "ask_download"))
        btn = QPushButton("Открыть панель загрузок (Ctrl+J)")
        btn.clicked.connect(self.win.show_downloads)
        lay.addWidget(btn, alignment=Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        return page

    def choose_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Папка для загрузок", default_dir(self.s))
        if d:
            self.save("download_dir", d)
            self.dir_label.setText(d)
