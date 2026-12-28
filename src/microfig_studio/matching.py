"""Recognise a saved microscope profile from what the open file says about itself."""

from dataclasses import replace
import re
from typing import NamedTuple

from .calibration import CalibrationProfile, Candidate, Fingerprint, Spacing
from .models import ImageInfo

# Coarser resolution tags are print settings such as 300 dpi (85 µm/px).
PRINT_LIMIT = 10
TOLERANCE = 0.01
CALCULATED = "Calculated from"  # Start of the source of a pixel size nobody measured
_NAMES = {"instrument": "microscope", "device": "camera", "objective": "objective",
          "binning": "binning", "zoom": "zoom"}
IMMERSIONS = "Air", "Water", "Oil", "Silicone", "Glycerol"
_POWER = r"(\d+(?:\.\d+)?)\s*[x×]"
_MEDIA = {"air": "Air", "dry": "Air", "water": "Water", "wi": "Water", "oil": "Oil", "sil": "Silicone",
          "silicone": "Silicone", "gly": "Glycerol", "glyc": "Glycerol", "glycerol": "Glycerol"}


class Matches(NamedTuple):
    exact: tuple[CalibrationProfile, ...] = ()
    possible: tuple[CalibrationProfile, ...] = ()


def tag_sampling(info: ImageInfo) -> Spacing | None:
    """Sampling implied by the TIFF resolution. Identifies a setup, never calibrates it."""
    unit = {"INCH": 25400, "CENTIMETER": 10000}.get(info.resolution_unit)
    if unit is None or info.resolution is None:
        return None
    x, y = (unit * d / n for n, d in info.resolution)
    return Spacing(x, y) if max(x, y) < PRINT_LIMIT else None


def fingerprint(info: ImageInfo) -> Fingerprint:
    meta = info.acquisition
    objective = meta.objective or (meta.nominal + "×" if meta.nominal else "")
    return Fingerprint(meta.instrument, meta.device, objective, meta.binning, meta.zoom,
                       meta.spacing or tag_sampling(info), (info.width, info.height))


def lens(objective: str) -> str:
    """Shorten a lens designation such as PLAN APO 40XC to 40x, for labels only."""
    match = re.search(_POWER, objective, re.I)
    return match[1] + "x" if match else objective


def split_lens(text: str) -> tuple[str, str]:
    """Read magnification and immersion. Text without a magnification stays as it is."""
    text = text.strip()
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return text + "x", ""
    if not re.search(_POWER, text, re.I):
        return text, ""
    # Take the magnification out first, so 25XW and 40xOil give whole words.
    rest = re.sub(_POWER, " ", text, flags=re.I)
    medium = next((_MEDIA[w] for w in re.findall(r"[a-z]+", rest.lower()) if w in _MEDIA), "")
    # A single W is too short to trust in lower case.
    if not medium and re.search(r"\bW\b", rest):
        medium = "Water"
    return lens(text), medium


def lens_label(text: str) -> str:
    """Write an objective as 40x Oil, or 40x if the immersion is unknown."""
    return " ".join(filter(None, split_lens(text)))


def suggest_lens(info: ImageInfo) -> tuple[str, str]:
    """Magnification and immersion to start from. A low NA suggests air, it does not prove it."""
    power, medium = split_lens(fingerprint(info).objective)
    try:
        dry = 0 < float(info.acquisition.na) <= 0.95
    except ValueError:
        dry = False
    return power, medium or ("Air" if power and dry else "")


def agreement(profile: CalibrationProfile, info: ImageInfo) -> list[str]:
    """Name the recorded facts that the profile and the open file share."""
    old, new = profile.fingerprint, fingerprint(info)
    if old is None:
        return []
    agreed = [title for key, title in _NAMES.items()
              if getattr(old, key) and getattr(old, key) == getattr(new, key)]
    if old.sampling and new.sampling and close(old.sampling, new.sampling):
        agreed.append("OME pixel size" if info.acquisition.spacing else "file resolution")
    if old.size == new.size:
        agreed.append("image size")
    return agreed


def close(a: Spacing, b: Spacing) -> bool:
    """Compare the axes known in both, allowing small recalibrations."""
    pairs = [(a.x, b.x)] + ([(a.y, b.y)] if a.y and b.y else [])
    return all(abs(p - q) <= TOLERANCE * max(p, q) for p, q in pairs)


