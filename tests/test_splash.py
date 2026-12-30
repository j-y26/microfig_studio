"""The splash shows live text, fits the screen and never blocks a start."""

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtTest import QTest

from microfig_studio.ui import splash
from microfig_studio.ui.splash import Splash

SRC = Path(__file__).resolve().parents[1] / "src"


def test_text(qt, monkeypatch):
    monkeypatch.setattr(splash, "app_version", lambda: "1.2.3")
    assert Splash().lines == ["MicroFig Studio 1.2.3", "© 2027 Jielin Yang · GPL-3.0 license"]
    monkeypatch.setattr(splash, "app_version", lambda: "")
    assert Splash().lines[0] == "MicroFig Studio"


@pytest.mark.parametrize("screen, width", [
    ((1366, 768), 615), ((1920, 1080), 864), ((2560, 1440), 1152), ((3840, 2160), 1728),
    ((3440, 1440), 1296),  # Ultrawide: limited by the height
    ((1080, 1920), 600), ((800, 600), 600), ((500, 400), 450)])  # Narrow: readable, but never cut off
def test_size(qt, screen, width):
    size = Splash(display=QSize(*screen)).pixmap().deviceIndependentSize()
    assert size.width() == pytest.approx(width, abs=1) and size.height() == pytest.approx(width / 2, abs=1)


def test_missing_image_is_harmless(qt, tmp_path):
    s = Splash(tmp_path / "none.png")
    s.step("Ready")
    start = time.monotonic()
    s.wait()
    assert not s.isVisible() and time.monotonic() - start < 0.5


def test_stays_long_enough(qt):
    s, start = Splash(), time.monotonic()
    s.step("Ready")
    s.wait()
    assert s.isVisible() and 1.4 < time.monotonic() - start < 3


def test_click_ends_wait(qt):
    s, start = Splash(), time.monotonic()
    s.step("Ready")
    QTest.mouseClick(s, Qt.LeftButton)
    s.wait()
    assert time.monotonic() - start < 1


def test_showing_does_not_pause(qt):
    """Qt's own splash screen blocks for a second when shown."""
    s, start = Splash(), time.monotonic()
    s.step("Loading image tools…")
    assert s.isVisible() and time.monotonic() - start < 0.7


def test_note_is_drawn(qt):
    s = Splash()
    s.step("Loading image tools…")
    before = s.grab().toImage()
    s.step("Ready")
    assert s.message() == "Ready" and s.grab().toImage() != before


def test_loads_nothing_heavy():
    """The splash can only cover what loads after it."""
    code = "import sys, microfig_studio.app, microfig_studio.ui.splash; print({'numpy', 'tifffile', 'microfig_studio.ui.main_window'} & {*sys.modules})"
    result = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": str(SRC)},
                            capture_output=True, text=True, timeout=60)
    assert result.stdout.strip() == "set()", result.stderr
