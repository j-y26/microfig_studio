"""The profile window: without an image, with many records, and with older files."""

from dataclasses import replace
from datetime import date
import json

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QInputDialog
from test_matching import saved, write_tag
from test_metadata import write_ome

from microfig_studio.calibration import CalibrationProfile, Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.profiles import Preset, Settings, decode, encode, load
from microfig_studio.rendering import Style
from microfig_studio.ui import library as module
from microfig_studio.ui.library import ImportDialog, LibraryDialog, MoveDialog, RecordDialog


def record(name, collection="North", instrument="Alpha", objective="10x", um=0.5, **more):
    return CalibrationProfile(name, "", Spacing(um, um), "Test", (512, 512), collection=collection,
                              instrument=instrument, objective=objective, profile_id=f"{collection}-{instrument}-{name}", **more)


@pytest.fixture
def full(window):
    settings = Settings()
    for item in (record("Low", objective="4x", um=1.6), record("Mid", um=0.65), record("High", objective="40x", um=0.16),
                 record("Mid", instrument="Beta"), record("Mid", collection="South"), record("Loose", "", "")):
        settings = settings.put(item)
    window.settings = settings
    return window


def names(browser):
    table = browser.table
    return [table.topLevelItem(i).text(0) for i in range(table.topLevelItemCount())]


def group(browser, *key):
    browser.groups.setCurrentItem(browser.group_rows[key])


@pytest.mark.parametrize("kind", ["stack", "alpha", "broken", "rgb"])
def test_profile_from_tiff(window, paths, monkeypatch, kind):
    source, _ = paths
    if kind == "stack":
        tif.imwrite(source, np.ones((2, 32, 32), "u1"), photometric="minisblack")
    else:
        tif.imwrite(source, np.ones((32, 32, 4 if kind == "alpha" else 3), "u1"),
                    photometric="rgb", compression="deflate")
    if kind == "broken":
        # The directory is valid but the compressed stream cannot be decoded.
        with tif.TiffFile(source) as tiff:
            offset = tiff.pages[0].dataoffsets[0]
        with source.open("r+b") as stream:
            stream.seek(offset)
            stream.write(b"invalid")
    dialogs, errors = [], []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))
    monkeypatch.setattr(module.QMessageBox, "warning", lambda *args: errors.append(args[-1]))
    monkeypatch.setattr(RecordDialog, "exec", lambda dialog: dialogs.append(dialog.info))
    browser = LibraryDialog(window, True)
    browser.create_from_file()
    if kind == "rgb":
        assert not errors and len(dialogs) == 1 and dialogs[0].supported
    else:
        assert not dialogs and len(errors) == 1
        assert {"alpha": "alpha", "stack": "Multipage", "broken": "TIFF"}[kind] in errors[0]
    assert not window.settings.profiles


def test_import_into_an_empty_library_without_an_image(window, tmp_path, monkeypatch):
    file = tmp_path / "shared.json"
    file.write_bytes(encode(Settings().put(record("Mid")), portable=True))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(file), ""))
    monkeypatch.setattr(ImportDialog, "exec", lambda self: True)
    browser = LibraryDialog(window, True)
    assert not browser.empty.isHidden() and not browser.empty_import.isHidden()
    browser.empty_import.click()
    assert names(browser) == ["Mid"] and browser.empty.isHidden() and not browser.table.isHidden()
    browser.select(window.settings.profiles[0])
    # Nothing to apply it to yet, but everything else works.
    assert not browser.apply_button.isEnabled() and browser.edit_button.isEnabled()
    assert "Open an image" in browser.apply_button.toolTip()
    assert load(window.settings_path)[0].profiles == window.settings.profiles


def test_groups_sorting_and_search(full):
    browser = LibraryDialog(full, True)
    browser.resize(1280, 680)
    assert browser.table.isColumnHidden(2)  # No profile has a zoom
    assert names(browser) == ["Loose", "Low", "Mid", "High", "Mid", "Mid"]
    group(browser, "place", "north", "alpha")
    assert names(browser) == ["Low", "Mid", "High"] and browser.table.isColumnHidden(1)
    group(browser, "place", "north")
    assert len(names(browser)) == 4 and not browser.table.isColumnHidden(1)
    browser.table.sortByColumn(0, module.Qt.AscendingOrder)
    assert names(browser) == ["High", "Low", "Mid", "Mid"]
    browser.search.setText("south")
    assert browser.group == ("all",) and names(browser) == ["Mid"] and browser.item.collection == "South"
    browser.search.setText("nothing like this")
    assert not browser.empty.isHidden() and browser.empty_import.isHidden()


