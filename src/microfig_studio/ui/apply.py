"""Copy settings from the current image to others, showing every change before it is made."""

from dataclasses import dataclass, replace

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..matching import close, contradictions, differences, fingerprint
from ..rendering import format_length
from ..shots import copy_size
from .theme import px


@dataclass(frozen=True, eq=False)
class Change:
    entry: object
    edits: object
    text: str
    problem: str = ""  # Why nothing can be applied
    caution: bool = False  # Needs a deliberate tick


def size_text(spacing):
    x = format_length(spacing.x)
    if spacing.y == spacing.x:
        return x
    return f"{x} × {format_length(spacing.y) if spacing.y is not None else '?'}"


def length_text(edits):
    if edits.length.strip():
        return f"{edits.length} {edits.unit}"
    preset = edits.length_preset
    return f"auto ({format_length(preset.length)} {preset.unit} too wide)" if preset else "auto"


def mismatch(source, target, *, check_profile=True):
    """Equal dimensions alone do not certify a common acquisition, but recorded differences rule it out."""
    if (target.info.width, target.info.height) != (source.info.width, source.info.height):
        return "different image size"
    profile, candidate = source.edits.profile, source.edits.candidate
    found = differences(source.info, target.info) or (
        contradictions(profile, target.info, candidate) if profile and check_profile else [])
    return "different " + ", ".join(found) if found else ""


def changes(workspace, source, targets, *, size, length, look):
    """Work out the exact result for each target without touching it."""
    result = []
    spacing = source.accepted_spacing if size else None
    for entry in targets:
        edits, updated, parts, kept = source.edits, entry.edits, [], ""
        if look:
            updated = replace(updated, style=edits.style)
        if length:
            updated = replace(updated, length=edits.length, unit=edits.unit, length_preset=edits.length_preset)
        if spacing:
            kept = mismatch(source, entry)
            if not kept:
                updated = copy_size(source, updated, entry.info)
        # The hidden inspector gives the same answer as the live one.
        trial = replace(entry)
        workspace.evaluate(trial, updated)
        after, old = trial.edits, entry.spacing
        caution = False
        if spacing and not kept:
            new = size_text(spacing)
            # Compare actual measurements, including whether Y is known.
            guard = entry.calibration_guard(spacing, edits.profile)
            caution = bool(guard)
            if old != spacing:
                parts.append(f"{size_text(old)} → {new} µm/px" if old else f"{new} µm/px")
            if guard and guard != "different pixel size":
                parts.append(f"replace calibration ({guard})")
            # Without evidence in the source file, the target's own record is the only warning.
            recorded = fingerprint(entry.info).sampling
            if recorded and not fingerprint(source.info).sampling and not close(recorded, spacing):
                caution = True
                parts.append(f"file suggests {size_text(recorded)}")
            if trial.spacing is None:
                caution = True
                parts.append("confirm on that image")
        if length_text(entry.edits) != length_text(after):
            parts.append(f"bar {length_text(entry.edits)} → {length_text(after)}")
        if look and entry.edits.style != after.style:
            parts.append("appearance")
        if kept:
            parts.append(f"pixel size kept ({kept})")
        problem = ""
        if after == entry.edits:
            problem = kept.capitalize() if kept else "Already the same"
        elif trial.spacing and after.visible and not trial.patch:
            problem = trial.reason
            field = trial.spacing.x * entry.info.width
            if "exceeds" in problem:
                problem = f"The {length_text(after)} bar is wider than this image ({format_length(float(f'{field:.4g}'))} µm)"
        result.append(Change(entry, after, "  ·  ".join(parts) or "calibration source", problem, caution))
    return result


