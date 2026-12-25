"""Панели окна: вертикальные вкладки, второй сайт рядом и поиск по вкладкам.

Вертикальный список ничего сам не хранит: он только показывает те же вкладки,
что и обычная полоса, и вызывает те же действия окна. Поэтому группы,
закрепление и сон вкладок работают в нём сразу.
"""

from PyQt6.QtCore import QRect, QRectF, QSize, Qt, QTimer
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QStyle, QStyledItemDelegate, QVBoxLayout, QWidget,
)
from PyQt6.QtWebEngineCore import QWebEnginePage

LS = QWebEnginePage.LifecycleState
WIDE, NARROW = 220, 52


class TabRow(QStyledItemDelegate):
    """Рисует одну строку вертикального списка."""

    def sizeHint(self, option, index):
        tabs = self.parent()
        height = 28 if tabs.win.look["compact"] else 34
        return QSize(10, max(1, round(height * tabs.grown(index.row()))))

    def paint(self, p, option, index):
        tabs = self.parent()
        if index.row() >= len(tabs.rows):
            return
        kind, obj = tabs.rows[index.row()]
        win, c, r = tabs.win, tabs.win.look, option.rect.adjusted(6, 1, -6, -1)
        radius = 8 * c["corner"]
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        p.save()
        shown = tabs.grown(index.row())     # новая вкладка: 0 -> 1
        p.setOpacity(shown)
        p.translate(-14 * (1 - shown), 0)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        flags = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        if kind == "group":
            g = win.groups[obj]
            p.setBrush(QColor(g["color"]))
            chip = r.adjusted(0, 5, 0, -5) if not tabs.narrow else r.adjusted(6, 6, -6, -6)
            p.drawRoundedRect(QRectF(chip), 6, 6)
            p.setPen(QColor("#14151a"))
            n = len(win.members(obj))
            text = str(n) if tabs.narrow else f"{'▸' if g['collapsed'] else '▾'}  {g['name'] or 'Группа'} · {n}"
            p.drawText(chip.adjusted(0 if tabs.narrow else 10, 0, -4, 0),
                       Qt.AlignmentFlag.AlignCenter if tabs.narrow else flags,
                       p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, chip.width() - 14))
            p.restore()
            return
        view = obj
        current = view is win.tab_view()
        if current or hover:
            p.setBrush(QColor(c["panel"] if current else c["tab_hover"]))
            p.drawRoundedRect(QRectF(r), radius, radius)
        g = win.groups.get(view.group)
        if g:
            p.setBrush(QColor(g["color"]))
            p.drawRoundedRect(QRectF(r.left(), r.top() + 6, 3, r.height() - 12), 1.5, 1.5)
        asleep = view.pending_url is None and view.page().lifecycleState() != LS.Active
        x = r.center().x() - 7 if tabs.narrow else r.left() + 12
        icon = QRect(x, r.center().y() - 7, 16, 16)
        p.setOpacity(0.5 * shown if asleep else shown)
        win.tab_icon(view).paint(p, icon)
        p.setOpacity(shown)
        box = win.nova.privacy.container(view.container)
        if box:
            p.setPen(QColor(c["bg"]))
            p.setBrush(QColor(box["color"]))
            p.drawEllipse(QRectF(icon.right() - 4, icon.bottom() - 4, 8, 8))
        if not tabs.narrow:
            close = (current or hover) and not view.pinned
            p.setPen(QColor(c["sleep"] if asleep else c["text"] if current or hover else c["muted"]))
            room = QRect(icon.right() + 10, r.top(), r.right() - icon.right() - (36 if close else 16), r.height())
            text = win.tab_label(view)
            if view.pinned:
                text = "📌 " + text
            p.drawText(room, flags, p.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, room.width()))
            if close:
                spot = tabs.close_rect(option.rect)
                if spot.contains(tabs.mouse):
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(c["close_hover"]))
                    p.drawRoundedRect(QRectF(spot), 5, 5)
                win.tabbar.close_icon.paint(p, spot.adjusted(2, 2, -2, -2))
        p.restore()


