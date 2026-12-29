"""Image metadata can be retained without retaining the decoded image."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .metadata import Acquisition

import numpy as np
from numpy.typing import NDArray

Rational = tuple[int, int]


@dataclass(frozen=True)
class ImageInfo:
    """Dimensions are source pixels. TIFF resolution is not specimen spacing."""

    path: Path
    width: int
    height: int
    channels: int
    pages: int
    dtype: str
    bits_per_sample: int
    photometric: str
    compression: str
    axes: str
    resolution: tuple[Rational, Rational] | None
    resolution_unit: str
    unsupported_reason: str | None
    spacing_x_um: float | None = None
    spacing_y_um: float | None = None
    acquisition: "Acquisition | None" = None

    @property
    def supported(self) -> bool:
        """Indicate layout compatibility. Decoding can still reveal damage."""
        return self.unsupported_reason is None


@dataclass(frozen=True, eq=False)
class Image:
    """Decoded source samples in YX or YXS order, with optional ICC bytes."""

    info: ImageInfo
    pixels: NDArray[np.uint8 | np.uint16]
    icc_profile: bytes | None = field(default=None, repr=False)
    digest: bytes | None = field(default=None, repr=False)
