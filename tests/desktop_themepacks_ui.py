"""Theme packs, a custom background picture and a custom reply sound in the desktop app. No SSH, model, network or audio device."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import wave
import zipfile
from unittest.mock import patch


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-packs-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtGui import QColor, QImage
        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core
        import notify
        import theme

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)

        class NoRemote:
            def __init__(self, target):
                pass

            def action(self, *args, **kwargs):
                raise AssertionError("Changing the look or the sound must not contact Ubuntu")

            install = action

        application = QApplication.instance() or QApplication([])
        played, warnings = [], []

        def play(*args, **kwargs):
            played.append(kwargs)
            return "file"

        def picture(name, colour, size=(3200, 1600)):
            image = QImage(*size, QImage.Format.Format_RGB32)
            image.fill(QColor(colour))
            path = Path(directory) / name
            assert image.save(str(path))
            return path

        def tone(name, seconds=0.4):
            path = Path(directory) / name
            with wave.open(str(path), "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(8000)
                audio.writeframes((7000).to_bytes(2, "little", signed=True) * int(8000 * seconds))
            return path

        def image_of(icon):
            return icon.pixmap(32, 32).toImage()

        def settings(window, section, change, *, accept=True):
            """Open the settings like the menu does, let `change` use the dialog, then save or cancel."""
            dialog = desktop.Settings(window, section)
            change(dialog)
            if accept:
                dialog.save()
                assert dialog.result() == desktop.QDialog.DialogCode.Accepted, warnings
                window.config = dialog.config
                window.apply_theme()
            else:
                dialog.reject()
            dialog.deleteLater()

        def choose_file(path):
            return patch("app.QFileDialog.getOpenFileName", return_value=(str(path), ""))

        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", NoRemote), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), patch("app.notify.play_chime", side_effect=play), \
             patch("app.protect_key", side_effect=lambda key: "synthetic"), \
             patch("app.QMessageBox.warning", side_effect=lambda *args: warnings.append(args[2])):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            window.resize(1200, 800)
            window.show()
            application.processEvents()
            plain_icon, plain_send = image_of(window.windowIcon()), image_of(window.both_button.icon())
            assert desktop.PACK is None and not window.backdrop.has_image() and desktop.CARD_ALPHA == 255
            assert set(window.settings_actions) >= {"appearance", "sound"} and window.settings_actions["sound"].text() == "提示音"

            # --- A theme pack changes colours, icons, the window icon and the background together -------------
            def pick_christmas(dialog):
                assert dialog.findChild(desktop.QTabWidget).count() == 6
                names = [dialog.theme_pack.itemText(index) for index in range(dialog.theme_pack.count())]
                assert names[0].startswith("基础主题") and {"圣诞", "春节", "智能体", "动漫", "液态玻璃"} <= set(names)
                assert not dialog.glass_pick.isEnabled() and "玻璃风格" in dialog.glass_note.text()
                dialog.theme_pack.setCurrentIndex(dialog.theme_pack.findData("christmas"))
                assert not dialog.theme_mode.isEnabled() and "圣诞" in dialog.accent_label.text()
                assert "圣诞" in dialog.background_note.text()
            settings(window, "appearance", pick_christmas)
            assert desktop.PACK["id"] == "christmas" and desktop.PALETTE["accent"] == "#B3261E"
            assert window.backdrop.has_image() and desktop.CARD_ALPHA == round(255 * 0.9)
            assert image_of(window.windowIcon()) != plain_icon, "The pack's own window icon"
            assert image_of(window.both_button.icon()) != plain_send, "The pack redraws the send icon"
            shown = window.grab().toImage()
            assert shown.pixelColor(6, window.height() - 40) != QColor(desktop.PALETTE["window"]), "The background picture is painted"
            saved = json.loads((data / "config.json").read_text(encoding="utf-8"))["theme"]
            assert saved["pack"] == "christmas" and saved["background"] == "theme"

            # A new reply still turns the taskbar icon amber, and the pack's icon comes back afterwards.
            themed_icon = image_of(window.windowIcon())
            window.reply_unseen = True
            window.setWindowIcon(desktop.icon(alert=True))
            assert image_of(window.windowIcon()) == image_of(desktop.icon(alert=True)) != themed_icon
            window.clear_reply_alert()
            assert image_of(window.windowIcon()) == themed_icon

            # --- The user's own picture as the background -------------------------------------------------------
            original = picture("photo.png", "#D06030")
            original_bytes = original.read_bytes()

            def pick_photo(dialog):
                with choose_file(original):
                    dialog.pick_background()
                assert dialog.background_choice.currentData() == "custom" and "已选择自己的图片" in dialog.background_note.text()
                dialog.card_opacity.setValue(70)
            settings(window, "appearance", pick_photo)
            first = window.config["theme"]["background_file"]
            stored = QImage(str(data / "backgrounds" / first))
            assert (stored.width(), stored.height()) == (2560, 1280), "Reduced to a size a window can use"
            assert original.read_bytes() == original_bytes, "The user's own file is never changed"
            assert window.backdrop.path == data / "backgrounds" / first and desktop.CARD_ALPHA == round(255 * 0.7)
            assert "rgba(" in desktop.PALETTE["inset_fill"]
            corner = window.grab().toImage().pixelColor(4, window.height() - 40)
            assert abs(corner.red() - 0xD0) < 12 and abs(corner.blue() - 0x30) < 12, "The custom picture shows at the window edge"
            assert desktop.PACK["id"] == "christmas", "A custom background keeps the pack's colours and icons"

            def pick_second(dialog):
                with choose_file(picture("second.png", "#3060D0", (800, 600))):
                    dialog.pick_background()
            settings(window, "appearance", pick_second)
            assert [file.name for file in (data / "backgrounds").iterdir()] == [window.config["theme"]["background_file"]] != [first], \
                "The replaced picture is removed from Bridge's data"

            for bad in (Path(directory) / "missing.png", Path(directory) / "text.png"):
                if bad.name == "text.png":
                    bad.write_text("not a picture")
                dialog = desktop.Settings(window, "appearance")
                kept = dialog.background_file
                with choose_file(bad):
                    dialog.pick_background()
                assert dialog.background_file == kept and warnings and "图片" in warnings[-1]
                dialog.reject()

            def no_picture(dialog):
                dialog.background_choice.setCurrentIndex(dialog.background_choice.findData("none"))
            settings(window, "appearance", no_picture)
            assert not window.backdrop.has_image() and desktop.CARD_ALPHA == 255 and desktop.PALETTE["inset_fill"].startswith("#")

            # "Custom" without a picture is refused instead of silently showing nothing.
            dialog = desktop.Settings(window, "appearance")
            dialog.background_file = ""
            dialog.background_choice.setCurrentIndex(dialog.background_choice.findData("custom"))
            dialog.save()
            assert dialog.result() != desktop.QDialog.DialogCode.Accepted and "还没有选择图片" in warnings[-1]
            dialog.reject()

            # --- A new pack is content: import a zip, no program update --------------------------------------------
            archive = Path(directory) / "ocean.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("theme.json", json.dumps({"name": "海洋", "mode": "dark", "accent": "#2299CC",
                                                          "icons": {"copy": "M3 3h18v18H3Z"}, "chime": [[440, 0.1], [660, 0.1]]}))

            def import_ocean(dialog):
                with choose_file(archive):
                    dialog.import_pack()
                assert dialog.theme_pack.currentData() == "ocean" and "海洋（已导入）" == dialog.theme_pack.currentText()
                dialog.background_choice.setCurrentIndex(dialog.background_choice.findData("theme"))
                assert "没有背景图片" in dialog.background_note.text()
            settings(window, "appearance", import_ocean)
            assert desktop.PACK["id"] == "ocean" and desktop.PALETTE["mode"] == "dark" and window.dark_action.isChecked()
            assert (data / "themes" / "ocean" / "theme.json").is_file() and not window.backdrop.has_image()
            with choose_file(Path(directory) / "text.png"):
                dialog = desktop.Settings(window, "appearance")
                dialog.import_pack()
                assert "主题包" in warnings[-1] and dialog.theme_pack.currentData() == "ocean"
                dialog.reject()

            # --- The reply sound: its own settings page, the pack's chime, an imported file, volume ---------------
            played.clear()
            window.announce_reply()
            assert played[-1]["sound"] == {"choice": "default", "volume": 100, "name": ""} and played[-1]["pack"]["id"] == "ocean"

            def follow_theme(dialog):
                assert dialog.sound_enabled.isChecked() and dialog.sound_choice.currentData() == "default"
                dialog.sound_choice.setCurrentIndex(dialog.sound_choice.findData("theme"))
                assert "海洋" in dialog.sound_note.text()
                dialog.sound_volume.setValue(60)
                dialog.preview_sound()
                assert played[-1]["sound"]["choice"] == "theme" and played[-1]["sound"]["volume"] == 60 and played[-1]["pack"]["id"] == "ocean"
            settings(window, "sound", follow_theme)
            assert window.config["sound"] == {"choice": "theme", "volume": 60, "name": ""}

            # Cancelling after an import leaves no file behind and changes nothing.
            def import_then_cancel(dialog):
                with choose_file(tone("ding.wav")):
                    dialog.import_sound()
                assert dialog.sound_choice.currentData() == "custom" and "ding.wav（0.4 秒）" in dialog.sound_note.text()
                assert played[-1]["custom"] == dialog.sound_pending and dialog.sound_pending.is_file(), "Heard at once, before saving"
            settings(window, "sound", import_then_cancel, accept=False)
            assert not list((data / "sounds").glob("custom*")) and window.config["sound"]["choice"] == "theme"

            def import_and_save(dialog):
                with choose_file(tone("ding.wav")):
                    dialog.import_sound()
            settings(window, "sound", import_and_save)
            assert notify.custom_file(data).is_file() and not (data / "sounds" / "custom-new.wav").exists()
            assert window.config["sound"]["choice"] == "custom" and window.config["sound"]["name"].startswith("ding.wav")
            window.announce_reply()
            assert played[-1]["sound"]["choice"] == "custom"

            dialog = desktop.Settings(window, "sound")
            with choose_file(Path(directory) / "text.png"):
                dialog.import_sound()
            assert "无法读取这个声音文件" in warnings[-1] and dialog.sound_pending is None
            dialog.reject()

            # The switch in the settings and the checkbox beside the reply are one setting.
            def silence(dialog):
                dialog.sound_enabled.setChecked(False)
            count = len(played)
            settings(window, "sound", silence)
            assert not window.reply_sound.isChecked() and window.config["reply_sound"] is False
            window.announce_reply()
            assert len(played) == count, "Switched off: silent, and saving did not play the test sound"
            window.reply_sound.setChecked(True)
            assert window.config["reply_sound"] is True and len(played) == count + 1

            # --- Liquid glass: frosted cards, pill buttons, and any colour inside the glass --------------------------
            def pick_glass(dialog):
                dialog.theme_pack.setCurrentIndex(dialog.theme_pack.findData("liquid-glass"))
                assert dialog.card_opacity.value() == 22, "Starts from the see-through amount the theme was drawn for"
                assert dialog.glass_pick.isEnabled() and "主题自带" in dialog.glass_note.text()
            settings(window, "appearance", pick_glass)
            card = window.findChildren(desktop.Card)[0]
            assert desktop.PALETTE["style"] == "glass" and desktop.CARD_ALPHA == round(255 * 0.22) and window.backdrop.has_image()
            assert "QWidget#backdrop QPushButton#primary" in application.styleSheet()
            assert "check.svg" in application.styleSheet(), "The tick of checked boxes comes from the pack"
            # Raised pills: the accent, the second colour and a white pill, each with its own shadow; room around the slabs.
            assert window.send_button.property("glass") == "secondary" and window.translate_button.property("glass") == "plain"
            for control in (window.both_button, window.send_button, window.translate_button, window.copy_english_button, window.attach_button):
                assert control.property("glassPaint") is True and control.graphicsEffect() is None
            assert [desktop.glass_kind(control) for control in (window.both_button, window.send_button, window.translate_button)] == \
                ["accent", "second", "clear"]
            assert window.attach_button.width() == window.attach_button.height() == 32
            assert window.backdrop.layout().contentsMargins().right() == 38
            assert window.both_button.height() >= 40 and window.both_button.height() == window.send_button.height()
            window.english.setPlainText("Synthetic English text.")
            window.refresh_draft_state()
            application.processEvents()
            assert window.send_button.isEnabled()
            pill = window.grab().toImage()
            at = lambda control, x, y: pill.pixelColor(control.mapTo(window, desktop.QPoint(x, y)))
            centre = lambda control: at(control, control.width() - 14, control.height() // 2)
            purple, teal, clear_pill = centre(window.both_button), centre(window.send_button), centre(window.translate_button)
            accent = QColor(desktop.PALETTE["accent"])
            # See-through glass: the colour of the glass mixed with what is behind it, not a solid fill.
            assert purple.blue() > 200 and purple.blue() > purple.green() + 40 and purple.green() > accent.green() + 25, "Purple glass"
            assert teal.green() > teal.red() + 45 and teal.red() > 0x22 + 25, "Teal glass"
            assert clear_pill.lightness() > 215 and abs(clear_pill.red() - clear_pill.blue()) < 25, "Clear glass"
            assert int(desktop.PALETTE["accent_glass"]) <= 62 and int(desktop.PALETTE["second_glass"]) <= 80
            # Each floating button casts a shadow down and to the right onto the pane, coloured by its glass.
            def under(control):
                return at(control, control.width() - 22, control.height() + 9)
            beside = at(window.both_button, window.both_button.width() + 60, window.both_button.height() + 9)
            cast = under(window.both_button)
            assert cast.lightness() < beside.lightness() - 8 and cast.blue() - cast.green() > beside.blue() - beside.green() + 8, "A purple shadow"
            assert under(window.send_button).green() - under(window.send_button).red() > beside.green() - beside.red() + 8, "A teal shadow"
            assert under(window.translate_button).lightness() < beside.lightness() - 4, "A soft grey shadow under clear glass"
            left = at(window.translate_button, -8, window.translate_button.height() // 2)
            assert left.lightness() > under(window.translate_button).lightness() + 4, "The shadow falls below and to the right, not to the left"
            # Pressing a button lowers it: the shadow shortens.
            window.both_button.setDown(True)
            application.processEvents()
            pressed = window.grab().toImage().pixelColor(window.both_button.mapTo(window, desktop.QPoint(
                window.both_button.width() - 22, window.both_button.height() + 15)))
            raised = at(window.both_button, window.both_button.width() - 22, window.both_button.height() + 15)
            window.both_button.setDown(False)
            assert pressed.lightness() > raised.lightness(), "Shorter shadow while pressed"
            # A checked switch turns into accent glass.
            assert desktop.glass_kind(window.reply_translate) == ("accent" if window.reply_translate.isChecked() else "clear")
            reply = pill.pixelColor(window.terminal.mapTo(window, desktop.QPoint(window.terminal.width() - 40, window.terminal.height() - 30)))
            first = pill.pixelColor(window.terminal.mapTo(window, desktop.QPoint(40, 12)))
            assert first.red() > first.blue() and reply.green() > reply.red(), "The reply is a pane of pink-to-teal glass"
            frame = window.grab().toImage()
            inside = card.mapTo(window, desktop.QPoint(card.width() // 2, 14))
            clear = frame.pixelColor(inside)
            assert clear != QColor(desktop.PALETTE["surface"]) and clear.lightness() > 200, "Light, see-through glass rather than a flat fill"
            corner = card.mapTo(window, desktop.QPoint(card.EDGE + 1, card.EDGE))
            assert frame.pixelColor(corner) != clear, "Rounded glass corners"
            assert window.both_button.height() >= 34 and window.source.palette() is not None

            def pink_glass(dialog):
                with patch("PySide6.QtWidgets.QColorDialog.getColor", return_value=QColor("#FF6FA8")):
                    dialog.pick_glass()
                assert dialog.glass_tint == "#FF6FA8" and "自选" in dialog.glass_note.text()
            settings(window, "appearance", pink_glass)
            pink = window.grab().toImage().pixelColor(inside)
            assert desktop.PALETTE["glass_tint"] == "#FF6FA8" and pink.red() - pink.green() > 25, "The glass takes the chosen colour"
            assert desktop.PALETTE["mode"] == "light"

            def navy_glass(dialog):
                dialog.choose_glass("#14224A")
            settings(window, "appearance", navy_glass)
            navy = window.grab().toImage().pixelColor(inside)
            assert desktop.PALETTE["mode"] == "dark" and navy.lightness() < 120, "A dark glass colour makes dark glass"
            assert QColor(desktop.PALETTE["text"]).lightness() > 200 and window.dark_action.isChecked(), "and light text"

            def own_colour_again(dialog):
                dialog.glass_reset.click()
                assert dialog.glass_tint == "" and "主题自带" in dialog.glass_note.text()
            settings(window, "appearance", own_colour_again)
            assert desktop.PALETTE["glass_tint"] == "#FFFFFF" and window.config["theme"]["glass_tint"] == ""

            # --- The quick dark-mode switch returns to the basic theme ----------------------------------------------
            window.dark_action.trigger()
            assert desktop.PACK is None and desktop.PALETTE["mode"] == "dark" and window.config["theme"]["pack"] == ""
            assert desktop.PALETTE["style"] == "flat" and "QWidget#backdrop" not in application.styleSheet()
            assert not window.both_button.property("glassPaint") and window.attach_button.width() == 30
            assert window.backdrop.layout().contentsMargins().right() == 14
            assert "基础主题" in window.statusBar().currentMessage()
            window.dark_action.trigger()
            assert desktop.PALETTE["mode"] == "light"
            assert image_of(window.windowIcon()) == plain_icon and image_of(window.both_button.icon()) == plain_send

            # A pack that disappears from disk falls back to the basic theme at the next start.
            window.config["theme"] = {**theme.settings(window.config["theme"]), "pack": "no-longer-there"}
            core.save_config(window.config)
            window.closing = True
            window.close()
            reopened = desktop.Window()
            assert desktop.PACK is None and desktop.PALETTE["accent"] == theme.DEFAULT_ACCENT
            reopened.closing = True
            reopened.close()
            application.processEvents()
        print("Desktop theme packs UI: pack colours/icons/background/window icon, custom picture, imported pack, "
              "sound page with theme and imported sound, one sound switch, fallbacks OK")


if __name__ == "__main__":
    main()
