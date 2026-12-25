import hashlib
import json
import threading
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import pytest
from PIL import Image

from core import BridgeError, send_fingerprint
from media import build_bundle, compose_prompt, snapshot, upload_bundle, upload_file


def test_images_keep_original_bytes_and_generate_separate_preview(tmp_path):
    source = tmp_path / "原图.png"
    Image.new("RGB", (2000, 1000), "#2466ae").save(source)
    before = source.read_bytes()
    bundle = build_bundle([source], data_dir=tmp_path / "data")
    assert source.read_bytes() == before
    assert len(bundle["originals"]) == 1 and len(bundle["files"]) == 2
    assert bundle["originals"][0]["sha256"] == hashlib.sha256(before).hexdigest()
    preview = next(f for f in bundle["files"] if f["role"] == "preview")
    with Image.open(preview["path"]) as image:
        assert max(image.size) == 1568
    assert preview["parent_id"] == bundle["originals"][0]["id"]


def test_missing_file_and_directory_rejected(tmp_path):
    for path in [tmp_path, tmp_path / "missing"]:
        with pytest.raises(BridgeError):
            snapshot(path)


def test_previews_can_be_disabled_and_same_names_remain_distinct(tmp_path):
    sources = []
    for folder in ["a", "b"]:
        directory = tmp_path / folder
        directory.mkdir()
        source = directory / "same.png"
        source.write_bytes(folder.encode())
        sources.append(source)
    bundle = build_bundle(sources, previews=False, data_dir=tmp_path / "data")
    assert len(bundle["files"]) == 2
    assert len({f["id"] for f in bundle["files"]}) == 2
    assert len({f["sha256"] for f in bundle["files"]}) == 2


def test_cancel_stops_before_file_processing(tmp_path):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BridgeError, match="已停止"):
        build_bundle([tmp_path / "missing"], cancel=cancel)


def test_attachment_identity_changes_duplicate_detection():
    target = {"session": "bridge-main"}
    a = [{"local_path": "same.png", "sha256": "a"}]
    b = [{"local_path": "same.png", "sha256": "b"}]
    assert send_fingerprint("hello", target, a) != send_fingerprint("hello", target, b)
    assert send_fingerprint("hello", target) != send_fingerprint("hello", target, a)


def test_prompt_names_are_quoted_and_videos_described_as_samples():
    receipts = [{"name": '视频 "test" $(whoami).mp4', "kind": "video", "size": 123,
                 "remote_path": "/workspace/attachment.mp4", "preview_path": "/workspace/preview.jpg",
                 "metadata_path": "/workspace/meta.json"}]
    text = compose_prompt("Analyze these files.", receipts)
    assert text.startswith("Analyze these files.")
    assert json.dumps(receipts[0]["name"], ensure_ascii=False) in text
    assert "sampled frames only" in text and "no audio" not in text
    assert "transcribe audio" in text and '"/workspace/preview.jpg"' in text
    assert compose_prompt("unchanged", []) == "unchanged"


def test_changed_file_is_not_uploaded(tmp_path):
    path = tmp_path / "test.txt"
    path.write_text("before")
    entry = snapshot(path)
    path.write_text("after - changed length")
    with patch("media.subprocess.Popen") as popen:
        with pytest.raises(BridgeError, match="已变化"):
            upload_file(SimpleNamespace(config={"session": "bridge-main"}), "f" * 32, entry)
        assert not popen.called


