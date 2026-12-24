"""Copy settings from the current image to others, showing every change before it is made."""

from dataclasses import dataclass, replace

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
)

from ..calibration import CalibrationProfile
from ..matching import close, contradictions, fingerprint
from ..rendering import format_length


@dataclass(frozen=True, eq=False)
class Change:
    entry: object
    edits: object
    text: str
    problem: str = ""  # Why nothing can be applied
    caution: bool = False  # Needs a deliberate tick


def size_text(spacing):
    if spacing.y is None or spacing.y == spacing.x:
        return f"{spacing.x:.6g}"
    return f"{spacing.x:.6g} × {spacing.y:.6g}"


def length_text(edits):
    return f"{edits.length} {edits.unit}" if edits.length.strip() else "auto"


def mismatch(source, target):
    """Equal dimensions alone do not certify a common acquisition, but recorded differences rule it out."""
    if (target.info.width, target.info.height) != (source.info.width, source.info.height):
        return "different image size"
    profile, candidate = source.edits.profile, source.edits.candidate
    proof = CalibrationProfile("Current", "", source.spacing, "Current", fingerprint=fingerprint(source.info))
    found = contradictions(proof, target.info) or (contradictions(profile, target.info, candidate) if profile else [])
    return "different " + ", ".join(found) if found else ""


def changes(workspace, source, targets, *, size, length, look):
    """Work out the exact result for each target without touching it."""
    result = []
    for entry in targets:
        edits, updated, parts, kept = source.edits, entry.edits, [], ""
        if look:
            updated = replace(updated, style=edits.style)
        if length:
            updated = replace(updated, length=edits.length, unit=edits.unit)
        if size and source.spacing:
            kept = mismatch(source, entry)
            if not kept:
                candidate = replace(edits.candidate, image=entry.info) if edits.candidate else None
                if candidate and not edits.profile:
                    # A measurement copied from another image is not local OME evidence.
                    candidate = replace(candidate, source="Shared calibration")
                updated = replace(updated, profile=edits.profile, candidate=candidate, pending=True,
                                  x=edits.x, y=edits.y, split=edits.split, pixel_unit=edits.pixel_unit)
        # The hidden inspector gives the same answer as the live one.
        trial = replace(entry)
        workspace.evaluate(trial, updated)
        after, old = trial.edits, entry.spacing
        caution = False
        if size and source.spacing and not kept:
            new = size_text(source.spacing)
            caution = bool(old) and size_text(old) != new
            if caution or not old:
                parts.append(f"{size_text(old)} → {new} µm/px" if old else f"{new} µm/px")
            # Without evidence in the source file, the target's own record is the only warning.
            recorded = fingerprint(entry.info).sampling
            if recorded and not fingerprint(source.info).sampling and not close(recorded, source.spacing):
                caution = True
                parts.append(f"file suggests {size_text(recorded)}")
            if trial.spacing is None:
                parts.append("confirm on that image")
        if length and length_text(entry.edits) != length_text(after):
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
        self.resize(800, 520)
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        title = QLabel(f"Copy from {source.info.path.name}", objectName="heading")
        title.setTextFormat(Qt.PlainText)
        layout.addWidget(title)
        spacing = source.spacing
        self.size = QCheckBox(f"Pixel size  ({size_text(spacing)} µm/px)" if spacing else
                              "Pixel size  (set it on the current image first)")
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
        self.rows.header().resizeSection(0, 230)
        self.rows.itemChanged.connect(self.count)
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
                row.setCheckState(0, Qt.Unchecked if change.problem or change.caution else Qt.Checked)
                color = "#a2aebb" if change.problem else "#f1be75" if change.caution else "#e9eef3"
                for column in (0, 1):
                    row.setForeground(column, QColor(color))
                self.rows.addTopLevelItem(row)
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
        super().accept()
