"""Synthetic before/after timings. Uses local child processes and fakes only.

    python scripts/bench_bridge.py                 # this checkout
    python scripts/bench_bridge.py --tree OTHER    # the same workload on another checkout

No SSH host, model, device pairing or user data is contacted or read.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument("--tree", type=Path, default=Path(__file__).resolve().parents[1])
parser.add_argument("--json", action="store_true")
args = parser.parse_args()
workspace = Path(tempfile.mkdtemp(prefix="bridge-bench-"))
os.environ["CLAUDE_BRIDGE_DATA"] = str(workspace / "data")
os.environ["CLAUDE_BRIDGE_ORIGIN"] = "https://bridge.example.test"
sys.path.insert(0, str(args.tree.resolve()))

import core  # noqa: E402
import media  # noqa: E402
from reply_translations import IncrementalReply  # noqa: E402

results = {}
PARAGRAPH = ("The synthetic task inspected the example module and recorded each step. "
             "It then ran `pytest -q` against /srv/example/project and compared the output. "
             "No external service was contacted. 第二部分说明了结果。\n\n")
BLOCK = "```python\nfor index in range(3):\n    print(index)\n```\n\n"


def document(kilobytes):
    parts, size = [], 0
    while size < kilobytes * 1024:
        piece = PARAGRAPH * 6 + BLOCK
        parts.append(piece)
        size += len(piece)
    return "".join(parts)


def reply_catch_up(kilobytes):
    """A finished long reply: the UI syncs, renders and takes the next segment until done."""
    text, blocks = document(kilobytes), [BLOCK.strip()]
    stream = IncrementalReply()
    started = time.perf_counter()
    segments = 0
    while True:
        stream.sync(text, generating=False, scope="bench", code_blocks=blocks)
        stream.render()
        chunk = stream.next_chunk()
        if chunk is None:
            break
        assert stream.accept(chunk, {"text": "译文" + chunk["source"][:8]})
        segments += 1
    return time.perf_counter() - started, segments


def reply_streaming(kilobytes, steps=200):
    """A growing reply: worst single refresh while segments complete."""
    text, blocks = document(kilobytes), [BLOCK.strip()]
    stream, worst = IncrementalReply(), 0.0
    for step in range(1, steps + 1):
        tick = time.perf_counter()
        source = text[:len(text) * step // steps]
        stream.sync(source, generating=step < steps, scope="bench", code_blocks=blocks)
        stream.render()
        while (chunk := stream.next_chunk()) is not None:
            assert stream.accept(chunk, {"text": "译文" + chunk["source"][:8]})
            stream.sync(source, generating=step < steps, scope="bench", code_blocks=blocks)
            stream.render()
        worst = max(worst, time.perf_counter() - tick)
    return worst


class LoopbackSSH:
    """A local child process per transfer, with a fixed simulated session setup time."""
    RECEIVER = ("import hashlib,json,sys,time;time.sleep({delay});raw=sys.stdin.buffer.read();"
                "print(json.dumps({{'ok':True,'sha256':hashlib.sha256(raw).hexdigest(),'size':len(raw)}}))")

    def __init__(self, delay):
        self.config, self.delay = {"session": "bridge-main"}, delay

    def command_args(self, command):
        return [sys.executable, "-c", self.RECEIVER.format(delay=self.delay)]

    decode_result = staticmethod(core.SSH.decode_result)

    def action(self, action, **kwargs):
        if action == "attachment_prepare":
            self.files = kwargs["files"]
            return {"completed_ids": []}
        return {"files": [{"id": entry["id"], "path": "/workspace/example/" + entry["id"]} for entry in self.files]}


def attachment_upload(count, delay):
    folder = workspace / f"files-{count}-{delay}"
    folder.mkdir(exist_ok=True)
    sources = []
    for index in range(count):
        path = folder / f"attachment-{index}.bin"
        path.write_bytes(bytes([index]) * 65536)
        sources.append(path)
    bundle = media.build_bundle(sources, previews=False, data_dir=workspace / "data")
    started = time.perf_counter()
    receipts = media.upload_bundle(LoopbackSSH(delay), bundle)
    elapsed = time.perf_counter() - started
    assert [receipt["name"] for receipt in receipts] == [path.name for path in sources], "attachment order"
    return elapsed


def video_preview():
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        return None
    video = workspace / "synthetic.mp4"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=6:size=320x240:rate=10",
                    "-pix_fmt", "yuv420p", "-y", str(video)], check=True)
    timings = []
    for _ in range(3):
        started = time.perf_counter()
        bundle = media.build_bundle([video], data_dir=workspace / "data")
        timings.append(time.perf_counter() - started)
        assert [entry["role"] for entry in bundle["files"]] == ["original", "preview", "metadata"], bundle["originals"][0].get("warning")
    return statistics.median(timings)


def cached_reply_replay(paragraphs=12):
    """Phone page after a backend restart: a reply whose segments are all cached keeps growing."""
    from fastapi.testclient import TestClient
    import mobile_service as mobile

    data = workspace / "mobile-data"
    origin, context, profile = "https://bridge.example.test", "a" * 64, "synthetic-profile"
    core.atomic_json(data / "config.json", {"schema_version": 2, "provider": profile, "profiles": {profile: {
        "label": "Synthetic", "model": "synthetic-model", "kind": "api", "base_url": "https://api.example.test",
        "protocol": "responses", "key_encrypted": "", "key_env": "SYNTHETIC_BENCH_UNUSED"}},
        "ssh": {"host": "synthetic-host", "transport": "desktop"}})
    # Paragraphs of about one translation segment each (segments are capped near 650 characters).
    text = "".join(" ".join(f"Synthetic progress sentence {index}.{part} is complete and ready for reading."
                            for part in range(8)) + "\n\n" for index in range(paragraphs))
    reply = {"context": context, "text": text + "An unfinished tail", "generating": True, "mode": "Code", "code_blocks": []}
    calls = {"model": 0}

    class Remote:
        def action(self, action, **kwargs):
            if action == "capture":
                return dict(reply)
            if action == "probe":
                return {"ready": False, "mode": "Code", "title": "Synthetic", "context": context, "busy": True}
            raise AssertionError(action)

    class Translator:
        def translate_reply(self, source, code_blocks=None):
            calls["model"] += 1
            return {"text": "译文：" + source[:12], "model": "synthetic-model"}

    def service():
        return mobile.MobileBridge(data, ssh_factory=lambda config: Remote(), translator_factory=lambda *_: Translator())

    def post(client, headers, bridge):
        state = client.get("/api/state").json()
        payload = {"id": os.urandom(16).hex(), "action": "translate_reply", "profile": profile, "source": "",
                   "source_hash": state["reply"]["source_hash"], "expected_context": context, "english": "",
                   "auto_enter": False, "attachment_ids": [], "retry": False, "incremental": True,
                   "connection_revision": state["connection_revision"]}
        return client.post("/api/jobs", headers=headers, json=payload).json()

    def browser(bridge, start_worker):
        """The page posts one segment job at a time and reads results on its one-second timer."""
        app = mobile.create_app(data, origin, start_worker=start_worker, bridge=bridge)
        with TestClient(app, base_url=origin) as client:
            note = mobile.issue_pairing_code(data)
            code = next(line.split("：", 1)[1].strip() for line in note.read_text(encoding="utf-8").splitlines()
                        if line.startswith("配对码："))
            csrf = client.post("/api/login", headers={"Origin": origin}, json={"code": code, "label": "Bench"}).json()["csrf"]
            headers = {"Origin": origin, "X-CSRF-Token": csrf}
            bridge.target = {"context": context, "ready": False, "mode": "Code"}
            bridge.accept_capture(reply, context)
            started, jobs = time.perf_counter(), 0
            while True:
                job = post(client, headers, bridge)
                jobs += 1
                while job["state"] not in {"translated", "failed", "unknown"}:
                    if not start_worker:
                        bridge.run_next_job()
                    else:
                        elapsed = time.perf_counter() - started
                        time.sleep(1 - elapsed % 1)   # next tick of the page's 1000 ms job timer
                    job = client.get("/api/jobs/" + job["id"]).json()
                assert job["state"] == "translated", job
                if job["result"]["translated_source"] == text:
                    return time.perf_counter() - started, jobs

    browser(service(), False)                 # first read pays for every segment once
    paid = calls["model"]
    elapsed, jobs = browser(service(), True)   # restarted backend, live worker, same reply
    assert calls["model"] == paid, "replay must not translate again"
    return elapsed, jobs, paid


for size in (20, 100):
    seconds, segments = reply_catch_up(size)
    results[f"reply_catch_up_{size}kb_ms"] = round(seconds * 1000, 1)
    results[f"reply_catch_up_{size}kb_segments"] = segments
    results[f"reply_worst_refresh_{size}kb_ms"] = round(reply_streaming(size) * 1000, 1)
results["upload_8_files_no_latency_s"] = round(statistics.median(attachment_upload(8, 0) for _ in range(3)), 3)
results["upload_8_files_300ms_session_s"] = round(statistics.median(attachment_upload(8, .3) for _ in range(3)), 3)
preview = video_preview()
results["video_preview_6s_clip_s"] = round(preview, 3) if preview is not None else "skipped (no FFmpeg)"
elapsed, jobs, paid = cached_reply_replay()
results["cached_reply_segments"] = paid
results["cached_reply_replay_s"] = round(elapsed, 2)
results["cached_reply_replay_jobs"] = jobs
results["cached_reply_model_calls_on_replay"] = 0
shutil.rmtree(workspace, ignore_errors=True)
if args.json:
    print(json.dumps(results, ensure_ascii=False))
else:
    for name, value in results.items():
        print(f"{name:40s} {value}")
