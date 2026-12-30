"""Reply chime. A generated sound file, so it does not depend on the Windows sound scheme.

A program "beep" is silent on many Windows 10/11 PCs because the Default Beep event
has no sound assigned, and system sound aliases can be switched off the same way.
Playing our own short WAV through the default output device avoids both.
"""
from __future__ import annotations

import hashlib
import io
import math
import os
import struct
import subprocess
import sys
import wave
from array import array
from pathlib import Path

from core import BridgeError, DATA_DIR

RATE = 22050
NOTES = ((659.25, 0.11), (987.77, 0.20))   # E5 then B5: short, soft, rising
CHOICES = {"default": "默认提示音", "theme": "跟随主题", "custom": "自定义声音"}
MAX_SECONDS = 10                      # A notification, not a song: longer imports are cut here.
MAX_SOURCE_BYTES = 30 * 1024 * 1024
CONVERTIBLE = {".mp3", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".wma", ".wav"}


def settings(value):
    """The saved sound choice with anything unknown replaced by the default."""
    value = value if isinstance(value, dict) else {}
    volume = value.get("volume")
    name = value.get("name")
    return {"choice": value.get("choice") if value.get("choice") in CHOICES else "default",
            "volume": min(100, max(10, int(volume))) if isinstance(volume, (int, float)) and not isinstance(volume, bool) else 100,
            "name": name[:120] if isinstance(name, str) else ""}


def custom_file(data_dir=None):
    return Path(data_dir or DATA_DIR) / "sounds" / "custom.wav"


def chime_wav(notes=None):
    """A few soft notes with a quick fade in and a longer fade out, as WAV bytes."""
    frames = bytearray()
    for frequency, seconds in notes or NOTES:
        count = int(RATE * seconds)
        for index in range(count):
            attack = min(1.0, index / (RATE * 0.008))
            release = min(1.0, (count - index) / (RATE * 0.07))
            value = math.sin(2 * math.pi * frequency * index / RATE) + 0.25 * math.sin(4 * math.pi * frequency * index / RATE)
            frames += struct.pack("<h", int(9000 * attack * release * value))
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(bytes(frames))
    return output.getvalue()


def chime_file(data_dir=None):
    """Write the chime next to the other local data once; return its path."""
    path = Path(data_dir or DATA_DIR) / "sounds" / "reply.wav"
    data = chime_wav()
    try:
        current = path.read_bytes()
    except OSError:
        current = None
    if current != data:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)
    return path


