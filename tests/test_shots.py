"""Shot grouping, one-time calibration, and live appearance changes."""

from dataclasses import replace
import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMenu, QStyle, QStyleOptionViewItem

from microfig_studio.calibration import Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.profiles import Preset, Settings
from microfig_studio.rendering import Style
from microfig_studio.shots import group, member_name, shot_name, split
from microfig_studio.ui.apply import ApplyDialog
from microfig_studio.ui.export import ExportDialog
from microfig_studio.ui.library import LibraryDialog
from microfig_studio.ui.workspace import Workspace
from test_matching import saved, write_camera, write_tag
from test_metadata import write_ome


def plain(path, width=256, height=128, **options):
    path.parent.mkdir(exist_ok=True)
    tif.imwrite(path, np.zeros((height, width), "u1"), metadata=None, **options)
    return path


# Recognising a shot

@pytest.mark.parametrize("stem, expected", [
    ("20X_AF591", ("20X", "AF591")), ("20x_DAPI", ("20x", "DAPI")), ("embryo-my stain", ("embryo-my", "stain")),
    ("a_DAPI+GFP", ("a", "DAPI+GFP")), ("40x_1024_1024_dapi", ("40x_1024_1024", "dapi")),
    ("a__b", ("a", "b")), ("细胞_核", ("细胞", "核")),
    ("sample_001", ("sample_001", "")), ("40x_1024_1024", ("40x_1024_1024", "")),
    ("mouse_20x", ("mouse_20x", "")), ("mouse 2.5X", ("mouse 2.5X", "")), ("10x", ("10x", "")),
    ("_DAPI", ("_DAPI", "")), ("sample_", ("sample_", ""))])
def test_split(stem, expected):
    assert split(stem) == expected


def names(groups):
    return [[i.path.stem for i in g] for g in groups]


def test_group(tmp_path):
    bare = ["10x_1024_1024", "20X_AF488", "20X_AF591", "20X_Merged", "20x_1024_1024", "20x_DAPI"]
    infos = [inspect_image(plain(tmp_path / f"{n}.tif")) for n in bare]
    infos += [write_tag(tmp_path / f"{n}.tif", 0.135) for n in ("40x_1024_1024", "40x_1024_1024_dapi")]
    assert names(group(infos)) == [["20X_AF488", "20X_AF591", "20X_Merged", "20x_DAPI"],
                                   ["40x_1024_1024", "40x_1024_1024_dapi"]]


def test_never_group(tmp_path):
    base = write_tag(tmp_path / "a_red.tif", 0.5)
    assert group([base, write_tag(tmp_path / "a_same.tif", 0.5)])
    (tmp_path / "b").mkdir()
    for other in (write_tag(tmp_path / "a_zoomed.tif", 0.25), write_tag(tmp_path / "b" / "a_folder.tif", 0.5),
                  write_tag(tmp_path / "a_size.tif", 0.5, size=32),
                  inspect_image(plain(tmp_path / "a_unknown.tif", 64, 64))):
        assert group([base, other]) == []
    assert group([base]) == []


def test_names():
    assert shot_name(["20X_AF488", "20X_AF591", "20x_DAPI"]) == "20X"
    assert member_name("20X_AF488", "20X") == "AF488" and member_name("20X", "20X") == "20X"
    assert shot_name(["embryo 1 red", "embryo 1 blue 2"]) == "embryo 1"
    assert shot_name(["nuclei", "actin"]) == "nuclei"
    assert member_name("actin", "nuclei") == "actin"


# The nested list

@pytest.fixture
def shot(window, tmp_path):
    """Three channels of one field and a file from elsewhere."""
    files = [plain(tmp_path / "in" / f"{n}.tif") for n in ("20X_DAPI", "other", "20X_GFP", "20X_Merged")]
    assert window.workspace.open(files)
    return window.workspace


def stems(entries):
    return [e.info.path.stem for e in entries]


