"""Batch workflows use only temporary synthetic sources and isolated settings."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFileDialog

from microfig_studio.calibration import Spacing
from microfig_studio.ui.batch import BatchJob, check_folder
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


def test_queue_switch_skip_and_select(window, series, qt):
    q = window.queue
    assert q.open(series + [series[0]])
    assert q.isVisible() and q.rows.count() == 3 and q.active == 0
    assert not q.rows.item(0).icon().isNull()
    window.calibration.x.setText("0.25")
    window.editor.length.setText("10")
    assert q.entries[0].patch.geometry.width_px == 40
    q.rows.setCurrentRow(1)
    assert not window.editor.spacing and not window.editor.length.text()
    window.calibration.non_square.setChecked(True)
    window.calibration.x.setText("0.35")
    window.editor.length.setText("-")
    q.rows.setCurrentRow(0)
    assert window.editor.annotation.geometry.width_px == 40
    q.rows.item(2).setCheckState(Qt.Unchecked)
    q.apply("look")
    assert q.entries[1].edits.length == "10" and not q.entries[2].edits.length
    q.rows.setCurrentRow(1)
    assert window.calibration.non_square.isChecked() and window.calibration.x.text() == "0.35"
    assert not window.editor.annotation
    ready, report = q.preflight()
    assert len(ready) == 1 and "Skipped" in report[-1] and "Needs calibration" in report[1]
    q.scope.setCurrentIndex(1)
    assert not q.preflight()[0]
    q.rows.item(0).setSelected(True)
    assert len(q.preflight()[0]) == 1
    window.toggle_focus()
    assert not q.isVisible()
    window.toggle_focus()
    assert q.isVisible()
    window.queue_tool.click()
    assert not q.isVisible()
    assert window.open_path(series[2])
    assert not q.entries and window.queue_tool.isHidden()


def test_profile_matches_conflicts_and_reset(window, series, monkeypatch):
    first = write_tag(series[0], 0.5)
    write_tag(series[1], 0.5)
    write_tag(series[2], 0.1)
    window.settings = window.settings.put(saved(first))
    q = window.queue
    assert q.open(series)
    assert [bool(e.patch) for e in q.entries] == [True, True, False]
    window.editor.length.setText("5")
    monkeypatch.setattr("microfig_studio.ui.batch.report_dialog", lambda *_: True)
    q.apply("both")
    assert q.entries[1].patch.geometry.width_px == 10
    assert not q.entries[2].patch and not q.entries[2].edits.length
    q.rows.setCurrentRow(1)
    assert window.calibration.profile.name == "Saved"
    q.scope.setCurrentIndex(2)
    assert len(q.targets()) == 2
    q.apply("reset")
    assert not window.editor.length.text() and window.editor.spacing == Spacing(0.5, 0.5)


def test_ome_override_is_per_file(window, series, monkeypatch):
    for path in series:
        write_ome(path, 'PhysicalSizeX="0.25" PhysicalSizeY="0.25"')
    q = window.queue
    assert q.open(series)
    window.calibration.x.setText("0.5")
    q.rows.setCurrentRow(1)
    window.calibration.use_detected.click()
    q.rows.setCurrentRow(0)
    assert window.calibration.pending and not window.editor.annotation
    window.calibration.override.click()
    monkeypatch.setattr("microfig_studio.ui.batch.report_dialog", lambda *_: True)
    q.apply("size")
    assert len(q.preflight()[0]) == 1
    q.rows.setCurrentRow(1)
    assert window.calibration.pending and not window.editor.annotation
    q.rows.setCurrentRow(0)
    assert window.editor.spacing == Spacing(0.5, 0.5)


def test_verified_outputs_collision_changed_and_skip(window, series, tmp_path, monkeypatch):
    q = window.queue
    assert q.open(series)
    original = [p.read_bytes() for p in series]
    window.calibration.x.setText("0.25")
    window.editor.length.setText("5")
    monkeypatch.setattr("microfig_studio.ui.batch.report_dialog", lambda *_: True)
    q.apply("both")
    q.rows.item(2).setCheckState(Qt.Unchecked)
    with pytest.raises(ValueError):
        check_folder(series[2].parent, q.entries)
    out = tmp_path / "out"
    out.mkdir()
    (out / "sample_sb.tif").write_bytes(b"existing")
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(out))
    q.review("both")
    assert [e.result for e in q.entries] == ["Exported", "Exported", ""]
    assert (out / "sample_sb.tif").read_bytes() == b"existing"
    for i, path in enumerate(series[:2], 2):
        array = tif.imread(out / f"sample_{i}_sb.tif")
        assert array.dtype == tif.imread(path).dtype
        assert (out / f"sample_{i}_overlay.png").exists()
        assert np.count_nonzero((array == np.iinfo(array.dtype).max).any(axis=0)) == 20
    assert [p.read_bytes() for p in series] == original
    ready, _ = q.preflight()
    series[0].write_bytes(b"changed")
    assert len(q.preflight()[0]) == 1
    job = BatchJob(ready, out, "overlay")
    job.run()
    assert not job.results[series[0]][0] and job.results[series[1]][0]


def test_cancel_between_files(window, series, tmp_path, monkeypatch):
    q = window.queue
    assert q.open(series)
    window.calibration.x.setText("1")
    monkeypatch.setattr("microfig_studio.ui.batch.report_dialog", lambda *_: True)
    q.apply("size")
    job = BatchJob(q.preflight()[0], tmp_path, "overlay")
    job.progress.connect(lambda *_: job.requestInterruption(), Qt.DirectConnection)
    job.start()
    assert job.wait(5000)
    assert list(job.results) == [series[0]] and job.results[series[0]][0]


def test_x_only_ome_retains_source_after_switching_and_sharing(window, series, monkeypatch):
    write_ome(series[0], 'PhysicalSizeX="0.2"')
    tif.imwrite(series[1], np.zeros((128, 512), "u1"))
    q = window.queue
    assert q.open(series)
    window.calibration.use_detected.click()
    monkeypatch.setattr("microfig_studio.ui.batch.report_dialog", lambda *_: True)
    q.apply("size")
    for _ in range(2):
        q.rows.setCurrentRow(1)
        assert window.editor.candidate.source == "Shared calibration"
        assert window.editor.spacing == Spacing(0.2, None)
        q.rows.setCurrentRow(0)
        assert window.editor.candidate.source == "OME physical pixel size"
        assert window.editor.spacing == Spacing(0.2, None)
    assert not q.entries[2].patch


def test_review_cancel_keeps_edits(window, series):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    q = window.queue
    assert q.open(series)
    window.calibration.x.setText("0.25")
    QTimer.singleShot(0, lambda: QApplication.activeModalWidget().reject())
    q.review("both")
    assert window.editor.annotation and not q.entries[0].result
