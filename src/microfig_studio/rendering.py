"""Lay out once in source pixels and reuse the same RGBA samples for both exports."""

from dataclasses import dataclass, replace
from decimal import Decimal
from functools import lru_cache
from math import ceil, isfinite
from pathlib import Path
from typing import Callable, Literal

import numpy as np
from PySide6.QtGui import (
    QColor, QFont, QFontDatabase, QFontInfo, QFontMetricsF, QGuiApplication, QImage, QImageReader, QPainter, QPainterPath,
)

from .calibration import BarGeometry, Calibration, Candidate
from .image_io import ImageError, file_digest, validate_tiff, verified_outputs, write_tiff
from .models import Image, ImageInfo

RGBA = tuple[int, int, int, int]
CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")
SIDES = ("above", "below")
# Style dimensions that follow the size unit.
LENGTHS = ("thickness", "margin_x", "margin_y", "font_size", "gap", "padding")
# Substitutes for a missing typeface, closest to Arial first. Liberation Sans has the same widths.
ARIAL_LIKE = ("Arial", "Liberation Sans", "Helvetica", "Helvetica Neue", "Nimbus Sans")


@dataclass(frozen=True)
class Style:
    """Distances are percent of the image width, so a bar looks the same at any pixel count, or source pixels.

    Colors are straight 8-bit RGBA.
    """

    corner: str = "bottom-right"
    sizing: Literal["%", "px"] = "%"
    thickness: float = 1.5
    margin_x: float = 2
    margin_y: float = 2
    color: RGBA = (255, 255, 255, 255)
    label: bool = True
    font_size: float = 4.5
    font_family: str = "Arial"
    bold: bool = True
    gap: float = 1
    background: RGBA | None = None
    padding: float = 1.5
    label_side: Literal["above", "below"] = "above"

    def scale(self, width: int, height: int) -> float:
        """Return source pixels per style unit. On a long strip % follows the height, so the label still fits."""
        if self.sizing == "px":
            return 1
        if self.sizing == "%":
            return min(width, 2 * height) / 100
        raise ValueError("Use % or px.")


PUBLICATION_WHITE = Style(label=False)
PUBLICATION_BLACK = Style(label=False, color=(0, 0, 0, 255))
LABELED_WHITE = Style()


def default_margin_y(style: Style) -> float:
    """Percent. Text at the bottom edge already keeps room for descenders, so it needs less."""
    at_edge = style.label and style.label_side == "below" and style.corner.startswith("bottom")
    return 1 if at_edge else Style().margin_y


@dataclass(frozen=True, eq=False)
class Annotation:
    """Small transparent patch. The origin is the upper left in source pixels."""

    info: ImageInfo
    geometry: BarGeometry
    x: int
    y: int
    rgba: np.ndarray
    # What was drawn, for the export record. The font is empty without a label.
    candidate: Candidate
    length: float
    unit: str
    style: Style
    font: str

    @property
    def region(self) -> tuple[slice, slice]:
        height, width = self.rgba.shape[:2]
        return slice(self.y, self.y + height), slice(self.x, self.x + width)


def format_length(value: float) -> str:
    """Write a length in plain decimal notation without trailing zeros."""
    number = format(Decimal(str(value)), "f")
    return number.rstrip("0").rstrip(".") if "." in number else number


def font_key(family: str) -> str:
    """Linux may add the foundry, as in Nimbus Sans [urw]."""
    return family.split(" [")[0].casefold()


@lru_cache(maxsize=1)
def installed_fonts() -> set[str]:
    return {font_key(f) for f in QFontDatabase.families()}


def font_for(family: str) -> str:
    """The family itself when installed, otherwise the closest one to Arial that is."""
    installed = installed_fonts()
    found = next((f for f in (family, *ARIAL_LIKE) if font_key(f) in installed), None)
    if found:
        return found
    font = QFont(family)
    font.setStyleHint(QFont.SansSerif)
    return QFontInfo(font).family()


