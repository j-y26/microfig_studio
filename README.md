# MicroFig Studio

An offline Python toolkit for preparing microscopy images. Step 1 provides
TIFF inspection, read-only decoding and verified lossless copies. There is
no GUI or scale bar rendering yet.

## Run the tests

Use Python 3.13. From a fresh checkout on Windows (PowerShell), run

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install ".[test]"
.venv\Scripts\python.exe -m pytest -q
```

On Linux, WSL or macOS, run

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install ".[test]"
.venv/bin/python -m pytest -q
```

The tests use the source tree and generate synthetic images in temporary
directories. CI runs the suite on Windows x64 and macOS Apple Silicon.
Use separate virtual environments for Windows and WSL.

## Inspect and copy one image

After installation, run this example with the virtual environment's Python.
Choose an existing output folder outside all source data directories.

```python
from microfig_studio.image_io import inspect_image, load_image, save_tiff

info = inspect_image("originals/sample.tif")
print(info)
if info.supported:
    image = load_image(info.path)
    save_tiff(image, "exports/sample_copy.tif")
else:
    print(info.unsupported_reason)
```

Inspection checks the layout without decoding samples. Loading may still
raise `ImageError` for damaged data. Loaded arrays are read-only, with
height and width first and RGB samples last.

## Compatibility

| TIFF input | Status |
| --- | --- |
| Single-plane MINISBLACK grayscale, unsigned 8 or 16 bit | Synthetic round trips passed |
| Single-plane interleaved RGB, unsigned 8 or 16 bit | Synthetic round trips passed |
| Uncompressed and Deflate without prediction | Synthetic round trips passed |
| Multipage, pyramids, separate channels, alpha, MINISWHITE, palette, signed or floating point, rotated or mirrored, OME and ImageJ | Unsupported |
| Other compression schemes or predictors | Unsupported |
| Actual microscope exports, very large files and tiled inputs | Untested |

The writer creates an uncompressed TIFF and decodes it again to verify
sample values, dimensions, depth, photometric interpretation, resolution
and embedded ICC bytes. Allow memory for both decoded arrays. The test
for ICC checks byte retention only. Color rendering is unverified.

Raw X/Y resolution tags do not establish specimen spacing. Both spacing
fields remain unknown. Descriptions, acquisition metadata and private
tags are omitted. Keep original files for calibration and analysis.

The writer blocks the source folder and its descendants. It cannot
identify unrelated research folders. It publishes a verified temporary
file using a hard link, so the output filesystem must support hard links.
An existing name raises `FileExistsError`. Choose a new filename.
