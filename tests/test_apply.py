"""Copying settings between open images always shows each change first."""

from dataclasses import replace

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt

from microfig_studio.calibration import Spacing
from microfig_studio.profiles import Preset, Settings
from microfig_studio.rendering import Style
from microfig_studio.ui.apply import ApplyDialog, changes
from test_matching import saved, write_camera, write_tag
from test_metadata import write_ome


def plain(path, width=256, height=128, **options):
    tif.imwrite(path, np.zeros((height, width), "u1"), metadata=None, **options)
    return path


@pytest.fixture
def three(window, tmp_path):
    """The same size and no metadata, so nothing in the files can warn about a mistake."""
    files = [plain(tmp_path / f"{name}.tif") for name in "abc"]
    assert window.workspace.open(files)
    return window.workspace


def pick(w, index):
    w.select(w.entries[index])


def plan(w, **parts):
    w.capture()
    parts = {"size": False, "length": False, "look": False, **parts}
    return changes(w, w.current, [e for e in w.targets() if e is not w.current], **parts)


def test_replacing_a_pixel_size_is_flagged(window, three):
    pick(three, 1)
    window.calibration.x.setText("0.1")
    window.calibration.apply_button.click()
    pick(three, 0)
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    b, c = plan(three, size=True)
    assert b.caution and "0.1 → 0.5 µm/px" in b.text
    assert not c.caution and "0.5 µm/px" in c.text and not c.problem
    # Planning alone changes nothing.
    assert three.entries[1].edits.x == "0.1" and not three.entries[2].patch

    dialog = ApplyDialog(three, three.current, three.entries[1:])
    # A pixel size is never copied unless asked for.
    assert not dialog.size.isChecked() and dialog.length.isChecked() and dialog.look.isChecked()
    dialog.size.click()
    rows = [dialog.rows.topLevelItem(i) for i in range(2)]
    assert [r.checkState(0) for r in rows] == [Qt.Unchecked, Qt.Checked]
    assert dialog.go.text() == "Apply to 1 image"
    dialog.accept()
    assert three.entries[1].edits.x == "0.1" and three.entries[2].patch
    dialog = ApplyDialog(three, three.current, three.entries[1:])
    dialog.size.click()
    dialog.rows.topLevelItem(0).setCheckState(0, Qt.Checked)
    dialog.accept()
    assert three.entries[1].spacing == Spacing(0.5, 0.5) and three.entries[1].changed


def test_size_replacement_uses_full_precision(window, three):
    pick(three, 1)
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    pick(three, 0)
    window.calibration.x.setText("0.25000001")
    window.calibration.apply_button.click()
    b, _ = plan(three, size=True)
    assert b.caution and "0.25 → 0.25000001" in b.text
    assert three.entries[1].spacing == Spacing(0.25, 0.25)


def test_incompatible_sizes_are_kept_with_a_reason(window, tmp_path):
    files = [tmp_path / f"{n}.tif" for n in "abc"]
    write_tag(files[0], 0.5)
    write_tag(files[1], 0.1)
    plain(files[2])
    w = window.workspace
    assert w.open(files)
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    b, c = plan(w, size=True)
    assert "sampling" in b.problem and "image size" in c.problem
    # Appearance can still be copied to them.
    window.editor.sizes["thickness"].setValue(3)
    b, c = plan(w, size=True, look=True)
    assert not b.problem and "appearance" in b.text and "sampling" in b.text
    dialog = ApplyDialog(w, w.current, w.entries[1:])
    dialog.size.click()
    dialog.accept()
    assert [e.edits.style.thickness for e in w.entries] == [3, 3, 3]
    assert [e.spacing for e in w.entries] == [Spacing(0.5, 0.5), None, None]


def test_too_long_bar_is_reported(window, three):
    pick(three, 1)
    window.calibration.x.setText("0.05")
    pick(three, 0)
    window.calibration.x.setText("0.5")
    window.editor.length.setText("20")
    b, c = plan(three, length=True)
    assert "20 µm" in b.problem and "12.8 µm" in b.problem
    assert not c.problem and "auto → 20 µm" in c.text
    dialog = ApplyDialog(three, three.current, three.entries[1:])
    row = dialog.rows.topLevelItem(0)
    assert row.checkState(0) == Qt.Unchecked and not row.flags() & Qt.ItemIsUserCheckable
    dialog.accept()
    assert three.entries[1].patch and not three.entries[1].edits.length
    assert three.entries[2].edits.length == "20"


