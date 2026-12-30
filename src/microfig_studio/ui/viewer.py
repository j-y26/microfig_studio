"""A single image canvas with a source-pixel origin and uniform scale."""

from math import atan2, pi

import numpy as np
from PySide6.QtCore import QLineF, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ..models import Image
from .theme import px


DEPTHS = (12, 14, 16)


def data_depth(image: Image) -> int:
    """Guess the camera's bits from the brightest sample.

    TIFFs store 12- and 14-bit acquisitions as 16-bit samples without saying
    so. A very dim image can look shallower than it is, so callers let the
    user change this guess.
    """
    peak = int(image.pixels.max())
    return next(bits for bits in DEPTHS if peak < 2 ** bits)


def intensity_limits(image: Image) -> tuple[int, int]:
    """Span the observed samples with one range for all channels."""
    low, high = int(image.pixels.min()), int(image.pixels.max())
    if low == high:
        # A uniform image still needs a valid, non-empty display range.
        return (low - 1, high) if high == 65535 else (low, high + 1)
    return low, high


def preview(image: Image, limits: tuple[int, int] = (0, 65535)) -> QImage:
    """Make a Qt-owned preview. Never stretch channels independently."""
    return _display_image(image.pixels, limits)


def thumbnail(image: Image) -> QImage:
    """Average large images in strips so Qt never scales a full-size scan."""
    pixels = image.pixels
    h, w = pixels.shape[:2]
    # Keep up to four samples per icon pixel for Qt's final smooth resize.
    scale = max(h, w) / 320
    if scale > 1:
        rows, cols = max(1, round(h / scale)), max(1, round(w / scale))
        ys = np.linspace(0, h, rows + 1, dtype=int)
        xs = np.linspace(0, w, cols + 1, dtype=int)
        small = np.empty((rows, cols, *pixels.shape[2:]), dtype=pixels.dtype)
        widths = np.diff(xs)
        if pixels.ndim == 3:
            widths = widths[:, None]  # Average each RGB channel independently.
        # Include every pixel, including partial edge blocks and faint structures.
        for i in range(rows):
            line = pixels[ys[i]:ys[i + 1]].mean(axis=0)
            small[i] = np.rint(np.add.reduceat(line, xs[:-1], axis=0) / widths)
        pixels = small
    # Determine the camera range from the original, before averaging bright spots.
    high = 2 ** data_depth(image) - 1 if pixels.dtype == np.uint16 else 255
    thumb = _display_image(pixels, (0, high)).scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    if thumb.isNull():
        raise MemoryError("Insufficient memory for the thumbnail.")
    return thumb


def _display_image(pixels: np.ndarray, limits: tuple[int, int]) -> QImage:
    if pixels.dtype == np.uint16:
        low, high = limits
        if not 0 <= low < high <= 65535:
            raise ValueError("Display minimum must be below the maximum.")
        # Map through a small lookup table instead of making a float image.
        lut = np.arange(65536, dtype=float)
        lut = np.clip(np.rint((lut - low) * 255 / (high - low)), 0, 255).astype("uint8")
        pixels = lut[pixels]
    fmt = QImage.Format_Grayscale8 if pixels.ndim == 2 else QImage.Format_RGB888
    result = QImage(pixels.data, pixels.shape[1], pixels.shape[0], pixels.strides[0], fmt).copy()
    if result.isNull():
        raise MemoryError("Could not allocate the image preview.")
    return result


