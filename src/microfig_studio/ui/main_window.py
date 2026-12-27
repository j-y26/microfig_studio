"""TIFF workspace. All operations are read-only with respect to the TIFF."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QStandardPaths
from PySide6.QtGui import QActionGroup, QIcon, QImage, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QAbstractSpinBox, QCheckBox, QComboBox, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea, QSpinBox,
    QVBoxLayout, QWidget,
)

from ..calibration import convert_length
from ..image_io import load_image
from ..matching import Matches, find, rescanned
from ..profiles import TEXT_SIZES, load, save
from ..rendering import format_length
from .editor import CalibrationEditor, ScaleBarEditor
from .export import ExportDialog
from .library import LibraryDialog, RecordDialog
from .profile_card import ProfileCard
from .theme import fix, icon, px, set_text_size, stylesheet
from .viewer import DEPTHS, Viewer, data_depth, intensity_limits, preview
from .workspace import Workspace


def label(text="", role="muted"):
    result = QLabel(text, objectName=role)
    result.setTextFormat(Qt.PlainText)
    return result


def button(text, tip, action=None, symbol=None, role=None):
    result = QPushButton(text)
    if role:
        result.setObjectName(role)
    result.setToolTip(tip)
    result.setAccessibleName(tip)
    if symbol:
        result.setIcon(icon(symbol))
        fix(result, 38, 38, icon=23)
    if action:
        result.clicked.connect(action)
    return result


def strip(name, size, vertical=False):
    frame = QFrame(objectName=name)
    layout = QVBoxLayout(frame) if vertical else QHBoxLayout(frame)
    if vertical:
        layout.setContentsMargins(7, 12, 7, 12)
        fix(frame, size)
    else:
        layout.setContentsMargins(14, 0, 14, 0)
        fix(frame, height=size)
    return frame, layout


class MainWindow(QMainWindow):
    def __init__(self, settings_path=None):
        super().__init__()
        self.image = None
        self.used = False  # An image was opened, so its look may be remembered
        self.job = None
        self.matches = Matches()
        config = QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation)
        self.settings_path = settings_path or Path(config) / "settings.json"
        self.settings, error = load(self.settings_path)
        # Leave unknown versions and broken files intact, including on exit.
        self.settings_error = f"{error}\nSettings and library are read-only." if error else ""
        set_text_size(self.settings.text_size)
        self.output_folder = self.settings.output_folder
        self.export_options = self.settings.export
        self.preview_note = ""
        self.limits = (0, 65535)  # Last applied 16-bit display range
        self.depth = 16  # Detected or chosen bits of the current 16-bit image
        self.focus_mode = False
        self.viewer = Viewer()
        self.setWindowTitle("MicroFig Studio")
        self.resize(1280, 800)
        self.setStyleSheet(stylesheet())
        self.setAcceptDrops(True)
        self.setCentralWidget(QWidget())
        root = QVBoxLayout(self.centralWidget())
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header, top = strip("header", 64)
        brand = label()
        brand.setPixmap(icon("brand").pixmap(26, 26, QIcon.Normal, QIcon.On))
        top.addWidget(brand)
        top.addSpacing(6)
        top.addWidget(label("MicroFig Studio", "heading"))
        top.addSpacing(22)
        top.addWidget(self.make_view_menu())
        top.addWidget(button("Open…", "Open TIFF (Ctrl+O)", self.choose))
        self.filename = label()
        self.filename.setAlignment(Qt.AlignCenter)
        self.filename.setMinimumWidth(0)
        top.addWidget(self.filename, 1)
        top.addSpacing(105)
        self.export_button = button("Export", "Set a valid scale bar before exporting", self.export)
        self.export_button.setObjectName("export")
        fix(self.export_button, 110)
        self.export_button.setEnabled(False)
        top.addWidget(self.export_button)
        self.restore = button("", "Show image info (I)", self.toggle_info, "panel")
        self.restore.hide()
        top.addWidget(self.restore)
        root.addWidget(self.header)

        body = QHBoxLayout()
        body.setSpacing(0)
        root.addLayout(body, 1)
        self.tools, tools = strip("tools", 54, vertical=True)
        self.workspace = Workspace(self)
        self.list_tool = button("", "Show or hide open images", symbol="queue")
        self.list_tool.setCheckable(True)
        self.list_tool.setChecked(True)
        self.list_tool.toggled.connect(self.workspace.setVisible)
        tools.addWidget(self.list_tool)
        rule = QFrame(objectName="rule")
        rule.setFixedHeight(1)
        tools.addWidget(rule)
        self.pan = button("", "Pan (H) · Drag to move", symbol="pan")
        self.magnifier = button("", "Zoom (Z) · Alt-click to zoom out", symbol="zoom")
        self.tool_group = QButtonGroup(self)
        for tool in (self.pan, self.magnifier):
            tool.setCheckable(True)
            self.tool_group.addButton(tool)
            tools.addWidget(tool)
        self.pan.setChecked(True)
        self.magnifier.toggled.connect(self.viewer.set_zoom_tool)
        self.bar_tool = button("", "Edit scale bar (B)", self.edit_bar, "bar")
        self.bar_tool.setCheckable(True)
        self.bar_tool.setEnabled(False)
        tools.addWidget(self.bar_tool)
        tools.addStretch()
        body.addWidget(self.tools)
        body.addWidget(self.workspace)
        body.addWidget(self.viewer, 1)
        self.inspector = self.make_inspector()
        body.addWidget(self.inspector)

        footer, bottom = strip("footer", 40)
        self.summary, self.status = label(), label("", "warning")
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom.addWidget(self.summary, 1)
        self.percent = label("—")
        self.percent.setAlignment(Qt.AlignCenter)
        fix(self.percent, 62)
        self.fit_button = button("Fit", "Fit image (Ctrl+0)", self.viewer.fit)
        self.controls = [button("−", "Zoom out", lambda: self.viewer.zoom(0.8)),
                         self.percent, button("+", "Zoom in", lambda: self.viewer.zoom(1.25)),
                         self.fit_button, button("100%", "Native pixels (Ctrl+1)", self.viewer.native)]
        for widget in self.controls:
            bottom.addWidget(widget)
            widget.setEnabled(False)
        bottom.addWidget(self.status, 1)
        root.addWidget(footer)
        self.fit_window()
        self.viewer.zoom_changed.connect(self.show_zoom)
        self.editor.changed.connect(self.update_annotation)
        self.editor.apply_style(self.settings.appearance)
        if self.settings_error:
            self.status.setText("Settings unavailable")
            self.status.setToolTip(self.settings_error)
        for key, action in [("Ctrl+O", self.choose), ("Ctrl+0", self.viewer.fit),
                            ("Ctrl+W", self.close_current), ("Ctrl+Shift+W", self.close_all),
                            ("Ctrl+1", self.viewer.native), ("H", self.pan.click), ("B", self.edit_bar),
                            ("Z", self.magnifier.click), ("I", self.toggle_info),
                            ("Tab", self.toggle_focus), ("Ctrl++", lambda: self.viewer.zoom(1.25)),
                            ("Ctrl+-", lambda: self.viewer.zoom(0.8))]:
            # Editing fields need ordinary Tab navigation and letter keys.
            if key in ("H", "Z", "B", "I", "Tab"):
                QShortcut(key, self.viewer, activated=action, context=Qt.WidgetShortcut)
            else:
                QShortcut(key, self, activated=action)

    def make_view_menu(self):
        """Set-once and occasional choices, out of the way of daily work."""
        view = button("View ▾", "Text size and panels", role="menu")
        menu = QMenu(view)
        view.setMenu(menu)
        sizes = menu.addMenu("Text size")
        group = QActionGroup(self)
        self.text_sizes = {}
        for percent in TEXT_SIZES:
            choice = sizes.addAction(f"{percent}%")
            choice.setCheckable(True)
            choice.setChecked(percent == self.settings.text_size)
            choice.triggered.connect(lambda checked=False, p=percent: self.change_text_size(p))
            group.addAction(choice)
            self.text_sizes[percent] = choice
        menu.addSeparator()
        # The text after a tab is shown as the shortcut. The canvas owns the real ones.
        self.view_list = menu.addAction("Image list", lambda: self.list_tool.toggle())
        self.view_panel = menu.addAction("Side panel\tI", self.toggle_info)
        self.view_focus = menu.addAction("Focus mode\tTab", self.toggle_focus)
        for choice in (self.view_list, self.view_panel):
            choice.setCheckable(True)
        menu.aboutToShow.connect(self.show_view_state)
        return view

    def show_view_state(self):
        self.view_list.setChecked(self.list_tool.isChecked())
        self.view_panel.setChecked(not self.inspector.isHidden())

    def change_text_size(self, percent):
        """Resize the interface at once and remember it. Images and exports stay the same."""
        set_text_size(percent, self)
        self.fit_window()
        if self.image is not None:
            self.show_file_name()
        self.workspace.arrange()
        self.update_annotation()
        self.save_settings(replace(self.settings, text_size=percent))

    def fit_window(self):
        """Keep room for the canvas beside both panels, within what the screen offers."""
        self.calibration.fit_units()
        self.workspace.fit_rows()
        room = self.screen().availableSize()
        self.setMinimumSize(min(px(54 + 280 + 344) + 240, room.width()), min(px(520), room.height()))

    def show_file_name(self):
        path = self.image.info.path
        for item in (self.filename, self.name):
            item.ensurePolished()
            item.setText(item.fontMetrics().elidedText(path.name, Qt.ElideMiddle, px(280)))
            item.setToolTip(str(path))

    def save_settings(self, settings):
        try:
            if self.settings_error:
                raise ValueError(self.settings_error)
            save(self.settings_path, settings)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Settings not saved", str(error))
            return False
        self.settings = settings
        return True

    def preset_buttons(self):
        row = QHBoxLayout()
        row.addWidget(button("Presets…", "Search and manage saved looks",
                             lambda: LibraryDialog(self, False).exec(), role="action"))
        row.addWidget(button("Save as…", "Save the current look as a preset",
                             lambda: RecordDialog(self, False).exec(), role="action"))
        return row

    def make_inspector(self):
        scroll = QScrollArea()
        fix(scroll, 344)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidgetResizable(True)
        panel = QWidget(objectName="panel")
        scroll.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 12, 20, 20)
        layout.setSpacing(16)
        tabs = QHBoxLayout()
        tabs.setSpacing(2)
        self.info_tab = button("Info", "Image information", lambda: self.select_tab(self.info_tab))
        self.calibration_tab = button("Calibration", "Microscope and pixel size", self.edit_calibration)
        self.bar_tab = button("Scale bar", "Edit scale bar", self.edit_bar)
        for tab in (self.info_tab, self.calibration_tab, self.bar_tab):
            tab.setObjectName("tab")
            tab.setCheckable(True)
            fix(tab, height=46)
            tabs.addWidget(tab)
        self.calibration_tab.setEnabled(False)
        self.bar_tab.setEnabled(False)
        self.info_tab.setChecked(True)
        tabs.addStretch()
        tabs.addWidget(button("", "Hide image info (I)", self.toggle_info, "panel"))
        layout.addLayout(tabs)
        self.calibration = CalibrationEditor()
        self.calibration.hide()
        layout.addWidget(self.calibration)
        self.editor = ScaleBarEditor()
        self.card = ProfileCard()
        self.card.browse.clicked.connect(lambda: LibraryDialog(self, True).exec())
        self.card.save.clicked.connect(lambda: RecordDialog(self, True).exec())
        self.card.chosen.connect(self.choose_profile)
        self.calibration.layout().insertWidget(0, self.card)
        appearance = self.editor.layout()
        appearance.insertLayout(appearance.indexOf(self.editor.main), self.preset_buttons())
        self.calibration.spacing_changed.connect(
            lambda spacing: self.editor.set_spacing(spacing, self.calibration.candidate))
        self.calibration.spacing_changed.connect(self.show_profile)
        self.calibration.next_button.clicked.connect(self.edit_bar)
        self.editor.calibrate.clicked.connect(self.edit_calibration)
        self.editor.hide()
        layout.addWidget(self.editor)
        self.name = label("No image open", "heading")
        layout.addWidget(self.name)
        self.kind = label("Open or drop a TIFF to inspect it.")
        layout.addWidget(self.kind)
        self.properties = QWidget()
        layout.addWidget(self.properties)
        fields = QVBoxLayout(self.properties)
        fields.setContentsMargins(0, 0, 0, 0)
        fields.setSpacing(18)
        self.values = {}
        for key in ("Dimensions", "Channels", "Bit depth", "Compression"):
            row = QHBoxLayout()
            row.addWidget(label(key))
            row.addStretch()
            self.values[key] = label("", "value")
            row.addWidget(self.values[key])
            fields.addLayout(row)
        rule = QFrame(objectName="rule")
        rule.setFixedHeight(1)
        fields.addWidget(rule)
        self.range_button = button("Display range ▸", "Preview only", role="disclosure")
        self.range_button.setCheckable(True)
        fields.addWidget(self.range_button)
        self.range_panel = QWidget()
        form = QFormLayout(self.range_panel)
        form.setContentsMargins(0, 0, 0, 0)
        self.depth_choice = QComboBox()
        self.depth_choice.addItems([f"{bits}-bit · 0–{2 ** bits - 1}" for bits in DEPTHS])
        self.depth_choice.setToolTip("Bits the camera used. Detected from the brightest pixel.")
        self.depth_choice.activated.connect(self.choose_depth)
        form.addRow("Bit depth", self.depth_choice)
        self.low, self.high = QSpinBox(), QSpinBox()
        for title, spin in [("Minimum", self.low), ("Maximum", self.high)]:
            spin.setRange(0, 65535)
            spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
            spin.setToolTip("Press Enter to apply. Source intensities stay unchanged.")
            spin.editingFinished.connect(self.apply_range)
            form.addRow(title, spin)
        self.range_message = label("Minimum must be below maximum.", "warning")
        self.range_message.hide()
        form.addRow(self.range_message)
        form.addRow(button("Fit intensity", "Stretch to the darkest and brightest pixel",
                           self.fit_intensity, role="action"))
        self.keep_range = QCheckBox("Keep for next image")
        self.keep_range.setToolTip("Open the next 16-bit image with this range instead of fitting it")
        self.keep_range.toggled.connect(self.show_range_note)
        form.addRow(self.keep_range)
        fields.addWidget(self.range_panel)
        self.details = label()
        details_button = button("TIFF details ▸", "Show TIFF properties", role="disclosure")
        details_button.setCheckable(True)
        fields.addWidget(details_button)
        fields.addWidget(self.details)
        for toggle, content in [(details_button, self.details), (self.range_button, self.range_panel)]:
            content.hide()
            toggle.toggled.connect(content.setVisible)
            toggle.toggled.connect(lambda opened, btn=toggle:
                                   btn.setText(btn.text()[:-1] + ("▾" if opened else "▸")))
        self.properties.hide()
        layout.addStretch()
        return scroll

    def edit_bar(self):
        if self.image is None:
            return
        if self.focus_mode:
            self.toggle_focus()
        if self.inspector.isHidden():
            self.toggle_info()
        self.select_tab(self.bar_tab)

    def edit_calibration(self):
        self.select_tab(self.calibration_tab)
        self.calibration.x.setFocus()

    def select_tab(self, selected):
        # Navigation never resets measurements, appearance or the live layer.
        for tab in (self.info_tab, self.calibration_tab, self.bar_tab):
            tab.setChecked(tab is selected)
        self.bar_tool.setChecked(selected is self.bar_tab)
        self.editor.setVisible(selected is self.bar_tab)
        self.calibration.setVisible(selected is self.calibration_tab)
        self.name.setVisible(selected is self.info_tab)
        self.kind.setVisible(selected is self.info_tab)
        self.properties.setVisible(selected is self.info_tab and self.image is not None)
        self.inspector.verticalScrollBar().setValue(0)

    def update_annotation(self):
        patch, spacing = self.editor.annotation, self.editor.spacing
        self.viewer.annotation = patch
        self.viewer.update()
        self.workspace.capture()
        self.show_title()
        ready = any(e.patch for e in self.workspace.entries)
        self.export_button.setEnabled(ready and self.job is None)
        self.export_button.setToolTip("Export this image or several" if ready else
                                      "Set a valid scale bar before exporting")
        status = "Pixel size not set"
        if self.matches.exact or self.matches.possible:
            status = "Choose a profile"
        if self.calibration.pending:
            status = "Confirm calibration"
        if spacing:
            status = "Bar hidden" if not self.editor.visible_bar.isChecked() else "Check scale bar"
        if patch:
            unit = self.editor.unit
            length = format_length(convert_length(patch.geometry.requested_um, "µm", unit))
            status = f"{length} {unit}  ·  {patch.geometry.width_px} px"
            if self.calibration.profile:
                name = self.status.fontMetrics().elidedText(
                    self.calibration.profile.name, Qt.ElideMiddle, px(270))
                status = f"{name}  ·  {status}"
        self.status.setText(self.preview_note + status if not self.settings_error else "Settings unavailable")
        self.status.setStyleSheet("color: #73e3cc;" if patch else "")
        self.status.setToolTip(self.settings_error)

    def notify(self, text, details=""):
        """Report a finished action in the footer until the next change."""
        self.status.setText(self.status.fontMetrics().elidedText(text, Qt.ElideMiddle, px(380)))
        self.status.setToolTip(details)

    def export(self):
        if self.workspace.current and self.job is None:
            ExportDialog(self.workspace).exec()

    def closeEvent(self, event):
        # A verified output must finish publishing before Qt frees its worker.
        if not self.workspace.may_close(self.workspace.entries):
            event.ignore()
            return
        if self.used and not self.settings_error:
            # Per-image measurements and bar lengths must never auto-apply.
            settings = replace(self.settings, output_folder=self.output_folder, export=self.export_options)
            style = self.editor.style_settings()
            if style.color[3] and style.thickness and (not style.label or style.font_size):
                settings = replace(settings, appearance=style)
            self.save_settings(settings)
        super().closeEvent(event)

    def close_current(self):
        return bool(self.workspace.current) and self.workspace.close_entries([self.workspace.current])

    def close_all(self):
        return self.workspace.close_entries(self.workspace.entries)

    def show_title(self):
        entry = self.workspace.current
        mark = " •" if entry and entry.changed else ""
        self.setWindowTitle(f"{entry.info.path.name}{mark} — MicroFig Studio" if entry else "MicroFig Studio")

    def show_empty(self):
        """Return to the empty canvas after the last image closes. Keep the look for the next one."""
        self.image = self.editor.info = self.editor.annotation = None
        self.matches = Matches()
        self.viewer.set_frame(QImage())
        self.viewer.update()
        for item in (*self.controls, self.bar_tool, self.calibration_tab, self.bar_tab, self.export_button):
            item.setEnabled(False)
        for item in (self.filename, self.name):
            item.setText("")
            item.setToolTip("")
        self.name.setText("No image open")
        self.kind.setText("Open or drop a TIFF to inspect it.")
        self.summary.clear()
        self.status.setText("Settings unavailable" if self.settings_error else "")
        self.percent.setText("—")
        self.select_tab(self.info_tab)
        self.show_title()

    def show_zoom(self, factor, fitting):
        self.percent.setText(f"{factor:.0%}" if factor >= 0.1 else f"{factor:.2%}")
        self.fit_button.setStyleSheet("color: #73e3cc;" if fitting else "")

    def toggle_info(self):
        if not self.focus_mode:
            self.inspector.setVisible(self.inspector.isHidden())
            self.restore.setVisible(self.inspector.isHidden())

    def toggle_focus(self):
        if not self.focus_mode:
            self.was_open = not self.inspector.isHidden()
        self.focus_mode = not self.focus_mode
        self.header.setVisible(not self.focus_mode)
        self.tools.setVisible(not self.focus_mode)
        self.workspace.setVisible(not self.focus_mode and self.list_tool.isChecked())
        self.inspector.setVisible(not self.focus_mode and self.was_open)
        self.viewer.setFocus()  # Tab leaves focus mode only from the canvas

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Open images", "", "TIFF (*.tif *.tiff *.TIF *.TIFF)")
        if paths:
            self.workspace.open(paths)

    def open_path(self, path):
        return self.workspace.open([path])

    def show_path(self, path, entry, image=None):
        # Finish decoding before replacing the current image or its controls.
        try:
            entry.check()
            if image is None:
                image = load_image(path)
                entry.check()
            # Show 16-bit files at the camera's bit depth, so 12- or 14-bit data
            # is visible and images from one camera share a range. A kept
            # range overrides this to compare a series with custom limits.
            deep = image.info.bits_per_sample == 16
            limits, depth = (0, 65535), 16
            if deep:
                depth = data_depth(image)
                limits = self.limits if self.keep_range.isChecked() else (0, 2 ** depth - 1)
                if entry.limits and not self.keep_range.isChecked():
                    limits, depth = entry.limits, entry.depth
            frame = preview(image, limits)
        except (OSError, ValueError, MemoryError) as error:
            QMessageBox.warning(self, "Cannot open TIFF", str(error) or "Insufficient memory.")
            return False
        self.image = image
        self.used = True
        info = image.info
        for item in self.controls:
            item.setEnabled(True)
        self.viewer.set_frame(frame)
        self.show_file_name()
        self.kind.setText("Single-plane TIFF")
        self.bar_tool.setEnabled(True)
        self.calibration_tab.setEnabled(True)
        self.bar_tab.setEnabled(True)
        if deep:
            self.limits, self.depth = limits, depth
            self.depth_choice.setCurrentIndex(DEPTHS.index(depth))
        self.preview_note = self.range_note() if deep else ""
        self.matches = Matches()
        self.editor.reset_image(info)
        self.calibration.reset_image(info)
        self.find_matches()
        entry.edits.restore(self.calibration, self.editor)
        self.properties.setVisible(self.info_tab.isChecked())
        dims = f"{info.width} × {info.height} px"
        channels = "RGB" if info.channels == 3 else "Grayscale"
        self.summary.setText(f"{dims}    ·    {channels}    ·    {info.bits_per_sample}-bit")
        self.values["Dimensions"].setText(dims)
        self.values["Channels"].setText(channels)
        self.values["Bit depth"].setText(f"{info.bits_per_sample} bits / channel")
        self.values["Compression"].setText(info.compression.replace("_", " ").title())
        self.details.setText(f"Axes     {info.axes}\nSamples     {info.dtype}\n"
                             f"Photometric     {info.photometric}\nPages     {info.pages}")
        self.inspector.verticalScrollBar().setValue(0)
        self.range_button.setChecked(False)
        self.range_button.setVisible(deep)
        self.range_message.hide()
        if deep:
            self.low.setValue(limits[0])
            self.high.setValue(limits[1])
        return True

    def find_matches(self):
        saved = [p for p in self.settings.profiles if p.profile_id not in self.settings.archived]
        self.matches = find(saved, self.image.info)
        self.show_profile()
        self.update_annotation()

    def show_profile(self, *_):
        if self.image is None:
            return
        panel = self.calibration
        self.card.refresh(
            self.image.info, self.matches, panel.profile,
            self.settings.preset(panel.profile) if panel.profile else None,
            panel.pending or panel.candidate, pending=panel.pending is not None,
            spacing=self.editor.spacing, saved=bool(self.settings.profiles))

    def choose_profile(self, profile):
        """Ask how the image relates to the setup only when the file cannot tell."""
        info = self.image.info
        if profile.reference_size in (None, (info.width, info.height)):
            self.use_profile(profile, profile.for_image(info, history="unchanged"))
        elif rescanned(profile, info):
            self.use_profile(profile, profile.for_image(info, history="resize"))
        else:
            LibraryDialog(self, True, profile).exec()

    def use_profile(self, profile, candidate):
        """Apply the measurement and its default look together."""
        preset = self.settings.preset(profile)
        if preset:
            self.editor.apply_preset(preset)
        self.calibration.apply_profile(profile, candidate)
        self.settings = replace(self.settings, last_profile=profile.profile_id)

    def profile_saved(self, profile, new):
        """Use a new profile for the image it came from. Edits keep the look and measurement."""
        panel, info = self.calibration, self.image.info
        applied = panel.profile and panel.profile.profile_id == profile.profile_id
        if self.editor.spacing == profile.spacing and (applied or new) \
                and profile.reference_size == (info.width, info.height):
            candidate = profile.for_image(info, history="unchanged")
            if applied:
                panel.apply_profile(profile, candidate)
            else:
                self.use_profile(profile, candidate)
            if panel.pending:
                panel.confirm_override()  # This spacing was already accepted for this image
        self.library_changed()

    def library_changed(self):
        """Let every open image use the current profiles."""
        self.workspace.match_open()
        self.find_matches()

    def fit_intensity(self):
        self.display(*intensity_limits(self.image))

    def choose_depth(self, index):
        self.depth = DEPTHS[index]
        self.display(0, 2 ** self.depth - 1)

    def range_note(self):
        low, high = self.limits
        kept = self.keep_range.isChecked()
        if kept or self.limits != (0, 2 ** self.depth - 1):
            return f"Preview {low}–{high}{' (kept)' if kept else ''}   ·   "
        return f"{self.depth}-bit data   ·   " if self.depth < 16 else ""

    def show_range_note(self):
        if self.image is not None and self.image.info.bits_per_sample == 16:
            self.preview_note = self.range_note()
            self.update_annotation()

    def apply_range(self):
        low, high = self.low.value(), self.high.value()
        self.range_message.setVisible(low >= high)
        if low < high and (low, high) != self.limits:
            self.display(low, high)

    def display(self, low, high):
        try:
            frame = preview(self.image, (low, high))
        except (ValueError, MemoryError) as error:
            QMessageBox.warning(self, "Cannot adjust preview", str(error))
            return
        # Preserve zoom and pan while changing only the display lookup table.
        self.viewer.frame = frame
        self.viewer.update()
        self.limits = low, high
        self.low.setValue(low)
        self.high.setValue(high)
        self.range_message.hide()
        self.preview_note = self.range_note()
        self.update_annotation()

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if not urls or not all(url.isLocalFile() for url in urls):
            QMessageBox.warning(self, "Open image", "Drop local TIFF files.")
            return
        if self.workspace.open([url.toLocalFile() for url in urls]):
            event.acceptProposedAction()
