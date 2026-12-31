"""TIFF workspace. All operations are read-only with respect to the TIFF."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, QStandardPaths, QTimer
from PySide6.QtGui import QActionGroup, QIcon, QImage, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QAbstractSpinBox, QApplication, QCheckBox, QComboBox, QMainWindow, QMessageBox, QPushButton, QScrollArea,
    QSpinBox, QVBoxLayout, QWidget,
)

from .. import COPYRIGHT, app_version
from ..calibration import convert_length
from ..matching import Matches, find, offers
from ..profiles import TEXT_SIZES, library_records, load, save
from ..rendering import format_length
from . import ASSETS
from .editor import CalibrationEditor, ReferencePanel, ScaleBarEditor
from .export import ExportDialog
from .library import LibraryDialog, RecordDialog
from .profile_card import ProfileCard
from .theme import RailButton, fix, icon, px, set_text_size, stylesheet
from .title_bar import USE_CUSTOM_TITLE_BAR, FileName, MenuBar, TitleBar, frame_event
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
    if USE_CUSTOM_TITLE_BAR:
        # Only the Windows main window draws over its system title bar.
        def nativeEvent(self, kind, message):
            result = frame_event(self, message)
            if result is not None:
                return True, result
            return super().nativeEvent(kind, message)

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
        # The library file as last read or written. A missing one holds no records.
        self.known = None if error else library_records(self.settings_path) or ((), ())
        self.waiting = []  # Files from a second start while a dialog is open
        set_text_size(self.settings.text_size)
        self.output_folder = self.settings.output_folder
        self.export_options = self.settings.export
        self.preview_note = ""
        self.limits = (0, 65535)  # Last applied 16-bit display range
        self.depth = 16  # Detected or chosen bits of the current 16-bit image
        self.focus_mode = False
        self.tucked = None  # The side area hidden for lack of room
        self.viewer = Viewer()
        self.setWindowTitle("MicroFig Studio")
        self.resize(1280, 800)
        self.setStyleSheet(stylesheet())
        self.setAcceptDrops(True)
        self.setCentralWidget(QWidget())
        root = QVBoxLayout(self.centralWidget())
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.header = TitleBar(self)
        root.addWidget(self.header)
        top = QHBoxLayout(self.header.content)
        top.setContentsMargins(14, 0, 14, 0)
        brand = label()
        brand.setPixmap(QIcon(str(ASSETS / "branding/app_icon.svg")).pixmap(24, 24))
        top.addWidget(brand)
        self.menu_bar = self.make_menus()
        top.addWidget(self.menu_bar)
        divider = QFrame(objectName="rule")
        divider.setFixedWidth(1)
        fix(divider, height=20)
        top.addWidget(divider)
        divider.setVisible(not self.menu_bar.isNativeMenuBar())  # macOS shows the menus elsewhere
        self.open_button = button("Open", "Open TIFF (Ctrl+O)", self.choose)
        self.profiles_button = button("Profiles", "Manage microscope profiles and scale bar presets",
                                      lambda: LibraryDialog(self, True).exec())
        for item, symbol in ((self.open_button, "open"), (self.profiles_button, "profiles")):
            item.setIcon(icon(symbol))
            item.setText(" " + item.text())  # Qt leaves hardly any space after an icon
            fix(item, icon=18)
            top.addWidget(item)
        self.filename = FileName()
        top.addWidget(self.filename, 1)
        self.export_button = button("Export", "Set a valid scale bar before exporting", self.export)
        self.export_button.setObjectName("export")
        fix(self.export_button, 100)
        self.export_button.setEnabled(False)
        top.addWidget(self.export_button)

        body = QHBoxLayout()
        body.setSpacing(0)
        root.addLayout(body, 1)
        self.tools, tools = strip("tools", 54, vertical=True)
        self.workspace = Workspace(self)
        self.list_tool = button("", "Show or hide open images", symbol="queue")
        self.list_tool.setCheckable(True)
        self.list_tool.setChecked(True)
        self.list_tool.toggled.connect(self.show_list)
        tools.addWidget(self.list_tool)
        rule = QFrame(objectName="rule")
        rule.setFixedHeight(1)
        tools.addWidget(rule)
        self.pan = button("", "Pan (H) · Drag to move", symbol="pan")
        self.magnifier = button("", "Zoom (Z) · Alt-click to zoom out", symbol="zoom")
        self.reference_tool = button("", "Calibrate from reference (C) · Shift snaps to 45°", symbol="reference")
        self.reference_tool.setEnabled(False)
        self.tool_group = QButtonGroup(self)
        for tool in (self.pan, self.magnifier, self.reference_tool):
            tool.setCheckable(True)
            self.tool_group.addButton(tool)
            tools.addWidget(tool)
        self.pan.setChecked(True)
        self.magnifier.toggled.connect(self.viewer.set_zoom_tool)
        self.reference_tool.toggled.connect(self.set_reference_tool)
        tools.addStretch()
        body.addWidget(self.tools)
        body.addWidget(self.workspace)
        body.addWidget(self.viewer, 1)
        self.inspector = self.make_inspector()
        body.addWidget(self.inspector)
        self.rail = self.make_rail()
        body.addWidget(self.rail)
        self.select_tab(self.info_tab)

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
        for key, action in [("Ctrl+O", self.choose), ("Ctrl+Shift+O", self.choose_folder),
                            ("Ctrl+E", self.export_button.click), ("Ctrl+0", self.viewer.fit),
                            ("Ctrl+W", self.close_current), ("Ctrl+Shift+W", self.close_all),
                            ("Ctrl+1", self.viewer.native), ("Escape", self.escape),
                            ("Ctrl++", lambda: self.viewer.zoom(1.25)),
                            ("Ctrl+-", lambda: self.viewer.zoom(0.8))]:
            QShortcut(key, self, activated=action)
        # Only the canvas borrows letters and Tab. Fields keep typing and focus navigation.
        for key, action in [("H", self.pan.click), ("B", self.edit_bar), ("Z", self.magnifier.click),
                            ("C", self.reference_tool.click), ("I", self.toggle_info), ("Tab", self.toggle_focus)]:
            QShortcut(key, self.viewer, activated=action, context=Qt.WidgetShortcut)
        self.viewer.setFocus()  # Canvas keys work from the start

    def make_menus(self):
        """Every menu calls what the buttons and keys call."""
        bar = MenuBar()
        self.menus = {name: bar.addMenu("&" + name) for name in ("File", "Edit", "View", "Help")}
        for menu in self.menus.values():
            menu.aboutToShow.connect(self.show_menu_state)
        file, edit, view, info = self.menus.values()
        # The text after a tab is shown as the shortcut. The window and canvas own the real ones.
        file.addAction("Open images…\tCtrl+O", self.choose)
        file.addAction("Open folder…\tCtrl+Shift+O", self.choose_folder)
        file.addSeparator()
        self.file_export = file.addAction("Export…\tCtrl+E", self.export)
        file.addSeparator()
        self.for_image = [file.addAction("Close image\tCtrl+W", self.close_current),
                          file.addAction("Close all\tCtrl+Shift+W", self.close_all)]
        file.addSeparator()
        file.addAction("Exit", self.close)

        self.edit_apply = edit.addAction("Apply settings to all…", lambda: self.workspace.apply())
        self.for_image.append(edit.addAction("Reset settings",
                                             lambda: self.workspace.reset(
                                                 self.workspace.selected() or [self.workspace.current])))
        edit.addSeparator()
        edit.addAction("Microscope profiles…", lambda: LibraryDialog(self, True).exec())
        edit.addAction("Scale bar presets…", lambda: LibraryDialog(self, False).exec())

        self.for_image += [view.addAction("Zoom in\tCtrl++", lambda: self.viewer.zoom(1.25)),
                           view.addAction("Zoom out\tCtrl+-", lambda: self.viewer.zoom(0.8)),
                           view.addAction("Fit image\tCtrl+0", self.viewer.fit),
                           view.addAction("Actual pixels\tCtrl+1", self.viewer.native)]
        view.addSeparator()
        self.view_list = view.addAction("Image list", lambda: self.list_tool.toggle())
        self.view_panel = view.addAction("Side panel\tI", self.toggle_info)
        self.view_focus = view.addAction("Focus mode\tTab", self.toggle_focus)
        for choice in (self.view_list, self.view_panel):
            choice.setCheckable(True)
        view.addSeparator()
        sizes = view.addMenu("Text size")
        group = QActionGroup(self)
        self.text_sizes = {}
        for percent in TEXT_SIZES:
            choice = sizes.addAction(f"{percent}%")
            choice.setCheckable(True)
            choice.setChecked(percent == self.settings.text_size)
            choice.triggered.connect(lambda checked=False, p=percent: self.change_text_size(p))
            group.addAction(choice)
            self.text_sizes[percent] = choice

        for name in ("Tutorial", "Report an issue", "Check for updates"):
            info.addAction(name).setEnabled(False)  # Not linked yet
        info.addSeparator()
        info.addAction("License").setEnabled(False)
        info.addAction("About MicroFig Studio", self.about)
        return bar

    def show_menu_state(self):
        space = self.workspace
        for item in self.for_image:
            item.setEnabled(space.current is not None)
        self.file_export.setEnabled(self.export_button.isEnabled())
        self.edit_apply.setEnabled(any(e is not space.current for e in space.targets()))
        self.show_view_state()

    def about(self):
        box = QMessageBox(self)
        box.setWindowTitle("About")
        box.setIconPixmap(QIcon(str(ASSETS / "branding/app_icon.svg")).pixmap(64, 64))
        box.setText(f"MicroFig Studio {app_version()}".strip())
        box.setInformativeText(COPYRIGHT)
        box.exec()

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
        # Windows draws the window up to 20 px narrower than its size.
        self.setMinimumSize(min(self.full_width() + 20, room.width()), min(px(520), room.height()))
        self.fit_sides()

    def full_width(self):
        """Both side areas, both strips and the smallest useful canvas."""
        return px(54 + 280 + 344 + 88) + 240

    def fit_sides(self, keep=None):
        """Without room for both side areas, keep the one just opened. Bring the other back once there is room."""
        if self.focus_mode:
            return
        if self.contentsRect().width() >= self.full_width():
            tucked, self.tucked = self.tucked, None
            if tucked is self.workspace:
                self.list_tool.setChecked(True)
            elif tucked and self.inspector.isHidden():
                self.toggle_info()
        elif self.list_tool.isChecked() and not self.inspector.isHidden():
            if keep is self.workspace:
                self.toggle_info()
                self.tucked = self.inspector
            else:
                self.list_tool.setChecked(False)
                self.tucked = self.workspace

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_sides()

    def show_list(self, on):
        self.workspace.setVisible(on)
        self.tucked = None
        self.fit_sides(self.workspace)

    def show_file_name(self):
        path = self.image.info.path
        self.name.ensurePolished()
        self.name.setText(self.name.fontMetrics().elidedText(path.name, Qt.ElideMiddle, px(280)))
        for item in (self.filename, self.name):
            item.setToolTip(str(path))

    def save_settings(self, settings):
        try:
            if self.settings_error:
                raise ValueError(self.settings_error)
            self.known = save(self.settings_path, settings, self.known)
        except (ValueError, OSError) as error:
            QMessageBox.warning(self, "Settings not saved", str(error))
            return False
        self.settings = settings
        return True

    def arrive(self, paths):
        """A second start brings this window forward and adds its files."""
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.show()
        front = QApplication.activeModalWidget() or self
        front.raise_()
        front.activateWindow()
        self.waiting += paths
        self.open_waiting()

    def open_waiting(self):
        if self.waiting and (QApplication.activeModalWidget() or self.job):
            QTimer.singleShot(200, self, self.open_waiting)
        elif self.waiting:
            paths, self.waiting = self.waiting, []
            self.workspace.open(paths)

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
        self.heading, self.subtitle = label(role="heading"), label()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(self.heading)
        titles.addWidget(self.subtitle)
        layout.addLayout(titles)
        rule = QFrame(objectName="rule")
        rule.setFixedHeight(1)
        layout.addWidget(rule)
        self.empty = QWidget()
        hint = QVBoxLayout(self.empty)
        hint.setContentsMargins(0, 0, 0, 0)
        hint.setSpacing(12)
        self.empty_text = label()
        self.empty_text.setWordWrap(True)
        hint.addWidget(self.empty_text)
        hint.addWidget(button("Open…", "Open TIFF (Ctrl+O)", self.choose, role="action"))
        layout.addWidget(self.empty)
        self.calibration = CalibrationEditor()
        self.calibration.hide()
        layout.addWidget(self.calibration)
        self.editor = ScaleBarEditor()
        self.card = ProfileCard()
        self.card.browse.clicked.connect(lambda: LibraryDialog(self, True).exec())
        self.card.adding.connect(self.add_profile)
        self.card.cropped.connect(lambda profile: LibraryDialog(self, True, profile).exec())
        self.card.chosen.connect(self.choose_profile)
        self.calibration.standard.layout().insertWidget(0, self.card)
        self.reference = ReferencePanel()
        self.reference.hide()
        self.calibration.layout().insertWidget(0, self.reference)
        self.viewer.reference_drawn.connect(self.reference.drawn)
        self.reference.cleared.connect(self.viewer.clear_reference)
        self.reference.changed.connect(self.calibration.apply_button.setEnabled)
        self.calibration.reference_requested.connect(self.apply_reference)
        appearance = self.editor.layout()
        appearance.insertLayout(appearance.indexOf(self.editor.main), self.preset_buttons())
        self.calibration.spacing_changed.connect(
            lambda spacing: self.editor.set_spacing(spacing, self.calibration.candidate, pending=self.calibration.pending))
        self.calibration.spacing_changed.connect(self.show_profile)
        self.calibration.apply_requested.connect(self.workspace.apply_calibration)
        self.editor.changed.connect(self.show_length)
        self.calibration.next_button.clicked.connect(self.edit_bar)
        self.editor.calibrate.clicked.connect(self.edit_calibration)
        self.editor.hide()
        layout.addWidget(self.editor)
        self.name = label(role="heading")
        layout.addWidget(self.name)
        self.kind = label("Single-plane TIFF")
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
        self.keep_range = QCheckBox("Keep range")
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
        layout.addStretch()
        return scroll

    def make_rail(self):
        """Name every panel on the right edge, with room for later ones."""
        rail, layout = strip("rail", 88, vertical=True)
        layout.setSpacing(6)
        self.info_tab = RailButton("Info", "File properties and display range", "info")
        self.calibration_tab = RailButton("Calibrate", "Microscope and pixel size", "calibrate")
        self.bar_tab = RailButton("Scale bar", "Length and appearance (B)", "bar")
        self.panels = {
            self.info_tab: ("Image info", "File properties and display range", "Open an image to see its properties."),
            self.calibration_tab: ("Calibration", "Microscope and pixel size", "Open an image to set its pixel size."),
            self.bar_tab: ("Scale bar", "Length and appearance", "Open an image to add a scale bar."),
        }
        for tab in self.panels:
            tab.clicked.connect(lambda checked=False, t=tab: self.press_tab(t))
            layout.addWidget(tab)
        layout.addStretch()
        return rail

    def set_reference_tool(self, enabled):
        """Reference drawing is available only while its calibration controls are visible."""
        panel = self.calibration
        self.viewer.set_reference_tool(enabled)
        panel.standard.setVisible(not enabled)
        self.reference.setVisible(enabled)
        panel.next_button.setVisible(not enabled)
        if enabled:
            self.open_tab(self.calibration_tab)
            self.reference.start(self.image.info)
            panel.apply_button.show()
            self.viewer.setFocus()
        else:
            self.reference.info = None
            panel.apply_button.setVisible(panel.profile is None)
            panel.apply_button.setEnabled(panel.reviewing_ome or (self.editor.spacing is not None and not panel.profile))
            self.subtitle.setText(self.panels[self.calibration_tab][1])

    def escape(self):
        """Cancel a drag, then leave the reference tool, then return to the canvas."""
        if self.viewer.anchor is not None:
            self.viewer.anchor = None
            self.viewer.update()
        elif self.reference_tool.isChecked():
            self.pan.click()
        else:
            self.viewer.setFocus()

    def apply_reference(self):
        """Keep conflict handling and one-time sharing in the existing calibration workflow."""
        candidate = self.reference.candidate
        if candidate is None or candidate.image is not self.image.info:
            return
        self.pan.click()
        self.calibration.apply_profile(None, candidate, manual_draft=True)
        if not self.calibration.pending:
            self.calibration.apply_calibration()

    def press_tab(self, tab):
        """A second click on the open panel hides it."""
        if tab is self.tab and not self.inspector.isHidden():
            self.toggle_info()
        elif tab is self.calibration_tab:
            self.edit_calibration()
        else:
            self.open_tab(tab)

    def open_tab(self, tab):
        if self.focus_mode:
            self.toggle_focus()
        self.inspector.show()
        self.select_tab(tab)
        self.fit_sides()

    def edit_bar(self):
        self.open_tab(self.bar_tab)
        if self.image is not None:
            self.editor.length.setFocus()

    def edit_calibration(self):
        self.open_tab(self.calibration_tab)
        if self.image is not None:
            self.calibration.x.setFocus()

    def select_tab(self, selected):
        # Navigation never resets measurements, appearance or the live layer.
        if self.reference_tool.isChecked() and selected is not self.calibration_tab:
            self.pan.click()
        self.tab = selected
        self.show_open_tab()
        opened = self.image is not None
        title, subtitle, empty = self.panels[selected]
        self.heading.setText(title)
        self.subtitle.setText("Calibrate from reference" if self.reference_tool.isChecked() else subtitle)
        self.empty_text.setText(empty)
        self.empty.setVisible(not opened)
        self.editor.setVisible(opened and selected is self.bar_tab)
        self.calibration.setVisible(opened and selected is self.calibration_tab)
        for item in (self.name, self.kind, self.properties):
            item.setVisible(opened and selected is self.info_tab)
        self.inspector.verticalScrollBar().setValue(0)

    def show_open_tab(self):
        for tab in self.panels:
            tab.setChecked(tab is self.tab and not self.inspector.isHidden())

    def update_annotation(self):
        patch, spacing = self.editor.annotation, self.editor.spacing
        self.viewer.annotation = patch
        self.viewer.update()
        self.workspace.capture()
        self.show_title()
        self.calibration_tab.mark("" if self.image is None else "Confirm the pixel size" if self.calibration.pending
                                  else "" if spacing else "Pixel size needed")
        ready = any(e.ready for e in self.workspace.entries)
        self.export_button.setEnabled(ready and self.job is None)
        self.export_button.setToolTip("Export this image or several" if ready else
                                      "Set a valid scale bar before exporting")
        status = "Pixel size not set"
        if self.matches.exact or self.matches.possible:
            status = "Choose a profile" if offers(self.matches, self.image.info)[0] else "New image size"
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
                    self.settings.title(self.calibration.profile), Qt.ElideMiddle, px(270))
                status = f"{name}  ·  {status}"
            if self.calibration.manual_draft:
                status = f"Preview · {status}"
        self.status.setText(self.preview_note + status if not self.settings_error else "Settings unavailable")
        self.status.setStyleSheet("color: #73e3cc;" if patch else "")
        self.status.setToolTip(self.settings_error)

    def notify(self, text, details=""):
        """Report a finished action in the footer until the next change."""
        self.status.setText(self.status.fontMetrics().elidedText(text, Qt.ElideMiddle, self.status.width()))
        self.status.setToolTip(details or text)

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
        self.filename.setText(entry.info.path.name + mark if entry else "")
        self.setWindowTitle(f"{entry.info.path.name}{mark} — MicroFig Studio" if entry else "MicroFig Studio")

    def show_empty(self):
        """Return to the empty canvas after the last image closes. Keep the look for the next one."""
        self.reference_tool.setEnabled(False)
        self.image = self.editor.info = self.editor.annotation = None
        self.matches = Matches()
        self.viewer.set_frame(QImage())
        self.viewer.update()
        for item in (*self.controls, self.export_button):
            item.setEnabled(False)
        for item in (self.filename, self.name):
            item.setText("")
            item.setToolTip("")
        self.summary.clear()
        self.status.setText("Settings unavailable" if self.settings_error else "")
        self.percent.setText("—")
        self.calibration_tab.mark("")
        self.select_tab(self.info_tab)
        self.show_title()

    def show_zoom(self, factor, fitting):
        self.percent.setText(f"{factor:.0%}" if factor >= 0.1 else f"{factor:.2%}")
        self.fit_button.setStyleSheet("color: #73e3cc;" if fitting else "")

    def toggle_info(self):
        if self.reference_tool.isChecked():
            self.pan.click()
        if not self.focus_mode:
            self.inspector.setVisible(self.inspector.isHidden())
            self.show_open_tab()
            self.tucked = None
            self.fit_sides()

    def toggle_focus(self):
        if not self.focus_mode:
            if self.reference_tool.isChecked():
                self.pan.click()
            self.was_open = not self.inspector.isHidden()
        self.focus_mode = not self.focus_mode
        self.header.focus(self.focus_mode)
        self.tools.setVisible(not self.focus_mode)
        self.rail.setVisible(not self.focus_mode)
        self.workspace.setVisible(not self.focus_mode and self.list_tool.isChecked())
        self.inspector.setVisible(not self.focus_mode and self.was_open)
        self.fit_sides()  # The window may have changed size
        self.viewer.setFocus()  # Tab leaves focus mode only from the canvas

    def choose(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Open images", "", "TIFF (*.tif *.tiff *.TIF *.TIFF)")
        if paths:
            self.workspace.open(paths)

    def choose_folder(self):
        """Open the images directly inside a folder, by name."""
        folder = QFileDialog.getExistingDirectory(self, "Open folder")
        if not folder:
            return
        try:
            # macOS leaves files such as "._a.tif" beside the images on shared drives.
            paths = sorted((p for p in Path(folder).iterdir() if p.suffix.lower() in (".tif", ".tiff")
                            and not p.name.startswith(".") and p.is_file()), key=lambda p: p.name.casefold())
        except OSError as error:
            QMessageBox.warning(self, "Cannot open folder", str(error))
            return
        if paths:
            self.workspace.open(paths)
        else:
            self.notify("No TIFF images in this folder")

    def open_path(self, path):
        return self.workspace.open([path])

    def show_path(self, entry):
        # Finish decoding before replacing the current image or its controls.
        try:
            image = self.workspace.fetch(entry)
            if image is None:
                return False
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
        if self.reference_tool.isChecked():
            self.pan.click()
        self.reference_tool.setEnabled(True)
        self.image = image
        self.used = True
        info = image.info
        for item in self.controls:
            item.setEnabled(True)
        self.viewer.set_frame(frame)
        self.show_file_name()
        if deep:
            self.limits, self.depth = limits, depth
            self.depth_choice.setCurrentIndex(DEPTHS.index(depth))
        self.preview_note = self.range_note() if deep else ""
        self.matches = Matches()
        self.editor.reset_image(info)
        self.calibration.reset_image(info)
        self.find_matches()
        entry.edits.restore(self.calibration, self.editor)
        self.select_tab(self.tab)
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
        self.matches = find(self.settings.profiles, self.image.info)
        self.show_profile()
        self.update_annotation()

    def show_profile(self, *_):
        if self.image is None:
            return
        panel = self.calibration
        self.card.refresh(
            self.image.info, self.matches, panel.profile, self.settings.title,
            self.settings.preset(panel.profile) if panel.profile else None,
            panel.pending or panel.candidate, pending=panel.pending is not None,
            spacing=None if panel.manual_draft else self.editor.spacing)
        self.show_length()

    def show_length(self, *_):
        self.card.show_length(self.editor.length_warning())

    def choose_profile(self, profile):
        self.use_profile(profile, profile.for_image(self.image.info, history="unchanged"),
                         linked=self.calibration.linked_images.isChecked())

    def add_profile(self, start):
        """Save this setup, starting from the same objective at another image size if there is one."""
        (RecordDialog(self, True, info=self.image.info, base=start) if start else RecordDialog(self, True)).exec()

    def use_profile(self, profile, candidate, look=True, *, linked=False):
        """Apply the measurement and, unless the bar on screen should stay, its default look."""
        self.workspace.apply_profile(profile, candidate, linked=linked, look=look)
        self.settings = replace(self.settings, last_profile=profile.profile_id)

    def profile_saved(self, profile, new):
        """Use a new profile for the image it came from. Edits keep the look and measurement."""
        if self.image is None:
            return
        panel, info = self.calibration, self.image.info
        applied = panel.profile and panel.profile.profile_id == profile.profile_id
        accepted = self.workspace.current.accepted_spacing == profile.spacing
        untouched = new and self.editor.spacing is None and panel.pending is None
        if (accepted and (applied or new) or untouched) \
                and profile.reference_size == (info.width, info.height):
            candidate = profile.for_image(info, history="unchanged")
            if applied:
                panel.apply_profile(profile, candidate)
            else:
                self.use_profile(profile, candidate, look=not accepted)  # Keep a bar already on screen
            if panel.pending and accepted:
                panel.confirm_override()  # This spacing was already accepted for this image
        self.library_changed()

    def library_changed(self):
        """Let every open image use the current profiles."""
        if self.image is not None:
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
            QMessageBox.warning(self, "Cannot adjust preview", str(error) or "Insufficient memory.")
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
