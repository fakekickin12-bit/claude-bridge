"""Remote desktop transport for the cockpit pages: Ubuntu and Windows hosts over SSH.

A viewer needs many small requests per second. Opening a new SSH session for
each one costs a handshake every time, so a desktop page keeps one session open
and exchanges one JSON object per line. Nothing listens on the network; the
remote side is the same per-user helper that a single request would start.
"""
from __future__ import annotations

import base64
import json
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

from core import BridgeError, RESOURCE_DIR, helper_command

TARGETS = {"ubuntu": "Ubuntu", "windows": "Windows"}
DESKTOP_ACTIONS = {"desktop_frame", "desktop_input", "desktop_input_status", "desktop_close"}
MAX_LINE = 2_000_000
HANDSHAKE_SECONDS = 6
RETRY_SECONDS = 600
WINDOWS_HELPER = "windows_desktop.ps1"
WINDOWS_FOLDER = "ClaudeBridge"


def host_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,200}", value):
        raise BridgeError("SSH 目标请填写已有 SSH 别名或 user@host。端口和密钥可在 SSH config 中设置。")
    return value


def ssh_args(host, command):
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2", host_name(host), command]


def powershell_command(script):
    """A command line that runs a short script without any quoting by the remote shell."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return "powershell -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand " + encoded


def windows_serve_command():
    return powershell_command(
        f'& (Join-Path $env:LOCALAPPDATA "{WINDOWS_FOLDER}\\{WINDOWS_HELPER}") -Mode relay')


class ChannelUnavailable(BridgeError):
    """The remote side did not start a line session; a single request may still work."""


class LineChannel:
    """One long-lived child process (normally ssh) that answers JSON lines in order."""

    def __init__(self, args, *, handshake=HANDSHAKE_SECONDS):
        try:
            self.process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise BridgeError("未找到 Windows OpenSSH 客户端 ssh.exe。") from None
        self.lock = threading.Lock()
        self.lines = queue.Queue()
        self.errors = bytearray()
        self.sequence = 0
        self.closed = False
        threading.Thread(target=self._read_output, daemon=True).start()
        errors = threading.Thread(target=self._read_errors, daemon=True)
        errors.start()
        hello = self._next(handshake)
        if not isinstance(hello, dict) or hello.get("serve") != "desktop":
            errors.join(0.5)   # ssh explains a refused connection on its error stream
            detail = self.error_text()
            self.close()
            raise ChannelUnavailable(detail or "远端桌面助手没有应答。")

    def _read_output(self):
        try:
            while True:
                raw = self.process.stdout.readline(MAX_LINE + 1)
                if not raw or len(raw) > MAX_LINE:
                    break
                self.lines.put(raw)
        except (OSError, ValueError):
            pass
        self.lines.put(None)

    def _read_errors(self):
        try:
            while block := self.process.stderr.read(4096):
                self.errors = (self.errors + block)[-1800:]
        except (OSError, ValueError):
            pass

    def error_text(self):
        return bytes(self.errors).decode("utf-8", errors="replace").strip()

    def _next(self, timeout):
        try:
            raw = self.lines.get(timeout=max(0.01, timeout))
        except queue.Empty:
            return None
        if raw is None:
            self.lines.put(None)
            return None
        try:
            return json.loads(raw)
        except (ValueError, UnicodeError):
            return None

    def alive(self):
        return not self.closed and self.process.poll() is None

    def request(self, payload, timeout):
        """Send one request and return its answer; any doubt ends this session."""
        with self.lock:
            if not self.alive():
                raise ChannelUnavailable("桌面连接已结束。")
            self.sequence += 1
            number = self.sequence
            deadline = time.monotonic() + timeout
            try:
                self.process.stdin.write(json.dumps({**payload, "id": number}, ensure_ascii=True).encode("ascii") + b"\n")
                self.process.stdin.flush()
            except (OSError, ValueError):
                self.close()
                raise BridgeError("桌面连接已中断，操作结果未确认。") from None
            while True:
                answer = self._next(deadline - time.monotonic())
                if isinstance(answer, dict) and answer.get("id") == number:
                    break
                if answer is None:
                    # No answer, a closed stream or an unreadable line: the order of
                    # later answers can no longer be trusted, so start over next time.
                    self.close()
                    raise BridgeError("桌面连接超时或已中断，操作结果未确认。")
        if answer.get("ok") is not True:
            error = BridgeError(str(answer.get("error") or "远端桌面操作未完成。")[:1800])
            error.not_submitted = answer.get("not_submitted") is True
            raise error
        return {key: value for key, value in answer.items() if key not in {"id", "ok"}}

    def close(self):
        self.closed = True
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        if self.process.poll() is None:
            self.process.kill()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class DesktopLink:
    """Desktop requests for one target host, over a kept-open session when the helper supports it."""

    def __init__(self, target, *, command_args=ssh_args, single_factory=None, channel_factory=LineChannel):
        self.target = target
        self.command_args = command_args
        self.single_factory = single_factory
        self.channel_factory = channel_factory
        self.lock = threading.Lock()
        self.channel = None
        self.key = None
        self.retry_at = 0.0

    def serve_command(self):
        # The Ubuntu helper is started only at the revision this program carries. An older or different one
        # answers without the greeting, so requests go one at a time through the client that updates it.
        return windows_serve_command() if self.target == "windows" else helper_command("--desktop-serve")

    def _channel(self, connection):
        key = json.dumps(connection, sort_keys=True, ensure_ascii=False)
        with self.lock:
            if self.key != key:
                self._drop()
                self.key, self.retry_at = key, 0.0
            if self.channel is not None and not self.channel.alive():
                self._drop()
            if self.channel is None and time.monotonic() >= self.retry_at:
                try:
                    self.channel = self.channel_factory(self.command_args(connection["host"], self.serve_command()))
                except ChannelUnavailable as exc:
                    if self.single_factory is None:
                        raise BridgeError(self.unavailable(str(exc))) from None
                    # An Ubuntu helper from before this feature: keep working one
                    # request at a time and look again later.
                    self.retry_at = time.monotonic() + RETRY_SECONDS
            return self.channel

    def unavailable(self, detail):
        hint = "无法连接 Windows 主机的桌面助手。请确认 SSH 可用，并在桌面「小工具 → 配置 Windows 主机」完成安装。"
        return hint + (" " + detail[-600:] if detail else "")

    def _drop(self):
        if self.channel is not None:
            self.channel.close()
            self.channel = None

    def call(self, connection, action, timeout=30, **values):
        if action not in DESKTOP_ACTIONS:
            raise BridgeError("不支持的桌面操作。")
        channel = self._channel(connection)
        if channel is None:
            return self.single_factory(connection).action(action, timeout=timeout, **values)
        return channel.request({"action": action, **values}, timeout)

    def close(self):
        with self.lock:
            self._drop()
            self.retry_at = 0.0


class WindowsHost:
    """Install and check the desktop helper on a remote Windows host through its OpenSSH server."""

    INSTALL = (
        "$ErrorActionPreference='Stop';"
        "$r=[Console]::In.ReadToEnd()|ConvertFrom-Json;"
        f"$d=Join-Path $env:LOCALAPPDATA '{WINDOWS_FOLDER}';"
        "New-Item -ItemType Directory -Force -Path $d|Out-Null;"
        f"$p=Join-Path $d '{WINDOWS_HELPER}';"
        "[IO.File]::WriteAllText($p,$r.source,(New-Object Text.UTF8Encoding $true));"
        "& $p -Mode setup")

    def __init__(self, config, *, runner=subprocess.run):
        self.host = host_name((config or {}).get("host", ""))
        self.runner = runner

    def run(self, script, payload=None, timeout=60):
        try:
            result = self.runner(ssh_args(self.host, powershell_command(script)),
                                 input=json.dumps(payload or {}, ensure_ascii=True), capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=timeout,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise BridgeError("未找到 Windows OpenSSH 客户端 ssh.exe。") from None
        except subprocess.TimeoutExpired:
            raise BridgeError("连接 Windows 主机超时，请检查 SSH 设置和网络。") from None
        if result.returncode:
            raise BridgeError("Windows 主机操作失败：" + (result.stderr.strip()[-1200:] or "远端命令执行失败"))
        answer = None
        for line in reversed(result.stdout.splitlines()):
            try:
                answer = json.loads(line)
                break
            except ValueError:
                continue
        if not isinstance(answer, dict):
            raise BridgeError("Windows 主机未返回有效响应。请确认它的 OpenSSH 服务可用，并已安装 Windows PowerShell。")
        if answer.get("ok") is not True:
            raise BridgeError(str(answer.get("error") or "Windows 主机操作未完成。")[:1200])
        return answer

    def install(self):
        source = (Path(RESOURCE_DIR) / WINDOWS_HELPER).read_text(encoding="utf-8")
        return self.run(self.INSTALL, {"source": source}, timeout=90)

    def probe(self):
        return self.run(f'& (Join-Path $env:LOCALAPPDATA "{WINDOWS_FOLDER}\\{WINDOWS_HELPER}") -Mode probe', timeout=45)
