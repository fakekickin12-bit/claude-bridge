"""Write the program icon (.ico) from the shared mark: python scripts/make_icon.py OUT.ico

Used by the build specs so the program file, the window and the phone page all
show the same drawing. No image file is kept in the repository.
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def main(target):
    from PIL import Image
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
    from PySide6.QtGui import QGuiApplication, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    import brand

    application = QGuiApplication.instance() or QGuiApplication([])
    images = []
    for size in SIZES:
        renderer = QSvgRenderer(QByteArray(brand.icon_svg(small=size <= 24).encode("utf-8")))
        image = QImage(size, size, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")
        images.append(Image.open(io.BytesIO(bytes(buffer.data()))).convert("RGBA"))
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    largest = images[-1]
    largest.save(target, format="ICO", sizes=[(size, size) for size in SIZES], append_images=images[:-1])
    del application
    return target


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: make_icon.py OUT.ico")
    print(main(sys.argv[1]))
