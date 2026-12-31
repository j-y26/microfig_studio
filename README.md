# MicroFig Studio

A desktop viewer for microscopy TIFFs. It works offline. Open any number of images, enter
verified spatial calibration, preview a horizontal scale bar and export
native-depth TIFFs, with the bar alone as a transparent PNG if you want it.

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
`python -m microfig_studio.app`. Optionally append TIFF paths. On Windows
use `.venv\Scripts\microfig-studio.exe` without activation. A source checkout
with dependencies already installed can launch directly in WSL or Linux.

```sh
PYTHONPATH=src .venv/bin/python -m microfig_studio.app
```

Use a graphical desktop. WSLg uses Wayland when available. Drop local TIFFs or select them
with Ctrl+O. Opening adds images to the list on the left and never replaces one that is
already open. No edits are written to the source.

A splash screen shows the version and what is loading for at least 1.5 seconds. Click it to skip the wait.

MicroFig runs in one window per computer account. Starting it again brings the open window
forward and adds any TIFFs you passed. If a dialog is open, they are added once it closes.
Windows and WSL count separately. If the running copy does not respond, a message says so
and no second window opens. If MicroFig cannot lock its configuration folder or
start its local file receiver, it reports the problem and exits to protect open images.

| Control | Action |
| --- | --- |
| H, then drag | Pan. Middle-button drag works with any tool. |
| C, then drag | **Calibrate from reference**. Hold Shift to snap in 45° steps. Esc cancels the drag or leaves the tool. |
| Z, then click | Zoom in. Alt-click zooms out. |
| Right edge | **Info**, **Calibrate** and **Scale bar** open their panel. Click the open one again to hide it. An amber dot means the image needs a pixel size or a confirmation. |
| B | Open the scale bar panel and go to the length |
| Esc | Return to the canvas |
| Ctrl+W | Close the current image |
| Ctrl+Shift+W | Close all images |
| Wheel | Zoom around the pointer |
| Ctrl+0 or double-click with Pan or Zoom | Fit and follow window size |
| Ctrl+1 | One source pixel per physical display pixel |
| **Menus** | File, Edit, View and Help hold the main commands and show their keys. Alt+F, E, V or H opens one. Gray Help entries are not available yet. |
| Ctrl+Shift+O | Open all TIFFs directly inside a folder. Subfolders are left out. |
| Ctrl+E | Export |
| **View → Text size** | Make all text and panels smaller or larger, from 90 to 150%. Kept for later sessions. Images and exports do not change. |
| I | Show or hide the right panel. If the window is too narrow for the image list and this panel, opening one hides the other. |
| Tab | Toggle focus mode while the canvas has focus. On Windows the window buttons stay. Navigate fields in the panel. |

The display range maps stored values to screen brightness: the minimum and
below show black, the maximum and above show white. It never changes the
data or the exports, and it is not a threshold. 8-bit images always show
0–255. TIFFs store 12- and 14-bit camera data as 16-bit samples without
recording the real depth, so a 16-bit image opens at 0–4095, 0–16383 or
0–65535, depending on its brightest pixel. Images from one camera therefore
share a range and look comparable. The footer shows the detected depth. A
very dim image can be detected as shallower than it is. Expand
**Display range** to choose the bit depth, **Fit intensity** to the darkest
and brightest pixel, or type limits and press Enter. Tick **Keep range**
to open later 16-bit images with the same custom limits. This lasts
for the session and the footer marks it as kept. RGB uses the same limits
across channels. The viewer uses full-image buffers, so loading large TIFFs can
temporarily pause the interface.

## Edit and export a scale bar

1. Open a TIFF and choose **Calibrate** on the right edge.
2. A saved profile that matches the file applies itself with its scale bar
   preset. You can also pick a suggested profile or apply one from the Profile
   Manager. Review any prefilled OME pixel size, or enter spacing in nm/px,
   µm/px or mm/px, then click **Apply calibration**. Switching the unit converts the entry. One value applies
   to both X and Y. Tick **Non-square pixels** only if they differ, then enter
   X and Y separately. The horizontal bar always uses X.
3. Click **Edit scale bar**, or **Scale bar** on the right edge. Enter a length in nm, µm, mm or cm.
   Switching units converts an explicit length.
   Clear the field to suggest a round length nearest 20% of the field width,
   such as 75, 100, 150, 200, 300 or 500 µm. Review the actual raster length in µm.
