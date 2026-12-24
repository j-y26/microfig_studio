"""Generate a synthetic test pattern and matched exports without reading lab data."""

from pathlib import Path
from tempfile import mkdtemp

import numpy as np
import tifffile
from PySide6.QtGui import QGuiApplication, QImage

from microfig_studio.calibration import Calibration, Candidate, Spacing
from microfig_studio.image_io import load_image
from microfig_studio.rendering import LABELED_WHITE, export, render


def pattern() -> np.ndarray:
    """Synthetic fluorescent rings at known intervals for visual alignment checks."""
    y, x = np.indices((640, 960), dtype=float)
    row = np.floor((y + 12) / 112)
    dx = (x + row * 64) % 128 - 64
    dy = (y + 12) % 112 - 56
    radius = np.hypot(dx, dy)
    # Leave the last grid position vacant for the label and bar.
    radius[(row == 5) & (x >= 832)] = np.inf
    # The bright annulus and central spot exercise separate RGB channels.
    ring = np.exp(-((radius - 36) / 2.8) ** 2)
    halo = np.exp(-((radius - 36) / 10) ** 2)
    spot = np.exp(-(radius / 12) ** 2)
    light = 0.5 + 0.5 * np.cos(x / 210 - y / 170)
    green = (0.8 * ring + 0.2 * halo) * (0.3 + 0.7 * light)
    blue = spot * (1 - 0.5 * light)
    return np.stack([4 + 75 * blue, 10 + 225 * green + 70 * blue,
                     20 + 170 * green + 228 * blue], axis=-1).astype(np.uint8)


def main():
    app = QGuiApplication.instance() or QGuiApplication(["demo", "-platform", "offscreen"])  # keep Qt alive
    root = Path("outputs")
    root.mkdir(exist_ok=True)
    folder = Path(mkdtemp(prefix="step3-", dir=root))
    source = folder / "original" / "rings.tif"
    source.parent.mkdir()
    tifffile.imwrite(source, pattern(), photometric="rgb")
    image = load_image(source)
    # Synthetic scale only. One horizontal ring interval represents 16 µm.
    calibration = Calibration((Candidate(image.info, Spacing(0.125), "Synthetic grid"),))
    patch = render(calibration, 16, style=LABELED_WHITE)
    annotated, _ = export(image, patch, folder / "rings_scaled_16um.tif", overlay=True)

    # A browser-friendly preview of the decoded 8-bit demo TIFF.
    rgb = tifffile.imread(annotated)
    preview = QImage(rgb.data, image.info.width, image.info.height, rgb.strides[0], QImage.Format_RGB888)
    if not preview.save(str(folder / "preview.png")):
        raise OSError("Failed to save the demo preview.")
    print(folder)


if __name__ == "__main__":
    main()
