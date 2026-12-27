"""A single image canvas with a source-pixel origin and uniform scale."""

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter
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
    pixels = image.pixels
    if image.info.bits_per_sample == 16:
        low, high = limits
        if not 0 <= low < high <= 65535:
            raise ValueError("Display minimum must be below the maximum.")
        # Map through a small lookup table instead of making a float image.
        lut = np.arange(65536, dtype=float)
        lut = np.clip(np.rint((lut - low) * 255 / (high - low)), 0, 255).astype("uint8")
        pixels = lut[pixels]
    fmt = QImage.Format_Grayscale8 if pixels.ndim == 2 else QImage.Format_RGB888
    result = QImage(pixels.data, image.info.width, image.info.height, pixels.strides[0], fmt).copy()
    if result.isNull():
        raise MemoryError("Could not allocate the image preview.")
    return result


class Viewer(QWidget):
    zoom_changed = Signal(float, bool)

    def __init__(self):
        super().__init__()
        self.frame = QImage()
        self.annotation = None
        self.origin = QPointF()
        self.scale = 1.0
        self.fitting = True
        self.drag = None
        self.zoom_tool = False
        self.setMinimumSize(240, 160)
        self.setFocusPolicy(Qt.StrongFocus)

    def set_frame(self, frame: QImage):
        self.annotation = None
        self.frame = frame
        self.drag = None
        self.set_zoom_tool(self.zoom_tool)
        self.fit()

    def set_zoom_tool(self, enabled: bool):
        self.zoom_tool = enabled
        self.setCursor(Qt.ArrowCursor if self.frame.isNull() else
                       Qt.CrossCursor if enabled else Qt.OpenHandCursor)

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
        if self.zoom_tool and event.button() == Qt.LeftButton:
            self.zoom(0.8 if event.modifiers() & Qt.AltModifier else 1.25, event.position())
        elif event.button() in (Qt.LeftButton, Qt.MiddleButton):
            self.drag = event.position()
            self.setCursor(Qt.ClosedHandCursor)

    def mouseMoveEvent(self, event):
        if self.drag is not None:
            self.origin += event.position() - self.drag
            self.drag = event.position()
            self.fitting = False
            self._refresh()

    def mouseReleaseEvent(self, event):
        self.drag = None
        self.set_zoom_tool(self.zoom_tool)

    def mouseDoubleClickEvent(self, event):
        self.fit()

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
