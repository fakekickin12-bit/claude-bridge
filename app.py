from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QEvent, QObject, QPoint, QPointF, QRectF, QSize, QRunnable, QSignalBlocker, QThreadPool, QTimer, Qt, Signal, QUrl
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices, QFont, QIcon, QImage, QImageReader, QKeySequence, QLinearGradient, QPainterPath, QPainter, QPalette, QPen, QPixmap, QShortcut
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QSlider, QSplitter, QTabWidget, QToolButton,
    QVBoxLayout, QWidget, QStyle, QStyleOptionComboBox)

from core import (APP_DIR, DATA_DIR, PRESETS, BridgeError, CodexTranslator, SSH, Translator, history_record, load_config,
                  delivery_fingerprint, effective_reasoning_effort, make_profile, protect_key,
                  helper_revision, helper_sources, reasoning_options, save_config, send_fingerprint, take_helper_notice,
                  unprotect_key, validate_text)
from media import build_bundle, check_cancel, compose_prompt, discard_bundle, kind, upload_bundle
from drafts import DraftStore, history_references, new_draft_id
import brand
import notify
import theme
import themepacks
import voice
from desktop_link import WindowsHost, host_name
from device_auth import pairing_url
from reply_translations import IncrementalReply, ReplyCache, translation_key, translation_revision

# The colours in use. Light with white menus by default; see theme.py for dark and custom accents.
PALETTE = theme.palette()
STYLE = theme.qss(PALETTE)
PACK = None          # The theme pack in use, or None for the basic theme.
CARD_ALPHA = 255     # Cards become slightly see-through over a background image.
BACKGROUND_IMAGES = "图片 (*.png *.jpg *.jpeg *.webp *.bmp)"
BACKGROUND_LIMIT = 40 * 1024 * 1024
BACKGROUND_EDGE = 2560


def resolve_look(config):
    """The saved appearance as what gets painted: theme pack, colours, background image and card opacity."""
    saved = theme.settings(config.get("theme"))
    pack = themepacks.discover()[0].get(saved["pack"]) if saved["pack"] else None
    background = None
    if saved["background"] == "custom" and saved["background_file"] and (DATA_DIR / "backgrounds" / saved["background_file"]).is_file():
        background = DATA_DIR / "backgrounds" / saved["background_file"]
    elif saved["background"] != "none" and pack:
        background = pack["background"]
    # Cards are see-through over a picture, and always in a glass-style theme.
    opacity = saved["card_opacity"] if background or (pack and pack["style"] == "glass") else 100
    return pack, theme.see_through(theme.palette(saved, pack), opacity), background, opacity


def import_background(source, data_dir=None):
    """Copy the user's picture into Bridge's data as the window background and return its file name.

    The picture is read with its camera rotation applied, reduced to a size a
    window can use, and stored as a new file; the user's own file is never changed.
    """
    source = Path(source)
    try:
        if not 0 < source.stat().st_size <= BACKGROUND_LIMIT:
            raise BridgeError("图片为空或超过 40 MB。")
    except OSError:
        raise BridgeError("找不到这张图片。") from None
    reader = QImageReader(str(source))
    reader.setAutoTransform(True)
    reader.setDecideFormatFromContent(True)
    size = reader.size()
    if not size.isValid() or size.width() < 64 or size.height() < 64 or size.width() * size.height() > 120_000_000:
        raise BridgeError("无法读取这张图片，或图片尺寸不合适。请使用 PNG、JPG、WebP 或 BMP 图片。")
    if max(size.width(), size.height()) > BACKGROUND_EDGE:
        reader.setScaledSize(size.scaled(BACKGROUND_EDGE, BACKGROUND_EDGE, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise BridgeError("无法读取这张图片。请使用 PNG、JPG、WebP 或 BMP 图片。")
    encoded = QBuffer()
    encoded.open(QBuffer.OpenModeFlag.WriteOnly)
    kind_ = "png" if image.hasAlphaChannel() else "jpg"
    if not image.save(encoded, "PNG" if kind_ == "png" else "JPG", -1 if kind_ == "png" else 90):
        raise BridgeError("无法保存背景图片。")
    data = bytes(encoded.data())
    folder = Path(data_dir or DATA_DIR) / "backgrounds"
    folder.mkdir(parents=True, exist_ok=True)
    name = f"custom-{hashlib.sha256(data).hexdigest()[:12]}.{kind_}"
    temporary = folder / (name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, folder / name)
    return name


def sweep_backgrounds(keep, data_dir=None):
    """Remove imported backgrounds that are no longer the saved one."""
    folder = Path(data_dir or DATA_DIR) / "backgrounds"
    for file in folder.glob("custom-*") if folder.is_dir() else ():
        if file.name != keep and file.is_file():
            try:
                file.unlink()
            except OSError:
                pass

REPLY_READ_TIMEOUT = 60
WINDOW_TITLE = "Claude Bridge · 中文指令直达 Ubuntu"


def label(text, name=None, wrap=False):
    widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def confirmed_delivery(receipt, identity, enter):
    """A receipt query is evidence only; it must never resume a Send action."""
    if (not isinstance(receipt, dict) or receipt.get("found") is not True
            or receipt.get("matched") is not True or receipt.get("completed") is not True
            or receipt.get("fingerprint") != identity):
        return None
    if receipt.get("state") == "submitted":
        return "submitted"
    if enter is False and receipt.get("state") == "pasted" and receipt.get("auto_enter") is False:
        return "pasted"
    return None


def button(text, callback, primary=False, glyph=None):
    widget = QPushButton(text)
    if primary:
        widget.setObjectName("primary")
    if glyph:
        widget.setIcon(line_icon(glyph, PALETTE["on_accent"] if primary else None))
        widget.setProperty("glyph", glyph)
    widget.clicked.connect(callback)
    return widget


def menu_text(value):
    return str(value).replace("&", "&&")


def icon(alert=False):
    """The window and taskbar icon: the theme pack's own, or the Bridge mark.

    While a reply is waiting to be seen it is always the amber Bridge mark, in every theme.
    """
    result = QIcon()
    themed = None
    if not alert and PACK and PACK.get("app_icon"):
        try:
            themed = QSvgRenderer(QByteArray(PACK["app_icon"].read_bytes()))
        except OSError:
            themed = None
        themed = themed if themed is not None and themed.isValid() else None
    for size in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        renderer = themed or QSvgRenderer(QByteArray(brand.icon_svg(alert, small=size <= 24).encode("utf-8")))
        image = QPixmap(size, size)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, QRectF(0, 0, size, size))
        painter.end()
        result.addPixmap(image)
    return result


class HintLabel(QLabel):
    """A one-line note that never widens the window; the full text is in its tooltip.

    With hide_when_empty the label takes no room at all until it has something to say.
    """
    def __init__(self, hide_when_empty=False):
        super().__init__()
        self.hide_when_empty = hide_when_empty
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)
        if hide_when_empty:
            self.setVisible(False)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)
        if self.hide_when_empty:
            self.setVisible(bool(text))

    def clear(self):
        self.setText("")


class StatusBadge(QLabel):
    """The state pill in the header. Its colour follows what its text says."""
    GOOD = {"已发送到客户端", "已载入客户端草稿"}
    WARN = {"结果未确认", "待重新翻译", "操作未完成", "请先设置连接"}

    def setText(self, text):
        super().setText(text)
        tone = "good" if text in self.GOOD else "warn" if text in self.WARN else "busy" if text.startswith("正在") else "idle"
        if self.property("tone") != tone:
            self.setProperty("tone", tone)
            self.style().unpolish(self)
            self.style().polish(self)


def use_theme(colours):
    """Apply one palette to the whole application: the stylesheet, and the colours of natively drawn parts."""
    application = QApplication.instance()
    native = QPalette()
    roles = QPalette.ColorRole
    for role, key in ((roles.Window, "window"), (roles.WindowText, "text"), (roles.Base, "surface"), (roles.AlternateBase, "inset"),
                      (roles.Text, "text"), (roles.Button, "control"), (roles.ButtonText, "text"), (roles.ToolTipBase, "menu"),
                      (roles.ToolTipText, "text"), (roles.Highlight, "accent"), (roles.HighlightedText, "on_accent"),
                      (roles.PlaceholderText, "muted"), (roles.Link, "accent_text")):
        native.setColor(role, QColor(colours[key]))
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        native.setColor(QPalette.ColorGroup.Disabled, role, QColor(colours["disabled_text"]))
    application.setPalette(native)
    sheet = theme.qss(colours)
    if colours.get("style") == "glass" and PACK and PACK.get("check_icon"):
        # The tick of a checked box comes from the theme pack.
        sheet += 'QWidget#backdrop QCheckBox::indicator:checked { image: url("%s"); }\n' % PACK["check_icon"].as_posix().replace('"', "")
    application.setStyleSheet(sheet)


def line_icon(name, colour=None):
    """One of the shared line icons in the theme's colour, also in the grey used for disabled entries."""
    result = QIcon()
    for mode, tint in ((QIcon.Mode.Normal, colour or PALETTE["accent_text"]), (QIcon.Mode.Disabled, PALETTE["disabled_text"])):
        themed = themepacks.icon_svg(PACK, name, tint)
        renderer = QSvgRenderer(QByteArray(themed.encode("utf-8"))) if themed else None
        if renderer is None or not renderer.isValid():
            renderer = QSvgRenderer(QByteArray(brand.line_icon_svg(name, tint).encode("utf-8")))
        for size in (16, 20, 24, 32, 40):
            image = QPixmap(size, size)
            image.fill(Qt.GlobalColor.transparent)
            painter = QPainter(image)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter, QRectF(0, 0, size, size))
            painter.end()
            result.addPixmap(image, mode)
    return result


def glass_kind(control):
    """What a button is made of in a glass-style theme: accent glass, second-colour glass, or clear glass."""
    if control.objectName() == "primary" or (control.isCheckable() and control.isChecked()):
        return "accent"
    return "second" if control.property("glass") == "secondary" else "clear"


def glass_tone(kind):
    """The colour and density (0-1) of the glass, and the colour of what is written on it."""
    dark = PALETTE["mode"] == "dark"
    if kind == "accent":
        return QColor(PALETTE["accent"]), int(PALETTE["accent_glass"]) / 100, QColor(PALETTE["on_accent"])
    if kind == "second":
        return QColor(PALETTE["glass_second"]), int(PALETTE["second_glass"]) / 100, QColor(PALETTE["on_second"])
    return QColor("#FFFFFF"), 0.14 if dark else 0.30, QColor(PALETTE["text"])


def paint_glass_shadow(painter, box, kind, lowered=False):
    """The shadow a glass pill casts on the pane under it: down and to the right, and coloured by the glass."""
    colour, _density, _ink = glass_tone(kind)
    red, green, blue = (int(value) for value in PALETTE["shadow"].split(","))
    if kind != "clear":
        # Light that passed through coloured glass: the shadow takes the colour of the glass.
        red, green, blue = (round(colour.red() * 0.72 + red * 0.28), round(colour.green() * 0.72 + green * 0.28),
                            round(colour.blue() * 0.72 + blue * 0.28))
    height = box.height()
    reach = 0.45 if lowered else 1.0
    dx, dy = height * 0.26 * reach, height * 0.44 * reach
    radius = height / 2
    strength = float(PALETTE["shadow_strength"]) * (1.15 if kind != "clear" else 0.8)
    painter.setPen(Qt.PenStyle.NoPen)
    # Many thin layers, each a little smaller than the last, make one soft-edged shadow.
    layers = 12
    for index in range(layers):
        spread = height * 0.34 * (1 - index / (layers - 1)) - height * 0.04
        painter.setBrush(QColor(red, green, blue, min(255, round(7.5 * strength))))
        painter.drawRoundedRect(box.adjusted(-spread + dx, -spread + dy, spread + dx, spread + dy),
                                max(1.0, radius + spread), max(1.0, radius + spread))
    # Glass gathers light: a brighter streak inside the shadow.
    glow = QColor(colour).lighter(125) if kind != "clear" else QColor("#FFFFFF")
    glow.setAlpha(13 if kind != "clear" else 16)
    painter.setBrush(glow)
    for grow in (0.0, 0.05, 0.10, 0.15, 0.20):
        inset = height * (0.62 - grow)
        streak = box.adjusted(inset + dx, height * (0.60 - grow) + dy, -inset + dx, -height * (0.28 - grow) + dy)
        if streak.width() > 2 and streak.height() > 1:
            painter.drawRoundedRect(streak, streak.height() / 2, streak.height() / 2)


