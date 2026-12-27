"""Show which saved profile fits the open image, and why."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..matching import agreement, lens_label, rescanned
from ..rendering import format_length

HISTORY = {"crop": "Smaller area, same pixel size", "resize": "Same field, other pixel count",
           "crop_resize": "Smaller area, resized"}


def preset_text(preset):
    if preset is None:
        return "No linked preset"
    length = f" · {format_length(preset.length)} {preset.unit}" if preset.length is not None else ""
    return f"Preset · {preset.name}{length}"


def two_lines(name, metrics, width):
    """Split a name after the microscope, or at the last word that fits."""
    if " · " in name:
        head, _, rest = name.partition(" · ")
        return head, rest
    head = name
    while metrics.horizontalAdvance(head) > width and " " in head:
        head = head.rpartition(" ")[0]
    return head, name[len(head):].strip()


class ElidedLabel(QLabel):
    """One line that shortens to the available width. The tooltip has the full text."""

    def __init__(self, role=""):
        super().__init__(objectName=role)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.full = ""

    def show_text(self, text):
        self.full = text
        self.setVisible(bool(text))
        self.shorten()

    def shorten(self):
        # Shorten the middle. The end holds the scan size or bar length.
        self.ensurePolished()
        shown = self.fontMetrics().elidedText(self.full, Qt.ElideMiddle, self.width())
        self.setText(shown)
        self.setToolTip(self.full if shown != self.full else "")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.shorten()


class ProfileCard(QFrame):
    """One of three states: a profile in use, a choice to make, or nothing saved yet."""

    chosen = Signal(object)

    def __init__(self):
        super().__init__(objectName="card")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)
        self.name = ""
        self.title, self.subtitle = ElidedLabel("heading"), ElidedLabel()
        self.reason = QLabel(objectName="muted")
        self.reason.setTextFormat(Qt.PlainText)
        self.reason.setWordWrap(True)
        self.preset = ElidedLabel("muted")
        names = QVBoxLayout()
        names.setSpacing(2)
        names.addWidget(self.title)
        names.addWidget(self.subtitle)
        layout.addLayout(names)
        layout.addWidget(self.reason)
        layout.addWidget(self.preset)
        self.options = QWidget()
        self.grid = QGridLayout(self.options)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.buttons, self.names, self.columns = [], [], 1
        layout.addWidget(self.options)
        row = QHBoxLayout()
        self.browse = QPushButton("Browse…", objectName="action")
        self.browse.setToolTip("Search, manage and import profiles")
        self.save = QPushButton("Save as profile…", objectName="action")
        self.save.setToolTip("Recognise this setup the next time you open an image from it")
        row.addWidget(self.browse)
        row.addWidget(self.save)
        layout.addLayout(row)

    def show_name(self):
        """Give the microscope and the acquisition a line each, instead of wrapping."""
        self.title.ensurePolished()
        head, rest = two_lines(self.name, self.title.fontMetrics(), self.inner_width())
        self.title.show_text(head)
        self.subtitle.show_text(rest)

    def inner_width(self):
        margins = self.layout().contentsMargins()
        return self.width() - margins.left() - margins.right()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.show_name()
        self.shorten_buttons()

    def shorten_buttons(self):
        for button, name in zip(self.buttons, self.names):
            if self.columns == 1:
                button.setText(button.fontMetrics().elidedText(
                    name, Qt.ElideMiddle, self.inner_width() - 28))

    def offer(self, profiles):
        for button in self.buttons:
            self.grid.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.buttons = []
        # Short objective labels fit side by side, but only when they tell setups apart.
        names = [lens_label(p.objective) for p in profiles]
        if len(names) == 1 or len(set(names)) < len(names) or not all(0 < len(n) <= 13 for n in names):
            names = [p.name for p in profiles]
        self.names = names
        longest = max(map(len, names), default=0)
        self.columns = columns = 3 if longest <= 6 else 2 if longest <= 13 else 1
        for i, (name, profile) in enumerate(zip(names, profiles)):
            button = QPushButton(name, objectName="action")
            button.setToolTip(f"{profile.name} · {format_length(profile.spacing.x)} µm/px")
            button.clicked.connect(lambda checked=False, p=profile: self.chosen.emit(p))
            if columns == 1:
                button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # Never widen the panel
            self.grid.addWidget(button, i // columns, i % columns)
            self.buttons.append(button)
        self.shorten_buttons()
        self.options.setVisible(bool(profiles))

    def refresh(self, info, matches, profile, preset, candidate, *, pending, spacing):
        """Describe the state of the open image without changing it."""
        color = ""
        offered = ()
        if profile:
            self.name = profile.name if pending else f"✓ {profile.name}"
            color = "#f1be75" if pending else "#73e3cc"
            agreed = agreement(profile, info)
            why = "Not confirmed" if pending else (
                "Matched by " + " and ".join(filter(None, (", ".join(agreed[:-1]), agreed[-1]))) if profile in matches.exact else "Chosen by you")
            if candidate and candidate.history != "unchanged":
                why += f" · {HISTORY[candidate.history]}"
            self.reason.setText(why)
        elif matches.exact or matches.possible:
            offered = matches.exact or matches.possible
            size = info.width, info.height
            if matches.exact:
                why = "This saved setup matches the file." if len(offered) == 1 else \
                    "Several saved setups match this file."
            elif all(rescanned(p, info) for p in offered):
                why = f"Same field of view, but this scan is {size[0]} × {size[1]} px."
            elif all(p.reference_size != size for p in offered):
                why = "The setup fits, but the image size differs."
            elif info.acquisition.device and not info.acquisition.objective:
                why = f"The file only identifies the camera ({info.acquisition.device})."
            else:
                why = "The file does not record enough to be sure."
            self.name = "Which setup is this?"
            self.reason.setText(why)
        else:
            self.name = "No saved profile fits"
            self.reason.setText("Save this setup to recognise it next time." if spacing else
                                "Set the pixel size below, then save it as a profile.")
        for line in (self.title, self.subtitle):
            line.setStyleSheet(f"color: {color};" if color else "")
        self.show_name()
        self.preset.show_text(preset_text(preset) if profile else "")
        self.offer(offered)
        self.browse.setText("Change…" if profile else "Browse…")
        self.save.setText("Save as new…" if profile else "Save as profile…")
        self.save.setEnabled(spacing is not None)
