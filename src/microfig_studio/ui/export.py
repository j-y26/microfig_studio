"""One export window for one or many images. Writing happens on a worker, one verified file at a time."""

from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QProgressDialog, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..calibration import convert_length
from ..image_io import Destination, is_original, load_image, path_key
from ..matching import fingerprint, lens
from ..naming import TOKENS, Options, clean, output_name, unique
from ..record import encode_record
from ..rendering import check_overlay_size, export, format_length, overlay_path, record_path
from .theme import px

FORMATS = [("Uncompressed", "none"), ("LZW", "lzw"), ("ZIP", "zip")]


@dataclass(frozen=True, eq=False)
class Output:
    entry: object
    target: Path | None
    problem: str = ""
    destinations: tuple[Destination, ...] = ()
    edits: object = None
    patch: object = None
    title: str = ""  # Name of the profile when the export was confirmed

    def paths(self, options):
        return (self.target, *([overlay_path(self.target)] if options.overlay else ()),
                *([record_path(self.target)] if options.record else ()))

    def existing(self, options):
        """Files that this output would replace."""
        if self.destinations:
            return [item.path for item in self.destinations if item.identity is not None]
        return [p for p in self.paths(options) if p.exists() or p.is_symlink()]


def report_dialog(parent, title, summary, lines):
    """Keep long lists and paths scrollable."""
    dialog = QDialog(parent)
    dialog.setAttribute(Qt.WA_DeleteOnClose)
    dialog.setWindowTitle(title)
    dialog.resize(px(740), px(410))
    layout = QVBoxLayout(dialog)
    message = QLabel(summary)
    message.setTextFormat(Qt.PlainText)
    message.setWordWrap(True)
    layout.addWidget(message)
    details = QPlainTextEdit("\n\n".join(lines))
    details.setReadOnly(True)
    layout.addWidget(details)
    buttons = QDialogButtonBox(QDialogButtonBox.Close)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    dialog.exec()


def outputs(workspace, entries, options, folder, names):
    """Plan every file, including names typed by hand, before anything is written."""
    planned = []
    for entry in entries:
        name, problem = "", ""
        try:
            if not entry.ready:
                raise ValueError(workspace.state(entry))
            entry.check()
            if options.overlay:
                check_overlay_size(entry.info)
            if entry in names:
                name = clean(names[entry])
            else:
                profile = entry.edits.profile
                objective = lens(profile and profile.objective or fingerprint(entry.info).objective)
                name = output_name(options.pattern, entry.info, entry.patch.geometry.requested_um,
                                   entry.edits.unit, objective, entry.spacing)
        except (ValueError, OSError) as error:
            problem = str(error)
        planned.append((entry, entry.info.path.parent if options.same_folder else Path(folder), name, problem))
    # Files of one export must not replace each other. Only the same folder can clash.
    chosen = {}
    for place in {p for _, p, _, _ in planned}:
        group = [(entry, name) for entry, p, name, _ in planned if p == place and name]
        chosen.update(zip([e for e, _ in group], unique([n for _, n in group])))
    originals = [e.info.path for e in workspace.entries]
    result = []
    for entry, place, name, problem in planned:
        target = place / f"{chosen[entry]}.tif" if name else None
        output = Output(entry, target, problem)
        if target and any(is_original(path, originals) for path in output.paths(options)):
            output = replace(output, problem="This is an open original. Choose another name.")
        result.append(output)
    return result


