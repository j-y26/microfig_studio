"""The top row holds the menus, quick access and, on Windows, the window buttons."""

import sys

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QMessageBox, QWidget
from shiboken6 import ownedByPython

from microfig_studio import COPYRIGHT, app_version
from microfig_studio.ui import theme
from microfig_studio.ui.title_bar import MenuBar
from microfig_studio.ui.workspace import Workspace

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Other systems keep their own title bar")


@pytest.fixture(autouse=True)
def normal_size():
    yield
    theme.set_text_size(100)


@pytest.fixture
def images(tmp_path):
    files = [tmp_path / "a.tif", tmp_path / "b.tif"]
    for file in files:
        tif.imwrite(file, np.zeros((256, 512), "u1"), metadata=None)
    return files


def entries(window, name):
    menu = window.menus[name]
    menu.aboutToShow.emit()  # States are refreshed when a menu opens
    return {a.text().split("\t")[0]: a for a in menu.actions() if not a.isSeparator()}


def test_menu_entries(window):
    assert {name: list(entries(window, name)) for name in window.menus} == {
        "File": ["Open images…", "Open folder…", "Export…", "Close image", "Close all", "Exit"],
        "Edit": ["Apply settings to all…", "Reset settings", "Microscope profiles…", "Scale bar presets…"],
        "View": ["Zoom in", "Zoom out", "Fit image", "Actual pixels", "Image list", "Side panel", "Focus mode",
                 "Text size"],
        "Help": ["Tutorial", "Report an issue", "Check for updates", "License", "About MicroFig Studio"]}
    assert [a.isEnabled() for a in entries(window, "Help").values()] == [False] * 4 + [True]


def test_entries_follow_the_image(window, images):
    def enabled():
        found = {**entries(window, "File"), **entries(window, "Edit"), **entries(window, "View")}
        names = ("Export…", "Close image", "Close all", "Reset settings", "Zoom in", "Zoom out", "Fit image",
                 "Actual pixels", "Apply settings to all…")
        return [found[name].isEnabled() for name in names]
    assert enabled() == [False] * 9
    window.workspace.open(images[:1])
    assert enabled() == [False] + [True] * 7 + [False]
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    window.editor.length.setText("50")
    assert enabled() == [True] * 8 + [False]
    window.workspace.open(images[1:])
    assert enabled()[-1]
    window.close_all()
    assert enabled() == [False] * 9


def test_entries_act(window, images):
    window.workspace.open(images)
    entries(window, "View")["Actual pixels"].trigger()
    assert window.percent.text() == "100%"
    window.calibration.x.setText("0.5")
    assert window.workspace.current.changed
    entries(window, "Edit")["Reset settings"].trigger()
    assert not window.workspace.current.changed and not window.calibration.x.text()
    entries(window, "File")["Close image"].trigger()
    assert len(window.workspace.entries) == 1


def test_reset_without_a_selection(window, images):
    window.workspace.open(images)
    window.calibration.x.setText("0.5")
    window.workspace.rows.clearSelection()
    entries(window, "Edit")["Reset settings"].trigger()
    assert not window.workspace.current.changed


def test_new_keys(window, qt, images, monkeypatch):
    calls = []
    monkeypatch.setattr("microfig_studio.ui.main_window.ExportDialog.exec", lambda self: calls.append("export"))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: calls.append("folder"))
    window.activateWindow()
    window.workspace.open(images[:1])
    QTest.keyClick(window.viewer, Qt.Key_E, Qt.ControlModifier)
    assert not calls  # Not ready to export
    window.calibration.x.setText("0.5")
    window.calibration.apply_button.click()
    window.editor.length.setText("50")
    QTest.keyClick(window.viewer, Qt.Key_E, Qt.ControlModifier)
    QTest.keyClick(window.viewer, Qt.Key_O, Qt.ControlModifier | Qt.ShiftModifier)
    assert calls == ["export", "folder"]


