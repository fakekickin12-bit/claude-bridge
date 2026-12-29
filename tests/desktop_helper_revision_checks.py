"""A Windows update whose Ubuntu helper stays behind: same version text, different code.

A temporary folder stands in for the Ubuntu home, and the real installer and guard scripts are run
by a real Python through a local shell in place of ssh. Helper sources, receipts and messages are synthetic."""
from pathlib import Path
from unittest.mock import patch
import fcntl
import hashlib
import json
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import core
import media

OLD_MESSAGE = "当前消息的归属尚未确认，请稍后刷新本轮回复。"
REMOTE = '''import json, sys
VERSION = "1.27.17"
import desktop_remote
if sys.argv[1:2] == ["--desktop-serve"]:
    print(json.dumps({"ok": True, "serve": "desktop", "version": VERSION, "reader": desktop_remote.READER}))
elif sys.argv[1:2] == ["--receive"]:
    print(json.dumps({"ok": True, "received": len(sys.stdin.buffer.read()), "reader": desktop_remote.READER}))
else:
    request = json.loads(sys.stdin.read())
    print(json.dumps({"version": VERSION, "reader": desktop_remote.READER, **desktop_remote.answer(request)}))
'''
DESKTOP = '''VERSION = "1.27.17"
READER = "%(reader)s"
def answer(request):
    if request["action"] == "capture":
        return %(capture)s
    return {"ok": True, "action": request["action"]}
'''
OLD = {"remote.py": REMOTE, "desktop_stream.py": 'VERSION = "1.27.17"\n',
       "desktop_remote.py": DESKTOP % {"reader": "old", "capture": repr({"ok": False, "error": OLD_MESSAGE})}}
NEW = {"remote.py": REMOTE, "desktop_stream.py": 'VERSION = "1.27.17"\n',
       "desktop_remote.py": DESKTOP % {"reader": "new", "capture": repr({"ok": True, "text": "First reply.\n\nSecond reply."})}}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Ubuntu:
    """One synthetic Ubuntu account with an installed helper and state the helper owns."""

    def __init__(self, directory, installed=OLD):
        self.home = Path(directory) / "ubuntu-home"
        self.folder = self.home / ".local/share/claude-bridge"
        self.folder.mkdir(parents=True)
        for name, text in (installed or {}).items():
            (self.folder / name).write_bytes(text.encode("utf-8"))
        # State that an update must never touch: a delivery still waiting for its receipt, a reply cursor, an upload.
        self.state = {"desktop-deliveries/" + "a" * 32 + ".json": json.dumps({"request_id": "a" * 32, "state": "submitting"}),
                      "reply-cursors/" + "b" * 64 + ".json": json.dumps({"schema": 1, "rows": [{"text": "Verified reply"}]}),
                      "attachments/synthetic/upload.bin": "synthetic upload"}
        for name, text in self.state.items():
            (self.folder / name).parent.mkdir(parents=True, exist_ok=True)
            (self.folder / name).write_text(text)
        self.commands = []

    def client(self):
        ubuntu = self

        class Local(core.SSH):
            def command_args(self, command):
                ubuntu.commands.append("install" if "tempfile" in command else "guard" if "runpy" in command else "legacy")
                return ["env", "HOME=" + str(ubuntu.home), "sh", "-c", command]
        return Local({"host": "synthetic-host", "transport": "desktop"})

    def helper(self):
        return {name: (self.folder / name).read_bytes().decode("utf-8") for name in core.HELPER_FILES if (self.folder / name).is_file()}

    def state_intact(self):
        return all((self.folder / name).read_text() == text for name, text in self.state.items())

    def leftovers(self):
        return sorted(path.name for path in self.folder.iterdir() if path.name.startswith(".helper-"))


def bundled(directory, sources):
    folder = Path(directory) / ("windows-" + hashlib.sha256(json.dumps(sources).encode()).hexdigest()[:8])
    folder.mkdir(exist_ok=True)
    for name, text in sources.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def refused(call, *fragments):
    try:
        call()
    except core.BridgeError as error:
        for fragment in fragments:
            assert fragment in str(error), (fragment, str(error))
        return error
    raise AssertionError("The request was accepted")


