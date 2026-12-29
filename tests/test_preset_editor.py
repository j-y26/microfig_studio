"""Edit a saved scale bar preset without changing the open image."""

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QMessageBox
from test_matching import write_tag

from microfig_studio.profiles import Preset, Settings, load
from microfig_studio.rendering import Style
from microfig_studio.ui import library as module
from microfig_studio.ui.library import LibraryDialog, RecordDialog
from microfig_studio.ui.preset_editor import PresetDialog


@pytest.fixture
def look(window):
    preset = Preset("Look", Style(thickness=1.123456789), 20)
    window.settings = Settings().put(preset)
    return preset


def test_edit_everything(window, look, paths):
    write_tag(paths[0], 0.2)
    assert window.open_path(paths[0])
    window.calibration.x.setText("0.2")
    before = window.editor.style_settings(), window.editor.length.text()
    dialog = PresetDialog(window, look)
    editor = dialog.editor
    assert editor.annotation and editor.length.text() == "20" and not editor.message.isVisibleTo(dialog)
    dialog.name.setText("Black")
    editor.length.setText("5")
    editor.color.choose((0, 0, 0, 255))
    editor.sizes["thickness"].setValue(3)
    dialog.store()
    preset, = load(window.settings_path)[0].presets
    assert (preset.name, preset.length, preset.style.color, preset.style.thickness) == ("Black", 5, (0, 0, 0, 255), 3)
    assert preset.profile_id == look.profile_id
    assert (window.editor.style_settings(), window.editor.length.text()) == before


def test_untouched_values_stay_exact(window, look):
    dialog = PresetDialog(window, look)
    dialog.name.setText("Renamed")
    dialog.store()
    assert window.settings.presets == (replace(look, name="Renamed"),)


@pytest.mark.parametrize("length,unit", [("", "µm"), ("0.001", "nm"), ("50000", "nm"), ("3", "cm")])
def test_preview_fits_any_length(window, look, length, unit):
    dialog = PresetDialog(window, look)
    dialog.editor.units.setCurrentText(unit)
    dialog.editor.length.setText(length)
    assert dialog.editor.annotation.geometry.width_px == pytest.approx(2048 / 5, abs=1)


def test_mistakes_are_not_saved(window, look, monkeypatch):
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    dialog = PresetDialog(window, look)
    dialog.editor.length.setText("abc")
    assert dialog.editor.annotation is None and dialog.editor.message.isVisibleTo(dialog)
    dialog.store()
    dialog.editor.length.setText("5")
    dialog.name.setText(" ")
    dialog.store()
    dialog.name.setText("Look")
    dialog.editor.sizes["thickness"].setValue(0)
    dialog.store()
    assert len(warnings) == 3 and window.settings.presets == (look,)


def test_manager_opens_the_editor(window, look, monkeypatch):
    class Edit(PresetDialog):
        def exec(self):
            self.editor.corner.set_index(0)
            self.store()
            return self.result()

    monkeypatch.setattr(module, "PresetDialog", Edit)
    browser = LibraryDialog(window, False)
    browser.edit()
    assert browser.values["Position"].text() == "Top left" and browser.item == window.settings.presets[0]
    browser.duplicate()
    assert [p.name for p in window.settings.presets] == ["Look", "Look copy"] and browser.item.name == "Look copy"


def test_new_preset_only_asks_for_a_name(window):
    dialog = RecordDialog(window, False)
    assert dialog.current.parent() is None and not dialog.fields
    dialog.name.setText("New")
    dialog.store()
    assert [p.name for p in window.settings.presets] == ["New"]


def test_partial_edit_preserves_other_dimensions(window, look):
    dialog = PresetDialog(window, look)
    assert dialog.editor.sizes["thickness"].value() != look.style.thickness
    dialog.editor.sizes["margin_x"].setValue(3)
    dialog.store()
    assert window.settings.presets == (replace(look, style=replace(look.style, margin_x=3)),)


@pytest.mark.parametrize("length", ["", "25000"])
def test_copy_image_keeps_name_and_identity(window, look, paths, length):
    assert not PresetDialog(window, look).copy_button.isEnabled()
    write_tag(paths[0], 0.2)
    assert window.open_path(paths[0])
    window.editor.units.setCurrentText("nm")
    window.editor.length.setText(length)
    window.editor.sizes["thickness"].setValue(2)
    before = window.workspace.current.edits
    dialog = PresetDialog(window, look)
    dialog.name.setText("Copied")
    dialog.copy_button.click()
    assert dialog.editor.annotation and dialog.editor.length.text() == length
    assert window.settings.presets == (look,)
    dialog.store()
    assert window.settings.presets == (replace(look, name="Copied", style=before.style,
                                               length=float(length) if length else None, unit="nm"),)
    assert window.workspace.current.edits == before
