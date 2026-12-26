"""Theme packs: colours, icons, a background, an app icon and a chime, loaded as separate content.

A pack is a folder (or a .zip of one) with a theme.json and optional files. Packs
shipped with Bridge live beside the program in themes/; the user's own packs live
in <data>/themes/ and can be added or replaced without updating the program.

    theme.json
      name          shown in the settings, for example "圣诞"
      mode          "light" or "dark"
      accent        "#RRGGBB"
      colors        optional overrides, for example {"window": "#F7EFE5", "menu": "#FFFFFF"}
      background    optional image file in the pack: .svg .png .jpg .jpeg .webp .bmp
      icons         optional: icon name -> SVG path data on a 24-unit grid, or an .svg file in the pack
      app_icon      optional .svg for the window and taskbar icon
      chime         optional notes [[frequency_hz, seconds], ...] for the new-reply sound
      sound         optional .wav file for the new-reply sound (used instead of chime)
      style         optional "glass": frosted see-through cards, pill buttons and gradients
      glass         optional, for the glass style: {"tint": "#RRGGBB", "second": "#RRGGBB", "opacity": 10-95,
                    "glow": ["#RRGGBB", "#RRGGBB", "#RRGGBB"]}; the user can replace the tint (the colour
                    inside the glass) in the settings; second is the secondary button, glow the reply pane
      check_icon    optional .svg tick for checked boxes in the glass style
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

import brand
from core import BridgeError, DATA_DIR, RESOURCE_DIR

PACK_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
COLOUR = re.compile(r"#[0-9a-fA-F]{6}")
COLOUR_KEYS = ("window", "surface", "inset", "border", "border_strong", "text", "muted", "heading", "control",
               "menubar", "menu", "statusbar", "terminal_bg", "terminal_text", "tab")
IMAGES = {".svg", ".png", ".jpg", ".jpeg", ".webp", ".bmp"}
ALLOWED = IMAGES | {".json", ".wav", ".txt", ".md"}
PATH_DATA = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9eE .,+-]{1,6000}")
LIMITS = {".json": 64 * 1024, ".svg": 512 * 1024, ".wav": 5 * 1024 * 1024, ".txt": 64 * 1024, ".md": 64 * 1024}
IMAGE_LIMIT = 12 * 1024 * 1024
ZIP_LIMIT, ZIP_FILES = 40 * 1024 * 1024, 200


class PackError(BridgeError):
    pass


def builtin_folder():
    return Path(RESOURCE_DIR) / "themes"


def user_folder(data_dir=None):
    return Path(data_dir or DATA_DIR) / "themes"


def member(folder, value, suffixes):
    """A file named in theme.json: a plain relative name inside the pack, of an allowed kind and size."""
    if not isinstance(value, str) or not value:
        return None
    relative = PurePosixPath(value.replace("\\", "/"))
    if relative.is_absolute() or len(relative.parts) > 2 or any(
            part in {"", ".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", part) for part in relative.parts):
        raise PackError(f"主题包里的文件名无效：{value[:60]}")
    if relative.suffix.lower() not in suffixes:
        raise PackError(f"主题包不支持这种文件：{value[:60]}")
    path = folder.joinpath(*relative.parts)
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(folder.resolve()):
        raise PackError(f"主题包缺少文件：{value[:60]}")
    if path.stat().st_size > LIMITS.get(relative.suffix.lower(), IMAGE_LIMIT):
        raise PackError(f"主题包里的文件过大：{value[:60]}")
    return path


def load(folder, *, builtin=False):
    """Read and check one pack folder. Raises PackError with a message for the user."""
    folder = Path(folder)
    identifier = folder.name
    if not PACK_ID.fullmatch(identifier):
        raise PackError("主题包文件夹名只能用小写字母、数字和短横线。")
    manifest = folder / "theme.json"
    if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > LIMITS[".json"]:
        raise PackError(f"主题包「{identifier}」缺少 theme.json。")
    try:
        value = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, UnicodeError):
        raise PackError(f"主题包「{identifier}」的 theme.json 不是有效的 JSON。") from None
    if not isinstance(value, dict):
        raise PackError(f"主题包「{identifier}」的 theme.json 必须是一个对象。")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 40 or re.search(r"[\x00-\x1f\x7f]", name):
        raise PackError(f"主题包「{identifier}」需要一个 40 字以内的名称。")
    accent = value.get("accent", "#2466AE")
    if not isinstance(accent, str) or not COLOUR.fullmatch(accent):
        raise PackError(f"主题包「{identifier}」的 accent 需要是 #RRGGBB 颜色。")
    colours = {}
    for key, colour in (value.get("colors") or {}).items() if isinstance(value.get("colors"), dict) else ():
        if key not in COLOUR_KEYS or not isinstance(colour, str) or not COLOUR.fullmatch(colour):
            raise PackError(f"主题包「{identifier}」的颜色 {str(key)[:30]} 无效：需要是 #RRGGBB，且属于可覆盖的颜色。")
        colours[key] = colour.upper()
    icons = {}
    for key, icon in (value.get("icons") or {}).items() if isinstance(value.get("icons"), dict) else ():
        if key not in brand.ICONS:
            continue   # An icon this version does not use; newer packs stay loadable.
        if isinstance(icon, str) and icon.lower().endswith(".svg"):
            icons[key] = ("file", member(folder, icon, {".svg"}))
        elif isinstance(icon, str) and PATH_DATA.fullmatch(icon):
            icons[key] = ("path", icon)
        else:
            raise PackError(f"主题包「{identifier}」的图标 {key} 无效：需要是路径数据或包内的 .svg 文件。")
    chime = None
    if value.get("chime") is not None:
        notes = value["chime"]
        if (not isinstance(notes, list) or not 1 <= len(notes) <= 12 or any(
                not isinstance(note, list) or len(note) != 2 or any(isinstance(part, bool) or not isinstance(part, (int, float))
                                                                    for part in note)
                or not 100 <= note[0] <= 4000 or not 0.03 <= note[1] <= 0.6 for note in notes)):
            raise PackError(f"主题包「{identifier}」的 chime 需要是 1–12 个 [频率, 秒] 音符。")
        chime = [(float(frequency), float(seconds)) for frequency, seconds in notes]
    description = value.get("description") if isinstance(value.get("description"), str) else ""
    glass = value.get("glass") if isinstance(value.get("glass"), dict) else {}
    for key in ("tint", "second"):
        if key in glass and not (isinstance(glass[key], str) and COLOUR.fullmatch(glass[key])):
            raise PackError(f"主题包「{identifier}」的玻璃颜色 {key} 需要是 #RRGGBB 颜色。")
    strength = glass.get("opacity", 55)
    if isinstance(strength, bool) or not isinstance(strength, (int, float)) or not 10 <= strength <= 95:
        raise PackError(f"主题包「{identifier}」的玻璃不透明度需要在 10 到 95 之间。")
    glow = glass.get("glow", ["#F7B9CC", "#B7A6F6", "#8FE1D8"])
    if not isinstance(glow, list) or len(glow) != 3 or any(not isinstance(colour, str) or not COLOUR.fullmatch(colour) for colour in glow):
        raise PackError(f"主题包「{identifier}」的玻璃光泽 glow 需要是三个 #RRGGBB 颜色。")
    return {"id": identifier, "name": name.strip(), "description": description[:200],
            "mode": "dark" if value.get("mode") == "dark" else "light", "accent": accent.upper(), "colors": colours,
            "background": member(folder, value.get("background"), IMAGES), "icons": icons,
            "app_icon": member(folder, value.get("app_icon"), {".svg"}), "sound": member(folder, value.get("sound"), {".wav"}),
            "chime": chime, "folder": folder, "builtin": builtin,
            "style": "glass" if value.get("style") == "glass" else "flat",
            "glass": {"tint": glass.get("tint", "#FFFFFF").upper(), "second": glass.get("second", accent).upper(),
                      "opacity": int(strength), "glow": [colour.upper() for colour in glow]},
            "check_icon": member(folder, value.get("check_icon"), {".svg"})}


def discover(data_dir=None):
    """All usable packs by id, the user's own taking the place of a shipped one, and what could not be loaded."""
    packs, problems = {}, []
    for root, builtin in ((builtin_folder(), True), (user_folder(data_dir), False)):
        for folder in sorted(root.iterdir()) if root.is_dir() else ():
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                packs[folder.name] = load(folder, builtin=builtin)
            except PackError as exc:
                problems.append(str(exc))
            except OSError:
                problems.append(f"主题包「{folder.name[:40]}」无法读取。")
    return packs, problems