with tempfile.TemporaryDirectory(prefix="bridge-helper-revision-") as directory:
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(directory)
        client = ubuntu.client()
        expected = core.helper_revision()
        assert core.helper_revision(OLD) != expected and OLD["remote.py"] == NEW["remote.py"], "Same version text, other code"

        # --- The reported case, as it was: the updated Windows program keeps talking to the old helper ----
        legacy = subprocess.run(client.command_args(core.LEGACY_HELPER), input=json.dumps({"action": "capture"}),
                                capture_output=True, text=True, timeout=60)
        answer = json.loads(legacy.stdout)
        assert answer["version"] == "1.27.17" and answer["reader"] == "old" and answer["error"] == OLD_MESSAGE, \
            "Unchecked, the old reader answers under the current version text"
        ubuntu.commands.clear()

        # --- Now: the first request notices, updates once, verifies, and is answered by the new reader -----
        result = client.action("capture", context="c" * 64)
        assert result["reader"] == "new" and result["text"] == "First reply.\n\nSecond reply." and result["version"] == "1.27.17"
        assert ubuntu.commands == ["guard", "install", "guard"]
        assert ubuntu.helper() == NEW and ubuntu.state_intact() and not ubuntu.leftovers()
        state = core.helper_status("synthetic-host")
        assert state["status"] == "current" and state["revision"] == expected and state["previous"] == core.helper_revision(OLD)
        assert core.helper_revision(OLD)[:12] in core.take_helper_notice("synthetic-host")
        mode = (ubuntu.folder / "desktop_remote.py").stat().st_mode & 0o777
        assert mode == 0o700 and (ubuntu.folder.stat().st_mode & 0o777) == 0o700
        # Later requests are checked each time without installing again; uploads and the viewer use the same check.
        assert client.action("check_ready")["reader"] == "new" and ubuntu.commands[-1] == "guard" and ubuntu.commands.count("install") == 1
        upload = subprocess.run(client.command_args(core.helper_command("--receive", "e30")), input=b"12345", capture_output=True, timeout=60)
        assert json.loads(upload.stdout) == {"ok": True, "received": 5, "reader": "new"}
        serve = subprocess.run(client.command_args(core.helper_command("--desktop-serve")), input=b"", capture_output=True, timeout=60)
        assert json.loads(serve.stdout)["serve"] == "desktop"
        assert "--receive" in media.helper_command("--receive", "x") and "runpy" in media.helper_command("--receive", "x")

    # --- Another program's helper is never run by mistake: the guard answers instead of the old code --------
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "guard")
        client = ubuntu.client()
        for arguments in (("--receive", "e30"), ("--desktop-serve",), ()):
            out = subprocess.run(client.command_args(core.helper_command(*arguments)), input=b'{"action": "capture"}', capture_output=True, timeout=60)
            refusal = json.loads(out.stdout)
            assert refusal["ok"] is False and "reader" not in refusal and refusal["helper"]["expected"] == core.helper_revision()
            assert refusal["helper"]["revision"] == core.helper_revision(OLD)
        assert ubuntu.helper() == OLD and ubuntu.state_intact()

    # --- Ubuntu is in the middle of taking an instruction: nothing is replaced, and it is tried again later ---
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}), \
         patch.object(core, "HELPER_DEFER_SECONDS", 0):
        ubuntu = Ubuntu(Path(directory) / "busy")
        client = ubuntu.client()
        with open(ubuntu.folder / "desktop.lock", "a") as sending:
            fcntl.flock(sending, fcntl.LOCK_EX)
            error = refused(lambda: client.action("send", text="Synthetic text", request_id="d" * 32), "正在接收另一条指令", "草稿已保留")
            assert error.not_submitted is True and ubuntu.helper() == OLD and ubuntu.state_intact() and not ubuntu.leftovers()
            assert core.helper_status("synthetic-host")["status"] == "deferred"
        assert client.action("send", text="Synthetic text", request_id="d" * 32)["reader"] == "new"
        assert ubuntu.helper() == NEW and ubuntu.commands.count("install") == 2 and ubuntu.state_intact()

    # --- The update fails part-way: the old helper is put back whole, and it is not tried again -------------
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "failing")
        client = ubuntu.client()
        stream = ubuntu.folder / "desktop_stream.py"
        stream.unlink()
        stream.mkdir()                                  # the last of the three cannot be replaced
        (stream / "keep.txt").write_text("in the way")
        error = refused(lambda: client.action("send", text="Synthetic text", request_id="e" * 32), "自动更新没有成功", "草稿", "配置 Ubuntu")
        assert error.not_submitted is True and getattr(error, "hint", "") == "helper_update"
        assert (ubuntu.folder / "remote.py").read_text() == OLD["remote.py"], "A file already replaced was put back"
        assert (ubuntu.folder / "desktop_remote.py").read_text() == OLD["desktop_remote.py"]
        assert (stream / "keep.txt").read_text() == "in the way" and ubuntu.state_intact() and not ubuntu.leftovers()
        installs = ubuntu.commands.count("install")
        for action in ("send", "capture", "check_ready"):
            refused(lambda: client.action(action), "不会自动重试")
        assert ubuntu.commands.count("install") == installs == 1, "A failed update is not repeated"
        # The receipt of a delivery already under way is still readable, from the helper as it is.
        (stream / "keep.txt").unlink()
        stream.rmdir()
        stream.write_text(OLD["desktop_stream.py"])
        receipt = client.action("delivery_status", request_id="a" * 32, fingerprint="f" * 64)
        assert receipt["helper_unverified"] is True and receipt["reader"] == "old" and ubuntu.commands[-1] == "legacy"
        assert ubuntu.commands.count("install") == 1
        # 「配置 Ubuntu」 then installs, verifies and clears the failure.
        with patch.object(core.SSH, "action", lambda self, action, timeout=30, **values: {"ok": True, "action": action}):
            installed = client.install()
        assert installed["helper_revision"] == core.helper_revision() and ubuntu.helper() == NEW and ubuntu.state_intact()
        assert client.action("capture")["reader"] == "new" and core.helper_status("synthetic-host")["status"] == "current"

    # --- What was written is not what was sent: everything is put back and the update counts as failed -------
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "verify")
        client = ubuntu.client()
        real = core.helper_revision
        with patch.object(core, "helper_revision", lambda sources=None: real(sources) if sources is None else "7" * 64):
            refused(lambda: client.action("capture"), "核对不一致", "已恢复原来的文件")
        assert ubuntu.helper() == OLD and ubuntu.state_intact() and not ubuntu.leftovers()
        assert core.helper_status("synthetic-host")["status"] == "failed"

    # --- Two programs with different helpers on one Ubuntu do not take turns replacing it --------------------
    with patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "two")
        desktop, phone = ubuntu.client(), ubuntu.client()
        OTHER = {**NEW, "desktop_remote.py": NEW["desktop_remote.py"].replace('"new"', '"other"')}
        with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)):
            assert desktop.action("capture")["reader"] == "new"
            saved = dict(core.HELPER_STATE)
        (ubuntu.folder / "desktop_remote.py").write_text(OTHER["desktop_remote.py"])      # the other program installs its own
        with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", saved):
            installs = ubuntu.commands.count("install")
            for _ in range(3):
                refused(lambda: desktop.action("send", text="Synthetic text", request_id="1" * 32), "另一个", "同一版本")
            assert ubuntu.commands.count("install") == installs and ubuntu.helper() == OTHER
            assert core.helper_status("synthetic-host")["status"] == "conflict"

    # --- A helper that was never installed is left to 「配置 Ubuntu」 ------------------------------------------
    with patch.object(core, "RESOURCE_DIR", bundled(directory, NEW)), patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "fresh", installed=None)
        client = ubuntu.client()
        refused(lambda: client.action("capture"), "还没有安装", "配置 Ubuntu")
        assert ubuntu.commands == ["guard"] and ubuntu.helper() == {} and ubuntu.state_intact()
        with patch.object(core.SSH, "action", lambda self, action, timeout=30, **values: {"ok": True, "action": action}):
            client.install()
        assert ubuntu.helper() == NEW

    # --- The real helper of this repository runs unchanged under the guard ------------------------------------
    with patch.object(core, "HELPER_STATE", {}):
        ubuntu = Ubuntu(Path(directory) / "real")
        client = ubuntu.client()
        client.config["transport"] = "tmux"
        probe = client.action("probe")
        assert probe["helper_revision"] == core.helper_revision() and "tmux" in probe and probe["ok"] is True
        assert all((ubuntu.folder / name).read_text(encoding="utf-8") == (ROOT / name).read_text(encoding="utf-8") for name in core.HELPER_FILES)
        assert ubuntu.state_intact() and ubuntu.commands == ["guard", "install", "guard"]
        unknown = refused(lambda: client.action("show", session="not a bridge session"), "bridge-")
        assert not isinstance(unknown, core.HelperUpdateError), "The helper's own errors pass through as before"

print("Helper revision checks passed: same version with other code is noticed, updated once and verified; state and "
      "permissions kept; uploads and viewer guarded; busy defers; a failed or unverified update is rolled back and not "
      "repeated; receipts stay readable; no replacing war between programs; never-installed left to setup; real helper runs")
