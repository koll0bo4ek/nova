"""Общие вещи: пути, настройки по умолчанию, JSON-хранилище, адреса, оформление."""

import copy
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote_plus

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QIcon, QLinearGradient, QPainter, QPixmap

APP = "Nova"
HERE = Path(__file__).resolve().parent
# Папка с данными (закладки, история, пароли, cookies). Для тестов её можно
# подменить переменной окружения NOVA_DATA.
FROZEN = getattr(sys, "frozen", False)          # запущена собранная Nova.exe
# У .exe данные лежат в профиле пользователя: тогда обновление программы
# (замена её папки) не стирает закладки и пароли.
DEFAULT_DATA = Path(os.environ["LOCALAPPDATA"]) / APP if FROZEN else HERE / "data"
DATA = Path(os.environ.get("NOVA_DATA", DEFAULT_DATA))
ICON_FILE = HERE / "assets" / "nova.png"

ACCENT = "#3d8bff"           # голубой, как в логотипе

# Поисковые системы: адрес формы поиска, имя параметра с запросом, главная страница
SEARCH_ENGINES = {
    "Google": {"action": "https://www.google.com/search", "param": "q",
               "site": "https://www.google.com/"},
    "DuckDuckGo": {"action": "https://duckduckgo.com/", "param": "q",
                   "site": "https://duckduckgo.com/"},
    "Яндекс": {"action": "https://yandex.ru/search/", "param": "text",
               "site": "https://yandex.ru/"},
    "Bing": {"action": "https://www.bing.com/search", "param": "q",
             "site": "https://www.bing.com/"},
}

DEFAULT_SETTINGS = {
    "search": "Google",
    "restore_session": True,
    "bookmarks_bar": True,
    "force_dark": False,
    "blocker": True,
    "block_trackers": True,     # ещё и счётчики (список EasyPrivacy)
    "adblock_off": [],          # сайты, где блокировка выключена
    "block_video_ads": True,    # реклама внутри роликов, см. video_ads.py
    "block_popups": True,       # рекламные вкладки, которые сайт открывает по щелчку
    "one_window_sites": [],     # этим сайтам нельзя открывать чужие сайты в новых вкладках
    "block_cookie_notices": True,   # окна «Мы используем cookies»
    "passwords": True,
    # приватность, см. privacy.py
    "clean_links": True,         # убирать из адресов utm_source, fbclid...
    "https_first": True,         # сначала пробовать защищённую версию сайта
    "gpc": True,                 # просьба сайтам не продавать данные
    "hide_local_ip": True,       # не показывать сайтам адрес компьютера в домашней сети
    "block_foreign_cookies": False,
    "fingerprint": False,
    "forget_sites": [],          # чьи cookies и данные стирать, когда закрыта последняя вкладка
    "containers": [
        {"id": "personal", "name": "Личный", "color": "#3d8bff"},
        {"id": "work", "name": "Работа", "color": "#ff8a3d"},
        {"id": "shopping", "name": "Покупки", "color": "#e55c9c"},
    ],
    "containers_trash": [],
    "reader_sites": [],          # где статьи сразу открываются в режиме чтения
    "auto_reader": False,        # ...или везде
    "download_dir": "",          # пусто = системная папка «Загрузки»
    "ask_download": False,
    "memory_mode": "max",       # max / balanced / custom / off, см. memory.py
    "freeze_min": 5,             # режим custom: через сколько минут замораживать вкладку
    "discard_min": 30,           # ...и через сколько выгружать из памяти совсем
    "share_processes": True,     # вкладки одного сайта живут в одном процессе
    # внешний вид
    "theme": "nova",            # ключ из themes.THEMES, а также auto и custom
    "custom_color": "#1d2430",  # цвет фона для своей темы
    "accent": "",               # пусто = цвет, который задаёт тема
    "corners": "normal",
    "compact": False,
    "ui_font": "normal",
    "zoom": 100,                 # масштаб сайтов по умолчанию, %
    "animations": True,         # новая вкладка вырастает плавно
    "vertical_tabs": False,
    "vertical_narrow": False,
    "hidden_buttons": [],        # какие кнопки убрать с панели
    "start_bg": "theme",        # фон стартовой страницы: theme / gradient / image
    "start_tiles": True,
    "start_clock": False,
    "system_frame": False,       # True = обычная рамка Windows вместо вкладок в заголовке
}

