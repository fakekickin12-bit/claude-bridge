"""Theme palettes: white by default, dark, and any custom accent stay readable."""
import re

import pytest

import core
import theme


def test_default_theme_is_light_with_white_menus():
    colours = theme.palette()
    assert colours["mode"] == "light" and colours["accent"] == theme.DEFAULT_ACCENT
    assert colours["menu"] == colours["menubar"] == colours["surface"] == "#FFFFFF"
    assert core.load_config("/nonexistent/config.json")["theme"] == theme.defaults()
    sheet = theme.qss()
    assert "QMenu { background: #FFFFFF;" in sheet and "QMenuBar { background: #FFFFFF;" in sheet
    assert "$" not in sheet, "Every colour token is filled in"


def test_dark_theme_darkens_menus_cards_and_inputs():
    colours = theme.palette({"mode": "dark"})
    for key in ("window", "surface", "inset", "menu", "menubar", "control"):
        assert theme.luminance(colours[key]) < 0.05, key
    assert theme.contrast(colours["text"], colours["surface"]) >= 7
    assert theme.contrast(colours["muted"], colours["surface"]) >= 4.5
    assert "$" not in theme.qss(colours)


@pytest.mark.parametrize("mode", ["light", "dark"])
@pytest.mark.parametrize("accent", list(theme.ACCENTS.values()) + ["#FFD24A", "#000000", "#FFFFFF", "#FF0000", "#7A7A7A"])
def test_any_accent_keeps_text_buttons_and_icons_readable(mode, accent):
    colours = theme.palette({"mode": mode, "accent": accent})
    assert colours["accent"] == accent.upper()
    assert theme.contrast(colours["on_accent"], colours["accent"]) >= 3, "Text on the primary button"
    assert theme.contrast(colours["accent_text"], colours["surface"]) >= 4.5, "Icons and the status pill text"
    assert theme.contrast(colours["text"], colours["accent_soft"]) >= 4.5, "Text on a hovered or selected row"
    for value in colours.values():
        assert re.fullmatch(r"#[0-9A-F]{6}|light|dark|flat|glass|[\d.,]+", value), value
    # The amber "reply waiting" chip never changes with the theme.
    assert (colours["chip_bg"], colours["chip_text"]) == ("#FFD24A", "#17355A")


def test_unknown_or_unsafe_saved_values_fall_back_to_the_default():
    for value in (None, "dark", {"mode": "neon"}, {"accent": "red"}, {"accent": "#12345"}, {"accent": "#12345G"},
                  {"accent": "url(x)"}, {"accent": 5}):
        assert theme.settings(value) == theme.defaults()
    assert theme.settings({"mode": "dark", "accent": "#0e7c86"}) == {**theme.defaults(), "mode": "dark", "accent": "#0E7C86"}
    injected = theme.qss(theme.palette({"accent": "#FFF; } QWidget { background: red"}))
    assert "background: red" not in injected


def test_phone_page_variables_come_from_the_same_palette():
    light, dark = theme.web_variables(), theme.web_variables({"mode": "dark", "accent": "#6A4FC4"})
    assert light["--white"] == "#FFFFFF" and light["--blue"] == theme.DEFAULT_ACCENT
    assert dark["--blue"] == "#6A4FC4" and theme.luminance(dark["--white"]) < 0.05
    assert set(light) == set(dark)


def test_design_layers_are_exported_for_both_themes_and_are_really_separate(tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path
    from PIL import Image
    script = Path(__file__).resolve().parents[1] / "scripts" / "make_design_layers.py"
    subprocess.run([sys.executable, str(script), str(tmp_path)], check=True, timeout=300, capture_output=True)
    for name in ("light", "dark"):
        folder = tmp_path / "desktop" / name
        colours = json.loads((folder / "palette.json").read_text(encoding="utf-8"))
        assert colours == theme.palette({"mode": name})
        sizes = set()
        for layer in ("0-background", "1-cards", "2-topbar", "3-content", "composite"):
            with Image.open(folder / (layer + ".png")) as image:
                sizes.add(image.size)
                pixels = image.convert("RGBA")
                corner, middle = pixels.getpixel((3, pixels.height - 60)), pixels.getpixel((pixels.width // 2, 200))
            if layer == "0-background":
                assert corner[3] == 255 and "#%02X%02X%02X" % corner[:3] == colours["window"]
            elif layer == "1-cards":
                assert corner[3] == 0, "Outside the cards this layer is transparent"
                assert middle[3] == 255 and "#%02X%02X%02X" % middle[:3] == colours["surface"]
            elif layer == "2-topbar":
                assert middle[3] == 0, "The top bar layer is empty below the bar"
        assert len(sizes) == 1, "All layers share one canvas so they stack without alignment"
        assert (tmp_path / "icons" / name / "send.svg").read_text(encoding="utf-8").count(colours["accent_text"]) == 1
    assert (tmp_path / "icons" / "app-icon-alert.svg").is_file() and (tmp_path / "README.txt").is_file()
