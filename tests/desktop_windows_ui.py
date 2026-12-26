"""Windows host entry points in the desktop app, with a fake host. No SSH, browser or model is used."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-windows-") as directory:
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

        hosts, opened, informed, warned = [], [], [], []

        class FakeWindowsHost:
            def __init__(self, settings):
                hosts.append(("create", dict(settings)))

            def install(self):
                hosts.append(("install",))
                return {"ok": True, "configured": True, "computer": "SYNTHETIC-PC", "interactive": True}

            def probe(self):
                hosts.append(("probe",))
                return {"ok": True, "computer": "SYNTHETIC-PC", "interactive": False}

        class NoRemote:
            def __init__(self, target):
                pass

            def action(self, *args, **kwargs):
                raise AssertionError("The Windows host features must not contact Ubuntu")

            install = action

        class Pool:
            def start(self, job):
                job.run()

        application = QApplication.instance() or QApplication([])
        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", NoRemote), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), patch.object(desktop, "WindowsHost", FakeWindowsHost), \
             patch.object(desktop.QThreadPool, "globalInstance", return_value=Pool()), \
             patch("app.pairing_url", return_value="https://bridge.example.test/"), \
             patch("app.QDesktopServices.openUrl", side_effect=lambda url: opened.append(url.toString()) or True), \
             patch("app.QMessageBox.information", side_effect=lambda *args: informed.append(args[1])), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: warned.append(args[2])):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            titles = [action.text() for action in window.utilities_menu.actions() if action.text()]
            assert titles == ["Ubuntu 远程桌面…", "Windows 远程桌面…", "配置 Windows 主机", "测试 Windows 连接"]

            # Without a configured host every Windows action explains itself and does nothing else.
            for action in (window.windows_web_action, window.windows_setup_action, window.windows_probe_action):
                action.trigger()
            assert informed == ["尚未配置 Windows 主机"] * 3 and not hosts and not opened

            # The host is an optional field beside the Ubuntu connection; unsafe values are refused.
            dialog = desktop.Settings(window, "ssh")
            assert dialog.windows_host.text() == "" and dialog.windows_host.accessibleName() == "Windows 主机 SSH 别名"
            dialog.windows_host.setText("-oProxyCommand=synthetic")
            dialog.save()
            assert len(warned) == 1 and core.load_config()["windows"] == {"host": ""}
            dialog.windows_host.setText(" office-pc ")
            dialog.save()
            assert core.load_config()["windows"] == {"host": "office-pc"} and core.load_config()["ssh"]["host"] == "synthetic-host"
            window.config = dialog.config
            dialog.deleteLater()

            window.windows_setup_action.trigger()
            assert hosts == [("create", {"host": "office-pc"}), ("install",)]
            assert "桌面助手已安装" in window.statusBar().currentMessage() and not window.busy
            window.windows_probe_action.trigger()
            assert hosts[-2:] == [("create", {"host": "office-pc"}), ("probe",)]
            assert "SYNTHETIC-PC" in window.statusBar().currentMessage() and "登录并解锁" in window.statusBar().currentMessage()

            # Both cockpit pages open in the browser through the operator's own entry.
            window.windows_web_action.trigger()
            window.desktop_web_action.trigger()
            assert opened == ["https://bridge.example.test/desktop?target=windows", "https://bridge.example.test/desktop"]
            assert len(informed) == 3 and len(warned) == 1
            window.close()
            application.processEvents()
        print("Desktop Windows host UI: optional host setting with validation, explained unconfigured state, install and "
              "connection test through the host helper, both cockpit pages, no Ubuntu or model calls OK")


if __name__ == "__main__":
    main()
