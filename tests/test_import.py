"""Importing shows every change first, and repeating an import adds nothing."""

from dataclasses import replace
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox
from test_manager import full, group, record  # noqa: F401

from microfig_studio.calibration import Fingerprint, Spacing
from microfig_studio.profiles import (
    Preset, Settings, decode, decode_import, encode, encode_export, library_path, read_import,
)
from microfig_studio.rendering import Style
from microfig_studio.ui.library import ImportDialog, LibraryDialog


@pytest.fixture
def shared():
    look = Preset("Look", Style(), profile_id="look")
    return (Settings().put(look).put(replace(record("Low"), preset_id="look"))
            .put(replace(record("Mid"), preset_id="look")).put(record("High")))


def edited(library, **changes):
    item = library.profiles[1]
    return library.put(replace(item, **changes))


def statuses(mine, other):
    return {c.item.name: c.status for c in mine.compare(other)}


def test_compare_and_choices(shared):
    assert set(statuses(shared, shared).values()) == {"same"}
    mine = edited(shared, spacing=Spacing(9, 9))
    assert statuses(mine, shared) == {"Look": "same", "Low": "same", "Mid": "different", "High": "same"}
    mid = shared.profiles[1]
    assert mine.merge(shared, {mid.profile_id: "mine"}) == mine
    theirs = mine.merge(shared, {mid.profile_id: "theirs"})
    assert len(theirs.profiles) == 3 and mid in theirs.profiles
    both = mine.merge(shared, {mid.profile_id: "both"})
    assert sorted(p.name for p in both.profiles) == ["High", "Low", "Mid", "Mid (2)"]


@pytest.mark.parametrize("choice", ["both", None])
def test_repeating_an_import_adds_nothing(shared, choice):
    """An edited record once gained another copy on every import."""
    mine = edited(shared, notes="Checked again")
    choices = {shared.profiles[1].profile_id: choice} if choice else None
    once = mine.merge(shared, choices)
    assert len(once.profiles) == 4
    assert once.merge(shared, choices) == once and set(statuses(once, shared).values()) == {"same"}


def test_copies_stay_known_when_their_preset_was_copied_too(shared):
    mine = shared.put(replace(shared.presets[0], length=20))
    mine = edited(mine, notes="Mine")
    once = mine.merge(shared)
    assert len(once.presets) == 2 and len(once.profiles) == len(mine.profiles) + 1
    assert once.merge(shared) == once and decode(encode(once)) == once


def test_linked_presets_travel_only_with_their_profiles(shared):
    low, mid, high = shared.profiles
    skip = {p.profile_id: "skip" for p in shared.profiles}
    assert Settings().merge(shared, skip) == Settings()
    only_high = Settings().merge(shared, {**skip, high.profile_id: "add"})
    assert only_high.profiles == (high,) and not only_high.presets
    with_low = Settings().merge(shared, {**skip, low.profile_id: "add"})
    assert with_low.presets == shared.presets and with_low.preset(with_low.profiles[0]).name == "Look"


def test_keep_my_preset_but_take_the_profile(shared):
    mine = shared.put(replace(shared.presets[0], length=20)).remove([shared.profiles[1]])
    result = mine.merge(shared, {"look": "mine", shared.profiles[1].profile_id: "add"})
    added = next(p for p in result.profiles if p.name == "Mid")
    assert result.preset(added).length == 20 and len(result.presets) == 1


def test_use_imported_never_takes_a_name_in_use(shared):
    mid = shared.profiles[1]
    mine = edited(shared, name="Renamed").put(replace(mid, profile_id="other", notes="Unrelated"))
    result = mine.merge(shared, {mid.profile_id: "theirs"})
    assert {p.profile_id: p.name for p in result.profiles if p.profile_id in ("other", mid.profile_id)} == {
        "other": "Mid", mid.profile_id: "Mid (2)"}


def test_preview(window, shared):
    mine = edited(shared, spacing=Spacing(9, 9)).remove([shared.profiles[2]])
    dialog = ImportDialog(window, mine, shared, "shared.json")
    sections = [dialog.tree.topLevelItem(i).text(0) for i in range(dialog.tree.topLevelItemCount())]
    assert sections == ["New (1)", "Different from yours (1)", "Already in your library (2)"]
    assert "High" in dialog.details.toPlainText()
    assert not dialog.go.isEnabled()
    dialog.accept()
    assert not dialog.result()
    dialog.confirm.click()
    dialog.tree.setCurrentItem(dialog.tree.topLevelItem(1).child(0))
    text = dialog.details.toPlainText()
    assert "Current" in text and "Imported" in text and "9 µm/px" in text and "0.5 µm/px" in text
    assert "#f1be75" in dialog.details.toHtml()
    assert dialog.go.isEnabled()
    # My version is kept unless the user says otherwise.
    assert dialog.go.text() == "Import 1"
    dialog.tree.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    assert not dialog.go.isEnabled() and dialog.merged() == mine
    dialog.different[0][1].setCurrentIndex(1)
    assert dialog.go.text() == "Import 1" and shared.profiles[1] in dialog.merged().profiles
    assert not dialog.confirm.isChecked() and not dialog.go.isEnabled()
    dialog.confirm.click()
    dialog.different[0][1].setCurrentIndex(2)
    assert not dialog.go.isEnabled() and "Mid (2)" in dialog.details.toPlainText()
    again = ImportDialog(window, shared, shared, "shared.json")
    assert not again.go.isEnabled() and "already in your library" in again.note.text()
    fresh = ImportDialog(window, Settings(), shared, "shared.json")
    assert fresh.go.text() == "Import 3" and "1 linked scale bar preset." in fresh.note.text()


