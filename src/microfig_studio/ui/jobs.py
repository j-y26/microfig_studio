"""Run slow work beside the window. A progress window appears only if it takes a moment."""

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import QProgressDialog


class Job(QThread):
    """Do the same work for each item, in order. Stop only between items."""
    progress = Signal(int, str)

    def __init__(self, items, work, name):
        super().__init__()
        self.items, self.work, self.name = list(items), work, name
        self.results = []  # Item, value and error

    def stage(self, text):
        """Update the current item's label without advancing the file count."""
        index = len(self.results)
        self.progress.emit(index, f"{self.name(self.items[index])}\n{text}")

    def run(self):
        for index, item in enumerate(self.items):
            if self.isInterruptionRequested():
                break
            self.progress.emit(index, self.name(item))
            value = error = None
            try:
                value = self.work(item)
            except Exception as exc:
                # A traceback keeps local variables alive, such as the pixels of a failed read.
                error = exc.with_traceback(None)
                error.__cause__ = error.__context__ = None
            self.results.append((item, value, error))


def run_job(window, job, title, cancel="Cancel") -> bool:
    """Wait for the job while the window keeps responding. False if the user stopped it."""
    count, dialog, finished, stopped = len(job.items), None, False, False

    def show(index, name):
        if dialog and not stopped:
            dialog.setLabelText(f"{title} {index + 1} / {count}   {name}" if count > 1 else f"{title} {name}")
            dialog.setValue(index)

    def end():
        nonlocal finished
        finished = True
        if dialog:
            dialog.accept()

    # Signals from the worker wait in the queue of this thread, so none is missed before the dialog exists.
    job.progress.connect(show, Qt.QueuedConnection)
    job.finished.connect(end, Qt.QueuedConnection)
    window.job = job
    try:
        job.start()
        if not job.wait(300):
            dialog = QProgressDialog(f"{title}…", cancel, 0, count, window)
            dialog.setWindowModality(Qt.WindowModal)
            dialog.setMinimumDuration(0)
            dialog.exec()
            while not finished:
                # The current item cannot be interrupted safely, so say what the wait is for.
                stopped = True
                job.requestInterruption()
                dialog.reset()
                dialog.setCancelButton(None)
                dialog.setLabelText("Finishing the current file…")
                dialog.exec()
    finally:
        job.wait()
        window.job = None
        if dialog:
            dialog.deleteLater()
            dialog = None
    return not stopped
