"""The Ubuntu helper is identified by its content, checked with every call and updated at most once.
Synthetic helper sources and a scripted SSH transport only."""
import io
import json
import sys
from pathlib import Path

from types import SimpleNamespace

import pytest

import core

HOST = "synthetic-host"
OLD_REVISION = "0" * 64


def piped(value):
    """Standard input as the installer reads it: UTF-8 bytes, whatever the text encoding of the session is."""
    return SimpleNamespace(buffer=io.BytesIO(json.dumps(value, ensure_ascii=False).encode("utf-8")))


def sources(body="new reader"):
    """Three helper files that all announce the same version text."""
    return {name: f'VERSION = "1.27.17"\n# {name}: {body}\n' for name in core.HELPER_FILES}


class Transport:
    """Stands in for ssh: answers each kind of command from a script and records what was asked."""

    def __init__(self, client, monkeypatch):
        self.guard, self.install, self.legacy, self.calls = [], [], [], []
        monkeypatch.setattr(client, "run", self.run)

    def run(self, command, payload, timeout=30):
        kind = "install" if "sources" in payload else "legacy" if command == core.LEGACY_HELPER else "guard"
        self.calls.append((kind, payload.get("action", "")))
        answer = getattr(self, kind).pop(0)
        if isinstance(answer, Exception):
            raise answer
        return core.SSH.decode_result(json.dumps(answer), "", 0)

    def count(self, kind):
        return sum(1 for name, _ in self.calls if name == kind)


