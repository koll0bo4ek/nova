"""Загрузки: менеджер (считает прогресс, помнит историю) и панель со списком."""

import time
from pathlib import Path

from PyQt6.QtCore import QObject, QStandardPaths, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QScrollArea,
    QVBoxLayout, QWidget,
)
from PyQt6.QtWebEngineCore import QWebEngineDownloadRequest

from common import JsonStore, open_file, show_in_folder

DS = QWebEngineDownloadRequest.DownloadState


def default_dir(settings):
    return settings["download_dir"] or QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DownloadLocation)


def human(n):
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit == "Б" else f"{n:.1f} {unit}"
        n /= 1024


class Download:
    """Одна загрузка: живая (есть req) или из истории прошлых запусков."""

    def __init__(self, req=None, record=None):
        self.req = req
        if req is not None:
            self.name = req.downloadFileName()
            self.path = str(Path(req.downloadDirectory()) / self.name)
            self.url = req.url().toString()
            self.time = time.time()
            self.state = "progress"
        else:
            self.__dict__.update(record)
        self.received = 0
        self.total = 0
        self.started = time.monotonic()

    def record(self):
        return {"name": self.name, "path": self.path, "url": self.url,
                "time": self.time, "state": self.state}


class DownloadManager(QObject):
    changed = pyqtSignal()
    started = pyqtSignal(object)
    finished = pyqtSignal(object)

    def __init__(self, nova):
        super().__init__(nova.app)
        self.nova = nova
        self.history = JsonStore("downloads.json", [])
        self.items = [Download(record=r) for r in self.history.data]

    def handle(self, req, parent_window):
        settings = self.nova.settings.data
        folder = default_dir(settings)
        req.setDownloadDirectory(folder)
        if settings["ask_download"]:
            path, _ = QFileDialog.getSaveFileName(
                parent_window, "Сохранить файл", str(Path(folder) / req.downloadFileName()))
            if not path:
                req.cancel()
                return
            req.setDownloadDirectory(str(Path(path).parent))
            req.setDownloadFileName(Path(path).name)
        req.accept()
        d = Download(req)
        self.items.append(d)
        req.receivedBytesChanged.connect(lambda: self.on_progress(d))
        req.totalBytesChanged.connect(lambda: self.on_progress(d))
        req.isPausedChanged.connect(self.changed.emit)
        req.isFinishedChanged.connect(lambda: self.on_finished(d))
        self.started.emit(d)
        self.changed.emit()

    def on_progress(self, d):
        d.received, d.total = d.req.receivedBytes(), d.req.totalBytes()
        self.changed.emit()

    def on_finished(self, d):
        state = d.req.state()
        d.state = {DS.DownloadCompleted: "done", DS.DownloadCancelled: "cancelled"}.get(state, "failed")
        d.path = str(Path(d.req.downloadDirectory()) / d.req.downloadFileName())
        d.name = Path(d.path).name
        self.history.data.append(d.record())
        del self.history.data[:-200]
        self.history.save()
        self.finished.emit(d)
        self.changed.emit()

    def active(self):
        return [d for d in self.items if d.state == "progress"]

    def clear_finished(self):
        self.items = [d for d in self.items if d.state == "progress"]
        self.history.data.clear()
        self.history.save()
        self.changed.emit()


class DownloadRow(QWidget):
    def __init__(self, d):
        super().__init__()
        self.d = d
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        col = QVBoxLayout()
        self.name = QLabel()
        self.name.setStyleSheet("font-weight: 600")
        self.info = QLabel(objectName="hint")
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        col.addWidget(self.name)
        col.addWidget(self.bar)
        col.addWidget(self.info)
        lay.addLayout(col, 1)
        self.buttons = {}
        for key, text in (("open", "Открыть"), ("folder", "В папке"), ("pause", "Пауза"),
                          ("cancel", "Отмена")):
            b = QPushButton(text)
            b.clicked.connect(lambda _=False, k=key: self.action(k))
            lay.addWidget(b)
            self.buttons[key] = b
        self.update()

    def action(self, key):
        d = self.d
        if key == "open":
            open_file(d.path)
        elif key == "folder":
            show_in_folder(d.path)
        elif key == "pause" and d.req:
            d.req.resume() if d.req.isPaused() else d.req.pause()
        elif key == "cancel" and d.req:
            d.req.cancel()

    def update(self):
        d = self.d
        self.name.setText(d.name)
        live = d.state == "progress"
        exists = Path(d.path).exists()
        if live:
            paused = d.req.isPaused()
            if d.total > 0:
                self.bar.setRange(0, 100)
                self.bar.setValue(d.received * 100 // d.total)
                speed = d.received / max(time.monotonic() - d.started, 0.1)
                self.info.setText(f"{human(d.received)} из {human(d.total)}"
                                  + (" · на паузе" if paused else f" · {human(speed)}/с"))
            else:
                self.bar.setRange(0, 0)
                self.info.setText(human(d.received))
            self.buttons["pause"].setText("Продолжить" if paused else "Пауза")
        else:
            text = {"done": "Готово", "cancelled": "Отменено", "failed": "Ошибка загрузки"}[d.state]
            if d.state == "done" and not exists:
                text = "Файл удалён или перемещён"
            self.info.setText(f"{text} · {time.strftime('%d.%m %H:%M', time.localtime(d.time))}")
        self.bar.setVisible(live)
        self.buttons["pause"].setVisible(live)
        self.buttons["cancel"].setVisible(live)
        self.buttons["open"].setVisible(d.state == "done" and exists)
        self.buttons["folder"].setVisible(d.state == "done" and exists)


class DownloadsDialog(QDialog):
    def __init__(self, manager, folder, parent):
        super().__init__(parent)
        self.manager = manager
        self.setWindowTitle("Загрузки — Nova")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        self.list = QVBoxLayout()
        self.list.setSpacing(4)
        self.list.addStretch(1)
        holder = QWidget()
        holder.setLayout(self.list)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(holder)
        self.empty = QLabel("Загрузок пока нет", alignment=Qt.AlignmentFlag.AlignCenter,
                            objectName="hint")
        row = QHBoxLayout()
        open_dir = QPushButton("Открыть папку загрузок")
        clear = QPushButton("Очистить список")
        row.addWidget(open_dir)
        row.addStretch(1)
        row.addWidget(clear)
        lay.addWidget(self.empty)
        lay.addWidget(scroll, 1)
        lay.addLayout(row)
        open_dir.clicked.connect(lambda: open_file(folder()))
        clear.clicked.connect(manager.clear_finished)
        self.rows = {}
        manager.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        alive = set()
        # новые сверху
        for d in reversed(self.manager.items):
            alive.add(id(d))
            row = self.rows.get(id(d))
            if row is None:
                row = self.rows[id(d)] = DownloadRow(d)
                self.list.insertWidget(self.list.count() - 1, row)
            row.update()
        for key in [k for k in self.rows if k not in alive]:
            self.rows.pop(key).deleteLater()
        # переставить в порядке «новые сверху»
        for i, d in enumerate(reversed(self.manager.items)):
            self.list.insertWidget(i, self.rows[id(d)])
        self.empty.setVisible(not self.manager.items)
