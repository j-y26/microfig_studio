"""Read TIFF headers into a local review CSV without creating calibration profiles."""

import argparse
import csv
from pathlib import Path

from microfig_studio.image_io import inspect_image


def records(folder, facility):
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in (".tif", ".tiff"):
            continue
        info = inspect_image(path)
        meta = info.acquisition
        spacing = meta.spacing if meta else None
        yield {
            "file": path.relative_to(folder).as_posix(), "facility_supplied": facility,
            "microscope": meta.instrument if meta else "", "device": meta.device if meta else "",
            "objective": meta.objective if meta else "", "nominal": meta.nominal if meta else "",
            "na": meta.na if meta else "", "binning": meta.binning if meta else "",
            "zoom": meta.zoom if meta else "", "width_px": info.width, "height_px": info.height,
            "bits_per_channel": info.bits_per_sample, "channels": info.channels,
            "candidate_x_um_px": spacing.x if spacing else "",
            "candidate_y_um_px": spacing.y if spacing else "",
            "source": meta.source if meta else "",
            "review": info.unsupported_reason or meta.warning or
                      ("Confirm spacing" if spacing else "No verified calibration metadata"),
        }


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