def mismatch(revision=OLD_REVISION, installed=True):
    files = {name: ("1" * 64 if installed else None) for name in core.HELPER_FILES}
    return {"ok": False, "not_submitted": True, "error": "helper revision mismatch",
            "helper": {"revision": revision, "expected": "ignored", "files": files}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name, text in sources().items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    monkeypatch.setattr(core, "RESOURCE_DIR", tmp_path)
    monkeypatch.setattr(core, "HELPER_STATE", {})
    ssh = core.SSH({"host": HOST, "transport": "desktop"})
    ssh.transport = Transport(ssh, monkeypatch)
    ssh.revision = core.helper_revision()
    return ssh


def test_revision_follows_content_not_the_version_text():
    current, older = sources("new reader"), sources("old reader")
    assert all('VERSION = "1.27.17"' in text for text in (*current.values(), *older.values()))
    assert core.helper_revision(current) != core.helper_revision(older), "Same version text, different code"
    assert core.helper_revision(current) == core.helper_revision(dict(reversed(list(current.items()))))
    one_file = {**current, "desktop_remote.py": current["desktop_remote.py"] + "\n"}
    assert core.helper_revision(one_file) != core.helper_revision(current), "Any file, any byte"
    swapped = {**current, "remote.py": current["desktop_stream.py"], "desktop_stream.py": current["remote.py"]}
    assert core.helper_revision(swapped) != core.helper_revision(current)
    assert len(core.helper_revision(current)) == 64


def test_guard_runs_the_helper_only_at_the_expected_revision(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / ".local/share/claude-bridge"
    folder.mkdir(parents=True)
    files = sources()
    files["remote.py"] = 'import json, sys\nprint(json.dumps({"ok": True, "ran": sys.argv[1:], "path": sys.path[0]}))\n'
    for name, text in files.items():
        (folder / name).write_bytes(text.encode("utf-8"))
    revision = core.helper_revision(files)
    assert revision in core.helper_command(revision=revision) and "--receive" in core.helper_command("--receive", "x", revision=revision)

    monkeypatch.setattr(sys, "argv", ["-c", revision, "--desktop-serve"])
    monkeypatch.setattr(sys, "path", list(sys.path))
    exec(core.GUARD, {})
    ran = json.loads(capsys.readouterr().out)
    assert ran == {"ok": True, "ran": ["--desktop-serve"], "path": str(folder)}

    (folder / "desktop_remote.py").write_bytes(b'VERSION = "1.27.17"\n# an older reader\n')
    monkeypatch.setattr(sys, "argv", ["-c", revision])
    with pytest.raises(SystemExit):
        exec(core.GUARD, {})
    refused = json.loads(capsys.readouterr().out)
    assert refused["ok"] is False and refused["not_submitted"] is True and "ran" not in refused, "The other helper was not run"
    assert refused["helper"]["expected"] == revision and refused["helper"]["revision"] != revision
    assert refused["helper"]["files"]["remote.py"] and len(refused["helper"]["files"]) == 3
    with pytest.raises(core.HelperMismatch) as raised:
        core.SSH.decode_result(json.dumps(refused), "", 0)
    assert raised.value.not_submitted is True and raised.value.hint == "helper_update"

    (folder / "desktop_stream.py").unlink()
    with pytest.raises(SystemExit):
        exec(core.GUARD, {})
    assert json.loads(capsys.readouterr().out)["helper"]["files"]["desktop_stream.py"] is None


def test_a_different_helper_is_updated_once_verified_and_then_used(client):
    transport = client.transport
    transport.guard = [mismatch(), {"ok": True, "text": "read by the new helper"}]
    transport.install = [{"ok": True, "revision": client.revision, "previous": OLD_REVISION}]
    result = client.action("capture", context="a" * 64)
    assert result["text"] == "read by the new helper"
    assert transport.calls == [("guard", "capture"), ("install", ""), ("guard", "capture")]
    state = core.helper_status(HOST)
    assert state["status"] == "current" and state["revision"] == client.revision and state["previous"] == OLD_REVISION
    notice = core.take_helper_notice(HOST)
    assert OLD_REVISION[:12] in notice and client.revision[:12] in notice and core.take_helper_notice(HOST) == ""
    # From then on every call is still checked, at no extra round trip, and nothing is installed again.
    transport.guard = [{"ok": True, "ready": True}, {"ok": True, "state": "submitted"}]
    assert client.action("check_ready")["ready"] and client.action("send", text="x")["state"] == "submitted"
    assert transport.count("install") == 1 and transport.count("legacy") == 0


def test_a_failed_update_is_reported_once_and_never_retried_by_itself(client):
    transport = client.transport
    transport.guard = [mismatch()] * 4
    transport.install = [core.BridgeError("SSH 操作失败：synthetic disk error")]
    with pytest.raises(core.HelperUpdateError) as first:
        client.action("send", text="Synthetic text", request_id="a" * 32)
    message = str(first.value)
    assert first.value.not_submitted is True and first.value.hint == "helper_update"
    assert OLD_REVISION[:12] in message and client.revision[:12] in message and "synthetic disk error" in message
    assert "草稿" in message and "配置 Ubuntu" in message
    # The next requests do not install again; sending and reading stay refused, with the draft untouched.
    for action in ("send", "check_ready", "capture"):
        with pytest.raises(core.HelperUpdateError) as again:
            client.action(action)
        assert again.value.not_submitted is True and "不会自动重试" in str(again.value)
    assert transport.count("install") == 1 and transport.count("legacy") == 0
    assert core.helper_status(HOST)["status"] == "failed"

    # A delivery that is already under way can still be traced with its original ID, on the helper as it is.
    transport.guard = [mismatch(), mismatch()]
    transport.legacy = [{"ok": True, "found": True, "state": "submitted"}, {"ok": True, "version": "1.27.17"}]
    receipt = client.action("delivery_status", request_id="b" * 32, fingerprint="c" * 64)
    assert receipt["state"] == "submitted" and receipt["helper_unverified"] is True
    assert client.action("probe")["helper_unverified"] is True
    assert transport.calls[-4:] == [("guard", "delivery_status"), ("legacy", "delivery_status"), ("guard", "probe"), ("legacy", "probe")]
    assert transport.count("install") == 1

    # 「配置 Ubuntu」 is the way out: it installs, verifies and clears the failure.
    transport.install = [{"ok": True, "revision": client.revision, "previous": OLD_REVISION}]
    transport.guard = [{"ok": True, "version": "1.27.17"}, {"ok": True, "text": "ok"}]
    installed = client.install()
    assert installed["helper_revision"] == client.revision and installed["helper_previous"] == OLD_REVISION
    assert core.helper_status(HOST)["status"] == "current" and client.action("capture")["text"] == "ok"


def test_update_waits_while_ubuntu_is_taking_an_instruction(client, monkeypatch):
    transport = client.transport
    clock = [100.0]
    monkeypatch.setattr(core.time, "monotonic", lambda: clock[0])
    busy = {"ok": False, "busy": True, "revision": OLD_REVISION, "error": "busy"}
    transport.guard = [mismatch()] * 3
    transport.install = [busy]
    with pytest.raises(core.HelperUpdateError) as deferred:
        client.action("send", text="x")
    assert deferred.value.not_submitted is True and "稍后会再试一次" in str(deferred.value)
    assert core.helper_status(HOST)["status"] == "deferred"
    with pytest.raises(core.HelperUpdateError):
        client.action("send", text="x")
    assert transport.count("install") == 1, "Not hammered while the wait lasts"
    clock[0] += core.HELPER_DEFER_SECONDS + 1
    transport.install = [{"ok": True, "revision": client.revision, "previous": OLD_REVISION}]
    transport.guard = [mismatch(), {"ok": True, "state": "submitted"}]
    assert client.action("send", text="x")["state"] == "submitted" and transport.count("install") == 2

    # Busy every time: after a few tries it counts as failed and stops.
    core.HELPER_STATE.clear()
    transport.calls.clear()
    for attempt in range(core.HELPER_DEFER_LIMIT + 2):
        transport.guard, transport.install = [mismatch()], [busy]
        with pytest.raises(core.HelperUpdateError):
            client.action("send", text="x")
        clock[0] += core.HELPER_DEFER_SECONDS + 1
    assert transport.count("install") == core.HELPER_DEFER_LIMIT and core.helper_status(HOST)["status"] == "failed"


@pytest.mark.parametrize("answer, fragment", [
    ({"ok": False, "error": "verify", "revision": OLD_REVISION, "written": "2" * 64}, "已恢复原来的文件"),
    ({"ok": True, "revision": "3" * 64, "previous": OLD_REVISION}, "不一致"),
    ({"ok": True, "previous": OLD_REVISION}, "不一致"),
])
def test_an_update_that_cannot_be_confirmed_is_a_failure(client, answer, fragment):
    transport = client.transport
    transport.guard, transport.install = [mismatch(), mismatch()], [answer]
    with pytest.raises(core.HelperUpdateError) as raised:
        client.action("capture")
    assert fragment in str(raised.value) and core.helper_status(HOST)["status"] == "failed"
    with pytest.raises(core.HelperUpdateError):
        client.action("capture")
    assert transport.count("install") == 1


def test_still_different_after_a_reported_update_stops_instead_of_looping(client):
    transport = client.transport
    transport.guard = [mismatch(), mismatch("4" * 64), mismatch("4" * 64)]
    transport.install = [{"ok": True, "revision": client.revision, "previous": OLD_REVISION}]
    with pytest.raises(core.HelperUpdateError) as raised:
        client.action("capture")
    assert "复核仍不一致" in str(raised.value) and transport.count("install") == 1
    with pytest.raises(core.HelperUpdateError):
        client.action("capture")
    assert transport.count("install") == 1 and core.helper_status(HOST)["status"] == "failed"


def test_a_helper_changed_by_someone_else_after_the_update_is_not_fought_over(client, monkeypatch):
    transport = client.transport
    monkeypatch.setattr(core.time, "monotonic", lambda: 100.0)      # a clock that does not move between requests
    transport.guard = [mismatch(), {"ok": True, "text": "ok"}, mismatch("5" * 64), mismatch("5" * 64), mismatch("5" * 64)]
    transport.install = [{"ok": True, "revision": client.revision, "previous": OLD_REVISION}]
    assert client.action("capture")["text"] == "ok"
    for _ in range(2):
        with pytest.raises(core.HelperUpdateError) as raised:
            client.action("send", text="x")
        assert "另一个" in str(raised.value) and ("5" * 12) in str(raised.value) and raised.value.not_submitted is True
    assert transport.count("install") == 1 and core.helper_status(HOST)["status"] == "conflict"
    transport.legacy = [{"ok": True, "found": False}]
    assert client.action("delivery_status", request_id="b" * 32, fingerprint="c" * 64)["helper_unverified"] is True


def test_a_helper_that_was_never_installed_is_not_installed_behind_the_users_back(client):
    transport = client.transport
    transport.guard = [mismatch(installed=False)] * 2
    for action in ("capture", "delivery_status"):
        with pytest.raises(core.HelperUpdateError) as raised:
            client.action(action)
        assert "还没有安装" in str(raised.value) and "配置 Ubuntu" in str(raised.value)
    assert transport.count("install") == 0 and transport.count("legacy") == 0


def test_a_new_program_revision_starts_from_a_clean_slate(client, tmp_path):
    transport = client.transport
    transport.guard, transport.install = [mismatch()], [core.BridgeError("synthetic failure")]
    with pytest.raises(core.HelperUpdateError):
        client.action("capture")
    (tmp_path / "desktop_remote.py").write_text('VERSION = "1.27.17"\n# a newer reader\n', encoding="utf-8")
    newer = core.helper_revision()
    transport.guard = [mismatch(), {"ok": True, "text": "ok"}]
    transport.install = [{"ok": True, "revision": newer, "previous": OLD_REVISION}]
    assert client.action("capture")["text"] == "ok" and transport.count("install") == 2


def test_manual_install_reports_busy_and_unverified_results_without_changing_state_to_current(client):
    transport = client.transport
    transport.install = [{"ok": False, "busy": True, "revision": OLD_REVISION, "error": "busy"}]
    with pytest.raises(core.HelperUpdateError) as raised:
        client.install()
    assert "正在接收" in str(raised.value) and core.helper_status(HOST)["status"] == "failed"
    assert transport.calls == [("install", "")], "Setup is not run on a helper that was not replaced"


def test_installer_puts_the_previous_files_back_when_the_result_is_not_what_was_sent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / ".local/share/claude-bridge"
    folder.mkdir(parents=True)
    previous = sources("old reader")
    for name, text in previous.items():
        (folder / name).write_bytes(text.encode("utf-8"))
    receipt = folder / "desktop-deliveries" / ("a" * 32 + ".json")
    receipt.parent.mkdir()
    receipt.write_text('{"state": "submitting"}')
    monkeypatch.setattr("sys.stdin", piped({"sources": sources(), "revision": "6" * 64}))
    with pytest.raises(SystemExit):
        exec(core.BOOTSTRAP, {})
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and answer["error"] == "verify" and answer["revision"] == core.helper_revision(previous)
    assert all((folder / name).read_bytes() == text.encode("utf-8") for name, text in previous.items())
    assert receipt.read_text() == '{"state": "submitting"}' and not list(folder.glob(".helper-*"))

    # Text outside ASCII arrives intact even when the session's text encoding is not UTF-8.
    chinese = {**sources(), "desktop_remote.py": 'VERSION = "1.27.17"\nREASON = "当前会话的消息列表尚未载入，请稍后刷新。"\n'}
    monkeypatch.setattr("sys.stdin", piped({"sources": chinese, "revision": core.helper_revision(chinese)}))
    exec(core.BOOTSTRAP, {})
    assert json.loads(capsys.readouterr().out)["revision"] == core.helper_revision(chinese)
    assert (folder / "desktop_remote.py").read_bytes() == chinese["desktop_remote.py"].encode("utf-8")
    previous = chinese

    # With the right revision the same call replaces all three and reports what was there before.
    monkeypatch.setattr("sys.stdin", piped({"sources": sources(), "revision": core.helper_revision(sources())}))
    exec(core.BOOTSTRAP, {})
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] and answer["revision"] == core.helper_revision(sources()) and answer["previous"] == core.helper_revision(previous)
    assert all((folder / name).read_bytes() == text.encode("utf-8") for name, text in sources().items())
    assert receipt.read_text() == '{"state": "submitting"}' and not list(folder.glob(".helper-*"))
