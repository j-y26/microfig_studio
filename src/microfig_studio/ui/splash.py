"""Artwork with live text while MicroFig loads. Import nothing slow here."""

from pathlib import Path
import time

from PySide6.QtCore import QEvent, QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QSplashScreen, QWidget

from .. import app_version
from . import ASSETS

WIDTH = 720  # Sizes in this file are given for this width
SECONDS = 1.5  # Shortest time on screen


class Splash(QSplashScreen):
    def __init__(self, image: Path = ASSETS / "branding/splash.png", available: QSize | None = None):
        screen = QApplication.primaryScreen()
        available = available or screen.availableSize()
        width, ratio = min(WIDTH, round(available.width() * 0.8)), screen.devicePixelRatio()
        pixmap = QPixmap(str(image))
        if not pixmap.isNull():
            pixmap = pixmap.scaledToWidth(round(width * ratio), Qt.SmoothTransformation)
            pixmap.setDevicePixelRatio(ratio)
        super().__init__(pixmap)
        self.scale = width / WIDTH
        self.lines = [f"MicroFig Studio {app_version()}".strip(), "© 2027 Jielin Yang · GPL-3.0 license"]
        self.end = 0.0

    def step(self, text: str):
        """Name what loads next. Without artwork there is nothing to show."""
        if self.pixmap().isNull():
            return
        if not self.end:
            self.show()
            shown = time.monotonic() + 0.5
            while not self.windowHandle().isExposed() and time.monotonic() < shown:
                QApplication.processEvents()
                time.sleep(0.005)
            self.end = time.monotonic() + SECONDS
        self.showMessage(text)
        QApplication.processEvents()  # Loading blocks the event loop, so paint now

    def event(self, event):
        # QSplashScreen pauses for a whole second here. step() waits only as long as needed.
        if event.type() == QEvent.Show:
            return QWidget.event(self, event)
        return super().event(event)

    def wait(self):
        """Stay long enough to be read. A click hides the splash and ends this."""
        while self.isVisible() and time.monotonic() < self.end:
            QApplication.processEvents()
            time.sleep(0.02)

    def drawContents(self, painter):
        font = self.font()
        font.setPixelSize(max(1, round(11 * self.scale)))
        painter.setFont(font)
        # Baselines, measured up from the bottom edge.
        rows = [(57, self.lines[0], "#a9b5c0"), (42, self.lines[1], "#a9b5c0"), (19, self.message(), "#dce5eb")]
        for up, text, color in rows:
            painter.setPen(QColor(color))
            painter.drawText(QPointF(20 * self.scale, self.height() - up * self.scale), text)
