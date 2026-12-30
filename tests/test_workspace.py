"""The image list uses only temporary synthetic sources and isolated settings."""

import threading
import time
import weakref

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox, QProgressDialog

from microfig_studio import image_io
from microfig_studio.calibration import Spacing
from microfig_studio.ui.apply import ApplyDialog
from microfig_studio.ui.workspace import Workspace
from test_image_io import change_table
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


def pick(w, index):
    w.select(w.entries[index])


def apply(w, *parts):
    """Copy the named parts to the targets, including flagged ones."""
    dialog = ApplyDialog(w, w.current, [e for e in w.targets() if e is not w.current])
    for name in ("size", "length", "look"):
        getattr(dialog, name).setChecked(name in parts)
    for i in range(dialog.rows.topLevelItemCount()):
        row = dialog.rows.topLevelItem(i)
        if row.flags() & Qt.ItemIsUserCheckable:
            row.setCheckState(0, Qt.Checked)
    dialog.accept()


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


def test_missing_strips_do_not_enter_batch(window, series, tmp_path, monkeypatch):
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warned.append(args[-1]))
    bad = tmp_path / "incomplete.tif"
    tif.imwrite(bad, np.arange(1, 4097, dtype="u2").reshape(64, 64), compression="lzw",
                rowsperstrip=16, metadata=None, byteorder="<")
    for name in ("StripOffsets", "StripByteCounts"):
        change_table(bad, name, count=3)
    assert window.workspace.open([series[0], bad, series[1]])
    assert [e.info.path for e in window.workspace.entries] == series[:2]
    assert bad.name in warned[0]


