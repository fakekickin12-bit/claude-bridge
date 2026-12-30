"""Kept-open desktop sessions and the Windows host installer, with local stand-in processes only."""
import base64
import io
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

import desktop_link
from core import BridgeError
try:
    import remote                     # the Ubuntu helper itself; it needs fcntl, so only Linux can load it
except ImportError:
    remote = None
needs_helper = pytest.mark.skipif(remote is None, reason="The Ubuntu helper runs on Linux only")
from desktop_link import DesktopLink, LineChannel, WindowsHost

# A stand-in for the remote line session: started once, answers every request line.
SERVER = r'''
import json, os, sys, time
mode = sys.argv[1]
log = sys.argv[2]
with open(log, "a") as handle:
    handle.write("start\n")
if mode == "legacy":
    sys.stdin.read()          # A helper from before this feature waits for one whole request.
    sys.exit(0)
if mode == "refused":
    sys.stderr.write("Permission denied (publickey).\n")
    sys.exit(255)
print(json.dumps({"ok": True, "serve": "desktop"}), flush=True)
for line in sys.stdin:
    request = json.loads(line)
    action = request["action"]
    if mode == "stall" and action == "desktop_input":
        time.sleep(30)
    if mode == "drop" and action == "desktop_input":
        os._exit(1)
    if action == "desktop_close" and request.get("viewer_id") == "bad":
        print(json.dumps({"id": request["id"], "ok": False, "error": "合成错误"}), flush=True)
        continue
    print(json.dumps({"id": request["id"] - (1 if mode == "stale" else 0), "ok": True, "echo": request, "pid": os.getpid()}), flush=True)
    if mode == "stale":
        print(json.dumps({"id": request["id"], "ok": True, "echo": request, "pid": os.getpid()}), flush=True)
'''


