"""
Nova — настоящий браузер на Python.

Страницы рисует движок Chromium (через Qt WebEngine). Всё вокруг написано
в этой папке:

    nova.py             запуск и общее состояние (профили, закладки, история)
    window.py           окно: вкладки, адресная строка, меню, реакция на страницы
    common.py           настройки по умолчанию, адреса, оформление
    memory.py           спящие вкладки и диспетчер задач
    passwords.py        менеджер паролей (шифрование Windows DPAPI)
    downloads.py        загрузки и их панель
    reader.py           режим чтения
    settings_dialog.py  окно настроек
    tabs.py             полоса вкладок, закрепление, группы
    extensions.py       расширения Chrome
    themes.py           темы оформления
    blocker.py          блокировщик рекламы (blocker_build.py собирает его базу)
    video_ads.py        реклама внутри роликов и рекламные окна
    privacy.py          чистые ссылки, HTTPS, забывание сайтов, скрытые элементы, контейнеры
    panels.py           вертикальные вкладки, второй сайт рядом, поиск по вкладкам

Запуск:
    py nova.py
    py nova.py https://example.org
"""

import copy
import os
import re
import sys
import time
import traceback

from PyQt6.QtCore import QBuffer, Qt, QTimer, QUrl
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon
from PyQt6.QtWebEngineCore import (
    QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestJob,
    QWebEngineUrlScheme, QWebEngineUrlSchemeHandler,
)

import json

import memory
import passwords
import themes
from urllib.parse import parse_qs

from common import (
    APP, DATA, DEFAULT_SETTINGS, ICON_FILE, SEARCH_ENGINES, JsonStore, app_icon,
    build_start_page, start_tiles, to_url,
)
from blocker import Blocker
from favicons import FAVICONS, FaviconStore, host_key
from downloads import DownloadManager
from privacy import Privacy, make_container_profile, read_saved_cookies
from extensions import ExtensionStore, create_profile
from window import MainWindow


# Своя схема адресов nova: (как chrome:// в Chrome). Регистрировать её нужно
# до создания QApplication, поэтому это делается сразу при импорте модуля.
# Стартовая страница живёт по адресу nova:start. Будь она локальным файлом
# (file://), Chromium из соображений безопасности не дал бы ей открывать сайты,
# и поиск со стартовой страницы не работал бы.
_scheme = QWebEngineUrlScheme(b"nova")
_scheme.setSyntax(QWebEngineUrlScheme.Syntax.Path)
_scheme.setFlags(QWebEngineUrlScheme.Flag.SecureScheme)
QWebEngineUrlScheme.registerScheme(_scheme)
START_URL = QUrl("nova:start")
BACKGROUND = DATA / "background.jpg"      # своя картинка для стартовой страницы


class NovaSchemeHandler(QWebEngineUrlSchemeHandler):
    """Отвечает на запросы к адресам nova:..."""

    def __init__(self, nova):
        super().__init__(nova.app)
        self.nova = nova

    def requestStarted(self, job):
        path = job.requestUrl().path()
        if path in ("search", "engine"):
            # Эти адреса меняют настройки, поэтому слушаемся только нашу же
            # стартовую страницу (или адресную строку), а не чужие сайты.
            initiator = job.initiator()
            if initiator.isValid() and initiator.scheme() != "nova":
                job.fail(QWebEngineUrlRequestJob.Error.RequestDenied)
                return
            params = parse_qs(job.requestUrl().query(QUrl.ComponentFormattingOption.FullyEncoded))
            name = params.get("name" if path == "engine" else "engine", [""])[0]
            if name in SEARCH_ENGINES and name != self.nova.settings.data["search"]:
                self.nova.set_setting("search", name)        # запоминаем выбор
            if path == "engine":
                self.send(job, b"image/gif", b"GIF89a\x01\x00\x01\x00\x00\x00\x00;")
                return
            target = to_url(params.get("q", [""])[0], self.nova.settings.data["search"])
            job.redirect(target or START_URL)                # уходим на страницу поисковика
        elif path == "start":
            self.send(job, b"text/html", self.nova.start_html.encode("utf-8"))
        elif path == "background" and BACKGROUND.exists():
            self.send(job, b"image/jpeg", BACKGROUND.read_bytes())
        elif path == "logo" and ICON_FILE.exists():
            self.send(job, b"image/png", ICON_FILE.read_bytes())
        elif re.fullmatch(r"favicon/[a-z0-9.-]+", path) and (FAVICONS / f"{path[8:]}.png").exists():
            self.send(job, b"image/png", (FAVICONS / f"{path[8:]}.png").read_bytes())
        else:
            job.fail(QWebEngineUrlRequestJob.Error.UrlNotFound)

    def send(self, job, mime, data):
        buf = QBuffer(job)                  # буфер удалится вместе с запросом
        buf.setData(data)
        job.reply(mime, buf)


