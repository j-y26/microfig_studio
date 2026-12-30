"""One dialog exports one or many images. Everything is written to temporary folders."""

from dataclasses import replace
import json
import os

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton

from microfig_studio.naming import DEFAULT, Options
from microfig_studio.profiles import FORMER, Settings, decode, encode
from microfig_studio.rendering import Style
from microfig_studio.ui.export import ExportDialog, ExportJob
from microfig_studio.ui.main_window import MainWindow


@pytest.fixture
def ready(window, tmp_path):
    """Three calibrated images with distinct names in two folders, all with a 5 µm bar."""
    files = []
    for folder, name in (("one", "a"), ("one", "b"), ("two", "c")):
        path = tmp_path / folder / f"{name}.tif"
        path.parent.mkdir(exist_ok=True)
        tif.imwrite(path, np.full((128, 256), len(files), "u2" if files else "u1"), metadata=None)
        files.append(path)
    # Records have their own tests. Here the file lists show only the choices under test.
    window.export_options = replace(window.export_options, record=False)
    w = window.workspace
    assert w.open(files)
    for entry in w.entries:
        w.select(entry)
        window.calibration.x.setText("0.25")
        window.calibration.apply_button.click()
        window.editor.length.setText("5")
        window.editor.label.setChecked(False)
    w.select(w.entries[0])
    return w


def folder_files(path):
    return sorted(p.name for p in path.iterdir())


def choose(dialog, folder, monkeypatch):
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(folder))
    dialog.folder.activated.emit(dialog.folder.count() - 1)


def reply(monkeypatch, *answers):
    asked, answers = [], list(answers)

    def ask(self, output, remaining):
        asked.append((output.target.name, remaining))
        return answers.pop(0)

    monkeypatch.setattr(ExportDialog, "ask_existing", ask)
    return asked


def all_images(w):
    dialog = ExportDialog(w)
    dialog.scope.setCurrentIndex(dialog.scope.count() - 1)
    return dialog


def test_one_image_beside_the_original(window, ready, tmp_path):
    original = (tmp_path / "one" / "a.tif").read_bytes()
    dialog = ExportDialog(ready)
    assert dialog.name.text() == "a_scaled_5um" and dialog.rows.isHidden()
    assert dialog.go.text() == "Export" and dialog.go.isEnabled()
    dialog.accept()
    assert folder_files(tmp_path / "one") == ["a.tif", "a_scaled_5um.tif", "b.tif"]
    samples = tif.imread(tmp_path / "one" / "a_scaled_5um.tif")
    assert np.count_nonzero((samples == 255).any(axis=0)) == 20
    assert (tmp_path / "one" / "a.tif").read_bytes() == original
    assert ready.entries[0].result == "Exported" and not ready.entries[0].changed
    assert ready.entries[1].changed
    assert "Saved" in window.status.text()


def test_fields_are_never_squeezed(window, ready, tmp_path):
    """The wrapped path under the fields needs room of its own."""
    window.show()
    window.output_folder = str(tmp_path / "a long folder name" / "that wraps over two lines" / "or more in the note")
    (tmp_path / "a long folder name" / "that wraps over two lines" / "or more in the note").mkdir(parents=True)
    dialog = ExportDialog(ready)
    dialog.show()

    def heights():
        QApplication.processEvents()
        fields = (dialog.name, dialog.pattern, dialog.folder, dialog.compression, dialog.note)
        for field in (f for f in fields if f.isVisible()):
            need = field.heightForWidth(field.width()) if field is dialog.note else field.sizeHint().height()
            assert field.height() >= need

    heights()
    dialog.more.click()
    heights()
    dialog.folder.setCurrentIndex(1)
    dialog.pick_folder(1)
    heights()
    dialog.name.setText("n" * 120)
    dialog.rename("n" * 120)
    heights()
    dialog.reject()


