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

# File formats evolve independently of the application release. See references/LIBRARY_FORMAT.md locally.
LIBRARY_VERSION = 1
SETTINGS_VERSION = 1
LIMIT = 5_000_000  # Bytes. A collection with thousands of profiles is far smaller.
IMPORT_RECORDS = 1000  # In one imported file. Comparing many more would freeze the window.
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


def _former_label(profile):
    """The label of a profile from an earlier version, which also suggested names that only repeat the fields."""
    size = "×".join(map(str, profile.reference_size or ()))
    for glass in (lens(profile.objective), lens_label(profile.objective)):
        parts = [re.escape(p) for p in (profile.instrument.strip(), glass) if p]
        parts += [r"zoom [\d.]+"] * bool(profile.zoom) + [size] * bool(size)
        if re.fullmatch(" · ".join(parts), profile.name):
            return ""
    return profile.name


def _setup(profile):
    return profile.collection.casefold(), profile.instrument.casefold(), lens_label(profile.objective).casefold()


def _place(profile):
    return _setup(profile)[:2]


def _name_key(item):
    """What tells records apart: the name of a preset, the chosen name or the setup of a profile."""
    if isinstance(item, Preset):
        return item.name.casefold()
    return (*_place(item), item.name.casefold()) if item.name else (*_setup(item), item.zoom, item.reference_size)


def default_name(profile, zoom=True):
    """Microscope, objective and image size, such as Stellaris 8 · 40x Oil · 2048 × 2048."""
    return " · ".join(filter(None, (
        profile.short_name or profile.instrument, lens_label(profile.objective),
        f"zoom {profile.zoom:g}" if zoom and profile.zoom else "",
        "{} × {}".format(*profile.reference_size) if profile.reference_size else ""))) or "Unnamed profile"


@dataclass(frozen=True)
class Settings:
    profiles: tuple[CalibrationProfile, ...] = ()
    presets: tuple[Preset, ...] = ()
    appearance: Style = Style()
    output_folder: str = ""
    last_profile: str = ""
    export: Options = Options()
    defaults: int = DEFAULTS
    text_size: int = 100

    def unique(self, item):
        """Number a name that is already taken by another record of the same kind."""
        kind = "profiles" if isinstance(item, CalibrationProfile) else "presets"
        names = {_name_key(r) for r in getattr(self, kind)}
        base, result, n = item.name or default_name(item), item, 2
        while _name_key(result) in names:
            result = replace(item, name=f"{base} ({n})")
            n += 1
        return result

    def title(self, profile):
        """The chosen name, or the default. Zoom appears only where it tells profiles apart."""
        return profile.name or default_name(profile, zoom=any(
            not p.name and p.zoom != profile.zoom and p.profile_id != profile.profile_id
            and (_setup(p), p.reference_size) == (_setup(profile), profile.reference_size) for p in self.profiles))

    def short_name(self, collection, instrument):
        """The short name in use for a microscope, or None if it has no profiles."""
        place = collection.strip().casefold(), instrument.strip().casefold()
        return next((p.short_name for p in self.profiles if place[1] and _place(p) == place), None)

    def _settle(self, profile):
        """Give an arriving profile the short name already in use at its microscope."""
        short = self.short_name(profile.collection, profile.instrument)
        return profile if short is None else replace(profile, short_name=short)

    def put(self, item):
        """Replace only the specified ID. Display names never identify records.

        The short name of a profile applies to its whole microscope.
        """
        kind = "profiles" if isinstance(item, CalibrationProfile) else "presets"
        records = getattr(self, kind)
        remaining = tuple(r for r in records if r.profile_id != item.profile_id)
        if any(_name_key(r) == _name_key(item) for r in remaining):
            if kind == "presets":
                raise ValueError("That name is already used. Choose a different name.")
            if item.name:
                raise ValueError("Another profile of this microscope has that name. Choose a different name.")
            raise ValueError(f"You already have {default_name(item)}. Change the size or zoom, or type another name.")
        if kind == "profiles" and item.instrument:
            remaining = tuple(replace(r, short_name=item.short_name) if _place(r) == _place(item) else r
                              for r in remaining)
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

    def move(self, profiles, renamed=False, **place):
        """Change the collection or microscope. A name already taken there is numbered.

        A short name stays with a renamed microscope, but not with profiles moved to another one.
        """
        ids = {p.profile_id for p in profiles}
        result = replace(self, profiles=tuple(p for p in self.profiles if p.profile_id not in ids))
        for item in profiles:
            moved = replace(item, **place)
            if not renamed and moved.instrument.casefold() != item.instrument.casefold():
                moved = replace(moved, short_name="")
            result = result.put(result.unique(result._settle(moved)))
        return result

    def _look(self, profile):
        preset = self.preset(profile)
        return preset and (preset.style, preset.length, preset.unit)

    def _equal(self, mine, other, item):
        """Equal content under any ID. A copy may carry a number after its name."""
        profile = isinstance(item, CalibrationProfile)
        if profile:
            item = replace(item, short_name=mine.short_name)  # Belongs to the microscope, not to one profile
        base = item.name or default_name(item)
        if mine.name != item.name and not re.fullmatch(re.escape(base) + r" \(\d+\)", mine.name):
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
        return self.plan_merge(other, choices)[0]

    def plan_merge(self, other, choices=None):
        """Return the merged library and ID changes so the preview can show actual links."""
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
                rest = replace(result, profiles=tuple(p for p in result.profiles if p.profile_id != item.profile_id))
                item = rest._settle(replace(item, preset_id=moved.get(item.preset_id, item.preset_id)))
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
            for p in result.profiles)), moved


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
            or any(type(v) is not bool for v in (options.same_folder, options.overlay, options.record))):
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
    for key in ("configuration", "collection", "instrument", "objective", "notes", "preset_id", "short_name"):
        if not isinstance(data.get(key, ""), str):
            raise ValueError(f"Invalid {key}.")
    return CalibrationProfile(**data)


