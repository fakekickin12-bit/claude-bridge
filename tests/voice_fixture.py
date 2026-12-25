"""A stand-in for the local whisper.cpp program, plus synthetic speech-shaped audio."""
import json
import math
import os
import struct
import sys
from pathlib import Path

PROGRAM = r'''
import json, sys, time, wave
from pathlib import Path
here = Path(__file__).resolve().parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8"))
args = sys.argv[1:]
with (here / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps({"args": args, "cwd": str(Path.cwd())}) + "\n")
options = {args[i]: args[i + 1] for i in range(len(args) - 1) if args[i] in ("-m", "-f", "-l", "-of", "-t")}
with wave.open(options["-f"], "rb") as audio:
    assert (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) == (1, 2, 16000)
time.sleep(plan.get("sleep", 0))
if plan.get("exit", 0):
    sys.exit(plan["exit"])
if plan.get("write", True):
    Path(options["-of"] + ".txt").write_text(plan["text"], encoding="utf-8")
'''


def fake_program(folder, text="请检查这个合成项目。", **plan):
    """Create the stand-in program and a model file; return (program, model, calls)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "fake_whisper.py"
    script.write_text(PROGRAM, encoding="utf-8")
    (folder / "plan.json").write_text(json.dumps({"text": text, **plan}, ensure_ascii=False), encoding="utf-8")
    model = folder / "ggml-synthetic.bin"
    model.write_bytes(b"synthetic model placeholder")
    if os.name == "nt":
        program = folder / "whisper-cli.cmd"
        program.write_text(f'@"{sys.executable}" "%~dp0fake_whisper.py" %*\r\n', encoding="utf-8")
    else:
        program = folder / "whisper-cli"
        program.write_text(f"#!{sys.executable}\n" + PROGRAM, encoding="utf-8")
        program.chmod(0o755)

    def calls():
        log = folder / "calls.jsonl"
        return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.is_file() else []

    return str(program), str(model), calls


def tone(seconds=1.0, rate=16000, channels=1, sample_format="s16", amplitude=0.4):
    """Raw interleaved PCM of a steady tone, in the layout a microphone delivers."""
    frames = int(seconds * rate)
    codes = {"s16": ("<h", 32767), "s32": ("<i", 2147483647), "f32": ("<f", 1.0), "u8": ("<B", 127)}
    code, scale = codes[sample_format]
    out = bytearray()
    for index in range(frames):
        value = amplitude * math.sin(2 * math.pi * 220 * index / rate)
        sample = value if sample_format == "f32" else int(value * scale) + (128 if sample_format == "u8" else 0)
        out += struct.pack(code, sample) * channels
    return bytes(out)
