"""Single-image editing and export through the real inspector and worker."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QColorDialog, QFileDialog, QMessageBox

from microfig_studio.rendering import CORNERS


@pytest.fixture
def editor(window, paths, qt):
    source, _ = paths
    # Restricted 16-bit range makes accidental 8-bit preview export obvious.
    tif.imwrite(source, np.arange(256 * 512, dtype="uint16").reshape(256, 512) % 4096)
    assert window.open_path(source)
    QTest.keyClick(window.viewer, Qt.Key_B)
    qt.processEvents()
    assert window.editor.isVisible()
    return window.editor


def test_manual_units_and_suggestion(window, editor, qt):
    assert window.viewer.annotation is None and not window.export_button.isEnabled()
    editor.calibrate.click()
    assert window.calibration.isVisible() and not editor.isVisible()
    QTest.keyClicks(window.calibration.x, "0.2")
    QTest.keyClick(window.calibration.x, Qt.Key_Tab)
    assert not window.focus_mode
    assert editor.annotation.geometry.width_px == 100
    assert "20" in editor.length.placeholderText()
    window.calibration.non_square.click()
    window.calibration.y.setText("0.5")
    assert "Non-square" in editor.message.text()
    window.calibration.next_button.click()
    assert editor.isVisible() and not window.calibration.isVisible()
    assert editor.calibrate.isHidden()
    editor.length.setText("16")
    for unit in ["nm", "mm", "µm"]:
        editor.units.setCurrentText(unit)
        assert editor.annotation.geometry.requested_um == 16
        assert editor.annotation.geometry.width_px == 80
    window.calibration_tab.click()
    window.calibration.x.setText("0.125")
    window.bar_tab.click()
    assert editor.annotation.geometry.width_px == 128
    editor.length.clear()
    assert editor.annotation.geometry.requested_um == 10
    window.info_tab.click()
    assert "Pixel size not set" not in window.status.text()
    assert window.viewer.annotation is editor.annotation
    window.toggle_info()
    window.bar_tool.click()
    qt.processEvents()
    assert window.inspector.isVisible() and editor.isVisible()


def test_no_stale_bar(window, editor, paths):
    window.calibration.x.setText("0.25")
    window.calibration.non_square.click()
    window.calibration.y.setText("0.25")
    for edit, value in [(window.calibration.x, ""), (window.calibration.x, "-1"), (window.calibration.y, "nan"),
                        (editor.length, "abc"), (editor.length, "0"), (editor.length, "999")]:
        previous = edit.text()
        edit.setText(value)
        assert window.viewer.annotation is None and not window.export_button.isEnabled()
        edit.setText(previous)
        assert window.export_button.isEnabled()
    editor.visible_bar.click()
    assert window.viewer.annotation is None and not window.export_button.isEnabled()
    editor.visible_bar.click()
    editor.sizes["margin_x"].setValue(1000)
    assert "fit" in editor.message.text() and not window.export_button.isEnabled()
    editor.reset_button.click()
    assert window.export_button.isEnabled()
    editor.label.click()
    other = paths[0].with_name("another.tif")
    tif.imwrite(other, np.ones((256, 512), dtype="uint8"))
    assert window.open_path(other)
    assert window.calibration.x.text() == window.calibration.y.text() == editor.length.text() == ""
    assert window.viewer.annotation is None and not window.export_button.isEnabled()
    assert editor.label.isChecked()


def test_style_and_placement(editor, window, monkeypatch):
    window.calibration.x.setText("0.2")
    white, black = editor.color.group.buttons()[:2]
    black.click()
    assert np.all(editor.annotation.rgba[..., :3] == 0)
    white.click()
    # Dependent settings stay hidden until they can affect the bar.
    assert not editor.main.isRowVisible(editor.sizes["font_size"])
    assert not editor.form.isRowVisible(editor.sizes["padding"])
    editor.label.click()
    assert editor.main.isRowVisible(editor.sizes["font_size"])
    editor.sizing.setCurrentText("px")
    editor.sizes["margin_x"].setValue(3)
    editor.sizes["margin_y"].setValue(3)
    editor.backdrop.click()
    assert editor.form.isRowVisible(editor.sizes["padding"])
    editor.bold.click()
    for index, corner in enumerate(CORNERS):
        editor.corner.group.button(index).click()
        patch = editor.annotation
        h, w = patch.rgba.shape[:2]
        assert patch.x == (3 if corner.endswith("left") else 512 - 3 - w)
        assert patch.y == (3 if corner.startswith("top") else 256 - 3 - h)
        assert patch.rgba[0, 0, 3] == 160
        assert patch.geometry.width_px == 100
    # A custom color becomes the matching gray on a grayscale image.
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor(10, 100, 50, 200))
    editor.color.custom.click()
    assert editor.color.rgba() == (67, 67, 67, 200) and editor.color.custom.isChecked()
    assert window.export_button.isEnabled()
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor())
    editor.color.custom.click()
    assert editor.color.rgba() == (67, 67, 67, 200) and editor.color.custom.isChecked()
    white.click()
    assert editor.color.rgba() == (255, 255, 255, 255) and white.isChecked()


def test_rgb_keeps_custom_color_and_gray_converts_it(window, editor, paths, monkeypatch):
    rgb = paths[0].with_name("rgb.tif")
    tif.imwrite(rgb, np.zeros((256, 512, 3), dtype="uint8"), photometric="rgb")
    assert window.open_path(rgb)
    window.calibration.x.setText("0.2")
    monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor(23, 193, 164))
    editor.color.custom.click()
    bar = editor.annotation.rgba
    assert tuple(bar[-1, -1]) == (23, 193, 164, 255)
    # Appearance follows the next image, converted for grayscale.
    assert window.close_all() and window.open_path(paths[0])
    assert editor.color.rgba() == (139, 139, 139, 255)


def run_export(window, folder, mode, qt, monkeypatch):
    messages = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))
    monkeypatch.setattr(QMessageBox, "information", lambda _, title, msg: messages.append((title, msg)))
    monkeypatch.setattr(QMessageBox, "warning", lambda _, title, msg: messages.append((title, msg)))
    action = window.export_button.menu().actions()[mode]
    action.trigger()
    if folder:
        assert not window.export_button.isEnabled()
        assert window.job.wait(5000)
        qt.processEvents()
    assert window.job is None and window.export_button.isEnabled()
    return messages


@pytest.mark.parametrize("mode", [0, 1, 2])
def test_export_matches_preview(window, editor, paths, qt, monkeypatch, mode):
    source, output = paths
    original = source.read_bytes()
    window.fit_intensity()
    window.calibration.x.setText("0.2")
    editor.sizing.setCurrentText("px")
    for key, value in [("thickness", 4), ("margin_x", 3), ("margin_y", 3)]:
        editor.sizes[key].setValue(value)
    patch = editor.annotation
    window.viewer.native()
    window.viewer.origin = QPointF(10, 10)
    qt.processEvents()
    screen = window.viewer.grab().toImage()
    origin = round(10 * screen.devicePixelRatio())
    assert screen.pixelColor(origin + patch.x, origin + patch.y).red() == 255
    assert screen.pixelColor(origin + patch.x - 1, origin + patch.y).red() != 255
    assert window.viewer.annotation is patch
    folder = output.parent
    result = run_export(window, folder, mode, qt, monkeypatch)
    assert result[0][0] == "Export verified"
    tiff = folder / f"{source.stem}_sb.tif"
    png = folder / f"{source.stem}_overlay.png"
    assert tiff.exists() == (mode != 1)
    assert png.exists() == (mode != 0)
    mask = np.zeros((256, 512), dtype=bool)
    mask[249:253, 409:509] = True
    if png.exists():
        canvas = QImage(str(png)).convertToFormat(QImage.Format_RGBA8888)
        rgba = np.frombuffer(canvas.constBits(), dtype=np.uint8).reshape(256, 512, 4)
        assert np.array_equal(rgba[..., 3] > 0, mask)
    if tiff.exists():
        samples = tif.imread(tiff)
        assert np.all(samples[mask] == 65535)
        np.testing.assert_array_equal(samples[~mask], window.image.pixels[~mask], strict=True)
    assert source.read_bytes() == original


def test_cancel_and_blocked_destination(window, editor, paths, qt, monkeypatch):
    window.calibration.x.setText("0.2")
    assert not run_export(window, "", 2, qt, monkeypatch)
    source, _ = paths
    result = run_export(window, source.parent, 2, qt, monkeypatch)
    assert result[0][0] == "Export incomplete" and "source folder" in result[0][1]
    assert list(source.parent.iterdir()) == [source]


def test_calibration_and_appearance_are_independent(window, editor):
    window.calibration_tab.click()
    calibration = window.calibration
    assert calibration.isVisible() and not editor.isVisible()
    calibration.x.setText("0.25")
    calibration.y.setText("0.32")
    calibration.next_button.click()
    editor.length.setText("15")
    editor.label.click()
    assert (calibration.x.text(), calibration.y.text()) == ("0.25", "0.32")
    assert editor.annotation.geometry.width_px == 60
    style = editor.style_settings()
    patch = editor.annotation
    window.calibration_tab.click()
    assert window.viewer.annotation is patch
    calibration.x.setText("0.125")
    window.bar_tab.click()
    assert editor.style_settings() == style
    assert editor.length.text() == "15"
    assert editor.annotation.geometry.width_px == 120
    window.calibration_tab.click()
    calibration.x.clear()
    assert not calibration.next_button.isEnabled()
    assert not window.export_button.isEnabled()
    window.bar_tab.click()
    assert editor.calibrate.isVisible() and editor.style_settings() == style


def test_unit_text_footer_and_reset_panel(window, editor):
    window.calibration.x.setText("0.2")
    editor.length.setText("16.5")
    editor.units.setCurrentText("nm")
    assert editor.length.text() == "16500"
    assert window.status.text().endswith("16500 nm  ·  83 px")
    editor.units.setCurrentText("mm")
    assert editor.length.text() == "0.0165"
    editor.units.setCurrentText("µm")
    assert editor.length.text() == "16.5"
    editor.length.clear()
    editor.units.setCurrentText("nm")
    assert editor.length.placeholderText() == "Auto · 20000"
    editor.sizes["panel_mm"].setValue(80)
    editor.label.click()
    editor.reset_button.click()
    assert not editor.label.isChecked()
    assert editor.sizes["panel_mm"].value() == 80
    assert editor.style_settings().panel_mm == 80


def test_size_units_convert_without_changing_the_bar(window, editor):
    window.calibration.x.setText("0.2")
    editor.sizes["panel_mm"].setValue(40)
    editor.label.click()
    before = editor.annotation
    panel_row = editor.sizes["panel_mm"]
    for unit in ["px", "%", "pt", "%", "px"]:
        editor.sizing.setCurrentText(unit)
        assert editor.sizes["thickness"].suffix() == f" {unit}"
        assert editor.form.isRowVisible(panel_row) == (unit == "pt")
        after = editor.annotation
        assert (after.x, after.y) == (before.x, before.y)
        np.testing.assert_array_equal(after.rgba, before.rgba)
    # On a 512 px image at 40 mm, 1 pt is 512 * 25.4 / (72 * 40) ≈ 4.52 px.
    assert editor.sizes["thickness"].value() == pytest.approx(4.52)
    editor.reset_button.click()
    assert editor.sizing.currentText() == "px"
    assert editor.annotation.rgba.shape[0] == 5


def test_calibration_units(window, editor):
    calibration = window.calibration
    calibration.units.setCurrentText("nm/px")
    calibration.x.setText("200")
    calibration.non_square.click()
    calibration.y.setText("250")
    assert editor.spacing.x == pytest.approx(0.2) and editor.spacing.y == pytest.approx(0.25)
    editor.length.setText("20")
    assert editor.annotation.geometry.width_px == 100
    calibration.units.setCurrentText("µm/px")
    assert (calibration.x.text(), calibration.y.text()) == ("0.2", "0.25")
    assert editor.annotation.geometry.width_px == 100
    calibration.units.setCurrentText("mm/px")
    assert calibration.x.text() == "0.0002"
    assert editor.spacing.x == pytest.approx(0.2)


def test_one_pixel_size_or_separate_x_and_y(window, editor):
    calibration = window.calibration
    window.calibration_tab.click()
    assert window.calibration_tab.text() == "Calibration"
    assert calibration.x_label.text() == "Pixel size" and not calibration.y.isVisible()
    # One size applies to both axes.
    calibration.x.setText("0.2")
    assert (editor.spacing.x, editor.spacing.y) == (0.2, 0.2)
    # Non-square pixels split the entry into X and Y rows, and Y is then required.
    calibration.non_square.click()
    assert calibration.x_label.text() == "X" and calibration.y.isVisible()
    assert editor.spacing is None and "Y" in calibration.message.text()
    calibration.y.setText("0.4")
    assert (editor.spacing.x, editor.spacing.y) == (0.2, 0.4)
    assert "Non-square" in calibration.message.text()
    calibration.units.setCurrentText("nm/px")
    assert calibration.y_unit.text() == "nm/px" and calibration.y.text() == "400"
    # Unticking goes back to one size for both axes.
    calibration.non_square.click()
    assert editor.spacing.y == pytest.approx(0.2) and not calibration.y.isVisible()
    # A new image starts square again.
    calibration.non_square.click()
    path = window.image.info.path
    assert window.close_all() and window.open_path(path)
    assert not calibration.non_square.isChecked() and calibration.y.text() == ""
