"""Versioned local settings and portable, independently mergeable libraries."""

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import date
import json
from math import isfinite
from pathlib import Path
import re
from uuid import uuid4

from PySide6.QtCore import QIODevice, QSaveFile

from .calibration import CalibrationProfile, Fingerprint, Spacing, convert_length
from .image_io import COMPRESSION
from .matching import lens, lens_label
from .naming import Options
from .rendering import CORNERS, LENGTHS, SIDES, Style, default_margin_y

VERSION = 1
TEXT_SIZES = 90, 100, 115, 130, 150  # Percent
DEFAULTS = 2  # Raise when remembered choices should follow new defaults once
# Sizes of the first default look.
FORMER = dict(thickness=1, margin_x=2, margin_y=2, font_size=4.5, gap=0.7, padding=1.5)


@dataclass(frozen=True)
class Preset:
    """A reusable look. Without a length the bar suggests one for each image."""

    name: str
    style: Style
    length: float | None = None
    unit: str = "µm"
    profile_id: str = field(default_factory=lambda: str(uuid4()))

    def fits(self, field_um: float) -> bool:
        """A fixed length suits an image up to half its width. Auto always does."""
        return self.length is None or convert_length(self.length, self.unit) <= field_um / 2


def own_label(profile):
    """What the user called a profile. Earlier versions suggested names that only repeat the fields."""
    size = "×".join(map(str, profile.reference_size or ()))
    for glass in (lens(profile.objective), lens_label(profile.objective)):
        parts = [re.escape(p) for p in (profile.instrument.strip(), glass) if p]
        parts += [r"zoom [\d.]+"] * bool(profile.zoom) + [size] * bool(size)
        if re.fullmatch(" · ".join(parts), profile.name):
            return ""
    return profile.name


def _setup(profile):
    return profile.collection.casefold(), profile.instrument.casefold(), lens_label(profile.objective).casefold()


def _name_key(item):
    """What tells records apart: the name of a preset, the setup and label of a profile."""
    if isinstance(item, Preset):
        return item.name.casefold()
    return (*_setup(item), item.zoom, item.reference_size, own_label(item).casefold())


def _dimensions(profile):
    return "{} × {}".format(*profile.reference_size) if profile.reference_size else "any size"


