"""The desktop window when the Ubuntu helper is not at this program's revision: the send stops with the
draft kept, and an update that was made is announced once. No SSH, model or network."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

OUTDATED = ("Ubuntu 上的 Bridge 助手（修订 894758b7ad80）与本程序（修订 9ac215c8911f）不一致，自动更新没有成功：synthetic failure "
            "草稿、发送记录和 Ubuntu 上的会话都没有改动。 不会自动重试；请点击「Ubuntu 客户端 → 配置 Ubuntu」。")


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-helper-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)
        calls, plan = [], {"helper": "outdated"}

        class FakeSSH:
            def __init__(self, target):
                pass

            def action(self, action, **kwargs):
                calls.append(action)
                if plan["helper"] == "outdated" and action not in core.UNVERIFIED_HELPER_ACTIONS:
                    raise core.HelperUpdateError(OUTDATED)
                if action == "probe":
                    return {"ok": True, "mode": "Code", "reason": "可以接收指令", "helper_revision": "9ac215c8911f" + "0" * 52,
                            **({"helper_unverified": True} if plan["helper"] == "outdated" else {})}
                if action == "capture":
                    return {"text": "", "mode": "Code", "generating": False}
                raise AssertionError("Unexpected helper action: " + action)

            def install(self):
                calls.append("install")
                return {"ok": True, "version": "1.27.17", "helper_revision": "9ac215c8911f" + "0" * 52}

        class Pool:
            def start(self, job):
                job.run()

        application = QApplication.instance() or QApplication([])
        warned = []
        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", FakeSSH), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), patch.object(core, "HELPER_STATE", {}), \
             patch.object(desktop.QThreadPool, "globalInstance", return_value=Pool()), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: warned.append(args[2])):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            window.show()
            application.processEvents()

            # A send while the helper could not be updated: stopped before anything leaves the PC.
            window.source.setPlainText("检查合成任务")
            window.english.setPlainText("Inspect the synthetic task.")
            window.draft_source = window.source.toPlainText()
            window.send()
            assert warned == [OUTDATED], "One clear message, with both revisions and the way out"
            assert "send" not in calls and calls.count("check_ready") == 1
            assert window.source.toPlainText() == "检查合成任务" and window.english.toPlainText() == "Inspect the synthetic task."
            assert window.history[0]["state"] == "not_sent" and not window.pending_deliveries, "No receipt to chase"
            assert not window.busy and window.send_button.isEnabled(), "The same draft can be sent after the update"

            # The connection test says that the helper is not the one this program carries.
            window.probe()
            assert "尚未更新" in window.statusBar().currentMessage() and "配置 Ubuntu" in window.statusBar().currentMessage()

            # 「配置 Ubuntu」 reports the revision it installed and verified.
            window.setup_remote()
            assert calls[-1] == "install" and "助手修订 9ac215c8911f 已核对" in window.statusBar().currentMessage()
            plan["helper"] = "current"
            window.probe()
            assert "助手修订 9ac215c8911f 已核对" in window.statusBar().currentMessage()

            # An update made during a request is announced once, after that request.
            core.HELPER_STATE["synthetic-host"] = {"status": "current", "notice": "Ubuntu 上的 Bridge 助手已更新并核对：修订 894758b7ad80 → 9ac215c8911f。"}
            window.probe()
            assert "894758b7ad80 → 9ac215c8911f" in window.statusBar().currentMessage()
            window.probe()
            assert "894758b7ad80" not in window.statusBar().currentMessage(), "Said once"
            window.closing = True
            window.close()
            application.processEvents()
        print("Desktop helper update UI: send stopped with the draft and history kept, clear message with both revisions, "
              "connection test and setup report the verified revision, automatic update announced once OK")


if __name__ == "__main__":
    main()
