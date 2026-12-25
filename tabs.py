"""Вкладки: сама полоса, закрепление, группы и меню по правому щелчку.

TabBar       — виджет полосы вкладок: размеры, крестики, цветные линии групп.
TabActions   — действия с вкладками. Это «примесь»: MainWindow наследует её,
               поэтому все методы вызываются как обычные методы окна.

Порядок вкладок всегда такой: сначала закреплённые, а вкладки одной группы
стоят подряд. За этим следит apply_order(). У свёрнутой группы видна только
первая вкладка, и та показывает лишь цветную метку с именем группы.
"""

import uuid

from PyQt6.QtCore import QEasingCurve, QPoint, QRectF, QSize, Qt, QTimer, QVariantAnimation, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QTabBar, QToolButton

import memory
from common import elide, round_menu
from PyQt6.QtWebEngineCore import QWebEnginePage

LS = QWebEnginePage.LifecycleState
LEFT, RIGHT = QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide
PINNED_WIDTH = 40
MIN_WIDTH, WIDTH, MAX_WIDTH = 100, 169, 249      # когда вкладок много, они сжимаются до MIN_WIDTH

GROW_MS = 220           # за сколько вырастает новая вкладка

GROUP_COLORS = {
    "#6ea8ff": "Синий", "#5fd38d": "Зелёный", "#f2c14e": "Жёлтый", "#ff8a5c": "Оранжевый",
    "#ff6b81": "Красный", "#f28ad5": "Розовый", "#b794ff": "Фиолетовый", "#9aa0aa": "Серый",
}


def color_icon(color):
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(5, 5, 22, 22)
    p.end()
    return QIcon(pix)


