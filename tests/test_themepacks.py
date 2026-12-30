"""Theme packs, custom sound import and the phone endpoints, with synthetic content only."""
import io
import json
import wave
import zipfile
from array import array
from pathlib import Path

import pytest

import brand
import notify
import theme
import themepacks
from core import BridgeError

ROOT = Path(__file__).resolve().parents[1]


def make_pack(folder, **manifest):
    folder.mkdir(parents=True)
    (folder / "theme.json").write_text(json.dumps({"name": "合成主题", "mode": "light", "accent": "#336699", **manifest}), encoding="utf-8")
    return folder


def tone(path, *, seconds=0.5, rate=8000, width=2, channels=1):
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(width)
        audio.setframerate(rate)
        frame = {1: bytes([200]), 2: (9000).to_bytes(2, "little", signed=True), 3: (9000 << 8).to_bytes(3, "little", signed=True)}[width]
        audio.writeframes(frame * channels * int(rate * seconds))
    return path


def test_shipped_packs_load_and_keep_every_text_readable(tmp_path):
    packs, problems = themepacks.discover(tmp_path)
    assert set(packs) == {"christmas", "spring-festival", "agent", "anime", "liquid-glass"} and not problems
    for pack in packs.values():
        assert pack["builtin"] and pack["background"].is_file() and pack["app_icon"].is_file() and pack["chime"]
        assert set(pack["icons"]) <= set(brand.ICONS)
        colours = theme.palette(None, pack)
        assert colours["mode"] == pack["mode"] and colours["accent"] == pack["accent"]
        assert theme.contrast(colours["text"], colours["surface"]) >= 7
        assert theme.contrast(colours["muted"], colours["surface"]) >= 4.5
        assert theme.contrast(colours["accent_text"], colours["surface"]) >= 4.5
        assert theme.contrast(colours["on_accent"], colours["accent"]) >= 3
        assert theme.contrast(colours["terminal_text"], colours["terminal_bg"]) >= 7
        assert (colours["chip_bg"], colours["chip_text"]) == ("#FFD24A", "#17355A"), "The new-reply alert never changes"
        theme.qss(colours)
    assert theme.palette(None, packs["agent"])["window"] == "#0A1117"
    assert theme.settings({"pack": "../x", "background": "odd", "background_file": "../../x.png", "card_opacity": 5}) == {
        **theme.defaults(), "card_opacity": 10}
    assert theme.settings({"pack": "agent", "background": "custom", "background_file": "custom-0123456789ab.jpg", "card_opacity": 70})["pack"] == "agent"
    assert "rgba(" in theme.see_through(theme.palette(), 80)["inset_fill"] and theme.see_through(theme.palette(), 100) == theme.palette()


