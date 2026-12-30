"""Offline voice input. Speech is transcribed on this PC by a local whisper.cpp program.

No audio or text leaves the machine: there is no network call here. The recording
lives in a private scratch folder for the duration of one transcription only.
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from array import array
from operator import add
from pathlib import Path

from core import BridgeError, DATA_DIR
from media import sweep_folders, wait_process

RATE = 16000
MAX_SECONDS = 120
# 16-bit mono at 16 kHz plus a little room for the header.
MAX_WAV_BYTES = RATE * 2 * MAX_SECONDS + 4096
LANGUAGES = {"zh": "中文（普通话）", "auto": "自动识别", "en": "English"}
PROGRAM_NAMES = ("whisper-cli.exe", "whisper-cli", "main.exe")
SCRATCH_MAX_AGE = 24 * 3600


def voice_folder(data_dir=None):
    """Optional drop-in folder: whisper-cli and one ggml-*.bin model next to the other data."""
    return Path(data_dir or DATA_DIR) / "voice"


def resolve(settings, data_dir=None):
    """Return (program, model, language) from saved paths, the drop-in folder, or PATH."""
    settings = settings if isinstance(settings, dict) else {}
    folder = voice_folder(data_dir)
    binary = str(settings.get("binary") or "").strip()
    if not binary:
        local = next((folder / name for name in PROGRAM_NAMES if (folder / name).is_file()), None)
        binary = str(local) if local else next((found for found in map(shutil.which, PROGRAM_NAMES[:2]) if found), "")
    model = str(settings.get("model") or "").strip()
    if not model and folder.is_dir():
        models = sorted(path for path in folder.glob("ggml-*.bin") if path.is_file())
        model = str(models[0]) if models else ""
    language = settings.get("language")
    return binary, model, language if language in LANGUAGES else "zh"


def configured(settings, data_dir=None):
    binary, model, _ = resolve(settings, data_dir)
    return bool(binary and model and Path(binary).is_file() and Path(model).is_file())


def require(settings, data_dir=None):
    binary, model, language = resolve(settings, data_dir)
    if not binary or not Path(binary).is_file():
        raise BridgeError("尚未找到本机语音识别程序。请在「设置 → 语音输入」选择 whisper.cpp 的 whisper-cli 可执行文件。")
    if not model or not Path(model).is_file():
        raise BridgeError("尚未找到语音识别模型。请在「设置 → 语音输入」选择 ggml 模型文件，例如 ggml-small.bin。")
    return binary, model, language


def pcm_to_wav(raw, rate, channels, sample_format):
    """Convert one microphone recording to the 16 kHz, mono, 16-bit WAV the recognizer reads.

    sample_format is "u8", "s16", "s32" or "f32" (little-endian, interleaved).
    """
    codes = {"u8": ("B", 1), "s16": ("h", 2), "s32": ("i", 4), "f32": ("f", 4)}
    if sample_format not in codes or not isinstance(rate, int) or not isinstance(channels, int) \
            or not 8000 <= rate <= 192000 or not 1 <= channels <= 8:
        raise BridgeError("麦克风的录音格式暂不支持，请在系统声音设置中改用常见格式。")
    code, width = codes[sample_format]
    samples = array(code)
    samples.frombytes(bytes(raw[:len(raw) - len(raw) % (width * channels)]))
    if sample_format == "u8":
        mono = [(value - 128) * 256 for value in samples]
    elif sample_format == "s32":
        mono = [value >> 16 for value in samples]
    elif sample_format == "f32":
        mono = [int(max(-1.0, min(1.0, value)) * 32767) if value == value else 0 for value in samples]
    else:
        mono = samples
    if channels > 1:
        mixed = mono[0::channels]
        for channel in range(1, channels):
            mixed = list(map(add, mixed, mono[channel::channels]))
        mono = [value // channels for value in mixed]
    if rate != RATE:
        if rate % RATE == 0:
            # Average each whole group of samples: a cheap low-pass before decimation.
            step = rate // RATE
            usable = len(mono) - len(mono) % step
            total = mono[0:usable:step]
            for offset in range(1, step):
                total = list(map(add, total, mono[offset:usable:step]))
            mono = [value // step for value in total]
        else:
            ratio, last = rate / RATE, len(mono) - 1
            resampled = []
            for index in range(int(len(mono) / ratio)):
                position = index * ratio
                left = int(position)
                right = min(left + 1, last)
                resampled.append(int(mono[left] + (mono[right] - mono[left]) * (position - left)))
            mono = resampled
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes(array("h", (max(-32768, min(32767, value)) for value in mono)).tobytes())
    return output.getvalue()


def check_wav(data):
    """Accept only the exact audio layout this module produces; return its length in seconds."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_WAV_BYTES:
        raise BridgeError(f"录音过长，请控制在 {MAX_SECONDS // 60} 分钟以内。")
    try:
        with wave.open(io.BytesIO(bytes(data)), "rb") as file:
            layout = (file.getnchannels(), file.getsampwidth(), file.getframerate(), file.getcomptype())
            frames = file.getnframes()
            samples = array("h")
            samples.frombytes(file.readframes(frames))
    except (wave.Error, EOFError, ValueError):
        raise BridgeError("录音不是有效的 WAV 音频，请重新录制。") from None
    if layout != (1, 2, RATE, "NONE"):
        raise BridgeError("录音格式无效：需要 16 kHz、单声道、16 位 WAV。")
    seconds = len(samples) / RATE
    if seconds < .3:
        raise BridgeError("录音太短，请多说一点再结束。")
    if seconds > MAX_SECONDS + 1:
        raise BridgeError(f"录音过长，请控制在 {MAX_SECONDS // 60} 分钟以内。")
    if max(max(samples), -min(samples)) < 200:
        raise BridgeError("没有录到声音，请检查麦克风是否静音或被其他程序占用。")
    return seconds


