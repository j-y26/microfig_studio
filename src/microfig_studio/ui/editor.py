"""Per-image scale bar controls. Only appearance may follow the next image."""

from math import cos, floor, hypot, isfinite, log10, radians

from PySide6.QtCore import QLineF, Signal, QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractSpinBox, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..calibration import Calibration, Candidate, Spacing, convert_length, reference_spacing
from ..matching import contradictions
from ..rendering import (
    CORNERS, LENGTHS, SIDES, Style, default_margin_y, font_for, font_key, format_length, installed_fonts, render,
)
from .theme import fix, icon


def suggested_length(field_um: float) -> float:
    """Pick a round length near 20% of the field, always within 15–25%."""
    target = field_um * 0.2
    if not isfinite(target) or target <= 0:
        raise ValueError("Field width is out of range.")
    power = floor(log10(target))
    return min((float(f"{n}e{power}") for n in (1, 1.5, 2, 3, 5, 7.5, 10)), key=lambda v: abs(v - target))


# Decimals and keyboard step for each size unit.
PRECISION = {"%": (4, 0.1), "px": (2, 1)}
WHITE, BLACK, BACKGROUND = (255, 255, 255, 255), (0, 0, 0, 255), (0, 0, 0, 160)
# Typefaces common in scientific figures. Only the first is offered without being installed.
FONTS = ("Arial", "Helvetica", "Helvetica Neue", "Myriad Pro", "Calibri", "Verdana", "Times New Roman",
         "Liberation Sans", "Nimbus Sans", "DejaVu Sans")


def choices(items):
    combo = QComboBox()
    combo.addItems(items)
    return combo


class SizeBox(QDoubleSpinBox):
    """Hide the trailing zeros that exact conversions between units would need."""

    def textFromValue(self, value):
        return format_length(round(value, self.decimals()))


def field(placeholder):
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setClearButtonEnabled(True)
    return edit


def number(text, name):
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"Enter a number for {name}.") from None
    if not isfinite(value) or value <= 0:
        raise ValueError(f"Enter a positive, finite {name}.")
    return value


