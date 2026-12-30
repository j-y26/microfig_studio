"""Read exports independently with tifffile and compare against known samples."""

from hashlib import sha256
import sys

import imagecodecs
import numpy as np
import pytest
import tifffile as tif

from microfig_studio import image_io
from microfig_studio.image_io import ImageError, inspect_image, load_image, save_tiff


@pytest.mark.parametrize("compression", [None, "deflate"])
@pytest.mark.parametrize("rgb", [False, True])
def test_round_trip(paths, gradient, rgb, compression):
    source, output = paths
    # Distinct channel patterns reveal any RGB permutation.
    pixels = np.stack([gradient, gradient[::-1], gradient[:, ::-1]], axis=-1) if rgb else gradient
    mode = "RGB" if rgb else "MINISBLACK"
    resolution = ((301, 2), (601, 2))
    tif.imwrite(source, pixels, photometric=mode, compression=compression,
                resolution=resolution, resolutionunit="INCH", iccprofile=b"synthetic ICC bytes")
    before = sha256(source.read_bytes()).digest()
    info = inspect_image(source)
    assert info.supported and info.pages == 1
    assert (info.width, info.height, info.channels) == (31, 17, 3 if rgb else 1)
    assert info.photometric == mode
    assert info.bits_per_sample == pixels.itemsize * 8
    assert info.resolution == resolution
    assert info.spacing_x_um is None and info.spacing_y_um is None

    image = load_image(source)
    assert not image.pixels.flags.writeable
    np.testing.assert_array_equal(image.pixels, pixels, strict=True)
    assert save_tiff(image, output) == output
    assert sha256(source.read_bytes()).digest() == before
    with tif.TiffFile(output) as result:
        page = result.pages[0]
        np.testing.assert_array_equal(page.asarray(), pixels, strict=True)
        assert page.photometric.name == mode
        assert page.compression.name == "NONE"
        assert page.tags[34675].value == b"synthetic ICC bytes"
        assert page.resolutionunit.name == "INCH"
        assert (page.tags["XResolution"].value, page.tags["YResolution"].value) == resolution


def test_limited_range_and_missing_calibration(paths):
    source, output = paths
    pixels = np.arange(4096, dtype=np.uint16).reshape(64, 64)
    tif.imwrite(source, pixels, metadata=None)
    assert inspect_image(source).spacing_x_um is None
    save_tiff(load_image(source), output)
    np.testing.assert_array_equal(tif.imread(output), pixels, strict=True)


def test_header_only(paths, gradient, monkeypatch):
    source, _ = paths
    tif.imwrite(source, gradient)
    monkeypatch.setattr(tif.TiffPage, "asarray", lambda *_: pytest.fail("Decoded during inspection"))
    monkeypatch.setattr(tif.TiffPage, "segments", lambda *_args, **_kw: pytest.fail("Decoded during inspection"))
    assert inspect_image(source).supported


def change_table(path, name, *, count=None, first=None):
    """Patch a classic little-endian synthetic TIFF without rewriting its pixels."""
    with tif.TiffFile(path) as tiff:
        tag = tiff.pages[0].tags[name]
        assert not tiff.is_bigtiff and tiff.byteorder == "<"
        size = tag.valuebytecount // tag.count
    with path.open("r+b") as stream:
        if count is not None:
            # Each classic IFD entry starts with a two-byte code and two-byte type.
            stream.seek(tag.offset + 4)
            stream.write(count.to_bytes(4, "little"))
        if first is not None:
            stream.seek(tag.valueoffset)
            stream.write(first.to_bytes(size, "little"))


