"""Authenticated mobile UI backed by the existing Windows Bridge configuration."""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

import core
import theme
import themepacks
import voice
from desktop_link import DesktopLink, TARGETS
from device_auth import (DEVICE_COOKIE, DEVICE_TTL, PAIR_CODE_TTL,
                         create_device_tables, device_database, initialize_access,
                         issue_pairing_code, list_devices, password_hash,
                         restrict_local_access, revoke_device)
from media import build_bundle, compose_prompt, discard_bundle, kind, sweep_bundles, upload_bundle
from reply_translations import IncrementalReply, ReplyCache, translation_key, translation_revision

WEB = Path(__file__).parent / "mobile_web"
TERMINAL_STATES = {"translated", "pasted", "submitted", "failed", "unknown"}
ID_PATTERN = re.compile(r"[0-9a-f]{32}")
MAX_UPLOAD = 256 * 1024 * 1024
# A reply translation that finishes this quickly answers its own POST, so the
# browser does not wait for its next one-second poll after every segment.
REPLY_JOB_WAIT = 2.5
# Segments already paid for are replayed from the cache in one request.
REPLAY_LIMIT = 200
RUNNING_ATTACHMENT_REASON = "Claude 正在运行，可追加文字；附件请在 Ubuntu 添加或等任务空闲后发送。"
DESKTOP_KEYS = {"Return", "Enter", "Tab", "BackSpace", "Delete", "Escape", "Left", "Right", "Up", "Down",
                "Home", "End", "Prior", "Next", "Page_Up", "Page_Down", "Shift_L+Tab", "Alt_L+Tab", "Super_L",
                "Control_L+a", "Control_L+c", "Control_L+v", "Control_L+x", "Control_L+z", "Control_L+y", "Control_L+s",
                "Control_L+Shift_L+z"}


def safe_question(value):
    """Expose only the bounded, read-only fields of a native choice card."""
    if not isinstance(value, dict) or not isinstance(value.get("prompt"), str):
        return None
    prompt = value["prompt"].strip()[:8000]
    raw_options = value.get("options")
    if not prompt or not isinstance(raw_options, list):
        return None
    options = []
    for option in raw_options[:20]:
        if not isinstance(option, dict) or not isinstance(option.get("label"), str):
            continue
        label = option["label"].strip()[:2000]
        if not label:
            continue
        description = option.get("description", "")
        selected = option.get("selected")
        options.append({"label": label, "description": description.strip()[:4000] if isinstance(description, str) else "",
                        "selected": selected if isinstance(selected, bool) else None})
    if not options:
        return None
    page, total = value.get("page"), value.get("total_pages")
    if (not isinstance(page, int) or isinstance(page, bool) or not isinstance(total, int)
            or isinstance(total, bool) or not 1 <= page <= total <= 50):
        page = total = None
    raw_actions = value.get("actions", [])
    actions = [action.strip()[:80] for action in raw_actions[:8] if isinstance(action, str) and action.strip()] if isinstance(raw_actions, list) else []
    return {"prompt": prompt, "page": page, "total_pages": total, "options": options,
            "multiple": value.get("multiple") is True, "actions": actions,
            "read_status": "unavailable" if value.get("read_status") == "unavailable" else "ready"}


def question_text(question):
    """A card-only capture still has a normal text source for translation."""
    if not question:
        return "Claude 正在等待你选择，请到 Ubuntu 查看并操作。"
    position = f" · 问题 {question['page']}/{question['total_pages']}" if question["page"] else ""
    parts = [f"[Claude 等待你选择{position}]", question["prompt"]]
    for index, option in enumerate(question["options"], 1):
        mark = "（当前勾选，尚未提交）" if option["selected"] is True else ""
        parts.append(f"{index}. {option['label']}{mark}" + ("\n" + option["description"] if option["description"] else ""))
    parts.append("这里只显示选项，请在 Ubuntu 客户端或远程桌面选择并提交。")
    return "\n\n".join(parts)


def attachment_reason(target, fallback):
    capabilities = target.get("capabilities")
    reason = capabilities.get("attachment_reason") if isinstance(capabilities, dict) else None
    return reason.strip()[:500] if isinstance(reason, str) and reason.strip() else fallback


