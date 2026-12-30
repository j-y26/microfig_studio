"""Synthetic records and isolated config directories. Never access user settings."""

from dataclasses import replace
from datetime import date
import json

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtWidgets import QFileDialog, QMessageBox

from microfig_studio.calibration import CalibrationProfile, Spacing
from microfig_studio.profiles import Preset, Settings, decode, default_name, encode, library_path, load, save
from microfig_studio.rendering import Style
from microfig_studio.ui.library import ImportDialog, LibraryDialog, RecordDialog
from microfig_studio.ui.main_window import MainWindow
from test_matching import saved, write_tag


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
    second = first.put(Preset("Label", style))
    save(path, first)
    save(path, second)
    assert load(path) == (second, "")
    library = library_path(path)
    assert decode(library.with_suffix(".bak").read_bytes()).profiles == first.profiles
    # Session choices and the shareable library never mix.
    assert b"/private/example" not in library.read_bytes()
    assert not decode(path.read_bytes()).profiles


def test_older_settings_migrate_once(profile, tmp_path):
    path = tmp_path / "settings.json"
    old = Settings(output_folder="/x").put(profile).put(Preset("A", Style()))
    path.write_bytes(encode(old))
    settings, error = load(path)
    assert settings == old and not error
    save(path, settings)
    assert load(path) == (old, "") and library_path(path).exists()
    assert decode(path.with_suffix(".bak").read_bytes()) == old


@pytest.mark.parametrize("broken", ["settings.json", "library.json"])
def test_one_damaged_file_keeps_the_other(profile, tmp_path, broken):
    path = tmp_path / "settings.json"
    save(path, Settings(output_folder="/x").put(profile))
    (tmp_path / broken).write_bytes(b"damaged")
    settings, error = load(path)
    assert broken in error
    assert settings.output_folder == ("" if broken == "settings.json" else "/x")
    assert settings.profiles == ((profile,) if broken == "settings.json" else ())
    before = {f: f.read_bytes() for f in tmp_path.iterdir()}
    with pytest.raises(ValueError):
        save(path, Settings())
    assert {f: f.read_bytes() for f in tmp_path.iterdir()} == before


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


def test_import_keeps_profile_with_its_own_preset(profile):
    """A colliding preset ID must not hand the profile somebody else's preset."""
    mine = Preset("White", Style())
    theirs = replace(mine, style=Style(label=True), length=20)
    linked = replace(profile, preset_id=mine.profile_id)
    merged = Settings().put(mine).merge(Settings().put(theirs).put(linked))
    assert merged.presets[0] == mine
    imported, = merged.profiles
    preset = merged.preset(imported)
    assert (preset.style, preset.length) == (theirs.style, 20) and preset.name == "White (2)"
    assert decode(encode(merged)) == merged


@pytest.mark.parametrize("length,unit", [(0, "µm"), (-1, "µm"), (True, "µm"), (5, "px"), ("5", "µm")])
def test_invalid_preset_length(length, unit):
    data = json.loads(encode(Settings().put(Preset("A", Style(), 5))))
    data["presets"][0].update(length=length, unit=unit)
    with pytest.raises(ValueError):
        decode(json.dumps(data).encode())


def test_profile_history_and_overrides(image_window, profile, monkeypatch):
    w = image_window
    w.settings = w.settings.put(profile)
    w.editor.length.setText("12")
    w.editor.label.click()
    appearance = w.editor.style_settings()
    library = LibraryDialog(w, True)
    assert not library.apply_button.isEnabled()
    library.select(profile)
    # The image is smaller than the reference, so its history must be stated.
    assert not library.history.isHidden() and not library.apply_button.isEnabled()
    library.history.setCurrentIndex(library.history.findData("crop_resize"))
    library.crop.setText("not a size")
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    library.apply()
    assert warnings and w.editor.spacing is None
    library.history.setCurrentIndex(library.history.findData("resize"))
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
    path = w.image.info.path
    assert w.close_all() and w.open_path(path)
    assert w.editor.spacing is None and w.editor.annotation is None


def test_record_save_delete_and_search(image_window):
    w = image_window
    w.calibration.x.setText("0.125")
    w.calibration.apply_button.click()
    create = RecordDialog(w, True)
    create.name.setText("Demo")
    create.fields["source"].setText("Generated")
    create.fields["configuration"].setText("Synthetic")
    create.fields["instrument"].setText("Example")
    create.store()
    saved, = load(w.settings_path)[0].profiles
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
    asked = []
    browser.confirm = lambda *args: asked.append(args) or len(asked) > 1
    browser.delete()
    assert "Renamed" in asked[0][1] and w.settings.profiles
    browser.delete()
    assert not w.settings.profiles and not load(w.settings_path)[0].profiles
    assert not browser.item and w.editor.spacing.x == 1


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


