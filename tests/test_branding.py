"""Icons, artwork and installer icons load from where the app and the packages expect them."""

from pathlib import Path
import re

import pytest
from PySide6.QtGui import QImageReader, QPixmap

from microfig_studio.ui import ASSETS
from microfig_studio.ui.theme import stylesheet

ROOT = Path(__file__).resolve().parents[1]


def sizes(path):
    """The width of every image in an icon file."""
    reader = QImageReader(str(path))
    found = []
    for index in range(reader.imageCount()):
        reader.jumpToImage(index)
        image = reader.read()
        assert not image.isNull() and image.width() == image.height()
        found.append(image.width())
    return found


@pytest.mark.parametrize("name", ["branding/app_icon.svg", "branding/splash.png", "icons/check.svg",
                                  "icons/chevron.svg"])
def test_asset_loads(qt, name):
    assert not QPixmap(str(ASSETS / name)).isNull()


@pytest.mark.parametrize("name", ["windows/app_icon.ico", "macos/app_icon.icns"])
def test_installer_icon_loads(qt, name):
    assert max(sizes(ROOT / "packaging" / name)) >= 256


def test_style_images_exist(qt):
    images = re.findall(r'url\("(.+?)"\)', stylesheet())
    assert len(images) == 2 and all(Path(p).is_file() for p in images)