@pytest.mark.parametrize("tag", ["RowsPerStrip", "TileWidth", "TileLength", "StripByteCounts"])
def test_invalid_segment_geometry(paths, tag):
    source, _ = paths
    layout = {"tile": (16, 16)} if tag.startswith("Tile") else {}
    tif.imwrite(source, np.ones((32, 32), "u1"), metadata=None, byteorder="<", **layout)
    if tag == "StripByteCounts":
        # Hide the tag. tifffile can infer the byte count for an uncompressed strip.
        with tif.TiffFile(source) as tiff:
            offset = tiff.pages[0].tags[tag].offset
        with source.open("r+b") as stream:
            stream.seek(offset)
            stream.write((65000).to_bytes(2, "little"))
    else:
        change_table(source, tag, first=0)
    assert not inspect_image(source).supported
    with pytest.raises(ImageError):
        load_image(source)


@pytest.mark.parametrize("duplicate", [5, 6])
def test_repeated_rows_per_strip(paths, duplicate):
    """Leica exports can repeat the same RowsPerStrip value."""
    source, _ = paths
    pixels = np.arange(31 * 32 * 3, dtype="u1").reshape(31, 32, 3)
    tif.imwrite(source, pixels, photometric="rgb", compression="lzw", rowsperstrip=5, byteorder="<",
                metadata=None, extratags=[(65000, "I", 1, duplicate, False)])
    # Repurpose a private tag because the writer filters duplicate standard tags.
    with tif.TiffFile(source) as tiff:
        offset = tiff.pages[0].tags[65000].offset
    with source.open("r+b") as stream:
        stream.seek(offset)
        stream.write((278).to_bytes(2, "little"))
    if duplicate == 5:
        np.testing.assert_array_equal(load_image(source).pixels, pixels, strict=True)
    else:
        assert not inspect_image(source).supported
        with pytest.raises(ImageError):
            load_image(source)


@pytest.mark.parametrize("compression", [None, "lzw", "deflate"])
@pytest.mark.parametrize("tiled", [False, True])
@pytest.mark.parametrize("offsets,counts", [(3, 3), (3, 4), (4, 3), (5, 5), (4, 5), (5, 4)])
def test_wrong_table_lengths(paths, compression, tiled, offsets, counts):
    source, output = paths
    pixels = np.arange(1, 4097, dtype="u2").reshape(64, 64)
    layout = {"tile": (32, 32)} if tiled else {"rowsperstrip": 16}
    tif.imwrite(source, pixels, compression=compression, metadata=None, byteorder="<", **layout)
    kind = "Tile" if tiled else "Strip"
    change_table(source, kind + "Offsets", count=offsets)
    change_table(source, kind + "ByteCounts", count=counts)
    info = inspect_image(source)
    assert not info.supported and info.acquisition is None
    with pytest.raises(ImageError):
        save_tiff(load_image(source), output)
    assert not output.exists()


@pytest.mark.parametrize("tiled", [False, True])
@pytest.mark.parametrize("damage", ["zero", "outside", "repeat", "overlap", "short", "long", "empty",
                                    "header", "directory", "table"])
def test_invalid_segment_ranges(paths, tiled, damage):
    source, _ = paths
    layout = {"tile": (16, 16)} if tiled else {"rowsperstrip": 8}
    tif.imwrite(source, np.ones((32, 32), "u1"), metadata=None, byteorder="<", **layout)
    kind = "Tile" if tiled else "Strip"
    with tif.TiffFile(source) as tiff:
        page = tiff.pages[0]
        second = page.dataoffsets[1]
        offsets = {"zero": 0, "outside": source.stat().st_size, "repeat": second, "overlap": second - 1,
                   "header": 1, "directory": page.offset, "table": page.tags[kind + "Offsets"].valueoffset}
    if damage in offsets:
        change_table(source, kind + "Offsets", first=offsets[damage])
    else:
        change_table(source, kind + "ByteCounts", first={"short": 255, "long": 257, "empty": 0}[damage])
    assert not inspect_image(source).supported
    with pytest.raises(ImageError):
        load_image(source)


