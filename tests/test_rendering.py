"""Check annotation geometry, transparency and native-depth TIFF samples."""

from dataclasses import replace
from hashlib import sha256

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtGui import QImage

from microfig_studio.calibration import Calibration, Candidate, Spacing
from microfig_studio.image_io import ImageError, load_image
from microfig_studio.rendering import (
    CORNERS, LABELED_WHITE, PUBLICATION_BLACK, Style, composite, export, render, save_overlay,
)


def calibration(image):
    return Calibration((Candidate(image.info, Spacing(0.2, 0.4), "Synthetic field"),))


def decode(path):
    png = QImage(str(path)).convertToFormat(QImage.Format_RGBA8888)
    assert png.hasAlphaChannel()
    return np.frombuffer(png.constBits(), np.uint8).reshape(png.height(), png.width(), 4).copy()


@pytest.mark.parametrize("rgb", [False, True])
@pytest.mark.parametrize("dtype", ["uint8", "uint16"])
def test_matched_exports(qt, paths, rgb, dtype):
    source, output = paths
    shape = (256, 512, 3) if rgb else (256, 512)
    rng = np.random.default_rng(12)
    limit = np.iinfo(dtype).max
    original = rng.integers(0, limit + 1, shape, dtype=dtype)
    tif.imwrite(source, original, photometric="rgb" if rgb else "minisblack")
    before = sha256(source.read_bytes()).digest()
    image = load_image(source)
    color = (23, 193, 164, 255) if rgb else (255, 255, 255, 255)
    style = Style(sizing="px", label=True, font_size=24, gap=5, margin_x=10,
                  margin_y=12, thickness=4, color=color)
    patch = render(calibration(image), 20, style=style)
    tiff, png = export(image, patch, output, overlay=True)
    rgba = decode(png)
    assert rgba.shape == (256, 512, 4)
    # Known bar extent independent of the implementation's patch geometry.
    np.testing.assert_array_equal(rgba[240:244, 402:502], np.broadcast_to(color, (4, 100, 4)))
    assert np.count_nonzero(rgba[240:, :, 3]) == 400
    assert np.any((rgba[..., 3] > 0) & (rgba[..., 3] < 255))
    assert not rgba[rgba[..., 3] == 0].any()
    assert np.array_equal(rgba[patch.region], patch.rgba)

    result = tif.imread(tiff)
    assert result.shape == shape and result.dtype == original.dtype
    clear = rgba[..., 3] == 0
    assert np.array_equal(result[clear], original[clear])
    # Independent float calculation checks all antialiased glyph edges.
    alpha = rgba[..., 3].astype(float) / 255
    ink = rgba[..., :3] if rgb else rgba[..., 0]
    if rgb:
        alpha = alpha[..., None]
    expected = np.rint(original * (1 - alpha) + ink.astype(float) * (limit / 255) * alpha)
    assert np.array_equal(result, expected)
    assert np.array_equal(image.pixels, original)
    assert not image.pixels.flags.writeable
    assert sha256(source.read_bytes()).digest() == before


@pytest.mark.parametrize("corner", CORNERS)
def test_exact_corners(paths, gradient, corner):
    source, output = paths
    tif.imwrite(source, gradient)
    image = load_image(source)
    style = Style(sizing="px", margin_x=2, margin_y=3, thickness=2, corner=corner)
    patch = render(calibration(image), 2000, "nm", style)
    mask = np.zeros_like(gradient, dtype=bool)
    x = 2 if corner.endswith("left") else 19
    y = 3 if corner.startswith("top") else 12
    mask[y:y+2, x:x+10] = True
    png = save_overlay(patch, output.with_suffix(".png"))
    assert np.array_equal(decode(png)[..., 3] > 0, mask)
    result = composite(image, patch).pixels
    assert np.all(result[mask] == np.iinfo(gradient.dtype).max)
    assert np.array_equal(result[~mask], gradient[~mask])


def test_publication_sizing(paths):
    source, _ = paths
    tif.imwrite(source, np.ones((400, 2048), "u1"))
    image = load_image(source)
    style = replace(PUBLICATION_BLACK, thickness=1.5)
    assert style.scale(2048) == pytest.approx(14.45, abs=0.01)
    for preset, height in [(style, 22), (replace(style, panel_mm=100), 11),
                           (replace(style, sizing="%", thickness=1), 20)]:
        patch = render(calibration(image), 50, style=preset)
        assert patch.rgba.shape == (height, 250, 4)
        assert not composite(image, patch).pixels[patch.region].any()