def test_alt_stays_with_the_canvas(window, qt, images):
    """Alt-click zooms out. Holding Alt must not hand the keyboard to the menus."""
    window.activateWindow()
    window.workspace.open(images[:1])
    window.viewer.setFocus()
    for _ in range(2):  # A held key repeats
        QTest.keyPress(window.viewer, Qt.Key_Alt, Qt.AltModifier)
    QTest.keyRelease(window.viewer, Qt.Key_Alt)
    qt.processEvents()
    assert qt.focusWidget() is window.viewer


def test_menu_style_is_freed_with_the_menus(window):
    """If Python owned the style, it could free it before the window and crash at exit."""
    menus = window.findChild(MenuBar)
    assert menus.quiet.parent() is menus and not ownedByPython(menus.quiet)


def test_menus_have_letters(window):
    assert [m.title() for m in window.menus.values()] == ["&File", "&Edit", "&View", "&Help"]


def test_menu_clicks_and_keys(window, qt):
    """Exercise the popup itself. Triggering an action bypasses the menu entirely."""
    bar = window.menu_bar
    if bar.isNativeMenuBar():
        pytest.skip("The system owns this menu bar")
    window.activateWindow()
    window.viewer.setFocus()
    qt.processEvents()
    for name, menu in window.menus.items():
        spot = bar.actionGeometry(menu.menuAction()).center()
        for _ in range(2):
            QTest.mouseClick(bar, Qt.LeftButton, pos=spot)
            qt.processEvents()
            assert qt.activePopupWidget() is menu
            QTest.keyClick(menu, Qt.Key_Escape)
            assert not menu.isVisible()
        QTest.keyClick(window.viewer, getattr(Qt, "Key_" + name[0]), Qt.AltModifier)
        qt.processEvents()
        assert qt.activePopupWidget() is menu
        QTest.keyClick(menu, Qt.Key_Escape)


def test_name_shows_unexported_changes(window, images):
    window.workspace.open(images[:1])
    assert window.filename.text() == "a.tif"
    window.calibration.x.setText("0.5")
    assert window.filename.text() == "a.tif •"


def test_open_folder(window, tmp_path, monkeypatch):
    folder, empty = tmp_path / "folder", tmp_path / "empty"
    (folder / "sub").mkdir(parents=True)
    empty.mkdir()
    for name in ("b.tif", "a.TIF", "sub/c.tif"):
        tif.imwrite(folder / name, np.zeros((64, 64), "u1"), metadata=None)
    (folder / "notes.txt").write_text("text")
    (folder / "._b.tif").write_text("macOS keeps file details here")
    chosen = iter([str(empty), "", str(folder)])
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: next(chosen))
    window.choose_folder()
    assert not window.workspace.entries and window.status.toolTip() == "No TIFF images in this folder"
    window.choose_folder()
    assert not window.workspace.entries
    window.choose_folder()
    assert sorted(e.info.path.name for e in window.workspace.entries) == ["a.TIF", "b.tif"]
    assert window.workspace.current.info.path.name == "a.TIF"


def test_about(window, monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "exec", lambda self: shown.append(self.text() + self.informativeText()))
    entries(window, "Help")["About MicroFig Studio"].trigger()
    assert app_version() in shown[0] and COPYRIGHT in shown[0]


@pytest.mark.parametrize("percent", [100, 150])
def test_row_fits(window, qt, images, percent):
    window.workspace.open(images)
    window.text_sizes[percent].trigger()
    # The smallest window on a screen that has room for it.
    window.resize(theme.px(54 + 280 + 344 + 88) + 240, 800)
    for _ in range(5):
        qt.processEvents()
    right = 0
    for part in (window.menu_bar, window.open_button, window.profiles_button, window.filename, window.export_button,
                 *window.header.buttons):
        left = part.mapTo(window, QPoint(0, 0)).x()
        assert left >= right and part.height() <= window.header.height()
        right = left + part.width()
        if part is not window.filename:
            assert part.width() >= part.minimumSizeHint().width()
    assert right <= window.width() and window.filename.width() >= theme.px(60)
    # The last menu is on the bar, not behind an overflow arrow.
    last = window.menu_bar.actionGeometry(window.menus["Help"].menuAction())
    assert last.right() <= window.menu_bar.width()


