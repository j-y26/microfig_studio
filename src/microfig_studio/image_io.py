"""Read single-plane TIFFs and publish verified copies without replacing files."""

import os
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
from struct import error as StructError
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree
from zlib import error as ZlibError

import numpy as np
import tifffile as tif

from .models import Image, ImageInfo
from .metadata import acquisition


class ImageError(ValueError):
    """An image cannot safely be read or exported."""


def _flat_ome_rgb(tiff: tif.TiffFile, page: tif.TiffPage) -> bool:
    """Allow one local RGB image only when OME and the TIFF directory agree."""
    if page.axes != "YXS" or page.samplesperpixel != 3:
        return False
    try:
        root = ElementTree.fromstring(tiff.ome_metadata)
    except ElementTree.ParseError:
        return False
    images = root.findall("{*}Image")
    if len(images) != 1 or root.find("{*}BinaryOnly") is not None:
        return False
    pixels = images[0].findall("{*}Pixels")
    if len(pixels) != 1:
        return False
    data = pixels[0]
    expected = {"SizeX": str(page.imagewidth), "SizeY": str(page.imagelength),
                "SizeC": "3", "SizeZ": "1", "SizeT": "1", "Type": page.dtype.name}
    if any(data.get(key) != value for key, value in expected.items()):
        return False

    # Nikon can omit SamplesPerPixel in XML despite explicit RGB samples in
    # the TIFF. Validate the one channel and read the TIFF page directly.
    channels = data.findall("{*}Channel")
    if len(channels) != 1 or channels[0].get("SamplesPerPixel", "3") != "3":
        return False
    if data.get("Interleaved", "true") not in ("true", "1"):
        return False
    mappings = data.findall("{*}TiffData")
    if len(mappings) != 1 or len(mappings[0]) or data.find("{*}BinData") is not None:
        return False
    mapping = mappings[0]
    if any(mapping.get(key, "0") != "0" for key in ("IFD", "FirstZ", "FirstT", "FirstC")):
        return False
    planes = data.findall("{*}Plane")
    return (mapping.get("PlaneCount", "1") == "1" and len(planes) <= 1
            and all(plane.get(key) == "0" for plane in planes for key in ("TheZ", "TheT", "TheC")))


def _layout_error(tiff: tif.TiffFile, page: tif.TiffPage) -> str | None:
    """Require an unambiguous flat layout before decoding any samples."""
    if len(tiff.pages) != 1 or page.subifds:
        return "Multipage TIFFs, stacks and pyramids are unsupported."
    if page.tags.valueof("Orientation", 1) != 1:
        return "Only top-left TIFF orientation is supported."
    if (page.dtype not in (np.dtype("uint8"), np.dtype("uint16"))
            or page.bitspersample not in (8, 16)):
        return "Expected unsigned 8-bit or 16-bit samples."
    if page.compression.name not in ("NONE", "DEFLATE", "ADOBE_DEFLATE", "LZW"):
        return f"Unsupported compression {page.compression.name}. Use uncompressed TIFF."
    if page.predictor != 1:
        return "TIFF predictors are unsupported. Use uncompressed TIFF without prediction."

    # Three planes can represent independent acquisition channels. Require
    # interleaved RGB samples and a matching photometric interpretation.
    layout = (page.photometric.name, page.axes, page.samplesperpixel)
    if layout not in (("MINISBLACK", "YX", 1), ("RGB", "YXS", 3)):
        return "Expected MINISBLACK grayscale or interleaved RGB without alpha."
    if page.compression.name == "LZW" and (
        page.is_tiled or page.fillorder != 1 or page.bitspersample != 8 or page.samplesperpixel != 3
    ):
        return "Only stripped, interleaved 8-bit RGB LZW images are supported."
    if tiff.is_imagej:
        return "ImageJ metadata requires separate validation. Use a flat TIFF."
    if tiff.is_ome:
        # Avoid series reconstruction, which may interpret the RGB samples as
        # three planes or follow references to other files.
        if not _flat_ome_rgb(tiff, page):
            return "Only one self-contained OME RGB plane matching the TIFF layout is supported."
        return None
    if len(tiff.series) != 1 or tiff.series[0].axes != page.axes:
        return "Unsupported series or axes. Expected a single YX or YXS image."
    return None