@dataclass(frozen=True)
class Settings:
    profiles: tuple[CalibrationProfile, ...] = ()
    presets: tuple[Preset, ...] = ()
    appearance: Style = Style()
    output_folder: str = ""
    last_profile: str = ""
    export: Options = Options()
    version: int = VERSION
    defaults: int = DEFAULTS
    text_size: int = 100

    def unique(self, item):
        """Number a name that is already taken by another record of the same kind."""
        kind = "profiles" if isinstance(item, CalibrationProfile) else "presets"
        names = {_name_key(r) for r in getattr(self, kind)}
        base, result, n = item.name if kind == "presets" else own_label(item), item, 2
        while _name_key(result) in names:
            result = replace(item, name=f"{base} ({n})".strip())
            n += 1
        return result

    def title(self, profile):
        """Such as 40x Oil. Zoom and image size appear only where they tell profiles apart."""
        siblings = [p for p in self.profiles if _setup(p) == _setup(profile)]
        parts = [lens_label(profile.objective)]
        if profile.zoom and len({p.zoom for p in siblings} | {profile.zoom}) > 1:
            parts.append(f"zoom {profile.zoom:g}")
        if len({p.reference_size for p in siblings} | {profile.reference_size}) > 1:
            parts.append(_dimensions(profile))
        parts.append(own_label(profile))
        return " · ".join(filter(None, parts)) or (_dimensions(profile) if profile.reference_size else "No objective")

    def put(self, item):
        """Replace only the specified ID. Display names never identify records."""
        kind = "profiles" if isinstance(item, CalibrationProfile) else "presets"
        records = getattr(self, kind)
        remaining = tuple(r for r in records if r.profile_id != item.profile_id)
        if any(_name_key(r) == _name_key(item) for r in remaining):
            if kind == "presets":
                raise ValueError("That name is already used. Choose a different name.")
            label = own_label(item)
            raise ValueError(f"You already have {lens_label(item.objective) or 'a profile'} at {_dimensions(item)}"
                             + (f" labelled {label}" if label else "")
                             + f". Change the size or zoom, or {'the' if label else 'add a'} label.")
        return replace(self, **{kind: remaining + (item,)})

    def preset(self, profile):
        """The profile's default preset."""
        return next((p for p in self.presets if p.profile_id == profile.preset_id), None)

    def usual_preset(self, instrument: str, objective: str) -> Preset | None:
        """The preset most used with this objective, else on this microscope, else anywhere."""
        linked = [p for p in self.profiles if self.preset(p)]
        here = [p for p in linked if p.instrument.casefold() == instrument.strip().casefold()]
        glass = lens_label(objective).casefold()
        same = [p for p in here if lens_label(p.objective).casefold() == glass]
        counts = Counter(p.preset_id for p in same or here or linked)
        found = [p for p in self.presets if p.profile_id in counts]
        return min(found, key=lambda p: (-counts[p.profile_id], p.name.casefold()), default=None)

    def selection(self, records):
        """A shareable subset. Profiles bring their linked presets along."""
        linked = [self.preset(p) for p in records if isinstance(p, CalibrationProfile)]
        ids = {r.profile_id for r in (*records, *filter(None, linked))}
        return Settings(profiles=tuple(p for p in self.profiles if p.profile_id in ids),
                        presets=tuple(p for p in self.presets if p.profile_id in ids))

    def remove(self, records):
        """Delete records. Profiles outlive their preset, without a link to it."""
        ids = {r.profile_id for r in records}
        return replace(
            self, presets=tuple(p for p in self.presets if p.profile_id not in ids),
            profiles=tuple(replace(p, preset_id="") if p.preset_id in ids else p
                           for p in self.profiles if p.profile_id not in ids))

    def move(self, profiles, **place):
        """Change the collection or microscope. A name already taken there is numbered."""
        ids = {p.profile_id for p in profiles}
        result = replace(self, profiles=tuple(p for p in self.profiles if p.profile_id not in ids))
        for item in profiles:
            result = result.put(result.unique(replace(item, name=own_label(item), **place)))
        return result

    def _look(self, profile):
        preset = self.preset(profile)
        return preset and (preset.style, preset.length, preset.unit)

    def _equal(self, mine, other, item):
        """Equal content under any ID. A copy may carry a number after its name."""
        profile = isinstance(item, CalibrationProfile)
        bases = {item.name, own_label(item)} if profile else {item.name}
        if not (mine.name == item.name or profile and own_label(mine) == own_label(item)
                or any(re.fullmatch(re.escape(b) + r" ?\(\d+\)", mine.name) for b in bases)):
            return False
        if profile:
            if mine.preset_id != item.preset_id and self._look(mine) != other._look(item):
                return False
            mine = replace(mine, preset_id=item.preset_id)
        return replace(mine, name=item.name, profile_id=item.profile_id) == item

    def compare(self, other):
        """Say for every record of another library whether it is new, different or already here."""
        changes = []
        for kind in ("presets", "profiles"):
            records = getattr(self, kind)
            for item in getattr(other, kind):
                mine = next((r for r in records if r.profile_id == item.profile_id), None)
                equal = mine if mine and mine.name == item.name and self._equal(mine, other, item) else \
                    next((r for r in records if self._equal(r, other, item)), None)
                changes.append(Change(item, equal, "same") if equal else
                               Change(item, mine, "different" if mine else "new"))
        return changes

    def merge(self, other, choices=None):
        """Add the records of another library.

        Choices map IDs to "skip", "mine", "theirs" or "both". Without them nothing local is
        replaced: new records are added and different ones arrive as numbered copies.
        """
        default = {"new": "add", "different": "both", "same": "skip"}
        changes = [(c, (choices or {}).get(c.item.profile_id, default[c.status]) if c.status != "same" else "skip")
                   for c in self.compare(other)]
        wanted = {c.item.preset_id for c, act in changes
                  if isinstance(c.item, CalibrationProfile) and act in ("add", "theirs", "both")}
        linked = {p.preset_id for p in other.profiles}
        result, moved = self, {}
        # Presets come first, so imported profiles can follow presets that need a new ID.
        for change, act in changes:
            item, kind = change.item, "profiles"
            if isinstance(item, CalibrationProfile):
                item = replace(item, preset_id=moved.get(item.preset_id, item.preset_id))
            else:
                kind = "presets"
                if change.status == "same":
                    moved[item.profile_id] = change.mine.profile_id
                elif change.status == "new" and choices is not None and item.profile_id in linked:
                    act = "add" if item.profile_id in wanted else "skip"  # Travels with its profiles
            if act in ("skip", "mine"):
                continue
            if act == "theirs":
                rest = tuple(r for r in getattr(result, kind) if r.profile_id != item.profile_id)
                item = replace(result, **{kind: rest}).unique(item)
            else:
                if any(r.profile_id == item.profile_id for r in result.profiles + result.presets):
                    new = str(uuid4())
                    moved[item.profile_id] = new
                    item = replace(item, profile_id=new)
                item = result.unique(item)
            result = result.put(item)
        # A profile whose preset was left out must not point at nothing.
        known = {p.profile_id for p in result.presets}
        return replace(result, profiles=tuple(
            replace(p, preset_id="") if p.preset_id not in known and p not in self.profiles else p
            for p in result.profiles))


