"""Every open image and its unexported edits. Retain settings and small patches, never a stack of images."""

from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHeaderView, QLabel, QMenu, QMessageBox,
    QPlainTextEdit, QProgressDialog, QPushButton, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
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


@dataclass(eq=False)
class Entry:
    info: ImageInfo
    version: tuple
    defaults: Edits  # The look on screen when this image was opened
    edits: Edits = None
    saved: Edits = None  # As opened or last exported
    patch: Annotation | None = None
    reason: str = ""
    result: str = ""
    limits: tuple | None = None
    depth: int = 16
    icon: QIcon = field(default=None, repr=False)

    @property
    def changed(self):
        return self.edits != self.saved

    def capture(self, panel, bar):
        edits = Edits.read(panel, bar)
        if edits != self.edits:
            self.result = ""
        self.edits, self.patch = edits, bar.annotation
        self.reason = "Confirm size" if panel.pending else (
            "Needs pixel size" if not bar.spacing else bar.message.text())

    def check(self):
        if stamp(self.info.path) != self.version:
            raise ValueError("The file changed on disk. Open it again to use the new version.")


def check_folder(folder, entries):
    target = Path(folder).resolve(strict=True)
    if not target.is_dir() or any(target.is_relative_to(e.info.path.parent) for e in entries):
        raise ValueError("Choose a folder outside every source directory.")


def report_dialog(parent, title, summary, lines, action=None):
    """Keep long paths scrollable and visible before the user commits to several files."""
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


