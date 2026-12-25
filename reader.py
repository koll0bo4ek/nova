"""Режим чтения: из страницы вынимается только текст статьи.

Идея та же, что у Firefox Reader View (библиотека Readability):
  * каждый абзац <p> с длинным текстом даёт «очки» своему родителю и деду;
  * побеждает элемент, набравший больше всего очков: это и есть статья;
  * её копия очищается: остаются только безопасные теги (абзацы, заголовки,
    списки, картинки, ссылки), а скрипты, стили, кнопки и реклама выкидываются.
"""

import html
import json
import secrets

EXTRACT_JS = r"""
(function () {
  const scores = new Map();
  for (const p of document.querySelectorAll('p, pre, blockquote')) {
    const text = p.innerText ? p.innerText.trim() : '';
    if (text.length < 40) continue;
    const score = 1 + text.split(/[,，]/).length + Math.min(text.length / 100, 10);
    let el = p.parentElement, w = 1;
    for (let d = 0; el && d < 3; d++, el = el.parentElement, w /= 2)
      scores.set(el, (scores.get(el) || 0) + score * w);
  }
  let best = null, bestScore = 0;
  for (const [el, s] of scores) {
    const textLen = (el.innerText || '').length || 1;
    let linkLen = 0;
    for (const a of el.querySelectorAll('a')) linkLen += (a.innerText || '').length;
    const score = s * (1 - linkLen / textLen);       // меньше ссылок — больше похоже на статью
    if (score > bestScore) { bestScore = score; best = el; }
  }
  if (!best) return null;

  const KEEP = new Set(['P','H1','H2','H3','H4','H5','H6','UL','OL','LI','PRE','CODE',
    'BLOCKQUOTE','FIGURE','FIGCAPTION','IMG','A','EM','STRONG','B','I','BR','HR','TABLE',
    'THEAD','TBODY','TR','TD','TH','SUP','SUB','DL','DT','DD','MARK','S','U','SMALL','DIV',
    'SECTION','ARTICLE','SPAN']);
  const DROP = new Set(['SCRIPT','STYLE','NOSCRIPT','IFRAME','FORM','BUTTON','INPUT','SELECT',
    'TEXTAREA','NAV','ASIDE','FOOTER','HEADER','SVG','CANVAS','VIDEO','AUDIO','OBJECT',
    'EMBED','DIALOG','TEMPLATE','LINK','META']);
  const JUNK = /(share|social|comment|related|promo|advert|banner|subscribe|newsletter|cookie|popup|sidebar|footer|breadcrumb|\bads?\b|sponsor|editsection|mw-jump|noprint|reference-edit)/i;

  function safeUrl(u) {
    try { const x = new URL(u, location.href); return /^https?:$/.test(x.protocol) ? x.href : null; }
    catch (e) { return null; }
  }
  function clean(node) {
    if (node.nodeType === 3) return document.createTextNode(node.textContent);
    if (node.nodeType !== 1) return null;
    const tag = node.tagName;
    if (DROP.has(tag) || node.hidden || node.getAttribute('aria-hidden') === 'true') return null;
    const cls = (typeof node.className === 'string' ? node.className : '') + ' ' + (node.id || '');
    if (node !== best && JUNK.test(cls)) return null;
    let out;
    if (!KEEP.has(tag)) out = document.createDocumentFragment();
    else {
      const name = (tag === 'SECTION' || tag === 'ARTICLE') ? 'div' : tag.toLowerCase();
      out = document.createElement(name);
      if (tag === 'A') { const h = safeUrl(node.getAttribute('href') || ''); if (h) out.setAttribute('href', h); }
      if (tag === 'IMG') {
        const src = safeUrl(node.currentSrc || node.getAttribute('src') || node.getAttribute('data-src') || '');
        if (!src) return null;
        out.setAttribute('src', src);
        out.setAttribute('alt', node.getAttribute('alt') || '');
      }
    }
    for (const child of node.childNodes) { const c = clean(child); if (c) out.appendChild(c); }
    return out;
  }
  const box = document.createElement('div');
  const cleaned = clean(best);
  if (!cleaned) return null;
  box.appendChild(cleaned);
  const meta = n => { const m = document.querySelector(`meta[property="${n}"], meta[name="${n}"]`); return m ? m.content : ''; };
  return JSON.stringify({
    title: meta('og:title') || document.title,
    byline: meta('author'),
    site: meta('og:site_name') || location.hostname,
    html: box.innerHTML,
    article: !!document.querySelector('article') || meta('og:type') === 'article',
    length: (box.innerText || box.textContent).length,
  });
})();
"""

PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="script-src 'nonce-%(nonce)s'; object-src 'none'; frame-src 'none'">
<title>%(title)s</title>
<style>
:root{--bg:#1b1c21;--fg:#dcdce3;--muted:#8d8d99;--link:#a99bff;--size:20px;--width:42em}
body.light{--bg:#fbfbf8;--fg:#1f1f24;--muted:#6b6b75;--link:#5a3fe0}
body.sepia{--bg:#f4ecd8;--fg:#433422;--muted:#7a6a55;--link:#8a4b10}
html{background:var(--bg)}
body{background:var(--bg);color:var(--fg);font:var(--size)/1.7 Georgia,"Times New Roman",serif;
 margin:0;padding:72px 24px 120px;transition:background .2s,color .2s}
main{max-width:var(--width);margin:0 auto}
.site{font:13px "Segoe UI",sans-serif;color:var(--muted);text-transform:uppercase;letter-spacing:.12em}
h1.title{font:700 2em/1.2 "Segoe UI",sans-serif;margin:.3em 0 .2em}
.byline{font:14px "Segoe UI",sans-serif;color:var(--muted);margin-bottom:2.2em}
h2,h3,h4{font-family:"Segoe UI",sans-serif;line-height:1.3;margin-top:1.8em}
a{color:var(--link)}
img{max-width:100%%;height:auto;border-radius:8px;display:block;margin:1.2em auto}
pre{background:#0002;padding:14px;border-radius:8px;overflow:auto;font-size:.8em}
code{font-family:Consolas,monospace;font-size:.88em}
blockquote{border-left:3px solid var(--link);margin:1.2em 0;padding:.2em 1.2em;color:var(--muted)}
table{border-collapse:collapse;font-size:.85em}td,th{border:1px solid #8884;padding:4px 8px}
figcaption{font-size:.8em;color:var(--muted);text-align:center}
.bar{position:fixed;top:14px;right:18px;display:flex;gap:6px;font:13px "Segoe UI",sans-serif}
.bar button{background:#8882;color:var(--fg);border:1px solid #8884;border-radius:8px;
 padding:6px 11px;cursor:pointer;font:inherit}
.bar button:hover{border-color:var(--link)}
</style></head>
<body class="%(theme)s">
<div class="bar">
 <button data-a="smaller" title="Мельче">A−</button><button data-a="bigger" title="Крупнее">A+</button>
 <button data-t="dark">Тёмная</button><button data-t="sepia">Сепия</button><button data-t="light">Светлая</button>
</div>
<main>
 <div class="site">%(site)s · %(minutes)s мин чтения</div>
 <h1 class="title">%(title)s</h1>
 <div class="byline">%(byline)s</div>
 %(content)s
</main>
<script nonce="%(nonce)s">
let size = 20;
document.querySelector('.bar').addEventListener('click', e => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.a) { size = Math.max(14, Math.min(30, size + (b.dataset.a === 'bigger' ? 2 : -2)));
    document.documentElement.style.setProperty('--size', size + 'px'); }
  if (b.dataset.t) document.body.className = b.dataset.t === 'dark' ? '' : b.dataset.t;
});
</script>
</body></html>
"""


def build_page(data, dark=True):
    """data — то, что вернул EXTRACT_JS. Возвращает HTML страницы для чтения."""
    content = data["html"]
    if len(content) > 1_500_000:          # setHtml не принимает больше ~2 МБ
        content = content[:1_500_000]
    return PAGE % {
        "theme": "" if dark else "light",
        "nonce": secrets.token_urlsafe(16),
        "title": html.escape(data.get("title") or ""),
        "site": html.escape(data.get("site") or ""),
        "byline": html.escape(data.get("byline") or ""),
        "minutes": max(1, round(data.get("length", 0) / 1100)),   # ~1100 знаков в минуту
        "content": content,
    }


def parse(result):
    if not result:
        return None
    try:
        data = json.loads(result)
    except (TypeError, ValueError):
        return None
    if data.get("length", 0) < 400:      # слишком мало текста — это не статья
        return None
    return data
