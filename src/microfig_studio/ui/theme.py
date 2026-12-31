"""Dark workspace palette and small, resolution-independent tool icons."""

import re

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractItemView, QToolButton, QTreeWidget, QWidget

from . import ASSETS

STYLE = """
QWidget { color: #e9eef3; font-size: 16px; }
QMainWindow, QDialog, QMessageBox { background: #14171c; }
QFrame#header, QFrame#tools, QScrollArea, QWidget#panel { background: #191d23; }
#header { border-bottom: 1px solid #30363e; }
#tools { border-right: 1px solid #30363e; }
QScrollArea { border: none; border-left: 1px solid #30363e; }
#footer { background: #14171c; border-top: 1px solid #30363e; }
QScrollBar:vertical { width: 10px; background: #191d23; }
QScrollBar::handle:vertical { background: #465362; min-height: 30px; border-radius: 4px; }
QScrollBar::handle:vertical:hover { background: #627589; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QLabel#heading { font-size: 18px; font-weight: bold; }
QLabel#muted { color: #a2aebb; }
#footer QLabel, #footer QPushButton { font-size: 15px; }
QLabel#warning { color: #f1be75; }
#rail { background: #14171c; border-left: 1px solid #30363e; }
QToolButton { color: #a2aebb; font-size: 14px; border: none; border-left: 3px solid transparent; border-radius: 4px; padding: 4px 0; }
QToolButton:hover { background: #29313b; color: #e9eef3; }
QToolButton:focus { background: #29313b; }
QToolButton:checked { background: #203d3e; color: #73e3cc; border-left-color: #73e3cc; }
QFrame#card { background: #22272f; border: 1px solid #30363e; border-radius: 8px; }
#card QPushButton#action { background: #29313b; border-color: #3a434e; }
#card QPushButton#action:hover { border-color: #73e3cc; }
#card QPushButton#action:focus { border-color: #73e3cc; }
QFrame#rule { background: #30363e; }
QPushButton { color: #e9eef3; border: 1px solid transparent; padding: 6px; border-radius: 6px; }
QPushButton:hover { background: #29313b; }
QPushButton:checked { background: #203d3e; color: #73e3cc; }
QPushButton:focus { border-color: #73e3cc; }
QPushButton:disabled { color: #798492; }
QPushButton#action { background: #22272f; border-color: #30363e; padding: 6px 12px; }
QPushButton#action:hover { background: #29313b; border-color: #465362; }
QPushButton#action:focus { border-color: #73e3cc; }
QPushButton#disclosure { text-align: left; padding: 6px 0; color: #a2aebb; }
QPushButton#disclosure:hover { background: transparent; color: #e9eef3; }
QPushButton#disclosure:checked { background: transparent; color: #e9eef3; }
QPushButton#export:enabled { background: #73e3cc; color: #101c1b; font-weight: bold; }
QPushButton#export:hover:enabled { background: #93efdd; }
QMenuBar { background: transparent; }
QMenuBar::item { padding: 6px 10px; border-radius: 6px; }
QMenuBar::item:selected, QMenuBar::item:pressed { background: #29313b; }
QMenu::item:disabled { color: #798492; }
QPushButton#window, QPushButton#window-close { border: none; border-radius: 0; padding: 0; }
QPushButton#window-close:hover { background: #c42b1c; }
QMenu, QComboBox QAbstractItemView, QListView { background: #22272F; selection-background-color: #31534f; }
QListView { border: 1px solid #30363e; }
QListView::item { padding: 4px; }
QMenu::item { padding: 9px 16px; }
QMenu::item:selected { background: #31534f; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator, QTreeWidget::indicator { width: 16px; height: 16px; border: 1px solid #627589; border-radius: 4px; }
QCheckBox::indicator:checked, QTreeWidget::indicator:checked { background: #73e3cc; border-color: #73e3cc; image: url("CHECK"); }
QCheckBox::indicator:hover { border-color: #73e3cc; }
QTreeWidget { outline: none; }
QPushButton#segment { background: #22272f; border: 1px solid #30363e; padding: 6px 14px; color: #a2aebb; }
QPushButton#segment:hover { color: #e9eef3; border-color: #465362; }
QPushButton#segment:checked { background: #203d3e; color: #73e3cc; border-color: #73e3cc; }
QHeaderView { background: #191d23; }
QHeaderView::section { background: #191d23; color: #a2aebb; border: none; border-bottom: 1px solid #30363e; padding: 6px; }
QTreeWidget::item { padding: 5px 2px; }
QDialog QTreeWidget::item:selected { background: #203d3e; color: #73e3cc; }
QDialog QTreeWidget::branch:selected { background: #203d3e; }
#images { background: #191d23; border-right: 1px solid #30363e; }
#images QTreeWidget { background: #14171c; border: none; padding: 0; }
#images QTreeWidget::item { padding: 7px 2px; border-bottom: 1px solid #262c34; }
#images QTreeWidget::item:selected { background: #29413f; }
QPushButton#close { padding: 0; color: #798492; font-size: 18px; }
QPushButton#close:hover { background: #3a434e; color: #e9eef3; }
QLineEdit:focus, QComboBox:focus { border-color: #73e3cc; }
QDoubleSpinBox:disabled { color: #798492; }
QTreeWidget, QTextBrowser, QPlainTextEdit, QLineEdit, QComboBox, QDoubleSpinBox, QSpinBox { background: #101317; padding: 4px 6px; border: 1px solid #30363e; border-radius: 5px; }
QComboBox::drop-down { subcontrol-origin: padding; subcontrol-position: center right; width: 26px; border: none; }
QComboBox::down-arrow { image: url("CHEVRON"); width: 12px; height: 12px; }
QComboBox QLineEdit { background: transparent; border: none; padding: 0; }
QDoubleSpinBox:focus, QSpinBox:focus { border-color: #73e3cc; }
QToolTip { color: #e9eef3; background: #22272f; border: 1px solid #30363e; }
"""

