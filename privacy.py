"""Приватность: чистые ссылки, HTTPS, забывание сайтов, скрытые элементы, контейнеры.

Часть функций работает на уровне запросов (Chromium спрашивает нас про каждый
файл), часть — маленькими скриптами, которые попадают в страницу раньше
скриптов самого сайта.
"""

import contextlib
import json
import random
import re
import shutil
import sqlite3
import time
from pathlib import Path

from PyQt6.QtCore import QEventLoop, QObject, QTimer, QUrl
from PyQt6.QtNetwork import QNetworkCookie
from PyQt6.QtWebEngineCore import QWebEngineProfile, QWebEngineScript, QWebEngineSettings, QWebEngineUrlRequestInfo

from blocker import ADD_CSS_JS, WORLD
from common import DATA, JsonStore
from favicons import host_key

MAIN_WORLD = QWebEngineScript.ScriptWorldId.MainWorld.value     # тот же «мир», что у скриптов сайта
MAIN_FRAME = QWebEngineUrlRequestInfo.ResourceType.ResourceTypeMainFrame

# ----------------------------------------------------------------------------
# Чистые ссылки
# ----------------------------------------------------------------------------

# Параметры, которые нужны только для слежки: по ним узнают, откуда ты пришёл
TRACKING = re.compile(
    r"utm_\w+|fbclid|gclid|gclsrc|dclid|gbraid|wbraid|gad_source|gad_campaignid|srsltid|yclid|ysclid|"
    r"_openstat|msclkid|twclid|ttclid|li_fat_id|igshid|igsh|mc_cid|mc_eid|mkt_tok|_hsenc|_hsmi|__hssc|"
    r"__hstc|__hsfp|hsctatracking|vero_id|vero_conv|oly_enc_id|oly_anon_id|wickedid|rb_clickid|s_cid|"
    r"erid|mindbox-click-id|mindbox-message-key", re.I)
# Параметры, которые означают слежку только на определённых сайтах
SITE_TRACKING = {"youtube.com": {"si", "pp", "feature"}, "youtu.be": {"si", "feature"},
                 "open.spotify.com": {"si"}, "x.com": {"s", "t"}, "twitter.com": {"s", "t"}}


def clean_url(url):
    """Тот же адрес без меток слежки. Остальные параметры остаются как были."""
    query = url.query(QUrl.ComponentFormattingOption.FullyEncoded)
    if not query or url.scheme() not in ("http", "https"):
        return url
    extra = SITE_TRACKING.get(host_key(url), ())
    parts = query.split("&")
    keep = [p for p in parts
            if not TRACKING.fullmatch(p.split("=", 1)[0]) and p.split("=", 1)[0] not in extra]
    if len(keep) == len(parts):
        return url
    url = QUrl(url)
    url.setQuery("&".join(keep) or None)
    return url


# ----------------------------------------------------------------------------
# Сайт целиком: mail.google.com и docs.google.com — это один google.com
# ----------------------------------------------------------------------------

SECOND_LEVEL = {"co", "com", "net", "org", "gov", "edu", "ac"}
HOSTINGS = {"github.io", "gitlab.io", "pages.dev", "vercel.app", "netlify.app", "web.app", "blogspot.com"}


def base_domain(host):
    host = host.lower().strip(".")
    parts = host.split(".")
    if len(parts) <= 2 or re.fullmatch(r"[\d.]+", host):
        return host
    n = 3 if ".".join(parts[-2:]) in HOSTINGS or (len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL) else 2
    return ".".join(parts[-n:])


# ----------------------------------------------------------------------------
# Скрипты
# ----------------------------------------------------------------------------

# Global Privacy Control: стандартная просьба «не продавайте и не передавайте мои данные»
GPC_JS = """
try { Object.defineProperty(Navigator.prototype, 'globalPrivacyControl',
        {get: () => true, configurable: true, enumerable: true}); } catch (e) {}
"""

