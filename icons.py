"""Иконки интерфейса.

Берём их из шрифта Segoe Fluent Icons: он встроен в Windows 11, и именно им
нарисованы кнопки самой Windows и Edge. В Windows 10 есть похожий шрифт
Segoe MDL2 Assets с теми же кодами символов.

Каждая иконка рисуется в картинку трёх цветов: обычная, при наведении
(Active) и неактивная (Disabled). Qt сам выбирает нужную.
"""

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap

GLYPHS = {
    "back": "\uE72B", "forward": "\uE72A", "reload": "\uE72C", "stop": "\uE711",
    "plus": "\uE710", "close": "\uE711", "star": "\uE734", "star_on": "\uE735",
    "download": "\uE896", "more": "\uE712", "reader": "\uE736", "key": "\uE8D7",
    "search": "\uE721", "up": "\uE70E", "down": "\uE70D", "home": "\uE80F",
    "pin": "\uE718", "pin_on": "\uE840", "puzzle": "\uEA86", "shield": "\uEA18",
    "list": "\uE700", "side": "\uE90D", "swap": "\uE8AB", "open_tab": "\uE8A7",
    "min": "\uE921", "max": "\uE922", "restore": "\uE923", "win_close": "\uE8BB",
}
# Если шрифта с иконками нет — простые символы
FALLBACK = {
    "back": "←", "forward": "→", "reload": "↻", "stop": "✕", "plus": "+", "close": "✕",
    "star": "☆", "star_on": "★", "download": "⬇", "more": "⋯", "reader": "≣", "key": "⚿",
    "search": "⌕", "up": "˄", "down": "˅", "home": "⌂", "min": "–", "max": "□",
    "pin": "⚲", "pin_on": "⚲", "puzzle": "✦", "shield": "⛨", "list": "☰", "side": "◫", "swap": "⇄", "open_tab": "↗", "restore": "❐", "win_close": "✕",
}

_family = None


def family():
    global _family
    if _family is None:
        fams = QFontDatabase.families()
        _family = next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in fams), "")
    return _family


def _render(name, color, size, glyph_px):
    dpr = 2
    pix = QPixmap(size * dpr, size * dpr)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    fam = family()
    font = QFont(fam) if fam else QFont()
    font.setPixelSize(glyph_px)
    p.setFont(font)
    p.setPen(QColor(color))
    text = GLYPHS[name] if fam else FALLBACK[name]
    p.drawText(QRectF(0, 0, size, size), Qt.AlignmentFlag.AlignCenter, text)
    p.end()
    return pix


def icon(name, color="#9a9aa5", hover=None, disabled=None, size=16, glyph_px=None):
    hover, disabled = hover or color, disabled or color
    glyph_px = glyph_px or round(size * 0.9)
    ic = QIcon()
    ic.addPixmap(_render(name, color, size, glyph_px), QIcon.Mode.Normal)
    ic.addPixmap(_render(name, hover, size, glyph_px), QIcon.Mode.Active)
    ic.addPixmap(_render(name, disabled, size, glyph_px), QIcon.Mode.Disabled)
    return ic