@pytest.mark.parametrize("compression", [None, "lzw", "deflate"])
@pytest.mark.parametrize("tiled", [False, True])
@pytest.mark.parametrize("rgb", [False, True])
def test_complete_edges(paths, gradient, compression, tiled, rgb):
    """The 17 × 31 ramp leaves a single final row and a partial right tile."""
    source, _ = paths
    layout = {"tile": (16, 16)} if tiled else {"rowsperstrip": 8}
    pixels = np.stack([gradient, gradient[::-1], gradient[:, ::-1]], axis=-1) if rgb else gradient
    tif.imwrite(source, pixels, metadata=None, compression=compression, byteorder=">", bigtiff=True,
                photometric="rgb" if rgb else "minisblack", **layout)
    assert inspect_image(source).supported
    np.testing.assert_array_equal(load_image(source).pixels, pixels, strict=True)


@pytest.mark.parametrize("compression", ["lzw", "deflate"])
def test_short_compressed_edge_tile(paths, compression):
    """A complete compression stream may still lack the required TIFF tile padding."""
    source, _ = paths
    encode = imagecodecs.lzw_encode if compression == "lzw" else imagecodecs.deflate_encode
    blocks = [encode(bytes(16 * 16))] * 3 + [encode(bytes(15 * 15))]
    tif.imwrite(source, iter(blocks), dtype="u1", shape=(31, 31), tile=(16, 16),
                compression=compression, metadata=None)
    assert inspect_image(source).supported
    with pytest.raises(ImageError, match="segment"):
        load_image(source)


@pytest.mark.parametrize("damage", ["missing", "empty", "position", "shape", "dtype"])
def test_incomplete_decode(paths, monkeypatch, damage):
    """Even a valid directory cannot guarantee the decoder returned all samples."""
    source, _ = paths
    tif.imwrite(source, np.ones((31, 31), "u2"), tile=(16, 16), metadata=None)
    segments = tif.TiffPage.segments

    def broken(page, **kwargs):
        for index, (block, position, shape) in enumerate(segments(page, **kwargs)):
            if index == 3:
                if damage == "missing":
                    return
                if damage == "empty":
                    block = None
                if damage == "position":
                    position = (0, 0, 0, 0, 0)
                if damage == "shape":
                    block = block[:, :10]
                if damage == "dtype":
                    block = block.astype("u1")
            yield block, position, shape

    monkeypatch.setattr(tif.TiffPage, "segments", broken)
    assert inspect_image(source).supported
    with pytest.raises(ImageError):
        load_image(source)


@pytest.mark.parametrize("shape,dtype,options,reason", [
    ((3, 7, 11), "u1", {"photometric": "minisblack"}, "Multipage"),
    ((3, 7, 11), "u1", {"photometric": "rgb", "planarconfig": "separate"}, "interleaved"),
    ((7, 11, 4), "u1", {"photometric": "rgb"}, "alpha"),
    ((7, 11), "u1", {"photometric": "miniswhite"}, "MINISBLACK"),
    ((7, 11), "f4", {}, "unsigned"),
    ((7, 11), "i2", {}, "unsigned"),
    ((7, 11), "u1", {"extratags": [(274, "H", 1, 3, False)]}, "orientation"),
    ((7, 11), "u1", {"imagej": True}, "ImageJ"),
    ((7, 11), "u1", {"ome": True}, "OME"),
])
def test_unsupported(paths, shape, dtype, options, reason):
    source, _ = paths
    tif.imwrite(source, np.zeros(shape, dtype), **options)
    info = inspect_image(source)
    assert not info.supported and reason in info.unsupported_reason
    with pytest.raises(ImageError, match=reason):
        load_image(source)


@pytest.mark.parametrize("name", ["Compression", "PhotometricInterpretation", "ResolutionUnit"])
def test_unknown_tag_codes(paths, name):
    source, _ = paths
    tif.imwrite(source, np.ones((8, 12), "u1"), metadata=None, byteorder="<", resolution=(72, 72))
    change_table(source, name, first=63099)
    info = inspect_image(source)
    assert not info.supported and info.acquisition is None
    assert "63099" in info.unsupported_reason
    with pytest.raises(ImageError, match="63099"):
        load_image(source)