def test_glass_style_takes_any_colour_inside_the_glass_and_keeps_everything_readable(tmp_path):
    pack = themepacks.discover(tmp_path)[0]["liquid-glass"]
    assert pack["style"] == "glass" and pack["glass"] == {"tint": "#FFFFFF", "second": "#22A391", "opacity": 22, "glow": ["#F7B9CC", "#B7A6F6", "#8FE1D8"]}
    assert pack["check_icon"].name == "check.svg"
    assert themepacks.discover(tmp_path)[0]["agent"]["style"] == "flat"
    own = theme.palette({"pack": "liquid-glass", "card_opacity": 22}, pack)
    assert own["style"] == "glass" and own["glass_tint"] == "#FFFFFF" and own["mode"] == "light" and own["glass_wash"] == "0"
    sheet = theme.qss(own)
    assert "QWidget#backdrop QPushButton#primary" in sheet and 'QPushButton[glass="secondary"]' in sheet
    # The look of the reference: a purple and a teal pill with white labels, white pills, clear wells, a pane of coloured glass.
    assert own["accent"] == "#7357F0" and own["on_accent"] == "#FFFFFF" and own["glass_second"] == "#22A391" and own["on_second"] == "#FFFFFF"
    # The pills are see-through: only as dense as a white label needs, never a solid fill.
    assert (own["accent_glass"], own["second_glass"]) == ("56", "74")
    for colour, density in ((own["accent"], 56), (own["glass_second"], 74)):
        assert theme.contrast("#FFFFFF", theme.mix(own["surface"], colour, density / 100)) >= 2.3
    assert theme.glass_body("#FFE27A", "#F0EBE5") == (50, "#17202E"), "A colour too light for white gets a dark label"
    assert own["pill"] == "rgba(255, 255, 255, 236)" and own["well"].startswith("rgba(255, 255, 255,")
    assert own["terminal_fill"].startswith("qlineargradient(") and own["terminal_fill"].count("rgba(") == 3
    for colour in pack["glass"]["glow"]:
        assert theme.contrast(own["terminal_text"], colour) >= 7, "The reply stays easy to read on every part of the coloured glass"
    assert theme.see_through(own, 22) == own, "Glass themes bring their own see-through wells"
    assert "QWidget#backdrop" not in theme.qss(theme.palette()) and theme.palette()["style"] == "flat"
    # Any colour may go inside the glass, at any strength the slider allows.
    for tint in ("#FFFFFF", "#FF9EC4", "#FFD24A", "#3CCFC0", "#808080", "#7C6CF2", "#B3261E", "#14224A", "#000000"):
        for strength in (10, 22, 55, 80, 100):
            colours = theme.palette({"pack": "liquid-glass", "card_opacity": strength, "glass_tint": tint}, pack)
            assert colours["glass_tint"] == tint
            # A colour in the middle cannot give more than about 4.6:1 with any text; lighter and darker ones give 7:1.
            middle = 0.1 < theme.luminance(colours["surface"]) < 0.3
            for key, minimum in (("text", 4.5 if middle else 7), ("heading", 4.5), ("muted", 4.5), ("accent_text", 4.5)):
                assert theme.contrast(colours[key], colours["surface"]) >= minimum, (tint, strength, key)
            assert theme.contrast(colours["text"], colours["inset"]) >= 4.5, (tint, strength)
            assert theme.contrast(colours["text"], colours["control"]) >= 4.5, (tint, strength)
            # Menus and dialogs follow the side the glass colour is on, so their text stays readable too.
            assert theme.contrast(colours["text"], colours["menu"]) >= 4.5 and theme.contrast(colours["text"], colours["window"]) >= 4.5, (tint, strength)
            theme.qss(theme.see_through(colours, strength))
    dark = theme.palette({"pack": "liquid-glass", "card_opacity": 22, "glass_tint": "#14224A"}, pack)
    assert dark["mode"] == "dark" and dark["glass_wash"] == "153" and theme.luminance(dark["text"]) > 0.6
    for stop in ("#F7B9CC", "#B7A6F6", "#8FE1D8"):
        assert theme.contrast(dark["terminal_text"], theme.mix(stop, "#0E1020", 0.68)) >= 7, "Deepened for dark glass"
    assert theme.settings({"glass_tint": "#ff9ec4"})["glass_tint"] == "#FF9EC4"
    for bad in ("red", "#12345", "url(x)", 5, None):
        assert theme.settings({"glass_tint": bad})["glass_tint"] == ""
    # The phone gets the theme's own see-through amount when nothing was chosen.
    assert theme.palette(None, pack)["surface"] == theme.palette({"card_opacity": 22}, pack)["surface"]


def test_a_pack_is_separate_content_that_can_be_added_replaced_and_overrides_a_shipped_one(tmp_path):
    make_pack(themepacks.user_folder(tmp_path) / "ocean", name="海洋", colors={"window": "#DDEEFF"},
              icons={"send": "M2 2h20v20H2Z", "from-a-newer-version": "M1 1h2"}, chime=[[440, 0.1]])
    make_pack(themepacks.user_folder(tmp_path) / "agent", name="我的智能体", mode="dark")
    packs, problems = themepacks.discover(tmp_path)
    assert not problems and packs["ocean"]["name"] == "海洋" and not packs["ocean"]["builtin"]
    assert packs["ocean"]["icons"] == {"send": ("path", "M2 2h20v20H2Z")}, "Unknown icon names are skipped, not an error"
    assert packs["agent"]["name"] == "我的智能体", "The user's own pack replaces the shipped one of the same name"
    assert 'd="M2 2h20v20H2Z"' in themepacks.icon_svg(packs["ocean"], "send", "#123456") and "#123456" in themepacks.icon_svg(packs["ocean"], "send", "#123456")
    assert themepacks.icon_svg(packs["ocean"], "copy", "#123456") is None and themepacks.icon_svg(None, "send", "#123456") is None
    public = themepacks.public(packs["ocean"])
    assert public["icons"] == {"send": "M2 2h20v20H2Z"} and public["background"] is False
    assert str(tmp_path) not in json.dumps(public), "The phone never learns a local path"


