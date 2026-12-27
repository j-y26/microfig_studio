"""Save microscope profiles and appearance presets, and browse the personal library."""

from dataclasses import replace
from datetime import date
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..calibration import CalibrationProfile
from ..matching import close, contradictions, fingerprint, lens, rescanned
from ..profiles import Preset, decode, encode, library_path
from ..rendering import format_length
from .editor import field, number
from .profile_card import preset_text
from .theme import fix, px

NEW = "new"  # Preset choice that saves the current look together with the profile


def action(text, slot):
    button = QPushButton(text, objectName="action")
    button.clicked.connect(slot)
    return button


def pixels(size, tight=False):
    """Write image dimensions, without spaces inside names."""
    return ("×" if tight else " × ").join(map(str, size)) if size else ""


def size_text(spacing):
    """Pixel size with Y only when it differs or is unknown."""
    text = format_length(spacing.x)
    if spacing.anisotropic:
        text += f" × {format_length(spacing.y)}"
    return text + (" µm/px" if spacing.y else " µm/px in X, Y unknown")


def current_preset(window, name, key=None):
    """The look on screen. Keep the bar length only when the user typed one."""
    editor = window.editor
    text = editor.length.text().strip()
    return Preset(name, editor.style_settings(), number(text, "length") if text else None,
                  editor.unit, key or str(uuid4()))