def test_names_stay_readable(full, qt):
    browser = LibraryDialog(full, True)
    browser.show()
    for width in (1000, 1280):
        browser.resize(width, 640)
        qt.processEvents()
        assert browser.table.columnWidth(0) >= 140
        # Two microscopes can both have a 10x, so the whole list names them at any width.
        assert not browser.table.isColumnHidden(1)


def test_names_sort_by_value(window):
    for power in ("10x", "4x", "40x"):
        window.settings = window.settings.put(replace(record("", objective=power), profile_id=power))
    browser = LibraryDialog(window, True)
    browser.table.sortByColumn(0, module.Qt.AscendingOrder)
    assert names(browser) == [f"Alpha · {power} · 512 × 512" for power in ("4x", "10x", "40x")]


def test_microscope_column_fits_its_names(window, qt):
    scope = "Nikon A1R Confocal w/FCS + FLIM"
    window.settings = Settings().put(record("", instrument=scope, short_name="A1R")).put(record("Mid"))
    browser = LibraryDialog(window, True)
    browser.setAttribute(module.Qt.WA_DontShowOnScreen)  # A small screen would limit the width
    browser.resize(1280, 680)
    browser.show()
    qt.processEvents()
    table = browser.table
    assert "A1R · 10x · 512 × 512" in names(browser)
    assert table.columnWidth(1) > table.fontMetrics().horizontalAdvance(scope)
    # A width the user chose stays.
    table.header().resizeSection(1, 150)
    browser.reload()
    assert table.columnWidth(1) == 150
    # Very long names share the space, and the image size makes way.
    window.settings = Settings().put(record("", instrument=scope * 4))
    browser = LibraryDialog(window, True)
    browser.resize(1280, 680)
    browser.show()
    qt.processEvents()
    assert browser.table.isColumnHidden(3) and browser.table.columnWidth(0) > browser.table.viewport().width() * 0.4


def test_name_follows_the_fields(window):
    window.settings = Settings().put(record("", short_name="A"))
    dialog = RecordDialog(window, True, typed=True)
    dialog.fields["collection"].setText("")
    dialog.fields["instrument"].setText("Alpha")
    dialog.fields["objective"].setText("40x")
    dialog.dimensions.setText("64 × 64")
    dialog.size.setText("0.2")
    assert dialog.name.text() == "Alpha · 40x · 64 × 64"
    dialog.fields["collection"].setText("North")  # The short name of that microscope
    assert dialog.fields["short_name"].text() == "A" and dialog.name.text() == "A · 40x · 64 × 64"
    # A typed name stays, and clearing it returns to the default.
    dialog.name.setText("Mine")
    dialog.dimensions.setText("128 × 128")
    assert dialog.name.text() == "Mine" and dialog.name.placeholderText() == "A · 40x · 128 × 128"
    dialog.name.setText("")
    dialog.name.editingFinished.emit()
    assert dialog.name.text() == "A · 40x · 128 × 128"
    QTest.keyClicks(dialog.fields["short_name"], "1")
    dialog.store()
    # The default is not stored, so it keeps following. The new short name applies to the other profile too.
    assert [p.name for p in window.settings.profiles] == ["", ""]
    assert [p.short_name for p in window.settings.profiles] == ["A1", "A1"]
    edit = RecordDialog(window, True, window.settings.profiles[1])
    assert edit.name.text() == "A1 · 40x · 128 × 128" and not edit.named
    edit.name.setText("Mine")
    edit.store()
    assert window.settings.title(window.settings.profiles[1]) == "Mine"


def test_move_several(full, monkeypatch):
    browser = LibraryDialog(full, True)
    low, other = full.settings.profiles[0], full.settings.profiles[3]
    browser.select(low, other)
    assert browser.item is None and not browser.edit_button.isEnabled() and browser.count.text() == "2 selected"

    class Move(MoveDialog):
        def exec(self):
            self.collection.setText("South")
            self.instrument.setText("Alpha")
            return True

    monkeypatch.setattr(module, "MoveDialog", Move)
    browser.move_records()
    # South already had a Mid, so the arriving one is numbered. IDs never change.
    south = {p.profile_id: p.name for p in full.settings.profiles if p.collection == "South"}
    assert south == {low.profile_id: "Low", other.profile_id: "Mid (2)", "South-Alpha-Mid": "Mid"}
    assert len(browser.selected()) == 2 and len(full.settings.profiles) == 6