class TabList(QListWidget):
    def __init__(self, win):
        super().__init__()
        self.setObjectName("vlist")
        self.win = win
        self.rows = []                  # ("tab", вкладка) или ("group", id группы)
        self.narrow = False
        self.mouse = self.pos()
        self.pressed = None
        self.dragging = False
        self.drop_row = -1
        self.setItemDelegate(TabRow(self))
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)

    def grown(self, row):
        """Насколько выросла строка (анимация новой вкладки, см. TabBar.grow)."""
        kind, obj = self.rows[row] if row < len(self.rows) else (None, None)
        return self.win.tabbar.growing.get(id(obj), 1) if kind == "tab" else 1

    def on_grew(self):
        if self.isVisible():
            self.scheduleDelayedItemsLayout()
            self.viewport().update()

    def rebuild(self):
        win, rows, seen = self.win, [], set()
        for v in win.views():
            g = win.groups.get(v.group)
            if g and v.group not in seen:
                seen.add(v.group)
                rows.append(("group", v.group))
            if not (g and g["collapsed"]):
                rows.append(("tab", v))
        self.rows = rows
        while self.count() > len(rows):
            self.takeItem(self.count() - 1)
        while self.count() < len(rows):
            self.addItem(QListWidgetItem())
        for i, (kind, obj) in enumerate(rows):
            self.item(i).setToolTip(win.tab_title(obj) if kind == "tab" else "")
            if kind == "tab" and obj is win.tab_view() and not self.dragging:
                self.scrollToItem(self.item(i))
        self.scheduleDelayedItemsLayout()
        self.viewport().update()

    def close_rect(self, row):
        return QRect(row.right() - 32, row.center().y() - 9, 20, 20)

    def at(self, pos):
        i = self.indexAt(pos)
        return self.rows[i.row()] if i.isValid() and i.row() < len(self.rows) else (None, None)

    def mousePressEvent(self, e):
        pos = e.position().toPoint()
        kind, obj = self.at(pos)
        self.pressed = None
        if e.button() == Qt.MouseButton.MiddleButton and kind == "tab":
            self.win.close_tab(self.win.stack.indexOf(obj))
        elif e.button() == Qt.MouseButton.LeftButton and kind == "tab":
            on_close = not self.narrow and not obj.pinned and self.close_rect(self.visualItemRect(
                self.itemAt(pos))).contains(pos)
            if not on_close:
                self.win.tabbar.setCurrentIndex(self.win.stack.indexOf(obj))
            self.pressed = (pos, obj, on_close)

    def mouseMoveEvent(self, e):
        self.mouse = pos = e.position().toPoint()
        if self.pressed and not self.pressed[2] and e.buttons() & Qt.MouseButton.LeftButton:
            if not self.dragging and abs(pos.y() - self.pressed[0].y()) > 10:
                self.dragging = True
            if self.dragging:
                i = self.indexAt(pos)
                self.drop_row = len(self.rows) if not i.isValid() else \
                    i.row() + (pos.y() > self.visualItemRect(self.item(i.row())).center().y())
        super().mouseMoveEvent(e)
        self.viewport().update()

    def leaveEvent(self, e):
        self.mouse = self.pos() - self.rect().bottomRight()
        super().leaveEvent(e)
        self.viewport().update()

    def mouseReleaseEvent(self, e):
        pos, pressed, self.pressed = e.position().toPoint(), self.pressed, None
        if self.dragging:
            row, self.dragging, self.drop_row = self.drop_row, False, -1
            self.move_to(pressed[1], row)
            return
        kind, obj = self.at(pos)
        if e.button() != Qt.MouseButton.LeftButton:
            return
        if kind == "group":
            self.win.toggle_group(obj)
        elif kind == "tab" and pressed and pressed[1] is obj and pressed[2]:
            self.win.close_tab(self.win.stack.indexOf(obj))

    def move_to(self, view, row):
        """Вкладку отпустили перед строкой row."""
        views = self.win.views()
        if view not in views:
            return
        after = [obj for kind, obj in self.rows[row:] if kind == "tab" and obj is not view]
        rest = [v for v in views if v is not view]
        new = rest.index(after[0]) if after else len(rest)
        old = views.index(view)
        if new != old:
            self.win.tabbar.moveTab(old, new)
        self.win.on_tab_dropped(view)

    def mouseDoubleClickEvent(self, e):
        if self.at(e.position().toPoint())[0] is None:
            self.win.new_tab()

    def contextMenuEvent(self, e):
        kind, obj = self.at(e.pos())
        if kind == "group":
            self.win.group_menu(obj, e.globalPos())
        else:
            self.win.build_tab_menu(obj).exec(e.globalPos())

    def paintEvent(self, e):
        super().paintEvent(e)
        if self.dragging and self.drop_row >= 0 and self.rows:
            last = self.drop_row >= self.count()
            r = self.visualItemRect(self.item(self.count() - 1 if last else self.drop_row))
            y = r.bottom() if last else r.top()
            QPainter(self.viewport()).fillRect(8, y, self.viewport().width() - 16, 2, QColor(self.win.accent))


