"""Read exports independently with tifffile and compare against known samples."""

from hashlib import sha256

import numpy as np
import pytest
import tifffile as tif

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
    assert inspect_image(source).supported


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


def test_protected_destinations(paths, gradient):
    source, output = paths
    tif.imwrite(source, gradient)
    image = load_image(source)
    nested = source.parent / "nested"
    nested.mkdir()
    for path in [source, source.with_name("copy.tif"), nested / "copy.tif"]:
        with pytest.raises(ImageError, match="source folder"):
            save_tiff(image, path)
    output.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        save_tiff(image, output)
    assert output.read_bytes() == b"existing"
    np.testing.assert_array_equal(tif.imread(source), gradient, strict=True)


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
