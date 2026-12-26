"""A send that Ubuntu cannot receive yet offers a way forward; the compact layout keeps hints out of the way."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

REASON = "Claude 客户端尚未就绪：Code 新会话还没有选择项目目录。请在 Ubuntu 选择项目文件夹，或用 Bridge 的「切换项目」进入已有会话。"


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-setup-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtWidgets import QApplication, QFrame
        import app as desktop
        import core

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)
        calls, plan = [], {"reply": "setup"}

        class FakeSSH:
            def __init__(self, target):
                pass

            def action(self, action, **kwargs):
                calls.append(action)
                if action == "check_ready":
                    # Exactly what the Ubuntu helper prints, decoded the way a real SSH answer is.
                    answer = {"setup": {"ok": False, "error": REASON, "not_submitted": False, "hint": "session_setup"},
                              "busy": {"ok": False, "error": "Claude 客户端尚未就绪：请查看客户端当前草稿、任务或弹窗"}}[plan["reply"]]
                    return core.SSH.decode_result(__import__("json").dumps(answer), "", 0)
                if action == "capture":
                    return {"text": "", "mode": "Code", "generating": False}
                raise AssertionError("Nothing may be sent while Ubuntu has no session: " + action)

        class Pool:
            def start(self, job):
                job.run()

        application = QApplication.instance() or QApplication([])
        asked, warned, opened = [], [], []
        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", FakeSSH), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), \
             patch.object(desktop.QThreadPool, "globalInstance", return_value=Pool()), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: warned.append(args[2])):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            window.resize(1200, 800)
            window.show()
            application.processEvents()

            # Compact layout: no title block; the state pill lives in the menu bar; empty hints take no room.
            assert window.findChild(QFrame, "appbar") is None
            assert window.menuBar().cornerWidget().isAncestorOf(window.badge) and window.badge.isVisible()
            assert not window.attachment_hint.isVisible() and not window.upload_status.isVisible()
            assert window.note.isVisible() and window.note.toolTip() == window.note.text()
            assert window.statusBar().currentMessage() == ""
            assert "Ctrl+Enter" in window.both_button.toolTip() and "Ctrl+T" in window.translate_button.toolTip()
            assert "Ctrl+V" in window.attach_button.toolTip()
            assert window.centralWidget().height() - sum(card.height() for card in window.findChildren(desktop.Card)) < 40, \
                "Almost the whole window height belongs to the two work areas"

            attachment = Path(directory) / "synthetic.txt"
            attachment.write_text("Synthetic attachment", encoding="utf-8")
            window.add_attachments([str(attachment)])
            assert window.attachment_hint.isVisible() and window.attachment_hint.text().startswith("1 个附件")
            window.clear_attachments()
            assert not window.attachment_hint.isVisible()

            def send(choice):
                window.source.setPlainText("检查合成任务")
                window.english.setPlainText("Inspect the synthetic task.")
                window.draft_source = window.source.toPlainText()
                with patch.object(window, "ask_session_setup", side_effect=lambda error: asked.append(error) or choice), \
                     patch.object(window, "pick_project", side_effect=lambda: opened.append("projects")), \
                     patch.object(window, "open_desktop_web", side_effect=lambda: opened.append("desktop")):
                    window.send()

            # Ubuntu has no session to receive the message: explain exactly why and offer the two ways out.
            send("projects")
            assert asked == [REASON] and opened == ["projects"] and not warned
            assert "send" not in calls, "Nothing was sent"
            assert window.source.toPlainText() == "检查合成任务" and window.english.toPlainText() == "Inspect the synthetic task."
            assert window.history[0]["state"] == "not_sent" and not window.pending_deliveries, "No receipt to chase: nothing left the PC"
            assert not window.busy and window.send_button.isEnabled(), "The same draft can be sent once the session exists"
            send("desktop")
            send("")
            assert opened == ["projects", "desktop"] and len(asked) == 3 and not warned

            # Any other reason keeps the plain message.
            plan["reply"] = "busy"
            send("projects")
            assert len(asked) == 3 and len(warned) == 1 and "草稿、任务或弹窗" in warned[0]
            assert "send" not in calls

            # The real dialog offers both ways out.
            def choose(box):
                buttons = {button.text(): button for button in box.buttons()}
                assert set(buttons) == {"选择项目会话…", "打开 Ubuntu 桌面", "知道了"}
                assert "没有发送任何内容" in box.informativeText()
                buttons["打开 Ubuntu 桌面"].click()
            with patch.object(desktop.QMessageBox, "exec", new=choose):
                assert window.ask_session_setup(REASON) == "desktop"
            window.close()
            application.processEvents()
        print("Desktop send setup UI: compact layout, exact reason, project list or remote desktop offered, "
              "nothing sent, draft kept, other errors unchanged OK")


if __name__ == "__main__":
    main()