@pytest.fixture
def server(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(SERVER, encoding="utf-8")
    log = tmp_path / "starts.log"

    def args(mode="serve"):
        return lambda host, command: [sys.executable, str(script), mode, str(log)]

    def starts():
        return log.read_text().count("start") if log.exists() else 0

    return SimpleNamespace(args=args, starts=starts)


class Single:
    """The one-request-per-SSH-session path that existed before."""
    def __init__(self):
        self.calls = []

    def __call__(self, connection):
        return self

    def action(self, action, **values):
        self.calls.append((action, values))
        return {"single": True}


def test_one_session_serves_many_requests_in_order(server):
    link = DesktopLink("ubuntu", command_args=server.args(), single_factory=Single())
    connection = {"host": "synthetic-host"}
    answers = [link.call(connection, "desktop_frame", viewer_id="a" * 32, image_hash="合成") for _ in range(25)]
    assert server.starts() == 1, "Twenty-five frames, one session"
    assert len({answer["pid"] for answer in answers}) == 1
    assert answers[0]["echo"]["action"] == "desktop_frame" and answers[0]["echo"]["image_hash"] == "合成"
    assert [answer["echo"]["id"] for answer in answers] == list(range(1, 26))
    with pytest.raises(BridgeError, match="合成错误"):
        link.call(connection, "desktop_close", viewer_id="bad")
    assert link.call(connection, "desktop_close", viewer_id="b" * 32)["echo"]["viewer_id"] == "b" * 32
    with pytest.raises(BridgeError, match="不支持"):
        link.call(connection, "send", text="never")
    link.close()
    assert link.channel is None


def test_changed_host_or_closed_link_starts_a_new_session(server):
    link = DesktopLink("ubuntu", command_args=server.args(), single_factory=Single())
    first = link.call({"host": "synthetic-host"}, "desktop_frame", viewer_id="a" * 32)["pid"]
    second = link.call({"host": "other-host"}, "desktop_frame", viewer_id="a" * 32)["pid"]
    link.close()
    third = link.call({"host": "other-host"}, "desktop_frame", viewer_id="a" * 32)["pid"]
    assert len({first, second, third}) == 3 and server.starts() == 3
    link.close()


def test_older_ubuntu_helper_falls_back_to_single_requests_without_asking_again(server, monkeypatch):
    monkeypatch.setattr(desktop_link, "HANDSHAKE_SECONDS", 0.5)
    single = Single()
    link = DesktopLink("ubuntu", command_args=server.args("legacy"), single_factory=single,
                       channel_factory=lambda args: LineChannel(args, handshake=0.5))
    connection = {"host": "synthetic-host"}
    for _ in range(3):
        assert link.call(connection, "desktop_frame", timeout=30, viewer_id="a" * 32) == {"single": True}
    assert server.starts() == 1, "The unsupported helper is not started for every frame"
    assert [name for name, _ in single.calls] == ["desktop_frame"] * 3
    assert single.calls[0][1] == {"timeout": 30, "viewer_id": "a" * 32}


def test_lost_or_silent_session_reports_uncertainty_and_never_replays_input(server):
    connection = {"host": "synthetic-host"}
    for mode in ("stall", "drop"):
        single = Single()
        link = DesktopLink("ubuntu", command_args=server.args(mode), single_factory=single)
        before = server.starts()
        assert link.call(connection, "desktop_frame", viewer_id="a" * 32)["echo"]["action"] == "desktop_frame"
        started = time.monotonic()
        with pytest.raises(BridgeError, match="未确认"):
            link.call(connection, "desktop_input", timeout=1, request_id="c" * 32)
        assert time.monotonic() - started < 10
        assert single.calls == [], "An input whose answer was lost is not sent again by another route"
        # The next read simply opens a fresh session.
        assert link.call(connection, "desktop_frame", viewer_id="a" * 32)["echo"]["action"] == "desktop_frame"
        assert server.starts() == before + 2
        link.close()


def test_answers_are_matched_by_number_not_by_arrival(server):
    link = DesktopLink("ubuntu", command_args=server.args("stale"), single_factory=Single())
    answer = link.call({"host": "synthetic-host"}, "desktop_frame", viewer_id="a" * 32)
    assert answer["echo"]["id"] == 1, "A leftover answer with another number is skipped"
    link.close()


def test_windows_host_without_helper_explains_what_to_do(server):
    link = DesktopLink("windows", command_args=server.args("refused"),
                       channel_factory=lambda args: LineChannel(args, handshake=5))
    with pytest.raises(BridgeError) as error:
        link.call({"host": "synthetic-windows"}, "desktop_frame", viewer_id="a" * 32)
    assert "配置 Windows 主机" in str(error.value) and "Permission denied" in str(error.value)
    assert "relay" in base64.b64decode(desktop_link.windows_serve_command().rsplit(" ", 1)[1]).decode("utf-16-le")


@needs_helper
def test_ubuntu_line_session_answers_each_request_like_a_single_one(monkeypatch):
    seen = []

    def dispatch(request):
        seen.append(request)
        if request["viewer_id"] == "bad":
            raise remote.RemoteError("合成错误")
        return {"closed": True, "viewer_id": request["viewer_id"]}

    monkeypatch.setattr(remote, "dispatch", dispatch)
    source = io.StringIO("\n".join([
        json.dumps({"id": 1, "action": "desktop_close", "viewer_id": "a" * 32}),
        json.dumps({"id": 2, "action": "send", "text": "never"}),
        json.dumps({"id": 3, "action": "desktop_close", "viewer_id": "bad"}),
        "not json"]) + "\n")
    sink = io.StringIO()
    remote.serve_desktop(source, sink)
    lines = [json.loads(line) for line in sink.getvalue().splitlines()]
    assert lines[0]["serve"] == "desktop" and lines[0]["ok"] is True
    assert lines[1] == {"id": 1, "ok": True, "closed": True, "viewer_id": "a" * 32}
    assert lines[2]["id"] == 2 and lines[2]["ok"] is False, "Only desktop viewer actions run in a line session"
    assert lines[3] == {"id": 3, "ok": False, "error": "合成错误"}
    assert lines[4]["ok"] is False and lines[4]["id"] is None
    assert seen == [{"id": 1, "action": "desktop_close", "viewer_id": "a" * 32, "transport": "desktop"},
                    {"id": 3, "action": "desktop_close", "viewer_id": "bad", "transport": "desktop"}]
    assert sink.getvalue().isascii()


def test_windows_installer_sends_the_helper_as_data_and_reads_a_plain_answer():
    calls = []

    def runner(args, **options):
        calls.append((args, options))
        return subprocess.CompletedProcess(args, 0, 'noise\n{"ok": true, "configured": true, "interactive": false}\n', "")

    host = WindowsHost({"host": "synthetic-windows"}, runner=runner)
    assert host.install()["configured"] is True
    args, options = calls[0]
    assert args[:2] == ["ssh", "-T"] and "BatchMode=yes" in args and "StrictHostKeyChecking=yes" in args
    assert args[-2] == "synthetic-windows"
    command = args[-1]
    assert command.startswith("powershell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand ")
    assert len(command) < 4000, "Short enough for any Windows command line"
    script = base64.b64decode(command.rsplit(" ", 1)[1]).decode("utf-16-le")
    assert "ReadToEnd" in script and "-Mode setup" in script and "UTF8Encoding $true" in script
    payload = json.loads(options["input"])
    assert options["input"].isascii() and "Invoke-AgentRequest" in payload["source"] and "桌面" in payload["source"]

    host.probe()
    assert "-Mode probe" in base64.b64decode(calls[1][0][-1].rsplit(" ", 1)[1]).decode("utf-16-le")

    failing = WindowsHost({"host": "synthetic-windows"}, runner=lambda args, **options: subprocess.CompletedProcess(
        args, 0, '{"ok": false, "error": "Windows 桌面助手尚未安装。"}\n', ""))
    with pytest.raises(BridgeError, match="尚未安装"):
        failing.probe()
    refused = WindowsHost({"host": "synthetic-windows"}, runner=lambda args, **options: subprocess.CompletedProcess(
        args, 255, "", "Permission denied (publickey)."))
    with pytest.raises(BridgeError, match="Permission denied"):
        refused.probe()
    silent = WindowsHost({"host": "synthetic-windows"}, runner=lambda args, **options: subprocess.CompletedProcess(args, 0, "", ""))
    with pytest.raises(BridgeError, match="未返回有效响应"):
        silent.probe()
    for bad in ("", "-oProxyCommand=evil", "host name", None):
        with pytest.raises(BridgeError):
            WindowsHost({"host": bad})


@needs_helper
def test_ubuntu_helper_passes_on_why_a_page_cannot_receive_a_message(monkeypatch, capsys):
    import desktop_remote

    def refuse(request):
        error = desktop_remote.DesktopError("Claude 客户端尚未就绪：Code 新会话还没有选择项目目录。")
        error.hint = "session_setup"
        raise error

    monkeypatch.setattr(desktop_remote, "dispatch", refuse)
    with pytest.raises(remote.RemoteError) as raised:
        remote.dispatch({"action": "check_ready", "transport": "desktop"})
    assert raised.value.hint == "session_setup" and raised.value.not_submitted is False
    from core import SSH
    with pytest.raises(BridgeError) as decoded:
        SSH.decode_result(json.dumps({"ok": False, "error": "x", "hint": "session_setup"}), "", 0)
    assert decoded.value.hint == "session_setup"
    with pytest.raises(BridgeError) as plain:
        SSH.decode_result(json.dumps({"ok": False, "error": "x", "hint": {"not": "text"}}), "", 0)
    assert plain.value.hint == ""
