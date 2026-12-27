"""Check the collections in profiles/ and rebuild the list that the app downloads."""

from pathlib import Path
import sys

from microfig_studio.online import INDEX, build_index


def main():
    folder = Path(__file__).resolve().parents[1] / "profiles"
    try:
        raw, warnings = build_index(folder)
    except ValueError as error:
        print(f"Nothing was changed.\n{error}", file=sys.stderr)
        return 1
    (folder / INDEX).write_bytes(raw)
    for warning in warnings:
        print(f"Warning. {warning}")
    print(f"Updated {folder / INDEX}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