def test_typed_name_compression_and_overlay(window, ready, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    dialog = ExportDialog(ready)
    choose(dialog, out, monkeypatch)
    dialog.name.setText("Figure 1: A.tif")
    dialog.name.textEdited.emit(dialog.name.text())
    dialog.compression.setCurrentIndex(dialog.compression.findData("lzw"))
    dialog.overlay.setChecked(True)
    dialog.accept()
    assert folder_files(out) == ["Figure 1- A.tif", "Figure 1- A_overlay.png"]
    with tif.TiffFile(out / "Figure 1- A.tif") as f:
        assert f.pages[0].compression.name == "LZW"
    # Choices except the extra PNG are kept, but a name typed for one image never becomes the pattern.
    dialog = ExportDialog(ready)
    assert dialog.name.text() == "a_scaled_5um" and not dialog.overlay.isChecked()
    assert dialog.compression.currentData() == "lzw" and dialog.outputs[0].target.parent == out


def test_invalid_names_block_export(ready):
    dialog = ExportDialog(ready)
    dialog.name.setText("")
    dialog.name.textEdited.emit("")
    assert not dialog.go.isEnabled() and "Enter a file name" in dialog.note.text()
    dialog.name.setText("A")
    dialog.name.textEdited.emit("A")
    assert not dialog.go.isEnabled() and "original" in dialog.note.text()
    dialog = all_images(ready)
    dialog.pattern.setText("{name}_{date}")
    assert not dialog.go.isEnabled() and "Unknown {date}" in dialog.rows.topLevelItem(0).text(2)
    dialog.pattern.setText("{name}")
    assert not dialog.go.isEnabled()


def test_scope_and_row_choices(window, ready, tmp_path):
    ready.rows.topLevelItem(1).setSelected(True)
    dialog = ExportDialog(ready)
    assert dialog.scope.currentText() == "2 selected" and len(dialog.outputs) == 2
    assert all_images(ready).go.text() == "Export 3 images"
    dialog = all_images(ready)
    dialog.rows.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    dialog.rows.topLevelItem(1).setText(1, "special.tif")
    dialog.pattern.setText("{name}_x_{bar}")
    # A typed name and an unticked row survive a new pattern.
    assert [dialog.rows.topLevelItem(i).text(1) for i in range(3)] == ["a_x_5um.tif", "special.tif", "c_x_5um.tif"]
    assert dialog.rows.topLevelItem(0).checkState(0) == Qt.Unchecked
    dialog.accept()
    assert folder_files(tmp_path / "one") == ["a.tif", "b.tif", "special.tif"]
    assert folder_files(tmp_path / "two") == ["c.tif", "c_x_5um.tif"]


def test_same_names_in_one_folder_are_numbered_first(ready, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    dialog = all_images(ready)
    dialog.pattern.setText("fig_{bar}")
    assert [o.target.name for o in dialog.outputs] == ["fig_5um.tif", "fig_5um_2.tif", "fig_5um.tif"]
    choose(dialog, out, monkeypatch)
    assert [o.target.name for o in dialog.outputs] == ["fig_5um.tif", "fig_5um_2.tif", "fig_5um_3.tif"]
    dialog.accept()
    assert len(folder_files(out)) == 3


@pytest.mark.parametrize("answers,written,asked_count", [
    ([("skip", True)], ["c"], 1), ([("overwrite", True)], ["a", "b", "c"], 1),
    ([("overwrite", False), ("skip", False)], ["a", "c"], 2), ([("cancel", False)], [], 1)])
def test_existing_files(ready, tmp_path, monkeypatch, answers, written, asked_count):
    old = {name: tmp_path / "one" / f"{name}_scaled_5um.tif" for name in "ab"}
    for path in old.values():
        path.write_bytes(b"old")
    asked = reply(monkeypatch, *answers)
    dialog = all_images(ready)
    assert "Exists" in dialog.rows.topLevelItem(0).text(2) and "Exists" not in dialog.rows.topLevelItem(2).text(2)
    dialog.accept()
    assert len(asked) == asked_count and asked[0] == ("a_scaled_5um.tif", 2)
    for name, path in old.items():
        assert (path.read_bytes() == b"old") == (name not in written)
    assert (tmp_path / "two" / "c_scaled_5um.tif").exists() == ("c" in written)
    assert [e.changed for e in ready.entries] == [n not in written for n in "abc"]


def test_existing_overlay_also_asks(ready, tmp_path, monkeypatch):
    png = tmp_path / "one" / "a_scaled_5um_overlay.png"
    png.write_bytes(b"old")
    asked = reply(monkeypatch, ("skip", False))
    dialog = ExportDialog(ready)
    dialog.overlay.setChecked(True)
    dialog.accept()
    assert len(asked) == 1 and png.read_bytes() == b"old"
    assert not (tmp_path / "one" / "a_scaled_5um.tif").exists()


@pytest.mark.parametrize("existing_png", [True, False])
def test_approval_excludes_new_sibling_path(ready, monkeypatch, existing_png):
    dialog = ExportDialog(ready)
    dialog.overlay.setChecked(True)
    tiff, png = dialog.ready()[0].paths(dialog.options())
    old, late = (png, tiff) if existing_png else (tiff, png)
    old.write_bytes(b"old")
    reports = []

    def approve(output, remaining):
        assert output.existing(dialog.options()) == [old]
        late.write_bytes(b"late arrival")
        return "overwrite", True

    monkeypatch.setattr(dialog, "ask_existing", approve)
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.extend(args[-1]))
    dialog.accept()
    assert old.read_bytes() == b"old" and late.read_bytes() == b"late arrival"
    assert ready.current.changed and ready.current.result == "Failed"
    assert str(late) in reports[0]


def test_overwrite_all_rechecks_each_approved_file(ready, monkeypatch):
    dialog = all_images(ready)
    first, second, late = [o.target for o in dialog.ready()]
    first.write_bytes(b"first")
    second.write_bytes(b"second")
    reports = []

    def approve(output, remaining):
        assert dialog.conflicts == [first, second] and remaining == 2
        second.write_bytes(b"edited")
        late.write_bytes(b"new")
        return "overwrite", True

    monkeypatch.setattr(dialog, "ask_existing", approve)
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.extend(args[-1]))
    dialog.accept()
    assert tif.imread(first).shape == (128, 256)
    assert second.read_bytes() == b"edited" and late.read_bytes() == b"new"
    assert [e.changed for e in ready.entries] == [False, True, True]
    assert len(reports) == 2


