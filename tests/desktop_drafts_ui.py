"""Desktop draft retention with temporary data, a fake SSH client and no model calls."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

CONTEXT = "a" * 64
OLD = 1_700_000_000  # A fixed past UTC second for files left by an earlier build.


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-drafts-") as directory:
        # Resolve first: the app stores resolved attachment paths (short and long Windows names differ).
        data = Path(directory).resolve() / "data"
        user = Path(directory).resolve() / "user-files"
        user.mkdir()
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False, auto_enter=True)
        core.atomic_json(data / "config.json", config)

        # Data as an earlier build left it: one draft file, cached screenshots, old previews.
        original = user / "原件.txt"
        original.write_text("Synthetic original selected by the user", encoding="utf-8")
        legacy_shot = data / "clipboard" / "Screenshot-legacy.png"
        orphan_shot = data / "clipboard" / "Screenshot-orphan.png"
        legacy_shot.parent.mkdir(parents=True)
        legacy_shot.write_bytes(b"synthetic legacy screenshot")
        orphan_shot.write_bytes(b"synthetic orphan screenshot")
        stale_preview = data / "attachments" / ("1" * 32) / "item"
        stale_preview.mkdir(parents=True)
        (stale_preview / "image-preview.jpg").write_bytes(b"synthetic stale preview")
        os.utime(stale_preview.parent, (OLD, OLD))
        core.atomic_json(data / "draft.json", {"source": "旧版草稿", "english": "Legacy draft.", "draft_source": "旧版草稿",
                                             "attachments": [str(original), str(legacy_shot)]})

        calls = []
        remote = {"send": "submitted", "receipt": "missing"}

        class FakeSSH:
            def __init__(self, target):
                assert target["host"] == "synthetic-host"

            def action(self, action, **kwargs):
                calls.append((action, kwargs))
                if action == "check_ready":
                    return {"ready": True, "context": CONTEXT, "mode": "Chat", "busy": False}
                if action == "send":
                    if remote["send"] == "timeout":
                        raise core.BridgeError("Synthetic SSH timeout")
                    return {"state": "submitted"}
                if action == "delivery_status":
                    assert set(kwargs) == {"request_id", "fingerprint", "timeout"}, "Receipts are read by the original number only"
                    if remote["receipt"] == "missing":
                        return {"found": False, "matched": False, "request_id": kwargs["request_id"], "completed": False}
                    return {"found": True, "matched": True, "request_id": kwargs["request_id"], "fingerprint": kwargs["fingerprint"],
                            "state": "submitted", "auto_enter": True, "context": CONTEXT, "completed": True}
                if action == "capture":
                    return {"text": "Synthetic reply", "mode": "Chat", "generating": False, "context": CONTEXT}
                raise AssertionError("Unexpected remote action: " + action)

        class Pool:
            def start(self, job):
                job.run()

        application = QApplication.instance() or QApplication([])
        failure = AssertionError("Draft handling must not call a translator")

        def stored_text():
            return "".join(path.read_text(encoding="utf-8") for path in sorted((data / "drafts").glob("*")))

        def open_window():
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            return window

        def write(window, text, attachments=()):
            window.new_draft()
            window.source.setPlainText(text)
            if attachments:
                window.add_attachments([str(path) for path in attachments])
            window.draft_timer.stop()
            window.save_draft()

        with patch("app.SSH", FakeSSH), patch("app.Translator", side_effect=failure), \
             patch("app.CodexTranslator", side_effect=failure), \
             patch.object(desktop.QThreadPool, "globalInstance", return_value=Pool()), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: (_ for _ in ()).throw(AssertionError(args[2]))):
            window = open_window()
            # Startup: the single old draft becomes the first entry of the bounded list.
            assert window.source.toPlainText() == "旧版草稿" and window.english.toPlainText() == "Legacy draft."
            assert window.attachments == [str(original), str(legacy_shot)], "Attachment order is preserved"
            assert window.draft_source == "旧版草稿" and window.send_button.isEnabled()
            assert not (data / "draft.json").exists() and len(list((data / "drafts").glob("*.json"))) == 1
            assert legacy_shot.is_file() and not orphan_shot.exists() and not stale_preview.parent.exists()
            menus = [window.settings_menu, window.connection_menu, window.ubuntu_menu, window.utilities_menu,
                     window.draft_menu, window.history_menu]
            assert window.menuBar().actions() == [menu.menuAction() for menu in menus]
            assert window.draft_menu.title() == "草稿" and window.new_draft_action.text() == "新建草稿"
            assert len(window.draft_actions) == 1 and window.draft_actions[0].text().endswith("（当前）")
            assert "旧版草稿" in window.draft_actions[0].text() and "[附件 2]" in window.draft_actions[0].text()

            # Nine more drafts fit. Draft 1 shares the cached screenshot with the old draft.
            write(window, "合成草稿 1", [legacy_shot])
            for index in range(2, 10):
                write(window, f"合成草稿 {index}")
            assert len(window.drafts.drafts()) == 10 and len(window.draft_actions) == 10
            assert "旧版草稿" in stored_text()

            # The eleventh save drops the oldest draft and nothing else.
            write(window, "合成草稿 10")
            assert len(window.drafts.drafts()) == 10 and len(window.draft_actions) == 10
            assert "旧版草稿" not in stored_text() and "Legacy draft." not in stored_text()
            assert all("旧版草稿" not in action.text() for action in window.draft_actions)
            assert legacy_shot.is_file(), "A cached copy shared with a retained draft stays available"
            assert original.is_file(), "User-selected originals are never deleted"
            write(window, "合成草稿 11")
            assert "合成草稿 1\"" not in stored_text()
            assert not legacy_shot.exists(), "The copy is removed with the last draft that used it"
            assert original.is_file()

            # A pasted screenshot is a Bridge-made copy: removing it from its draft deletes it.
            image = QImage(8, 8, QImage.Format.Format_RGB32)
            image.fill(QColor("#2466AE"))
            window.add_clipboard_image(image)
            pasted = Path(window.attachments[0])
            assert pasted.is_file() and pasted.parent == data / "clipboard"
            window.save_draft()
            window.remove_attachment_at(str(pasted))
            window.save_draft()
            assert not pasted.exists() and window.source.toPlainText() == "合成草稿 11"
            window.close()
            application.processEvents()

            # Restart: at most the latest ten come back, newest first.
            window = open_window()
            assert window.source.toPlainText() == "合成草稿 11"
            texts = [action.text() for action in window.draft_actions]
            assert len(texts) == 10 and len(list((data / "drafts").glob("*.json"))) == 10
            assert [text.split("  ", 1)[1].replace("（当前）", "") for text in texts] == [f"合成草稿 {index}" for index in range(11, 1, -1)]
            assert texts[0].endswith("（当前）") and not any(text.endswith("（当前）") for text in texts[1:])

            # Opening an older draft keeps the one being edited; nothing is sent.
            window.busy = True
            window.draft_actions[-1].trigger()
            assert window.source.toPlainText() == "合成草稿 11", "Drafts cannot be switched during an operation"
            window.busy = False
            window.source.setPlainText("合成草稿 11 已修改")
            window.draft_actions[-1].trigger()
            assert window.source.toPlainText() == "合成草稿 2"
            assert len(window.draft_actions) == 10 and "合成草稿 11 已修改" in stored_text()
            assert sum(action.text().endswith("（当前）") for action in window.draft_actions) == 1

            # Loading a send record no longer overwrites the unsent draft.
            window.source.setPlainText("尚未发送的想法")
            record = core.history_record("历史中文", "History English.", dict(config["ssh"]), "b" * 32, "not_sent")
            assert window.restore_history(record)
            window.save_draft()
            assert window.source.toPlainText() == "历史中文" and "尚未发送的想法" in stored_text()
            assert len(window.drafts.drafts()) == 10
            assert not calls, "Draft handling alone never contacts Ubuntu"

            # An uncertain delivery whose draft was set aside: once the original
            # request number is confirmed, the set-aside copy cannot be sent again.
            window.new_draft()
            window.source.setPlainText("结果未确认的指令")
            window.english.setPlainText("Instruction with an uncertain result.")
            window.save_draft()
            uncertain_id = window.draft_id
            remote["send"] = "timeout"
            window.send()
            assert len(window.pending_deliveries) == 1 and window.badge.text() == "结果未确认"
            assert window.english.toPlainText() == "Instruction with an uncertain result.", "The English draft is kept"
            window.new_draft()
            assert window.drafts.get(uncertain_id) is not None and not window.source.toPlainText()
            window.open_draft(uncertain_id)
            assert not window.send_button.isEnabled() and window.badge.text() == "结果未确认", "A reopened draft stays guarded"
            window.new_draft()
            sends = [name for name, _ in calls].count("send")
            remote.update(send="submitted", receipt="submitted")
            window.poll_deliveries()
            assert not window.pending_deliveries and window.drafts.get(uncertain_id) is None
            assert "结果未确认的指令" not in stored_text()
            assert [name for name, _ in calls].count("send") == sends == 1, "Confirmation reads the receipt; it never resends"
            calls.clear()

            # Sending: generated previews last only for the upload, the submitted
            # draft leaves the list, and its screenshot stays for the send record.
            window.new_draft()
            window.add_clipboard_image(image)
            screenshot = Path(window.attachments[0])
            window.source.setPlainText("查看截图")
            window.english.setPlainText("Inspect the screenshot.")
            window.save_draft()
            sent_id = window.draft_id
            assert window.drafts.get(sent_id) is not None
            previews = []

            def upload(client, bundle, cancel=None, progress=None):
                folder = data / "attachments" / bundle["batch_id"]
                previews.append(folder)
                assert folder.is_dir() and any(entry["role"] == "preview" for entry in bundle["files"])
                return [{"name": f["name"], "local_path": f["path"], "kind": f["kind"], "size": f["size"],
                         "sha256": f["sha256"], "remote_path": "/workspace/example/" + f["id"]} for f in bundle["originals"]]

            with patch("app.upload_bundle", upload):
                window.send()
            assert [name for name, _ in calls].count("send") == 1 and len(previews) == 1
            assert not previews[0].exists() and not any((data / "attachments").iterdir())
            assert not window.source.toPlainText() and not window.english.toPlainText() and not window.attachments
            assert window.drafts.get(sent_id) is None and window.draft_id != sent_id
            assert "查看截图" not in stored_text()
            assert window.history[0]["state"] == "submitted" and screenshot.is_file()
            assert len(window.drafts.drafts()) == 9, "A submitted message is not kept as a draft"
            window.close()
            application.processEvents()

            window = open_window()
            assert window.source.toPlainText() == "历史中文", "After restart the most recently saved draft is shown"
            assert len(window.draft_actions) == 9 and screenshot.is_file() and original.is_file()
            assert [name for name, _ in calls].count("send") == 1, "A restart never repeats a delivery"
            window.close()
            application.processEvents()
        print("Desktop drafts UI: old single-draft migration, ten-draft limit on save and restart, shared and unshared "
              "cached copies, order-preserving restore, kept unsent text, preview cleanup after send, no model calls OK")


if __name__ == "__main__":
    main()
