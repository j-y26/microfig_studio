"""Dark workspace palette and small, resolution-independent tool icons."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

STYLE = """
QWidget { color: #e9eef3; font-size: 14px; }
QMainWindow, QMessageBox { background: #14171c; }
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
QLabel#heading { font-size: 16px; font-weight: bold; }
QLabel#muted { color: #a2aebb; }
#footer QLabel, #footer QPushButton { font-size: 13px; }
QLabel#warning { color: #f1be75; }
QLabel#tab { color: #73e3cc; font-weight: bold; border-bottom: 2px solid #73e3cc; }
QFrame#rule { background: #30363e; }
QPushButton { color: #e9eef3; border: 1px solid transparent; padding: 6px; border-radius: 6px; }
QPushButton:hover { background: #29313b; }
QPushButton:checked { background: #203d3e; color: #73e3cc; }
QPushButton:focus { border-color: #73e3cc; }
QPushButton:disabled { color: #798492; }
QSpinBox { background: #101317; padding: 4px; border: 1px solid #30363e; }
QToolTip { color: #e9eef3; background: #22272f; border: 1px solid #30363e; }
"""

_PATHS = {
    "brand": "M2 8V2H8 M16 2H22V8 M22 16V22H16 M8 22H2V16 M7 17H17",
    "pan": ("M7 12V6a1.5 1.5 0 0 1 3 0v4V3.5a1.5 1.5 0 0 1 3 0V10 5"
            "a1.5 1.5 0 0 1 3 0v6-3a1.5 1.5 0 0 1 3 0v6q0 4-3 7H9"
            "l-6-8q-1-2 1-2l3 3Z"),
    "zoom": "M16 10a6.5 6.5 0 1 1-13 0a6.5 6.5 0 1 1 13 0 M14 15L21 22 M7 10H12 M9.5 7.5V12.5",
    "panel": "M2 4H22V20H2Z M15 4V20",
}


def icon(name: str) -> QIcon:
    result = QIcon()
    for state, color in [(QIcon.Off, "#a2aebb"), (QIcon.On, "#73e3cc")]:
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.7" '
               'stroke-linecap="round" stroke-linejoin="round"/></svg>')
        pixmap = QPixmap(72, 72)
        pixmap.fill(Qt.transparent)
        with QPainter(pixmap) as painter:
            QSvgRenderer(svg.encode()).render(painter)
        result.addPixmap(pixmap, QIcon.Normal, state)
    return result
