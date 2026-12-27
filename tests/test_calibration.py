"""Synthetic measurements only. No microscope defaults are implied."""

from dataclasses import replace

import numpy as np
import pytest
import tifffile as tif

from microfig_studio.calibration import (
    Calibration, CalibrationProfile, Candidate, Spacing, convert_length,
)
from microfig_studio.image_io import inspect_image


@pytest.fixture
def image(paths):
    # A realistic print resolution must never populate specimen calibration.
    source, _ = paths
    tif.imwrite(source, np.zeros((512, 2048), "u1"), resolution=(300, 300), resolutionunit="INCH")
    return inspect_image(source)


@pytest.fixture
def profile():
    return CalibrationProfile("Example", "Synthetic scanner configuration", Spacing(0.1625, 0.25),
                              "Synthetic reference", reference_size=(2048, 512), zoom=1.75)


@pytest.mark.parametrize("unit,value", [
    ("nm", 50000), ("µm", 50), ("μm", 50), ("um", 50), ("mm", 0.05)
])
def test_plan_example(image, profile, unit, value):
    assert convert_length(50, "µm", unit) == value
    candidate = profile.for_image(image, history="unchanged")
    assert candidate.profile_id == replace(profile, name="Renamed").profile_id
    assert candidate.spacing.anisotropic
    bar = Calibration((candidate,)).horizontal_bar(value, unit)
    assert bar.requested_um == 50
    assert bar.target_px == pytest.approx(307.69230769)
    assert bar.width_px == 308
    assert bar.effective_um == pytest.approx(50.05)
    assert image.spacing_x_um is image.spacing_y_um is None


@pytest.mark.parametrize("bad", [0, -1, True, float("nan"), float("inf"), None, "1"])
def test_invalid_inputs(bad):
    with pytest.raises(ValueError):
        Spacing(bad)
    with pytest.raises(ValueError):
        convert_length(bad, "mm")
    if bad is not None:
        with pytest.raises(ValueError):
            Spacing(1, bad)


def test_unverified_or_missing(image, profile):
    assert image.resolution_unit == "INCH"
    with pytest.raises(ValueError, match="Missing"):
        Calibration(())
    with pytest.raises(ValueError, match="source"):
        Candidate(image, Spacing(1), " ")
    with pytest.raises(ValueError, match="orientation"):
        Candidate(replace(image, unsupported_reason="orientation"), Spacing(1), "manual")
    with pytest.raises(ValueError, match="source"):
        replace(profile, source="")
    with pytest.raises(ValueError, match="Zoom"):
        replace(profile, zoom=0)
    with pytest.raises(ValueError, match="nm"):
        convert_length(1, "dpi")


def test_field_and_unknown_y(image, profile):
    assert Spacing.from_field(image, 2.048, 0.512, "mm") == Spacing(1, 1)
    assert Spacing(1, 1).anisotropic is False
    spacing = Spacing.from_field(image, 1024)
    assert spacing == Spacing(0.5) and spacing.anisotropic is None
    resized = replace(profile, spacing=spacing).for_image(replace(image, width=512), history="resize")
    assert resized.spacing == Spacing(2)
    assert Calibration((resized,)).horizontal_bar(30).width_px == 15


def test_history(image, profile):
    smaller = replace(image, width=1024, height=128)
    assert profile.for_image(smaller, history="crop").spacing == profile.spacing
    assert profile.for_image(smaller, history="resize").spacing == Spacing(0.325, 1)
    # Identical final dimensions can still conceal a resampled crop.
    result = profile.for_image(image, history="crop_resize", crop_size=(1024, 128))
    assert result.spacing == Spacing(0.08125, 0.0625)
    assert result.crop_size == (1024, 128)
    assert profile.spacing == Spacing(0.1625, 0.25)


def test_ambiguous_history(image, profile):
    with pytest.raises(ValueError, match="differ"):
        profile.for_image(replace(image, width=100), history="unchanged")
    with pytest.raises(ValueError, match="Confirm"):
        profile.for_image(image, history="unknown")
    with pytest.raises(ValueError, match="crop size"):
        profile.for_image(image, history="crop_resize")
    with pytest.raises(ValueError, match="exceeds"):
        profile.for_image(image, history="crop_resize", crop_size=(3000, 128))
    with pytest.raises(ValueError, match="reference"):
        replace(profile, reference_size=None).for_image(image, history="resize")
    with pytest.raises(ValueError, match="pixel counts"):
        replace(profile, reference_size=(2048, 0))


def test_conflict_boundary_and_selection(image):
    first = Candidate(image, Spacing(0.99), "A")
    second = Candidate(image, Spacing(1, 2), "B")
    third = Candidate(image, Spacing(1.001, 2), "C")
    assert not Calibration((first, second)).conflict
    assert Calibration((first, second)).effective.spacing.y is None
    # Comparing neighbours alone would overlook disagreement across the range.
    options = (second, first, third)
    pending = Calibration(options)
    assert pending.conflict
    with pytest.raises(ValueError, match="explicitly"):
        pending.horizontal_bar(100)
    chosen = replace(pending, selected=1)
    assert chosen.conflict and chosen.effective == first
    assert chosen.horizontal_bar(100).width_px == 101
    assert Calibration((second, replace(second, spacing=Spacing(1, 3)))).conflict
    with pytest.raises(ValueError, match="selection"):
        Calibration(options, selected=-1)
    with pytest.raises(ValueError, match="same image"):
        Calibration((first, replace(second, image=replace(image, width=1024))))


def test_rounding_and_bounds(image):
    calibration = Calibration((Candidate(image, Spacing(0.1), "Manual example"),))
    assert calibration.horizontal_bar(150, "nm").width_px == 2
    assert calibration.horizontal_bar(0.25).width_px == 3
    assert calibration.horizontal_bar(0.149).width_px == 1
    assert calibration.horizontal_bar(204.8).width_px == image.width
    with pytest.raises(ValueError, match="exceeds"):
        calibration.horizontal_bar(204.801)
    with pytest.raises(ValueError, match="zero pixels"):
        calibration.horizontal_bar(0.049)


def test_resize_preserves_decimal_tie(image, profile):
    reference = replace(profile, spacing=Spacing(0.1), reference_size=(300, 512))
    resized = reference.for_image(replace(image, width=200), history="resize")
    assert resized.spacing == Spacing(0.15)
    assert Calibration((resized,)).horizontal_bar(0.225).width_px == 2


def test_conversion_overflow():
    with pytest.raises(ValueError, match="range"):
        convert_length(1e308, "mm")


@pytest.mark.parametrize("size,zoom,expected", [
    ((1024, 1024), 1, 0.2), ((2048, 2048), 1, 0.1), ((512, 512), 1, 0.4), ((1024, 1024), 2, 0.1),
    ((2048, 2048), 2, 0.05), ((1024, 512), 1, None), (None, 1, None), ((2048, 2048), None, None)])
def test_same_field_at_another_size_or_zoom(size, zoom, expected):
    profile = CalibrationProfile("", "", Spacing(0.2, 0.2), "Test", (1024, 1024), zoom=1)
    assert profile.at(size, zoom) == (expected and Spacing(expected, expected))


def test_unknown_originals_calculate_nothing():
    profile = CalibrationProfile("", "", Spacing(0.2), "Test")
    assert profile.at(None, None) == Spacing(0.2)
    assert profile.at((512, 512), None) is None and profile.at(None, 2) is None