def test_unknown_tag_keeps_good_rows(window, series, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    change_table(series[1], "Compression", first=63099)
    assert window.workspace.open(series)
    assert [e.info.path for e in window.workspace.entries] == series[::2]
    assert "63099" in warnings[0]


def test_switch_without_cache_reuses_thumbnail(window, series, monkeypatch):
    from microfig_studio.ui import workspace

    w = window.workspace
    assert w.open(series)
    w.recent.images.clear()
    monkeypatch.setattr(workspace, "thumbnail", lambda *_: pytest.fail("Rebuilt an existing icon"))
    assert w.select(w.entries[1])


def test_batch_releases_thumbnails_before_display(window, series, monkeypatch):
    from microfig_studio.ui import workspace

    observed, warnings = [], []
    read, show = workspace.load_image, window.show_path

    def load(path, **kwargs):
        if path == series[1]:
            raise MemoryError()
        image = read(path, **kwargs)
        observed.append(weakref.ref(image.pixels))
        return image

    def display(*args):
        assert all(ref() is None for ref in observed)  # Running out of memory released the first one too
        return show(*args)

    monkeypatch.setattr(image_io, "keep_limit", lambda kept: 0)
    monkeypatch.setattr(workspace, "load_image", load)
    monkeypatch.setattr(window, "show_path", display)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    assert window.workspace.open(series)
    assert [e.info.path for e in window.workspace.entries] == series[::2]
    assert "memory" in warnings[0].lower()


def test_list_visibility(window, series):
    w = window.workspace
    assert w.isVisible() and window.list_tool.isChecked()
    assert w.open(series) and not w.rows.topLevelItem(0).icon(0).isNull()
    window.toggle_focus()
    assert not w.isVisible()
    window.toggle_focus()
    assert w.isVisible()
    window.list_tool.click()
    assert not w.isVisible() and window.list_tool.isVisible()
    # The button leads the toolbar, above the canvas tools.
    assert window.list_tool.y() < window.pan.y()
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
    assert not window.export_button.isEnabled() and not window.empty.isHidden()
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


def test_close_changed_prompts_once(window, series, monkeypatch):
    w = edit_two(window, series)
    asked = answer(monkeypatch, "cancel")
    assert not window.close_all() and len(w.entries) == 3 and asked == [series[:2]]
    answer(monkeypatch, "discard")
    assert window.close_all() and not w.entries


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

def test_targets_follow_the_selection(window, series):
    w = window.workspace
    assert w.open(series) and w.targets() == w.entries
    assert w.apply_button.text() == "Apply to all…"
    window.calibration.x.setText("0.25")
    window.editor.length.setText("10")
    w.rows.topLevelItem(1).setSelected(True)
    assert w.targets() == w.entries[:2] and w.apply_button.text() == "Apply to 1 selected…"
    apply(w, "size", "length", "look")
    assert w.entries[1].edits.length == "10" and not w.entries[2].edits.length
    assert [w.state(e) for e in w.entries] == ["Apply size", "Needs pixel size", "Needs pixel size"]
    assert not window.export_button.isEnabled()
    window.calibration.apply_button.click()
    apply(w, "size")
    assert [w.state(e) for e in w.entries] == ["Ready", "Ready", "Needs pixel size"]
    assert window.export_button.isEnabled()


def test_single_image_hides_group_actions(window, series):
    w = window.workspace
    assert window.open_path(series[0]) and w.apply_button.isHidden()
    assert window.open_path(series[1]) and not w.apply_button.isHidden()


def test_profile_matches_conflicts_and_reset(window, series):
    first = write_tag(series[0], 0.5)
    write_tag(series[1], 0.5)
    write_tag(series[2], 0.1)
    window.settings = window.settings.put(saved(first))
    w = window.workspace
    assert w.open(series)
    assert [bool(e.patch) for e in w.entries] == [True, True, False]
    window.editor.length.setText("5")
    apply(w, "size", "length", "look")
    assert w.entries[1].patch.geometry.width_px == 10
    # The bar length still follows where the pixel size cannot.
    assert not w.entries[2].patch and w.entries[2].edits.length == "5"
    pick(w, 1)
    assert window.calibration.profile.name == "Saved"
    w.reset(w.entries)
    assert not window.editor.length.text() and window.editor.spacing == Spacing(0.5, 0.5)
    assert not any(e.changed for e in w.entries)


def test_ome_override_is_per_file(window, series):
    for path in series:
        write_ome(path, 'PhysicalSizeX="0.25" PhysicalSizeY="0.25"')
    w = window.workspace
    assert w.open(series)
    window.calibration.x.setText("0.5")
    pick(w, 1)
    window.calibration.apply_button.click()
    pick(w, 0)
    assert window.calibration.pending and not window.editor.annotation
    window.calibration.override.click()
    window.calibration.apply_button.click()
    apply(w, "size")
    assert [bool(e.patch) for e in w.entries] == [True, False, False]
    pick(w, 1)
    assert window.calibration.pending and not window.editor.annotation
    pick(w, 0)
    assert window.editor.spacing == Spacing(0.5, 0.5)


def test_x_only_ome_retains_source_after_switching_and_sharing(window, series):
    write_ome(series[0], 'PhysicalSizeX="0.2"')
    tif.imwrite(series[1], np.zeros((128, 512), "u1"))
    w = window.workspace
    assert w.open(series)
    window.calibration.apply_button.click()
    apply(w, "size")
    for _ in range(2):
        pick(w, 1)
        assert window.editor.candidate.source == "Shared calibration"
        assert window.editor.spacing == Spacing(0.2, None)
        pick(w, 0)
        assert window.editor.candidate.source == "OME physical pixel size"
        assert window.editor.spacing == Spacing(0.2, None)
    assert not w.entries[2].patch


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
    click("Cancel")
    assert w.ask_unexported([entry]) == "cancel" and not seen[-1][0] and "Apply size" in seen[-1][1]
    window.calibration.apply_button.click()
    for name, reply in [("Export", "export"), ("Discard", "discard")]:
        click(name)
        assert w.ask_unexported([entry]) == reply and seen[-1][0]
    entry.saved = entry.edits  # Let the fixture close without a prompt


# Reading beside the window, and keeping images for switching

@pytest.fixture
def reads(monkeypatch):
    """Record every read. Set a pause to make reading slow, as from a network drive."""
    from microfig_studio.ui import workspace

    class Reads(list):
        pause = 0
        pixels = []

    log, load, digest = Reads(), workspace.load_image, workspace.file_digest
    log.pixels = []

    def slow(path, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        log.append(path)
        time.sleep(log.pause)
        image = load(path, **kwargs)
        log.pixels.append(weakref.ref(image.pixels))
        return image

    def check(path):
        assert threading.current_thread() is not threading.main_thread()
        return digest(path)

    monkeypatch.setattr(workspace, "load_image", slow)
    monkeypatch.setattr(workspace, "file_digest", check)
    return log


def progress():
    return next((w for w in QApplication.topLevelWidgets() if isinstance(w, QProgressDialog) and w.isVisible()), None)


def when_shown(action):
    """Act as soon as the progress window is visible."""
    def look():
        action() if progress() else QTimer.singleShot(10, look)
    QTimer.singleShot(0, look)


def test_slow_import_stages(window, series, reads, monkeypatch):
    from microfig_studio.ui import workspace

    w = window.workspace
    labels, headings = [], []
    decode, thumb, arrange = image_io._decode, workspace.thumbnail, w.arrange
    reads.pause = 0.45
    monkeypatch.setattr(image_io, "_decode", lambda page: time.sleep(0.15) or decode(page))
    monkeypatch.setattr(workspace, "thumbnail", lambda image: time.sleep(0.15) or thumb(image))
    monkeypatch.setattr(w, "arrange", lambda: headings.append(w.title.text()) or arrange())
    timer = QTimer()
    timer.timeout.connect(lambda: labels.append(progress().labelText()) if progress() else None)
    timer.start(10)
    assert w.open(series[:2])
    timer.stop()
    for stage in ("Checking file…", "Reading image…", "Preparing preview…"):
        assert f"Opening 1 / 2   sample.tif\n{stage}" in labels
    assert headings == ["Preparing image list…"]
    assert w.title.text() == "Images   2"


def test_window_stays_alive_while_reading(window, series, reads):
    ticks, timer = [], QTimer()
    timer.timeout.connect(lambda: ticks.append(time.monotonic()))
    timer.start(10)
    reads.pause = 0.4
    assert window.workspace.open(series) and len(window.workspace.entries) == 3
    assert len(ticks) > 40 and max(b - a for a, b in zip(ticks, ticks[1:])) < 0.3
    assert window.workspace.open(series[:1])  # Its checksum is computed on the worker too


@pytest.mark.parametrize("before", [1, 2], ids=["middle", "last"])
def test_cancel_adds_nothing(window, series, reads, before):
    w = window.workspace
    assert w.open(series[:1])
    window.editor.length.setText("7")
    w.capture()
    current, edits = w.current, w.current.edits
    reads.pause, new = 0.5, series[1:]

    def cancel():
        progress().cancel() if len(reads) == 1 + before else QTimer.singleShot(10, cancel)

    when_shown(cancel)
    assert not w.open(new)
    assert w.entries == [current] and w.current is current and current.edits == edits
    assert window.job is None and progress() is None and all(ref() is None for ref in reads.pixels[1:])
    reads.pause = 0
    assert w.open(new) and len(w.entries) == 3


def test_unexpected_error_is_reported(window, series, monkeypatch):
    from microfig_studio.ui import workspace
    load, warnings = workspace.load_image, []

    def odd(path, **kwargs):
        assert path != series[1], "odd"
        return load(path, **kwargs)

    monkeypatch.setattr(workspace, "load_image", odd)
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    assert window.workspace.open(series) and len(window.workspace.entries) == 2
    assert len(warnings) == 1 and "sample.tif — odd" in warnings[0]


def test_second_start_waits_for_the_batch(window, series, reads, qt):
    reads.pause = 0.4
    when_shown(lambda: window.arrive([str(series[2])]))
    assert window.workspace.open(series[:2]) and len(window.workspace.entries) == 2
    end = time.monotonic() + 5
    while len(window.workspace.entries) < 3 and time.monotonic() < end:
        qt.processEvents()
    assert [e.info.path for e in window.workspace.entries] == series


def test_no_closing_while_reading(window, series, reads, monkeypatch):
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[-1]))
    reads.pause = 0.4

    def disturb():
        assert not window.close() and window.isVisible()
        assert not window.workspace.open(series)

    when_shown(disturb)
    assert window.workspace.open(series) and len(window.workspace.entries) == 3
    assert len(messages) == 1 and "Wait" in messages[0]


