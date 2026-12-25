"""Иконки сайтов (favicon).

Где их взять:
  * Chromium сам сообщает иконку открытой страницы (сигнал iconChanged), но
    обычно это крошечная картинка 16×16 пикселей.
  * Для плиток на стартовой странице нужна покрупнее. Сайты часто кладут её в
    <link rel="apple-touch-icon"> (180×180) или <link rel="icon" sizes="192x192">.
    Мы ищем такие ссылки прямо в странице и скачиваем самую большую.
  * Если ничего не нашлось, пробуем стандартные адреса /apple-touch-icon.png
    и /favicon.ico.

Иконки хранятся в data/favicons/<сайт>.png, по одной на сайт.
"""

import html
import re
from pathlib import Path

from PyQt6.QtCore import QObject, QSize, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QIcon, QImage, QImageReader, QPainter, QPen, QPixmap
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from common import DATA

FAVICONS = DATA / "favicons"
MAX_SIZE = 128

# JS: найти ссылки на иконки в странице, самые большие — первыми
FIND_ICONS_JS = r"""
(function () {
  const out = [];
  const sel = 'link[rel~="icon"], link[rel~="apple-touch-icon"], link[rel~="apple-touch-icon-precomposed"]';
  for (const l of document.querySelectorAll(sel)) {
    const sizes = (l.getAttribute('sizes') || '').toLowerCase();
    let s = 16;
    if (/apple/.test(l.rel)) s = 180;
    const m = sizes.match(/(\d+)x\d+/);
    if (m) s = parseInt(m[1]);
    if (sizes === 'any') s = 150;          // обычно SVG: рисуется любого размера
    if (/^https?:/.test(l.href)) out.push([s, l.href]);
  }
  out.sort((a, b) => b[0] - a[0]);
  return out.slice(0, 4).map(x => x[1]);
})();
"""


def icons_in_html(text, base):
    """То же, что FIND_ICONS_JS, но по тексту HTML (когда страница не открыта)."""
    found = []
    for tag in re.findall(r"<link\b[^>]*>", text, re.I):
        rel = re.search(r"""rel\s*=\s*["']?([^"'>]+)""", tag, re.I)
        href = re.search(r"""href\s*=\s*["']([^"']+)""", tag, re.I)
        if not rel or not href or "icon" not in rel.group(1).lower():
            continue
        size = re.search(r"""sizes\s*=\s*["']?(\d+)x""", tag, re.I)
        score = int(size.group(1)) if size else (180 if "apple" in rel.group(1).lower() else 16)
        url = base.resolved(QUrl(html.unescape(href.group(1))))
        if url.scheme() in ("http", "https"):
            found.append((score, url.toString()))
    found.sort(key=lambda x: -x[0])
    return [u for _, u in found[:4]]


def host_key(url):
    """Имя файла для сайта: www.youtube.com -> youtube.com."""
    if isinstance(url, str):
        url = QUrl(url)
    host = url.host().lower()
    if host.startswith("www."):
        host = host[4:]
    return host if re.fullmatch(r"[a-z0-9.-]+", host or "") else ""


def globe_icon():
    """Иконка «по умолчанию» для сайтов без favicon: рисуем глобус."""
    pix = QPixmap(32, 32)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#9a9aa5"), 2))
    p.drawEllipse(4, 4, 24, 24)
    p.drawEllipse(11, 4, 10, 24)
    p.drawLine(4, 16, 28, 16)
    p.end()
    return QIcon(pix)


class FaviconStore(QObject):
    changed = pyqtSignal(str)            # host, у которого появилась/улучшилась иконка

    def __init__(self, parent):
        super().__init__(parent)
        FAVICONS.mkdir(parents=True, exist_ok=True)
        self.net = QNetworkAccessManager(self)
        self.busy = set()                # сайты, для которых сейчас идёт скачивание
        self.tried = set()               # чтобы не долбить сайт, у которого иконки нет
        self.globe = globe_icon()

    def path(self, url):
        key = host_key(url)
        p = FAVICONS / f"{key}.png" if key else None
        return p if p and p.exists() else None

    def icon(self, url):
        p = self.path(url)
        return QIcon(str(p)) if p else self.globe

    def size_of(self, key):
        p = FAVICONS / f"{key}.png"
        return QImageReader(str(p)).size().width() if p.exists() else 0

    def offer(self, url, image):
        """Сохранить картинку, если она больше той, что уже есть."""
        key = host_key(url)
        if not key or image.isNull() or image.width() < 16:
            return False
        if image.width() > MAX_SIZE or image.height() > MAX_SIZE:
            image = image.scaled(MAX_SIZE, MAX_SIZE, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        if image.width() <= self.size_of(key):
            return False
        image.save(str(FAVICONS / f"{key}.png"))
        self.changed.emit(key)
        return True

    def offer_icon(self, url, qicon):
        """Иконка, которую сообщил Chromium для открытой страницы."""
        if not qicon.isNull():
            self.offer(url, qicon.pixmap(QSize(MAX_SIZE, MAX_SIZE)).toImage())

    def fetch(self, url, candidates=(), read_page=False):
        """Скачать иконку получше: сначала candidates, потом стандартные адреса.
        read_page=True — сначала скачать саму страницу и найти в её HTML ссылки на иконки."""
        key = host_key(url)
        if not key or key in self.busy or self.size_of(key) >= 64:
            return
        url = QUrl(url) if isinstance(url, str) else url
        origin = f"{url.scheme()}://{url.host()}"
        queue = (["page:" + url.toString()] if read_page else []) + list(candidates) + \
            [origin + "/apple-touch-icon.png", origin + "/favicon.ico"]
        self.busy.add(key)
        self._next(key, url, queue)

    def fetch_from_page(self, view):
        """Найти ссылки на иконки в открытой странице и скачать лучшую."""
        import passwords                     # там номер изолированного «мира» для JS
        url = view.url()
        if url.scheme() not in ("http", "https") or self.size_of(host_key(url)) >= 64:
            return
        view.page().runJavaScript(FIND_ICONS_JS, passwords.WORLD,
                                  lambda found: self.fetch(url, found or []))

    def fetch_once(self, url):
        """Для плиток: попытаться один раз за запуск, если иконки ещё нет."""
        key = host_key(url)
        if key and key not in self.tried and self.path(url) is None:
            self.tried.add(key)
            self.fetch(url, read_page=True)

    def _next(self, key, page_url, queue):
        if not queue:
            self.busy.discard(key)
            return
        item = queue.pop(0)
        is_page = item.startswith("page:")
        req = QNetworkRequest(QUrl(item[5:] if is_page else item))
        req.setTransferTimeout(8000)
        req.setRawHeader(b"Accept-Language", b"ru-RU,ru;q=0.9,en;q=0.8")
        reply = self.net.get(req)
        reply.finished.connect(lambda: self._done(key, page_url, queue, reply, is_page))

    def _done(self, key, page_url, queue, reply, is_page=False):
        data = bytes(reply.read(1_000_000) or b"")      # None, если сервер недоступен
        ok = reply.error() == QNetworkReply.NetworkError.NoError
        base = reply.url()
        reply.deleteLater()
        if is_page:
            if ok:
                queue[:0] = icons_in_html(data.decode("utf-8", "replace"), base)
            self._next(key, page_url, queue)
            return
        if ok and self.offer(page_url, QImage.fromData(data)) and self.size_of(key) >= 64:
            self.busy.discard(key)
            return
        self._next(key, page_url, queue)
