"""Windows desktop helper logic with a fake screen and fake input. No Windows desktop is touched.

Runs the real windows_desktop.ps1 under Windows PowerShell (on Windows) or PowerShell 7
(elsewhere) and replaces only its screen-capture and input functions. Skips when no
PowerShell is installed.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
FIXED = 1768464000.0  # 2026-01-15T08:00:00Z
JPEG = bytes([0xFF, 0xD8, 0xFF, 0xE0, 1, 2, 3, 4, 5, 6])

HARNESS = r'''
param([string]$Helper)
. $Helper
$script:FakeNow = 0.0
$script:FakeLocked = $false
$script:FakeGeometry = @{ X = 0; Y = 0; Width = 1920; Height = 1080 }
$script:FakeBytes = [byte[]]@()
$script:FakeFailure = ''
$script:Performed = New-Object Collections.ArrayList
function Get-Now { return $script:FakeNow }
# A pipe name nobody serves: the SSH-side checks must see "no desktop agent running".
$script:CheckPipe = 'claude-bridge-desktop-check-' + [guid]::NewGuid().ToString('N')
function Get-PipeName { return $script:CheckPipe }
function Test-DesktopUnlocked { return -not $script:FakeLocked }
function Get-DesktopGeometry { return $script:FakeGeometry }
function Get-ScreenFrame { return @{ Bytes = $script:FakeBytes; Width = 1600; Height = 900 } }
function Invoke-DesktopEvent($gesture) {
    if ($script:FakeFailure -eq 'refused') { throw (New-Object OperationCanceledException 'Synthetic clipboard refusal') }
    if ($script:FakeFailure -eq 'broken') { throw 'Synthetic input failure' }
    [void]$script:Performed.Add($gesture.kind)
}
while ($null -ne ($line = [Console]::In.ReadLine())) {
    if ($line.StartsWith('!')) {
        $name, $value = $line.Substring(1).Split(' ', 2)
        if ($name -eq 'now') { $script:FakeNow = [double]$value }
        elseif ($name -eq 'locked') { $script:FakeLocked = ($value -eq '1') }
        elseif ($name -eq 'width') { $script:FakeGeometry = @{ X = 0; Y = 0; Width = [int]$value; Height = 1080 } }
        elseif ($name -eq 'bytes') { $script:FakeBytes = [Convert]::FromBase64String($value) }
        elseif ($name -eq 'failure') { $script:FakeFailure = [string]$value }
        if ($name -eq 'performed') { [Console]::Out.WriteLine((ConvertTo-AsciiJson @{ performed = @($script:Performed) })) }
        elseif ($name -eq 'relay') {
            try { $answer = Send-ToAgent $value ($value | ConvertFrom-Json) }
            catch { $answer = ConvertTo-AsciiJson @{ ok = $false; error = [string]$_.Exception.Message } }
            [Console]::Out.WriteLine($answer)
        }
        else { [Console]::Out.WriteLine('{"control":true}') }
    } else {
        [Console]::Out.WriteLine((Invoke-AgentRequest $line))
    }
}
'''


def interpreter():
    if os.name == "nt":
        return shutil.which("powershell.exe")
    return os.environ.get("BRIDGE_PWSH") or shutil.which("pwsh")


class Helper:
    def __init__(self, shell, folder):
        helper = folder / "windows_desktop.ps1"
        # Installed copies carry a byte-order mark so Windows PowerShell reads the Chinese text correctly.
        helper.write_text((ROOT / "windows_desktop.ps1").read_text(encoding="utf-8"), encoding="utf-8-sig")
        harness = folder / "harness.ps1"
        harness.write_text(HARNESS, encoding="utf-8-sig")
        self.folder = folder
        self.process = subprocess.Popen(
            [shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(harness), str(helper)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "LOCALAPPDATA": str(folder / "local")})
        self.number = 0

    def line(self, text):
        self.process.stdin.write(text.encode("ascii") + b"\n")
        self.process.stdin.flush()
        raw = self.process.stdout.readline()
        assert raw, self.process.stderr.read().decode("utf-8", "replace")
        assert raw.isascii(), "Answers are plain ASCII so no console code page can damage them"
        return json.loads(raw)

    def control(self, name, value=""):
        return self.line(f"!{name} {value}".rstrip())

    def ask(self, action, **values):
        self.number += 1
        answer = self.line(json.dumps({"id": self.number, "action": action, **values}))
        assert answer["id"] == self.number
        return answer

    def close(self):
        self.process.stdin.close()
        self.process.wait(timeout=30)


def fingerprint(viewer, frame, event):
    return hashlib.sha256(json.dumps([viewer, frame["session_id"], frame["frame_id"], event], ensure_ascii=False,
                                     sort_keys=True).encode()).hexdigest()


def main():
    shell = interpreter()
    if not shell:
        print("Windows helper checks skipped: PowerShell is not installed here.")
        return
    # Parsed as it is installed on the host: with a byte-order mark, which is how Windows PowerShell knows the
    # file is UTF-8. Read without one, its Chinese text is taken for the system code page and does not parse.
    with tempfile.TemporaryDirectory(prefix="bridge-windows-parse-") as directory:
        installed = Path(directory) / "windows_desktop.ps1"
        installed.write_text((ROOT / "windows_desktop.ps1").read_text(encoding="utf-8"), encoding="utf-8-sig")
        parse = subprocess.run([shell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
            "$e=$null;$t=$null;[void][System.Management.Automation.Language.Parser]::ParseFile('%s',[ref]$t,[ref]$e);$e.Count"
            % str(installed).replace("'", "''")], capture_output=True, text=True, timeout=120)
    assert parse.stdout.strip() == "0", parse.stdout + parse.stderr

    with tempfile.TemporaryDirectory(prefix="bridge-windows-helper-") as directory:
        helper = Helper(shell, Path(directory))
        try:
            import base64
            viewer, other = uuid.uuid4().hex, uuid.uuid4().hex
            click = {"kind": "click", "x": 0.25, "y": 0.75, "button": 1, "clicks": 1}
            text = {"kind": "text", "text": "合成文字 synthetic"}

            def send(frame, event, rid=None, who=None, mark=None):
                who = who or viewer
                return helper.ask("desktop_input", viewer_id=who, session_id=frame["session_id"], frame_id=frame["frame_id"],
                                  request_id=rid or uuid.uuid4().hex, event=event, fingerprint=mark or fingerprint(who, frame, event))

            helper.control("now", FIXED)
            helper.control("bytes", base64.b64encode(JPEG).decode())

            # A frame carries the picture, its hash, the real desktop size and a short-lived grant.
            first = helper.ask("desktop_frame", viewer_id=viewer)
            assert first["ok"] and first["mime"] == "image/jpeg" and base64.b64decode(first["image_base64"]) == JPEG
            assert first["image_hash"] == hashlib.sha256(JPEG).hexdigest() and first["unchanged"] is False
            assert (first["width"], first["height"], first["desktop_width"], first["desktop_height"]) == (1600, 900, 1920, 1080)
            assert first["captured_at"] == FIXED and first["expires_at"] == FIXED + 45
            assert len(first["session_id"]) == len(first["frame_id"]) == 32

            # Same pixels as the viewer already shows: a new grant without the image.
            same = helper.ask("desktop_frame", viewer_id=viewer, image_hash=first["image_hash"])
            assert same["unchanged"] is True and same["image_base64"] == "" and same["frame_id"] != first["frame_id"]
            assert helper.ask("desktop_frame", viewer_id=viewer, image_hash="0" * 64)["unchanged"] is False

            # Text needs a click on the target first.
            early = send(same, text)
            assert early["state"] == "not_applied" and "点击" in early["reason"] and early["completed"]
            assert helper.control("performed")["performed"] == []

            # A click is applied once; its receipt is durable and a repeat never performs it again.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            rid = uuid.uuid4().hex
            applied = send(frame, click, rid)
            assert applied["state"] == "applied" and applied["matched"] and applied["found"] and applied["refresh_required"]
            assert applied["fingerprint"] == fingerprint(viewer, frame, click)
            receipt = json.loads((Path(directory) / "local" / "ClaudeBridge" / "desktop-inputs" / (rid + ".json")).read_text())
            assert receipt["state"] == "applied" and receipt["viewer_id"] == viewer
            assert send(frame, click, rid)["state"] == "applied"
            assert helper.control("performed")["performed"] == ["click"]
            reused = send(frame, {**click, "x": 0.5}, rid)
            assert reused["ok"] is False and "不会再次执行" in reused["error"]
            status = helper.ask("desktop_input_status", viewer_id=viewer, request_id=rid, fingerprint=applied["fingerprint"])
            assert status["state"] == "applied" and status["completed"]
            assert helper.ask("desktop_input_status", viewer_id=other, request_id=rid, fingerprint=applied["fingerprint"])["matched"] is False

            # Any input ends earlier grants: the old picture can no longer be clicked.
            stale = send(frame, click)
            assert stale["state"] == "not_applied" and "已过期" in stale["reason"]

            # After the click, text goes through; the frame of another viewer does not count.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            assert send(frame, text)["state"] == "applied"
            theirs = helper.ask("desktop_frame", viewer_id=other)
            assert send(theirs, click, who=viewer)["state"] == "not_applied"
            assert helper.control("performed")["performed"] == ["click", "text"]

            # Locked desktop, changed screen size and expired frames stop before any input.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("locked", 1)
            locked = helper.ask("desktop_frame", viewer_id=viewer)
            assert locked["ok"] is False and "解锁" in locked["error"]
            assert send(frame, click)["state"] == "not_applied"
            helper.control("locked", 0)
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("width", 2560)
            resized = send(frame, click)
            assert resized["state"] == "not_applied" and "尺寸" in resized["reason"]
            helper.control("width", 1920)
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("now", FIXED + 20)
            helper.ask("desktop_frame", viewer_id=other)
            helper.control("now", FIXED + 46)
            assert send(frame, click)["state"] == "not_applied"
            assert helper.control("performed")["performed"] == ["click", "text"]

            # A checked refusal is "not applied"; an unexpected failure is "unknown" and is never retried.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("failure", "refused")
            refused = send(frame, click)
            assert refused["state"] == "not_applied" and refused["reason"] == "Synthetic clipboard refusal"
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("failure", "broken")
            rid = uuid.uuid4().hex
            broken = send(frame, click, rid)
            assert broken["state"] == "unknown" and not broken["completed"] and "不会自动重试" in broken["reason"]
            helper.control("failure", "")
            assert send(frame, click, rid)["state"] == "unknown", "The same number only reports; it does not run again"
            assert helper.control("performed")["performed"] == ["click", "text"]

            # Only the small input vocabulary is accepted.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            for bad in ({"kind": "run", "command": "calc"}, {**click, "x": 1.5}, {**click, "button": 4}, {**click, "extra": 1},
                        {"kind": "key", "key": "Control_L+Alt_L+Delete"}, {"kind": "text", "text": ""},
                        {"kind": "scroll", "x": 0.5, "y": 0.5, "delta_x": 0, "delta_y": 0},
                        {"kind": "drag", "x": 0.1, "y": 0.1, "to_x": 0.2, "to_y": 0.2, "button": 3}):
                rejected = send(frame, bad)
                assert rejected["ok"] is False, bad
            assert helper.ask("desktop_frame", viewer_id="not-a-viewer")["ok"] is False
            assert helper.ask("desktop_shell", viewer_id=viewer)["ok"] is False
            for event in ({"kind": "key", "key": "Alt_L+Tab"}, {"kind": "scroll", "x": 0.5, "y": 0.5, "delta_x": 0, "delta_y": -30},
                          {"kind": "drag", "x": 0.1, "y": 0.1, "to_x": 0.6, "to_y": 0.4, "button": 1},
                          {"kind": "click", "x": 0.5, "y": 0.5, "button": 3, "clicks": 2}):
                frame = helper.ask("desktop_frame", viewer_id=viewer)
                assert send(frame, event)["state"] == "applied", event
            assert helper.control("performed")["performed"][-4:] == ["key", "scroll", "drag", "click"]

            # Closing a viewer removes its grants; idle viewers expire.
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            assert helper.ask("desktop_close", viewer_id=viewer) == {"id": helper.number, "ok": True, "closed": True, "viewer_id": viewer}
            assert send(frame, click)["state"] == "not_applied"
            frame = helper.ask("desktop_frame", viewer_id=viewer)
            helper.control("now", FIXED + 46 + 31)
            assert send(frame, click)["state"] == "not_applied", "A viewer that stopped reading frames loses its lease"

            # SSH side with no desktop agent running: receipts answer, close succeeds, input never starts a session.
            offline = helper.control("relay", json.dumps({"id": 7, "action": "desktop_input_status", "viewer_id": viewer,
                                                          "request_id": rid, "fingerprint": broken["fingerprint"]}))
            assert offline["id"] == 7 and offline["state"] == "unknown" and offline["matched"]
            assert helper.control("relay", json.dumps({"id": 8, "action": "desktop_close", "viewer_id": viewer}))["closed"] is True
            new_rid = uuid.uuid4().hex
            mark = "a" * 64
            closed = helper.control("relay", json.dumps({"id": 9, "action": "desktop_input", "viewer_id": viewer, "session_id": "b" * 32,
                "frame_id": "c" * 32, "request_id": new_rid, "event": click, "fingerprint": mark}))
            assert closed["state"] == "not_applied" and "重新打开" in closed["reason"] and closed["fingerprint"] == mark
            again = helper.control("relay", json.dumps({"id": 10, "action": "desktop_input", "viewer_id": viewer, "session_id": "b" * 32,
                "frame_id": "c" * 32, "request_id": new_rid, "event": click, "fingerprint": "d" * 64}))
            assert again["ok"] is False and "不会重试" in again["error"]
        finally:
            helper.close()
    print("Windows helper checks passed: frame grants and hashes, unchanged frames, click-before-text, durable receipts, "
          "no replay of unknown input, lock/size/expiry guards, bounded input vocabulary, viewer leases, offline relay, ASCII answers"
          f" ({Path(shell).name})")


if __name__ == "__main__":
    sys.exit(main())