def test_nested_rows(window, shot):
    w = shot
    assert stems(w.entries) == ["20X_DAPI", "20X_GFP", "20X_Merged", "other"]
    assert w.rows.topLevelItemCount() == 2
    parent = w.rows.topLevelItem(0)
    assert parent.childCount() == 3 and parent.isExpanded()
    assert "20X" in parent.text(0) and "3 images" in parent.text(0)
    assert [parent.child(i).text(0).split("\n")[0] for i in range(3)] == ["DAPI", "GFP", "Merged"]
    assert w.current is w.entries[0] and w.selected() == [w.entries[0]] and not parent.isSelected()
    assert all(w.rows.itemWidget(e.row, 1) for e in w.entries) and w.rows.itemWidget(parent, 1)


def click(w, row, modifier=Qt.NoModifier, x=None, button=Qt.LeftButton):
    rect = w.rows.visualItemRect(row)
    QTest.mouseClick(w.rows.viewport(), button, modifier, QPoint(rect.left() + 60 if x is None else x, rect.center().y()))


def test_clicking_the_shot_selects_its_images(window, shot, qt):
    w, parent = shot, shot.rows.topLevelItem(0)
    qt.processEvents()
    click(w, w.entries[3].row)
    assert w.current is w.entries[3]
    click(w, parent)
    assert w.selected() == w.entries[:3] and w.current is w.entries[0] and parent.isSelected()
    assert w.apply_button.text() == "Apply to 2 selected…"
    dialog = ExportDialog(w)
    assert dialog.scope.currentText() == "3 selected"
    dialog.reject()
    click(w, parent)
    assert w.selected() == w.entries[:3]
    click(w, w.entries[1].row, Qt.ControlModifier)
    assert w.selected() == [w.entries[0], w.entries[2]] and not parent.isSelected()
    click(w, w.entries[1].row, Qt.ControlModifier)
    assert parent.isSelected() and len(w.selected()) == 3
    click(w, parent, Qt.ControlModifier)
    assert not parent.isSelected() and not w.selected()
    click(w, w.entries[2].row)
    assert w.selected() == [w.entries[2]] and w.current is w.entries[2]


def test_arrow_folds_without_selecting(window, shot, qt):
    w, parent = shot, shot.rows.topLevelItem(0)
    qt.processEvents()
    click(w, w.entries[3].row)
    click(w, parent, x=8)
    assert not parent.isExpanded() and w.current is w.entries[3] and w.selected() == [w.entries[3]]
    assert parent.text(0).startswith("▸")
    # A folded shot stays folded when the list is rebuilt, and opens for the image being shown.
    assert w.open([plain(w.entries[3].info.path.parent / "zebra.tif")])
    parent = w.rows.topLevelItem(0)
    assert not parent.isExpanded()
    w.select(w.entries[1])
    assert parent.isExpanded() and parent.text(0).startswith("▾")


def test_later_files_join_and_closing_dissolves(window, shot, tmp_path):
    w = shot
    first = w.entries[0]
    first_shot = first.shot
    assert w.open([plain(tmp_path / "in" / "20X_AF700.tif")])
    assert first.shot is first_shot and len(w.members(first_shot)) == 4
    assert stems(w.entries)[-1] == "other" and w.current.info.path.stem == "20X_AF700"
    assert w.close_entries([e for e in w.members(first_shot) if e is not first])
    assert first.shot is None and w.rows.topLevelItemCount() == 2 and w.current is w.entries[1]
    assert first.row.text(0).startswith("20X_DAPI")


def test_close_button_of_a_shot_closes_it(window, shot, qt, monkeypatch):
    w = shot
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    asked = []
    monkeypatch.setattr(Workspace, "ask_unexported", lambda self, c: (asked.append(len(c)), "discard")[1])
    w.rows.itemWidget(w.rows.topLevelItem(0), 1).click()
    qt.processEvents()
    assert asked == [3] and stems(w.entries) == ["other"] and w.current is w.entries[0]


# Shared settings

def test_calibration_is_applied_once_and_matching_lengths_still_follow(window, shot):
    w = shot
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    window.editor.length.setText("5")
    a, b, c, other = w.entries
    assert [e.spacing and e.spacing.x for e in w.entries] == [0.25, 0.25, 0.25, None]
    assert b.edits.length == "5" and b.patch and b.changed and "•" in b.row.text(0)
    assert other.edits.length == "" and not other.changed
    w.select(b)
    assert window.calibration.x.text() == "0.25" and window.editor.length.text() == "5"
    window.editor.length.setText("10")
    assert a.edits.length == c.edits.length == "10"