def _once(pairs):
    """JSON readers keep the last of two equal keys, which could hide a different pixel size."""
    result = dict(pairs)
    if len(result) < len(pairs):
        raise ValueError("The same key appears twice.")
    return result


def decode(raw: bytes, *, session=False) -> Settings:
    """Validate the entire document before accepting any records."""
    document = "settings" if session else "library"
    supported = SETTINGS_VERSION if session else LIBRARY_VERSION
    try:
        if len(raw) > LIMIT:
            raise ValueError("The file is too large.")
        data = json.loads(raw, object_pairs_hook=_once)
        version = data.pop("version")
        if type(version) is not int or version < 1:
            raise ValueError(f"Invalid {document} format number.")
        if version != supported:
            raise ValueError(f"Unsupported {document} format {version}. This app supports {document} format {supported}.")
        # Optional producer information has no bearing on calibration or compatibility.
        # Keep all unknown record fields strict so we never discard a scientific parameter.
        if not session and not isinstance(data.pop("app_version", ""), str):
            raise ValueError("Expected app_version to be text.")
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
                    former = "short_name" not in row
                    item = _profile(row)
                    if former:  # Its name was a label, shown after the objective
                        label = _former_label(item)
                        item = replace(item, name=f"{default_name(item)} · {label}" if label else "")
                        item = Settings(profiles=tuple(records)).unique(item)
                    records.append(item)
                else:
                    row["style"] = _style(row["style"])
                    convert_length(row["length"] if row.get("length") is not None else 1,
                                   row.get("unit", "µm"))
                    records.append(Preset(**row))
                scoped_name = _name_key(records[-1])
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
    except (AttributeError, KeyError, TypeError, OverflowError, RecursionError, ValueError) as exc:
        raise ValueError(f"Invalid MicroFig {document}. {exc}") from exc


def encode(settings: Settings, *, portable=False) -> bytes:
    if portable:
        # Explicitly select shared records so new session preferences stay private.
        data = dict(version=LIBRARY_VERSION, profiles=[asdict(p) for p in settings.profiles],
                    presets=[asdict(p) for p in settings.presets])
    else:
        data = dict(version=SETTINGS_VERSION, **asdict(settings))
    raw = json.dumps(data, default=date.isoformat, allow_nan=False, indent=2,
                     ensure_ascii=False).encode()
    decode(raw, session=not portable)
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
                data = decode(file.read_bytes(), session=file == path)
                if file == path:
                    session = data
                else:
                    library = data
        except (ValueError, OSError) as error:
            errors.append(f"{error}\nCheck {file}")
    # Settings from before the library had its own file may still hold records.
    merged = library.merge(session)
    return replace(session, profiles=merged.profiles, presets=merged.presets), "\n".join(errors)


def _check_count(library: Settings):
    # Only transfers are capped. Many small imports can build a larger local library.
    if len(library.profiles) + len(library.presets) > IMPORT_RECORDS:
        raise ValueError(f"Share at most {IMPORT_RECORDS:,} profiles and presets per file. Export smaller groups.")


def encode_export(library: Settings) -> bytes:
    _check_count(library)
    return encode(library, portable=True)


def decode_import(raw: bytes) -> Settings:
    library = decode(raw)
    _check_count(library)
    return library


def read_import(path: Path) -> Settings:
    """Read a library from elsewhere without loading an oversized file."""
    with path.open("rb") as stream:
        return decode_import(stream.read(LIMIT + 1))


def library_records(path: Path):
    """The profiles and presets in the library file itself, or None without a file."""
    file = library_path(path)
    if not file.exists():
        return None
    library = decode(file.read_bytes())
    return library.profiles, library.presets


def save(path: Path, settings: Settings, known=None):
    """Keep a recoverable previous version. Never overwrite unreadable settings.

    Known are the library records as last read or written, as this function returns them. With them, an
    unchanged library is not written, and one that changed on disk since then is never overwritten.
    """
    # The library uses the export format, so a copy of the file can be imported.
    # Write it first. An interrupted migration then leaves records in both, not neither.
    files = [(library_path(path), encode(settings, portable=True)),
             (path, encode(replace(settings, profiles=(), presets=())))]
    path.parent.mkdir(parents=True, exist_ok=True)
    previous = {}
    for file, _ in files:
        if file.exists():
            previous[file] = file.read_bytes()
            decode(previous[file], session=file == path)
    disk = library_records(path)
    guarded = known is not None and disk is not None
    unchanged = guarded and (settings.profiles, settings.presets) == known
    if unchanged:
        files = files[1:]
    elif guarded and disk != known:
        raise ValueError("The library was changed outside this window. Restart MicroFig to use the new version.")
    for file, raw in files:
        if previous.get(file) == raw:
            continue
        if file in previous:
            _atomic(file.with_suffix(".bak"), previous[file])
        _atomic(file, raw)
    # After leaving the file alone, a change on disk still counts as unseen.
    return known if unchanged else library_records(path)