class ExportJob(QThread):
    """Process a frozen plan in order. Never interrupt a file being verified."""
    progress = Signal(int, str)

    def __init__(self, planned, options, protected):
        super().__init__()
        self.items = [(o, replace(o.entry), o.patch if o.patch is not None else o.entry.patch) for o in planned]
        self.options, self.protected = options, tuple(protected)
        self.results = {}

    def run(self):
        for index, (output, entry, patch) in enumerate(self.items):
            if self.isInterruptionRequested():
                break
            path = entry.info.path
            self.progress.emit(index, path.name)
            try:
                entry.check()
                image = load_image(path)
                entry.check(image)
                edits = output.edits or entry.edits
                record = partial(encode_record, patch, image.digest, compression=self.options.compression,
                                 profile=edits.profile, title=output.title) if self.options.record else None
                paths = export(image, patch, output.target, compression=self.options.compression,
                               overlay=self.options.overlay, destinations=output.destinations or None,
                               protected=self.protected, record=record)
                self.results[path] = (True, ", ".join(map(str, paths)))
            except FileExistsError as exc:
                detail = f"{exc} was created in the meantime. Review the destination and retry."
                self.results[path] = (False, "\n".join([detail, *getattr(exc, "__notes__", [])]))
            except Exception as exc:
                detail = "Insufficient memory to export this image." if isinstance(exc, MemoryError) else (
                    str(exc) or type(exc).__name__)
                self.results[path] = (False, "\n".join([detail, *getattr(exc, "__notes__", [])]))
            finally:
                # A failed export must release its full-size source before the next decode.
                image = None