def load_settings():
    store = JsonStore("settings.json", {})
    for key, value in DEFAULT_SETTINGS.items():
        store.data.setdefault(key, copy.deepcopy(value))
    return store


class Nova:
    """Всё, что общее для всех окон."""

    def __init__(self, app):
        DATA.mkdir(parents=True, exist_ok=True)
        self.app = app
        self.windows = []
        self.settings = load_settings()
        self.bookmarks = JsonStore("bookmarks.json", [])
        self.pins = JsonStore("pins.json", [])        # сайты на панели быстрого доступа
        self.history = JsonStore("history.json", [])
        self.session = JsonStore("session.json", [])
        self.passwords = passwords.PasswordStore() if passwords.AVAILABLE else None
        self.downloads = DownloadManager(self)
        self.favicons = FaviconStore(app)
        self.favicons.changed.connect(self.on_favicon)
        self.blocker = Blocker(lambda: self.settings.data, app)
        self.blocker.changed.connect(self.on_blocked)
        self.privacy = self.blocker.privacy = Privacy(self)
        self._containers = {}           # id -> профиль контейнера, создаётся при первом открытии
        self.tray = None
        self.notification = None
        self._dark = None
        self._look = None
        app.styleHints().colorSchemeChanged.connect(self.on_system_scheme)

        # Обычный профиль: cookies, кэш, разрешения сайтов сохраняются в data/profile
        read_saved_cookies(DATA / "profile")
        self.profile, ext_ok = create_profile("nova", str(DATA / "profile"), str(DATA / "cache"), app)
        self.profile.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
        self.profile.setHttpCacheMaximumSize(200 * 1024 * 1024)     # кэш на диске, не больше 200 МБ
        self._private = None            # приватный профиль создаётся, только когда понадобится
        self.extensions = ExtensionStore(self.profile, app) if ext_ok else None
        self.start_html = ""
        self.start_url = START_URL
        self.scheme_handler = NovaSchemeHandler(self)
        self.setup_profile(self.profile)
        self.apply_settings()
        self.blocker.start()

        # Регулярно проверяем, не пора ли усыпить фоновые вкладки
        self.sleep_timer = QTimer(app, interval=20_000, timeout=self.sleep_check)
        self.sleep_timer.start()

    @property
    def private_profile(self):
        if self._private is None:
            self._private = QWebEngineProfile(self.app)     # без имени = всё только в памяти
            self.setup_profile(self._private)
            self.apply_dark(self._private)
        return self._private

    def container_profile(self, ident):
        """У каждого контейнера свой профиль: свои cookies, а значит, и свои аккаунты."""
        if ident not in self._containers:
            p = self._containers[ident] = make_container_profile(ident, self.app)
            self.setup_profile(p)
            self.apply_dark(p)
        return self._containers[ident]

    def profiles(self):
        """Все профили, которые уже созданы."""
        return [self.profile, *([self._private] if self._private else []), *self._containers.values()]

    def setup_profile(self, profile):
        # Убираем "QtWebEngine/x.y" из User-Agent: некоторые сайты из-за него
        # отдают упрощённую версию.
        profile.setHttpUserAgent(re.sub(r" QtWebEngine/\S+", "", profile.httpUserAgent()))
        # Какой язык сайтам показывать (заголовок Accept-Language)
        profile.setHttpAcceptLanguage("ru-RU,ru;q=0.9,en;q=0.8")
        s = profile.settings()
        A = QWebEngineSettings.WebAttribute
        s.setAttribute(A.FullScreenSupportEnabled, True)   # полный экран у видео
        s.setAttribute(A.ScrollAnimatorEnabled, True)      # плавная прокрутка
        s.setAttribute(A.JavascriptCanOpenWindows, False)  # окна без щелчка мышью — это реклама
        s.setAttribute(A.PluginsEnabled, True)             # встроенный просмотр PDF
        s.setAttribute(A.PdfViewerEnabled, True)
        profile.setUrlRequestInterceptor(self.blocker)
        profile.downloadRequested.connect(self.on_download)
        profile.setNotificationPresenter(self.show_notification)
        profile.installUrlSchemeHandler(b"nova", self.scheme_handler)
        self.privacy.apply(profile)
        if passwords.AVAILABLE:
            profile.scripts().insert(passwords.bridge_script())

    # --- настройки ---------------------------------------------------------

    def apply_settings(self):
        s = self.settings.data
        self.apply_look()
        for p in self.profiles():
            self.apply_dark(p)
            self.privacy.apply(p)
        if self._dark is not None and self._dark != s["force_dark"]:
            for w in self.windows:          # тёмная тема сайтов применяется после перезагрузки
                for v in w.all_views():
                    if v.pending_url is None:
                        v.reload()
        self._dark = s["force_dark"]
        self.build_start()
        for w in self.windows:
            w.rebuild_bookmarks()
            w.update_engine()
        self.blocker.apply()

    def apply_dark(self, profile):
        profile.settings().setAttribute(QWebEngineSettings.WebAttribute.ForceDarkMode,
                                        self.settings.data["force_dark"])

    # --- внешний вид ---------------------------------------------------------

    def system_dark(self):
        return self.app.styleHints().colorScheme() != Qt.ColorScheme.Light

    def on_system_scheme(self, _):
        if self.settings.data["theme"] == "auto":
            self.apply_settings()

    def start_look(self):
        version = str(BACKGROUND.stat().st_mtime_ns) if BACKGROUND.exists() else ""
        return themes.start_css(self.settings.data, version)

    def apply_look(self):
        """Перекрасить всё, если изменилась тема. Сайты тоже узнают, светлая она или тёмная."""
        s = self.settings.data
        hints = self.app.styleHints()
        dark = self.system_dark()
        if s["theme"] != "auto":
            dark = themes.theme_row(s["theme"], s)[1]
            hints.setColorScheme(Qt.ColorScheme.Dark if dark else Qt.ColorScheme.Light)
        elif self._look and self._look[2] != "auto":
            hints.setColorScheme(Qt.ColorScheme.Unknown)    # снова как в Windows
            dark = self.system_dark()
        themes.update(s, dark)
        look = (dict(themes.look()), self.start_look(), s["theme"], list(s["hidden_buttons"]),
                s["animations"], s["vertical_tabs"], s["vertical_narrow"], json.dumps(s["containers"]))
        if look == self._look:
            return
        self._look = look
        self.app.setPalette(themes.palette())
        js = f"document.getElementById('look').textContent = {json.dumps(look[1])}; tick();"
        for w in self.windows:
            w.retheme()
            for v in w.all_views():
                if self.is_start(v.url()):
                    v.page().runJavaScript(js)

    def on_blocked(self):
        for w in self.windows:
            w.update_shield()

    # --- стартовая страница и иконки сайтов --------------------------------

    def build_start(self):
        def icon_info(url):
            return host_key(url), self.favicons.path(url) is not None
        self.start_html = build_start_page(self.quick_sites(), self.settings.data["search"], icon_info,
                                           self.start_look())
        sites = [u for _, u in start_tiles(self.quick_sites())] + [e["site"] for e in SEARCH_ENGINES.values()]
        for url in sites:
            self.favicons.fetch_once(url)       # у плиток и поисковиков без иконки — скачать

    def quick_sites(self):
        """Сайты для плиток: сначала закреплённые на панели, потом закладки."""
        pins = self.pins.data
        return pins + [b for b in self.bookmarks.data if not self.is_site_pinned(b["url"])]

    def tile_hosts(self):
        return ({host_key(u) for _, u in start_tiles(self.quick_sites())}
                | {host_key(e["site"]) for e in SEARCH_ENGINES.values()})

    def on_favicon(self, key):
        """У сайта появилась иконка: обновляем плитки, панель закладок и вкладки."""
        self.build_start()
        k = json.dumps(key)
        js = f"""
        for (const d of document.querySelectorAll('[data-fav="' + {k} + '"]')) {{
          let img = d.querySelector('img');
          if (!img) {{
            img = document.createElement('img');
            img.className = 'favimg';
            img.onload = () => d.classList.add('fav');
            img.onerror = () => img.remove();
            d.appendChild(img);
          }}
          img.src = 'nova:favicon/' + {k} + '?v=' + Date.now();
        }}"""
        for w in self.windows:
            w.rebuild_bookmarks()
            w.update_engine()
            for v in w.all_views():
                if self.is_start(v.url()):
                    v.page().runJavaScript(js)   # подменяем букву на иконку без перезагрузки
                w.update_tab_icon(v)

    def set_setting(self, key, value):
        self.settings.data[key] = value
        self.settings.save()
        self.apply_settings()

    def start_for(self, private):
        url = QUrl(self.start_url)
        if private:
            url.setQuery("private=1")
        return url

    def is_start(self, url):
        return url.adjusted(QUrl.UrlFormattingOption.RemoveQuery) == self.start_url

    # --- окна --------------------------------------------------------------

    def new_window(self, tabs=None, private=False):
        win = MainWindow(self, private=private, tabs=tabs)
        self.windows.append(win)
        win.show()
        return win

    def open_initial(self, cli_urls):
        tabs = []
        for u in cli_urls:                  # адреса из командной строки — первыми
            url = to_url(u, self.settings.data["search"])
            if url:
                tabs.append((url, ""))
        if self.settings.data["restore_session"]:
            for e in self.session.data:
                if isinstance(e, str):      # формат старой версии
                    e = {"url": e, "title": ""}
                tabs.append((QUrl(e["url"]) if e["url"] else None, e.get("title", ""), e))
        self.new_window(tabs or None)

    def save_session(self, win):
        if win.private:
            return
        self.session.data = []
        for v in win.all_views():
            url = v.reader_source or v.effective_url()
            entry = {"url": "" if self.is_start(url) else url.toString(), "title": win.tab_title(v)}
            if v.container:
                entry["container"] = v.container
            if v.pinned:
                entry["pinned"] = True
            if v.group in win.groups:
                entry["group"] = {"id": v.group, **win.groups[v.group]}
            self.session.data.append(entry)
        self.session.save()

    def sleep_check(self):
        for w in self.windows:
            memory.sleep_check(w, self.settings.data)

    # --- закладки и история -----------------------------------------------

    def bookmarks_changed(self):
        self.bookmarks.save()
        self.apply_settings()
        for w in self.windows:
            w.update_star()

    def is_site_pinned(self, url):
        return any(p["url"] == url for p in self.pins.data)

    def pin_site(self, url, title, on):
        self.pins.data[:] = [p for p in self.pins.data if p["url"] != url]
        if on:
            self.pins.data.append({"title": title, "url": url})
            if not self.settings.data["bookmarks_bar"]:     # панель была скрыта — покажем
                self.settings.data["bookmarks_bar"] = True
                self.settings.save()
        self.pins_changed()

    def pins_changed(self):
        self.pins.save()
        self.bookmarks_changed()

    def add_history(self, url, title):
        h = self.history.data
        if h and h[-1]["url"] == url:
            h[-1]["title"] = title or h[-1]["title"]
        else:
            h.append({"url": url, "title": title or url, "time": time.time()})
            del h[:-3000]
        self.history.save()

    # --- загрузки и уведомления -------------------------------------------

    def on_download(self, req):
        win = self.app.activeWindow()
        if not isinstance(win, MainWindow):
            win = self.windows[-1] if self.windows else None
        self.downloads.handle(req, win)

    def show_notification(self, notification):
        """Сайт показывает уведомление (если ты ему разрешил) — выводим его в трее Windows."""
        if self.tray is None:
            self.tray = QSystemTrayIcon(app_icon(), self.app)
            self.tray.setToolTip(APP)
            self.tray.messageClicked.connect(self.on_notification_clicked)
            self.tray.show()
        self.notification = notification       # держим ссылку, иначе Python его удалит
        notification.show()
        self.tray.showMessage(notification.title() or APP, notification.message(),
                              QSystemTrayIcon.MessageIcon.Information, 6000)

    def on_notification_clicked(self):
        if self.notification is not None:
            self.notification.click()
        if self.windows:
            self.windows[-1].activateWindow()


