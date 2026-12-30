"""Exercise the actual Qt widgets against temporary synthetic TIFFs."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QEvent, QLineF, QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox

from microfig_studio.profiles import TEXT_SIZES


def hover(view, point, buttons=Qt.NoButton):
    """Move over the canvas. QTest.mouseMove would move the real pointer on Windows, with uncertain timing."""
    position = QPointF(point)
    QApplication.sendEvent(view, QMouseEvent(QEvent.MouseMove, position, view.mapToGlobal(position),
                                             Qt.NoButton, buttons, Qt.NoModifier))


@pytest.mark.parametrize("rgb", [False, True])
def test_open_preview(window, paths, gradient, rgb, monkeypatch, qt):
    source, _ = paths
    arr = np.stack([gradient, gradient[::-1], gradient[:, ::-1]], -1) if rgb else gradient
    tif.imwrite(source, arr, photometric="rgb" if rgb else "minisblack")
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: ([str(source)], "TIFF"))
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


@pytest.mark.parametrize("rgb", [False, True])
@pytest.mark.parametrize("dtype", ["uint8", "uint16"])
def test_thumbnail_limits_qt_input(paths, monkeypatch, rgb, dtype):
    from microfig_studio.image_io import load_image
    from microfig_studio.ui import viewer

    source, _ = paths
    pixels = np.zeros((513, 1025, 3) if rgb else (513, 1025), dtype)
    pixels[:] = [255, 128, 0] if rgb else 128
    if pixels.itemsize == 2:
        pixels *= 257
    tif.imwrite(source, pixels)
    image = load_image(source)
    display = viewer._display_image

    def bounded(samples, limits):
        assert max(samples.shape[:2]) <= 320
        return display(samples, limits)

    monkeypatch.setattr(viewer, "_display_image", bounded)
    icon = viewer.thumbnail(image)
    assert (icon.width(), icon.height()) == (80, 40)
    expected = (255, 128, 0) if rgb else (128, 128, 128)
    assert icon.pixelColor(79, 39).getRgb()[:3] == expected
    np.testing.assert_array_equal(image.pixels, pixels)


def test_range_is_preview_only(window, paths, monkeypatch):
    source, _ = paths
    samples = np.arange(4096, dtype="uint16").reshape(64, 64)
    tif.imwrite(source, samples)
    original = source.read_bytes()
    assert window.open_path(source)
    view = window.viewer
    view.native()
    # A brightest sample of 4095 opens as 12-bit data at 0–4095, not a custom range.
    assert view.frame.pixelColor(63, 63).red() == 255
    assert window.status.text().startswith("12-bit data")
    assert (window.low.value(), window.high.value()) == (0, 4095)
    assert window.depth_choice.currentText() == "12-bit · 0–4095"
    window.range_button.click()
    # Choosing a depth shows its full range.
    window.depth_choice.setCurrentIndex(2)
    window.depth_choice.activated.emit(2)
    assert view.frame.pixelColor(63, 63).red() == 16
    assert "Preview" not in window.status.text() and "bit data" not in window.status.text()
    window.depth_choice.setCurrentIndex(0)
    window.depth_choice.activated.emit(0)
    assert view.frame.pixelColor(63, 63).red() == 255
    window.display(1000, 2000)
    assert "Preview 1000–2000" in window.status.text()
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
    assert window.close_all() and window.open_path(source)
    assert window.status.text().startswith("12-bit data")
    assert view.frame.pixelColor(63, 63).red() == 255


@pytest.mark.parametrize("peak, depth", [(0, 12), (900, 12), (4095, 12), (4096, 14),
                                         (16383, 14), (16384, 16), (65535, 16)])
def test_bit_depth_default(window, paths, peak, depth):
    source, _ = paths
    samples = np.zeros((8, 8), dtype="uint16")
    samples[0, 0] = peak
    tif.imwrite(source, samples)
    assert window.open_path(source)
    assert window.limits == (0, 2 ** depth - 1) and window.depth == depth
    assert ("bit data" in window.status.text()) == (depth < 16)


def test_fit_intensity_differs_from_depth_default(window, paths):
    source, _ = paths
    tif.imwrite(source, np.linspace(800, 3300, 64, dtype="uint16").reshape(8, 8))
    assert window.open_path(source)
    assert window.limits == (0, 4095)
    window.fit_intensity()
    assert window.limits == (800, 3300) and "Preview 800–3300" in window.status.text()
    assert window.viewer.frame.pixelColor(7, 7).red() == 255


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
    hover(view, QPoint(50, 30), Qt.LeftButton)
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
        assert not any(w.isVisible() for w in (window.tools, window.rail, window.inspector))
        QTest.keyClick(view, Qt.Key_Tab)
        assert window.tools.isVisible() and window.inspector.isVisible() == show
    window.info_tab.click()
    assert window.inspector.isVisible() and window.info_tab.isChecked()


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


def test_live_range_and_keep_for_next_image(window, paths, qt):
    source, _ = paths
    tif.imwrite(source, np.arange(4096, dtype="uint16").reshape(64, 64))
    assert window.open_path(source)
    view = window.viewer
    window.range_button.click()
    # Typing a limit applies on Enter, without an Apply button.
    window.low.setValue(1000)
    window.high.setValue(2000)
    window.high.editingFinished.emit()
    assert view.frame.pixelColor(28, 23).red() == 128
    assert "Preview 1000–2000" in window.status.text()
    # An inverted range is reported inline and leaves the preview unchanged.
    window.low.setValue(2500)
    window.low.editingFinished.emit()
    assert window.range_message.isVisible()
    assert window.limits == (1000, 2000) and view.frame.pixelColor(28, 23).red() == 128
    window.low.setValue(1000)
    window.low.editingFinished.emit()
    assert not window.range_message.isVisible()

    window.keep_range.click()
    assert "Preview 1000–2000 (kept)" in window.status.text()
    eight_bit = source.with_name("eight.tif")
    tif.imwrite(eight_bit, np.zeros((8, 8), dtype="uint8"))
    other = source.with_name("other.tif")
    tif.imwrite(other, np.full((8, 8), 1500, dtype="uint16"))
    # An 8-bit image in between does not reset the kept range.
    assert window.open_path(eight_bit) and window.open_path(other)
    assert window.limits == (1000, 2000)
    assert view.frame.pixelColor(0, 0).red() == 128
    assert "(kept)" in window.status.text()
    window.keep_range.click()
    assert window.close_all() and window.open_path(other)
    assert window.limits == (0, 4095) and "(kept)" not in window.status.text()


def test_reference_trace_and_cancel(window, paths, qt):
    assert not window.reference_tool.isEnabled()
    tif.imwrite(paths[0], np.zeros((256, 512), "u1"), metadata=None)
    assert window.open_path(paths[0])
    view, ref = window.viewer, window.reference
    view.setFocus()
    QTest.keyClick(view, Qt.Key_C)
    qt.processEvents()
    assert ref.isVisible() and view.reference_tool
    ref.distance.setText("10")
    view.native()
    start = view.rect().center() - QPoint(50, 0)
    end = start + QPoint(100, 4)
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, end)
    line = view.reference
    assert line.dy() == 0 and line.length() == pytest.approx(100 / view.scale)
    assert ref.candidate.spacing.x == pytest.approx(10 / line.length())
    assert ref.candidate.spacing.y == ref.candidate.spacing.x
    assert "square pixels" in ref.candidate.source
    assert not window.workspace.current.spacing and view.annotation is None
    view.zoom(2)
    assert view.reference == line
    handle = (view.origin + line.p2() * view.scale).toPoint()
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, handle)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, handle + QPoint(20, 1))
    assert view.reference.p1() == line.p1() and view.reference.length() > line.length()
    ref.pixels.setText("40")
    assert ref.candidate.spacing.x == 0.25
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
    QTest.keyClick(view, Qt.Key_Escape)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, end)
    assert ref.pixels.text() == "40" and view.reference_tool
    QTest.keyClick(view, Qt.Key_Escape)
    assert view.reference.isNull() and window.pan.isChecked() and ref.isHidden()
    assert not window.workspace.current.changed


def test_reference_axes_and_bounds(window, paths):
    tif.imwrite(paths[0], np.zeros((256, 512), "u1"), metadata=None)
    assert window.open_path(paths[0])
    window.reference_tool.click()
    ref, view = window.reference, window.viewer
    ref.distance.setText("10000")
    ref.units.setCurrentText("nm")
    apply = window.calibration.apply_button
    for bad in ("0", "nan", "-5", "inf", "573", ""):  # The image diagonal is 572.4 px
        ref.pixels.setText(bad)
        assert not apply.isEnabled()

    def draw(dx, dy, offset=0):
        start = view.rect().center() + QPoint(offset, offset)
        QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, start + QPoint(dx, dy))

    draw(40, 44)
    assert abs(view.reference.dx()) == pytest.approx(abs(view.reference.dy()))
    assert ref.candidate.spacing.x == ref.candidate.spacing.y and apply.isEnabled()
    # Non-square pixels need both directions, as in manual entry. A diagonal gives neither.
    ref.non_square.click()
    assert not apply.isEnabled() and not ref.pixels.text() and not ref.pixels_y.text()
    ref.clear_button.click()
    assert view.reference.isNull()
    draw(1, 60)
    assert ref.pixels_y.text() and not ref.pixels.text() and not apply.isEnabled()
    ref.pixels_y.setText("20")
    draw(40, 1, offset=-30)
    ref.pixels.setText("513")
    assert not apply.isEnabled()
    ref.pixels.setText("40")
    assert ref.pixels_y.text() == "20" and ref.candidate.spacing.y == 0.5
    # Correcting the shared distance updates both directions. Y can have its own.
    ref.distance.setText("20000")
    assert (ref.candidate.spacing.x, ref.candidate.spacing.y) == (0.5, 1)
    ref.distance.setText("10000")
    ref.distance_y.setText("5000")
    assert ref.candidate.spacing.y == 0.25
    ref.distance_y.clear()
    apply.click()
    spacing = window.workspace.current.accepted_spacing
    assert (spacing.x, spacing.y) == (0.25, 0.5)
    assert window.calibration.non_square.isChecked() and window.reference.isHidden()
    assert "Reference calibration" in window.calibration.candidate.source
    assert view.reference.isNull() and window.workspace.current.ready


def test_reference_accepts_a_slight_tilt(window, paths):
    tif.imwrite(paths[0], np.zeros((256, 512), "u1"), metadata=None)
    assert window.open_path(paths[0])
    window.reference_tool.click()
    ref = window.reference
    ref.distance.setText("100")
    ref.drawn(QLineF(10, 10, 410, 13))
    assert ref.angle.text() == "Angle -0.4°"
    assert ref.candidate.spacing.x == pytest.approx(0.25, rel=1e-4)
    # The traced length moves to the axis it describes when the pixels turn out not to be square.
    ref.drawn(QLineF(10, 10, 12, 210))
    ref.non_square.click()
    assert not ref.pixels.text() and float(ref.pixels_y.text()) == pytest.approx(200, rel=1e-3)
    ref.drawn(QLineF(410, 13, 10, 10))
    assert ref.candidate.spacing.x == pytest.approx(0.25, rel=1e-4)
    assert ref.candidate.spacing.y == pytest.approx(0.5, rel=1e-3)
    ref.non_square.click()
    assert ref.candidate.spacing.x == ref.candidate.spacing.y and not ref.pixels_y.text()


def test_reference_cursor_and_precision(window, paths, qt):
    tif.imwrite(paths[0], np.zeros((256, 512), "u1"), metadata=None)
    assert window.open_path(paths[0])
    window.reference_tool.click()
    view = window.viewer
    start = view.rect().center()

    def drag(length):
        QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, start)
        QTest.mouseRelease(view, Qt.LeftButton, Qt.ShiftModifier, start + QPoint(length, 0))

    drag(60)
    assert view.imprecise
    view.zoom(2)
    assert view.imprecise  # Zooming alone does not improve an existing trace
    window.reference.clear_button.click()
    drag(120)
    assert not view.imprecise
    end = (view.origin + view.reference.p2() * view.scale).toPoint()
    assert view.cursor().shape() == Qt.PointingHandCursor  # The pointer rests on the end just drawn
    for point, shape in ((end + QPoint(0, 40), Qt.CrossCursor), (end, Qt.PointingHandCursor)):
        hover(view, point)
        assert view.cursor().shape() == shape
    # An end in the image corner is a valid fixed end, although Qt calls (0, 0) null.
    view.reference = QLineF(0, 0, 200, 0)
    handle = (view.origin + view.reference.p2() * view.scale).toPoint()
    QTest.mousePress(view, Qt.LeftButton, Qt.NoModifier, handle)
    assert view.anchor == QPointF(0, 0)
    QTest.mouseRelease(view, Qt.LeftButton, Qt.NoModifier, handle)
    window.pan.click()
    hover(view, end)
    assert view.cursor().shape() == Qt.OpenHandCursor


@pytest.mark.parametrize("percent", TEXT_SIZES)
def test_reference_text_fits(window, paths, qt, percent):
    tif.imwrite(paths[0], np.zeros((256, 512), "u1"), metadata=None)
    assert window.open_path(paths[0])
    window.text_sizes[percent].trigger()
    window.reference_tool.click()
    ref = window.reference
    ref.non_square.click()
    ref.distance.setText("100")
    for line in (QLineF(10, 10, 410, 10), QLineF(10, 10, 10, 210)):
        ref.drawn(line)
    for _ in range(5):
        qt.processEvents()
    try:
        assert ref.width() <= window.inspector.viewport().width()
        for text in ref.findChildren(QLabel):
            needed = text.heightForWidth(text.width()) if text.wordWrap() else text.sizeHint().height()
            assert text.height() >= needed, text.text()
            assert text.wordWrap() or text.width() >= text.sizeHint().width(), text.text()
    finally:
        window.text_sizes[100].trigger()
