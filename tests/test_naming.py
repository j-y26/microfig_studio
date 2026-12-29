"""Export names must be informative and valid on every system."""

from pathlib import Path

import numpy as np
import pytest
import tifffile as tif

from microfig_studio.calibration import Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.naming import DEFAULT, clean, output_name, unique


def test_equivalent_unicode_names_are_numbered():
    assert unique(["Café", "CAFE\u0301", "Café_2"]) == ["Café", "CAFE\u0301_3", "Café_2"]


@pytest.fixture
def info(tmp_path):
    path = tmp_path / "20X_Merged.tif"
    tif.imwrite(path, np.zeros((8, 8), "u1"))
    return inspect_image(path)


@pytest.mark.parametrize("um,unit,text", [(50, "µm", "50um"), (0.5, "µm", "0.5um"), (0.5, "nm", "500nm"),
                                          (1000, "mm", "1mm")])
def test_default_name(info, um, unit, text):
    assert output_name(DEFAULT, info, um, unit) == f"20X_Merged_scaled_{text}"


def test_tokens_and_empty_values(info):
    pattern = "{name}_{objective}_{pixel}_{bar}"
    assert output_name(pattern, info, 50, "µm", "40x", Spacing(0.281)) == "20X_Merged_40x_0.281umpx_50um"
    assert output_name(pattern, info, 50, "µm") == "20X_Merged_50um"
    assert output_name("{objective}_{name}", info, 50, "µm") == "20X_Merged"
    with pytest.raises(ValueError, match="Unknown {date}"):
        output_name("{name}_{date}", info, 50, "µm")


@pytest.mark.parametrize("text,expected", [
    ('a<b>:c"/d\\|?*', "a-b--c--d----"), ("name. ", "name"), ("CON", "_CON"), ("com1.x", "_com1.x"),
    ("ok 0.5um", "ok 0.5um"), ("µ 図", "µ 図")])
def test_clean(text, expected):
    assert clean(text) == expected


@pytest.mark.parametrize("text", ["", "  ", "..."])
def test_clean_needs_something(text):
    with pytest.raises(ValueError, match="Enter a file name"):
        clean(text)


def test_unique_ignores_case():
    assert unique(["a", "A", "b"]) == ["a", "A_2", "b"]
    assert unique(["a", "a", "a_2"]) == ["a", "a_3", "a_2"]
