"""The strip on the right edge names every panel and always leads back to it."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtWidgets import QPushButton
from test_metadata import write_ome


@pytest.fixture
def image(tmp_path):
    path = tmp_path / "a.tif"
    tif.imwrite(path, np.zeros((256, 512), "u1"), metadata=None)
    return path


def test_second_click_hides_the_panel(window, image):
    assert window.open_path(image)
    assert window.inspector.isVisible() and window.info_tab.isChecked()
    window.bar_tab.click()
    assert window.editor.isVisible() and window.heading.text() == "Scale bar"
    window.bar_tab.click()
    assert window.inspector.isHidden() and window.rail.isVisible()
    assert not any(tab.isChecked() for tab in window.panels)
    # Opening an image keeps the panel hidden, and I returns to the last one.
    other = image.with_name("b.tif")
    other.write_bytes(image.read_bytes())
    assert window.open_path(other) and window.inspector.isHidden()
    window.toggle_info()
    assert window.editor.isVisible() and window.bar_tab.isChecked()
    window.calibration_tab.click()
    assert window.calibration.isVisible() and not window.editor.isVisible()


def test_panels_explain_themselves_without_an_image(window, image, monkeypatch):
    asked = []
    monkeypatch.setattr(window, "choose", lambda: asked.append(True))
    for tab, words in ((window.calibration_tab, "pixel size"), (window.bar_tab, "scale bar")):
        tab.click()
        assert tab.isEnabled() and tab.isChecked() and window.empty.isVisible()
        assert words in window.empty_text.text()
        assert not window.calibration.isVisible() and not window.editor.isVisible()
    # The chosen panel fills in once an image opens.
    assert window.open_path(image)
    assert window.editor.isVisible() and window.empty.isHidden()
    assert window.close_all()
    assert window.empty.isVisible() and window.info_tab.isChecked()
    assert window.empty.findChild(QPushButton).text() == "Open…"


def test_dot_marks_a_missing_or_unconfirmed_pixel_size(window, image, tmp_path):
    tab = window.calibration_tab
    assert not tab.alert
    assert window.open_path(image)
    assert tab.alert == "Pixel size needed" and tab.alert in tab.toolTip()
    window.calibration.x.setText("0.5")
    assert not tab.alert
    ome = tmp_path / "ome.tif"
    write_ome(ome, 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    assert window.open_path(ome) and tab.alert == "Pixel size needed"
    window.calibration.x.setText("0.4")
    assert tab.alert == "Confirm the pixel size"
    window.calibration.override.click()
    assert not tab.alert
    window.calibration.x.clear()
    assert tab.alert
    assert window.close_all() and not tab.alert


def test_panel_opens_from_focus_mode(window, image):
    assert window.open_path(image)
    window.toggle_focus()
    assert window.rail.isHidden()
    window.edit_bar()
    assert not window.focus_mode and window.editor.isVisible() and window.rail.isVisible()


def test_canvas_has_the_keyboard_at_launch(window):
    assert window.focusWidget() is window.viewer