def clean_text(value):
    """One tidy line of speech; non-speech markers such as [BLANK_AUDIO] are dropped."""
    value = re.sub(r"\[[A-Z_ ]+\]", " ", value)
    value = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value)
    lines = [line.strip() for line in value.replace("\r", "\n").split("\n") if line.strip()]
    text = ""
    for line in lines:
        # Chinese sentences join directly; Latin words need a space between lines.
        joiner = " " if text and text[-1].isascii() and line[0].isascii() else ""
        text += joiner + line
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def stop_process(process):
    """Stop the recogniser and anything it started.

    On Windows the configured program may be a .cmd or .bat that starts the real one; ending only the
    first process would leave the recogniser running with the scratch folder open.
    """
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError):
            pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def remove_scratch(folder):
    """Remove one recognition's scratch folder, waiting a moment for Windows to release its files."""
    for _ in range(15):
        shutil.rmtree(folder, ignore_errors=True)
        if not folder.exists():
            return
        time.sleep(.2)


def transcribe(data, settings, *, data_dir=None, cancel=None):
    """Return the spoken text of one 16 kHz mono WAV, using only the local program."""
    seconds = check_wav(data)
    binary, model, language = require(settings, data_dir)
    root = Path(data_dir or DATA_DIR) / "voice-runs"
    root.mkdir(parents=True, exist_ok=True)
    # On Windows a file the recogniser still holds cannot be removed at once: cleanup is retried below
    # and anything left is swept at the next start, so a locked file never turns into an error here.
    with tempfile.TemporaryDirectory(prefix="voice-", dir=root, ignore_cleanup_errors=True) as directory:
        folder = Path(directory)
        (folder / "audio.wav").write_bytes(bytes(data))
        # Relative, ASCII-only file names: the program then never has to open a
        # scratch path that contains characters outside its code page.
        stopped = False
        args = [binary, "-m", model, "-f", "audio.wav", "-l", language, "-nt", "-np", "-sns",
                "-otxt", "-of", "text", "-t", str(max(1, min(8, (os.cpu_count() or 4) - 1)))]
        try:
            with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
                process = subprocess.Popen(args, cwd=folder, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                try:
                    wait_process(process, cancel, max(90, seconds * 12),
                                 "语音识别超时。可在「设置 → 语音输入」换用更小的模型。")
                finally:
                    if process.poll() is None:
                        stop_process(process)
                        stopped = True
        except OSError:
            raise BridgeError("语音识别程序无法启动，请检查「设置 → 语音输入」中的程序路径。") from None
        finally:
            if stopped:
                remove_scratch(folder)
        result = folder / "text.txt"
        if process.returncode or not result.is_file():
            raise BridgeError("语音识别未完成。请确认模型文件与程序版本匹配，且模型路径只包含英文字符。")
        text = clean_text(result.read_text(encoding="utf-8", errors="replace"))
    if not text:
        raise BridgeError("没有识别到语音内容，请靠近麦克风再试一次。")
    return text[:20000]


def sweep_scratch(data_dir, now):
    """Remove recordings that an interrupted transcription left behind."""
    return sweep_folders(Path(data_dir) / "voice-runs", r"voice-.+", SCRATCH_MAX_AGE, now)


def append_text(existing, spoken):
    """Add recognized speech to the end of an instruction without gluing Latin words together."""
    if not existing.strip():
        return spoken
    if existing[-1].isspace():
        return existing + spoken
    return existing + (" " if existing[-1].isascii() and existing[-1].isalnum() and spoken[0].isascii() else "") + spoken