def test_values_set_apart_stay_apart(window, shot):
    """Typing passes through other numbers. Meeting a member's own value on the way must not link it."""
    w = shot
    a, b, c, _ = w.entries
    w.take_out([b])
    w.select(b)
    window.calibration.x.setText("0.2")
    window.editor.length.setText("5")
    w.join([a, b, c])
    w.select(a)
    for text in ("0", "0.", "0.2", "0.25"):
        window.calibration.x.setText(text)
        assert not c.spacing
    window.calibration.x.editingFinished.emit()
    for text in ("5", "50"):
        window.editor.length.setText(text)
    assert (b.spacing.x, b.edits.length) == (0.2, "5")
    assert (c.spacing, c.edits.length) == (None, "50")
    window.calibration.apply_button.click()
    assert b.edits.manual_draft and b.spacing == Spacing(0.2, 0.2)
    assert c.accepted_spacing == Spacing(0.25, 0.25)
    assert (b.edits.length, c.edits.length) == ("5", "50")


def test_color_is_per_image_and_the_rest_is_shared(window, shot):
    from dataclasses import replace
    w = shot
    before = window.editor.style_settings()
    window.editor.apply_style(replace(before, color=(0, 0, 0, 255), background=(255, 255, 255, 255),
                                      corner="top-left", thickness=before.thickness + 1))
    for member in w.entries[1:3]:
        style = member.edits.style
        assert style.color == (255, 255, 255, 255) and style.background is None
        assert style.corner == "top-left" and style.thickness == before.thickness + 1
    window.editor.visible_bar.setChecked(False)
    assert w.entries[1].edits.visible


def test_size_units_never_mix(window, shot):
    """A thickness set apart in one unit must not be read in another."""
    from dataclasses import replace
    w = shot
    a, b, c, _ = w.entries
    w.take_out([b])
    w.select(b)
    window.editor.apply_style(replace(window.editor.style_settings(), thickness=2))
    w.join([a, b, c])
    w.select(a)
    window.editor.apply_style(replace(window.editor.style_settings(), sizing="px", thickness=6, corner="top-left"))
    assert (b.edits.style.sizing, b.edits.style.thickness, b.edits.style.corner) == ("%", 2, "top-left")
    assert (c.edits.style.sizing, c.edits.style.thickness) == ("px", 6)


def test_each_image_confirms_its_own_ome_conflict(window, tmp_path):
    w = window.workspace
    files = [tmp_path / f"a_{n}.tif" for n in ("red", "green")]
    for path in files:
        write_ome(path, 'PhysicalSizeX="0.4" PhysicalSizeY="0.4"')
    assert w.open(files)
    a, b = w.entries
    assert a.shot and a.shot is b.shot
    window.calibration.x.setText("0.9")
    assert a.edits.pending and not b.edits.pending and not b.patch
    window.calibration.confirm_override()
    assert b.edits.review_ome
    window.calibration.apply_button.click()
    assert b.edits.review_ome and "conflicting OME" in window.status.toolTip()
    dialog = ApplyDialog(w, a, [b])
    dialog.size.click()
    assert not dialog.chosen()
    dialog.rows.topLevelItem(0).setCheckState(0, Qt.Checked)
    dialog.accept()
    assert a.spacing and b.spacing is None and w.state(b) == "Confirm size"
    w.select(b)
    window.calibration.confirm_override()
    window.calibration.apply_button.click()
    window.editor.length.setText("5")
    assert a.edits.length == "5" and a.spacing and b.spacing
    w.select(a)
    window.calibration.x.setText("0.8")
    assert b.spacing == Spacing(0.9, 0.9) and not b.edits.pending
    window.calibration.confirm_override()
    assert b.spacing == Spacing(0.9, 0.9)
    window.calibration.apply_button.click()
    assert b.accepted_spacing == Spacing(0.9, 0.9) and not b.edits.pending
    assert "different pixel size" in window.status.toolTip()


