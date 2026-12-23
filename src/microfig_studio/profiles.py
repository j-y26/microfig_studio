"""Versioned local settings and portable, independently mergeable libraries."""

from dataclasses import asdict, dataclass, field, replace
from datetime import date
import json
from math import isfinite
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QIODevice, QSaveFile

from .calibration import CalibrationProfile, Spacing
from .rendering import CORNERS, Style

VERSION = 1


@dataclass(frozen=True)
class Preset:
    name: str
    style: Style
    profile_id: str = field(default_factory=lambda: str(uuid4()))


def _name_key(item):
    """Configuration names need only be unique within the same instrument."""
    scope = (item.facility.casefold(), item.instrument.casefold()) if isinstance(item, CalibrationProfile) else ()
    return (*scope, item.name.casefold())


@dataclass(frozen=True)
class Settings:
    profiles: tuple[CalibrationProfile, ...] = ()
    presets: tuple[Preset, ...] = ()
    archived: tuple[str, ...] = ()
    appearance: Style = Style()
    output_folder: str = ""
    last_profile: str = ""
    version: int = VERSION

    def put(self, item):
        """Replace only the specified ID. Display names never identify records."""
        kind = "profiles" if isinstance(item, CalibrationProfile) else "presets"
        records = getattr(self, kind)
        remaining = tuple(r for r in records if r.profile_id != item.profile_id)
        if any(_name_key(r) == _name_key(item) for r in remaining):
            raise ValueError("That name is already used. Choose a different name.")
        return replace(self, **{kind: remaining + (item,)})

    def toggle_archive(self, item):
        ids = set(self.archived)
        ids.symmetric_difference_update([item.profile_id])
        return replace(self, archived=tuple(sorted(ids)))

    def merge(self, other):
        """Skip identical records. Keep local edits and import conflicts as copies."""
        result = self
        for kind in ("profiles", "presets"):
            for item in getattr(other, kind):
                existing = getattr(result, kind)
                if item in existing:
                    continue
                archived = item.profile_id in other.archived
                if any(r.profile_id == item.profile_id for r in result.profiles + result.presets):
                    item = replace(item, profile_id=str(uuid4()))
                names = {_name_key(r) for r in existing}
                name, n = item.name, 2
                while _name_key(replace(item, name=name)) in names:
                    name = f"{item.name} ({n})"
                    n += 1
                item = replace(item, name=name)
                result = result.put(item)
                if archived:
                    result = result.toggle_archive(item)
        return result


def _style(data):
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
    if (style.sizing not in ("pt", "px", "%") or style.corner not in CORNERS
            or type(style.label) is not bool or type(style.bold) is not bool
            or not isinstance(style.font_family, str) or not style.font_family.strip()
            or not style.color[3]):
        raise ValueError("Invalid appearance settings.")
    for key in ("panel_mm", "thickness", "margin_x", "margin_y", "font_size", "gap", "padding"):
        value = getattr(style, key)
        if type(value) not in (int, float) or not isfinite(value) or not 0 <= value <= 100000:
            raise ValueError(f"Invalid {key}.")
    if not 1 <= style.panel_mm <= 10000 or not style.thickness or (style.label and not style.font_size):
        raise ValueError("Invalid panel, bar or text size.")
    return style


def _profile(data):
    data["spacing"] = Spacing(**data["spacing"])
    if data.get("reference_size") is not None:
        data["reference_size"] = tuple(data["reference_size"])
    if data.get("verified_on") is not None:
        data["verified_on"] = date.fromisoformat(data["verified_on"])
    for key in ("facility", "instrument", "objective", "notes"):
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
                if not key.strip() or key in ids or not name.strip():
                    raise ValueError("Missing or duplicate ID or name.")
                ids.add(key)
                if kind == "profiles":
                    records.append(_profile(row))
                else:
                    row["style"] = _style(row["style"])
                    records.append(Preset(**row))
                scoped_name = _name_key(records[-1])
                if scoped_name in names:
                    raise ValueError("Duplicate entry name in this group.")
                names.add(scoped_name)
            data[kind] = tuple(records)
        if not isinstance(data["archived"], list) or not set(data["archived"]) <= ids:
            raise ValueError("Invalid archive list.")
        data["archived"] = tuple(data["archived"])
        if "appearance" in data:
            data["appearance"] = _style(data["appearance"])
        settings = Settings(**data)
        if (not isinstance(settings.output_folder, str) or not isinstance(settings.last_profile, str)
                or "\x00" in settings.output_folder):
            raise ValueError("Invalid session preferences.")
        return settings
    except (AttributeError, KeyError, TypeError, OverflowError, ValueError) as exc:
        raise ValueError(f"Invalid MicroFig settings. {exc}") from exc


def encode(settings: Settings, *, portable=False) -> bytes:
    data = asdict(settings)
    if portable:
        # No local folder names or session choices in a shared library.
        for key in ("appearance", "output_folder", "last_profile"):
            data.pop(key)
    raw = json.dumps(data, default=date.isoformat, allow_nan=False, indent=2,
                     ensure_ascii=False).encode()
    decode(raw)
    return raw


def _atomic(path, raw):
    target = QSaveFile(str(path))
    if not target.open(QIODevice.WriteOnly) or target.write(raw) != len(raw) or not target.commit():
        raise OSError(target.errorString())


def save(path: Path, settings: Settings):
    """Keep a recoverable previous version. Never overwrite unreadable settings."""
    raw = encode(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        previous = path.read_bytes()
        decode(previous)
        if previous == raw:
            return
        _atomic(path.with_suffix(".bak"), previous)
    _atomic(path, raw)
