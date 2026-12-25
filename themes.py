"""Темы: цвета, скругления, плотность и шрифт интерфейса.

Тема задаёт шесть основных цветов, остальные (подсветка вкладки, цвет иконок,
бледный текст спящих вкладок...) вычисляются смешиванием. Поэтому новую тему
добавить просто: одна строка в THEMES.

look(private) возвращает словарь со всем, что нужно для рисования окна.
Приватные окна всегда тёмно-фиолетовые, чтобы их нельзя было спутать с обычными.
"""

from PyQt6.QtGui import QColor, QPalette

#            имя            тёмная?  фон        панель     наведение  граница    текст      бледный    акцент
THEMES = {
    "nova":     ("Nova",       True,  "#121317", "#1c1d22", "#2a2b31", "#26272d", "#e7e7ea", "#8b8b94", "#3d8bff"),
    "black":    ("Чёрная",     True,  "#000000", "#0e0e10", "#1e1e22", "#1c1c20", "#ededf0", "#85858d", "#3d8bff"),
    "graphite": ("Графит",     True,  "#1b1b1b", "#262626", "#353535", "#323232", "#e8e8e8", "#979797", "#a3a9b8"),
    "ocean":    ("Океан",      True,  "#0b1622", "#122233", "#1d344a", "#1a2e42", "#e1ebf4", "#7d94a9", "#3fb6e8"),
    "forest":   ("Лес",        True,  "#0f1813", "#17241c", "#23372b", "#203127", "#e2ece5", "#82988a", "#4cc38a"),
    "plum":     ("Слива",      True,  "#1a1016", "#281923", "#3b2634", "#352230", "#f1e6ec", "#a08794", "#ec7fb0"),
    "coffee":   ("Кофе",       True,  "#1a1511", "#272019", "#392f26", "#332a21", "#efe6dc", "#a09080", "#e0a15a"),
    "light":    ("Светлая",    False, "#e6e8ee", "#ffffff", "#eceef3", "#dadde5", "#1d1f25", "#6b6f7a", "#2f6fe8"),
    "sand":     ("Песок",      False, "#e8dcc7", "#f9f2e6", "#ece1ce", "#dccfb8", "#3d3226", "#7d6d59", "#b06a2c"),
    "mint":     ("Мята",       False, "#d9e9e1", "#f7fcf9", "#e3f0ea", "#c9ddd3", "#1c2b25", "#5e756b", "#1f9d72"),
}
PRIVATE = ("Приватная", True, "#15121b", "#1f1a28", "#2b2437", "#2b2437", "#e9e6ef", "#8e879b", "#a77bff")

ACCENTS = {
    "#3d8bff": "Синий", "#22b8cf": "Бирюзовый", "#2fb170": "Зелёный", "#e0a52b": "Жёлтый",
    "#f0743e": "Оранжевый", "#e5484d": "Красный", "#ec6fa9": "Розовый", "#8e6cf0": "Фиолетовый",
}
CORNERS = {"sharp": ("Прямые", 0.0), "normal": ("Обычные", 1.0), "round": ("Круглые", 1.6)}
FONT_SIZES = {"small": ("Мелкий", 8.5), "normal": ("Обычный", 9.5), "large": ("Крупный", 11.0)}


def mix(a, b, k):
    """Смешать два цвета: k=0 — только a, k=1 — только b."""
    a, b = QColor(a), QColor(b)
    parts = [round(x + (y - x) * k) for x, y in
             zip((a.red(), a.green(), a.blue()), (b.red(), b.green(), b.blue()))]
    return "#%02x%02x%02x" % tuple(parts)


def is_dark(color):
    c = QColor(color)
    return 0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue() < 140