def chromium_flags(settings):
    flags = []
    if settings["share_processes"]:
        flags.append("--process-per-site")
    if settings["memory_mode"] == "max":
        # Движок JavaScript бережёт память, а не гонится за скоростью: минус ~100 МБ на 5 сайтах
        flags.append("--js-flags=--optimize-for-size")
    return " ".join(flags)


def log_error(kind, value, tb):
    """Ошибка в нашем коде. Без этого обработчика PyQt из-за любой из них закрыл бы браузер."""
    text = "".join(traceback.format_exception(kind, value, tb))
    if sys.stderr:                          # под pythonw.exe консоли нет
        print(text, file=sys.stderr)
    try:
        log = DATA / "errors.log"
        if log.exists() and log.stat().st_size > 500_000:
            log.unlink()
        with log.open("a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S\n") + text + "\n")
    except OSError:
        pass


def main():
    if sys.argv[1:2] == ["--build-blocklist"]:      # так вызывает себя Nova.exe
        import blocker_build
        del sys.argv[1]
        blocker_build.main()
        return
    sys.excepthook = log_error
    # Флаги Chromium нужно задать до создания приложения
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = f"{flags} {chromium_flags(load_settings().data)}".strip()

    if sys.platform == "win32":
        # Свой ID приложения: тогда на панели задач Windows будет иконка Nova,
        # а не значок Python
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Nova.Browser")

    app = QApplication(sys.argv)
    app.setApplicationName(APP)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    nova = Nova(app)
    nova.open_initial([a for a in sys.argv[1:] if not a.startswith("-")])
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