def test_changed_pixels_with_original_timestamp_require_reopen(ready, monkeypatch):
    from microfig_studio.ui.workspace import stamp
    entry = ready.current
    source = entry.info.path
    # Use whole seconds so filesystems with coarse utime precision preserve the exact stamp.
    timestamp = int(source.stat().st_mtime)
    os.utime(source, (timestamp, timestamp))
    entry.version = stamp(source)
    original = source.stat()
    dialog = ExportDialog(ready)
    target = dialog.ready()[0].target
    reports = []
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.extend(args[-1]))
    with source.open("r+b") as stream:
        stream.seek(-1, os.SEEK_END)
        stream.write(b"x")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    entry.check()  # Fast navigation checks alone cannot distinguish the versions.
    dialog.accept()
    assert "changed on disk" in reports[0] and not target.exists() and entry.changed
    assert ready.open([source]) and ready.current.digest != entry.digest
    assert ready.current.spacing is None


def test_failure_publishing_overlay_reports_saved_tiff(ready, monkeypatch):
    from microfig_studio.image_io import Destination
    dialog = ExportDialog(ready)
    dialog.overlay.setChecked(True)
    tiff, png = dialog.ready()[0].paths(dialog.options())
    publish, reports = Destination.publish, []

    def fail_second(item, temporary):
        if item.path == png:
            raise PermissionError("Read-only destination")
        publish(item, temporary)

    monkeypatch.setattr(Destination, "publish", fail_second)
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.extend(args[-1]))
    dialog.accept()
    assert tiff.exists() and not png.exists() and ready.current.changed
    assert f"Already saved: {tiff}" in reports[0] and f"Failed to publish: {png}" in reports[0]


def test_question_about_existing_files(ready, tmp_path):
    (tmp_path / "one" / "a_scaled_5um.tif").write_bytes(b"old")
    dialog = ExportDialog(ready)
    seen = []

    def click(name, tick):
        def run():
            box = QApplication.activeModalWidget()
            seen.append((box.text(), box.checkBox() is not None, box.defaultButton().text().replace("&", "")))
            if tick:
                box.checkBox().setChecked(True)
            next(b for b in box.findChildren(QPushButton) if b.text().replace("&", "") == name).click()
        QTimer.singleShot(0, run)

    click("Overwrite", False)
    assert dialog.ask_existing(dialog.outputs[0], 1) == ("overwrite", False)
    click("Skip", True)
    assert dialog.ask_existing(dialog.outputs[0], 3) == ("skip", True)
    click("Cancel", False)
    assert dialog.ask_existing(dialog.outputs[0], 3) == ("cancel", False)
    assert "a_scaled_5um.tif" in seen[0][0] and not seen[0][1] and seen[1][1]
    assert seen[0][2] == "Skip"  # Enter must never destroy a file


def test_images_that_are_not_ready_say_why(window, ready, tmp_path):
    ready.select(ready.entries[1])
    window.calibration.x.clear()
    ready.entries[2].info.path.write_bytes(b"changed")
    dialog = all_images(ready)
    notes = [dialog.rows.topLevelItem(i).text(2) for i in range(3)]
    assert "5 µm" in notes[0] and "Needs pixel size" in notes[1] and "changed on disk" in notes[2]
    assert dialog.go.text() == "Export 1 image"
    dialog.accept()
    assert "a_scaled_5um.tif" in folder_files(tmp_path / "one")