@pytest.mark.parametrize("manifest, message", [
    ({"name": ""}, "名称"), ({"accent": "red"}, "accent"), ({"colors": {"window": "url(x)"}}, "颜色"),
    ({"colors": {"shadow": "#000000"}}, "颜色"), ({"icons": {"send": "<script>"}}, "图标"),
    ({"background": "../secret.png"}, "文件名无效"), ({"background": "missing.png"}, "缺少文件"),
    ({"background": "notes.txt"}, "不支持"), ({"chime": [[20, 0.1]]}, "chime"), ({"chime": [[440, 9]]}, "chime"),
    ({"sound": "song.mp3"}, "不支持"), ({"app_icon": "icon.png"}, "不支持"),
    ({"style": "glass", "glass": {"tint": "blue"}}, "玻璃颜色"), ({"style": "glass", "glass": {"opacity": 5}}, "玻璃不透明度"),
    ({"style": "glass", "glass": {"glow": ["#FFFFFF", "red", "#000000"]}}, "glow"), ({"check_icon": "tick.png"}, "不支持"),
])
def test_a_damaged_pack_is_reported_and_never_stops_the_others(tmp_path, manifest, message):
    make_pack(themepacks.user_folder(tmp_path) / "broken", **manifest)
    (themepacks.user_folder(tmp_path) / "broken" / "notes.txt").write_text("x")
    packs, problems = themepacks.discover(tmp_path)
    assert "broken" not in packs and len(packs) == 5 and len(problems) == 1 and message in problems[0]


def test_import_takes_only_theme_content_out_of_a_zip_and_keeps_the_installed_pack_on_failure(tmp_path):
    def archive(name, files):
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as bundle:
            for member, content in files.items():
                bundle.writestr(member, content)
        return path
    manifest = json.dumps({"name": "新年", "mode": "light", "accent": "#AA2233", "background": "bg.svg"})
    picture = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><rect width="10" height="10" fill="#fff"/></svg>'
    assert themepacks.import_zip(archive("new-year.zip", {"theme.json": manifest, "bg.svg": picture}), tmp_path) == "new-year"
    assert themepacks.import_zip(archive("anything.zip", {"lunar/theme.json": manifest, "lunar/bg.svg": picture}), tmp_path) == "lunar"
    packs, problems = themepacks.discover(tmp_path)
    assert {"new-year", "lunar"} <= set(packs) and not problems and packs["lunar"]["background"].name == "bg.svg"
    # Replacing keeps nothing of the old pack.
    themepacks.import_zip(archive("new-year.zip", {"theme.json": json.dumps({"name": "新年二", "accent": "#AA2233"})}), tmp_path)
    assert themepacks.discover(tmp_path)[0]["new-year"]["name"] == "新年二"
    assert not (themepacks.user_folder(tmp_path) / "new-year" / "bg.svg").exists()
    for name, files in [("evil.zip", {"theme.json": manifest, "bg.svg": picture, "../outside.txt": "x"}),
                        ("program.zip", {"theme.json": manifest, "bg.svg": picture, "run.exe": "MZ"}),
                        ("script.zip", {"theme.json": manifest, "bg.svg": picture, "hook.py": "print(1)"}),
                        ("new-year.zip", {"theme.json": "{not json"}), ("empty.zip", {})]:
        with pytest.raises(BridgeError):
            themepacks.import_zip(archive(name, files), tmp_path)
    (tmp_path / "not-a-zip.zip").write_text("plain text")
    with pytest.raises(BridgeError):
        themepacks.import_zip(tmp_path / "not-a-zip.zip", tmp_path)
    assert themepacks.discover(tmp_path)[0]["new-year"]["name"] == "新年二", "A failed import leaves the installed pack alone"
    assert not (tmp_path / "outside.txt").exists() and not list(themepacks.user_folder(tmp_path).glob(".import-*"))
    assert not list(themepacks.user_folder(tmp_path).rglob("*.exe")) and not list(themepacks.user_folder(tmp_path).rglob("*.py"))