class TabBar(QTabBar):
    """Полоса вкладок. Крестик виден только у текущей вкладки и у той, что под
    мышкой. Про закрепление и группы узнаём из tabData (его заполняет окно)."""
    middleClicked = pyqtSignal(int)
    dropped = pyqtSignal()              # вкладку перетащили и отпустили
    grew = pyqtSignal()                 # очередной кадр анимации новой вкладки

    def __init__(self):
        super().__init__()
        self.hovered = -1
        self.dragged = False
        self.animate = True
        self.growing = {}               # ключ вкладки -> насколько она выросла, от 0 до 1
        self.colors = (QColor(), QColor())      # фон обычной и текущей вкладки, ставит окно
        self.close_icon = QIcon()       # цвет зависит от темы, иконку ставит окно
        self.setMouseTracking(True)
        self.currentChanged.connect(lambda _: self.refresh_close())
        self.tabMoved.connect(self.on_moved)

    def info(self, i):
        return self.tabData(i) or {}

    # --- анимация новой вкладки ----------------------------------------------

    def grow(self, key):
        """Новая вкладка вырастает из нуля. Вызывать до того, как она появится в полосе."""
        if not self.animate:
            return
        self.growing[key] = 0.0
        anim = QVariantAnimation(self, startValue=0.0, endValue=1.0, duration=GROW_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)     # быстро начинает, мягко тормозит
        anim.valueChanged.connect(lambda t: self.on_grow(key, t))
        anim.finished.connect(lambda: self.on_grown(key))
        # Создание страницы ненадолго занимает программу. Начинаем после него,
        # иначе первые кадры пропали бы и вкладка появилась рывком.
        QTimer.singleShot(0, lambda: anim.start(QVariantAnimation.DeletionPolicy.DeleteWhenStopped))

    def on_grow(self, key, t):
        if key in self.growing:
            self.growing[key] = t
            self.relayout(key)

    def on_grown(self, key):
        self.growing.pop(key, None)
        self.relayout(key)
        self.refresh_close()

    def relayout(self, key):
        for i in range(self.count()):
            if self.info(i).get("key") == key:
                self.setTabText(i, self.tabText(i))     # так Qt заново спрашивает ширину вкладок
        self.grew.emit()

    def tabSizeHint(self, i):
        size = self.full_size(i)
        t = self.growing.get(self.info(i).get("key"), 1)
        if t < 1:
            size.setWidth(max(1, round(size.width() * t)))
        return size

    def full_size(self, i):
        size = super().tabSizeHint(i)
        d = self.info(i)
        chip = self.tabButton(i, LEFT)
        if d.get("pinned"):
            size.setWidth(PINNED_WIDTH)
            return size
        chip_w = chip.sizeHint().width() if chip is not None else 0
        if d.get("folded"):
            size.setWidth(chip_w + 20)
        else:
            size.setWidth(max(WIDTH, min(size.width() - chip_w, MAX_WIDTH)) + chip_w)
        return size

    def minimumTabSizeHint(self, i):
        d = self.info(i)
        if d.get("pinned") or d.get("folded") or d.get("key") in self.growing:
            return self.tabSizeHint(i)
        chip = self.tabButton(i, LEFT)
        return QSize(MIN_WIDTH + (chip.sizeHint().width() if chip is not None else 0), self.tabSizeHint(i).height())

    def initStyleOption(self, option, i):
        """Qt ставит текст вкладки по центру. Прижимаем влево: дополняем пробелами
        до ширины вкладки (только при рисовании, сам текст не меняется)."""
        super().initStyleOption(option, i)
        if option.text and option.rect.width() > 0:
            room = option.rect.width() - 18 - 22
            for side in (LEFT, RIGHT):
                b = self.tabButton(i, side)
                room -= b.width() + 6 if b is not None else 0
            fm = self.fontMetrics()
            gap = room - fm.horizontalAdvance(option.text.replace("&&", "&"))
            if gap > 0:
                option.text += "\u00a0" * (gap // max(1, fm.horizontalAdvance("\u00a0")))

    def paintEvent(self, e):
        super().paintEvent(e)
        p = QPainter(self)              # цветная линия под вкладками группы
        for i in range(self.count()):
            d = self.info(i)
            t = self.growing.get(d.get("key"), 1)
            if t < 1:                   # название и иконка проступают из фона вкладки
                veil = QColor(self.colors[i == self.currentIndex()])
                veil.setAlphaF(1 - t * t)
                p.fillRect(self.tabRect(i).adjusted(8, 6, -8, -4), veil)
            if d.get("color") and self.isTabVisible(i):
                r = QRectF(self.tabRect(i))
                p.fillRect(QRectF(r.left() + 4, r.bottom() - 2, r.width() - 8, 2), QColor(d["color"]))
            if d.get("box") and self.isTabVisible(i) and not d.get("folded"):    # точка контейнера
                r, chip = self.tabRect(i), self.tabButton(i, LEFT)
                x = r.left() + 23 + (chip.width() + 4 if chip is not None else 0)
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(d["box"]))
                p.drawEllipse(QRectF(x, r.center().y() + 2, 7, 7))

    def refresh_close(self):
        for i in range(self.count()):
            b = self.tabButton(i, RIGHT)
            if b is not None:
                show = (i == self.currentIndex() or i == self.hovered) and self.info(i).get("key") not in self.growing
                # кнопку не прячем (иначе вкладки «прыгают»), а делаем пустой
                b.setIcon(self.close_icon if show else QIcon())
                b.setEnabled(show)

    def on_moved(self, *_):
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            self.dragged = True

    def mouseMoveEvent(self, e):
        i = self.tabAt(e.position().toPoint())
        if i != self.hovered:
            self.hovered = i
            self.refresh_close()
        super().mouseMoveEvent(e)

    def leaveEvent(self, e):
        self.hovered = -1
        self.refresh_close()
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.MiddleButton:
            i = self.tabAt(e.position().toPoint())
            if i >= 0:
                self.middleClicked.emit(i)
                return
        super().mouseReleaseEvent(e)
        if self.dragged and e.button() == Qt.MouseButton.LeftButton:
            self.dragged = False
            QTimer.singleShot(300, self.dropped.emit)   # ждём конца анимации Qt


