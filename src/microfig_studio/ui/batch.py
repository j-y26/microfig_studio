"""Session-only TIFF queue. Retain edit settings and small patches, never a stack of images."""

from dataclasses import dataclass, replace
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox,
    QPlainTextEdit, QProgressDialog, QPushButton, QVBoxLayout, QWidget,
)

from ..calibration import CalibrationProfile, Candidate
from ..image_io import load_image
from ..matching import contradictions, find, fingerprint
from ..models import ImageInfo
from ..rendering import Annotation, Style, export
from .editor import CalibrationEditor, ScaleBarEditor
from .viewer import data_depth, preview


def stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


@dataclass(frozen=True)
class Edits:
    """Keep incomplete text and pending conflicts as well as accepted measurements."""
    style: Style
    length: str = ""
    unit: str = "µm"
    visible: bool = True
    profile: CalibrationProfile | None = None
    candidate: Candidate | None = None
    pending: bool = False
    x: str = ""
    y: str = ""
    split: bool = False
    pixel_unit: str = "µm/px"

    @classmethod
    def read(cls, panel, bar):
        return cls(bar.style_settings(), bar.length.text(), bar.unit, bar.visible_bar.isChecked(),
                   panel.profile, panel.pending or panel.candidate, bool(panel.pending),
                   panel.x.text(), panel.y.text(), panel.non_square.isChecked(), panel.units.currentText())

    def restore(self, panel, bar):
        bar.units.setCurrentText(self.unit)
        bar.length.setText(self.length)
        bar.visible_bar.setChecked(self.visible)
        bar.apply_style(self.style)
        panel.units.setCurrentText(self.pixel_unit)
        if self.candidate:
            panel.apply_profile(self.profile, self.candidate)
            # A confirmation belongs to this exact file and edit only.
            if panel.pending and not self.pending:
                panel.confirm_override()
        else:
            panel.non_square.setChecked(self.split)
            panel.x.setText(self.x)
            panel.y.setText(self.y)
            panel.validate()


@dataclass
class Entry:
    info: ImageInfo
    version: tuple
    edits: Edits
    patch: Annotation | None = None
    reason: str = ""
    result: str = ""
    limits: tuple | None = None
    depth: int = 16

    def capture(self, panel, bar):
        edits = Edits.read(panel, bar)
        if edits != self.edits:
            self.result = ""
        self.edits, self.patch = edits, bar.annotation
        self.reason = "Confirm calibration" if panel.pending else (
            "Needs calibration" if not bar.spacing else bar.message.text())

    def check(self):
        if stamp(self.info.path) != self.version:
            raise ValueError("Source changed. Reopen the batch.")


def check_folder(folder, entries):
    # Even skipped files may come from a different source directory.
    target = Path(folder).resolve(strict=True)
    if not target.is_dir() or any(target.is_relative_to(e.info.path.parent) for e in entries):
        raise ValueError("Choose a folder outside every source directory.")


def report_dialog(parent, title, summary, lines, action=None):
    """Keep long paths scrollable and visible before the user commits to a batch."""
    dialog = QDialog(parent)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    dialog.setWindowTitle(title)
    dialog.resize(680, 380)
    layout = QVBoxLayout(dialog)
    message = QLabel()
    message.setTextFormat(Qt.PlainText)
    message.setWordWrap(True)
    message.setText(summary)
    layout.addWidget(message)
    details = QPlainTextEdit()
    details.setReadOnly(True)
    details.setPlainText("\n\n".join(lines))
    layout.addWidget(details)
    buttons = QDialogButtonBox(QDialogButtonBox.Cancel if action else QDialogButtonBox.Close)
    if action:
        buttons.addButton(action, QDialogButtonBox.AcceptRole)
        buttons.button(QDialogButtonBox.Cancel).setDefault(True)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog.exec() == QDialog.Accepted


