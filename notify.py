"""Reply chime. A generated sound file, so it does not depend on the Windows sound scheme.

A program "beep" is silent on many Windows 10/11 PCs because the Default Beep event
has no sound assigned, and system sound aliases can be switched off the same way.
Playing our own short WAV through the default output device avoids both.
"""
from __future__ import annotations

import io
import math
import os
import struct
import wave
from pathlib import Path

from core import DATA_DIR

RATE = 22050
NOTES = ((659.25, 0.11), (987.77, 0.20))   # E5 then B5: short, soft, rising


def chime_wav():
    """Two soft notes with a quick fade in and a longer fade out, as WAV bytes."""
    frames = bytearray()
    for frequency, seconds in NOTES:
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


def play_chime(data_dir=None, *, player=None, fallback=None):
    """Play the reply chime without blocking. Returns how it was played, or "" if nothing could play.

    `player` is the Windows `winsound` module (found automatically on Windows);
    `fallback` is called when no file sound can be played, for example a Qt beep.
    """
    if player is None and os.name == "nt":
        try:
            import winsound as player
        except ImportError:
            player = None
    if player is not None:
        try:
            path = chime_file(data_dir)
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