# Сайты узнают компьютер по мелочам: как видеокарта рисует текст, сколько ядер...
# Чуть-чуть меняем эти данные, для каждого сайта и запуска по-своему.
FINGERPRINT_JS = """
(() => {
  let h = %d;
  for (const c of location.hostname) h = Math.imul(h ^ c.charCodeAt(0), 16777619) >>> 0;
  const rnd = i => Math.imul(h ^ (i * 7919), 2654435761) >>> 0;
  const replace = (proto, name, make) => {
    const old = proto && proto[name];
    if (typeof old !== 'function') return;
    const f = {[name](...a) { return make(old, this, a); }}[name];
    Object.defineProperty(proto, name, {value: f, configurable: true, writable: true});
  };
  const getter = (proto, name, value) => {
    if (name in proto) Object.defineProperty(proto, name, {get: () => value, configurable: true, enumerable: true});
  };
  const noise = img => {
    const n = img.data.length >> 2;
    for (let i = 0; i < 16 && n; i++) img.data[(rnd(i) %% n) * 4 + i %% 3] ^= 1;
    return img;
  };
  const C2D = CanvasRenderingContext2D.prototype, read = C2D.getImageData;
  replace(C2D, 'getImageData', (old, self, a) => noise(old.apply(self, a)));
  const copy = c => {
    if (!c.width || !c.height) return c;
    const d = document.createElement('canvas');
    d.width = c.width; d.height = c.height;
    const x = d.getContext('2d');
    try {
      x.drawImage(c, 0, 0);
      x.putImageData(noise(read.call(x, 0, 0, d.width, d.height)), 0, 0);
      return d;
    } catch (e) { return c; }
  };
  for (const name of ['toDataURL', 'toBlob'])
    replace(HTMLCanvasElement.prototype, name, (old, self, a) => old.apply(copy(self), a));
  for (const gl of [self.WebGLRenderingContext, self.WebGL2RenderingContext])
    if (gl) replace(gl.prototype, 'getParameter', (old, self, a) =>
      a[0] === 37445 ? 'Google Inc. (Intel)' :
      a[0] === 37446 ? 'ANGLE (Intel, Intel(R) UHD Graphics Direct3D11 vs_5_0 ps_5_0, D3D11)' :
      old.apply(self, a));
  getter(Navigator.prototype, 'hardwareConcurrency', [4, 8][rnd(1) %% 2]);
  getter(Navigator.prototype, 'deviceMemory', 8);
})();
"""

# Стереть всё, что сайт хранит кроме cookies
WIPE_JS = """
(() => {
  try { localStorage.clear(); sessionStorage.clear(); } catch (e) {}
  try { indexedDB.databases().then(all => all.forEach(d => indexedDB.deleteDatabase(d.name))); } catch (e) {}
  try { caches.keys().then(all => all.forEach(k => caches.delete(k))); } catch (e) {}
  try { navigator.serviceWorker.getRegistrations().then(all => all.forEach(r => r.unregister())); } catch (e) {}
})();
"""