def test_rename_and_merge(full, monkeypatch):
    browser = LibraryDialog(full, True)
    answer, asked = [], []
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: (answer[-1], True))
    browser.confirm = lambda *args: asked.append(args[0]) or len(asked) > 1
    group(browser, "place", "north", "alpha")
    answer.append("Gamma")
    browser.rename()
    assert browser.group == ("place", "north", "gamma") and names(browser) == ["Low", "Mid", "High"]
    assert not asked
    group(browser, "place", "north")
    answer.append("south")
    before = full.settings
    browser.rename()
    assert asked == ["Merge"] and full.settings == before
    browser.rename()
    assert {p.collection.casefold() for p in full.settings.profiles} == {"", "south"}
    # Only the spelling changes, so there is nothing to merge.
    answer.append("SOUTH")
    browser.rename()
    assert len(asked) == 2 and {p.collection for p in full.settings.profiles} == {"", "SOUTH"}


def test_deleting_a_preset_keeps_its_profiles(full):
    look = Preset("Look", Style())
    linked = replace(full.settings.profiles[0], preset_id=look.profile_id)
    full.settings = full.settings.put(look).put(linked)
    browser = LibraryDialog(full, False)
    assert browser.side.isHidden() and browser.values["Used by"].text() == "1 profile"
    asked = []
    browser.confirm = lambda *args: asked.append(args) or True
    browser.delete()
    assert "1 profile will stay" in asked[0][2]
    assert not full.settings.presets and len(full.settings.profiles) == 6
    assert all(p.preset_id == "" for p in full.settings.profiles)
    browser.tabs[True].click()
    assert len(names(browser)) == 6 and not browser.side.isHidden()


def test_typed_profile_is_never_automatic(window, paths):
    dialog = RecordDialog(window, True, typed=True)
    dialog.fields["instrument"].setText("Old scope")
    dialog.fields["objective"].setText("20x")
    for text, words in (("", "Enter the verified"), ("abc", "number"), ("-1", "positive"), ("1x2x3", "X × Y")):
        dialog.size.setText(text)
        assert words in dialog.summary.text()
    dialog.size.setText("0.2 × 0.4")
    dialog.dimensions.setText("64 x 64")
    assert "by hand" in dialog.summary.text()
    dialog.store()
    item, = window.settings.profiles
    assert (item.spacing, item.reference_size, item.fingerprint) == (Spacing(0.2, 0.4), (64, 64), None)
    assert item.source == "Calibrated manually" and item.name == ""
    assert window.settings.title(item) == "Old scope · 20x · 64 × 64"
    write_tag(paths[0], 0.2)
    assert window.open_path(paths[0]) and window.editor.spacing is None and window.matches == ((), ())


