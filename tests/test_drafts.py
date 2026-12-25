"""Draft retention with synthetic files and a fixed UTC clock. No network, SSH or UI."""
import json
import os
from datetime import datetime, timezone

import pytest

from core import atomic_json
from drafts import DRAFT_LIMIT, DraftStore, history_references, new_draft_id

FIXED = datetime(2026, 1, 15, 8, 0, 0, tzinfo=timezone.utc).timestamp()


class Clock:
    def __init__(self):
        self.value = FIXED

    def __call__(self):
        self.value += 60
        return self.value


def store(data, **options):
    return DraftStore(data, references=lambda: history_references(data), now=Clock(), **options)


def generated(data, name, content=b"synthetic screenshot"):
    """A file Bridge made itself, such as a pasted screenshot."""
    path = data / "clipboard" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


def selected(tmp_path, name):
    """A file the user picked from their own folder."""
    path = tmp_path / "user-files" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"synthetic original")
    return str(path)


def draft(index, attachments=()):
    return {"source": f"合成草稿 {index}", "english": f"Synthetic draft {index}", "draft_source": f"合成草稿 {index}",
            "attachments": list(attachments)}


def stored_text(data):
    return "".join(path.read_text(encoding="utf-8") for path in sorted((data / "drafts").glob("*")))


def test_eleventh_save_removes_the_oldest_draft_and_only_its_own_cached_files(tmp_path):
    data = tmp_path / "data"
    drafts = store(data)
    drafts.open()
    own = generated(data, "own.png")
    shared = generated(data, "shared.png")
    original = selected(tmp_path, "report.pdf")
    ids = [new_draft_id() for _ in range(DRAFT_LIMIT + 2)]
    drafts.save(ids[0], draft(0, [original, own, shared]))
    drafts.save(ids[1], draft(1, [shared]))
    for index in range(2, DRAFT_LIMIT):
        drafts.save(ids[index], draft(index))
    assert len(drafts.drafts()) == DRAFT_LIMIT
    assert all(os.path.isfile(path) for path in (own, shared, original))

    drafts.save(ids[DRAFT_LIMIT], draft(DRAFT_LIMIT))
    kept = drafts.drafts()
    assert [record["source"] for record in kept] == [f"合成草稿 {index}" for index in range(DRAFT_LIMIT, 0, -1)]
    assert not (data / "drafts" / (ids[0] + ".json")).exists()
    assert "合成草稿 0" not in stored_text(data) and "Synthetic draft 0" not in stored_text(data)
    assert not os.path.exists(own), "A cached copy used only by the discarded draft is removed"
    assert os.path.isfile(shared), "A copy still used by a retained draft stays"
    assert os.path.isfile(original), "A file the user selected is never deleted"

    # The shared copy goes only when its last draft leaves the limit.
    drafts.save(ids[DRAFT_LIMIT + 1], draft(DRAFT_LIMIT + 1))
    assert drafts.get(ids[1]) is None and not os.path.exists(shared)
    assert os.path.isfile(original)
    assert len(list((data / "drafts").glob("*.json"))) == DRAFT_LIMIT


def test_restart_restores_at_most_the_latest_ten_in_order(tmp_path):
    data = tmp_path / "data"
    drafts = store(data)
    drafts.open()
    for index in range(DRAFT_LIMIT + 3):
        drafts.save(new_draft_id(), draft(index))
    restarted = store(data)
    restored = restarted.open()
    assert len(restored) == DRAFT_LIMIT
    assert [record["source"] for record in restored] == [f"合成草稿 {index}" for index in range(DRAFT_LIMIT + 2, 2, -1)]
    assert restarted.latest()["english"] == f"Synthetic draft {DRAFT_LIMIT + 2}"
    for index in range(3):
        assert f"合成草稿 {index}\"" not in stored_text(data)


def test_older_single_draft_file_is_migrated_and_the_limit_applies_to_old_data(tmp_path):
    data = tmp_path / "data"
    screenshot = generated(data, "legacy.png")
    orphan = generated(data, "orphan.png")
    # Data as an earlier build could have left it: more records than the limit.
    for index in range(DRAFT_LIMIT + 4):
        identifier = f"{index + 1:032x}"
        atomic_json(data / "drafts" / (identifier + ".json"), {"id": identifier, "order": index + 1,
                    "saved_at": "2025-12-01T00:00:00+00:00", **draft(index)})
    atomic_json(data / "draft.json", {"source": "旧版草稿", "english": "Legacy draft", "draft_source": "旧版草稿",
                                     "attachments": [screenshot]})
    drafts = store(data)
    restored = drafts.open()
    assert len(restored) == DRAFT_LIMIT
    assert restored[0]["source"] == "旧版草稿" and restored[0]["attachments"] == [screenshot]
    assert restored[0]["saved_at"] == "2026-01-15T08:01:00+00:00", "Saved times are UTC, independent of the host zone"
    assert not (data / "draft.json").exists(), "The old single-draft file is not left as a second copy"
    assert [record["source"] for record in restored[1:]] == [f"合成草稿 {index}" for index in range(DRAFT_LIMIT + 3, 4, -1)]
    assert os.path.isfile(screenshot) and not os.path.exists(orphan), "Unreferenced cached copies are swept at startup"