# Короткий запасной список: работает, пока не скачались настоящие (см. blocker.py)
BLOCKLIST = {
    "doubleclick.net", "googlesyndication.com", "googleadservices.com",
    "google-analytics.com", "googletagmanager.com", "adservice.google.com",
    "facebook.net", "scorecardresearch.com", "adnxs.com", "criteo.com",
    "criteo.net", "taboola.com", "outbrain.com", "hotjar.com", "mc.yandex.ru",
    "an.yandex.ru", "yandexadexchange.net", "amazon-adsystem.com", "adsrvr.org",
    "rubiconproject.com", "pubmatic.com", "openx.net", "moatads.com",
    "quantserve.com",
}

DEFAULT_TILES = [
    ("YouTube", "https://www.youtube.com/"),
    ("Википедия", "https://ru.wikipedia.org/"),
    ("GitHub", "https://github.com/"),
    ("Browser Engineering", "https://browser.engineering/"),
    ("example.org", "https://example.org/"),
]


def engine(name):
    return SEARCH_ENGINES.get(name, SEARCH_ENGINES["Google"])


def search_url(engine_name, query):
    e = engine(engine_name)
    return QUrl(f"{e['action']}?{e['param']}={quote_plus(query)}")


def to_url(text, engine_name="Google"):
    """Превращает то, что ввели в адресную строку, в адрес: сайт или поиск."""
    text = text.strip()
    if not text:
        return None
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", text) and " " not in text:
        # уже со схемой: https://..., file:///..., view-source:..., about:...
        if "://" in text or text.split(":", 1)[0] in ("about", "view-source", "data"):
            return QUrl(text)
    if " " not in text and ("." in text or text.startswith("localhost")):
        return QUrl("https://" + text)
    return search_url(engine_name, text)


def pretty_url(url):
    """Адрес для показа в адресной строке: без https:// и www., как в Chrome."""
    s = url.toString()
    if url.scheme() == "https":
        s = s[len("https://"):]
    if s.startswith("www."):
        s = s[4:]
    if s.endswith("/") and s.count("/") == 1:
        s = s[:-1]
    return s


def origin_of(url):
    """https://site.com:8080/page -> https://site.com:8080 (как location.origin в JS)."""
    if url.scheme() not in ("http", "https"):
        return ""
    port = f":{url.port()}" if url.port() != -1 else ""
    return f"{url.scheme()}://{url.host()}{port}"


def elide(text, n):
    return text if len(text) <= n else text[: n - 1] + "…"


def show_in_folder(path):
    path = Path(path)
    if sys.platform == "win32" and path.exists():
        subprocess.Popen(["explorer", "/select,", str(path)])
    else:
        from PyQt6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))


def open_file(path):
    from PyQt6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


class JsonStore:
    """Список или словарь, который живёт в JSON-файле в папке data/."""

    def __init__(self, name, default):
        self.path = DATA / name
        try:
            self.data = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = default

    def save(self):
        DATA.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)     # атомарно: файл не испортится, если браузер упадёт


# ----------------------------------------------------------------------------
# Стартовая страница: только поиск и плитки
# ----------------------------------------------------------------------------