def test_no_implicit_series_discovery(paths, monkeypatch):
    source, _ = paths
    pixels = np.ones((11, 16), "u1")
    tif.imwrite(source, pixels)
    # Series discovery may consult adjacent files, including NDTiff.index.
    monkeypatch.setattr(tif.TiffFile, "series", property(lambda _: pytest.fail("Discovered series")))
    np.testing.assert_array_equal(load_image(source).pixels, pixels)
    tif.imwrite(source, pixels, metadata={"axes": "ZY"})
    assert not inspect_image(source).supported
    tif.imwrite(source, pixels, metadata=None, extratags=[(51123, "s", 0, '{"a": 1}', False)])
    assert "Micro-Manager" in inspect_image(source).unsupported_reason


def test_dropped_directory_entry(paths):
    source, _ = paths
    tif.imwrite(source, np.ones((12, 16), "u1"), metadata=None, byteorder="<", description="example")
    with tif.TiffFile(source) as tiff:
        offset = tiff.pages[0].tags["ImageDescription"].offset
    with source.open("r+b") as stream:
        stream.seek(offset + 8)
        stream.write((source.stat().st_size + 1).to_bytes(4, "little"))
    assert not inspect_image(source).supported
    with pytest.raises(ImageError, match="directory"):
        load_image(source)


@pytest.mark.parametrize("compression", ["lzw", "deflate"])
@pytest.mark.parametrize("tiled", [False, True])
def test_impossible_expansion_rejected_before_decode(paths, monkeypatch, compression, tiled):
    source, _ = paths
    layout = {"tile": (16, 16)} if tiled else {}
    tif.imwrite(source, np.ones((16, 16), "u1"), byteorder="<", metadata=None,
                compression=compression, **layout)
    # The table still has one valid range. Its tiny payload cannot fill the
    # declared strip or padded tile, even at the codec's maximum expansion.
    change_table(source, "TileWidth" if tiled else "ImageWidth", first=32768)
    monkeypatch.setattr("microfig_studio.image_io._decode", lambda *_: pytest.fail("Attempted allocation"))
    assert not inspect_image(source).supported
    with pytest.raises(ImageError, match="compressed"):
        load_image(source)


def test_damage(paths):
    source, _ = paths
    for header in (b"invalid header", b"II*", b"MM\x00*"):
        source.write_bytes(header)
        with pytest.raises(ImageError, match="TIFF"):
            inspect_image(source)
    tif.imwrite(source, np.ones((17, 31), "u1"))
    source.write_bytes(source.read_bytes()[:-10])
    with pytest.raises(ImageError, match="truncated"):
        load_image(source)


def test_saving_beside_the_original(paths, gradient):
    source, _ = paths
    tif.imwrite(source, gradient)
    before = source.read_bytes()
    target = save_tiff(load_image(source), source.with_name("copy.tif"))
    np.testing.assert_array_equal(tif.imread(target), gradient, strict=True)
    assert source.read_bytes() == before


def test_failed_verification(paths, gradient, monkeypatch):
    source, output = paths
    tif.imwrite(source, gradient)
    write = tif.imwrite

    def wrong_pixels(path, pixels, **kwargs):
        write(path, np.zeros_like(pixels), **kwargs)

    monkeypatch.setattr(tif, "imwrite", wrong_pixels)
    with pytest.raises(ImageError, match="verification"):
        save_tiff(load_image(source), output)
    assert not list(output.parent.iterdir())


def test_late_collision(paths, gradient, monkeypatch):
    source, output = paths
    tif.imwrite(source, gradient)
    write = tif.imwrite

    def concurrent_writer(*args, **kwargs):
        write(*args, **kwargs)
        output.write_bytes(b"another export")

    monkeypatch.setattr(tif, "imwrite", concurrent_writer)
    with pytest.raises(FileExistsError):
        save_tiff(load_image(source), output)
    assert output.read_bytes() == b"another export"