class ExportDialog(QDialog):
    def __init__(self, workspace, entries=None):
        super().__init__(workspace.owner)
        workspace.capture()
        self.workspace, self.window_ = workspace, workspace.owner
        self.names, self.skipped, self.outputs = {}, set(), []
        self.chosen_folder = self.window_.output_folder
        saved = self.window_.export_options
        self.setWindowTitle("Export")
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.form = form = QFormLayout()
        form.setVerticalSpacing(10)
        layout.addLayout(form)

        self.scope = QComboBox()
        self.scopes = []
        if entries is None:
            chosen = workspace.selected()
            self.add_scope("This image", [workspace.current])
            if len(chosen) > 1:
                self.add_scope(f"{len(chosen)} selected", chosen)
                self.scope.setCurrentIndex(1)
            if len(workspace.entries) > 1:
                self.add_scope(f"All {len(workspace.entries)} open images", list(workspace.entries))
        else:
            self.add_scope("", list(entries))
        form.addRow("Images", self.scope)
        form.setRowVisible(self.scope, len(self.scopes) > 1)

        self.folder = QComboBox()
        self.fill_folders(not saved.same_folder)
        self.folder.activated.connect(self.pick_folder)
        form.addRow("Folder", self.folder)
        self.name = QLineEdit()
        self.name.textEdited.connect(self.rename)
        form.addRow("Name", self.name)
        self.compression = QComboBox()
        for title, value in FORMATS:
            self.compression.addItem(title, value)
        self.compression.setCurrentIndex(self.compression.findData(saved.compression))
        self.compression.setToolTip("All are lossless. ZIP is usually smallest. LZW can enlarge 16-bit images.")
        form.addRow("TIFF", self.compression)
        self.overlay = QCheckBox("Also save the scale bar alone as a transparent PNG")
        self.overlay.toggled.connect(self.refresh)
        layout.addWidget(self.overlay)
        self.record = QCheckBox("Also save an export record")
        self.record.setToolTip("A small .microfig.json file with the pixel size, scale bar and file checksums,\n"
                               "enough to rebuild this image from the original.")
        self.record.setChecked(saved.record)
        self.record.toggled.connect(self.refresh)
        layout.addWidget(self.record)

        self.more = QPushButton("Name pattern ▸", objectName="disclosure")
        self.more.setCheckable(True)
        layout.addWidget(self.more)
        self.pattern = QLineEdit(saved.pattern)
        self.pattern.setToolTip("The default name of every export")
        self.pattern.textChanged.connect(self.refresh)
        self.pattern.hide()
        layout.addWidget(self.pattern)
        self.help = QLabel("Use " + ", ".join(f"{{{t}}}" for t in TOKENS) + ". Unknown values are left out.",
                           objectName="muted")
        self.help.hide()
        layout.addWidget(self.help)
        for widget in (self.pattern, self.help):
            self.more.toggled.connect(widget.setVisible)
        self.more.toggled.connect(lambda on: self.more.setText(f"Name pattern {'▾' if on else '▸'}"))
        self.more.toggled.connect(self.fit)

        self.rows = QTreeWidget()
        self.rows.setHeaderLabels(["Image", "Save as", ""])
        self.rows.setRootIsDecorated(False)
        self.rows.setSelectionMode(QAbstractItemView.NoSelection)
        self.rows.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.rows.setToolTip("Double-click a name to change it.")
        self.rows.header().setSectionResizeMode(QHeaderView.Interactive)
        self.rows.header().resizeSection(0, px(240))
        self.rows.header().resizeSection(1, px(300))
        self.rows.itemDoubleClicked.connect(self.edit_name)
        self.rows.itemChanged.connect(self.row_edited)
        layout.addWidget(self.rows, 1)
        self.note = QLabel(objectName="muted")
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = buttons.addButton("Export", QDialogButtonBox.AcceptRole)
        self.go.setObjectName("action")
        self.go.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.scope.currentIndexChanged.connect(self.show_scope)
        self.show_scope()

    def add_scope(self, title, entries):
        self.scopes.append(entries)
        self.scope.addItem(title)

    def fill_folders(self, use_chosen):
        self.folder.clear()
        self.folder.addItem("Same folder as the original", "")
        if self.chosen_folder and Path(self.chosen_folder).is_dir():
            self.folder.addItem(self.chosen_folder, self.chosen_folder)
        self.folder.addItem("Choose folder…", None)
        self.folder.setCurrentIndex(1 if use_chosen and self.folder.count() == 3 else 0)
        self.folder.setProperty("last", self.folder.currentIndex())

    def pick_folder(self, index):
        if index == self.folder.count() - 1:
            folder = QFileDialog.getExistingDirectory(self, "Export folder", self.chosen_folder)
            if folder:
                self.chosen_folder = folder
                self.fill_folders(True)
            else:
                self.folder.setCurrentIndex(self.folder.property("last"))
        self.folder.setProperty("last", self.folder.currentIndex())
        self.refresh()

    def options(self):
        return Options(self.pattern.text(), not self.folder.currentData(), self.compression.currentData(),
                       self.overlay.isChecked(), self.record.isChecked())

    def entries(self):
        return self.scopes[self.scope.currentIndex()]

    def show_scope(self, *_):
        entries = self.entries()
        with QSignalBlocker(self.rows):
            self.rows.clear()
            for entry in entries:
                row = QTreeWidgetItem([self.workspace.label(entry), "", ""])
                row.setToolTip(0, str(entry.info.path))
                row.setFlags(row.flags() | Qt.ItemIsEditable)
                self.rows.addTopLevelItem(row)
        single = len(entries) == 1
        self.rows.setVisible(not single)
        self.form.setRowVisible(self.name, single)
        self.refresh()
        self.resize(px(620), 0) if single else self.resize(px(980), px(600))
        self.fit()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit()

    def fit(self, *_):
        """Grow for the wrapped note, which Qt leaves out of a dialog's minimum height."""
        self.layout().activate()
        self.resize(self.width(), max(self.height(), self.layout().totalHeightForWidth(self.width())))

    def refresh(self, *_):
        options = self.options()
        self.outputs = outputs(self.workspace, self.entries(), options, self.folder.currentData(), self.names)
        with QSignalBlocker(self.rows):
            for index, output in enumerate(self.outputs):
                row = self.rows.topLevelItem(index)
                text, color = self.describe(output, options, brief=True)
                flags = row.flags()
                row.setFlags(flags & ~Qt.ItemIsUserCheckable if output.problem else flags | Qt.ItemIsUserCheckable)
                skip = output.problem or output.entry in self.skipped
                row.setCheckState(0, Qt.Unchecked if skip else Qt.Checked)
                row.setText(1, output.target.name if output.target else "—")
                row.setToolTip(1, str(output.target or ""))
                row.setText(2, text)
                row.setToolTip(2, text)
                row.setForeground(2, QColor(color))
        if len(self.outputs) == 1:
            output = self.outputs[0]
            if output.entry not in self.names:
                self.name.setText(output.target.stem if output.target else "")
            text, color = self.describe(output, options)
            self.note.setText(f"{output.target}\n{text}" if output.target else text)
            self.note.setStyleSheet(f"color: {color};")
            self.fit()
        else:
            self.note.setText("Double-click a name to change it.")
            self.note.setStyleSheet("")
        self.count()

    def describe(self, output, options, brief=False):
        if output.problem:
            return output.problem, "#f1be75"
        entry, bar = output.entry, output.entry.patch.geometry
        unit, profile, candidate = entry.edits.unit, entry.edits.profile, entry.edits.candidate
        source = f"from profile {self.workspace.owner.settings.title(profile)}" if profile else candidate.source if candidate else "calibrated manually"
        if not source[:2].isupper():  # Keep acronyms such as OME
            source = source[0].lower() + source[1:]
        length = f"{format_length(convert_length(bar.requested_um, 'µm', unit))} {unit} ({bar.width_px} px)"
        if bar.effective_um != bar.requested_um:
            effective = convert_length(bar.effective_um, "µm", unit)
            length += f" · {format_length(effective)} {unit} rendered"
        spacing = entry.spacing
        pixel = format_length(spacing.x)
        if spacing.y is None:
            pixel = f"X {pixel} µm/px, Y unknown"
        elif spacing.anisotropic:
            pixel += f" × {format_length(spacing.y)} µm/px"
        else:
            pixel += " µm/px"
        text = (f"{length} · {pixel}, {source}" if brief else
                f"Scale bar: {length} · Pixel size: {pixel}, {source}")
        if bar.target_px < 1:
            text += " · rounded from below one pixel"
        existing = output.existing(options)
        if existing:
            text = "Exists, will ask · " + text
        outdated = not options.record and record_path(output.target).exists()
        if outdated:
            text += " · The existing record will no longer match."
        return text, "#f1be75" if existing or outdated or bar.target_px < 1 else "#a2aebb"

    def edit_name(self, row, column):
        if column == 1:
            self.rows.editItem(row, 1)

    def rename(self, text, entry=None):
        entry = entry or self.entries()[0]
        path = Path(text)
        self.names[entry] = path.stem if path.suffix.lower() in (".tif", ".tiff") else text
        self.refresh()

    def row_edited(self, row, column):
        entry = self.entries()[self.rows.indexOfTopLevelItem(row)]
        if column == 0:
            (self.skipped.discard if row.checkState(0) == Qt.Checked else self.skipped.add)(entry)
            self.count()
        elif column == 1:
            if row.text(1).strip():
                self.rename(row.text(1), entry)
            else:
                self.names.pop(entry, None)  # Return to the pattern
                self.refresh()

    def ready(self):
        return [o for o in self.outputs if not o.problem and o.entry not in self.skipped]

    def count(self):
        number = len(self.ready())
        self.go.setEnabled(number > 0)
        single = len(self.outputs) == 1
        self.go.setText("Export" if single or not number else f"Export {number} image{'' if number == 1 else 's'}")

    def ask_existing(self, output, remaining):
        """Return overwrite, skip or cancel, and whether it covers the remaining files."""
        box = QMessageBox(self)
        box.setWindowTitle("File exists")
        box.setTextFormat(Qt.PlainText)
        names = output.existing(self.options())
        box.setText("Replace existing files?\n\n" + "\n".join(map(str, names)))
        replace_ = box.addButton("Overwrite", QMessageBox.DestructiveRole)
        skip = box.addButton("Skip", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(skip)
        if remaining > 1:
            # Without a parent, Python frees the checkbox while the box still shows it.
            box.setCheckBox(QCheckBox("Apply this decision to all listed conflicts", box))
            box.setDetailedText("\n".join(map(str, getattr(self, "conflicts", names))))
        box.exec()
        clicked = box.clickedButton()
        every = remaining > 1 and box.checkBox().isChecked()
        box.deleteLater()
        reply = "overwrite" if clicked is replace_ else "skip" if clicked is skip else "cancel"
        return reply, every and reply != "cancel"

    def accept(self):
        options = self.options()
        # Freeze both existing and absent paths before asking the first question.
        planned, seen = [], set()
        originals = tuple(e.info.path for e in self.workspace.entries)
        try:
            for output in self.ready():
                destinations = tuple(Destination.inspect(path) for path in output.paths(options))
                for item in destinations:
                    key = path_key(item.folder_id[0] / item.path.name)
                    if key in seen or is_original(item.path, originals):
                        raise ValueError(f"Choose a unique destination separate from originals: {item.path}")
                    seen.add(key)
                edits = output.entry.edits
                title = self.window_.settings.title(edits.profile) if edits.profile else ""
                planned.append(replace(output, destinations=destinations, edits=edits,
                                       patch=output.entry.patch, title=title))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Check export destinations", str(error))
            self.refresh()
            return
        self.conflicts = [path for output in planned for path in output.existing(options)]
        waiting = sum(bool(o.existing(options)) for o in planned)
        confirmed, reply, every = [], "", False
        for output in planned:
            if output.existing(options):
                if not every:
                    reply, every = self.ask_existing(output, waiting)
                    if reply == "cancel":
                        return
                self.conflicts = self.conflicts[len(output.existing(options)):]
                waiting -= 1
                if reply == "skip":
                    continue
            confirmed.append(output)
        self.window_.export_options = options
        if self.folder.currentData():
            self.window_.output_folder = self.folder.currentData()
        super().accept()
        self.write(confirmed, len(planned) - len(confirmed), originals)

    def write(self, planned, skipped, originals):
        window = self.window_
        job = ExportJob(planned, self.options(), originals)
        window.job = job
        job.start()
        # Most exports finish at once and need no progress window.
        if not job.wait(300):
            progress = QProgressDialog("Exporting…", "Stop after this file", 0, len(planned), window)
            progress.setWindowModality(Qt.WindowModal)
            progress.setMinimumDuration(0)

            def show_progress(index, name):
                progress.setLabelText(f"{index+1} / {len(planned)}   {name}")
                progress.setValue(index)

            job.progress.connect(show_progress)
            progress.canceled.connect(job.requestInterruption)
            job.finished.connect(progress.accept)
            if job.isRunning():
                progress.exec()
                job.requestInterruption()
            job.wait()
            progress.deleteLater()
        window.job = None
        saved, failed = [], []
        for output in planned:
            entry = output.entry
            ok, detail = job.results.get(entry.info.path, (False, "Stopped before this image."))
            entry.result = "Exported" if ok else "Failed" if entry.info.path in job.results else ""
            if ok:
                entry.saved = output.edits
                if entry.changed:
                    entry.result = ""
                saved.append(output.target)
            else:
                failed.append(f"{self.workspace.label(entry)} — {detail}")
            self.workspace.paint_row(entry)
        saved_paths = [detail for ok, detail in job.results.values() if ok]
        job.deleteLater()
        window.update_annotation()
        text = saved[0].name if len(saved) == 1 else f"{len(saved)} images"
        window.notify(f"Saved {text}" if saved else "Nothing exported",
                      "\n".join(saved_paths)
                      + (f"\n{skipped} skipped" if skipped else ""))
        if failed:
            report_dialog(window, "Some images were not exported",
                          f"Exported {len(saved)} of {len(planned)}.", failed)