@dataclass(frozen=True)
class Change:
    """One record of an import beside the local record with the same ID or content."""

    item: CalibrationProfile | Preset
    mine: CalibrationProfile | Preset | None
    status: str


def _convert_points(data, *, session):
    """Looks were once given in points on a panel of known width. Percent of the width renders the same."""
    panel = data.pop("panel_mm")
    if type(panel) not in (int, float) or not 1 <= panel <= 10000:
        raise ValueError("Invalid panel width.")
    if data["font_family"] == "sans-serif":
        data["font_family"] = Style().font_family
    if data["sizing"] != "pt":
        return
    data["sizing"] = "%"
    former = dict(thickness=1, margin_x=3, margin_y=3, font_size=7, gap=1, padding=2)
    # Sizes nobody changed become the first % default, which _follow_defaults updates.
    # A saved preset is always a choice.
    untouched = session and panel == 50 and all(data[k] == v for k, v in former.items())
    for key in LENGTHS:
        data[key] = FORMER[key] if untouched else data[key] * 2540 / (72 * panel)


def _style(data, *, session=False):
    if "panel_mm" in data:
        _convert_points(data, session=session)
    # Reject values that Qt would silently clamp or reinterpret on import.
    for key in ("color", "background"):
        if key == "background" and data.get(key) is None:
            continue
        rgba = data[key]
        if not isinstance(rgba, list) or len(rgba) != 4 or any(
                type(c) is not int or not 0 <= c <= 255 for c in rgba):
            raise ValueError("Invalid RGBA color.")
        data[key] = tuple(rgba)
    style = Style(**data)
    if (style.sizing not in ("%", "px") or style.corner not in CORNERS or style.label_side not in SIDES
            or type(style.label) is not bool or type(style.bold) is not bool
            or not isinstance(style.font_family, str) or not style.font_family.strip()
            or not style.color[3]):
        raise ValueError("Invalid appearance settings.")
    for key in LENGTHS:
        value = getattr(style, key)
        if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100000:
            raise ValueError(f"Invalid {key}.")
    if not style.thickness or (style.label and not style.font_size):
        raise ValueError("Invalid bar or text size.")
    return style


def _export(data):
    options = Options(**data)
    if (not isinstance(options.pattern, str) or options.compression not in COMPRESSION
            or type(options.same_folder) is not bool or type(options.overlay) is not bool):
        raise ValueError("Invalid export options.")
    return options


def _follow_defaults(data):
    """Bring a session from before the current defaults up to date once. Changed looks stay."""
    style = data.get("appearance")
    if style and style.sizing == "%" and not style.bold and all(
            getattr(style, k) == v for k, v in FORMER.items()):
        new = Style()
        style = replace(style, label=True, bold=True, **{k: getattr(new, k) for k in LENGTHS})
        data["appearance"] = replace(style, margin_y=default_margin_y(style))
    if "export" in data and data["export"].compression == "none":
        data["export"] = replace(data["export"], compression=Options().compression)


def _profile(data):
    if "facility" in data:  # Name of the collection in earlier files
        data.setdefault("collection", data["facility"])
        del data["facility"]
    data["spacing"] = Spacing(**data["spacing"])
    if data.get("reference_size") is not None:
        data["reference_size"] = tuple(data["reference_size"])
    if data.get("verified_on") is not None:
        data["verified_on"] = date.fromisoformat(data["verified_on"])
    if data.get("fingerprint") is not None:
        print_ = data["fingerprint"]
        if print_.get("sampling") is not None:
            print_["sampling"] = Spacing(**print_["sampling"])
        print_["size"] = tuple(print_["size"])
        data["fingerprint"] = Fingerprint(**print_)
    for key in ("configuration", "collection", "instrument", "objective", "notes", "preset_id"):
        if not isinstance(data.get(key, ""), str):
            raise ValueError(f"Invalid {key}.")
    return CalibrationProfile(**data)


