"""Блокировщик рекламы и слежки.

Работает в два слоя, как uBlock и Brave:

1. Запросы. Chromium спрашивает разрешение на каждый файл страницы (метод
   interceptRequest). Адрес проверяется по спискам фильтров, и реклама даже не
   скачивается: это экономит и трафик, и память.
2. Внешний вид. От рекламы остаются пустые рамки, а часть её встроена прямо в
   страницу. Такие элементы прячет CSS вида «.ad-banner {display: none}».

Правила берём из открытых списков, которыми пользуются все блокировщики:
EasyList (реклама), RuAdList (реклама на русских сайтах), EasyPrivacy (слежка).
Проверяет их библиотека adblock — это движок браузера Brave, написанный на Rust.
"""

import json
import sys
import time
from collections import Counter
from pathlib import Path

from PyQt6 import sip
from PyQt6.QtCore import QObject, QProcess, QTimer, QUrl, pyqtSignal
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWebEngineCore import (
    QWebEngineScript, QWebEngineUrlRequestInfo, QWebEngineUrlRequestInterceptor,
)

from common import BLOCKLIST, DATA, HERE
from favicons import host_key
from video_ads import PLAYER_JS, listed

try:
    import adblock
except ImportError:
    adblock = None

WORLD = QWebEngineScript.ScriptWorldId.ApplicationWorld.value   # сайты этот «мир» не видят
FOLDER = DATA / "adblock"
ENGINE_FILE = FOLDER / "engine.dat"
MY_RULES = FOLDER / "my.txt"
POPUPS = FOLDER / "popups.txt"       # сайты, чьи всплывающие окна — реклама
UPDATE_DAYS = 3

LISTS = {
    "easylist": ("EasyList: реклама", "https://easylist.to/easylist/easylist.txt"),
    "ruadlist": ("RuAdList: реклама на русских сайтах",
                 "https://easylist-downloads.adblockplus.org/ruadlist.txt"),
    "easyprivacy": ("EasyPrivacy: счётчики и слежка", "https://easylist.to/easylist/easyprivacy.txt"),
    "cookies": ("Fanboy: окна про cookies", "https://secure.fanboy.co.nz/fanboy-cookiemonster.txt"),
}

RT = QWebEngineUrlRequestInfo.ResourceType
TYPES = {
    RT.ResourceTypeSubFrame: "sub_frame", RT.ResourceTypeStylesheet: "stylesheet",
    RT.ResourceTypeScript: "script", RT.ResourceTypeImage: "image",
    RT.ResourceTypeFontResource: "font", RT.ResourceTypeObject: "object",
    RT.ResourceTypeMedia: "media", RT.ResourceTypeWorker: "script",
    RT.ResourceTypeSharedWorker: "script", RT.ResourceTypeServiceWorker: "script",
    RT.ResourceTypeXhr: "xmlhttprequest", RT.ResourceTypePing: "ping",
    RT.ResourceTypeCspReport: "csp_report", RT.ResourceTypePluginResource: "object",
    RT.ResourceTypeFavicon: "image", RT.ResourceTypeWebSocket: "websocket",
}

# Добавить стили в страницу. Готовый CSSStyleSheet, а не тег <style>: его не
# запрещает политика безопасности сайта (CSP). Имя узла проверяем на случай, если
# сайт успел перенаправить на другой адрес.
ADD_CSS_JS = """
(() => {
  if (location.hostname !== %(host)s) return;
  const key = %(key)s, done = self.__novaCss || (self.__novaCss = new Set());
  if (done.has(key)) return;
  done.add(key);
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(%(css)s);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
})();
"""

# Какие классы и id появились на странице с прошлого раза. Общих правил десятки
# тысяч, и вставлять все сразу — трата памяти: спрашиваем только про нужные.
COLLECT_JS = """
(() => {
  const seen = self.__novaSeen || (self.__novaSeen = new Set()), classes = [], ids = [];
  for (const e of document.querySelectorAll('[class],[id]')) {
    for (const c of e.classList) if (!seen.has('.' + c)) { seen.add('.' + c); classes.push(c); }
    if (e.id && !seen.has('#' + e.id)) { seen.add('#' + e.id); ids.push(e.id); }
    if (classes.length + ids.length > 6000) break;
  }
  return JSON.stringify([location.hostname, classes, ids]);
})();
"""

# Спрятать рамки и картинки, которые мы не дали загрузить
COLLAPSE_JS = """
(() => {
  const blocked = new Set(%s);
  for (const e of document.querySelectorAll('iframe[src],img[src]'))
    if (blocked.has(e.src)) e.style.setProperty('display', 'none', 'important');
})();
"""


