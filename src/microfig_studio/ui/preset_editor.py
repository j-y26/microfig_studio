"""Edit a saved scale bar preset beside a live preview, without touching the open image."""

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QVBoxLayout, QWidget,
)

from ..calibration import Spacing, convert_length
from ..models import ImageInfo
from ..profiles import Preset
from ..rendering import LENGTHS
from .editor import ScaleBarEditor, number
from .theme import fix, px

# A plain image to draw on. The field follows the bar length, so any length fits.
SAMPLE = ImageInfo(Path("sample"), 2048, 1536, 3, 1, "uint8", 8, "RGB", "NONE", "YXS", None, "NONE", None)
AUTO_FIELD = 100  # In the unit of the preset


def current_preset(editor, name, key=None):
    """The look in an editor. Keep the bar length only when the user typed one."""
    text = editor.length.text().strip()
    preset = Preset(name, editor.style_settings(), number(text, "length") if text else None, editor.unit)
    return replace(preset, profile_id=key) if key else preset


class Preview(QWidget):
    """The sample image with the bar, as large as the space allows."""

    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.setMinimumSize(px(400), px(300))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def paper(self):
        """A plain background on which the bar, or the box behind it, stands out."""
        style = self.editor.style_settings()
        r, g, b, _ = style.background or style.color
        light = 0.299 * r + 0.587 * g + 0.114 * b > 140
        return QColor("#2b323b" if light else "#c9d0d8")

    def paintEvent(self, event):
        scale = min(self.width() / SAMPLE.width, self.height() / SAMPLE.height)
        width, height = SAMPLE.width * scale, SAMPLE.height * scale
        left, top = (self.width() - width) / 2, (self.height() - height) / 2
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.SmoothPixmapTransform)
            painter.fillRect(QRectF(left, top, width, height), self.paper())
            patch = self.editor.annotation
            if patch:
                h, w = patch.rgba.shape[:2]
                layer = QImage(patch.rgba.data, w, h, w * 4, QImage.Format_RGBA8888)
                # Averaging first keeps thin bars and small text even when the preview is much smaller.
                size = max(1, round(w * scale * self.devicePixelRatioF())), max(1, round(h * scale * self.devicePixelRatioF()))
                layer = layer.scaled(*size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                painter.drawImage(QRectF(left + patch.x * scale, top + patch.y * scale, w * scale, h * scale), layer)


class PresetDialog(QDialog):
    """Change the name, length and look of a preset. Open images keep the look they have."""

    def __init__(self, window, preset):
        super().__init__(window)
        self.window, self.item = window, preset
        self.setWindowTitle("Edit scale bar preset")
        room = self.screen().availableSize()
        self.resize(min(px(900), room.width()), min(px(640), room.height()))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(14)
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(QLabel("Name"))
        self.name = QLineEdit(preset.name)
        row.addWidget(self.name, 1)
        self.copy_button = QPushButton("Copy from open image", objectName="action")
        self.copy_button.setEnabled(window.image is not None)
        self.copy_button.setAutoDefault(False)
        self.copy_button.clicked.connect(self.copy_image)
        row.addWidget(self.copy_button)
        layout.addLayout(row)

        body = QHBoxLayout()
        body.setSpacing(18)
        layout.addLayout(body, 1)
        self.editor = ScaleBarEditor()
        self.editor.visible_bar.hide()  # Belongs to an image, not to a look
        panel = QWidget(objectName="panel")
        inside = QVBoxLayout(panel)
        inside.setContentsMargins(16, 14, 16, 14)
        inside.addWidget(self.editor)
        inside.addStretch()
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidgetResizable(True)
        scroll.setWidget(panel)
        fix(scroll, 344)
        body.addWidget(scroll)
        side = QVBoxLayout()
        self.preview = Preview(self.editor)
        side.addWidget(self.preview, 1)
        note = QLabel(f"Sample image, {SAMPLE.width} × {SAMPLE.height} px", objectName="muted", alignment=Qt.AlignCenter)
        side.addWidget(note)
        body.addLayout(side, 1)

        self.editor.reset_image(SAMPLE)
        self.editor.apply_preset(preset, sample=True)
        self.editor.changed.connect(self.draw)
        self.draw()
        self.original = preset
        self.opened = current_preset(self.editor, "")
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.store)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def copy_image(self):
        """Copy into the preview only. The sample's previous field must not limit the new length."""
        try:
            source = current_preset(self.window.editor, self.item.name)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot copy scale bar", str(error))
            return
        self.editor.apply_preset(source, sample=True)
        self.original = source
        self.opened = current_preset(self.editor, "")

    def draw(self):
        """Fit the sample field to the length, so the bar always spans a fifth of it."""
        editor = self.editor
        try:
            text = editor.length.text().strip()
            field = convert_length(5 * number(text, "length") if text else AUTO_FIELD, editor.unit)
            spacing = Spacing(field / SAMPLE.width, field / SAMPLE.width)
        except (ValueError, OverflowError):
            spacing = editor.spacing or Spacing(1, 1)  # The editor explains what is wrong
        if spacing != editor.spacing:
            editor.set_spacing(spacing)  # Draws again
            return
        editor.message.setVisible(editor.annotation is None)
        self.preview.update()

    def edited(self):
        """The preset as shown. What was not touched keeps its exact value, which the controls may round."""
        name = self.name.text().strip()
        if not name:
            raise ValueError("Enter a name.")
        shown, old = current_preset(self.editor, name), self.original
        # Spin boxes round independently. A change of size units converts every dimension together.
        changes = {k: value for k, value in vars(shown.style).items()
                   if value != getattr(self.opened.style, k)
                   or (k in LENGTHS and shown.style.sizing != self.opened.style.sizing)}
        style = replace(old.style, **changes)
        same = (shown.length, shown.unit) == (self.opened.length, self.opened.unit)
        return replace(self.item, name=name, style=style, length=old.length if same else shown.length,
                       unit=old.unit if same else shown.unit)

    def store(self):
        try:
            item = self.edited()
            settings = self.window.settings.put(item)
        except ValueError as error:
            QMessageBox.warning(self, "Cannot save", str(error))
            return
        if self.window.save_settings(settings):
            self.item = item
            self.window.show_profile()  # The card names the preset
            self.accept()