class RecordDialog(QDialog):
    """Save the current setup or look, or edit a saved record."""

    def __init__(self, parent, microscope, existing=None):
        super().__init__(parent)
        self.setWindowTitle("Microscope profile" if microscope else "Appearance preset")
        self.setMinimumWidth(px(480))
        self.window = parent
        self.existing = existing
        self.microscope = microscope
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        layout.addLayout(form)
        self.name = QLineEdit(existing.name if existing else "")
        form.addRow("Name", self.name)
        self.current = QCheckBox("Replace pixel size with the open image's" if microscope
                                 else "Replace look with the current one")
        self.current.setChecked(existing is None)
        self.fields = {}
        if microscope:
            self.add_setup(form, layout)
        elif existing:
            form.addRow(self.current)
        self.summary = QLabel(objectName="muted")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.warning = QLabel(objectName="warning")
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.current.toggled.connect(self.describe)
        self.describe()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.store)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def add_setup(self, form, layout):
        """Ask for the few fields that identify a setup. Everything else is optional."""
        window, existing = self.window, self.existing
        settings = window.settings
        meta = window.image.info.acquisition
        candidate = window.calibration.candidate
        found = fingerprint(window.image.info)
        # A facility used by every saved profile is almost certainly this one too.
        places = {p.facility for p in settings.profiles}
        values = {"instrument": meta.instrument or meta.device, "objective": found.objective,
                  "zoom": meta.zoom, "facility": places.pop() if len(places) == 1 else "",
                  "configuration": f"Binning {meta.binning}" if meta.binning else "",
                  "source": candidate.source if candidate else "Manual entry"}
        base = existing or window.calibration.profile
        if base:
            values.update(vars(base))
        extra = QWidget()
        more = QFormLayout(extra)
        more.setContentsMargins(0, 0, 0, 0)
        more.setVerticalSpacing(10)
        for key, title, hint in (
                ("instrument", "Microscope", "Such as Stellari 8"), ("objective", "Objective", "Such as 40x"),
                ("zoom", "Scan zoom", "Optional"), ("facility", "Facility", "Optional"),
                ("configuration", "Setup", "Binning, adapter, scan mode"),
                ("source", "Size source", "How the pixel size was verified"),
                ("verified_on", "Verified on", "YYYY-MM-DD"), ("notes", "Notes", "Optional")):
            edit = field(hint)
            if values.get(key) is not None:
                edit.setText(str(values[key]))
            self.fields[key] = edit
            (form if key in ("instrument", "objective", "zoom") else more).addRow(title, edit)
        self.preset = QComboBox()
        self.preset.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.preset.addItem("New from current scale bar", NEW)
        self.preset.addItem("None", "")
        linked = settings.preset(base) if base else None
        for item in sorted(settings.presets, key=lambda p: p.name.casefold()):
            if item.profile_id not in settings.archived or item == linked:
                self.preset.addItem(preset_text(item).removeprefix("Preset · "), item.profile_id)
        if linked or existing:
            self.preset.setCurrentIndex(self.preset.findData(linked.profile_id if linked else ""))
        self.preset.setToolTip("Applied together with this profile")
        form.addRow("Scale bar preset", self.preset)
        if existing:
            more.addRow(self.current)
        disclosure = QPushButton("More ▸", objectName="disclosure")
        disclosure.setCheckable(True)
        disclosure.setAutoDefault(False)
        extra.hide()
        disclosure.toggled.connect(extra.setVisible)
        disclosure.toggled.connect(lambda on: disclosure.setText("More ▾" if on else "More ▸"))
        disclosure.toggled.connect(lambda on: self.adjustSize())
        layout.addWidget(disclosure)
        layout.addWidget(extra)
        if existing is None:
            for key in ("instrument", "objective", "zoom"):
                self.fields[key].textChanged.connect(self.suggest_name)
            self.suggest_name()

    def suggest_name(self):
        # Follow the fields until the user types a name of their own.
        if not self.name.isModified():
            scope, objective, zoom = (self.fields[key].text().strip()
                                      for key in ("instrument", "objective", "zoom"))
            info = self.window.image.info
            # One objective can scan many image sizes, each with its own pixel size.
            self.name.setText(" · ".join(filter(None, (
                scope, lens(objective), zoom and f"zoom {zoom}",
                pixels((info.width, info.height), tight=True)))))

    def describe(self):
        self.warning.hide()
        if not self.microscope:
            self.summary.setText("Includes the look, panel width and any bar length you typed.")
            return
        info = self.window.image.info
        if self.current.isChecked():
            self.spacing = self.window.editor.spacing
            self.reference = (info.width, info.height)
            self.fingerprint = fingerprint(info)
        else:
            self.spacing = self.existing.spacing
            self.reference = self.existing.reference_size
            self.fingerprint = self.existing.fingerprint
        if self.spacing is None:
            self.summary.setText("Set a verified pixel size before saving.")
            return
        reference = f"{pixels(self.reference)} px" if self.reference else "unknown image size"
        self.summary.setText(f"{size_text(self.spacing)}   ·   {reference}")
        sampling = self.fingerprint and self.fingerprint.sampling
        if sampling and not close(sampling, self.spacing):
            # A wrong profile would apply itself to every matching image.
            self.warning.setText(f"The file suggests {sampling.x:.4g} µm/px. Check the pixel size "
                                 "before saving. This profile will apply automatically.")
            self.warning.show()

    def store(self):
        window, settings = self.window, self.window.settings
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
                values["source"] = values["source"] or "Manual entry"
                preset_id = self.preset.currentData()
                if preset_id == NEW:
                    # One look suits every scan size, so its name leaves the size out.
                    look = name.removesuffix(" · " + pixels(self.reference, tight=True))
                    preset = settings.unique(current_preset(window, look))
                    settings, preset_id = settings.put(preset), preset.profile_id
                item = CalibrationProfile(name=name, spacing=self.spacing, reference_size=self.reference,
                                          fingerprint=self.fingerprint, preset_id=preset_id,
                                          profile_id=key, **values)
            elif self.current.isChecked():
                item = current_preset(window, name, key)
            else:
                item = replace(self.existing, name=name)
            settings = settings.put(item)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot save", str(error))
            return
        if window.save_settings(settings):
            if self.microscope:
                window.profile_saved(item, new=self.existing is None)
            self.accept()