def _inspect(tiff: tif.TiffFile, path: Path) -> ImageInfo:
    """Summarize the first directory and check the overall file layout."""
    if not tiff.pages:
        raise ImageError(f"{path.name} contains no readable TIFF pages.")
    page = tiff.pages[0]
    reason = _layout_error(tiff, page)
    x = page.tags.valueof("XResolution")
    y = page.tags.valueof("YResolution")
    # Keep exact rational values, including unequal X and Y. Even valid DPI
    # can be a print setting, so leave both specimen spacing fields unknown.
    resolution = None
    if x is not None or y is not None:
        if x and y and min(*x, *y) > 0:
            # Leica exports can use unreduced rationals. tifffile reduces
            # them on write, so compare canonical values without rounding.
            resolution = (Fraction(*x).as_integer_ratio(), Fraction(*y).as_integer_ratio())
        else:
            reason = reason or "Incomplete or invalid TIFF resolution tags."

    # When ResolutionUnit is omitted tifffile returns the integer default 2.
    # With no resolution at all, write a unitless derivative, never guessed DPI.
    unit = tif.RESUNIT(page.resolutionunit).name if resolution else "NONE"
    return ImageInfo(
        path=path, width=page.imagewidth, height=page.imagelength,
        channels=page.samplesperpixel, pages=len(tiff.pages),
        dtype=str(page.dtype), bits_per_sample=page.bitspersample,
        photometric=page.photometric.name, compression=page.compression.name,
        axes=page.axes, resolution=resolution, resolution_unit=unit,
        unsupported_reason=reason, acquisition=acquisition(tiff) if reason is None else None,
    )


def _decode_strip(data: bytes, expected: int) -> bytearray:
    """TIFF LZW uses high bits first and increases code width one entry early."""
    # Codes 0–255 are literal bytes. 256 resets the table and 257 ends a strip.
    literal = [bytes([i]) for i in range(256)] + [b"", b""]
    table = literal.copy()
    width = 9
    bits = pending = 0
    result = bytearray()
    prev = b""
    # Each input byte can complete at most one 9–12 bit code.
    for byte in data:
        pending = pending << 8 | byte
        bits += 8
        if bits < width:
            continue
        bits -= width
        code = pending >> bits
        pending &= (1 << bits) - 1
        if code == 256:
            table = literal.copy()
            prev = b""
            width = 9
            continue
        if code == 257:
            if len(result) != expected:
                raise ValueError(f"Incorrect LZW strip length ({len(result)} != {expected}).")
            return result
        if code < len(table):
            word = table[code]
        elif code == len(table) and prev:
            # The encoder has just added the next word before we have seen it.
            word = prev + prev[:1]
        else:
            raise ValueError(f"Invalid LZW code {code} at {len(table)}")
        result.extend(word)
        if len(result) > expected:
            raise ValueError("Oversized LZW strip.")
        if prev and len(table) < 4096:
            table.append(prev + word[:1])
            if width < 12 and len(table) == (1 << width) - 1:
                width += 1
        prev = word
    raise ValueError("Missing LZW end marker.")


def _lzw_rgb(tiff: tif.TiffFile, page: tif.TiffPage) -> np.ndarray:
    """Decode validated RGB strips when tifffile has no native LZW codec."""
    if page.rowsperstrip <= 0 or len(page.dataoffsets) != 1 + (page.imagelength - 1) // page.rowsperstrip:
        raise ImageError("LZW strip count does not match image height.")
    pixels = np.empty(page.shape, dtype=np.uint8)
    for index, (offset, count) in enumerate(zip(page.dataoffsets, page.databytecounts, strict=True)):
        start = index * page.rowsperstrip
        rows = pixels[start:start + page.rowsperstrip]
        tiff.filehandle.seek(offset)
        raw = _decode_strip(tiff.filehandle.read(count), rows.nbytes)
        rows[:] = np.frombuffer(raw, dtype=np.uint8).reshape(rows.shape)
    return pixels


