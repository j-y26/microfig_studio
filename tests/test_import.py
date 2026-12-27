"""Importing shows every change first, and repeating an import adds nothing."""

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog
from test_manager import full, group, record  # noqa: F401

from microfig_studio.calibration import Spacing
from microfig_studio.profiles import Preset, Settings, decode, encode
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
    assert dialog.tree.topLevelItem(1).child(0).text(2) == "9 → 0.5 µm/px"
    # My version is kept unless the user says otherwise.
    assert dialog.go.text() == "Import 1"
    dialog.tree.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    assert not dialog.go.isEnabled() and dialog.merged() == mine
    dialog.different[0][1].setCurrentIndex(1)
    assert dialog.go.text() == "Import 1" and shared.profiles[1] in dialog.merged().profiles
    again = ImportDialog(window, shared, shared, "shared.json")
    assert not again.go.isEnabled() and "already in your library" in again.note.text()
    fresh = ImportDialog(window, Settings(), shared, "shared.json")
    assert fresh.go.text() == "Import 3" and "1 linked scale bar preset." in fresh.note.text()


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
