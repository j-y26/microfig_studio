"""Read TIFF headers into a local review CSV without creating calibration profiles."""

import argparse
import csv
from pathlib import Path

from microfig_studio.image_io import inspect_image


def spreadsheet_value(value):
    """Keep numeric measurements numeric and formula-like text literal."""
    if isinstance(value, str) and (value.startswith(("\t", "\r", "\n"))
                                   or value.lstrip().startswith(("=", "+", "-", "@"))):
        return "'" + value
    return value


def records(folder, facility):
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".tif", ".tiff"):
            continue
        try:
            info = inspect_image(path)
        except (OSError, ValueError) as exc:
            info = None
            review = f"Cannot inspect TIFF. {exc}"
        else:
            review = info.unsupported_reason
        meta = info.acquisition if info else None
        spacing = meta.spacing if meta else None
        row = {
            "file": path.relative_to(folder).as_posix(), "facility_supplied": facility,
            "microscope": meta.instrument if meta else "", "device": meta.device if meta else "",
            "objective": meta.objective if meta else "", "nominal": meta.nominal if meta else "",
            "na": meta.na if meta else "", "binning": meta.binning if meta else "",
            "zoom": meta.zoom if meta else "", "width_px": info.width if info else "",
            "height_px": info.height if info else "", "bits_per_channel": info.bits_per_sample if info else "",
            "channels": info.channels if info else "",
            "candidate_x_um_px": spacing.x if spacing else "",
            "candidate_y_um_px": spacing.y if spacing else "",
            "source": meta.source if meta else "",
            "review": review or (meta and meta.warning) or
                      ("Confirm spacing" if spacing else "No verified calibration metadata"),
        }
        yield {key: spreadsheet_value(value) for key, value in row.items()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--facility", default="")
    args = parser.parse_args()
    if args.csv.resolve().is_relative_to(args.folder.resolve()):
        parser.error("Choose a CSV path outside the input folder.")
    rows = list(records(args.folder, args.facility))
    if not rows:
        parser.error("No TIFF files found.")
    with args.csv.open("x", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
