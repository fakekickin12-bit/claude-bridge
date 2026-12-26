"""Desktop voice input with a fake microphone and a stand-in recognizer. No audio device, SSH or model."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-voice-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))
        sys.path.insert(0, str(Path(__file__).resolve().parent))

        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core
        import voice
        from voice_fixture import fake_program, tone

        program, model, calls = fake_program(Path(directory) / "program", "并运行全部测试。")
        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)

        class FakeRecorder(QObject):
            """Delivers two seconds of a synthetic tone in the layout a 48 kHz stereo microphone would."""
            full = Signal()
            created = []
            error = None

            def __init__(self, parent=None):
                super().__init__(parent)
                if FakeRecorder.error:
                    raise core.BridgeError(FakeRecorder.error)
                self.started = self.stopped = False
                FakeRecorder.created.append(self)

            def start(self):
                self.started = True

            def seconds(self):
                return 2.0

            def stop(self):
                self.stopped = True
                return tone(2.0, 48000, 2, "s16"), 48000, 2, "s16"

        class Pool:
            """Runs a job when the test says so, to observe the window while recognition is under way."""
            def __init__(self):
                self.pending = []

            def start(self, job):
                self.pending.append(job)

            def run(self):
                while self.pending:
                    self.pending.pop(0).run()
                application.processEvents()

        class NoRemote:
            """Saving settings validates the SSH target; nothing may actually be sent."""
            def __init__(self, target):
                pass

            def action(self, *args, **kwargs):
                raise forbidden

            install = action

        application = QApplication.instance() or QApplication([])
        pool = Pool()
        opened, informed, warned = [], [], []
        forbidden = AssertionError("Voice input must not contact Ubuntu or a translation service")

        with patch("app.SSH", NoRemote), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), patch.object(desktop, "VoiceRecorder", FakeRecorder), \
             patch.object(desktop.QThreadPool, "globalInstance", return_value=pool), \
             patch("app.QMessageBox.information", side_effect=lambda *args: informed.append(args[2])), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: warned.append(args[2])):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            assert window.voice_button.text() == "语音" and window.voice_button.accessibleName() == "语音输入"
            assert "voice" in window.settings_actions and window.settings_actions["voice"].text() == "语音输入"

            # Not configured yet: explain and open the settings tab; the microphone is not touched.
            with patch.object(window, "settings", side_effect=opened.append):
                window.voice_button.click()
            assert opened == ["voice"] and len(informed) == 1 and "whisper-cli" in informed[0]
            assert not FakeRecorder.created and window.voice_state == "idle"

            # The settings tab saves the local program, model and language.
            dialog = desktop.Settings(window, "voice")
            assert dialog.tabs.count() == 5 and dialog.tabs.tabText(3) == "语音输入" and dialog.tabs.currentIndex() == 3
            dialog.voice_fields["binary"].setText(program)
            dialog.voice_fields["model"].setText(model)
            assert dialog.voice_language.currentData() == "zh"
            dialog.save()
            assert core.load_config()["voice"] == {"binary": program, "model": model, "language": "zh"}
            window.config = dialog.config
            dialog.deleteLater()

            # Speak: record, stop, recognize locally, append to the Chinese instruction.
            window.source.setPlainText("检查项目")
            window.english.setPlainText("Inspect the project.")
            window.draft_source = "检查项目"
            window.voice_button.click()
            recorder = FakeRecorder.created[-1]
            assert window.voice_state == "recording" and recorder.started and window.voice_button.text() == "停止"
            window.show_voice_progress()
            assert "正在录音 0:02" in window.statusBar().currentMessage()
            window.voice_button.click()
            assert recorder.stopped and window.voice_state == "transcribing" and window.voice_button.text() == "取消"
            assert not window.busy and not window.source.isReadOnly(), "Editing stays available during recognition"
            window.source.setPlainText("检查这个项目")
            pool.run()
            assert window.voice_state == "idle" and window.voice_button.text() == "语音"
            assert window.source.toPlainText() == "检查这个项目并运行全部测试。", "Text is appended to what is there now"
            assert window.badge.text() == "待重新翻译" and not window.send_button.isEnabled(), "Changed Chinese needs a new translation"
            assert len(calls()) == 1 and calls()[0]["args"][4:6] == ["-l", "zh"]
            assert list((data / "voice-runs").iterdir()) == [], "The recording is not kept"
            window.draft_timer.stop()
            window.save_draft()
            assert window.drafts.latest()["source"] == "检查这个项目并运行全部测试。", "Spoken text is saved with the draft"

            # A result that arrives during a foreground operation waits for it to finish.
            window.voice_button.click()
            window.voice_button.click()
            window.set_busy(True, "正在发送…")
            before = window.source.toPlainText()
            pool.run()
            assert window.source.toPlainText() == before and window.voice_waiting == ["并运行全部测试。"]
            window.set_busy(False)
            application.processEvents()
            assert window.source.toPlainText() == before + "并运行全部测试。" and not window.voice_waiting

            # Cancelling recognition leaves the instruction as it was.
            window.voice_button.click()
            window.voice_button.click()
            window.voice_button.click()
            assert window.voice_cancel.is_set() and window.voice_state == "transcribing"
            unchanged = window.source.toPlainText()
            pool.run()
            assert window.voice_state == "idle" and window.source.toPlainText() == unchanged
            assert window.statusBar().currentMessage() == "已取消语音识别。"

            # A recording that reaches the limit finishes by itself.
            window.voice_button.click()
            FakeRecorder.created[-1].full.emit()
            assert window.voice_state == "transcribing"
            pool.run()
            assert window.source.toPlainText().endswith("并运行全部测试。并运行全部测试。")

            # No microphone: a clear message and no state change.
            FakeRecorder.error = "未找到麦克风。请连接麦克风，并在 Windows 声音设置中启用。"
            window.voice_button.click()
            assert warned == [FakeRecorder.error] and window.voice_state == "idle"
            FakeRecorder.error = None

            # Closing while recording discards the audio and never starts recognition.
            count = len(calls())
            window.voice_button.click()
            last = FakeRecorder.created[-1]
            window.close()
            application.processEvents()
            assert window.closing and last.stopped and not pool.pending and len(calls()) == count
        assert voice.RATE == 16000
        print("Desktop voice UI: settings tab, unconfigured guidance, record/stop/recognize/append, editing during recognition, "
              "deferred insert while busy, cancel, automatic stop, microphone errors, no kept audio, no remote or model calls OK")


if __name__ == "__main__":
    main()
