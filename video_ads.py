"""Реклама внутри роликов и рекламные окна, которые выскакивают по щелчку.

Обычный блокировщик (blocker.py) здесь бессилен: YouTube отдаёт рекламу с тех же
серверов, что и сами видео, и по адресу её не отличить. Поэтому действуем изнутри:
маленький скрипт попадает в страницу раньше скриптов сайта и вмешивается в работу плеера.

* YouTube. Как только началась реклама, глушим её и перематываем в конец. Можно
  было бы вырезать рекламу из данных плеера совсем, но тогда сервер YouTube
  придерживает КАЖДЫЙ ролик секунд на 12-15. А после «просмотренной» рекламы
  следующие ролики он какое-то время отдаёт без неё и без задержки.
* Другие плееры, например на сайтах с фильмами. Почти все они узнают о рекламе из
  ответа в формате VAST. Подменяем его на «рекламы нет».

Если реклама вшита прямо в видеофайл, убрать её так нельзя.
"""

import re

PLAYER_JS = r"""
(() => {
  if (self.__novaVideoAds) return;
  Object.defineProperty(self, '__novaVideoAds', {value: true});

  if (/(^|\.)(youtube|youtube-nocookie)\.com$/.test(location.hostname)) {
    // ---------------------------------------------------------------- YouTube
    let was = null;             // видео, у которого мы выключили звук на время рекламы
    setInterval(() => {
      const p = document.querySelector('.html5-video-player.ad-showing');
      if (!p) {
        if (was) { was.muted = false; was = null; }
        return;
      }
      p.querySelector('.ytp-skip-ad-button, .ytp-ad-skip-button-modern, .ytp-ad-skip-button')?.click();
      const v = p.querySelector('video');
      if (!v) return;
      if (!v.muted) { v.muted = true; was = v; }
      // readyState 3: первые кадры уже есть. Если перемотать раньше, плеер зависает на 5-10 секунд
      if (v.readyState >= 3 && isFinite(v.duration) && v.currentTime < v.duration - 0.2)
        v.currentTime = v.duration;
    }, 100);

    const css = new CSSStyleSheet();
    css.replaceSync('ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, ytd-companion-slot-renderer, ' +
      '#masthead-ad, #player-ads, .ytp-ad-overlay-container, ytm-promoted-sparkles-web-renderer ' +
      '{display: none !important} ytd-rich-item-renderer:has(ytd-ad-slot-renderer) {display: none !important} ' +
      '.ad-showing .html5-video-container {opacity: 0 !important} ' +
      '.html5-video-player.ad-showing::after {content: "Пропускаю рекламу…"; position: absolute; inset: 0; ' +
      'display: grid; place-items: center; color: #aaa; font: 16px "Segoe UI", sans-serif; pointer-events: none}');
    document.adoptedStyleSheets = [...document.adoptedStyleSheets, css];
    return;
  }

  // ------------------------------------------------------------ другие плееры
  const AD = /^\s*(?:<\?xml[^>]*>\s*)?(?:<!--[\s\S]{0,400}?-->\s*)*<(VAST|vmap:VMAP)\b/i;
  const NONE = {
    VAST: '<?xml version="1.0" encoding="UTF-8"?><VAST version="3.0"></VAST>',
    'VMAP:VMAP': '<?xml version="1.0" encoding="UTF-8"?>' +
      '<vmap:VMAP xmlns:vmap="http://www.iab.net/videosuite/vmap" version="1.0"></vmap:VMAP>'};
  const text = t => { const m = typeof t === 'string' && AD.exec(t); return m ? NONE[m[1].toUpperCase()] : t; };
  const xml = d => {
    const none = d && d.documentElement && NONE[d.documentElement.nodeName.toUpperCase()];
    return none ? new DOMParser().parseFromString(none, 'text/xml') : d;
  };
  const X = XMLHttpRequest.prototype;
  const wrap = (name, fix) => {
    const old = Object.getOwnPropertyDescriptor(X, name);
    if (old && old.get) Object.defineProperty(X, name, {...old, get() { return fix(old.get.call(this)); }});
  };
  wrap('responseText', text);
  wrap('responseXML', xml);
  wrap('response', r => typeof r === 'string' ? text(r) : r instanceof Document ? xml(r) : r);
  const read = Response.prototype.text;
  Response.prototype.text = function () { return read.call(this).then(text); };
})();
"""

POPUP_RULE = re.compile(r"\|\|([\w-]+(?:\.[\w-]+)+)\^?\$([\w,~-]+)")


def popup_domains(lists):
    """Из списков фильтров: сайты, у которых любое всплывающее окно — реклама.

    Библиотека adblock правила «popup» пропускает, поэтому собираем их сами. Правила
    с условием domain=... сюда не попадают: они действуют только на отдельных сайтах."""
    found = set()
    for text in lists:
        for line in text.splitlines():
            m = POPUP_RULE.fullmatch(line.strip())
            if m and "popup" in m[2].split(","):
                found.add(m[1].lower())
    return found


def listed(host, domains):
    """Есть ли сайт или его «родитель» в наборе: a.b.com проверяется как a.b.com и b.com."""
    parts = host.lower().split(".")
    return any(".".join(parts[i:]) in domains for i in range(len(parts) - 1))
