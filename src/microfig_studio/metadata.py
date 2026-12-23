"""Read acquisition evidence from a validated single image, without selecting a profile."""

from dataclasses import dataclass
import re
from xml.etree import ElementTree

from .calibration import Spacing, convert_length


@dataclass(frozen=True)
class Acquisition:
    instrument: str = ""
    device: str = ""
    objective: str = ""
    nominal: str = ""
    na: str = ""
    binning: str = ""
    zoom: str = ""
    spacing: Spacing | None = None
    source: str = ""
    warning: str = ""


def _device(node):
    if node is None:
        return ""
    return " ".join(filter(None, (node.get("Manufacturer"), node.get("Model"))))


def _linked(parent, kind, reference):
    """Follow OME IDs. Never substitute the first of several instruments."""
    if parent is None:
        return None
    items = parent.findall("{*}" + kind)
    if reference is not None:
        items = [item for item in items if item.get("ID") == reference.get("ID")]
    return items[0] if len(items) == 1 else None


def _physical_size(root, pixels):
    # OME 2015-01 and 2016-06 specify micrometres when the unit is omitted.
    # Other schemas must state a unit explicitly. Never substitute DPI or Y=X.
    known = root.tag in {
        "{http://www.openmicroscopy.org/Schemas/OME/2015-01}OME",
        "{http://www.openmicroscopy.org/Schemas/OME/2016-06}OME",
    }
    values = []
    for axis in ("X", "Y"):
        key = "PhysicalSize" + axis
        if key not in pixels.attrib:
            values.append(None)
            continue
        unit = pixels.get(key + "Unit", "µm" if known else "")
        values.append(convert_length(float(pixels.get(key)), unit))
    return Spacing(*values) if values[0] is not None else None


def acquisition(tiff):
    """Extract only displayable fields. No serial numbers, paths or acquisition dates."""
    page = tiff.pages[0]
    if not tiff.is_ome:
        # Generic TIFF tags can identify the camera alone. They do not establish
        # the microscope or a verified vendor-specific calibration.
        device = " ".join(str(page.tags.valueof(k) or "") for k in ("Make", "Model")).strip()
        return Acquisition(device=device)

    root = ElementTree.fromstring(tiff.ome_metadata)
    image = root.find("{*}Image")
    pixels = image.find("{*}Pixels")
    instrument = _linked(root, "Instrument", image.find("{*}InstrumentRef"))
    scope = _linked(instrument, "Microscope", None)
    lens = _linked(instrument, "Objective", image.find("{*}ObjectiveSettings"))
    detector = pixels.find("{*}Channel/{*}DetectorSettings")
    camera = _linked(instrument, "Detector", detector)
    objective = _device(lens)
    nominal = lens.get("NominalMagnification", "") if lens is not None else ""
    warnings = []
    # A lens designation can contradict the exported magnification field.
    # Report both, and never derive physical spacing from either.
    match = re.search(r"(\d+(?:\.\d+)?)\s*[x×]", objective, re.I)
    if nominal and match:
        try:
            if float(nominal) != float(match[1]):
                warnings.append(f"Objective model and nominal {nominal}× disagree. Verify the lens.")
        except ValueError:
            warnings.append("Invalid nominal magnification.")
    try:
        spacing = _physical_size(root, pixels)
    except (ValueError, OverflowError):
        spacing = None
        warnings.append("Check the OME pixel size and units.")
    return Acquisition(
        instrument=_device(scope), device=_device(camera), objective=objective,
        nominal=nominal, na=lens.get("LensNA", "") if lens is not None else "",
        binning=detector.get("Binning", "") if detector is not None else "",
        zoom=detector.get("Zoom", "") if detector is not None else "",
        spacing=spacing, source="OME physical pixel size" if spacing else "",
        warning=" ".join(warnings),
    )