class FilterLists(QObject):
    """Скачивает списки и собирает из них базу."""
    ready = pyqtSignal()                # новая база готова
    status = pyqtSignal(str)

    def __init__(self, settings, parent):
        super().__init__(parent)
        self.settings = settings        # функция, возвращающая настройки
        self.net = None
        self.process = None
        self.again = False
        self.waiting = 0

    def names(self):
        s = self.settings()
        off = {"easyprivacy": not s["block_trackers"], "cookies": not s["block_cookie_notices"]}
        return [n for n in LISTS if not off.get(n)]

    def path(self, name):
        return FOLDER / f"{name}.txt"

    def age_days(self):
        """Возраст самого старого списка; None — какого-то ещё нет."""
        try:
            return (time.time() - min(self.path(n).stat().st_mtime for n in self.names())) / 86400
        except OSError:
            return None

    def check(self):
        """Обновить, если пора."""
        if adblock is None or self.waiting or not self.settings()["blocker"]:
            return
        age = self.age_days()
        if age is None or age > UPDATE_DAYS:
            self.download()
        elif not ENGINE_FILE.exists() or not POPUPS.exists():
            self.build()

    def download(self):
        if adblock is None or self.waiting:
            return
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.net = self.net or QNetworkAccessManager(self)
        self.status.emit("Скачиваю списки фильтров…")
        self.failed = False
        for name in self.names():
            req = QNetworkRequest(QUrl(LISTS[name][1]))
            req.setTransferTimeout(60_000)
            reply = self.net.get(req)
            self.waiting += 1
            reply.finished.connect(lambda n=name, r=reply: self.on_list(n, r))

    def on_list(self, name, reply):
        data = bytes(reply.readAll()) if reply.error() == QNetworkReply.NetworkError.NoError else b""
        reply.deleteLater()
        self.waiting -= 1
        # Страница с ошибкой вместо списка не должна испортить базу
        if data.lstrip(b"\xef\xbb\xbf").startswith(b"[Adblock") and len(data) > 100_000:
            tmp = self.path(name).with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(self.path(name))
        else:
            self.failed = True
        if self.waiting == 0:
            if self.failed:
                self.status.emit("Часть списков не скачалась, попробую позже")
            self.build()

    def build(self):
        files = [str(p) for p in [self.path(n) for n in self.names()] + [MY_RULES] if p.exists()]
        if adblock is None or not files:
            return
        if self.process is not None:            # уже собирается: повторим, когда закончит
            self.again = True
            return
        FOLDER.mkdir(parents=True, exist_ok=True)
        self.process = QProcess(self)
        self.process.finished.connect(self.on_built)
        self.process.errorOccurred.connect(lambda e: self.on_built(1))
        # В .exe интерпретатора нет: Nova запускает саму себя в режиме сборщика
        script = "--build-blocklist" if getattr(sys, "frozen", False) else str(HERE / "blocker_build.py")
        self.process.start(sys.executable, [script, str(ENGINE_FILE), *files])

    def on_built(self, code, *_):
        if self.process is None or sip.isdeleted(self.process):     # браузер закрывается
            return
        self.process.deleteLater()
        self.process = None
        if self.again:
            self.again = False
            self.build()
        elif code == 0:
            self.status.emit("Списки фильтров обновлены")
            self.ready.emit()
        else:
            self.status.emit("Не удалось собрать базу фильтров")


