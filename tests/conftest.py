"""Use synthetic images in pytest's temporary workspace only."""

import sys

import numpy as np
import pytest


@pytest.fixture(autouse=True)
def no_modal_dialogs(monkeypatch):
    """An unexpected message box would wait for a click forever. Fail instead."""
    from PySide6.QtWidgets import QMessageBox
    for kind in ("warning", "information"):
        def fail(*args, kind=kind):
            pytest.fail(f"Unexpected {kind}: {args[-1]}")
        monkeypatch.setattr(QMessageBox, kind, fail)
    # Closing a window with edited images asks first. Tests of the prompt replace this.
    from microfig_studio.ui.workspace import Workspace
    monkeypatch.setattr(Workspace, "ask_unexported", lambda *_: "discard")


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


@pytest.fixture(scope="session")
def qt():
    """Share one Qt application between font, rendering and desktop tests."""
    from PySide6.QtWidgets import QApplication
    # Qt's Windows offscreen backend can expose an empty system font database.
    platform = "windows" if sys.platform == "win32" else "offscreen"
    return QApplication.instance() or QApplication(["test", "-platform", platform])


@pytest.fixture
def window(qt, tmp_path):
    from microfig_studio.ui.main_window import MainWindow
    widget = MainWindow(tmp_path / "config" / "settings.json")
    widget.show()
    qt.processEvents()
    yield widget
    widget.close()
    widget.deleteLater()
    qt.processEvents()
