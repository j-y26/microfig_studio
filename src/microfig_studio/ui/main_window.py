"""Single-image workspace. All operations are read-only with respect to the TIFF."""

from pathlib import Path

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QMainWindow, QMessageBox, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget,
)

from ..image_io import load_image
from .theme import STYLE, icon
from .viewer import Viewer, preview


def label(text="", role="muted"):
    result = QLabel(text, objectName=role)
    result.setTextFormat(Qt.PlainText)
    return result


def button(text, tip, action=None, symbol=None):
    result = QPushButton(text)
    result.setToolTip(tip)
    result.setAccessibleName(tip)
    if symbol:
        result.setIcon(icon(symbol))
        result.setIconSize(QSize(23, 23))
        result.setFixedSize(38, 38)
    if action:
        result.clicked.connect(action)
    return result


def strip(name, size, vertical=False):
    frame = QFrame(objectName=name)
    layout = QVBoxLayout(frame) if vertical else QHBoxLayout(frame)
    if vertical:
        layout.setContentsMargins(7, 12, 7, 12)
        frame.setFixedWidth(size)
    else:
        layout.setContentsMargins(14, 0, 14, 0)
        frame.setFixedHeight(size)
    return frame, layout


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.image = None
        self.focus_mode = False
        self.viewer = Viewer()
        self.setWindowTitle("MicroFig Studio")
        self.resize(1280, 800)
        self.setMinimumSize(840, 520)
        self.setStyleSheet(STYLE)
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
        top.addWidget(button("Open…", "Open TIFF (Ctrl+O)", self.choose))
        self.filename = label()
        self.filename.setAlignment(Qt.AlignCenter)
        self.filename.setMinimumWidth(0)
        top.addWidget(self.filename, 1)
        top.addSpacing(235)
        self.restore = button("", "Show image info (I)", self.toggle_info, "panel")
        self.restore.hide()
        top.addWidget(self.restore)
        root.addWidget(self.header)

        body = QHBoxLayout()
        body.setSpacing(0)
        root.addLayout(body, 1)
        self.tools, tools = strip("tools", 52, vertical=True)
        self.pan = button("", "Pan (H) · Drag to move", symbol="pan")
        self.magnifier = button("", "Zoom (Z) · Alt-click to zoom out", symbol="zoom")
        self.tool_group = QButtonGroup(self)
        for tool in (self.pan, self.magnifier):
            tool.setCheckable(True)
            self.tool_group.addButton(tool)
            tools.addWidget(tool)
        self.pan.setChecked(True)
        self.magnifier.toggled.connect(self.viewer.set_zoom_tool)
        tools.addStretch()
        body.addWidget(self.tools)
        body.addWidget(self.viewer, 1)
        self.inspector = self.make_inspector()
        body.addWidget(self.inspector)

        footer, bottom = strip("footer", 38)
        self.summary, self.status = label(), label("", "warning")
        self.status.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        bottom.addWidget(self.summary, 1)
        self.percent = label("—")
        self.percent.setAlignment(Qt.AlignCenter)
        self.percent.setMinimumWidth(52)
        self.fit_button = button("Fit", "Fit image (Ctrl+0)", self.viewer.fit)
        self.controls = [button("−", "Zoom out", lambda: self.viewer.zoom(0.8)),
                         self.percent, button("+", "Zoom in", lambda: self.viewer.zoom(1.25)),
                         self.fit_button, button("100%", "Native pixels (Ctrl+1)", self.viewer.native)]
        for widget in self.controls:
            bottom.addWidget(widget)
            widget.setEnabled(False)
        bottom.addWidget(self.status, 1)
        root.addWidget(footer)
        self.viewer.zoom_changed.connect(self.show_zoom)
        for key, action in [("Ctrl+O", self.choose), ("Ctrl+0", self.viewer.fit),
                            ("Ctrl+1", self.viewer.native), ("H", self.pan.click),
                            ("Z", self.magnifier.click), ("I", self.toggle_info),
                            ("Tab", self.toggle_focus), ("Ctrl++", lambda: self.viewer.zoom(1.25)),
                            ("Ctrl+-", lambda: self.viewer.zoom(0.8))]:
            QShortcut(key, self, activated=action)

    def make_inspector(self):
        scroll = QScrollArea()
        scroll.setFixedWidth(312)
        scroll.setWidgetResizable(True)
        panel = QWidget(objectName="panel")
        scroll.setWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 12, 20, 20)
        layout.setSpacing(16)
        tabs = QHBoxLayout()
        tab = label("Info", "tab")
        tab.setFixedHeight(46)
        tabs.addWidget(tab)
        tabs.addStretch()
        tabs.addWidget(button("", "Hide image info (I)", self.toggle_info, "panel"))
        layout.addLayout(tabs)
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
        fields.addWidget(label("Spatial calibration", "heading"))
        badge = label("Not set", "warning")
        badge.setStyleSheet("background: #382e23; border-radius: 5px; padding: 6px 12px;")
        fields.addWidget(badge, alignment=Qt.AlignLeft)
        fields.addWidget(label("No verified pixel spacing."))
        self.range_button = button("Display range ▸", "Preview only")
        self.range_button.setCheckable(True)
        fields.addWidget(self.range_button)
        self.range_panel = QWidget()
        form = QFormLayout(self.range_panel)
        form.setContentsMargins(0, 0, 0, 0)
        self.low, self.high = QSpinBox(), QSpinBox()
        for title, spin in [("Minimum", self.low), ("Maximum", self.high)]:
            spin.setRange(0, 65535)
            form.addRow(title, spin)
        form.addRow(button("Full range", "Reset preview", lambda: self.display(0, 65535)),
                    button("Fit intensity", "Use one range for all channels", self.fit_intensity))
        form.addRow(button("Apply to preview", "Source intensities stay unchanged",
                           lambda: self.display(self.low.value(), self.high.value())))
        fields.addWidget(self.range_panel)
        self.details = label()
        details_button = button("TIFF details ▸", "Show TIFF properties")
        details_button.setCheckable(True)
        fields.addWidget(details_button)
        fields.addWidget(self.details)
        for toggle, content in [(details_button, self.details), (self.range_button, self.range_panel)]:
            content.hide()
            toggle.setStyleSheet("text-align: left;")
            toggle.toggled.connect(content.setVisible)
            toggle.toggled.connect(lambda opened, btn=toggle:
                                   btn.setText(btn.text()[:-1] + ("▾" if opened else "▸")))
        self.properties.hide()
        layout.addStretch()
        return scroll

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
        self.inspector.setVisible(not self.focus_mode and self.was_open)

    def choose(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open image", "", "TIFF (*.tif *.tiff *.TIF *.TIFF)")
        if path:
            self.open_path(path)

    def open_path(self, path):
        # Finish decoding before replacing the current image or its controls.
        try:
            if Path(path).suffix.lower() not in (".tif", ".tiff"):
                raise ValueError("Choose a .tif or .tiff image.")
            image = load_image(path)
            frame = preview(image)
        except (OSError, ValueError, MemoryError) as error:
            QMessageBox.warning(self, "Cannot open TIFF", str(error) or "Insufficient memory.")
            return False
        self.image = image
        info = image.info
        for item in self.controls:
            item.setEnabled(True)
        self.viewer.set_frame(frame)
        for item in (self.filename, self.name):
            item.setText(item.fontMetrics().elidedText(info.path.name, Qt.ElideMiddle, 250))
            item.setToolTip(str(info.path))
        self.kind.setText("Single-plane TIFF")
        self.properties.show()
        dims = f"{info.width} × {info.height} px"
        channels = "RGB" if info.channels == 3 else "Grayscale"
        self.summary.setText(f"{dims}    ·    {channels}    ·    {info.bits_per_sample}-bit")
        self.status.setText("Calibration not set")
        self.values["Dimensions"].setText(dims)
        self.values["Channels"].setText(channels)
        self.values["Bit depth"].setText(f"{info.bits_per_sample} bits / channel")
        self.values["Compression"].setText(info.compression.replace("_", " ").title())
        self.details.setText(f"Axes     {info.axes}\nSamples     {info.dtype}\n"
                             f"Photometric     {info.photometric}\nPages     {info.pages}")
        self.inspector.verticalScrollBar().setValue(0)
        self.range_button.setChecked(False)
        self.range_button.setVisible(info.bits_per_sample == 16)
        self.low.setValue(0)
        self.high.setValue(65535)
        self.viewer.setFocus()
        return True

    def fit_intensity(self):
        samples = self.image.pixels
        self.display(int(samples.min()), int(samples.max()))

    def display(self, low, high):
        try:
            frame = preview(self.image, (low, high))
        except (ValueError, MemoryError) as error:
            QMessageBox.warning(self, "Cannot adjust preview", str(error))
            return
        # Preserve zoom and pan while changing only the display lookup table.
        self.viewer.frame = frame
        self.viewer.update()
        self.low.setValue(low)
        self.high.setValue(high)
        note = "" if (low, high) == (0, 65535) else f"Preview {low}–{high}   ·   "
        self.status.setText(note + "Calibration not set")

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) != 1 or not urls[0].isLocalFile():
            QMessageBox.warning(self, "Open image", "Drop one local TIFF at a time.")
            return
        if self.open_path(urls[0].toLocalFile()):
            event.acceptProposedAction()
