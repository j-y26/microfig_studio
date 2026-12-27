"""Bars look the same at any pixel count, with a named typeface and units from nm to cm."""

from dataclasses import asdict, replace
import json

import numpy as np
import pytest
import tifffile as tif

from microfig_studio import rendering
from microfig_studio.calibration import Calibration, Candidate, Spacing, convert_length
from microfig_studio.image_io import load_image
from microfig_studio.naming import output_name
from microfig_studio.profiles import Preset, Settings, decode, encode
from microfig_studio.rendering import CORNERS, LENGTHS, Style, font_for, render
from microfig_studio.ui import editor as editor_module
from test_matching import saved, write_tag


def blank(path, width, height=None):
    tif.imwrite(path, np.zeros((height or width, width), "u1"), metadata=None)
    return path


def bar(path, width, length=50, unit="µm", field=500, height=None, **style):
    """A bar on an image of the same optical field at any pixel count."""
    info = load_image(blank(path / f"{width}x{height}.tif", width, height)).info
    return render(Calibration((Candidate(info, Spacing(field / width), "Test"),)), length, unit, Style(**style))


def ink(patch):
    rows = np.nonzero(patch.rgba[..., 3].any(axis=1))[0]
    return rows[0], rows[-1] + 1


# The same look at any pixel count

def test_default_look():
    style = Style()
    assert (style.sizing, style.thickness, style.font_size, style.label) == ("%", 1.5, 4.5, True)
    assert (style.gap, style.margin_y, style.bold, style.background) == (1, 2, True, None)
    assert (style.font_family, style.label_side) == ("Arial", "above")


def test_bar_is_equally_high_at_any_pixel_count(tmp_path):
    patches = {w: bar(tmp_path, w, label=False, thickness=1) for w in (512, 1024, 2048, 4096)}
    assert {w: p.rgba.shape[0] for w, p in patches.items()} == {512: 5, 1024: 10, 2048: 20, 4096: 41}
    for width, patch in patches.items():
        # Never further than half a source pixel from the exact share of the image.
        assert abs(patch.rgba.shape[0] - width / 100) <= 0.5
        assert abs(patch.rgba.shape[1] - width / 10) <= 0.5
        assert abs(width - patch.x - patch.rgba.shape[1] - width / 50) <= 0.5
    assert all(bar(tmp_path, 1024, height=h, label=False).rgba.shape[0] == 15 for h in (512, 2048))


def test_label_grows_with_the_image(qt, tmp_path):
    shares = [bar(tmp_path, w, label=True).rgba.shape[0] / w for w in (512, 1024, 2048)]
    assert max(shares) - min(shares) < 0.004


def test_one_profile_gives_one_bar_height(window, tmp_path):
    """The preset travels with the profile, whatever look was on screen before."""
    first = write_tag(tmp_path / "a1.tif", 0.5, size=512)
    preset = Preset("Bar", Style(label=False), 50)
    window.settings = Settings().put(preset).put(replace(saved(first), preset_id=preset.profile_id))
    files = [first.path, write_tag(tmp_path / "b2.tif", 0.5, size=512).path]
    assert window.workspace.open(files)
    window.editor.sizes["thickness"].setValue(4)
    assert window.workspace.open([write_tag(tmp_path / "c3.tif", 0.5, size=512).path])
    # The same field scanned with more pixels.
    assert window.workspace.open([write_tag(tmp_path / "d4.tif", 0.25, size=1024).path])
    profile = window.settings.profiles[0]
    window.use_profile(profile, profile.for_image(window.image.info, history="resize"))
    heights = {e.info.path.stem: e.patch.rgba.shape[0] for e in window.workspace.entries}
    assert heights["b2"] == heights["c3"] == 8 and heights["d4"] == 15


# Looks saved in points

def old_file(**style):
    look = {"corner": "bottom-right", "sizing": "pt", "panel_mm": 50, "thickness": 1, "margin_x": 3, "margin_y": 3,
            "color": [255, 255, 255, 255], "label": False, "font_size": 7, "font_family": "sans-serif", "bold": False,
            "gap": 1, "background": None, "padding": 2, **style}
    return json.dumps({"version": 1, "profiles": [], "archived": [], "appearance": look,
                       "presets": [{"name": "Old", "style": look, "length": 20, "unit": "µm", "profile_id": "p"}]})


