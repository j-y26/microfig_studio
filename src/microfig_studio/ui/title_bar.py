"""The top row. On Windows it replaces the title bar, so it also moves and closes the window."""

import sys

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QFrame, QHBoxLayout, QLabel, QMenuBar, QProxyStyle, QPushButton, QSizePolicy, QStyle, QWidget,
)

from .theme import INACTIVE_HEADER, INACTIVE_MENU, fix, icon

USE_CUSTOM_TITLE_BAR = sys.platform == "win32"  # Elsewhere the system's title bar stays above this row

if USE_CUSTOM_TITLE_BAR:
    from ctypes import byref, c_short, windll, wintypes

    user32 = windll.user32
    WM_NCCALCSIZE, WM_NCHITTEST, WM_NCACTIVATE = 0x83, 0x84, 0x86
    HTCLIENT, HTCAPTION = 1, 2
    SM_CXSIZEFRAME, SM_CXPADDEDBORDER = 33, 92


def resize_width(handle):
    """Windows reports its resize frame and extra padding separately, in physical pixels."""
    dpi = user32.GetDpiForWindow(handle) or 96
    return (user32.GetSystemMetricsForDpi(SM_CXSIZEFRAME, dpi)
            + user32.GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi))


def frame_event(window, message):
    """Return a Windows frame result, or None to let Qt handle the message."""
    msg = wintypes.MSG.from_address(int(message))
    if msg.message not in (WM_NCHITTEST, WM_NCCALCSIZE, WM_NCACTIVATE) or window.isFullScreen():
        return None

    handle = wintypes.HWND(msg.hWnd)
    if msg.message == WM_NCACTIVATE:
        if user32.IsIconic(handle):
            return None  # Windows handles the minimized frame normally.
        # Let Windows change activation, but pass -1 to suppress its frame paint.
        # A later Qt repaint would leave a light strip visible for one frame.
        return user32.DefWindowProcW(handle, WM_NCACTIVATE, wintypes.WPARAM(msg.wParam), wintypes.LPARAM(-1))

    if msg.message == WM_NCCALCSIZE:
        if not msg.wParam or user32.IsZoomed(handle) or user32.IsIconic(handle):
            return None  # Qt already positions maximized windows within the work area.
        # The first RECT in NCCALCSIZE_PARAMS is the proposed window. Extend
        # the client over the exposed pixel just inside Windows' visible frame.
        # Keep the full top for the header and the full resize targets below.
        rect = wintypes.RECT.from_address(msg.lParam)
        inset = resize_width(handle) - 1
        rect.left += inset
        rect.right -= inset
        rect.bottom -= inset
        return 0

    # Qt's expanded title bar can send a mouse press during hit testing, before
    # the real click. Answer directly so menus and other controls get one press.
    point = wintypes.POINT(c_short(msg.lParam).value, c_short(msg.lParam >> 16).value)
    if not user32.IsZoomed(handle):
        # Keep the native resize strip, including the corners above the buttons.
        bounds = wintypes.RECT()
        if not user32.GetWindowRect(handle, byref(bounds)):
            return None
        grip = resize_width(handle)
        left = point.x < bounds.left + grip
        right = point.x >= bounds.right - grip
        if point.y < bounds.top + grip:
            return 13 if left else 14 if right else 12  # HTTOPLEFT, HTTOPRIGHT, HTTOP
        if point.y >= bounds.bottom - grip:
            return 16 if left else 17 if right else 15  # HTBOTTOMLEFT, HTBOTTOMRIGHT, HTBOTTOM
        if left or right:
            return 10 if left else 11  # HTLEFT, HTRIGHT

    # Screen coordinates can be negative on other monitors. Convert before
    # scaling, using the real client origin rather than Qt's estimated frame.
    if not user32.ScreenToClient(handle, byref(point)):
        return None
    scale = window.devicePixelRatio()
    pos = QPoint(int(point.x / scale), int(point.y / scale))
    header = getattr(window, "header", None)
    if header and header.isVisible() and header.rect().contains(header.mapFrom(window, pos)):
        if not isinstance(window.childAt(pos), (QMenuBar, QAbstractButton)):
            return HTCAPTION  # Windows owns dragging, double-click, snapping and the system menu.
    return HTCLIENT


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
        self.buttons = []
        fix(self, height=44)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        self.content = QWidget()
        row.addWidget(self.content, 1)
        row.addStretch()  # Keeps the buttons on the right in focus mode
        if not USE_CUSTOM_TITLE_BAR:
            return
        # Keep the borders, shadow and resizing of Windows, and draw over its title bar.
        window.setWindowFlags(Qt.Window | Qt.ExpandedClientAreaHint | Qt.NoTitleBarBackgroundHint
                              | Qt.CustomizeWindowHint | Qt.WindowSystemMenuHint)
        for widget in (window, self, self.content):
            widget.setAttribute(Qt.WA_ContentsMarginsRespectsSafeArea, False)
        self.setStyleSheet(INACTIVE_HEADER)
        # Render the two sets once. Switching focus should only swap icons.
        names = ("minimize", "maximize", "restore", "close")
        self.active_icons = {name: icon(name) for name in names}
        self.inactive_icons = {name: icon(name, "#798492") for name in names}
        for name, action in (("minimize", window.showMinimized), ("maximize", self.toggle), ("close", window.close)):
            item = QPushButton(objectName="window-close" if name == "close" else "window")
            item.setFocusPolicy(Qt.NoFocus)
            fix(item, 46, 43, icon=18)
            item.clicked.connect(action)
            row.addWidget(item)
            self.buttons.append(item)
        self.update_buttons(window)
        window.installEventFilter(self)

    def update_buttons(self, window):
        icons = self.active_icons if window.isActiveWindow() else self.inactive_icons
        middle = "restore" if window.isMaximized() else "maximize"
        for button, name in zip(self.buttons, ("minimize", middle, "close")):
            button.setIcon(icons[name])
            button.setToolTip(name.capitalize())
            button.setAccessibleName(name.capitalize())

    def focus(self, on):
        """Without a title bar of its own, the window still needs its buttons in focus mode."""
        self.content.setVisible(not on)
        self.setVisible(USE_CUSTOM_TITLE_BAR or not on)

    def toggle(self):
        window = self.window()
        window.showNormal() if window.isMaximized() else window.showMaximized()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Show, QEvent.ActivationChange):
            # Qt can paint menu items as inactive even in the active window.
            # Scope the explicit color to the menu so the workspace never changes.
            watched.menu_bar.setStyleSheet("" if watched.isActiveWindow() else INACTIVE_MENU)
            # A style change temporarily expands QMenuBar to its parent's width.
            # Restore the row layout before Qt paints or hit-tests another control.
            self.content.layout().activate()
        if event.type() in (QEvent.WindowStateChange, QEvent.ActivationChange):
            self.update_buttons(watched)
        elif event.type() == QEvent.Show:
            # Windows offers minimize and maximize in the taskbar and by keyboard only with these styles.
            handle = wintypes.HWND(int(watched.winId()))
            user32.SetWindowLongW(handle, -16, user32.GetWindowLongW(handle, -16) | 0x20000 | 0x10000)
        elif event.type() == QEvent.Resize:
            # Qt takes the window for a few pixels wider than Windows draws it. Leave those empty.
            drawn = wintypes.RECT()
            user32.GetClientRect(wintypes.HWND(int(watched.winId())), byref(drawn))
            extra = watched.width() - round(drawn.right / watched.devicePixelRatio())
            watched.setContentsMargins(0, 0, extra if 0 < extra < 20 else 0, 0)
        return super().eventFilter(watched, event)
