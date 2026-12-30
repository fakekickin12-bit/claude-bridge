"""Reply chime, amber taskbar icon and status colours, with no audio device, SSH or model."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-notify-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)

        class NoRemote:
            def __init__(self, target):
                pass

            def action(self, *args, **kwargs):
                raise AssertionError("Notifications must not contact Ubuntu")

        application = QApplication.instance() or QApplication([])
        chimes, attention = [], []
        active = {"value": True}

        def reply(text, *, context="a" * 64, turn="b" * 64, generating=False, awaiting=False):
            return {"context": context, "mode": "Code", "turn_id": turn, "text": text, "generating": generating,
                    "awaiting_input": awaiting}

        def tile(window):
            """Colour of the icon tile near its top edge: blue normally, amber for an unseen reply."""
            colour = window.windowIcon().pixmap(64, 64).toImage().pixelColor(32, 4)
            return "amber" if colour.red() > 200 and colour.blue() < 120 else "blue" if colour.blue() > 150 else colour.name()

        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", NoRemote), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), \
             patch("app.notify.play_chime", side_effect=lambda **options: chimes.append(options) or "file"), \
             patch("app.QApplication.alert", side_effect=lambda window: attention.append(window)):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            window.isActiveWindow = lambda: active["value"]
            window.show()
            application.processEvents()
            assert window.reply_sound.isChecked() and window.reply_sound.text() == "提示音"
            assert tile(window) == "blue" and window.windowTitle() == desktop.WINDOW_TITLE and window.reply_new.isHidden()

            # What was already there when the conversation was first read is not news.
            window.accept_reply(reply("Earlier reply."))
            window.accept_reply(reply("Earlier reply."))
            assert not chimes and not attention and tile(window) == "blue"

            # A growing reply is quiet; the finished reply is announced once.
            active["value"] = False
            for text in ("Working", "Working on it", "Working on it now"):
                window.accept_reply(reply(text, turn="c" * 64, generating=True))
            assert not chimes and tile(window) == "blue"
            window.accept_reply(reply("Done. All checks pass.", turn="c" * 64))
            assert len(chimes) == 1 and callable(chimes[0]["fallback"])
            assert tile(window) == "amber" and window.reply_unseen and not window.reply_new.isHidden()
            assert window.windowTitle().startswith("● 有新回复") and attention == [window]
            window.accept_reply(reply("Done. All checks pass.", turn="c" * 64))
            assert len(chimes) == 1 and len(attention) == 1, "The same reply is not announced again"

            # Coming back to the window returns the normal icon.
            active["value"] = True
            window.changeEvent(QEvent(QEvent.Type.ActivationChange))
            assert tile(window) == "blue" and not window.reply_unseen and window.reply_new.isHidden()
            assert window.windowTitle() == desktop.WINDOW_TITLE

            # In the foreground the user hears the chime but the icon stays as it is.
            window.accept_reply(reply("A further message.", turn="d" * 64))
            assert len(chimes) == 2 and tile(window) == "blue" and len(attention) == 1

            # A question that waits for a choice counts as news, also without text.
            active["value"] = False
            window.accept_reply(reply("", turn="e" * 64, awaiting=True))
            assert len(chimes) == 3 and tile(window) == "amber"
            active["value"] = True
            window.changeEvent(QEvent(QEvent.Type.WindowStateChange))
            assert tile(window) == "blue"

            # Switching to another conversation shows its existing reply quietly ...
            active["value"] = False
            window.accept_reply(reply("Reply of another conversation.", context="f" * 64, turn="1" * 64))
            assert len(chimes) == 3 and tile(window) == "blue"
            # ... but a reply that was still being written when first seen is announced when it finishes.
            window.accept_reply(reply("Half", context="9" * 64, turn="2" * 64, generating=True))
            window.accept_reply(reply("Half done, now complete.", context="9" * 64, turn="2" * 64))
            assert len(chimes) == 4 and tile(window) == "amber"
            window.clear_reply_alert()

            # Sound off: the icon still turns amber, silently. Turning it on plays a sample.
            window.reply_sound.setChecked(False)
            assert core.load_config()["reply_sound"] is False and len(chimes) == 4
            window.accept_reply(reply("Quiet news.", context="9" * 64, turn="3" * 64))
            assert len(chimes) == 4 and tile(window) == "amber"
            window.reply_sound.setChecked(True)
            assert core.load_config()["reply_sound"] is True and len(chimes) == 5

            # The state pill is coloured by what it says.
            tones = {"准备就绪": "idle", "尚未发送": "idle", "正在翻译…": "busy", "已发送到客户端": "good",
                     "已载入客户端草稿": "good", "结果未确认": "warn", "待重新翻译": "warn", "操作未完成": "warn"}
            for text, tone in tones.items():
                window.badge.setText(text)
                assert window.badge.property("tone") == tone and window.badge.text() == text
            window.close()
            application.processEvents()
        print("Desktop notify UI: quiet baseline and streaming, one chime per finished reply or question, amber icon only "
              "when away, cleared on return, sound toggle saved, coloured status pill, no remote or model calls OK")


if __name__ == "__main__":
    main()