def test_custom_sound_is_copied_as_plain_wav_cut_to_length_and_the_original_is_untouched(tmp_path):
    source = tone(tmp_path / "long.wav", seconds=14, rate=8000, width=3, channels=2)
    original = source.read_bytes()
    seconds = notify.import_sound(source, tmp_path)
    assert seconds == notify.MAX_SECONDS and source.read_bytes() == original
    with wave.open(str(notify.custom_file(tmp_path)), "rb") as audio:
        assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (2, 2, 8000)
        samples = array("h")
        samples.frombytes(audio.readframes(audio.getnframes()))
    assert set(samples) == {9000}, "24-bit samples keep their value as 16-bit"
    notify.import_sound(tone(tmp_path / "eight.wav", width=1), tmp_path)
    with wave.open(str(notify.custom_file(tmp_path)), "rb") as audio:
        eight = array("h")
        eight.frombytes(audio.readframes(audio.getnframes()))
    assert set(eight) == {(200 - 128) << 8}

    (tmp_path / "song.mp3").write_bytes(b"synthetic compressed audio")
    with pytest.raises(BridgeError, match="ffmpeg"):
        notify.import_sound(tmp_path / "song.mp3", tmp_path)
    commands = []

    def convert(command, **options):
        commands.append(command)
        tone(Path(command[-1]), seconds=1, rate=44100, channels=2)
    assert notify.import_sound(tmp_path / "song.mp3", tmp_path, converter="ffmpeg-synthetic", run=convert) == 1
    assert commands[0][0] == "ffmpeg-synthetic" and ["-t", str(notify.MAX_SECONDS)] == commands[0][commands[0].index("-t"):][:2]
    assert not (tmp_path / "sounds" / "import.wav").exists()
    for bad in ("missing.wav", "empty.wav", "text.wav"):
        if bad == "empty.wav":
            (tmp_path / bad).write_bytes(b"")
        if bad == "text.wav":
            (tmp_path / bad).write_text("not audio")
        with pytest.raises(BridgeError):
            notify.import_sound(tmp_path / bad, tmp_path)


def test_the_played_file_follows_the_choice_and_volume_and_falls_back_step_by_step(tmp_path):
    pack = themepacks.discover(tmp_path)[0]["christmas"]
    default = notify.sound_file(tmp_path, None, pack)
    assert default == tmp_path / "sounds" / "reply.wav", "Default choice: the standard chime even when a pack is active"
    themed = notify.sound_file(tmp_path, {"choice": "theme"}, pack)
    assert themed.name.startswith("play-") and themed.read_bytes() == notify.chime_wav(pack["chime"]) != notify.chime_wav()
    assert notify.sound_file(tmp_path, {"choice": "theme"}, None) == default, "No pack: the standard chime"
    assert notify.sound_file(tmp_path, {"choice": "custom"}, None) == default, "Nothing imported yet: the standard chime"
    notify.import_sound(tone(tmp_path / "mine.wav"), tmp_path)
    custom = notify.sound_file(tmp_path, {"choice": "custom"}, pack)
    stamp = custom.stat().st_mtime_ns
    assert notify.sound_file(tmp_path, {"choice": "custom"}, pack) == custom and custom.stat().st_mtime_ns == stamp, "Prepared once"
    quiet = notify.sound_file(tmp_path, {"choice": "custom", "volume": 50}, pack)
    with wave.open(str(quiet), "rb") as audio:
        samples = array("h")
        samples.frombytes(audio.readframes(audio.getnframes()))
    assert set(samples) == {4500} and quiet != custom
    assert len(list((tmp_path / "sounds").glob("play-*.wav"))) == 1, "Old prepared files are removed"
    pending = tone(tmp_path / "pending.wav", seconds=0.2)
    previewed = notify.sound_file(tmp_path, {"choice": "custom"}, None, custom=pending)
    assert previewed != quiet and previewed.stat().st_size < 8000, "A sound being tried in the settings is used before it is saved"
    quiet = notify.sound_file(tmp_path, {"choice": "custom", "volume": 50}, pack)
    assert notify.settings({"choice": "loud", "volume": 900, "name": 5}) == {"choice": "default", "volume": 100, "name": ""}
    assert notify.settings({"choice": "custom", "volume": 3})["volume"] == 10

    class Player:
        SND_FILENAME, SND_ASYNC, SND_NODEFAULT, MB_ICONASTERISK = 0x20000, 0x1, 0x2, 0x40
        played = []

        def PlaySound(self, name, flags):
            self.played.append(name)
    player = Player()
    assert notify.play_chime(tmp_path, player=player, sound={"choice": "custom", "volume": 50}, pack=pack) == "file"
    assert player.played == [str(quiet)]