def test_nothing_to_change_and_no_size_to_copy(window, three):
    assert all(c.problem == "Already the same" for c in plan(three, length=True, look=True))
    dialog = ApplyDialog(three, three.current, three.entries[1:])
    assert not dialog.size.isEnabled() and not dialog.go.isEnabled()
    dialog.look.click()
    dialog.length.click()
    assert not dialog.go.isEnabled()


def test_draft_can_copy_appearance_and_length_only(window, three):
    source, target, _ = three.entries
    window.calibration.x.setText("0.25")
    window.editor.length.setText("5")
    window.editor.sizes["thickness"].setValue(3)
    assert source.patch and source.accepted_spacing is None
    dialog = ApplyDialog(three, source, [target])
    assert not dialog.size.isEnabled()
    assert plan(three, size=True)[0].problem == "Already the same"
    dialog.accept()
    assert target.edits.length == "5" and target.edits.style.thickness == 3
    assert not target.ready and target.spacing is None


def test_exclusions_survive_refresh_and_new_conflicts_require_opt_in(window, three):
    source, calibrated, blank = three.entries
    pick(three, 1)
    window.calibration.x.setText("0.1")
    window.calibration.apply_button.click()
    pick(three, 0)
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    window.editor.length.setText("5")
    dialog = ApplyDialog(three, source, [calibrated, blank])
    assert len(dialog.chosen()) == 2
    dialog.rows.topLevelItem(1).setCheckState(0, Qt.Unchecked)
    dialog.length.click()  # Both rows temporarily have nothing to copy.
    dialog.length.click()
    assert [c.entry for c in dialog.chosen()] == [calibrated]
    dialog.size.click()
    assert not dialog.chosen()
    dialog.rows.topLevelItem(0).setCheckState(0, Qt.Checked)
    dialog.look.click()
    assert [c.entry for c in dialog.chosen()] == [calibrated]
    dialog.size.click()
    dialog.size.click()
    assert not dialog.chosen()
    dialog.rows.topLevelItem(1).setCheckState(0, Qt.Checked)
    dialog.look.click()
    assert [c.entry for c in dialog.chosen()] == [blank]
    dialog.accept()
    assert calibrated.spacing.x == 0.1 and not calibrated.edits.length
    assert blank.spacing.x == 0.25 and blank.edits.length == "5"


def test_ome_conflict_must_be_confirmed_on_that_image(window, tmp_path):
    files = [tmp_path / "a.tif", tmp_path / "b.tif"]
    for path in files:
        write_ome(path, 'PhysicalSizeX="0.25" PhysicalSizeY="0.25"')
    w = window.workspace
    assert w.open(files)
    window.calibration.x.setText("0.5")
    window.calibration.override.click()
    window.calibration.apply_button.click()
    change, = plan(w, size=True)
    assert "confirm" in change.text.lower() and not change.problem
    dialog = ApplyDialog(w, w.current, w.entries[1:])
    dialog.size.click()
    assert not dialog.chosen()
    dialog.rows.topLevelItem(0).setCheckState(0, Qt.Checked)
    dialog.accept()
    assert not w.entries[1].patch and w.entries[1].edits.pending
    pick(w, 1)
    assert window.calibration.pending
    window.calibration.override.click()
    assert window.editor.spacing == Spacing(0.5, 0.5)


def test_apply_cannot_copy_pending_override(window, tmp_path):
    source = tmp_path / "source.tif"
    write_ome(source, 'PhysicalSizeX="0.5" PhysicalSizeY="0.5"')
    w = window.workspace
    assert w.open([source, plain(tmp_path / "target.tif", 512)])
    a, b = w.entries
    window.calibration.x.setText("0.25")
    assert a.edits.pending
    dialog = ApplyDialog(w, a, [b])
    assert not dialog.size.isEnabled()
    assert plan(w, size=True)[0].problem == "Already the same"
    dialog.reject()
    assert not b.changed and not b.patch
    window.calibration.override.click()
    window.calibration.apply_button.click()
    dialog = ApplyDialog(w, a, [b])
    dialog.size.click()
    dialog.reject()
    assert not b.changed and not b.patch


