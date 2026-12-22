"""Exercise the actual Qt widgets against temporary synthetic TIFFs."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox


@pytest.mark.parametrize("rgb", [False, True])
def test_open_preview(window, paths, gradient, rgb, monkeypatch, qt):
    source, _ = paths
    arr = np.stack([gradient, gradient[::-1], gradient[:, ::-1]], -1) if rgb else gradient
    tif.imwrite(source, arr, photometric="rgb" if rgb else "minisblack")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), "TIFF"))
    QTest.keyClick(window, Qt.Key_O, Qt.ControlModifier)
    qt.processEvents()
    assert window.image.info.path == source.resolve()
    assert window.image.info.spacing_x_um is None
    assert window.viewer.fitting
    assert window.range_button.isVisible() == (arr.itemsize == 2)
    # Check a non-aligned scanline width and RGB order as well as sample depth.
    for x, y in [(0, 0), (13, 10), (30, 16)]:
        expected = np.rint(arr[y, x].astype(float) / (257 if arr.itemsize == 2 else 1))
        assert np.all(window.viewer.frame.pixelColor(x, y).getRgb()[:3] == expected)
    np.testing.assert_array_equal(window.image.pixels, arr, strict=True)


def test_range_is_preview_only(window, paths, monkeypatch):
    source, _ = paths
    samples = np.arange(4096, dtype="uint16").reshape(64, 64)
    tif.imwrite(source, samples)
    original = source.read_bytes()
    assert window.open_path(source)
    view = window.viewer
    view.native()
    # 16-bit images open fitted to the observed range, and the footer says so.
    assert view.frame.pixelColor(63, 63).red() == 255
    assert "Preview 0–4095" in window.status.text()
    assert (window.low.value(), window.high.value()) == (0, 4095)
    window.range_button.click()
    window.display(0, 65535)
    assert view.frame.pixelColor(63, 63).red() == 16
    assert "Preview" not in window.status.text()
    window.fit_intensity()
    assert view.frame.pixelColor(63, 63).red() == 255
    window.display(1000, 2000)
    assert view.frame.pixelColor(0, 0).red() == 0
    assert view.frame.pixelColor(28, 23).red() == 128
    assert view.frame.pixelColor(63, 63).red() == 255
    assert not view.fitting
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    window.display(900, 900)
    assert warnings and window.low.value() == 1000
    np.testing.assert_array_equal(window.image.pixels, samples, strict=True)
    assert original == source.read_bytes()
    window.display(0, 65535)
    window.open_path(source)
    assert "Preview 0–4095" in window.status.text()
    assert view.frame.pixelColor(63, 63).red() == 255


@pytest.mark.parametrize("value", [0, 700, 65535])
def test_uniform_image_fits_without_warning(window, paths, monkeypatch, value):
    source, _ = paths
    tif.imwrite(source, np.full((16, 16), value, dtype="uint16"))
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    assert window.open_path(source)
    window.fit_intensity()
    low, high = window.low.value(), window.high.value()
    assert not warnings and 0 <= low < high <= 65535 and low <= value <= high


def test_zoom_pan_and_focus(window, paths, qt):
    source, _ = paths
    tif.imwrite(source, np.zeros((480, 640), dtype="uint8"))
    window.open_path(source)
    view = window.viewer
    qt.processEvents()
    point = QPointF(140, 160)
    pos = (point - view.origin) / view.scale
    old = view.scale
    wheel = QWheelEvent(point, point, QPoint(), QPoint(0, 120), Qt.NoButton,
                        Qt.NoModifier, Qt.NoScrollPhase, False)
    qt.sendEvent(view, wheel)
    assert view.scale > old
    assert ((point - view.origin) / view.scale - pos).manhattanLength() < 1e-6
    QTest.keyClick(view, Qt.Key_1, Qt.ControlModifier)
    assert view.scale * view.devicePixelRatioF() == pytest.approx(1)
    old_origin = QPointF(view.origin)
    QTest.mousePress(view, Qt.LeftButton, pos=QPoint(10, 10))
    QTest.mouseMove(view, QPoint(50, 30))
    QTest.mouseRelease(view, Qt.LeftButton, pos=QPoint(50, 30))
    assert view.origin == old_origin + QPointF(40, 20)
    QTest.keyClick(view, Qt.Key_Z)
    assert view.zoom_tool
    QTest.mouseClick(view, Qt.LeftButton)
    assert view.scale * view.devicePixelRatioF() == pytest.approx(1.25)
    QTest.mouseDClick(view, Qt.LeftButton)
    assert view.fitting
    for show in [True, False]:
        if not show:
            QTest.keyClick(view, Qt.Key_I)
        QTest.keyClick(view, Qt.Key_Tab)
        assert not window.tools.isVisible() and not window.inspector.isVisible()
        QTest.keyClick(view, Qt.Key_Tab)
        assert window.tools.isVisible() and window.inspector.isVisible() == show
    window.restore.click()
    assert window.inspector.isVisible()


def test_drop_and_rejected_open(window, paths, qt, monkeypatch):
    source, bad = paths
    tif.imwrite(source, np.zeros((24, 31), "u1"))
    bad.write_bytes(b"invalid")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(source))])
    args = (Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    enter = QDragEnterEvent(QPoint(150, 120), *args)
    qt.sendEvent(window, enter)
    assert enter.isAccepted()
    drop = QDropEvent(QPointF(150, 120), *args)
    qt.sendEvent(window, drop)
    assert drop.isAccepted()
    previous = window.image
    assert previous.info.path == source.resolve()
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args))
    assert not window.open_path(bad)
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    window.dropEvent(QDropEvent(QPointF(150, 120), *args))
    assert len(warnings) == 2
    assert window.image is previous


def test_dark_image_boundary(window, paths, qt):
    """Check all four edges in physical screen pixels, including HiDPI."""
    source, _ = paths
    tif.imwrite(source, np.zeros((80, 120), dtype="uint8"))
    assert window.open_path(source)
    view = window.viewer
    qt.processEvents()
    view.native()
    view.origin = QPointF(20, 20)
    screen = view.grab().toImage()
    ratio = screen.devicePixelRatio()
    start = round(20 * ratio)
    for dx, dy in [(1, 0), (0, 1)]:
        length = 120 if dx else 80

        def color(offset):
            return screen.pixelColor(start + 10 * dy + offset * dx,
                                     start + 10 * dx + offset * dy).name()

        assert color(-round(3 * ratio)) == color(length + round(3 * ratio)) == "#303236"
        assert color(-1) == color(length) == "#62666c"
        assert color(0) == color(length - 1) == "#000000"
