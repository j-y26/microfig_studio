"""Profile card, save dialog and browser, driven through the window."""

from dataclasses import replace

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QFileDialog, QStyle, QStyleOptionComboBox
from test_matching import saved, write_camera, write_tag
from test_metadata import write_ome

from microfig_studio.calibration import CalibrationProfile, Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.profiles import Preset, Settings, decode
from microfig_studio.rendering import Style
from microfig_studio.ui import main_window
from microfig_studio.ui.library import LibraryDialog, MoveDialog, Pick, RecordDialog
from microfig_studio.ui.theme import px, set_text_size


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
    dialog.fields["objective"].setText("Lens 40X oil")  # Reads as 40x Oil
    assert dialog.name.text() == "Scanner · 40x Oil · 64×64"
    dialog.store()
    # The new profile is used at once and linked to a preset with the typed length.
    profile, = window.settings.profiles
    assert window.calibration.profile == profile and card.name == "✓ Scanner · 40x Oil · 64×64"
    preset = window.settings.preset(profile)
    assert (preset.name, preset.length) == ("Scanner · 40x Oil", 3)
    assert window.open_path(paths[0])
    assert window.editor.spacing == Spacing(0.2, 0.2) and window.editor.length.text() == "3"
    assert "file resolution" in card.reason.text() and card.preset.full.startswith("Preset · Scanner · 40x Oil")
    assert window.status.text().startswith("Scanner · 40x Oil")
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


def test_pick_filters_and_types(qt):
    pick = Pick("Hint", ["Beta", "Alpha", "", "Beta"])
    assert [pick.itemText(i) for i in range(pick.count())] == ["Alpha", "Beta"]
    assert pick.currentText() == "" and pick.lineEdit().placeholderText() == "Hint"
    finder = pick.completer()
    finder.setCompletionPrefix("et")
    assert finder.completionCount() == 1 and finder.currentCompletion() == "Beta"
    pick.lineEdit().setText("New")
    assert pick.currentText() == "New" and pick.count() == 2


def test_pick_reuses_spelling(window, qt):
    window.settings = Settings().put(replace(saved_by_hand(), collection="Imaging Facility"))
    dialog = MoveDialog(window, window.settings.profiles, window.settings)
    dialog.show()
    dialog.collection.clear()
    dialog.collection.setFocus()
    QTest.keyClicks(dialog.collection, "imaging facility")
    QTest.keyClick(dialog.collection, Qt.Key_Tab)
    qt.processEvents()
    assert dialog.place()["collection"] == "Imaging Facility"
    # The default button can take the text while the cursor is still in the field.
    dialog.collection.setText("IMAGING facility")
    assert dialog.place()["collection"] == "Imaging Facility"


def test_pick_ignores_the_wheel(qt):
    pick = Pick("Hint", ["Alpha", "Beta"])
    pick.lineEdit().setText("Alpha")
    QApplication.sendEvent(pick, QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(), QPoint(0, -120), Qt.NoButton,
                                             Qt.NoModifier, Qt.NoScrollPhase, False))
    assert pick.currentText() == "Alpha"


@pytest.mark.parametrize("percent", [90, 100, 150])
def test_arrow_has_room(window, qt, percent):
    set_text_size(percent, window)
    try:
        dialog = RecordDialog(window, True, typed=True)
        dialog.show()
        qt.processEvents()
        for combo in dialog.findChildren(QComboBox):
            option = QStyleOptionComboBox()
            combo.initStyleOption(option)
            arrow = combo.style().subControlRect(QStyle.CC_ComboBox, option, QStyle.SC_ComboBoxArrow, combo)
            assert arrow.width() >= px(24) and arrow.right() < combo.width() - 1
    finally:
        set_text_size(100, window)


def test_known_values_are_offered(window):
    window.settings = Settings().put(replace(saved_by_hand(), reference_size=(1600, 1200)))
    dialog = RecordDialog(window, True, typed=True)
    shown = [dialog.sizes.itemText(i) for i in range(dialog.sizes.count())]
    assert shown == ["512 × 512", "1024 × 1024", "1600 × 1200", "2048 × 2048"]


def saved_by_hand(**more):
    return CalibrationProfile("By hand", "", Spacing(0.5, 0.5), "Test", instrument="Scope", **more)