def test_read_only_preview(window):
    profile = replace(record("Scope"), spacing=Spacing(0.12345678901234, None),
                      notes="<b>Check adapter</b>", fingerprint=Fingerprint(device="Camera", size=(512, 512)))
    dialog = ImportDialog(window, Settings(), Settings().put(profile), "Scope")
    text = dialog.details.toPlainText()
    assert "0.12345678901234 µm/px" in text and "Unknown" in text and "Camera" not in text
    dialog.more.click()
    assert "Camera" in dialog.details.toPlainText() and profile.notes in dialog.details.toPlainText()
    dialog.confirm.click()
    dialog.go.click()
    assert dialog.result() and dialog.merged().profiles == (profile,)


def test_preset_preview_and_profile_link(window, shared):
    mine = Settings().put(replace(shared.presets[0], length=123.456789, unit="nm"))
    dialog = ImportDialog(window, mine, shared, "Linked")
    assert "Auto" in dialog.details.toPlainText() and "123.456789 nm" in dialog.details.toPlainText()
    dialog.different[0][1].setCurrentIndex(2)
    assert "Look (2)" in dialog.details.toPlainText()
    result = dialog.merged()
    assert result.preset(result.profiles[0]).name == "Look (2)"
    only = ImportDialog(window, Settings(), mine, "Presets")
    assert only.confirm.isHidden() and only.warning.isHidden() and only.go.isEnabled()
    assert "123.456789 nm" in only.details.toPlainText()


def test_set_all_at_once(window, shared):
    mine = shared
    for item in shared.profiles:
        mine = mine.put(replace(item, notes="Mine"))
    dialog = ImportDialog(window, mine, shared, "shared.json")
    dialog.all.setCurrentIndex(dialog.all.findData("theirs"))
    dialog.set_all()
    dialog.show()
    choice = dialog.different[0][1]
    assert choice.height() >= choice.sizeHint().height()
    assert dialog.go.text() == "Import 3"
    assert set(dialog.merged().profiles) == set(shared.profiles)


def test_cancel_and_result(window, shared, tmp_path, monkeypatch):
    file = tmp_path / "shared.json"
    file.write_bytes(encode(shared, portable=True))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(file), ""))
    browser = LibraryDialog(window, True)
    monkeypatch.setattr(ImportDialog, "exec", lambda self: False)
    browser.import_file()
    assert not window.settings.profiles
    monkeypatch.setattr(ImportDialog, "exec", lambda self: True)
    browser.import_file()
    assert browser.count.text() == "3 profiles added, 1 preset added"


def test_export_the_open_group(full, tmp_path, monkeypatch):  # noqa: F811
    suggested = []

    def ask(_, title, name, kinds):
        suggested.append(name)
        return str(tmp_path / f"{len(suggested)}.json"), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", ask)
    browser = LibraryDialog(full, True)
    assert not browser.export_group.isEnabled()
    group(browser, "place", "north")
    assert browser.export_group.text() == "Export this collection…"
    browser.export_group.trigger()
    group(browser, "place", "north", "alpha")
    assert browser.export_group.text() == "Export this microscope…"
    browser.export_group.trigger()
    assert suggested == ["North.json", "North - Alpha.json"]
    assert [len(decode((tmp_path / f"{n}.json").read_bytes()).profiles) for n in (1, 2)] == [4, 3]


@pytest.mark.parametrize("raw,message", [
    (b'{"version":2,"profiles":[],"presets":[]}', "Unsupported library format 2"),
    (None, "1,000"), (b" " * 5_000_001, "too large"), (b"[" * 100_000 + b"]" * 100_000, "Invalid")], ids=["future", "records", "size", "nested"])
def test_import_refuses_politely(window, tmp_path, monkeypatch, raw, message):
    if raw is None:
        raw = encode(Settings(presets=tuple(Preset(f"P{i}", Style()) for i in range(1001))), portable=True)
    path = tmp_path / "shared.json"
    path.write_bytes(raw)
    warnings = []
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(path), ""))
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    before = window.settings
    dialog = LibraryDialog(window, True)
    monkeypatch.setattr(dialog, "import_library", lambda *_: pytest.fail("No preview expected"))
    dialog.import_file()
    assert len(warnings) == 1 and message in warnings[0]
    assert window.settings == before and not library_path(window.settings_path).exists()


def test_app_release_does_not_gate_import(shared, tmp_path):
    data = json.loads(encode_export(shared))
    assert set(data) == {"version", "profiles", "presets"} and data["version"] == 1
    path = tmp_path / "newer.json"
    path.write_text(json.dumps(data | {"app_version": "99.0.0"}))
    assert read_import(path) == shared
    # A producer label cannot make an unfamiliar calibration field safe to ignore.
    data["profiles"][0]["spacing"]["unknown_unit"] = "nm"
    with pytest.raises(ValueError):
        decode_import(json.dumps(data).encode())


def test_transfer_limit_counts_linked_presets(shared, monkeypatch):
    monkeypatch.setattr("microfig_studio.profiles.IMPORT_RECORDS", 3)
    assert decode_import(encode_export(shared.selection(shared.profiles[:2]))).presets == shared.presets
    # Storage remains independent of the per-file sharing limit.
    raw = encode(shared, portable=True)
    assert decode(raw) == shared
    with pytest.raises(ValueError, match="at most 3"):
        decode_import(raw)
    with pytest.raises(ValueError, match="at most 3"):
        encode_export(shared)


def test_documented_library_matches_writer():
    reference = Path(__file__).resolve().parents[1] / "references" / "LIBRARY_FORMAT.md"
    if not reference.is_file():
        pytest.skip("The local library reference is outside version control.")
    example = reference.read_text(encoding="utf-8").split("```json", 1)[1].split("```", 1)[0].encode()
    assert json.loads(encode_export(decode_import(example))) == json.loads(example)