# Applied locally to the Windows header. Leave the canvas and inspectors at
# full contrast when the user switches to another image or a dialog.
INACTIVE_HEADER = """
QFrame#header:!active { background: #16191e; }
QLabel#muted:!active { color: #798492; }
"""
INACTIVE_MENU = "QMenuBar { color: #a2aebb; }"

_percent = 100  # Text size. Sizes in this package are given for 100%.


def px(size: int) -> int:
    """Scale a dimension with the text."""
    return max(1, round(size * _percent / 100))


def stylesheet() -> str:
    """The style at the current text size. Hairlines of 1 or 2 px stay sharp."""
    scaled = re.sub(r"\b(\d+)px", lambda m: m[0] if int(m[1]) <= 2 else f"{px(int(m[1]))}px", STYLE)
    for name in ("check", "chevron"):
        scaled = scaled.replace(f'"{name.upper()}"', f'"{(ASSETS / "icons" / f"{name}.svg").as_posix()}"')
    return scaled


def fix(widget, width=0, height=0, icon=0):
    """Fix dimensions that follow the text size. Zero leaves one free."""
    widget.setProperty("fixed", (width, height, icon))
    _fit(widget)


def _fit(widget):
    width, height, glyph = widget.property("fixed")
    if width:
        widget.setFixedWidth(px(width))
    if height:
        widget.setFixedHeight(px(height))
    if glyph:
        widget.setIconSize(QSize(px(glyph), px(glyph)))


def drop_down(button, menu):
    """Open a menu below a button.

    QPushButton.setMenu would draw its own arrow. On Windows 11 Qt does that with a point
    size, which text sized in pixels does not have, and prints a warning.
    """
    button.menu_below = menu
    button.clicked.connect(lambda: menu.popup(button.mapToGlobal(QPoint(0, button.height()))))


def set_text_size(percent: int, window=None):
    """Rescale an open window. Without one, only set the size for new widgets."""
    global _percent
    _percent = percent
    if window:
        window.setStyleSheet(stylesheet())
        for widget in window.findChildren(QWidget):
            if widget.property("fixed"):
                _fit(widget)