def test_missing_resolution_tags(paths):
    """Model flat Deflate RGB files whose directories omit all three print tags."""
    source, output = paths
    pixels = np.arange(480, dtype="uint8").reshape(10, 16, 3)
    tif.imwrite(source, pixels, photometric="rgb", compression="deflate", byteorder="<")
    # Relabel the three entries as private tags in this temporary fixture only.
    with tif.TiffFile(source) as f:
        offsets = [f.pages[0].tags[tag].offset for tag in (282, 283, 296)]
    with source.open("r+b") as stream:
        for index, offset in enumerate(offsets):
            stream.seek(offset)
            stream.write((65000 + index).to_bytes(2, "little"))
    image = load_image(source)
    assert image.info.resolution is None and image.info.resolution_unit == "NONE"
    assert image.info.spacing_x_um is None
    save_tiff(image, output)
    np.testing.assert_array_equal(tif.imread(output), pixels, strict=True)


@pytest.mark.parametrize("dtype", ["uint8", "uint16"])
@pytest.mark.parametrize("nikon", [True, False])
def test_single_plane_ome_rgb(paths, dtype, nikon):
    source, output = paths
    samples = np.arange(20 * 21 * 3, dtype=dtype).reshape(20, 21, 3)
    if nikon:
        # One channel without SamplesPerPixel in OME, explicit RGB in TIFF.
        xml = (f'<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06">'
               f'<Image ID="Image:0"><Pixels DimensionOrder="XYCZT" Type="{dtype}" '
               'SizeX="21" SizeY="20" SizeC="3" SizeZ="1" SizeT="1" PhysicalSizeX="0.25">'
               '<Channel ID="Channel:0"/><TiffData/><Plane TheC="0" TheZ="0" TheT="0"/>'
               '</Pixels></Image></OME>')
        tif.imwrite(source, samples, photometric="rgb", description=xml, metadata=None)
    else:
        tif.imwrite(source, samples, photometric="rgb", ome=True)
    with tif.TiffFile(source) as f:
        assert f.is_ome
    image = load_image(source)
    assert image.info.spacing_x_um is None
    np.testing.assert_array_equal(image.pixels, samples, strict=True)
    save_tiff(image, output)
    with tif.TiffFile(output) as f:
        assert not f.is_ome
        np.testing.assert_array_equal(f.asarray(), samples, strict=True)


@pytest.mark.parametrize("original,replacement", [
    ('SizeZ="1"', 'SizeZ="2"'),
    ('SizeT="1"', 'SizeT="2"'),
    ('SizeX="7"', 'SizeX="8"'),
    ('Type="uint8"', 'Type="uint16"'),
    ('<Channel/>', '<Channel/><Channel/><Channel/>'),
    ('<TiffData/>', '<TiffData IFD="1"/>'),
    ('<TiffData/>', '<TiffData><UUID FileName="other.tif"/></TiffData>'),
    ('</Image>', '</Image><Image/>'),
    ('</Pixels>', '<Plane TheZ="1" TheT="0" TheC="0"/></Pixels>'),
    ('</Pixels>', ''),
])
def test_reject_inconsistent_ome(paths, original, replacement):
    source, _ = paths
    xml = ('<OME><Image><Pixels Type="uint8" SizeX="7" SizeY="5" SizeZ="1" '
           'SizeC="3" SizeT="1"><Channel/><TiffData/></Pixels></Image></OME>')
    tif.imwrite(source, np.zeros((5, 7, 3), "u1"), photometric="rgb",
                description=xml.replace(original, replacement), metadata=None)
    with pytest.raises(ImageError, match="OME"):
        load_image(source)


