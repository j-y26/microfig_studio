"""Use synthetic images in pytest's temporary workspace only."""

import numpy as np
import pytest


@pytest.fixture
def paths(tmp_path):
    source = tmp_path / "原始"
    output = tmp_path / "exports"
    source.mkdir()
    output.mkdir()
    return source / "μ-test.tiff", output / "μ-copy.tif"


@pytest.fixture(params=["uint8", "uint16"])
def gradient(request):
    # Exercise full range and unequal dimensions to expose scaling or transposition.
    return np.linspace(0, np.iinfo(request.param).max, 17 * 31, dtype=request.param).reshape(17, 31)