class RequestSizeLimit:
    """Bound streamed bodies before multipart parsing creates temporary files."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit, too_large = 1024 * 1024, "请求过大，单个附件请控制在 256 MB 内。"
        if scope["path"] == "/api/uploads":
            limit = MAX_UPLOAD + 65536
        elif scope["path"] == "/api/voice":
            limit, too_large = voice.MAX_WAV_BYTES, f"录音过长，请控制在 {voice.MAX_SECONDS // 60} 分钟以内。"
        headers = dict(scope.get("headers", []))
        try:
            length = int(headers.get(b"content-length", b"0"))
        except ValueError:
            length = 0
        if length > limit:
            return await JSONResponse({"detail": too_large}, status_code=413)(scope, receive, send)
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(413, too_large)
            return message

        await self.app(scope, bounded_receive, send)


class JobRequest(BaseModel):
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    action: Literal["translate", "send", "translate_send", "new", "translate_reply", "switch_project", "open_project", "match_current"]
    profile: str = Field(default="", max_length=200)
    source: str = Field(default="", max_length=120000)
    english: str = Field(default="", max_length=120000)
    auto_enter: bool = True
    expected_context: str = Field(default="", max_length=64)
    attachment_ids: list[str] = Field(default_factory=list, max_length=20)
    source_hash: str = Field(default="", max_length=64)
    retry: bool = False
    incremental: bool = False
    connection_revision: str = Field(default="", max_length=64)
    catalog_id: str = Field(default="", max_length=64)
    project_id: str = Field(default="", max_length=64)
    session_id: str = Field(default="", max_length=64)
    session_catalog_id: str = Field(default="", max_length=64)


class LoginRequest(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    code: str = Field(min_length=1, max_length=200)
    label: str = Field(default="浏览器设备", min_length=1, max_length=80, pattern=r"^[^\x00-\x1f\x7f]+$")


class UploadReleaseRequest(BaseModel):
    model_config = {"extra": "forbid"}
    ids: list[str] = Field(min_length=1, max_length=200)


class DesktopViewerRequest(BaseModel):
    model_config = {"extra": "forbid"}
    viewer_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    target: Literal["ubuntu", "windows"] = "ubuntu"


class DesktopInputRequest(DesktopViewerRequest):
    session_id: str = Field(min_length=1, max_length=200)
    frame_id: str = Field(min_length=1, max_length=200)
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    event: dict


class DesktopFrameRequest(DesktopViewerRequest):
    image_hash: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")


class DesktopStatusRequest(DesktopViewerRequest):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    fingerprint: str = Field(default="", pattern=r"^(?:[0-9a-f]{64})?$")


def desktop_event(value):
    """Small, explicit input vocabulary; no command, filename or arbitrary key."""
    if not isinstance(value, dict):
        raise HTTPException(400, "桌面操作无效。")
    kind = value.get("kind")
    allowed = {"click": {"kind", "x", "y", "button", "clicks"},
               "scroll": {"kind", "x", "y", "delta_x", "delta_y"},
               "drag": {"kind", "x", "y", "to_x", "to_y", "button"},
               "text": {"kind", "text"}, "key": {"kind", "key"}}
    if not isinstance(kind, str) or kind not in allowed or set(value) != allowed[kind]:
        raise HTTPException(400, "桌面操作参数无效。")
    if kind in {"click", "scroll", "drag"}:
        for name in ("x", "y", "to_x", "to_y") if kind == "drag" else ("x", "y"):
            coordinate = value[name]
            if isinstance(coordinate, bool) or not isinstance(coordinate, (int, float)) or not 0 <= coordinate <= 1:
                raise HTTPException(400, "点击位置不在桌面画面内。")
    if kind in {"click", "drag"} and (type(value["button"]) is not int or value["button"] not in ({1} if kind == "drag" else {1, 2, 3})):
        raise HTTPException(400, "鼠标按键无效。")
    if kind == "click" and (type(value["clicks"]) is not int or value["clicks"] not in {1, 2}):
        raise HTTPException(400, "点击次数无效。")
    if kind == "scroll" and any(type(value[name]) is not int or not -1200 <= value[name] <= 1200 for name in ("delta_x", "delta_y")):
        raise HTTPException(400, "滚动幅度无效。")
    if kind == "text" and (not isinstance(value["text"], str) or not value["text"] or len(value["text"]) > 20000 or "\x00" in value["text"]):
        raise HTTPException(400, "输入文字需要在 1 到 20000 字符之间。")
    if kind == "text":
        try:
            value["text"].encode("utf-8")
        except UnicodeError:
            raise HTTPException(400, "输入文字编码无效。") from None
    if kind == "key" and (not isinstance(value["key"], str) or value["key"] not in DESKTOP_KEYS):
        raise HTTPException(400, "暂不支持这个快捷键。")
    return dict(value)


@contextmanager
def service_instance(data_dir):
    directory = Path(data_dir) / "mobile"
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / "worker.lock").open("a+b")
    handle.seek(0, 2)
    if handle.tell() == 0:
        handle.write(b"0")
        handle.flush()
    handle.seek(0)
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise core.BridgeError("手机网页后台已在运行。") from None
    try:
        yield
    finally:
        handle.close()


class SingleRequests:
    """Desktop requests through an injected client, one call at a time."""

    def __init__(self, factory):
        self.factory = factory

    def call(self, connection, action, timeout=30, **values):
        return self.factory(connection).action(action, timeout=timeout, **values)

    def close(self):
        pass


class MobileBridge:
    def __init__(self, data_dir, *, ssh_factory=core.SSH, translator_factory=None, desktop_links=None):
        self.data_dir = Path(data_dir)
        self.directory = self.data_dir / "mobile"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.db_path = self.directory / "bridge.sqlite3"
        self.ssh_factory = ssh_factory
        self.translator_factory = translator_factory
        self.lock = threading.RLock()
        self.remote_lock = threading.Lock()
        # A Windows host is a different machine: its input never waits for Ubuntu work.
        self.windows_lock = threading.Lock()
        self.desktop_frame_locks = {target: threading.Lock() for target in TARGETS}
        if desktop_links is None:
            desktop_links = ({"ubuntu": DesktopLink("ubuntu", single_factory=core.SSH), "windows": DesktopLink("windows")}
                             if ssh_factory is core.SSH else {target: SingleRequests(ssh_factory) for target in TARGETS})
        self.desktop_links = desktop_links
        self.event = threading.Event()
        self.stop_event = threading.Event()
        self.threads = []
        self.worker_error = False
        self.last_seen = 0.0
        self.active_job = None
        self.active_job_action = None
        self.target = {"ready": False, "reason": "正在连接 Ubuntu…"}
        self.reply = {"text": "", "source_hash": "", "mode": "", "context": "", "loading": False,
                      "generating": False, "updated_at": 0}
        self.code_blocks = []
        self.reply_cache = ReplyCache(self.data_dir / "reply-translations")
        self.reply_streams = {}
        self.desktop_viewers = {}
        self.login_failures = deque()
        self.project_catalog = {"projects": [], "loading": False, "reason": ""}
        self.projects_initialized = False
        self.projects_requested = threading.Event()
        self.capture_wake = threading.Event()
        self.last_target_probe = 0.0
        self.target_probe_context = ""
        self.target_probe_connection = ""
        self.receipt_due = {}
        self.receipt_lock = threading.Lock()
        self.receipt_event = threading.Event()
        self.job_finished = threading.Condition()
        self.voice_lock = threading.Lock()
        with self.database() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, payload TEXT NOT NULL,
                    state TEXT NOT NULL, phase TEXT NOT NULL, result TEXT, error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL, updated_at REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS uploads (
                    id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL, kind TEXT NOT NULL, size INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS reply_attempts (key TEXT PRIMARY KEY, error TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS desktop_inputs (
                    id TEXT PRIMARY KEY, device_id TEXT NOT NULL, viewer_id TEXT NOT NULL,
                    connection_revision TEXT NOT NULL, fingerprint TEXT NOT NULL, state TEXT NOT NULL,
                    result TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
            """)
            create_device_tables(db)
            if "target" not in {row[1] for row in db.execute("PRAGMA table_info(desktop_inputs)")}:
                db.execute("ALTER TABLE desktop_inputs ADD COLUMN target TEXT NOT NULL DEFAULT 'ubuntu'")
            db.execute("UPDATE jobs SET state='unknown', error=?, updated_at=? WHERE state='running'",
                       ("后台曾在操作中重启，请检查 Ubuntu 和发送记录后再决定下一步。", time.time()))
            db.execute("UPDATE desktop_inputs SET state='unknown',updated_at=? WHERE state='pending'", (time.time(),))
        # No send survives a restart, so every generated preview folder is stale.
        sweep_bundles(self.directory, 0, time.time())
        voice.sweep_scratch(self.data_dir, time.time())

    @contextmanager
    def database(self):
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def config(self):
        return core.load_config(self.data_dir / "config.json")

    def translator(self, profile_id, profile=None):
        if profile is None:
            config = self.config()
            if profile_id not in config["profiles"]:
                raise core.BridgeError("翻译连接已变化，请重新选择。")
            profile = config["profiles"][profile_id]
        profile = dict(profile)
        if self.translator_factory:
            return self.translator_factory(profile_id, profile)
        if profile.get("kind") == "codex":
            return core.CodexTranslator(profile)
        key = core.unprotect_key(profile.get("key_encrypted", "")) or os.environ.get(profile.get("key_env", ""), "")
        return core.Translator(profile, key)

    def desktop_connection(self, target="ubuntu"):
        config = self.config()
        if target == "windows":
            host = str((config.get("windows") or {}).get("host") or "").strip()
            if not host:
                raise HTTPException(400, "尚未配置 Windows 主机。请在桌面「设置 → Ubuntu / SSH」填写 Windows 主机的 SSH 别名。")
            connection = {"host": host, "target": "windows"}
        else:
            connection = dict(config["ssh"])
        revision = hashlib.sha256(json.dumps(connection, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        return connection, revision

    def desktop_lock(self, target):
        return self.windows_lock if target == "windows" else self.remote_lock

    def release_idle_desktop_links(self):
        """Close a kept-open desktop session once nobody is looking at that host."""
        now = time.monotonic()
        with self.lock:
            watched = {entry["target"] for entry in self.desktop_viewers.values()
                       if not entry["closed"] and now - entry["seen"] <= 120}
        for target, link in self.desktop_links.items():
            if target not in watched:
                link.close()

    def desktop_viewer(self, device_id, viewer_id, *, create=False, target="ubuntu"):
        connection, revision = self.desktop_connection(target)
        now = time.monotonic()
        with self.lock:
            for identifier, entry in list(self.desktop_viewers.items()):
                if now - entry["seen"] > 120:
                    self.desktop_viewers.pop(identifier, None)
            entry = self.desktop_viewers.get(viewer_id)
            if entry is None:
                if not create:
                    raise HTTPException(409, "桌面查看已结束，请重新打开。")
                if len(self.desktop_viewers) >= 32:
                    raise HTTPException(429, "打开的桌面画面较多，请先关闭其他画面。")
                entry = {"device_id": device_id, "connection_revision": revision, "seen": now, "target": target,
                         "closed": False, "session_id": "", "frames": {}, "input_epoch": 0}
                self.desktop_viewers[viewer_id] = entry
            if entry["device_id"] != device_id:
                raise HTTPException(403, "这个桌面画面不属于当前设备。")
            if entry["target"] != target:
                raise HTTPException(409, "这个桌面画面属于另一台主机，请重新打开。")
            if entry["closed"] or entry["connection_revision"] != revision:
                raise HTTPException(409, "桌面连接已结束或已变化，请重新打开。")
            entry["seen"] = now
            return entry, connection, revision

    def desktop_frame(self, device_id, viewer_id, image_hash="", target="ubuntu"):
        entry, connection, revision = self.desktop_viewer(device_id, viewer_id, create=True, target=target)
        host = TARGETS[target]
        with self.lock:
            input_epoch = entry["input_epoch"]
        # Reading pixels does not take over focus. Keep it independent from the
        # comparatively slow Claude accessibility read and foreground job queue.
        frame_lock = self.desktop_frame_locks[target]
        if not frame_lock.acquire(blocking=False):
            raise HTTPException(409, "正在读取桌面画面，请稍后刷新。")
        try:
            frame = self.desktop_links[target].call(connection, "desktop_frame", timeout=30, viewer_id=viewer_id,
                                                    **({"image_hash": image_hash} if image_hash else {}))
            if not isinstance(frame, dict) or frame.get("mime") != "image/jpeg":
                raise core.BridgeError(f"{host} 未返回有效的桌面画面。")
            # The host may answer "same pixels as the hash you already show" and
            # leave the image out. Only the exact hash this viewer sent counts.
            unchanged = bool(image_hash) and frame.get("unchanged") is True and frame.get("image_base64") == "" \
                and isinstance(frame.get("image_hash"), str) and hmac.compare_digest(frame["image_hash"], image_hash)
            image = frame.get("image_base64", "")
            if not unchanged:
                if not isinstance(image, str) or not image or len(image) > 1400000:
                    raise core.BridgeError("桌面画面过大或无效。")
                try:
                    raw = base64.b64decode(image, validate=True)
                except (ValueError, TypeError):
                    raise core.BridgeError("桌面画面编码无效。") from None
                if len(raw) > 1024 * 1024 or not raw.startswith(b"\xff\xd8\xff"):
                    raise core.BridgeError("桌面图片格式无效。")
            for name, maximum in (("width", 1600), ("height", 1600), ("desktop_width", 32768), ("desktop_height", 32768)):
                if type(frame.get(name)) is not int or not 1 <= frame[name] <= maximum:
                    raise core.BridgeError("桌面画面尺寸无效。")
            for name in ("session_id", "frame_id"):
                if not isinstance(frame.get(name), str) or not 1 <= len(frame[name]) <= 200:
                    raise core.BridgeError("桌面画面标识无效。")
            captured, expires = frame.get("captured_at"), frame.get("expires_at")
            if (isinstance(captured, bool) or isinstance(expires, bool) or not isinstance(captured, (int, float))
                    or not isinstance(expires, (int, float)) or not 0 < expires - captured <= 60):
                raise core.BridgeError("桌面画面时间无效。")
            if expires <= time.time() or captured > time.time() + 60:
                raise core.BridgeError("桌面画面已过期，请重新读取。")
            if self.desktop_connection(target)[1] != revision:
                raise HTTPException(409, f"{host} 连接已变化，请重新打开桌面。")
            with self.lock:
                if (entry["closed"] or self.desktop_viewers.get(viewer_id) is not entry
                        or entry["input_epoch"] != input_epoch):
                    raise HTTPException(409, "桌面查看已结束。")
                if entry["session_id"] != frame["session_id"]:
                    entry["frames"].clear()
                entry["session_id"] = frame["session_id"]
                entry["frames"][frame["frame_id"]] = {"session_id": frame["session_id"],
                    "expires": time.monotonic() + min(45, expires - time.time())}
                while len(entry["frames"]) > 3:
                    entry["frames"].pop(next(iter(entry["frames"])))
            response = {name: frame[name] for name in ("session_id", "frame_id", "captured_at", "expires_at", "mime",
                "width", "height", "desktop_width", "desktop_height")}
            if unchanged:
                response.update(image_base64="", image_hash=image_hash, unchanged=True)
            else:
                current_hash = hashlib.sha256(raw).hexdigest()
                same = bool(image_hash and hmac.compare_digest(image_hash, current_hash))
                response.update(image_base64="" if same else image, image_hash=current_hash, unchanged=same)
            return response
        finally:
            frame_lock.release()

    @staticmethod
    def desktop_receipt(result, request_id, fingerprint):
        if (isinstance(result, dict) and result.get("request_id") == request_id and result.get("fingerprint") == fingerprint
                and result.get("matched") is True and result.get("completed") is True
                and result.get("state") in {"applied", "not_applied"}):
            return {"request_id": request_id, "fingerprint": fingerprint, "state": result["state"],
                    "completed": True, "matched": True, "refresh_required": True,
                    "reason": str(result.get("reason", ""))[:500]}
        return {"request_id": request_id, "fingerprint": fingerprint, "state": "unknown", "completed": False,
                "matched": False, "refresh_required": True,
                "reason": "操作结果尚未确认，请刷新画面并查询本次结果，不会自动重做。"}

    def save_desktop_receipt(self, request_id, result):
        with self.database() as db:
            db.execute("UPDATE desktop_inputs SET state=?,result=?,updated_at=? WHERE id=?",
                       (result["state"], json.dumps(result, ensure_ascii=False), time.time(), request_id))
        return result

    def desktop_input(self, device_id, payload):
        event = desktop_event(payload["event"])
        fingerprint = hashlib.sha256(json.dumps([payload["viewer_id"], payload["session_id"], payload["frame_id"], event],
                                                ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        with self.database() as db:
            previous = db.execute("SELECT * FROM desktop_inputs WHERE id=?", (payload["request_id"],)).fetchone()
        if previous:
            if previous["device_id"] != device_id:
                raise HTTPException(403, "这次桌面操作不属于当前设备。")
            if previous["fingerprint"] != fingerprint or previous["viewer_id"] != payload["viewer_id"]:
                raise HTTPException(409, "原操作编号的内容已变化，不会再次执行。")
            return json.loads(previous["result"]) if previous["result"] else self.desktop_receipt(None, payload["request_id"], fingerprint)
        target = payload.get("target", "ubuntu")
        host = TARGETS[target]
        entry, connection, revision = self.desktop_viewer(device_id, payload["viewer_id"], target=target)
        with self.lock:
            frame = entry["frames"].get(payload["frame_id"])
            if not frame or frame["session_id"] != payload["session_id"] or time.monotonic() >= frame["expires"]:
                raise HTTPException(409, "画面已过期，请刷新后再操作。")
        lock = self.desktop_lock(target)
        if not lock.acquire(blocking=False):
            raise HTTPException(409, f"{host} 正在处理 Bridge 操作，本次桌面输入尚未执行。")
        try:
            with self.lock:
                if entry["closed"] or entry["frames"].get(payload["frame_id"]) is not frame or time.monotonic() >= frame["expires"]:
                    raise HTTPException(409, "桌面画面已结束或过期，本次输入尚未执行。")
            if self.desktop_connection(target)[1] != revision:
                raise HTTPException(409, f"{host} 连接已变化，本次桌面输入尚未执行。")
            with self.database() as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT * FROM desktop_inputs WHERE id=?", (payload["request_id"],)).fetchone()
                if previous:
                    if previous["device_id"] != device_id or previous["fingerprint"] != fingerprint:
                        raise HTTPException(409, "桌面操作编号已使用。")
                    return json.loads(previous["result"]) if previous["result"] else self.desktop_receipt(None, payload["request_id"], fingerprint)
                db.execute("INSERT INTO desktop_inputs(id,device_id,viewer_id,connection_revision,fingerprint,state,created_at,updated_at,target) VALUES(?,?,?,?,?,'pending',?,?,?)",
                    (payload["request_id"], device_id, payload["viewer_id"], revision, fingerprint, time.time(), time.time(), target))
            with self.lock:
                entry["input_epoch"] += 1
                entry["frames"].clear()
            try:
                # The fingerprint travels with the request so that every helper
                # records the same identity for this request number.
                result = self.desktop_links[target].call(connection, "desktop_input", timeout=25, viewer_id=payload["viewer_id"],
                    session_id=payload["session_id"], frame_id=payload["frame_id"], request_id=payload["request_id"],
                    event=event, fingerprint=fingerprint)
            except Exception:
                result = None
            return self.save_desktop_receipt(payload["request_id"], self.desktop_receipt(result, payload["request_id"], fingerprint))
        finally:
            lock.release()

    def desktop_status(self, device_id, payload):
        with self.database() as db:
            row = db.execute("SELECT * FROM desktop_inputs WHERE id=?", (payload["request_id"],)).fetchone()
        if row is None:
            return self.desktop_receipt(None, payload["request_id"], payload["fingerprint"])
        if row["device_id"] != device_id or row["viewer_id"] != payload["viewer_id"]:
            raise HTTPException(403, "这次桌面操作不属于当前设备。")
        if payload["fingerprint"] and row["fingerprint"] != payload["fingerprint"]:
            raise HTTPException(409, "桌面操作指纹不匹配。")
        payload = {**payload, "fingerprint": row["fingerprint"]}
        if row["state"] in {"applied", "not_applied"} and row["result"]:
            return json.loads(row["result"])
        target = row["target"] if row["target"] in TARGETS else "ubuntu"
        try:
            connection, revision = self.desktop_connection(target)
        except HTTPException:
            return self.desktop_receipt(None, payload["request_id"], payload["fingerprint"])
        lock = self.desktop_lock(target)
        if row["connection_revision"] != revision or not lock.acquire(blocking=False):
            return self.desktop_receipt(None, payload["request_id"], payload["fingerprint"])
        try:
            try:
                result = self.desktop_links[target].call(connection, "desktop_input_status", timeout=15,
                    viewer_id=payload["viewer_id"], request_id=payload["request_id"], fingerprint=payload["fingerprint"])
            except Exception:
                result = None
            return self.save_desktop_receipt(payload["request_id"], self.desktop_receipt(result, payload["request_id"], payload["fingerprint"]))
        finally:
            lock.release()

    def desktop_close(self, device_id, viewer_id):
        with self.lock:
            entry = self.desktop_viewers.get(viewer_id)
            if entry and entry["device_id"] != device_id:
                raise HTTPException(403, "这个桌面画面不属于当前设备。")
            if entry:
                entry["closed"] = True
                entry["frames"].clear()
        lock = self.desktop_lock(entry["target"]) if entry else None
        if entry and lock.acquire(blocking=False):
            try:
                try:
                    connection, revision = self.desktop_connection(entry["target"])
                    if entry["connection_revision"] == revision:
                        self.desktop_links[entry["target"]].call(connection, "desktop_close", timeout=10, viewer_id=viewer_id)
                except Exception:
                    pass
            finally:
                lock.release()
        self.release_idle_desktop_links()
        return {"closed": True}

    def job(self, job_id):
        with self.database() as db:
            row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "未找到这次操作。")
        payload = json.loads(row["payload"])
        result = json.loads(row["result"]) if row["result"] else None
        if row["state"] == "unknown" and payload["action"] in {"send", "translate_send"}:
            self.request_receipt(job_id)
        public_result = {k: v for k, v in result.items() if k != "delivery"} if result else result
        return {"id": row["id"], "action": payload["action"], "profile": payload.get("profile", ""), "source": payload.get("source", ""),
                "english": (result or {}).get("english", payload.get("english", "")),
                "attachment_ids": payload.get("attachment_ids", []),
                "state": row["state"], "phase": row["phase"], "result": public_result,
                "error": row["error"], "created_at": row["created_at"]}

    def enqueue(self, request):
        payload = request.model_dump()
        config = self.config()
        if payload["action"] not in {"new", "switch_project", "open_project", "match_current"} and payload["profile"] not in config["profiles"]:
            raise HTTPException(400, "请选择已有的翻译连接。")
        if payload["action"] == "match_current" and any(payload[key] for key in (
                "source", "english", "attachment_ids", "expected_context", "catalog_id", "project_id", "session_id", "session_catalog_id")):
            raise HTTPException(400, "匹配当前对话只读取 Ubuntu 当前会话，不携带草稿或附件。")
        if payload["action"] in {"send", "translate_send", "new", "switch_project", "open_project"}:
            if not re.fullmatch(r"[0-9a-f]{64}", payload["expected_context"]):
                raise HTTPException(409, "目标会话尚未确认，请等连接状态更新后再发送。")
        if payload["action"] in {"switch_project", "open_project"}:
            if (not re.fullmatch(r"[0-9a-f]{64}", payload["catalog_id"])
                    or not re.fullmatch(r"[0-9a-f]{64}", payload["project_id"])
                    or payload["session_id"] and not re.fullmatch(r"[0-9a-f]{64}", payload["session_id"])):
                raise HTTPException(400, "项目目录已变化，请重新读取后选择。")
            if payload["action"] == "switch_project" and payload["session_id"] and not re.fullmatch(r"[0-9a-f]{64}", payload["session_catalog_id"]):
                raise HTTPException(400, "请先选择项目，读取该项目的会话后再进入。")
            if payload["action"] == "open_project" and payload["session_id"]:
                raise HTTPException(400, "打开项目时不指定其他项目的会话。")
            if payload["attachment_ids"]:
                raise HTTPException(400, "切换项目不能携带附件。")
        if payload["action"] in {"translate", "translate_send"}:
            core.validate_text(payload["source"])
        if payload["action"] == "send":
            core.validate_text(payload["english"])
        for attachment_id in payload["attachment_ids"]:
            if not ID_PATTERN.fullmatch(attachment_id):
                raise HTTPException(400, "附件标识无效，请重新选择附件。")
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        canonical = dict(payload)
        if not canonical["session_catalog_id"]:
            canonical.pop("session_catalog_id")
        if not canonical["incremental"]:
            # Retain fingerprints of requests saved before incremental replies.
            canonical.pop("incremental")
        if not canonical["connection_revision"]:
            canonical.pop("connection_revision")
        fingerprint = hashlib.sha256(json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        now = time.time()
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT fingerprint FROM jobs WHERE id=?", (payload["id"],)).fetchone()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise HTTPException(409, "这次操作的内容已变化，请使用新的操作。")
            else:
                waiting = db.execute("SELECT COUNT(*) FROM jobs WHERE state IN ('queued','running')").fetchone()[0]
                if waiting >= 8:
                    raise HTTPException(429, "等待中的操作较多，请等当前操作完成。")
                db.execute("INSERT INTO jobs (id,fingerprint,payload,state,phase,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
                           (payload["id"], fingerprint, encoded, "queued", "等待处理", now, now))
        self.event.set()
        return self.job(payload["id"])

    def update_job(self, job_id, state, phase, result=None, error=""):
        with self.database() as db:
            previous = db.execute("SELECT result FROM jobs WHERE id=?", (job_id,)).fetchone()
            saved = json.loads(previous[0]) if previous and previous[0] else {}
            merged = {key: saved[key] for key in ("english", "delivery") if key in saved}
            merged.update(result or {})
            db.execute("UPDATE jobs SET state=?,phase=?,result=?,error=?,updated_at=? WHERE id=?",
                       (state, phase, json.dumps(merged, ensure_ascii=False) if merged else None,
                        error, time.time(), job_id))
        if state in TERMINAL_STATES:
            with self.job_finished:
                self.job_finished.notify_all()

    def worker_alive(self):
        return bool(self.threads and self.threads[0].is_alive() and not self.worker_error)

    def await_job(self, job_id, seconds=REPLY_JOB_WAIT):
        """Return the job, waiting briefly for a running worker to finish it."""
        deadline = time.monotonic() + seconds
        with self.job_finished:
            while self.worker_alive() and not self.stop_event.is_set():
                with self.database() as db:
                    row = db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()
                remaining = deadline - time.monotonic()
                if row is None or row["state"] in TERMINAL_STATES or remaining <= 0:
                    break
                self.job_finished.wait(min(remaining, .25))
        return self.job(job_id)

    def request_receipt(self, job_id):
        with self.lock:
            self.receipt_due.setdefault(job_id, 0)
        self.receipt_event.set()

    def reconcile_delivery(self, job_id):
        """Read the exact old ledger. Never translate, click, or resend a request."""
        if not self.receipt_lock.acquire(blocking=False):
            return False
        try:
            with self.database() as db:
                row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None or row["state"] != "unknown":
                with self.lock:
                    self.receipt_due.pop(job_id, None)
                return False
            payload = json.loads(row["payload"])
            result = json.loads(row["result"]) if row["result"] else {}
            if payload["action"] not in {"send", "translate_send"}:
                with self.lock:
                    self.receipt_due.pop(job_id, None)
                return False
            identity = result.get("delivery")
            if not identity:
                # Older text-only jobs have enough data to reproduce the original
                # identity. An attachment batch must never be guessed.
                english = result.get("english") or payload.get("english")
                if payload.get("attachment_ids") or not english or not payload.get("expected_context"):
                    return False
                history_path = self.data_dir / "history" / (job_id + ".json")
                if not history_path.is_file():
                    return False
                config = json.loads(history_path.read_text(encoding="utf-8")).get("target", {})
                if not config.get("host"):
                    return False
                identity = {"fingerprint": core.delivery_fingerprint(core.validate_text(english), None,
                             payload["expected_context"], payload["auto_enter"]),
                            "host": config["host"], "transport": config.get("transport", "desktop")}
            fingerprint = identity.get("fingerprint", "")
            if not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
                return False
            client = self.ssh_factory({"host": identity["host"], "transport": identity.get("transport", "desktop")})
            receipt = client.action("delivery_status", request_id=job_id, fingerprint=fingerprint, timeout=20)
            if not (receipt.get("request_id") == job_id
                    and receipt.get("found") is True and receipt.get("matched") is True
                    and receipt.get("fingerprint") == fingerprint and receipt.get("completed") is True
                    and receipt.get("auto_enter") is payload["auto_enter"]):
                return False
            state = receipt.get("state")
            if state != "submitted" and not (state == "pasted" and payload["auto_enter"] is False):
                return False
            result.update(state=state, request_id=job_id, confirmed_by_receipt=True, delivery=identity)
            phase = "已通过 Ubuntu 回执确认提交" if state == "submitted" else "已通过 Ubuntu 回执确认载入草稿"
            with self.database() as db:
                changed = db.execute("UPDATE jobs SET state=?,phase=?,result=?,error='',updated_at=? WHERE id=? AND state='unknown'",
                                     (state, phase, json.dumps(result, ensure_ascii=False), time.time(), job_id)).rowcount
            if changed:
                try:
                    history_path = self.data_dir / "history" / (job_id + ".json")
                    if history_path.is_file():
                        history = json.loads(history_path.read_text(encoding="utf-8"))
                        history.update(state=state, detail=phase, delivery=identity)
                        core.atomic_json(history_path, history)
                    else:
                        core.history_record(payload["source"], result.get("english", payload.get("english", "")),
                                            {"host": identity["host"], "transport": identity.get("transport", "desktop")},
                                            job_id, state, phase, delivery=identity)
                except (OSError, ValueError):
                    pass  # The durable mobile receipt already confirms delivery.
                with self.lock:
                    self.receipt_due.pop(job_id, None)
            return bool(changed)
        except Exception:
            return False
        finally:
            with self.lock:
                if job_id in self.receipt_due:
                    self.receipt_due[job_id] = time.monotonic() + 15
            self.receipt_lock.release()

    def history(self):
        with self.database() as db:
            ids = [row[0] for row in db.execute("SELECT id FROM jobs ORDER BY created_at DESC LIMIT 50")]
        return [self.job(job_id) for job_id in ids]

    def public_state(self, csrf):
        config = self.config()
        with self.lock:
            self.last_seen = time.monotonic()
            target, reply, active = dict(self.target), dict(self.reply), self.active_job
        profiles = []
        for name, profile in config["profiles"].items():
            public = {"id": name, "label": profile.get("label", name), "model": profile.get("model", ""),
                      "kind": profile.get("kind", "api")}
            try:
                public.update(reasoning_effort=core.effective_reasoning_effort(profile),
                              translation_revision=translation_revision(profile))
            except core.BridgeError as exc:
                # Keep one invalid saved connection from hiding all other profiles.
                identity = [translation_revision({**profile, "reasoning_effort": ""}),
                            profile.get("reasoning_effort", "")]
                public.update(reasoning_effort="", configuration_error=str(exc), translation_revision=
                              hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest())
            profiles.append(public)
        return {"csrf": csrf, "profiles": profiles, "default_profile": config["provider"],
                "target": target, "reply": reply,
                "connection_revision": hashlib.sha256(json.dumps(config.get("ssh", {}), ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                "capabilities": {"incremental_reply_translation": True,
                                 "voice_input": voice.configured(config.get("voice"), self.data_dir),
                                 "theme_packs": True,
                                 "windows_desktop": bool(str((config.get("windows") or {}).get("host") or "").strip())},
                "worker": {"online": self.worker_alive(),
                           "busy": active is not None},
                "active_job": self.job(active) if active else None}

    @staticmethod
    def safe_target(target):
        result = {key: target.get(key) for key in (
            "ready", "mode", "title", "context", "workspace", "reason", "busy", "window_visible", "new_session",
            "project_title", "session_title")}
        result["awaiting_input"] = target.get("awaiting_input") is True
        if "send_ready" in target:
            result["send_ready"] = target.get("send_ready") is True and not result["awaiting_input"]
        if isinstance(target.get("send_reason"), str):
            result["send_reason"] = target["send_reason"].strip()[:500]
        if target.get("send_mode") in {"idle", "running_insert", "unavailable"}:
            result["send_mode"] = target["send_mode"]
        result["draft_chars"] = target.get("draft_chars", len(target.get("draft", "")))
        if (target.get("approval") is True or target.get("locked") is True or target.get("window_visible") is False
                or target.get("attachments") or isinstance(result["draft_chars"], int) and result["draft_chars"] > 0):
            if "send_ready" in result:
                result["send_ready"] = False
        capabilities = target.get("capabilities")
        capabilities = capabilities if isinstance(capabilities, dict) else {}
        result["capabilities"] = {"native_attachments": capabilities.get("native_attachments") is True}
        if "running_attachments" in capabilities:
            result["capabilities"]["running_attachments"] = capabilities.get("running_attachments") is True
        reason = attachment_reason(target, "")
        if not result["capabilities"]["native_attachments"] and reason:
            result["capabilities"]["attachment_reason"] = reason
        return result

    def projects(self, refresh=False):
        with self.lock:
            self.last_seen = time.monotonic()
            if refresh or not self.projects_initialized:
                self.projects_initialized = True
                self.project_catalog = {**self.project_catalog, "loading": True, "reason": "正在读取 Ubuntu 项目…"}
                self.projects_requested.set()
                self.capture_wake.set()
            return dict(self.project_catalog)

    @staticmethod
    def project_headers(catalog):
        """The first menu never includes another project's conversation rows."""
        result = {key: catalog.get(key) for key in ("mode", "context", "catalog_id", "active_project_id")}
        result.update(scope="projects", selected_project_id="", projects=[
            {**{key: project.get(key) for key in ("id", "title", "expanded", "selectable", "reason", "active")},
             "sessions": [], "sessions_loaded": False} for project in catalog.get("projects", [])])
        return result

    def fetch_projects(self):
        self.projects_requested.clear()
        try:
            with self.remote_lock:
                result = self.ssh_factory(self.config()["ssh"]).action("list_projects", timeout=60)
            with self.lock:
                self.project_catalog = {**self.project_headers(result), "loading": False, "reason": ""}
        except core.BridgeError as exc:
            with self.lock:
                self.project_catalog = {"projects": [], "loading": False, "reason": str(exc)}
        except Exception:
            with self.lock:
                self.project_catalog = {"projects": [], "loading": False, "reason": "项目读取未完成，请重试。"}

    def capture(self):
        if not self.remote_lock.acquire(blocking=False):
            return
        try:
            connection = dict(self.config()["ssh"])
            connection_key = json.dumps(connection, ensure_ascii=False, sort_keys=True)
            client = self.ssh_factory(connection)
            # The reply identifies its own page before/after reading. Do not put
            # a full composer/readiness scan in front of the lightweight read.
            reply = client.action("capture", timeout=45)
            context = reply.get("context")
            if not isinstance(context, str) or not re.fullmatch(r"[0-9a-f]{64}", context):
                raise core.BridgeError("回复所属会话尚未确认，请重新读取。")
            if connection != self.config()["ssh"]:
                raise core.BridgeError("Ubuntu 连接设置已变化，正在重新读取。")
            with self.lock:
                previous_generating = bool(self.reply.get("generating"))
                previous_waiting = self.reply.get("awaiting_input") is True
                if self.target.get("context") != context or self.target_probe_connection != connection_key:
                    self.target = self.safe_target({"context": context, "mode": reply.get("mode"),
                        "title": reply.get("title", "当前会话"), "ready": False, "send_ready": False,
                        "reason": "当前任务回复已读取，正在确认输入状态…"})
                elif reply.get("generating"):
                    self.target = {**self.target, "ready": False, "busy": True, "reason": "Claude 正在回复"}
                if (self.project_catalog.get("context")
                        and self.project_catalog["context"] != context):
                    self.project_catalog = {"projects": [], "loading": False, "reason": ""}
                    self.projects_initialized = False
                self.accept_capture(reply, context)
                awaiting_input = self.reply.get("awaiting_input") is True
                need_probe = not awaiting_input and (self.target_probe_context != context
                              or self.target_probe_connection != connection_key
                              or time.monotonic() - self.last_target_probe >= 30
                              or previous_generating != bool(reply.get("generating"))
                              or previous_waiting)
            if not need_probe:
                return
            self.last_target_probe = time.monotonic()
            self.target_probe_context = context
            self.target_probe_connection = connection_key
            try:
                target = client.action("probe", timeout=30)
                safe_target = self.safe_target(target)
                if not isinstance(safe_target.get("context"), str) or not re.fullmatch(r"[0-9a-f]{64}", safe_target["context"]):
                    raise core.BridgeError("输入状态所属会话未确认。")
                if connection != self.config()["ssh"]:
                    raise core.BridgeError("Ubuntu 连接设置已变化，正在重新读取。")
                with self.lock:
                    if self.target.get("context") == safe_target.get("context"):
                        for key in ("project_title", "session_title"):
                            if self.target.get(key) and not safe_target.get(key):
                                safe_target[key] = self.target[key]
                    self.target = safe_target
                    if safe_target["context"] != context:
                        # A newer native page wins; never put the already read
                        # reply beneath the newly observed conversation title.
                        self.reply = {"text": "", "source_hash": "", "mode": safe_target.get("mode", ""),
                                      "context": safe_target["context"], "loading": True, "generating": False,
                                      "updated_at": 0, "error": "", "read_status": "loading"}
                        self.code_blocks = []
                        self.target_probe_context = ""
                        self.capture_wake.set()
            except Exception:
                with self.lock:
                    self.target = {**self.target, "ready": False, "send_ready": False,
                                   "send_mode": "unavailable", "send_reason": "输入状态暂未确认，正在重新连接。",
                                   "reason": "当前任务回复已读取；输入状态暂未确认，正在重新连接。"}
            finally:
                self.last_target_probe = time.monotonic()
        except core.BridgeError as exc:
            self.capture_failed(str(exc))
        except Exception:
            self.capture_failed("暂时无法读取 Ubuntu 当前任务回复，正在重新连接。")
        finally:
            self.remote_lock.release()

    def capture_failed(self, message):
        with self.lock:
            self.target = {**self.target, "ready": False, "send_ready": False, "send_mode": "unavailable",
                           "send_reason": message, "awaiting_input": False, "reason": message}
            self.reply = {"text": "", "source_hash": "", "mode": self.reply.get("mode", ""),
                          "context": self.target.get("context", ""), "loading": False, "generating": False,
                          "updated_at": 0, "error": message, "read_status": "error", "read_reason": message}
            self.code_blocks = []
            self.target_probe_context = ""

    def accept_capture(self, reply, expected_context):
        if not expected_context or reply.get("context") != expected_context:
            raise core.BridgeError("回复所属会话未确认，未显示其他项目的内容。")
        raw = reply.get("text", "").rstrip("\r\n")
        awaiting_input = reply.get("awaiting_input") is True
        question = safe_question(reply.get("question")) if awaiting_input else None
        if awaiting_input and not raw.strip():
            raw = question_text(question)
        scope = "current_turn" if reply.get("scope") == "current_turn" else "latest"
        count = reply.get("message_count")
        if (scope != "current_turn" or not isinstance(count, int) or isinstance(count, bool)
                or not 0 <= count <= 10000):
            count = 1 if raw else 0
        turn_id = reply.get("turn_id", "")
        turn_id = turn_id if isinstance(turn_id, str) and re.fullmatch(r"[0-9a-f]{64}", turn_id) else ""
        with self.lock:
            self.reply = {"text": raw, "source_hash": hashlib.sha256(raw.encode()).hexdigest() if raw else "",
                          "mode": reply.get("mode", ""), "context": expected_context, "loading": False,
                          "generating": bool(reply.get("generating")) and not awaiting_input,
                          "awaiting_input": awaiting_input, "question": (question or {}) if awaiting_input else None,
                          "updated_at": time.time(), "error": "",
                          "read_status": "waiting_input" if awaiting_input else reply.get("read_status") or ("ready" if raw else "empty"),
                          "read_reason": reply.get("read_reason", ""), "scope": scope, "message_count": count, "turn_id": turn_id,
                          # Kept from an earlier read of this same turn while one of its rows cannot be attributed.
                          "preserved": reply.get("preserved") is True or reply.get("provisional") is True}
            self.code_blocks = [value for value in reply.get("code_blocks", []) if isinstance(value, str)]
            if self.target.get("context") == expected_context:
                if awaiting_input:
                    self.target = {**self.target, "ready": False, "send_ready": False, "busy": False, "awaiting_input": True,
                                   "send_mode": "unavailable", "send_reason": "Claude 正在等待你选择，请到 Ubuntu 查看并操作。",
                                   "reason": "Claude 正在等待你选择，请到 Ubuntu 查看并操作。"}
                else:
                    previous_waiting = self.target.get("awaiting_input") is True
                    self.target = {**self.target, "awaiting_input": False}
                    if previous_waiting:
                        self.target = {**self.target, "send_ready": False, "send_mode": "unavailable",
                                       "send_reason": "正在确认输入状态…", "reason": "正在确认输入状态…"}

    def translate_reply(self, payload):
        if payload.get("incremental"):
            return self.translate_reply_chunk(payload)
        with self.lock:
            reply, blocks = dict(self.reply), list(self.code_blocks)
        if not reply["text"] or reply["generating"] or payload["source_hash"] != reply["source_hash"]:
            raise core.BridgeError("回复已变化或仍在生成，等待完成后再翻译。")
        config = self.config()
        profile_id = payload["profile"]
        if profile_id not in config["profiles"]:
            raise core.BridgeError("翻译连接已变化，请重新选择。")
        profile = dict(config["profiles"][profile_id])
        revision = translation_revision(profile)
        key = translation_key(reply["text"], profile, profile_id, blocks)
        cached = self.reply_cache.get(key, reply["text"])
        if cached:
            return {"text": cached["text"], "source_hash": reply["source_hash"], "cached": True,
                    "translation_revision": revision}
        with self.database() as db:
            failed = db.execute("SELECT error FROM reply_attempts WHERE key=?", (key,)).fetchone()
        if failed and not payload["retry"]:
            raise core.BridgeError("上次翻译未完成。显示原文；需要重试时请重新打开自动翻译。")
        try:
            result = self.translator(profile_id, profile).translate_reply(reply["text"], code_blocks=blocks)
            self.reply_cache.put(key, reply["text"], result)
        except core.BridgeError as exc:
            with self.database() as db:
                db.execute("INSERT OR REPLACE INTO reply_attempts (key,error) VALUES (?,?)", (key, str(exc)))
            raise
        with self.database() as db:
            db.execute("DELETE FROM reply_attempts WHERE key=?", (key,))
        return {"text": result["text"], "source_hash": reply["source_hash"], "model": result.get("model", ""),
                "translation_revision": revision}

    def translate_reply_chunk(self, payload):
        """Translate one new stable segment; a native capture may append meanwhile."""
        config = self.config()
        profile_id = payload["profile"]
        if profile_id not in config["profiles"]:
            raise core.BridgeError("翻译连接已变化，请重新选择。")
        profile = dict(config["profiles"][profile_id])
        revision = translation_revision(profile)
        context = payload.get("expected_context", "")
        if not re.fullmatch(r"[0-9a-f]{64}", context):
            raise core.BridgeError("回复所属会话尚未确认，请等读取完成。")
        connection = json.dumps(config.get("ssh", {}), ensure_ascii=False, sort_keys=True)
        connection_revision = hashlib.sha256(connection.encode()).hexdigest()
        if payload.get("connection_revision") != connection_revision:
            raise core.BridgeError("Ubuntu 连接已变化，请读取当前连接后继续翻译。")
        with self.lock:
            reply = dict(self.reply)
            if (reply.get("context") != context or self.target.get("context") != context
                    or reply.get("loading") or reply.get("error")):
                raise core.BridgeError("回复所属会话已变化，请等待当前会话的回复。")
            turn_id = reply.get("turn_id", "")
            scope = json.dumps([context, turn_id, profile_id, revision, connection], ensure_ascii=False)
            stream = self.reply_streams.get(scope)
            if stream is None:
                stream = IncrementalReply()
                # Bound process memory; all paid chunks remain in the disk cache.
                if len(self.reply_streams) >= 12:
                    self.reply_streams.pop(next(iter(self.reply_streams)))
                self.reply_streams[scope] = stream
            stream.sync(reply.get("text", ""), generating=bool(reply.get("generating")),
                        scope=scope, code_blocks=self.code_blocks)
            if not stream.consumed and stream.source:
                whole_key = translation_key(stream.source, profile, profile_id, self.code_blocks)
                whole_cached = self.reply_cache.get(whole_key, stream.source)
                if whole_cached:
                    stream.seed_cached(whole_cached)
            chunk = stream.next_chunk()
            # Catch up on segments that are already in the cache here, instead
            # of one queued job and one browser poll for each of them.
            replayed, replayed_failures = None, []
            while chunk is not None and len(replayed_failures) < REPLAY_LIMIT:
                cached = self.reply_cache.get(translation_key(chunk["source"], profile, profile_id,
                                                              chunk["code_blocks"]), chunk["source"])
                if not cached or not stream.accept(chunk, cached):
                    break
                replayed = cached
                replayed_failures.append((hashlib.sha256(json.dumps(["live-reply-attempt-v1", scope,
                    chunk["prefix"]], ensure_ascii=False).encode()).hexdigest(),))
                chunk = stream.next_chunk()
        if replayed_failures:
            with self.database() as db:
                db.executemany("DELETE FROM reply_attempts WHERE key=?", replayed_failures)
        if chunk is not None:
            key = translation_key(chunk["source"], profile, profile_id, chunk["code_blocks"])
            # A growing unfinished suffix must not automatically retry a failed
            # paid request at the same already-translated prefix.
            failure_key = hashlib.sha256(json.dumps(["live-reply-attempt-v1", scope,
                chunk["prefix"]], ensure_ascii=False).encode()).hexdigest()
            cached = self.reply_cache.get(key, chunk["source"])
            with self.database() as db:
                failed = db.execute("SELECT error FROM reply_attempts WHERE key=?", (failure_key,)).fetchone()
            if failed:
                try:
                    witness = json.loads(failed["error"])["source"]
                    if not (reply.get("text", "").startswith(witness) or witness.startswith(reply.get("text", ""))):
                        failed = None
                except (ValueError, TypeError, KeyError):
                    pass
            if failed and not payload.get("retry") and not cached:
                raise core.BridgeError("上次分段翻译未完成。保留已有译文；重新打开自动翻译可重试。")
            if cached:
                result = cached
            else:
                try:
                    result = self.translator(profile_id, profile).translate_reply(
                        chunk["source"], code_blocks=chunk["code_blocks"])
                    self.reply_cache.put(key, chunk["source"], result)
                except core.BridgeError as exc:
                    with self.database() as db:
                        db.execute("INSERT OR REPLACE INTO reply_attempts (key,error) VALUES (?,?)", (failure_key,
                            json.dumps({"error": str(exc), "source": chunk["prefix"] + chunk["raw_source"]}, ensure_ascii=False)))
                    raise
            with self.database() as db:
                db.execute("DELETE FROM reply_attempts WHERE key=?", (failure_key,))
            if json.dumps(self.config().get("ssh", {}), ensure_ascii=False, sort_keys=True) != connection:
                raise core.BridgeError("翻译期间 Ubuntu 连接已变化，旧连接译文未显示。")
            with self.lock:
                latest = dict(self.reply)
                if (latest.get("context") != context or self.target.get("context") != context
                        or latest.get("turn_id", "") != turn_id):
                    raise core.BridgeError("翻译期间已切换会话或任务，旧任务译文未显示。")
                stream.sync(latest.get("text", ""), generating=bool(latest.get("generating")),
                            scope=scope, code_blocks=self.code_blocks)
                if not stream.accept(chunk, result):
                    raise core.BridgeError("回复正文已改写，旧分段译文未显示。")
        with self.lock:
            next_ready = stream.next_chunk() is not None
            response = {"incremental": True, "context": context, "turn_id": turn_id, "translation_revision": revision,
                    "connection_revision": connection_revision,
                    "source": stream.source, "source_hash": hashlib.sha256(stream.source.encode()).hexdigest(),
                    "text": stream.render(), "translated_source": stream.translated_source,
                    "translated_text": stream.translated_text, "complete": stream.complete,
                    "next_ready": next_ready, "generating": stream.generating}
            # Persist the assembled reply as well as its chunks. After restart,
            # a finished snapshot can have different boundaries from the earlier
            # growing reads; it must not cause the same content to be paid again.
            whole_snapshot = None
            if (stream.complete and stream.source and stream.scope == scope
                    and self.reply.get("context") == context and self.target.get("context") == context
                    and self.reply.get("turn_id", "") == turn_id
                    and self.reply.get("text") == stream.source and self.code_blocks == stream.code_blocks):
                whole_snapshot = (translation_key(stream.source, profile, profile_id, stream.code_blocks),
                                  stream.source, {"text": stream.render(),
                                  "model": result.get("model", "") if chunk is not None else
                                  replayed.get("model", "") if replayed is not None else profile.get("model", "")})
        if whole_snapshot:
            self.reply_cache.put(*whole_snapshot)
        return response

    def attachment_paths(self, identifiers):
        paths = []
        with self.database() as db:
            for identifier in identifiers:
                row = db.execute("SELECT path FROM uploads WHERE id=?", (identifier,)).fetchone()
                if row is None or not Path(row[0]).is_file():
                    raise core.BridgeError("附件已不可用，请重新选择。")
                paths.append(row[0])
        return paths

    def transcribe_voice(self, data):
        """Turn one recording from the phone into text on this PC; nothing is sent anywhere."""
        if not self.voice_lock.acquire(blocking=False):
            raise HTTPException(409, "正在识别上一段语音，请稍候再试。")
        try:
            return {"text": voice.transcribe(data, self.config().get("voice"), data_dir=self.data_dir)}
        finally:
            self.voice_lock.release()

    def release_uploads(self, identifiers):
        """Delete Bridge's copies of attachments that no retained browser draft uses.

        The browser names the uploads it dropped. A waiting or running job keeps
        its files; finished jobs never read them again.
        """
        wanted = [value for value in dict.fromkeys(identifiers) if isinstance(value, str) and ID_PATTERN.fullmatch(value)]
        released, kept = [], []
        root = self.directory / "uploads"
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            active = set()
            for row in db.execute("SELECT payload FROM jobs WHERE state IN ('queued','running')"):
                active.update(json.loads(row[0]).get("attachment_ids", []))
            for identifier in wanted:
                if identifier in active:
                    kept.append(identifier)
                    continue
                row = db.execute("SELECT path FROM uploads WHERE id=?", (identifier,)).fetchone()
                folder = root / identifier
                if row is not None and Path(row[0]).parent == folder and not folder.is_symlink():
                    try:
                        Path(row[0]).unlink(missing_ok=True)
                        folder.rmdir()
                    except OSError:
                        kept.append(identifier)
                        continue
                db.execute("DELETE FROM uploads WHERE id=?", (identifier,))
                released.append(identifier)
        return {"released": released, "kept": kept}

    def run_next_job(self):
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id,payload FROM jobs WHERE state='queued' ORDER BY created_at LIMIT 1").fetchone()
            if row is None:
                return False
            db.execute("UPDATE jobs SET state='running',phase='正在处理',updated_at=? WHERE id=?", (time.time(), row["id"]))
        job_id, payload = row["id"], json.loads(row["payload"])
        with self.lock:
            self.active_job = job_id
            self.active_job_action = payload["action"]
        delivery_started = False
        receipts = []
        config = None
        english = payload["english"]
        delivery_info = None
        bundle = None
        try:
            config = self.config()
            action = payload["action"]
            if action == "translate_reply":
                result = self.translate_reply(payload)
                self.update_job(job_id, "translated", "已翻译", result)
                return True
            if action == "translate":
                result = self.translator(payload["profile"]).translate(payload["source"])
                self.update_job(job_id, "translated", "已翻译", {**result, "english": result["text"]})
                return True
            with self.remote_lock:
                client = self.ssh_factory(config["ssh"])
                if action == "match_current":
                    with self.lock:
                        self.target = {"ready": False, "reason": "正在匹配 Ubuntu 当前对话…"}
                        self.reply = {"text": "", "source_hash": "", "mode": "Code", "context": "",
                                      "loading": True, "generating": False, "updated_at": 0}
                        self.code_blocks = []
                    result = client.action("match_current", timeout=90)
                    context = (result.get("target") or {}).get("context")
                    if (result.get("matched") is not True or not isinstance(context, str)
                            or not re.fullmatch(r"[0-9a-f]{64}", context)
                            or result.get("context") != context):
                        raise core.BridgeError("当前对话身份尚未确认，请在 Ubuntu 打开要控制的 Code 会话后重试。")
                    target = self.safe_target({**result["target"],
                                               "project_title": result.get("project_title", ""),
                                               "session_title": result.get("session_title", "")})
                    result = {**result, "target": target}
                    with self.lock:
                        self.target = target
                        self.target_probe_connection = json.dumps(config["ssh"], ensure_ascii=False, sort_keys=True)
                        self.target_probe_context = ""
                        self.reply["context"] = context
                        self.project_catalog = {"projects": [], "loading": False, "reason": ""}
                        self.projects_initialized = False
                    self.update_job(job_id, "running", "已匹配，正在读取当前任务回复", result)
                    try:
                        reply = client.action("capture", context=context, timeout=60)
                        self.accept_capture(reply, context)
                    except Exception as exc:
                        self.capture_failed(str(exc) if isinstance(exc, core.BridgeError) else "当前对话已匹配，但当前任务回复读取未完成，请刷新重试。")
                        result = {**result, "reply_loading": True}
                    self.update_job(job_id, "submitted", "已匹配当前对话", result)
                    return True
                if action in {"switch_project", "open_project"}:
                    navigating = action == "open_project" or bool(payload["session_id"])
                    if navigating:
                        with self.lock:
                            self.target = {**self.target, "ready": False, "reason": "正在读取所选项目的最近对话…"}
                            self.reply = {"text": "", "source_hash": "", "mode": "Code", "context": "",
                                          "loading": True, "generating": False, "updated_at": 0}
                            self.code_blocks = []
                    delivery_started = True
                    selection = {"context": payload["expected_context"], "catalog_id": payload["catalog_id"],
                                 "project_id": payload["project_id"]}
                    if action == "switch_project":
                        selection.update(session_id=payload["session_id"], session_catalog_id=payload.get("session_catalog_id", ""))
                    result = client.action(action, **selection, timeout=110)
                    context = (result.get("target") or {}).get("context")
                    read_reply = bool(context and (action == "open_project" or result.get("switched")))
                    with self.lock:
                        self.project_catalog = {**self.project_headers(result), "loading": False, "reason": ""}
                        self.projects_initialized = True
                        if read_reply:
                            self.reply = {"text": "", "source_hash": "", "mode": "Code", "context": context,
                                          "loading": True, "generating": False, "updated_at": 0}
                            self.code_blocks = []
                            self.target = self.safe_target(result["target"])
                            self.target_probe_connection = json.dumps(config["ssh"], ensure_ascii=False, sort_keys=True)
                            self.target_probe_context = ""
                    if read_reply:
                        self.update_job(job_id, "running", "正在读取所选项目的最近对话", result)
                        try:
                            reply = client.action("capture", context=context, timeout=60)
                            self.accept_capture(reply, context)
                        except Exception as exc:
                            self.capture_failed(str(exc) if isinstance(exc, core.BridgeError) else "已进入会话，但当前任务回复读取未完成，请刷新重试。")
                            result = {**result, "reply_loading": True}
                    phase = "已打开项目最近对话" if action == "open_project" else "已切换会话" if result.get("switched") else "已读取项目会话"
                    self.update_job(job_id, "submitted", phase, result)
                    self.capture_wake.set()
                    return True
                send_intent = {"for_send": True} if action in {"send", "translate_send"} else {}
                ready = client.action("check_ready", context=payload["expected_context"], timeout=90, **send_intent)
                if action == "new":
                    delivery_started = True
                    result = client.action("new", context=ready["context"])
                    self.update_job(job_id, "submitted", "已打开新会话", result)
                    return True
                if (payload["attachment_ids"] and ready.get("mode") == "Code"
                        and (ready.get("busy") is True or ready.get("allow_running") is True)
                        and (ready.get("capabilities") or {}).get("running_attachments") is not True):
                    raise core.BridgeError(RUNNING_ATTACHMENT_REASON)
                if (payload["attachment_ids"] and ready.get("mode") == "Code"
                        and (ready.get("capabilities") or {}).get("native_attachments") is not True):
                    raise core.BridgeError(attachment_reason(ready, "当前 Code 客户端的附件载入尚未就绪，请刷新连接状态后重试。"))
                if action == "translate_send":
                    self.update_job(job_id, "running", "正在翻译")
                    result = self.translator(payload["profile"]).translate(payload["source"])
                    english = result["text"]
                    self.update_job(job_id, "running", "译文已生成，正在准备发送", {"english": english})
                paths = self.attachment_paths(payload["attachment_ids"])
                bundle = None
                if paths:
                    self.update_job(job_id, "running", "正在准备附件")
                    bundle = build_bundle(paths, True, data_dir=self.directory)
                    receipts = upload_bundle(client, bundle)
                text = core.validate_text(compose_prompt(english, receipts, desktop=True))
                delivery_info = {"fingerprint": core.delivery_fingerprint(text, bundle["batch_id"] if bundle else None,
                                                   ready["context"], payload["auto_enter"]),
                                 "host": config["ssh"]["host"], "transport": config["ssh"].get("transport", "desktop")}
                self.update_job(job_id, "running", "正在发送", {"english": english, "delivery": delivery_info})
                core.history_record(payload["source"], english, config["ssh"], job_id, "sending", attachments=receipts,
                                    delivery=delivery_info)
                delivery_started = True
                try:
                    result = client.action("send", text=text, request_id=job_id, enter=payload["auto_enter"],
                                           context=ready["context"], attachment_batch=bundle["batch_id"] if bundle else None,
                                           timeout=240 if bundle or ready.get("new_session") else 180)
                except core.BridgeError as exc:
                    if getattr(exc, "not_submitted", False):
                        delivery_started = False
                    raise
                state = result.get("state", "unknown")
                if state not in {"submitted", "pasted"}:
                    state = "unknown"
                phase = {"submitted": "已提交", "pasted": "已载入草稿", "unknown": "需要查看结果"}[state]
                history_warning = ""
                try:
                    core.history_record(payload["source"], english, config["ssh"], job_id, state, attachments=receipts,
                                        delivery=delivery_info)
                except OSError:
                    history_warning = "发送结果已确认，本机历史记录写入未完成。"
                self.update_job(job_id, state, phase,
                                {"english": english, "state": state, "request_id": job_id,
                                 **({"history_warning": history_warning} if history_warning else {})})
                if state == "unknown":
                    self.request_receipt(job_id)
            return True
        except core.BridgeError as exc:
            if getattr(exc, "not_submitted", False):
                delivery_started = False
            state = "unknown" if delivery_started else "failed"
            if config is not None and payload["action"] in {"send", "translate_send"}:
                try:
                    core.history_record(payload["source"], english, config["ssh"], job_id,
                                        "unconfirmed" if delivery_started else "not_sent", str(exc), attachments=receipts,
                                        delivery=delivery_info)
                except Exception:
                    pass  # The durable mobile receipt still records the uncertain outcome.
            self.update_job(job_id, state, "需要查看结果" if delivery_started else "操作未完成",
                            {"english": english} if english else None, str(exc))
            if delivery_started and payload["action"] in {"send", "translate_send"}:
                self.request_receipt(job_id)
            return True
        except Exception:
            self.update_job(job_id, "unknown" if delivery_started else "failed", "操作未完成",
                            {"english": english} if english else None,
                            error="后台操作未完成，请查看 Ubuntu 和发送记录。")
            if delivery_started and payload["action"] in {"send", "translate_send"}:
                self.request_receipt(job_id)
            return True
        finally:
            # Generated previews are per-send scratch files; Ubuntu holds the verified copies.
            discard_bundle(bundle, self.directory)
            with self.lock:
                self.active_job = None
                self.active_job_action = None
            if payload["action"] in {"open_project", "switch_project", "match_current"}:
                self.capture_wake.set()

    def start(self):
        if self.threads:
            return
        with self.database() as db:
            for row in db.execute("SELECT id FROM jobs WHERE state='unknown' ORDER BY created_at DESC LIMIT 50"):
                self.request_receipt(row[0])
        def jobs():
            while not self.stop_event.is_set():
                try:
                    worked = self.run_next_job()
                    self.worker_error = False
                    if not worked:
                        self.event.wait(1)
                        self.event.clear()
                except Exception:
                    self.worker_error = True
                    with self.lock:
                        self.active_job = None
                        self.active_job_action = None
                    try:
                        with self.database() as db:
                            db.execute("UPDATE jobs SET state='unknown',phase='需要查看结果',error=?,updated_at=? WHERE state='running'",
                                       ("后台记录暂时不可用，请先核对 Ubuntu；不会自动重发。", time.time()))
                    except Exception:
                        pass
                    self.stop_event.wait(3)

        def captures():
            while not self.stop_event.is_set():
                with self.lock:
                    active = self.active_job
                    translating_reply = self.active_job_action == "translate_reply"
                    recent = time.monotonic() - self.last_seen < 45
                    desktop_active = any(not entry["closed"] and entry["target"] == "ubuntu"
                                         and time.monotonic() - entry["seen"] < 45
                                         for entry in self.desktop_viewers.values())
                self.release_idle_desktop_links()
                if self.projects_requested.is_set() and active is None:
                    self.fetch_projects()
                elif recent and not desktop_active and (active is None or translating_reply):
                    self.capture()
                self.capture_wake.wait(5)
                self.capture_wake.clear()

        def receipts():
            while not self.stop_event.is_set():
                with self.lock:
                    due = [job_id for job_id, when in self.receipt_due.items() if when <= time.monotonic()]
                for job_id in due:
                    if self.stop_event.is_set():
                        break
                    self.reconcile_delivery(job_id)
                self.receipt_event.wait(3)
                self.receipt_event.clear()

        for function in (jobs, captures, receipts):
            thread = threading.Thread(target=function, daemon=True)
            self.threads.append(thread)
            thread.start()

    def close(self):
        self.stop_event.set()
        self.event.set()
        self.receipt_event.set()
        self.capture_wake.set()
        for link in self.desktop_links.values():
            link.close()


def create_app(data_dir, public_origin, *, start_worker=True, bridge=None):
    origin = urlsplit(public_origin)
    if (origin.scheme not in {"https", "http"} or not origin.netloc or origin.path not in {"", "/"}
            or origin.username or origin.password or origin.query or origin.fragment):
        raise ValueError("public_origin 必须是完整的网页来源地址。")
    if origin.scheme != "https" and origin.hostname not in {"127.0.0.1", "localhost", "testserver"}:
        raise ValueError("公网入口必须使用 HTTPS。")
    public_origin = public_origin.rstrip("/")
    secure = origin.scheme == "https"
    core.DATA_DIR = Path(data_dir)
    service = bridge or MobileBridge(data_dir)

    @asynccontextmanager
    async def lifespan(app):
        if start_worker:
            service.start()
        yield
        service.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(RequestSizeLimit)
    app.state.bridge = service
    cookie_name = DEVICE_COOKIE

    def session(request, *, mutation=False):
        token = request.cookies.get(cookie_name, "")
        if not token or len(token) > 200:
            raise HTTPException(401, "当前浏览器未登记，请使用 Windows 提供的一次性配对码。")
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with service.database() as db:
            row = db.execute("SELECT id,label,csrf,last_seen,expires_at,revoked FROM devices WHERE token_hash=?",
                             (token_hash,)).fetchone()
            now = time.time()
            if row is None or row["revoked"] or row["expires_at"] <= now:
                raise HTTPException(401, "设备凭证已撤销或过期，请在 Windows 重新登记。")
            if now - row["last_seen"] >= 60:
                db.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, row["id"]))
        if mutation and (request.headers.get("origin") != public_origin or not hmac.compare_digest(
                request.headers.get("x-csrf-token", ""), row["csrf"])):
            raise HTTPException(403, "请求校验失败，请刷新页面后重试。")
        request.state.device = {"id": row["id"], "label": row["label"]}
        return row["csrf"]

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers.setdefault("Content-Security-Policy", "default-src 'self'; img-src 'self' data: blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'")
        if request.url.path.startswith("/api/") and "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        if secure:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.exception_handler(core.BridgeError)
    async def bridge_error(request, error):
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.post("/api/login")
    def login(payload: LoginRequest, request: Request):
        if request.headers.get("origin") != public_origin:
            raise HTTPException(403, "请求来源不匹配。")
        now = time.monotonic()
        with service.lock:
            while service.login_failures and now - service.login_failures[0] > 300:
                service.login_failures.popleft()
            if len(service.login_failures) >= 8:
                raise HTTPException(429, "尝试次数较多，请五分钟后重试。")
            code_hash = hashlib.sha256(payload.code.encode()).hexdigest()
            token, csrf, device_id = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_hex(16)
            created = time.time()
            with service.database() as db:
                db.execute("BEGIN IMMEDIATE")
                pairing = db.execute("SELECT expires_at,consumed_at FROM device_pairings WHERE code_hash=?",
                                     (code_hash,)).fetchone()
                if pairing is None or pairing["consumed_at"] is not None or pairing["expires_at"] <= created:
                    service.login_failures.append(now)
                    raise HTTPException(401, "配对码无效、已使用或已过期，请在 Windows 生成新的配对码。")
                consumed = db.execute("UPDATE device_pairings SET consumed_at=?,device_id=? "
                                      "WHERE code_hash=? AND consumed_at IS NULL AND expires_at>?",
                                      (created, device_id, code_hash, created)).rowcount
                if consumed != 1:
                    service.login_failures.append(now)
                    raise HTTPException(401, "配对码已使用，请在 Windows 生成新的配对码。")
                db.execute("INSERT INTO devices(id,token_hash,csrf,label,created_at,last_seen,expires_at) VALUES (?,?,?,?,?,?,?)",
                           (device_id, hashlib.sha256(token.encode()).hexdigest(), csrf, payload.label,
                            created, created, created + DEVICE_TTL))
            service.login_failures.clear()
        response = JSONResponse({"csrf": csrf})
        response.set_cookie(cookie_name, token, max_age=DEVICE_TTL, secure=True, httponly=True, samesite="strict", path="/")
        return response

    @app.post("/api/logout")
    def logout(request: Request):
        session(request, mutation=True)
        token = request.cookies[cookie_name]
        with service.database() as db:
            db.execute("UPDATE devices SET revoked=1 WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie_name, secure=True, httponly=True, samesite="strict", path="/")
        return response

    @app.get("/api/state")
    def state(request: Request):
        csrf = session(request)
        return {**service.public_state(csrf), "device": request.state.device}

    @app.get("/api/history")
    def history(request: Request):
        session(request)
        return {"jobs": service.history()}

    @app.post("/api/desktop/frame")
    def desktop_frame(payload: DesktopFrameRequest, request: Request):
        session(request, mutation=True)
        return service.desktop_frame(request.state.device["id"], payload.viewer_id, payload.image_hash, payload.target)

    @app.post("/api/desktop/input")
    def desktop_input(payload: DesktopInputRequest, request: Request):
        session(request, mutation=True)
        return service.desktop_input(request.state.device["id"], payload.model_dump())

    @app.post("/api/desktop/status")
    def desktop_status(payload: DesktopStatusRequest, request: Request):
        session(request, mutation=True)
        return service.desktop_status(request.state.device["id"], payload.model_dump())

    @app.post("/api/desktop/close")
    def desktop_close(payload: DesktopViewerRequest, request: Request):
        session(request, mutation=True)
        return service.desktop_close(request.state.device["id"], payload.viewer_id)

    @app.get("/api/themes")
    def themes(request: Request):
        # Theme packs are content on this PC; the page gets colours and icon shapes, never a local path.
        session(request)
        packs = themepacks.discover(data_dir)[0]
        return {"themes": [{**themepacks.public(pack), "variables": theme.web_variables(None, pack),
                            "chime": [list(note) for note in pack["chime"] or []]}
                           for pack in sorted(packs.values(), key=lambda item: (not item["builtin"], item["name"]))]}

    @app.get("/api/themes/{pack_id}/background")
    def theme_background(pack_id: str, request: Request):
        session(request)
        pack = themepacks.discover(data_dir)[0].get(pack_id) if themepacks.PACK_ID.fullmatch(pack_id) else None
        if pack is None or pack["background"] is None:
            raise HTTPException(404)
        kinds = {".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".webp": "image/webp", ".bmp": "image/bmp"}
        response = FileResponse(pack["background"], media_type=kinds[pack["background"].suffix.lower()],
                                headers={"Cache-Control": "private, max-age=3600"})
        # A picture only: opened on its own it may not run scripts or load anything.
        response.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; sandbox"
        return response

    @app.get("/api/projects")
    def projects(request: Request, refresh: bool = False):
        session(request)
        return service.projects(refresh)

    @app.post("/api/jobs")
    def jobs(payload: JobRequest, request: Request):
        session(request, mutation=True)
        job = service.enqueue(payload)
        if payload.action == "translate_reply" and job["state"] not in TERMINAL_STATES:
            return service.await_job(payload.id)
        return job

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str, request: Request):
        session(request)
        if not ID_PATTERN.fullmatch(job_id):
            raise HTTPException(404, "未找到这次操作。")
        return service.job(job_id)

    @app.post("/api/uploads")
    async def upload(request: Request):
        session(request, mutation=True)
        with service.lock:
            if (service.target.get("mode") == "Code"
                    and (service.target.get("capabilities") or {}).get("native_attachments") is not True):
                raise HTTPException(400, attachment_reason(service.target, "当前 Code 客户端的附件载入尚未就绪，请刷新连接状态后重试。"))
        form = await request.form(max_files=1, max_fields=1)
        item = form.get("file")
        if item is None or not hasattr(item, "read"):
            raise HTTPException(400, "请选择一个文件。")
        identifier = secrets.token_hex(16)
        name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(item.filename or "attachment").name)[:160]
        folder = service.directory / "uploads" / identifier
        folder.mkdir(parents=True, mode=0o700)
        path = folder / (name or "attachment")
        size = 0
        try:
            with path.open("xb") as out:
                while chunk := await item.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise HTTPException(413, "单个附件请控制在 256 MB 内。")
                    await asyncio.to_thread(out.write, chunk)
            file_kind = kind(path)
            with service.database() as db:
                db.execute("INSERT INTO uploads VALUES (?,?,?,?,?)", (identifier, str(path), path.name, file_kind, size))
        except Exception:
            path.unlink(missing_ok=True)
            folder.rmdir()
            raise
        finally:
            await item.close()
        return {"id": identifier, "name": path.name, "kind": file_kind, "size": size}

    @app.post("/api/voice")
    async def voice_input(request: Request):
        session(request, mutation=True)
        recording = await request.body()
        return await asyncio.to_thread(service.transcribe_voice, recording)

    @app.post("/api/uploads/release")
    def release_uploads(payload: UploadReleaseRequest, request: Request):
        session(request, mutation=True)
        return service.release_uploads(payload.ids)

    @app.get("/")
    def index():
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/desktop")
    def desktop_page():
        # The shell contains no screen data. Its protected APIs handle expired
        # cookies so the page can offer a return link for device registration.
        return FileResponse(WEB / "desktop.html", headers={"Cache-Control": "no-cache"})

    @app.get("/{asset}")
    def asset(asset: str):
        if asset not in {"app.css", "app.js", "desktop.css", "desktop.js", "manifest.webmanifest", "icon.svg", "sw.js"} or not (WEB / asset).is_file():
            raise HTTPException(404)
        return FileResponse(WEB / asset, headers={"Cache-Control": "no-cache"})

    return app


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--origin", default="http://127.0.0.1:18770")
    parser.add_argument("--port", type=int, default=18770)
    management = parser.add_mutually_exclusive_group()
    management.add_argument("--initialize-access", action="store_true", help="兼容旧命令，生成一次性设备配对码")
    management.add_argument("--pair-device", action="store_true", help="生成一次性设备配对码并写入本机文件")
    management.add_argument("--list-devices", action="store_true", help="列出已登记的浏览器设备")
    management.add_argument("--revoke-device", metavar="ID", help="撤销指定设备的访问凭证")
    args = parser.parse_args()
    if args.initialize_access or args.pair_device:
        if os.name != "nt":
            parser.error("请在 Windows 上生成设备配对码。")
        path = issue_pairing_code(args.data_dir)
        print(json.dumps({"configured": True, "auth_mode": "device_allowlist",
                          "pairing_information_file": str(path)}, ensure_ascii=False))
        return
    if args.list_devices:
        print(json.dumps(list_devices(args.data_dir), ensure_ascii=False))
        return
    if args.revoke_device:
        revoke_device(args.data_dir, args.revoke_device)
        print(json.dumps({"revoked": True, "device_id": args.revoke_device}, ensure_ascii=False))
        return
    import uvicorn
    with service_instance(args.data_dir):
        uvicorn.run(create_app(args.data_dir, args.origin), host="127.0.0.1", port=args.port,
                    access_log=False, log_level="warning", proxy_headers=False)


if __name__ == "__main__":
    main()
