"""Synthetic records and isolated config directories. Never access user settings."""

from dataclasses import replace
from datetime import date
import json

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtWidgets import QFileDialog, QMessageBox

from microfig_studio.calibration import CalibrationProfile, Spacing
from microfig_studio.profiles import Preset, Settings, decode, encode, save
from microfig_studio.rendering import Style
from microfig_studio.ui.library import LibraryDialog, RecordDialog
from microfig_studio.ui.main_window import MainWindow


@pytest.fixture
def profile():
    return CalibrationProfile("Example", "Synthetic test setup", Spacing(0.2, 0.4),
                              "Synthetic field", (1024, 512), zoom=1.25,
                              verified_on=date(2026, 12, 22))


@pytest.fixture
def image_window(window, paths):
    tif.imwrite(paths[0], np.zeros((256, 512, 3), "uint8"), photometric="rgb")
    assert window.open_path(paths[0])
    return window


def test_round_trip_and_backup(profile, tmp_path):
    path = tmp_path / "settings.json"
    style = Style(corner="top-right", label=True, font_family="DejaVu Sans",
                  background=(10, 15, 20, 100), bold=True)
    first = Settings(appearance=style, output_folder="/private/example").put(profile)
    second = first.put(Preset("Label", style)).toggle_archive(profile)
    save(path, first)
    save(path, second)
    assert decode(path.read_bytes()) == second
    assert decode(path.with_suffix(".bak").read_bytes()) == first
    assert b"/private/example" not in encode(second, portable=True)


@pytest.mark.parametrize("bad", [b"not json", b'{"version": 70}', b'{"version":true}'])
def test_corrupt_settings_protected(tmp_path, qt, bad):
    path = tmp_path / "settings.json"
    path.write_bytes(bad)
    with pytest.raises(ValueError):
        save(path, Settings())
    viewer = MainWindow(path)
    assert viewer.settings_error and not viewer.settings.profiles
    viewer.close()
    assert path.read_bytes() == bad


def test_schema_validation(profile):
    data = json.loads(encode(Settings().put(profile)))
    for key, value in (("color", [0, 256, 0, 1]), ("corner", "left"), ("thickness", -1),
                       ("label", "false"), ("sizing", "inches")):
        invalid = dict(data, appearance=dict(data["appearance"], **{key: value}))
        with pytest.raises(ValueError):
            decode(json.dumps(invalid).encode())
    with pytest.raises(ValueError):
        decode(json.dumps(dict(data, profiles=data["profiles"] * 2)).encode())
    data["profiles"][0]["spacing"]["x"] = 0
    with pytest.raises(ValueError):
        decode(json.dumps(data).encode())


def test_merge_never_replaces_local_calibration(profile):
    original = Settings().put(profile)
    assert original.merge(original) == original
    other = replace(profile, spacing=Spacing(2, 4))
    result = original.merge(Settings().put(other))
    first, second = result.profiles
    assert first == profile and first.profile_id != second.profile_id
    assert second.spacing == other.spacing and second.name != first.name


def test_profile_history_and_overrides(image_window, profile, monkeypatch):
    w = image_window
    w.settings = w.settings.put(profile)
    w.editor.length.setText("12")
    w.editor.label.click()
    appearance = w.editor.style_settings()
    library = LibraryDialog(w, True)
    assert not library.apply_button.isEnabled()
    library.history.setCurrentIndex(1)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    library.apply()
    assert warnings and w.editor.spacing is None
    library.history.setCurrentIndex(3)
    library.apply()
    assert w.editor.spacing == Spacing(0.4, 0.8)
    assert w.editor.candidate.profile_id == profile.profile_id
    assert w.editor.annotation.geometry.width_px == 30
    assert w.editor.style_settings() == appearance
    w.calibration.units.setCurrentText("nm/px")
    assert w.editor.candidate.history == "resize"
    assert w.calibration.x.text() == "400"
    w.calibration.x.setText("500")
    assert w.editor.candidate is None and w.editor.spacing.x == 0.5
    assert w.settings.profiles == (profile,)
    assert w.open_path(w.image.info.path)
    assert w.editor.spacing is None and w.editor.annotation is None


def test_record_save_archive_and_search(image_window):
    w = image_window
    w.calibration.x.setText("0.125")
    create = RecordDialog(w, True)
    create.name.setText("Demo")
    create.fields["source"].setText("Generated")
    create.fields["configuration"].setText("Synthetic")
    create.fields["instrument"].setText("Example")
    create.store()
    saved, = decode(w.settings_path.read_bytes()).profiles
    assert saved.reference_size == (512, 256)
    assert saved.spacing == Spacing(0.125, 0.125)
    w.calibration.x.setText("1")
    edit = RecordDialog(w, True, saved)
    edit.name.setText("Renamed")
    edit.store()
    assert w.settings.profiles == (replace(saved, name="Renamed"),)
    browser = LibraryDialog(w, True)
    browser.search.setText("no match")
    assert not browser.item
    browser.search.setText("example")
    assert browser.item.profile_id == saved.profile_id
    browser.archive()
    assert not browser.item
    browser.archived.click()
    assert not browser.apply_button.isEnabled()
    browser.archive()
    assert w.settings.archived == ()


def test_preset_independence_and_restart(image_window, paths):
    w = image_window
    w.calibration.x.setText("0.5")
    w.editor.length.setText("25")
    w.editor.sizing.setCurrentText("px")
    w.editor.label.click()
    w.editor.backdrop.click()
    w.editor.color.choose((12, 240, 110, 255))
    expected = w.editor.style_settings()
    record = RecordDialog(w, False)
    record.name.setText("Green")
    record.store()
    w.editor.reset_style()
    LibraryDialog(w, False).apply()
    assert w.editor.style_settings() == expected
    assert w.editor.length.text() == "25" and w.editor.spacing.x == 0.5
    w.output_folder = str(paths[1].parent)
    w.close()
    reopened = MainWindow(w.settings_path)
    assert reopened.open_path(paths[0])
    assert reopened.editor.style_settings() == expected
    assert reopened.output_folder == w.output_folder
    assert not reopened.editor.length.text() and reopened.editor.spacing is None
    assert not reopened.export_button.isEnabled()
    reopened.close()


def test_portable_library(image_window, paths, profile, monkeypatch):
    w = image_window
    w.settings = w.settings.put(profile).put(Preset("Label", Style(label=True)))
    target = paths[1].with_suffix(".json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(target), ""))
    dlg = LibraryDialog(w, True)
    dlg.export_file()
    assert decode(target.read_bytes()) == Settings().put(profile)
    w.settings = Settings()
    dlg.import_file()
    assert w.settings.profiles == (profile,)
    assert w.editor.spacing is None


def test_reselect_and_resized_crop(image_window, profile):
    w = image_window
    w.settings = w.settings.put(profile).put(replace(profile, profile_id="another", name="Other"))
    browser = LibraryDialog(w, True)
    browser.history.setCurrentIndex(4)
    browser.crop.setText("100x100")
    browser.list.setCurrentRow(1)
    assert not browser.apply_button.isEnabled() and not browser.crop.text()
    browser.history.setCurrentIndex(4)
    browser.crop.setText("640 × 320")
    browser.apply()
    assert w.editor.candidate.crop_size == (640, 320)
    assert w.editor.spacing == Spacing(0.25, 0.5)