def test_unreadable_old_file_is_kept_for_the_user_and_reported(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "draft.json").write_text("{not json", encoding="utf-8")
    drafts = store(data)
    assert drafts.open() == [] and drafts.legacy_error
    assert (data / "draft.json").read_text(encoding="utf-8") == "{not json"


def test_unchanged_and_empty_saves_do_not_reorder_or_keep_records(tmp_path):
    data = tmp_path / "data"
    drafts = store(data)
    drafts.open()
    first, second = new_draft_id(), new_draft_id()
    drafts.save(first, draft(1))
    drafts.save(second, draft(2))
    path = data / "drafts" / (first + ".json")
    before = path.read_bytes()
    assert drafts.save(first, draft(1))["order"] == 1
    assert path.read_bytes() == before and drafts.latest()["id"] == second
    drafts.save(first, {**draft(1), "english": "Edited"})
    assert drafts.latest()["id"] == first, "The most recently saved draft is first"
    assert drafts.save(first, {"source": "  \n", "english": "", "attachments": []}) is None
    assert not path.exists() and [record["id"] for record in drafts.drafts()] == [second]
    with pytest.raises(ValueError):
        drafts.save("../outside", draft(3))


def test_removing_an_attachment_or_submitting_releases_only_unreferenced_copies(tmp_path):
    data = tmp_path / "data"
    drafts = store(data)
    drafts.open()
    removed = generated(data, "removed.png")
    sent = generated(data, "sent.png")
    original = selected(tmp_path, "notes.txt")
    identifier = new_draft_id()
    drafts.save(identifier, draft(1, [removed, sent, original]))
    drafts.save(identifier, draft(1, [sent, original]))
    assert not os.path.exists(removed) and os.path.isfile(sent)

    # A send record that can reload the screenshot keeps it after the draft is gone.
    atomic_json(data / "history" / ("a" * 32 + ".json"), {"id": "a" * 32, "state": "submitted",
                "attachments": [{"local_path": sent}], "delivery": {"local_paths": [sent, original]}})
    assert drafts.discard(identifier) and drafts.drafts() == []
    assert os.path.isfile(sent) and os.path.isfile(original)
    (data / "history" / ("a" * 32 + ".json")).unlink()
    assert store(data).open() == []
    assert not os.path.exists(sent), "Without any draft or send record the copy is swept at startup"
    assert os.path.isfile(original)


def test_startup_removes_interrupted_writes_and_unreadable_records_never_displace_drafts(tmp_path):
    data = tmp_path / "data"
    folder = data / "drafts"
    folder.mkdir(parents=True)
    (folder / "tmpabc123").write_text('{"source": "interrupted write"}', encoding="utf-8")
    broken = folder / ("f" * 32 + ".json")
    broken.write_text("{broken", encoding="utf-8")
    drafts = store(data)
    assert drafts.open() == []
    assert not (folder / "tmpabc123").exists() and broken.exists()
    for index in range(DRAFT_LIMIT):
        drafts.save(new_draft_id(), draft(index))
    assert len(drafts.drafts()) == DRAFT_LIMIT and not broken.exists()
    assert len(list(folder.iterdir())) == DRAFT_LIMIT


def test_startup_sweeps_only_stale_generated_previews_and_translation_scratch(tmp_path):
    data = tmp_path / "data"
    stale, fresh, foreign = (data / "attachments" / name for name in ("1" * 32, "2" * 32, "not-a-bundle"))
    old_run, new_run = data / "codex-runs" / "translate-old1", data / "codex-runs" / "translate-new1"
    for folder in (stale, fresh, foreign):
        (folder / "item").mkdir(parents=True)
        (folder / "item" / "image-preview.jpg").write_bytes(b"synthetic preview")
    for folder in (old_run, new_run):
        folder.mkdir(parents=True)
        (folder / "translation.json").write_text('{"translation": "Synthetic leftover"}', encoding="utf-8")
    for folder, age in ((stale, 3), (fresh, 0), (foreign, 3), (old_run, 3), (new_run, 0)):
        os.utime(folder, (FIXED - age * 24 * 3600,) * 2)
    store(data).open()
    assert not stale.exists() and fresh.is_dir() and foreign.is_dir()
    assert not old_run.exists() and new_run.is_dir(), "A translation that may still be running is left alone"


def test_symlinked_or_outside_paths_are_never_treated_as_bridge_files(tmp_path):
    data = tmp_path / "data"
    drafts = store(data)
    drafts.open()
    original = selected(tmp_path, "outside.png")
    link = data / "clipboard" / "link.png"
    link.parent.mkdir(parents=True)
    try:
        link.symlink_to(original)
    except OSError:
        pytest.skip("Symbolic links are not available here")
    identifier = new_draft_id()
    drafts.save(identifier, draft(1, [str(link), original, str(data / "clipboard")]))
    drafts.discard(identifier)
    assert os.path.isfile(original) and (data / "clipboard").is_dir()
    assert json.loads(json.dumps(drafts.drafts())) == []