START_HTML = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Новая вкладка</title>
<style id="look">%%LOOK%%</style>
<style>
body.private{color-scheme:dark;--text:#e9e6ef;--muted:#8e879b;--bg:#15121b;--panel:#1f1a28;--hover:#2b2437;--border:#2b2437;--accent:#a77bff}
*{box-sizing:border-box;margin:0}
html,body{height:100%}
body{background-color:var(--bg);color:var(--text);font-family:"Segoe UI Variable Text","Segoe UI",system-ui,sans-serif;
 display:flex;flex-direction:column;align-items:center;padding-top:30vh}
.badge{position:fixed;top:18px;left:50%;transform:translateX(-50%);display:none;font-size:12px;color:var(--muted);
 background:var(--panel);border:1px solid var(--border);padding:5px 12px;border-radius:999px;white-space:nowrap}
.private .badge{display:block}
form{position:relative;width:min(620px,88vw)}
.box{display:flex;align-items:center;height:50px;background:var(--panel);border:1px solid var(--border);
 border-radius:calc(25px*min(1,var(--r)));transition:border-color .15s,box-shadow .15s}
.box:focus-within{border-color:color-mix(in srgb,var(--accent) 55%,transparent);
 box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 12%,transparent)}
.eng{display:flex;align-items:center;gap:5px;height:36px;margin-left:7px;padding:0 8px 0 10px;border:0;
 border-radius:calc(18px*min(1,var(--r)));background:transparent;color:var(--muted);cursor:pointer}
.eng:hover{background:var(--hover)}
.fi{position:relative;display:inline-grid;place-items:center;flex:none}
.fi .favimg{position:absolute;inset:0;margin:auto;object-fit:contain;opacity:0}
.fi.fav{color:transparent!important}
.fi.fav .favimg{opacity:1}
.small{width:18px;height:18px;border-radius:5px;background:var(--hover);font-size:11px;font-weight:600;color:var(--muted)}
.small.fav{background:transparent}
.small .favimg{width:18px;height:18px}
#q{flex:1;height:100%;min-width:0;background:transparent;border:0;outline:0;color:var(--text);
 font-size:16px;font-family:inherit;padding:0 20px 0 8px}
