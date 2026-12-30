"""Read single-plane TIFFs and publish verified copies. Never replace an original."""

import hashlib
import os
import shutil
import stat
import unicodedata
import re
import sys
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from struct import error as StructError, unpack
from tempfile import NamedTemporaryFile
from xml.etree import ElementTree
from zlib import error as ZlibError

import numpy as np
import tifffile as tif

from .models import Image, ImageInfo
from .metadata import acquisition

# Every choice is lossless. The names appear in saved settings.
COMPRESSION = {"none": None, "lzw": "lzw", "zip": "zlib"}


class ImageError(ValueError):
    """An image cannot safely be read or exported."""


class LowMemory(ImageError):
    """The image itself may be fine."""


def free_memory() -> int | None:
    """Bytes that programs can still use without slowing the computer down. None if the system does not say."""
    if sys.platform == "win32":
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ("total", "free", "total_page", "free_page",
                                                        "total_virtual", "free_virtual", "extended")]

        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return min(status.free, status.free_page)
    try:
        with open("/proc/meminfo") as lines:
            return next(int(line.split()[1]) * 1024 for line in lines if line.startswith("MemAvailable:"))
    except (OSError, StopIteration, ValueError):
        return None


def keep_limit(kept: int) -> int:
    """Bytes of images to keep for quick switching. What is kept already counts as available."""
    free = free_memory()
    return 10**9 if free is None else (free + kept) // 4


def size_text(size: float) -> str:
    return f"{size / 1e6:.0f} MB" if size < 999.5e6 else f"{size / 1e9:.1f} GB"


def decoded_size(info: ImageInfo) -> int:
    return info.width * info.height * info.channels * info.bits_per_sample // 8


def check_memory(pixel_bytes: int, prepare=None) -> None:
    """Estimate space for decoded pixels, working buffers and the viewer preview."""
    needed = 3 * pixel_bytes
    if prepare:
        prepare(needed)  # Let the workspace release cached pixels before the check.
    free = free_memory()
    if free is not None and needed > free:
        raise LowMemory(f"Needs about {size_text(needed)} of memory, but only {size_text(free)} is free. "
                        "Close other programs and try again.")


class _LocalXML(ElementTree.TreeBuilder):
    """Reject document types before the parser can process declared entities."""

    def doctype(self, name, pubid, system):
        raise ElementTree.ParseError("OME document types are unsupported.")


def _flat_ome_rgb(root: ElementTree.Element, page: tif.TiffPage) -> bool:
    """Allow one local RGB image only when OME and the TIFF directory agree."""
    if page.axes != "YXS" or page.samplesperpixel != 3:
        return False
    if root.tag.split("}")[-1] != "OME":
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


def _segment_grid(page: tif.TiffPage):
    """Yield top, left and stored dimensions in TIFF directory order."""
    height = page.tilelength if page.is_tiled else page.rowsperstrip
    width = page.tilewidth if page.is_tiled else page.imagewidth
    for y in range(0, page.imagelength, height):
        # Edge tiles are stored padded. The final strip stores only the remaining rows.
        rows = height if page.is_tiled else min(height, page.imagelength - y)
        for x in range(0, page.imagewidth, width):
            yield y, x, rows, width