def test_cancel_and_same_names(window, tmp_path):
    files = []
    for folder in ("one", "two", "three"):
        (tmp_path / folder).mkdir()
        files.append(plain(tmp_path / folder / "10x.tif"))
    w = window.workspace
    assert w.open(files)
    window.editor.length.setText("5")
    dialog = ApplyDialog(w, w.current, w.entries[1:])
    assert [dialog.rows.topLevelItem(i).text(0) for i in range(2)] == ["two/10x.tif", "three/10x.tif"]
    dialog.reject()
    assert not w.entries[1].edits.length


def test_reset_selected(window, three):
    window.calibration.x.setText("0.5")
    pick(three, 1)
    window.editor.length.setText("5")
    pick(three, 0)
    three.reset(three.entries[:2])
    assert window.editor.spacing is None and not any(e.changed for e in three.entries)


# Profiles saved while images are open

def test_saved_profile_reaches_matching_open_images(window, tmp_path):
    files = [tmp_path / f"{n}.tif" for n in "abcde"]
    for path in files[:4]:
        info = write_tag(path, 0.5)
    write_tag(files[4], 0.1)
    w = window.workspace
    assert w.open(files)
    pick(w, 2)
    window.calibration.x.setText("0.7")
    pick(w, 3)
    window.editor.length.setText("4")
    pick(w, 0)
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    profile = saved(info)
    window.settings = Settings().put(profile)
    window.profile_saved(profile, True)
    a, b, c, d, e = w.entries
    assert b.spacing == Spacing(0.5, 0.5) and b.edits.profile == profile and not b.changed
    assert c.edits.x == "0.7" and c.edits.profile is None
    assert d.spacing == Spacing(0.5, 0.5) and d.edits.length == "4" and d.changed
    assert e.spacing is None
    pick(w, 1)
    assert window.calibration.profile == profile and window.export_button.isEnabled()


def test_library_change_calibrates_the_current_image(window, tmp_path):
    info = write_tag(tmp_path / "a.tif", 0.5)
    assert window.open_path(info.path) and window.editor.spacing is None
    window.settings = Settings().put(saved(info))
    window.library_changed()
    assert window.editor.spacing == Spacing(0.5, 0.5)
    assert not window.workspace.current.changed


def test_row_states(window, tmp_path):
    files = [tmp_path / f"{n}.tif" for n in ("camera", "plain", "ome")]
    camera = write_camera(files[0])
    plain(files[1])
    write_ome(files[2], 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    window.settings = Settings().put(replace(saved(camera), name="4x"))
    w = window.workspace
    assert w.open(files)

    def states():
        return [w.rows.topLevelItem(i).text(0).split("\n")[1] for i in range(3)]

    assert states() == ["Choose profile", "Needs pixel size", "Review OME"]
    pick(w, 2)
    window.calibration.x.setText("0.5")
    assert states()[2] == "Confirm size •"
    window.calibration.override.click()
    assert states()[2] == "Apply size •"
    window.calibration.apply_button.click()
    assert states()[2] == "Ready •"
    window.settings = Settings()
    window.library_changed()
    assert states()[0] == "Needs pixel size"


def test_target_file_suggesting_another_size_is_flagged(window, tmp_path):
    # The source records nothing, so only the target's own file can reveal the mistake.
    files = [plain(tmp_path / "a.tif", 64, 64), tmp_path / "b.tif", tmp_path / "c.tif"]
    write_tag(files[1], 0.568)
    write_tag(files[2], 0.281)
    w = window.workspace
    assert w.open(files)
    window.calibration.x.setText("0.281")
    window.calibration.apply_button.click()
    b, c = plan(w, size=True)
    assert b.caution and "file suggests 0.568" in b.text and not b.problem
    assert not c.caution and "suggests" not in c.text
    dialog = ApplyDialog(w, w.current, w.entries[1:])
    dialog.size.click()
    assert [dialog.rows.topLevelItem(i).checkState(0) for i in range(2)] == [Qt.Unchecked, Qt.Checked]


def test_batch_preview_resolves_each_preset_length(window, three):
    pick(three, 1)
    window.calibration.x.setText("0.1")
    window.calibration.apply_button.click()
    pick(three, 0)
    window.editor.apply_preset(Preset("Fixed", Style(), 20))
    narrow, unknown = plan(three, length=True)
    assert "20 µm too wide" in narrow.text and not narrow.edits.length and not narrow.problem
    assert unknown.edits.length == "20" and not unknown.problem
    assert not three.entries[1].edits.length_preset  # Planning leaves the target untouched.