# Выбор элемента мышкой. Прозрачная плёнка поверх страницы ловит мышь (иначе
# щелчок ушёл бы сайту, а над рекламной рамкой движение мыши вообще не видно).
PICKER_JS = r"""
(() => {
  if (self.__novaPicker) self.__novaPicker();
  const film = document.createElement('div'), box = document.createElement('div'), tip = document.createElement('div');
  const css = (e, s) => { for (const k in s) e.style.setProperty(k, s[k], 'important'); };
  const all = {position: 'fixed', 'z-index': '2147483647', margin: '0', padding: '0', display: 'block'};
  css(film, {...all, inset: '0', width: '100vw', height: '100vh', cursor: 'crosshair', background: 'transparent'});
  css(box, {...all, 'pointer-events': 'none', background: '%(accent)s44', outline: '2px solid %(accent)s', 'border-radius': '3px'});
  css(tip, {...all, bottom: '18px', left: '50%%', transform: 'translateX(-50%%)', padding: '9px 16px', 'pointer-events': 'none',
    background: '#17181c', color: '#fff', font: '14px "Segoe UI",sans-serif', 'border-radius': '10px', 'white-space': 'nowrap'});
  tip.textContent = 'Щёлкни по тому, что убрать · колёсико: больше или меньше · Esc: отмена';
  film.append(box, tip);
  document.documentElement.append(film);
  let path = [], level = 0;
  const target = () => path[Math.min(level, path.length - 1)];
  function draw() {
    const t = target();
    if (!t) { css(box, {display: 'none'}); return; }
    const r = t.getBoundingClientRect();
    css(box, {display: 'block', left: r.left + 'px', top: r.top + 'px', width: r.width + 'px', height: r.height + 'px'});
  }
  function stop() {
    film.remove(); removeEventListener('keydown', key, true); self.__novaPicker = null;
  }
  self.__novaPicker = stop;
  function selector(el) {
    const one = s => { try { return document.querySelectorAll(s).length === 1; } catch (e) { return false; } };
    const ok = n => n.length < 40 && !/\d{4,}/.test(n);
    if (el.id && ok(el.id) && one('#' + CSS.escape(el.id))) return '#' + CSS.escape(el.id);
    let out = '';
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const tag = CSS.escape(e.localName);
      if (e.id && ok(e.id) && e !== el) { out = '#' + CSS.escape(e.id) + ' > ' + out; if (one(out)) return out; break; }
      const cls = [...e.classList].filter(ok).slice(0, 3).map(c => '.' + CSS.escape(c)).join('');
      if (e === el && cls && one(tag + cls)) return tag + cls;
      let part = tag + cls;
      const twins = e.parentElement ? [...e.parentElement.children].filter(x => x.localName === e.localName) : [];
      if (twins.length > 1) part = tag + ':nth-of-type(' + (twins.indexOf(e) + 1) + ')';
      out = out ? part + ' > ' + out : part;
      if (one(out)) return out;
    }
    let full = '';
    for (let e = el; e && e !== document.documentElement; e = e.parentElement) {
      const twins = [...e.parentElement.children].filter(x => x.localName === e.localName);
      full = CSS.escape(e.localName) + ':nth-of-type(' + (twins.indexOf(e) + 1) + ')' + (full ? ' > ' + full : '');
    }
    return 'html > ' + full;
  }
  function aim(e) {
    const el = document.elementsFromPoint(e.clientX, e.clientY).find(x => !film.contains(x));
    if (!el || el === path[0]) return;
    path = []; level = 0;
    for (let p = el; p && p !== document.body && p !== document.documentElement; p = p.parentElement) path.push(p);
    draw();
  }
  film.addEventListener('mousemove', aim);
  film.addEventListener('wheel', e => {
    e.preventDefault(); level = Math.max(0, Math.min(path.length - 1, level + (e.deltaY < 0 ? 1 : -1))); draw();
  }, {passive: false});
  film.addEventListener('contextmenu', e => { e.preventDefault(); stop(); });
  film.addEventListener('click', e => {
    e.preventDefault(); e.stopPropagation();
    aim(e);
    const t = target();
    stop();
    if (t && self.__novaPicked) self.__novaPicked(selector(t));
  });
  function key(e) { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); stop(); } }
  addEventListener('keydown', key, true);
})();
"""

SHOW_AGAIN_JS = """
(() => { const all = self.__novaSheets || {}, s = all[%s];
  if (s) document.adoptedStyleSheets = document.adoptedStyleSheets.filter(x => x !== s); })();
"""
HIDE_NOW_JS = """
(() => { const all = self.__novaSheets || (self.__novaSheets = {}), s = new CSSStyleSheet();
  s.replaceSync(%s); all[%s] = s; document.adoptedStyleSheets = [...document.adoptedStyleSheets, s]; })();
"""


SAVED = {}      # папка профиля -> cookies, которые лежали в ней при запуске


def read_saved_cookies(folder):
    """Имена cookies прошлых сеансов. Читать можно только ДО создания профиля:
    потом движок держит файл закрытым для всех. Сами значения зашифрованы и нам не нужны."""
    file = Path(folder) / "Cookies"
    if not file.exists():
        return
    try:
        with contextlib.closing(sqlite3.connect(f"{file.absolute().as_uri()}?mode=ro", uri=True, timeout=1)) as db:
            SAVED[str(Path(folder))] = set(db.execute("SELECT name, host_key, path FROM cookies"))
    except sqlite3.Error:
        pass                                    # файл занят или устарел: забудем только новые


def put_script(scripts, name, source, world=WORLD, frames=False):
    """Заменить (или убрать, если source пустой) именованный скрипт страницы или профиля."""
    for old in scripts.find(name):
        scripts.remove(old)
    if source:
        s = QWebEngineScript()
        s.setName(name)
        s.setSourceCode(source)
        s.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentCreation)
        s.setWorldId(world)
        s.setRunsOnSubFrames(frames)
        scripts.insert(s)


def good_selector(text):
    """Селектор приходит со страницы, поэтому проверяем: это должен быть просто селектор,
    а не попытка дописать свои стили или правила."""
    return isinstance(text, str) and 0 < len(text) <= 600 and not re.search(r"[{}@;\n\r]|/\*", text)


# ----------------------------------------------------------------------------