def rescanned(profile: CalibrationProfile, info: ImageInfo) -> bool:
    """The file's own sampling shows the same field of view at another pixel count.

    Scanners offer 512, 1024 or 2048 pixels, square or not, for one optical field.
    """
    old, new, size = profile.fingerprint, fingerprint(info), profile.reference_size
    if old is None or not (old.sampling and new.sampling) or size in (None, new.size):
        return False
    # X alone cannot distinguish a vertical crop from a full-field rescan.
    if old.size != size or old.sampling.y is None or new.sampling.y is None:
        return False
    return close(new.sampling, _scaled(old.sampling, size[0] / info.width, size[1] / info.height))


def _scaled(sampling: Spacing, fx: float, fy: float) -> Spacing:
    return Spacing(sampling.x * fx, sampling.y and sampling.y * fy)


def evidence_for(profile: CalibrationProfile, size, zoom: float | None, spacing: Spacing) -> Fingerprint | None:
    """What files of the same setup would record at another image size or zoom."""
    old = profile.fingerprint
    if old is None or size is None or (old.zoom and zoom != profile.zoom):
        return None
    factor = spacing.x / profile.spacing.x
    return replace(old, size=size, sampling=old.sampling and _scaled(old.sampling, factor, factor))


def contradictions(profile: CalibrationProfile, info: ImageInfo,
                   candidate: Candidate | None = None) -> list[str]:
    """List facts recorded in both files that differ. Missing facts prove nothing."""
    old, new = profile.fingerprint, fingerprint(info)
    if old is None:
        return []
    found = [f"{title} ({getattr(new, key)})" for key, title in _NAMES.items()
             if getattr(old, key) and getattr(new, key) and getattr(old, key) != getattr(new, key)]
    if old.sampling and new.sampling:
        allowed = [old.sampling]
        if candidate and candidate.history in ("resize", "crop_resize"):
            # Editors may keep the original tag or scale it with the image.
            fx = candidate.spacing.x / profile.spacing.x
            fy = candidate.spacing.y / profile.spacing.y if profile.spacing.y else fx
            allowed.append(_scaled(old.sampling, fx, fy))
        if not (candidate is None and rescanned(profile, info)) and not any(close(sampling, new.sampling) for sampling in allowed):
            found.append(f"sampling ({new.sampling.x:.4g} µm/px)")
    return found


def differences(first: ImageInfo, second: ImageInfo) -> list[str]:
    """List recorded facts that rule out a common setup for two files."""
    # Only the evidence is compared, so the spacing of this stand-in is never used.
    return contradictions(CalibrationProfile("Current", "", Spacing(1), "Current", fingerprint=fingerprint(first)),
                          second)


def find(profiles, info: ImageInfo) -> Matches:
    """Exact needs complete, identical evidence including sampling and image size.

    A camera alone cannot reveal the objective, so it only ever suggests profiles.
    """
    new = fingerprint(info)
    exact, possible = [], []
    for profile in profiles:
        old = profile.fingerprint
        if old is None or contradictions(profile, info):
            continue
        same = all(getattr(old, key) == getattr(new, key) for key in _NAMES)
        # Comparing shared axes is enough to suggest a profile. Automatic
        # application also requires the same evidence on both sides.
        if (same and not info.acquisition.ambiguous_setup and old.sampling and new.sampling
                and (old.sampling.y is None) == (new.sampling.y is None)
                and old.size == profile.reference_size == new.size):
            exact.append(profile)
        elif (old.sampling and new.sampling) or any(
                getattr(old, key) and getattr(old, key) == getattr(new, key)
                for key in ("instrument", "device", "objective")):
            possible.append(profile)
    return Matches(tuple(exact), tuple(possible))


def offers(matches: Matches, info: ImageInfo) -> tuple[tuple[CalibrationProfile, ...], tuple[CalibrationProfile, ...]]:
    """Profiles to choose from, or else one per objective to start a profile for this image size from."""
    size = info.width, info.height
    choose = matches.exact or tuple(p for p in matches.possible if p.reference_size in (None, size))
    if choose:
        return choose, ()
    starts = [p for p in matches.possible if rescanned(p, info)] or matches.possible
    found = {}
    # Prefer a measured pixel size over one that was itself calculated.
    for p in sorted(starts, key=lambda p: p.source.startswith(CALCULATED)):
        found.setdefault((p.collection.casefold(), p.instrument.casefold(), lens_label(p.objective)), p)
    return (), tuple(p for p in starts if p in found.values())
