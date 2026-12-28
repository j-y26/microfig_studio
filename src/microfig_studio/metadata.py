"""Read acquisition evidence from a validated single image, without selecting a profile."""

from dataclasses import dataclass
import re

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
    ambiguous_setup: bool = False


def _device(node):
    if node is None:
        return ""
    return " ".join(filter(None, (node.get("Manufacturer"), node.get("Model"))))


def _linked(root, parent, kind, references, warnings):
    """Resolve a unique ID in the selected instrument, never in a different one."""
    items = parent.findall("{*}" + kind) if parent is not None else []
    if not references and not items:
        return None
    if len(references) == 1:
        key = references[0].get("ID", "")
        items = [item for item in items if key.strip() and item.get("ID") == key]
    if len(references) <= 1 and len(items) == 1:
        # A single unreferenced component is common in flat microscope exports.
        # A repeated target ID elsewhere makes even an explicit link ambiguous.
        key = items[0].get("ID")
        if not key or sum(node.get("ID") == key for node in root.findall(".//{*}" + kind)) == 1:
            return items[0]
    warnings.append(f"Missing or ambiguous OME {kind.lower()} reference.")
    return None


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


def acquisition(page, root):
    """Extract only displayable fields. No serial numbers, paths or acquisition dates."""
    if root is None:
        # Generic TIFF tags can identify the camera alone. They do not establish
        # the microscope or a verified vendor-specific calibration.
        device = " ".join(str(page.tags.valueof(k) or "") for k in ("Make", "Model")).strip()
        return Acquisition(device=device)

    image = root.find("{*}Image")
    pixels = image.find("{*}Pixels")
    warnings = []
    instrument = _linked(root, root, "Instrument", image.findall("{*}InstrumentRef"), warnings)
    scope = _linked(root, instrument, "Microscope", [], warnings)
    lens = _linked(root, instrument, "Objective", image.findall("{*}ObjectiveSettings"), warnings)
    settings = pixels.findall("{*}Channel/{*}DetectorSettings")
    detector = settings[0] if len(settings) == 1 else None
    # Some exports record binning directly without defining any detector ID.
    # Keep that channel fact, but never attach it to an unresolved camera.
    camera = None
    if detector is None or "ID" in detector.attrib or root.find("{*}Instrument/{*}Detector") is not None:
        camera = _linked(root, instrument, "Detector", settings, warnings)
        if camera is None:
            detector = None
    ambiguous_setup = bool(warnings)
    objective = _device(lens)
    nominal = lens.get("NominalMagnification", "") if lens is not None else ""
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
        warning=" ".join(warnings), ambiguous_setup=ambiguous_setup,
    )