class BatchJob(QThread):
    """Process a frozen plan sequentially. Never interrupt a file being verified."""
    progress = Signal(int, str)

    def __init__(self, entries, folder, mode):
        super().__init__()
        self.entries = [replace(e) for e in entries]
        self.folder, self.mode = folder, mode
        self.results = {}

    def run(self):
        for index, entry in enumerate(self.entries):
            if self.isInterruptionRequested():
                break
            path = entry.info.path
            self.progress.emit(index, path.name)
            try:
                entry.check()
                image = load_image(path)
                entry.check()
                paths = export(image, entry.patch, self.folder, self.mode)
                del image
                self.results[path] = (True, ", ".join(p.name for p in paths))
            except Exception as exc:
                detail = str(exc) or type(exc).__name__
                self.results[path] = (False, "\n".join([detail, *getattr(exc, "__notes__", [])]))


class Queue(QWidget):
    def __init__(self, window):
        super().__init__(objectName="queue")
        self.owner = window
        self.entries = []
        self.active = -1
        self.busy = False
        self.setFixedWidth(232)
        layout = QVBoxLayout(self)
        self.title = QLabel("Images", objectName="heading")
        layout.addWidget(self.title)
        self.rows = QListWidget()
        self.rows.setSelectionMode(QListWidget.ExtendedSelection)
        self.rows.setIconSize(QSize(40, 40))
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.currentRowChanged.connect(self.activate)
        self.rows.itemChanged.connect(self.checked)
        layout.addWidget(self.rows)
        self.scope = QComboBox()
        self.scope.addItems(["All checked images", "Selected checked images", "Same profile"])
        self.scope.setToolTip("Select rows with Ctrl or Shift. Uncheck images to skip them.")
        layout.addWidget(self.scope)
        self.apply_button = QPushButton("Apply from current")
        menu = QMenu(self.apply_button)
        for title, action in [("Appearance and length", "look"), ("Calibration…", "size"),
                              ("Both…", "both"), ("Reset to opening settings", "reset")]:
            menu.addAction(title).triggered.connect(lambda checked=False, a=action: self.apply(a))
        self.apply_button.setMenu(menu)
        layout.addWidget(self.apply_button)
        self.save_button = QPushButton("Review export", objectName="action")
        menu = QMenu(self.save_button)
        for title, mode in [("Annotated TIFF", "tiff"), ("Transparent PNG", "overlay"),
                            ("TIFF + PNG", "both")]:
            menu.addAction(title).triggered.connect(lambda checked=False, m=mode: self.review(m))
        self.save_button.setMenu(menu)
        layout.addWidget(self.save_button)
        # Use the same widgets offscreen so validation, unit conversion, profile
        # conflicts and grayscale colors agree exactly with the live inspector.
        self.panel, self.bar = CalibrationEditor(), ScaleBarEditor()
        for widget in (self.panel, self.bar):
            widget.setParent(self)
            widget.hide()
        self.panel.spacing_changed.connect(
            lambda size: self.bar.set_spacing(size, self.panel.candidate))
        self.hide()

    def evaluate(self, entry, edits=None, defaults=None):
        panel, bar = self.panel, self.bar
        bar.reset_image(entry.info)
        panel.reset_image(entry.info)
        if edits is None:
            (defaults or self.defaults).restore(panel, bar)
            settings = self.owner.settings
            profiles = [p for p in settings.profiles if p.profile_id not in settings.archived]
            exact = find(profiles, entry.info).exact
            if len(exact) == 1:
                profile = exact[0]
                preset = settings.preset(profile)
                if preset:
                    bar.apply_preset(preset)
                panel.apply_profile(profile, profile.for_image(entry.info, history="unchanged"))
        else:
            edits.restore(panel, bar)
        entry.capture(panel, bar)

    def clear(self):
        self.active = -1
        self.entries.clear()
        self.rows.clear()
        self.owner.queue_tool.hide()
        self.hide()

    def open(self, paths):
        paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
        if len(paths) == 1:
            return self.owner.open_path(paths[0])
        defaults = Edits(self.owner.editor.style_settings())
        loaded, errors = [], []
        progress = QProgressDialog("Reading TIFFs…", "Cancel", 0, len(paths), self.owner)
        progress.setWindowModality(Qt.WindowModal)
        progress.setAttribute(Qt.WA_DeleteOnClose)
        progress.setMinimumDuration(300)
        for index, path in enumerate(paths):
            progress.setValue(index)
            if progress.wasCanceled():
                progress.close()
                return False
            try:
                if path.suffix.lower() not in (".tif", ".tiff"):
                    raise ValueError("Choose a TIFF.")
                version = stamp(path)
                image = load_image(path)
                entry = Entry(image.info, version, defaults)
                entry.check()
                self.evaluate(entry, defaults=defaults)
                limits = (0, 2 ** data_depth(image) - 1)
                thumb = preview(image, limits).scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                loaded.append((entry, QIcon(QPixmap.fromImage(thumb))))
                del image
            except (ValueError, OSError, MemoryError) as exc:
                errors.append(f"{path.name} — {exc}")
        progress.close()
        if len(errors) > 5:
            report_dialog(self.owner, "Could not add images", "Unreadable files", errors)
        elif errors:
            QMessageBox.warning(self.owner, "Could not add images", "\n".join(errors))
        if not loaded:
            return False
        if len(loaded) == 1:
            if self.owner.image and self.owner.image.info == loaded[0][0].info:
                return False
            return self.owner.open_path(loaded[0][0].info.path)
        self.clear()
        self.defaults = defaults
        with QSignalBlocker(self.rows):
            for entry, icon in loaded:
                self.entries.append(entry)
                row = QListWidgetItem(icon, "", self.rows)
                row.setCheckState(Qt.Checked)
                self.paint_row(len(self.entries) - 1)
        self.update_count()
        self.owner.queue_tool.show()
        self.owner.queue_tool.setChecked(True)
        self.setVisible(not self.owner.focus_mode)
        self.scope.setCurrentIndex(0)
        self.rows.setCurrentRow(0)
        return self.active >= 0

    def checked(self, item):
        self.update_count()
        self.paint_row(self.rows.row(item))
        self.owner.update_annotation()

    def included(self, index):
        return self.rows.item(index).checkState() == Qt.Checked

    def paint_row(self, index):
        entry, row = self.entries[index], self.rows.item(index)
        ready = bool(entry.patch)
        state = entry.result or ("Ready" if ready else entry.reason)
        color = "#73e3cc" if ready and state != "Failed" else "#f1be75"
        if not self.included(index):
            state, color = "Skipped", "#a2aebb"
        with QSignalBlocker(self.rows):
            def short(text):
                return self.rows.fontMetrics().elidedText(text, Qt.ElideMiddle, 112)

            row.setText(short(entry.info.path.name) + "\n" + short(state))
            row.setToolTip(f"{entry.info.path}\n{state}")
            row.setForeground(QColor(color))

    def update_count(self):
        count = sum(self.included(i) for i in range(len(self.entries)))
        self.title.setText(f"Images   {count} / {len(self.entries)}")

    def capture(self):
        if self.active >= 0 and not self.busy:
            entry = self.entries[self.active]
            entry.capture(self.owner.calibration, self.owner.editor)
            entry.limits, entry.depth = self.owner.limits, self.owner.depth
            self.paint_row(self.active)

    def activate(self, index):
        if index < 0 or index == self.active:
            return
        self.capture()
        self.busy = True
        try:
            if self.owner.show_path(self.entries[index].info.path, self.entries[index]):
                self.active = index
            else:
                with QSignalBlocker(self.rows):
                    self.rows.setCurrentRow(self.active)
        finally:
            self.busy = False
        self.owner.update_annotation()

    def targets(self):
        scope = self.scope.currentIndex()
        profile = self.entries[self.active].edits.profile if self.active >= 0 else None
        return [(i, e) for i, e in enumerate(self.entries)
                if scope == 0 or (scope == 1 and self.rows.item(i).isSelected())
                or (scope == 2 and profile and e.edits.profile == profile)]

    def apply(self, action):
        if self.active < 0:
            return
        self.capture()
        source = self.entries[self.active]
        edits = source.edits
        targets = [(i, e) for i, e in self.targets()
                   if self.included(i) and (i != self.active or action == "reset")]
        if not targets:
            QMessageBox.information(self.owner, "Apply", "Include at least one target image.")
            return
        if action in ("size", "both"):
            spacing = self.owner.editor.spacing
            if not spacing:
                QMessageBox.warning(self.owner, "Calibration", "Confirm the current calibration first.")
                return
            # Equal dimensions alone do not certify a common acquisition. Require
            # explicit confirmation, and reject recorded differences regardless.
            proof = CalibrationProfile("Current", "", spacing, "Current",
                                       fingerprint=fingerprint(source.info))
            compatible = [(i, e) for i, e in targets if
                          (e.info.width, e.info.height) == (source.info.width, source.info.height)
                          and not contradictions(proof, e.info)
                          and not (edits.profile and contradictions(edits.profile, e.info, edits.candidate))]
            if not compatible:
                QMessageBox.warning(self.owner, "Calibration", "No compatible targets. Check size and acquisition.")
                return
            summary = (f"Apply {spacing.x:.7g} µm/px in X from {source.info.path.name} to "
                       f"{len(compatible)} images? Confirm identical setup and image history. "
                       f"{len(targets)-len(compatible)} incompatible images will stay unchanged.")
            if not report_dialog(self.owner, "Confirm shared calibration", summary,
                                 [str(e.info.path) for _, e in compatible], "Apply"):
                return
            targets = compatible
        for i, entry in targets:
            updated = entry.edits
            if action in ("look", "both"):
                updated = replace(updated, style=edits.style, length=edits.length, unit=edits.unit)
            if action in ("size", "both"):
                candidate = replace(edits.candidate, image=entry.info) if edits.candidate else None
                if candidate and not edits.profile:
                    # A measurement copied from another image is not local OME evidence.
                    candidate = replace(candidate, source="Shared calibration")
                updated = replace(updated, profile=edits.profile, candidate=candidate, pending=True,
                                  x=edits.x, y=edits.y, split=edits.split, pixel_unit=edits.pixel_unit)
            self.evaluate(entry, None if action == "reset" else updated)
            self.paint_row(i)
            if i == self.active:
                self.busy = True
                self.owner.editor.reset_image(entry.info)
                self.owner.calibration.reset_image(entry.info)
                entry.edits.restore(self.owner.calibration, self.owner.editor)
                self.busy = False
                self.owner.update_annotation()

    def preflight(self):
        self.capture()
        ready, report = [], []
        for i, entry in self.targets():
            if not self.included(i):
                reason = "Skipped"
            elif not entry.patch:
                reason = entry.reason
            else:
                try:
                    entry.check()
                    ready.append(entry)
                    profile = entry.edits.profile
                    source = profile.name if profile else (
                        entry.edits.candidate.source if entry.edits.candidate else "Manual")
                    geometry = entry.patch.geometry
                    reason = f"{source} · {geometry.requested_um:g} µm → {geometry.width_px} px"
                    if geometry.target_px < 1:
                        reason += " · rounded from below one pixel"
                    if entry.info.acquisition.warning:
                        reason += " · " + entry.info.acquisition.warning
                except (ValueError, OSError) as exc:
                    reason = str(exc)
            report.append(f"{entry.info.path} — {reason}")
        return ready, report

    def review(self, mode):
        ready, report = self.preflight()
        summary = f"{len(ready)} ready · {len(report)-len(ready)} skipped or blocked"
        if not report_dialog(self.owner, "Review batch export", summary, report,
                             "Export ready images…" if ready else None):
            return
        folder = QFileDialog.getExistingDirectory(self.owner, "Separate output folder", self.owner.output_folder)
        if not folder:
            return
        try:
            check_folder(folder, self.entries)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self.owner, "Output folder", str(exc))
            return
        job = BatchJob(ready, folder, mode)
        progress = QProgressDialog("Starting export…", "Stop after file", 0, len(ready), self.owner)
        progress.setMinimumDuration(0)

        def show_progress(index, name):
            progress.setLabelText(f"{index+1} / {len(ready)}   {name}")
            progress.setValue(index)

        job.progress.connect(show_progress)
        progress.canceled.connect(job.requestInterruption)
        job.finished.connect(progress.accept)
        job.start()
        progress.exec()
        if job.isRunning():
            job.requestInterruption()
        job.wait()
        progress.deleteLater()
        details, saved = [], 0
        for entry in ready:
            ok, detail = job.results.get(entry.info.path, (False, "Cancelled"))
            entry.result = "Exported" if ok else "Cancelled" if detail == "Cancelled" else "Failed"
            saved += ok
            details.append(f"{entry.info.path.name} — {detail}")
        for i in range(len(self.entries)):
            self.paint_row(i)
        if saved:
            self.owner.output_folder = folder
        report_dialog(self.owner, "Batch results", f"Exported {saved} of {len(ready)} to {folder}", details)
