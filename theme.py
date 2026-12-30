"""Interface colours: a white light theme by default, a dark theme, and a custom accent colour.

Everything that paints the desktop interface takes its colours from one palette
built here, so a theme change is a single stylesheet swap plus recoloured icons.
"""
from __future__ import annotations

import re
from string import Template

DEFAULT_ACCENT = "#2466AE"
MODES = {"light": "浅色（白色菜单）", "dark": "深色"}
# Ready-made theme colours; any other colour can be chosen as a custom accent.
ACCENTS = {"海蓝": "#2466AE", "青绿": "#0E7C86", "松绿": "#2E7D4F", "葡萄紫": "#6A4FC4", "琥珀橙": "#B8621B", "玫红": "#B83A6B"}


BACKGROUNDS = {"theme": "跟随主题", "custom": "自定义图片", "none": "不使用背景图"}
DEFAULT_CARD_OPACITY = 90


def defaults():
    return {"mode": "light", "accent": DEFAULT_ACCENT, "pack": "", "background": "theme", "background_file": "",
            "card_opacity": DEFAULT_CARD_OPACITY, "glass_tint": ""}


def settings(value):
    """A saved theme with anything unknown replaced by the default.

    `pack` names a theme pack (colours, icons, background, sound); `background`
    says where the window background comes from; `background_file` is the user's
    own image inside Bridge's data; `card_opacity` lets a background show through.
    """
    value = value if isinstance(value, dict) else {}
    accent, pack, file, opacity = value.get("accent"), value.get("pack"), value.get("background_file"), value.get("card_opacity")
    tint = value.get("glass_tint")
    return {"mode": value.get("mode") if value.get("mode") in MODES else "light",
            "accent": accent.upper() if isinstance(accent, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", accent) else DEFAULT_ACCENT,
            "pack": pack if isinstance(pack, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", pack) else "",
            "background": value.get("background") if value.get("background") in BACKGROUNDS else "theme",
            "background_file": file if isinstance(file, str) and re.fullmatch(r"custom-[0-9a-f]{12}\.(jpg|png)", file) else "",
            "card_opacity": (min(100, max(10, int(opacity))) if isinstance(opacity, (int, float)) and not isinstance(opacity, bool)
                             else DEFAULT_CARD_OPACITY),
            # The user's own colour inside the glass of a glass-style theme; empty means the theme's.
            "glass_tint": tint.upper() if isinstance(tint, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", tint) else ""}


def rgb(colour):
    return tuple(int(colour[index:index + 2], 16) for index in (1, 3, 5))


def mix(first, second, amount):
    """Blend `amount` of the second colour into the first."""
    return "#" + "".join(f"{round(a + (b - a) * amount):02X}" for a, b in zip(rgb(first), rgb(second)))


def luminance(colour):
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (channel(value) for value in rgb(colour))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(first, second):
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def readable(colour, background, minimum=4.5):
    """Move a colour toward black or white, whichever reads better, until text in it can be read on the background."""
    toward = "#000000" if contrast("#000000", background) >= contrast("#FFFFFF", background) else "#FFFFFF"
    for step in range(0, 21):
        candidate = mix(colour, toward, step / 20)
        if contrast(candidate, background) >= minimum:
            return candidate
    return toward


LIGHT = {"window": "#E9EFF6", "surface": "#FFFFFF", "inset": "#F6F9FC", "border": "#D3DEEA", "border_strong": "#BCCBDE",
         "text": "#192E47", "muted": "#60758C", "heading": "#173D68", "control": "#FAFCFF", "disabled_text": "#9CACBD",
         "disabled_bg": "#E5EBF2", "menubar": "#FFFFFF", "menu": "#FFFFFF", "statusbar": "#DDE7F1",
         "terminal_bg": "#172F48", "terminal_text": "#D6E7F8", "tab": "#DFE8F2",
         "good_bg": "#D5F0E3", "good_text": "#17694C", "warn_bg": "#FFE9A8", "warn_text": "#7A5200",
         "attention_bg": "#FFF2BD", "attention_text": "#956600", "shadow": "23,61,104", "shadow_strength": "1"}
DARK = {"window": "#0F1722", "surface": "#18222F", "inset": "#111A25", "border": "#2B3A4D", "border_strong": "#3A4B61",
        "text": "#E3ECF6", "muted": "#93A6BB", "heading": "#F0F5FB", "control": "#1E2A39", "disabled_text": "#5F7186",
        "disabled_bg": "#18212C", "menubar": "#18222F", "menu": "#1B2633", "statusbar": "#131C27",
        "terminal_bg": "#0B121B", "terminal_text": "#D6E7F8", "tab": "#131C27",
        "good_bg": "#173A2E", "good_text": "#8FE0BD", "warn_bg": "#4A3A0E", "warn_text": "#FFD978",
        "attention_bg": "#4A3A0E", "attention_text": "#FFD978", "shadow": "0,0,0", "shadow_strength": "2.2"}


def glass_body(colour, behind):
    """How dense a see-through pill of this colour has to be for its label, and the label's colour.

    The pill is as clear as it can be while a white label still stands out; a colour too light for
    white at any density gets a dark label instead.
    """
    for density in (50, 56, 62, 68, 74, 80):
        if contrast("#FFFFFF", mix(behind, colour, density / 100)) >= 2.3:
            return density, "#FFFFFF"
    return 50, "#17202E"


def palette(value=None, pack=None):
    """All colours of the interface for one saved theme.

    A theme pack decides the mode and accent and may replace base colours;
    everything derived (hover, selection, readable text) is still computed here.
    """
    theme = settings(value)
    if pack:
        theme = {**theme, "mode": pack["mode"], "accent": pack["accent"]}
    accent, dark = theme["accent"], theme["mode"] == "dark"
    base = dict(DARK if dark else LIGHT)
    if pack:
        base.update(pack.get("colors", {}))
    glass = bool(pack) and pack.get("style") == "glass"
    wash = 0
    if glass:
        # The cards are tinted glass over the background. Work out roughly what colour that makes, so text,
        # inputs and borders suit whatever colour the user puts in the glass.
        raw = value if isinstance(value, dict) else {}
        strength = theme["card_opacity"] if "card_opacity" in raw else pack["glass"]["opacity"]
        tint = theme["glass_tint"] or pack["glass"]["tint"]
        behind = base["window"]
        if (contrast("#FFFFFF", tint) > contrast("#000000", tint)) != dark:
            # A glass colour on the other side (a dark colour in a light theme, or the reverse): the whole
            # interface takes the matching mode, so menus and dialogs stay readable too, and the glass is
            # backed by that mode's window colour so the picture behind it cannot wash the text out.
            dark = not dark
            base = dict(DARK if dark else LIGHT)
            behind, wash = mix(behind, base["window"], 0.6), 153
        surface = mix(behind, tint, strength / 100)
        # Wells and buttons move away from the text colour, so a colour near the middle stays readable.
        base.update(surface=surface, inset=mix(surface, "#000000" if dark else "#FFFFFF", 0.22 if dark else 0.55),
                    control=mix(surface, "#000000" if dark else "#FFFFFF", 0.10 if dark else 0.65),
                    border=mix(surface, "#FFFFFF", 0.22 if dark else 0.60),
                    border_strong=mix(surface, "#FFFFFF" if dark else "#000000", 0.32 if dark else 0.14),
                    disabled_bg=mix(surface, "#808080", 0.12), disabled_text=mix(surface, "#FFFFFF" if dark else "#000000", 0.38))
        theme = {**theme, "mode": "dark" if dark else "light"}
        # The reply area is a pane of coloured glass: the theme's glow colours, deepened for a dark glass colour.
        glow = [mix(colour, "#0E1020", 0.68) if dark else colour for colour in pack["glass"]["glow"]]
        base["terminal_bg"] = glow[1]
        base["terminal_text"] = "#F5F2FF" if dark else "#1F1B3D"
        for colour in glow:
            base["terminal_text"] = readable(base["terminal_text"], colour, 7)
        base.update(shadow="0,0,0" if dark else "74,64,104", shadow_strength="1.6" if dark else "1")
    if pack:
        # Text has to stay readable on whatever surface a pack chooses.
        for key, minimum in (("text", 7), ("heading", 4.5), ("muted", 4.5)):
            base[key] = readable(base[key], base["surface"], minimum)
            base[key] = readable(base[key], base["inset"], 4.5)
        base["terminal_text"] = readable(base["terminal_text"], base["terminal_bg"], 7)
    surface = base["surface"]
    on_accent = "#FFFFFF" if contrast("#FFFFFF", accent) >= 3 else "#10202F"
    base.update(
        mode=theme["mode"], accent=accent, on_accent=on_accent,
        accent_hover=mix(accent, "#FFFFFF" if dark else "#000000", 0.14),
        # Soft washes of the accent for hover, selection and the idle status pill.
        accent_soft=mix(surface, accent, 0.22 if dark else 0.14),
        accent_wash=mix(surface, accent, 0.36 if dark else 0.26),
        selection=mix(surface, accent, 0.45 if dark else 0.32),
        accent_text=readable(accent, surface),
        focus=readable(accent, surface, 3),
        # The alert chip stays amber in every theme: it means "a reply is waiting".
        chip_bg="#FFD24A", chip_text="#17355A")
    base["inset_fill"], base["terminal_fill"] = base["inset"], base["terminal_bg"]
    second = pack["glass"]["second"] if glass else accent
    base.update(style="glass" if glass else "flat",
                glass_tint=(theme["glass_tint"] or pack["glass"]["tint"]) if glass else surface,
                glass_second=second, second_light=mix(second, "#FFFFFF", 0.30),
                on_second="#FFFFFF" if contrast("#FFFFFF", second) >= 3 else "#10202F",
                glass_wash=str(wash), accent_light=mix(accent, "#FFFFFF", 0.30))
    if glass:
        # The action pills are coloured glass you can see through.
        accent_density, on_accent = glass_body(accent, surface)
        second_density, on_second = glass_body(second, surface)
        base.update(on_accent=on_accent, on_second=on_second, accent_glass=str(accent_density), second_glass=str(second_density))

        def alpha(colour, amount):
            red, green, blue = rgb(colour)
            return f"rgba({red}, {green}, {blue}, {amount})"
        # Raised white pills on a light glass, slightly lifted pills on a dark one; wells are clearer glass.
        pill = "#FFFFFF" if not dark else mix(surface, "#FFFFFF", 0.16)
        base.update(pill=alpha(pill, 236), pill_hover=alpha(mix(pill, accent, 0.10), 245), pill_off=alpha(pill, 120),
                    rim=alpha("#FFFFFF", 215 if not dark else 70), well=alpha("#FFFFFF" if not dark else "#000000", 92 if not dark else 70),
                    well_focus=alpha("#FFFFFF" if not dark else "#000000", 150 if not dark else 110),
                    accent_off=alpha(accent, 120), second_off=alpha(second, 120),
                    terminal_fill="qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 %s, stop:0.5 %s, stop:1 %s)"
                                  % tuple(alpha(colour, 232) for colour in glow))
    return base


def see_through(colours, opacity):
    """The same palette with the input areas let through to a background image by `opacity` percent."""
    if opacity >= 100 or colours.get("style") == "glass":
        return colours   # Glass themes bring their own see-through wells.
    red, green, blue = rgb(colours["inset"])
    return {**colours, "inset_fill": f"rgba({red}, {green}, {blue}, {round(255 * opacity / 100)})"}


QSS = Template("""
QWidget { color: $text; font-family: 'Microsoft YaHei UI'; font-size: 13px; }
QMainWindow, QDialog { background: $window; }
QFrame#appbar { background: $surface; border-bottom: 1px solid $border; }
QLabel#brand { font-size: 22px; font-weight: 700; color: $heading; }
QLabel#subtitle, QLabel#muted { color: $muted; }
QLabel#muted[attention="true"] { color: $attention_text; background: $attention_bg; padding: 3px 5px; border-radius: 4px; font-weight: 600; }
QLabel#section { font-size: 16px; font-weight: 600; }
QLabel#badge { background: $accent_soft; color: $accent_text; padding: 3px 12px; border-radius: 11px; font-weight: 600; }
QLabel#badge[tone="busy"] { background: $accent; color: $on_accent; }
QLabel#badge[tone="good"] { background: $good_bg; color: $good_text; }
QLabel#badge[tone="warn"] { background: $warn_bg; color: $warn_text; }
QLabel#newReply { background: $chip_bg; color: $chip_text; padding: 3px 10px; border-radius: 10px; font-weight: 700; }
QPlainTextEdit { background: $inset_fill; border: 1px solid $border; border-radius: 8px;
    padding: 12px; selection-background-color: $selection; }
QPlainTextEdit:focus { background: $surface; border: 1px solid $focus; }
QPlainTextEdit#terminal { background: $terminal_bg; color: $terminal_text; font-family: Consolas; font-size: 14px; }
QSplitter#conversationSplitter::handle:vertical { background: transparent; border-radius: 3px; margin: 2px 0; }
QSplitter#conversationSplitter::handle:vertical:hover { background: $accent_wash; }
QLineEdit, QComboBox { background: $surface; border: 1px solid $border_strong; border-radius: 5px;
    padding: 7px 9px; min-height: 20px; }
QComboBox::drop-down { width: 24px; border: 0; }
QComboBox QAbstractItemView { background: $menu; color: $text; selection-background-color: $accent_soft; selection-color: $text; }
QPushButton { background: $control; border: 1px solid $border_strong; border-radius: 6px;
    padding: 9px 15px; font-weight: 500; }
QPushButton:hover { background: $accent_soft; border-color: $focus; }
QPushButton:pressed { background: $accent_wash; }
QPushButton#primary { background: $accent; color: $on_accent; border-color: $accent; font-weight: 600; }
QPushButton#primary:hover { background: $accent_hover; }
QPushButton#replyTranslate:checked { background: $accent; color: $on_accent; border-color: $accent; }
QPushButton#swatch { padding: 0; min-width: 34px; max-width: 34px; min-height: 26px; max-height: 26px; border-radius: 6px; }
QPushButton:disabled { color: $disabled_text; background: $disabled_bg; border-color: $border; }
QToolButton { color: $text; }
QListWidget { background: transparent; border: 0; outline: 0; }
QListWidget::item { padding: 11px 7px; border-bottom: 1px solid $border; }
QListWidget::item:selected { background: $accent_wash; color: $heading; border-radius: 4px; }
QListWidget#attachments::item { padding: 0; border-bottom: 1px solid $border; }
QTabWidget::pane { border: 0; padding: 12px 2px; }
QTabBar::tab { padding: 10px 22px; background: $tab; color: $text; }
QTabBar::tab:selected { background: $surface; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }
QCheckBox, QRadioButton { spacing: 7px; }
QStatusBar { background: $statusbar; }
QMenuBar { background: $menubar; padding: 3px 8px; border-bottom: 1px solid $border; }
QMenuBar::item { padding: 6px 12px; border-radius: 6px; background: transparent; }
QMenuBar::item:selected { background: $accent_soft; }
QMenu { background: $menu; border: 1px solid $border_strong; padding: 6px; }
QMenu::item { padding: 8px 28px 8px 16px; border-radius: 6px; }
QMenu::item:selected { background: $accent_soft; color: $heading; }
QMenu::item:disabled { color: $disabled_text; }
QMenu::icon { left: 10px; }
QMenu::indicator { left: 11px; width: 14px; height: 14px; }
QMenu::separator { height: 1px; background: $border; margin: 5px 8px; }
QComboBox#modelSelector { padding-right: 36px; }
QComboBox#modelSelector::drop-down { width: 32px; background: $inset;
    border-left: 1px solid $border_strong; border-top-right-radius: 4px; border-bottom-right-radius: 4px; }
QComboBox#modelSelector::down-arrow { image: none; }
QWidget#devicePanel { background: $window; color: $text; }
QWidget#devicePanel QLabel { color: $text; font-size: 13px; }
QWidget#devicePanel QPushButton { padding: 8px 12px; border: 1px solid $border_strong; border-radius: 5px; background: $surface; color: $accent_text; }
QWidget#devicePanel QPushButton#pair { background: $accent; color: $on_accent; }
QWidget#devicePanel QTableWidget, QWidget#devicePanel QTextEdit { background: $surface; border: 1px solid $border; border-radius: 5px; color: $text; }
QHeaderView::section { background: $tab; color: $text; border: 0; padding: 6px; }
""")


# The glass style, for the main window only: raised pills with coloured gradients, clear glass wells
# with a bright rim, and the reply as a pane of coloured glass. Shadows are added by the window itself.
GLASS_QSS = Template("""
QWidget#backdrop QLabel#section { font-size: 17px; font-weight: 700; color: $heading; }
QWidget#backdrop QPushButton { background: $pill; color: $text; border: 1px solid $rim; border-radius: 16px;
    padding: 7px 16px; min-height: 18px; font-weight: 600; }
QWidget#backdrop QPushButton:hover { background: $pill_hover; border-color: $rim; }
QWidget#backdrop QPushButton:pressed { background: $accent_wash; }
QWidget#backdrop QPushButton:disabled { color: $disabled_text; background: $pill_off; border-color: $rim; }
QWidget#backdrop QPushButton[glass="plain"], QWidget#backdrop QPushButton[glass="secondary"], QWidget#backdrop QPushButton#primary {
    border-radius: 20px; padding: 9px 24px; min-height: 22px; font-weight: 700; }
QWidget#backdrop QPushButton#primary { color: $on_accent; border: 1px solid $accent_light;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $accent_light, stop:1 $accent); }
QWidget#backdrop QPushButton#primary:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $accent_light, stop:1 $accent_hover); }
QWidget#backdrop QPushButton#primary:disabled { color: $on_accent; background: $accent_off; border-color: $rim; }
QWidget#backdrop QPushButton[glass="secondary"] { color: $on_second; border: 1px solid $second_light;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $second_light, stop:1 $glass_second); }
QWidget#backdrop QPushButton[glass="secondary"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $glass_second, stop:1 $glass_second); }
QWidget#backdrop QPushButton[glass="secondary"]:disabled { color: $on_second; background: $second_off; border-color: $rim; }
QWidget#backdrop QPushButton#replyTranslate:checked { color: $on_accent; border: 1px solid $accent_light;
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 $accent_light, stop:1 $accent); }
QWidget#backdrop QToolButton { background: $pill; color: $text; border: 1px solid $rim; border-radius: 13px; padding: 4px 10px; }
QWidget#backdrop QToolButton:hover { background: $pill_hover; }
QWidget#backdrop QToolButton[glass="round"] { border-radius: 16px; padding: 0; }
QWidget#backdrop QToolButton:disabled { color: $disabled_text; background: $pill_off; }
QWidget#backdrop QPlainTextEdit { background: $well; border: 2px solid $rim; border-radius: 20px; padding: 14px; }
QWidget#backdrop QPlainTextEdit:focus { background: $well_focus; border: 2px solid $focus; }
QWidget#backdrop QPlainTextEdit#terminal { background: $terminal_fill; color: $terminal_text; border: 2px solid $rim; border-radius: 24px; }
QWidget#backdrop QComboBox { background: $pill; border: 1px solid $rim; border-radius: 17px; padding: 7px 14px; }
QWidget#backdrop QComboBox#modelSelector::drop-down { background: transparent; border-left: 0; }
QWidget#backdrop QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px; border: 1px solid $border_strong; background: $pill; }
QWidget#backdrop QCheckBox::indicator:checked { background: $accent; border: 1px solid $accent; }
QMenuBar { border-bottom: 0; }
QLabel#badge { background: $pill; border: 1px solid $rim; }
""")


def qss(colours=None):
    colours = colours or palette()
    return QSS.substitute(colours) + (GLASS_QSS.substitute(colours) if colours.get("style") == "glass" else "")


def web_variables(value=None, pack=None):
    """The same theme for the phone page, as CSS custom properties."""
    colours = palette(value, pack)
    dark = colours["mode"] == "dark"
    return {"--canvas": colours["window"], "--rail": colours["accent_soft"], "--ink": colours["text"], "--heading": colours["heading"],
            "--blue": colours["accent"], "--blue-dark": colours["accent_hover"], "--line": colours["border"], "--muted": colours["muted"],
            "--reply": colours["terminal_bg"], "--white": colours["surface"], "--inset": colours["inset"],
            "--on-accent": colours["on_accent"], "--accent-text": colours["accent_text"],
            "--danger": "#F0A0A0" if dark else "#A43232", "--success": "#7FD6B0" if dark else "#20735E"}