class LibraryDialog(QDialog):
    """Browse Facility → Microscope → profile, with setups that fit the open image first."""

    def __init__(self, parent, microscope, selected=None):
        super().__init__(parent)
        self.window = parent
        self.microscope = microscope
        self.kind = "profiles" if microscope else "presets"
        self.item = None
        self.setWindowTitle("Microscope profiles" if microscope else "Appearance presets")
        self.resize(px(620), px(640))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.search = field(f"Search {self.kind}")
        layout.addWidget(self.search)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setRootIsDecorated(microscope)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        layout.addWidget(self.tree, 1)
        self.panel = QFrame(objectName="card")
        inside = QVBoxLayout(self.panel)
        inside.setContentsMargins(16, 12, 16, 14)
        inside.setSpacing(10)
        self.title = QLabel(objectName="heading")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        inside.addWidget(self.title)
        self.facts = QGridLayout()
        self.facts.setHorizontalSpacing(14)
        self.facts.setVerticalSpacing(7)
        self.facts.setColumnStretch(1, 1)
        self.facts.setColumnStretch(3, 1)
        inside.addLayout(self.facts)
        self.warning = QLabel(objectName="warning")
        self.warning.setWordWrap(True)
        inside.addWidget(self.warning)
        layout.addWidget(self.panel)
        self.history = QComboBox()
        for text, value in (("How does this image relate to the saved setup?", ""),
                            ("Smaller area, same pixel size (crop or scan region)", "crop"),
                            ("Same field, other pixel count (rescan or resize)", "resize"),
                            ("Cropped, then resized", "crop_resize")):
            self.history.addItem(text, value)
        layout.addWidget(self.history)
        self.crop = field("Crop width × height before resizing")
        layout.addWidget(self.crop)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.edit_button = action("Edit…", self.edit)
        self.copy_button = action("Duplicate…", self.duplicate)
        self.archive_button = action("Archive", self.archive)
        for button in (self.edit_button, self.copy_button, self.archive_button):
            row.addWidget(button)
        self.library = QPushButton("Library", objectName="action")
        menu = QMenu(self.library)
        self.fill_menu(menu)
        self.library.setMenu(menu)
        row.addWidget(self.library)
        row.addStretch()
        self.apply_button = QPushButton("Apply", objectName="export")
        fix(self.apply_button, 104)
        self.apply_button.clicked.connect(self.apply)
        row.addWidget(self.apply_button)
        for button in (self.edit_button, self.copy_button, self.archive_button, self.library):
            button.setAutoDefault(False)
        self.tree.currentItemChanged.connect(self.select_record)
        self.tree.itemDoubleClicked.connect(self.activate)
        self.history.currentIndexChanged.connect(self.update_choice)
        self.search.textChanged.connect(lambda _: self.reload())
        self.archived.toggled.connect(lambda _: self.reload())
        preferred = selected or (parent.calibration.profile if microscope else None)
        self.reload(preferred)

    def fill_menu(self, menu):
        menu.addAction("Import…").triggered.connect(self.import_file)
        self.export_one = menu.addAction("Export selected…")
        self.export_one.triggered.connect(lambda: self.export_file([self.item]))
        menu.addAction("Export all…").triggered.connect(
            lambda: self.export_file(getattr(self.window.settings, self.kind)))
        menu.addAction("Open folder").triggered.connect(self.open_folder)
        menu.addSeparator()
        self.archived = menu.addAction("Show archived only")
        self.archived.setCheckable(True)

    def leaf(self, parent, item, grouped=False):
        if self.microscope:
            # Add identifying facts that a custom name leaves out.
            facts = (lens(item.objective), f"zoom {item.zoom:g}" if item.zoom else "",
                     pixels(item.reference_size, tight=True))
            name = " · ".join([item.name, *(x for x in facts if x and x not in item.name)])
            if grouped and item.instrument:
                name = name.removeprefix(item.instrument + " · ")
            side = f"{format_length(item.spacing.x)} µm/px"
        else:
            name = item.name
            side = f"{format_length(item.length)} {item.unit}" if item.length is not None else "Auto length"
        row = QTreeWidgetItem(parent, [name, side])
        row.setData(0, Qt.UserRole, item.profile_id)
        row.setForeground(1, QColor("#a2aebb"))
        self.rows.append((item, row))

    def group(self, parent, title):
        row = QTreeWidgetItem(parent, [title])
        row.setFlags(Qt.ItemIsEnabled)  # Groups expand but cannot be applied
        font = row.font(0)
        font.setBold(True)
        row.setFont(0, font)
        return row

    def reload(self, preferred=None):
        """Rebuild the tree and keep the current record selected where possible."""
        settings, query = self.window.settings, self.search.text().casefold().strip()
        preferred = preferred or self.item
        self.tree.blockSignals(True)
        self.tree.clear()
        self.rows = []
        self.items = []
        for item in getattr(settings, self.kind):
            if (item.profile_id in settings.archived) != self.archived.isChecked():
                continue
            terms = [item.name]
            if self.microscope:
                terms += [item.facility, item.instrument, item.objective, item.configuration,
                          item.source, item.notes]
            if query in " ".join(terms).casefold():
                self.items.append(item)
        fitting = []
        if self.microscope:
            # Numeric order puts 4x before 10x within one microscope.
            self.items.sort(key=lambda p: (p.facility.casefold(), p.instrument.casefold(),
                                           -p.spacing.x, p.name.casefold()))
            matches = self.window.matches
            fitting = [p for p in self.items if p in matches.exact + matches.possible]
            if fitting:
                top = self.group(self.tree, "Fits this image")
                for item in fitting:
                    self.leaf(top, item)
            places, scopes = {}, {}
            for item in self.items:
                place = item.facility.casefold()
                scope = place, item.instrument.casefold()
                if place not in places:
                    places[place] = self.group(self.tree, item.facility or "No facility")
                if scope not in scopes:
                    scopes[scope] = self.group(places[place], item.instrument or "Unknown microscope")
                self.leaf(scopes[scope], item, grouped=True)
        else:
            self.items.sort(key=lambda p: p.name.casefold())
            for item in self.items:
                self.leaf(self.tree, item)
        self.tree.expandAll()
        self.tree.blockSignals(False)
        # Never preselect an unrelated profile. A search result or a fit is deliberate.
        key = preferred.profile_id if preferred else ""
        row = next((r for p, r in self.rows if p.profile_id == key), None)
        if row is None and self.rows and (query or not self.microscope or len(fitting) == 1):
            row = self.rows[0][1]
        self.tree.setCurrentItem(row)
        self.select_record()

    def select(self, item):
        self.tree.setCurrentItem(next(r for p, r in self.rows if p.profile_id == item.profile_id))

    def select_record(self, *_):
        # A crop or resize answer refers to one record and one image only.
        row = self.tree.currentItem()
        key = row.data(0, Qt.UserRole) if row else None
        self.item = next((p for p in self.items if p.profile_id == key), None)
        # The file itself can show that it is the same field at another pixel count.
        known = self.microscope and self.item and rescanned(self.item, self.window.image.info)
        self.history.setCurrentIndex(self.history.findData("resize" if known else ""))
        self.crop.clear()
        self.update_choice()

    def resized(self):
        info = self.window.image.info
        return bool(self.microscope and self.item and self.item.reference_size
                    and self.item.reference_size != (info.width, info.height))

    def show_facts(self, title, rows):
        """Lay out labelled values, two per line unless a value needs the full width."""
        self.title.setText(title)
        while self.facts.count():
            widget = self.facts.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.values = {}
        line = column = 0
        for name, value, wide in rows:
            if wide and column:
                line, column = line + 1, 0
            label, text = QLabel(name, objectName="muted"), QLabel(str(value or "—"))
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            self.facts.addWidget(label, line, column, Qt.AlignTop)
            self.facts.addWidget(text, line, column + 1, 1, 3 if wide else 1, Qt.AlignTop)
            self.values[name] = text
            column = 0 if wide or column else 2
            line += column == 0

    def update_choice(self):
        item, archived, resized = self.item, self.archived.isChecked(), self.resized()
        history = self.history.currentData()
        self.archive_button.setText("Restore" if archived else "Archive")
        for button in (self.edit_button, self.copy_button, self.archive_button):
            button.setEnabled(item is not None)
        self.export_one.setEnabled(item is not None)
        self.history.setVisible(resized)
        self.crop.setVisible(resized and history == "crop_resize")
        self.apply_button.setEnabled(bool(item and not archived and (history or not resized)))
        self.warning.hide()
        if item is None:
            self.show_facts(f"Choose one of your {self.kind}" if self.items else "No matching entries", [])
        elif self.microscope:
            info = self.window.image.info
            preset = self.window.settings.preset(item)
            field = ""
            if item.reference_size:
                y = item.spacing.y and f"{item.spacing.y * item.reference_size[1]:.5g}"
                field = f"{item.spacing.x * item.reference_size[0]:.5g} × {y or '?'} µm"
            self.show_facts(item.name, [
                ("Objective", item.objective, True),
                ("Image size", item.reference_size and f"{pixels(item.reference_size)} px", False),
                ("Pixel size", size_text(item.spacing), False),
                ("Field", field, False),
                ("Zoom", item.zoom and f"{item.zoom:g}×", False),
                ("Preset", preset and preset_text(preset).removeprefix("Preset · "), True),
                ("Source", " · ".join(filter(None, (item.source, item.configuration))), True)])
            differs = [] if resized else contradictions(item, info)
            if resized:
                self.warning.setText(f"This image is {info.width} × {info.height} px.")
            elif differs:
                self.warning.setText("Does not match this file. Different " + ", ".join(differs) + ".")
            self.warning.setVisible(bool(resized or differs))
        else:
            style = item.style
            length = f"{format_length(item.length)} {item.unit}" if item.length is not None else "Auto"
            self.show_facts(item.name, [
                ("Length", length, False),
                ("Position", style.corner.replace("-", " ").capitalize(), False),
                ("Thickness", f"{style.thickness:.4g} {style.sizing}", False),
                ("Label", f"{style.font_size:.4g} {style.sizing}, {style.label_side} bar" if style.label else "Off", False)])

    def activate(self, *_):
        if self.apply_button.isEnabled():
            self.apply()

    def edit(self):
        if RecordDialog(self.window, self.microscope, self.item).exec():
            self.reload()

    def duplicate(self):
        copy = replace(self.item, profile_id=str(uuid4()), name=self.item.name + " copy")
        if RecordDialog(self.window, self.microscope, copy).exec():
            self.reload(copy)

    def archive(self):
        if self.window.save_settings(self.window.settings.toggle_archive(self.item)):
            self.window.library_changed()
            self.item = None
            self.reload()

    def apply(self):
        if self.microscope:
            history = self.history.currentData() if self.resized() else "unchanged"
            try:
                crop = None
                if history == "crop_resize":
                    size = self.crop.text().lower().replace("×", "x")
                    crop = tuple(int(n) for n in size.split("x"))
                candidate = self.item.for_image(self.window.image.info, history=history, crop_size=crop)
            except ValueError as error:
                QMessageBox.warning(self, "Check image history", str(error))
                return
            self.window.use_profile(self.item, candidate)
        else:
            self.window.editor.apply_preset(self.item)
        self.accept()

    def open_folder(self):
        folder = library_path(self.window.settings_path).parent
        folder.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.information(self, "Library folder", str(folder))

    def export_file(self, records):
        path, _ = QFileDialog.getSaveFileName(self, "Export library", self.kind + ".json", "JSON (*.json)")
        if not path:
            return
        try:
            target = Path(path)
            if target.parent.resolve().is_relative_to(self.window.image.info.path.parent):
                raise ValueError("Choose a location outside the source image folder.")
            raw = encode(self.window.settings.selection(records), portable=True)
            with target.open("xb") as stream:
                stream.write(raw)
        except FileExistsError:
            QMessageBox.warning(self, "Library export failed", "That file exists. Choose a new name.")
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Library export failed", str(error))

    def import_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import library", "", "JSON (*.json)")
        if not path:
            return
        current = self.window.settings
        try:
            merged = current.merge(decode(Path(path).read_bytes()))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Library import failed", str(error))
            return
        if self.window.save_settings(merged):
            self.window.library_changed()
            self.reload()
            profiles = len(merged.profiles) - len(current.profiles)
            presets = len(merged.presets) - len(current.presets)
            self.search.setPlaceholderText(f"Imported {profiles} profiles and {presets} presets. Search…")