#q::placeholder{color:var(--muted)}
.menu{position:absolute;top:56px;left:0;z-index:5;display:none;padding:6px;background:var(--panel);
 border:1px solid var(--border);border-radius:calc(12px*var(--r));box-shadow:0 12px 32px #0005}
.menu.open{display:block}
.menu button{display:flex;align-items:center;gap:10px;width:220px;padding:8px 10px;border:0;border-radius:8px;
 background:transparent;color:var(--text);font-size:14px;font-family:inherit;text-align:left;cursor:pointer}
.menu button:hover{background:var(--hover)}
.menu i{margin-left:auto;font-style:normal;color:var(--accent);visibility:hidden}
.menu button.sel i{visibility:visible}
.tiles{display:flex;flex-wrap:wrap;gap:6px;justify-content:center;margin-top:36px;max-width:680px}
.tile{width:92px;padding:12px 4px 9px;border-radius:calc(12px*var(--r));text-decoration:none;color:var(--muted);
 font-size:12px;text-align:center;transition:background .12s,color .12s}
.tile:hover{background:var(--panel);color:var(--text)}
.ico{width:48px;height:48px;margin:0 auto 8px;border-radius:calc(14px*var(--r));background:var(--panel);
 display:grid;font-size:18px;font-weight:600;color:var(--muted)}
.tile:hover .ico{background:var(--hover)}
.ico .favimg{width:24px;height:24px}
.tile span{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.clock,form,.tiles{animation:rise calc(.34s*var(--motion,1)) cubic-bezier(.2,.8,.2,1) backwards}
form{animation-delay:calc(.03s*var(--motion,1))}
.tiles{animation-delay:calc(.08s*var(--motion,1))}
@keyframes rise{from{opacity:0;transform:translateY(10px)}}
.clock{display:none;font-size:64px;font-weight:300;letter-spacing:-.02em;margin:-110px 0 26px;font-variant-numeric:tabular-nums}
</style></head>
<body>
<div class="badge">Приватное окно · история, cookies и пароли не сохраняются</div>
<div class="clock" id="clock"></div>
<form id="f" action="nova:search" method="get" autocomplete="off">
 <input type="hidden" name="engine" id="engine" value="%%ENGINE%%">
 <div class="box">
  <button type="button" class="eng" id="engBtn" title="Сменить поисковую систему">
   %%ENGICON%%
   <svg width="10" height="10" viewBox="0 0 10 10"><path d="M2 3.5l3 3 3-3" fill="none" stroke="currentColor"
    stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
  </button>
  <input id="q" name="q" placeholder="Поиск в %%ENGINE%% или адрес сайта" autofocus>
 </div>
 <div class="menu" id="menu">%%ENGINES%%</div>
</form>
<div class="tiles">%%TILES%%</div>
<script>
if (new URLSearchParams(location.search).has("private")) document.body.classList.add("private");
const form = document.getElementById("f"), q = document.getElementById("q"),
      menu = document.getElementById("menu"), eng = document.getElementById("engine");
function mark() {
  for (const b of menu.querySelectorAll("button")) b.classList.toggle("sel", b.dataset.name === eng.value);
}
mark();
document.getElementById("engBtn").addEventListener("click", e => {
  e.stopPropagation();
  menu.classList.toggle("open");
});
menu.addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  eng.value = b.dataset.name;
  const icon = document.querySelector("#engBtn .fi");   // иконку берём из пункта меню
  icon.replaceWith(b.querySelector(".fi").cloneNode(true));
  q.placeholder = "Поиск в " + b.dataset.name + " или адрес сайта";
  mark();
  menu.classList.remove("open");
  // сообщаем браузеру, что выбор поменялся: он запомнит его в настройках
  new Image().src = "nova:engine?name=" + encodeURIComponent(b.dataset.name) + "&t=" + Date.now();
  q.focus();
});
document.addEventListener("click", () => menu.classList.remove("open"));
document.addEventListener("keydown", e => { if (e.key === "Escape") menu.classList.remove("open"); });
const clock = document.getElementById("clock");
function tick() {
  if (getComputedStyle(clock).display !== "none")
    clock.textContent = new Date().toLocaleTimeString("ru", { hour: "2-digit", minute: "2-digit" });
}
tick();
setInterval(tick, 5000);
form.addEventListener("submit", e => { if (!q.value.trim()) e.preventDefault(); });
</script>
</body></html>
"""


def fav_html(title, key, has_icon, cls, tag="span"):
    """Значок сайта: буква, а поверх — иконка сайта. Её отдаёт сам браузер по
    адресу nova:favicon/<сайт>. Загрузилась — буква прячется (класс fav), нет —
    картинка убирается и остаётся буква. data-fav нужен, чтобы браузер мог
    подставить иконку, которая скачалась уже после открытия страницы."""
    letter = html.escape(title[:1].upper() or "?")
    img = (f'<img class="favimg" src="nova:favicon/{html.escape(key)}" alt="" '
           f'onload="this.parentNode.classList.add(\'fav\')" onerror="this.remove()">') if key else ""
    fav = " fav" if has_icon else ""
    return f'<{tag} class="fi {cls}{fav}" data-fav="{html.escape(key)}">{letter}{img}</{tag}>'


def tile_html(title, url, key="", has_icon=False):
    return (f'<a class="tile" href="{html.escape(url)}">{fav_html(title, key, has_icon, "ico", "div")}'
            f'<span>{html.escape(title)}</span></a>')


def start_tiles(bookmarks):
    return [(b["title"], b["url"]) for b in bookmarks[:10]] or DEFAULT_TILES


def build_start_page(bookmarks, engine_name, icon_info=lambda url: ("", False), look=""):
    """icon_info(url) -> (имя иконки сайта, скачана ли она уже)."""
    if engine_name not in SEARCH_ENGINES:
        engine_name = "Google"
    engines = "".join(
        f'<button type="button" data-name="{html.escape(name)}">'
        f'{fav_html(name, *icon_info(e["site"]), "small")}<span>{html.escape(name)}</span><i>✓</i></button>'
        for name, e in SEARCH_ENGINES.items())
    tiles = "".join(tile_html(t, u, *icon_info(u)) for t, u in start_tiles(bookmarks))
    return (START_HTML
            .replace("%%LOOK%%", look)
            .replace("%%ENGINES%%", engines)
            .replace("%%ENGICON%%", fav_html(engine_name, *icon_info(engine(engine_name)["site"]), "small"))
            .replace("%%ENGINE%%", html.escape(engine_name))
            .replace("%%TILES%%", tiles))


# ----------------------------------------------------------------------------
# Оформление
# ----------------------------------------------------------------------------

def app_icon(accent=ACCENT):
    """Иконка браузера: картинка из assets/nova.png, а если её нет — нарисованная."""
    if ICON_FILE.exists():
        return QIcon(str(ICON_FILE))
    return make_icon(accent)


def make_icon(accent):
    """Запасная иконка, нарисованная в коде: градиентный круг с буквой N."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    g = QLinearGradient(0, 0, 64, 64)
    g.setColorAt(0, QColor(accent))
    g.setColorAt(1, QColor("#3fc8ff"))
    p.setBrush(g)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(2, 2, 60, 60)
    p.setPen(QColor("white"))
    p.setFont(QFont("Segoe UI", 28, QFont.Weight.Bold))
    p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, "N")
    p.end()
    return QIcon(pix)