def mixed_shot(window, folder):
    """Only the OME channel can detect a conflicting manual override."""
    a, b = folder / "shot_A.tif", folder / "shot_B.tif"
    write_ome(a, 'PhysicalSizeX="0.5" PhysicalSizeY="0.5"')
    plain(b, 512, 128, resolution=(20000, 20000), resolutionunit="CENTIMETER")
    w = window.workspace
    assert w.open([a, b]) and w.current.shot
    window.editor.label.setChecked(False)
    window.editor.length.setText("30")
    return w


@pytest.mark.parametrize("previous", [False, True])
def test_pending_override_cannot_publish_pixels(window, tmp_path, previous):
    w = mixed_shot(window, tmp_path)
    a, b = w.entries
    panel = window.calibration
    if previous:
        panel.apply_button.click()
        assert b.spacing == Spacing(0.5, 0.5)
        b.result = "Exported"
        b.saved = b.edits
    before = (b.edits, b.spacing, b.patch, b.result, b.changed)
    panel.x.setText("0.25")
    panel.x.editingFinished.emit()
    assert a.edits.pending and not a.patch
    assert (b.edits, b.spacing, b.patch, b.result, b.changed) == before
    dialog = ExportDialog(w, [a, b])
    assert [o.entry for o in dialog.ready()] == ([b] if previous else [])
    if previous:
        target = dialog.ready()[0].target
        dialog.accept()
        assert np.count_nonzero(tif.imread(target).any(axis=0)) == 60
    else:
        dialog.reject()
    panel.override.click()  # Same text, new decision.
    assert (b.edits, b.spacing, b.patch, b.result, b.changed) == before
    panel.apply_button.click()
    if previous:
        assert (b.edits, b.spacing, b.patch, b.result, b.changed) == before
        replace_size = ApplyDialog(w, a, [b])
        replace_size.size.click()
        assert not replace_size.chosen()
        replace_size.rows.topLevelItem(0).setCheckState(0, Qt.Checked)
        replace_size.accept()
    assert a.spacing == b.spacing == Spacing(0.25, 0.25)
    assert b.edits.candidate.image is b.info
    dialog = ExportDialog(w, [a, b])
    assert len(dialog.ready()) == 2
    dialog.rename("confirmed", b)
    target = next(o.target for o in dialog.ready() if o.entry is b)
    dialog.accept()
    assert np.count_nonzero(tif.imread(target).any(axis=0)) == 120


def test_manual_typing_and_clear_are_local(window, shot, qt):
    panel = window.calibration
    a, b, c, _ = shot.entries
    window.calibration_tab.click()
    panel.x.setFocus()
    qt.processEvents()
    QTest.keyClicks(panel.x, "0.2")
    assert a.spacing and not b.spacing and not c.spacing
    QTest.keyClicks(panel.x, "5")
    QTest.keyClick(panel.x, Qt.Key_Return)
    assert a.patch and not a.ready and not b.spacing and not c.spacing
    panel.apply_button.click()
    assert b.spacing == c.spacing == Spacing(0.25, 0.25)
    panel.x.clear()
    panel.x.editingFinished.emit()
    assert not a.spacing and b.spacing == c.spacing == Spacing(0.25, 0.25)
    panel.x.setText("0.25000001")
    window.editor.length.setText("5")
    assert b.spacing == Spacing(0.25, 0.25) and b.edits.length == "5"
    panel.apply_button.click()
    assert a.accepted_spacing == Spacing(0.25000001, 0.25000001)
    assert b.spacing == c.spacing == Spacing(0.25, 0.25)


def test_pending_size_survives_switch_without_sharing(window, tmp_path):
    w = mixed_shot(window, tmp_path)
    a, b = w.entries
    window.calibration.x.setText("0.25")
    w.select(b)
    assert not b.spacing and not b.edits.pending
    w.select(a)
    assert window.calibration.pending and not b.spacing
    window.calibration.override.click()
    assert not b.spacing
    window.calibration.apply_button.click()
    assert b.spacing == Spacing(0.25, 0.25)