def test_share_a_profile_with_its_preset(image_window, paths, profile, monkeypatch):
    w = image_window
    look, other = Preset("Label", Style(label=True), 20), Preset("Other", Style())
    profile = replace(profile, preset_id=look.profile_id)
    second = replace(profile, name="Second", profile_id="second", preset_id=other.profile_id)
    w.settings = Settings().put(look).put(other).put(profile).put(second)
    target = paths[1].with_suffix(".json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(target), ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(target), ""))
    dlg = LibraryDialog(w, True)
    dlg.select(profile)
    dlg.export_one.trigger()
    assert decode(target.read_bytes()) == Settings().put(look).put(profile)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    dlg.export_one.trigger()
    assert "exists" in warnings.pop()
    w.settings = Settings()

    def confirm_import(dialog):
        dialog.confirm.click()
        return dialog.go.isEnabled()

    monkeypatch.setattr(ImportDialog, "exec", confirm_import)
    dlg.import_file()
    dlg.import_file()  # Repeating an import adds nothing
    assert w.settings.profiles == (profile,) and w.settings.presets == (look,)
    assert w.editor.spacing is None


def test_reselect_and_resized_crop(image_window, profile):
    w = image_window
    w.settings = w.settings.put(profile).put(replace(profile, profile_id="another", name="Other"))
    browser = LibraryDialog(w, True)
    browser.select(profile)
    browser.history.setCurrentIndex(browser.history.findData("crop_resize"))
    browser.crop.setText("100x100")
    browser.select(w.settings.profiles[1])
    assert not browser.apply_button.isEnabled() and not browser.crop.text()
    browser.history.setCurrentIndex(browser.history.findData("crop_resize"))
    browser.crop.setText("640 × 320")
    browser.apply()
    assert w.editor.candidate.crop_size == (640, 320)
    assert w.editor.spacing == Spacing(0.25, 0.5)


def setup(size=(1024, 1024), zoom=None, **more):
    values = dict(name="", instrument="Scope", objective="40x Oil", collection="Lab") | more
    return CalibrationProfile(configuration="", spacing=Spacing(0.2, 0.2), source="Test", reference_size=size,
                              zoom=zoom, **values)


def titles(*items):
    settings = Settings(profiles=items)
    return [settings.title(p) for p in items]


def test_titles():
    big = (2048, 2048)
    assert titles(setup()) == ["Scope · 40x Oil · 1024 × 1024"]
    assert titles(setup(big, short_name="S8"), setup(None)) == ["S8 · 40x Oil · 2048 × 2048", "Scope · 40x Oil"]
    # Zoom appears only where the names would be the same without it.
    assert titles(setup(zoom=1.0), setup(zoom=2.0), setup(big, zoom=2.0)) == [
        "Scope · 40x Oil · zoom 1 · 1024 × 1024", "Scope · 40x Oil · zoom 2 · 1024 × 1024", "Scope · 40x Oil · 2048 × 2048"]
    assert titles(setup(name="FLIM", zoom=1.0), setup(zoom=2.0)) == ["FLIM", "Scope · 40x Oil · 1024 × 1024"]
    assert titles(setup(objective="")) == ["Scope · 1024 × 1024"]
    assert titles(setup(None, objective="", instrument="")) == ["Unnamed profile"]


def test_labels_become_names():
    """Earlier versions showed a label after the objective, and stored suggested names that repeat the fields."""
    old = [setup(name="Scope · 40x · 1024×1024"), setup((512, 512), 2.1, name="Scope · 40x · zoom 2.10 · 512×512"),
           setup(name="FLIM"), setup(zoom=1.0, name="FLIM"), setup(name="Scope · 40x Oil · 1024×1024")]
    data = json.loads(encode(Settings(presets=(Preset("Look", Style()),)), portable=True))
    for item in old:
        row = json.loads(encode(Settings(profiles=(item,)), portable=True))["profiles"][0]
        del row["short_name"]
        data["profiles"].append(row)
    settings = decode(json.dumps(data).encode())
    assert [p.name for p in settings.profiles] == [
        "", "", "Scope · 40x Oil · 1024 × 1024 · FLIM", "Scope · 40x Oil · zoom 1 · 1024 × 1024 · FLIM",
        "Scope · 40x Oil · 1024 × 1024 (2)"]
    assert decode(encode(settings, portable=True)) == settings


def test_same_setup_twice():
    settings = Settings().put(setup())
    with pytest.raises(ValueError, match="You already have Scope · 40x Oil · 1024 × 1024. Change the size or zoom, or type"):
        settings.put(setup())
    settings = settings.put(setup(name="FLIM")).put(setup((512, 512)))
    assert len(settings.profiles) == 3
    with pytest.raises(ValueError, match="has that name"):
        settings.put(setup((256, 256), name="flim"))
    settings.put(setup(name="FLIM", instrument="Other"))
    # An import numbers a clash instead, and recognises it the next time.
    other = Settings().put(replace(setup(), spacing=Spacing(0.3, 0.3)))
    merged = settings.merge(other)
    assert merged.profiles[-1].name == default_name(setup()) + " (2)" and merged.merge(other) == merged


def test_short_name_belongs_to_the_microscope():
    def shorts(settings):
        return [p.short_name for p in settings.profiles]

    settings = Settings().put(setup()).put(setup(collection="Elsewhere")).put(setup((512, 512), short_name="S"))
    assert shorts(settings) == ["S", "", "S"]
    assert settings.short_name(" lab", "SCOPE ") == "S" and settings.short_name("Lab", "New") is None
    # It stays with a renamed microscope, but not with a profile that belongs to another one.
    first, _, last = settings.profiles
    assert shorts(settings.move((first, last), renamed=True, instrument="New")) == ["", "S", "S"]
    assert shorts(settings.move((first,), instrument="New")) == ["", "S", ""]
    assert shorts(settings.move((settings.profiles[1],), collection="Lab")) == ["S", "S", "S"]
    # An import follows the name in use here, and is still recognised the next time.
    other = Settings().put(setup((256, 256), short_name="Theirs")).put(setup(instrument="New", short_name="N"))
    merged = settings.merge(other)
    assert shorts(merged) == ["S", "", "S", "S", "N"] and merged.merge(other) == merged


def test_preset_fits():
    def fits(length, unit="µm"):
        return Preset("Look", Style(), length, unit).fits(100)
    assert fits(None) and fits(50) and fits(50000, "nm")
    assert not fits(51) and not fits(0.051, "mm")


def test_usual_preset():
    a, b, c = (Preset(name, Style(), profile_id=name) for name in "abc")
    items = [setup(preset_id="b"), setup((512, 512), preset_id="b"), setup(None, preset_id="a"),
             setup(objective="10x Air", preset_id="c"), setup((1, 1), objective="10x Air"),
             setup(instrument="Other", objective="4x", preset_id="a"), setup(instrument="Other", preset_id="a")]
    settings = Settings(presets=(c, b, a), profiles=tuple(items))
    assert settings.usual_preset("scope", "40x Oil") == b
    assert settings.usual_preset("Scope", "10x Air") == c
    assert settings.usual_preset("Scope", "63x Oil") == b  # Most used on this microscope
    assert settings.usual_preset("New", "63x Oil") == a  # Most used overall
    assert Settings(presets=(a,), profiles=(setup(), setup(None, preset_id="gone"))).usual_preset("Scope", "40x Oil") is None


@pytest.fixture
def fields(window, tmp_path):
    """Two scans, 60 and 200 µm wide, whose profiles share one preset of 50 µm."""
    look = Preset("Look", Style(thickness=2), 50)
    settings, files = Settings().put(look), []
    for i, um in enumerate((60, 200)):
        info = write_tag(tmp_path / f"{um}.tif", um / 100, 100)
        files.append(info.path)
        settings = settings.put(replace(saved(info, "", Spacing(um / 100, um / 100)), preset_id=look.profile_id,
                                        objective=f"{i + 1}0x Air", profile_id=str(um)))
    window.settings = settings
    return window, files


def test_auto_means_auto(window, tmp_path):
    look = Preset("Look", Style(), None, "nm")
    info = write_tag(tmp_path / "a.tif", 0.5, 100)
    item = replace(saved(info), preset_id=look.profile_id)
    assert window.open_path(info.path)
    window.editor.length.setText("7")
    window.settings = Settings().put(look).put(item)
    window.find_matches()
    window.choose_profile(item)
    assert window.editor.length.text() == "" and window.editor.unit == "nm"
    assert window.editor.annotation.geometry.requested_um == 10


def test_each_image_decides_whether_a_length_fits(fields):
    window, files = fields
    assert window.workspace.open(files)
    lengths = [e.edits.length for e in window.workspace.entries]
    assert lengths == ["", "50"] and all(e.patch for e in window.workspace.entries)
    window.workspace.select(window.workspace.entries[0])
    card = window.card
    assert card.preset.full == "Preset · Look · 50 µm" and card.length_note.text() == "50 µm is too wide here, using Auto"
    window.editor.length.setText("40")  # The user's own length stays, however wide
    assert card.length_note.isHidden() and window.editor.annotation.geometry.requested_um == 40
    window.workspace.select(window.workspace.entries[1])
    assert card.length_note.isHidden()


def test_pending_calibration_decides_too(fields, tmp_path):
    window, files = fields
    assert window.open_path(files[1])  # 200 µm by its own tag
    window.choose_profile(window.settings.profiles[0])
    assert window.calibration.pending and window.editor.length.text() == ""


def test_preset_by_hand_says_so(fields):
    window, files = fields
    assert window.open_path(files[0])
    browser = LibraryDialog(window, False)
    browser.apply()
    assert window.editor.length.text() == "" and window.editor.style_settings().thickness == 2
    assert window.status.text() == "50 µm is wider than half of this image. Using Auto."
    assert window.open_path(files[1])
    LibraryDialog(window, False).apply()
    assert window.editor.length.text() == "50" and "wider" not in window.status.text()


def test_session_changes_leave_the_library_alone(window, profile, paths):
    """A library restored by hand while the app is open must survive the text size and closing."""
    window.save_settings(Settings().put(profile))
    path = library_path(window.settings_path)
    raw = encode(Settings().put(replace(profile, profile_id="restored", name="Restored")), portable=True)
    path.write_bytes(raw)
    window.text_sizes[115].trigger()
    assert path.read_bytes() == raw and load(window.settings_path)[0].text_size == 115
    window.used = True
    window.close()
    assert path.read_bytes() == raw


def test_changed_library_is_not_overwritten(window, profile, monkeypatch):
    window.save_settings(Settings().put(profile))
    path = library_path(window.settings_path)
    raw = encode(Settings().put(replace(profile, profile_id="restored", name="Restored")), portable=True)
    path.write_bytes(raw)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    before = window.settings
    assert not window.save_settings(window.settings.put(replace(profile, profile_id="new", name="New")))
    assert len(warnings) == 1 and "changed outside this window" in warnings[0]
    assert path.read_bytes() == raw and window.settings == before


def test_library_created_meanwhile_is_kept(window, profile, monkeypatch):
    raw = encode(Settings().put(profile), portable=True)
    library_path(window.settings_path).parent.mkdir(exist_ok=True)
    library_path(window.settings_path).write_bytes(raw)
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: None)
    assert not window.save_settings(window.settings.put(replace(profile, profile_id="new", name="New")))
    assert library_path(window.settings_path).read_bytes() == raw