def ui_font():
    """Шрифт интерфейса: Segoe UI Variable (Windows 11), иначе обычный Segoe UI."""
    families = QFontDatabase.families()
    return "Segoe UI Variable Text" if "Segoe UI Variable Text" in families else "Segoe UI"


def stylesheet(c):
    """Оформление окна. c — словарь из themes.look()."""
    bg, panel, hover, border, text, muted, accent = (
        c[k] for k in ("bg", "panel", "hover", "border", "text", "muted", "accent"))
    pt = c["font"]                                  # основной размер шрифта
    tab, bar, mark, cap = (27, 28, 22, 33) if c["compact"] else (32, 32, 26, 38)
    pill = round((bar / 2 + 1) * min(1, c["corner"]))

    def r(n):                                       # радиус скругления с учётом настройки
        return round(n * c["corner"])
    return f"""
    * {{ font-family: "{ui_font()}"; }}
    QWidget {{ font-size: {pt}pt; color: {text}; }}
    QMainWindow, QDialog, #top, #tabrow {{ background: {bg}; }}
    #root {{ background: {bg}; border: 1px solid {border}; }}

    /* вкладки */
    QTabBar {{ background: transparent; }}
    QTabBar::tab {{
        background: transparent; color: {muted}; height: {tab}px; padding: 0 6px 0 12px;
        margin: 0 1px 0 0; border-top-left-radius: {r(8)}px; border-top-right-radius: {r(8)}px;
        text-align: left;
    }}
    QTabBar::tab:hover:!selected {{ background: {c['tab_hover']}; color: {text}; }}
    QTabBar::tab:selected {{ background: {panel}; color: {text}; }}
    QTabBar QToolButton {{ background: {bg}; border: none; }}
    #tabclose {{ background: transparent; padding: 0; margin: 0; border-radius: {r(5)}px; min-width: 18px; min-height: 18px; }}
    #tabclose:hover {{ background: {c['close_hover']}; }}

    /* кнопки окна: свернуть / развернуть / закрыть */
    #caption {{ border: none; border-radius: 0; padding: 0; min-width: 46px; min-height: {cap}px; }}
    #caption:hover {{ background: {hover}; }}
    #caption_close {{ border: none; border-radius: 0; padding: 0; min-width: 46px; min-height: {cap}px; }}
    #caption_close:hover {{ background: #c42b1c; }}

    /* панель навигации */
    #nav, #bookmarks {{ background: {panel}; }}
    QToolButton {{
        background: transparent; border: none; border-radius: {r(8)}px;
        padding: 0; min-width: {bar}px; min-height: {bar}px; color: {text};
    }}
    QToolButton:hover {{ background: {hover}; }}
    QToolButton:pressed {{ background: {border}; }}
    #bookmarks QToolButton {{ min-height: {mark}px; padding: 0 8px; border-radius: {r(6)}px; font-size: {pt - 0.5}pt; color: {muted}; }}
    #bookmarks QToolButton:hover {{ color: {text}; }}
    #bookmarks #pinned {{ min-width: 30px; max-width: 30px; padding: 0; }}
    #barline {{ background: {hover}; min-width: 1px; max-width: 1px; min-height: 16px; max-height: 16px; margin: 0 5px; }}
    #newtab {{ min-width: 28px; max-width: 28px; min-height: 28px; max-height: 28px; }}

    QLineEdit, QSpinBox, QComboBox {{
        background: {bg}; border: 1px solid {border}; border-radius: {r(8)}px;
        padding: 5px 10px; selection-background-color: {accent};
    }}
    QLineEdit:focus, QSpinBox:focus, QComboBox:focus {{ border: 1px solid {accent}; }}
    QComboBox::drop-down {{ border: none; width: 26px; }}
    QComboBox::down-arrow, QSpinBox::down-arrow {{ image: url("{(HERE / 'assets' / 'down.png').as_posix()}"); width: 12px; height: 12px; }}
    QSpinBox::up-arrow {{ image: url("{(HERE / 'assets' / 'up.png').as_posix()}"); width: 12px; height: 12px; }}
    QSpinBox::up-button, QSpinBox::down-button {{ border: none; background: transparent; width: 22px; }}
    QComboBox QAbstractItemView {{ background: {panel}; border: 1px solid {border}; }}
    #addressbox {{
        background: {bg}; border: 1px solid transparent; border-radius: {pill}px;
        min-height: {bar}px; max-height: {bar}px;
    }}
    #addressbox:hover {{ background: {c['field_hover']}; }}
    #addressbox[active="true"] {{ border: 1px solid {accent}; background: {bg}; }}
    #address, #address:focus {{
        background: transparent; border: none; padding: 0; margin: 0; font-size: {pt + 0.5}pt;
    }}
    #engine {{ min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; border-radius: {r(12)}px; }}

    QProgressBar {{ background: {panel}; border: none; }}
    QProgressBar::chunk {{ background: {accent}; }}

    /* вертикальные вкладки и второй сайт рядом */
    #vtabs {{ background: {bg}; }}
    #vlist {{ background: transparent; border: none; border-radius: 0; padding: 0; outline: none; }}
    #vlist::item, #vlist::item:hover {{ background: transparent; padding: 0; }}
    QSplitter::handle {{ background: {bg}; }}
    #sidehead {{ background: {panel}; min-height: 30px; max-height: 30px; border-bottom: 2px solid transparent; }}
    #sidehead[active="true"] {{ border-bottom: 2px solid {accent}; }}
    #sidehead QLabel {{ color: {muted}; font-size: {pt - 0.5}pt; }}
    #sidehead[active="true"] QLabel {{ color: {text}; }}
    #sidehead QToolButton {{ min-width: 26px; min-height: 26px; }}
    #chip {{ border-radius: {r(7)}px; padding: 1px 8px; font-size: {pt - 1}pt; font-weight: 600; color: #14151a; }}

    /* всплывающие панели поверх страницы */
    #findbar {{ background: {panel}; border: 1px solid {border}; border-radius: {r(12)}px; }}
    #findbar QLineEdit {{ background: transparent; border: none; padding: 4px 6px; }}
    #extpopup {{ background: {panel}; border: 1px solid {border}; }}
    #extlist {{ background: transparent; }}
    #extcard {{ background: {panel}; border-radius: {r(10)}px; }}
    #findcount {{ color: {muted}; font-size: {pt - 0.5}pt; }}
    #status {{
        background: {panel}; color: {muted}; padding: 4px 10px; border: 1px solid {border};
        border-radius: {r(8)}px; font-size: {pt - 0.5}pt;
    }}
    #infobar {{ background: {panel}; border-top: 1px solid {border}; }}
    #infobar QLabel {{ color: {text}; }}

    QMenu {{ background: {panel}; border: 1px solid {border}; border-radius: {r(10)}px; padding: 6px; }}
    QMenu::item {{ padding: 7px 28px 7px 12px; border-radius: {r(6)}px; }}
    QMenu::item:selected {{ background: {hover}; }}
    QMenu::item:disabled {{ color: {muted}; }}
    QMenu::separator {{ height: 1px; background: {border}; margin: 5px 6px; }}
    QMenu::icon {{ padding-left: 10px; }}

    QListWidget, QTableWidget {{
        background: {panel}; border: 1px solid {border}; border-radius: {r(10)}px; padding: 4px;
        gridline-color: {border}; alternate-background-color: {bg};
    }}
    QListWidget::item {{ padding: 6px; border-radius: {r(6)}px; }}
    QListWidget::item:selected, QListWidget::item:hover {{ background: {hover}; color: {text}; }}
    QTableWidget::item:selected {{ background: {hover}; }}
    QHeaderView::section {{ background: {panel}; color: {muted}; border: none; padding: 6px; }}
    #sidebar {{ background: transparent; border: none; outline: none; font-size: {pt + 0.5}pt; }}
    #sidebar::item {{ padding: 9px 14px; border-radius: {r(8)}px; }}
    #sidebar::item:selected {{ background: {panel}; color: {text}; }}
    #section {{ font-size: {pt + 5.5}pt; font-weight: 600; padding-bottom: 6px; }}
    #hint {{ color: {muted}; font-size: {pt - 0.5}pt; }}
    QListView {{ background: {panel}; border: 1px solid {border}; border-radius: {r(8)}px; padding: 4px; }}
    QListView::item {{ padding: 5px 8px; border-radius: {r(6)}px; }}
    QListView::item:selected {{ background: {hover}; }}
    QPushButton {{
        background: {hover}; border: 1px solid {border}; border-radius: {r(8)}px; padding: 6px 14px;
    }}
    QPushButton:hover {{ border-color: {accent}; }}
    QPushButton[primary="true"] {{ background: {accent}; border-color: {accent}; color: {c['on_accent']}; }}
    QCheckBox {{ spacing: 8px; }}
    QCheckBox::indicator {{
        width: 15px; height: 15px; border: 1px solid {c['line']}; border-radius: {r(4)}px; background: {bg};
    }}
    QCheckBox::indicator:hover {{ border-color: {accent}; }}
    QCheckBox::indicator:checked {{
        background: {accent}; border-color: {accent}; image: url("{(HERE / 'assets' / 'check.png').as_posix()}");
    }}
    #shield {{ color: {muted}; font-size: {pt - 1}pt; padding: 0 6px; }}
    #swatch {{ min-width: 24px; max-width: 24px; min-height: 24px; max-height: 24px; border-radius: 12px; border: 2px solid transparent; }}
    #swatch:checked {{ border: 2px solid {text}; }}
    QPlainTextEdit {{
        background: {panel}; border: 1px solid {border}; border-radius: {r(8)}px; padding: 6px;
        selection-background-color: {accent};
    }}
    QToolTip {{ background: {panel}; color: {text}; border: 1px solid {border}; padding: 4px 6px; }}
    QScrollArea {{ border: none; background: transparent; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; }}
    QScrollBar::handle:vertical {{ background: {hover}; border-radius: {r(4)}px; min-height: 30px; margin: 2px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
    """


def round_menu(menu):
    """Скруглённые углы у меню: окно меню делаем прозрачным, а фон рисует стиль."""
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint
                        | Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    return menu