def test_unreduced_resolution_round_trip(paths):
    """Compare exact rational values even if the TIFF writer reduces them."""
    import struct
    source, output = paths
    pixels = np.zeros((30, 40, 3), "u1")
    tif.imwrite(source, pixels, photometric="rgb", byteorder="<",
                resolution=(300, 300), resolutionunit="CENTIMETER")
    with tif.TiffFile(source) as f:
        offsets = [f.pages[0].tags[key].valueoffset for key in ("XResolution", "YResolution")]
    with source.open("r+b") as stream:
        for offset in offsets:
            stream.seek(offset)
            stream.write(struct.pack("<II", 4294967295, 488064))
    image = load_image(source)
    assert image.info.spacing_x_um is None
    save_tiff(image, output)
    with tif.TiffFile(output) as f:
        assert f.pages[0].resolutionunit.name == "CENTIMETER"
        for key in ("XResolution", "YResolution"):
            n, d = f.pages[0].tags[key].value
            assert n * 488064 == d * 4294967295


def test_lzw_rgb_strips(paths):
    """Synthetic independently compressed strips, including a partial final strip."""
    import struct
    source, output = paths
    # Test vectors encoded once with imagecodecs.lzw_encode on the arrays below.
    first = np.tile(np.arange(12, dtype="uint8"), 3).reshape(2, 6, 3)
    pixels = np.concatenate([first, np.ones((1, 6, 3), dtype="uint8")])
    strips = [bytes.fromhex("800000202018100a0603820120a05c0a09068442a190e82c1e130b05c040"),
              bytes.fromhex("80006050382416070100")]
    tif.imwrite(source, pixels, photometric="rgb", byteorder="<", rowsperstrip=2, metadata=None)
    with tif.TiffFile(source) as f:
        page = f.pages[0]
        offsets = page.dataoffsets
        compression = page.tags["Compression"].valueoffset
        counts = page.tags["StripByteCounts"]
    with source.open("r+b") as stream:
        stream.seek(compression)
        stream.write(struct.pack("<H", 5))
        stream.seek(counts.valueoffset)
        stream.write(struct.pack("<HH" if counts.dtype.name == "SHORT" else "<II",
                                 *map(len, strips)))
        for offset, data in zip(offsets, strips, strict=True):
            stream.seek(offset)
            stream.write(data)
    image = load_image(source)
    assert image.info.compression == "LZW"
    np.testing.assert_array_equal(image.pixels, pixels, strict=True)
    save_tiff(image, output)
    np.testing.assert_array_equal(tif.imread(output), pixels, strict=True)