class LoopbackClient:
    """Stands in for SSH: a local child process that verifies and reports the stream."""
    RECEIVER = ("import hashlib,json,sys,time;time.sleep({delay});raw=sys.stdin.buffer.read();"
                "print(json.dumps({{'ok':True,'sha256':hashlib.sha256(raw).hexdigest(),'size':len(raw)}}))")

    def __init__(self, delay=0.0):
        import sys
        self.python = sys.executable
        self.config = {"session": "bridge-main"}
        self.delay = delay
        self.actions, self.commands = [], []

    def command_args(self, command):
        self.commands.append(command)
        return [self.python, "-c", self.RECEIVER.format(delay=self.delay)]

    def decode_result(self, stdout, stderr, returncode):
        from core import SSH
        return SSH.decode_result(stdout, stderr, returncode)

    def action(self, action, **kwargs):
        self.actions.append((action, kwargs))
        if action == "attachment_prepare":
            self.manifest = kwargs["files"]
            return {"completed_ids": []}
        return {"files": [{"id": entry["id"], "path": "/workspace/example/" + entry["id"]} for entry in self.manifest]}


def synthetic_files(tmp_path, count):
    sources = []
    for index in range(count):
        source = tmp_path / f"附件-{index}.txt"
        source.write_bytes(f"synthetic attachment {index}".encode())
        sources.append(source)
    return sources


def test_parallel_uploads_keep_attachment_order_and_verify_every_file(tmp_path):
    sources = synthetic_files(tmp_path, 7)
    bundle = build_bundle(sources, previews=False, data_dir=tmp_path / "data")
    client = LoopbackClient()
    messages = []
    receipts = upload_bundle(client, bundle, progress=messages.append)
    assert [receipt["name"] for receipt in receipts] == [source.name for source in sources]
    assert [receipt["local_path"] for receipt in receipts] == [str(source.resolve()) for source in sources]
    assert [receipt["remote_path"] for receipt in receipts] == ["/workspace/example/" + f["id"] for f in bundle["originals"]]
    assert len(client.commands) == 7 and sorted(messages) == sorted(f"上传附件 {i+1}/7：{s.name}" for i, s in enumerate(sources))
    assert [name for name, _ in client.actions] == ["attachment_prepare", "attachment_finish"]


def test_failed_parallel_upload_stops_before_finish_and_reports_the_cause(tmp_path):
    sources = synthetic_files(tmp_path, 5)
    bundle = build_bundle(sources, previews=False, data_dir=tmp_path / "data")
    client = LoopbackClient()
    # One file changes after it was fingerprinted; its transfer must fail the send.
    sources[2].write_bytes(b"changed after snapshot, different length")
    with pytest.raises(BridgeError, match="已变化"):
        upload_bundle(client, bundle)
    assert [name for name, _ in client.actions] == ["attachment_prepare"], "No finish, so nothing can be sent"


def test_stop_request_cancels_parallel_uploads(tmp_path):
    bundle = build_bundle(synthetic_files(tmp_path, 4), previews=False, data_dir=tmp_path / "data")
    client = LoopbackClient(delay=5)
    cancel = threading.Event()
    threading.Timer(.2, cancel.set).start()
    import time
    started = time.monotonic()
    with pytest.raises(BridgeError, match="已停止"):
        upload_bundle(client, bundle, cancel=cancel)
    assert time.monotonic() - started < 4, "Stop must not wait for the slow transfers to finish"
    assert [name for name, _ in client.actions] == ["attachment_prepare"]


def test_generated_previews_are_removed_after_use_and_originals_stay(tmp_path):
    from media import discard_bundle
    source = tmp_path / "图片.png"
    Image.new("RGB", (64, 64), "#2466ae").save(source)
    data = tmp_path / "data"
    bundle = build_bundle([source], data_dir=data)
    folder = data / "attachments" / bundle["batch_id"]
    assert folder.is_dir() and any(f["role"] == "preview" for f in bundle["files"])
    discard_bundle(bundle, data)
    assert not folder.exists() and source.is_file()
    discard_bundle(None, data)
    discard_bundle({"batch_id": "../outside"}, data)
    assert source.is_file()

    # A preparation that fails part-way leaves no preview folder behind.
    with pytest.raises(BridgeError):
        build_bundle([source, tmp_path / "missing.png"], data_dir=data)
    assert not any((data / "attachments").iterdir())
