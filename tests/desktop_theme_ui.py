"""Light, dark and custom themes in the desktop app. No SSH, model or network."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch


def main():
    source_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory(prefix="bridge-desktop-theme-") as directory:
        data = Path(directory).resolve() / "data"
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
        sys.path.insert(0, str(source_dir))

        from PySide6.QtGui import QColor, QPalette
        from PySide6.QtWidgets import QApplication
        import app as desktop
        import core
        import theme

        config = core.defaults()
        config["ssh"]["host"] = "synthetic-host"
        config.update(auto_translate_reply=False)
        core.atomic_json(data / "config.json", config)

        class NoRemote:
            def __init__(self, target):
                pass

            def action(self, *args, **kwargs):
                raise AssertionError("Changing the theme must not contact Ubuntu")

            install = action

        application = QApplication.instance() or QApplication([])

        def pixel(widget, x, y):
            return widget.grab().toImage().pixelColor(x, y)

        def icon_colour(target):
            """The darkest-or-lightest ink of a line icon: sample the most opaque pixel."""
            image = target.icon().pixmap(32, 32).toImage()
            best = max((image.pixelColor(x, y) for x in range(32) for y in range(32)), key=lambda colour: colour.alpha())
            return best.name().upper()

        def open_window():
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            window.resize(1200, 800)
            window.show()
            application.processEvents()
            return window

        forbidden = AssertionError("No translation is involved")
        with patch("app.SSH", NoRemote), patch("app.Translator", side_effect=forbidden), \
             patch("app.CodexTranslator", side_effect=forbidden), patch("app.notify.play_chime", return_value="file"):
            window = open_window()
            card = window.findChildren(desktop.Card)[0]

            # Default: light, with white menus, a white menu bar and white cards.
            assert desktop.PALETTE["mode"] == "light" and not window.dark_action.isChecked()
            assert pixel(window.menuBar(), 400, 5).name().upper() == "#FFFFFF"
            window.settings_menu.ensurePolished()
            window.settings_menu.adjustSize()
            assert pixel(window.settings_menu, window.settings_menu.width() - 12, 12).name().upper() == "#FFFFFF", "White menu"
            assert pixel(card, card.width() // 2, 14).name().upper() == "#FFFFFF"
            assert icon_colour(window.settings_actions["api"]) == theme.palette()["accent_text"]
            assert "appearance" in window.settings_actions and window.settings_actions["appearance"].text() == "外观 / 主题"

            # One click switches everything to dark and saves the choice.
            window.dark_action.trigger()
            application.processEvents()
            dark = theme.palette({"mode": "dark"})
            assert desktop.PALETTE == dark and core.load_config()["theme"]["mode"] == "dark"
            assert pixel(window.menuBar(), 400, 5).name().upper() == dark["menubar"]
            window.settings_menu.ensurePolished()
            assert pixel(window.settings_menu, window.settings_menu.width() - 12, 12).name().upper() == dark["menu"], "Dark menu"
            assert pixel(card, card.width() // 2, 14).name().upper() == dark["surface"]
            assert application.palette().color(QPalette.ColorRole.Base).name().upper() == dark["surface"], "Native parts follow"
            assert icon_colour(window.settings_actions["api"]) == dark["accent_text"], "Menu icons are recoloured"
            assert icon_colour(window.refresh_button) == dark["accent_text"] and icon_colour(window.both_button) == dark["on_accent"]

            # The drafts and the text the user typed are untouched by a theme change.
            window.source.setPlainText("主题切换时保留的草稿")
            window.dark_action.trigger()
            application.processEvents()
            assert desktop.PALETTE["mode"] == "light" and window.source.toPlainText() == "主题切换时保留的草稿"
            assert pixel(window.menuBar(), 400, 5).name().upper() == "#FFFFFF"

            # The settings tab offers the mode, ready-made colours and any custom colour.
            dialog = desktop.Settings(window, "appearance")
            assert dialog.tabs.count() == 6 and dialog.tabs.tabText(4) == "外观" and dialog.tabs.currentIndex() == 4
            assert [dialog.theme_mode.itemData(index) for index in range(dialog.theme_mode.count())] == ["light", "dark"]
            assert list(dialog.accent_buttons) == list(theme.ACCENTS.values())
            dialog.accent_buttons["#0E7C86"].click()
            assert dialog.theme_accent == "#0E7C86" and "青绿" in dialog.accent_label.text()
            with patch("PySide6.QtWidgets.QColorDialog.getColor", return_value=QColor("#8a2be2")):
                dialog.pick_accent()
            assert dialog.theme_accent == "#8A2BE2" and "自定义" in dialog.accent_label.text()
            dialog.theme_mode.setCurrentIndex(1)
            dialog.save()
            assert core.load_config()["theme"] == {**theme.defaults(), "mode": "dark", "accent": "#8A2BE2"}
            window.config = dialog.config
            window.apply_theme()
            dialog.deleteLater()
            custom = theme.palette({"mode": "dark", "accent": "#8A2BE2"})
            assert desktop.PALETTE == custom and window.dark_action.isChecked()
            assert pixel(window.both_button, 8, 8).name().upper() == custom["accent"], "The primary button takes the custom colour"
            window.close()
            application.processEvents()

            # The choice survives a restart, and the amber alert icon is the same in every theme.
            window = open_window()
            assert desktop.PALETTE == custom and window.dark_action.isChecked()
            assert pixel(window.menuBar(), 400, 5).name().upper() == custom["menubar"]
            alert = desktop.icon(alert=True).pixmap(64, 64).toImage().pixelColor(32, 4)
            assert alert.red() > 200 and alert.blue() < 120
            window.close()
            application.processEvents()
        print("Desktop theme UI: white menus by default, one-click dark mode, recoloured icons and native parts, custom accent "
              "from the settings tab, saved across restarts, drafts untouched, no remote or model calls OK")


if __name__ == "__main__":
    main()
