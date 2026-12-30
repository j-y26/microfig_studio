"""Create, browse, organize and share microscope profiles and scale bar presets."""

from collections import Counter
from dataclasses import replace
from datetime import date
from html import escape
from math import prod
from pathlib import Path
import re
from uuid import uuid4

from PySide6.QtCore import Qt, QSignalBlocker, QSize, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QCompleter, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit, QMenu, QMessageBox,
    QPushButton, QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..calibration import CalibrationProfile, Spacing, convert_length
from ..image_io import load_image
from ..naming import clean
from ..matching import (
    CALCULATED, IMMERSIONS, close, contradictions, evidence_for, fingerprint, lens, lens_label, rescanned, split_lens,
    suggest_lens,
)
from ..online import INDEX, Source, parse_index
from ..profiles import Preset, Settings, decode_import, encode_export, library_path, read_import
from ..rendering import LENGTHS, format_length
from .editor import field, number
from .preset_editor import PresetDialog, current_preset
from .profile_card import ElidedLabel, preset_text
from .theme import drop_down, fix, px, stylesheet

NEW = "new"  # Preset choice that saves the current look together with the profile
ALL, FITS = ("all",), ("fits",)  # Groups besides ("place", collection) and ("place", collection, microscope)
SORT = Qt.UserRole + 1


def action(text, slot):
    button = QPushButton(text, objectName="action")
    button.clicked.connect(slot)
    return button


def pixels(size, tight=False):
    """Write image dimensions, without spaces inside names."""
    return ("×" if tight else " × ").join(map(str, size)) if size else ""


def parse_dimensions(text):
    """Read 2048 × 1024, or nothing."""
    if not text.strip():
        return None
    match = re.fullmatch(r"\s*(\d+)\s*[x×*,]\s*(\d+)\s*", text, re.I)
    if not match or not (int(match[1]) and int(match[2])):
        raise ValueError("Write the image size as width × height, such as 2048 × 2048.")
    return int(match[1]), int(match[2])


class Pick(QComboBox):
    """Choose a value already in use, or type a new one. Typing narrows the list."""

    def __init__(self, hint, values, key=str.casefold):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.NoInsert)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.addItems(sorted({v for v in values if v}, key=key))
        self.setCurrentIndex(-1)
        self.lineEdit().setPlaceholderText(hint)
        finder = self.completer()
        finder.setCompletionMode(QCompleter.PopupCompletion)
        finder.setFilterMode(Qt.MatchContains)
        finder.setCaseSensitivity(Qt.CaseInsensitive)
        finder.popup().setStyleSheet(stylesheet())  # A separate window, so it inherits nothing
        self.lineEdit().textChanged.connect(self.show_all)

    def show_all(self, text):
        self.lineEdit().setToolTip(text)

    def value(self):
        """The text, in the spelling already in use, so one group is not spelled two ways."""
        text = self.currentText().strip()
        if not text or self.findText(text, Qt.MatchFixedString | Qt.MatchCaseSensitive) >= 0:
            return text
        index = self.findText(text, Qt.MatchFixedString)
        return self.itemText(index) if index >= 0 else text

    def wheelEvent(self, event):
        event.ignore()  # Scrolling past must not change the value


def size_text(spacing):
    """Pixel size with Y only when it differs or is unknown."""
    text = format_length(spacing.x)
    if spacing.anisotropic:
        text += f" × {format_length(spacing.y)}"
    return text + (" µm/px" if spacing.y else " µm/px in X, Y unknown")


def same_look(a, b):
    """Compare what two presets draw. The controls round sizes to four decimals."""
    def rounded(style):
        return replace(style, **{key: round(getattr(style, key), 4) for key in LENGTHS})
    return (a.length, a.unit, rounded(a.style)) == (b.length, b.unit, rounded(b.style))


