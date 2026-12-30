"""Describe an export so that the original and this record are enough to make it again."""

from base64 import b64decode, b64encode
from dataclasses import asdict, replace
from datetime import UTC, date, datetime
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path

import numpy as np
from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QImage

from .image_io import ImageError, load_image
from .models import Image
from .profiles import LIMIT, _once, _style
from .rendering import Annotation, blend

FORMAT, RECORD_VERSION = "microfig-export", 1


def _app_version():
    try:
        return version("microfig-studio")
    except PackageNotFoundError:  # A source checkout that was never installed
        return ""


def _png(rgba: np.ndarray) -> str:
    """Store the drawn bar and label. Text can look different with another font or Qt version."""
    height, width = rgba.shape[:2]
    samples, stored = rgba.tobytes(), QByteArray()
    buffer = QBuffer(stored)
    buffer.open(QIODevice.WriteOnly)
    if not QImage(samples, width, height, width * 4, QImage.Format_RGBA8888).save(buffer, "PNG"):
        raise ImageError("Could not store the scale bar in the export record.")
    return b64encode(stored.data()).decode()


def _picture(bar) -> np.ndarray:
    image = QImage.fromData(b64decode(bar["image"], validate=True), "PNG")
    if image.isNull():
        raise ValueError("The scale bar picture cannot be read.")
    image = image.convertToFormat(QImage.Format_RGBA8888)
    return np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.width(), 4).copy()


def encode_record(annotation: Annotation, digest: bytes, files: dict[Path, bytes], *, compression: str,
                  profile=None, title: str = "") -> bytes:
    """Files are the published paths with their digests, TIFF first. Leave out folders, notes and collections."""
    info, used, bar = annotation.info, annotation.candidate, annotation.geometry
    outputs = [dict(role="overlay" if index else "image", name=path.name, sha256=value.hex())
               for index, (path, value) in enumerate(files.items())]
    outputs[0]["compression"] = compression
    data = dict(
        format=FORMAT, version=RECORD_VERSION, app_version=_app_version(),
        created=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        source=dict(name=info.path.name, sha256=digest.hex(), width=info.width, height=info.height,
                    channels=info.channels, dtype=info.dtype, photometric=info.photometric.lower()),
        calibration=dict(
            x_um_per_px=used.spacing.x, y_um_per_px=used.spacing.y, method=used.source, history=used.history,
            crop_size=used.crop_size,
            metadata_um_per_px=None if info.spacing_x_um is None else [info.spacing_x_um, info.spacing_y_um],
            profile=profile and dict(id=profile.profile_id, name=title or profile.name, instrument=profile.instrument,
                                     objective=profile.objective, zoom=profile.zoom, verified_on=profile.verified_on)),
        bar=dict(length=annotation.length, unit=annotation.unit, width_px=bar.width_px, drawn_um=bar.effective_um,
                 x=annotation.x, y=annotation.y, style=asdict(annotation.style), font=annotation.font,
                 image=_png(annotation.rgba)),
        outputs=outputs)
    raw = json.dumps(data, default=date.isoformat, allow_nan=False, indent=2, ensure_ascii=False).encode()
    if not np.array_equal(_picture(read_record(raw)["bar"]), annotation.rgba):
        raise ImageError("Export record verification failed. No output published.")
    return raw


def read_record(raw: bytes) -> dict:
    """Check everything that rebuilding relies on."""
    try:
        if len(raw) > LIMIT:
            raise ValueError("The file is too large.")
        data = json.loads(raw, object_pairs_hook=_once)
        if data["format"] != FORMAT:
            raise ValueError("This is another kind of file.")
        if type(data["version"]) is not int or data["version"] != RECORD_VERSION:
            raise ValueError(f"Unsupported version {data['version']}. This app supports version {RECORD_VERSION}.")
        source, bar = data["source"], data["bar"]
        if len(bytes.fromhex(source["sha256"])) != 32:
            raise ValueError("Invalid checksum.")
        if any(type(n) is not int or n < 0 for n in (source["width"], source["height"], bar["x"], bar["y"])):
            raise ValueError("Expected whole pixel counts.")
        _style(dict(bar["style"]))
        height, width = _picture(bar).shape[:2]
        if bar["x"] + width > source["width"] or bar["y"] + height > source["height"]:
            raise ValueError("The scale bar reaches outside the image.")
        if not all(isinstance(output["name"], str) for output in data["outputs"]):
            raise ValueError("Invalid list of outputs.")
        return data
    except (AttributeError, KeyError, TypeError, RecursionError, ValueError) as error:
        raise ValueError(f"Invalid MicroFig record. {error}") from error


def rebuild(record: dict, source: Path) -> Image:
    """Make the exported pixels again. The caller chooses the original, never the record."""
    image = load_image(source)
    info, expected, bar = image.info, record["source"], record["bar"]
    if image.digest.hex() != expected["sha256"].lower() or (info.width, info.height) != (
            expected["width"], expected["height"]):
        raise ImageError(f"{Path(source).name} is not the original of this record.")
    return replace(image, pixels=blend(image.pixels, bar["x"], bar["y"], _picture(bar)))
