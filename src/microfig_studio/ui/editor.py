"""Per-image scale bar controls. Only appearance may follow the next image."""

from math import floor, isfinite, log10

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFormLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from ..calibration import Calibration, Candidate, Spacing, convert_length
from ..rendering import (
    CORNERS, LABELED_WHITE, PUBLICATION_BLACK, PUBLICATION_WHITE, Style, format_length, render,
)


def suggested_length(field_um: float) -> float:
    """Pick a round length close to the midpoint of the planned 15–20% range."""
    target = field_um * 0.175
    if not isfinite(target) or target <= 0:
        raise ValueError("Field width is out of range.")
    power = floor(log10(target))
    return min((float(f"{n}e{power}") for n in (1, 2, 5, 10)), key=lambda v: abs(v - target))


# Style dimensions that follow the selected size unit. Panel width is always mm.
LENGTHS = ("thickness", "margin_x", "margin_y", "font_size", "gap", "padding")
# Decimals and keyboard step for each size unit.
PRECISION = {"pt": (2, 0.25), "px": (2, 1), "%": (3, 0.1)}


def choices(items):
    combo = QComboBox()
    combo.addItems(items)
    return combo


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


class CalibrationEditor(QWidget):
    """Own the per-image measurement independently of the appearance controls."""

    spacing_changed = Signal(object)

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        layout.addWidget(QLabel("Microscope calibration", objectName="heading"))
        hint = QLabel("Enter verified spacing for this image.", objectName="muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        calibration = QFormLayout()
        self.x = field("Required")
        self.y = field("Optional")
        calibration.addRow("X  µm/px", self.x)
        calibration.addRow("Y  µm/px", self.y)
        layout.addLayout(calibration)

        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.next_button = QPushButton("Edit scale bar  →", objectName="action")
        layout.addWidget(self.next_button)
        self.x.textChanged.connect(self.validate)
        self.y.textChanged.connect(self.validate)

    def reset_image(self):
        # Do not briefly reuse one axis while clearing the other.
        self.x.clear()
        self.y.clear()
        self.validate()

    def validate(self):
        spacing = None
        try:
            if not self.x.text().strip():
                raise ValueError("Horizontal bars require X spacing. Leave Y blank if unknown.")
            x = number(self.x.text(), "X spacing")
            y = number(self.y.text(), "Y spacing") if self.y.text().strip() else None
            spacing = Spacing(x, y)
            message = "Manual spacing for this image."
            if spacing.anisotropic:
                message += "\nUnequal spacing. Horizontal bars use X."
        except ValueError as error:
            message = str(error)
        self.message.setText(message)
        self.message.setStyleSheet("color: #73e3cc;" if spacing else "color: #f1be75;")
        self.next_button.setEnabled(spacing is not None)
        self.spacing_changed.emit(spacing)


class ScaleBarEditor(QWidget):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.info = None
        self.spacing = None
        self.annotation = None
        self.unit = "µm"
        self.size_unit = "pt"
        self.updating = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(14)
        self.calibrate = QPushButton("Set calibration  →", objectName="action")
        layout.addWidget(self.calibrate)
        self.visible_bar = QCheckBox("Show scale bar")
        self.visible_bar.setChecked(True)
        layout.addWidget(self.visible_bar)
        row = QHBoxLayout()
        self.length = field("Auto")
        self.length.setToolTip("Clear to suggest a round length from the field width.")
        self.units = choices(["µm", "nm", "mm"])
        row.addWidget(QLabel("Length"))
        row.addWidget(self.length, 1)
        row.addWidget(self.units)
        layout.addLayout(row)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        layout.addWidget(QLabel("Appearance", objectName="heading"))
        self.preset = choices(["Publication white", "Publication black", "Labeled white", "Custom"])
        layout.addWidget(self.preset)
        style = QFormLayout()
        self.color = QPushButton()
        self.color.setToolTip("Choose foreground color and opacity")
        self.label = QCheckBox("Show length label")
        self.corner = choices([c.replace("-", " ").capitalize() for c in CORNERS])
        self.corner.setCurrentIndex(CORNERS.index(Style().corner))
        style.addRow("Color", self.color)
        style.addRow("Corner", self.corner)
        layout.addLayout(style)
        layout.addWidget(self.label)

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
        self.sizing = choices(["pt", "px", "%"])
        self.sizing.setToolTip("Points at panel width, source pixels, or percent of image width")
        form.addRow("Size units", self.sizing)
        self.sizes = {}
        for key, title in [("panel_mm", "Panel width"), ("thickness", "Thickness"),
                           ("margin_x", "X margin"), ("margin_y", "Y margin"),
                           ("font_size", "Font size"), ("gap", "Label gap"), ("padding", "Padding")]:
            spin = QDoubleSpinBox()
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setRange(0, 100000)
            spin.setValue(getattr(Style(), key))
            self.sizes[key] = spin
            form.addRow(title, spin)
        self.sizes["panel_mm"].setRange(1, 10000)
        self.sizes["panel_mm"].setSuffix(" mm")
        self.sizes["panel_mm"].setToolTip("Printed width of this image panel, used by pt sizes")
        self.show_size_unit("pt")
        self.family = choices(["System default", *QFontDatabase.families()])
        self.family.setMinimumContentsLength(8)
        self.family.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.family.setMaximumWidth(145)
        form.addRow("Typeface", self.family)
        self.bold = QCheckBox("Bold label")
        self.backdrop = QCheckBox("Background")
        self.back_color = QPushButton()
        form.addRow(self.bold)
        form.addRow(self.backdrop)
        form.addRow("Fill", self.back_color)
        self.set_color(self.color, PUBLICATION_WHITE.color)
        self.set_color(self.back_color, (0, 0, 0, 160))

        self.length.textChanged.connect(self.refresh)
        self.visible_bar.toggled.connect(self.refresh)
        self.units.currentTextChanged.connect(self.change_unit)
        self.preset.currentIndexChanged.connect(self.apply_preset)
        self.color.clicked.connect(lambda: self.choose_color(self.color))
        self.back_color.clicked.connect(lambda: self.choose_color(self.back_color))
        for control in (self.label, self.bold, self.backdrop):
            control.toggled.connect(self.custom)
        self.sizing.currentTextChanged.connect(self.change_sizing)
        for combo in (self.corner, self.family):
            combo.currentIndexChanged.connect(self.custom)
        for spin in self.sizes.values():
            spin.valueChanged.connect(self.custom)

    def reset_image(self, info):
        # Never propagate a measurement from another acquisition.
        self.info = None
        self.spacing = None
        self.length.clear()
        self.visible_bar.setChecked(True)
        self.info = info
        self.refresh()

    def set_spacing(self, spacing: Spacing | None):
        self.spacing = spacing
        self.refresh()

    def change_unit(self, unit):
        previous, self.unit = self.unit, unit
        if self.length.text().strip():
            try:
                value = convert_length(number(self.length.text(), "length"), previous, unit)
            except ValueError:
                self.refresh()
                return
            self.length.setText(format_length(value))
        self.refresh()

    def px_per_unit(self, unit):
        return Style(sizing=unit, panel_mm=self.sizes["panel_mm"].value()).scale(self.info.width)

    def show_size_unit(self, unit):
        decimals, step = PRECISION[unit]
        for key in LENGTHS:
            self.sizes[key].setDecimals(decimals)
            self.sizes[key].setSingleStep(step)
            self.sizes[key].setSuffix(f" {unit}")
        self.form.setRowVisible(self.sizes["panel_mm"], unit == "pt")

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

    def set_color(self, button, rgba):
        color = QColor(*rgba)
        button.setProperty("ink", color)
        button.setText(f"{color.name().upper()}   {round(color.alphaF() * 100)}%")
        swatch = QPixmap(15, 15)
        swatch.fill(color)
        button.setIcon(QIcon(swatch))
        button.setStyleSheet("background: #22272f;")

    def choose_color(self, button):
        chosen = QColorDialog.getColor(button.property("ink"), self, "Annotation color",
                                       QColorDialog.ShowAlphaChannel)
        if chosen.isValid():
            self.set_color(button, chosen.getRgb())
            self.custom()

    def apply_preset(self, index):
        if index == 3:
            return
        # Apply the controls as one change so intermediate sizes cannot render.
        # Panel width and size unit describe the figure layout, so presets keep
        # them and convert their own dimensions into the selected unit.
        self.updating = True
        preset = (PUBLICATION_WHITE, PUBLICATION_BLACK, LABELED_WHITE)[index]
        self.set_color(self.color, preset.color)
        self.set_color(self.back_color, (0, 0, 0, 160))
        self.family.setCurrentIndex(0)
        self.label.setChecked(preset.label)
        self.bold.setChecked(preset.bold)
        self.backdrop.setChecked(False)
        self.corner.setCurrentIndex(CORNERS.index(preset.corner))
        self.set_sizes({key: getattr(preset, key) for key in LENGTHS}, preset.sizing)
        self.updating = False
        self.refresh()

    def custom(self):
        if self.updating:
            return
        self.preset.setCurrentText("Custom")
        self.refresh()

    def style_settings(self):
        return Style(
            corner=CORNERS[self.corner.currentIndex()], sizing=self.sizing.currentText(),
            color=self.color.property("ink").getRgb(), label=self.label.isChecked(),
            bold=self.bold.isChecked(),
            font_family=self.family.currentText() if self.family.currentIndex() else Style().font_family,
            background=self.back_color.property("ink").getRgb() if self.backdrop.isChecked() else None,
            **{key: spin.value() for key, spin in self.sizes.items()},
        )

    def refresh(self):
        if self.info is None:
            return
        for widget in (self.sizes["font_size"], self.sizes["gap"], self.bold, self.family):
            widget.setEnabled(self.label.isChecked())
        for widget in (self.sizes["padding"], self.back_color):
            widget.setEnabled(self.backdrop.isChecked())

        # Remove any old result before validating. Invalid input cannot leave an
        # earlier bar on screen or enable export with stale calibration.
        self.annotation = None
        self.calibrate.setVisible(self.spacing is None)
        self.length.setPlaceholderText("Auto")
        try:
            if self.spacing is None:
                raise ValueError("Calibration required for preview and export.")
            if not self.visible_bar.isChecked():
                raise ValueError("Bar hidden. Export is paused.")
            calibration = Calibration((Candidate(self.info, self.spacing, "Manual entry"),))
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
                message += "\nUnequal spacing. Bar uses X."
        except (ValueError, OverflowError, MemoryError) as error:
            message = str(error) or "Not enough memory for this annotation."
        self.message.setText(message)
        warning = self.annotation is None or self.annotation.geometry.target_px < 1
        self.message.setStyleSheet("color: #f1be75;" if warning else "color: #73e3cc;")
        self.changed.emit()