@pytest.mark.parametrize("panel, points", [(50, 1), (85, 1.5), (30, 0.75)])
def test_pt_look_converts(window, tmp_path, panel, points):
    style = decode(old_file(panel_mm=panel, thickness=points, label=True).encode()).presets[0].style
    assert style.sizing == "%" and style.font_family == "Arial" and not hasattr(style, "panel_mm")
    for width in (512, 1024, 2304):
        scale = width * 25.4 / (72 * panel)
        for key, value in (("thickness", points), ("margin_x", 3), ("font_size", 7), ("gap", 1)):
            assert getattr(style, key) * width / 100 == pytest.approx(value * scale)
        assert bar(tmp_path, width, **{**asdict(style), "label": False}).rgba.shape[0] == int(points * scale + 0.5)
    # The controls hold enough decimals to draw the same bar.
    assert window.open_path(blank(tmp_path / "live.tif", 2048, 512))
    window.calibration.x.setText("0.25")
    window.editor.apply_style(style)
    shown = window.editor.style_settings()
    assert all(abs(getattr(shown, k) - getattr(style, k)) < 1e-4 for k in LENGTHS)


def test_untouched_old_look_becomes_the_new_default():
    settings = decode(old_file(corner="top-left").encode())
    assert settings.appearance == Style(corner="top-left")
    assert settings.presets[0].style.thickness == pytest.approx(0.70556, abs=1e-5)
    assert decode(old_file(thickness=2).encode()).appearance.thickness == pytest.approx(1.41111, abs=1e-5)
    assert decode(encode(settings)) == settings
    for bad in (dict(panel_mm=0), dict(panel_mm="50"), dict(panel_mm=None), dict(thickness="1")):
        with pytest.raises(ValueError):
            decode(old_file(**bad).encode())
    data = json.loads(encode(Settings()))
    data["appearance"]["label_side"] = "left"
    with pytest.raises(ValueError):
        decode(json.dumps(data).encode())


# Label and typeface

@pytest.mark.parametrize("corner", CORNERS)
def test_label_position(qt, tmp_path, corner):
    look = dict(label=True, corner=corner, sizing="px", thickness=6, font_size=40, gap=5, margin_x=9, margin_y=7)
    above, below = (bar(tmp_path, 512, label_side=side, **look) for side in ("above", "below"))
    assert above.region == below.region
    solid = lambda patch, rows: (patch.rgba[rows][..., 3] == 255).sum(axis=1).min() >= 51
    assert solid(above, slice(-6, None)) and solid(below, slice(0, 6))
    assert not below.rgba[6:11, :, 3].any() and not above.rgba[-11:-6, :, 3].any()
    assert below.rgba[11:, :, 3].any()
    y, x = below.region
    assert (y.start == 7) if corner.startswith("top") else (y.stop == 512 - 7)
    assert (x.start == 9) if corner.endswith("left") else (x.stop == 512 - 9)


@pytest.mark.parametrize("installed, wanted, used", [
    ({"Helvetica", "Arial"}, "Helvetica", "Helvetica"), ({"Arial", "Liberation Sans"}, "Helvetica", "Arial"),
    ({"Nimbus Sans [urw]"}, "Arial", "Nimbus Sans"), ({"Helvetica Neue", "Arial"}, "Calibri", "Arial"),
    ({"Helvetica", "Liberation Sans"}, "Arial", "Liberation Sans"), ({"arial"}, "Arial", "Arial")])
def test_default_font(qt, monkeypatch, installed, wanted, used):
    monkeypatch.setattr(rendering, "installed_fonts", lambda: {rendering.font_key(f) for f in installed})
    assert font_for(wanted) == used