def test_missing_library_is_written_again(window, profile):
    window.save_settings(Settings().put(profile))
    library_path(window.settings_path).unlink()
    assert window.save_settings(replace(window.settings, text_size=115))
    assert load(window.settings_path)[0].profiles == (profile,)


def nested():
    return b"[" * 100_000 + b"]" * 100_000


@pytest.mark.parametrize("change,message", [
    (lambda raw: nested(), "Invalid"),
    (lambda raw: raw.replace(b'"x":', b'"x": 9, "x":', 1), "twice"),
    (lambda raw: raw.replace(b'"version": 1', b'"version": 1, "version": 1', 1), "twice"),
    (lambda raw: raw + b" " * 5_000_000, "too large"),
    (lambda raw: raw.replace(b'"version": 1', b'"version": 99', 1), "Unsupported library format 99"),
], ids=["nested", "twice", "twice at the top", "size", "newer"])
def test_unsafe_json(profile, change, message):
    raw = encode(Settings().put(profile), portable=True)
    assert change(raw) != raw
    with pytest.raises(ValueError, match=message):
        decode(change(raw))


def test_damaged_library_still_starts(qt, tmp_path):
    path = tmp_path / "settings.json"
    library_path(path).write_bytes(nested())
    window = MainWindow(path)
    assert window.settings_error and library_path(path).read_bytes() == nested()


def test_session_version_is_independent(profile, tmp_path, monkeypatch):
    monkeypatch.setattr("microfig_studio.profiles.SETTINGS_VERSION", 7)
    path = tmp_path / "settings.json"
    settings = Settings().put(profile)
    save(path, settings)
    assert json.loads(path.read_bytes())["version"] == 7
    assert json.loads(library_path(path).read_bytes())["version"] == 1
    assert load(path) == (settings, "")
