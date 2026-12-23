# MicroFig Studio

An offline desktop viewer for microscopy TIFFs. Inspect one image, enter
verified spatial calibration, preview a horizontal scale bar and export a
native-depth TIFF, a transparent PNG overlay or both.

## Set up and test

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

## Launch the desktop viewer

After installation run `microfig-studio` in the activated environment, or
`python -m microfig_studio.app`. Optionally append a TIFF path. On Windows
use `.venv\Scripts\microfig-studio.exe` without activation. A source checkout
with dependencies already installed can launch directly in WSL or Linux.

```sh
PYTHONPATH=src .venv/bin/python -m microfig_studio.app
```

Use a graphical desktop. WSLg uses Wayland when available. Drop one local
TIFF or open it with Ctrl+O. Opening another image replaces the current
view only after successful decoding. No edits are written to the source.

| Control | Action |
| --- | --- |
| H, then drag | Pan. Middle-button drag works with either tool. |
| Z, then click | Zoom in. Alt-click zooms out. |
| B | Open the scale bar inspector |
| Wheel | Zoom around the pointer |
| Double-click or Ctrl+0 | Fit and follow window size |
| Ctrl+1 | One source pixel per physical display pixel |
| I | Toggle the right inspector |
| Tab | Toggle focus mode while the canvas has focus. Navigate fields in the inspector. |

The display range maps stored values to screen brightness: the minimum and
below show black, the maximum and above show white. It never changes the
data or the exports, and it is not a threshold. 8-bit images always show
0–255. TIFFs store 12- and 14-bit camera data as 16-bit samples without
recording the real depth, so a 16-bit image opens at 0–4095, 0–16383 or
0–65535, depending on its brightest pixel. Images from one camera therefore
share a range and look comparable. The footer shows the detected depth. A
very dim image can be detected as shallower than it is. Expand
**Display range** to choose the bit depth, **Fit intensity** to the darkest
and brightest pixel, or type limits and press Enter. Tick **Keep for next
image** to open later 16-bit images with the same custom limits. This lasts
for the session and the footer marks it as kept. RGB uses the same limits
across channels. The viewer uses full-image buffers, so loading large TIFFs can
temporarily pause the interface.

## Edit and export a scale bar

1. Open a TIFF and choose **Calibration** in the right inspector.
2. Review the acquisition details. Choose **Use OME** to confirm a detected
   physical pixel size, apply a verified profile, or enter spacing in nm/px,
   µm/px or mm/px. Switching the unit converts the entry. One value applies
   to both X and Y. Tick **Non-square pixels** only if they differ, then enter
   X and Y separately. The horizontal bar always uses X.
3. Click **Edit scale bar** or the ruler. Enter a length in nm, µm or mm.
   Switching units converts an explicit length.
   Clear the field to suggest a round length (1, 2 or 5 times a power of ten)
   nearest 17.5% of the field width. Review the actual raster length in µm.
4. Pick a color, corner and thickness, and optionally a length label with its
   text size and a background. **…** opens a custom color with opacity. On a
   grayscale image a custom color becomes the matching gray. **Advanced** sets
   size units, margins, label gap, typeface, bold and background padding, and
   shows only settings that affect the current bar. Size units apply to all
   numeric style dimensions except panel width, which is always in mm and only
   applies to pt. Changing size units converts the values, so the bar looks the
   same. **Reset** restores the default look but keeps size units and panel width.
5. Toggle **Show scale bar** to compare with the original. A hidden or invalid
   bar disables export.
6. Choose **Export** and a separate existing output directory. The worker
   captures the current image and bar, then verifies each file independently.
   A white bar at 65535 can change auto-scaling in external 16-bit viewers.

Switching tabs keeps the preview and settings intact. Appearance never
changes the pixel size. Pixel size and length reset on each successful open.
No microscope profiles are inferred from TIFF resolution, names or dimensions.

## Calibration evidence

The **Calibration** tab shows microscope and objective metadata linked to
the open image, scan zoom, pixel dimensions, binning and available device
information. A dash means the information is missing. Field width and height
are computed from the current image dimensions and accepted X/Y spacing.