class ApplyDialog(QDialog):
    def __init__(self, workspace, source, targets):
        super().__init__(workspace.owner)
        workspace.capture()
        self.workspace, self.source, self.targets = workspace, source, targets
        self.setWindowTitle("Apply to other images")
        self.resize(px(880), px(560))
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel(f"Copy from {source.info.path.name}", objectName="heading")
        title.setTextFormat(Qt.PlainText)
        layout.addWidget(title)
        spacing = source.accepted_spacing
        self.size = QCheckBox(f"Pixel size  ({size_text(spacing)} µm/px)" if spacing else
                              "Pixel size  (apply calibration on the current image first)")
        self.size.setEnabled(spacing is not None)
        self.length = QCheckBox(f"Bar length  ({length_text(source.edits)})")
        self.look = QCheckBox("Appearance")
        self.length.setChecked(True)
        self.look.setChecked(True)
        for box in (self.size, self.length, self.look):
            layout.addWidget(box)
            box.toggled.connect(self.refresh)
        self.caution = QLabel("Copy a pixel size only between images taken with the same setup and zoom. "
                              "Files often cannot show the difference.", objectName="warning")
        self.caution.setWordWrap(True)
        layout.addWidget(self.caution)
        self.rows = QTreeWidget()
        self.rows.setHeaderLabels(["Image", "Change"])
        self.rows.setRootIsDecorated(False)
        self.rows.setSelectionMode(QAbstractItemView.NoSelection)
        self.rows.setFocusPolicy(Qt.NoFocus)
        self.rows.header().setSectionResizeMode(QHeaderView.Interactive)
        self.rows.header().resizeSection(0, px(250))
        self.excluded = set()
        self.changes = []
        self.rows.itemChanged.connect(self.selection_changed)
        layout.addWidget(self.rows, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.go = buttons.addButton("Apply", QDialogButtonBox.AcceptRole)
        self.go.setObjectName("action")
        self.go.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self):
        self.caution.setVisible(self.size.isChecked())
        # A checked amber row stays approved while the same replacement is in view.
        # Turning pixel size off drops the approval before it can be proposed again.
        approved = {change.entry for change in self.chosen() if change.caution}
        self.changes = changes(self.workspace, self.source, self.targets, size=self.size.isChecked(),
                               length=self.length.isChecked(), look=self.look.isChecked())
        with QSignalBlocker(self.rows):
            self.rows.clear()
            for change in self.changes:
                row = QTreeWidgetItem([self.workspace.label(change.entry), change.problem or change.text])
                row.setToolTip(0, str(change.entry.info.path))
                row.setToolTip(1, row.text(1))
                if change.problem:
                    row.setFlags(row.flags() & ~Qt.ItemIsUserCheckable)
                # Replacing or contradicting a pixel size always needs a deliberate tick.
                unchecked = (change.problem or change.entry in self.excluded
                             or (change.caution and change.entry not in approved))
                row.setCheckState(0, Qt.Unchecked if unchecked else Qt.Checked)
                color = "#a2aebb" if change.problem else "#f1be75" if change.caution else "#e9eef3"
                for column in (0, 1):
                    row.setForeground(column, QColor(color))
                self.rows.addTopLevelItem(row)
        self.count()

    def selection_changed(self, row, column):
        # Refresh blocks signals, so only an explicit tick can undo a user's exclusion.
        entry = self.changes[self.rows.indexOfTopLevelItem(row)].entry
        if row.checkState(0) == Qt.Checked:
            self.excluded.discard(entry)
        else:
            self.excluded.add(entry)
        self.count()

    def chosen(self):
        return [c for i, c in enumerate(self.changes) if self.rows.topLevelItem(i).checkState(0) == Qt.Checked]

    def count(self, *_):
        number = len(self.chosen())
        self.go.setEnabled(number > 0)
        self.go.setText(f"Apply to {number} image{'' if number == 1 else 's'}" if number else "Apply")

    def accept(self):
        for change in self.chosen():
            self.workspace.evaluate(change.entry, change.edits)
            self.workspace.paint_row(change.entry)
        self.workspace.link()
        self.workspace.owner.update_annotation()
        super().accept()