class Workspace(QWidget):
    def __init__(self, window):
        super().__init__(objectName="images")
        self.owner = window
        self.entries = []
        self.current = None
        self.busy = False
        self.setFixedWidth(232)
        layout = QVBoxLayout(self)
        self.title = QLabel("Images", objectName="heading")
        layout.addWidget(self.title)
        self.rows = QTreeWidget()
        self.rows.setColumnCount(2)
        self.rows.setHeaderHidden(True)
        self.rows.setRootIsDecorated(False)
        self.rows.setIndentation(0)
        self.rows.header().setStretchLastSection(False)
        self.rows.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.rows.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.rows.header().setMinimumSectionSize(24)
        self.rows.header().resizeSection(1, 26)
        self.rows.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.rows.setIconSize(QSize(40, 40))
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setToolTip("Click to work on an image. Ctrl- or Shift-click to select several.")
        self.rows.setContextMenuPolicy(Qt.CustomContextMenu)
        self.rows.customContextMenuRequested.connect(self.show_menu)
        self.rows.currentItemChanged.connect(self.row_changed)
        self.rows.itemSelectionChanged.connect(self.update_actions)
        layout.addWidget(self.rows)
        self.apply_button = QPushButton("Apply to all")
        self.apply_button.setToolTip("Copy settings from the current image to the others")
        menu = QMenu(self.apply_button)
        for title, action in [("Appearance and length", "look"), ("Calibration…", "size"),
                              ("Both…", "both"), ("Reset to opening settings", "reset")]:
            menu.addAction(title).triggered.connect(lambda checked=False, a=action: self.apply(a))
        self.apply_button.setMenu(menu)
        layout.addWidget(self.apply_button)
        self.save_button = QPushButton("Export all", objectName="action")
        self.save_button.setToolTip("Review the images before exporting them together")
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
        self.update_actions()

    @property
    def active(self):
        return self.entries.index(self.current) if self.current else -1

    def evaluate(self, entry, edits=None):
        panel, bar = self.panel, self.bar
        bar.reset_image(entry.info)
        panel.reset_image(entry.info)
        if edits is None:
            entry.defaults.restore(panel, bar)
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

    def open(self, paths):
        """Add images. An open file is selected instead, and read again only if it changed on disk."""
        paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
        opened = {e.info.path: e for e in self.entries}
        stale = [opened[p] for p in paths if p in opened and p.exists() and stamp(p) != opened[p].version]
        if stale and not self.close_entries(stale):
            return False
        new = [p for p in paths if p not in opened or opened[p] in stale]
        if not new:
            # The last one asked for is the one to look at.
            return self.select(opened[paths[-1]])
        editor, panel = self.owner.editor, self.owner.calibration
        defaults = Edits(editor.style_settings(), unit=editor.unit, pixel_unit=panel.units.currentText())
        loaded, errors, image = [], [], None
        progress = QProgressDialog("Reading TIFFs…", "Cancel", 0, len(new), self.owner)
        progress.setWindowModality(Qt.WindowModal)
        progress.setAttribute(Qt.WA_DeleteOnClose)
        progress.setMinimumDuration(300)
        for index, path in enumerate(new):
            progress.setValue(index)
            if progress.wasCanceled():
                progress.close()
                return False
            image = None
            try:
                if path.suffix.lower() not in (".tif", ".tiff"):
                    raise ValueError("Choose a .tif or .tiff image.")
                version = stamp(path)
                image = load_image(path)
                entry = Entry(image.info, version, defaults)
                entry.check()
                self.evaluate(entry)
                entry.saved = entry.edits
                limits = (0, 2 ** data_depth(image) - 1)
                thumb = preview(image, limits).scaled(80, 80, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                entry.icon = QIcon(QPixmap.fromImage(thumb))
                loaded.append(entry)
            except (ValueError, OSError, MemoryError) as exc:
                errors.append(f"{path.name} — {str(exc) or 'Insufficient memory.'}")
        progress.close()
        if len(errors) > 5:
            report_dialog(self.owner, "Could not open some images", "Unreadable files", errors)
        elif errors:
            QMessageBox.warning(self.owner, "Cannot open TIFF", "\n".join(errors))
        if not loaded:
            return False
        for entry in loaded:
            self.add_row(entry)
        self.update_actions()
        # A single new image is already decoded. Never hold more than one.
        done = self.select(loaded[0], image if len(new) == 1 else None)
        self.owner.viewer.setFocus()
        return done

    def add_row(self, entry):
        self.entries.append(entry)
        # The tree may measure only the narrow close column, so give both the
        # height of the thumbnail and two lines of text.
        row = QTreeWidgetItem()
        row.setIcon(0, entry.icon)
        lines = 2 * self.rows.fontMetrics().lineSpacing()
        for column in (0, 1):
            row.setSizeHint(column, QSize(0, max(lines, self.rows.iconSize().height()) + 16))
        with QSignalBlocker(self.rows):
            self.rows.addTopLevelItem(row)
        close = QPushButton("×", objectName="close")
        close.setFixedSize(22, 22)
        close.setFocusPolicy(Qt.NoFocus)
        close.setToolTip("Close image (Ctrl+W closes the current one)")
        close.setAccessibleName(f"Close {entry.info.path.name}")
        # Wait until the click is handled before the button itself is deleted.
        close.clicked.connect(lambda: self.close_entries([entry]), Qt.QueuedConnection)
        self.rows.setItemWidget(row, 1, close)
        self.paint_row(entry)

    def row(self, entry):
        return self.rows.topLevelItem(self.entries.index(entry))

    def selected(self):
        return [e for e in self.entries if self.row(e).isSelected()]

    def targets(self):
        """Several selected images, or every image when only the current one is selected."""
        chosen = self.selected()
        return chosen if len(chosen) > 1 else list(self.entries)

    def update_actions(self):
        self.title.setText(f"Images   {len(self.entries)}" if self.entries else "Images")
        chosen = len(self.selected())
        scope = f"{chosen} selected" if chosen > 1 else "all"
        self.apply_button.setText(f"Apply to {scope}")
        self.save_button.setText(f"Export {scope}")
        for button in (self.apply_button, self.save_button):
            button.setVisible(len(self.entries) > 1)

    def paint_row(self, entry):
        row = self.row(entry)
        ready = bool(entry.patch)
        state = entry.result or ("Ready" if ready else entry.reason)
        color = "#73e3cc" if ready and entry.result != "Failed" else "#f1be75"
        metrics = self.rows.fontMetrics()

        def short(text):
            return metrics.elidedText(text, Qt.ElideMiddle, 108)

        row.setText(0, short(entry.info.path.name) + "\n" + short(state) + (" •" if entry.changed else ""))
        note = "\nSettings changed since the last export" if entry.changed else ""
        row.setToolTip(0, f"{entry.info.path}\n{state}{note}")
        row.setForeground(0, QColor(color))

    def show_menu(self, position):
        chosen = self.selected()
        if not chosen or not self.rows.itemAt(position):
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addAction("Close" if len(chosen) == 1 else f"Close {len(chosen)} images",
                       lambda: self.close_entries(chosen))
        others = [e for e in self.entries if e not in chosen]
        if others:
            menu.addAction("Close others", lambda: self.close_entries(others))
        menu.popup(self.rows.viewport().mapToGlobal(position))

    def capture(self):
        if self.current and not self.busy:
            entry = self.current
            entry.capture(self.owner.calibration, self.owner.editor)
            entry.limits, entry.depth = self.owner.limits, self.owner.depth
            self.paint_row(entry)

    def row_changed(self, row, _=None):
        if row:
            self.activate(self.entries[self.rows.indexOfTopLevelItem(row)])

    def select(self, entry, image=None):
        """Make one image current and the only one selected."""
        if not self.activate(entry, image):
            return False
        with QSignalBlocker(self.rows):
            self.rows.setCurrentItem(self.row(entry), 0, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.update_actions()
        return True

    def activate(self, entry, image=None):
        if entry is self.current:
            return True
        self.capture()
        self.busy = True
        try:
            shown = self.owner.show_path(entry.info.path, entry, image)
        finally:
            self.busy = False
        if shown:
            self.current = entry
            self.owner.update_annotation()
        elif self.current:
            with QSignalBlocker(self.rows):
                self.rows.setCurrentItem(self.row(self.current))
            self.update_actions()
        return shown

    def ask_unexported(self, changed):
        """Return export, discard or cancel."""
        box = QMessageBox(self.owner)
        box.setWindowTitle("Unexported changes")
        box.setTextFormat(Qt.PlainText)
        box.setText("Export changes before closing?")
        names = [f"•  {e.info.path.name}" for e in changed[:8]]
        if len(changed) > 8:
            names.append(f"and {len(changed) - 8} more")
        blocked = [e for e in changed if not e.patch]
        if blocked:
            names.append(f"\n{len(blocked)} cannot be exported yet. {blocked[0].info.path.name}: {blocked[0].reason}")
        box.setInformativeText("\n".join(names))
        export_ = box.addButton("Export", QMessageBox.AcceptRole)
        discard = box.addButton("Don't export", QMessageBox.DestructiveRole)
        cancel = box.addButton(QMessageBox.Cancel)
        export_.setEnabled(not blocked)
        box.setDefaultButton(cancel if blocked else export_)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        return "export" if clicked is export_ else "discard" if clicked is discard else "cancel"

    def may_close(self, entries):
        """Ask once about every image with unexported changes."""
        if self.owner.job is not None:
            QMessageBox.information(self.owner, "Export in progress", "Wait for export to finish before closing.")
            return False
        self.capture()
        changed = [e for e in entries if e.changed]
        if not changed:
            return True
        reply = self.ask_unexported(changed)
        return reply == "discard" or (reply == "export" and self.export_entries(changed, "tiff"))

    def close_entries(self, entries):
        entries = [e for e in entries if e in self.entries]
        if not self.may_close(entries):
            return False
        kept = [e for e in self.entries if e not in entries]
        following = []
        if self.current in entries:
            # Prefer the next image, then the previous ones.
            position = self.active
            following = [e for e in self.entries[position:] if e in kept]
            following += [e for e in reversed(self.entries[:position]) if e in kept]
            self.current = None
        with QSignalBlocker(self.rows):
            for entry in entries:
                self.rows.takeTopLevelItem(self.entries.index(entry))
                self.entries.remove(entry)
        if self.current is None and not any(self.select(e) for e in following):
            with QSignalBlocker(self.rows):
                self.rows.setCurrentItem(None)
            self.owner.show_empty()
        self.update_actions()
        return True

    def apply(self, action):
        if not self.current:
            return
        self.capture()
        source = self.current
        edits = source.edits
        targets = [e for e in self.targets() if e is not source or action == "reset"]
        if action in ("size", "both"):
            spacing = self.owner.editor.spacing
            if not spacing:
                QMessageBox.warning(self.owner, "Calibration", "Confirm the current calibration first.")
                return
            # Equal dimensions alone do not certify a common acquisition. Require
            # explicit confirmation, and reject recorded differences regardless.
            proof = CalibrationProfile("Current", "", spacing, "Current",
                                       fingerprint=fingerprint(source.info))
            compatible = [e for e in targets if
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
                                 [str(e.info.path) for e in compatible], "Apply"):
                return
            targets = compatible
        for entry in targets:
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
            self.paint_row(entry)
            if entry is source:
                self.busy = True
                self.owner.editor.reset_image(entry.info)
                self.owner.calibration.reset_image(entry.info)
                entry.edits.restore(self.owner.calibration, self.owner.editor)
                self.busy = False
                self.owner.update_annotation()

    def preflight(self):
        self.capture()
        ready, report = [], []
        for entry in self.targets():
            if not entry.patch:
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
        summary = f"{len(ready)} ready · {len(report)-len(ready)} blocked"
        if report_dialog(self.owner, "Review export", summary, report,
                         "Export ready images…" if ready else None):
            self.export_entries(ready, mode)

    def export_entries(self, ready, mode):
        """Return True only if every image was written and verified."""
        folder = QFileDialog.getExistingDirectory(self.owner, "Separate output folder", self.owner.output_folder)
        if not folder:
            return False
        try:
            check_folder(folder, ready)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self.owner, "Output folder", str(exc))
            return False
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
            if ok:
                entry.saved = entry.edits
            entry.result = "Exported" if ok else "Cancelled" if detail == "Cancelled" else "Failed"
            saved += ok
            details.append(f"{entry.info.path.name} — {detail}")
            self.paint_row(entry)
        self.owner.show_title()
        if saved:
            self.owner.output_folder = folder
        report_dialog(self.owner, "Export results", f"Exported {saved} of {len(ready)} to {folder}", details)
        return saved == len(ready)