def paint_glass_pill(painter, box, kind, *, hover=False, down=False, enabled=True, focus=False):
    """A pill of glass: see-through, denser toward its lower edge, with light along the rim and across the top."""
    colour, density, _ink = glass_tone(kind)
    if not enabled:
        density *= 0.45
    elif hover:
        density = min(1.0, density + 0.08)
    if down:
        density = min(1.0, density + 0.10)
    radius = box.height() / 2
    shape = QPainterPath()
    shape.addRoundedRect(box, radius, radius)

    def tone(amount, lift=0.0):
        mixed = QColor(round(colour.red() + (255 - colour.red()) * lift), round(colour.green() + (255 - colour.green()) * lift),
                       round(colour.blue() + (255 - colour.blue()) * lift))
        mixed.setAlphaF(max(0.0, min(1.0, amount)))
        return mixed

    body = QLinearGradient(box.topLeft(), box.bottomLeft())
    body.setColorAt(0.0, tone(density * 0.86, 0.22))
    body.setColorAt(0.5, tone(density, 0.06))
    body.setColorAt(1.0, tone(min(1.0, density * 1.22)))
    painter.fillPath(shape, body)
    painter.save()
    painter.setClipPath(shape)
    # Light across the top of the glass.
    shine = QRectF(box.left() + box.height() * 0.22, box.top() + 1.6, box.width() - box.height() * 0.44, box.height() * 0.40)
    gloss = QLinearGradient(shine.topLeft(), shine.bottomLeft())
    gloss.setColorAt(0, QColor(255, 255, 255, 150 if enabled else 70))
    gloss.setColorAt(1, QColor(255, 255, 255, 0))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(gloss)
    painter.drawRoundedRect(shine, shine.height() / 2, shine.height() / 2)
    # Light bent up from the lower edge.
    lower = QLinearGradient(box.left(), box.bottom() - box.height() * 0.30, box.left(), box.bottom())
    lower.setColorAt(0, QColor(255, 255, 255, 0))
    lower.setColorAt(1, QColor(255, 255, 255, 70 if enabled else 30))
    painter.fillPath(shape, lower)
    painter.restore()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    # The thickness of the glass: a slightly darker line just inside the lower edge,
    depth = QLinearGradient(box.topLeft(), box.bottomLeft())
    depth.setColorAt(0.45, QColor(colour.red() // 3, colour.green() // 3, colour.blue() // 3, 0))
    depth.setColorAt(1.0, QColor(colour.red() // 3, colour.green() // 3, colour.blue() // 3, 60 if kind != "clear" else 34))
    painter.setPen(QPen(depth, 1.2))
    painter.drawRoundedRect(box.adjusted(2.2, 2.2, -2.2, -2.2), radius - 2.2, radius - 2.2)
    # and a bright rim that catches the light at the top left and the lower right.
    rim = QLinearGradient(box.topLeft(), box.bottomRight())
    rim.setColorAt(0, QColor(255, 255, 255, 250))
    rim.setColorAt(0.55, QColor(255, 255, 255, 120))
    rim.setColorAt(1, QColor(255, 255, 255, 225))
    painter.setPen(QPen(rim, 1.5))
    painter.drawRoundedRect(box.adjusted(0.75, 0.75, -0.75, -0.75), radius, radius)
    if focus:
        ring = QColor(PALETTE["focus"])
        ring.setAlpha(210)
        painter.setPen(QPen(ring, 1.6))
        painter.drawRoundedRect(box.adjusted(2.6, 2.6, -2.6, -2.6), radius - 2.6, radius - 2.6)


class GlassButtons(QObject):
    """Draws the buttons of a glass-style theme as see-through glass, in place of their flat stylesheet look.

    The shadow each button casts is painted by the pane it floats over (see Card), so this also tells
    that pane to repaint when a button is pressed, shown, hidden, moved or switched.
    """
    RESHADOW = {QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.EnabledChange, QEvent.Type.Show,
                QEvent.Type.Hide, QEvent.Type.Move, QEvent.Type.Resize}

    def eventFilter(self, control, event):
        kind = event.type()
        if kind == QEvent.Type.Paint:
            self.paint(control)
            return True
        if kind in self.RESHADOW:
            parent = control.parentWidget()
            while parent is not None and not isinstance(parent, Card):
                parent = parent.parentWidget()
            if parent is not None:
                parent.update()
        elif kind in (QEvent.Type.Enter, QEvent.Type.Leave):
            control.update()
        return False

    def paint(self, control):
        painter = QPainter(control)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        kind = glass_kind(control)
        enabled = control.isEnabled()
        box = QRectF(control.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        paint_glass_pill(painter, box, kind, hover=control.underMouse(), down=control.isDown(), enabled=enabled,
                         focus=control.hasFocus() and control.focusPolicy() != Qt.FocusPolicy.NoFocus and bool(control.property("keyboardFocus")))
        ink = glass_tone(kind)[2] if enabled else QColor(PALETTE["disabled_text"])
        text = control.text() if not isinstance(control, QToolButton) or control.toolButtonStyle() != Qt.ToolButtonStyle.ToolButtonIconOnly else ""
        font = control.font()
        font.setBold(kind != "clear" or control.property("glass") == "plain")
        painter.setFont(font)
        metrics = painter.fontMetrics()
        icon = control.icon()
        size = control.iconSize() if not icon.isNull() else QSize(0, 0)
        gap = 6 if text and not icon.isNull() else 0
        width = size.width() + gap + metrics.horizontalAdvance(text)
        left = box.center().x() - width / 2 + (1 if control.isDown() else 0)
        middle = box.center().y() + (1 if control.isDown() else 0)
        if not icon.isNull():
            icon.paint(painter, round(left), round(middle - size.height() / 2), size.width(), size.height(), Qt.AlignmentFlag.AlignCenter,
                       QIcon.Mode.Normal if enabled else QIcon.Mode.Disabled)
        if text:
            area = QRectF(left + size.width() + gap, box.top(), metrics.horizontalAdvance(text) + 2, box.height())
            area.moveTop(area.top() + (1 if control.isDown() else 0))
            if kind != "clear" and enabled and ink.lightness() > 200:
                # A white label on coloured glass gets a soft edge of the glass's own colour.
                edge = QColor(glass_tone(kind)[0]).darker(170)
                edge.setAlpha(150)
                painter.setPen(edge)
                painter.drawText(area.translated(0, 1), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
            painter.setPen(ink)
            painter.drawText(area, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.end()


class Card(QFrame):
    """A raised white surface on the window background: the middle layer of the interface.

    The soft shadow is painted here rather than with a graphics effect, which
    would redraw every editor inside the card through an off-screen image.
    """
    EDGE = 6
    GLASS_CORNER = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("card")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        area = QRectF(self.rect()).adjusted(self.EDGE, self.EDGE - 2, -self.EDGE, -self.EDGE)
        red, green, blue = (int(value) for value in PALETTE["shadow"].split(","))
        if PALETTE.get("style") == "glass":
            self.paint_glass(painter, area, self.GLASS_CORNER)   # Its shadow is painted on the wall by the backdrop.
            painter.end()
            return
        for spread, alpha in ((6, 5), (4, 8), (2, 12), (1, 16)):
            painter.setBrush(QColor(red, green, blue, min(255, int(alpha * float(PALETTE["shadow_strength"])))))
            painter.drawRoundedRect(area.adjusted(-spread, -spread + 2, spread, spread + 2), 12 + spread, 12 + spread)
        painter.setPen(QPen(QColor(PALETTE["border"]), 1))
        surface = QColor(PALETTE["surface"])
        surface.setAlpha(CARD_ALPHA)
        painter.setBrush(surface)
        painter.drawRoundedRect(area, 12, 12)
        painter.end()

    def paint_glass(self, painter, area, corner):
        """A thick slab of clear glass: the softened background, the glass colour, light on the edges."""
        shape = QPainterPath()
        shape.addRoundedRect(area, corner, corner)
        painter.setClipPath(shape)
        backdrop = getattr(self.window(), "backdrop", None)
        if backdrop is not None and backdrop.has_image() and backdrop.isAncestorOf(self):
            origin = self.mapTo(backdrop, QPoint(0, 0))
            painter.drawPixmap(QPointF(-origin.x(), -origin.y()), backdrop.frosted())
            backing = QColor(PALETTE["window"])
            backing.setAlpha(int(PALETTE["glass_wash"]))
            painter.fillPath(shape, backing)
        else:
            painter.fillPath(shape, QColor(PALETTE["window"]))
        tint = QColor(PALETTE["glass_tint"])
        tint.setAlpha(CARD_ALPHA)
        painter.fillPath(shape, tint)
        # Light falls from the top left and fades across the pane.
        sheen = QLinearGradient(area.topLeft(), area.bottomRight())
        for position, alpha in ((0.0, 80), (0.35, 12), (1.0, 0)):
            sheen.setColorAt(position, QColor(255, 255, 255, alpha))
        painter.fillPath(shape, sheen)
        # The wells and the reply pane rest on the glass and cast a soft shadow down and to the right.
        red, green, blue = (int(value) for value in PALETTE["shadow"].split(","))
        strength = float(PALETTE["shadow_strength"])
        painter.setPen(Qt.PenStyle.NoPen)
        for well in self.findChildren(QPlainTextEdit):
            if not well.isVisible():
                continue
            box = QRectF(well.mapTo(self, QPoint(0, 0)), well.size())
            radius = 24 if well.objectName() == "terminal" else 20
            keep = QPainterPath()
            keep.addRoundedRect(box, radius, radius)
            for spread, alpha in ((12, 5), (8, 8), (4, 11), (1, 14)):
                shadow = QPainterPath()
                shadow.addRoundedRect(box.adjusted(-spread + 5, -spread + 9, spread + 5, spread + 9), radius + spread, radius + spread)
                painter.fillPath(shadow.subtracted(keep), QColor(red, green, blue, min(255, int(alpha * strength))))
        # The glass buttons float above the pane: each casts its own shadow onto it.
        for control in self.findChildren(QPushButton) + self.findChildren(QToolButton):
            if control.isVisible() and control.property("glassPaint") and control.isEnabled():
                paint_glass_shadow(painter, QRectF(control.mapTo(self, QPoint(0, 0)), control.size()), glass_kind(control),
                                   lowered=control.isDown())
        painter.setClipping(False)
        # The edge of the slab: a bright outer rim, and the inner face of the glass a few pixels in.
        painter.setBrush(Qt.BrushStyle.NoBrush)
        rim = QLinearGradient(area.topLeft(), area.bottomRight())
        rim.setColorAt(0, QColor(255, 255, 255, 250))
        rim.setColorAt(0.5, QColor(255, 255, 255, 150))
        rim.setColorAt(1, QColor(255, 255, 255, 225))
        painter.setPen(QPen(rim, 2.2))
        painter.drawRoundedRect(area.adjusted(1.1, 1.1, -1.1, -1.1), corner, corner)
        inner = QLinearGradient(area.topLeft(), area.bottomRight())
        inner.setColorAt(0, QColor(255, 255, 255, 110))
        inner.setColorAt(0.6, QColor(255, 255, 255, 30))
        inner.setColorAt(1, QColor(red, green, blue, 40))
        painter.setPen(QPen(inner, 1.2))
        painter.drawRoundedRect(area.adjusted(6, 6, -6, -6), corner - 5, corner - 5)

    def notify_backdrop(self):
        if PALETTE.get("style") == "glass":
            self.update()   # The glass shows the part of the background that is now behind it,
            backdrop = getattr(self.window(), "backdrop", None)
            if backdrop is not None:
                backdrop.update()   # and its shadow on the wall moves with it.

    def moveEvent(self, event):
        super().moveEvent(event)
        self.notify_backdrop()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.notify_backdrop()


class Backdrop(QWidget):
    """The bottom layer of the window: the theme's or the user's own picture, scaled to cover it."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("backdrop")
        self.path, self.vector, self.picture, self.fitted, self.frost = None, None, QImage(), QPixmap(), QPixmap()

    def set_image(self, path):
        self.path, self.vector, self.picture, self.fitted, self.frost = path, None, QImage(), QPixmap(), QPixmap()
        if path is not None and path.suffix.lower() == ".svg":
            renderer = QSvgRenderer(str(path))
            self.vector = renderer if renderer.isValid() and not renderer.defaultSize().isEmpty() else None
        elif path is not None:
            reader = QImageReader(str(path))
            reader.setAutoTransform(True)
            size = reader.size()
            if size.isValid() and max(size.width(), size.height()) > BACKGROUND_EDGE:
                reader.setScaledSize(size.scaled(BACKGROUND_EDGE, BACKGROUND_EDGE, Qt.AspectRatioMode.KeepAspectRatio))
            self.picture = reader.read()
        self.update()

    def has_image(self):
        return self.vector is not None or not self.picture.isNull()

    def frosted(self):
        """The picture as seen through frosted glass, prepared once per window size."""
        self.fit()
        if self.frost.size() != self.fitted.size():
            size = self.fitted.size()
            small = self.fitted.scaled(max(1, size.width() // 10), max(1, size.height() // 10),
                                       Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.frost = small.scaled(size, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.frost.setDevicePixelRatio(self.fitted.devicePixelRatio())
        return self.frost

    def paintEvent(self, event):
        if self.width() < 1 or self.height() < 1 or not (self.has_image() or PALETTE.get("style") == "glass"):
            return
        painter = QPainter(self)
        if self.has_image():
            self.fit()
            painter.drawPixmap(0, 0, self.fitted)
        if PALETTE.get("style") == "glass":
            self.paint_slab_shadows(painter)
        painter.end()

    def paint_slab_shadows(self, painter):
        """The glass slabs stand off the wall: each casts a wide soft shadow down and to the right."""
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        red, green, blue = (int(value) for value in PALETTE["shadow"].split(","))
        strength = float(PALETTE["shadow_strength"])
        for card in self.findChildren(Card):
            if not card.isVisible():
                continue
            area = QRectF(card.mapTo(self, QPoint(0, 0)), card.size()).adjusted(card.EDGE, card.EDGE - 2, -card.EDGE, -card.EDGE)
            for spread, alpha in ((26, 3), (20, 5), (14, 8), (8, 11), (3, 13)):
                painter.setBrush(QColor(red, green, blue, min(255, int(alpha * strength))))
                painter.drawRoundedRect(area.adjusted(-spread + 13, -spread + 20, spread + 13, spread + 20),
                                        card.GLASS_CORNER + spread, card.GLASS_CORNER + spread)

    def fit(self):
        ratio = self.devicePixelRatioF()
        wanted = QSize(round(max(1, self.width()) * ratio), round(max(1, self.height()) * ratio))
        if self.fitted.size() != wanted:
            # Scale once per window size, not on every repaint.
            source = self.vector.defaultSize() if self.vector is not None else self.picture.size()
            cover = source.scaled(wanted, Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            self.fitted = QPixmap(wanted)
            self.fitted.fill(QColor(PALETTE["window"]))
            painter = QPainter(self.fitted)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            target = QRectF((wanted.width() - cover.width()) / 2, (wanted.height() - cover.height()) / 2, cover.width(), cover.height())
            if self.vector is not None:
                self.vector.render(painter, target)
            else:
                painter.drawImage(target, self.picture)
            painter.end()
            self.fitted.setDevicePixelRatio(ratio)
            self.frost = QPixmap()


class Signals(QObject):
    done = Signal(object)
    failed = Signal(str)


class PromptEdit(QPlainTextEdit):
    files_added = Signal(list)
    image_added = Signal(object)

    def canInsertFromMimeData(self, source):
        return source.hasUrls() or source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        if self.isReadOnly():
            return
        if source.hasUrls():
            paths = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
            if paths:
                self.files_added.emit(paths)
                return
        if source.hasImage():
            value = source.imageData()
            image = value.toImage() if isinstance(value, QPixmap) else QImage(value)
            if not image.isNull():
                self.image_added.emit(image)
                return
        super().insertFromMimeData(source)


class VoiceRecorder(QObject):
    """Microphone capture through Qt. Audio stays in memory until it is transcribed on this PC."""
    full = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        from PySide6.QtMultimedia import QAudioFormat, QAudioSource, QMediaDevices
        device = QMediaDevices.defaultAudioInput()
        if device.isNull():
            raise BridgeError("未找到麦克风。请连接麦克风，并在 Windows 声音设置中启用。")
        wanted = QAudioFormat()
        wanted.setSampleRate(voice.RATE)
        wanted.setChannelCount(1)
        wanted.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        self.format = wanted if device.isFormatSupported(wanted) else device.preferredFormat()
        kinds = {QAudioFormat.SampleFormat.UInt8: "u8", QAudioFormat.SampleFormat.Int16: "s16",
                 QAudioFormat.SampleFormat.Int32: "s32", QAudioFormat.SampleFormat.Float: "f32"}
        self.kind = kinds.get(self.format.sampleFormat())
        if self.kind is None or self.format.bytesPerFrame() <= 0:
            raise BridgeError("麦克风的录音格式暂不支持，请在系统声音设置中改用常见格式。")
        self.audio = QAudioSource(device, self.format, self)
        self.stream = None
        self.data = bytearray()
        self.limit = voice.MAX_SECONDS * self.format.sampleRate() * self.format.bytesPerFrame()

    def start(self):
        self.stream = self.audio.start()
        if self.stream is None or self.audio.error().name != "NoError":
            raise BridgeError("麦克风无法打开。请检查 Windows 隐私设置是否允许桌面应用使用麦克风。")
        self.stream.readyRead.connect(self.read)

    def read(self):
        if self.stream is not None:
            self.data += bytes(self.stream.readAll().data())
            if len(self.data) >= self.limit:
                self.full.emit()

    def seconds(self):
        return len(self.data) / (self.format.sampleRate() * self.format.bytesPerFrame())

    def stop(self):
        self.read()
        self.audio.stop()
        self.stream = None
        return bytes(self.data[:self.limit]), self.format.sampleRate(), self.format.channelCount(), self.kind


class Job(QRunnable):
    def __init__(self, work):
        super().__init__()
        self.work = work
        self.signals = Signals()

    def run(self):
        try:
            result = self.work()
        except Exception as exc:
            message = str(exc) if isinstance(exc, BridgeError) else f"操作失败（{type(exc).__name__}）。请检查配置。"
            self.hint = getattr(exc, "hint", "") if isinstance(exc, BridgeError) else ""
            self.signals.failed.emit(message)
        else:
            self.signals.done.emit(result)


class ModelSelector(QComboBox):
    """Keep the editable native list while making its dropdown affordance visible."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("modelSelector")
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setMaxVisibleItems(12)
        self.setAccessibleName("翻译模型")
        self.setToolTip("点击右侧箭头选择已读取的模型，也可直接输入模型名。")

    def paintEvent(self, event):
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                            QStyle.SubControl.SC_ComboBoxArrow, self)
        center = arrow.center()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(PALETTE["accent_text"] if self.isEnabled() else PALETTE["disabled_text"]), 2,
                            Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawLine(center.x() - 5, center.y() - 2, center.x(), center.y() + 3)
        painter.drawLine(center.x(), center.y() + 3, center.x() + 5, center.y() - 2)
        painter.end()


class Settings(QDialog):
    def __init__(self, parent, section="api"):
        super().__init__(parent)
        self.setWindowTitle("Claude Bridge 设置")
        self.resize(760, 815)
        self.config = json.loads(json.dumps(parent.config))
        self.active = self.config["provider"]
        self.keys = {}
        self.jobs = []
        self.active_dialog = True
        self.finished.connect(self.deactivate)
        layout = QVBoxLayout(self)
        tabs = self.tabs = QTabWidget()
        layout.addWidget(tabs)
        api = QWidget()
        form = QFormLayout(api)
        form.setSpacing(14)
        self.provider = QComboBox()
        for pid, profile in self.config["profiles"].items():
            self.provider.addItem(profile.get("label", pid), pid)
        self.provider.setCurrentIndex(self.provider.findData(self.active))
        self.profile_name = QLineEdit()
        self.template = QComboBox()
        self.template.addItems(PRESETS)
        self.base = QLineEdit()
        self.protocol = QComboBox()
        self.protocol.addItem("Chat Completions", "chat")
        self.protocol.addItem("Responses（OpenAI）", "responses")
        self.codex_path = QLineEdit()
        self.codex_path.setPlaceholderText("留空自动查找本机 Codex CLI")
        self.model = ModelSelector()
        self.reasoning = ModelSelector()
        self.reasoning.setEditable(False)
        self.reasoning.setAccessibleName("翻译推理强度")
        self.reasoning.setToolTip("只影响 Bridge 的指令与回复翻译。普通翻译推荐 Low。")
        self.reasoning_preferred = ""
        self.reasoning_note = label("", "muted", True)
        self.key = QLineEdit()
        self.key.setEchoMode(QLineEdit.EchoMode.Password)
        self.key.setPlaceholderText("填写 API Key，或留空使用环境变量")
        self.key_env = QLineEdit()
        self.key_env.setPlaceholderText("例如 OPENAI_API_KEY")
        form.addRow("已保存的连接", self.provider)
        profile_actions = QHBoxLayout()
        for title, callback in [("新增连接", lambda: self.add_profile(False)), ("复制连接", lambda: self.add_profile(True)),
                                ("删除连接", self.remove_profile)]:
            profile_actions.addWidget(button(title, callback))
        form.addRow("", profile_actions)
        form.addRow("连接名称", self.profile_name)
        form.addRow("服务类型", self.template)
        form.addRow("Base URL", self.base)
        form.addRow("API 协议", self.protocol)
        form.addRow("模型名", self.model)
        form.addRow("推理强度", self.reasoning)
        form.addRow("", self.reasoning_note)
        form.addRow("API Key", self.key)
        self.reveal = QCheckBox("显示 Key")
        self.reveal.toggled.connect(lambda yes: self.key.setEchoMode(QLineEdit.EchoMode.Normal if yes else QLineEdit.EchoMode.Password))
        form.addRow("", self.reveal)
        form.addRow("Key 环境变量", self.key_env)
        form.addRow("Codex CLI 路径", self.codex_path)
        self.models_button = button("读取模型", self.fetch_models)
        self.auth_button = button("检查 Codex 登录", self.check_codex)
        model_actions = QHBoxLayout()
        model_actions.addWidget(self.models_button)
        model_actions.addWidget(self.auth_button)
        form.addRow("", model_actions)
        openai_actions = QHBoxLayout()
        self.openai_buttons = []
        for title, url in [("OpenAI 额度账单", "https://platform.openai.com/settings/organization/billing/overview"),
                           ("API Key 管理", "https://platform.openai.com/api-keys"),
                           ("赠送额度说明", "https://developers.openai.com/api/docs/guides/chatgpt-api-credits")]:
            b = button(title, lambda checked=False, url=url: QDesktopServices.openUrl(QUrl(url)))
            self.openai_buttons.append(b)
            openai_actions.addWidget(b)
        form.addRow("", openai_actions)
        self.info = label("Key 使用 Windows 账户加密后保存在本机。API 仅用于翻译，Claude 使用 Ubuntu 上现有的登录与模型设置。", "muted", True)
        form.addRow(self.info)
        api_scroll = QScrollArea()
        api_scroll.setWidgetResizable(True)
        api_scroll.setFrameShape(QFrame.Shape.NoFrame)
        api_scroll.setWidget(api)
        tabs.addTab(api_scroll, "API / Codex 连接")
        ssh = QWidget()
        remote_form = QFormLayout(ssh)
        remote_form.setSpacing(14)
        self.remote_fields = {}
        for key, title in [("host", "SSH 别名 / user@host"), ("cwd", "Ubuntu 附件保存目录"),
                           ("desktop_bin", "Claude 桌面客户端启动路径")]:
            field = QLineEdit(self.config["ssh"].get(key, ""))
            self.remote_fields[key] = field
            remote_form.addRow(title, field)
        remote_form.addRow(label("发送到 Ubuntu 当前打开的 Claude 桌面对话，沿用客户端里的账户和模型。端口、私钥等沿用 Windows 的 ~/.ssh/config。", "muted", True))
        self.windows_host = QLineEdit(self.config.get("windows", {}).get("host", ""))
        self.windows_host.setPlaceholderText("可选，例如 office-pc；留空则不使用 Windows 远程桌面")
        self.windows_host.setAccessibleName("Windows 主机 SSH 别名")
        remote_form.addRow("Windows 主机 SSH 别名", self.windows_host)
        remote_form.addRow(label("可选的第二台主机：一台开启了 OpenSSH 服务器的远程 Windows 电脑。保存后用「小工具 → 配置 Windows 主机」安装桌面助手，"
                                 "即可像 Ubuntu 桌面一样在网页里查看和操作它的当前桌面。Bridge 不会向它发送 Claude 指令。", "muted", True))
        remote_form.addRow(label("首次使用：保存设置 → 配置 Ubuntu → 打开客户端。请在 Ubuntu 完成登录；发送前让目标对话保持空白输入框。", "muted", True))
        tabs.addTab(ssh, "Ubuntu / SSH")
        from mobile_devices import DevicePanel
        self.devices = DevicePanel(DATA_DIR, self)
        tabs.addTab(self.devices, "手机 / iPad 配对")
        voice_tab = QWidget()
        voice_form = QFormLayout(voice_tab)
        voice_form.setSpacing(14)
        saved_voice = self.config.get("voice", {})
        self.voice_fields = {}
        for key, title, caption, pattern in [
                ("binary", "识别程序", "选择 whisper.cpp 的 whisper-cli 可执行文件", "程序 (*.exe);;所有文件 (*)"),
                ("model", "模型文件", "选择 ggml 模型文件", "模型 (*.bin);;所有文件 (*)")]:
            field = QLineEdit(saved_voice.get(key, ""))
            field.setPlaceholderText("留空时自动查找数据目录下的 voice 文件夹")
            field.setAccessibleName("语音" + title)
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(button("浏览…", lambda checked=False, f=field, c=caption, p=pattern: self.browse_voice(f, c, p)))
            self.voice_fields[key] = field
            voice_form.addRow(title, row)
        self.voice_language = QComboBox()
        self.voice_language.setAccessibleName("语音识别语言")
        for code, title in voice.LANGUAGES.items():
            self.voice_language.addItem(title, code)
        self.voice_language.setCurrentIndex(max(0, self.voice_language.findData(saved_voice.get("language", "zh"))))
        voice_form.addRow("识别语言", self.voice_language)
        voice_form.addRow(label("语音在本机离线识别，录音和文字都不会发送到任何服务，也不占用翻译额度。", "muted", True))
        voice_form.addRow(label("需要自行准备 whisper.cpp 的 whisper-cli 程序和一个 ggml 模型（例如 ggml-small.bin，中文建议 small 或更大）。"
                                "也可以把两者直接放进数据目录下的 voice 文件夹，路径留空即可。模型越大越准，也越慢。", "muted", True))
        voice_form.addRow(label("手机 / iPad 网页的语音输入使用同一套本机程序；修改后请重启手机后台。", "muted", True))
        tabs.addTab(voice_tab, "语音输入")
        look = QWidget()
        look_form = QFormLayout(look)
        look_form.setSpacing(14)
        saved_theme = theme.settings(self.config.get("theme"))
        self.theme_mode = QComboBox()
        self.theme_mode.setAccessibleName("界面模式")
        for mode, title in theme.MODES.items():
            self.theme_mode.addItem(title, mode)
        self.theme_mode.setCurrentIndex(max(0, self.theme_mode.findData(saved_theme["mode"])))
        self.packs, pack_problems = themepacks.discover()
        self.theme_pack = QComboBox()
        self.theme_pack.setAccessibleName("主题包")
        self.fill_packs(saved_theme["pack"])
        pack_row = QHBoxLayout()
        pack_row.addWidget(self.theme_pack, 1)
        pack_row.addWidget(button("导入主题包…", self.import_pack))
        pack_row.addWidget(button("打开主题文件夹", self.open_pack_folder))
        look_form.addRow("主题包", pack_row)
        self.pack_note = label("；".join(pack_problems[:3]), "muted", True)
        look_form.addRow("", self.pack_note)
        look_form.addRow("界面模式", self.theme_mode)
        self.theme_accent = saved_theme["accent"]
        swatches = QHBoxLayout()
        swatches.setSpacing(8)
        self.accent_buttons = {}
        for title, colour in theme.ACCENTS.items():
            swatch = QPushButton()
            swatch.setObjectName("swatch")
            swatch.setToolTip(f"{title} {colour}")
            swatch.setAccessibleName("主题色 " + title)
            swatch.setStyleSheet(f"background: {colour}; border: 1px solid {colour};")
            swatch.clicked.connect(lambda checked=False, colour=colour: self.choose_accent(colour))
            self.accent_buttons[colour] = swatch
            swatches.addWidget(swatch)
        swatches.addWidget(button("自定义颜色…", self.pick_accent))
        swatches.addStretch()
        look_form.addRow("主题色", swatches)
        self.accent_label = label("", "muted")
        look_form.addRow("", self.accent_label)
        self.background_choice = QComboBox()
        self.background_choice.setAccessibleName("背景图片")
        for value, title in theme.BACKGROUNDS.items():
            self.background_choice.addItem(title, value)
        self.background_choice.setCurrentIndex(max(0, self.background_choice.findData(saved_theme["background"])))
        self.background_file = saved_theme["background_file"]
        background_row = QHBoxLayout()
        background_row.addWidget(self.background_choice, 1)
        background_row.addWidget(button("选择图片…", self.pick_background))
        look_form.addRow("背景图片", background_row)
        self.background_note = label("", "muted", True)
        look_form.addRow("", self.background_note)
        self.card_opacity = QSlider(Qt.Orientation.Horizontal)
        self.card_opacity.setAccessibleName("卡片不透明度")
        self.card_opacity.setRange(10, 100)
        self.card_opacity.setValue(saved_theme["card_opacity"])
        self.card_opacity_label = label("", "muted")
        self.card_opacity.valueChanged.connect(lambda value: self.card_opacity_label.setText(f"{value}%"))
        self.card_opacity_label.setText(f"{self.card_opacity.value()}%")
        opacity_row = QHBoxLayout()
        opacity_row.addWidget(self.card_opacity, 1)
        opacity_row.addWidget(self.card_opacity_label)
        look_form.addRow("卡片不透明度", opacity_row)
        self.glass_tint = saved_theme["glass_tint"]
        self.glass_swatch = QPushButton()
        self.glass_swatch.setObjectName("swatch")
        self.glass_swatch.setAccessibleName("玻璃颜色")
        self.glass_swatch.clicked.connect(self.pick_glass)
        self.glass_pick = button("选择玻璃颜色…", self.pick_glass)
        self.glass_reset = button("用主题自带的颜色", lambda: self.choose_glass(""))
        glass_row = QHBoxLayout()
        glass_row.setSpacing(8)
        for widget in (self.glass_swatch, self.glass_pick, self.glass_reset):
            glass_row.addWidget(widget)
        glass_row.addStretch()
        look_form.addRow("玻璃颜色", glass_row)
        self.glass_note = label("", "muted", True)
        look_form.addRow("", self.glass_note)
        look_form.addRow("", button("恢复默认外观", self.reset_look))
        look_form.addRow(label("默认是浅色界面，菜单为白色。主题包会一起更换配色、图标、背景、窗口图标和提示音；"
                               "把新的主题包放进主题文件夹或用「导入主题包」即可使用，不需要更新程序。"
                               "背景图片可以用主题自带的，也可以选自己的图片；调低卡片不透明度会让背景透出来。"
                               "任务栏的黄色新回复图标不随主题变化。保存设置后立即生效。", "muted", True))
        look_form.addRow(label("手机 / iPad 网页在各自的浏览器里单独选择外观。", "muted", True))
        tabs.addTab(look, "外观")
        self.choose_accent(self.theme_accent)
        self.theme_pack.currentIndexChanged.connect(lambda _index: self.pack_chosen())
        self.background_choice.currentIndexChanged.connect(lambda _index: self.refresh_look())
        self.refresh_look()

        sound_tab = QWidget()
        sound_form = QFormLayout(sound_tab)
        sound_form.setSpacing(14)
        saved_sound = notify.settings(self.config.get("sound"))
        self.sound_enabled = QCheckBox("读到新回复、或 Claude 等待你选择时播放提示音")
        self.sound_enabled.setChecked(bool(self.config.get("reply_sound", True)))
        sound_form.addRow("新消息提示音", self.sound_enabled)
        self.sound_choice = QComboBox()
        self.sound_choice.setAccessibleName("提示音来源")
        for value, title in notify.CHOICES.items():
            self.sound_choice.addItem(title, value)
        self.sound_choice.setCurrentIndex(max(0, self.sound_choice.findData(saved_sound["choice"])))
        self.sound_name = saved_sound["name"]
        self.sound_pending = None
        sound_row = QHBoxLayout()
        sound_row.addWidget(self.sound_choice, 1)
        sound_row.addWidget(button("导入声音文件…", self.import_sound))
        sound_form.addRow("声音", sound_row)
        self.sound_note = label("", "muted", True)
        sound_form.addRow("", self.sound_note)
        self.sound_volume = QSlider(Qt.Orientation.Horizontal)
        self.sound_volume.setAccessibleName("提示音音量")
        self.sound_volume.setRange(10, 100)
        self.sound_volume.setValue(saved_sound["volume"])
        self.sound_volume_label = label(f"{saved_sound['volume']}%", "muted")
        self.sound_volume.valueChanged.connect(lambda value: self.sound_volume_label.setText(f"{value}%"))
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.sound_volume, 1)
        volume_row.addWidget(self.sound_volume_label)
        sound_form.addRow("音量", volume_row)
        sound_form.addRow("", button("试听", self.preview_sound))
        sound_form.addRow(label("默认提示音是程序自带的两声短音。「跟随主题」使用当前主题包的提示音。"
                                "自定义声音可导入 WAV 文件；电脑上有 ffmpeg 时也可以导入 MP3、M4A、OGG、FLAC。"
                                f"超过 {notify.MAX_SECONDS} 秒的部分会被截去，原文件不会被改动。"
                                "回复区的「提示音」勾选框是同一个开关。", "muted", True))
        tabs.addTab(sound_tab, "提示音")
        self.sound_choice.currentIndexChanged.connect(lambda _index: self.refresh_sound_note())
        self.refresh_sound_note()
        tabs.setCurrentIndex({"api": 0, "ssh": 1, "devices": 2, "voice": 3, "appearance": 4, "sound": 5}.get(section, 0))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("保存设置")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.load_profile()
        self.provider.currentIndexChanged.connect(self.switch)
        self.template.currentTextChanged.connect(self.template_changed)
        self.model.currentTextChanged.connect(lambda _text: self.refresh_reasoning())
        self.base.textChanged.connect(lambda _text: self.refresh_reasoning())
        self.protocol.currentIndexChanged.connect(lambda _index: self.refresh_reasoning())

    def deactivate(self, _result):
        self.active_dialog = False

    def choose_accent(self, colour):
        self.theme_accent = theme.settings({"accent": colour})["accent"]
        named = {value: title for title, value in theme.ACCENTS.items()}
        self.accent_label.setText(f"当前主题色：{named.get(self.theme_accent, '自定义')} {self.theme_accent}")

    def fill_packs(self, selected):
        blocker = QSignalBlocker(self.theme_pack)
        self.theme_pack.clear()
        self.theme_pack.addItem("基础主题（自选模式和主题色）", "")
        for identifier, pack in sorted(self.packs.items(), key=lambda item: (not item[1]["builtin"], item[1]["name"])):
            self.theme_pack.addItem(pack["name"] + ("" if pack["builtin"] else "（已导入）"), identifier)
            self.theme_pack.setItemData(self.theme_pack.count() - 1, pack["description"], Qt.ItemDataRole.ToolTipRole)
        self.theme_pack.setCurrentIndex(max(0, self.theme_pack.findData(selected)))
        del blocker

    def selected_pack(self):
        return self.packs.get(self.theme_pack.currentData())

    def pack_chosen(self):
        pack = self.selected_pack()
        if pack is not None and pack["style"] == "glass":
            # Start from the see-through amount the theme was drawn for; the slider still changes it.
            self.card_opacity.setValue(pack["glass"]["opacity"])
        self.refresh_look()

    def choose_glass(self, colour):
        self.glass_tint = theme.settings({"glass_tint": colour})["glass_tint"]
        self.refresh_look()

    def pick_glass(self):
        from PySide6.QtWidgets import QColorDialog
        pack = self.selected_pack()
        current = self.glass_tint or (pack["glass"]["tint"] if pack else "#FFFFFF")
        colour = QColorDialog.getColor(QColor(current), self, "选择玻璃里面的颜色")
        if colour.isValid():
            self.choose_glass(colour.name())

    def refresh_look(self):
        """A theme pack brings its own mode and colour; say what each background choice will show."""
        pack = self.selected_pack()
        glass = pack is not None and pack["style"] == "glass"
        for widget in (self.glass_swatch, self.glass_pick, self.glass_reset):
            widget.setEnabled(glass)
        shown = (self.glass_tint or pack["glass"]["tint"]) if glass else PALETTE["disabled_bg"]
        self.glass_swatch.setStyleSheet(f"background: {shown}; border: 1px solid {PALETTE['border_strong']};")
        self.glass_note.setText(
            "只有玻璃风格的主题包（如「液态玻璃」）可以换玻璃颜色。" if not glass else
            f"玻璃里面的颜色：{self.glass_tint}（自选）。深色会让文字自动变浅。「卡片不透明度」决定颜色有多浓。" if self.glass_tint else
            f"玻璃里面的颜色：{pack['glass']['tint']}（主题自带）。可以换成任意颜色；「卡片不透明度」决定颜色有多浓。")
        self.theme_mode.setEnabled(pack is None)
        for swatch in self.accent_buttons.values():
            swatch.setEnabled(pack is None)
        if pack is not None:
            self.accent_label.setText(f"由主题包「{pack['name']}」决定模式和主题色。")
        else:
            self.choose_accent(self.theme_accent)
        choice = self.background_choice.currentData()
        custom = self.background_file and (DATA_DIR / "backgrounds" / self.background_file).is_file()
        self.background_note.setText(
            ("已选择自己的图片。" if custom else "还没有选择图片，请点「选择图片…」。") if choice == "custom" else
            "不显示背景图片。" if choice == "none" else
            f"使用主题包「{pack['name']}」自带的背景。" if pack is not None and pack["background"] else
            "当前主题没有背景图片。可以改用「自定义图片」。")

    def import_pack(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入主题包", "", "主题包 (*.zip)")
        if not path:
            return
        try:
            identifier = themepacks.import_zip(path)
        except BridgeError as exc:
            QMessageBox.warning(self, "主题包未导入", str(exc))
            return
        self.packs, problems = themepacks.discover()
        self.fill_packs(identifier)
        self.pack_note.setText(f"已导入主题包「{self.packs[identifier]['name']}」。保存设置后生效。")
        self.refresh_look()

    def open_pack_folder(self):
        folder = themepacks.user_folder()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def pick_background(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择背景图片", "", BACKGROUND_IMAGES)
        if not path:
            return
        try:
            self.background_file = import_background(path)
        except BridgeError as exc:
            QMessageBox.warning(self, "背景图片未更换", str(exc))
            return
        self.background_choice.setCurrentIndex(self.background_choice.findData("custom"))
        self.refresh_look()

    def reset_look(self):
        self.theme_pack.setCurrentIndex(0)
        self.theme_mode.setCurrentIndex(0)
        self.background_choice.setCurrentIndex(self.background_choice.findData("theme"))
        self.card_opacity.setValue(theme.DEFAULT_CARD_OPACITY)
        self.glass_tint = ""
        self.choose_accent(theme.DEFAULT_ACCENT)
        self.refresh_look()

    def custom_sound(self):
        """The imported sound this dialog would save: one just imported, or the one already in use."""
        return self.sound_pending if self.sound_pending is not None else notify.custom_file()

    def refresh_sound_note(self):
        choice = self.sound_choice.currentData()
        pack = self.selected_pack()
        self.sound_note.setText(
            (f"自定义声音：{self.sound_name or '已导入'}" if self.custom_sound().is_file() else "还没有导入声音，请点「导入声音文件…」。")
            if choice == "custom" else
            ("使用主题包「%s」的提示音。" % pack["name"] if pack is not None and (pack["sound"] or pack["chime"])
             else "当前主题没有自带提示音，会播放默认提示音。") if choice == "theme" else
            "程序自带的两声短音。")

    def import_sound(self):
        path, _ = QFileDialog.getOpenFileName(self, "导入提示音", "", "声音文件 (*.wav *.mp3 *.m4a *.aac *.ogg *.opus *.flac *.wma)")
        if not path:
            return
        from media import tool
        pending = notify.custom_file().with_name("custom-new.wav")
        try:
            seconds = notify.import_sound(path, converter=tool("ffmpeg"), target=pending)
        except BridgeError as exc:
            QMessageBox.warning(self, "提示音未导入", str(exc))
            return
        self.sound_pending = pending
        self.sound_name = f"{Path(path).name}（{seconds:.1f} 秒）"
        self.sound_choice.setCurrentIndex(self.sound_choice.findData("custom"))
        self.refresh_sound_note()
        self.preview_sound()

    def sound_settings(self):
        return {"choice": self.sound_choice.currentData(), "volume": self.sound_volume.value(), "name": self.sound_name}

    def preview_sound(self):
        played = notify.play_chime(fallback=QApplication.beep, sound=self.sound_settings(), pack=self.selected_pack(),
                                   custom=self.custom_sound())
        if played != "file":
            self.sound_note.setText("这台电脑现在无法播放声音文件，已改用系统提示音。" if played else "这台电脑现在无法播放声音。")

    def pick_accent(self):
        from PySide6.QtWidgets import QColorDialog
        colour = QColorDialog.getColor(QColor(self.theme_accent), self, "选择主题色")
        if colour.isValid():
            self.choose_accent(colour.name())

    def browse_voice(self, field, caption, pattern):
        path, _ = QFileDialog.getOpenFileName(self, caption, field.text().strip(), pattern)
        if path:
            field.setText(path)

    def finish_job(self, job):
        if job in self.jobs:
            self.jobs.remove(job)
        return self.active_dialog

    def refill_profiles(self):
        with QSignalBlocker(self.provider):
            self.provider.clear()
            for pid, profile in self.config["profiles"].items():
                self.provider.addItem(profile.get("label", pid), pid)
            self.provider.setCurrentIndex(self.provider.findData(self.active))

    def add_profile(self, duplicate=False):
        self.collect_profile()
        original = self.config["profiles"][self.active]
        pid = "connection-" + uuid.uuid4().hex[:12]
        base_label = original["label"] + (" 副本" if duplicate else " 新连接")
        profile = json.loads(json.dumps(original)) if duplicate else make_profile(original["template"])
        existing = {p.get("label") for p in self.config["profiles"].values()}
        title, n = base_label, 2
        while title in existing:
            title, n = f"{base_label} {n}", n + 1
        profile["label"] = title
        self.config["profiles"][pid] = profile
        self.keys[pid] = self.keys.get(self.active, "") if duplicate else ""
        self.active = pid
        self.refill_profiles()
        self.load_profile()
        self.profile_name.setFocus()
        self.profile_name.selectAll()

    def remove_profile(self):
        if len(self.config["profiles"]) <= 1:
            self.info.setText("请至少保留一个连接。")
            return
        title = self.config["profiles"][self.active].get("label", self.active)
        if QMessageBox.question(self, "删除连接", f"删除“{title}”的本机配置？其他连接和原始 Key 来源文件会保留。") != QMessageBox.StandardButton.Yes:
            return
        del self.config["profiles"][self.active]
        self.keys.pop(self.active, None)
        self.active = next(iter(self.config["profiles"]))
        self.refill_profiles()
        self.load_profile()

    def template_changed(self, template):
        name = self.profile_name.text().strip()
        self.config["profiles"][self.active] = make_profile(template, name)
        self.keys[self.active] = ""
        self.load_profile()

    def load_profile(self):
        self.model_profile_revision = getattr(self, "model_profile_revision", 0) + 1
        p = self.config["profiles"][self.active]
        self.profile_name.setText(p.get("label", self.active))
        with QSignalBlocker(self.template):
            self.template.setCurrentText(p.get("template", "自定义兼容 API"))
        self.base.setText(p.get("base_url", ""))
        self.protocol.setCurrentIndex(max(0, self.protocol.findData(p.get("protocol", "chat"))))
        self.codex_path.setText(p.get("codex_path", ""))
        with QSignalBlocker(self.model):
            self.model.clear()
            self.model.addItems(p.get("known_models", []))
            self.model.setCurrentText(p.get("model", ""))
        self.key_env.setText(p.get("key_env", ""))
        if self.active not in self.keys:
            try:
                self.keys[self.active] = unprotect_key(p.get("key_encrypted", ""))
            except BridgeError:
                self.keys[self.active] = ""
                self.info.setText("已保存的 Key 无法解密，请重新填写。")
        self.key.setText(self.keys[self.active])
        self.reveal.setChecked(False)
        codex = p.get("kind") == "codex"
        for field in [self.base, self.protocol, self.key, self.key_env, self.reveal]:
            field.setEnabled(not codex)
        self.codex_path.setEnabled(codex)
        self.auth_button.setEnabled(codex)
        self.models_button.setText("读取本机模型" if codex else "读取模型")
        self.model.setPlaceholderText("留空使用 Codex 默认模型" if codex else "填写模型名或读取模型")
        for b in self.openai_buttons:
            b.setVisible(p.get("template", "").startswith("OpenAI"))
        self.info.setText("使用本机 ChatGPT 登录的 Codex 额度进行翻译，无需 API Key。额度受账户当前限制；Ubuntu 上仍由 Claude 执行。" if codex else
                          "API Key 使用 Windows 账户加密后保存。可创建多组同一服务商连接。OpenAI 赠送和付费余额以平台组织账单为准。")
        try:
            selected_effort = effective_reasoning_effort(p)
        except BridgeError:
            selected_effort = p.get("reasoning_effort", "")
        self.refresh_reasoning(selected_effort)

    def refresh_reasoning(self, preferred=None):
        profile = {**self.config["profiles"][self.active], "model": self.model.currentText().strip(),
                   "base_url": self.base.text().strip(), "protocol": self.protocol.currentData()}
        if preferred is not None:
            self.reasoning_preferred = preferred
        elif self.reasoning.isEnabled() and self.reasoning.currentData() is not None:
            self.reasoning_preferred = self.reasoning.currentData()
        selected = self.reasoning_preferred
        options = reasoning_options(profile)
        titles = {"none": "关闭思考 · None", "minimal": "最少 · Minimal", "low": "低 · Low（翻译推荐）",
                  "medium": "中 · Medium", "high": "高 · High", "xhigh": "超高 · Extra high", "max": "最大 · Max"}
        with QSignalBlocker(self.reasoning):
            self.reasoning.clear()
            self.reasoning.addItem("自动（使用模型默认值）", "")
            for value in options:
                self.reasoning.addItem(titles.get(value, value), value)
            self.reasoning.setCurrentIndex(max(0, self.reasoning.findData(selected)))
        self.reasoning.setEnabled(bool(options))
        self.reasoning_note.setText(
            "普通翻译推荐 Low。Ultra 属于多代理模式，本工具保持单模型翻译。" if options and profile.get("kind") == "codex" else
            "普通翻译推荐 Low；复杂语义可提高档位。自动按服务商默认值执行。" if options else
            "此模型未提供可选推理档位，使用模型默认设置。")

    def collect_profile(self):
        p = self.config["profiles"][self.active]
        p.update(base_url=self.base.text().strip(), model=self.model.currentText().strip(), key_env=self.key_env.text().strip(),
                 label=self.profile_name.text().strip() or self.active, codex_path=self.codex_path.text().strip(),
                 protocol=self.protocol.currentData(),
                 reasoning_effort=self.reasoning.currentData() or "",
                 known_models=[self.model.itemText(i) for i in range(self.model.count())])
        self.keys[self.active] = self.key.text().strip()
        self.provider.setItemText(self.provider.findData(self.active), p["label"])

    def switch(self, index):
        name = self.provider.itemData(index)
        if not name or name == self.active:
            return
        self.collect_profile()
        self.active = name
        self.load_profile()

    def fetch_models(self):
        import hashlib

        self.collect_profile()
        p = dict(self.config["profiles"][self.active])
        key = self.key.text().strip() or os.environ.get(p["key_env"], "")

        def source_identity():
            profile = self.config["profiles"].get(self.active, {})
            key_env = self.key_env.text().strip()
            current_key = self.key.text().strip() or os.environ.get(key_env, "")
            return (self.active, profile.get("kind", "api"), self.template.currentText(),
                    self.base.text().strip(), self.protocol.currentData(), self.codex_path.text().strip(),
                    key_env, hashlib.sha256(current_key.encode()).digest())

        origin = source_identity()
        revision = self.model_profile_revision
        self.models_button.setEnabled(False)
        self.provider.setEnabled(False)
        self.info.setText("正在读取可用模型…")
        job = Job(lambda: (CodexTranslator(p) if p.get("kind") == "codex" else Translator(p, key)).models())
        self.jobs.append(job)

        def finish_read():
            if not self.finish_job(job):
                return False
            self.models_button.setEnabled(True)
            self.provider.setEnabled(True)
            if revision != self.model_profile_revision or origin != source_identity():
                self.info.setText("连接设置已变化，已忽略旧模型列表。请重新读取模型。")
                return False
            return True

        def finished(models):
            if not finish_read():
                return
            old = self.model.currentText()
            effort = self.reasoning.currentData()
            with QSignalBlocker(self.model):
                self.model.clear()
                self.model.addItems(models)
                self.model.setCurrentText(old or (models[0] if models and p.get("kind") != "codex" else ""))
            self.refresh_reasoning(effort)
            self.info.setText(f"读取到 {len(models)} 个模型，可选择或手工填写模型名。")
        def failed(message):
            if not finish_read():
                return
            self.info.setText(message)
        job.signals.done.connect(finished)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def check_codex(self):
        self.collect_profile()
        p = dict(self.config["profiles"][self.active])
        self.auth_button.setEnabled(False)
        self.info.setText("正在检查本机 Codex 登录…")
        job = Job(lambda: CodexTranslator(p).status())
        self.jobs.append(job)
        def finished(result):
            if not self.finish_job(job):
                return
            self.auth_button.setEnabled(True)
            self.info.setText(result["text"] + " 实际剩余额度以 Codex 为准。")
        def failed(message):
            if not self.finish_job(job):
                return
            self.auth_button.setEnabled(True)
            self.info.setText(message)
        job.signals.done.connect(finished)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def save(self):
        try:
            self.collect_profile()
            for name, key in self.keys.items():
                self.config["profiles"][name]["key_encrypted"] = protect_key(key)
            self.config["provider"] = self.active
            self.config["ssh"].update({k: f.text().strip() for k, f in self.remote_fields.items()})
            self.config["ssh"]["transport"] = "desktop"
            SSH(self.config["ssh"])
            self.config["voice"] = {**{k: f.text().strip() for k, f in self.voice_fields.items()},
                                    "language": self.voice_language.currentData()}
            if self.background_choice.currentData() == "custom" and not (
                    self.background_file and (DATA_DIR / "backgrounds" / self.background_file).is_file()):
                raise BridgeError("背景图片选了「自定义图片」，但还没有选择图片。请点「选择图片…」，或改用其他背景。")
            if self.sound_choice.currentData() == "custom" and not self.custom_sound().is_file():
                raise BridgeError("提示音选了「自定义声音」，但还没有导入声音。请点「导入声音文件…」，或改用其他提示音。")
            self.config["theme"] = {"mode": self.theme_mode.currentData(), "accent": self.theme_accent,
                                    "pack": self.theme_pack.currentData(), "background": self.background_choice.currentData(),
                                    "background_file": self.background_file, "card_opacity": self.card_opacity.value(),
                                    "glass_tint": self.glass_tint}
            self.config["sound"] = self.sound_settings()
            self.config["reply_sound"] = self.sound_enabled.isChecked()
            self.config["windows"] = {"host": self.windows_host.text().strip()}
            if self.config["windows"]["host"]:
                host_name(self.config["windows"]["host"])
            if self.sound_pending is not None and self.sound_pending.is_file():
                # A newly imported sound replaces the old one only now that the settings are being saved.
                os.replace(self.sound_pending, notify.custom_file())
                self.sound_pending = None
            save_config(self.config)
            sweep_backgrounds(self.config["theme"]["background_file"])
        except (BridgeError, OSError) as exc:
            QMessageBox.warning(self, "设置未保存", str(exc) if isinstance(exc, BridgeError) else "无法写入设置或提示音文件。")
            return
        self.accept()

    def reject(self):
        if self.sound_pending is not None:
            self.sound_pending.unlink(missing_ok=True)
        super().reject()


class ProjectPicker(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.bridge_window = parent
        self.target = dict(parent.config["ssh"])
        self.catalog = None
        self.jobs = []
        self.loading = False
        self.active_dialog = True
        self.finished.connect(self.deactivate)
        self.setWindowTitle("切换 Ubuntu Code 项目")
        self.resize(720, 570)
        layout = QVBoxLayout(self)
        layout.addWidget(label("选择项目后，直接显示该项目最近使用的会话。也可选择其他会话后点击“进入会话”。", "section", True))
        form = QFormLayout()
        self.project_combo = QComboBox()
        self.project_combo.setAccessibleName("Code 项目")
        self.project_combo.currentIndexChanged.connect(self.project_changed)
        form.addRow("项目", self.project_combo)
        layout.addLayout(form)
        self.session_list = QListWidget()
        self.session_list.setAccessibleName("Code 会话")
        self.session_list.currentItemChanged.connect(lambda *_: self.update_controls())
        layout.addWidget(self.session_list, 1)
        self.status = label("正在读取 Ubuntu 项目…", "muted", True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.refresh_button = button("刷新项目", self.refresh_catalog)
        self.switch_button = button("进入会话", self.switch_session, True)
        close_button = button("关闭", self.reject)
        actions.addWidget(self.refresh_button)
        actions.addStretch()
        actions.addWidget(self.switch_button)
        actions.addWidget(close_button)
        layout.addLayout(actions)
        self.update_controls()
        QTimer.singleShot(0, self.refresh_catalog)

    def deactivate(self, _result):
        self.active_dialog = False

    def update_controls(self):
        if not self.active_dialog:
            return
        enabled = not self.loading and not self.bridge_window.busy
        current_target = self.target == self.bridge_window.config["ssh"]
        self.refresh_button.setEnabled(enabled)
        self.project_combo.setEnabled(enabled and current_target and self.catalog is not None)
        self.session_list.setEnabled(enabled and current_target)
        selected = self.session_list.currentItem()
        session = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        self.switch_button.setEnabled(bool(enabled and current_target and session and session.get("selectable")
                                           and self.catalog and self.catalog.get("session_catalog_id")))
        if not current_target and not self.loading:
            self.status.setText("SSH 设置已变化，请刷新项目列表。")

    def read_job(self, message, work):
        if not self.active_dialog or self.loading or self.bridge_window.busy:
            return
        if self.target != self.bridge_window.config["ssh"]:
            self.update_controls()
            return
        self.loading = True
        self.status.setText(message)
        self.update_controls()
        job = Job(work)
        self.jobs.append(job)

        def done(result):
            if job in self.jobs:
                self.jobs.remove(job)
            self.loading = False
            if not self.active_dialog:
                return
            self.show_catalog(result)

        def failed(message):
            if job in self.jobs:
                self.jobs.remove(job)
            self.loading = False
            if not self.active_dialog:
                return
            self.status.setText(message)
            self.update_controls()

        job.signals.done.connect(done)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def refresh_catalog(self):
        if not self.active_dialog or self.loading or self.bridge_window.busy:
            return
        self.target = dict(self.bridge_window.config["ssh"])
        self.read_job("正在读取 Ubuntu 项目…", lambda: SSH(self.target).action("list_projects", timeout=60))

    def show_catalog(self, result):
        if not isinstance(result.get("projects"), list) or not result.get("context") or not result.get("catalog_id"):
            self.status.setText("项目列表未返回完整信息，请刷新后重试。")
            self.update_controls()
            return
        selected = result.get("selected_project_id", "") if result.get("scope") == "sessions" else ""
        self.catalog = result
        with QSignalBlocker(self.project_combo):
            self.project_combo.clear()
            self.project_combo.addItem("选择项目", "")
            for project in result["projects"]:
                title = project["title"] + ("（当前）" if project.get("active") else "")
                self.project_combo.addItem(title, project["id"])
                item = self.project_combo.model().item(self.project_combo.count() - 1)
                item.setEnabled(bool(project.get("selectable")))
                item.setToolTip(project.get("reason", ""))
            index = self.project_combo.findData(selected)
            self.project_combo.setCurrentIndex(index if index >= 0 else 0)
        self.fill_sessions()

    def selected_project(self):
        if self.catalog is None:
            return None
        selected = self.project_combo.currentData()
        matches = [project for project in self.catalog["projects"] if project["id"] == selected]
        return matches[0] if len(matches) == 1 else None

    def fill_sessions(self):
        self.session_list.clear()
        project = self.selected_project()
        if project is None:
            self.status.setText("请选择项目。勾选标记表示 Ubuntu 当前会话。")
        elif (self.catalog.get("scope") == "sessions" and project.get("sessions_loaded") is True
              and self.catalog.get("selected_project_id") == project["id"]):
            sessions = project.get("sessions", [])
            for session in sessions:
                item = QListWidgetItem(session["title"] + ("（当前）" if session.get("active") else ""))
                item.setData(Qt.ItemDataRole.UserRole, session)
                item.setCheckState(Qt.CheckState.Checked if session.get("active") else Qt.CheckState.Unchecked)
                item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled if session.get("selectable") else Qt.ItemFlag.NoItemFlags)
                item.setToolTip(session.get("reason", ""))
                self.session_list.addItem(item)
            self.status.setText("最近会话已打开，回复显示在主窗口。可选择其他会话后点击“进入会话”。" if sessions else
                                "这个项目暂无可见会话。请在 Ubuntu 创建会话后刷新。")
        else:
            self.status.setText("请选择项目以读取它的会话。")
        self.session_list.setCurrentRow(-1)
        self.session_list.clearSelection()
        self.update_controls()

    def project_changed(self, _index):
        if not self.active_dialog or self.loading or self.bridge_window.busy:
            return
        if self.target != self.bridge_window.config["ssh"]:
            self.update_controls()
            return
        project = self.selected_project()
        self.session_list.clear()
        if project and project.get("selectable"):
            self.navigate("open_project", self.selection_payload(project["id"]), close=False)
        else:
            self.fill_sessions()

    def selection_payload(self, project_id, session_id=""):
        payload = {"context": self.catalog["context"], "catalog_id": self.catalog["catalog_id"], "project_id": project_id}
        if session_id:
            payload.update(session_id=session_id, session_catalog_id=self.catalog.get("session_catalog_id", ""))
        return payload

    def switch_session(self):
        if not self.active_dialog or self.loading or self.bridge_window.busy:
            return
        if self.target != self.bridge_window.config["ssh"]:
            self.update_controls()
            return
        project = self.selected_project()
        selected = self.session_list.currentItem()
        session = selected.data(Qt.ItemDataRole.UserRole) if selected else None
        if project is None or not project.get("selectable") or not session or not session.get("selectable"):
            return
        if not self.catalog.get("session_catalog_id") or self.catalog.get("selected_project_id") != project["id"]:
            self.status.setText("会话列表已失效，请重新选择项目。")
            return
        payload = self.selection_payload(project["id"], session["id"])
        self.navigate("switch_project", payload, close=True)

    def navigate(self, action, payload, *, close):
        self.loading = True
        self.status.setText("正在打开项目最近会话…" if action == "open_project" else "正在切换 Ubuntu 会话…")
        self.update_controls()
        target = dict(self.target)
        self.bridge_window.pending_reply_context = ""
        self.bridge_window.reply_original = ""
        self.bridge_window.reply_code_blocks = []
        self.bridge_window.reply_generating = False
        self.bridge_window.reply_awaiting_input = False
        self.bridge_window.reply_question = {}
        self.bridge_window.render_reply()
        self.bridge_window.terminal.setPlaceholderText("正在读取所选项目的最近对话…")

        def done(result):
            self.loading = False
            self.bridge_window.project_switched(result)
            if self.active_dialog:
                self.show_catalog(result)
                if close:
                    self.accept()

        def failed(message):
            self.loading = False
            if self.active_dialog:
                self.status.setText(message)
                self.update_controls()
            self.bridge_window.pending_reply_context = ""
            self.bridge_window.refresh(quiet=True)

        self.bridge_window.job("正在切换项目…", lambda: SSH(target).action(action, timeout=110, **payload),
                               done, failed, quiet=True)


class Window(QMainWindow):
    transfer_progress = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(WINDOW_TITLE)
        self.setWindowIcon(icon())
        self.resize(1420, 940)
        self.setMinimumSize(1080, 540)
        self.config = load_config()
        global PALETTE, PACK, CARD_ALPHA
        PACK, PALETTE, background, opacity = resolve_look(self.config)
        CARD_ALPHA = round(255 * opacity / 100)
        self.setWindowIcon(icon())
        self.tinted = []
        self.connection_configured = (DATA_DIR / "config.json").is_file()
        self.busy = False
        self.jobs = []
        self.draft_source = None
        self.drafts = DraftStore(DATA_DIR, references=lambda: history_references(DATA_DIR))
        self.draft_id = new_draft_id()
        self.draft_actions = []
        self.draft_empty_action = None
        self.draft_menu_signature = None
        self.draft_icon, self.sent_icon = line_icon("file-text"), line_icon("send")
        self.last_fingerprint = None
        self.pending_deliveries = {}
        self.resolved_deliveries = set()
        self.delivery_job = None
        self.delivery_cursor = 0
        self.history = []
        self.history_dialog = None
        self.history_list = None
        self.history_action = None
        self.history_actions = []
        self.history_empty_action = None
        self.project_dialog = None
        self.reply_original = ""
        self.reply_code_blocks = []
        self.reply_generating = False
        self.reply_awaiting_input = False
        self.reply_question = {}
        self.reply_read_status = ""
        self.reply_read_error = ""
        self.reply_job = None
        self.capture_job = None
        self.capture_epoch = 0
        self.capture_pending = False
        self.reply_context = ""
        self.reply_turn_id = ""
        # The last reply the user was told about, and whether one is still waiting to be seen.
        self.reply_announced = None
        self.reply_unseen = False
        self.pending_reply_context = ""
        self.current_target_title = ""
        self.current_target_host = ""
        self.current_target_context = ""
        self.closing = False
        self.reply_cache = ReplyCache(DATA_DIR / "reply-translations")
        self.reply_stream = IncrementalReply()
        self.reply_failures = {}
        self.attachments = []
        self.voice_state = "idle"
        self.voice_recorder = None
        self.voice_job = None
        self.voice_cancel = threading.Event()
        self.voice_waiting = []
        self.cancel_transfer = threading.Event()
        self.transfer_lock = threading.Lock()
        self.transfer_stage = "idle"
        self.transfer_progress.connect(self.show_transfer_progress)
        self.controls = []
        self.settings_menu = self.menuBar().addMenu("设置")
        self.settings_actions = {}
        for section, title in [("api", "API / Codex 连接"), ("ssh", "Ubuntu / SSH"),
                               ("devices", "手机 / iPad 配对"), ("voice", "语音输入"), ("appearance", "外观 / 主题"),
                               ("sound", "提示音")]:
            action = self.settings_menu.addAction(title)
            glyph = {"api": "connection", "ssh": "terminal", "devices": "phone", "voice": "mic", "appearance": "contrast",
                     "sound": "bell"}[section]
            action.setIcon(line_icon(glyph))
            action.setProperty("glyph", glyph)
            action.triggered.connect(lambda checked=False, section=section: self.settings(section))
            self.settings_actions[section] = action
        self.settings_menu.addSeparator()
        self.dark_action = self.settings_menu.addAction("深色模式")
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(PALETTE["mode"] == "dark")
        self.dark_action.triggered.connect(self.toggle_dark_mode)
        self.connection_menu = self.menuBar().addMenu("翻译连接")
        self.connection_status_action = self.connection_menu.addAction("")
        self.connection_status_action.setEnabled(False)
        self.connection_status_action.setIcon(line_icon("info"))
        self.connection_status_action.setProperty("glyph", "info")
        self.connection_menu.addSeparator()
        self.connection_group = QActionGroup(self)
        self.connection_group.setExclusive(True)
        self.connection_actions = {}
        self.connection_separator = self.connection_menu.addSeparator()
        self.manage_connections_action = self.connection_menu.addAction("管理 API / Codex 连接…")
        self.manage_connections_action.setIcon(line_icon("sliders"))
        self.manage_connections_action.setProperty("glyph", "sliders")
        self.manage_connections_action.triggered.connect(lambda: self.settings("api"))
        self.ubuntu_menu = self.menuBar().addMenu("Ubuntu 客户端")
        self.target_action = self.ubuntu_menu.addAction("")
        self.target_action.setEnabled(False)
        self.target_action.setIcon(line_icon("info"))
        self.target_action.setProperty("glyph", "info")
        self.ubuntu_menu.addSeparator()
        self.ubuntu_actions = {}
        for key, text, callback in [("match", "匹配当前对话", self.match_current),
                                    ("setup", "配置 Ubuntu", self.setup_remote), ("probe", "测试 SSH 连接", self.probe),
                                    ("start", "打开 / 显示客户端", self.start), ("new", "新建对话", self.new_session),
                                    ("projects", "切换项目…", self.pick_project),
                                    ("settings", "Ubuntu / SSH 设置…", lambda: self.settings("ssh"))]:
            action = self.ubuntu_menu.addAction(text)
            action.setIcon(line_icon({"match": "target", "setup": "wrench", "probe": "pulse", "start": "window",
                                      "new": "chat-plus", "projects": "folder", "settings": "sliders"}[key]))
            action.setProperty("glyph", {"match": "target", "setup": "wrench", "probe": "pulse", "start": "window",
                                      "new": "chat-plus", "projects": "folder", "settings": "sliders"}[key])
            action.triggered.connect(callback)
            self.ubuntu_actions[key] = action
        self.utilities_menu = self.menuBar().addMenu("小工具")
        self.desktop_web_action = self.utilities_menu.addAction("Ubuntu 远程桌面…")
        self.desktop_web_action.setToolTip("在独立网页查看和触控 Ubuntu 当前桌面；浏览器需先登记设备。")
        self.desktop_web_action.setIcon(line_icon("monitor"))
        self.desktop_web_action.setProperty("glyph", "monitor")
        self.desktop_web_action.triggered.connect(lambda: self.open_desktop_web())
        self.utilities_menu.addSeparator()
        self.windows_web_action = self.utilities_menu.addAction("Windows 远程桌面…")
        self.windows_web_action.setToolTip("在独立网页查看和触控远程 Windows 主机的当前桌面；浏览器需先登记设备。")
        self.windows_web_action.setIcon(line_icon("monitor-panes"))
        self.windows_web_action.setProperty("glyph", "monitor-panes")
        self.windows_web_action.triggered.connect(lambda: self.open_desktop_web("windows"))
        self.windows_setup_action = self.utilities_menu.addAction("配置 Windows 主机")
        self.windows_setup_action.setToolTip("通过 SSH 在远程 Windows 主机安装或更新桌面助手。")
        self.windows_setup_action.setIcon(line_icon("wrench"))
        self.windows_setup_action.setProperty("glyph", "wrench")
        self.windows_setup_action.triggered.connect(self.setup_windows_host)
        self.windows_probe_action = self.utilities_menu.addAction("测试 Windows 连接")
        self.windows_probe_action.setIcon(line_icon("pulse"))
        self.windows_probe_action.setProperty("glyph", "pulse")
        self.windows_probe_action.triggered.connect(self.probe_windows_host)
        self.draft_menu = self.menuBar().addMenu("草稿")
        self.new_draft_action = self.draft_menu.addAction("新建草稿")
        self.new_draft_action.setToolTip("保留当前草稿，开始一份空白草稿。本机最多保留最近 10 份草稿。")
        self.new_draft_action.setIcon(line_icon("file-plus"))
        self.new_draft_action.setProperty("glyph", "file-plus")
        self.new_draft_action.triggered.connect(self.new_draft)
        self.draft_menu.addSeparator()
        self.history_menu = self.menuBar().addMenu("发送记录")
        self.history_action = self.history_menu.addAction("查看发送记录…")
        self.history_action.setIcon(line_icon("history"))
        self.history_action.setProperty("glyph", "history")
        self.history_action.triggered.connect(self.show_history_dialog)
        self.history_menu.addSeparator()
        self.history_menu.aboutToShow.connect(self.load_history)
        root = self.backdrop = Backdrop()
        self.setCentralWidget(root)
        use_theme(PALETTE)
        self.backdrop.set_image(background)
        # The state pill sits at the right end of the menu bar, so the whole window is left for the work areas.
        self.badge = StatusBadge()
        self.badge.setObjectName("badge")
        self.badge.setText("准备就绪")
        self.badge.setAccessibleName("当前状态")
        self.badge_corner = QWidget(self.menuBar())
        corner_layout = QHBoxLayout(self.badge_corner)
        corner_layout.setContentsMargins(0, 2, 12, 2)
        corner_layout.addWidget(self.badge)
        self.menuBar().setCornerWidget(self.badge_corner, Qt.Corner.TopRightCorner)
        content = QVBoxLayout(root)
        content.setContentsMargins(14, 8, 14, 6)
        self.body_splitter = QSplitter(Qt.Orientation.Vertical)
        self.body_splitter.setObjectName("conversationSplitter")
        self.body_splitter.setHandleWidth(8)
        inset = Card.EDGE + 16
        compose_area = Card()
        compose = QVBoxLayout(compose_area)
        compose.setContentsMargins(inset, inset - 4, inset, inset - 4)
        compose.setSpacing(10)
        self.body_splitter.addWidget(compose_area)
        reply_area = Card()
        reply = QVBoxLayout(reply_area)
        reply.setContentsMargins(inset, inset - 6, inset, inset - 2)
        reply.setSpacing(8)
        self.body_splitter.addWidget(reply_area)
        self.body_splitter.setCollapsible(0, True)
        self.body_splitter.setCollapsible(1, False)
        content.addWidget(self.body_splitter, 1)
        editors = QSplitter(Qt.Orientation.Horizontal)
        for title, placeholder, english in [
            ("你的中文指令", "例如：检查这个项目的启动报错，保留现有功能，修复后说明修改和验证结果。", False),
            ("交给 Claude 的英文稿", "翻译结果会显示在这里，也可以直接编辑英文稿。", True),
        ]:
            pane = QWidget()
            box = QVBoxLayout(pane)
            box.setContentsMargins(0, 0, 0, 0)
            editor_header = QHBoxLayout()
            editor_header.addWidget(label(title, "section"))
            editor_header.addStretch()
            if not english:
                self.attach_button = QToolButton()
                self.attach_button.setIcon(line_icon("paperclip"))
                self.attach_button.setProperty("glyph", "paperclip")
                self.attach_button.setToolTip("载入附件。也可直接拖入图片、视频或文件，或按 Ctrl+V 粘贴截图；视频以抽帧预览和元数据载入 Claude。")
                self.attach_button.setAccessibleName("载入附件")
                self.attach_button.setFixedSize(30, 28)
                self.attach_button.setAutoRaise(True)
                self.attach_button.clicked.connect(self.choose_attachments)
                self.voice_button = QToolButton()
                self.voice_button.setText("语音")
                self.voice_button.setIcon(line_icon("mic"))
                self.voice_button.setProperty("glyph", "mic")
                self.voice_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                self.voice_button.setToolTip("语音输入：点击开始录音，再点一次结束。在本机离线识别，文字追加到中文指令末尾。")
                self.voice_button.setAccessibleName("语音输入")
                self.voice_button.setAutoRaise(True)
                self.voice_button.clicked.connect(self.toggle_voice)
                editor_header.addWidget(self.voice_button)
                editor_header.addWidget(self.attach_button)
                self.controls.append(self.attach_button)
            else:
                self.copy_english_button = QToolButton()
                self.copy_english_button.setText("复制")
                self.copy_english_button.setIcon(line_icon("copy"))
                self.copy_english_button.setProperty("glyph", "copy")
                self.copy_english_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
                self.copy_english_button.setToolTip("复制当前完整英文稿")
                self.copy_english_button.setAccessibleName("复制英文稿")
                self.copy_english_button.setAutoRaise(True)
                self.copy_english_button.clicked.connect(self.copy_english)
                editor_header.addWidget(self.copy_english_button)
            box.addLayout(editor_header)
            edit = PromptEdit()
            edit.setPlaceholderText(placeholder)
            edit.setTabStopDistance(32)
            edit.setFont(QFont("Microsoft YaHei UI", 11))
            edit.files_added.connect(self.add_attachments)
            edit.image_added.connect(self.add_clipboard_image)
            box.addWidget(edit)
            if english:
                self.english = edit
                self.english.textChanged.connect(self.english_changed)
            else:
                self.source = edit
                self.source.textChanged.connect(self.source_changed)
            editors.addWidget(pane)
        editors.setSizes([520, 520])
        editors.setHandleWidth(18)
        editors.setMinimumHeight(110)
        compose.addWidget(editors, 1)
        # One line beside the buttons instead of a row of its own; the full text is in its tooltip.
        self.note = HintLabel()
        self.note.setObjectName("muted")
        self.note.setText("可先检查英文稿，也可一键翻译并发送。代码块与内联代码会原样保留。")
        self.media_previews = QCheckBox("生成图片 / 视频预览")
        self.media_previews.setChecked(True)
        self.media_previews.setVisible(False)
        self.attachment_list = QListWidget()
        self.attachment_list.setObjectName("attachments")
        self.attachment_list.setMaximumHeight(70)
        self.attachment_list.setMinimumHeight(42)
        self.attachment_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.attachment_list.setVisible(False)
        compose.addWidget(self.attachment_list)
        # Shown only while there are attachments; how to add them is in the paperclip's tooltip.
        self.attachment_hint = HintLabel(hide_when_empty=True)
        self.attachment_hint.setObjectName("muted")
        compose.addWidget(self.attachment_hint)
        transfer_bar = QHBoxLayout()
        self.upload_status = HintLabel(hide_when_empty=True)
        self.upload_status.setObjectName("muted")
        self.upload_status.setWordWrap(True)
        transfer_bar.addWidget(self.upload_status, 1)
        self.cancel_upload_button = button("停止上传", self.stop_upload)
        self.cancel_upload_button.setEnabled(False)
        self.cancel_upload_button.setVisible(False)
        transfer_bar.addWidget(self.cancel_upload_button)
        compose.addLayout(transfer_bar)
        actions = QHBoxLayout()
        self.translate_button = button("仅翻译", lambda: self.translate(False), glyph="translate")
        self.send_button = button("发送英文稿", self.send, glyph="send")
        self.send_button.setEnabled(False)
        self.both_button = button("翻译并发送", lambda: self.translate(True), True, glyph="send")
        # What each action is in a glass-style theme: a white pill, the second colour, the accent.
        self.translate_button.setProperty("glass", "plain")
        self.send_button.setProperty("glass", "secondary")
        self.translate_button.setToolTip("只翻译，先检查英文稿（Ctrl+T）")
        self.send_button.setToolTip("发送当前显示的英文稿")
        self.both_button.setToolTip("翻译后直接发送（Ctrl+Enter）")
        for b in [self.translate_button, self.send_button, self.both_button]:
            actions.addWidget(b)
            self.controls.append(b)
        actions.addWidget(self.note, 1)
        self.enter = QCheckBox("载入后自动发送")
        self.enter.setChecked(self.config.get("auto_enter", True))
        self.enter.toggled.connect(self.enter_changed)
        actions.addWidget(self.enter)
        compose.addLayout(actions)
        terminal_header = QHBoxLayout()
        self.reply_heading = label("Claude 回复", "section")
        terminal_header.addWidget(self.reply_heading)
        self.reply_new = label("有新回复", "newReply")
        self.reply_new.setVisible(False)
        terminal_header.addWidget(self.reply_new, 0, Qt.AlignmentFlag.AlignVCenter)
        self.reply_translation_status = label("", "muted")
        self.reply_translation_status.setWordWrap(True)
        terminal_header.addWidget(self.reply_translation_status, 1)
        self.reply_translate = QPushButton("自动翻译")
        self.reply_translate.setObjectName("replyTranslate")
        self.reply_translate.setCheckable(True)
        self.reply_translate.setChecked(bool(self.config.get("auto_translate_reply", False)))
        self.reply_translate.setToolTip("激活后随回复分段译成中文；关闭显示原文。只翻译新增完整段落或句子，代码和链接保留原样。")
        self.reply_translate.toggled.connect(self.reply_translation_toggled)
        terminal_header.addWidget(self.reply_translate)
        self.reply_sound = QCheckBox("提示音")
        self.reply_sound.setChecked(bool(self.config.get("reply_sound", True)))
        self.reply_sound.setToolTip("换声音、导入自己的提示音和调音量在「设置 → 提示音」。自动刷新读到新的回复、或 Claude 等待你选择时响一声；窗口不在前台时任务栏图标同时变为黄色。")
        self.reply_sound.toggled.connect(self.reply_sound_toggled)
        terminal_header.addWidget(self.reply_sound)
        self.auto_refresh = QCheckBox("自动刷新")
        terminal_header.addWidget(self.auto_refresh)
        self.refresh_button = button("刷新", self.refresh, glyph="refresh")
        terminal_header.addWidget(self.refresh_button)
        reply.addLayout(terminal_header)
        self.terminal = QPlainTextEdit()
        self.terminal.setObjectName("terminal")
        self.terminal.setReadOnly(True)
        self.terminal.setPlaceholderText("当前任务的回复内容会显示在这里。拖动上方分隔条调整阅读区高度。")
        self.terminal.setMinimumHeight(50)
        reply.addWidget(self.terminal, 1)
        self.controls += [self.refresh_button, self.enter, self.attachment_list]
        self.statusBar().setSizeGripEnabled(False)
        self.glass_buttons = GlassButtons(self)
        self.tint_icons()
        self.apply_glass()
        self.shortcut_send = QShortcut(QKeySequence("Ctrl+Return"), self, activated=lambda: self.translate(True) if not self.busy else None)
        self.shortcut_translate = QShortcut(QKeySequence("Ctrl+T"), self, activated=lambda: self.translate(False) if not self.busy else None)
        self.voice_timer = QTimer(self)
        self.voice_timer.timeout.connect(self.show_voice_progress)
        self.timer = QTimer(self)
        self.timer.timeout.connect(lambda: self.refresh(quiet=True) if self.auto_refresh.isChecked() and not self.busy else None)
        self.timer.start(5000)
        self.update_summary()
        self.load_history()
        self.setAcceptDrops(True)
        self.draft_timer = QTimer(self)
        self.draft_timer.setSingleShot(True)
        self.draft_timer.timeout.connect(self.save_draft)
        self.source.textChanged.connect(lambda: self.draft_timer.start(500))
        self.english.textChanged.connect(lambda: self.draft_timer.start(500))
        self.restore_draft()
        if not self.connection_configured:
            self.note.setText("首次使用：请在「设置」中填写自己的翻译连接和 Ubuntu SSH 连接，再保存设置。")
            self.badge.setText("请先设置连接")
        self.delivery_timer = QTimer(self)
        self.delivery_timer.timeout.connect(self.poll_deliveries)
        self.delivery_timer.start(10000)
        sizes = self.config.get("pane_sizes", [460, 280])
        if not isinstance(sizes, list) or len(sizes) != 2 or not all(isinstance(x, int) and 0 <= x <= 10000 for x in sizes):
            sizes = [460, 280]
        self.body_splitter.setSizes(sizes)
        self.body_splitter.handle(1).setToolTip("上下拖动，调整输入区和回复区的高度")
        self.body_splitter.handle(1).setAccessibleName("调整回复区域高度")
        self.layout_timer = QTimer(self)
        self.layout_timer.setSingleShot(True)
        self.layout_timer.timeout.connect(self.save_layout)
        self.body_splitter.splitterMoved.connect(lambda *_: self.layout_timer.start(250))
        if self.reply_translate.isChecked():
            self.auto_refresh.setChecked(True)
            QTimer.singleShot(0, lambda: self.refresh(quiet=True) if self.reply_translate.isChecked() and not self.busy else None)

    def toggle_dark_mode(self, checked):
        # The quick switch belongs to the basic theme: a theme pack brings its own mode, so it is put aside.
        saved = theme.settings(self.config.get("theme"))
        self.config["theme"] = {**saved, "mode": "dark" if checked else "light", "pack": ""}
        save_config(self.config)
        self.apply_theme()
        if saved["pack"]:
            self.statusBar().showMessage("已改用基础主题。主题包可在「设置 → 外观 / 主题」里重新选择。")

    def apply_theme(self):
        """Repaint the whole interface in the saved theme: stylesheet, cards and every tinted icon."""
        global PALETTE, PACK, CARD_ALPHA
        PACK, PALETTE, background, opacity = resolve_look(self.config)
        CARD_ALPHA = round(255 * opacity / 100)
        use_theme(PALETTE)
        self.backdrop.set_image(background)
        if not self.reply_unseen:
            self.setWindowIcon(icon())
        with QSignalBlocker(self.reply_sound):
            self.reply_sound.setChecked(bool(self.config.get("reply_sound", True)))
        self.dark_action.setChecked(PALETTE["mode"] == "dark")
        self.tint_icons()
        self.draft_icon, self.sent_icon = line_icon("file-text"), line_icon("send")
        for action in self.draft_actions:
            action.setIcon(self.draft_icon)
        for action in self.history_actions:
            action.setIcon(self.sent_icon)
        for card in self.findChildren(Card):
            card.update()
        self.apply_glass()

    def tint_icons(self):
        """Every button and menu icon in the colour that suits what it sits on."""
        glass = PALETTE.get("style") == "glass"
        for target in self.findChildren(QPushButton) + self.findChildren(QToolButton) + self.menuBar().findChildren(QAction):
            glyph = target.property("glyph")
            if glyph:
                target.setIcon(line_icon(glyph, PALETTE["on_accent"] if target.objectName() == "primary" else
                                         PALETTE["on_second"] if glass and target.property("glass") == "secondary" else
                                         PALETTE["text"] if glass and not isinstance(target, QAction) else None))

    def apply_glass(self):
        """What a stylesheet cannot do for the glass style: room around the slabs and shadows under the pills."""
        glass = PALETTE.get("style") == "glass"
        self.backdrop.layout().setContentsMargins(*((24, 14, 38, 32) if glass else (14, 8, 14, 6)))
        # The paperclip becomes a round glass button.
        self.attach_button.setFixedSize(*((32, 32) if glass else (30, 28)))
        self.attach_button.setProperty("glass", "round" if glass else None)
        self.attach_button.style().unpolish(self.attach_button)
        self.attach_button.style().polish(self.attach_button)
        for card in self.findChildren(Card):
            # Room under the last row of each pane for the shadows of the buttons floating there.
            if card.layout() is not None:
                if card.property("baseBottom") is None:
                    card.setProperty("baseBottom", card.layout().contentsMargins().bottom())
                margins = card.layout().contentsMargins()
                margins.setBottom(int(card.property("baseBottom")) + (14 if glass else 0))
                card.layout().setContentsMargins(margins)
        for control in self.backdrop.findChildren(QPushButton) + self.backdrop.findChildren(QToolButton):
            if isinstance(control.parent(), QListWidget) or isinstance(control.parent().parent(), QListWidget):
                continue
            # In a glass theme the buttons are drawn as see-through glass and their pane draws their shadows.
            if glass and not control.property("glassPaint"):
                control.installEventFilter(self.glass_buttons)
            elif not glass and control.property("glassPaint"):
                control.removeEventFilter(self.glass_buttons)
            control.setProperty("glassPaint", glass)
            control.update()
        self.backdrop.update()

    def save_layout(self):
        self.config["pane_sizes"] = self.body_splitter.sizes()
        save_config(self.config)

    def dragEnterEvent(self, event):
        if not self.busy and event.mimeData().hasUrls() and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if not self.busy:
            self.add_attachments([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
            event.acceptProposedAction()

    def choose_attachments(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加附件", "", "媒体和文件 (*.*)")
        if paths:
            self.add_attachments(paths)

    def add_attachments(self, paths):
        if self.busy:
            return
        existing = {str(Path(p).resolve()) for p in self.attachments}
        failures = []
        for value in paths:
            path = Path(value).resolve()
            if not path.is_file():
                failures.append(path.name + "：不是普通文件")
            elif str(path) not in existing:
                if len(self.attachments) >= 64:
                    failures.append("每条指令最多添加 64 个附件")
                    break
                self.attachments.append(str(path))
                existing.add(str(path))
        self.refresh_attachment_list()
        if failures:
            QMessageBox.warning(self, "部分附件未添加", "\n".join(failures))

    def add_clipboard_image(self, image):
        if self.busy or image.isNull():
            return
        directory = DATA_DIR / "clipboard"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("Screenshot-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6] + ".png")
        if not image.save(str(path), "PNG"):
            QMessageBox.warning(self, "未添加截图", "截图保存失败。")
            return
        self.add_attachments([str(path)])

    def paste_image(self):
        clipboard = QApplication.clipboard()
        image = clipboard.image()
        if not image.isNull():
            self.add_clipboard_image(image)
        elif clipboard.mimeData().hasUrls():
            self.add_attachments([url.toLocalFile() for url in clipboard.mimeData().urls() if url.isLocalFile()])
        else:
            self.statusBar().showMessage("剪贴板中没有图片或文件。")

    def remove_attachment(self):
        rows = {self.attachment_list.row(item) for item in self.attachment_list.selectedItems()}
        self.attachments = [path for i, path in enumerate(self.attachments) if i not in rows]
        self.refresh_attachment_list()

    def clear_attachments(self):
        self.attachments = []
        self.refresh_attachment_list()

    def remove_attachment_at(self, path):
        if not self.busy:
            self.attachments = [p for p in self.attachments if p != path]
            self.refresh_attachment_list()

    def refresh_attachment_list(self):
        self.attachment_list.clear()
        total = 0
        names = {"image": "图片", "video": "视频", "audio": "音频", "file": "文件"}
        for value in self.attachments:
            path = Path(value)
            size = path.stat().st_size if path.is_file() else 0
            total += size
            item = QListWidgetItem()
            item.setToolTip(str(path))
            self.attachment_list.addItem(item)
            row = QWidget()
            row.setMinimumHeight(30)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(4, 1, 4, 1)
            row_layout.addWidget(label(f"{names[kind(path)]}  {path.name}    {size/1024/1024:.2f} MB" + ("  [文件缺失]" if not path.is_file() else "")), 1)
            remove = QToolButton()
            remove.setText("×")
            remove.setAutoRaise(True)
            remove.setToolTip("移除此附件")
            remove.setAccessibleName("移除附件 " + path.name)
            remove.clicked.connect(lambda checked=False, p=value: self.remove_attachment_at(p))
            row_layout.addWidget(remove)
            item.setSizeHint(row.sizeHint())
            self.attachment_list.setItemWidget(item, row)
        self.attachment_list.setVisible(bool(self.attachments))
        self.attachment_hint.setText(f"{len(self.attachments)} 个附件 · {total/1024/1024:.2f} MB" if self.attachments else "")
        if hasattr(self, "draft_timer"):
            self.draft_timer.start(500)
        self.refresh_draft_state()

    def draft_snapshot(self):
        return {"source": self.source.toPlainText(), "english": self.english.toPlainText(),
                "draft_source": self.draft_source, "attachments": list(self.attachments)}

    def save_draft(self):
        """Keep the current draft among the latest ten; older ones leave recovery storage."""
        try:
            self.drafts.save(self.draft_id, self.draft_snapshot())
        except OSError:
            self.statusBar().showMessage("本机草稿保存失败，请检查数据目录。")
        self.populate_draft_menu()

    def restore_draft(self):
        try:
            drafts = self.drafts.open()
        except OSError:
            self.statusBar().showMessage("本机草稿无法读取，请检查数据目录。")
            return
        if self.drafts.legacy_error:
            self.statusBar().showMessage("本机草稿无法恢复，原文件已保留。")
        if drafts:
            self.show_draft(drafts[0])
        self.populate_draft_menu()

    def show_draft(self, record):
        self.draft_id = record["id"]
        self.source.setPlainText(record["source"])
        self.english.setPlainText(record["english"])
        self.draft_source = record["draft_source"]
        self.attachments = list(record["attachments"])
        self.refresh_attachment_list()
        if self.english.toPlainText().strip() and self.draft_source != self.source.toPlainText():
            self.source_changed()
        else:
            self.note.setText("已恢复上次草稿。可继续编辑，或直接发送已有英文稿。" if self.english.toPlainText().strip() else
                              "已恢复上次中文草稿。可先翻译检查英文稿，或一键翻译并发送。")

    def keep_current_draft(self):
        """Flush pending edits so the current draft stays recoverable before the editor changes."""
        self.draft_timer.stop()
        self.save_draft()

    def reset_editor(self):
        with QSignalBlocker(self.source), QSignalBlocker(self.english):
            self.source.clear()
            self.english.clear()
        self.draft_source = None
        self.attachments = []
        self.draft_id = new_draft_id()
        self.refresh_attachment_list()
        self.draft_timer.stop()
        self.populate_draft_menu()
        self.source.setFocus()

    def new_draft(self):
        if self.busy:
            return
        self.keep_current_draft()
        self.reset_editor()
        self.statusBar().showMessage("已开始新草稿，之前的草稿可在「草稿」菜单恢复。")

    def open_draft(self, draft_id):
        if self.busy or draft_id == self.draft_id:
            return
        self.keep_current_draft()
        record = self.drafts.get(draft_id)
        if record is None:
            self.populate_draft_menu()
            self.statusBar().showMessage("这份草稿已不在最近 10 份之内。")
            return
        self.show_draft(record)
        self.populate_draft_menu()
        self.source.setFocus()

    def draft_caption(self, record):
        try:
            when = datetime.fromisoformat(record["saved_at"]).astimezone().strftime("%m-%d %H:%M")
        except ValueError:
            when = ""
        snippet = (record["source"] or record["english"]).strip().replace("\n", " ")[:24] or "（仅附件）"
        if record["attachments"]:
            snippet += f"  [附件 {len(record['attachments'])}]"
        return f"{when}  {snippet}" + ("（当前）" if record["id"] == self.draft_id else "")

    def populate_draft_menu(self):
        drafts = self.drafts.drafts()
        signature = (self.draft_id, [(record["id"], record["order"]) for record in drafts])
        if signature == self.draft_menu_signature:
            return
        self.draft_menu_signature = signature
        for action in self.draft_actions:
            self.draft_menu.removeAction(action)
            action.deleteLater()
        if self.draft_empty_action is not None:
            self.draft_menu.removeAction(self.draft_empty_action)
            self.draft_empty_action.deleteLater()
            self.draft_empty_action = None
        self.draft_actions = []
        for record in drafts:
            action = self.draft_menu.addAction(self.draft_icon, menu_text(self.draft_caption(record)))
            action.setData(record["id"])
            action.triggered.connect(lambda checked=False, draft_id=record["id"]: self.open_draft(draft_id))
            self.draft_actions.append(action)
        if not drafts:
            self.draft_empty_action = self.draft_menu.addAction("暂无已保存草稿")
            self.draft_empty_action.setEnabled(False)
        self.update_menu_state()

    def clear_submitted_draft(self):
        # A submitted message is a send record now, not a draft to recover.
        self.drafts.discard(self.draft_id)
        self.reset_editor()

    def forget_submitted_drafts(self, record):
        """A set-aside copy of a message that was confirmed submitted must not invite a second send."""
        paths = record.get("delivery", {}).get("local_paths", [])
        for draft in self.drafts.drafts():
            if (draft["id"] != self.draft_id and draft["source"] == record["source"]
                    and draft["english"] == record["english"] and draft["attachments"] == paths):
                self.drafts.discard(draft["id"])
        self.populate_draft_menu()

    # Voice input ---------------------------------------------------------------

    def set_voice_state(self, state, message=""):
        self.voice_state = state
        self.voice_button.setText({"recording": "停止", "transcribing": "取消"}.get(state, "语音"))
        if state == "recording":
            self.voice_timer.start(500)
        else:
            self.voice_timer.stop()
        if message:
            self.statusBar().showMessage(message)

    def show_voice_progress(self):
        if self.voice_state == "recording" and self.voice_recorder is not None:
            seconds = int(self.voice_recorder.seconds())
            self.statusBar().showMessage(f"正在录音 {seconds // 60}:{seconds % 60:02d} · 再点一次「停止」结束，最长 {voice.MAX_SECONDS // 60} 分钟")

    def toggle_voice(self):
        if self.closing:
            return
        if self.voice_state == "recording":
            self.finish_recording()
        elif self.voice_state == "transcribing":
            self.voice_cancel.set()
            self.statusBar().showMessage("正在取消语音识别…")
        else:
            self.start_recording()

    def start_recording(self):
        try:
            voice.require(self.config.get("voice"))
        except BridgeError as exc:
            QMessageBox.information(self, "语音输入尚未配置", str(exc))
            self.settings("voice")
            return
        try:
            recorder = VoiceRecorder(self)
            recorder.full.connect(self.finish_recording)
            recorder.start()
        except BridgeError as exc:
            QMessageBox.warning(self, "无法录音", str(exc))
            return
        self.voice_recorder = recorder
        self.set_voice_state("recording", "正在录音，再点一次「停止」结束。")

    def finish_recording(self):
        if self.voice_state != "recording" or self.voice_recorder is None:
            return
        recorder, self.voice_recorder = self.voice_recorder, None
        raw, rate, channels, kind = recorder.stop()
        recorder.deleteLater()
        settings = dict(self.config.get("voice", {}))
        self.voice_cancel.clear()
        job = Job(lambda: voice.transcribe(voice.pcm_to_wav(raw, rate, channels, kind), settings, cancel=self.voice_cancel))
        self.voice_job = job
        self.set_voice_state("transcribing", "正在本机识别语音，可继续编辑…")

        def done(text):
            self.voice_job = None
            if self.closing:
                return
            self.set_voice_state("idle")
            self.insert_voice_text(text)

        def failed(error):
            self.voice_job = None
            if self.closing:
                return
            self.set_voice_state("idle", "已取消语音识别。" if self.voice_cancel.is_set() else error)

        job.signals.done.connect(done)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def insert_voice_text(self, text):
        if self.busy:
            # Never change a draft that is being translated or sent.
            self.voice_waiting.append(text)
            self.statusBar().showMessage("语音已识别，将在当前操作完成后加入中文指令。")
            return
        existing = self.source.toPlainText()
        cursor = self.source.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(voice.append_text(existing, text)[len(existing):])
        self.source.setTextCursor(cursor)
        self.statusBar().showMessage("语音文字已加入中文指令，请检查后翻译。")

    def flush_voice_text(self):
        while self.voice_waiting and not self.busy and not self.closing:
            self.insert_voice_text(self.voice_waiting.pop(0))

    def show_transfer_progress(self, message):
        self.upload_status.setText(message[:110])
        self.statusBar().showMessage(message)
        if self.transfer_stage != "upload":
            self.cancel_upload_button.setEnabled(False)

    def stop_upload(self):
        with self.transfer_lock:
            if self.transfer_stage != "upload":
                self.cancel_upload_button.setEnabled(False)
                self.upload_status.setText("上传已完成，正在确认指令送达。")
                return
            self.cancel_transfer.set()
            self.cancel_upload_button.setEnabled(False)
            self.upload_status.setText("正在停止上传；指令尚未发送…")

    def update_summary(self):
        provider = self.config["provider"]
        p = self.config["profiles"][provider]
        for pid in list(self.connection_actions):
            if pid not in self.config["profiles"]:
                action = self.connection_actions.pop(pid)
                self.connection_menu.removeAction(action)
                self.connection_group.removeAction(action)
                action.deleteLater()
        for pid, profile in self.config["profiles"].items():
            action = self.connection_actions.get(pid)
            if action is None:
                action = QAction(self.connection_menu)
                action.setCheckable(True)
                action.setData(pid)
                action.triggered.connect(lambda checked=False, pid=pid: self.select_connection(pid))
                self.connection_group.addAction(action)
                self.connection_actions[pid] = action
            title = profile.get("label", pid)
            model = profile.get("model") or ("Codex 默认模型" if profile.get("kind") == "codex" else "未选择模型")
            action.setText(menu_text(f"{title} · {model}"))
            action.setChecked(pid == provider)
            self.connection_menu.removeAction(action)
            self.connection_menu.insertAction(self.connection_separator, action)
        if p.get("kind") == "codex":
            status = "本机 ChatGPT 登录额度"
        else:
            ready = bool(p.get("key_encrypted")) or bool(os.environ.get(p.get("key_env", "")))
            status = "Key 已配置" if ready else "Key 尚未填写"
        model = p.get("model") or ("Codex 默认模型" if p.get("kind") == "codex" else "未选择模型")
        self.connection_status_action.setText(menu_text(f"当前：{p.get('label', provider)} · {model} · {status}"))
        title = self.current_target_title if self.current_target_host == self.config["ssh"]["host"] else "当前 Chat / Code 会话"
        self.target_action.setText(menu_text(f"当前目标：{self.config['ssh']['host']} · {title}"))
        self.update_menu_state()

    def select_connection(self, connection):
        if self.busy:
            return
        if isinstance(connection, int) and not isinstance(connection, bool):
            ids = list(self.config["profiles"])
            pid = ids[connection] if 0 <= connection < len(ids) else None
        else:
            pid = connection if isinstance(connection, str) else None
        if pid in self.config["profiles"] and pid != self.config["provider"]:
            self.config["provider"] = pid
            save_config(self.config)
            self.update_summary()
            self.reply_failures.clear()
            self.render_reply()
            self.maybe_translate_reply()
            self.statusBar().showMessage("已切换翻译连接：" + self.config["profiles"][pid].get("label", pid))

    def source_changed(self):
        self.refresh_draft_state()

    def english_changed(self):
        if not self.busy:
            self.draft_source = self.source.toPlainText()
            self.refresh_draft_state()

    def refresh_draft_state(self):
        """Describe this editor's draft, never the success of a prior request."""
        if self.busy or not hasattr(self, "send_button"):
            return
        source, english = self.source.toPlainText(), self.english.toPlainText()
        pending = any(self.delivery_draft_matches(record) and record["target"] == self.config["ssh"]
                      for record in self.pending_deliveries.values())
        valid = bool(english.strip()) and self.draft_source == source
        self.send_button.setEnabled(valid and not pending)
        if pending:
            badge, note = "结果未确认", "当前草稿的发送结果正在按原编号核对，请勿重复提交。"
        elif english.strip() and not valid:
            badge, note = "待重新翻译", "中文已修改。请重新翻译，或编辑英文稿后再发送。"
        elif valid:
            badge, note = "尚未发送", "英文稿已就绪，当前草稿尚未发送。"
        elif source.strip() or self.attachments:
            badge, note = "尚未发送", "当前草稿尚未翻译和提交，请点击“翻译并发送”。"
        else:
            badge, note = "准备就绪", "可先检查英文稿，也可一键翻译并发送。"
        self.badge.setText(badge)
        self.note.setText(note)
        self.upload_status.clear()


    def copy_english(self):
        value = self.english.toPlainText()
        if not value.strip():
            self.statusBar().showMessage("英文稿为空，没有可复制的内容。")
            return
        QApplication.clipboard().setText(value)
        self.statusBar().showMessage("英文稿已复制。")

    def set_busy(self, value, message="准备就绪"):
        self.busy = value
        self.badge.setText(message)
        for widget in self.controls:
            widget.setEnabled(not value)
        self.update_menu_state()
        self.source.setReadOnly(value)
        self.english.setReadOnly(value)
        if not value:
            self.cancel_upload_button.setEnabled(False)
            self.cancel_upload_button.setVisible(False)
            self.transfer_stage = "idle"
            self.send_button.setEnabled(bool(self.english.toPlainText().strip())
                                        and self.draft_source == self.source.toPlainText())
            if self.voice_waiting:
                QTimer.singleShot(0, self.flush_voice_text)

    def update_menu_state(self):
        actions = [*self.settings_actions.values(), *self.connection_actions.values(),
                   self.manage_connections_action, *self.ubuntu_actions.values(), *self.history_actions,
                   self.new_draft_action, *self.draft_actions]
        if self.history_action is not None:
            actions.append(self.history_action)
        for action in actions:
            action.setEnabled(not self.busy)
        self.connection_group.setEnabled(not self.busy)
        if self.history_list is not None:
            self.history_list.setEnabled(not self.busy)
        if self.project_dialog is not None:
            self.project_dialog.update_controls()

    def job(self, message, work, done, failed=None, quiet=False):
        if self.busy:
            return
        self.capture_epoch += 1
        self.set_busy(True, message)
        job = Job(work)
        self.jobs.append(job)
        def success(result):
            self.set_busy(False)
            self.jobs.remove(job)
            self.statusBar().clearMessage()
            done(result)
            self.show_helper_notice()
            self.flush_pending_capture()
        def failure(error):
            self.set_busy(False, "操作未完成")
            self.jobs.remove(job)
            if failed:
                failed(error)
            self.statusBar().showMessage(error)
            if not quiet and getattr(job, "hint", "") == "session_setup":
                self.offer_session_setup(error)
            elif not quiet:
                QMessageBox.warning(self, "操作未完成", error)
            self.flush_pending_capture()
        job.signals.done.connect(success)
        job.signals.failed.connect(failure)
        QThreadPool.globalInstance().start(job)

    def show_helper_notice(self):
        """Say once when the Ubuntu helper was brought to this program's revision during a request."""
        notice = take_helper_notice(self.config["ssh"].get("host", ""))
        if notice:
            current = self.statusBar().currentMessage()
            self.statusBar().showMessage(notice + ("　" + current if current else ""))

    def windows_host_ready(self):
        if self.config.get("windows", {}).get("host", "").strip():
            return True
        QMessageBox.information(self, "尚未配置 Windows 主机", "请先在「设置 → Ubuntu / SSH」填写 Windows 主机的 SSH 别名并保存。")
        return False

    def ask_session_setup(self, error):
        """The message could not be delivered because Ubuntu has no session to receive it: offer the two ways out."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("消息尚未送达")
        box.setText(error)
        box.setInformativeText("没有发送任何内容，草稿和附件都已保留。可以进入一个已有的项目会话，"
                               "或打开 Ubuntu 桌面完成选择，然后再点发送。")
        projects = box.addButton("选择项目会话…", QMessageBox.ButtonRole.ActionRole)
        desktop_page = box.addButton("打开 Ubuntu 桌面", QMessageBox.ButtonRole.ActionRole)
        box.addButton("知道了", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(projects)
        box.exec()
        return "projects" if box.clickedButton() is projects else "desktop" if box.clickedButton() is desktop_page else ""

    def offer_session_setup(self, error):
        choice = self.ask_session_setup(error)
        if choice == "projects":
            self.pick_project()
        elif choice == "desktop":
            self.open_desktop_web()

    def open_desktop_web(self, target="ubuntu"):
        if target == "windows" and not self.windows_host_ready():
            return
        try:
            url = pairing_url(DATA_DIR).rstrip("/") + ("/desktop?target=windows" if target == "windows" else "/desktop")
        except BridgeError as exc:
            QMessageBox.information(self, "请先配置手机入口", str(exc))
            return
        if not QDesktopServices.openUrl(QUrl(url)):
            self.statusBar().showMessage(f"浏览器未能打开，请从手机入口的菜单进入 {'Windows' if target == 'windows' else 'Ubuntu'} 远程桌面。")

    def setup_windows_host(self):
        if self.busy or not self.windows_host_ready():
            return
        host = dict(self.config["windows"])
        self.job("正在配置 Windows 主机…", lambda: WindowsHost(host).install(),
                 lambda result: self.statusBar().showMessage("Windows 主机的桌面助手已安装。可打开「小工具 → Windows 远程桌面…」。"))

    def probe_windows_host(self):
        if self.busy or not self.windows_host_ready():
            return
        host = dict(self.config["windows"])

        def done(result):
            state = "已登录桌面，可以查看" if result.get("interactive") else "已连接；请先在那台电脑登录并解锁桌面"
            self.statusBar().showMessage(f"Windows 主机已连接 · {result.get('computer', host['host'])} · {state}")
        self.job("正在测试 Windows 连接…", lambda: WindowsHost(host).probe(), done)

    def settings(self, section="api"):
        if self.busy:
            return
        dialog = Settings(self, section if isinstance(section, str) else "api")
        available = self.screen().availableGeometry()
        dialog.resize(min(760, available.width() - 60), min(815, available.height() - 65))
        if dialog.exec():
            self.config = dialog.config
            self.apply_theme()
            self.connection_configured = True
            self.update_summary()
            self.reply_failures.clear()
            self.render_reply()
            self.maybe_translate_reply()
        dialog.deleteLater()

    def pick_project(self):
        if self.busy or self.closing:
            return
        if self.project_dialog is not None:
            self.project_dialog.raise_()
            self.project_dialog.activateWindow()
            return
        dialog = ProjectPicker(self)
        self.project_dialog = dialog

        def finished(_result):
            if self.project_dialog is dialog:
                self.project_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.show()

    def project_switched(self, result):
        context = (result.get("target") or {}).get("context")
        if not isinstance(context, str) or not context:
            self.statusBar().showMessage("尚未确认目标会话，未读取回复。请重新选择项目。")
            return
        projects = [project for project in result.get("projects", []) if project["id"] == result.get("active_project_id")]
        project = projects[0] if len(projects) == 1 else None
        sessions = [session for session in project["sessions"] if session["id"] == result.get("active_session_id")] if project else []
        if result.get("matched"):
            title = " · ".join(value for value in (result.get("project_title"), result.get("session_title"))
                               if isinstance(value, str) and value.strip()) or (result.get("target") or {}).get("title") or "当前 Code 会话"
        else:
            title = " · ".join([project["title"], sessions[0]["title"]]) if project and len(sessions) == 1 else "当前 Code 会话"
        self.current_target_title = title
        self.current_target_host = self.config["ssh"]["host"]
        self.current_target_context = context
        self.target_action.setText(menu_text(f"当前目标：{self.config['ssh']['host']} · {title}"))
        self.capture_epoch += 1
        self.pending_reply_context = context
        self.reply_read_status = "正在读取当前任务回复…"
        self.reply_read_error = ""
        if result.get("switched") or self.reply_context != context:
            self.last_fingerprint = None
            self.reply_original = ""
            self.reply_code_blocks = []
            self.reply_generating = False
            self.reply_awaiting_input = False
            self.reply_question = {}
            self.reply_failures.clear()
            self.render_reply()
        self.note.setText(("已匹配当前对话：" if result.get("matched") else "已切换到 " if result.get("switched") else "当前会话：") + title + "。")
        self.statusBar().showMessage(result.get("target", {}).get("reason") or "Ubuntu Code 会话已切换。")
        self.refresh(quiet=True)

    def match_current(self):
        if self.busy or self.closing:
            return
        self.capture_epoch += 1
        self.current_target_title = ""
        self.current_target_context = ""
        self.update_summary()
        target = dict(self.config["ssh"])
        self.pending_reply_context = ""
        self.reply_original = ""
        self.reply_code_blocks = []
        self.reply_generating = False
        self.reply_awaiting_input = False
        self.reply_question = {}
        self.reply_failures.clear()
        self.reply_read_status = "正在匹配当前对话…"
        self.reply_read_error = ""
        self.render_reply()
        self.terminal.setPlaceholderText("正在匹配 Ubuntu 当前对话并读取当前任务回复…")

        def done(result):
            if target != self.config["ssh"]:
                self.statusBar().showMessage("Ubuntu 连接设置已变化，请重新匹配当前对话。")
                return
            context = (result.get("target") or {}).get("context")
            if not result.get("matched") or not context or context != result.get("context"):
                self.statusBar().showMessage("尚未确认 Ubuntu 当前对话，请重新匹配。")
                return
            self.project_switched(result)

        def failed(message):
            self.pending_reply_context = ""
            self.reply_read_status = "匹配未完成，请重试"
            self.reply_read_error = message
            self.terminal.setPlaceholderText("未能匹配当前对话。请在 Ubuntu 打开目标 Code 会话后重试。")
            self.render_reply()

        self.job("正在匹配当前对话…", lambda: SSH(target).action("match_current", timeout=90), done, failed)

    def enter_changed(self, checked):
        self.config["auto_enter"] = checked
        save_config(self.config)

    def translator(self):
        p = self.config["profiles"][self.config["provider"]]
        if p.get("kind") == "codex":
            return CodexTranslator(p)
        key = unprotect_key(p.get("key_encrypted", "")) or os.environ.get(p.get("key_env", ""), "")
        return Translator(p, key)

    def translate(self, send_after=False):
        if self.busy:
            return
        source = self.source.toPlainText()
        if not source.strip() and self.attachments:
            source = "请查看这些附件，并说明你能从中读取的信息。"
            self.source.setPlainText(source)
        try:
            validate_text(source)
            client = self.translator()
        except BridgeError as exc:
            QMessageBox.warning(self, "无法翻译", str(exc))
            return
        def done(result):
            self.english.setPlainText(result["text"])
            self.draft_source = source
            tokens = result["usage"].get("total_tokens")
            self.note.setText(f"已翻译 · {result['model']}" + (f" · {tokens} tokens" if tokens else "") + "。英文稿可继续编辑。")
            if send_after:
                self.send()
        self.note.setText("正在翻译当前草稿，尚未提交到 Ubuntu。")
        self.job("正在翻译…", lambda: client.translate(source), done)

    def send(self):
        if self.busy:
            return
        source, english = self.source.toPlainText(), self.english.toPlainText()
        paths = list(self.attachments)
        if not english.strip() and paths:
            english = "Please inspect the attached files and describe what you can determine."
            self.english.setPlainText(english)
        target = dict(self.config["ssh"])
        try:
            validate_text(english)
            if source != self.draft_source:
                raise BridgeError("中文指令已变化，请重新翻译或编辑英文稿后再发送。")
            if any(self.delivery_draft_matches(record) and record["target"] == target
                   for record in self.pending_deliveries.values()):
                raise BridgeError("这条指令的结果仍在核对中，不会重复提交。请先查看 Ubuntu 或等待原编号回执。")
            client = SSH(target)
            rid = uuid.uuid4().hex
            history_record(source, english, target, rid, "sending")
        except (BridgeError, OSError) as exc:
            QMessageBox.warning(self, "未发送", str(exc))
            return
        enter = self.enter.isChecked()
        previews = self.media_previews.isChecked()
        previous_fingerprint = self.last_fingerprint
        self.cancel_transfer.clear()
        self.transfer_stage = "upload" if paths else "idle"
        receipts = []
        bundles = []
        delivery_started = False
        delivery = {}
        draft_fingerprint = None
        def deliver():
            try:
                return work()
            finally:
                # Generated previews are only needed for this upload; Ubuntu keeps its own verified copies.
                for bundle in bundles:
                    discard_bundle(bundle)
        def work():
            nonlocal delivery_started, draft_fingerprint
            bundle = None
            ready = client.action("check_ready", for_send=True, timeout=90)
            if (paths and ready.get("mode") == "Code"
                    and (ready.get("capabilities") or {}).get("native_attachments") is not True):
                reason = (ready.get("capabilities") or {}).get("attachment_reason")
                reason = reason.strip()[:500] if isinstance(reason, str) else ""
                raise BridgeError(reason or "当前 Code 客户端的附件入口不可用，请到 Ubuntu 查看附件输入区。")
            if (paths and ready.get("busy") is True
                    and (ready.get("capabilities") or {}).get("running_attachments") is not True):
                raise BridgeError("Claude 正在运行，可追加文字指令；附件请在 Ubuntu 添加，或等任务空闲后发送。")
            if paths:
                bundle = build_bundle(paths, previews, self.cancel_transfer, self.transfer_progress.emit)
                bundles.append(bundle)
                receipts.extend({"name": f["name"], "local_path": f["path"], "kind": f["kind"], "size": f["size"], "sha256": f["sha256"]} for f in bundle["originals"])
            fingerprint = send_fingerprint(english, target, receipts)
            draft_fingerprint = fingerprint
            if fingerprint == previous_fingerprint:
                raise BridgeError("这份英文稿及附件已送达。请先查看 Ubuntu 客户端；修改内容后可以再次发送。")
            if bundle:
                history_record(source, english, target, rid, "uploading", attachments=receipts)
                uploaded = upload_bundle(client, bundle, self.cancel_transfer, self.transfer_progress.emit)
                receipts[:] = uploaded
            with self.transfer_lock:
                check_cancel(self.cancel_transfer)
                self.transfer_stage = "submitting"
            if bundle:
                self.transfer_progress.emit("附件校验完成，正在发送英文指令…")
            delivered_text = validate_text(compose_prompt(english, receipts, desktop=True))
            identity = delivery_fingerprint(delivered_text, bundle["batch_id"] if bundle else None, ready.get("context"), enter)
            delivery.update(fingerprint=identity, context=ready.get("context"), auto_enter=enter, local_paths=paths)
            history_record(source, english, target, rid, "sending", attachments=receipts, delivery=delivery)
            delivery_started = True
            try:
                result = client.action("send", text=delivered_text, request_id=rid, enter=enter, context=ready.get("context"),
                                       timeout=240 if bundle or ready.get("new_session") else 180,
                                       attachment_batch=bundle["batch_id"] if bundle else None)
            except Exception as exc:
                recovered = self.query_delivery(client, rid, delivery)
                if recovered:
                    return {"state": recovered, "fingerprint": fingerprint, "recovered": True}
                if getattr(exc, "not_submitted", False):
                    delivery_started = False
                    raise
                return {"state": "unknown", "fingerprint": fingerprint, "error": str(exc)}
            if result.get("state") not in {"submitted", "pasted"}:
                recovered = self.query_delivery(client, rid, delivery)
                result = {**result, "state": recovered or "unknown"}
            return {**result, "fingerprint": fingerprint}
        def done(result):
            self.last_fingerprint = result["fingerprint"]
            state = result.get("state", "unknown")
            record = {"id": rid, "source": source, "english": english, "target": target,
                      "attachments": list(receipts), "delivery": dict(delivery)}
            self.finish_delivery(record, state, result.get("error", ""))
        def failed(error):
            record = {"id": rid, "source": source, "english": english, "target": target,
                      "attachments": list(receipts), "delivery": dict(delivery)}
            if delivery_started and delivery:
                self.last_fingerprint = draft_fingerprint
                self.finish_delivery(record, "unknown", error)
                return
            written = self.write_delivery_history(record, "not_sent", error)
            if not delivery_started:
                self.badge.setText("尚未发送")
            self.upload_status.setText(error + ("；本机发送记录写入失败。" if not written else ""))
            self.load_history()
        self.note.setText("正在发送当前草稿，等待 Ubuntu 确认。")
        self.job("正在准备附件…" if paths else "正在发送…", deliver, done, failed)
        self.cancel_upload_button.setEnabled(bool(paths))
        self.cancel_upload_button.setVisible(bool(paths))

    @staticmethod
    def query_delivery(client, request_id, delivery):
        try:
            receipt = client.action("delivery_status", request_id=request_id,
                                    fingerprint=delivery["fingerprint"], timeout=25)
        except Exception:
            return None
        if not isinstance(receipt, dict) or receipt.get("request_id") != request_id:
            return None
        return confirmed_delivery(receipt, delivery["fingerprint"], delivery["auto_enter"])

    def delivery_draft_matches(self, record):
        return (self.source.toPlainText() == record["source"]
                and self.english.toPlainText() == record["english"]
                and self.attachments == record.get("delivery", {}).get("local_paths", []))

    @staticmethod
    def write_delivery_history(record, state, detail=""):
        try:
            history_record(record["source"], record["english"], record["target"], record["id"],
                           state, detail, attachments=record.get("attachments"), delivery=record.get("delivery") or None)
            return True
        except (OSError, ValueError, TypeError):
            return False

    def finish_delivery(self, record, state, error="", *, background=False):
        rid = record["id"]
        confirmed = state in {"submitted", "pasted"}
        if confirmed:
            self.pending_deliveries.pop(rid, None)
            self.resolved_deliveries.add(rid)
        else:
            self.pending_deliveries[rid] = record
        written = self.write_delivery_history(record, state if confirmed else "unconfirmed", error)
        if state == "submitted":
            self.forget_submitted_drafts(record)
        unchanged = self.delivery_draft_matches(record)
        has_draft = bool(self.source.toPlainText().strip() or self.english.toPlainText().strip() or self.attachments)
        if not self.busy and not unchanged and has_draft:
            self.refresh_draft_state()
            self.statusBar().showMessage(f"上一条消息 {rid[:8]} " + ("已确认提交；当前草稿尚未发送。" if state == "submitted" else
                                          "的状态已更新；当前草稿已保留。"))
        elif not self.busy:
            if confirmed and unchanged:
                self.last_fingerprint = send_fingerprint(record["english"], record["target"], record.get("attachments"))
            if state == "submitted" and unchanged:
                self.clear_submitted_draft()
            self.badge.setText({"submitted": "已发送到客户端", "pasted": "已载入客户端草稿"}.get(state, "结果未确认"))
            if state == "submitted":
                self.note.setText("已核对原编号，消息已提交。" + ("输入内容已清空。" if unchanged else "当前编辑的草稿已保留。"))
            elif state == "pasted":
                self.note.setText("已载入 Ubuntu 客户端草稿，尚未提交。可在 Ubuntu 检查后发送。")
            else:
                self.note.setText("发送结果尚未确认，英文稿已保留；正在只读核对原编号，不会重复提交。")
            warnings = [r["name"] for r in record.get("attachments", []) if r.get("warning")]
            detail = error if not confirmed else "原件已送达；部分预览不可用：" + "、".join(warnings) if warnings else ""
            self.upload_status.setText(detail + ("；本机发送记录写入失败，提交状态仍然有效。" if not written and confirmed else
                                                "；本机发送记录写入失败。" if not written else ""))
        self.load_history()
        if confirmed and not self.busy and not self.closing:
            self.refresh(quiet=True)

    def poll_deliveries(self):
        if not self.connection_configured or self.closing or self.delivery_job is not None or not self.pending_deliveries:
            return
        pending = list(self.pending_deliveries.values())
        record = pending[self.delivery_cursor % len(pending)]
        self.delivery_cursor += 1
        job = Job(lambda: self.query_delivery(SSH(record["target"]), record["id"], record["delivery"]))
        self.delivery_job = job
        def done(state):
            self.delivery_job = None
            if not self.closing and state and record["id"] in self.pending_deliveries:
                self.finish_delivery(record, state, background=True)
        def failed(_error):
            self.delivery_job = None
        job.signals.done.connect(done)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def setup_remote(self):
        client = SSH(self.config["ssh"])
        def done(result):
            revision = str(result.get("helper_revision", ""))[:12]
            self.statusBar().showMessage("Ubuntu 桌面连接已配置" + (f"，助手修订 {revision} 已核对" if revision else "")
                                         + "。请点击“打开 / 显示客户端”。")
        self.job("正在配置 Ubuntu…", client.install, done)

    def probe(self):
        def done(result):
            mode = "Claude Code" if result.get("mode") == "Code" else "Claude Chat"
            helper = ("Ubuntu 助手尚未更新到本程序的修订，请点击“配置 Ubuntu”" if result.get("helper_unverified") is True else
                      "助手修订 " + str(result.get("helper_revision", ""))[:12] + " 已核对" if result.get("helper_revision") else "")
            self.statusBar().showMessage(f"SSH 已连接 · {mode} · {result.get('reason', '客户端已连接')}" + (" · " + helper if helper else ""))
        self.job("正在测试 SSH…", lambda: SSH(self.config["ssh"]).action("probe"), done)

    def start(self):
        def done(result):
            self.pending_reply_context = ""
            self.statusBar().showMessage("Ubuntu Claude 桌面客户端已打开，沿用当前对话。")
            self.auto_refresh.setChecked(True)
            self.refresh(quiet=True)
        self.job("正在打开客户端…", lambda: SSH(self.config["ssh"]).action("start"), done)

    def new_session(self):
        def done(result):
            self.pending_reply_context = ""
            self.last_fingerprint = None
            self.statusBar().showMessage(
                "已打开 Code 新会话。请在 Ubuntu 选择 This computer 和项目目录，然后在这里发送首条指令。"
                if result.get("mode") == "Code" else "已在 Ubuntu 客户端打开新对话。")
            self.refresh(quiet=True)
        self.job("正在新建对话…", lambda: SSH(self.config["ssh"]).action("new"), done)

    def refresh(self, checked=False, quiet=False):
        if not self.connection_configured:
            if not quiet:
                self.statusBar().showMessage("请先在设置中保存自己的 Ubuntu SSH 连接。")
            return
        if self.closing:
            return
        if self.busy:
            self.capture_pending = True
            return
        if self.capture_job:
            if not quiet:
                self.capture_pending = True
            return
        self.capture_pending = False
        epoch = self.capture_epoch
        expected_context = self.pending_reply_context
        target = dict(self.config["ssh"])
        try:
            client = SSH(target)
        except BridgeError as exc:
            self.reply_read_failed(str(exc), expected_context)
            self.statusBar().showMessage(str(exc))
            return
        self.reply_read_status = "正在读取当前任务回复…"
        self.reply_read_error = ""
        if not self.reply_original:
            self.terminal.setPlaceholderText(self.reply_read_status)
        self.render_reply()
        job = Job(lambda: client.action("capture", context=expected_context, timeout=REPLY_READ_TIMEOUT) if expected_context
                  else client.action("capture", timeout=REPLY_READ_TIMEOUT))
        self.capture_job = job
        def done(result):
            self.capture_job = None
            if self.closing:
                return
            if epoch != self.capture_epoch or target != self.config["ssh"] or self.busy:
                self.capture_pending = True
            elif expected_context and (expected_context != self.pending_reply_context or result.get("context") != expected_context):
                message = "回复不属于刚选中的会话，已忽略。下次刷新将读取 Ubuntu 当前对话。"
                self.reply_read_failed(message, expected_context)
                self.statusBar().showMessage(message)
            else:
                if expected_context:
                    self.pending_reply_context = ""
                self.reply_context = result.get("context", "")
                if self.current_target_host != target["host"] or self.current_target_context != self.reply_context:
                    title = result.get("title")
                    self.current_target_title = title.strip() if isinstance(title, str) and title.strip() else "当前 Chat / Code 会话"
                    self.current_target_host = target["host"]
                    self.current_target_context = self.reply_context
                    self.target_action.setText(menu_text(f"当前目标：{target['host']} · {self.current_target_title}"))
                self.accept_reply(result)
            self.flush_pending_capture()
        def failed(error):
            self.capture_job = None
            if self.closing:
                return
            if epoch != self.capture_epoch or target != self.config["ssh"] or self.busy:
                self.capture_pending = True
                self.flush_pending_capture()
                return
            self.reply_read_failed(error, expected_context)
            self.statusBar().showMessage(error)
            if not quiet:
                QMessageBox.warning(self, "读取回复未完成", error)
            self.flush_pending_capture()
        job.signals.done.connect(done)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def reply_read_failed(self, message, expected_context=""):
        if expected_context and self.pending_reply_context == expected_context:
            # This is only a one-read view binding. A later read may safely follow
            # the native current page; it never submits or changes a task.
            self.pending_reply_context = ""
        self.reply_awaiting_input = False
        self.reply_question = {}
        self.reply_read_status = ("读取未完成，保留上次回复；请到 Ubuntu 查看当前任务" if self.reply_original
                                  else "读取未完成，请到 Ubuntu 查看当前任务")
        self.reply_read_error = message
        self.terminal.setPlaceholderText("当前任务回复读取未完成：" + message)
        self.render_reply()

    def flush_pending_capture(self):
        if self.capture_pending and not self.busy and not self.capture_job and not self.closing:
            QTimer.singleShot(0, lambda: self.refresh(quiet=True))

    def current_reply_key(self):
        pid = self.config["provider"]
        return translation_key(self.reply_original, self.config["profiles"][pid], pid, self.reply_code_blocks)

    def sync_reply_translation(self):
        pid = self.config["provider"]
        profile = self.config["profiles"][pid]
        self.reply_config_error = ""
        try:
            revision = translation_revision(profile)
        except BridgeError as exc:
            self.reply_config_error = str(exc)
            revision = "invalid:" + json.dumps({name: profile.get(name, "") for name in
                ("kind", "base_url", "model", "protocol", "reasoning_effort", "codex_path")}, sort_keys=True)
        scope = json.dumps([self.config["ssh"]["host"], self.reply_context, self.reply_turn_id, pid,
                            revision], ensure_ascii=False)
        self.reply_stream.sync(self.reply_original, generating=self.reply_generating,
                               scope=scope, code_blocks=self.reply_code_blocks)
        return scope

    def reply_stream_failure_key(self):
        # A growing tail must not silently retry a failed model request with a
        # slightly different chunk boundary. An explicit toggle permits retry.
        return (self.reply_stream.scope, self.reply_stream.translated_source)

    def reply_stream_failure(self):
        record = self.reply_failures.get(self.reply_stream_failure_key())
        if isinstance(record, dict) and self.reply_original.startswith(record["prefix"]):
            return record["error"]
        return ""

    def set_reply_text(self, value):
        if self.terminal.toPlainText() == value:
            return
        bar = self.terminal.verticalScrollBar()
        at_end, old = bar.value() >= bar.maximum() - 8, bar.value()
        self.terminal.setPlainText(value)
        bar.setValue(bar.maximum() if at_end else old)

    def render_reply(self):
        self.sync_reply_translation()
        value = self.reply_original
        status = ""
        if self.reply_translate.isChecked() and value and self.reply_config_error:
            status = "翻译设置不可用，显示原文"
            self.reply_translation_status.setToolTip(self.reply_config_error)
        elif self.reply_translate.isChecked() and value:
            key = self.current_reply_key()
            cached = self.reply_cache.get(key, value)
            if cached:
                self.reply_stream.seed_cached(cached)
                value = cached["text"]
            else:
                value = self.reply_stream.render()
                failure = self.reply_stream_failure()
                if failure:
                    status = "本段翻译失败，保留已译内容；关闭后重开可重试"
                elif self.reply_job:
                    status = "正在实时分段翻译…"
                elif self.reply_stream.complete:
                    status = "已译到最新内容，等待新回复…" if self.reply_generating else ""
                elif self.reply_stream.next_chunk():
                    status = "等待翻译新增内容…"
                else:
                    status = "正在接收，完整句子出来后翻译…"
                self.reply_translation_status.setToolTip(failure)
            if cached:
                self.reply_translation_status.setToolTip("")
        waiting = "Claude 正在等待你选择，请到 Ubuntu 查看并操作。" if self.reply_awaiting_input else ""
        attention = bool(waiting or self.reply_read_error)
        if self.reply_translation_status.property("attention") != attention:
            self.reply_translation_status.setProperty("attention", attention)
            self.reply_translation_status.style().unpolish(self.reply_translation_status)
            self.reply_translation_status.style().polish(self.reply_translation_status)
        self.reply_translation_status.setText(" · ".join(value for value in (waiting, self.reply_read_status, status) if value))
        if self.reply_read_error:
            self.reply_translation_status.setToolTip(self.reply_read_error)
        elif not status:
            self.reply_translation_status.setToolTip("")
        self.set_reply_text(value)

    def accept_reply(self, result):
        self.reply_heading.setText("Claude Code 回复" if result.get("mode") == "Code" else "Claude 回复")
        if result.get("context"):
            self.reply_context = result["context"]
        turn_id = result.get("turn_id", "")
        self.reply_turn_id = turn_id if isinstance(turn_id, str) and re.fullmatch(r"[0-9a-f]{64}", turn_id) else ""
        self.reply_original = result.get("text", "").rstrip("\r\n")
        self.reply_code_blocks = [x for x in result.get("code_blocks", []) if isinstance(x, str)]
        self.reply_awaiting_input = result.get("awaiting_input") is True
        question = result.get("question")
        self.reply_question = question if self.reply_awaiting_input and isinstance(question, dict) else {}
        self.reply_generating = bool(result.get("generating", False)) and not self.reply_awaiting_input
        self.reply_read_error = ""
        # A reply kept from an earlier read of this same turn says so, even though there is text to show.
        kept = ((result.get("preserved") is True or result.get("provisional") is True)
                and isinstance(result.get("read_reason"), str) and result["read_reason"])
        self.reply_read_status = kept or ("" if self.reply_original or self.reply_awaiting_input else result.get("read_reason") or (
            "Claude 正在处理当前任务，暂未返回正文…" if self.reply_generating else "当前会话暂未读到 Claude 回复。"))
        self.terminal.setPlaceholderText(("Claude 正在等待你选择，具体选项暂未读到。请到 Ubuntu 查看并操作。"
                                         if self.reply_awaiting_input else self.reply_read_status)
                                        or "显示当前任务的回复和新增内容。拖动上方分隔条调整阅读区高度。")
        self.render_reply()
        self.note_reply_arrival()
        self.maybe_translate_reply()

    def note_reply_arrival(self):
        """Tell the user once when a refresh brings a finished reply or a question they have not seen."""
        conversation = (self.config["ssh"]["host"], self.reply_context)
        settled = not self.reply_generating and bool(self.reply_original or self.reply_awaiting_input)
        signature = conversation + ((self.reply_turn_id, hashlib.sha256(self.reply_original.encode("utf-8")).hexdigest(),
                                     self.reply_awaiting_input) if settled else (None,))
        previous = self.reply_announced
        self.reply_announced = signature if settled or previous is None or previous[:2] != conversation else previous
        if previous is None or previous[:2] != conversation:
            # The first read of a conversation shows what was already there; that is not news.
            return
        if settled and signature != previous:
            self.announce_reply()

    def play_reply_sound(self):
        return notify.play_chime(fallback=QApplication.beep, sound=self.config.get("sound"), pack=PACK)

    def announce_reply(self):
        if self.reply_sound.isChecked():
            self.play_reply_sound()
        if self.isActiveWindow() and not self.isMinimized():
            self.statusBar().showMessage("已读到新的回复。")
            return
        self.reply_unseen = True
        self.reply_new.setVisible(True)
        self.setWindowIcon(icon(alert=True))
        self.setWindowTitle("● 有新回复 · Claude Bridge")
        QApplication.alert(self)

    def clear_reply_alert(self):
        if not self.reply_unseen:
            return
        self.reply_unseen = False
        self.reply_new.setVisible(False)
        self.setWindowIcon(icon())
        self.setWindowTitle(WINDOW_TITLE)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.ActivationChange, QEvent.Type.WindowStateChange) \
                and self.isActiveWindow() and not self.isMinimized():
            self.clear_reply_alert()

    def reply_sound_toggled(self, checked):
        self.config["reply_sound"] = checked
        save_config(self.config)
        if checked:
            # Let the user hear at once whether sound reaches their speakers.
            self.play_reply_sound()

    def reply_translation_toggled(self, checked):
        self.config["auto_translate_reply"] = checked
        save_config(self.config)
        if checked:
            self.sync_reply_translation()
            self.reply_failures.pop(self.reply_stream_failure_key(), None)
            self.auto_refresh.setChecked(True)
            if not self.reply_original and not self.busy:
                self.refresh(quiet=True)
        self.render_reply()
        self.maybe_translate_reply()

    def maybe_translate_reply(self):
        if not self.reply_translate.isChecked() or not self.reply_original or self.reply_job:
            return
        self.sync_reply_translation()
        if self.reply_config_error:
            self.render_reply()
            return
        cached_reply = self.reply_cache.get(self.current_reply_key(), self.reply_original)
        if cached_reply:
            self.reply_stream.seed_cached(cached_reply)
            return
        pid = self.config["provider"]
        profile = dict(self.config["profiles"][pid])
        failure_key = self.reply_stream_failure_key()
        if self.reply_stream_failure():
            return
        chunk = self.reply_stream.next_chunk()
        while chunk:
            key = translation_key(chunk["source"], profile, pid, chunk["code_blocks"])
            cached = self.reply_cache.get(key, chunk["source"])
            if not cached:
                break
            if not self.reply_stream.accept(chunk, cached):
                return
            failure_key = self.reply_stream_failure_key()
            if self.reply_stream_failure():
                self.render_reply()
                return
            chunk = self.reply_stream.next_chunk()
        if not chunk:
            self.render_reply()
            return
        source, blocks = chunk["source"], chunk["code_blocks"]
        try:
            translator = self.translator()
        except BridgeError as exc:
            self.reply_failures[failure_key] = {"error": str(exc), "prefix": chunk["prefix"] + chunk["raw_source"]}
            self.render_reply()
            return
        job = Job(lambda: translator.translate_reply(source, code_blocks=blocks))
        self.reply_job = job
        self.render_reply()
        def done(result):
            self.reply_job = None
            try:
                self.reply_cache.put(key, source, result)
            except OSError:
                self.statusBar().showMessage("译文已完成，但本机缓存未能保存。")
            self.sync_reply_translation()
            if self.reply_stream.accept(chunk, result) and self.reply_stream.complete:
                try:
                    self.reply_cache.put(self.current_reply_key(), self.reply_original,
                        {"text": self.reply_stream.render(), "model": result.get("model", "")})
                except OSError:
                    self.statusBar().showMessage("译文已完成，但本机缓存未能保存。")
            self.render_reply()
            self.maybe_translate_reply()
        def failed(error):
            self.reply_job = None
            self.reply_failures[failure_key] = {"error": error, "prefix": chunk["prefix"] + chunk["raw_source"]}
            self.render_reply()
            self.maybe_translate_reply()
        job.signals.done.connect(done)
        job.signals.failed.connect(failed)
        QThreadPool.globalInstance().start(job)

    def load_history(self):
        self.history = []
        directory = DATA_DIR / "history"
        files = sorted(directory.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:100] if directory.exists() else []
        for path in files:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                self.history_caption(record)
                self.history.append(record)
                delivery = record.get("delivery")
                if (record["id"] not in self.resolved_deliveries and record["state"] in {"sending", "uploading", "unconfirmed", "unknown"}
                        and isinstance(delivery, dict) and isinstance(delivery.get("fingerprint"), str)
                        and len(delivery["fingerprint"]) == 64
                        and all(c in "0123456789abcdef" for c in delivery["fingerprint"])
                        and isinstance(delivery.get("auto_enter"), bool)
                        and isinstance(delivery.get("local_paths"), list)
                        and all(isinstance(value, str) for value in delivery["local_paths"])
                        and isinstance(record.get("target"), dict)):
                    self.pending_deliveries.setdefault(record["id"], record)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        for action in self.history_actions:
            self.history_menu.removeAction(action)
            action.deleteLater()
        if self.history_empty_action is not None:
            self.history_menu.removeAction(self.history_empty_action)
            self.history_empty_action.deleteLater()
            self.history_empty_action = None
        self.history_actions = []
        for record in self.history[:8]:
            action = self.history_menu.addAction(self.sent_icon, menu_text(self.history_caption(record).replace("\n", " · ")))
            action.setData(record)
            action.triggered.connect(lambda checked=False, record=record: self.restore_history(record))
            self.history_actions.append(action)
        if not self.history:
            self.history_empty_action = self.history_menu.addAction("暂无发送记录")
            self.history_empty_action.setEnabled(False)
        self.populate_history_list()
        self.update_menu_state()

    def history_caption(self, record):
        names = {"submitted": "已提交", "pasted": "已载入草稿", "sending": "待确认", "uploading": "上传中", "unconfirmed": "未确认", "not_sent": "尚未发送"}
        when = datetime.fromisoformat(record["time"]).astimezone().strftime("%m-%d %H:%M")
        snippet = (record["source"] or record["english"]).replace("\n", " ")[:24]
        if record.get("attachments"):
            snippet += f"  [附件 {len(record['attachments'])}]"
        return f"{when}  {names.get(record['state'], record['state'])}\n{snippet}"

    def populate_history_list(self):
        if self.history_list is None:
            return
        self.history_list.clear()
        for record in self.history:
            item = QListWidgetItem(self.history_caption(record))
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.history_list.addItem(item)
        self.history_list.setCurrentRow(-1)
        self.history_list.clearSelection()

    def show_history_dialog(self):
        if self.busy:
            return
        if self.history_dialog is not None:
            self.history_dialog.raise_()
            self.history_dialog.activateWindow()
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Claude Bridge · 发送记录")
        dialog.resize(720, 620)
        self.history_dialog = dialog
        layout = QVBoxLayout(dialog)
        layout.addWidget(label("单击一条记录，即可载入原文、英文稿和附件，并关闭此窗口。", "muted", True))
        self.history_list = QListWidget(dialog)
        self.history_list.setAccessibleName("发送记录列表")
        self.history_list.itemClicked.connect(self.open_history)
        layout.addWidget(self.history_list, 1)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=dialog)
        close.rejected.connect(dialog.reject)
        layout.addWidget(close)
        self.load_history()
        try:
            dialog.exec()
        finally:
            self.history_list = None
            self.history_dialog = None
            dialog.deleteLater()

    def open_history(self, item):
        if self.busy or item is None:
            return
        if self.restore_history(item.data(Qt.ItemDataRole.UserRole)) and self.history_dialog is not None:
            self.history_dialog.accept()

    def restore_history(self, r):
        if self.busy:
            return False
        # The unsent draft stays in the recent list instead of being overwritten.
        self.keep_current_draft()
        self.draft_id = new_draft_id()
        self.source.setPlainText(r["source"])
        self.english.setPlainText(r["english"])
        self.draft_source = r["source"]
        self.attachments = [a["local_path"] for a in r.get("attachments", []) if a.get("local_path")]
        self.refresh_attachment_list()
        self.last_fingerprint = send_fingerprint(r["english"], r["target"], r.get("attachments")) if r["state"] in ("submitted", "pasted") else None
        self.note.setText(f"已载入记录 · {r['state']}。发送目标是 Ubuntu 客户端当前打开的对话。")
        self.source.setFocus()
        return True

    def closeEvent(self, event):
        if self.busy or self.reply_job:
            self.statusBar().showMessage("操作仍在进行，请等完成后关闭；Ubuntu 会话会继续保留。")
            event.ignore()
        else:
            if self.project_dialog is not None:
                self.project_dialog.reject()
            self.closing = True
            self.capture_pending = False
            # An unfinished recording is discarded; a running recognition is stopped.
            if self.voice_recorder is not None:
                self.voice_recorder.stop()
                self.voice_recorder = None
            self.voice_cancel.set()
            self.voice_timer.stop()
            self.timer.stop()
            self.delivery_timer.stop()
            self.layout_timer.stop()
            self.save_layout()
            self.save_draft()
            event.accept()


def report_helper(target):
    """Write which Ubuntu helper this program carries: its revision and the hash of each file.

    Used by the release checks to ask a built program, not its source tree, what it would install.
    """
    import hashlib
    sources = helper_sources()
    report = {"revision": helper_revision(sources), "frozen": bool(getattr(sys, "frozen", False)),
              "files": {name: hashlib.sha256(text.encode("utf-8")).hexdigest() for name, text in sources.items()}}
    Path(target).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--helper-revision":
        return report_helper(sys.argv[2])
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setStyleSheet(STYLE)
    app.setApplicationName("Claude Bridge")
    try:
        window = Window()
    except BridgeError as exc:
        QMessageBox.critical(None, "无法启动", str(exc))
        return 1
    available = app.primaryScreen().availableGeometry()
    window.resize(min(1420, available.width() - 60), min(940, available.height() - 50))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
