"""Reply chime and the shared mark, without any audio device."""
import io
import wave
from array import array
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import brand
import notify


class Winsound:
    """The parts of the Windows winsound module the chime uses."""
    SND_FILENAME, SND_ASYNC, SND_NODEFAULT, MB_ICONASTERISK = 0x20000, 0x1, 0x2, 0x40

    def __init__(self, file_error=None, beep_error=None):
        self.file_error, self.beep_error = file_error, beep_error
        self.played, self.beeps = [], []

    def PlaySound(self, name, flags):
        if self.file_error:
            raise self.file_error
        self.played.append((name, flags))

    def MessageBeep(self, kind):
        if self.beep_error:
            raise self.beep_error
        self.beeps.append(kind)


def test_chime_is_a_short_audible_wav_that_is_written_once(tmp_path):
    data = notify.chime_wav()
    with wave.open(io.BytesIO(data), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, notify.RATE)
        samples = array("h")
        samples.frombytes(audio.readframes(audio.getnframes()))
    seconds = len(samples) / notify.RATE
    assert 0.2 < seconds < 0.5, "Short enough not to annoy"
    assert 6000 < max(samples) < 16000, "Clearly audible, well below clipping"
    assert abs(samples[0]) < 200 and abs(samples[-1]) < 200, "Fades in and out without a click"
    path = notify.chime_file(tmp_path)
    assert path == tmp_path / "sounds" / "reply.wav" and path.read_bytes() == data
    stamp = path.stat().st_mtime_ns
    assert notify.chime_file(tmp_path) == path and path.stat().st_mtime_ns == stamp, "Not rewritten on every reply"
    path.write_bytes(b"damaged")
    assert notify.chime_file(tmp_path).read_bytes() == data, "A damaged file is repaired"


def test_windows_plays_its_own_file_asynchronously_and_never_the_default_beep(tmp_path):
    player = Winsound()
    assert notify.play_chime(tmp_path, player=player, fallback=lambda: 1 / 0) == "file"
    name, flags = player.played[0]
    assert name == str(tmp_path / "sounds" / "reply.wav") and Path(name).is_file()
    assert flags == player.SND_FILENAME | player.SND_ASYNC | player.SND_NODEFAULT
    assert player.beeps == []


def test_falls_back_step_by_step_and_never_raises(tmp_path):
    system = Winsound(file_error=RuntimeError("no device"))
    assert notify.play_chime(tmp_path, player=system) == "system" and system.beeps == [system.MB_ICONASTERISK]
    calls = []
    silent = Winsound(file_error=RuntimeError("no device"), beep_error=RuntimeError("no device"))
    assert notify.play_chime(tmp_path, player=silent, fallback=lambda: calls.append("beep")) == "fallback" and calls == ["beep"]
    assert notify.play_chime(tmp_path, player=silent) == ""
    assert notify.play_chime(tmp_path, player=silent, fallback=lambda: 1 / 0) == ""
    blocked = tmp_path / "file-not-folder"
    blocked.write_text("x")
    unwritable = Winsound()
    assert notify.play_chime(blocked, player=unwritable) == "system", "No writable data folder still makes a sound"


def test_mark_is_valid_svg_in_both_states_and_matches_the_phone_page_icon():
    for alert in (False, True):
        for small in (False, True):
            root = ElementTree.fromstring(brand.icon_svg(alert, small=small))
            assert root.attrib["viewBox"] == "0 0 64 64"
    normal, alert = brand.icon_svg(False), brand.icon_svg(True)
    assert "#1a4c88" in normal and "#f0a012" in alert and normal != alert
    assert brand.icon_svg(False, small=True).count("<path") == normal.count("<path") - 1, "Small sizes drop the thin hangers"
    page = Path(__file__).resolve().parents[1] / "mobile_web" / "icon.svg"
    assert page.read_text(encoding="utf-8").strip() == normal, "The phone page uses the same drawing"


def test_phone_page_alert_icon_uses_the_same_colours_as_the_desktop_alert_icon():
    script = (Path(__file__).resolve().parents[1] / "mobile_web" / "app.js").read_text(encoding="utf-8")
    normal, alert = brand.TILES[False], brand.TILES[True]
    for name in ("top", "bottom", "line", "soft"):
        assert f'"{normal[name]}", "{alert[name]}"' in script, name


def test_program_icon_file_is_drawn_from_the_same_mark_at_every_taskbar_size(tmp_path):
    import subprocess
    import sys
    from PIL import Image
    target = tmp_path / "build" / "claude-bridge.ico"
    script = Path(__file__).resolve().parents[1] / "scripts" / "make_icon.py"
    subprocess.run([sys.executable, str(script), str(target)], check=True, timeout=180)
    with Image.open(target) as icon:
        assert icon.format == "ICO"
        assert {(16, 16), (24, 24), (32, 32), (48, 48), (256, 256)} <= set(icon.info["sizes"])
        icon.size = (256, 256)
        icon.load()
        red, green, blue, alpha = icon.convert("RGBA").getpixel((128, 12))
    assert alpha == 255 and blue > red and blue > 150, "The normal program icon is the blue tile"
    for name in ("ClaudeBridge.spec", "ClaudeBridgePortable.spec"):
        spec = (script.parents[1] / name).read_text(encoding="utf-8")
        assert "icon=bridge_icon()," in spec and "make_icon.py" in spec


def test_phone_page_and_desktop_menus_draw_the_same_line_icons():
    import re
    from xml.etree import ElementTree
    root = Path(__file__).resolve().parents[1]
    page = (root / "mobile_web" / "index.html").read_text(encoding="utf-8")
    symbols = dict(re.findall(r'<symbol id="([^"]+)" viewBox="0 0 24 24"><path d="([^"]+)"/></symbol>', page))
    shared = {name[2:]: path for name, path in symbols.items() if name.startswith("i-")}
    assert len(shared) >= 12
    for name, path in shared.items():
        assert brand.ICONS[name] == path, name
        assert f'href="#i-{name}"' in page, f"{name} is defined but not used"
    assert symbols["mic-icon"] == brand.ICONS["mic"] and symbols["paperclip"] == brand.ICONS["paperclip"]
    assert symbols["refresh-icon"] == brand.ICONS["refresh"]
    for name in brand.ICONS:
        ElementTree.fromstring(brand.line_icon_svg(name))
    # Every entry of every desktop menu that the app creates in code names an icon that exists.
    source = (root / "app.py").read_text(encoding="utf-8")
    used = set(re.findall(r'line_icon\("([a-z-]+)"', source)) | set(re.findall(r'glyph="([a-z-]+)"', source))
    used |= {value for block in re.findall(r'line_icon\(\{([^}]+)\}', source) for value in re.findall(r': "([a-z-]+)"', block)}
    assert len(used) >= 18 and used <= set(brand.ICONS), used - set(brand.ICONS)