def test_manual_group_conflict_and_reset_stay_local(window, tmp_path):
    source = tmp_path / "scope.tif"
    write_ome(source, 'PhysicalSizeX="0.5"')
    w = window.workspace
    assert w.open([source, plain(tmp_path / "unmarked.tif", 512)])
    a, b = w.entries
    w.join([a, b])
    panel = window.calibration
    panel.y.setText("0.5")
    panel.x.setText("0.25")
    assert a.edits.pending and not b.spacing
    w.reset([a])
    assert not a.spacing and not b.spacing and not b.changed
    panel.apply_button.click()
    assert a.spacing == b.spacing == Spacing(0.5, None)
    assert b.edits.candidate.source == "Shared calibration"
    w.select(b)
    assert window.editor.spacing == Spacing(0.5, None)
    assert panel.non_square.isChecked() and not panel.y.text()


def test_separate_axes_commit_together(window, shot):
    panel = window.calibration
    a, b, *_ = shot.entries
    panel.non_square.click()
    panel.x.setText("0.3")
    panel.x.editingFinished.emit()
    assert not a.spacing and not b.spacing
    panel.y.setText("0.4")
    assert not b.spacing
    panel.y.editingFinished.emit()
    assert not b.spacing
    panel.apply_button.click()
    assert b.spacing == Spacing(0.3, 0.4)
    panel.non_square.click()
    assert b.spacing == Spacing(0.3, 0.4)
    panel.apply_button.click()
    assert a.accepted_spacing == Spacing(0.3, 0.3)
    assert b.accepted_spacing == Spacing(0.3, 0.4)


def test_late_channel_does_not_inherit_unfinished_edit(window, tmp_path):
    w = window.workspace
    assert w.open([plain(tmp_path / "field_red.tif")])
    window.calibration.x.setText("0.2")
    assert w.open([plain(tmp_path / "field_blue.tif")])
    assert w.current.shot and not w.current.spacing and not w.current.patch


def test_reset_and_apply_do_not_leak(window, shot):
    w = shot
    window.editor.length.setText("5")
    w.reset([w.entries[0]])
    assert [e.edits.length for e in w.entries[:3]] == ["", "5", "5"]
    window.editor.length.setText("20")
    assert [e.edits.length for e in w.entries[:3]] == ["20", "5", "5"]


# Grouping by hand

def menu_texts(w, monkeypatch):
    shown = []
    monkeypatch.setattr(QMenu, "popup", lambda self, *_: shown.extend(
        (a.text(), a.isEnabled()) for a in self.actions() if a.text()))
    w.show_menu(w.rows.visualItemRect(w.current.row).center())
    return shown


def test_group_and_ungroup(window, shot, monkeypatch, qt):
    w = shot
    a, b, c, other = w.entries
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    qt.processEvents()
    assert ("Remove from group", True) in menu_texts(w, monkeypatch)
    w.take_out([a, b, c])
    assert not any(e.shot for e in w.entries) and w.rows.topLevelItemCount() == 4
    assert b.spacing.x == 0.25
    # Taken apart on purpose, so a later file does not pull them together again.
    assert w.open([plain(a.info.path.parent / "20X_Late.tif")])
    assert not any(e.shot for e in w.entries)
    w.select(other)
    a.row.setSelected(True)
    assert ("Group", True) in menu_texts(w, monkeypatch)
    w.join(w.selected())
    assert a.shot and a.shot is other.shot and other.spacing is None
    assert w.selected() == [a, other] and w.current is other
    assert w.rows.topLevelItem(0).isSelected()
    assert ("Ungroup", True) in menu_texts(w, monkeypatch)


def test_group_needs_one_image_size(window, tmp_path, monkeypatch):
    w = window.workspace
    assert w.open([plain(tmp_path / "one.tif"), plain(tmp_path / "two.tif", 300)])
    w.entries[1].row.setSelected(True)
    assert ("Group (image sizes differ)", False) in menu_texts(w, monkeypatch)