class Blocker(QWebEngineUrlRequestInterceptor):
    changed = pyqtSignal()              # счётчики изменились (не чаще 3 раз в секунду)

    def __init__(self, settings, parent):
        super().__init__(parent)
        self.settings = settings
        self.enabled = True
        self.off_sites = set()          # сайты, где пользователь блокировку выключил
        self.engine = None
        self.popups = set()
        self.privacy = None             # модуль приватности тоже смотрит на запросы
        self.blocked = 0                # всего с запуска
        self.counts = Counter()         # сайт -> сколько заблокировано на странице
        self.hits = {}                  # сайт -> адреса заблокированных рамок и картинок
        self.lists = FilterLists(settings, self)
        self.lists.ready.connect(self.load)
        self.timer = QTimer(self, singleShot=True, interval=330, timeout=self.changed.emit)
        self.update_timer = QTimer(self, interval=3 * 3600_000, timeout=self.lists.check)

    def apply(self):
        """Настройки изменились."""
        s = self.settings()
        was = self.enabled
        self.enabled = s["blocker"]
        self.off_sites = set(s["adblock_off"])
        if not self.enabled:
            self.engine = None          # освобождаем память
            self.popups = set()
        elif self.engine is None or not was:
            self.load()
            if not was:
                self.lists.check()
        self.changed.emit()

    def start(self):
        QTimer.singleShot(3000, self.lists.check)
        self.update_timer.start()

    def load(self):
        if adblock is None or not self.enabled or not ENGINE_FILE.exists():
            return
        try:
            engine = adblock.Engine(adblock.FilterSet())
            engine.deserialize_from_file(str(ENGINE_FILE))
            self.engine = engine
            if POPUPS.exists():
                self.popups = set(POPUPS.read_text("utf-8").split())
        except Exception as e:          # файл от другой версии библиотеки или повреждён
            print("База фильтров не загрузилась:", e, file=sys.stderr)
            ENGINE_FILE.unlink(missing_ok=True)

    def active_on(self, url):
        return (self.enabled and url.scheme() in ("http", "https")
                and host_key(url) not in self.off_sites)

    # --- слой 1: запросы ---------------------------------------------------

    def interceptRequest(self, info):
        try:
            self.check(info)
        except Exception as e:          # ошибка здесь не должна ронять браузер
            print("Блокировщик:", e, file=sys.stderr)

    def check(self, info):
        url = info.requestUrl()
        if url.scheme() not in ("http", "https", "ws", "wss"):
            return
        kind = info.resourceType()
        if self.privacy is not None and self.privacy.on_request(info, url, kind):
            return
        if kind == RT.ResourceTypeMainFrame:        # новая страница: счётчик с нуля
            self.counts.pop(host_key(url), None)
            self.hits.pop(host_key(url), None)
            return
        page = info.firstPartyUrl()
        site = host_key(page)
        if not self.enabled or site in self.off_sites:
            return
        if self.engine is not None:
            full = QUrl.ComponentFormattingOption.FullyEncoded
            address = url.toString(full)
            hit = self.engine.check_network_urls(address, page.toString(full), TYPES.get(kind, "other")).matched
        else:                           # списков ещё нет: проверяем по короткому встроенному
            address = url.toString()
            parts = url.host().lower().split(".")
            hit = any(".".join(parts[i:]) in BLOCKLIST for i in range(len(parts) - 1))
        if hit:
            info.block(True)
            self.blocked += 1
            self.counts[site] += 1
            if kind in (RT.ResourceTypeSubFrame, RT.ResourceTypeImage):
                urls = self.hits.setdefault(site, [])
                if len(urls) < 300:
                    urls.append(address)
            if len(self.hits) > 100:            # старые сайты не копим
                self.hits.pop(next(iter(self.hits)))
            if not self.timer.isActive():
                self.timer.start()

    # --- слой 2: внешний вид -------------------------------------------------

    def css_script(self, url):
        """JS, который прячет рекламу по правилам для этого сайта, и список исключений."""
        if self.engine is None or not self.active_on(url):
            return None, None
        r = self.engine.url_cosmetic_resources(url.toString(QUrl.ComponentFormattingOption.FullyEncoded))
        # Каждый селектор отдельным правилом: ошибка в одном не отменит остальные
        css = [f"{s}{{display:none!important}}" for s in r.hide_selectors]
        css += [f"{s}{{{';'.join(styles)}}}" for s, styles in r.style_selectors.items()]
        return (self.add_css_js(url.host(), "site", "\n".join(css)),
                None if r.generichide else set(r.exceptions))

    @staticmethod
    def add_css_js(host, key, css):
        return ADD_CSS_JS % {"host": json.dumps(host), "key": json.dumps(key), "css": json.dumps(css)}

    def prepare(self, view, url):
        """Вызывается до загрузки страницы: стили должны успеть раньше картинки."""
        scripts = view.page().scripts()
        for name in ("nova-ads", "nova-video"):
            for old in scripts.find(name):
                scripts.remove(old)
        if self.settings()["block_video_ads"] and self.active_on(url):
            s = QWebEngineScript()
            s.setName("nova-video")
            s.setSourceCode(PLAYER_JS)
            s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            s.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)  # там же, где скрипты сайта
            s.setRunsOnSubFrames(True)          # плеер почти всегда лежит во вложенной рамке
            scripts.insert(s)
        js, view.ad_exceptions = self.css_script(url)
        if js:
            s = QWebEngineScript()
            s.setName("nova-ads")
            s.setSourceCode(js)
            s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
            s.setWorldId(WORLD)
            s.setRunsOnSubFrames(False)
            scripts.insert(s)

    def is_ad_window(self, url, opener):
        """Сайт opener открыл новую вкладку с адресом url. Реклама ли это?"""
        s = self.settings()
        if not s["block_popups"] or not self.active_on(opener) or url.scheme() not in ("http", "https"):
            return False
        if url.host().lower().split(".")[-2:] == opener.host().lower().split(".")[-2:]:
            return False                        # свой же сайт
        if host_key(opener) in s["one_window_sites"] or listed(url.host(), self.popups):
            return True
        full = QUrl.ComponentFormattingOption.FullyEncoded
        return self.engine is not None and self.engine.check_network_urls(
            url.toString(full), opener.toString(full), "sub_frame").matched

    def tidy(self, view):
        """Страница (частично) загрузилась: спрятать рекламу по общим правилам."""
        url = view.url()
        if self.engine is None or view.pending_url is not None or not self.active_on(url):
            return
        page = view.page()
        if page.lifecycleState() != page.LifecycleState.Active:
            return
        urls = self.hits.get(host_key(url))
        if urls:
            page.runJavaScript(COLLAPSE_JS % json.dumps(urls), WORLD)
        exceptions = view.ad_exceptions
        if exceptions is None:                  # сайт просит общие правила не применять
            return

        def done(result):
            if not result or self.engine is None:
                return
            host, classes, ids = json.loads(result)
            if not classes and not ids:
                return
            found = self.engine.hidden_class_id_selectors(classes, ids, exceptions)
            if found:
                css = "\n".join(f"{s}{{display:none!important}}" for s in found)
                page.runJavaScript(self.add_css_js(host, str(hash(css)), css), WORLD)

        page.runJavaScript(COLLECT_JS, WORLD, done)
