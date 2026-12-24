"""The image list uses only temporary synthetic sources and isolated settings."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox

from microfig_studio.calibration import Spacing
from microfig_studio.ui.workspace import BatchJob, Workspace, check_folder
from test_matching import saved, write_tag
from test_metadata import write_ome


@pytest.fixture
def series(tmp_path):
    files = []
    for i in range(3):
        path = tmp_path / str(i) / "sample.tif"
        path.parent.mkdir()
        tif.imwrite(path, np.full((128, 256), i, "u2" if i else "u1"))
        files.append(path)
    return files


@pytest.fixture
def accept(monkeypatch):
    monkeypatch.setattr("microfig_studio.ui.workspace.report_dialog", lambda *_: True)


def pick(w, index):
    w.select(w.entries[index])


def answer(monkeypatch, reply):
    asked = []
    monkeypatch.setattr(Workspace, "ask_unexported",
                        lambda self, changed: (asked.append([e.info.path for e in changed]), reply)[1])
    return asked


# Opening and switching

def test_opening_adds(window, series):
    w = window.workspace
    assert not w.isHidden() and not w.entries
    assert window.open_path(series[0])
    window.calibration.x.setText("0.25")
    window.editor.length.setText("10")
    assert window.open_path(series[1])
    assert len(w.entries) == w.rows.topLevelItemCount() == 2 and w.active == 1
    assert window.editor.spacing is None and not window.editor.length.text()
    pick(w, 0)
    assert window.editor.length.text() == "10" and window.editor.annotation.geometry.width_px == 40
    assert w.open(series) and len(w.entries) == 3 and w.active == 2


def test_reopening_selects_and_keeps_edits(window, series):
    w = window.workspace
    assert w.open(series[:2] + [series[0]]) and w.active == 0
    window.calibration.x.setText("0.25")
    pick(w, 1)
    assert window.open_path(series[0])
    assert len(w.entries) == 2 and w.active == 0 and window.editor.spacing == Spacing(0.25, 0.25)


def test_reopening_a_replaced_file_reads_it_again(window, series, monkeypatch):
    w = window.workspace
    assert w.open(series[:2])
    window.calibration.x.setText("0.25")
    tif.imwrite(series[0], np.zeros((64, 64), "u1"))
    asked = answer(monkeypatch, "cancel")
    assert not window.open_path(series[0]) and len(w.entries) == 2 and asked == [[series[0]]]
    answer(monkeypatch, "discard")
    assert window.open_path(series[0])
    assert len(w.entries) == 2 and window.image.info.width == 64 and window.editor.spacing is None


def test_bad_file_keeps_open_images(window, series, tmp_path, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args[-1]))
    bad = tmp_path / "bad.tif"
    bad.write_text("not an image")
    assert window.open_path(series[0])
    assert not window.open_path(bad) and "bad.tif" in warned[0]
    assert window.workspace.open([bad, series[1]])
    assert [e.info.path for e in window.workspace.entries] == series[:2]
    assert window.workspace.active == 1


def test_list_visibility(window, series):
    w = window.workspace
    assert w.isVisible() and window.list_tool.isChecked()
    assert w.open(series) and not w.rows.topLevelItem(0).icon(0).isNull()
    window.toggle_focus()
    assert not w.isVisible()
    window.toggle_focus()
    assert w.isVisible()
    window.list_tool.click()
    assert not w.isVisible()
    # Opening more files respects the user's choice to hide the list.
    assert window.open_path(series[0]) and not w.isVisible()


def test_rows_have_room_for_both_lines(window, series, qt):
    w = window.workspace
    assert w.open(series)
    qt.processEvents()
    height = w.rows.visualItemRect(w.rows.topLevelItem(0)).height()
    assert height >= 2 * w.rows.fontMetrics().lineSpacing() + 14 and height >= w.rows.iconSize().height() + 14


# Unexported changes

def test_unedited_images_stay_clean(window, series, tmp_path):
    window.settings = window.settings.put(saved(write_tag(series[0], 0.5)))
    write_ome(series[1], 'PhysicalSizeX="0.25" PhysicalSizeY="0.25"')
    w = window.workspace
    assert w.open(series) and w.entries[0].patch
    for index in (1, 2, 0, 1, 2, 0):
        pick(w, index)
    assert not any(e.changed for e in w.entries)
    assert "•" not in window.windowTitle() and "•" not in w.rows.topLevelItem(0).text(0)


def test_change_marks_and_reverting_clears(window, series):
    w = window.workspace
    assert w.open(series[:2])
    window.calibration.x.setText("0.25")
    assert w.entries[0].changed and "•" in window.windowTitle()
    assert "•" in w.rows.topLevelItem(0).text(0)
    pick(w, 1)
    assert w.entries[0].changed and not w.entries[1].changed and "•" not in window.windowTitle()
    pick(w, 0)
    window.calibration.x.clear()
    assert not w.entries[0].changed


def test_display_range_is_not_a_change(window, series):
    assert window.open_path(series[1])
    window.display(0, 100)
    assert not window.workspace.entries[0].changed


def test_export_clears_only_what_was_exported(window, series, tmp_path, monkeypatch, qt):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(out))
    messages = []
    for kind in ("information", "warning"):
        monkeypatch.setattr(QMessageBox, kind, lambda *args: messages.append(args[1]))
    assert window.open_path(series[0])
    entry = window.workspace.entries[0]
    window.calibration.x.setText("0.25")

    def run():
        job = window.job
        assert job.wait(5000)
        qt.processEvents()

    window.export_image("tiff")
    run()
    assert messages == ["Export verified"] and not entry.changed
    window.editor.length.setText("5")
    window.export_image("tiff")
    window.editor.length.setText("6")  # Edited while the file was being written
    run()
    assert entry.changed
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(series[0].parent))
    window.export_image("tiff")
    run()
    assert messages[-1] == "Export incomplete" and entry.changed


# Closing

def test_close_selects_neighbour_then_empty_canvas(window, series, monkeypatch):
    asked = answer(monkeypatch, "cancel")
    w = window.workspace
    assert w.open(series)
    pick(w, 1)
    assert w.close_entries([w.entries[1]])
    assert w.active == 1 and window.image.info.path == series[2]
    assert w.close_entries([w.entries[1]])
    assert w.active == 0 and window.image.info.path == series[0]
    window.calibration.x.setText("0.25")
    answer(monkeypatch, "discard")
    window.close_current()
    assert not w.entries and w.active == -1 and window.image is None and not asked
    assert window.viewer.frame.isNull() and window.viewer.annotation is None
    assert not window.export_button.isEnabled() and not window.bar_tab.isEnabled()
    assert not window.fit_button.isEnabled() and window.info_tab.isChecked()
    window.edit_bar()
    window.close_current()
    window.grab()
    assert window.open_path(series[1]) and window.fit_button.isEnabled()
    assert window.editor.spacing is None


def test_close_background_image_keeps_current(window, series):
    w = window.workspace
    assert w.open(series)
    pick(w, 2)
    window.calibration.x.setText("0.25")
    assert w.close_entries([w.entries[0]])
    assert w.active == 1 and window.editor.spacing == Spacing(0.25, 0.25)
    assert w.entries[1].changed


def edit_two(window, series):
    w = window.workspace
    assert w.open(series)
    window.calibration.x.setText("0.25")
    pick(w, 1)
    window.calibration.x.setText("0.5")
    return w


def test_close_changed_prompts_once(window, series, tmp_path, monkeypatch, accept):
    w = edit_two(window, series)
    asked = answer(monkeypatch, "cancel")
    assert not window.close_all() and len(w.entries) == 3 and asked == [series[:2]]
    # Exporting into a source folder fails, so nothing may close.
    answer(monkeypatch, "export")
    monkeypatch.setattr(QMessageBox, "warning", lambda *_: None)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(series[0].parent))
    assert not window.close_all() and len(w.entries) == 3
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: "")
    assert not window.close_all() and len(w.entries) == 3
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(out))
    assert window.close_all() and not w.entries
    assert sorted(p.name for p in out.iterdir()) == ["sample_2_sb.tif", "sample_sb.tif"]


def test_quit_prompts_for_changes(window, series, monkeypatch):
    edit_two(window, series)
    asked = answer(monkeypatch, "cancel")
    assert not window.close() and window.isVisible() and len(asked) == 1
    answer(monkeypatch, "discard")
    assert window.close()


def test_look_is_remembered_after_closing_every_image(window, series):
    assert window.open_path(series[0])
    window.editor.sizes["thickness"].setValue(4)
    assert window.close_all() and window.close()
    assert window.settings.appearance.thickness == 4


def test_cannot_close_while_exporting(window, series, monkeypatch):
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[-1]))
    assert window.open_path(series[0])
    window.job = object()
    assert not window.close_all() and window.workspace.entries and "Wait" in messages[0]
    window.job = None


# Applying and exporting several images

def test_targets_follow_the_selection(window, series, accept):
    w = window.workspace
    assert w.open(series) and w.targets() == w.entries
    assert w.apply_button.text() == "Apply to all"
    window.calibration.x.setText("0.25")
    window.editor.length.setText("10")
    w.rows.topLevelItem(1).setSelected(True)
    assert w.targets() == w.entries[:2] and w.apply_button.text() == "Apply to 2 selected"
    w.apply("both")
    assert w.entries[1].edits.length == "10" and not w.entries[2].edits.length
    ready, report = w.preflight()
    assert len(ready) == len(report) == 2
    pick(w, 2)
    ready, report = w.preflight()
    assert len(ready) == 2 and "Needs pixel size" in report[2]


def test_single_image_hides_group_actions(window, series):
    w = window.workspace
    assert window.open_path(series[0]) and w.apply_button.isHidden() and w.save_button.isHidden()
    assert window.open_path(series[1]) and not w.apply_button.isHidden()


def test_profile_matches_conflicts_and_reset(window, series, accept):
    first = write_tag(series[0], 0.5)
    write_tag(series[1], 0.5)
    write_tag(series[2], 0.1)
    window.settings = window.settings.put(saved(first))
    w = window.workspace
    assert w.open(series)
    assert [bool(e.patch) for e in w.entries] == [True, True, False]
    window.editor.length.setText("5")
    w.apply("both")
    assert w.entries[1].patch.geometry.width_px == 10
    assert not w.entries[2].patch and not w.entries[2].edits.length
    pick(w, 1)
    assert window.calibration.profile.name == "Saved"
    w.apply("reset")
    assert not window.editor.length.text() and window.editor.spacing == Spacing(0.5, 0.5)
    assert not any(e.changed for e in w.entries)


def test_ome_override_is_per_file(window, series, accept):
    for path in series:
        write_ome(path, 'PhysicalSizeX="0.25" PhysicalSizeY="0.25"')
    w = window.workspace
    assert w.open(series)
    window.calibration.x.setText("0.5")
    pick(w, 1)
    window.calibration.use_detected.click()
    pick(w, 0)
    assert window.calibration.pending and not window.editor.annotation
    window.calibration.override.click()
    w.apply("size")
    assert len(w.preflight()[0]) == 1
    pick(w, 1)
    assert window.calibration.pending and not window.editor.annotation
    pick(w, 0)
    assert window.editor.spacing == Spacing(0.5, 0.5)


def test_verified_outputs_collision_and_changed_source(window, series, tmp_path, monkeypatch, accept):
    w = window.workspace
    assert w.open(series)
    original = [p.read_bytes() for p in series]
    window.calibration.x.setText("0.25")
    window.editor.length.setText("5")
    w.rows.topLevelItem(1).setSelected(True)
    w.apply("both")
    with pytest.raises(ValueError):
        check_folder(series[2].parent, w.entries)
    out = tmp_path / "out"
    out.mkdir()
    (out / "sample_sb.tif").write_bytes(b"existing")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(out))
    w.review("both")
    assert [e.result for e in w.entries] == ["Exported", "Exported", ""]
    assert not any(e.changed for e in w.entries)
    assert (out / "sample_sb.tif").read_bytes() == b"existing"
    for i, path in enumerate(series[:2], 2):
        array = tif.imread(out / f"sample_{i}_sb.tif")
        assert array.dtype == tif.imread(path).dtype
        assert (out / f"sample_{i}_overlay.png").exists()
        assert np.count_nonzero((array == np.iinfo(array.dtype).max).any(axis=0)) == 20
    assert [p.read_bytes() for p in series] == original
    ready, _ = w.preflight()
    series[0].write_bytes(b"changed")
    assert len(w.preflight()[0]) == 1
    job = BatchJob(ready, out, "overlay")
    job.run()
    assert not job.results[series[0]][0] and job.results[series[1]][0]


def test_cancel_between_files(window, series, tmp_path, accept):
    w = window.workspace
    assert w.open(series)
    window.calibration.x.setText("1")
    w.apply("size")
    job = BatchJob(w.preflight()[0], tmp_path, "overlay")
    job.progress.connect(lambda *_: job.requestInterruption(), Qt.DirectConnection)
    job.start()
    assert job.wait(5000)
    assert list(job.results) == [series[0]] and job.results[series[0]][0]


def test_x_only_ome_retains_source_after_switching_and_sharing(window, series, accept):
    write_ome(series[0], 'PhysicalSizeX="0.2"')
    tif.imwrite(series[1], np.zeros((128, 512), "u1"))
    w = window.workspace
    assert w.open(series)
    window.calibration.use_detected.click()
    w.apply("size")
    for _ in range(2):
        pick(w, 1)
        assert window.editor.candidate.source == "Shared calibration"
        assert window.editor.spacing == Spacing(0.2, None)
        pick(w, 0)
        assert window.editor.candidate.source == "OME physical pixel size"
        assert window.editor.spacing == Spacing(0.2, None)
    assert not w.entries[2].patch


def test_review_cancel_keeps_edits(window, series):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    w = window.workspace
    assert w.open(series)
    window.calibration.x.setText("0.25")
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
    w.review("both")
    assert window.editor.annotation and not w.entries[0].result


def test_close_button_shortcuts_and_reply_buttons(window, series, qt, monkeypatch):
    from PySide6.QtCore import QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QPushButton

    w = window.workspace
    assert w.open(series)
    QTest.mouseClick(w.rows.itemWidget(w.rows.topLevelItem(1), 1), Qt.LeftButton)
    qt.processEvents()
    assert [e.info.path for e in w.entries] == [series[0], series[2]] and w.active == 0
    window.activateWindow()
    QTest.keyClick(window.viewer, Qt.Key_W, Qt.ControlModifier)
    assert [e.info.path for e in w.entries] == [series[2]]

    # The real prompt. A blocked image cannot be exported, so Cancel is the default.
    monkeypatch.undo()
    entry = w.entries[0]
    seen = []

    def click(name):
        def run():
            box = QApplication.activeModalWidget()
            buttons = {b.text().replace("&", ""): b for b in box.findChildren(QPushButton)}
            seen.append((buttons["Export"].isEnabled(), box.informativeText()))
            buttons[name].click()
        QTimer.singleShot(0, run)

    window.editor.length.setText("5")
    click("Cancel")
    assert w.ask_unexported([entry]) == "cancel" and not seen[0][0] and "Needs pixel size" in seen[0][1]
    window.calibration.x.setText("0.25")
    for name, reply in [("Export", "export"), ("Don't export", "discard")]:
        click(name)
        assert w.ask_unexported([entry]) == reply and seen[-1][0]
    entry.saved = entry.edits  # Let the fixture close without a prompt
