"""Manage microscope profiles and appearance presets from their own inspector tabs."""

from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QSignalBlocker
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMessageBox, QPushButton, QVBoxLayout,
)

from ..calibration import CalibrationProfile
from ..profiles import Preset, Settings, decode, encode
from .editor import choices, field


def action(text, slot):
    button = QPushButton(text, objectName="action")
    button.clicked.connect(slot)
    return button


class RecordDialog(QDialog):
    """Save current controls or edit a record without changing the open image."""

    def __init__(self, parent, microscope, existing=None):
        super().__init__(parent)
        self.setWindowTitle("Microscope profile" if microscope else "Appearance preset")
        self.setMinimumWidth(420)
        self.window = parent
        self.existing = existing
        self.microscope = microscope
        form = QFormLayout(self)
        self.name = QLineEdit(existing.name if existing else "")
        form.addRow("Name", self.name)
        self.current = QCheckBox("Use current pixel size and dimensions" if microscope
                                 else "Use current appearance")
        self.current.setChecked(existing is None)
        if existing:
            form.addRow(self.current)
        self.fields = {}
        if microscope:
            meta = parent.image.info.acquisition
            candidate = parent.calibration.candidate
            defaults = {"instrument": meta.instrument, "objective": meta.objective,
                        "zoom": meta.zoom, "configuration": f"Binning {meta.binning}" if meta.binning else "",
                        "source": candidate.source if candidate else ""}
            if parent.calibration.profile:
                defaults.update(vars(parent.calibration.profile))
            for key, title in (("facility", "Facility"), ("instrument", "Microscope"),
                               ("objective", "Objective"), ("zoom", "Scan zoom"),
                               ("configuration", "Acquisition setup"), ("source", "Calibration source"),
                               ("verified_on", "Verified on"), ("notes", "Notes")):
                edit = field("Required" if key in ("configuration", "source") else "Optional")
                if key == "verified_on":
                    edit.setPlaceholderText("YYYY-MM-DD")
                value = getattr(existing, key, defaults.get(key))
                if value is not None:
                    edit.setText(str(value))
                self.fields[key] = edit
                form.addRow(title, edit)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        form.addRow(self.summary)
        self.current.toggled.connect(self.describe)
        self.describe()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.store)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def describe(self):
        if self.microscope:
            if self.current.isChecked():
                info = self.window.image.info
                self.spacing = self.window.editor.spacing
                self.reference = (info.width, info.height)
            else:
                self.spacing = self.existing.spacing
                self.reference = self.existing.reference_size
            if self.spacing is None:
                self.summary.setText("Set a verified pixel size before saving.")
            else:
                self.summary.setText(f"X {self.spacing.x}   Y {self.spacing.y or 'unknown'} µm/px"
                                     f"   ·   Reference {self.reference or 'unknown'}")
        else:
            self.summary.setText("Includes visual settings and panel width only.")

    def store(self):
        try:
            name = self.name.text().strip()
            if not name:
                raise ValueError("Enter a name.")
            key = self.existing.profile_id if self.existing else str(uuid4())
            if self.microscope:
                values = {k: edit.text().strip() for k, edit in self.fields.items()}
                values["zoom"] = float(values["zoom"]) if values["zoom"] else None
                when = values["verified_on"]
                values["verified_on"] = date.fromisoformat(when) if when else None
                item = CalibrationProfile(name=name, spacing=self.spacing, reference_size=self.reference,
                                          profile_id=key, **values)
            else:
                style = self.window.editor.style_settings() if self.current.isChecked() else self.existing.style
                item = Preset(name, style, key)
            settings = self.window.settings.put(item)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot save", str(error))
            return
        if self.window.save_settings(settings):
            self.accept()