For supported single-plane OME RGB images, physical pixel sizes in nm, µm or
mm are offered for confirmation. [OME 2015-01](https://www.openmicroscopy.org/Schemas/Documentation/Generated/OME-2015-01/ome_xsd.html)
and [OME 2016-06](https://www.openmicroscopy.org/Schemas/Documentation/Generated/OME-2016-06/ome_xsd.html)
default omitted physical-size units to µm. Missing Y spacing stays unknown.
An override differing by more than 1% of the larger known value on either
axis requires confirmation. Inspect warnings about inconsistent lens metadata.

Only verified instrument-specific mappings may supplement OME. No such
mapping is enabled yet. Generic TIFF make/model can identify a camera alone.
TIFF resolution, filenames and scan dimensions cannot establish a microscope
or pixel size. Separate configurations can describe different scan widths,
fields of view, zoom factors or export histories.

Run the optional local audit on a private folder after installation with
`python examples/audit_metadata.py INPUT_FOLDER NEW_REPORT.csv`. Supply
`--facility NAME` for a user-provided label. Store the CSV outside the input
folder. It contains relative filenames and selected metadata. No profiles are
created by the audit.

## Reuse microscope profiles and appearance presets

With an image open, use the two independent libraries in the right inspector.

- **Calibration → Save as…** records the current spacing and reference dimensions.
  Give the setup a unique name, describe the acquisition and enter the source
  of the verified calibration. Zoom is descriptive. Use a separate record for
  each configuration that changes spatial sampling.
- **Profiles…** groups configurations by facility, then microscope. Unassigned
  entries stay accessible. The same configuration name can occur on different
  instruments. Search across groups by name, instrument, objective, setup or
  notes. Review
  the setup, then confirm original sampling, an unresampled crop, a full-field
  resize or a resized crop. The last option needs the crop dimensions before
  resizing, entered as width × height. If sampling is uncertain, leave the
  profile unapplied. The last profile is highlighted only.
- **Scale bar → Save as…** stores the current appearance including size units
  and panel width. **Presets…** applies it without changing length or spacing.
  Grayscale conversion affects the displayed colors, leaving saved presets intact.
- Use **Edit** to rename or update metadata. Tick the option to replace values
  with the current inspector settings. Duplicate creates an independent record.
  Archived items can be restored from **Show archived only**.
- Each library has separate JSON export and import. Exports include archived
  entries and any notes. They omit local preferences and image data. Identical
  records are skipped. Conflicting records are copied with unique IDs or names.

Library changes are saved immediately. Closing the window saves the appearance
and last successful output directory. Qt stores versioned `settings.json` in
the per-user application configuration directory (typically
`~/.config/MicroFig Studio/` on Linux). `settings.bak` holds the previous version.
If settings cannot be read, the application leaves them untouched and opens
with defaults. Close the app and preserve the invalid file before restoring
a known-good backup.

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

## Calculate a horizontal scale bar

Use a confirmed spacing for the current acquisition. This synthetic example
uses the supported `info` above and requires an image at least 308 pixels wide.

```python
from microfig_studio.calibration import Calibration, Candidate, Spacing

manual = Candidate(info, Spacing(x=0.1625), source="Synthetic example")
bar = Calibration((manual,)).horizontal_bar(50, "µm")
print(bar.width_px, bar.effective_um)  # 308 pixels, 50.05 µm
```

- Spacing uses µm per pixel. Use `convert_length(value, unit)` to normalize
  nm, µm or mm. A missing Y remains unknown. Horizontal bars use only X.
- For a known physical field use `Spacing.from_field(info, width, height, unit)`.
  For a verified fixed setup use `CalibrationProfile.for_image` on a profile
  instance and explicitly confirm the image history.
- `unchanged` checks any reference dimensions. An unresampled `crop` retains
  spacing. A full-field `resize` scales each axis by reference/current pixels.
  For `crop_resize`, supply the pre-resize crop size as (width, height).
  Magnification, zoom and dimensions alone never establish spacing.
- Supply confirmed candidates for one image in preferred order. A spread
  greater than 1% of the largest known value on either axis flags a conflict.
  This provisional tolerance compares all sources. Resolve conflicts with
  `Calibration((manual, other), selected=1)` to choose the second candidate.
  Otherwise the first candidate is used intact, without averaging.
- Round to the nearest source pixel with exact halves rounded up. A zero
  raster width or a requested length beyond the image blocks calculation.
  Review the effective length, especially for short bars. Rendering checks
  margins, label outlines, padding and bar bounds together.
- Profiles and decisions are in memory only. Calculations do not modify
  the original image, TIFF tags or the Step 1 copy writer.

## Render and export

Run `python examples/render_demo.py` after installing the project in the
active virtual environment. Each run creates a new folder under `outputs/`
with a synthetic original, annotated TIFF, transparent PNG and RGB preview.
The 16 µm bar spans one horizontal ring interval (128 source pixels).

For a supported image and the confirmed `manual` candidate above, use

```python
from PySide6.QtGui import QGuiApplication
from microfig_studio.rendering import LABELED_WHITE, export, render

# Keep one application alive for font processing in a headless script.
app = QGuiApplication.instance() or QGuiApplication(["script", "-platform", "offscreen"])
annotation = render(Calibration((manual,)), 50, "µm", LABELED_WHITE)
png, tiff = export(image, annotation, "exports", mode="both")
```

- Choose `both`, `overlay` or `tiff`. Each returns a tuple of saved paths.
  Names use `_overlay.png` and `_sb.tif`, with a shared number for collisions.
  Each file is verified independently. If TIFF export fails, a successfully
  saved overlay remains available.
- The default is a white, unlabeled, bottom-right bar. Other presets include
  `PUBLICATION_BLACK` and `LABELED_WHITE`. Labels show the requested length.
  The bar keeps its corner margin. A label is centred over the bar, moving
  inward when it is wider. Labels sit at the same height for nm, µm and mm.
  Font selection uses system fonts, so glyphs may vary by platform.
- Set `Style(sizing="pt", panel_mm=50)` for publication points at the intended
  panel width. The defaults use a 1 pt bar and 7 pt label. Alternatively
  use `"px"` for source pixels or `"%"` for percentages of image width.
  Thickness, margins, padding, gap and font size share this unit.
  These settings never change the calculated bar length.
- Colors use 8-bit RGBA tuples. Grayscale requires equal red, green and blue.
  Opaque white maps to 65535 in 16-bit images and can change viewer auto-scaling.
  Use annotated TIFFs for presentation. Retain originals for analysis.
- Place the full PNG canvas at the original top-left pixel at 100% scale.
  Transform the image and overlay together. PNG verification requires multiple
  full-size buffers, each using four bytes per pixel. Qt decoding limits and
  available memory can restrict very large exports.

## Compatibility

| TIFF input | Status |
| --- | --- |
| Single-plane MINISBLACK grayscale, unsigned 8 or 16 bit | Synthetic round trips passed |
| Single-plane interleaved RGB, unsigned 8 or 16 bit | Synthetic round trips passed |
| Uncompressed and Deflate without prediction | Synthetic round trips passed |
| One self-contained OME RGB plane matching the TIFF directory | Synthetic tests and four real exports at 2304 × 2304 passed (one 8-bit, three 16-bit) |
| LZW, interleaved 8-bit RGB strips, standard fill order, no predictor | Synthetic tests and four real exports at 1024 × 1024 passed |
| Multipage, pyramids, separate channels, alpha, MINISWHITE, palette, signed or floating point, rotated or mirrored, other OME layouts and ImageJ | Unsupported |
| Other compression schemes or predictors | Unsupported |
| Phase-contrast RGB TIFF, 1600 × 1200, Deflate, no resolution tags | Three real exports opened and round-tripped. Specimen spacing unknown. |
| Other microscope exports, very large files and tiled inputs | Untested |

For supported Nikon files, MicroFig checks the OME dimensions and channel
mapping, then decodes the single RGB TIFF page directly. Stacks and linked
files are blocked. LZW uses tifffile when its codec is available, otherwise
the built-in strip decoder handles the supported layout. The latter may
take longer on large images.

The writer creates an uncompressed TIFF and decodes it again to verify
sample values, dimensions, depth, photometric interpretation, resolution
and embedded ICC bytes. Allow memory for both decoded arrays. The test
for ICC checks byte retention only. Color rendering is unverified.

Raw X/Y resolution tags do not establish specimen spacing. Equivalent
resolution fractions are compared exactly. OME physical sizes are not applied
automatically. Confirm the pixel size in the inspector for each image. Descriptions, acquisition metadata and private
tags are omitted. Keep original files for calibration and analysis.

The writer blocks the source folder and its descendants. It cannot
identify unrelated research folders. It publishes a verified temporary
file using a hard link, so the output filesystem must support hard links.
An existing name raises `FileExistsError`. Choose a new filename.