def test_switching_does_not_read_again(window, series, reads):
    w = window.workspace
    assert w.open(series)
    for index in (1, 2, 0, 1, 2):
        pick(w, index)
        assert window.image.info.path == series[index]
    assert reads == series


def test_oldest_goes_first(window, series, reads, monkeypatch):
    """Room for the first two samples, which are 8- and 16-bit."""
    w = window.workspace
    size = 128 * 256
    monkeypatch.setattr(image_io, "keep_limit", lambda kept: 4 * size)
    assert w.open(series) and reads == series
    reads.clear()
    pick(w, 1)
    assert not reads  # 1 + 2 units are kept, the third image did not fit
    pick(w, 2)
    assert reads == [series[2]]  # Releases the first one, so 2 + 2 units fit
    pick(w, 1)
    assert reads == [series[2]]
    pick(w, 0)
    assert reads == [series[2], series[0]]


def test_memory_is_given_back(window, series, reads, monkeypatch):
    from microfig_studio.ui.export import ExportDialog
    w = window.workspace
    assert w.open(series)

    def alive():
        return [ref() is not None for ref in reads.pixels]

    assert alive() == [True] * 3
    limit = 0
    monkeypatch.setattr(image_io, "keep_limit", lambda kept: limit)
    pick(w, 1)
    assert alive() == [False, True, False] and window.image.info.path == series[1]  # The one on screen stays
    limit = 10**9
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    pick(w, 2)
    pick(w, 1)
    assert len(w.recent.images) == 2
    limit = 0
    from microfig_studio.ui import export
    monkeypatch.setattr(export, "load_image", lambda path, load=export.load_image: exported.append(path) or load(path))
    exported = []
    dialog = ExportDialog(w)
    dialog.scope.setCurrentIndex(0)
    dialog.accept()
    assert exported == [series[1]]  # Always from the original, although it is kept
    assert list(w.recent.images) == [series[1]]


