"""Specimen calibration and horizontal geometry in original image pixels."""

from dataclasses import dataclass, field
from datetime import date
from fractions import Fraction
from math import isfinite
from typing import Literal
from uuid import uuid4

from .models import ImageInfo

# Accept both Unicode micro characters and an ASCII keyboard equivalent.
_UM = {"nm": 0.001, "µm": 1, "μm": 1, "um": 1, "mm": 1000, "cm": 10000}
History = Literal["unchanged", "crop", "resize", "crop_resize"]
Size = tuple[int, int]  # width, height in source pixels


def _positive(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number.")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} is out of range.") from exc
    if not isfinite(value) or value <= 0:
        raise ValueError(f"{label} must be finite and positive.")
    return value


def _scaled(value: float, numerator: float, denominator: float) -> float:
    """Avoid intermediate float rounding when converting units or resizing."""
    result = Fraction(str(value)) * Fraction(str(numerator)) / Fraction(str(denominator))
    try:
        return _positive(float(result), "Scaled value")
    except OverflowError as exc:
        raise ValueError("Scaled value is out of range.") from exc


def _size(size: Size) -> None:
    if len(size) != 2 or any(type(n) is not int or n <= 0 for n in size):
        raise ValueError("Width and height must be positive integer pixel counts.")


def convert_length(value: float, unit: str, to: str = "µm") -> float:
    """Convert positive physical lengths or spacings, defaulting to micrometres."""
    if unit not in _UM or to not in _UM:
        raise ValueError("Use nm, µm, mm or cm.")
    value = _positive(value, "Length")
    # Decimal inputs such as 150 nm and 0.15 µm should give identical ties.
    return _scaled(value, _UM[unit], _UM[to])


@dataclass(frozen=True)
class Spacing:
    """Physical size of one pixel along each known axis, in µm/px."""

    x: float
    y: float | None = None

    def __post_init__(self):
        _positive(self.x, "X spacing")
        if self.y is not None:
            _positive(self.y, "Y spacing")

    @property
    def anisotropic(self) -> bool | None:
        """Unknown Y is neither evidence for nor against square pixels."""
        return None if self.y is None else self.x != self.y

    @classmethod
    def from_field(cls, image: ImageInfo, width: float, height: float | None = None,
                   unit: str = "µm") -> "Spacing":
        """Use a known physical field for this image, including any crop."""
        _size((image.width, image.height))
        x = _scaled(convert_length(width, unit), 1, image.width)
        y = None if height is None else _scaled(convert_length(height, unit), 1, image.height)
        return cls(x, y)


def reference_spacing(distance: float, unit: str, pixels: float, limit: float) -> float:
    """Convert a known distance across a source-pixel span into µm/px."""
    _positive(pixels, "Reference length")
    if pixels > limit:
        raise ValueError("Reference length exceeds the image in this direction.")
    return _scaled(convert_length(distance, unit), 1, pixels)


def spacings_agree(*spacings: Spacing) -> bool:
    """Allow a spread of at most 1% of the largest known value on each axis."""
    for axis in ("x", "y"):
        values = [getattr(spacing, axis) for spacing in spacings]
        known = [value for value in values if value is not None]
        if len(known) < 2:
            continue
        # Compare decimal endpoints directly. Float subtraction can push a pair
        # such as 0.495 and 0.5 just outside the inclusive boundary.
        if Fraction(str(min(known))) * 100 < Fraction(str(max(known))) * 99:
            return False
    return True


@dataclass(frozen=True)
class Candidate:
    """One confirmed source for a specific image. Direct entry is per-image only."""

    image: ImageInfo
    spacing: Spacing
    source: str
    profile_id: str | None = None
    history: History | None = None
    crop_size: Size | None = None

    def __post_init__(self):
        if not self.image.supported:
            raise ValueError(self.image.unsupported_reason)
        _size((self.image.width, self.image.height))
        if not isinstance(self.spacing, Spacing) or not self.source.strip():
            raise ValueError("Provide spacing and a calibration source.")


@dataclass(frozen=True)
class Fingerprint:
    """What a file says about its acquisition. Recognises a saved setup, never sets a size."""

    instrument: str = ""
    device: str = ""
    objective: str = ""
    binning: str = ""
    zoom: str = ""
    sampling: Spacing | None = None
    size: Size = (1, 1)

    def __post_init__(self):
        if not all(isinstance(s, str) for s in (self.instrument, self.device, self.objective,
                                                self.binning, self.zoom)):
            raise ValueError("Fingerprint fields must be text.")
        if self.sampling is not None and not isinstance(self.sampling, Spacing):
            raise ValueError("Invalid fingerprint sampling.")
        _size(self.size)