def _segment_error(page: tif.TiffPage, size: int) -> str | None:
    """Check the original directory before trusting tifffile's normalized tables."""
    tags = page.tags
    tiled = page.is_tiled
    height = page.tilelength if tiled else page.rowsperstrip
    width = page.tilewidth if tiled else page.imagewidth
    if min(height, width, page.imagelength, page.imagewidth) <= 0 or page.tiledepth != 1:
        return "Invalid TIFF strip or tile dimensions."
    if any(code in tags for code in ((273, 279) if tiled else (322, 323, 324, 325))):
        return "Mixed strip and tile layouts are unsupported."
    # Some Leica files repeat RowsPerStrip. All copies must agree.
    for name in ("ImageWidth", "ImageLength", "RowsPerStrip", "TileWidth", "TileLength"):
        entries = tags.getall(name, ())
        if any(tag.count != 1 or tag.value != entries[0].value for tag in entries):
            return f"Invalid or conflicting {name} values."

    expected = ((page.imagelength + height - 1) // height) * ((page.imagewidth + width - 1) // width)
    kind = "Tile" if tiled else "Strip"
    # A decoder may synthesize missing byte counts or trim excess table entries.
    for suffix, values in (("Offsets", page.dataoffsets), ("ByteCounts", page.databytecounts)):
        name = kind + suffix
        entries = tags.getall(name, ())
        if (len(entries) != 1 or entries[0].count != expected or len(values) != expected
                or entries[0].value != values):
            return f"Invalid {name} table. Expected {expected} entries."

    # Pixel offsets must not point into the header, directory, or tag payloads.
    # The first directory can legally follow the pixels, so check actual ranges.
    fmt = page.parent.tiff
    directory_end = page.offset + fmt.tagnosize + len(tags) * fmt.tagsize + fmt.offsetsize
    ranges = [(0, 16 if page.parent.is_bigtiff else 8, False), (page.offset, directory_end, False)]
    for tag in tags:
        if tag.valuebytecount > fmt.offsetsize:
            ranges.append((tag.valueoffset, tag.valueoffset + tag.valuebytecount, False))
    stride = page.samplesperpixel * page.dtype.itemsize
    # NumPy must address both the final array and a complete stored segment.
    # An edge tile can be much larger than the visible image.
    if max(page.imagelength * page.imagewidth, height * width) * stride > sys.maxsize:
        return "TIFF pixel buffer exceeds the addressable size on this system."
    # Conservative codec bounds, independent of typical microscope compression.
    # TIFF LZW uses 9–12 bit codes with at most 4096 dictionary entries.
    # A Deflate match emits at most 258 bytes and consumes at least one bit.
    expansion = (1 << 12) if page.compression == tif.COMPRESSION.LZW else 8 * 258
    for (_, _, rows, columns), offset, count in zip(
            _segment_grid(page), page.dataoffsets, page.databytecounts, strict=True):
        if offset <= 0 or count <= 0 or offset + count > size:
            return "Missing or truncated TIFF image data."
        decoded = rows * columns * stride
        if page.compression == 1 and count != decoded:
            return f"Incorrect uncompressed {kind.lower()} length."
        if page.compression != 1 and decoded > count * expansion:
            return f"The compressed {kind.lower()} cannot contain the declared number of pixels."
        ranges.append((offset, offset + count, True))
    # Physical storage order may differ from image order. Shared ranges are
    # ambiguous for this reader even when intentional in the source file.
    ranges.sort()
    end = pixel_end = 0
    for start, stop, is_pixel in ranges:
        # Metadata can share storage with other metadata, never with pixels.
        if start < pixel_end or (is_pixel and start < end):
            return "Overlapping or reused TIFF image ranges are unsupported."
        if is_pixel:
            pixel_end = stop
        end = max(end, stop)
    return None


def _decode(page: tif.TiffPage) -> np.ndarray:
    """Check every block before copying it, so gaps cannot become black pixels."""
    samples = page.samplesperpixel
    pixels = np.empty((page.imagelength, page.imagewidth, samples), dtype=page.dtype)
    # Disable automatic padding so an incomplete edge tile stays detectable.
    blocks = page.segments(_fullsize=False)
    for (y, x, rows, width), (block, position, shape) in zip(_segment_grid(page), blocks, strict=True):
        if (block is None or position != (0, 0, y, x, 0) or shape != (1, rows, width, samples)
                or block.shape != shape or block.dtype != page.dtype):
            raise ImageError("Incomplete or inconsistent decoded TIFF segment.")
        target = pixels[y:y + rows, x:x + width]
        target[:] = block[0, :target.shape[0], :target.shape[1]]
    pixels.flags.writeable = False
    result = pixels[:, :, 0] if samples == 1 else pixels
    if result.shape != page.shape or result.dtype != page.dtype or page.axes != ("YX" if samples == 1 else "YXS"):
        raise ImageError("Decoded TIFF dimensions or sample format do not match the header.")
    return result


def _tag_name(value) -> str:
    """Unknown TIFF enum values remain integers in tifffile."""
    return getattr(value, "name", str(value))


def _layout_error(tiff: tif.TiffFile, page: tif.TiffPage) -> str | None:
    """Require an unambiguous flat layout before decoding any samples."""
    if len(tiff.pages) != 1 or page.subifds:
        return "Multipage TIFFs, stacks and pyramids are unsupported."
    # tifffile logs and skips unreadable entries. A dropped description could
    # otherwise make a damaged OME file appear to be a plain TIFF.
    handle, fmt = tiff.filehandle, tiff.tiff
    handle.seek(page.offset)
    declared, = unpack(fmt.tagnoformat, handle.read(fmt.tagnosize))
    if declared != len(page.tags):
        return "Unreadable TIFF directory entry."
    if page.tags.valueof("Orientation", 1) != 1:
        return "Only top-left TIFF orientation is supported."
    if (page.dtype not in (np.dtype("uint8"), np.dtype("uint16"))
            or page.bitspersample not in (8, 16)):
        return "Expected unsigned 8-bit or 16-bit samples."
    if _tag_name(page.compression) not in ("NONE", "DEFLATE", "ADOBE_DEFLATE", "LZW"):
        return f"Unsupported compression {_tag_name(page.compression)}. Use uncompressed TIFF."
    if page.predictor != 1:
        return "TIFF predictors are unsupported. Use uncompressed TIFF without prediction."

    # Three planes can represent independent acquisition channels. Require
    # interleaved RGB samples and a matching photometric interpretation.
    layout = (_tag_name(page.photometric), page.axes, page.samplesperpixel)
    if layout not in (("MINISBLACK", "YX", 1), ("RGB", "YXS", 3)):
        return f"Unsupported {layout[0]} layout. Expected MINISBLACK grayscale or interleaved RGB without alpha."
    if tiff.is_imagej:
        return "ImageJ metadata requires separate validation. Use a flat TIFF."
    # Avoid TiffFile.series entirely. Some series readers search the directory
    # for companion files even when multifile OME reading is disabled.
    if page.is_micromanager:
        return "Micro-Manager datasets require separate validation."
    if page.is_shaped:
        shaped = tif.tifffile.shaped_description_metadata(page.shaped_description)
        if tuple(shaped["shape"]) != page.shape or shaped.get("axes", page.axes) != page.axes:
            return "Unsupported series or axes. Expected a single YX or YXS image."
    return _segment_error(page, tiff.filehandle.size)


def _inspect(tiff: tif.TiffFile, path: Path) -> ImageInfo:
    """Summarize the first directory and check the overall file layout."""
    if not tiff.pages:
        raise ImageError(f"{path.name} contains no readable TIFF pages.")
    page = tiff.pages[0]
    reason = _layout_error(tiff, page)
    root = None
    # tifffile identifies OME by the closing tag. Also catch truncated XML so
    # it cannot fall through as an ordinary TIFF with no acquisition evidence.
    if not reason and (tiff.is_ome or re.search(r"<(?:[\w.-]+:)?OME\b", page.description)):
        try:
            root = ElementTree.fromstring(page.description, parser=ElementTree.XMLParser(target=_LocalXML()))
        except (ElementTree.ParseError, LookupError, ValueError):
            reason = "Invalid OME XML. Document types and external references are unsupported."
        else:
            if len(page.tags.getall(270, ())) != 1 or not _flat_ome_rgb(root, page):
                reason = "Only one self-contained OME RGB plane matching the TIFF layout is supported."
    elif not reason and re.search(r"<(?:[\w.-]+:)?OME\b", page.description1):
        reason = "Ambiguous TIFF descriptions containing OME XML."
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
    unit = "NONE"
    try:
        declared = tif.RESUNIT(page.resolutionunit)
    except (TypeError, ValueError):
        reason = reason or f"Invalid TIFF resolution unit {page.resolutionunit}."
    else:
        if resolution:
            unit = declared.name
    return ImageInfo(
        path=path, width=page.imagewidth, height=page.imagelength,
        channels=page.samplesperpixel, pages=len(tiff.pages),
        dtype=str(page.dtype), bits_per_sample=page.bitspersample,
        photometric=_tag_name(page.photometric), compression=_tag_name(page.compression),
        axes=page.axes, resolution=resolution, resolution_unit=unit,
        unsupported_reason=reason, acquisition=acquisition(page, root) if reason is None else None,
    )


def file_digest(path: Path) -> bytes:
    """Hash the complete file in bounded chunks, including its acquisition metadata."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def _read(path: Path, *, decode: bool, prepare=None) -> ImageInfo | Image:
    """Inspect and optionally decode from the same open file."""
    try:
        with ExitStack() as stack:
            stream = stack.enter_context(path.open("rb"))
            # Hash the same open handle on both sides of decoding. Reopening by
            # name here could associate a replacement file with the old pixels.
            if decode:
                # Reject oversized images before streaming the entire file. Reopen
                # the directory after hashing so no unverified metadata is reused.
                with tif.TiffFile(stream, _multifile=False) as probe:
                    if probe.pages:
                        check_memory(probe.pages[0].nbytes, prepare)
                stream.seek(0)
                digest = hashlib.file_digest(stream, "sha256").digest()
                stream.seek(0)
            tiff = stack.enter_context(tif.TiffFile(stream, _multifile=False))
            info = _inspect(tiff, path)
            if not decode:
                return info
            if info.unsupported_reason:
                raise ImageError(info.unsupported_reason)
            check_memory(decoded_size(info))
            page = tiff.pages[0]
            pixels = _decode(page)
            image = Image(info, pixels, page.tags.valueof(34675), digest)
            stream.seek(0)
            if hashlib.file_digest(stream, "sha256").digest() != digest or not os.path.samefile(stream.fileno(), path):
                raise ImageError("The file changed on disk while reading. Open it again.")
            return image
    except (ImageError, FileNotFoundError, PermissionError):
        raise
    # Compression codecs report damaged data as RuntimeError.
    except (ValueError, TypeError, LookupError, OverflowError, OSError, ZlibError, StructError, EOFError, RuntimeError) as exc:
        raise ImageError(f"Cannot read TIFF {path.name}: {exc}") from exc


def inspect_image(path: str | Path) -> ImageInfo:
    """Report TIFF header properties and any layout limitation without decoding."""
    return _read(Path(path).resolve(), decode=False)


def load_image(path: str | Path, *, prepare=None) -> Image:
    """Load supported samples at their original integer depth, without scaling."""
    return _read(Path(path).resolve(), decode=True, prepare=prepare)


def is_original(target: Path, originals) -> bool:
    """Recognise an original through links, or by name if it has been moved away."""
    for path in originals:
        try:
            if os.path.samefile(target, path):
                return True
        except OSError:
            pass
        if path_key(target) == path_key(path):
            return True
    return False


def path_key(path):
    """Treat canonical Unicode spellings and case variants as potential aliases."""
    return unicodedata.normalize("NFC", str(path).casefold())


@dataclass(frozen=True)
class Destination:
    """An existing file approved for replacement, or a name reserved for exclusive creation."""
    path: Path
    folder_id: tuple
    identity: tuple | None

    @classmethod
    def inspect(cls, path):
        path = Path(path).absolute()
        folder = path.parent.resolve(strict=True)
        directory = folder.stat()
        folder_id = (folder, directory.st_dev, directory.st_ino)
        try:
            before = path.lstat()
        except FileNotFoundError:
            return cls(path, folder_id, None)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
            raise ImageError(f"Choose another destination. This path is linked or is not a regular file: {path}")
        digest = file_digest(path)
        after = path.lstat()
        # Reading can change access time. Compare only file identity and write-related fields.
        if (not os.path.samestat(before, after) or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns or before.st_ctime_ns != after.st_ctime_ns):
            raise ImageError(f"Destination changed while checking it: {path}")
        return cls(path, folder_id, (before.st_dev, before.st_ino, before.st_size,
                                     before.st_mtime_ns, before.st_ctime_ns, digest))

    def check(self, protected):
        if is_original(self.path, protected):
            raise ImageError(f"{self.path} is an original image. Choose another name.")
        current = Destination.inspect(self.path)
        if self.identity is None and current.identity is not None:
            raise FileExistsError(self.path)
        if current != self:
            raise ImageError(f"Destination changed. Review it before exporting again: {self.path}")

    def publish(self, temporary):
        if self.identity is not None:
            os.replace(temporary, self.path)
            return
        try:
            os.link(temporary, self.path)
        except FileExistsError:
            raise
        except OSError:
            # Drives without hard links still support exclusive creation. Write
            # through that handle, never replace or unlink a later arrival by name.
            output = self.path.open("xb")
            try:
                with output:
                    with open(temporary, "rb") as source:
                        shutil.copyfileobj(source, output)
                    output.flush()
                    if not os.path.samefile(output.fileno(), self.path):
                        raise ImageError("Destination moved during export.")
                if file_digest(self.path) != file_digest(Path(temporary)):
                    raise ImageError("Destination differs from the verified file.")
            except (OSError, ImageError, MemoryError) as error:
                error.add_note(f"An incomplete file may remain at {self.path}")
                raise


@contextmanager
def verified_outputs(info, paths, *, protected=(), destinations=None, overwrite=False, digest=None):
    """Stage the complete set before publishing. Each replacement has its own identity."""
    originals = (info.path, *protected)
    paths = tuple(Path(path).absolute() for path in paths)
    for path in paths:
        if is_original(path, originals):
            raise ImageError(f"{path} is an original image. Choose another name.")
    if destinations is None:
        # Direct library calls approve only files present at call time.
        destinations = tuple(Destination.inspect(path) for path in paths)
        for item in destinations:
            if item.identity is not None and not overwrite:
                raise FileExistsError(item.path)
    if tuple(item.path for item in destinations) != paths:
        raise ImageError("The export paths differ from the approved destinations.")
    with ExitStack() as stack:
        temporary = []
        for item in destinations:
            item.check(originals)
            temp = stack.enter_context(NamedTemporaryFile(dir=item.path.parent, suffix=item.path.suffix,
                                                          delete_on_close=False))
            temp.close()  # Windows needs a closed file before the encoders can reopen it.
            temporary.append(temp.name)
        yield temporary
        if digest is not None and file_digest(info.path) != digest:
            raise ImageError("The file changed on disk. Open it again before exporting.")
        # Check the companions first, then the first file immediately before publication.
        for item in destinations[1:]:
            item.check(originals)
        saved = []
        try:
            for item, staged in zip(destinations, temporary):
                item.check(originals)
                item.publish(staged)
                saved.append(item.path)
        except (OSError, ImageError, MemoryError) as error:
            for path in saved:
                error.add_note(f"Already saved: {path}")
            error.add_note(f"Failed to publish: {item.path}")
            raise


def save_tiff(image: Image, output_path: str | Path, *, compression: str = "none",
              overwrite: bool = False, protected=()) -> Path:
    """Write a lossless copy to an existing directory. Originals are always refused."""
    info = image.info
    target = Path(output_path).absolute()
    validate_tiff(image, target, compression)
    with verified_outputs(info, [target], overwrite=overwrite, protected=protected, digest=image.digest) as staged:
        write_tiff(image, staged[0], compression)
    return target


def validate_tiff(image, target, compression):
    info = image.info
    if target.suffix.lower() not in (".tif", ".tiff"):
        raise ImageError("Choose a .tif or .tiff destination.")
    if compression not in COMPRESSION:
        raise ImageError("Unknown compression.")
    shape = (info.height, info.width) + ((3,) if info.channels == 3 else ())
    if not info.supported or image.pixels.shape != shape or image.pixels.dtype != info.dtype:
        raise ImageError("Image layout or sample depth differs from the supported source.")


def write_tiff(image, temporary, compression):
    """Encode and read back a staged TIFF before it becomes visible at the requested path."""
    info = image.info
    tif.imwrite(
        temporary, image.pixels, photometric=info.photometric,
        resolution=info.resolution, resolutionunit=info.resolution_unit,
        iccprofile=image.icc_profile, metadata=None, compression=COMPRESSION[compression],
    )
    check = load_image(temporary)
    if (check.pixels.dtype != image.pixels.dtype
            or not np.array_equal(check.pixels, image.pixels)
            or check.info.photometric != info.photometric
            or check.info.resolution_unit != info.resolution_unit
            or (info.resolution and check.info.resolution != info.resolution)
            or check.icc_profile != image.icc_profile):
        raise ImageError("TIFF verification failed. No output published.")
