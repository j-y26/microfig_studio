"""Every open image and its unexported edits. Retain settings, small patches and as many images as memory allows."""

from dataclasses import dataclass, field, replace
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QItemSelectionModel, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QLabel, QMenu, QMessageBox, QPushButton, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from ..calibration import Calibration, CalibrationProfile, Candidate, Spacing
from .. import image_io
from ..image_io import file_digest, load_image
from ..matching import close, contradictions, differences, find, offers
from ..models import ImageInfo
from ..profiles import Preset
from ..rendering import Annotation, Style
from ..shots import copy_size, follow, group, links, member_name, shot_name
from .apply import ApplyDialog, mismatch
from .editor import CalibrationEditor, ScaleBarEditor
from .export import ExportDialog, report_dialog
from .jobs import Job, run_job
from .theme import fix, px
from .viewer import thumbnail


CHANGED = "The file changed on disk. Open it again to use the new version."


def stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ino


@dataclass(frozen=True)
class Edits:
    """Keep incomplete text and pending conflicts as well as accepted measurements."""
    style: Style
    length: str = ""
    unit: str = "µm"
    visible: bool = True
    profile: CalibrationProfile | None = None
    candidate: Candidate | None = None
    pending: bool = False
    x: str = ""
    y: str = ""
    split: bool = False
    pixel_unit: str = "µm/px"
    review_ome: bool = False
    manual_draft: bool = False
    length_preset: Preset | None = None  # Keep the requested length even while this image uses Auto

    @classmethod
    def read(cls, panel, bar):
        return cls(bar.style_settings(), bar.length.text(), bar.unit, bar.visible_bar.isChecked(),
                   panel.profile, panel.pending or panel.candidate, bool(panel.pending),
                   panel.x.text(), panel.y.text(), panel.non_square.isChecked(), panel.units.currentText(),
                   panel.reviewing_ome, panel.manual_draft, bar.length_preset)

    def restore(self, panel, bar):
        bar.units.setCurrentText(self.unit)
        bar.length.setText(self.length)
        bar.length_preset = self.length_preset
        bar.visible_bar.setChecked(self.visible)
        bar.apply_style(self.style)
        panel.units.setCurrentText(self.pixel_unit)
        if self.candidate:
            panel.apply_profile(self.profile, self.candidate, review=self.review_ome, manual_draft=self.manual_draft)
            # A confirmation belongs to this exact file and edit only.
            if panel.pending and not self.pending:
                panel.confirm_override()
        else:
            panel.non_square.setChecked(self.split)
            panel.x.setText(self.x)
            panel.y.setText(self.y)
            panel.validate(applied=not self.manual_draft)


@dataclass(eq=False)
class Shot:
    """Images that share settings. Its members are the entries that refer to it."""
    expanded: bool = True
    selected: bool = False
    row: QTreeWidgetItem = field(default=None, repr=False)
    confirmed: set["Entry"] = field(default_factory=set, repr=False)  # Entries explicitly grouped together
    conflict: str = ""


@dataclass(eq=False)
class Entry:
    info: ImageInfo
    version: tuple
    defaults: Edits  # The look on screen when this image was opened
    digest: bytes
    edits: Edits = None
    saved: Edits = None  # As opened or last exported
    spacing: Spacing | None = None  # Live preview, including valid manual drafts
    patch: Annotation | None = None
    reason: str = ""
    result: str = ""
    limits: tuple | None = None
    depth: int = 16
    icon: QIcon = field(default=None, repr=False)
    shot: Shot | None = None
    alone: bool = False  # Taken out of a group by hand
    row: QTreeWidgetItem = field(default=None, repr=False)

    @property
    def changed(self):
        return self.edits != self.saved

    @property
    def accepted_spacing(self):
        """Only applied measurements may leave the preview, even when a draft renders a bar."""
        if self.edits.manual_draft or self.edits.pending or self.edits.review_ome:
            return None
        return self.spacing

    @property
    def ready(self):
        return self.patch is not None and self.accepted_spacing is not None

    def calibration_guard(self, spacing, profile):
        """Preserve a sibling's decision or work in progress during one-click application."""
        edits = self.edits
        if edits.pending:
            return "awaiting confirmation"
        if self.accepted_spacing is None:
            if not edits.review_ome and (edits.x or edits.y or edits.split):
                return "unfinished calibration"
        elif self.accepted_spacing != spacing:
            return "different pixel size"
        elif edits.profile and (not profile or edits.profile.profile_id != profile.profile_id):
            return "different profile"
        return ""

    def capture(self, panel, bar):
        edits = Edits.read(panel, bar)
        if edits != self.edits:
            self.result = ""
        self.edits, self.patch, self.spacing = edits, bar.annotation, bar.spacing
        self.reason = "Confirm size" if panel.pending else (
            "Needs pixel size" if not bar.spacing else bar.message.text())

    def check(self, image=None):
        if stamp(self.info.path) != self.version or (image is not None and image.digest != self.digest):
            raise ValueError(CHANGED)


