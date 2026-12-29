"""One remembered setting scales all text and panels, and never the image."""

import json

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtWidgets import QPushButton

from microfig_studio.profiles import TEXT_SIZES, Settings, decode, encode, load
from microfig_studio.ui import theme
from microfig_studio.ui.export import ExportDialog
from microfig_studio.ui.library import LibraryDialog
from microfig_studio.ui.main_window import MainWindow


@pytest.fixture(autouse=True)
def normal_size():
    yield
    theme.set_text_size(100)


def test_size_applies_at_once_and_is_remembered(window, qt):
    before = window.export_button.fontMetrics().height()
    assert window.export_button.font().pixelSize() == 16
    window.text_sizes[150].trigger()
    qt.processEvents()
    # Saved immediately, without waiting for the window to close.
    assert load(window.settings_path)[0].text_size == 150
    again = MainWindow(window.settings_path)
    again.show()
    qt.processEvents()
    for shown in (window, again):
        assert shown.export_button.font().pixelSize() == 24
        assert shown.export_button.fontMetrics().height() > before
        assert (shown.inspector.width(), shown.header.height(), shown.workspace.width()) == (516, 96, 420)
        assert [p for p, choice in shown.text_sizes.items() if choice.isChecked()] == [150]
    again.close()


@pytest.mark.parametrize("percent", TEXT_SIZES)
def test_nothing_is_cut_off(window, qt, tmp_path, percent):
    path = tmp_path / "a_rather_long_microscope_file_name_2048x2048.tif"
    tif.imwrite(path, np.zeros((256, 512), "u2"), metadata=None)
    assert window.open_path(path)
    window.calibration.x.setText("0.5")
    window.text_sizes[percent].trigger()
    window.resize(window.minimumSize())
    for tab in window.panels:
        window.open_tab(tab)
        qt.processEvents()
        assert window.inspector.widget().width() <= window.inspector.viewport().width()
        assert tab.fontMetrics().horizontalAdvance(tab.text()) <= tab.width() - theme.px(3)
    assert window.calibration.units.width() >= window.calibration.units.sizeHint().width()
    row = window.workspace.current.row
    assert window.workspace.rows.visualItemRect(row).height() >= 2 * window.workspace.rows.fontMetrics().lineSpacing()
    # The smallest window still shows a usable canvas between both panels.
    window.resize(theme.px(54 + 280 + 344 + 82) + 240, 800)
    qt.processEvents()
    assert window.viewer.width() >= 240


def test_image_and_export_do_not_change(window, tmp_path):
    path = tmp_path / "a.tif"
    tif.imwrite(path, np.zeros((512, 512), "u1"), metadata=None)
    assert window.open_path(path)
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    window.editor.length.setText("50")
    results = []
    for percent in (100, 150):
        window.text_sizes[percent].trigger()
        assert window.calibration.x.text() == "0.5" and window.editor.length.text() == "50"
        dialog = ExportDialog(window.workspace)
        dialog.rename(f"at_{percent}")
        dialog.accept()
        results.append(tif.imread(tmp_path / f"at_{percent}.tif"))
    np.testing.assert_array_equal(*results)


def test_view_menu_follows_the_panels(window):
    window.show_view_state()
    assert window.view_list.isChecked() and window.view_panel.isChecked()
    window.view_list.trigger()
    window.view_panel.trigger()
    assert window.workspace.isHidden() and window.inspector.isHidden()
    window.show_view_state()
    assert not window.view_list.isChecked() and not window.view_panel.isChecked()
    window.view_focus.trigger()
    assert window.focus_mode and window.header.isHidden()


def test_menus_open_below_their_buttons(window, qt):
    """An attached menu makes Qt print a font warning on every start under Windows 11."""
    dialog = LibraryDialog(window, True)
    dialog.show()
    view = next(b for b in window.findChildren(QPushButton) if b.text().startswith("View"))
    for button in (view, dialog.new, dialog.library):
        button.click()
        assert button.menu_below.isVisible() and button.menu() is None
        button.menu_below.close()


def test_setting_is_private_and_checked():
    assert b"text_size" not in encode(Settings(text_size=130), portable=True)
    data = json.loads(encode(Settings()))
    for bad in (0, 1000, "100", 100.0, True):
        with pytest.raises(ValueError):
            decode(json.dumps({**data, "text_size": bad}).encode())
    del data["text_size"]
    assert decode(json.dumps(data).encode()).text_size == 100