def test_profile_from_a_tiff(window, tmp_path):
    ome, other = tmp_path / "ome.tif", tmp_path / "tag.tif"
    write_ome(ome, 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    dialog = RecordDialog(window, True, info=inspect_image(ome))
    assert dialog.size.text() == "0.2" and dialog.fields["source"].text() == "OME physical pixel size"
    dialog.size.setText("0.3")
    assert dialog.fields["source"].text() == "Calibrated manually" and not dialog.warning.isHidden()
    dialog.size.setText("0.2")
    assert dialog.fields["source"].text() == "OME physical pixel size"
    # A resolution tag never fills in the size, but it does recognise later images.
    dialog = RecordDialog(window, True, info=write_tag(other, 0.5))
    assert not dialog.size.text()
    dialog.size.setText("0.5")
    dialog.name.setText("From file")
    dialog.store()
    assert window.open_path(other) and window.calibration.profile.name == "From file"


def test_edit_pixel_size_without_an_image(window, tmp_path):
    exact = Spacing(0.123456789012, None)
    item = replace(saved(write_tag(tmp_path / "a.tif", 0.5), "Kept", exact), source="Stage micrometer")
    window.settings = Settings().put(item)
    edit = RecordDialog(window, True, item)
    edit.name.setText("Renamed")
    edit.store()
    assert window.settings.profiles == (replace(item, name="Renamed"),)
    edit = RecordDialog(window, True, window.settings.profiles[0])
    edit.size.setText("0.125")
    edit.store()
    changed, = window.settings.profiles
    assert changed.spacing == Spacing(0.125, 0.125) and changed.fingerprint == item.fingerprint
    assert changed.source == "Stage micrometer"


def test_edit_calculated_profile(window):
    original = replace(record("Calculated"), source="Calculated from 256 × 256", verified_on=date(2026, 1, 1))
    window.settings = Settings().put(original)
    dialog = RecordDialog(window, True, original)
    dialog.fields["notes"].setText("Same measurement")
    dialog.store()
    saved, = window.settings.profiles
    assert saved.verified_on == original.verified_on
    dialog = RecordDialog(window, True, saved)
    dialog.size.setText("0.45")
    dialog.store()
    changed, = window.settings.profiles
    assert changed.verified_on is None and changed.source == "Calibrated manually"


def test_new_profile_starts_in_the_open_group(full, monkeypatch):
    opened = []

    class Record(RecordDialog):
        def exec(self):
            opened.append([self.fields[k].text() for k in ("collection", "instrument")])

    monkeypatch.setattr(module, "RecordDialog", Record)
    browser = LibraryDialog(full, True)
    group(browser, "place", "north", "beta")
    browser.create(typed=True)
    group(browser, "place", "south")
    browser.create(typed=True)
    assert opened == [["North", "Beta"], ["South", ""]]


def test_older_files_open_and_archived_records_return():
    data = json.loads(encode(Settings().put(record("Mid")).put(Preset("Look", Style())), portable=True))
    row, = data["profiles"]
    row["facility"] = row.pop("collection")
    data["archived"] = [row["profile_id"]]
    settings = decode(json.dumps(data).encode())
    assert settings.profiles == (record("Mid"),) and len(settings.presets) == 1
    again = encode(settings, portable=True)
    assert b"facility" not in again and b"archived" not in again and decode(again) == settings
    data["archived"] = ["unknown"]
    with pytest.raises(ValueError):
        decode(json.dumps(data).encode())


def duplicate(window, monkeypatch, change):
    """Press Duplicate on the only profile, and save after a change."""
    class Record(RecordDialog):
        def exec(self):
            change(self)
            self.store()
            return self.result()

    monkeypatch.setattr(module, "RecordDialog", Record)
    browser = LibraryDialog(window, True)
    browser.select(window.settings.profiles[0])
    browser.duplicate()
    return browser


@pytest.fixture
def scanned(window, tmp_path):
    look = Preset("Look", Style())
    info = write_tag(tmp_path / "a.tif", 0.5)
    item = replace(saved(info, "", Spacing(0.5, 0.5)), instrument="Scanner", objective="40x Oil", preset_id=look.profile_id,
                   verified_on=date(2026, 1, 1), source="Stage micrometer")
    window.settings = Settings().put(look).put(item)
    return window


def test_duplicate_calculates(scanned, monkeypatch, tmp_path):
    def change(dialog):
        assert dialog.dimensions.text() == "64 × 64" and dialog.size.text() == "0.5"
        assert "Calculated pixel size" not in dialog.warning.text() and dialog.fields["source"].text() == "Stage micrometer"
        dialog.dimensions.setText("128 × 128")
        assert dialog.size.text() == "0.25" and "Calculated pixel size" in dialog.warning.text()
        assert dialog.fields["source"].text() == "Calculated from 64 × 64" and not dialog.fields["verified_on"].text()

    browser = duplicate(scanned, monkeypatch, change)
    first, second = scanned.settings.profiles
    assert (second.spacing, second.reference_size) == (Spacing(0.25, 0.25), (128, 128))
    assert second.preset_id == first.preset_id and second.profile_id != first.profile_id
    assert second.verified_on is None and first.verified_on == date(2026, 1, 1)
    assert names(browser) == ["Scanner · 40x Oil · 64 × 64", "Scanner · 40x Oil · 128 × 128"] and browser.item == second
    # The copy recognises a scan of the same field at the new size by itself.
    write_tag(tmp_path / "b.tif", 0.25, 128)
    assert scanned.open_path(tmp_path / "b.tif") and scanned.calibration.profile == second


def test_duplicate_with_a_typed_size(scanned, monkeypatch):
    def change(dialog):
        dialog.dimensions.setText("128 × 128")
        dialog.size.selectAll()
        QTest.keyClicks(dialog.size, "0.3")
        assert "Calculated pixel size" not in dialog.warning.text() and dialog.fields["source"].text() == "Calibrated manually"
        dialog.dimensions.setText("256 × 256")  # A typed size is never replaced
        assert dialog.size.text() == "0.3"

    duplicate(scanned, monkeypatch, change)
    assert scanned.settings.profiles[1].spacing == Spacing(0.3, 0.3)


def test_duplicate_to_another_shape_asks(scanned, monkeypatch):
    def change(dialog):
        dialog.dimensions.setText("64 × 32")
        assert not dialog.size.text() and "Enter the verified" in dialog.summary.text()
        dialog.dimensions.setText("64 × 64")
        assert dialog.size.text() == "0.5" and dialog.fields["source"].text() == "Stage micrometer"
        dialog.fields["zoom"].setText("abc")
        assert "zoom" in dialog.summary.text()
        dialog.fields["zoom"].setText("")
        dialog.name.setText("FLIM")

    duplicate(scanned, monkeypatch, change)
    assert scanned.settings.title(scanned.settings.profiles[1]) == "FLIM"


def test_editing_never_recalculates(scanned):
    item = replace(scanned.settings.profiles[0], fingerprint=None)
    dialog = RecordDialog(scanned, True, item)
    dialog.dimensions.setText("128 × 128")
    assert dialog.size.text() == "0.5" and "Calculated pixel size" not in dialog.warning.text()
