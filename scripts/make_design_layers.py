"""Export the desktop interface as separate image layers: python scripts/make_design_layers.py OUT_DIR

For each theme this writes transparent PNG layers of the same size that stack
into the real window (background, cards, top bar, content), a composite, and
the icons as SVG. Everything is drawn by the application itself with synthetic
text; no image file is kept in the repository.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
THEMES = {"light": {"mode": "light", "accent": "#2466AE"}, "dark": {"mode": "dark", "accent": "#2466AE"}}
LAYERS = (("0-background", "窗口底色"), ("1-cards", "卡片表面和阴影"), ("2-topbar", "菜单栏和标题栏"),
          ("3-content", "卡片里的文字、输入区和按钮，以及状态栏"))


def export(out, size=(1280, 860), font=None):
    out = Path(out)
    data = Path(tempfile.mkdtemp(prefix="bridge-layers-"))
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["CLAUDE_BRIDGE_DATA"] = str(data)
    sys.path.insert(0, str(ROOT))

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QColor, QImage, QPainter, QRegion
    from PySide6.QtWidgets import QApplication, QWidget

    import app as desktop
    import brand
    import core
    import theme

    class NoRemote:
        def __init__(self, target):
            pass

        def action(self, *args, **kwargs):
            raise core.BridgeError("design export")

    application = QApplication.instance() or QApplication([])
    application.setStyle("Fusion")
    written = []
    for name, choice in THEMES.items():
        config = core.defaults()
        config["ssh"]["host"] = "ubuntu"
        config["theme"] = choice
        core.atomic_json(data / "config.json", config)
        with patch("app.SSH", NoRemote), patch("app.notify.play_chime", return_value=""):
            window = desktop.Window()
            for timer in (window.timer, window.delivery_timer, window.layout_timer, window.draft_timer):
                timer.stop()
            if font:
                application.setStyleSheet(theme.qss(desktop.PALETTE).replace("'Microsoft YaHei UI'", f"'{font}'"))
            window.resize(*size)
            window.source.setPlainText("检查这个项目的启动报错，保留现有功能，修复后说明修改和验证结果。")
            window.english.setPlainText("Check this project's startup error, keep the existing features, and after fixing it "
                                        "explain the changes and how you verified them.")
            window.draft_source = window.source.toPlainText()
            window.refresh_draft_state()
            window.show()
            application.processEvents()
            window.accept_reply({"context": "a" * 64, "mode": "Code", "turn_id": "b" * 64, "generating": False,
                                 "text": "I found the startup error and fixed it.\n\nAll 42 tests pass."})
            application.processEvents()

            def layer(widgets, children=True, fill=None):
                image = QImage(window.size(), QImage.Format.Format_ARGB32_Premultiplied)
                image.fill(QColor(fill) if fill else Qt.GlobalColor.transparent)
                painter = QPainter(image)
                flags = QWidget.RenderFlag.DrawChildren if children else QWidget.RenderFlag(0)
                for widget in widgets:
                    if widget.isVisible():
                        widget.render(painter, widget.mapTo(window, QPoint(0, 0)), QRegion(), flags)
                painter.end()
                return image

            cards = window.findChildren(desktop.Card)
            inside = [child for card in cards for child in card.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)]
            appbar = window.findChild(QWidget, "appbar")
            images = {"0-background": layer([], fill=desktop.PALETTE["window"]),
                      "1-cards": layer(cards, children=False),
                      "2-topbar": layer([window.menuBar(), appbar]),
                      "3-content": layer(inside + [window.statusBar()]),
                      "composite": window.grab().toImage()}
            folder = out / "desktop" / name
            folder.mkdir(parents=True, exist_ok=True)
            for title, image in images.items():
                image.save(str(folder / (title + ".png")))
                written.append(folder / (title + ".png"))
            icons = out / "icons" / name
            icons.mkdir(parents=True, exist_ok=True)
            for glyph in brand.ICONS:
                (icons / (glyph + ".svg")).write_text(brand.line_icon_svg(glyph, desktop.PALETTE["accent_text"]), encoding="utf-8")
            (out / "desktop" / name / "palette.json").write_text(json.dumps(desktop.PALETTE, indent=2), encoding="utf-8")
            window.closing = True
            window.close()
            application.processEvents()
    (out / "icons").mkdir(parents=True, exist_ok=True)
    (out / "icons" / "app-icon.svg").write_text(brand.icon_svg(False), encoding="utf-8")
    (out / "icons" / "app-icon-alert.svg").write_text(brand.icon_svg(True), encoding="utf-8")
    lines = ["Claude Bridge 分层界面素材", "",
             f"desktop/<主题>/ 下的 PNG 尺寸相同（{size[0]}x{size[1]}），背景透明，按编号自下而上叠放即为 composite.png：", ""]
    lines += [f"  {title}.png  {meaning}" for title, meaning in LAYERS]
    lines += ["", "  palette.json  该主题用到的全部颜色", "", "icons/ 下是矢量图标：应用图标（常态 / 新回复提醒）和每个主题颜色的菜单线条图标。",
              "", "这些图层由程序按真实界面绘制，文字为示例内容。"]
    (out / "README.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return written


if __name__ == "__main__":
    if len(sys.argv) not in (2, 3):
        raise SystemExit("usage: make_design_layers.py OUT_DIR [FONT_FAMILY]")
    for path in export(sys.argv[1], font=sys.argv[2] if len(sys.argv) == 3 else None):
        print(path)