class ReferencePanel(QWidget):
    """Temporary inputs only. Applying transfers a candidate to the ordinary calibration controls."""

    TILT = 2  # Degrees. Within this, the length differs from its X or Y part by under 0.1%.

    cleared = Signal()
    changed = Signal(bool)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel("Trace a known distance. Shift snaps to 45°.", objectName="muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.units = choices(["µm", "nm", "mm", "cm"])
        self.distance, self.pixels = field("Required"), field("Draw or enter pixels")
        self.distance_y, self.pixels_y = field("Same as X"), field("Draw or enter pixels")
        self.y_unit = QLabel(objectName="muted")
        self.labels = [QLabel(), QLabel()]
        # Y repeats both rows. It is shown only when the pixels are not square.
        self.vertical = QWidget()
        below = QVBoxLayout(self.vertical)
        below.setContentsMargins(0, 0, 0, 0)
        for box, label, edit, suffix in (
                (layout, self.labels[0], self.distance, self.units),
                (layout, self.labels[1], self.pixels, QLabel("px")),
                (below, QLabel("Known distance in Y"), self.distance_y, self.y_unit),
                (below, QLabel("Reference length in Y"), self.pixels_y, QLabel("px"))):
            box.addWidget(label)
            row = QHBoxLayout()
            row.addWidget(edit, 1)
            row.addWidget(suffix)
            box.addLayout(row)
        self.distance_y.setAccessibleName("Known distance in Y")
        self.pixels_y.setAccessibleName("Reference length in Y")
        layout.addWidget(self.vertical)
        self.angle = QLabel(objectName="muted")
        self.angle.setWordWrap(True)
        layout.addWidget(self.angle)
        self.non_square = QCheckBox("Non-square pixels")
        self.non_square.setToolTip("Only if the pixel height differs from its width. Needs a reference along X and Y.")
        layout.addWidget(self.non_square)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setToolTip("Remove the reference line and its length in pixels")
        self.clear_button.clicked.connect(self.clear)
        layout.addWidget(self.clear_button)
        layout.addWidget(QLabel("Pixel size", objectName="heading"))
        self.result = QLabel()
        self.result.setWordWrap(True)
        layout.addWidget(self.result)
        self.info = self.candidate = None
        self.line, self.shown = QLineF(), ""
        for edit in (self.distance, self.pixels, self.distance_y, self.pixels_y):
            edit.textChanged.connect(self.calculate)
        self.units.currentTextChanged.connect(self.y_unit.setText)
        self.units.currentTextChanged.connect(self.calculate)
        self.y_unit.setText(self.units.currentText())
        self.non_square.toggled.connect(self.split)
        self.split(False)

    def clear(self):
        """Discard the traced and typed lengths. The known distance usually stays valid."""
        self.line, self.shown = QLineF(), ""
        self.pixels.clear()
        self.pixels_y.clear()
        self.describe()
        self.cleared.emit()
        self.calculate()

    def start(self, info):
        self.info = None
        self.distance.clear()
        self.distance_y.clear()
        self.units.setCurrentText("µm")
        self.non_square.setChecked(False)
        self.info = info
        self.clear()

    def direction(self):
        """The axis that the traced line follows, allowing for a slightly tilted hand-drawn line."""
        angle = self.line.angle() % 180
        if self.line.isNull():
            return ""
        return "X" if min(angle, 180 - angle) <= self.TILT else "Y" if abs(angle - 90) <= self.TILT else ""

    def describe(self):
        if self.line.isNull():
            self.angle.setText("Angle —")
            return
        # From -90 to 90, so that a slight tilt reads as -0.4 and not 179.6.
        angle = 90 - (90 - self.line.angle()) % 180
        text = f"Angle {round(angle, 1) + 0.0:.1f}°"
        if self.non_square.isChecked():
            axis = self.direction()
            text += f" · used for {axis}" if axis else " · not used. Trace along X or Y."
        self.angle.setText(text)

    def drawn(self, line):
        self.line = line
        self.shown = format_length(float(f"{line.length():.9g}"))
        axis = self.direction() if self.non_square.isChecked() else "X"
        edit = {"X": self.pixels, "Y": self.pixels_y}.get(axis)
        if edit:
            with QSignalBlocker(edit):
                edit.setText(self.shown)
                edit.setCursorPosition(0)
        self.describe()
        self.calculate()

    def split(self, on):
        """Square pixels need one length in any direction. Otherwise X and Y are measured separately."""
        for label, edit, title in zip(self.labels, (self.distance, self.pixels),
                                      ("Known distance", "Reference length")):
            title += " in X" if on else ""
            label.setText(title)
            edit.setAccessibleName(title)
        self.vertical.setVisible(on)
        with QSignalBlocker(self.distance), QSignalBlocker(self.pixels), \
                QSignalBlocker(self.distance_y), QSignalBlocker(self.pixels_y):
            if on and self.shown and self.pixels.text() == self.shown and self.direction() != "X":
                # The traced length belongs to Y, or to neither axis if it is diagonal.
                self.pixels.clear()
                if self.direction() == "Y":
                    self.pixels_y.setText(self.shown)
            elif not on:
                if not self.pixels.text():
                    self.pixels.setText(self.pixels_y.text())
                    self.distance.setText(self.distance_y.text() or self.distance.text())
                self.distance_y.clear()
                self.pixels_y.clear()
        self.describe()
        self.calculate()

    def measure(self, distance, pixels, limit, axis=""):
        """Return one pixel size and how it was obtained."""
        name = f" in {axis}" if axis else ""
        length = number(distance, f"known distance{name}")
        span = number(pixels, f"reference length{name}")
        unit = self.units.currentText()
        return (reference_spacing(length, unit, span, limit),
                f"{axis} {format_length(length)} {unit} over {format_length(span)} px".strip())

    def calculate(self):
        if not self.info:
            return
        self.candidate = None
        try:
            w, h = self.info.width, self.info.height
            distance = self.distance.text()
            if self.non_square.isChecked():
                tilt = cos(radians(self.TILT))
                x, source = self.measure(distance, self.pixels.text(), w / tilt, "X")
                y, other = self.measure(self.distance_y.text() or distance, self.pixels_y.text(), h / tilt, "Y")
                source += f", {other}"
                shown = f"X {x:.9g} µm/px\nY {y:.9g} µm/px"
            else:
                # The margin only absorbs the rounding of a corner-to-corner trace.
                x, source = self.measure(distance, self.pixels.text(), hypot(w, h) * (1 + 1e-8))
                y, source = x, source + " (square pixels)"
                shown = f"{x:.9g} µm/px"
            self.candidate = Candidate(self.info, Spacing(x, y), f"Reference calibration · {source}")
            self.result.setText(f"{shown}\nField {x * w:.6g} × {y * h:.6g} µm")
        except ValueError as error:
            self.result.setText(str(error))
        self.changed.emit(self.candidate is not None)


class CalibrationEditor(QWidget):
    """Own the per-image measurement independently of the appearance controls."""

    spacing_changed = Signal(object)
    apply_requested = Signal()
    reference_requested = Signal()

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.info = self.profile = self.detected = self.pending = None
        self.standard = QWidget()
        layout.addWidget(self.standard)
        layout = QVBoxLayout(self.standard)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(QLabel("Acquisition", objectName="heading"))
        self.setup, self.more = QFormLayout(), QFormLayout()
        for form in (self.setup, self.more):
            form.setVerticalSpacing(6)
            form.setHorizontalSpacing(12)
        self.values = {}
        for title in ("Microscope", "Objective", "Zoom", "Image size", "Field", "Camera", "Binning",
                      "Lens NA", "Collection", "Reference", "Setup", "Source",
                      "File scope", "File lens", "Verified", "Notes"):
            value = QLabel()
            value.setTextFormat(Qt.PlainText)
            value.setWordWrap(True)
            value.setMinimumWidth(0)
            self.values[title] = value
            name = QLabel(title, objectName="muted")
            fix(name, 92)
            self.form_of(title).addRow(name, value)
        layout.addLayout(self.setup)
        self.details = QPushButton("Details ▸", objectName="disclosure")
        self.details.setCheckable(True)
        layout.addWidget(self.details)
        extra = QWidget()
        self.more.setContentsMargins(0, 0, 0, 0)
        extra.setLayout(self.more)
        extra.hide()
        layout.addWidget(extra)
        self.details.toggled.connect(extra.setVisible)
        self.details.toggled.connect(
            lambda on: self.details.setText(f"Details {'▾' if on else '▸'}"))
        self.warning = QLabel(objectName="warning")
        self.warning.setTextFormat(Qt.PlainText)
        self.warning.setWordWrap(True)
        layout.addWidget(self.warning)
        self.shot_warning = QLabel(objectName="warning")
        self.shot_warning.setTextFormat(Qt.PlainText)
        self.shot_warning.setWordWrap(True)
        self.shot_warning.hide()
        layout.addWidget(self.shot_warning)
        self.use_detected = QPushButton(objectName="action")
        self.use_detected.clicked.connect(lambda: self.apply_profile(None, self.detected, review=True))
        layout.addWidget(self.use_detected)
        layout.addWidget(QLabel("Pixel size", objectName="heading"))
        self.hint = QLabel("Enter the verified size of one pixel for this image.", objectName="muted")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.candidate = None
        self.unit = "µm"
        self.units = choices(["µm/px", "nm/px", "mm/px"])
        self.units.setToolTip("Switching the unit converts the entered values.")
        self.x = field("Required")
        self.y = field("Required")
        self.y.setAccessibleName("Pixel size in Y")
        # One size applies to both axes. Non-square pixels split it into X and Y.
        self.sizes = QFormLayout()
        x_row = QHBoxLayout()
        x_row.addWidget(self.x, 1)
        x_row.addWidget(self.units)
        y_row = QHBoxLayout()
        y_row.addWidget(self.y, 1)
        self.y_unit = QLabel(self.units.currentText(), objectName="muted")
        y_row.addWidget(self.y_unit)
        self.x_label = QLabel("Pixel size")
        self.sizes.addRow(self.x_label, x_row)
        self.sizes.addRow("Y", y_row)
        layout.addLayout(self.sizes)
        self.non_square = QCheckBox("Non-square pixels")
        self.non_square.setToolTip("Only if the pixel height differs from its width")
        layout.addWidget(self.non_square)
        self.non_square.toggled.connect(self.split_axes)

        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.override = QPushButton("Confirm override", objectName="action")
        self.override.clicked.connect(self.confirm_override)
        layout.addWidget(self.override)
        layout = self.layout()
        self.linked_images = QCheckBox()
        self.linked_images.setChecked(True)
        self.linked_images.setToolTip("Include other images in this shot when applying calibration or choosing a suggested profile.")
        self.linked_images.hide()
        layout.addWidget(self.linked_images)
        self.apply_button = QPushButton("Apply calibration", objectName="action")
        self.apply_button.clicked.connect(self.apply_calibration)
        layout.addWidget(self.apply_button)
        self.next_button = QPushButton("Edit scale bar  →", objectName="action")
        layout.addWidget(self.next_button)
        self.x.textChanged.connect(self.validate)
        self.y.textChanged.connect(self.validate)
        self.units.currentTextChanged.connect(self.change_unit)
        self.reviewing_ome = self.manual_draft = False
        self.split_axes(False)

    def set_shot_size(self, count):
        self.linked_images.setText(f"Apply to linked images ({count})")
        self.linked_images.setVisible(count > 1)

    def show_shot_conflict(self, text):
        self.shot_warning.setText(text)
        self.shot_warning.setVisible(bool(text))

    def apply_calibration(self):
        if self.standard.isHidden():
            self.reference_requested.emit()
            return
        if self.reviewing_ome:
            self.apply_profile(None, self.detected)
        elif self.manual_draft:
            self.manual_draft = False
            self.message.setText("Pixel size applied.")
        self.apply_requested.emit()

    def fit_units(self):
        """Equal widths keep the X and Y fields aligned. Needs the final text size."""
        self.units.ensurePolished()
        for widget in (self.units, self.y_unit):
            widget.setFixedWidth(self.units.sizeHint().width())

    def form_of(self, title):
        """List what defines the image. Provenance and minor facts are one click away."""
        main = "Microscope", "Objective", "Zoom", "Image size", "Field", "Camera", "Binning"
        return self.setup if title in main else self.more

    def split_axes(self, split):
        self.x_label.setText("X" if split else "Pixel size")
        self.x.setAccessibleName("Pixel size in X" if split else "Pixel size")
        self.sizes.setRowVisible(1, split)
        self.validate()

    def change_unit(self, text):
        previous, self.unit = self.unit, text.removesuffix("/px")
        self.y_unit.setText(text)
        # Convert both axes before validating, so no mixed-unit spacing is emitted.
        for edit in (self.x, self.y):
            try:
                value = convert_length(number(edit.text(), "spacing"), previous, self.unit)
            except ValueError:
                continue
            edit.blockSignals(True)
            edit.setText(format_length(value))
            edit.blockSignals(False)
        if self.candidate is None and self.pending is None:
            self.validate(applied=not self.manual_draft)

    def show_setup(self):
        """Keep file evidence distinct from the configuration selected by the user."""
        if not self.info:
            return
        info, profile = self.info, self.profile
        self.hint.setVisible(profile is None)
        meta = info.acquisition
        rows = [
            ("Microscope", profile.instrument if profile else meta.instrument),
            ("Objective", profile.objective if profile else meta.objective or
             (meta.nominal + "×" if meta.nominal else "")),
            ("Zoom", f"{profile.zoom:g}×" if profile and profile.zoom else meta.zoom),
            ("Image size", f"{info.width} × {info.height} px"),
            ("Field", ""),
        ]
        if meta.device:
            rows.append(("Camera", meta.device))
        if meta.binning:
            rows.append(("Binning", meta.binning))
        if meta.na:
            rows.append(("Lens NA", meta.na.rstrip("0").rstrip(".") if "." in meta.na else meta.na))
        if profile:
            if profile.reference_size:
                w, h = profile.reference_size
                rows.append(("Reference", f"{w} × {h} px"))
            rows.extend([(key, value) for key, value in (
                ("Collection", profile.collection), ("Setup", profile.configuration),
                ("Source", profile.source)) if value])
            if meta.instrument and profile.instrument != meta.instrument:
                rows.append(("File scope", meta.instrument))
            if meta.objective and profile.objective != meta.objective:
                rows.append(("File lens", meta.objective))
            if profile.verified_on:
                rows.append(("Verified", profile.verified_on))
            if profile.notes:
                rows.append(("Notes", profile.notes))
        fields = dict(rows)
        for key, value in self.values.items():
            value.setText(str(fields.get(key) or "—"))
            self.form_of(key).setRowVisible(value, key in fields)
        self.details.setVisible(any(self.form_of(key) is self.more for key in fields))
        if self.details.isHidden():
            self.details.setChecked(False)

    def show_field(self, spacing):
        """Physical extent of the current image only after calibration is selected."""
        field = self.values["Field"]
        field.setText("—")
        if spacing is not None:
            width = spacing.x * self.info.width
            height = f"{spacing.y * self.info.height:.6g}" if spacing.y else "?"
            field.setText(f"{width:.6g} × {height} µm")

    def emit_choice(self, candidate, message, *, retain_source=False):
        # Manual/profile choices outside the existing agreement tolerance need
        # their own confirmation. Invalidate any previously rendered layer first.
        self.pending = None
        if candidate:
            differs = contradictions(self.profile, self.info, candidate) if self.profile else []
            if differs:
                message = (f"This file does not match the chosen profile. Different "
                           f"{', '.join(differs)}. Confirm only if you are sure.")
            elif self.detected and Calibration((self.detected, candidate)).conflict:
                differs = True
                message = "Pixel size differs from OME. Confirm this override or review the OME size."
            if differs:
                self.pending, candidate = candidate, None
        self.override.setVisible(self.pending is not None)
        self.use_detected.setVisible(self.detected is not None and not self.reviewing_ome
                                     and candidate != self.detected)
        # Restored OME and shared measurements are independent objects even
        # when their values match this image's metadata exactly.
        self.candidate = candidate if retain_source else None
        self.message.setText(message)
        spacing = candidate.spacing if candidate and not self.reviewing_ome else None
        self.message.setStyleSheet("color: #73e3cc;" if spacing else "color: #f1be75;")
        self.apply_button.setVisible(self.profile is None)
        self.apply_button.setEnabled(self.reviewing_ome or (spacing is not None and self.profile is None))
        self.next_button.setEnabled(spacing is not None)
        self.show_field(candidate.spacing if candidate else None)
        self.spacing_changed.emit(spacing)

    def confirm_override(self):
        self.candidate = self.pending
        self.pending = None
        self.override.hide()
        self.message.setText(f"Override confirmed · {self.candidate.source}")
        self.apply_button.setEnabled(self.profile is None)
        self.next_button.setEnabled(True)
        self.show_field(self.candidate.spacing)
        self.spacing_changed.emit(self.candidate.spacing)

    def apply_profile(self, profile, candidate, *, review=False, manual_draft=False):
        """Show effective spacing without a transient mix of old and new axes."""
        self.profile = profile
        self.reviewing_ome, self.manual_draft = review, manual_draft
        self.show_setup()
        size = candidate.spacing
        split = size.anisotropic is not False
        with QSignalBlocker(self.x), QSignalBlocker(self.y), QSignalBlocker(self.non_square):
            self.non_square.setChecked(split)
            self.x_label.setText("X" if split else "Pixel size")
            self.sizes.setRowVisible(1, split)
            self.x.setText(format_length(convert_length(size.x, "µm", self.unit)))
            self.y.setText(format_length(convert_length(size.y, "µm", self.unit))
                           if split and size.y is not None else "")
        self.y.setPlaceholderText("Unknown" if size.y is None else "Required")
        message = ("Review the OME pixel size before applying." if review else
                   "Set by the profile above." if profile else f"Using {candidate.source}.")
        self.emit_choice(candidate, message, retain_source=True)

    def reset_image(self, info):
        self.info = info
        self.profile = None
        self.show_setup()
        meta = info.acquisition
        self.detected = Candidate(info, meta.spacing, meta.source) if meta.spacing else None
        self.use_detected.setVisible(self.detected is not None)
        if self.detected:
            size = meta.spacing
            value = format_length(size.x)
            if size.anisotropic:
                value += f" × {format_length(size.y)}"
            elif size.y is None:
                value = "X " + value
            self.use_detected.setText(f"Review OME · {value} µm/px")
        self.warning.setText(meta.warning)
        self.warning.setVisible(bool(meta.warning))
        # Do not briefly reuse one axis while clearing the other.
        self.x.clear()
        self.y.clear()
        self.non_square.setChecked(False)
        self.validate()

    def validate(self, *, applied=False):
        self.reviewing_ome = False
        if self.profile:
            self.profile = None
            self.show_setup()
        self.y.setPlaceholderText("Required")
        spacing = None
        try:
            if not self.x.text().strip():
                raise ValueError("Enter the pixel size to preview and export a scale bar.")
            x = convert_length(number(self.x.text(), "pixel size"), self.unit)
            y = x
            if self.non_square.isChecked():
                if not self.y.text().strip():
                    raise ValueError("Enter the pixel size in Y, or untick non-square pixels.")
                y = convert_length(number(self.y.text(), "Y pixel size"), self.unit)
            spacing = Spacing(x, y)
            message = "Pixel size applied." if applied else "Apply calibration to use this pixel size for export."
            if spacing.anisotropic:
                message += "\nNon-square pixels. The horizontal bar uses X."
        except ValueError as error:
            message = str(error)
        self.manual_draft = spacing is not None and not applied
        manual = Candidate(self.info, spacing, "Calibrated manually") if spacing else None
        self.emit_choice(manual, message)


def achromatic(rgba):
    """Grayscale images need equal channels. Keep opacity and perceived lightness."""
    r, g, b, a = rgba
    gray = round(0.299 * r + 0.587 * g + 0.114 * b)
    return gray, gray, gray, a


class Swatches(QWidget):
    """A few one-click colors plus a custom color with opacity."""

    changed = Signal()

    def __init__(self, presets, title):
        super().__init__()
        self.title = title
        self.gray = False
        self.value = presets[0][1]
        self.group = QButtonGroup(self)
        self.presets = {}
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        for name, rgba in presets:
            button = self.swatch(name)
            self.paint(button, rgba)
            self.presets[rgba] = button
            button.clicked.connect(lambda checked=False, c=rgba: self.choose(c))
        self.custom = self.swatch("Custom color and opacity")
        self.custom.clicked.connect(self.pick)
        row.addStretch()
        self.set_rgba(self.value)

    def swatch(self, tip):
        button = QPushButton(checkable=True)
        fix(button, 32, 28)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        self.group.addButton(button)
        self.layout().addWidget(button)
        return button

    @staticmethod
    def paint(button, rgba, text=""):
        r, g, b, a = rgba
        ink = "#101317" if a > 127 and 0.299 * r + 0.587 * g + 0.114 * b > 140 else "#e9eef3"
        button.setText(text)
        button.setStyleSheet(
            f"QPushButton {{ background: rgba({r}, {g}, {b}, {a}); color: {ink}; padding: 0;"
            " border: 1px solid #465362; border-radius: 5px; font-weight: bold; }"
            " QPushButton:checked { border: 2px solid #73e3cc; }")

    def rgba(self):
        return self.value

    def set_gray(self, gray):
        self.gray = gray
        self.custom.setToolTip("Custom gray and opacity" if gray else "Custom color and opacity")
        self.set_rgba(self.value)

    def set_rgba(self, rgba):
        self.value = achromatic(rgba) if self.gray else tuple(rgba)
        button = self.presets.get(self.value)
        if button is None:
            self.paint(self.custom, self.value, "…")
            button = self.custom
        else:
            self.paint(self.custom, (34, 39, 47, 255), "…")
        button.setChecked(True)
        color = QColor(*self.value)
        self.custom.setToolTip(f"{self.custom.toolTip().split(' · ')[0]} · "
                               f"{color.name().upper()} {round(color.alphaF() * 100)}%")

    def choose(self, rgba):
        self.set_rgba(rgba)
        self.changed.emit()

    def pick(self):
        chosen = QColorDialog.getColor(QColor(*self.value), self, self.title,
                                       QColorDialog.ShowAlphaChannel)
        # Restore the checked swatch on cancel; convert to gray when required.
        self.set_rgba(chosen.getRgb() if chosen.isValid() else self.value)
        if chosen.isValid():
            self.changed.emit()


class CornerPicker(QWidget):
    """Four corner anchors as one row of icon buttons."""

    changed = Signal()

    def __init__(self):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(2)
        self.group = QButtonGroup(self)
        for index, corner in enumerate(CORNERS):
            button = QPushButton(checkable=True)
            button.setIcon(icon(corner))
            fix(button, 34, 30, icon=23)
            name = corner.replace("-", " ").capitalize()
            button.setToolTip(name)
            button.setAccessibleName(name)
            self.group.addButton(button, index)
            row.addWidget(button)
        row.addStretch()
        self.group.idClicked.connect(lambda _: self.changed.emit())

    def index(self):
        return self.group.checkedId()

    def set_index(self, index):
        self.group.button(index).setChecked(True)


class ScaleBarEditor(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.info = None
        self.spacing = None
        self.candidate = None
        self.annotation = None
        self.unit = "µm"
        self.size_unit = Style().sizing
        self.default_margin = Style().margin_y  # Percent, for the current label position
        self.updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.calibrate = QPushButton("Set pixel size  →", objectName="action")
        layout.addWidget(self.calibrate)
        self.visible_bar = QCheckBox("Show scale bar")
        self.visible_bar.setChecked(True)
        layout.addWidget(self.visible_bar)
        row = QHBoxLayout()
        self.length_preset = None
        self.length = field("Auto")
        self.length.setToolTip("Clear to suggest a round length from the field width.")
        self.units = choices(["nm", "µm", "mm", "cm"])
        self.units.setCurrentText("µm")
        row.addWidget(QLabel("Length"))
        row.addWidget(self.length, 1)
        row.addWidget(self.units)
        layout.addLayout(row)
        self.message = QLabel()
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        heading = QHBoxLayout()
        heading.addWidget(QLabel("Appearance", objectName="heading"))
        heading.addStretch()
        self.reset_button = QPushButton("Reset", objectName="disclosure")
        self.reset_button.setToolTip("Restore the default appearance. Keeps size units.")
        heading.addWidget(self.reset_button)
        layout.addLayout(heading)

        self.sizes = {}
        for key in LENGTHS:
            spin = SizeBox()
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setRange(0, 100000)
            spin.setValue(getattr(Style(), key))
            self.sizes[key] = spin

        self.main = QFormLayout()
        self.main.setVerticalSpacing(12)
        self.main.setHorizontalSpacing(8)
        self.color = Swatches([("White", WHITE), ("Black", BLACK)], "Scale bar color")
        self.corner = CornerPicker()
        self.corner.set_index(CORNERS.index(Style().corner))
        self.label = QCheckBox("Length label")
        self.backdrop = QCheckBox("Background")
        self.back_color = Swatches([("Black", BACKGROUND), ("White", (255, 255, 255, 160))],
                                   "Background color")
        self.main.addRow("Color", self.color)
        self.main.addRow("Position", self.corner)
        self.main.addRow("Thickness", self.sizes["thickness"])
        self.main.addRow(self.label)
        self.main.addRow("Text size", self.sizes["font_size"])
        self.family = choices([name for i, name in enumerate(FONTS) if not i or font_key(name) in installed_fonts()])
        # Installed names differ between systems and must not widen the panel.
        self.family.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.main.addRow("Typeface", self.family)
        self.font_note = QLabel(objectName="warning")
        self.font_note.setTextFormat(Qt.PlainText)
        self.font_note.setWordWrap(True)
        self.main.addRow(self.font_note)
        self.side = choices([f"{side.capitalize()} the bar" for side in SIDES])
        self.main.addRow("Label", self.side)
        self.main.addRow(self.backdrop, self.back_color)
        layout.addLayout(self.main)

        advanced = QPushButton("Advanced ▸", objectName="disclosure")
        advanced.setCheckable(True)
        layout.addWidget(advanced)
        self.options = QWidget()
        self.options.hide()
        advanced.toggled.connect(self.options.setVisible)
        advanced.toggled.connect(lambda on: advanced.setText("Advanced ▾" if on else "Advanced ▸"))
        layout.addWidget(self.options)
        self.form = form = QFormLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        self.sizing = choices(["%", "px"])
        self.sizing.setToolTip("% of the image width looks the same at 512, 1024 or 2048 pixels.\n"
                               "px is an exact count, so the bar looks thicker on smaller images.")
        self.bold = QCheckBox("Bold")
        form.addRow("Size units", self.sizing)
        form.addRow("X margin", self.sizes["margin_x"])
        form.addRow("Y margin", self.sizes["margin_y"])
        form.addRow("Label gap", self.sizes["gap"])
        form.addRow(self.bold)
        form.addRow("Padding", self.sizes["padding"])
        self.show_size_unit(self.size_unit)

        self.length.textChanged.connect(self.edit_length)
        self.visible_bar.toggled.connect(self.refresh)
        self.units.currentTextChanged.connect(self.change_unit)
        self.reset_button.clicked.connect(self.reset_style)
        self.sizing.currentTextChanged.connect(self.change_sizing)
        for control in (self.label, self.bold, self.backdrop):
            control.toggled.connect(self.style_changed)
        for widget in (self.color, self.back_color, self.corner):
            widget.changed.connect(self.style_changed)
        for combo in (self.family, self.side):
            combo.currentIndexChanged.connect(self.style_changed)
        for spin in self.sizes.values():
            spin.valueChanged.connect(self.style_changed)

    def reset_image(self, info):
        # Never propagate a measurement from another acquisition.
        self.info = None
        self.spacing = None
        self.length_preset = None
        self.length.clear()
        self.visible_bar.setChecked(True)
        for swatches in (self.color, self.back_color):
            swatches.set_gray(info.channels == 1)
        self.info = info
        self.refresh()

    def set_spacing(self, spacing: Spacing | None, candidate=None, *, pending=None):
        self.spacing = spacing
        self.candidate = candidate
        if self.length_preset:
            # A pending profile may explain a fallback, but cannot authorize drawing or export.
            self.fit_length(pending.spacing if pending else spacing)
        self.refresh()

    def edit_length(self):
        # A manual length (including clearing to Auto) supersedes the preset for this image.
        self.length_preset = None
        self.refresh()

    def fit_length(self, spacing):
        """Resolve the requested preset independently for each field, including a local preview."""
        preset = self.length_preset
        fits = not spacing or not self.info or preset.fits(spacing.x * self.info.width)
        value = convert_length(preset.length, preset.unit, self.unit)
        with QSignalBlocker(self.length):
            self.length.setText(format_length(value) if fits else "")
        return fits

    def length_warning(self):
        preset = self.length_preset
        if preset and not self.length.text():
            return f"{format_length(preset.length)} {preset.unit} is too wide here, using Auto"
        return ""

    def change_unit(self, unit):
        previous, self.unit = self.unit, unit
        if self.length.text().strip():
            try:
                value = convert_length(number(self.length.text(), "length"), previous, unit)
            except ValueError:
                self.refresh()
                return
            with QSignalBlocker(self.length):
                self.length.setText(format_length(value))
        self.refresh()

    def px_per_unit(self, unit):
        return Style(sizing=unit).scale(self.info.width, self.info.height)

    def show_size_unit(self, unit):
        decimals, step = PRECISION[unit]
        for key in LENGTHS:
            self.sizes[key].setDecimals(decimals)
            self.sizes[key].setSingleStep(step)
            self.sizes[key].setSuffix(f" {unit}")

    def set_sizes(self, values, unit):
        """Show dimensions given in one unit, converted to the selected size unit."""
        factor = 1
        if self.info is not None and unit != self.size_unit:
            factor = self.px_per_unit(unit) / self.px_per_unit(self.size_unit)
        for key, value in values.items():
            self.sizes[key].setValue(value * factor)

    def change_sizing(self, unit):
        # Convert rather than reinterpret, so the rendered bar keeps its size.
        values = {key: self.sizes[key].value() for key in LENGTHS}
        previous, self.size_unit = self.size_unit, unit
        self.updating = True
        self.show_size_unit(unit)
        self.set_sizes(values, previous)
        self.updating = False
        self.refresh()

    def apply_style(self, style):
        """Restore a complete visual preset without touching length or spacing."""
        self.updating = True
        self.size_unit = style.sizing
        with QSignalBlocker(self.sizing):
            self.sizing.setCurrentText(style.sizing)
        self.show_size_unit(style.sizing)
        for key, spin in self.sizes.items():
            spin.setValue(getattr(style, key))
        self.color.set_rgba(style.color)
        self.back_color.set_rgba(style.background or BACKGROUND)
        self.corner.set_index(CORNERS.index(style.corner))
        self.label.setChecked(style.label)
        self.bold.setChecked(style.bold)
        self.backdrop.setChecked(style.background is not None)
        self.show_font(style.font_family)
        self.side.setCurrentIndex(SIDES.index(style.label_side))
        self.default_margin = default_margin_y(style)
        self.updating = False
        self.refresh()

    def show_font(self, family):
        """Keep the name of a missing font, so the look is right again where it is installed."""
        if self.family.findText(family) < 0:
            self.family.addItem(family)
        self.family.setCurrentIndex(self.family.findText(family))

    def apply_preset(self, preset, spacing=None, *, sample=False):
        """A preset editor sample scales to any length. Real images use their own field width."""
        with QSignalBlocker(self.units), QSignalBlocker(self.length):
            self.units.setCurrentText(preset.unit)
            self.unit = preset.unit
            self.length.setText(format_length(preset.length) if preset.length is not None else "")
        self.length_preset = preset if preset.length is not None and not sample else None
        fits = not self.length_preset or self.fit_length(spacing or self.spacing)
        self.apply_style(preset.style)
        return fits

    def reset_style(self):
        # Apply the controls as one change so intermediate sizes cannot render.
        # The size unit is a way of working, so it stays.
        self.updating = True
        default = Style()
        self.color.set_rgba(default.color)
        self.back_color.set_rgba(BACKGROUND)
        self.corner.set_index(CORNERS.index(default.corner))
        self.label.setChecked(default.label)
        self.bold.setChecked(default.bold)
        self.backdrop.setChecked(False)
        self.show_font(default.font_family)
        self.side.setCurrentIndex(SIDES.index(default.label_side))
        self.set_sizes({key: getattr(default, key) for key in LENGTHS}, default.sizing)
        self.default_margin = default_margin_y(default)
        self.updating = False
        self.refresh()

    def style_changed(self):
        if not self.updating:
            self.follow_label()
            self.refresh()

    def follow_label(self):
        """Move an unchanged Y margin to the default for the new label position."""
        margin = default_margin_y(self.style_settings())
        previous, self.default_margin = self.default_margin, margin
        if margin == previous or self.info is None:
            return
        spin = self.sizes["margin_y"]
        factor = self.px_per_unit("%") / self.px_per_unit(self.size_unit)
        if spin.value() == round(previous * factor, spin.decimals()):
            with QSignalBlocker(spin):
                spin.setValue(margin * factor)

    def style_settings(self):
        return Style(
            corner=CORNERS[self.corner.index()], sizing=self.sizing.currentText(),
            color=self.color.rgba(), label=self.label.isChecked(), bold=self.bold.isChecked(),
            font_family=self.family.currentText(), label_side=SIDES[self.side.currentIndex()],
            background=self.back_color.rgba() if self.backdrop.isChecked() else None,
            **{key: spin.value() for key, spin in self.sizes.items()},
        )

    def refresh(self):
        if self.info is None:
            return
        # Hide settings that cannot affect the current bar.
        labeled, backdrop = self.label.isChecked(), self.backdrop.isChecked()
        wanted, used = self.family.currentText(), font_for(self.family.currentText())
        self.font_note.setText(f"{wanted} is not installed. Using {used}." if font_key(used) != font_key(wanted) else "")
        for widget in (self.sizes["font_size"], self.family, self.side):
            self.main.setRowVisible(widget, labeled)
        self.main.setRowVisible(self.font_note, labeled and bool(self.font_note.text()))
        for widget in (self.sizes["gap"], self.bold):
            self.form.setRowVisible(widget, labeled)
        self.form.setRowVisible(self.sizes["padding"], backdrop)
        self.back_color.setVisible(backdrop)

        # Remove any old result before validating. Invalid input cannot leave an
        # earlier bar on screen or enable export with stale calibration.
        self.annotation = None
        self.calibrate.setVisible(self.spacing is None)
        self.length.setPlaceholderText("Auto")
        try:
            if self.spacing is None:
                raise ValueError("Set the pixel size to preview and export.")
            if not self.visible_bar.isChecked():
                raise ValueError("Bar hidden. Export is paused.")
            calibration = Calibration((self.candidate or Candidate(self.info, self.spacing, "Calibrated manually"),))
            if self.length.text().strip():
                length = number(self.length.text(), "length")
            else:
                length = convert_length(suggested_length(self.spacing.x * self.info.width), "µm", self.unit)
                self.length.setPlaceholderText(f"Auto · {format_length(length)}")
            self.annotation = render(calibration, length, self.unit, self.style_settings())
            bar = self.annotation.geometry
            message = f"{bar.width_px} px  ·  {bar.effective_um:.7g} µm rendered"
            if bar.target_px < 1:
                message += "\nRequested length is below one pixel. Review rounding."
            if self.spacing.anisotropic:
                message += "\nNon-square pixels. Bar uses the width."
        except (ValueError, OverflowError, MemoryError) as error:
            message = str(error) or "Not enough memory for this annotation."
        fallback = self.length_warning()
        self.message.setText(f"{fallback}\n{message}" if fallback else message)
        warning = fallback or self.annotation is None or self.annotation.geometry.target_px < 1
        self.message.setStyleSheet("color: #f1be75;" if warning else "color: #73e3cc;")
        self.changed.emit()