def from_color(base):
    """«Своя» тема: из одного цвета фона получаем все остальные."""
    base = QColor(base).name() if QColor(base).isValid() else "#1d2430"
    dark = is_dark(base)
    text = mix(base, "#ffffff" if dark else "#000000", 0.88)
    if dark:
        panel, hover, border = (mix(base, "#ffffff", k) for k in (0.05, 0.13, 0.11))
    else:
        panel, hover, border = mix(base, "#ffffff", 0.7), mix(base, "#ffffff", 0.35), mix(base, "#000000", 0.08)
    return ("Своя", dark, base, panel, hover, border, text, mix(base, text, 0.55), "#3d8bff")


def theme_row(name, settings, system_dark=True):
    if name == "auto":
        name = "nova" if system_dark else "light"
    if name == "custom":
        return from_color(settings["custom_color"])
    return THEMES.get(name, THEMES["nova"])


def _look(row, accent, settings):
    _, dark, bg, panel, hover, border, text, muted, own = row
    accent = accent if accent and QColor(accent).isValid() else own
    corner = CORNERS.get(settings["corners"], CORNERS["normal"])[1]
    return {
        "dark": dark, "bg": bg, "panel": panel, "hover": hover, "border": border,
        "text": text, "muted": muted, "accent": accent,
        "on_accent": "#ffffff" if is_dark(accent) or QColor(accent).lightness() < 165 else "#14151a",
        "tab_hover": mix(bg, panel, 0.6), "field_hover": mix(bg, panel, 0.35),
        "close_hover": mix(panel, text, 0.16), "line": mix(panel, text, 0.3),
        "sleep": mix(muted, bg, 0.4), "icon": mix(text, panel, 0.14),
        "icon_hover": text, "icon_off": mix(muted, panel, 0.6),
        "corner": corner, "compact": bool(settings["compact"]),
        "font": FONT_SIZES.get(settings["ui_font"], FONT_SIZES["normal"])[1],
    }


_looks = {}


def update(settings, system_dark):
    """Пересчитать оформление по настройкам."""
    row = theme_row(settings["theme"], settings, system_dark)
    _looks[False] = _look(row, settings["accent"], settings)
    _looks[True] = _look(PRIVATE, "", settings)


def look(private=False):
    return _looks[private]


def palette():
    """Цвета для стандартных диалогов Qt (сообщения, выбор цвета...)."""
    c = look()
    p = QPalette()
    R = QPalette.ColorRole
    for role, color in {
        R.Window: c["bg"], R.WindowText: c["text"], R.Base: c["panel"],
        R.AlternateBase: c["bg"], R.Text: c["text"], R.Button: c["hover"],
        R.ButtonText: c["text"], R.Highlight: c["accent"], R.HighlightedText: c["on_accent"],
        R.ToolTipBase: c["panel"], R.ToolTipText: c["text"], R.PlaceholderText: c["muted"],
    }.items():
        p.setColor(role, QColor(color))
    return p


def start_css(settings, background_version=""):
    """Стили стартовой страницы, которые зависят от темы и настроек."""
    c = look()
    css = [":root{color-scheme:%s;--bg:%s;--panel:%s;--hover:%s;--border:%s;--text:%s;--muted:%s;--accent:%s;--r:%s}" % (
        "dark" if c["dark"] else "light", c["bg"], c["panel"], c["hover"], c["border"], c["text"],
        c["muted"], c["accent"], c["corner"])]
    if not settings["animations"]:
        css.append(":root{--motion:0}")
    page = "body:not(.private)"
    if settings["start_bg"] == "gradient":
        css.append(page + "{background:radial-gradient(130% 95% at 50% 0,"
                   "color-mix(in srgb,var(--accent) 26%,var(--bg)),var(--bg) 72%) fixed}")
    elif settings["start_bg"] == "image" and background_version:
        css.append(page + "{background:linear-gradient(#0005,#0005),url('nova:background?v=%s') center/cover fixed}"
                   % background_version)
        css.append(page + " .tile>span," + page + " .clock{color:#fff;text-shadow:0 1px 4px #000a}")
    if not settings["start_tiles"]:
        css.append(".tiles{display:none!important}")
    if settings["start_clock"]:
        css.append(".clock{display:block!important}")
    return "\n".join(css)