class RecordDialog(QDialog):
    """Save the look on screen as a preset, or describe a setup and edit it later.

    A new profile describes the open image, another TIFF given as info, or with
    typed=True whatever the user enters. With base it starts from another profile,
    and the pixel size follows a change of image size or zoom until one is typed.
    """

    def __init__(self, parent, microscope, existing=None, *, info=None, typed=False, place=("", ""),
                 base=None):
        super().__init__(parent)
        self.setWindowTitle("Microscope profile" if microscope else "Scale bar preset")
        self.setMinimumWidth(px(500))
        self.window = parent
        self.existing = existing
        self.microscope = microscope
        self.base, self.follows, self.calculated = base, False, False
        self.known, self.origin = None, ""  # Exact pixel size and its source
        self.from_image = microscope and not (existing or info or typed or base)
        self.info = info or (parent.image.info if self.from_image else None)
        self.place = place
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        form = QFormLayout()
        form.setVerticalSpacing(10)
        layout.addLayout(form)
        self.key = existing.profile_id if existing else str(uuid4())
        self.name = field("" if microscope else "Such as White 20 µm")
        self.current = QCheckBox("Replace pixel size with the open image's")
        self.fields, self.picks = {}, {}
        if microscope:
            self.add_setup(form, layout)
        else:
            form.addRow("Name", self.name)
        self.summary = QLabel(objectName="muted")
        self.summary.setTextFormat(Qt.PlainText)
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.warning = QLabel(objectName="warning")
        self.warning.setTextFormat(Qt.PlainText)
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.current.toggled.connect(self.describe)
        self.calculate() if self.follows else self.describe()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.store)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def add_setup(self, form, layout):
        """Ask for the few fields that identify a setup. Everything else is optional."""
        window, existing = self.window, self.existing
        settings = window.settings
        values = {"source": "Calibrated manually"}
        if self.info:
            meta = self.info.acquisition
            values.update(instrument=meta.instrument or meta.device, objective=" ".join(filter(None, suggest_lens(self.info))),
                          zoom=meta.zoom, configuration=f"Binning {meta.binning}" if meta.binning else "")
            if not self.from_image and meta.spacing:
                values["source"] = meta.source
        if self.from_image and window.calibration.candidate:
            values["source"] = window.calibration.candidate.source
        # A collection used by every saved profile is almost certainly this one too.
        used = {p.collection for p in settings.profiles}
        values["collection"] = self.place[0] or (used.pop() if len(used) == 1 else "")
        values["instrument"] = values.get("instrument") or self.place[1]
        base = existing or self.base or (window.calibration.profile if self.from_image else None)
        if base:
            values.update(vars(base))
        self.original = base
        if self.base and self.info:
            # What the file or the user says about this image comes before the profile it starts from.
            self.known, self.origin = self.info.acquisition.spacing, self.info.acquisition.source
            if self.is_open() and window.workspace.current.accepted_spacing:
                used = window.calibration.candidate
                self.known = window.workspace.current.accepted_spacing
                self.origin = used.source if used else "Calibrated manually"
            values.update(source=self.origin or "Calibrated manually", verified_on=None)
        extra = QWidget()
        more = QFormLayout(extra)
        more.setContentsMargins(0, 0, 0, 0)
        more.setVerticalSpacing(10)
        for key, title, hint in (
                ("collection", "Collection", "Optional, such as a lab or imaging center"),
                ("instrument", "Microscope", "Such as Stellaris 8"),
                ("short_name", "Short name", "Optional, for profile names"), ("objective", "Objective", "Such as 40x"),
                ("zoom", "Scan zoom", "Optional"),
                ("configuration", "Setup", "Binning, adapter, scan mode"),
                ("source", "Size source", "How the pixel size was verified"),
                ("verified_on", "Verified on", "YYYY-MM-DD"), ("notes", "Notes", "Optional")):
            if key in ("collection", "instrument"):
                widget = self.picks[key] = Pick(hint, (getattr(p, key) for p in settings.profiles))
                edit = widget.lineEdit()
            elif key == "objective":
                self.add_objective(form, hint, values.get(key) or "")
                continue
            else:
                widget = edit = field(hint)
            if values.get(key) is not None:
                edit.setText(str(values[key]))
                edit.setCursorPosition(0)
            self.fields[key] = edit
            (form if key in ("collection", "instrument", "short_name", "zoom") else more).addRow(title, widget)
        self.size = field("In µm/px, such as 0.1625")
        used = {p.reference_size for p in settings.profiles if p.reference_size} | {(n, n) for n in (512, 1024, 2048)}
        self.sizes = Pick("Optional, such as 2048 × 2048", map(pixels, used),
                          key=lambda text: (prod(parse_dimensions(text)), text))
        self.dimensions = self.sizes.lineEdit()
        self.shown = ""  # Text of the exact pixel size in self.known
        if not self.from_image:
            if not self.base:
                self.known = existing.spacing if existing else self.info and self.info.acquisition.spacing
                self.origin = existing.source if existing else self.info.acquisition.source if self.info else ""
            if self.known:
                self.shown = size_text(self.known).split(" µm")[0]
                self.size.setText(self.shown)
            form.addRow("Pixel size", self.size)
            self.size.textChanged.connect(self.size_changed)
            if existing and existing.fingerprint is None or not (existing or self.info):
                if base and base.reference_size:
                    self.dimensions.setText(pixels(base.reference_size))
                form.addRow("Image size", self.sizes)
                self.dimensions.textChanged.connect(self.describe)
            if self.base and not self.known:
                for edit in (self.dimensions, self.fields["zoom"]):
                    edit.textChanged.connect(self.calculate)
                self.follows = True
        self.preset = QComboBox()
        self.preset.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.preset.addItem("New from current scale bar", NEW)
        self.preset.addItem("None", "")
        linked = settings.preset(base) if base else None
        for item in sorted(settings.presets, key=lambda p: p.name.casefold()):
            self.preset.addItem(preset_text(item).removeprefix("Preset · "), item.profile_id)
        self.preset.setCurrentIndex(self.preset.findData(linked.profile_id if linked else ""))
        self.picked = bool(existing or linked)  # Otherwise the suggestion follows the fields until the user picks one
        self.preset.currentIndexChanged.connect(lambda _: setattr(self, "picked", True))
        for signal in (self.fields["instrument"].textChanged, self.fields["objective"].textChanged,
                       self.immersion.currentIndexChanged):
            signal.connect(self.suggest_preset)
        self.suggest_preset()
        self.preset.setToolTip("Applied together with this profile")
        form.addRow("Scale bar preset", self.preset)
        self.fields["short_name"].setToolTip("Used for every profile of this microscope in this collection")
        for key in ("collection", "instrument"):
            self.fields[key].textChanged.connect(self.follow_short_name)
        self.follow_short_name()
        self.name.setToolTip("Follows the fields above until you type a name. Clear it to return to the default.")
        form.addRow("Name", self.name)
        self.named = False  # Whether the user typed a name
        if existing and existing.name:
            self.name.setText(existing.name)
            self.name.setCursorPosition(0)
            self.named = True
        self.follow_name()
        self.name.textChanged.connect(self.name_changed)
        self.name.editingFinished.connect(self.follow_name)
        for edit in (*(self.fields[k] for k in ("collection", "instrument", "short_name", "objective", "zoom")),
                     self.dimensions):
            edit.textChanged.connect(self.follow_name)
        self.immersion.currentIndexChanged.connect(self.follow_name)
        self.current.toggled.connect(self.follow_name)
        if existing and window.image is not None:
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

    def follow_short_name(self, *_):
        """Show the short name in use for the chosen microscope, until the user types one."""
        edit = self.fields["short_name"]
        if not edit.isModified():
            edit.setText(self.window.settings.short_name(
                self.fields["collection"].text(), self.fields["instrument"].text()) or "")

    def default_name(self):
        """What the profile is called without a name of its own."""
        try:
            zoom = self.zoom()
        except ValueError:
            zoom = None
        try:
            if self.from_image or self.current.isChecked():
                info = self.window.image.info
                size = info.width, info.height
            elif self.existing and self.existing.fingerprint:
                size = self.existing.reference_size
            else:
                size = self.image_size()
        except ValueError:
            size = None  # Not finished yet
        values = {k: self.fields[k].text().strip() for k in ("collection", "instrument", "short_name")}
        return self.window.settings.title(CalibrationProfile(
            "", "", Spacing(1, 1), "Draft", size, objective=self.objective(), zoom=zoom, profile_id=self.key, **values))

    def follow_name(self, *_):
        """Keep the default name up to date while the user has not typed one."""
        default = self.default_name()
        self.name.setPlaceholderText(default)
        if not self.named:
            self.name.setText(default)
            self.name.setCursorPosition(0)
            self.named = False

    def name_changed(self, text):
        self.named = text.strip() not in ("", self.default_name())

    def suggest_preset(self, *_):
        """Reuse a preset: the one that looks like the bar on screen, or the usual one for this setup."""
        if self.picked:
            return
        settings = self.window.settings
        found = None
        if self.from_image:
            try:
                shown = current_preset(self.window.editor, "")
                found = next((p for p in settings.presets if same_look(p, shown)), None)
            except ValueError:
                pass  # The length on screen is not a number yet
        found = found or settings.usual_preset(self.fields["instrument"].text(), self.objective())
        with QSignalBlocker(self.preset):
            self.preset.setCurrentIndex(self.preset.findData(
                found.profile_id if found else NEW if self.from_image else ""))

    def add_objective(self, form, hint, text):
        """Ask for magnification and immersion side by side, with the file's own name below."""
        known = {lens(p.objective) for p in self.window.settings.profiles}
        powers = {p for p in known if re.fullmatch(r"[\d.]+x", p)} | {"4x", "10x", "20x", "40x", "63x", "100x"}
        power = Pick(hint, powers, key=lambda p: float(p[:-1]))
        self.fields["objective"] = power.lineEdit()
        self.immersion = QComboBox()
        self.immersion.addItem("Immersion", "")
        for medium in IMMERSIONS:
            self.immersion.addItem(medium, medium)
        self.opened = split_lens(text)
        power.lineEdit().setText(self.opened[0])
        self.immersion.setCurrentIndex(self.immersion.findData(self.opened[1]))
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(power, 1)
        row.addWidget(self.immersion)
        form.addRow("Objective", row)
        evidence = fingerprint(self.info) if self.info else self.existing and self.existing.fingerprint
        name = evidence.objective if evidence else ""
        self.recorded = ElidedLabel("muted")
        self.recorded.full = f"File says: {name}"
        if name.replace("×", "x") != lens(name):  # A bare magnification adds nothing
            form.addRow("", self.recorded)

    def objective(self):
        """Such as 40x Oil. An older, longer text stays until the row is changed."""
        text, chosen = self.fields["objective"].text().strip(), self.immersion.currentData()
        if self.existing and (text, chosen) == self.opened:
            return self.existing.objective
        power, medium = split_lens(text)
        return " ".join(filter(None, (power, medium or chosen)))

    def size_changed(self, text):
        """A typed size no longer comes from the file."""
        source = self.fields["source"]
        if (self.info or self.base or self.origin.startswith(CALCULATED)) and self.known and not source.isModified():
            source.setText(self.origin if text == self.shown else "Calibrated manually")
        self.describe()

    def calculate(self, *_):
        """Follow the image size and zoom, assuming the same field, until the user types a pixel size."""
        if self.size.isModified():
            return
        try:
            size, zoom = self.image_size(), self.zoom()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        base = self.base
        self.known = base.at(size, zoom)
        if self.info and rescanned(base, self.info) and zoom == base.zoom:
            self.known = base.for_image(self.info, history="resize").spacing  # Known even for another shape
        same = (size, zoom) == (base.reference_size, base.zoom)
        self.calculated = bool(self.known) and not same
        self.origin = base.source if same else "Calibrated manually"
        if self.calculated:
            self.origin = f"{CALCULATED} " + ", ".join(filter(None, (
                pixels(base.reference_size), zoom != base.zoom and f"zoom {base.zoom:g}")))
        self.shown = size_text(self.known).split(" µm")[0] if self.known else ""
        for key, text in (("source", self.origin), ("verified_on", str(base.verified_on or "") if same else "")):
            if not self.fields[key].isModified():
                self.fields[key].setText(text)
        self.size.setText(self.shown)
        self.describe()

    def is_open(self):
        return self.info is not None and self.window.image is not None and self.info is self.window.image.info

    def image_size(self):
        return (self.info.width, self.info.height) if self.info else parse_dimensions(self.dimensions.text())

    def zoom(self):
        text = self.fields["zoom"].text().strip()
        return number(text, "scan zoom") if text else None

    def measure(self):
        """Return pixel size, image size and file evidence as currently chosen."""
        if self.from_image or self.current.isChecked():
            info = self.window.image.info
            spacing = self.window.workspace.current.accepted_spacing
            if spacing is None:
                raise ValueError("Apply calibration before saving this image's pixel size.")
            return spacing, (info.width, info.height), fingerprint(info)
        text = self.size.text().strip()
        spacing = self.known if text == self.shown else None
        if spacing is None:
            if not text:
                raise ValueError("Enter the verified pixel size in µm/px.")
            values = [number(part, "pixel size") for part in re.split("[x×]", text, flags=re.I)]
            if len(values) > 2:
                raise ValueError("Enter one pixel size, or X × Y.")
            spacing = Spacing(values[0], values[-1])
        if self.info:
            return spacing, (self.info.width, self.info.height), fingerprint(self.info)
        if self.existing and self.existing.fingerprint:
            return spacing, self.existing.reference_size, self.existing.fingerprint
        size = self.image_size()
        return spacing, size, self.base and evidence_for(self.base, size, self.zoom(), spacing)

    def describe(self, *_):
        warning = self.info.acquisition.warning if self.info else ""
        if self.calculated and self.size.text() == self.shown and not self.current.isChecked():
            warning = (warning + " " if warning else "") + (
                "Calculated pixel size. Verify that the field of view and acquisition settings "
                "support this calculation before saving.")
        self.warning.setText(warning)
        self.warning.setVisible(bool(warning))
        if not self.microscope:
            self.summary.setText("Saves the current look, and the bar length if you typed one.")
            return
        self.size.setEnabled(not self.current.isChecked())
        self.sizes.setEnabled(not self.current.isChecked())
        try:
            spacing, reference, evidence = self.measure()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        size = f"{pixels(reference)} px" if reference else "any image size"
        self.summary.setText(f"{size_text(spacing)}   ·   {size}")
        if evidence is None:
            self.summary.setText(self.summary.text() + "\nChoose this profile by hand. Only a profile made from an "
                                 "image can recognise later images.")
        sampling = evidence and evidence.sampling
        if sampling and not close(sampling, spacing):
            # A wrong profile would apply itself to every matching image.
            self.warning.setText((warning + " " if warning else "") +
                                 f"The file suggests {sampling.x:.4g} µm/px. Check the pixel size before saving.")
            self.warning.show()

    def store(self):
        window, settings = self.window, self.window.settings
        try:
            name = self.name.text().strip()
            if self.microscope:
                self.name_changed(name)
                name = name if self.named else ""
                values = {k: edit.text().strip() for k, edit in self.fields.items()}
                values.update({k: pick.value() for k, pick in self.picks.items()}, objective=self.objective())
                values["zoom"] = self.zoom()
                when = values["verified_on"]
                values["verified_on"] = date.fromisoformat(when) if when else None
                values["source"] = values["source"] or "Calibrated manually"
                spacing, reference, evidence = self.measure()
                if self.current.isChecked() and not self.fields["source"].isModified():
                    candidate = window.calibration.candidate
                    values["source"] = candidate.source if candidate else "Calibrated manually"
                preset_id = self.preset.currentData()
                if preset_id == NEW:
                    # One look suits every scan size, so its name leaves the size out.
                    look = " · ".join(filter(None, (
                        values["short_name"] or values["instrument"], lens_label(values["objective"])))) or "Scale bar"
                    preset = settings.unique(current_preset(window.editor, look))
                    settings, preset_id = settings.put(preset), preset.profile_id
                item = CalibrationProfile(name=name, spacing=spacing, reference_size=reference,
                                          fingerprint=evidence, preset_id=preset_id,
                                          profile_id=self.key, **values)
                # A date verifies the measurement and its setup, independent of naming and appearance.
                original = self.original
                keys = ("spacing", "reference_size", "fingerprint", "instrument", "objective",
                        "zoom", "configuration", "source")
                if (original and item.verified_on and item.verified_on == original.verified_on
                        and not self.fields["verified_on"].isModified()
                        and any(getattr(original, k) != getattr(item, k) for k in keys)):
                    item = replace(item, verified_on=None)
            else:
                if not name:
                    raise ValueError("Enter a name.")
                item = current_preset(window.editor, name, self.key)
            settings = settings.put(item)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot save", str(error))
            return
        if window.save_settings(settings):
            if self.microscope:
                window.profile_saved(item, new=self.from_image or self.is_open())
            self.item = item
            self.accept()


