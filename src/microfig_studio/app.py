"""Launch the desktop viewer with optional TIFF paths."""

import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QStandardPaths, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from .single import SingleInstance
from .ui import ASSETS
from .ui.splash import Splash


def main(folder=None):
    """Start the viewer, or bring the running one forward. The folder holds settings and library."""
    # Prefer WSLg's native Wayland socket when the user hasn't selected a backend.
    if os.getenv("WSL_DISTRO_NAME") and os.getenv("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland;xcb")
    if sys.platform == "win32":
        # Otherwise the taskbar groups the window with Python and can show its icon.
        from ctypes import windll
        windll.shell32.SetCurrentProcessExplicitAppUserModelID("MicroFig.Studio")
    app = QApplication(sys.argv)
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setApplicationName("MicroFig Studio")
    # Set the default before creating windows so they inherit the app icon.
    app.setWindowIcon(QIcon(str(ASSETS / "branding/app_icon.svg")))
    folder = folder or Path(QStandardPaths.writableLocation(QStandardPaths.AppConfigLocation))
    # Qt removes its own options, which come first, but on Windows it damages names such as "Δ.tif".
    files = sys.argv[len(sys.argv) - len(app.arguments()) + 1:]
    instance, end = SingleInstance(folder), time.monotonic() + 30
    # The first copy may still be starting or closing, and it cannot answer while it loads. Retry only while its lock is held.
    while True:
        try:
            if instance.acquire():
                break
        except OSError as error:
            QMessageBox.warning(None, "MicroFig Studio", f"Cannot start MicroFig safely.\n{error}")
            return 1
        left = end - time.monotonic()
        if left <= 0:
            QMessageBox.warning(None, "MicroFig Studio", "MicroFig is already running but does not respond.")
            return 1
        if instance.send(files, round(left * 1000)):
            return 0
        time.sleep(0.05)
    try:
        # Until the window exists, files from another launch join the ones given here.
        instance.opened.connect(files.extend)
        splash = Splash()
        splash.step("Loading image tools…")
        from .ui.main_window import MainWindow  # Slow, so load it behind the splash
        splash.step("Preparing workspace…")
        window = MainWindow(folder / "settings.json")
        splash.step("Ready")
        splash.wait()
        instance.opened.disconnect(files.extend)
        instance.opened.connect(window.arrive)
        window.show()
        splash.finish(window)
        if files:
            window.workspace.open(files)
        return app.exec()
    finally:
        instance.close()


if __name__ == "__main__":
    sys.exit(main())