def test_overlay_preflight_only_blocks_oversized_rows(ready, monkeypatch):
    from PySide6.QtGui import QImageReader

    monkeypatch.setattr(QImageReader, "allocationLimit", lambda: 1)
    large = ready.entries[0]
    large.info = replace(large.info, width=512, height=513)
    dialog = all_images(ready)
    dialog.overlay.setChecked(True)
    assert "1 MiB" in dialog.rows.topLevelItem(0).text(2)
    assert [item.entry for item in dialog.ready()] == ready.entries[1:]
    dialog.overlay.setChecked(False)
    assert len(dialog.ready()) == 3


def test_export_memory_failure_releases_pixels(ready, monkeypatch):
    import weakref
    from microfig_studio.ui import export as module

    original, read = module.export, module.load_image
    failed, released, reports = [], [], []

    def fail_first(image, *args, **kwargs):
        if not failed:
            failed.append(weakref.ref(image.pixels))
            raise MemoryError()
        return original(image, *args, **kwargs)

    def observe(path):
        if failed:
            released.append(failed[0]() is None)
        return read(path)

    monkeypatch.setattr(module, "export", fail_first)
    monkeypatch.setattr(module, "load_image", observe)
    monkeypatch.setattr(module, "report_dialog", lambda *args: reports.extend(args[-1]))
    all_images(ready).accept()
    assert [e.result for e in ready.entries] == ["Failed", "Exported", "Exported"]
    assert released == [True, True]
    assert "memory" in reports[0].lower()


def test_failure_keeps_going_and_is_reported(ready, tmp_path, monkeypatch):
    reports = []
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.append(args))
    dialog = all_images(ready)
    ready.entries[0].info.path.write_bytes(b"changed")
    dialog.accept()
    assert [e.result for e in ready.entries] == ["Failed", "Exported", "Exported"]
    assert "changed on disk" in reports[0][3][0] and ready.entries[0].changed


def test_stop_between_files(ready, tmp_path):
    dialog = all_images(ready)
    job = ExportJob(dialog.outputs, dialog.options(), [])
    job.progress.connect(lambda *_: job.requestInterruption(), Qt.DirectConnection)
    job.start()
    assert job.wait(5000)
    assert list(job.results) == [ready.entries[0].info.path] and job.results[ready.entries[0].info.path][0]


def test_cancel_changes_nothing(window, ready, tmp_path):
    dialog = ExportDialog(ready)
    dialog.overlay.setChecked(True)
    dialog.reject()
    assert not window.export_options.overlay and all(e.changed for e in ready.entries)
    assert folder_files(tmp_path / "one") == ["a.tif", "b.tif"]


def test_options_are_remembered(window, ready, tmp_path, monkeypatch):
    dialog = ExportDialog(ready)
    dialog.pattern.setText("{name}_{pixel}")
    dialog.compression.setCurrentIndex(dialog.compression.findData("zip"))
    dialog.accept()
    assert window.close()
    again = MainWindow(window.settings_path)
    assert again.export_options == Options("{name}_{pixel}", True, "zip", False, False)
    again.close()


def test_defaults(ready):
    dialog = ExportDialog(ready)
    assert dialog.compression.currentData() == "lzw" and not dialog.overlay.isChecked()
    assert dialog.note.text().endswith(
        "Scale bar: 5 µm (20 px) · Pixel size: 0.25 µm/px, calibrated manually")


@pytest.mark.parametrize("requested, rendered, width", [("625", "750", 3), ("125", "250", 1)])
def test_review_reports_requested_and_rendered_lengths(window, ready, requested, rendered, width):
    window.editor.units.setCurrentText("nm")
    window.editor.length.setText(requested)
    expected = f"{requested} nm ({width} px) · {rendered} nm rendered"
    single = ExportDialog(ready)
    batch = all_images(ready)
    row = batch.rows.topLevelItem(0)
    assert expected in single.note.text() and expected in row.text(2)
    if width == 1:
        assert "below one pixel" in row.text(2)
        assert row.foreground(2).color().name() == "#f1be75"
    assert window.editor.length.text() == requested
    output = single.ready()[0].target
    single.accept()
    assert np.count_nonzero(tif.imread(output).any(axis=0)) == width


