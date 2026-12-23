"""Read single-plane TIFFs and publish verified copies without replacing files."""

import os
from contextlib import contextmanager
from pathlib import Path
from struct import error as StructError
from tempfile import NamedTemporaryFile
from zlib import error as ZlibError

import numpy as np
import tifffile as tif

from .models import Image, ImageInfo


class ImageError(ValueError):
    """An image cannot safely be read or exported."""


def _layout_error(tiff: tif.TiffFile, page: tif.TiffPage) -> str | None:
    """Require an unambiguous flat layout before decoding any samples."""
    if len(tiff.pages) != 1 or page.subifds:
        return "Multipage TIFFs, stacks and pyramids are unsupported."
    if page.tags.valueof("Orientation", 1) != 1:
        return "Only top-left TIFF orientation is supported."
    if (page.dtype not in (np.dtype("uint8"), np.dtype("uint16"))
            or page.bitspersample not in (8, 16)):
        return "Expected unsigned 8-bit or 16-bit samples."
    if page.compression.name not in ("NONE", "DEFLATE", "ADOBE_DEFLATE"):
        return f"Unsupported compression {page.compression.name}. Use uncompressed TIFF."
    if page.predictor != 1:
        return "TIFF predictors are unsupported. Use uncompressed TIFF without prediction."

    # Three planes can represent independent acquisition channels. Require
    # interleaved RGB samples and a matching photometric interpretation.
    layout = (page.photometric.name, page.axes, page.samplesperpixel)
    if layout not in (("MINISBLACK", "YX", 1), ("RGB", "YXS", 3)):
        return "Expected MINISBLACK grayscale or interleaved RGB without alpha."
    if tiff.is_ome or tiff.is_imagej:
        return "OME and ImageJ metadata require separate validation. Use a flat TIFF."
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
            resolution = (x, y)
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
        unsupported_reason=reason,
    )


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