def test_nested_status_and_mark_fit(window, shot, qt):
    """Nested rows are narrower. The longest common status and the change mark must stay visible."""
    w, row = shot, shot.entries[0].row
    window.editor.length.setText("5")
    qt.processEvents()
    status = row.text(0).split("\n")[1]
    assert status == "Needs pixel size •"
    # Ask Qt for the text area itself, including the padding it adds. Allow for a scroll bar.
    option = QStyleOptionViewItem()
    w.rows.initViewItemOption(option)
    index = w.rows.indexFromItem(row)
    w.rows.itemDelegate().initStyleOption(option, index)
    option.rect = w.rows.visualRect(index)
    area = w.rows.style().subElementRect(QStyle.SE_ItemViewItemText, option, w.rows)
    margin = 2 * (w.rows.style().pixelMetric(QStyle.PM_FocusFrameHMargin, option, w.rows) + 1)
    room = area.width() - margin - (0 if w.rows.verticalScrollBar().isVisible() else 10)
    assert w.rows.fontMetrics().horizontalAdvance(status) <= room


def test_later_channels_wait_for_another_apply(window, shot, tmp_path):
    w, folder = shot, tmp_path / "in"
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    window.editor.length.setText("5")
    late = [plain(folder / f"20X_{n}.tif") for n in ("AF700", "Cy5")]
    assert w.open(late)
    new = [e for e in w.entries if e.info.path in late]
    assert all(not e.spacing and not e.changed for e in new)
    assert not window.calibration.x.text()
    window.calibration.x.setText("0.5")
    assert w.members(new[0].shot)[0].spacing.x == 0.25
    window.calibration.apply_button.click()
    assert all(e.spacing.x == (0.5 if e in new else 0.25) for e in w.members(new[0].shot))
    # A file from elsewhere, or a shot whose images disagree, gives no answer.
    assert w.open([plain(folder / "unrelated.tif")]) and w.current.spacing is None
    member = new[0]
    w.take_out([member])
    w.select(member)
    window.calibration.x.setText("0.9")
    w.join([e for e in w.entries if e.info.path.stem.startswith("20")])
    assert w.open([plain(folder / "20X_Last.tif")])
    assert w.current.shot is member.shot and w.current.spacing is None


def test_later_channel_waits_for_a_confirmed_size(window, tmp_path):
    w = window.workspace
    assert w.open([plain(tmp_path / "a_red.tif")])
    assert w.open([plain(tmp_path / "a_green.tif")])
    assert w.current.shot and w.current.spacing is None and not w.current.changed


def test_manual_calibration_scope(window, shot):
    panel = window.calibration
    a, b, c, other = shot.entries
    window.calibration_tab.click()
    assert panel.linked_images.isVisible() and panel.linked_images.isChecked()
    assert panel.linked_images.text().endswith("(3)")
    panel.linked_images.click()
    panel.x.setText("0.25")
    assert a.patch and not a.ready
    panel.apply_button.click()
    assert a.ready and not (b.spacing or c.spacing or other.spacing)
    shot.select(other)
    assert panel.linked_images.isHidden()


def test_profile_manager_applies_profile_and_preset_with_selected_scope(window, shot):
    a, b, c, other = shot.entries
    preset = Preset("Shot preset", Style(corner="top-left"), 5)
    profile = replace(saved(a.info), preset_id=preset.profile_id)
    window.settings = Settings(profiles=(profile,), presets=(preset,))
    browser = LibraryDialog(window, True, profile)
    assert browser.linked_images.isChecked() and browser.linked_images.text().endswith("(3)")
    assert browser.apply_button.text() == "Apply to images"
    browser.linked_images.click()
    assert browser.apply_button.text() == "Apply to image"
    browser.apply_button.click()
    assert a.ready and a.edits.profile == profile and a.edits.length == "5"
    assert not (b.spacing or c.spacing or other.spacing)
    browser = LibraryDialog(window, True, profile)
    browser.apply_button.click()
    assert all(e.ready and e.edits.profile == profile and e.edits.length == "5"
               and e.edits.style.corner == "top-left" for e in (a, b, c))
    assert not other.spacing