class VerticalTabs(QWidget):
    def __init__(self, win):
        super().__init__(objectName="vtabs")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(2)
        self.head = QHBoxLayout()
        self.head.setContentsMargins(10, 0, 8, 2)
        self.fold_btn = win.tool("list", "Свернуть до иконок", self.toggle)
        self.new_btn = win.tool("plus", "Новая вкладка (Ctrl+T)", win.new_tab, size=14)
        self.head.addWidget(self.fold_btn)
        self.head.addStretch(1)
        self.head.addWidget(self.new_btn)
        self.list = TabList(win)
        win.tabbar.grew.connect(self.list.on_grew)
        lay.addLayout(self.head)
        lay.addWidget(self.list, 1)
        # Вкладки меняются пачками, поэтому перерисовываем один раз в конце
        self.timer = QTimer(self, singleShot=True, interval=0, timeout=self.list.rebuild)

    def schedule(self):
        if not self.isHidden() and not self.timer.isActive():
            self.timer.start()

    def toggle(self):
        self.win.nova.set_setting("vertical_narrow", not self.win.nova.settings.data["vertical_narrow"])

    def set_narrow(self, on):
        self.list.narrow = on
        self.setFixedWidth(NARROW if on else WIDE)
        self.new_btn.setVisible(not on)
        self.fold_btn.setToolTip("Развернуть список" if on else "Свернуть до иконок")
        self.schedule()


class SidePane(QFrame):
    """Второй сайт справа от основного. Страница здесь — такая же вкладка, только
    вынутая из полосы вкладок."""

    def __init__(self, win):
        super().__init__(objectName="side")
        self.win = win
        self.view = None
        self.lay = QVBoxLayout(self)
        self.lay.setContentsMargins(0, 0, 0, 0)
        self.lay.setSpacing(0)
        self.head = QWidget(objectName="sidehead")
        self.head.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        row = QHBoxLayout(self.head)
        row.setContentsMargins(12, 0, 4, 0)
        row.setSpacing(0)
        self.title = QLabel()
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        row.addWidget(self.title, 1)
        row.addWidget(win.tool("swap", "Поменять местами", win.swap_sides, size=14))
        row.addWidget(win.tool("open_tab", "Вернуть во вкладку", win.side_to_tab, size=14))
        row.addWidget(win.tool("close", "Закрыть", win.close_side, size=12))
        self.lay.addWidget(self.head)
        self.hide()

    def put(self, view):
        self.view = view
        self.lay.addWidget(view, 1)
        view.show()
        self.show()

    def take(self):
        view, self.view = self.view, None
        if view is not None:
            self.lay.removeWidget(view)
            view.setParent(None)
        self.hide()
        return view

    def refresh(self):
        if self.view is None:
            return
        self.title.setText(self.title.fontMetrics().elidedText(
            self.win.tab_label(self.view), Qt.TextElideMode.ElideRight, max(60, self.width() - 130)))
        if self.head.property("active") != self.win.side_active:
            self.head.setProperty("active", self.win.side_active)
            for w in (self.head, self.title):
                w.style().unpolish(w)
                w.style().polish(w)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.refresh()


class TabSearch(QDialog):
    """Поиск по открытым вкладкам всех окон (Ctrl+Shift+A)."""

    def __init__(self, win):
        super().__init__(win, Qt.WindowType.Popup)
        self.win = win
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setObjectName("tabsearch")
        self.resize(460, 380)
        lay = QVBoxLayout(self)
        self.input = QLineEdit(placeholderText="Найти вкладку…")
        self.list = QListWidget()
        self.list.setIconSize(QSize(16, 16))
        lay.addWidget(self.input)
        lay.addWidget(self.list, 1)
        self.input.textChanged.connect(self.fill)
        self.input.returnPressed.connect(lambda: self.go(self.list.currentItem()))
        self.list.itemClicked.connect(self.go)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fill()
        self.move(win.mapToGlobal(win.rect().topLeft()).x() + (win.width() - self.width()) // 2,
                  win.mapToGlobal(win.rect().topLeft()).y() + 90)

    def fill(self):
        words = self.input.text().lower().split()
        self.list.clear()
        self.found = []
        for w in self.win.nova.windows:
            if w.private != self.win.private:       # приватные вкладки в обычном окне не показываем
                continue
            for v in sorted(w.views(), key=lambda v: -v.last_active):
                text = f"{w.tab_title(v)} {v.effective_url().toString()}".lower()
                if all(x in text for x in words):
                    self.found.append((w, v))
                    self.list.addItem(QListWidgetItem(w.tab_icon(v), w.tab_title(v)))
        self.list.setCurrentRow(0)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            step = 1 if e.key() == Qt.Key.Key_Down else -1
            self.list.setCurrentRow(max(0, min(self.list.count() - 1, self.list.currentRow() + step)))
        else:
            super().keyPressEvent(e)

    def go(self, item):
        if item is None:
            return
        w, v = self.found[self.list.row(item)]
        self.close()
        if w.stack.indexOf(v) >= 0:
            w.tabbar.setCurrentIndex(w.stack.indexOf(v))
            w.raise_()
            w.activateWindow()
