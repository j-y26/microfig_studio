"""Suggest informative export names that are valid on Windows, macOS and Linux."""

from dataclasses import dataclass
import re

from .calibration import Spacing, convert_length
from .image_io import path_key
from .models import ImageInfo
from .rendering import format_length

# Later features can add their own short tag before the scale bar, such as {crop}.
DEFAULT = "{name}_scaled_{bar}"
TOKENS = ("name", "bar", "objective", "pixel")


@dataclass(frozen=True)
class Options:
    """Export choices remembered between sessions."""

    pattern: str = DEFAULT
    same_folder: bool = True
    compression: str = "lzw"
    overlay: bool = False
    record: bool = True


def clean(text: str) -> str:
    """Replace characters that Windows refuses and avoid its reserved names."""
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", text).strip().rstrip(" .")
    if not text:
        raise ValueError("Enter a file name.")
    if re.match(r"(con|prn|aux|nul|com\d|lpt\d)(\.|$)", text, re.I):
        text = "_" + text
    return text


def output_name(pattern: str, info: ImageInfo, bar_um: float, unit: str, objective: str = "",
                spacing: Spacing | None = None) -> str:
    """Fill the pattern without an extension. An unknown value takes its separator with it."""
    values = {
        "name": info.path.stem,
        "bar": format_length(convert_length(bar_um, "µm", unit)) + unit.replace("µ", "u"),
        "objective": objective,
        "pixel": f"{spacing.x:.4g}umpx" if spacing else "",
    }

    def fill(match):
        if match[1] not in values:
            raise ValueError(f"Unknown {{{match[1]}}}")
        return values[match[1]] or "\0"

    text = re.sub(r"\{(\w*)\}", fill, pattern)
    text = re.sub(r"^\0[_\- ]*|[_\- ]*\0", "", text)
    return clean(text)


def unique(names: list[str]) -> list[str]:
    """Number repeated names, ignoring case as Windows and macOS do."""
    taken = {path_key(name) for name in names}
    used, result = set(), []
    for name in names:
        choice, number = name, 2
        while path_key(choice) in used or (choice != name and path_key(choice) in taken):
            choice = f"{name}_{number}"
            number += 1
        used.add(path_key(choice))
        result.append(choice)
    return result