class Recent:
    """Decoded images kept for quick switching, as far as free memory allows. The last one viewed is on screen."""

    def __init__(self):
        self.images = {}  # By path, viewed longest ago first

    def get(self, path):
        return self.images.get(path)

    def put(self, path, image, *, release=True):
        """Without release, add the image only if there is room."""
        self.images.pop(path, None)
        if release or self.size() + image.pixels.nbytes <= image_io.keep_limit(self.size()):
            self.images[path] = image
        if release:
            self.trim()

    def size(self):
        return sum(image.pixels.nbytes for image in self.images.values())

    def make_room(self, need, current):
        """Release only inactive images, oldest first. The viewer still owns the current pixels."""
        free = image_io.free_memory()
        if free is None or free >= need:
            return
        for path in list(self.images):
            if path != current:
                del self.images[path]
                free = image_io.free_memory()
                if free is None or free >= need:
                    break

    def trim(self, need=0):
        """Release the oldest images until the rest fits and the needed bytes are free. Keep the last one."""
        while len(self.images) > 1:
            free = image_io.free_memory()
            if self.size() <= image_io.keep_limit(self.size()) and (free is None or need <= free):
                break
            del self.images[next(iter(self.images))]


class ImageList(QTreeWidget):
    """The arrow of a shot folds it without changing the selection."""

    def fold(self, event):
        row = self.itemAt(event.position().toPoint())
        if event.button() != Qt.LeftButton or not row or not row.childCount() or event.position().x() >= px(28):
            return False
        row.setExpanded(not row.isExpanded())
        return True

    def mousePressEvent(self, event):
        if not self.fold(event):
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if not self.fold(event):
            super().mouseDoubleClickEvent(event)


