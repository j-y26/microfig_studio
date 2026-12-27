"""Profile card, save dialog and browser, driven through the window."""

from dataclasses import replace

import numpy as np
import pytest
import tifffile as tif
from test_matching import saved, write_camera, write_tag
from test_metadata import write_ome

from microfig_studio.calibration import Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.profiles import Preset, Settings
from microfig_studio.rendering import Style
from microfig_studio.ui import main_window
from microfig_studio.ui.library import LibraryDialog, RecordDialog


def test_save_then_reopen_without_clicks(window, paths):
    write_tag(paths[0], 0.2)
    assert window.open_path(paths[0])
    card = window.card
    assert card.name == "No saved profile fits" and not card.save.isEnabled()
    window.calibration.x.setText("0.2")
    window.editor.length.setText("3")
    dialog = RecordDialog(window, True)
    assert dialog.warning.isHidden()
    dialog.fields["instrument"].setText("Scanner")
    dialog.fields["objective"].setText("Lens 40X oil")
    assert dialog.name.text() == "Scanner · 40x · 64×64"
    dialog.store()
    # The new profile is used at once and linked to a preset with the typed length.
    profile, = window.settings.profiles
    assert window.calibration.profile == profile and card.name == "✓ Scanner · 40x · 64×64"
    preset = window.settings.preset(profile)
    assert (preset.name, preset.length) == ("Scanner · 40x", 3)
    assert window.open_path(paths[0])
    assert window.editor.spacing == Spacing(0.2, 0.2) and window.editor.length.text() == "3"
    assert "file resolution" in card.reason.text() and card.preset.full.startswith("Preset · Scanner · 40x")
    assert window.status.text().startswith("Scanner · 40x")
    # A manual edit leaves the profile and offers it again.
    window.calibration.x.setText("0.3")
    assert window.calibration.profile is None and len(card.buttons) == 1
    card.buttons[0].click()
    assert window.editor.spacing == Spacing(0.2, 0.2)


def test_save_warns_when_size_disagrees_with_file(window, paths):
    write_tag(paths[0], 0.1351)
    assert window.open_path(paths[0])
    window.calibration.x.setText("1.351")
    dialog = RecordDialog(window, True)
    assert not dialog.warning.isHidden() and "0.1351" in dialog.warning.text()


