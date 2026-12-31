"""Everyday choices work without a mouse."""

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from microfig_studio.ui.apply import ApplyDialog
from microfig_studio.ui.export import ExportDialog


@pytest.fixture
def three(window, tmp_path):
    """Calibrated images. The second has another pixel size, so replacing it is an amber row."""
    files = [tmp_path / f"{name}.tif" for name in "abc"]
    for path in files:
        tif.imwrite(path, np.zeros((128, 256), "u1"), metadata=None)
    w = window.workspace
    assert w.open(files)
    for entry, size in zip(w.entries, ("0.5", "0.25", "0.5")):
        w.select(entry)
        window.calibration.x.setText(size)
        window.calibration.apply_button.click()
    w.select(w.entries[0])
    window.editor.length.setText("20")
    return w


def shown(widget, qt):
    widget.show()
    widget.activateWindow()
    qt.processEvents()
    return widget


def press(*keys):
    """Send keys to the control that has the focus."""
    for key in keys:
        QTest.keyClick(QApplication.focusWidget(), key)


def tab_to(widget):
    for _ in range(20):
        if widget.hasFocus():
            return
        press(Qt.Key_Tab)
    pytest.fail("Tab never gets there.")


def ticks(rows):
    return [rows.topLevelItem(i).checkState(0) == Qt.Checked for i in range(rows.topLevelItemCount())]


def colors(rows, index, column=1):
    box = rows.visualItemRect(rows.topLevelItem(index))
    box.setLeft(rows.header().sectionViewportPosition(column))
    box.setWidth(rows.header().sectionSize(column))
    picture = rows.viewport().grab(box).toImage()
    return {picture.pixelColor(x, y).name() for x in range(picture.width()) for y in range(picture.height())}


def test_apply_rows(window, three, qt):
    dialog = shown(ApplyDialog(three, three.current, three.entries[1:]), qt)
    dialog.size.click()
    assert ticks(dialog.rows) == [False, True]
    tab_to(dialog.rows)
    press(Qt.Key_Space, Qt.Key_Down, Qt.Key_Space)
    assert ticks(dialog.rows) == [True, False]
    assert dialog.go.text() == "Apply to 1 image"
    press(Qt.Key_Return)
    assert three.entries[1].edits.length == "20" and three.entries[1].spacing.x == 0.5
    assert three.entries[2].edits.length != "20"


def test_export_rows(window, three, qt):
    dialog = ExportDialog(three)
    dialog.scope.setCurrentIndex(dialog.scope.count() - 1)
    shown(dialog, qt)
    tab_to(dialog.rows)
    press(Qt.Key_Down, Qt.Key_Space)
    assert ticks(dialog.rows) == [True, False, True]
    # Space also works after a click on another column of the row.
    QTest.mouseClick(dialog.rows.viewport(), Qt.LeftButton,
                     pos=dialog.rows.visualRect(dialog.rows.model().index(1, 2)).center())
    press(Qt.Key_Space)
    assert ticks(dialog.rows) == [True, True, True]


def test_current_row_is_marked_and_amber_stays(window, three, qt):
    dialog = shown(ApplyDialog(three, three.current, three.entries[1:]), qt)
    dialog.size.click()
    qt.processEvents()
    mark = "#29313b"
    assert mark not in colors(dialog.rows, 0)
    tab_to(dialog.rows)
    qt.processEvents()
    for column in (0, 1):
        assert {mark, "#f1be75"} <= colors(dialog.rows, 0, column)
    assert mark not in colors(dialog.rows, 1)
    press(Qt.Key_Down)
    qt.processEvents()
    assert mark not in colors(dialog.rows, 0) and mark in colors(dialog.rows, 1)


def test_delete_closes_the_selected_images(window, three, qt, monkeypatch):
    a, b, c = three.entries
    shown(window, qt)
    replies, asked = ["cancel"], []
    monkeypatch.setattr(type(three), "ask_unexported",
                        lambda self, changed: (asked.append(list(changed)), replies.pop() if replies else "discard")[1])
    # The canvas and the fields keep their own Delete key.
    window.viewer.setFocus()
    press(Qt.Key_Delete)
    assert three.entries == [a, b, c] and not asked
    three.rows.setFocus()
    QTest.keyClick(three.rows, Qt.Key_Down, Qt.ShiftModifier)
    assert three.selected() == [a, b]
    press(Qt.Key_Delete)
    assert three.entries == [a, b, c] and asked == [[a, b]]
    press(Qt.Key_Delete)
    assert three.entries == [c] and three.current is c and three.rows.hasFocus()


