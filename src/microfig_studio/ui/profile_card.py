"""Show which saved profile fits the open image, and why."""

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from ..matching import agreement, lens_label, offers
from ..rendering import format_length

HISTORY = {"crop": "Smaller area, same pixel size", "resize": "Same field, other pixel count",
           "crop_resize": "Smaller area, resized"}


def preset_text(preset):
    if preset is None:
        return "No linked preset"
    length = f" · {format_length(preset.length)} {preset.unit}" if preset.length is not None else ""
    return f"Preset · {preset.name}{length}"


def two_lines(name, metrics, width):
    """Split a name after the last part that fits, or a message after the last word."""
    mark = " · " if " · " in name else " "
    head = name
    while metrics.horizontalAdvance(head) > width and mark in head:
        head = head.rpartition(mark)[0]
    return head, name[len(head):].removeprefix(mark).strip()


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
    adding = Signal(object)  # The profile to start from, or None
    cropped = Signal(object)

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
        self.length_note = QLabel(objectName="muted")
        self.length_note.setWordWrap(True)
        layout.addWidget(self.length_note)
        self.options = QWidget()
        self.grid = QGridLayout(self.options)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(6)
        self.buttons, self.names, self.columns = [], [], 1
        layout.addWidget(self.options)
        self.actions = row = QHBoxLayout()
        self.browse = QPushButton("Browse…", objectName="action")
        self.browse.setToolTip("Search, manage and import profiles")
        self.save = QPushButton("Save profile…", objectName="action")
        row.addWidget(self.browse)
        row.addWidget(self.save)
        layout.addLayout(row)
        self.crop = QPushButton("This is a crop…", objectName="disclosure")
        self.crop.setToolTip("Use a saved profile for a smaller area or a resized image")
        layout.addWidget(self.crop)
        self.start, self.adds = None, False
        self.save.clicked.connect(lambda: self.adding.emit(self.start))
        self.crop.clicked.connect(lambda: self.cropped.emit(self.start))

    def show_name(self):
        """Use a second line where needed, so a long microscope name cannot hide the objective."""
        self.title.ensurePolished()
        head, rest = two_lines(self.name, self.title.fontMetrics(), self.inner_width())
        self.title.show_text(head)
        self.subtitle.show_text(rest)

    def minimumSizeHint(self):
        """Fit the panel instead of widening it. The buttons below adapt to the width."""
        return QSize(0, super().minimumSizeHint().height())

    def stack_actions(self):
        """Put the two buttons above each other only when they do not fit side by side."""
        shown = [b for b in (self.browse, self.save) if not b.isHidden()]
        needed = sum(b.sizeHint().width() for b in shown) + self.actions.spacing() * (len(shown) - 1)
        self.actions.setDirection(QHBoxLayout.TopToBottom if needed > self.inner_width() else QHBoxLayout.LeftToRight)

    def inner_width(self):
        margins = self.layout().contentsMargins()
        return self.width() - margins.left() - margins.right()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.show_name()
        self.arrange_buttons()
        self.stack_actions()

    def arrange_buttons(self):
        """Use as many equal columns as the measured names allow, or one with shortened names."""
        longest = max(map(len, self.names), default=0)
        most = 3 if longest <= 6 else 2 if longest <= 13 else 1
        for button, name in zip(self.buttons, self.names):
            button.setText(name)
            button.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        widest = max((b.sizeHint().width() for b in self.buttons), default=0)
        gap = self.grid.spacing()
        self.columns = next((n for n in range(most, 1, -1) if n * (widest + gap) - gap <= self.inner_width()), 1)
        for i, button in enumerate(self.buttons):
            if self.columns == 1:
                button.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)  # Never widen the panel
            self.grid.addWidget(button, i // self.columns, i % self.columns)
        self.shorten_buttons()

    def shorten_buttons(self):
        for button, name in zip(self.buttons, self.names):
            if self.columns == 1:
                metrics, width = button.fontMetrics(), self.inner_width() - 28
                button.setText("\n".join(metrics.elidedText(line, Qt.ElideMiddle, width)
                                         for line in two_lines(name, metrics, width) if line))

    def show_length(self, text):
        """Say why the bar does not have the length of its preset. Empty when it has."""
        self.length_note.setText(text)
        self.length_note.setVisible(bool(text))

    def offer(self, profiles, title):
        for button in self.buttons:
            self.grid.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.buttons = []
        names = [title(p) for p in profiles]
        if len(set(names)) < len(names):  # The same objective on several microscopes
            names = [f"{n} · {p.instrument or p.collection}" for n, p in zip(names, profiles)]
        self.names = names
        for name, profile in zip(names, profiles):
            button = QPushButton(name, objectName="action")
            button.setToolTip(f"{title(profile)} · {profile.instrument or 'Unknown microscope'} · {format_length(profile.spacing.x)} µm/px")
            button.clicked.connect(lambda checked=False, p=profile: (self.adding if self.adds else self.chosen).emit(p))
            self.buttons.append(button)
        self.arrange_buttons()
        self.options.setVisible(bool(profiles))

    def refresh(self, info, matches, profile, title, preset, candidate, *, pending, spacing):
        """Describe the state of the open image without changing it."""
        color = ""
        offered, self.start, self.adds = (), None, False
        size = f"{info.width} × {info.height}"
        choose, starts = offers(matches, info)
        if profile:
            self.name = ("" if pending else "✓ ") + title(profile)
            color = "#f1be75" if pending else "#73e3cc"
            agreed = agreement(profile, info)
            why = "Not confirmed" if pending else (
                "Matched by " + " and ".join(filter(None, (", ".join(agreed[:-1]), agreed[-1])))
                if profile in matches.exact else "Applied to this image")
            if candidate and candidate.history != "unchanged":
                why += f" · {HISTORY[candidate.history]}"
            self.reason.setText(why)
        elif choose:
            offered = choose
            if matches.exact:
                why = "This saved setup matches the file." if len(offered) == 1 else \
                    "Several saved setups match this file."
            elif info.acquisition.device and not info.acquisition.objective:
                why = f"The file only identifies the camera ({info.acquisition.device})."
            else:
                why = "The file does not record enough to be sure."
            self.name = "Which setup is this?"
            self.reason.setText(why)
        elif starts:
            self.adds = True
            if len(starts) == 1:
                self.start = starts[0]
                self.name = f"No profile for {size} yet"
                self.reason.setText(f"{title(self.start)} is saved at another image size.")
            else:
                offered = starts
                self.name = "Which objective?"
                self.reason.setText(f"No profile for {size} yet. Choose one to start from.")
        else:
            self.name = "No saved profile fits"
            self.reason.setText("Save this setup to recognise it next time." if spacing else
                                "Set the pixel size below, then save it as a profile.")
        for line in (self.title, self.subtitle):
            line.setStyleSheet(f"color: {color};" if color else "")
        self.show_name()
        self.preset.show_text(preset_text(preset) if profile else "")
        # Without a profile for this size, its objective is the choice. Its other sizes only confuse.
        self.offer(offered, (lambda p: lens_label(p.objective) or title(p)) if self.adds else title)
        self.crop.setVisible(self.adds)
        self.browse.setText("Change…" if profile else "Browse…")
        # The one thing left to do gets the whole row.
        self.browse.setVisible(self.start is None)
        self.save.setText("Add this size…" if self.start else "Save as new…" if profile else "Save profile…")
        self.save.setToolTip(f"Save a profile for {size}, with a calculated pixel size" if self.start else
                             "Recognise this setup the next time you open an image from it")
        self.save.setEnabled(self.start is not None or spacing is not None)
        self.stack_actions()