class Workspace(QWidget):
    def __init__(self, window):
        super().__init__(objectName="images")
        self.owner = window
        self.entries = []
        self.current = None
        self.recent = Recent()
        self.busy = False
        self.linked = {}  # What each member of the current shot shares with the current image
        fix(self, 280)
        layout = QVBoxLayout(self)
        self.title = QLabel("Images", objectName="heading")
        layout.addWidget(self.title)
        self.rows = ImageList()
        self.rows.setColumnCount(2)
        self.rows.setHeaderHidden(True)
        self.rows.setRootIsDecorated(False)
        self.rows.setIndentation(12)
        self.rows.header().setStretchLastSection(False)
        self.rows.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.rows.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.rows.header().setMinimumSectionSize(24)
        self.rows.setSelectionMode(QAbstractItemView.ExtendedSelection)
        fix(self.rows, icon=44)
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.rows.setToolTip("Click to work on an image. Ctrl- or Shift-click to select several.")
        self.rows.setContextMenuPolicy(Qt.CustomContextMenu)
        self.rows.customContextMenuRequested.connect(self.show_menu)
        self.rows.currentItemChanged.connect(self.row_changed)
        self.rows.itemSelectionChanged.connect(self.select_shots)
        self.rows.itemExpanded.connect(self.folded)
        self.rows.itemCollapsed.connect(self.folded)
        QShortcut(QKeySequence.Delete, self.rows, activated=lambda: self.close_entries(self.selected()),
                  context=Qt.WidgetShortcut)
        layout.addWidget(self.rows)
        self.apply_button = QPushButton("Apply to all…", objectName="action")
        self.apply_button.setToolTip("Copy settings from the current image. Shows every change first.")
        self.apply_button.clicked.connect(lambda: self.apply())
        layout.addWidget(self.apply_button)
        # Use the same widgets offscreen so validation, unit conversion, profile
        # conflicts and grayscale colors agree exactly with the live inspector.
        self.panel, self.bar = CalibrationEditor(), ScaleBarEditor()
        for widget in (self.panel, self.bar):
            widget.setParent(self)
            widget.hide()
        self.panel.spacing_changed.connect(
            lambda size: self.bar.set_spacing(size, self.panel.candidate, pending=self.panel.pending))
        self.update_actions()

    @property
    def active(self):
        return self.entries.index(self.current) if self.current else -1

    def matches(self, entry):
        settings = self.owner.settings
        return find(settings.profiles, entry.info)

    def evaluate(self, entry, edits=None, *, automatic=None, preset=False):
        panel, bar = self.panel, self.bar
        bar.reset_image(entry.info)
        panel.reset_image(entry.info)
        if edits is None:
            edits = entry.defaults
            if automatic:
                candidate = automatic.for_image(entry.info, history="unchanged")
                edits = replace(edits, profile=automatic, candidate=candidate, pending=True)
                preset = True
            elif panel.detected:
                edits = replace(edits, candidate=panel.detected, review_ome=True)
        edits.restore(panel, bar)
        look = self.owner.settings.preset(edits.profile) if preset else None
        if look:
            bar.apply_preset(look, edits.candidate.spacing)
        entry.capture(panel, bar)

    def automatic_profiles(self):
        """Resolve saved profiles together after shot membership is known."""
        matches = {e: self.matches(e) for e in self.entries}
        profiles = {e: m.exact[0] for e, m in matches.items() if not e.shot and len(m.exact) == 1}
        for shot in self.shots():
            members = self.members(shot)
            shot.confirmed.intersection_update(members)
            exact = {p.profile_id: p for e in members for p in matches[e].exact}
            shot.conflict = ""
            if len(exact) > 1:
                names = sorted(self.owner.settings.title(p) for p in exact.values())
                shot.conflict = "Shot has conflicting profile matches · " + ", ".join(names)
                continue
            if not exact:
                continue
            profile = next(iter(exact.values()))
            sources = [e for e in members if matches[e].exact
                       and (not e.info.acquisition.spacing or close(profile.spacing, e.info.acquisition.spacing))
                       and (not e.edits or not e.calibration_guard(profile.spacing, profile))]
            for entry in members:
                info = entry.info
                if matches[entry].exact:
                    profiles[entry] = profile
                elif (len(offers(matches[entry], info)[0]) <= 1 and not info.acquisition.ambiguous_setup
                      and profile.reference_size == (info.width, info.height)
                      and not contradictions(profile, info)
                      and (not info.acquisition.spacing or close(profile.spacing, info.acquisition.spacing))
                      and any(self.confirmed_sampling(shot, source, entry) for source in sources)):
                    profiles[entry] = profile
        return profiles

    @staticmethod
    def confirmed_sampling(shot, source, entry):
        """Filename grouping alone cannot extend a match to a sibling with incomplete metadata."""
        if differences(source.info, entry.info):
            return False
        if source in shot.confirmed and entry in shot.confirmed:
            return True
        a, b = source.info.acquisition.spacing, entry.info.acquisition.spacing
        return bool(a and b and a.y is not None and b.y is not None and close(a, b))

    def read(self, path, job):
        """Runs beside the window, so it must not touch widgets. Return the verified file version and pixels."""
        if path.suffix.lower() not in (".tif", ".tiff"):
            raise ValueError("Choose a .tif or .tiff image.")
        current = self.current.info.path if self.current else None

        def prepare(needed):
            self.recent.make_room(needed, current)
            job.stage("Reading image…")

        job.stage("Checking file…")
        version = stamp(path)
        try:
            image = load_image(path, prepare=prepare)
        except MemoryError:
            # An unexpected allocation failure can occur even with a good estimate.
            # Retry once without optional cached pixels, including on systems with no memory report.
            inactive = [p for p in self.recent.images if p != current]
            if not inactive:
                raise
            for p in inactive:
                del self.recent.images[p]
            image = None
        if image is None:
            image = load_image(path, prepare=prepare)
        if stamp(path) != version:
            raise ValueError(CHANGED)
        return version, image

    def fetch(self, entry):
        """The image from memory, or from its file. None if the user cancelled."""
        path = entry.info.path
        entry.check()
        image = self.recent.get(path)
        if image is None:
            job = Job([path], lambda p: self.read(p, job)[1], lambda p: p.name)
            if not run_job(self.owner, job, "Opening"):
                return None
            _, image, error = job.results[0]
            if error:
                raise error
            entry.check(image)
        self.recent.put(path, image)
        return image

    def open(self, paths):
        """Add images. An open file is selected instead, and read again only if it changed on disk."""
        if self.owner.job is not None:
            return False
        paths = list(dict.fromkeys(Path(p).resolve() for p in paths))
        opened = {e.info.path: e for e in self.entries}
        check = Job([p for p in paths if p in opened], lambda p: stamp(p) != opened[p].version
                    or file_digest(p) != opened[p].digest, lambda p: p.name)
        if check.items and not run_job(self.owner, check, "Checking"):
            return False
        errors = [str(error) for *_, error in check.results if error]
        if errors:
            QMessageBox.warning(self.owner, "Cannot open TIFF", "\n".join(errors))
            return False
        stale = [opened[p] for p, changed, _ in check.results if changed]
        if stale and not self.close_entries(stale):
            return False
        new = [p for p in paths if p not in opened or opened[p] in stale]
        if not new:
            # The last one asked for is the one to look at.
            return self.select(opened[paths[-1]])
        editor, panel = self.owner.editor, self.owner.calibration
        defaults = Edits(editor.style_settings(), unit=editor.unit, pixel_unit=panel.units.currentText())

        def read(path):
            version, image = self.read(path, job)
            job.stage("Preparing preview…")
            # Switching back to an evicted image reuses its existing icon.
            result = image.info, version, image.digest, thumbnail(image)
            # The first one goes on screen. Keep the others only while there is room.
            self.recent.put(path, image, release=not any(value for _, value, _ in job.results))
            return result

        job = Job(new, read, lambda p: p.name)
        started = monotonic()
        if not run_job(self.owner, job, "Opening"):
            for path in new:
                self.recent.images.pop(path, None)
            return False
        loaded, errors = [], []
        for path, result, error in job.results:
            pixmap = QPixmap.fromImage(result[3]) if result else None
            if result and not pixmap.isNull():
                info, version, digest, _ = result
                loaded.append(Entry(info, version, defaults, digest, icon=QIcon(pixmap)))
            else:
                self.recent.images.pop(path, None)
                errors.append(f"{path.name} — {str(error or '') or 'Insufficient memory.'}")
        if len(errors) > 5:
            report_dialog(self.owner, "Could not open some images", "Unreadable files", errors)
        elif errors:
            QMessageBox.warning(self.owner, "Cannot open TIFF", "\n".join(errors))
        if not loaded:
            return False
        # Building rows uses Qt widgets on the main thread. Paint the existing
        # heading once for slow batches. arrange() restores the image count.
        if len(loaded) > 1 and monotonic() - started >= 0.3:
            self.title.setText("Preparing image list…")
            self.title.repaint()
        self.entries += loaded
        for infos in group([e.info for e in self.entries if not e.alone]):
            members = [e for e in self.entries if e.info in infos]
            if any(e in loaded for e in members):
                shot = next((e.shot for e in members if e.shot), None) or Shot()
                for entry in members:
                    entry.shot = entry.shot or shot
        self.match_open(opening=loaded)
        self.arrange()
        done = self.select(loaded[0])
        self.owner.viewer.setFocus()
        return done

    def members(self, shot):
        return [e for e in self.entries if e.shot is shot] if shot else []

    def fit_rows(self):
        """The close column follows the text size."""
        self.rows.header().resizeSection(1, px(28))

    def arrange(self):
        """Rebuild the list with each shot in one piece, keeping the opening order otherwise."""
        chosen, position = self.selected(), self.rows.verticalScrollBar().value()
        for entry in self.entries:
            if len(self.members(entry.shot)) < 2:
                entry.shot = None
        self.automatic_profiles()  # Refresh warnings and discard consent for removed members.
        ordered = []
        for entry in self.entries:
            ordered += [e for e in self.members(entry.shot) or [entry] if e not in ordered]
        self.entries[:] = ordered
        with QSignalBlocker(self.rows):
            self.rows.clear()
            for shot in dict.fromkeys(e.shot for e in ordered if e.shot):
                shot.row, shot.selected = None, False
            for entry in ordered:
                shot = entry.shot
                if shot and shot.row is None:
                    shot.row = self.add_row(None, lambda shot=shot: self.members(shot), "Close these images")
                    shot.row.setExpanded(shot.expanded)
                entry.row = self.add_row(shot and shot.row, lambda entry=entry: [entry],
                                         "Close image (Ctrl+W closes the current one)", entry)
            for entry in chosen:
                if entry.row and entry in self.entries:
                    entry.row.setSelected(True)
            if self.current:
                self.rows.setCurrentItem(self.current.row, 0, QItemSelectionModel.NoUpdate)
                if self.current.shot:
                    self.current.shot.row.setExpanded(self.current.shot.expanded)
        for entry in self.entries:
            self.paint_row(entry)
        self.rows.verticalScrollBar().setValue(position)
        self.select_shots()
        self.link()

    def add_row(self, parent, images, tip, entry=None):
        # The tree may measure only the narrow close column, so give both the
        # height of the thumbnail and two lines of text.
        row = QTreeWidgetItem()
        lines = self.rows.fontMetrics().lineSpacing()
        if entry:
            row.setIcon(0, entry.icon)
            lines = max(2 * lines, self.rows.iconSize().height())
        for column in (0, 1):
            row.setSizeHint(column, QSize(0, lines + 16))
        parent.addChild(row) if parent else self.rows.addTopLevelItem(row)
        close = QPushButton("×", objectName="close")
        fix(close, 24, 24)
        close.setFocusPolicy(Qt.NoFocus)
        close.setToolTip(tip)
        close.setAccessibleName(f"Close {entry.info.path.name}" if entry else tip)
        # Wait until the click is handled before the button itself is deleted.
        close.clicked.connect(lambda: self.close_entries(images()), Qt.QueuedConnection)
        self.rows.setItemWidget(row, 1, close)
        return row

    def shots(self):
        return list(dict.fromkeys(e.shot for e in self.entries if e.shot))

    def folded(self, row):
        for shot in self.shots():
            if shot.row is row:
                shot.expanded = row.isExpanded()
                self.paint_shot(shot)

    def selected(self):
        return [e for e in self.entries if e.row and e.row.isSelected()]

    def select_shots(self):
        """A shot's row stands for all its images, and is selected exactly when they all are."""
        with QSignalBlocker(self.rows):
            for shot in self.shots():
                rows = [e.row for e in self.members(shot)]
                chosen = [row.isSelected() for row in rows]
                marked, before = shot.row.isSelected(), shot.selected
                if marked and not (before and any(chosen)) or before and not marked and all(chosen):
                    # The shot's own row was clicked, so its images follow.
                    for row in rows:
                        row.setSelected(marked)
                else:
                    shot.row.setSelected(all(chosen))
                shot.selected = shot.row.isSelected()
        self.update_actions()

    def join(self, entries):
        """Confirm these specific files belong to the same shot."""
        shot = Shot(confirmed=set(entries))
        for entry in entries:
            entry.shot, entry.alone = shot, False
        self.arrange()
        self.match_open()
        self.owner.update_annotation()

    def take_out(self, entries):
        for entry in entries:
            entry.shot, entry.alone = None, True
        self.arrange()

    def link(self):
        """Remember which appearance settings were equal when the image was selected."""
        self.capture()
        source = self.current
        self.linked = {e: links(source, e)
                       for e in self.members(source.shot) if e is not source} if source else {}
        self.owner.calibration.set_shot_size(self.shot_size)
        self.owner.calibration.show_shot_conflict(source.shot.conflict if source and source.shot else "")

    @property
    def shot_size(self):
        return len(self.members(self.current.shot)) if self.current else 0

    def apply_calibration(self):
        """Copy an accepted measurement once, using the inspector's scope."""
        source = self.current
        self.capture()
        if self.busy or not source or source.accepted_spacing is None or source.edits.profile:
            return
        linked = self.owner.calibration.linked_images.isChecked()
        self.apply_to_shot(linked)
        self.owner.show_profile()

    def apply_profile(self, profile, candidate, *, linked, look):
        self.capture()
        self.apply_to_shot(linked, profile=profile, candidate=candidate, look=look)

    def apply_to_shot(self, linked, *, profile=None, candidate=None, look=True):
        """Apply to each compatible image and evaluate file-specific overrides independently."""
        source = self.current
        if not source:
            return
        targets = [source]
        if linked:
            targets += [e for e in self.members(source.shot) if e is not source]
        skipped, pending = [], []
        spacing = candidate.spacing if profile else source.accepted_spacing
        for entry in targets:
            if entry is not source:
                problem = mismatch(source, entry, check_profile=False) or entry.calibration_guard(spacing, profile)
                if profile and not problem:
                    problem = ", ".join(contradictions(profile, entry.info, candidate))
                # A linked click cannot authorize an override on a different file.
                meta = entry.info.acquisition
                if not problem and meta.spacing and entry.accepted_spacing is None:
                    recorded = Candidate(entry.info, meta.spacing, meta.source)
                    proposed = Candidate(entry.info, spacing, "Shared calibration")
                    if Calibration((recorded, proposed)).conflict:
                        problem = "conflicting OME pixel size"
                if problem:
                    skipped.append(f"{self.label(entry)} · {problem}")
                    continue
            if profile:
                choice = candidate if entry is source else profile.for_image(
                    entry.info, history=candidate.history, crop_size=candidate.crop_size)
                # Reuse confirmation only when this file already accepted this exact edit.
                confirmed = (entry.edits.profile == profile and entry.edits.candidate == choice
                             and not entry.edits.pending)
                edits = replace(entry.edits, profile=profile, candidate=choice,
                                pending=not confirmed, review_ome=False, manual_draft=False)
                self.evaluate(entry, edits, preset=look)
            elif entry is not source and entry.accepted_spacing is None:
                self.evaluate(entry, copy_size(source, entry.edits, entry.info))
            self.paint_row(entry)
            if entry.edits.pending:
                pending.append(self.label(entry))
        if profile:
            self.reload(source)
            self.link()
        else:
            self.owner.update_annotation()
        if skipped or pending:
            details = skipped + [f"{name} · Confirm size" for name in pending]
            self.owner.notify(f"Calibration · {len(skipped)} skipped · {len(pending)} awaiting confirmation",
                              "\n".join(details))

    def share(self):
        for entry, linked in self.linked.items():
            edits = follow(self.current.edits, entry.edits, linked)
            if edits != entry.edits:
                self.evaluate(entry, edits)
                self.paint_row(entry)

    def targets(self):
        """Several selected images, or every image when only the current one is selected."""
        chosen = self.selected()
        return chosen if len(chosen) > 1 else list(self.entries)

    def update_actions(self):
        self.title.setText(f"Images   {len(self.entries)}" if self.entries else "Images")
        chosen = len(self.selected())
        others = len([e for e in self.targets() if e is not self.current])
        self.apply_button.setText(f"Apply to {others} selected…" if chosen > 1 else "Apply to all…")
        self.apply_button.setVisible(len(self.entries) > 1)

    def label(self, entry):
        """Add the folder only when open images share a name."""
        path = entry.info.path
        shared = sum(e.info.path.name == path.name for e in self.entries) > 1
        return f"{path.parent.name}/{path.name}" if shared else path.name

    def state(self, entry):
        if entry.edits.review_ome and not self.matches(entry).exact:
            return "Review OME"
        if entry.edits.manual_draft and entry.spacing:
            return "Apply size"
        if entry.result or entry.patch:
            return entry.result or "Ready"
        if entry.reason == "Needs pixel size" and any(self.matches(entry)):
            return "Choose profile" if offers(self.matches(entry), entry.info)[0] else "New image size"
        return entry.reason

    def paint_row(self, entry):
        ready, state = entry.ready, self.state(entry)
        metrics, name = self.rows.fontMetrics(), entry.info.path.name
        if entry.shot:
            stem = entry.info.path.stem
            channel = member_name(stem, self.shot_name(entry.shot))
            name = name if channel == stem else channel

        # The free width beside the thumbnail and close button. Padding and a scroll bar do not scale.
        room = px(200) - (49 if entry.shot else 37)
        mark = " •" if entry.changed else ""

        def short(text, room):
            return metrics.elidedText(text, Qt.ElideMiddle, room)

        entry.row.setText(0, short(name, room) + "\n" + short(state, room - metrics.horizontalAdvance(mark)) + mark)
        note = "\nSettings changed since the last export" if entry.changed else ""
        conflict = f"\n{entry.shot.conflict}" if entry.shot and entry.shot.conflict else ""
        entry.row.setToolTip(0, f"{entry.info.path}\n{state}{note}{conflict}")
        entry.row.setForeground(0, QColor("#73e3cc" if ready and entry.result != "Failed" else "#f1be75"))
        if entry.shot and entry.shot.row:
            self.paint_shot(entry.shot)

    def shot_name(self, shot):
        return shot_name([e.info.path.stem for e in self.members(shot)])

    def paint_shot(self, shot):
        """Keep problems and changes visible while the shot is folded."""
        members = self.members(shot)
        name = self.rows.fontMetrics().elidedText(self.shot_name(shot), Qt.ElideMiddle, px(80))
        text = f"{'▾' if shot.row.isExpanded() else '▸'}  {name} · {len(members)} images"
        shot.row.setText(0, text + (" •" if any(e.changed for e in members) else ""))
        ready = sum(e.ready for e in members)
        warning = f"\n{shot.conflict}" if shot.conflict else ""
        shot.row.setToolTip(0, f"{self.shot_name(shot)}\n{ready} of {len(members)} ready{warning}\n"
                               "Apply calibration to copy pixel size. Matching appearance settings follow edits.")
        good = not shot.conflict and all(e.ready and e.result != "Failed" for e in members)
        shot.row.setForeground(0, QColor("#73e3cc" if good else "#f1be75"))

    def show_menu(self, position):
        chosen = self.selected()
        if not chosen or not self.rows.itemAt(position):
            return
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        menu.addAction("Close" if len(chosen) == 1 else f"Close {len(chosen)} images",
                       lambda: self.close_entries(chosen))
        others = [e for e in self.entries if e not in chosen]
        if others:
            menu.addAction("Close others", lambda: self.close_entries(others))
        menu.addSeparator()
        shots = {e.shot for e in chosen}
        if len(chosen) > 1 and (len(shots) > 1 or None in shots):
            same = len({(e.info.width, e.info.height) for e in chosen}) == 1
            menu.addAction("Group" if same else "Group (image sizes differ)",
                           lambda: self.join(chosen)).setEnabled(same)
        grouped = [e for e in chosen if e.shot]
        if grouped:
            whole = all(set(self.members(shot)) <= set(chosen) for shot in shots if shot)
            menu.addAction("Ungroup" if whole else "Remove from group", lambda: self.take_out(grouped))
        menu.addSeparator()
        menu.addAction("Reset settings", lambda: self.reset(chosen))
        menu.popup(self.rows.viewport().mapToGlobal(position))

    def capture(self):
        if self.current and not self.busy:
            entry = self.current
            before = entry.edits
            entry.capture(self.owner.calibration, self.owner.editor)
            entry.limits, entry.depth = self.owner.limits, self.owner.depth
            self.paint_row(entry)
            if entry.edits != before:
                self.share()

    def row_changed(self, row, _=None):
        """A shot shows its first image, unless one of its images is already on screen."""
        for entry in self.entries:
            if entry.row is row:
                self.activate(entry)
                return
            if entry.shot and entry.shot.row is row:
                if self.current not in self.members(entry.shot):
                    self.activate(entry)
                return

    def select(self, entry):
        """Make one image current and the only one selected."""
        if not self.activate(entry):
            return False
        if entry.shot:
            entry.shot.row.setExpanded(True)
        with QSignalBlocker(self.rows):
            self.rows.setCurrentItem(entry.row, 0, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.select_shots()
        return True

    def activate(self, entry):
        if entry is self.current:
            return True
        self.capture()
        self.busy = True
        try:
            shown = self.owner.show_path(entry)
        finally:
            self.busy = False
        if shown:
            self.current, self.linked = entry, {}
            self.owner.update_annotation()
            self.link()
        elif self.current:
            with QSignalBlocker(self.rows):
                self.rows.setCurrentItem(self.current.row)
            self.select_shots()
        return shown

    def ask_unexported(self, changed):
        """Return export, discard or cancel."""
        box = QMessageBox(self.owner)
        box.setWindowTitle("Unexported changes")
        box.setTextFormat(Qt.PlainText)
        box.setText("Export changes before closing?")
        names = [f"•  {e.info.path.name}" for e in changed[:8]]
        if len(changed) > 8:
            names.append(f"and {len(changed) - 8} more")
        blocked = [e for e in changed if not e.ready]
        if blocked:
            first = blocked[0]
            names.append(f"\n{len(blocked)} cannot be exported yet. {self.label(first)} · {self.state(first)}")
        box.setInformativeText("\n".join(names))
        export_ = box.addButton("Export", QMessageBox.AcceptRole)
        discard = box.addButton("Discard", QMessageBox.DestructiveRole)
        cancel = box.addButton(QMessageBox.Cancel)
        export_.setEnabled(not blocked)
        box.setDefaultButton(cancel if blocked else export_)
        box.setEscapeButton(cancel)
        box.exec()
        clicked = box.clickedButton()
        box.deleteLater()
        return "export" if clicked is export_ else "discard" if clicked is discard else "cancel"

    def may_close(self, entries):
        """Ask once about every image with unexported changes."""
        if self.owner.job is not None:
            QMessageBox.information(self.owner, "Still working", "Wait for the current files to finish before closing.")
            return False
        self.capture()
        changed = [e for e in entries if e.changed]
        if not changed:
            return True
        reply = self.ask_unexported(changed)
        if reply == "export":
            ExportDialog(self, changed).exec()
            return not any(e.changed for e in changed)  # Skipped, failed or cancelled
        return reply == "discard"

    def close_entries(self, entries):
        entries = [e for e in entries if e in self.entries]
        if not self.may_close(entries):
            return False
        kept = [e for e in self.entries if e not in entries]
        following = []
        if self.current in entries:
            # Prefer the next image, then the previous ones.
            position = self.active
            following = [e for e in self.entries[position:] if e in kept]
            following += [e for e in reversed(self.entries[:position]) if e in kept]
            self.current = None
        self.entries[:] = kept
        for entry in entries:
            self.recent.images.pop(entry.info.path, None)
        self.arrange()
        if self.current is None and not any(self.select(e) for e in following):
            with QSignalBlocker(self.rows):
                self.rows.setCurrentItem(None)
            self.owner.show_empty()
        self.update_actions()
        return True

    def apply(self):
        others = [e for e in self.targets() if e is not self.current]
        if self.current and others:
            ApplyDialog(self, self.current, others).exec()

    def reset(self, entries):
        profiles = self.automatic_profiles()
        for entry in entries:
            self.evaluate(entry, automatic=profiles.get(entry))
            self.paint_row(entry)
            self.reload(entry)
        self.link()

    def reload(self, entry):
        """Show settings that were changed from outside the inspector."""
        if entry is not self.current:
            return
        self.busy = True
        self.owner.editor.reset_image(entry.info)
        self.owner.calibration.reset_image(entry.info)
        entry.edits.restore(self.owner.calibration, self.owner.editor)
        self.busy = False
        self.owner.update_annotation()

    def match_open(self, *, opening=()):
        """Apply new matches to uncalibrated images and preserve unsaved appearance edits."""
        self.capture()
        profiles = self.automatic_profiles()
        for entry in self.entries:
            profile = profiles.get(entry)
            if entry in opening:
                self.evaluate(entry, automatic=profile)
                entry.saved = entry.edits
            elif profile and (entry.edits.review_ome or not (
                    entry.spacing or entry.edits.pending or entry.edits.x or entry.edits.y)):
                if entry.changed:
                    # Keep the look and length already chosen for this image.
                    candidate = profile.for_image(entry.info, history="unchanged")
                    self.evaluate(entry, replace(entry.edits, profile=profile, candidate=candidate,
                                                 pending=True, review_ome=False, manual_draft=False))
                else:
                    self.evaluate(entry, automatic=profile)
                    entry.saved = entry.edits
                self.reload(entry)
            if entry.row and (not entry.shot or entry.shot.row):
                self.paint_row(entry)
        self.link()