class Privacy(QObject):
    def __init__(self, nova):
        super().__init__(nova.app)
        self.nova = nova
        self.seed = random.getrandbits(31)      # новый при каждом запуске
        self.hidden = JsonStore("hidden.json", {})          # сайт -> селекторы скрытых элементов
        self.wipe = JsonStore("forget.json", {"hosts": []})  # чьи данные стереть при следующем заходе
        self.wipe.data.setdefault("hosts", [])
        self.upgraded = {}              # сайт -> когда мы перевели его на https
        self.trying = set()             # https выбрали мы сами, и он ещё ни разу не открылся
        self.http_only = set()          # сайты, у которых https не работает
        self.filtered = {}              # профили, где уже стоит фильтр cookies
        self.cookies = {}               # профиль -> его cookies, см. watch_cookies
        self.block_foreign = False
        self.empty_trash()

    @property
    def s(self):
        return self.nova.settings.data

    # --- настройки профиля -----------------------------------------------------

    def apply(self, profile):
        s, scripts = self.s, profile.scripts()
        put_script(scripts, "nova-gpc", GPC_JS if s["gpc"] else "", MAIN_WORLD, True)
        put_script(scripts, "nova-fp", FINGERPRINT_JS % self.seed if s["fingerprint"] else "", MAIN_WORLD, True)
        profile.settings().setAttribute(
            QWebEngineSettings.WebAttribute.WebRTCPublicInterfacesOnly, s["hide_local_ip"])
        self.watch_cookies(profile)
        self.block_foreign = s["block_foreign_cookies"]
        if self.block_foreign and id(profile) not in self.filtered:
            self.filtered[id(profile)] = profile
            profile.cookieStore().setCookieFilter(self.allow_cookie)

    def watch_cookies(self, profile):
        """Qt не умеет ответить «какие cookies есть у сайта»: он сообщает только о новых.
        Поэтому список ведём сами: старые прочитаны с диска (saved_cookies), новые — по сигналам.
        Значения не храним, для удаления хватает имени, сайта и пути."""
        if id(profile) in self.cookies:
            return
        folder = "" if profile.isOffTheRecord() else profile.persistentStoragePath()
        jar = self.cookies[id(profile)] = SAVED.pop(folder and str(Path(folder)), set())
        store = profile.cookieStore()

        def key(c):
            return bytes(c.name()).decode("utf-8", "replace"), c.domain(), c.path()

        store.cookieAdded.connect(lambda c: jar.add(key(c)))
        store.cookieRemoved.connect(lambda c: jar.discard(key(c)))

    def allow_cookie(self, request):
        return not (self.block_foreign and request.thirdParty)

    # --- запросы ------------------------------------------------------------------

    def on_request(self, info, url, kind):
        """Вызывается для каждого запроса. True — запрос отправлен по другому адресу."""
        s = self.s
        if s["gpc"]:
            info.setHttpHeader(b"Sec-GPC", b"1")
        if kind != MAIN_FRAME or bytes(info.requestMethod()) != b"GET":
            return False
        better = clean_url(url) if s["clean_links"] else url
        if s["https_first"] and self.can_upgrade(url):
            better = QUrl(better)
            better.setScheme("https")
        if better == url:
            return False
        info.redirect(better)
        return True

    def can_upgrade(self, url):
        host = url.host().lower()
        if url.scheme() != "http" or url.port() != -1 or "." not in host or host in self.http_only:
            return False
        if re.fullmatch(r"[\d.]+|\[.*\]|.*:.*", host) or host.endswith((".local", ".lan", ".home", ".internal")):
            return False                        # роутер и другие устройства в домашней сети
        if time.monotonic() - self.upgraded.get(host, -99) < 10:
            self.http_only.add(host)            # только что перевели, а сайт вернул обратно
            return False
        self.upgraded[host] = time.monotonic()
        self.trying.add(host)
        return True

    def typed(self, url):
        """Адрес набрали без http:// или https://. Начинаем с https, но это наша догадка,
        поэтому если защищённая версия не откроется, перейдём на http."""
        host = url.host().lower()
        if url.scheme() == "https" and url.port() == -1:
            if host in self.http_only:
                url = QUrl(url)
                url.setScheme("http")
            else:
                self.upgraded[host] = time.monotonic()
                self.trying.add(host)
        return url

    def http_fallback(self, url):
        """https не открылся. Если это мы сами его выбрали — вернуть адрес http."""
        host = url.host().lower()
        if url.scheme() != "https" or host not in self.trying:
            return None
        self.trying.discard(host)
        self.http_only.add(host)
        url = QUrl(url)
        url.setScheme("http")
        return url

    # --- перед загрузкой страницы ---------------------------------------------------

    def prepare(self, view, url):
        scripts, host = view.page().scripts(), url.host().lower()
        css = "\n".join(f"{x}{{display:none!important}}" for x in self.hidden_on(url))
        put_script(scripts, "nova-hide", ADD_CSS_JS % {
            "host": json.dumps(url.host()), "key": '"my"', "css": json.dumps(css)} if css else "")
        key = f"{view.container}|{host}"
        dirty = key in self.wipe.data["hosts"] and not view.win.private
        put_script(scripts, "nova-wipe",
                   f"if (location.hostname === {json.dumps(host)}) {{ {WIPE_JS} }}" if dirty else "")
        if dirty:
            self.wipe.data["hosts"].remove(key)
            self.wipe.save()

    # --- скрытые элементы --------------------------------------------------------------

    def hidden_on(self, url):
        return [x for x in self.hidden.data.get(host_key(url), []) if good_selector(x)]

    def start_picker(self, view, accent):
        view.page().runJavaScript(PICKER_JS % {"accent": accent}, WORLD)

    def hide(self, view, selector):
        site = host_key(view.url())
        if not site or not good_selector(selector):
            return False
        rules = self.hidden.data.setdefault(site, [])
        if selector not in rules:
            rules.append(selector)
            self.hidden.save()
        css = json.dumps(selector + "{display:none!important}")
        view.page().runJavaScript(HIDE_NOW_JS % (css, json.dumps(selector)), WORLD)
        return True

    def unhide(self, site, selector=None):
        """Вернуть один элемент или все сразу."""
        rules = self.hidden.data.get(site, [])
        left = [x for x in rules if selector is not None and x != selector]
        if left:
            self.hidden.data[site] = left
        else:
            self.hidden.data.pop(site, None)
        self.hidden.save()

    # --- забывание сайтов -----------------------------------------------------------------

    def forgets(self, url):
        return bool(url.host()) and base_domain(url.host()) in self.s["forget_sites"]

    def view_closed(self, view):
        """Вкладку закрывают. Если сайт просили забывать и других его вкладок нет — забываем."""
        url = view.effective_url()
        if view.win.private or url.scheme() not in ("http", "https") or not self.forgets(url):
            return False
        site = base_domain(url.host())
        for w in self.nova.windows:
            for v in w.all_views():
                if v is not view and v.container == view.container and not w.private \
                        and base_domain(v.effective_url().host()) == site:
                    return False
        self.forget(view, site)
        return True

    def forget(self, view, site):
        """Стереть cookies сайта сейчас, а остальные данные — сейчас и при следующем заходе."""
        hosts = {f"{view.container}|{h}" for h in view.hosts if base_domain(h) == site}
        hosts.add(f"{view.container}|{view.effective_url().host().lower()}")
        self.wipe.data["hosts"] = sorted(set(self.wipe.data["hosts"]) | hosts)
        self.wipe.save()
        if view.pending_url is None:
            view.page().runJavaScript(WIPE_JS, WORLD)
        profile = view.page().profile()
        for name, domain, path in list(self.cookies.get(id(profile), ())):
            host = domain.lstrip(".").lower()
            if host == site or host.endswith("." + site):
                cookie = QNetworkCookie(name.encode("utf-8"))
                cookie.setDomain(domain)
                cookie.setPath(path)
                profile.cookieStore().deleteCookie(cookie)

    @staticmethod
    def wait(ms):
        """Подождать, не останавливая движок: он успеет стереть cookies перед выходом."""
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    # --- контейнеры ---------------------------------------------------------------------------

    def container(self, ident):
        return next((c for c in self.s["containers"] if c["id"] == ident), None)

    def empty_trash(self):
        """Папки удалённых контейнеров стираем при запуске: пока браузер работает, они заняты."""
        for ident in self.s["containers_trash"]:
            if re.fullmatch(r"[0-9a-z]+", ident):
                shutil.rmtree(DATA / "containers" / ident, ignore_errors=True)
        if self.s["containers_trash"]:
            self.s["containers_trash"] = []
            self.nova.settings.save()


def make_container_profile(ident, app):
    from extensions import create_profile
    folder = DATA / "containers" / ident
    read_saved_cookies(folder / "profile")
    profile, _ = create_profile("nova-" + ident, str(folder / "profile"), str(folder / "cache"), app)
    profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.ForcePersistentCookies)
    profile.setHttpCacheMaximumSize(80 * 1024 * 1024)
    return profile