def test_review_preserves_unknown_y_and_spacing_precision(window, tmp_path):
    from test_metadata import write_ome
    path = tmp_path / "x_only.tif"
    write_ome(path, 'PhysicalSizeX="0.25000001"')
    assert window.open_path(path)
    window.calibration.apply_button.click()
    assert "X 0.25000001 µm/px, Y unknown" in ExportDialog(window.workspace).note.text()


def test_pixel_size_names_its_origin(window, tmp_path):
    from test_matching import saved, write_tag
    from test_metadata import write_ome
    path = tmp_path / "ome.tif"
    write_ome(path, 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    assert window.open_path(path)
    window.calibration.apply_button.click()
    assert ExportDialog(window.workspace).note.text().endswith("Pixel size: 0.2 µm/px, OME physical pixel size")
    info = write_tag(tmp_path / "tag.tif", 0.5, size=512)
    window.settings = Settings().put(saved(info, "Scope 10x"))
    assert window.open_path(info.path)
    assert window.calibration.profile
    assert ExportDialog(window.workspace).note.text().endswith("µm/px, from profile Scope 10x")


def test_old_sessions_follow_new_defaults_once():
    data = json.loads(encode(Settings()))
    data["appearance"].update(FORMER, label=False, bold=False, corner="top-left")
    data["export"]["compression"] = "none"
    kept = decode(json.dumps(data).encode())  # Written by this version, so a choice
    assert kept.appearance.thickness == 1 and kept.export.compression == "none"
    del data["defaults"]
    updated = decode(json.dumps(data).encode())
    assert updated.appearance == Style(corner="top-left") and updated.export.compression == "lzw"
    data["appearance"].update(corner="bottom-left", label_side="below")
    assert decode(json.dumps(data).encode()).appearance.margin_y == 1
    data["appearance"]["thickness"] = 3
    data["export"]["compression"] = "zip"
    changed = decode(json.dumps(data).encode())
    assert (changed.appearance.thickness, changed.appearance.label) == (3, False)
    assert changed.export.compression == "zip"
    assert b'"defaults"' not in encode(Settings(), portable=True)


def test_settings_without_or_with_bad_export_options():
    data = json.loads(encode(Settings()))
    del data["export"]
    assert decode(json.dumps(data).encode()).export == Options() and Options().pattern == DEFAULT
    assert b'"export"' not in encode(Settings(), portable=True)
    for bad in ({"compression": "jpeg"}, {"pattern": 3}, {"overlay": "yes"}, {"other": 1}):
        with pytest.raises(ValueError):
            decode(json.dumps({**data, "export": bad}).encode())


def test_export_button(window, ready, monkeypatch):
    opened = []
    monkeypatch.setattr(ExportDialog, "exec", lambda self: opened.append(len(self.outputs)))
    window.export_button.click()
    assert opened == [1] and window.export_button.menu() is None
    # Another image being ready is enough, since the dialog can export it.
    window.calibration.x.clear()
    assert window.export_button.isEnabled()
    assert window.close_all() and not window.export_button.isEnabled()


def test_closing_through_export(window, ready, tmp_path, monkeypatch):
    from microfig_studio.ui.workspace import Workspace
    monkeypatch.setattr(Workspace, "ask_unexported", lambda *_: "export")
    seen = []

    def cancel(self):
        seen.append((len(self.outputs), self.scope.isHidden()))
        self.reject()

    monkeypatch.setattr(ExportDialog, "exec", cancel)
    assert not window.close_all() and len(ready.entries) == 3 and seen == [(3, True)]
    # Skipping one image leaves it unexported, so nothing closes.
    (tmp_path / "one" / "a_scaled_5um.tif").write_bytes(b"old")
    monkeypatch.setattr(ExportDialog, "exec", lambda self: self.accept())
    reply(monkeypatch, ("skip", False), ("overwrite", False))
    assert not window.close_all() and len(ready.entries) == 3
    assert window.close_all() and not ready.entries


def test_forwarded_source_is_protected(ready, window, tmp_path):
    # A second launch adds a TIFF beside the active image. Exporting the first
    # image under the incoming name must be blocked before any overwrite prompt.
    source = tmp_path / "one" / "incoming.tif"
    tif.imwrite(source, np.zeros((64, 64), "u1"), metadata=None)
    window.arrive([str(source)])
    assert len(ready.entries) == 4
    ready.select(ready.entries[0])
    dialog = ExportDialog(ready)
    dialog.name.setText("incoming")
    dialog.name.textEdited.emit("incoming")
    assert not dialog.go.isEnabled() and "original" in dialog.note.text()