def test_focus_mode_keeps_window_buttons(window):
    window.toggle_focus()
    assert not window.menu_bar.isVisible() and not window.export_button.isVisible()
    assert window.header.isVisible() == (sys.platform == "win32")
    assert all(b.isVisible() for b in window.header.buttons)
    window.toggle_focus()
    assert window.menu_bar.isVisible() and window.export_button.isVisible()


@windows_only
def test_window_buttons(window, qt):
    minimize, maximize, close = window.header.buttons
    maximize.click()
    qt.processEvents()
    assert window.isMaximized()
    maximize.click()
    qt.processEvents()
    assert not window.isMaximized()
    minimize.click()
    qt.processEvents()
    assert window.isMinimized()
    window.showNormal()
    close.click()
    assert not window.isVisible()


@windows_only
def test_close_button_asks(window, images, monkeypatch):
    window.workspace.open(images[:1])
    window.calibration.x.setText("0.5")
    monkeypatch.setattr(Workspace, "ask_unexported", lambda *_: "cancel")
    window.header.buttons[2].click()
    assert window.isVisible()
    monkeypatch.setattr(Workspace, "ask_unexported", lambda *_: "discard")
    window.header.buttons[2].click()
    assert not window.isVisible()


def screen_point(window, widget, point):
    """Pack real desktop coordinates for a Windows mouse message, including negative origins."""
    from ctypes import byref, windll, wintypes
    local = widget.mapTo(window, point) * window.devicePixelRatio()
    pos = wintypes.POINT(local.x(), local.y())
    assert windll.user32.ClientToScreen(wintypes.HWND(int(window.winId())), byref(pos))
    return (pos.y & 0xffff) << 16 | (pos.x & 0xffff)


@windows_only
@pytest.mark.parametrize("percent", [100, 150])
def test_native_hit_targets(window, qt, percent):
    from ctypes import windll, wintypes
    handle = wintypes.HWND(int(window.winId()))
    window.text_sizes[percent].trigger()
    bar = window.menu_bar

    def hit(widget, point=None):
        pos = screen_point(window, widget, widget.rect().center() if point is None else point)
        return windll.user32.SendMessageW(handle, 0x84, 0, wintypes.LPARAM(pos))  # WM_NCHITTEST

    for maximized in (False, True):
        if maximized:
            window.showMaximized()
        qt.processEvents()
        for action in bar.actions():
            assert hit(bar, bar.actionGeometry(action).center()) == 1  # HTCLIENT
        for button in (window.open_button, window.profiles_button, window.export_button, *window.header.buttons):
            assert hit(button) == 1
        assert hit(window.viewer) == 1
        assert hit(window.filename) == 2  # HTCAPTION enables native dragging
        assert hit(window.header, QPoint(100, 0)) == (2 if maximized else 12)  # HTTOP in restored mode
    window.toggle_focus()
    qt.processEvents()
    assert hit(window.header) == 2
    assert all(hit(button) == 1 for button in window.header.buttons)


@windows_only
def test_double_click_maximizes(window, qt):
    from ctypes import windll, wintypes
    handle = wintypes.HWND(int(window.winId()))
    for expected in (True, False):
        pos = screen_point(window, window.filename, window.filename.rect().center())
        # Send WM_NCLBUTTONDBLCLK to the caption without moving the user's pointer.
        windll.user32.SendMessageW(handle, 0xa3, 2, wintypes.LPARAM(pos))
        qt.processEvents()
        assert window.isMaximized() == expected