def test_phone_lists_packs_and_serves_only_their_background_to_paired_devices(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    import core
    import mobile_service as mobile
    origin = "https://bridge.example.test"
    monkeypatch.setattr(core, "DATA_DIR", tmp_path)
    monkeypatch.setenv("CLAUDE_BRIDGE_ORIGIN", origin)
    core.atomic_json(tmp_path / "config.json", {**core.defaults(), "ssh": {"host": "synthetic-host", "transport": "desktop"}})
    make_pack(themepacks.user_folder(tmp_path) / "ocean", name="海洋", icons={"send": "M2 2h20v20H2Z"}, chime=[[440, 0.1]])
    app = mobile.create_app(tmp_path, origin, start_worker=False)
    with TestClient(app, base_url=origin) as client:
        assert client.get("/api/themes").status_code == 401
        assert client.get("/api/themes/agent/background").status_code == 401
        note = mobile.issue_pairing_code(tmp_path)
        code = next(line.split("：", 1)[1].strip() for line in note.read_text(encoding="utf-8").splitlines() if line.startswith("配对码："))
        assert client.post("/api/login", headers={"Origin": origin}, json={"code": code, "label": "Synthetic phone"}).status_code == 200
        listed = client.get("/api/themes").json()["themes"]
        assert {item["id"] for item in listed} == {"agent", "anime", "christmas", "spring-festival", "liquid-glass", "ocean"}
        glass = next(item for item in listed if item["id"] == "liquid-glass")
        assert glass["style"] == "glass" and glass["glass"] == {"tint": "#FFFFFF", "second": "#22A391", "opacity": 22, "glow": ["#F7B9CC", "#B7A6F6", "#8FE1D8"]}
        assert next(item for item in listed if item["id"] == "agent")["style"] == "flat"
        ocean = next(item for item in listed if item["id"] == "ocean")
        assert ocean["icons"] == {"send": "M2 2h20v20H2Z"} and ocean["chime"] == [[440.0, 0.1]] and ocean["background"] is False
        assert ocean["variables"]["--blue"] == "#336699" and str(tmp_path) not in json.dumps(listed)
        agent = next(item for item in listed if item["id"] == "agent")
        assert agent["mode"] == "dark" and agent["background"] is True and agent["variables"]["--canvas"] == "#0A1117"
        picture = client.get("/api/themes/agent/background")
        assert picture.status_code == 200 and picture.headers["content-type"].startswith("image/svg+xml")
        assert "sandbox" in picture.headers["content-security-policy"] and picture.headers["x-content-type-options"] == "nosniff"
        assert picture.content == (ROOT / "themes" / "agent" / "background.svg").read_bytes()
        for missing in ("ocean", "unknown", "..%2F..%2Fconfig.json", "AGENT"):
            assert client.get(f"/api/themes/{missing}/background").status_code == 404
        assert client.get("/api/state").json()["capabilities"]["theme_packs"] is True