def test_profile_skips_pending_and_independently_calibrated_members(window, tmp_path):
    files = [tmp_path / f"shot_{color}.tif" for color in ("red", "green", "blue")]
    for path in files:
        write_ome(path, 'PhysicalSizeX="0.5" PhysicalSizeY="0.5"')
    w = window.workspace
    assert w.open(files)
    source, pending, independent = w.entries
    panel = window.calibration
    panel.linked_images.setChecked(False)
    w.select(pending)
    panel.x.setText("0.1")
    w.select(independent)
    panel.x.setText("0.25")
    panel.override.click()
    panel.apply_button.click()
    w.select(source)
    before = (pending.edits, independent.edits)
    preset = Preset("Shot preset", Style(corner="top-left"), 5)
    profile = replace(saved(source.info), preset_id=preset.profile_id)
    window.settings = Settings(profiles=(profile,), presets=(preset,))
    browser = LibraryDialog(window, True, profile)
    browser.apply_button.click()
    assert source.ready and source.edits.length == "5"
    assert (pending.edits, independent.edits) == before
    assert pending.edits.pending and independent.accepted_spacing == Spacing(0.25, 0.25)
    assert "2 skipped" in window.status.text()


def test_profile_checks_ome_on_each_shot_member(window, tmp_path):
    w = mixed_shot(window, tmp_path)
    ome, tag_only = w.entries
    w.select(tag_only)
    profile = saved(tag_only.info, spacing=Spacing(0.25, 0.25))
    window.settings = Settings(profiles=(profile,))
    browser = LibraryDialog(window, True, profile)
    browser.apply_button.click()
    assert tag_only.ready and tag_only.spacing == profile.spacing
    assert ome.edits.review_ome and not ome.ready
    assert "conflicting OME" in window.status.toolTip()
    w.select(ome)
    browser = LibraryDialog(window, True, profile)
    browser.apply_button.click()
    assert ome.edits.profile == profile and ome.edits.pending and not ome.ready
    # Selecting the image decodes it again, producing equivalent file metadata.
    assert ome.edits.candidate.image == ome.info
    window.calibration.override.click()
    assert ome.ready and ome.spacing == tag_only.spacing


def test_quick_profile_uses_inspector_scope(window, tmp_path):
    infos = [write_camera(tmp_path / f"shot_{channel}.tif") for channel in ("red", "blue")]
    profile = saved(infos[0])
    window.settings = Settings(profiles=(profile,))
    w = window.workspace
    assert w.open([info.path for info in infos])
    a, b = w.entries
    window.calibration.linked_images.setChecked(False)
    window.card.buttons[0].click()
    assert a.edits.profile == profile and b.edits.profile is None
    w.select(b)
    window.calibration.linked_images.setChecked(True)
    window.card.buttons[0].click()
    assert a.edits.profile == b.edits.profile == profile
    assert a.ready and b.ready


def test_automatic_profile_uses_confirmed_members_with_incomplete_metadata(window, tmp_path):
    a = write_tag(tmp_path / "shot_red.tif", 0.5)
    b = write_tag(tmp_path / "shot_blue.tif", 0.5, extratags=[(272, "s", 0, "Camera B", True)])
    c = write_tag(tmp_path / "shot_green.tif", 0.5)
    profile = saved(a)
    window.settings = Settings(profiles=(profile,))
    w = window.workspace
    assert w.open([a.path, b.path, c.path])
    first, incomplete, third = w.entries
    assert first.shot is incomplete.shot is third.shot
    assert first.edits.profile == third.edits.profile == profile
    assert incomplete.edits.profile is None
    w.join(w.entries)
    assert all(e.edits.profile == profile and e.ready for e in w.entries)


def test_different_automatic_profiles_flag_the_shot(window, tmp_path):
    a = write_tag(tmp_path / "shot_red.tif", 0.5)
    b = write_tag(tmp_path / "shot_blue.tif", 0.5, extratags=[(272, "s", 0, "Camera B", True)])
    window.settings = Settings(profiles=(saved(a, "Scope A"), saved(b, "Scope B")))
    w = window.workspace
    assert w.open([a.path, b.path])
    assert all(e.edits.profile is None for e in w.entries)
    warning = window.calibration.shot_warning.text()
    assert "Scope A" in warning and "Scope B" in warning
    assert window.card.buttons  # The user can still select a profile explicitly.