def test_suggestions_follow_the_theme(window, qt):
    window.settings = Settings().put(replace(saved_by_hand(), instrument="A very long microscope name " * 4))
    dialog = RecordDialog(window, True, window.settings.profiles[0])
    popup = dialog.picks["instrument"].completer().popup()
    popup.ensurePolished()
    assert popup.palette().base().color().name() == "#22272f" and popup.font().pixelSize() == px(16)
    # A long name shows its beginning, and all of it in the tooltip.
    edit = dialog.fields["instrument"]
    assert edit.cursorPosition() == 0 and edit.toolTip() == edit.text()


def test_pick_keeps_an_exact_spelling(qt):
    pick = Pick("Hint", ["Lab", "lab"])
    for text in ("Lab", "lab"):
        pick.lineEdit().setText(text)
        assert pick.value() == text


LONG = "Plan Apo Lambda S 40XC Sil"


def write_lens(path, model=LONG):
    write_ome(path, 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    raw = path.read_bytes()
    old = b'Model="Test 25x" NominalMagnification="1" LensNA="0.75"'
    new = f'Model="{model}"'.encode()
    assert old in raw and len(new) <= len(old)
    path.write_bytes(raw.replace(old, new.ljust(len(old))))
    return inspect_image(path)


def choose(dialog, medium):
    dialog.immersion.setCurrentIndex(dialog.immersion.findData(medium))


def test_objective_from_file(window, paths):
    dialog = RecordDialog(window, True, info=write_lens(paths[0]))
    assert dialog.fields["objective"].text() == "40x" and dialog.immersion.currentData() == "Silicone"
    assert dialog.recorded.full == f"File says: {LONG}"
    dialog.store()
    item, = window.settings.profiles
    assert item.objective == "40x Silicone" and item.fingerprint.objective == LONG


def test_immersion_can_be_changed(window, paths):
    dialog = RecordDialog(window, True, info=write_lens(paths[0]))
    choose(dialog, "Oil")
    assert "40x Oil" in dialog.name.text()
    dialog.store()
    assert window.settings.profiles[0].objective == "40x Oil"
    assert window.open_path(paths[0])
    assert window.calibration.profile == window.settings.profiles[0]


@pytest.mark.parametrize("typed,medium,expected", [
    ("40", "", "40x"), ("40", "Air", "40x Air"), ("40X oil", "Water", "40x Oil"), ("Lens A", "", "Lens A"),
    ("", "", "")])
def test_typed_objective(window, typed, medium, expected):
    dialog = RecordDialog(window, True, typed=True)
    choose(dialog, medium)
    dialog.fields["objective"].setText(typed)
    assert dialog.objective() == expected


def test_untouched_objective_survives(window):
    window.settings = Settings().put(replace(saved_by_hand(), objective=LONG))
    dialog = RecordDialog(window, True, window.settings.profiles[0])
    assert dialog.fields["objective"].text() == "40x" and dialog.immersion.currentData() == "Silicone"
    dialog.fields["notes"].setText("Changed")
    dialog.store()
    item, = window.settings.profiles
    assert (item.objective, item.notes) == (LONG, "Changed")
    dialog = RecordDialog(window, True, item)
    choose(dialog, "Oil")
    dialog.store()
    assert window.settings.profiles[0].objective == "40x Oil"


def test_same_magnification_offers(window, paths):
    info = write_camera(paths[0])
    air = replace(saved(info, "First"), objective="40x Air")
    oil = replace(saved(info, "Second"), objective="40x Oil", profile_id="oil")
    window.settings = Settings().put(air).put(oil)
    assert window.open_path(paths[0])
    assert [b.text() for b in window.card.buttons] == ["40x Air", "40x Oil"] and window.card.columns == 2


def test_export_writes_profiles_as_stored(window, paths, monkeypatch, tmp_path):
    """Short labels are for display. A shared file holds exactly what the profile holds."""
    item = replace(saved(write_lens(paths[0])), objective=LONG, collection="  Lab ", notes="As typed ")
    window.settings = Settings().put(item)
    target = tmp_path / "shared.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    LibraryDialog(window, True).export_file(window.settings.profiles)
    assert decode(target.read_bytes()).profiles == (item,) == window.settings.profiles