def decode(raw: bytes) -> Settings:
    """Validate the entire document before accepting any records."""
    try:
        data = json.loads(raw)
        if type(data["version"]) is not int or data["version"] != VERSION:
            raise ValueError("Unsupported settings version.")
        ids = set()
        for kind in ("profiles", "presets"):
            names = set()
            records = []
            if not isinstance(data[kind], list):
                raise ValueError("Expected a list of records.")
            for row in data[kind]:
                key, name = row["profile_id"], row["name"]
                if not key.strip() or key in ids or not (name.strip() or kind == "profiles"):
                    raise ValueError("Missing or duplicate ID or name.")
                ids.add(key)
                if kind == "profiles":
                    records.append(_profile(row))
                else:
                    row["style"] = _style(row["style"])
                    convert_length(row["length"] if row.get("length") is not None else 1,
                                   row.get("unit", "µm"))
                    records.append(Preset(**row))
                # Files from before titles may hold one setup under two names.
                scoped_name = _name_key(records[-1]), records[-1].name.casefold()
                if scoped_name in names:
                    raise ValueError("Duplicate entry name in this group.")
                names.add(scoped_name)
            data[kind] = tuple(records)
        # Earlier versions could hide records. They return to the list.
        archived = data.pop("archived", [])
        if not isinstance(archived, list) or not set(archived) <= ids:
            raise ValueError("Invalid archive list.")
        if "appearance" in data:
            data["appearance"] = _style(data["appearance"], session=True)
        if "export" in data:
            data["export"] = _export(data["export"])
        if "defaults" not in data:
            _follow_defaults(data)
        elif type(data["defaults"]) is not int:
            raise ValueError("Invalid defaults version.")
        data["defaults"] = DEFAULTS
        settings = Settings(**data)
        if (not isinstance(settings.output_folder, str) or not isinstance(settings.last_profile, str)
                or "\x00" in settings.output_folder
                or type(settings.text_size) is not int or settings.text_size not in TEXT_SIZES):
            raise ValueError("Invalid session preferences.")
        return settings
    except (AttributeError, KeyError, TypeError, OverflowError, ValueError) as exc:
        raise ValueError(f"Invalid MicroFig settings. {exc}") from exc


def encode(settings: Settings, *, portable=False) -> bytes:
    data = asdict(settings)
    if portable:
        # No local folder names or session choices in a shared library.
        for key in ("appearance", "output_folder", "last_profile", "export", "defaults", "text_size"):
            data.pop(key)
    raw = json.dumps(data, default=date.isoformat, allow_nan=False, indent=2,
                     ensure_ascii=False).encode()
    decode(raw)
    return raw


def _atomic(path, raw):
    target = QSaveFile(str(path))
    if not target.open(QIODevice.WriteOnly) or target.write(raw) != len(raw) or not target.commit():
        raise OSError(target.errorString())


def library_path(path: Path) -> Path:
    """Profiles and presets sit beside the session settings of the same user."""
    return path.with_name("library.json")


def load(path: Path) -> tuple[Settings, str]:
    """Read session settings and the library. Report damage without losing the other file."""
    session, library, errors = Settings(), Settings(), []
    for file in (path, library_path(path)):
        try:
            if file.exists():
                data = decode(file.read_bytes())
                if file == path:
                    session = data
                else:
                    library = data
        except (ValueError, OSError) as error:
            errors.append(f"{error}\nCheck {file}")
    # Settings from before the library had its own file may still hold records.
    merged = library.merge(session)
    return replace(session, profiles=merged.profiles, presets=merged.presets), "\n".join(errors)


def save(path: Path, settings: Settings):
    """Keep a recoverable previous version. Never overwrite unreadable settings."""
    # The library uses the export format, so a copy of the file can be imported.
    # Write it first. An interrupted migration then leaves records in both, not neither.
    files = [(library_path(path), encode(settings, portable=True)),
             (path, encode(replace(settings, profiles=(), presets=())))]
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = {}
    for file, _ in files:
        if file.exists():
            previous[file] = file.read_bytes()
            decode(previous[file])
    for file, raw in files:
        if previous.get(file) == raw:
            continue
        if file in previous:
            _atomic(file.with_suffix(".bak"), previous[file])
        _atomic(file, raw)