def _color(value: RGBA, channels: int) -> QColor:
    if len(value) != 4 or any(type(c) is not int or not 0 <= c <= 255 for c in value):
        raise ValueError("Provide four integer RGBA components from 0 to 255.")
    if channels == 1 and len(set(value[:3])) != 1:
        raise ValueError("Grayscale images require achromatic annotations.")
    return QColor(*value)


def render(calibration: Calibration, length: float, unit: str = "µm",
           style: Style = PUBLICATION_WHITE) -> Annotation:
    """Rasterize only the annotation. No specimen samples enter this function."""
    candidate = calibration.effective
    info = candidate.image
    bar = calibration.horizontal_bar(length, unit)
    if style.corner not in CORNERS or style.label_side not in SIDES:
        raise ValueError("Choose a valid corner and label position.")
    color = _color(style.color, info.channels)
    if not color.alpha():
        raise ValueError("The bar must be visible.")
    scale = style.scale(info.width, info.height)

    def px(value: float, *, required: bool = False) -> int:
        scaled = value * scale
        if not isfinite(scaled) or scaled < 0 or (required and scaled == 0):
            raise ValueError("Invalid annotation size.")
        return max(int(required), int(scaled + 0.5))

    thickness = px(style.thickness, required=True)
    mx, my = px(style.margin_x), px(style.margin_y)
    background = _color(style.background, info.channels) if style.background is not None else None
    pad = px(style.padding) if background and background.alpha() else 0

    # Use the glyph tops but the font's descent, so labels in every unit
    # sit at the same height. A hidden label reserves no gap or text space.
    path = QPainterPath()
    text_width = text_height = gap = 0
    family, symbol = "", "µm" if unit in ("um", "μm") else unit
    if style.label:
        if not isinstance(QGuiApplication.instance(), QGuiApplication):
            raise RuntimeError("Create a QGuiApplication before rendering text.")
        size = px(style.font_size, required=True)
        if size > 32767:
            raise ValueError("Font size exceeds the supported rendering range.")
        family = font_for(style.font_family)
        font = QFont(family)
        font.setPixelSize(size)
        font.setBold(style.bold)
        path.addText(0, 0, font, f"{format_length(length)} {symbol}")
        bounds = path.boundingRect()
        if bounds.isEmpty():
            raise ImageError("The selected font produced no label.")
        bottom = max(bounds.bottom(), QFontMetricsF(font).descent())
        text_width, text_height = ceil(bounds.width()), ceil(bottom - bounds.top())
        gap = px(style.gap)

    width = max(bar.width_px, text_width) + 2 * pad
    height = thickness + text_height + gap + 2 * pad
    if width + mx > info.width or height + my > info.height:
        raise ValueError("Annotation does not fit with the selected margins, label and padding.")
    x = mx if style.corner.endswith("left") else info.width - mx - width
    y = my if style.corner.startswith("top") else info.height - my - height

    # Keep the bar on the corner margin. Centre the label over the bar, but
    # shift it inward rather than past the margin when it is wider.
    inner = width - 2 * pad
    bar_x = 0 if style.corner.endswith("left") else inner - bar.width_px
    below = style.label and style.label_side == "below"
    bar_y = pad if below else height - pad - thickness
    text_y = pad + thickness + gap if below else pad

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    patch = QImage(rgba.data, width, height, width * 4, QImage.Format_RGBA8888)
    with QPainter(patch) as painter:
        if background and background.alpha():
            painter.fillRect(0, 0, width, height, background)
        painter.fillRect(pad + bar_x, bar_y, bar.width_px, thickness, color)
        if style.label:
            left = bar_x + (bar.width_px - bounds.width()) / 2
            left = min(max(left, 0), inner - bounds.width())
            path.translate(pad + left - bounds.left(), text_y - bounds.top())
            painter.setRenderHint(QPainter.Antialiasing)
            painter.fillPath(path, color)
    rgba.flags.writeable = False
    return Annotation(info, bar, x, y, rgba, candidate, length, symbol, style, family)