class TabActions:
    # --- порядок и вид вкладок ---------------------------------------------

    def is_folded(self, view):
        g = self.groups.get(view.group)
        return g is not None and g["collapsed"]

    def members(self, gid):
        return [v for v in self.views() if v.group == gid]

    def apply_order(self, order=None):
        """Расставить вкладки: закреплённые впереди, группы — подряд."""
        views = order or self.views()
        result = [v for v in views if v.pinned]
        for v in views:
            if v in result:
                continue
            result += [m for m in views if m.group == v.group] if v.group else [v]
        for target, v in enumerate(result):
            now = self.stack.indexOf(v)
            if now != target:
                self.tabbar.moveTab(now, target)        # стек обновит on_tab_moved
        self.refresh_tabs()

    def refresh_tabs(self):
        """Пересчитать, какие вкладки видны и у каких есть метка группы."""
        seen = set()
        for i, v in enumerate(self.views()):
            g = self.groups.get(v.group)
            first = g is not None and v.group not in seen
            seen.add(v.group)
            folded = g is not None and g["collapsed"]
            self.tabbar.setTabData(i, {"pinned": v.pinned, "color": g["color"] if g else "",
                                       "folded": folded, "box": self.box_color(v), "key": id(v)})
            self.set_chip(i, v.group if first else None)
            self.set_close_button(i, not v.pinned and not folded)
            self.update_tab(v)
            self.tabbar.setTabVisible(i, first or not folded)
        self.groups = {k: g for k, g in self.groups.items() if k in seen}   # пустые группы убираем
        self.tabbar.refresh_close()
        self.vtabs.schedule()

    def box_color(self, view):
        box = self.nova.privacy.container(view.container)
        return box["color"] if box else ""

    def tab_label(self, view):
        """Название вкладки со значком звука."""
        page = view.page()
        mark = "🔇 " if page.isAudioMuted() else "🔊 " if page.recentlyAudible() else ""
        return mark + self.tab_title(view)

    def update_tab(self, view):
        """Текст, иконка и подсказка одной вкладки."""
        i = self.stack.indexOf(view)
        if view is self.side.view:
            self.side.refresh()
        if i < 0 or i >= self.tabbar.count():
            return
        text = self.tab_label(view)
        if view.pinned or self.is_folded(view):
            text = ""
        self.tabbar.setTabText(i, text.replace("&", "&&"))   # одиночный & Qt считает подчёркиванием
        self.update_tab_icon(view)
        self.on_lifecycle(view)

    def set_close_button(self, i, on):
        old = self.tabbar.tabButton(i, RIGHT)
        if on and old is None:
            b = QToolButton(objectName="tabclose")
            b.setIconSize(QSize(16, 16))
            b.setAutoRaise(True)
            b.clicked.connect(lambda _=False: self.close_tab(self.tab_of_button(b)))
            self.tabbar.setTabButton(i, RIGHT, b)
        elif not on and old is not None:
            self.tabbar.setTabButton(i, RIGHT, None)
            old.deleteLater()

    def set_chip(self, i, gid):
        """Метка группы — кнопка слева на первой вкладке группы."""
        old = self.tabbar.tabButton(i, LEFT)
        if gid is None:
            if old is not None:
                self.tabbar.setTabButton(i, LEFT, None)
                old.deleteLater()
            return
        chip = old
        if chip is None:
            chip = QToolButton(objectName="groupchip")
            chip.clicked.connect(lambda _=False: self.toggle_group(chip.property("gid")))
            chip.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            chip.customContextMenuRequested.connect(
                lambda pos: self.group_menu(chip.property("gid"), chip.mapToGlobal(pos)))
        g = self.groups[gid]
        n = len(self.members(gid))
        chip.setProperty("gid", gid)
        name = elide(g["name"], 18)
        text = (f"{name} · {n}" if name else str(n)) if g["collapsed"] else (name or " ")
        chip.setText(text.replace("&", "&&"))
        chip.setToolTip(f"Группа «{g['name'] or 'без имени'}», вкладок: {n}\n"
                        f"Щелчок — {'развернуть' if g['collapsed'] else 'свернуть'}, правая кнопка — меню")
        chip.setStyleSheet(
            f"QToolButton {{ background: {g['color']}; color: #14151a; border-radius: 6px; font-size: 8.5pt;"
            " font-weight: 600; padding: 0 7px; margin: 0; min-width: 4px; min-height: 20px; max-height: 20px; }")
        chip.ensurePolished()
        chip.setFixedSize(chip.sizeHint())
        if chip is not old:             # назначить ту же кнопку повторно нельзя: Qt её спрячет
            self.tabbar.setTabButton(i, LEFT, chip)

    def on_tab_dropped(self, view=None):
        """После перетаскивания решаем, вошла ли вкладка в группу или вышла из неё."""
        view = view or self.tab_view()
        views = self.views()
        i = views.index(view)
        left = views[i - 1].group if i > 0 else None
        right = views[i + 1].group if i + 1 < len(views) else None
        if not view.pinned:
            if left and left == right and not self.groups[left]["collapsed"]:
                view.group = left
            elif view.group and view.group not in (left, right) and len(self.members(view.group)) > 1:
                view.group = None
        self.apply_order()

    # --- закрепление --------------------------------------------------------

    def set_tab_pinned(self, view, on):
        view.pinned = on
        view.group = None
        self.apply_order()

    # --- группы -------------------------------------------------------------

    def new_group(self, view, name=None):
        if name is None:
            name, ok = QInputDialog.getText(self, "Новая группа", "Имя группы (можно оставить пустым):")
            if not ok or self.stack.indexOf(view) < 0:
                return None
        used = [g["color"] for g in self.groups.values()]
        color = min(GROUP_COLORS, key=used.count)       # наименее занятый цвет
        gid = uuid.uuid4().hex
        self.groups[gid] = {"name": name.strip(), "color": color, "collapsed": False}
        view.pinned, view.group = False, gid
        self.apply_order()
        return gid

    def add_to_group(self, view, gid):
        order = [v for v in self.views() if v is not view]
        last = max(i for i, v in enumerate(order) if v.group == gid)
        order.insert(last + 1, view)
        view.pinned, view.group = False, gid
        if view is self.tab_view():
            self.groups[gid]["collapsed"] = False
        self.apply_order(order)

    def leave_group(self, view):
        order = [v for v in self.views() if v is not view]
        last = max((i for i, v in enumerate(order) if v.group == view.group), default=None)
        order.insert(self.stack.indexOf(view) if last is None else last + 1, view)
        view.group = None
        self.apply_order(order)

    def toggle_group(self, gid):
        g = self.groups.get(gid)
        if g is None:
            return
        if not g["collapsed"] and self.tab_view().group == gid:
            # Открытую вкладку прятать нельзя: сначала переходим на соседнюю
            here = self.tabbar.currentIndex()
            others = [i for i, v in enumerate(self.views()) if v.group != gid and not self.is_folded(v)]
            if others:
                self.tabbar.setCurrentIndex(min(others, key=lambda i: abs(i - here)))
            else:
                self.add_tab()
        g["collapsed"] = not g["collapsed"]
        self.refresh_tabs()

    def ungroup(self, gid):
        for v in self.members(gid):
            v.group = None
        self.refresh_tabs()

    def rename_group(self, gid):
        name, ok = QInputDialog.getText(self, "Имя группы", "Имя группы:", text=self.groups[gid]["name"])
        if ok and gid in self.groups:
            self.groups[gid]["name"] = name.strip()
            self.refresh_tabs()

    def set_group_color(self, gid, color):
        self.groups[gid]["color"] = color
        self.refresh_tabs()

    def group_menu(self, gid, pos):
        if gid not in self.groups:
            return
        g = self.groups[gid]
        menu = round_menu(QMenu(self))

        def add(text, slot):
            menu.addAction(text).triggered.connect(lambda _=False: slot())

        add("Развернуть" if g["collapsed"] else "Свернуть", lambda: self.toggle_group(gid))
        add("Новая вкладка в группе", lambda: self.add_to_group(self.add_tab(), gid))
        add("Переименовать…", lambda: self.rename_group(gid))
        colors = round_menu(menu.addMenu("Цвет"))
        for color, name in GROUP_COLORS.items():
            a = colors.addAction(color_icon(color), name)
            a.triggered.connect(lambda _=False, c=color: self.set_group_color(gid, c))
        menu.addSeparator()
        add("Переместить группу в новое окно", lambda: self.move_to_window(self.members(gid)))
        add("Разгруппировать", lambda: self.ungroup(gid))
        add("Закрыть группу", lambda: self.close_views(self.members(gid)))
        menu.exec(pos)

    # --- остальные действия ---------------------------------------------------

    def close_views(self, views):
        for v in views:
            self.close_tab(self.stack.indexOf(v))

    def duplicate_tab(self, view):
        return self.add_tab(view.reader_source or view.effective_url(), after=view, container=view.container)

    def open_in_container(self, view, ident):
        return self.add_tab(view.reader_source or view.effective_url(), after=view, container=ident)

    def reload_tab(self, view):
        if view.pending_url is not None:        # ещё не загружалась: загрузим сейчас
            url, view.pending_url = view.pending_url, None
            view.setUrl(url)
        else:
            view.reload()

    def move_to_window(self, views, target=None):
        """Перенести вкладки в другое окно, не перезагружая: видео и формы сохранятся."""
        groups = {gid: dict(g) for gid, g in self.groups.items()}
        if target is None:
            target = self.nova.new_window(tabs=[], private=self.private)
            target.move(self.pos() + QPoint(40, 40))
        whole = {gid for gid in groups if all(v in views for v in self.members(gid))}
        for v in views:
            self.detach_tab(v)
            if v.group in whole:                # группа переезжает целиком
                target.groups.setdefault(v.group, groups[v.group])
            else:
                v.group = None
            target.attach_tab(v, target.tabbar.count())
        target.apply_order()
        target.tabbar.setCurrentIndex(target.stack.indexOf(views[0]))
        target.raise_()
        target.activateWindow()
        if self.tabbar.count() == 0:
            self.close()

    def bookmark_all(self):
        have = {b["url"] for b in self.nova.bookmarks.data}
        added = 0
        for v in self.views():
            url = v.effective_url()
            if url.scheme() in ("http", "https") and url.toString() not in have:
                have.add(url.toString())
                self.nova.bookmarks.data.append({"title": self.tab_title(v), "url": url.toString()})
                added += 1
        self.nova.bookmarks_changed()
        self.show_status(f"Добавлено закладок: {added}", 2500)

    def tab_menu_at(self, pos):
        i = self.tabbar.tabAt(pos)
        gpos = self.tabbar.mapToGlobal(pos)
        if i >= 0 and self.is_folded(self.stack.widget(i)):
            self.group_menu(self.stack.widget(i).group, gpos)
        else:
            self.build_tab_menu(self.stack.widget(i) if i >= 0 else None).exec(gpos)

    def build_tab_menu(self, view):
        """Меню вкладки. view=None — щёлкнули по пустому месту."""
        menu = round_menu(QMenu(self))

        def add(text, slot, enabled=True, to=menu):
            a = to.addAction(text)
            a.setEnabled(enabled)
            # отложенно: сначала закрывается меню, потом меняются вкладки
            a.triggered.connect(lambda _=False: QTimer.singleShot(0, slot))
            return a

        if view is None:
            add("Новая вкладка", self.new_tab)
            add("Вернуть закрытую вкладку", self.reopen_tab, bool(self.closed_tabs))
            add("Добавить все вкладки в закладки", self.bookmark_all)
            return menu

        views = self.views()
        i = views.index(view)
        url = view.effective_url()
        is_web = url.scheme() in ("http", "https")
        muted = view.page().isAudioMuted()
        free = [v for v in views if not v.pinned]

        add("Новая вкладка справа", lambda: (self.add_tab(after=view), self.focus_address()))
        menu.addSeparator()
        add("Обновить", lambda: self.reload_tab(view))
        add("Дублировать", lambda: self.duplicate_tab(view))
        add("Открепить вкладку" if view.pinned else "Закрепить вкладку",
            lambda: self.set_tab_pinned(view, not view.pinned))
        add("Открыть рядом (два сайта)", lambda: self.open_side(view))
        if not self.private:
            sub = round_menu(menu.addMenu("Открыть в контейнере"))
            if view.container:
                add("Без контейнера", lambda: self.open_in_container(view, ""), to=sub)
            for c in self.nova.settings.data["containers"]:
                if c["id"] != view.container:
                    a = add(c["name"], lambda i=c["id"]: self.open_in_container(view, i), to=sub)
                    a.setIcon(color_icon(c["color"]))
        add("Включить звук" if muted else "Выключить звук", lambda: view.page().setAudioMuted(not muted))
        add("Усыпить (освободить память)", lambda: memory.set_lifecycle(view, LS.Discarded),
            view is not self.tab_view() and view.pending_url is None
            and view.page().lifecycleState() != LS.Discarded)
        menu.addSeparator()
        sub = round_menu(menu.addMenu("Добавить в группу"))
        add("Новая группа…", lambda: self.new_group(view), to=sub)
        others = [(gid, g) for gid, g in self.groups.items() if gid != view.group]
        if others:
            sub.addSeparator()
        for gid, g in others:
            a = add(elide(g["name"], 30) or "Без имени", lambda gid=gid: self.add_to_group(view, gid), to=sub)
            a.setIcon(color_icon(g["color"]))
        if view.group:
            add("Убрать из группы", lambda: self.leave_group(view))
        windows = [w for w in self.nova.windows if w is not self and w.private == self.private]
        if windows:
            sub = round_menu(menu.addMenu("Переместить в окно"))
            add("Новое окно", lambda: self.move_to_window([view]), len(views) > 1, to=sub)
            for w in windows:
                add(elide(w.tab_title(w.current()), 40), lambda w=w: self.move_to_window([view], w), to=sub)
        else:
            add("Переместить в новое окно", lambda: self.move_to_window([view]), len(views) > 1)
        menu.addSeparator()
        if is_web:
            on = self.nova.is_site_pinned(url.toString())
            add("Убрать сайт с панели быстрого доступа" if on else "Закрепить сайт на панели быстрого доступа",
                lambda: self.toggle_site_pin(view))
            add("Копировать чистую ссылку", lambda: self.copy_link(url))
        add("Добавить все вкладки в закладки", self.bookmark_all)
        menu.addSeparator()
        add("Закрыть", lambda: self.close_tab(self.stack.indexOf(view)))
        # Закреплённые вкладки массовое закрытие не трогает, как и в Chrome
        for text, chosen in (("Закрыть другие вкладки", [v for v in free if v is not view]),
                             ("Закрыть вкладки справа", [v for v in free if views.index(v) > i]),
                             ("Закрыть вкладки слева", [v for v in free if views.index(v) < i])):
            add(text, lambda c=chosen: self.close_views(c), bool(chosen))
        add("Вернуть закрытую вкладку", self.reopen_tab, bool(self.closed_tabs))
        return menu
