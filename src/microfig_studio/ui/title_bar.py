"""The top row. On Windows it replaces the title bar, so it also moves and closes the window."""

import sys

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QMenuBar, QProxyStyle, QPushButton, QSizePolicy, QStyle, QWidget,
)

from .theme import fix, icon

OWN = sys.platform == "win32"  # Elsewhere the system's title bar stays above this row


class NoAltTap(QProxyStyle):
    def styleHint(self, hint, *args):
        return 0 if hint == QStyle.SH_MenuBar_AltKeyNavigation else super().styleHint(hint, *args)


class MenuBar(QMenuBar):
    """Alt with a letter opens a menu. Alt alone belongs to the canvas, where it zooms out."""

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Maximum)
        self.quiet = NoAltTap()
        self.quiet.setParent(self)  # Otherwise Python may free it before the menu bar at exit
        self.setStyle(self.quiet)


class FileName(QLabel):
    """Shorten a long name to the room that is left."""

    def __init__(self):
        super().__init__(objectName="muted")
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideMiddle, self.width() - 12)
        with QPainter(self) as painter:
            painter.setPen(self.palette().color(self.foregroundRole()))
            painter.drawText(self.rect(), Qt.AlignCenter, text)


class TitleBar(QFrame):
    def __init__(self, window):
        super().__init__(window, objectName="header")
        self.buttons, self.pressed = [], None
        fix(self, height=44)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.content = QWidget()
        row.addWidget(self.content, 1)
        row.addStretch()  # Keeps the buttons on the right in focus mode
        if not OWN:
            return
        # Keep the borders, shadow and resizing of Windows, and draw over its title bar.
        window.setWindowFlags(Qt.Window | Qt.ExpandedClientAreaHint | Qt.NoTitleBarBackgroundHint
                              | Qt.CustomizeWindowHint | Qt.WindowSystemMenuHint)
        for widget in (window, self, self.content):
            widget.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)
        for name, tip, action in (("minimize", "Minimize", window.showMinimized), ("maximize", "Maximize", self.toggle),
                                  ("close", "Close", window.close)):
            item = QPushButton(objectName="window-close" if name == "close" else "window")
            item.setIcon(icon(name))
            item.setToolTip(tip)
            item.setAccessibleName(tip)
            item.setFocusPolicy(Qt.NoFocus)
            fix(item, 46, 43, icon=18)
            item.clicked.connect(action)
            row.addWidget(item)
            self.buttons.append(item)
        window.installEventFilter(self)

    def focus(self, on):
        """Without a title bar of its own, the window still needs its buttons in focus mode."""
        self.content.setVisible(not on)
        self.setVisible(OWN or not on)

    def toggle(self):
        window = self.window()
        window.showNormal() if window.isMaximized() else window.showMaximized()

    def start_move(self):
        self.window().windowHandle().startSystemMove()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.WindowStateChange:
            name = "restore" if watched.isMaximized() else "maximize"
            self.buttons[1].setIcon(icon(name))
            self.buttons[1].setToolTip(name.capitalize())
            self.buttons[1].setAccessibleName(name.capitalize())
        elif event.type() == QEvent.Show:
            # Windows offers minimize and maximize in the taskbar and by keyboard only with these styles.
            from ctypes import windll
            handle = int(watched.winId())
            windll.user32.SetWindowLongW(handle, -16, windll.user32.GetWindowLongW(handle, -16) | 0x20000 | 0x10000)
        elif event.type() == QEvent.Resize:
            # Qt takes the window for a few pixels wider than Windows draws it. Leave those empty.
            from ctypes import byref, windll, wintypes
            drawn = wintypes.RECT()
            windll.user32.GetClientRect(wintypes.HWND(int(watched.winId())), byref(drawn))
            extra = watched.width() - round(drawn.right / watched.devicePixelRatio())
            watched.setContentsMargins(0, 0, extra if 0 < extra < 20 else 0, 0)
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        if OWN and event.button() == Qt.LeftButton:
            self.pressed = event.globalPosition()

    def mouseMoveEvent(self, event):
        # Wait for a real movement, or the drag would swallow a double-click.
        if self.pressed and (event.globalPosition() - self.pressed).manhattanLength() >= QApplication.startDragDistance():
            self.pressed = None
            self.start_move()

    def mouseReleaseEvent(self, event):
        self.pressed = None

    def mouseDoubleClickEvent(self, event):
        if OWN and event.button() == Qt.LeftButton:
            self.toggle()