class LibraryDialog(QDialog):
    def __init__(self, parent, microscope):
        super().__init__(parent)
        self.window = parent
        self.microscope = microscope
        self.kind = "profiles" if microscope else "presets"
        self.setWindowTitle("Microscope profiles" if microscope else "Appearance presets")
        self.resize(480, 510)
        layout = QVBoxLayout(self)
        self.search = field("Search profiles" if microscope else "Search presets")
        layout.addWidget(self.search)
        if microscope:
            groups = QFormLayout()
            self.facility, self.instrument = choices([]), choices([])
            groups.addRow("Facility", self.facility)
            groups.addRow("Microscope", self.instrument)
            layout.addLayout(groups)
            self.facility.currentIndexChanged.connect(self.reload)
            self.instrument.currentIndexChanged.connect(self.reload)
        self.list = QListWidget()
        layout.addWidget(self.list)
        self.detail = QLabel()
        self.detail.setTextFormat(Qt.PlainText)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        if microscope:
            self.history = choices(["Confirm image history…", "Original sampling",
                                    "Crop without resizing", "Full field resized", "Cropped then resized"])
            layout.addWidget(self.history)
            self.crop = field("Crop width × height before resizing")
            self.crop.hide()
            layout.addWidget(self.crop)
            self.history.currentIndexChanged.connect(self.update_choice)
        self.archived = QCheckBox("Show archived only")
        layout.addWidget(self.archived)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.edit_button = action("Edit", self.edit)
        self.copy_button = action("Duplicate", self.duplicate)
        self.archive_button = action("Archive", self.archive)
        for button in (self.edit_button, self.copy_button, self.archive_button):
            row.addWidget(button)
        actions = QHBoxLayout()
        layout.addLayout(actions)
        actions.addWidget(action("Import…", self.import_file))
        actions.addWidget(action("Export library…", self.export_file))
        actions.addStretch()
        self.apply_button = action("Apply", self.apply)
        actions.addWidget(self.apply_button)
        self.list.currentRowChanged.connect(self.select_record)
        self.search.textChanged.connect(self.reload)
        self.archived.toggled.connect(self.reload)
        self.reload()

    @staticmethod
    def group(combo, records, key, preferred):
        # Keep the selected group when searching if it still has matches.
        names = {}
        for item in records:
            value = getattr(item, key)
            names.setdefault(value.casefold(), value)
        selected = combo.currentData()
        with QSignalBlocker(combo):
            combo.clear()
            for value in sorted(names):
                combo.addItem(names[value] or "Unassigned", value)
            if selected not in names and preferred in records:
                selected = getattr(preferred, key).casefold()
            if selected in names:
                combo.setCurrentIndex(combo.findData(selected))
        return [item for item in records if getattr(item, key).casefold() == combo.currentData()]

    def reload(self):
        self.list.clear()
        settings = self.window.settings
        query = self.search.text().casefold().strip()
        self.items = []
        for item in getattr(settings, self.kind):
            if (item.profile_id in settings.archived) != self.archived.isChecked():
                continue
            terms = [item.name]
            if self.microscope:
                terms.extend([item.facility, item.instrument, item.objective, item.configuration,
                              item.source, item.notes])
            if query in " ".join(terms).casefold():
                self.items.append(item)
        self.items.sort(key=lambda item: item.name.casefold())
        if self.microscope:
            last = next((r for r in self.items if r.profile_id == settings.last_profile), None)
            self.items = self.group(self.facility, self.items, "facility", last)
            self.items = self.group(self.instrument, self.items, "instrument", last)
            for item in self.items:
                size = " × ".join(map(str, item.reference_size)) if item.reference_size else ""
                zoom = f"{item.zoom:g}× zoom" if item.zoom else ""
                self.list.addItem(" · ".join(filter(None, (item.name, item.objective, zoom, size))))
        else:
            self.list.addItems([item.name for item in self.items])
        preferred = next((i for i, item in enumerate(self.items)
                          if item.profile_id == settings.last_profile), 0)
        self.list.setCurrentRow(preferred)
        self.update_choice()

    def select_record(self):
        # Confirmation refers to one record and one field of view only.
        if self.microscope:
            self.history.setCurrentIndex(0)
            self.crop.clear()
        self.update_choice()

    def update_choice(self):
        index = self.list.currentRow()
        self.item = self.items[index] if index >= 0 else None
        archived = self.archived.isChecked()
        self.archive_button.setText("Restore" if archived else "Archive")
        for button in (self.edit_button, self.copy_button, self.archive_button):
            button.setEnabled(self.item is not None)
        self.apply_button.setEnabled(self.item is not None and not archived)
        item = self.item
        if self.microscope:
            self.crop.setVisible(self.history.currentIndex() == 4)
            self.apply_button.setEnabled(bool(item and not archived and self.history.currentIndex()))
        if not item:
            self.detail.setText("No matching entries.")
        elif self.microscope:
            info = self.window.image.info
            reference = " × ".join(map(str, item.reference_size)) if item.reference_size else "unknown"
            zoom = f"Zoom {item.zoom}" if item.zoom is not None else ""
            setup = " · ".join(filter(None, [item.facility, item.instrument, item.objective,
                                              item.configuration, zoom]))
            self.detail.setText(
                f"{setup}\n"
                f"{item.source} · X {item.spacing.x}   Y {item.spacing.y or 'unknown'} µm/px\n"
                f"Reference {reference} · Image {info.width} × {info.height} px\n"
                "Apply only for the same acquisition setup.")
        else:
            style = item.style
            self.detail.setText(f"{style.corner.capitalize()} · {style.thickness} {style.sizing} · "
                                f"{'Labeled' if style.label else 'No label'}")

    def edit(self):
        if RecordDialog(self.window, self.microscope, self.item).exec():
            self.reload()

    def duplicate(self):
        copy = replace(self.item, profile_id=str(uuid4()), name=self.item.name + " copy")
        if RecordDialog(self.window, self.microscope, copy).exec():
            self.reload()

    def archive(self):
        if self.window.save_settings(self.window.settings.toggle_archive(self.item)):
            self.reload()

    def apply(self):
        if self.microscope:
            history = ("", "unchanged", "crop", "resize", "crop_resize")[self.history.currentIndex()]
            try:
                crop = None
                if history == "crop_resize":
                    size = self.crop.text().lower().replace("×", "x")
                    crop = tuple(int(n) for n in size.split("x"))
                candidate = self.item.for_image(self.window.image.info, history=history, crop_size=crop)
            except ValueError as error:
                QMessageBox.warning(self, "Check image history", str(error))
                return
            self.window.calibration.apply_profile(self.item, candidate)
            self.window.settings = replace(self.window.settings, last_profile=self.item.profile_id)
        else:
            self.window.editor.apply_style(self.item.style)
        self.accept()

    def export_file(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export library", self.kind + ".json", "JSON (*.json)")
        if not path:
            return
        records = getattr(self.window.settings, self.kind)
        ids = {r.profile_id for r in records}
        archived = tuple(i for i in self.window.settings.archived if i in ids)
        try:
            target = Path(path)
            if target.parent.resolve().is_relative_to(self.window.image.info.path.parent):
                raise ValueError("Choose a location outside the source image folder.")
            raw = encode(Settings(**{self.kind: records}, archived=archived), portable=True)
            with target.open("xb") as stream:
                stream.write(raw)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Library export failed", str(error))

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import library", "", "JSON (*.json)")
        if not path:
            return
        try:
            incoming = decode(Path(path).read_bytes())
            other = incoming.presets if self.microscope else incoming.profiles
            if other:
                raise ValueError("Choose a file for this library.")
            merged = self.window.settings.merge(incoming)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Library import failed", str(error))
            return
        added = len(getattr(merged, self.kind)) - len(getattr(self.window.settings, self.kind))
        if self.window.save_settings(merged):
            self.reload()
            self.search.setPlaceholderText(f"{added} entries imported. Search…")