def test_automatic_profile_uses_corroborating_ome_sampling(window, tmp_path):
    first, second = [tmp_path / f"shot_{color}.tif" for color in ("red", "blue")]
    write_ome(first, 'PhysicalSizeX="0.5" PhysicalSizeY="0.5"')
    # Omitting binning prevents a direct match while both axes still corroborate sampling.
    with tif.TiffFile(first) as image:
        description = image.pages[0].description.replace(' Binning="2x2"', "")
    tif.imwrite(second, np.zeros((128, 512, 3), "u1"), photometric="rgb",
                description=description, metadata=None)
    profile = saved(inspect_image(first))
    window.settings = Settings(profiles=(profile,))
    w = window.workspace
    assert w.open([first, second])
    a, b = w.entries
    assert w.matches(a).exact == (profile,) and not w.matches(b).exact
    assert a.shot and a.shot is b.shot
    assert a.edits.profile == b.edits.profile == profile
    assert a.ready and b.ready


def test_late_calibration_fits_preset_per_image(window, shot):
    a, b, c, _ = shot.entries
    shot.select(a)
    window.editor.apply_preset(Preset("Fixed", Style(), 20))
    assert all(e.edits.length == "20" for e in (a, b, c))
    window.calibration.x.setText("0.1")  # 25.6 µm field, still a local draft
    assert not a.edits.length and "too wide" in window.editor.message.text()
    assert b.edits.length == c.edits.length == "20"
    window.calibration.apply_button.click()
    assert all(e.ready and not e.edits.length for e in (a, b, c))
    shot.select(b)
    assert "20 µm is too wide" in window.card.length_note.text()
    window.calibration.linked_images.setChecked(False)
    window.calibration.x.setText("0.2")
    window.calibration.apply_button.click()
    assert b.edits.length == "20" and not a.edits.length and not c.edits.length


def test_late_ome_preserves_typed_length(window, tmp_path):
    path = tmp_path / "sample.tif"
    write_ome(path, 'PhysicalSizeX="0.1" PhysicalSizeY="0.1"')
    assert window.open_path(path)
    window.editor.apply_preset(Preset("Fixed", Style(), 40))
    window.editor.units.setCurrentText("nm")
    assert window.editor.length.text() == "40000"
    window.calibration.apply_button.click()
    assert not window.editor.length.text() and "too wide" in window.editor.message.text()
    window.editor.length.setText("60000")
    window.workspace.reload(window.workspace.current)
    assert window.editor.length.text() == "60000"
    assert "exceeds" in window.editor.message.text() and not window.workspace.current.ready


@pytest.mark.parametrize("linked", [True, False])
def test_reference_uses_existing_calibration_scope(window, shot, linked):
    a, b, c, _ = shot.entries
    shot.select(a)
    window.reference_tool.click()
    window.reference.distance.setText("20")
    window.reference.pixels.setText("80")
    window.calibration.linked_images.setChecked(linked)
    window.calibration.apply_button.click()
    assert a.accepted_spacing == Spacing(0.25, 0.25)
    assert b.accepted_spacing == c.accepted_spacing == (Spacing(0.25, 0.25) if linked else None)
    window.reference_tool.click()
    window.reference.distance.setText("10")
    window.reference.pixels.setText("50")
    shot.select(b)
    assert a.accepted_spacing == Spacing(0.25, 0.25) and window.reference.isHidden()


def test_reference_ome_conflict_requires_review(window, tmp_path):
    path = tmp_path / "reference.tif"
    write_ome(path, 'PhysicalSizeX="0.5" PhysicalSizeY="0.5"')
    assert window.open_path(path)
    window.reference_tool.click()
    window.reference.distance.setText("25")
    window.reference.pixels.setText("100")
    panel = window.calibration
    panel.apply_button.click()
    assert panel.pending and not window.workspace.current.ready
    panel.override.click()
    assert not window.workspace.current.ready
    panel.apply_button.click()
    assert window.workspace.current.accepted_spacing == Spacing(0.25, 0.25)
