"""Launch the desktop viewer with an optional TIFF paths."""

import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from .ui.main_window import MainWindow


def main():
    # Prefer WSLg's native Wayland socket when the user hasn't selected a backend.
    if os.getenv("WSL_DISTRO_NAME") and os.getenv("WAYLAND_DISPLAY"):
        os.environ.setdefault("QT_QPA_PLATFORM", "wayland;xcb")
    app = QApplication(sys.argv)
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setApplicationName("MicroFig Studio")
    # Set the default before creating windows so they inherit the app icon.
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("ui") / "app_icon.svg")))
    window = MainWindow()
    window.show()
    if len(app.arguments()) > 1:
        window.workspace.open(app.arguments()[1:])
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