@dataclass(frozen=True)
class CalibrationProfile:
    """A fixed, independently verified acquisition setup. Zoom is descriptive."""

    name: str  # Chosen by the user. Empty means the default, made from the other fields
    configuration: str
    spacing: Spacing
    source: str
    reference_size: Size | None = None
    instrument: str = ""
    objective: str = ""
    collection: str = ""  # Any group of profiles, such as one lab or imaging center
    zoom: float | None = None
    verified_on: date | None = None
    notes: str = ""
    fingerprint: Fingerprint | None = None
    preset_id: str = ""  # Default appearance, never part of the calibration itself
    short_name: str = ""  # Stands for the microscope in default names
    profile_id: str = field(default_factory=lambda: str(uuid4()))

    def __post_init__(self):
        if not all(s.strip() for s in (self.source, self.profile_id)):
            raise ValueError("Profile requires an ID and source.")
        if not isinstance(self.spacing, Spacing):
            raise ValueError("Profile requires verified spacing.")
        if self.reference_size is not None:
            _size(self.reference_size)
        if self.zoom is not None:
            _positive(self.zoom, "Zoom")

    def at(self, size: Size | None, zoom: float | None) -> Spacing | None:
        """Pixel size when the same field is scanned at another size or zoom, or None if that is unknown."""
        if size == self.reference_size and zoom == self.zoom:
            return self.spacing
        new, old = size or (1, 1), self.reference_size or (1, 1)
        if (size is None) != (self.reference_size is None) or (zoom is None) != (self.zoom is None):
            return None
        if old[0] * new[1] != old[1] * new[0]:
            return None  # Another shape may be a smaller region instead
        above, below = old[0] * (self.zoom or 1), new[0] * (zoom or 1)
        return Spacing(_scaled(self.spacing.x, above, below), self.spacing.y and _scaled(self.spacing.y, above, below))

    def for_image(self, image: ImageInfo, *, history: History,
                  crop_size: Size | None = None) -> Candidate:
        """Apply only an explicitly confirmed history, even for equal dimensions."""
        current = (image.width, image.height)
        _size(current)
        reference = self.reference_size
        if history not in ("unchanged", "crop", "resize", "crop_resize"):
            raise ValueError("Confirm the acquisition and crop or resize history.")
        if history == "unchanged" and reference and reference != current:
            raise ValueError("Dimensions differ. Confirm the crop or resize history.")
        if history == "crop_resize":
            if crop_size is None:
                raise ValueError("Supply the pre-resize crop size or use the known field.")
            _size(crop_size)
        elif crop_size is not None:
            raise ValueError("Only crop_resize accepts a pre-resize crop size.")

        # A crop changes the extent but never the sampling interval.
        crop = crop_size if history == "crop_resize" else current
        if history in ("crop", "crop_resize") and reference:
            if crop[0] > reference[0] or crop[1] > reference[1]:
                raise ValueError("Crop exceeds the reference dimensions. Save a separate profile for this scan size.")

        spacing = self.spacing
        if history in ("resize", "crop_resize"):
            original = crop_size if history == "crop_resize" else reference
            if original is None:
                raise ValueError("Full-field resize requires reference dimensions.")
            # Each axis preserves its own physical extent through resampling.
            x = _scaled(spacing.x, original[0], image.width)
            y = None if spacing.y is None else _scaled(spacing.y, original[1], image.height)
            spacing = Spacing(x, y)
        return Candidate(image, spacing, self.source, self.profile_id, history, crop_size)


@dataclass(frozen=True)
class BarGeometry:
    requested_um: float
    target_px: float
    width_px: int
    effective_um: float


@dataclass(frozen=True)
class Calibration:
    """Retain the alternatives and explicit decision without editing TIFF metadata."""

    candidates: tuple[Candidate, ...]
    selected: int | None = None

    def __post_init__(self):
        if not self.candidates:
            raise ValueError("Missing calibration.")
        if any(c.image != self.candidates[0].image for c in self.candidates):
            raise ValueError("Candidates must describe the same image.")
        if self.selected is not None and (
            type(self.selected) is not int or not 0 <= self.selected < len(self.candidates)
        ):
            raise ValueError("Invalid calibration selection.")

    @property
    def conflict(self) -> bool:
        return not spacings_agree(*(candidate.spacing for candidate in self.candidates))

    @property
    def effective(self) -> Candidate:
        # Never average spacings or borrow Y from another acquisition.
        if self.selected is None and self.conflict:
            raise ValueError("Conflicting calibration sources. Select one explicitly.")
        return self.candidates[self.selected if self.selected is not None else 0]

    def horizontal_bar(self, length: float, unit: str = "µm") -> BarGeometry:
        """Round to the nearest source pixel, resolving exact halves upward."""
        candidate = self.effective
        requested = convert_length(length, unit)
        x = candidate.spacing.x
        target = Fraction(str(requested)) / Fraction(str(x))
        if target > candidate.image.width:
            raise ValueError("Requested bar exceeds the image width.")
        width = int(target + Fraction(1, 2))
        if width == 0:
            raise ValueError("Requested bar rounds to zero pixels.")
        return BarGeometry(requested, float(target), width, _scaled(x, width, 1))