def test_room_for_an_export(window, series, reads, monkeypatch):
    w = window.workspace
    assert w.open(series)
    monkeypatch.setattr(image_io, "keep_limit", lambda kept: 10**9)
    for free, left in ((None, 3), (1000, 3), (0, 1)):
        monkeypatch.setattr(image_io, "free_memory", lambda: free)
        w.recent.trim(1000)
        assert len(w.recent.images) == left
    assert list(w.recent.images) == [window.image.info.path]


def test_closed_images_are_released(window, series, reads):
    w = window.workspace
    assert w.open(series)
    assert w.close_entries([w.entries[1]])
    assert [ref() is not None for ref in reads.pixels] == [True, False, True]
    assert window.close_all()
    assert not any(ref() for ref in reads.pixels)


def test_changed_file_is_not_shown_from_memory(window, series, reads, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    w = window.workspace
    assert w.open(series)
    tif.imwrite(series[1], np.zeros((100, 100), "u1"))
    pick(w, 1)
    assert "changed on disk" in warnings[0] and w.current is w.entries[0] and window.image.info.path == series[0]


def test_slow_switch_can_be_cancelled(window, series, reads):
    w = window.workspace
    assert w.open(series)
    w.recent.images.clear()
    reads.pause, texts = 0.6, []
    when_shown(lambda: (texts.append(progress().labelText()), progress().cancel()))
    pick(w, 1)
    assert w.current is w.entries[0] and window.image.info.path == series[0]
    assert w.rows.currentItem() is w.entries[0].row and window.job is None
    pick(w, 1)
    assert w.current is w.entries[1] and window.image.info.path == series[1]


def test_only_oldest_is_released_before_read(window, series, reads, monkeypatch, tmp_path):
    w = window.workspace
    assert w.open(series)
    # Cache order is B, C, A (displayed). Releasing B alone makes room for D.
    incoming = tmp_path / "large.tif"
    tif.imwrite(incoming, np.zeros((512, 512), "u1"))
    need = 3 * 512 * 512
    monkeypatch.setattr(image_io, "free_memory", lambda: need - int(series[1] in w.recent.images))
    monkeypatch.setattr(image_io, "keep_limit", lambda kept: 10**9)
    assert w.open([incoming])
    assert reads == [*series, incoming]
    assert list(w.recent.images) == [series[2], series[0], incoming]
    assert reads.pixels[1]() is None


def test_refusal_keeps_displayed_image(window, series, monkeypatch):
    w = window.workspace
    assert w.open(series[:2])
    current = window.image
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    monkeypatch.setattr(image_io, "free_memory", lambda: 0)
    assert not w.open(series[2:])
    assert window.image is current and w.recent.get(series[0]) is current
    assert len(warnings) == 1 and "memory" in warnings[0]


def test_memory_is_freed_before_refusing(window, series, reads, monkeypatch):
    w = window.workspace
    assert w.open(series[:2])
    monkeypatch.setattr(image_io, "free_memory", lambda: 0 if series[1] in w.recent.images else 10**9)
    assert w.open(series[2:]) and len(w.entries) == 3


def test_large_image_in_a_batch(window, series, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    tif.imwrite(series[1], np.zeros((1000, 1000), "u1"))
    monkeypatch.setattr(image_io, "free_memory", lambda: 1_000_000)
    assert window.workspace.open(series)
    assert [e.info.path for e in window.workspace.entries] == series[::2]
    assert len(warnings) == 1 and "Needs about 3 MB of memory, but only 1 MB is free" in warnings[0]