def _read(path: Path, *, decode: bool) -> ImageInfo | Image:
    """Inspect and optionally decode from the same open file."""
    try:
        with tif.TiffFile(path) as tiff:
            info = _inspect(tiff, path)
            if not decode:
                return info
            if info.unsupported_reason:
                raise ImageError(info.unsupported_reason)
            page = tiff.pages[0]
            # Missing strips may otherwise be interpreted as valid black pixels.
            size = tiff.filehandle.size
            for offset, count in zip(page.dataoffsets, page.databytecounts, strict=True):
                if offset <= 0 or count <= 0 or offset + count > size:
                    raise ImageError(f"{path.name} has missing or truncated image data.")
            if page.compression.name == "LZW" and page.compression not in tif.TIFF.DECOMPRESSORS:
                pixels = _lzw_rgb(tiff, page)
            else:
                pixels = page.asarray()
            pixels.flags.writeable = False
            return Image(info, pixels, page.tags.valueof(34675))
    except (ImageError, FileNotFoundError, PermissionError):
        raise
    except (ValueError, TypeError, IndexError, OSError, ZlibError, StructError, EOFError) as exc:
        raise ImageError(f"Cannot read TIFF {path.name}: {exc}") from exc


def inspect_image(path: str | Path) -> ImageInfo:
    """Report TIFF header properties and any layout limitation without decoding."""
    return _read(Path(path).resolve(), decode=False)


def load_image(path: str | Path) -> Image:
    """Load supported samples at their original integer depth, without scaling."""
    return _read(Path(path).resolve(), decode=True)


@contextmanager
def verified_output(info: ImageInfo, target: Path):
    """Publish only after the caller writes and verifies the temporary file."""
    folder = target.parent.resolve(strict=True)
    target = folder / target.name
    if folder.is_relative_to(info.path.parent):
        raise ImageError("Choose a directory outside the source folder.")
    if target.exists() or target.is_symlink():
        raise FileExistsError(target)

    # Close before reopening on Windows. Only the temporary file we created
    # is cleaned up by the context manager, including after a failed write.
    with NamedTemporaryFile(dir=folder, suffix=target.suffix, delete_on_close=False) as temp:
        temp.close()
        yield temp.name
        # A hard link publishes the complete file atomically and refuses an
        # existing name even if another process created it during verification.
        os.link(temp.name, target)


def save_tiff(image: Image, output_path: str | Path) -> Path:
    """Write an uncompressed copy in a separate, existing output directory."""
    info = image.info
    target = Path(output_path).absolute()
    if target.suffix.lower() not in (".tif", ".tiff"):
        raise ImageError("Choose a .tif or .tiff destination.")
    shape = (info.height, info.width) + ((3,) if info.channels == 3 else ())
    if not info.supported or image.pixels.shape != shape or image.pixels.dtype != info.dtype:
        raise ImageError("Image layout or sample depth differs from the supported source.")

    with verified_output(info, target) as temporary:
        tif.imwrite(
            temporary, image.pixels, photometric=info.photometric,
            resolution=info.resolution, resolutionunit=info.resolution_unit,
            iccprofile=image.icc_profile, metadata=None,
        )
        check = load_image(temporary)
        if (check.pixels.dtype != image.pixels.dtype
                or not np.array_equal(check.pixels, image.pixels)
                or check.info.photometric != info.photometric
                or check.info.resolution_unit != info.resolution_unit
                or (info.resolution and check.info.resolution != info.resolution)
                or check.icc_profile != image.icc_profile):
            raise ImageError("TIFF verification failed. No output published.")
    return target