def pcm16(source):
    """Read a PCM WAV and return (channels, rate, 16-bit little-endian samples), cut to MAX_SECONDS."""
    with wave.open(source if hasattr(source, "read") else str(source), "rb") as audio:
        channels, width, rate = audio.getnchannels(), audio.getsampwidth(), audio.getframerate()
        if channels not in (1, 2) or width not in (1, 2, 3, 4) or not 8000 <= rate <= 96000:
            raise wave.Error("unsupported layout")
        data = audio.readframes(min(audio.getnframes(), rate * MAX_SECONDS))
    if width == 1:      # 8-bit WAV is unsigned
        samples = bytearray(len(data) * 2)
        samples[1::2] = bytes((value - 128) & 0xFF for value in data)
        data = bytes(samples)
    elif width > 2:     # keep the two most significant bytes of each sample
        samples = bytearray(len(data) // width * 2)
        samples[0::2], samples[1::2] = data[width - 2::width], data[width - 1::width]
        data = bytes(samples)
    if not data:
        raise wave.Error("empty")
    return channels, rate, data


def write_wav(path, channels, rate, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with wave.open(str(temporary), "wb") as file:
        file.setnchannels(channels)
        file.setsampwidth(2)
        file.setframerate(rate)
        file.writeframes(data)
    os.replace(temporary, path)


def import_sound(source, data_dir=None, *, converter=None, run=subprocess.run, target=None):
    """Copy the user's sound into Bridge's data as a plain 16-bit WAV; return its length in seconds.

    WAV files are read directly. Other formats need ffmpeg (`converter` is its path),
    which Bridge already uses for video previews. The user's own file is never changed.
    """
    source = Path(source)
    try:
        size = source.stat().st_size
    except OSError:
        raise BridgeError("找不到这个声音文件。") from None
    if not size or size > MAX_SOURCE_BYTES:
        raise BridgeError("声音文件为空或超过 30 MB。请选择一段短的提示音。")
    target = Path(target) if target else custom_file(data_dir)
    try:
        channels, rate, data = pcm16(source)
    except (wave.Error, EOFError, OSError):
        if source.suffix.lower() not in CONVERTIBLE or not converter:
            raise BridgeError("无法读取这个声音文件。请使用 WAV（PCM）文件"
                              + ("。" if converter else "；安装 ffmpeg 后也可以导入 MP3、M4A、OGG、FLAC。")) from None
        target.parent.mkdir(parents=True, exist_ok=True)
        converted = target.with_name("import.wav")
        try:
            run([converter, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", str(source), "-vn", "-t", str(MAX_SECONDS),
                 "-ac", "2", "-ar", "44100", "-c:a", "pcm_s16le", "-f", "wav", str(converted)],
                check=True, capture_output=True, timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            channels, rate, data = pcm16(converted)
        except (subprocess.SubprocessError, wave.Error, EOFError, OSError):
            raise BridgeError("无法转换这个声音文件。请换一个文件，或先转换为 WAV。") from None
        finally:
            converted.unlink(missing_ok=True)
    write_wav(target, channels, rate, data)
    return len(data) / (2 * channels * rate)


def sound_file(data_dir=None, sound=None, pack=None, custom=None):
    """The WAV to play for the saved choice, prepared once per choice and volume.

    Anything missing falls back step by step: custom -> theme -> the standard chime.
    """
    chosen = settings(sound)
    folder = Path(data_dir or DATA_DIR) / "sounds"
    source, notes = None, None
    custom = Path(custom) if custom else custom_file(data_dir)
    if chosen["choice"] == "custom" and custom.is_file():
        source = custom
    elif chosen["choice"] in ("custom", "theme") and pack:
        source, notes = pack.get("sound"), pack.get("chime")
    if source is None and notes is None and chosen["volume"] == 100:
        return chime_file(data_dir)
    if source is not None:
        try:
            stamp = source.stat()
            identity = f"{source}|{stamp.st_size}|{stamp.st_mtime_ns}"
        except OSError:
            return chime_file(data_dir)
    else:
        identity = repr(notes)
    key = hashlib.sha256(f"{identity}|{chosen['volume']}".encode()).hexdigest()[:16]
    prepared = folder / f"play-{key}.wav"
    if not prepared.is_file():
        try:
            channels, rate, data = pcm16(source) if source is not None else pcm16(io.BytesIO(chime_wav(notes)))
        except (wave.Error, EOFError, OSError):
            return chime_file(data_dir)
        if chosen["volume"] < 100:
            samples = array("h")
            samples.frombytes(data)
            if sys.byteorder == "big":
                samples.byteswap()
            samples = array("h", (int(value * chosen["volume"] / 100) for value in samples))
            if sys.byteorder == "big":
                samples.byteswap()
            data = samples.tobytes()
        write_wav(prepared, channels, rate, data)
        for old in folder.glob("play-*.wav"):
            if old != prepared:
                old.unlink(missing_ok=True)
    return prepared


def play_chime(data_dir=None, *, player=None, fallback=None, sound=None, pack=None, custom=None):
    """Play the reply sound without blocking. Returns how it was played, or "" if nothing could play.

    `player` is the Windows `winsound` module (found automatically on Windows);
    `fallback` is called when no file sound can be played, for example a Qt beep.
    `sound` is the saved choice (standard chime, the theme's, or an imported file).
    """
    if player is None and os.name == "nt":
        try:
            import winsound as player
        except ImportError:
            player = None
    if player is not None:
        try:
            path = sound_file(data_dir, sound, pack, custom)
            player.PlaySound(str(path), player.SND_FILENAME | player.SND_ASYNC | player.SND_NODEFAULT)
            return "file"
        except (OSError, RuntimeError):
            pass
        try:
            # No writable data folder or no file playback: the system notification sound.
            player.MessageBeep(player.MB_ICONASTERISK)
            return "system"
        except (OSError, RuntimeError):
            pass
    if fallback is not None:
        try:
            fallback()
            return "fallback"
        except Exception:
            return ""
    return ""