def test_translucent_background_and_label_bounds(qt, paths):
    source, _ = paths
    tif.imwrite(source, np.full((180, 256), 4095, dtype="u2"))
    image = load_image(source)
    style = replace(LABELED_WHITE, sizing="px", font_size=30, gap=4,
                    background=(0, 0, 0, 128), padding=6, thickness=3)
    patch = render(calibration(image), 1, style=style)
    assert patch.rgba.shape[1] > patch.geometry.width_px + 12
    assert np.all(patch.rgba[:6, :, 3] == 128)
    assert composite(image, patch).pixels[patch.y, patch.x] == round(4095 * 127 / 255)
    with pytest.raises(ValueError, match="fit"):
        render(calibration(image), 1, style=replace(style, padding=100))
    with pytest.raises(ValueError, match="fit"):
        render(calibration(image), 1, style=replace(style, font_size=300))


def test_safe_output_and_image_identity(paths, gradient):
    source, output = paths
    tif.imwrite(source, gradient)
    image = load_image(source)
    patch = render(calibration(image), 2)
    target = output.with_name("a_0.5um.tif")
    tiff, png = export(image, patch, target, overlay=True)
    assert tiff == target and png.name == "a_0.5um_overlay.png"
    # An existing overlay stops the export before anything is written.
    tiff.unlink()
    with pytest.raises(FileExistsError):
        export(image, patch, target, overlay=True)
    assert not tiff.exists()
    assert export(image, patch, target) == (tiff,)
    assert export(image, patch, target, overlay=True, overwrite=True, compression="zip") == (tiff, png)
    with pytest.raises(FileExistsError):
        save_overlay(patch, png)
    other = replace(image, info=replace(image.info, path=output))
    with pytest.raises(ImageError, match="different image"):
        export(other, patch, output)


@pytest.mark.parametrize("options", [
    dict(corner="center"), dict(margin_x=-1), dict(margin_y=1000), dict(panel_mm=0),
    dict(thickness=0), dict(thickness=float("nan")), dict(color=(255, 20, 0, 255)),
    dict(background=(255, 20, 0, 100)), dict(color=(255, 255, 255, 0)),
])
def test_invalid_style(paths, options):
    source, _ = paths
    tif.imwrite(source, np.zeros((50, 150), dtype="u1"))
    with pytest.raises(ValueError):
        render(calibration(load_image(source)), 10, style=Style(**options))


def test_png_verification_failure(paths, gradient, monkeypatch):
    source, output = paths
    tif.imwrite(source, gradient)
    patch = render(calibration(load_image(source)), 2)
    # Simulate a codec returning success but writing an empty file.
    monkeypatch.setattr(QImage, "save", lambda *_: True)
    with pytest.raises(ImageError, match="PNG verification"):
        save_overlay(patch, output.with_suffix(".png"))
    assert not list(output.parent.iterdir())


def test_invisible_elements_do_not_change_geometry(paths, gradient):
    source, _ = paths
    tif.imwrite(source, gradient)
    cal = calibration(load_image(source))
    hidden = Style(label=False, gap=500, padding=500, background=(0, 0, 0, 0))
    result = render(cal, 2, style=hidden)
    default = render(cal, 2)
    assert result.region == default.region
    assert np.array_equal(result.rgba, default.rgba)


@pytest.mark.parametrize("corner", CORNERS)
def test_bar_stays_on_margin_under_wide_label(qt, paths, corner):
    source, _ = paths
    tif.imwrite(source, np.zeros((200, 400), dtype="u1"))
    image = load_image(source)
    style = Style(sizing="px", label=True, font_size=40, margin_x=7, margin_y=5, corner=corner)
    patch = render(calibration(image), 2, style=style)
    assert patch.rgba.shape[1] > patch.geometry.width_px
    # The bottom row holds only the 10 px bar, flush with the corner margin.
    bar = np.nonzero(patch.rgba[-1, :, 3])[0] + patch.x
    assert len(bar) == 10
    assert bar[0] == 7 if corner.endswith("left") else bar[-1] == 400 - 7 - 1
    ink = np.nonzero(patch.rgba[..., 3].any(0))[0] + patch.x
    assert ink[0] >= 7 and ink[-1] <= 400 - 7 - 1


def test_label_height_does_not_depend_on_unit(qt, paths):
    source, _ = paths
    tif.imwrite(source, np.zeros((200, 400), dtype="u1"))
    image = load_image(source)
    style = Style(sizing="px", label=True, font_size=40, gap=4)
    heights = {render(calibration(image), length, unit, style).rgba.shape[0]
               for length, unit in [(10, "µm"), (10000, "nm"), (0.01, "mm")]}
    assert len(heights) == 1
