"""Slow work runs beside the window, which keeps responding."""

import threading
import time

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QProgressDialog, QWidget

from microfig_studio.ui import jobs
from microfig_studio.ui.jobs import Job, run_job


@pytest.fixture
def owner(qt):
    widget = QWidget()
    widget.job = None
    widget.show()
    yield widget
    widget.close()


def progress():
    return next((w for w in QApplication.topLevelWidgets() if isinstance(w, QProgressDialog) and w.isVisible()), None)


def test_results_in_order(owner):
    def work(item):
        assert threading.current_thread() is not threading.main_thread()
        if item == 2:
            raise ValueError("two")
        return item * 10

    job = Job([1, 2, 3], work, str)
    assert run_job(owner, job, "Reading")
    assert [(item, value) for item, value, _ in job.results] == [(1, 10), (2, None), (3, 30)]
    assert [str(error) for *_, error in job.results if error] == ["two"]
    assert owner.job is None


def test_failed_work_keeps_nothing_alive(owner):
    """A traceback would hold every local variable of the failed read, including the pixels."""
    def work(item):
        try:
            raise ValueError("inner")
        except ValueError as error:
            raise RuntimeError("outer") from error

    job = Job([1], work, str)
    run_job(owner, job, "Reading")
    error = job.results[0][2]
    assert error.__traceback__ is None and error.__context__ is None and error.__cause__ is None


def test_window_keeps_responding(owner):
    ticks, texts = [], []
    timer = QTimer()

    def tick():
        ticks.append(threading.current_thread() is threading.main_thread())
        if progress():
            texts.append(progress().labelText())

    timer.timeout.connect(tick)
    timer.start(10)
    assert run_job(owner, Job(["a.tif", "b.tif"], lambda _: time.sleep(0.5), str), "Reading")
    assert len(ticks) >= 30 and all(ticks)
    assert "Reading 1 / 2   a.tif" in texts and "Reading 2 / 2   b.tif" in texts
    assert progress() is None and owner.job is None


def test_one_item_shows_its_name(owner):
    texts = []
    QTimer.singleShot(0, lambda: QTimer.singleShot(50, lambda: texts.append(progress().labelText())))
    assert run_job(owner, Job(["a.tif"], lambda _: time.sleep(0.6), str), "Reading")
    assert texts == ["Reading a.tif"]


def test_short_work_shows_nothing(owner, monkeypatch):
    monkeypatch.setattr(jobs, "QProgressDialog", lambda *_: pytest.fail("Unexpected progress window"))
    assert run_job(owner, Job([1, 2], lambda _: time.sleep(0.02), str), "Reading")


@pytest.mark.parametrize("last", [False, True])
def test_cancel_finishes_the_current_item(owner, last):
    """The window stays alive until the item is done, and says what it waits for."""
    done, seen = [], []

    def work(item):
        time.sleep(0.9)
        done.append(item)

    def cancel():
        assert owner.job is job
        progress().cancel()
        QTimer.singleShot(100, lambda: seen.append(progress().labelText()))

    job = Job([1] if last else [1, 2], work, str)
    QTimer.singleShot(100, cancel)
    assert not run_job(owner, job, "Reading")
    assert done == [1] and seen == ["Finishing the current file…"]
    assert job.isFinished() and owner.job is None and progress() is None