class MoveDialog(QDialog):
    """Choose where profiles belong. New names create a new group."""

    def __init__(self, parent, profiles, settings):
        super().__init__(parent)
        self.setWindowTitle("Move profiles")
        self.setMinimumWidth(px(420))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        count = len(profiles)
        layout.addWidget(QLabel(f"Move {count} profiles to" if count > 1 else "Move this profile to"))
        form = QFormLayout()
        form.setVerticalSpacing(10)
        layout.addLayout(form)
        places = {p.collection for p in profiles}
        self.collections = Pick("No collection", (p.collection for p in settings.profiles))
        self.collection = self.collections.lineEdit()
        self.collection.setText(places.pop() if len(places) == 1 else "")
        self.instruments = Pick("Keep the current microscope", (p.instrument for p in settings.profiles))
        self.instrument = self.instruments.lineEdit()
        form.addRow("Collection", self.collections)
        form.addRow("Microscope", self.instruments)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        buttons.addButton("Move", QDialogButtonBox.AcceptRole).setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def place(self):
        result = {"collection": self.collections.value()}
        if self.instruments.value():
            result["instrument"] = self.instruments.value()
        return result


def import_facts(library, item, more):
    """Use the same field labels for both sides of a comparison, including missing values."""
    if isinstance(item, Preset):
        length = f"{format_length(item.length)} {item.unit}" if item.length else "Auto"
        return {"Preset": item.name, "Length": length,
                **{key.replace("_", " ").capitalize(): value for key, value in vars(item.style).items()}}

    x, y = item.spacing.x, item.spacing.y
    size = item.reference_size
    preset = library.preset(item)
    facts = {"Profile": library.title(item), "Collection": item.collection, "Microscope": item.instrument,
             "Objective": item.objective, "Scan zoom": item.zoom, "Image size": pixels(size) or "Any",
             "Pixel size X": f"{format_length(x)} µm/px",
             "Pixel size Y": f"{format_length(y)} µm/px" if y else "Unknown",
             "Field width": f"{size[0] * x:.10g} µm" if size else "",
             "Field height": f"{size[1] * y:.10g} µm" if size and y else "Unknown",
             "Size source": item.source, "Verified on": item.verified_on,
             "Preset": preset.name if preset else "None",
             "Length": (f"{format_length(preset.length)} {preset.unit}" if preset.length else "Auto") if preset else ""}
    if more:
        facts.update({"Short name": item.short_name, "Setup": item.configuration, "Notes": item.notes})
        evidence = item.fingerprint
        if evidence:
            for key in ("instrument", "device", "objective", "binning", "zoom"):
                facts[f"File {key}"] = getattr(evidence, key)
            facts["File size (px)"] = pixels(evidence.size)
            facts["File sampling"] = size_text(evidence.sampling) if evidence.sampling else ""
    return facts