def blend(source: np.ndarray, x: int, y: int, patch: np.ndarray) -> np.ndarray:
    """Blend straight alpha in integer sample space on a fresh native-depth copy."""
    pixels = source.copy()
    region = pixels[y:y + patch.shape[0], x:x + patch.shape[1]]
    # uint32 covers 65535 * 255. Expanding 8-bit white by 257 gives 65535.
    rgba = patch.astype(np.uint32)
    color, alpha = rgba[..., :3], rgba[..., 3:]
    if pixels.ndim == 2:
        color, alpha = color[..., 0], alpha[..., 0]
    color *= np.iinfo(pixels.dtype).max // 255
    region[:] = (color * alpha + region * (255 - alpha) + 127) // 255
    pixels.flags.writeable = False
    return pixels


def composite(image: Image, annotation: Annotation) -> Image:
    """Return the image with its annotation. Samples outside the patch stay the same."""
    if image.info != annotation.info:
        raise ImageError("The calibration belongs to a different image.")
    return replace(image, pixels=blend(image.pixels, annotation.x, annotation.y, annotation.rgba))


def _samples(canvas: QImage) -> np.ndarray:
    """View tightly packed RGBA8888 pixels for the lifetime of the QImage."""
    return np.frombuffer(canvas.bits(), np.uint8).reshape(canvas.height(), canvas.width(), 4)


def check_overlay_size(info: ImageInfo) -> None:
    """Check Qt's active PNG readback limit before publishing either file."""
    # The transparent canvas is RGBA8888 regardless of source channels or depth.
    # Qt reports MiB. Zero disables this check in the reader.
    limit = QImageReader.allocationLimit()
    if limit > 0 and info.width * info.height * 4 > limit * 2**20:
        raise ImageError(f"PNG exceeds Qt’s {limit} MiB verification limit. Turn off the overlay to export TIFF.")


def save_overlay(annotation: Annotation, path: str | Path, *, overwrite: bool = False, protected=()) -> Path:
    """Publish a native-size transparent PNG after checking every decoded sample."""
    target = Path(path).absolute()
    if target.suffix.lower() != ".png":
        raise ImageError("Choose a .png destination.")
    info = annotation.info
    check_overlay_size(info)
    with verified_outputs(info, [target], overwrite=overwrite, protected=protected) as staged:
        _write_overlay(annotation, staged[0])
    return target


def _write_overlay(annotation, temporary):
    info = annotation.info
    canvas = QImage(info.width, info.height, QImage.Format_RGBA8888)
    if canvas.isNull():
        raise ImageError("Insufficient memory for a full-size RGBA overlay.")
    canvas.fill(0)
    _samples(canvas)[annotation.region] = annotation.rgba
    if not canvas.save(temporary, "PNG"):
        raise ImageError("Could not encode PNG overlay.")
    check = QImage(temporary).convertToFormat(QImage.Format_RGBA8888)
    if check.size() != canvas.size() or not np.array_equal(_samples(check), _samples(canvas)):
        raise ImageError("PNG verification failed. Check memory and Qt image size limits.")


def overlay_path(target: Path) -> Path:
    return target.with_name(target.stem + "_overlay.png")


def record_path(target: Path) -> Path:
    return target.with_name(target.stem + ".microfig.json")


def export(image: Image, annotation: Annotation, target: str | Path, *, compression: str = "none",
           overlay: bool = False, overwrite: bool = False, protected=(), destinations=None,
           record: Callable[[dict[Path, bytes]], bytes] | None = None) -> tuple[Path, ...]:
    """Verify all requested files before publishing any of them.

    The record function receives the final paths with their digests. Its bytes are published last.
    """
    if image.info != annotation.info:
        raise ImageError("The calibration belongs to a different image.")
    target = Path(target).absolute()
    validate_tiff(image, target, compression)
    paths = (target,)
    if overlay:
        check_overlay_size(image.info)
        paths += (overlay_path(target),)
    if record:
        paths += (record_path(target),)
    with verified_outputs(image.info, paths, protected=protected, overwrite=overwrite,
                          destinations=destinations, digest=image.digest) as staged:
        write_tiff(composite(image, annotation), staged[0], compression)
        if overlay:
            _write_overlay(annotation, staged[1])
        if record:
            files = {path: file_digest(Path(temp)) for path, temp in zip(paths, staged[:-1])}
            Path(staged[-1]).write_bytes(record(files))
    return paths