@windows_only
def test_activation_skips_native_frame_paint(window, monkeypatch):
    """Check the native response itself. A screenshot after the event loop misses a flash."""
    from ctypes import addressof, wintypes
    from unittest.mock import Mock
    from microfig_studio.ui import title_bar

    user32 = Mock()
    user32.IsIconic.return_value = False
    user32.DefWindowProcW.return_value = 1
    monkeypatch.setattr(title_bar, "user32", user32)
    msg = wintypes.MSG(hWnd=int(window.winId()), message=0x86)  # WM_NCACTIVATE
    for active in (0, 1):
        msg.wParam = active
        assert title_bar.frame_event(window, addressof(msg)) == 1
        handle, message, state, paint = user32.DefWindowProcW.call_args.args
        assert (handle.value, message, state.value, paint.value) == (msg.hWnd, 0x86, active, -1)

    user32.IsIconic.return_value = True
    assert title_bar.frame_event(window, addressof(msg)) is None
    assert user32.DefWindowProcW.call_count == 2


@windows_only
def test_inactive_header_keeps_image_contrast(window, qt, images):
    window.open_path(images[0])
    window.activateWindow()
    qt.processEvents()
    canvas = window.viewer.grab().toImage()
    menu_rect = window.menu_bar.geometry()

    def check(background, menu, filename):
        header = window.header.grab().toImage()
        assert header.pixelColor(header.width() // 2, 2).name() == background
        assert window.menu_bar.palette().color(window.menu_bar.foregroundRole()).name() == menu
        assert window.filename.palette().color(window.filename.foregroundRole()).name() == filename
        assert window.menu_bar.geometry() == menu_rect
        assert window.viewer.grab().toImage() == canvas

    check("#191d23", "#e9eef3", "#a2aebb")
    other = QWidget()
    other.show()
    other.activateWindow()
    qt.processEvents()
    check("#16191e", "#a2aebb", "#798492")
    other.close()
    window.activateWindow()
    qt.processEvents()
    check("#191d23", "#e9eef3", "#a2aebb")


@windows_only
def test_restored_frame_after_resize_and_restore(window, qt):
    """The top must reach the frame. The other edges include the inner border pixel."""
    from ctypes import byref, windll, wintypes
    from microfig_studio.ui.title_bar import resize_width
    handle = wintypes.HWND(int(window.winId()))
    for change in (lambda: window.resize(1120, 640), window.showNormal):
        change()
        qt.processEvents()
        frame, client, origin = wintypes.RECT(), wintypes.RECT(), wintypes.POINT()
        assert windll.user32.GetWindowRect(handle, byref(frame))
        assert windll.user32.GetClientRect(handle, byref(client))
        assert windll.user32.ClientToScreen(handle, byref(origin))
        inset = resize_width(handle) - 1
        assert origin.y == frame.top
        assert origin.x - frame.left == frame.right - origin.x - client.right == inset
        assert frame.bottom - origin.y - client.bottom == inset
        window.showMaximized()
        qt.processEvents()


@windows_only
@pytest.mark.parametrize("maximized", [False, True])
def test_nothing_is_cut_off_at_the_right(window, qt, maximized):
    """Qt takes the window for a few pixels wider than Windows draws it."""
    from ctypes import byref, windll, wintypes
    window.showMaximized() if maximized else window.resize(1100, 700)
    for _ in range(10):
        qt.processEvents()
    drawn = wintypes.RECT()
    windll.user32.GetClientRect(wintypes.HWND(int(window.winId())), byref(drawn))
    for part in (window.header.buttons[2], window.rail):
        right = part.mapTo(window, QPoint(part.width(), 0)).x() * window.devicePixelRatio()
        assert right == pytest.approx(drawn.right, abs=2)


@windows_only
def test_system_can_minimize_and_maximize(window, qt):
    """The taskbar and the Windows key need the real window styles, not only our buttons."""
    import ctypes
    style = ctypes.windll.user32.GetWindowLongW(int(window.winId()), -16)
    assert style & 0x20000 and style & 0x10000 and style & 0x80000  # The last one is the Alt+Space menu