4. Pick a color, corner and thickness. The length label is on by default, with its
   text size, typeface and place above or below the bar. **…** opens a custom
   color with opacity. On a grayscale image a custom color becomes the matching
   gray. **Advanced** sets size units, margins, label gap, bold and background
   padding, and shows only settings that affect the current bar. **Reset**
   restores the default look but keeps the size units.
   - The default is a 1.5% bar with a bold label, a 1% label gap, a 2% Y margin and no
     background. A label below the bar in a bottom corner uses a 1% Y margin. Moving the
     label or bar switches between the two until you set your own Y margin.
   - Sizes are **%** of the image width (or of twice the height on a longer strip), so bar and text look the same at 512, 1024
     or 2048 pixels when the images are shown equally wide. Whole source pixels
     are drawn, so the height is exact to half a pixel. **px** is an exact count
     instead, and looks thicker on smaller images. Switching converts the values.
   - The default typeface is Arial. The menu lists the installed fonts common in
     scientific figures. If a typeface is not installed, the inspector names
     the substitute. Its name stays in the preset for computers that have it.
   - Looks saved in points by earlier versions are converted to % and render the same.
5. Toggle **Show scale bar** to compare with the original. A hidden or invalid
   bar disables export.
6. Choose **Export** and check the name. See [Export](#export) below.
   A white bar at 65535 can change auto-scaling in external 16-bit viewers.

Switching tabs keeps the preview and settings intact. Appearance never
changes the pixel size. Pixel size and length reset on each successful open,
before any matching profile is applied.

## Work with several images

The list on the left holds every open image. Use the top button on the left
toolbar to hide or show it.

- Files are read one at a time. A progress window appears if this takes a moment, for example from a network drive.
  **Cancel** finishes the current file and then adds none of the batch.
- Opened images stay in memory for quick switching, up to a quarter of the available memory. Beyond that, the
  image you viewed longest ago is read again when you return to it. Export always reads the original.
- MicroFig refuses an image that needs more memory than is free, before reading it. On macOS it cannot check this.
- **Click** an image to work on it. Each image keeps its own pixel size, bar and look, so
  you can switch at any time. Opening a file that is already open selects it. If the file
  changed on disk, it is read again.
- **•** marks settings changed since the image was opened or last exported. A profile that
  applies itself and the display range do not count as changes.
- **Close** with ×, Ctrl+W or the right-click menu. Delete closes the images selected in the list.
  Images with unexported changes ask once whether to export, discard or cancel. Quitting asks the same.
  Edits are not kept after quitting.

### Shots

Channels of one shot and their merge appear as a group, such as `20X · 4 images`. Files are grouped
when they share a folder, image size and the start of their name, and nothing recorded in them
differs. The last word can be anything: `20X_DAPI`, `20X_my stain` and `20X_Merged` belong together.
A last part that is only a number or magnification (`001`, `20x`) keeps files apart.

- Click the arrow to fold a group. Click its name to select all its images.
- **Pixel size** updates the current preview as you type. **Apply calibration** makes
  the measurement available for export. **Apply to linked images** includes compatible
  members of this shot in that click. Untick it to apply only to the current image.
  The footer reports skipped images. Hover over it for filenames and reasons.
- Linked application preserves other images' different pixel sizes, existing profile
  choices, unfinished edits and pending confirmations. It skips conflicting acquisition
  metadata. To replace a calibration deliberately, select the image and apply directly,
  or review the change in **Apply to…**.
- Picking a suggested profile also uses the inspector checkbox. In the Profile Manager,
  use the checkbox above **Apply to image** to include the shot. Both actions apply the
  profile and its scale bar preset together.
- Bar length and appearance changes follow immediately on images that had matching settings.
  Colors and **Show scale bar** belong to each image.
- A file opened later can join its group. A previously applied measurement can be
  copied to it with another **Apply calibration** or **Apply to…** action.
- Right-click to **Group** any images of equal size, **Ungroup**, or **Remove from group**. Settings stay.
  Groups last until the images are closed.

### Apply and export

To treat several images together, select them with Ctrl/Cmd or Shift. With one image selected
the two buttons below the list cover all open images. Their text says which applies.

1. **Apply to…** copies pixel size, bar length or appearance from the current image. It lists
   the exact change for every image before anything happens. Untick any you want to leave alone.
   Here and in **Export**, the arrow keys move between rows and Space ticks them.
   - Apply the source calibration first to enable pixel-size copying. Bar length and appearance
     can be copied while the pixel size is still a draft.
   - Amber rows require an explicit tick to replace a measurement or review a conflict.
     Images you untick stay excluded when you change the settings to copy.
   - A different image size or contradictory metadata keeps the image's own pixel size.
     Length and appearance can still be copied.
   - A blank length keeps automatic sizing per image. A bar wider than an image is not applied.
   - If the new size conflicts with an image's OME pixel size, confirm it on that image.

   **Reset settings** in the right-click menu restores the starting appearance and
   checks the current library again for a unique match.
2. **Export** offers this image, the selected images or all open images.

## Export

One window covers one or many images. Nothing is written until you confirm it.

- **Name** starts as `<original>_scaled_<bar length>`, such as `20X_Merged_scaled_50um.tif`.
  Type another, or double-click a name in the list. **Name pattern** changes the default and
  also accepts `{objective}` and `{pixel}`. Equal names in one folder are numbered.
- **Folder** starts beside the original. Choose a separate export folder when keeping
  derivatives apart from source images. MicroFig protects open originals and refuses
  linked destinations. Check the names of closed images before allowing replacement.
- **Skip** is the default for existing files. **Overwrite** applies only to the paths
  shown for that image. For multiple conflicts, expand **Show Details** to review the full
  list before applying one decision to all. Skipping an image skips its TIFF and overlay together.
  A new or changed destination requires another review.
- **TIFF** is LZW (default), ZIP or uncompressed. All three keep every pixel value. ZIP is usually the
  smallest, and LZW can make 16-bit images larger.
- **Save scale bar as PNG** adds a transparent PNG named `…_overlay.png`.
  It starts unticked every time. If a full-size PNG exceeds Qt’s image reading
  limit, the export window flags that image before writing. Untick the option
  to export its TIFF alone, or continue with the other ready images.
- **Save export record** is on by default and remembered. See [Export record](#export-record).
- Export review shows the requested length, width in source pixels and calibration source.
  When rounding changes the physical length, the rendered length appears alongside the
  request in the same unit. An amber warning flags requests below one source pixel.
- Images that are not ready are listed with the reason. Untick any you want to leave out.

MicroFig checks the original against the SHA-256 digest recorded when it opened.
Reopen a changed source and review its calibration before exporting. For each image,
MicroFig verifies the TIFF and any requested PNG before publishing either file.
If publication fails partway through, the report lists files already saved and the failed
path. Review those paths before retrying. The image stays unexported. Other images
continue, and stopping keeps finished files. Your folder, format and pattern are remembered.

### Export record

`a_scaled_50um.tif` comes with `a_scaled_50um.microfig.json`. This small text file holds the pixel size and
where it came from, the profile, the scale bar settings, the typeface that was drawn, and checksums of
the original and the exported files. It also stores the drawn bar and label as a picture, so the image can be
rebuilt exactly on a computer with other fonts.

- It contains the file name of the original, but no folders, profile notes, collection or user name.
  The calibration source is included as you typed it.
- It is written last. If you replace an image without saving a record, an older record beside it no longer
  matches. The export window says so and leaves that file alone.
- MicroFig does not open records yet. To rebuild an image, run

```python
from pathlib import Path
from microfig_studio.record import read_record, rebuild

record = read_record(Path("a_scaled_50um.microfig.json").read_bytes())
image = rebuild(record, Path("a.tif"))  # Refuses any file other than the original
print(image.pixels.shape, image.pixels.dtype)
```

## Calibration evidence

### Calibrate from reference

Choose the ruler with a gear on the left or press **C** on the canvas. Trace a known
distance in the source image, such as an existing scale bar. Drag either endpoint to
refine the line. Hold **Shift** for horizontal, vertical or 45° lines. Zoom and pan do
not change the source pixel count. If the canvas suggests it, zoom in and trace again for
a more precise length. The trace is temporary and never appears in exports.

Enter the **Known distance** and its unit. Correct **Reference length** in pixels if
needed. The canvas label shows the traced length and the calculation uses the edited
value. You can also enter the length without drawing. For example, 50 µm across
200 pixels gives 0.25 µm/px.

One reference in any direction sets both axes, because pixels are assumed to be square.
The calibration source records this. Tick **Non-square pixels** if the pixel height
differs from its width. X and Y then each need a reference, as in manual entry. Trace one
horizontal and one vertical line, in either order. Lines within 2° of an axis count.
Leave the Y distance empty if it is the same as X. **Clear** discards the
lengths of both axes.
**Apply calibration** uses the usual linked-image and conflict checks. Leaving the tool
before applying discards the reference inputs and keeps the previous calibration.

The **Calibration** panel lists the microscope, objective, zoom, image size, field,
camera and binning of the open image. **Details** holds lens NA and the
profile's source and notes. A dash means the information is missing. Field width and height
are computed from the current image dimensions and accepted X/Y spacing.

For supported single-plane OME RGB images, physical pixel sizes in nm, µm or
mm are offered for confirmation. [OME 2015-01](https://www.openmicroscopy.org/Schemas/Documentation/Generated/OME-2015-01/ome_xsd.html)
and [OME 2016-06](https://www.openmicroscopy.org/Schemas/Documentation/Generated/OME-2016-06/ome_xsd.html)
default omitted physical-size units to µm. Missing Y spacing stays unknown.
Profile matching and calibration checks allow up to and including 1% of the larger
value on each jointly known axis. Larger differences require confirmation for an override.
Inspect warnings about inconsistent lens metadata.
If OME instrument, objective or detector links are ambiguous, MicroFig omits
the uncertain fields and leaves profile selection to you. The **From file…**
profile picker checks that the pixels decode before opening the profile form.

Only verified instrument-specific mappings may supplement OME. No such
mapping is enabled yet. Generic TIFF make/model can identify a camera alone.
TIFF resolution, filenames and scan dimensions never set a pixel size. The TIFF
resolution only helps to recognise a profile you saved (see below). Separate configurations can describe different scan widths,
fields of view, zoom factors or export histories.

Run the optional local audit on a private folder after installation with
`python examples/audit_metadata.py INPUT_FOLDER NEW_REPORT.csv`. Supply
`--facility NAME` for a user-provided label. Store the CSV outside the input
folder. The audit reads headers only and records unreadable files in the
review column. A leading apostrophe protects formula-like text in spreadsheets.
The audit creates no profiles and does not verify pixel integrity.

## Reuse microscope profiles and appearance presets

### Save a profile once

Open an image, apply its verified pixel size, adjust the scale bar, then choose
**Calibrate → Save profile…**. Choose the microscope and objective from those you
already use, or type new ones. Typing narrows the list. An objective is a magnification
and an immersion, such as 40x Oil. The name recorded in the file is shown below it and
still recognises later images, so check the suggested immersion. A scale bar
preset is suggested: the one matching the bar on screen, or the one you use most for that
objective or microscope, so one preset can serve every image size. **New from current scale
bar** saves the look on screen instead, plus the bar length if you typed one. The bar on
screen stays as it is. **Collection** is any group of profiles, such as a lab or imaging center.
**More** holds setup, size source, date and notes.

Profiles name themselves after the microscope, objective and image size, such as
**Stellaris 8 · 40x Oil · 2048 × 2048**. The zoom is added only when two names would otherwise
be the same. Type anything else under **Name** to replace it, or clear it to return to the
default. **Short name** stands for a long microscope name in the default, such as **A1R**, and
applies to every profile of that microscope in the same collection.

Save one profile for each image size and zoom you use. **Duplicate…** a profile and change
either one, and the pixel size follows, assuming the same field was scanned. Check the field
of view and acquisition settings before saving a calculated size. A cropped camera image
keeps its pixel size. You can type a pixel size to replace the calculated value. Another
shape, such as 1024 × 512, may be a smaller region, so the size is left blank.
Changing the measurement or acquisition setup clears an inherited verification date.

Open images that match the new profile exactly and have no pixel size yet receive it at once.
A warning appears when the pixel size disagrees with the file. Check it, because
the profile will apply itself to later images.

### What happens when you open an image

A profile remembers what its file recorded: microscope, camera, objective, binning,
zoom, file sampling and image size. File sampling is the OME pixel size, or the TIFF
resolution when finer than 10 µm/px. Coarser values such as 300 dpi are ignored.
The profile always supplies the pixel size.

| The card shows | Meaning |
| --- | --- |
| ✓ and a profile name | This image has a profile applied. The card shows when the file matched it directly. |
| Which setup is this? | Several profiles for this image size fit, or the file only names the camera. Pick one. |
| No profile for 512 × 512 yet | The setup is known at another image size. **Add this size…** starts from it with a calculated pixel size. Save it once, and later images of that size find it if the file records its sampling. |
| Which objective? | The same, but the file does not say which objective was used. Pick the one to start from. |
| No saved profile fits | Set the pixel size, then save a profile. |
| A name in amber | The file contradicts the profile, or its OME pixel size differs by more than 1%. Export is blocked until you confirm. |

Automatic matching applies the same profile across a shot when the files match it.
A compatible image with incomplete metadata can use a sibling's unique match if
both record matching OME pixel sizes on both axes or were grouped together by hand.
Review the shot warning if different profiles match its members.

A camera alone never selects a profile, because it cannot reveal the objective.
Such files cannot be checked for a wrong choice either. **This is a crop…** uses a saved
profile without adding one: state whether the image covers a smaller area at the same
pixel size, the same field at another pixel count, or a resized crop. A crop resized back
to the original dimensions cannot be detected, so enter its pixel size by hand.

### Manage and share

**Profiles** in the header opens the manager, with or without an image. **Browse…**, **Change…**
and **Presets…** open the same window.

- **Left:** every collection with its microscopes and how many profiles each holds. **Fits this
  image** lists the setups that match the open file. **Rename…** changes a whole collection or
  microscope, and offers to merge if the name exists.
- **Middle:** click a column to sort. Search covers names, collections, microscopes, objectives,
  sizes and notes. Select several with Ctrl or Shift to move, export or delete them.
- **Right:** every detail of the selected profile, with **Edit…**, **Duplicate…** and **Apply to image**.
- **+ New** starts from the open image, from a TIFF you choose, or by hand. A profile entered by
  hand cannot recognise images, because no file describes its setup. Choose it yourself.
- **Delete…** always asks. Open images keep their pixel size, and profiles that used a deleted
  preset stay without one.
- **Scale bar presets** holds the looks. A preset without a length suggests one for each image.
  If a preset length exceeds half the field width, the image uses Auto and shows a warning.
  Each image checks the length when calibration becomes available or changes. A wider field
  can restore the preset length. Typing a length or clearing it to Auto ends this behavior.
  Presets never change the pixel size. **+ New** saves the scale bar on screen under a name.
  **Edit…** changes the name, length and look beside a sample preview. **Copy from image**
  loads the current bar appearance, unit and length (including Auto) into that preview.
  The preset keeps its name. Save to update the library. Open images keep their look
  until you apply the preset again.
- **Library → Export selected…** writes profiles exactly as saved, with their presets, to share. **Export all…**
  includes notes. No local folders or image data are included. **Export collection…** (or microscope)
  writes everything in the group open on the left.
- **Library → Import…** lets you select a row to review the pixel sizes, field of view,
  source and linked preset. **Details** shows notes and acquisition metadata.
  Untick new records you do not want. Compare conflicting records side by side and
  choose **Keep mine** (default), **Use imported** or **Keep both**. Identical records are skipped, so importing a file twice adds
  nothing. Linked presets come along with their profiles. Confirm the selected profiles
  suit your setup before importing them. They can apply automatically to matching images.
  Importing only presets skips this confirmation.
  Each shared file can contain up to 1,000 profiles and presets combined and 5 MB.
  Damaged files and duplicate JSON keys are refused without changing your library.

MicroFig accepts compatible library format 1 files even when
a newer release created them. If the format is unsupported, the message identifies
the file’s format and the format this app can read.

### Shared profiles

**Library → Get online…** lists the collections published in this repository. Tick the ones you
want, then choose what to add or update in the same preview as **Import…**. Nothing is saved before
that. Check each pixel size against your own microscope before relying on it.

MicroFig contacts GitHub only when you open this window, and sends nothing about you, your images or
your library. A download must match the published list exactly. It stops after 60 seconds or 5 MB in
total, and a failed download changes nothing. If a collection was just updated, try again in a few minutes.

To publish a collection:

1. In the manager, open the collection and choose **Library → Export collection…**. Save it in
   `profiles/`. Names, sources and notes become public.
2. Run `python examples/build_profile_index.py`. It checks every file, refuses placeholders,
   warns about profiles without a verification date and updates `profiles/index.json`.
3. Commit and push both files to `master`. GitHub can take a few minutes to serve them.

### Where it is stored

Each computer account has its own library, saved immediately in the per-user
application configuration directory. **Library → Open folder** shows it
(typically `%LOCALAPPDATA%\MicroFig Studio` on Windows and
`~/.config/MicroFig Studio` on Linux). Windows and WSL keep separate libraries.

| File | Contents |
| --- | --- |
| `library.json` | Profiles and presets, in the same format as an export |
| `settings.json` | Text size, saved at once. Last appearance, output folder and export options, saved on closing |
| `*.bak` | The previous version of each |

`app.lock` in the same folder keeps MicroFig to one window. It is safe to ignore.

MicroFig never writes over a library file that changed outside its window, for example a
backup restored by hand. It asks you to restart instead, and then uses the new file.

If either file cannot be read, both are left untouched and nothing is saved until
it is repaired. Close the app and keep the damaged file before restoring a backup.

## Inspect and copy one image

After installation, run this example with the virtual environment's Python.
The output folder must exist.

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
  nm, µm, mm or cm. A missing Y remains unknown. Horizontal bars use only X.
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
- Calculations do not modify the original image or its TIFF tags.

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
tiff, png = export(image, annotation, "exports/sample_scaled_50um.tif", overlay=True)
```

- `export` returns the saved paths. Without `overlay=True` it writes only the TIFF.
  Set `compression` to `"none"`, `"lzw"` or `"zip"`. An existing file raises
  `FileExistsError` unless you pass `overwrite=True`. This approves existing files identified
  at the start of that call. The GUI supplies the specific destinations reviewed in its dialog.
- Without a style, `render` draws a white, unlabeled, bottom-right bar. Other presets include
  `PUBLICATION_BLACK` and `LABELED_WHITE`. Labels show the requested length.
  The bar keeps its corner margin. A label is centred over the bar, moving
  inward when it is wider. Labels sit at the same height for every
  unit. `label_side="below"` puts the label under the bar. Glyphs vary slightly when
  Arial is replaced. `font_for("Arial")` returns the typeface in use.
- Sizes are percentages of the image width. The defaults are a 1.5% bar and 4.5% text.
  Use `Style(sizing="px")` for source pixels.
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
| Uncompressed, LZW and Deflate without prediction | Synthetic round trips passed |
| One self-contained OME RGB plane matching the TIFF directory | Synthetic tests and four real exports at 2304 × 2304 passed (one 8-bit, three 16-bit) |
| Leica Stellaris 8 RGB TIFF, 8-bit, LZW, 1024 × 1024 | Real exports opened and round-tripped |
| Multipage, pyramids, separate channels, alpha, MINISWHITE, palette, signed or floating point, rotated or mirrored, other OME layouts, ImageJ and Micro-Manager datasets | Unsupported |
| Other compression schemes or predictors | Unsupported |
| Phase-contrast RGB TIFF, 1600 × 1200, Deflate, no resolution tags | Three real exports opened and round-tripped. Specimen spacing unknown. |
| Strips and fully padded tiles, including partial image edges | Synthetic pixel comparisons passed |
| Other microscope exports and very large files | Untested |

Header inspection checks the strip or tile tables against the image dimensions.
Missing, extra, overlapping or reused pixel ranges are unsupported. Opening the
image also checks that each block decodes at its expected position, size and depth.

For supported Nikon files, MicroFig checks the OME dimensions and channel
mapping, then decodes the single RGB TIFF page directly. Stacks and linked
files are blocked. LZW and Deflate are decoded by imagecodecs.

The writer creates a lossless TIFF and decodes it again to verify
sample values, dimensions, depth, photometric interpretation, resolution
and embedded ICC bytes. Allow memory for both decoded arrays. The test
for ICC checks byte retention only. Color rendering is unverified.

Raw X/Y resolution tags do not establish specimen spacing. Equivalent
resolution fractions are compared exactly. A unique exact profile match can apply automatically. Otherwise confirm
the pixel size in the inspector or by applying it from another open image. Descriptions, acquisition metadata and private
tags are omitted. Keep original files for calibration and analysis.

The writer checks for paths pointing to the original and verifies staged files before
publication. Each destination is checked again immediately before writing. TIFF and PNG
are separate filesystem operations. On drives without hard links, MicroFig creates a
new file exclusively and copies the verified bytes. An interrupted copy can leave a partial
file, which the error report identifies.

## License

© 2027 Jielin Yang. MicroFig Studio is licensed under [GPL-3.0](LICENSE).