class Viewer(QWidget):
    zoom_changed = Signal(float, bool)
    reference_drawn = Signal(QLineF)

    def __init__(self):
        super().__init__()
        self.frame = QImage()
        self.annotation = None
        self.origin = QPointF()
        self.scale = 1.0
        self.fitting = True
        self.drag = None
        self.zoom_tool = False
        self.reference_tool = False
        self.reference = QLineF()
        self.anchor = None
        self.tracing = QLineF()
        self.imprecise = False
        self.setMinimumSize(240, 160)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_frame(self, frame: QImage):
        self.annotation = None
        self.clear_reference()
        self.frame = frame
        self.drag = None
        self.set_zoom_tool(self.zoom_tool)
        self.fit()

    def set_zoom_tool(self, enabled: bool):
        self.zoom_tool = enabled
        self.setCursor(Qt.ArrowCursor if self.frame.isNull() else
                       Qt.CrossCursor if enabled or self.reference_tool else Qt.OpenHandCursor)

    def set_reference_tool(self, enabled):
        self.reference_tool = enabled
        self.drag = None
        self.setMouseTracking(enabled)  # Show which end a click would move
        self.clear_reference()
        self.set_zoom_tool(self.zoom_tool)

    def clear_reference(self):
        self.reference = QLineF()
        self.anchor = None
        self.update()

    def fixed_end(self, position):
        """Near an end of the traced line, return the opposite end, which stays in place."""
        if self.reference.isNull():
            return None
        point = (position - self.origin) / self.scale
        near, far = sorted((self.reference.p1(), self.reference.p2()), key=lambda p: QLineF(point, p).length())
        return far if QLineF(point, near).length() * self.scale <= px(8) else None

    def hover(self, position):
        self.setCursor(Qt.CrossCursor if self.fixed_end(position) is None else Qt.PointingHandCursor)

    def trace(self, event):
        """Project onto the closest 45° direction in source coordinates, then clip to the image."""
        point = (event.position() - self.origin) / self.scale
        dx, dy = (point - self.anchor).toTuple()
        if event.modifiers() & Qt.ShiftModifier:
            direction = round(atan2(dy, dx) / (pi / 4)) % 4
            if direction == 0:
                dy = 0
            elif direction == 2:
                dx = 0
            else:
                sign = 1 if direction == 1 else -1
                dx = (dx + sign * dy) / 2
                dy = sign * dx
        # Clip the whole vector so snapping is preserved even at the edge.
        fraction = 1
        for start, delta, limit in ((self.anchor.x(), dx, self.frame.width()),
                                    (self.anchor.y(), dy, self.frame.height())):
            if delta:
                fraction = min(fraction, ((limit if delta > 0 else 0) - start) / delta)
        self.tracing = QLineF(self.anchor, self.anchor + QPointF(dx, dy) * fraction)
        self.update()

    def fit(self):
        if self.frame.isNull():
            return
        self.fitting = True
        self.scale = min((self.width() - 56) / self.frame.width(),
                         (self.height() - 40) / self.frame.height())
        self.origin = QPointF((self.width() - self.frame.width() * self.scale) / 2,
                              (self.height() - self.frame.height() * self.scale) / 2)
        self._refresh()

    def _refresh(self):
        # 100% means one source sample per physical screen pixel on HiDPI too.
        self.zoom_changed.emit(self.scale * self.devicePixelRatioF(), self.fitting)
        self.update()

    def zoom(self, factor: float, anchor: QPointF | None = None):
        if self.frame.isNull():
            return
        if anchor is None:
            anchor = QPointF(self.width() / 2, self.height() / 2)
        # Preserve the source coordinate under the pointer throughout zoom.
        new_scale = self.scale * factor
        if factor != 1 and not 0.00001 <= new_scale <= max(64, self.scale):
            return
        self.origin = anchor - (anchor - self.origin) * (new_scale / self.scale)
        self.scale = new_scale
        self.fitting = False
        self._refresh()

    def native(self):
        self.zoom(1 / (self.devicePixelRatioF() * self.scale))

    def resizeEvent(self, event):
        if self.fitting:
            self.fit()
        elif event.oldSize().isValid():
            delta = event.size() - event.oldSize()
            self.origin += QPointF(delta.width() / 2, delta.height() / 2)
            self._refresh()

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120
        if steps:
            self.zoom(1.25 ** steps, event.position())
        event.accept()

    def mousePressEvent(self, event):
        if self.frame.isNull():
            return
        if self.reference_tool and event.button() == Qt.LeftButton:
            point = (event.position() - self.origin) / self.scale
            if not QRectF(self.frame.rect()).contains(point):
                return
            far = self.fixed_end(event.position())
            self.anchor = point if far is None else far
            self.trace(event)
        elif self.zoom_tool and event.button() == Qt.LeftButton:
            self.zoom(0.8 if event.modifiers() & Qt.AltModifier else 1.25, event.position())
        elif event.button() in (Qt.LeftButton, Qt.MiddleButton):
            self.drag = event.position()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.anchor is not None:
            self.trace(event)
        elif self.drag is not None:
            self.origin += event.position() - self.drag
            self.drag = event.position()
            self.fitting = False
            self._refresh()
        elif self.reference_tool and not self.frame.isNull():
            self.hover(event.position())

    def mouseReleaseEvent(self, event):
        if self.anchor is not None and event.button() == Qt.LeftButton:
            self.trace(event)
            self.anchor = None
            if not self.tracing.isNull():
                self.reference = self.tracing
                # One screen pixel then exceeds 1% of the length. Zooming later cannot improve it.
                self.imprecise = self.reference.length() * self.scale < 100
                self.reference_drawn.emit(self.reference)
            self.update()
        self.drag = None
        self.set_zoom_tool(self.zoom_tool)
        if self.reference_tool and not self.frame.isNull():
            self.hover(event.position())

    def mouseDoubleClickEvent(self, event):
        if not self.reference_tool:
            self.fit()

    def paint_reference(self, painter):
        """Draw only on the canvas. The export patch never contains the reference."""
        line = self.tracing if self.anchor is not None else self.reference
        if line.isNull():
            return
        a, b = (self.origin + p * self.scale for p in (line.p1(), line.p2()))
        painter.setRenderHint(QPainter.Antialiasing)
        dark, teal = QColor("#101317"), QColor("#73e3cc")
        for color, width in ((dark, 4), (teal, 2)):
            painter.setPen(QPen(color, px(width)))
            painter.drawLine(a, b)
        painter.setBrush(dark)
        for point in (a, b):
            painter.drawEllipse(point, px(4), px(4))
        text = f"Trace {line.length():.2f} px"
        if self.imprecise and self.anchor is None:
            text += "\nZoom in for a more precise trace"
        box = painter.fontMetrics().boundingRect(self.rect(), Qt.AlignCenter, text).adjusted(-7, -4, 7, 4)
        box.moveCenter(((a + b) / 2 - QPointF(0, px(12) + box.height() / 2)).toPoint())
        box.moveLeft(max(0, min(box.left(), self.width() - box.width())))
        box.moveTop(max(0, min(box.top(), self.height() - box.height())))
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(box, 4, 4)
        painter.setPen(teal)
        painter.drawText(box, Qt.AlignCenter, text)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            painter.fillRect(self.rect(), QColor("#303236"))
            if self.frame.isNull():
                font = self.font()
                font.setPixelSize(px(22))
                painter.setFont(font)
                painter.setPen(QColor("#E9EEF3"))
                painter.drawText(self.rect().translated(0, -px(20)), Qt.AlignCenter, "Drop TIFFs here")
                font.setPixelSize(px(16))
                painter.setFont(font)
                painter.setPen(QColor("#A2AEBB"))
                painter.drawText(self.rect().translated(0, px(20)), Qt.AlignCenter,
                                 "Open one or more grayscale or RGB images")
                return
            painter.setRenderHint(QPainter.SmoothPixmapTransform,
                                  self.fitting or self.scale * self.devicePixelRatioF() < 1)
            bounds = QRectF(self.origin.x(), self.origin.y(),
                            self.frame.width() * self.scale, self.frame.height() * self.scale)
            # Paint behind the opaque preview so the one-pixel rim stays outside
            # the specimen at every zoom level and never enters an export.
            painter.fillRect(bounds.adjusted(-1, -1, 1, 1), QColor("#62666C"))
            painter.drawImage(bounds, self.frame)
            # Draw the exact export patch in the same source coordinate system.
            # No display intensity lookup is applied to the annotation.
            if self.annotation is not None:
                patch = self.annotation
                h, w = patch.rgba.shape[:2]
                layer = QImage(patch.rgba.data, w, h, w * 4, QImage.Format_RGBA8888)
                painter.drawImage(QRectF(bounds.x() + patch.x * self.scale,
                                         bounds.y() + patch.y * self.scale,
                                         w * self.scale, h * self.scale), layer)
            if self.reference_tool:
                self.paint_reference(painter)