def test_from_canvas_to_export(window, qt, tmp_path, monkeypatch):
    path = tmp_path / "a.tif"
    tif.imwrite(path, np.zeros((128, 256), "u1"), metadata=None)
    assert window.open_path(path)
    shown(window, qt)
    window.viewer.setFocus()
    press(Qt.Key_B)
    assert window.editor.length.hasFocus()
    press(Qt.Key_Backtab, Qt.Key_Backtab)  # The button is above the length
    assert window.editor.calibrate.hasFocus()
    press(Qt.Key_Space)
    assert window.calibration.x.hasFocus()
    QTest.keyClicks(window.calibration.x, "0.5")
    tab_to(window.calibration.apply_button)
    press(Qt.Key_Space)
    tab_to(window.calibration.next_button)
    press(Qt.Key_Space)
    assert window.editor.length.hasFocus()
    QTest.keyClicks(window.editor.length, "20")
    press(Qt.Key_Escape)
    assert window.viewer.hasFocus() and window.workspace.current.ready
    exported = []
    monkeypatch.setattr(ExportDialog, "exec", lambda dialog: exported.append(dialog.ready()))
    QTest.keyClick(window.viewer, Qt.Key_E, Qt.ControlModifier)
    assert len(exported[0]) == 1


def test_escape_leaves_the_tool_first(window, three, qt):
    shown(window, qt)
    window.viewer.setFocus()
    press(Qt.Key_C)
    assert window.reference_tool.isChecked()
    window.reference.distance.setFocus()
    press(Qt.Key_Escape)
    assert not window.reference_tool.isChecked()
    three.rows.setFocus()
    press(Qt.Key_Escape)
    assert window.viewer.hasFocus()


def test_escape_closes_only_an_open_list(window, three, qt):
    shown(window, qt)
    window.edit_bar()
    window.editor.units.setFocus()
    window.editor.units.showPopup()
    QTest.qWait(300)  # Windows animates it
    assert window.editor.units.view().isVisible()
    QTest.keyClick(window.editor.units.view(), Qt.Key_Escape)
    QTest.qWait(300)
    assert not window.editor.units.view().isVisible() and window.editor.units.hasFocus()


def test_editing_keeps_canvas_keys_and_delete_in_the_field(window, three, qt):
    shown(window, qt)
    window.edit_bar()
    field = window.editor.length
    field.selectAll()
    QTest.keyClicks(field, "hzbci")
    assert field.text() == "hzbci" and field.hasFocus()
    assert window.pan.isChecked() and window.inspector.isVisible()
    field.selectAll()
    press(Qt.Key_Delete, Qt.Key_Tab)
    assert not field.text() and len(three.entries) == 3
    assert not field.hasFocus() and not window.focus_mode


def test_menu_navigation_does_not_cancel_reference(window, three, qt):
    if window.menu_bar.isNativeMenuBar():
        pytest.skip("The system owns this menu bar")
    shown(window, qt)
    window.viewer.setFocus()
    press(Qt.Key_C)
    QTest.keyClick(qt.focusWidget(), Qt.Key_F, Qt.AltModifier)
    qt.processEvents()
    assert qt.activePopupWidget() is window.menus["File"]
    QTest.keyClick(window.menus["File"], Qt.Key_Right)
    qt.processEvents()
    assert qt.activePopupWidget() is window.menus["Edit"]
    QTest.keyClick(window.menus["Edit"], Qt.Key_Escape)
    qt.processEvents()
    assert not qt.activePopupWidget() and window.reference_tool.isChecked()


def sides(window):
    return window.workspace.isVisible(), window.inspector.isVisible()


def overlap(window):
    return window.inspector.isVisible() and window.inspector.geometry().right() >= window.rail.x()


def small_screen(window, width, qt):
    """The minimum size of the window never exceeds the screen, so a small one allows less."""
    window.setMinimumWidth(0)
    window.resize(width, 800)
    qt.processEvents()


def test_narrow_window_shows_one_side(window, three, qt):
    shown(window, qt)
    wide, narrow = 1280, 900

    def resize(width):
        small_screen(window, width, qt)

    window.resize(window.minimumSize())
    qt.processEvents()
    assert window.width() < 1000 or sides(window) == (True, True)  # Fits at the smallest size of a large screen
    resize(wide)
    assert sides(window) == (True, True)
    resize(narrow)
    assert sides(window) == (False, True) and not window.list_tool.isChecked() and not overlap(window)
    window.list_tool.click()
    qt.processEvents()
    assert sides(window) == (True, False) and not any(tab.isChecked() for tab in window.panels)
    window.bar_tab.click()
    assert sides(window) == (False, True) and window.bar_tab.isChecked()
    # Focus mode returns to the same view, and room for both brings the hidden one back.
    window.toggle_focus()
    window.toggle_focus()
    assert sides(window) == (False, True)
    resize(wide)
    assert sides(window) == (True, True)
    # An area hidden by hand stays hidden.
    window.list_tool.click()
    resize(narrow)
    resize(wide)
    assert sides(window) == (False, True)


def test_list_leaves_the_reference_tool_when_narrow(window, three, qt):
    shown(window, qt)
    small_screen(window, 900, qt)
    window.reference_tool.click()
    assert sides(window) == (False, True)
    window.list_tool.click()
    assert sides(window) == (True, False) and not window.reference_tool.isChecked()


def test_large_text_keeps_the_panel_uncovered(window, three, qt):
    shown(window, qt)
    window.change_text_size(150)
    for width in (1000, 1100, 1280, 1388, 1400):
        small_screen(window, width, qt)
        assert not overlap(window) and window.viewer.width() >= 240
    small_screen(window, 1280, qt)
    assert sides(window) == (False, True)
    window.change_text_size(100)
    qt.processEvents()
    assert sides(window) == (True, True)