@pytest.mark.parametrize("compression", ["lzw", "zlib"])
@pytest.mark.parametrize("damage", ["cut", "garbage"])
def test_damaged_compressed_data_is_reported(paths, compression, damage):
    """Never show missing data as black pixels, and never let a codec error escape."""
    import struct
    source, _ = paths
    pixels = (np.arange(64 * 64 * 3) % 251).astype("u1").reshape(64, 64, 3)
    tif.imwrite(source, pixels, photometric="rgb", compression=compression, rowsperstrip=16, byteorder="<")
    with tif.TiffFile(source) as f:
        page = f.pages[0]
        offset, count, tag = page.dataoffsets[1], page.databytecounts[1], page.tags["StripByteCounts"]
        size = tag.valuebytecount // tag.count
    with source.open("r+b") as stream:
        if damage == "cut":
            stream.seek(tag.valueoffset + size)
            stream.write(struct.pack("<H" if size == 2 else "<I", count // 2))
        else:
            stream.seek(offset + count // 2)
            stream.write(b"\xff" * 40)
    with pytest.raises(ImageError, match="Cannot read TIFF"):
        load_image(source)


@pytest.mark.parametrize("compression,tag", [("none", "NONE"), ("lzw", "LZW"), ("zip", "ADOBE_DEFLATE")])
@pytest.mark.parametrize("rgb", [False, True])
def test_lossless_compression(paths, gradient, compression, tag, rgb):
    source, output = paths
    pixels = np.stack([gradient, gradient[::-1], gradient[:, ::-1]], axis=-1) if rgb else gradient
    tif.imwrite(source, pixels, photometric="rgb" if rgb else "minisblack", iccprofile=b"icc",
                resolution=((301, 2), (601, 2)), resolutionunit="INCH")
    save_tiff(load_image(source), output, compression=compression)
    with tif.TiffFile(output) as f:
        assert f.pages[0].compression.name == tag
    copy = load_image(output)
    np.testing.assert_array_equal(copy.pixels, pixels, strict=True)
    assert copy.icc_profile == b"icc" and copy.info.resolution == ((301, 2), (601, 2))


def test_unknown_compression(paths, gradient):
    source, output = paths
    tif.imwrite(source, gradient)
    with pytest.raises(ImageError, match="compression"):
        save_tiff(load_image(source), output, compression="jpeg")


def test_overwrite_only_when_asked_and_only_after_verification(paths, gradient, monkeypatch):
    source, output = paths
    tif.imwrite(source, gradient)
    image = load_image(source)
    output.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        save_tiff(image, output)
    write = tif.imwrite
    monkeypatch.setattr(tif, "imwrite", lambda path, pixels, **kw: write(path, np.zeros_like(pixels), **kw))
    with pytest.raises(ImageError, match="verification"):
        save_tiff(image, output, overwrite=True)
    assert output.read_bytes() == b"existing" and list(output.parent.iterdir()) == [output]
    monkeypatch.undo()
    save_tiff(image, output, overwrite=True)
    np.testing.assert_array_equal(tif.imread(output), gradient, strict=True)
    assert list(output.parent.iterdir()) == [output]


def test_originals_are_never_overwritten(paths, gradient, tmp_path):
    source, output = paths
    tif.imwrite(source, gradient)
    other = source.with_name("other.tif")
    tif.imwrite(other, gradient)
    before = source.read_bytes(), other.read_bytes()
    image = load_image(source)
    with pytest.raises(ImageError, match="original"):
        save_tiff(image, source, overwrite=True)
    with pytest.raises(ImageError, match="original"):
        save_tiff(image, other, overwrite=True, protected=[other])
    # The same file reached by another name.
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(source.parent, target_is_directory=True)
    except OSError:
        pytest.skip("Links need extra rights here")
    with pytest.raises(ImageError, match="original"):
        save_tiff(image, alias / source.name, overwrite=True)
    assert before == (source.read_bytes(), other.read_bytes())


def test_drive_without_hard_links(paths, gradient, monkeypatch):
    import os
    source, output = paths
    tif.imwrite(source, gradient)

    def refuse(*_):
        raise OSError("Operation not supported")

    monkeypatch.setattr(os, "link", refuse)
    save_tiff(load_image(source), output)
    np.testing.assert_array_equal(tif.imread(output), gradient, strict=True)
    with pytest.raises(FileExistsError):
        save_tiff(load_image(source), output)
    assert list(output.parent.iterdir()) == [output]


def test_exclusive_copy_failure_reports_incomplete_path(paths, monkeypatch):
    import os
    import shutil
    source, output = paths
    tif.imwrite(source, np.ones((8, 16), "u1"))

    def unsupported(*args):
        raise OSError("No hard links")

    def full(reader, writer):
        writer.write(b"partial")
        raise OSError("Disk full")

    monkeypatch.setattr(os, "link", unsupported)
    monkeypatch.setattr(shutil, "copyfileobj", full)
    with pytest.raises(OSError, match="Disk full") as failure:
        save_tiff(load_image(source), output)
    assert output.read_bytes() == b"partial"
    assert any("incomplete" in note and str(output) in note for note in failure.value.__notes__)


def test_linked_destination_cannot_replace_another_image(paths):
    source, output = paths
    tif.imwrite(source, np.ones((8, 16), "u1"))
    original = source.read_bytes()
    try:
        output.hardlink_to(source)
    except OSError:
        pytest.skip("Hard links unavailable")
    with pytest.raises(ImageError, match="original"):
        save_tiff(load_image(source), output, overwrite=True)
    assert source.read_bytes() == output.read_bytes() == original


def test_changed_source_during_verification_blocks_publication(paths, monkeypatch):
    source, output = paths
    tif.imwrite(source, np.ones((8, 16), "u1"))
    image = load_image(source)
    output.write_bytes(b"previous export")
    write = tif.imwrite

    def change_source(*args, **kwargs):
        write(*args, **kwargs)
        write(source, np.zeros((8, 16), "u1"))

    monkeypatch.setattr(tif, "imwrite", change_source)
    with pytest.raises(ImageError, match="changed on disk"):
        save_tiff(image, output, overwrite=True)
    assert output.read_bytes() == b"previous export"


def test_destination_edited_during_verification_is_preserved(paths, monkeypatch):
    source, output = paths
    tif.imwrite(source, np.ones((8, 16), "u1"))
    image = load_image(source)
    output.write_bytes(b"old")
    write = tif.imwrite

    def edit_destination(*args, **kwargs):
        write(*args, **kwargs)
        output.write_bytes(b"new")

    monkeypatch.setattr(tif, "imwrite", edit_destination)
    with pytest.raises(ImageError, match="Destination changed"):
        save_tiff(image, output, overwrite=True)
    assert output.read_bytes() == b"new"


def test_symlink_to_unrelated_file_is_refused(paths):
    source, output = paths
    tif.imwrite(source, np.ones((8, 16), "u1"))
    other = output.with_name("unrelated.tif")
    other.write_bytes(b"unrelated")
    try:
        output.symlink_to(other)
    except OSError:
        pytest.skip("Symbolic links unavailable")
    with pytest.raises(ImageError, match="linked"):
        save_tiff(load_image(source), output, overwrite=True)
    assert output.is_symlink() and other.read_bytes() == b"unrelated"


# Free memory

def test_too_large_for_memory(paths, monkeypatch):
    source, _ = paths
    tif.imwrite(source, np.zeros((1000, 1000, 3), "u2"), photometric="rgb")
    decoded, decode = [], image_io._decode
    monkeypatch.setattr(image_io, "_decode", lambda page: decoded.append(1) or decode(page))
    monkeypatch.setattr(image_io, "free_memory", lambda: 17_999_999)
    with monkeypatch.context() as guard:
        guard.setattr(image_io.hashlib, "file_digest", lambda *_: pytest.fail("Hashed oversized TIFF"))
        with pytest.raises(image_io.LowMemory, match="^Needs about 18 MB of memory, but only 18 MB is free"):
            load_image(source)
    assert not decoded
    # The header alone needs next to nothing.
    monkeypatch.setattr(image_io, "free_memory", lambda: 0)
    assert image_io.inspect_image(source).width == 1000
    for enough in (18_000_000, None):  # None means unknown, as on macOS
        monkeypatch.setattr(image_io, "free_memory", lambda: enough)
        assert load_image(source).pixels.shape == (1000, 1000, 3)


def test_free_memory():
    free = image_io.free_memory()
    if sys.platform in ("linux", "win32"):
        assert 50e6 < free < 100e12
    else:
        assert free is None


@pytest.mark.parametrize("free, kept, limit", [(8, 0, 2), (6, 2, 2), (0, 4, 1), (None, 5, 1)])
def test_limit_follows_free_memory(monkeypatch, free, kept, limit):
    monkeypatch.setattr(image_io, "free_memory", lambda: None if free is None else free * 10**9)
    assert image_io.keep_limit(kept * 10**9) == limit * 10**9


def test_memory_sizes_are_readable():
    assert [image_io.size_text(n) for n in (18e6, 999e6, 2.42e9)] == ["18 MB", "999 MB", "2.4 GB"]