def test_typeface_menu_offers_installed_fonts_and_the_default(qt, monkeypatch):
    monkeypatch.setattr(editor_module, "installed_fonts", lambda: {"calibri", "times new roman", "comic sans ms"})
    editor = editor_module.ScaleBarEditor()
    family = editor.family
    assert [family.itemText(i) for i in range(family.count())] == ["Arial", "Calibri", "Times New Roman"]


def test_missing_preset_font_is_named(window, tmp_path):
    assert window.open_path(blank(tmp_path / "a.tif", 512))
    window.calibration.x.setText("0.5")
    editor = window.editor
    editor.apply_style(Style(label=True, font_family="Missing Grotesk"))
    substitute = font_for("Missing Grotesk")
    assert editor.family.currentText() == "Missing Grotesk"
    assert editor.font_note.text() == f"Missing Grotesk is not installed. Using {substitute}."
    assert editor.main.isRowVisible(editor.font_note)
    assert editor.style_settings().font_family == "Missing Grotesk"
    editor.family.setCurrentText(substitute)
    assert not editor.main.isRowVisible(editor.font_note)
    editor.label.setChecked(False)
    assert not editor.main.isRowVisible(editor.family) and not editor.main.isRowVisible(editor.side)


def test_label_controls(window, tmp_path):
    assert window.open_path(blank(tmp_path / "a.tif", 512))
    window.calibration.x.setText("0.5")
    editor = window.editor
    above = editor.annotation.rgba
    editor.side.setCurrentIndex(1)
    assert editor.style_settings().label_side == "below"
    assert not np.array_equal(editor.annotation.rgba, above)
    editor.reset_button.click()
    assert editor.style_settings() == Style()
    assert editor.sizes["thickness"].text() == "1.5 %" and editor.sizes["font_size"].text() == "4.5 %"
    assert [editor.sizing.itemText(i) for i in range(editor.sizing.count())] == ["%", "px"]


def test_margin_follows_the_label_until_changed(window, tmp_path):
    assert window.open_path(blank(tmp_path / "a.tif", 1024))
    window.calibration.x.setText("0.5")
    editor = window.editor
    margin, below = editor.sizes["margin_y"], lambda on: editor.side.setCurrentIndex(int(on))
    below(True)
    assert margin.value() == 1 and editor.sizes["gap"].value() == 1
    assert ink(editor.annotation)[1] + editor.annotation.y == 1024 - 10
    editor.corner.group.button(CORNERS.index("top-right")).click()
    assert margin.value() == 2
    editor.corner.group.button(CORNERS.index("bottom-right")).click()
    assert margin.value() == 1
    editor.label.click()
    assert margin.value() == 2
    editor.label.click()
    editor.sizing.setCurrentText("px")
    below(False)
    assert margin.value() == pytest.approx(20.48)
    below(True)
    assert margin.value() == pytest.approx(10.24)
    margin.setValue(30)
    below(False)
    assert margin.value() == 30
    # A preset is used exactly as saved.
    editor.apply_style(Style(label_side="below"))
    assert editor.style_settings() == Style(label_side="below")


# Whole organisms

def test_cm(window, tmp_path):
    assert convert_length(0.01, "cm") == 100 and convert_length(20000, "µm", "cm") == 2
    path = blank(tmp_path / "embryo.tif", 1000)
    assert window.open_path(path)
    window.calibration.x.setText("50")
    editor = window.editor
    editor.length.setText("10000")
    editor.units.setCurrentText("cm")
    assert editor.length.text() == "1" and editor.annotation.geometry.width_px == 200
    assert output_name("{name}_scaled_{bar}", window.image.info, 10000, "cm") == "embryo_scaled_1cm"
    preset = Preset("Embryo", Style(), 1, "cm")
    assert decode(encode(Settings().put(preset))).presets == (preset,)


def test_strips_keep_a_sensible_label(qt, tmp_path):
    def height(width, height):
        return bar(tmp_path, width, height=height, label=True).rgba.shape[0]
    assert height(2048, 256) == height(512, 256)
    assert height(2048, 100) < 25
    # Up to twice as wide as high, and any tall image, only the width counts.
    assert height(2048, 1024) == height(2048, 2048) and height(512, 2048) == height(512, 512)