_PATHS = {
    "open": "M3 7V19H19L22 10H8L5 19 M3 7V5H9L11 7H19V10",
    "profiles": "M4 6H20 M4 12H20 M4 18H20 M8 4V8 M15 10V14 M10 16V20",
    "minimize": "M6 12H18",
    "maximize": "M6 6H18V18H6Z",
    "restore": "M6 9H15V18H6Z M9 9V6H18V15H15",
    "close": "M6 6L18 18 M18 6L6 18",
    "pan": ("M7 12V6a1.5 1.5 0 0 1 3 0v4V3.5a1.5 1.5 0 0 1 3 0V10 5"
            "a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v6q0 4-3 7H9"
            "l-6-8q-1-2 1-2l3 3Z"),
    "zoom": "M16 10a6.5 6.5 0 1 1-13 0a6.5 6.5 0 1 1 13 0 M14 15L21 22 M7 10H12 M9.5 7.5V12.5",
    "reference": ("M2 15L15 2L20 7L7 20Z M6 11L8 13 M9 8L12 11 M12 5L14 7 "
                  "M21 17a4 4 0 1 1-8 0a4 4 0 1 1 8 0 M17 12V14 M17 20V22 M12 17H14 M20 17H22"),
    "bar": "M2 8V16 M22 8V16 M2 12H22 M7 9V12 M12 7V12 M17 9V12",
    "queue": "M3 4H21V20H3Z M10 4V20 M3 10H10 M3 15H10",
    "info": "M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0 M12 11V16.5 M12 7.5V7.6",
    "calibrate": "M18.5 12a6.5 6.5 0 1 1-13 0a6.5 6.5 0 1 1 13 0 M12 2V8 M12 16V22 M2 12H8 M16 12H22",
    # Scale bar anchors: an image frame with a short bar in one corner.
    "top-left": "M3 5H21V19H3Z M6 8.5H11",
    "top-right": "M3 5H21V19H3Z M13 8.5H18",
    "bottom-left": "M3 5H21V19H3Z M6 15.5H11",
    "bottom-right": "M3 5H21V19H3Z M13 15.5H18",
}


def icon(name: str, normal: str = "#a2aebb") -> QIcon:
    result = QIcon()
    for state, color in [(QIcon.Off, normal), (QIcon.On, "#73e3cc")]:
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.7" '
               'stroke-linecap="round" stroke-linejoin="round"/></svg>')
        pixmap = QPixmap(72, 72)
        pixmap.fill(Qt.transparent)
        with QPainter(pixmap) as painter:
            QSvgRenderer(svg.encode()).render(painter)
        result.addPixmap(pixmap, QIcon.Normal, state)
    return result


class ChoiceList(QTreeWidget):
    """Rows to tick by mouse or keyboard. The current row is marked while the list has the focus."""

    def __init__(self, titles):
        super().__init__()
        self.setHeaderLabels(titles)
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.NoSelection)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Space and self.currentItem():
            self.setCurrentItem(self.currentItem(), 0)  # A click may have left another column current
        super().keyPressEvent(event)

    def drawRow(self, painter, option, index):
        # Selection would replace the amber text, so only the background changes.
        if self.hasFocus() and index.siblingAtColumn(0) == self.currentIndex().siblingAtColumn(0):
            painter.fillRect(option.rect, QColor("#29313b"))
        super().drawRow(painter, option, index)

    def currentChanged(self, current, previous):
        super().currentChanged(current, previous)
        self.viewport().update()  # Qt repaints only the cell, not the whole row


class RailButton(QToolButton):
    """An icon above its name. An amber dot says that something needs attention."""

    def __init__(self, text, tip, symbol):
        super().__init__()
        self.setText(text)
        self.tip = tip
        self.setIcon(icon(symbol))
        self.setToolButtonStyle(Qt.ToolButtonTextUnderIcon)
        self.setCheckable(True)
        fix(self, 72, 62, icon=24)
        self.alert = ""
        self.mark("")

    def mark(self, alert):
        """Show the dot with its reason, or clear it with an empty text."""
        self.alert = alert
        self.setToolTip(f"{self.tip}\n{alert}" if alert else self.tip)
        self.setAccessibleName(f"{self.text()}. {alert or self.tip}")
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.alert:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.Antialiasing)
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor("#f1be75"))
                size = px(9)
                painter.drawEllipse(self.width() - size - px(9), px(7), size, size)