def import_zip(archive, data_dir=None):
    """Install a pack from a .zip into the user's theme folder and return its id.

    Only theme content is taken out of the archive: plain names, known file kinds,
    bounded sizes. An existing pack with the same id is replaced as a whole.
    """
    archive = Path(archive)
    try:
        with zipfile.ZipFile(archive) as bundle:
            entries = [entry for entry in bundle.infolist() if not entry.is_dir()]
            if not entries or len(entries) > ZIP_FILES or sum(entry.file_size for entry in entries) > ZIP_LIMIT:
                raise PackError("主题包为空或过大。")
            names = [PurePosixPath(entry.filename.replace("\\", "/")) for entry in entries]
            # theme.json at the top, or everything inside one folder named after the pack.
            if any(name.parts[:1] != names[0].parts[:1] for name in names) or all(len(name.parts) == 1 for name in names):
                prefix, identifier = 0, archive.stem.lower()
            else:
                prefix, identifier = 1, names[0].parts[0].lower()
            identifier = re.sub(r"[^a-z0-9-]+", "-", identifier).strip("-")[:40]
            if not PACK_ID.fullmatch(identifier):
                raise PackError("无法从压缩包名称得到主题包的名字，请把它命名为小写字母、数字和短横线。")
            root = user_folder(data_dir)
            root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix=".import-", dir=root) as scratch:
                staged = Path(scratch) / identifier
                staged.mkdir()
                for entry, name in zip(entries, names):
                    parts = name.parts[prefix:]
                    if (not parts or len(parts) > 2 or name.suffix.lower() not in ALLOWED
                            or any(part in {".", ".."} or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", part) for part in parts)
                            or entry.file_size > LIMITS.get(name.suffix.lower(), IMAGE_LIMIT)):
                        raise PackError(f"主题包里有不允许的文件：{entry.filename[:60]}")
                    target = staged.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with bundle.open(entry) as source, target.open("wb") as output:
                        shutil.copyfileobj(source, output, 1024 * 1024)
                load(staged)   # Refuse a pack that would not load, before touching an installed one.
                final = root / identifier
                if final.exists():
                    shutil.rmtree(final)
                staged.rename(final)
            return identifier
    except (zipfile.BadZipFile, OSError):
        raise PackError("这个文件不是可用的主题包压缩包。") from None


def icon_svg(pack, name, colour):
    """The pack's drawing for one icon, or None to use the standard one."""
    kind, value = (pack or {}).get("icons", {}).get(name, (None, None))
    if kind == "path":
        return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="{}" stroke-width="1.8" '
                'stroke-linecap="round" stroke-linejoin="round"><path d="{}"/></svg>').format(colour, value)
    if kind == "file":
        try:
            return value.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return None
    return None


def public(pack):
    """What the phone page may know about a pack: no local paths, only simple values."""
    stamp = hashlib.sha256()
    for file in sorted(path for path in pack["folder"].rglob("*") if path.is_file()):
        stamp.update(f"{file.relative_to(pack['folder']).as_posix()}:{file.stat().st_size}:{file.stat().st_mtime_ns}\n".encode())
    return {"id": pack["id"], "name": pack["name"], "mode": pack["mode"], "accent": pack["accent"], "colors": dict(pack["colors"]),
            "icons": {name: value for name, (kind, value) in pack["icons"].items() if kind == "path"},
            "background": pack["background"] is not None, "revision": stamp.hexdigest()[:16],
            "style": pack["style"], "glass": {**pack["glass"], "glow": list(pack["glass"]["glow"])}}
