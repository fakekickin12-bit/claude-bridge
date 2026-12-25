"""Bounded local draft recovery.

At most DRAFT_LIMIT saved drafts are kept. A draft that leaves the limit loses
its recovery record and the Bridge-made files that only it used. Files the user
selected from their own folders are never touched.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from core import atomic_json
import voice
from media import sweep_bundles, sweep_folders

DRAFT_LIMIT = 10
DRAFT_FILE = re.compile(r"[0-9a-f]{32}\.json")
SCRATCH_MAX_AGE = 24 * 3600


def new_draft_id():
    return uuid.uuid4().hex


def draft_content(value):
    """Keep only the editor fields, with the types the editor can restore."""
    value = value if isinstance(value, dict) else {}
    source = value.get("source") if isinstance(value.get("source"), str) else ""
    english = value.get("english") if isinstance(value.get("english"), str) else ""
    bound = value.get("draft_source")
    attachments = value.get("attachments") if isinstance(value.get("attachments"), list) else []
    return {"source": source, "english": english, "draft_source": bound if isinstance(bound, str) else None,
            "attachments": [item for item in attachments if isinstance(item, str) and item]}


def is_empty(content):
    return not (content["source"].strip() or content["english"].strip() or content["attachments"])


def history_references(data_dir):
    """Attachment paths that a send record can still reload or reconcile."""
    paths = []
    directory = Path(data_dir) / "history"
    for file in directory.glob("*.json") if directory.is_dir() else ():
        try:
            record = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(record, dict):
            continue
        attachments = record.get("attachments")
        for item in attachments if isinstance(attachments, list) else ():
            if isinstance(item, dict) and isinstance(item.get("local_path"), str):
                paths.append(item["local_path"])
        delivery = record.get("delivery")
        local = delivery.get("local_paths") if isinstance(delivery, dict) else None
        if isinstance(local, list):
            paths.extend(value for value in local if isinstance(value, str))
    return paths


class DraftStore:
    """One JSON record per draft; the newest saved record has the highest order."""

    def __init__(self, data_dir, *, limit=DRAFT_LIMIT, managed=("clipboard",), references=None, now=time.time):
        self.data_dir = Path(data_dir)
        self.directory = self.data_dir / "drafts"
        self.legacy = self.data_dir / "draft.json"
        self.limit = limit
        # Only files below these folders were made by Bridge and may be deleted.
        self.managed = [(self.data_dir / name).resolve() for name in managed]
        self.references = references
        self.now = now
        self.records = {}
        self.unreadable = []
        self.pending_removal = set()
        self.legacy_error = False

    # Reading -----------------------------------------------------------------

    def drafts(self):
        return sorted(self.records.values(), key=lambda record: record["order"], reverse=True)

    def latest(self):
        drafts = self.drafts()
        return drafts[0] if drafts else None

    def get(self, draft_id):
        return self.records.get(draft_id)

    def open(self):
        """Load, migrate the single-draft format, and enforce the limit at startup."""
        self.records, self.unreadable, self.legacy_error = {}, [], False
        for file in sorted(self.directory.iterdir()) if self.directory.is_dir() else ():
            if not file.is_file() or file.is_symlink():
                continue
            if not DRAFT_FILE.fullmatch(file.name):
                # Interrupted atomic writes leave private temporary files here.
                self.remove_file(file)
                continue
            record = self.read(file)
            if record is None:
                self.unreadable.append(file)
            else:
                self.records[record["id"]] = record
        self.migrate_legacy()
        released = [path for record in self.enforce() for path in record["attachments"]]
        self.cleanup(released, sweep=True)
        # Scratch folders of an interrupted send or translation still hold draft
        # previews or text. The age limit spares work that is running right now.
        sweep_bundles(self.data_dir, SCRATCH_MAX_AGE, self.now())
        sweep_folders(self.data_dir / "codex-runs", r"translate-.+", SCRATCH_MAX_AGE, self.now())
        voice.sweep_scratch(self.data_dir, self.now())
        return self.drafts()

    @staticmethod
    def read(file):
        try:
            value = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeError):
            return None
        if not isinstance(value, dict) or value.get("id") != file.stem:
            return None
        order = value.get("order")
        if not isinstance(order, int) or isinstance(order, bool) or order < 0:
            return None
        saved_at = value.get("saved_at")
        return {"id": file.stem, "order": order, "saved_at": saved_at if isinstance(saved_at, str) else "",
                **draft_content(value)}

    def migrate_legacy(self):
        """Older versions kept exactly one draft in data/draft.json."""
        if not self.legacy.is_file():
            return
        try:
            value = json.loads(self.legacy.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                raise ValueError("draft")
        except (OSError, ValueError, UnicodeError):
            # Unreadable text is left for the user, as before; it is not a draft.
            self.legacy_error = True
            return
        content = draft_content(value)
        if not is_empty(content):
            self.write(new_draft_id(), content)
        self.remove_file(self.legacy)

    # Writing -----------------------------------------------------------------

    def write(self, draft_id, content):
        order = max((record["order"] for record in self.records.values()), default=0) + 1
        record = {"id": draft_id, "order": order,
                  "saved_at": datetime.fromtimestamp(self.now(), timezone.utc).isoformat(), **content}
        atomic_json(self.directory / (draft_id + ".json"), record)
        self.records[draft_id] = record
        return record

    def save(self, draft_id, value):
        """Save one draft and enforce the limit. Returns the record, or None when empty."""
        if not re.fullmatch(r"[0-9a-f]{32}", draft_id or ""):
            raise ValueError("draft id")
        content = draft_content(value)
        if is_empty(content):
            self.discard(draft_id)
            return None
        previous = self.records.get(draft_id)
        if previous and all(previous[key] == content[key] for key in content):
            return previous
        record = self.write(draft_id, content)
        released = [path for path in previous["attachments"] if path not in content["attachments"]] if previous else []
        released += [path for evicted in self.enforce() for path in evicted["attachments"]]
        self.cleanup(released)
        return record

    def discard(self, draft_id):
        """Forget one draft, for example after its message was submitted."""
        record = self.records.pop(draft_id, None)
        if record is None:
            return False
        self.remove_file(self.directory / (draft_id + ".json"))
        self.cleanup(record["attachments"])
        return True

    def enforce(self):
        """Drop everything beyond the newest `limit` records; return the dropped records."""
        for file in list(self.pending_removal):
            self.remove_file(file)
        kept = self.drafts()
        evicted = kept[self.limit:]
        for record in evicted:
            del self.records[record["id"]]
            self.remove_file(self.directory / (record["id"] + ".json"))
        # A record that cannot be read cannot be restored. It never displaces a
        # readable draft and is removed first when the folder exceeds the limit.
        room = max(0, self.limit - len(self.records))
        stale = sorted(self.unreadable, key=self.modified, reverse=True)[room:]
        for file in stale:
            self.unreadable.remove(file)
            self.remove_file(file)
        return evicted

    @staticmethod
    def modified(file):
        try:
            return file.stat().st_mtime_ns
        except OSError:
            return 0

    def remove_file(self, file, *, retry=True):
        try:
            file.unlink(missing_ok=True)
            self.pending_removal.discard(file)
            return True
        except OSError:
            # For example a record still open elsewhere on Windows; retried later.
            if retry:
                self.pending_removal.add(file)
            return False

    # Bridge-made files ---------------------------------------------------------

    def managed_file(self, value):
        try:
            path = Path(value).resolve()
        except (OSError, ValueError, RuntimeError):
            return None
        return path if any(path != root and path.is_relative_to(root) for root in self.managed) else None

    def referenced(self, values):
        return {path for path in map(self.managed_file, values) if path is not None}

    def cleanup(self, candidates, *, sweep=False):
        """Delete Bridge-made files that no retained draft or send record uses."""
        targets = self.referenced(candidates)
        if sweep:
            for root in self.managed:
                if root.is_dir():
                    targets.update(path.resolve() for path in root.rglob("*")
                                   if path.is_file() and not path.is_symlink())
        targets -= self.referenced(path for record in self.records.values() for path in record["attachments"])
        if not targets:
            return []
        if self.references is not None:
            try:
                targets -= self.referenced(self.references())
            except OSError:
                return []  # Unknown references: keep the files rather than guess.
        removed = []
        for path in sorted(targets):
            if not path.is_file() or path.is_symlink():
                continue
            if self.remove_file(path, retry=False):
                removed.append(path)
                parent = path.parent
                while parent not in self.managed and any(parent.is_relative_to(root) for root in self.managed):
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent
        return removed