def test_confirmed_override_can_be_saved(window, paths):
    write_ome(paths[0], 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    assert window.open_path(paths[0])
    window.calibration.x.setText("0.25")
    window.calibration.override.click()
    dialog = RecordDialog(window, True)
    dialog.store()
    assert window.calibration.profile and window.export_button.isEnabled()
    # Each later image still asks, because its own metadata disagrees.
    assert window.close_all() and window.open_path(paths[0])
    assert window.calibration.pending and not window.export_button.isEnabled()
    assert window.status.text() == "Confirm calibration"


def test_camera_only_offers_objectives(window, paths):
    info = write_camera(paths[0])
    four = replace(saved(info, "Four"), objective="4x")
    ten = replace(saved(info, "Ten", Spacing(0.1, 0.1)), objective="10x", profile_id="ten")
    window.settings = Settings().put(four).put(ten)
    assert window.open_path(paths[0])
    assert [b.text() for b in window.card.buttons] == ["4x", "10x"]
    assert "Maker Cam-1" in window.card.reason.text() and window.editor.spacing is None
    window.card.buttons[1].click()
    assert window.editor.spacing == ten.spacing and not window.card.buttons
    assert "Chosen by you" in window.card.reason.text()


def test_size_difference_asks_for_history(window, paths, monkeypatch):
    profile = saved(write_tag(paths[0], 0.2, 64), "Full", Spacing(0.2, 0.2))
    write_tag(paths[0], 0.2, 32)
    window.settings = Settings().put(profile)
    assert window.open_path(paths[0]) and window.editor.spacing is None
    assert "size differs" in window.card.reason.text()
    opened = []

    class Browser(LibraryDialog):
        def exec(self):
            opened.append(self)
            assert self.item == profile and not self.apply_button.isEnabled()
            self.history.setCurrentIndex(self.history.findData("crop"))
            self.apply_button.click()

    monkeypatch.setattr(main_window, "LibraryDialog", Browser)
    window.card.buttons[0].click()
    assert opened and window.editor.spacing == Spacing(0.2, 0.2)
    assert "Smaller area, same pixel size" in window.card.reason.text()


@pytest.mark.parametrize("name,lines", [
    ("Stellari 8 · 40x · zoom 2.1 · 2048×2048", ("✓ Stellari 8", "40x · zoom 2.1 · 2048×2048")),
    ("Short", ("✓ Short", "")),
    ("Core facility confocal with the 40x oil lens", None),
    ("An_unbroken_name_that_is_far_too_long_for_the_inspector_2048x2048", None),
    ("Very long microscope name in the basement room · Plan Apochromat 63x oil · 2048×2048", None),
])
def test_long_names_stay_inside_the_card(window, qt, paths, name, lines):
    info = write_tag(paths[0], 0.2)
    preset = Preset(name, Style(), 2)
    profile = replace(saved(info, name, Spacing(0.2, 0.2)), preset_id=preset.profile_id)
    window.settings = Settings().put(preset).put(profile)
    assert window.open_path(paths[0])
    window.calibration_tab.click()
    qt.processEvents()
    card = window.card
    assert card.name == f"✓ {name}" and window.inspector.width() == 344
    if lines:
        assert (card.title.text(), card.subtitle.text()) == lines
    for label in (card.title, card.subtitle, card.preset):
        assert label.fontMetrics().horizontalAdvance(label.text()) <= card.inner_width()
        assert label.text() == label.full or label.toolTip() == label.full
    # The offer shown after leaving the profile fits too.
    window.calibration.x.setText("0.3")
    qt.processEvents()
    button, = card.buttons
    # A long button must not widen the panel beyond the visible inspector.
    assert window.inspector.widget().width() <= window.inspector.viewport().width()
    assert button.geometry().right() < card.width() and name in button.toolTip()


def scan(path, width, height, field=138.21):
    """One field sampled as a scanner reports it, across the intervals between pixels."""
    um = field / (max(width, height) - 1)
    tif.imwrite(path, np.zeros((height, width), "u1"), resolution=(10000 / um, 10000 / um),
                resolutionunit="CENTIMETER", metadata=None)
    return inspect_image(path)


@pytest.mark.parametrize("size", [512, 2048])
def test_same_field_at_another_scan_size(window, paths, size):
    profile = replace(saved(scan(paths[0], 1024, 1024), "Scan · 40x · 1024×1024", Spacing(0.135, 0.135)),
                      instrument="Scan", objective="40x")
    window.settings = Settings().put(profile)
    scan(paths[0], size, size)
    assert window.open_path(paths[0]) and window.editor.spacing is None
    assert f"{size} × {size}" in window.card.reason.text()
    browser = LibraryDialog(window, True, profile)
    assert browser.history.currentData() == "resize" and browser.apply_button.isEnabled()
    window.card.buttons[0].click()
    assert window.editor.spacing.x == pytest.approx(0.135 * 1024 / size)
    assert window.export_button.isEnabled()
    # Saved once, this scan size applies itself without touching the first profile.
    dialog = RecordDialog(window, True)
    assert dialog.name.text() == f"Scan · 40x · {size}×{size}"
    dialog.store()
    assert window.calibration.profile.reference_size == (size, size)
    for side in (size, 1024):
        scan(paths[0], side, side)
        assert window.open_path(paths[0])
        assert window.calibration.profile.reference_size == (side, side)
        assert window.editor.spacing.x == pytest.approx(0.135 * 1024 / side)


def test_scan_region_and_zoom_are_not_the_same_field(window, paths):
    profile = saved(scan(paths[0], 1024, 1024), "Square", Spacing(0.135, 0.135))
    window.settings = Settings().put(profile)
    # Non-square at the same sampling. A stale tag looks identical, so ask.
    scan(paths[0], 1024, 512)
    assert window.open_path(paths[0]) and window.editor.spacing is None
    browser = LibraryDialog(window, True, profile)
    assert not browser.apply_button.isEnabled() and not browser.warning.isHidden()
    # Another zoom changes the field, at either image size.
    for side in (1024, 512):
        scan(paths[0], side, side, field=100)
        assert window.open_path(paths[0])
        assert window.matches == ((), ()) and window.editor.spacing is None


def test_acquisition_is_listed_by_default(window, paths):
    write_camera(paths[0])
    assert window.open_path(paths[0])
    window.calibration_tab.click()
    panel = window.calibration
    shown = [key for key, value in panel.values.items() if value.isVisible()]
    assert shown == ["Microscope", "Objective", "Zoom", "Image size", "Field", "Camera"]
    assert panel.details.isHidden() and panel.values["Field"].text() == "—"
    panel.x.setText("0.5")
    assert panel.values["Field"].text() == "32 × 32 µm"


def test_browser_lists_fits_first_and_flags_mismatch(window, paths):
    low = saved(write_tag(paths[0], 1.1), "Low")
    high = replace(saved(write_tag(paths[0], 0.2), "High"), profile_id="high")
    twin = replace(high, name="Twin", profile_id="twin")
    window.settings = Settings().put(low).put(high).put(twin)
    assert window.open_path(paths[0])
    browser = LibraryDialog(window, True)
    assert browser.group == ("fits",) and [p.name for p in browser.items] == ["High", "Twin"]
    assert browser.item is None
    browser.select(low)
    assert not browser.warning.isHidden() and "sampling" in browser.warning.text()
    assert browser.title.text() == "Low" and browser.values["Pixel size"].text() == "0.5 µm/px"
    assert browser.values["Image size"].text() == "64 × 64 px"
    browser.select(high)
    assert browser.warning.isHidden()


def test_editing_keeps_the_open_image(window, paths):
    preset = Preset("White", Style(), 2)
    profile = replace(saved(write_tag(paths[0], 0.2), spacing=Spacing(0.2, 0.2)), preset_id=preset.profile_id)
    window.settings = Settings().put(preset).put(profile)
    assert window.open_path(paths[0])
    assert window.editor.label.isChecked()
    edit = RecordDialog(window, True, profile)
    assert edit.preset.currentData() == preset.profile_id and not edit.current.isChecked()
    edit.name.setText("Renamed")
    edit.store()
    assert window.card.name == "✓ Renamed" and window.editor.label.isChecked()
    assert window.settings.presets == (preset,)


@pytest.mark.parametrize("length,expected", [("", None), ("500", 500)])
def test_preset_length_only_when_typed(window, paths, length, expected):
    write_tag(paths[0], 0.2)
    assert window.open_path(paths[0])
    window.calibration.x.setText("0.2")
    window.editor.units.setCurrentText("nm")
    window.editor.length.setText(length)
    record = RecordDialog(window, False)
    record.name.setText("Look")
    record.store()
    preset, = window.settings.presets
    assert (preset.length, preset.unit) == (expected, "nm")