class ImportDialog(QDialog):
    """Show what a library file would change. Nothing is saved before Import."""

    CHOICES = ("Keep mine", "mine"), ("Use imported", "theirs"), ("Keep both", "both")

    def __init__(self, parent, settings, other, title):
        super().__init__(parent)
        self.settings, self.other = settings, other
        self.setWindowTitle(f"Import “{title}”")
        room = self.screen().availableSize()
        self.resize(min(px(1080), room.width()), min(px(720), room.height()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Profiles and presets", "Decision"])
        self.tree.setIndentation(px(14))
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.resizeSection(1, px(154))
        panes = QHBoxLayout()
        layout.addLayout(panes, 1)
        panes.addWidget(self.tree, 5)
        preview = QVBoxLayout()
        panes.addLayout(preview, 6)
        self.details = QTextBrowser()
        self.details.setAccessibleName("Import preview")
        preview.addWidget(self.details)
        self.more = QPushButton("More details ▸", objectName="disclosure")
        self.more.setCheckable(True)
        self.more.setAutoDefault(False)
        self.more.toggled.connect(self.review)
        preview.addWidget(self.more)
        self.first = None
        self.selected = {}
        self.warning = QLabel("Imported calibration profiles may automatically apply to matching images.",
                              objectName="warning")
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.confirm = QCheckBox("I confirm the selected profiles are appropriate for my setup.")
        self.confirm.toggled.connect(self.enable_import)
        layout.addWidget(self.confirm)
        self.note = QLabel(objectName="muted")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = buttons.addButton("Import", QDialogButtonBox.AcceptRole)
        self.go.setObjectName("action")
        self.go.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.new, self.different = [], []
        linked = {p.preset_id for p in other.profiles}
        self.changes = settings.compare(other)
        # Profiles first. A new preset that belongs to a profile simply travels with it.
        order = sorted(self.changes, key=lambda c: isinstance(c.item, Preset))
        fresh = [c for c in order if c.status == "new" and c.item.profile_id not in linked]
        differs, same = ([c for c in order if c.status == s] for s in ("different", "same"))
        self.tree.setColumnHidden(1, not differs)
        if fresh:
            top = self.section(f"New ({len(fresh)})")
            top.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            for change in fresh:
                row = self.add(top, change)
                row.setFlags(row.flags() | Qt.ItemIsUserCheckable)
                row.setCheckState(0, Qt.Checked)
                self.new.append((change, row))
        if differs:
            top = self.section(f"Different from yours ({len(differs)})")
            for change in differs:
                row = self.add(top, change)
                choice = QComboBox()
                for text, value in self.CHOICES:
                    choice.addItem(text, value)
                choice.currentIndexChanged.connect(self.count)
                self.place(row, choice)
                self.different.append((change, choice))
            if len(differs) > 1:
                top.setFirstColumnSpanned(False)
                self.all = QComboBox()
                self.all.addItem("Set all…", "")
                for text, value in self.CHOICES:
                    self.all.addItem(text, value)
                self.all.activated.connect(self.set_all)
                self.place(top, self.all)
        if same:
            top = self.section(f"Already in your library ({len(same)})")
            for change in same:
                self.add(top, change)
            top.setExpanded(not (fresh or differs))
        self.tree.itemChanged.connect(self.count)
        if self.first:
            self.first.parent().setExpanded(True)
            self.tree.setCurrentItem(self.first)
        self.tree.currentItemChanged.connect(self.review)
        self.count()

    def section(self, title):
        row = QTreeWidgetItem(self.tree, [title])
        row.setFirstColumnSpanned(True)
        row.setToolTip(0, title)
        row.setFlags(Qt.ItemIsEnabled)
        font = row.font(0)
        font.setBold(True)
        row.setFont(0, font)
        row.setExpanded(True)
        return row

    def place(self, row, choice):
        """Give a menu inside the list the height it needs."""
        choice.setParent(self.tree)  # The style, and so the height, comes from the parent
        choice.ensurePolished()
        row.setSizeHint(1, QSize(0, choice.sizeHint().height() + px(12)))
        self.tree.setItemWidget(row, 1, choice)

    def add(self, parent, change):
        item = change.item
        name = f"Preset · {item.name}" if isinstance(item, Preset) else self.other.title(item)
        row = QTreeWidgetItem(parent, [name])
        row.setFirstColumnSpanned(change.status != "different")
        row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        row.setData(0, Qt.UserRole, change)
        row.setToolTip(0, escape(name))
        if self.first is None or (isinstance(self.first.data(0, Qt.UserRole).item, Preset)
                                  and isinstance(item, CalibrationProfile)):
            self.first = row
        return row

    def review(self, *_):
        row = self.tree.currentItem()
        change = row and row.data(0, Qt.UserRole)
        self.more.setVisible(bool(change and isinstance(change.item, CalibrationProfile)))
        self.more.setText("More details ▾" if self.more.isChecked() else "More details ▸")
        if not change:
            self.details.clear()
            return
        item = change.item
        more = self.more.isChecked()
        if change.status == "different" and isinstance(item, CalibrationProfile) and not more:
            if any(getattr(item, k) != getattr(change.mine, k) for k in ("notes", "configuration", "fingerprint")):
                self.more.setText("More details · differences ▸")
        incoming = import_facts(self.other, item, more)
        current = import_facts(self.settings, change.mine, more) if change.status == "different" else {}
        # Look up the actual result, including renamed copies and locally retained presets.
        if self.actions.get(item.profile_id) in ("add", "theirs", "both"):
            key = self.moved.get(item.profile_id, item.profile_id)
            saved = next(p for p in self.preview.profiles + self.preview.presets if p.profile_id == key)
            result = import_facts(self.preview, saved, more)
            for field in ("Profile", "Preset", "Length"):
                if result.get(field) != incoming.get(field):
                    incoming[f"{field} after import"] = result[field] or "None"

        # Escape every library value before adding markup, including notes from downloads.
        rows = ["<tr><th></th>" + ("<th>Current</th>" if current else "") + "<th>Imported</th></tr>"]
        for label in dict.fromkeys((*incoming, *current)):
            values = [incoming.get(label)]
            if current:
                values.insert(0, current.get(label))
            if all(v in (None, "") for v in values):
                continue
            color = "#f1be75" if current and values[0] != values[1] else "#e5eaf0"
            cells = "".join(f'<td style="color:{color}">{escape(str(v)) if v not in (None, "") else "—"}</td>'
                            for v in values)
            rows.append(f'<tr><td style="color:#a2aebb">{label}</td>{cells}</tr>')
        self.details.setHtml('<table width="100%" cellpadding="5">' + "".join(rows) + "</table>")

    def set_all(self, *_):
        value = self.all.currentData()
        if value:
            for _, choice in self.different:
                with QSignalBlocker(choice):
                    choice.setCurrentIndex(choice.findData(value))
            self.count()

    def choices(self):
        chosen = {c.item.profile_id: "add" if row.checkState(0) == Qt.Checked else "skip" for c, row in self.new}
        chosen.update({c.item.profile_id: choice.currentData() for c, choice in self.different})
        return chosen

    def count(self, *_):
        choices = self.choices()
        # Checking a whole section can emit multiple notifications for the same selection.
        if choices == getattr(self, "actions", None):
            return
        number = sum(act not in ("skip", "mine") for act in choices.values())
        self.go.setText(f"Import {number}" if number else "Import")
        self.actions = choices
        self.preview, self.moved = self.settings.plan_merge(self.other, choices)
        selected = {p.profile_id: choices[p.profile_id] for p in self.other.profiles
                    if choices.get(p.profile_id) in ("add", "theirs", "both")}
        if selected != self.selected:
            self.confirm.setChecked(False)
        self.selected = selected
        self.warning.setVisible(bool(selected))
        self.confirm.setVisible(bool(selected))
        self.enable_import()
        self.review()
        # Presets that are not listed because they arrive with their profiles.
        wanted = {p.preset_id for p in self.other.profiles if p.profile_id in selected}
        presets = sum(c.status == "new" and c.item.profile_id in wanted for c in self.changes)
        self.note.setText(
            "Everything in this file is already in your library." if not choices and self.changes else
            "This file holds no profiles or presets." if not choices else
            f"Includes {presets} linked scale bar preset{'s' * (presets != 1)}." if presets else "")
        self.note.setVisible(bool(self.note.text()))

    def enable_import(self):
        chosen = any(action in ("add", "theirs", "both") for action in self.actions.values())
        self.go.setEnabled(chosen and (not self.selected or self.confirm.isChecked()))

    def accept(self):
        if self.go.isEnabled():
            super().accept()

    def merged(self):
        return self.preview


class OnlineDialog(QDialog):
    """List the published collections and download the chosen ones for the import preview."""

    def __init__(self, parent, settings, source: Source):
        super().__init__(parent)
        self.known = {p.collection.casefold() for p in settings.profiles}
        self.library = None  # Downloaded records, once complete
        self.collections, self.waiting = {}, set()
        self.setWindowTitle("Profiles from MicroFig online")
        room = self.screen().availableSize()
        self.resize(min(px(720), room.width()), min(px(440), room.height()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Collection", "Microscopes", "Profiles", ""])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.NoSelection)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        for column, width in ((0, 210), (2, 80), (3, 130)):
            header.resizeSection(column, px(width))
        self.tree.itemChanged.connect(self.count)
        layout.addWidget(self.tree, 1)
        self.note = QLabel(objectName="muted")
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.retry = buttons.addButton("Try again", QDialogButtonBox.ActionRole)
        self.retry.clicked.connect(self.load)
        self.go = buttons.addButton("Continue", QDialogButtonBox.AcceptRole)
        self.go.setObjectName("action")
        self.go.setDefault(True)
        buttons.accepted.connect(self.download)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.source = source
        self.source.received.connect(self.receive)
        self.source.failed.connect(self.fail)
        self.finished.connect(lambda _: self.source.stop())
        self.load()

    def busy(self, text):
        self.note.setText(text)
        self.retry.hide()
        self.go.setEnabled(False)
        self.tree.setEnabled(False)

    def load(self):
        self.tree.clear()
        self.collections = {}
        self.busy("Looking for published collections…")
        self.source.get(INDEX)

    def receive(self, name, raw):
        try:
            if name == INDEX:
                self.show_list(parse_index(raw))
            elif name in self.waiting:
                self.parts[name] = decode_import(raw)
                self.waiting.discard(name)
                if not self.waiting:
                    self.finish_download()
        except ValueError as error:
            self.source.stop()
            self.fail(str(error) if name == INDEX else f"{name} could not be imported. {error}")

    def fail(self, text):
        self.waiting = set()
        self.note.setText(text)
        self.retry.show()
        self.go.setEnabled(False)

    def show_list(self, collections):
        self.tree.setEnabled(True)
        with QSignalBlocker(self.tree):
            for item in collections:
                known = item.name.casefold() in self.known
                row = QTreeWidgetItem(self.tree, [item.name, ", ".join(item.microscopes) or "—", str(item.profiles),
                                                  "In your library" if known else "New"])
                row.setFlags(Qt.ItemIsEnabled | Qt.ItemIsUserCheckable)
                row.setCheckState(0, Qt.Unchecked)
                for column in (0, 1):
                    row.setToolTip(column, row.text(column))
                row.setForeground(3, QColor("#a2aebb" if known else "#73e3cc"))
                self.collections[item.file] = row
        self.note.setText("Choose collections. The next window shows every change before anything is saved."
                          if collections else "No collections have been published yet.")
        self.count()

    def chosen(self):
        return [file for file, row in self.collections.items() if row.checkState(0) == Qt.Checked]

    def count(self, *_):
        self.go.setEnabled(bool(self.chosen()))

    def download(self):
        files = self.chosen()
        if not files or self.waiting:
            return
        self.parts, self.waiting = {}, set(files)
        self.busy("Downloading…")
        for file in files:
            self.source.get(file)

    def finish_download(self):
        library = Settings()
        for file in sorted(self.parts):
            library = library.merge(self.parts[file])
        self.library = library
        self.accept()


class Row(QTreeWidgetItem):
    """Sort by value, so 4x comes before 10x and 0.2 before 1.1."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        return self.data(column, SORT) < other.data(column, SORT)


class LibraryDialog(QDialog):
    """Collection → Microscope → Profile on the left, records in the middle, details on the right."""

    # Titles and widths. The name takes the remaining space, and the microscope fits its longest name.
    COLUMNS = {"profiles": (("Profile", 0), ("Microscope", 122), ("Zoom", 66),
                            ("Image size", 108), ("µm/px", 78)),
               "presets": (("Name", 0), ("Length", 90), ("Position", 120), ("Label", 80), ("Used by", 84))}

    def __init__(self, parent, microscope, selected=None):
        super().__init__(parent)
        self.window = parent
        self.item, self.items, self.rows = None, [], []
        self.group = ALL
        self.setWindowTitle("Profiles and presets")
        room = self.screen().availableSize()
        self.resize(min(px(1440), room.width()), min(px(680), room.height()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        top = QHBoxLayout()
        self.kinds = QButtonGroup(self)
        self.tabs = {}
        for value, title in ((True, "Profiles"), (False, "Scale bar presets")):
            tab = QPushButton(title, objectName="segment")
            tab.setCheckable(True)
            tab.setAutoDefault(False)
            tab.clicked.connect(lambda checked=False, v=value: self.show_kind(v))
            self.kinds.addButton(tab)
            self.tabs[value] = tab
            top.addWidget(tab)
        top.addSpacing(12)
        self.search = field("Search")
        self.search.textChanged.connect(self.searched)
        top.addWidget(self.search, 1)
        self.new = QPushButton("+ New ▾", objectName="action")
        self.new_menu = QMenu(self.new)
        drop_down(self.new, self.new_menu)
        self.library = QPushButton("Library ▾", objectName="action")
        menu = QMenu(self.library)
        self.fill_menu(menu)
        drop_down(self.library, menu)
        for button in (self.new, self.library):
            button.setAutoDefault(False)
            top.addWidget(button)
        layout.addLayout(top)

        body = QHBoxLayout()
        body.setSpacing(14)
        layout.addLayout(body, 1)
        self.side = QWidget()
        fix(self.side, 215)
        side = QVBoxLayout(self.side)
        side.setContentsMargins(0, 0, 0, 0)
        self.groups = QTreeWidget()
        self.groups.setColumnCount(2)
        self.groups.setHeaderHidden(True)
        self.groups.setIndentation(px(16))
        self.groups.header().setStretchLastSection(False)
        self.groups.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.groups.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.groups.currentItemChanged.connect(self.group_chosen)
        side.addWidget(self.groups, 1)
        self.rename_button = action("Rename…", self.rename)
        side.addWidget(self.rename_button)
        body.addWidget(self.side)

        middle = QVBoxLayout()
        body.addLayout(middle, 1)
        self.table = QTreeWidget()
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setTextElideMode(Qt.ElideMiddle)  # The end of a name holds the objective and image size
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.header().setSectionsMovable(False)
        self.dragged = self.fitting = False  # Whether the user chose the width of the microscope column
        self.table.header().sectionResized.connect(self.column_resized)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.itemSelectionChanged.connect(self.select_record)
        self.table.itemDoubleClicked.connect(self.activate)
        middle.addWidget(self.table, 1)
        self.empty = QWidget()
        blank = QVBoxLayout(self.empty)
        blank.addStretch()
        self.empty_text = QLabel(objectName="muted", alignment=Qt.AlignCenter)
        self.empty_text.setWordWrap(True)
        blank.addWidget(self.empty_text)
        self.empty_import = action("Import…", self.import_file)
        # Keep both entry points disconnected pending review of the Qt network runtime.
        self.empty_online = QPushButton("Get profiles online…", objectName="action")
        self.empty_online.setEnabled(False)
        self.empty_online.setToolTip("Online downloads are paused. Import a local profile file instead.")
        for button in (self.empty_import, self.empty_online):
            blank.addWidget(button, 0, Qt.AlignCenter)
        blank.addStretch()
        middle.addWidget(self.empty, 1)
        bulk = QHBoxLayout()
        self.count = QLabel(objectName="muted")
        bulk.addWidget(self.count, 1)
        self.move_button = action("Move to…", self.move_records)
        self.export_button = action("Export…", lambda: self.export_file(self.selected()))
        self.delete_button = action("Delete…", self.delete)
        for button in (self.move_button, self.export_button, self.delete_button):
            bulk.addWidget(button)
        middle.addLayout(bulk)

        self.panel = QFrame(objectName="card")
        fix(self.panel, 310)
        inside = QVBoxLayout(self.panel)
        inside.setContentsMargins(16, 14, 16, 14)
        inside.setSpacing(12)
        self.title = QLabel(objectName="heading")
        self.title.setTextFormat(Qt.PlainText)
        self.title.setWordWrap(True)
        inside.addWidget(self.title)
        self.facts = QGridLayout()
        self.facts.setHorizontalSpacing(14)
        self.facts.setVerticalSpacing(8)
        self.facts.setColumnStretch(1, 1)
        inside.addLayout(self.facts)
        inside.addStretch()
        self.warning = QLabel(objectName="warning")
        self.warning.setWordWrap(True)
        inside.addWidget(self.warning)
        self.history = QComboBox()
        self.history.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        for text, value in (("How does this image relate?", ""),
                            ("Smaller area, same pixel size (crop or scan region)", "crop"),
                            ("Same field, other pixel count (rescan or resize)", "resize"),
                            ("Cropped, then resized", "crop_resize")):
            self.history.addItem(text, value)
        self.history.view().setMinimumWidth(px(420))
        self.history.currentIndexChanged.connect(self.update_choice)
        inside.addWidget(self.history)
        self.crop = field("Crop width × height before resizing")
        inside.addWidget(self.crop)
        row = QHBoxLayout()
        self.edit_button = action("Edit…", self.edit)
        self.copy_button = action("Duplicate…", self.duplicate)
        row.addWidget(self.edit_button)
        row.addWidget(self.copy_button)
        inside.addLayout(row)
        self.linked_images = QCheckBox()
        self.linked_images.setChecked(True)
        self.linked_images.toggled.connect(self.update_apply_label)
        inside.addWidget(self.linked_images)
        self.apply_button = QPushButton("Apply to image", objectName="export")
        self.apply_button.clicked.connect(self.apply)
        inside.addWidget(self.apply_button)
        body.addWidget(self.panel)
        for button in (self.rename_button, self.empty_import, self.empty_online, self.move_button, self.export_button,
                       self.delete_button, self.edit_button, self.copy_button):
            button.setAutoDefault(False)
        QShortcut(QKeySequence.Delete, self.table, activated=self.delete, context=Qt.WidgetShortcut)
        self.show_kind(microscope, selected or (parent.calibration.profile if microscope else None))

    def fill_menu(self, menu):
        menu.addAction("Import…").triggered.connect(self.import_file)
        menu.addAction("Get profiles online…").setEnabled(False)
        menu.addSeparator()
        self.export_one = menu.addAction("Export selected…")
        self.export_one.triggered.connect(lambda: self.export_file(self.selected()))
        self.export_group = menu.addAction("Export this collection…")
        self.export_group.triggered.connect(self.export_open_group)
        self.export_all = menu.addAction("Export all…")
        self.export_all.triggered.connect(lambda: self.export_file(getattr(self.window.settings, self.kind)))
        menu.addSeparator()
        menu.addAction("Open folder").triggered.connect(self.open_folder)

    def show_kind(self, microscope, preferred=None):
        """Switch between profiles and presets."""
        self.microscope = microscope
        self.kind = "profiles" if microscope else "presets"
        self.tabs[microscope].setChecked(True)
        self.item = None
        self.new_menu.clear()
        if microscope:
            self.new_open = self.new_menu.addAction("From the open image…", lambda: self.create())
            self.new_open.setEnabled(self.window.image is not None)
            self.new_menu.addAction("From a TIFF…", self.create_from_file)
            self.new_menu.addAction("Enter by hand…", lambda: self.create(typed=True))
        else:
            self.new_menu.addAction("From the current scale bar…", lambda: self.create())
        self.side.setVisible(microscope)
        self.export_group.setVisible(microscope)
        self.move_button.setVisible(microscope)
        columns = self.COLUMNS[self.kind]
        self.fitting, self.dragged = True, False
        self.table.setSortingEnabled(False)
        self.table.clear()
        self.table.setColumnCount(len(columns))
        self.table.setHeaderLabels([title for title, _ in columns])
        header = self.table.header()
        header.setStretchLastSection(False)
        for column, (_, width) in enumerate(columns):
            header.setSectionResizeMode(column, QHeaderView.Interactive if width else QHeaderView.Stretch)
            if width:
                header.resizeSection(column, px(width))
        self.fitting = False
        # No arrow until a column is clicked: microscopes in order, low magnification first.
        header.setSortIndicator(-1, Qt.AscendingOrder)
        self.table.setSortingEnabled(True)
        with QSignalBlocker(self.search):
            self.search.clear()
        self.search.setPlaceholderText(f"Search {self.kind}")
        matches = self.window.matches
        self.group = FITS if microscope and not preferred and (matches.exact or matches.possible) else ALL
        self.reload(preferred)

    def in_group(self, item, group=None):
        kind, *place = group or self.group
        if kind == "fits":
            return item in self.window.matches.exact + self.window.matches.possible
        return tuple(place) == (item.collection.casefold(), item.instrument.casefold())[:len(place)]

    def found(self):
        """Everything that contains the search text, in natural order."""
        query, settings = self.search.text().casefold().strip(), self.window.settings
        result = []
        for item in getattr(settings, self.kind):
            terms = [item.name if not self.microscope else settings.title(item)]
            if self.microscope:
                terms += [item.collection, item.instrument, item.short_name, item.objective, item.configuration,
                          item.source, item.notes, format_length(item.spacing.x), pixels(item.reference_size, tight=True)]
            if query in " ".join(terms).casefold():
                result.append(item)
        if self.microscope:
            # Coarse to fine puts 4x before 10x within one microscope.
            return sorted(result, key=lambda p: (p.collection.casefold(), p.instrument.casefold(),
                                                 -p.spacing.x, settings.title(p).casefold()))
        return sorted(result, key=lambda p: p.name.casefold())

    def searched(self):
        if self.search.text().strip():
            self.group = ALL  # Search the whole library, not only the open group
        self.reload()

    def reload(self, preferred=None):
        """Rebuild the lists and keep the current record selected where possible."""
        preferred = preferred or self.item
        found = self.found()
        if self.microscope:
            self.show_groups(found)
        self.items = [p for p in found if not self.microscope or self.group == ALL or self.in_group(p)]
        with QSignalBlocker(self.table):
            self.table.clear()
            self.rows = [(item, self.add_row(item)) for item in self.items]
        self.fit_columns()
        everything = getattr(self.window.settings, self.kind)
        self.table.setVisible(bool(self.items))
        self.empty.setVisible(not self.items)
        self.empty_import.setVisible(not everything)
        self.empty_online.setVisible(not everything and self.microscope)
        self.empty_text.setText(
            "Nothing matches this search." if everything else
            "No profiles yet.\nImport a file, or save one from an image with +\u00a0New." if self.microscope else
            "No presets yet.\nImport a file, or save the current scale bar with + New.")
        self.export_all.setEnabled(bool(everything))
        # Never preselect an unrelated profile. A search result or a fit is deliberate.
        key = preferred.profile_id if preferred else ""
        row = next((r for p, r in self.rows if p.profile_id == key), None)
        if row is None and self.rows and (self.search.text().strip() or not self.microscope
                                          or self.group == FITS and len(self.rows) == 1):
            row = self.table.topLevelItem(0)
        if row:
            with QSignalBlocker(self.table):
                self.table.setCurrentItem(row)
        self.select_record()

    def fit_columns(self):
        """Leave out what says nothing here, and fit the microscope names beside the profile names."""
        if not self.microscope or self.fitting:
            return
        table, header = self.table, self.table.header()
        self.fitting = True
        table.setColumnHidden(1, len(self.group) == 3)
        table.setColumnHidden(2, not any(p.zoom for p in self.items))

        def longest(column):
            texts = [table.headerItem().text(column), *(row.text(column) for _, row in self.rows)]
            return max(map(table.fontMetrics().horizontalAdvance, texts)) + px(24)

        room = table.viewport().width() - header.sectionSize(4) - header.sectionSize(2)  # A hidden column has no width
        name, scope = max(px(140), longest(0)), 0 if len(self.group) == 3 else longest(1)
        size = px(self.COLUMNS["profiles"][3][1])
        # The image size goes first when space is short. Default names and the details show it too.
        table.setColumnHidden(3, name + scope + size > room)
        room -= header.sectionSize(3)
        if scope and not self.dragged:
            header.resizeSection(1, max(px(100), min(scope, room - min(name, room * 11 // 20))))
        self.fitting = False

    def column_resized(self, column, *_):
        if column == 1 and not self.fitting:
            self.dragged = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout().activate()  # The table has its new width only then
        self.fit_columns()

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_columns()

    def show_groups(self, found):
        """List collections and their microscopes with the number of profiles in each."""
        names, counts = {}, Counter()
        for p in found:
            place = p.collection.casefold(), p.instrument.casefold()
            names.setdefault(("place", place[0]), p.collection or "No collection")
            names.setdefault(("place", *place), p.instrument or "Unknown microscope")
            counts.update([("place", place[0]), ("place", *place)])
        self.group_names = names
        with QSignalBlocker(self.groups):
            folded = {self.group_of(self.groups.topLevelItem(i)) for i in range(self.groups.topLevelItemCount())
                      if self.groups.topLevelItem(i).childCount() and not self.groups.topLevelItem(i).isExpanded()}
            self.groups.clear()
            rows = {ALL: QTreeWidgetItem(self.groups, ["All profiles", str(len(found))])}
            if self.window.image is not None:
                fits = sum(self.in_group(p, FITS) for p in found)
                rows[FITS] = QTreeWidgetItem(self.groups, ["Fits this image", str(fits)])
            for key in sorted(names):
                parent = rows[key[:2]] if len(key) == 3 else self.groups
                rows[key] = QTreeWidgetItem(parent, [names[key], str(counts[key])])
            for key, row in rows.items():
                row.setData(0, Qt.UserRole, key)
                row.setToolTip(0, row.text(0))
                row.setForeground(1, QColor("#a2aebb"))
                row.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
                row.setExpanded(key not in folded)
                if key[0] == "place" and len(key) == 2:
                    font = row.font(0)
                    font.setBold(True)
                    row.setFont(0, font)
            if self.group not in rows:
                self.group = ALL
            self.groups.setCurrentItem(rows[self.group])
        self.group_rows = rows
        place = self.group[0] == "place"
        self.rename_button.setEnabled(place)
        self.export_group.setEnabled(place)
        self.export_group.setText(f"Export this {'microscope' if len(self.group) == 3 else 'collection'}…")

    @staticmethod
    def group_of(row):
        return tuple(row.data(0, Qt.UserRole))

    def group_chosen(self, row, _):
        if row:
            self.group = self.group_of(row)
            self.reload()

    def add_row(self, item):
        if self.microscope:
            title = self.window.settings.title(item)
            # Numbers sort by value, so 4x comes before 10x.
            natural = tuple(float(part) if i % 2 else part for i, part in
                            enumerate(re.split(r"(\d+(?:\.\d+)?)", title.casefold())))
            size = item.reference_size
            cells = [(title, natural),
                     (item.instrument or "—", item.instrument.casefold()),
                     (f"{item.zoom:g}" if item.zoom else "—", item.zoom or 0),
                     (pixels(size, tight=True) or "Any", size[0] * size[1] if size else 0),
                     (f"{item.spacing.x:.4g}", item.spacing.x)]
        else:
            style, users = item.style, self.users(item)
            length = f"{format_length(item.length)} {item.unit}" if item.length is not None else "Auto"
            cells = [(item.name, item.name.casefold()),
                     (length, convert_length(item.length, item.unit) if item.length is not None else 0),
                     (style.corner.replace("-", " ").capitalize(), style.corner),
                     (style.label_side.capitalize() if style.label else "Off", style.label_side if style.label else ""),
                     (str(users or "—"), users)]
        row = Row([text for text, _ in cells])
        for column, (_, key) in enumerate(cells):
            row.setData(column, SORT, key)
        row.setData(0, Qt.UserRole, item.profile_id)
        for column, (text, _) in enumerate(cells):
            row.setToolTip(column, text)
        self.table.addTopLevelItem(row)
        return row

    def users(self, preset):
        return sum(p.preset_id == preset.profile_id for p in self.window.settings.profiles)

    def select(self, *items):
        """Select records, leaving the group if they are not in it."""
        ids = {item.profile_id for item in items}
        if not ids <= {p.profile_id for p in self.items}:
            self.group = ALL
            self.reload()
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            for item, row in self.rows:
                if item.profile_id in ids:
                    self.table.setCurrentItem(row) if len(ids) == 1 else row.setSelected(True)
        self.select_record()

    def selected(self):
        return [item for item, row in self.rows if row.isSelected()]

    def select_record(self, *_):
        # A crop or resize answer refers to one record and one image only.
        chosen = self.selected()
        self.item = chosen[0] if len(chosen) == 1 else None
        # The file itself can show that it is the same field at another pixel count.
        image = self.window.image
        known = self.microscope and self.item and image and rescanned(self.item, image.info)
        self.history.setCurrentIndex(self.history.findData("resize" if known else ""))
        self.crop.clear()
        self.update_choice()

    def resized(self):
        image = self.window.image
        return bool(self.microscope and self.item and image and self.item.reference_size
                    and self.item.reference_size != (image.info.width, image.info.height))

    def show_facts(self, title, rows):
        """Lay out labelled values."""
        self.title.setText(title)
        while self.facts.count():
            widget = self.facts.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        self.values = {}
        for line, (name, value) in enumerate(rows):
            label, text = QLabel(name, objectName="muted"), QLabel(str(value or "—"))
            text.setTextFormat(Qt.PlainText)
            text.setWordWrap(True)
            self.facts.addWidget(label, line, 0, Qt.AlignTop)
            self.facts.addWidget(text, line, 1, Qt.AlignTop)
            self.values[name] = text

    def update_choice(self):
        item, resized, chosen = self.item, self.resized(), self.selected()
        image, history = self.window.image, self.history.currentData()
        for button in (self.edit_button, self.copy_button):
            button.setEnabled(item is not None)
        for button in (self.move_button, self.export_button, self.delete_button, self.export_one):
            button.setEnabled(bool(chosen))
        noun = self.kind if len(self.items) != 1 else self.kind[:-1]
        self.count.setText(f"{len(chosen)} selected" if len(chosen) > 1 else f"{len(self.items)} {noun}")
        self.history.setVisible(resized)
        self.crop.setVisible(resized and history == "crop_resize")
        self.apply_button.setEnabled(bool(item and (history or not resized) and image))
        self.apply_button.setToolTip("" if image else "Open an image first")
        count = self.window.workspace.shot_size if self.microscope else 0
        self.linked_images.setText(f"Apply to linked images ({count})")
        self.linked_images.setVisible(count > 1)
        self.update_apply_label()
        self.warning.hide()
        if item is None:
            self.show_facts(f"{len(chosen)} {self.kind} selected" if chosen else
                            f"Choose one of your {self.kind}" if self.items else "Nothing to show", [])
        elif self.microscope:
            preset = self.window.settings.preset(item)
            extent = ""
            if item.reference_size:
                y = item.spacing.y and f"{item.spacing.y * item.reference_size[1]:.5g}"
                extent = f"{item.spacing.x * item.reference_size[0]:.5g} × {y or '?'} µm"
            self.show_facts(self.window.settings.title(item), [
                ("Collection", item.collection), ("Microscope", item.instrument), ("Objective", item.objective),
                ("Zoom", item.zoom and f"{item.zoom:g}×"),
                ("Image size", f"{pixels(item.reference_size)} px" if item.reference_size else "Any"),
                ("Pixel size", size_text(replace(item.spacing, x=float(f"{item.spacing.x:.6g}"),
                                                 y=item.spacing.y and float(f"{item.spacing.y:.6g}")))),
                ("Field", extent),
                ("Preset", preset and preset_text(preset).removeprefix("Preset · ")),
                ("Recognises", "Matching images" if item.fingerprint else "Nothing, choose by hand"),
                ("Source", item.source)]
                + [(name, value) for name, value in (("Short name", item.short_name), ("Setup", item.configuration), ("Verified", item.verified_on),
                                                     ("Notes", item.notes)) if value])
            differs = [] if resized or not image else contradictions(item, image.info)
            if resized:
                self.warning.setText(f"This image is {image.info.width} × {image.info.height} px.")
            elif differs:
                self.warning.setText("Does not match this file. Different " + ", ".join(differs) + ".")
            self.warning.setVisible(bool(resized or differs))
        else:
            style, users = item.style, self.users(item)
            length = f"{format_length(item.length)} {item.unit}" if item.length is not None else "Auto"
            self.show_facts(item.name, [
                ("Length", length),
                ("Position", style.corner.replace("-", " ").capitalize()),
                ("Thickness", f"{style.thickness:.4g} {style.sizing}"),
                ("Label", f"{style.font_size:.4g} {style.sizing}, {style.label_side} bar" if style.label else "Off"),
                ("Used by", f"{users} profile{'s' * (users != 1)}" if users else "No profiles")])

    def activate(self, *_):
        if self.apply_button.isEnabled():
            self.apply()
        elif self.window.image is None and self.item:
            self.edit()

    def created(self, dialog):
        """Show a record that was just saved, in whichever group it belongs to."""
        if dialog.exec():
            with QSignalBlocker(self.search):
                self.search.clear()
            self.reload()
            self.select(dialog.item)

    def create(self, **options):
        if self.microscope and self.group[0] == "place":
            # Start where the user is looking.
            record = next((p for p in self.window.settings.profiles if self.in_group(p)), None)
            if record:
                options["place"] = record.collection, record.instrument if len(self.group) == 3 else ""
        self.created(RecordDialog(self.window, self.microscope, **options))

    def create_from_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Describe the setup of a TIFF", "",
                                              "TIFF (*.tif *.tiff *.TIF *.TIFF)")
        if not path:
            return
        try:
            # A compatible header alone cannot prove that every strip decodes.
            # Retain only the verified metadata while the dialog is open.
            info = load_image(path).info
        except (OSError, ValueError, MemoryError) as error:
            message = str(error) or "Insufficient memory."
            QMessageBox.warning(self, "Cannot read TIFF", f"<p>{escape(message)}</p>")
            return
        self.create(info=info)

    def edit(self):
        dialog = RecordDialog(self.window, True, self.item) if self.microscope else PresetDialog(self.window, self.item)
        if dialog.exec():
            self.reload(dialog.item)

    def duplicate(self):
        if self.microscope:
            self.created(RecordDialog(self.window, True, base=self.item))
            return
        copy = replace(self.item, profile_id=str(uuid4()), name=self.item.name + " copy")
        self.created(PresetDialog(self.window, copy))

    def confirm(self, title, text, details, verb):
        box = QMessageBox(QMessageBox.Question, title, text, QMessageBox.Cancel, self)
        box.setTextFormat(Qt.PlainText)
        box.setInformativeText(details)
        yes = box.addButton(verb, QMessageBox.DestructiveRole)
        box.setDefaultButton(QMessageBox.Cancel)
        box.exec()
        agreed = box.clickedButton() is yes
        box.deleteLater()
        return agreed

    def store(self, settings):
        """Save a change to several records and let open images follow it."""
        window = self.window
        if not window.save_settings(settings):
            return False
        applied = window.calibration.profile
        updated = applied and next((p for p in settings.profiles if p.profile_id == applied.profile_id), None)
        if updated and updated != applied:
            window.profile_saved(updated, new=False)
        else:
            window.library_changed()
        return True

    def delete(self):
        chosen = self.selected()
        if not chosen:
            return
        name = self.window.settings.title(chosen[0]) if self.microscope else chosen[0].name
        what = f"“{name}”" if len(chosen) == 1 else f"{len(chosen)} {self.kind}"
        if self.microscope:
            details = "Open images keep their pixel size. This cannot be undone."
        else:
            users = sum(map(self.users, chosen))
            details = (f"{users} profile{'s' * (users != 1)} will stay, without a preset. " if users else "") + \
                "This cannot be undone."
        if self.confirm("Delete", f"Delete {what}?", details, "Delete") and \
                self.store(self.window.settings.remove(chosen)):
            self.item = None
            self.reload()

    def move_records(self):
        chosen = self.selected()
        dialog = MoveDialog(self, chosen, self.window.settings)
        if chosen and dialog.exec() and self.store(self.window.settings.move(chosen, **dialog.place())):
            self.reload()
            self.select(*chosen)

    def rename(self):
        """Rename a collection, or a microscope inside its collection."""
        group, current = self.group, self.group_names[self.group]
        microscope = len(group) == 3
        name, ok = QInputDialog.getText(self, "Rename", "Microscope name" if microscope else "Collection name",
                                        QLineEdit.Normal, current)
        name = name.strip()
        if not ok or not name or name == current:
            return
        settings = self.window.settings
        key = (*group[:2], name.casefold()) if microscope else ("place", name.casefold())
        if key != group and any(self.in_group(p, key) for p in settings.profiles) and not self.confirm(
                "Merge", f"“{name}” already exists.", "Put both together? Repeated names are numbered.", "Merge"):
            return
        # The search may hide some members, so rename all of them.
        members = [p for p in settings.profiles if self.in_group(p)]
        if self.store(settings.move(members, renamed=True, **{"instrument" if microscope else "collection": name})):
            self.group = key
            self.reload()

    def update_apply_label(self):
        linked = self.linked_images.isVisibleTo(self.panel) and self.linked_images.isChecked()
        self.apply_button.setText("Apply to images" if linked else "Apply to image")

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
            self.window.use_profile(self.item, candidate, linked=self.linked_images.isChecked())
        elif not self.window.editor.apply_preset(self.item):
            self.window.notify(f"{format_length(self.item.length)} {self.item.unit} is wider than half of this image. "
                               "Using Auto.")
        self.accept()

    def open_folder(self):
        folder = library_path(self.window.settings_path).parent
        folder.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.information(self, "Library folder", str(folder))

    def export_open_group(self):
        """Export everything in the open collection or microscope, whatever the search shows."""
        records = [p for p in self.window.settings.profiles if self.in_group(p)]
        names = [self.group_names[self.group[:n]] for n in range(2, len(self.group) + 1)]
        self.export_file(records, clean(" - ".join(names)))

    def export_file(self, records, name=""):
        path, _ = QFileDialog.getSaveFileName(self, "Export library", (name or self.kind) + ".json", "JSON (*.json)")
        if not path:
            return
        try:
            target = Path(path)
            image = self.window.image
            if image and target.parent.resolve().is_relative_to(image.info.path.parent):
                raise ValueError("Choose a location outside the source image folder.")
            raw = encode_export(self.window.settings.selection(records))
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
        try:
            other = read_import(Path(path))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, "Library import failed", str(error))
            return
        self.import_library(other, Path(path).name)

    def import_online(self, source: Source):
        """Exercise the download and import preview with an explicit loopback test source."""
        dialog = OnlineDialog(self, self.window.settings, source)
        if dialog.exec():
            self.import_library(dialog.library, "MicroFig online")

    def import_library(self, other, title):
        """Preview another library and save what the user accepts."""
        before = self.window.settings
        dialog = ImportDialog(self, before, other, title)
        if not dialog.exec():
            return
        merged = dialog.merged()
        if self.store(merged):
            self.reload()
            parts = []
            for kind in ("profiles", "presets"):
                old, new = ({r.profile_id: r for r in getattr(s, kind)} for s in (before, merged))
                added = len(new.keys() - old.keys())
                updated = sum(new[key] != old[key] for key in new.keys() & old.keys())
                parts += [f"{n} {kind if n != 1 else kind[:-1]} {verb}"
                          for n, verb in ((added, "added"), (updated, "updated")) if n]
            self.count.setText(", ".join(parts))
