"""Synthetic files that mimic how much, or how little, real exports identify themselves."""

from dataclasses import replace
import json

import numpy as np
import pytest
import tifffile as tif
from test_metadata import write_ome

from microfig_studio.calibration import Calibration, CalibrationProfile, Candidate, Spacing, convert_length
from microfig_studio.image_io import inspect_image
from microfig_studio.matching import contradictions, evidence_for, find, fingerprint, lens_label, split_lens, suggest_lens
from microfig_studio.metadata import Acquisition
from microfig_studio.profiles import Preset, Settings, decode, encode
from microfig_studio.rendering import Style


def write_tag(path, um, size=64, **tags):
    """A scanner export that records its sampling only in the resolution tag."""
    tif.imwrite(path, np.zeros((size, size), "u1"), resolution=(10000 / um, 10000 / um),
                resolutionunit="CENTIMETER", metadata=None, **tags)
    return inspect_image(path)


def write_camera(path, size=64):
    tif.imwrite(path, np.zeros((size, size), "u1"), metadata=None,
                extratags=[(271, "s", 0, "Maker", True), (272, "s", 0, "Cam-1", True)])
    return inspect_image(path)


def saved(info, name="Saved", spacing=None):
    return CalibrationProfile(name, "Test", spacing or Spacing(0.5, 0.5), "Test",
                              (info.width, info.height), fingerprint=fingerprint(info))


@pytest.mark.parametrize("axis", ["x", "y"])
@pytest.mark.parametrize("value, agrees", [
    (0.49500000000000005, True), (0.495, True), (0.49499999999999994, False),
])
def test_matching_and_calibration_share_inclusive_boundary(paths, axis, value, agrees):
    # The three values display alike at six significant figures. Use the original
    # values to exercise each axis independently.
    reference = Spacing(0.5, 0.5)
    measured = Spacing(value, 0.5) if axis == "x" else Spacing(0.5, value)
    info = write_tag(paths[0], 0.5)
    profile = saved(info, spacing=reference)
    current = replace(info, acquisition=Acquisition(spacing=measured))
    candidates = (Candidate(current, measured, "File"), profile.for_image(current, history="unchanged"))
    assert bool(find([profile], current).exact) == agrees
    assert Calibration(candidates).conflict == (not agrees)
    assert Calibration(candidates[::-1]).conflict == (not agrees)


def test_equivalent_units_and_unknown_axis(paths):
    info = write_tag(paths[0], 0.5)
    profile = saved(info)
    for value, unit in [(495, "nm"), (0.495, "µm"), (0.000495, "mm")]:
        x = convert_length(value, unit)
        current = replace(info, acquisition=Acquisition(spacing=Spacing(x, 0.5)))
        assert find([profile], current).exact == (profile,)
        # Without a Y measurement, X can agree but the evidence is incomplete.
        partial = replace(info, acquisition=Acquisition(spacing=Spacing(x)))
        assert find([profile], partial) == ((), (profile,))
        assert partial.acquisition.spacing.y is None
    assert convert_length(5, "mm") == 1_000_000 * convert_length(5, "nm")


def test_resolution_tag_only_recognises(paths):
    low = write_tag(paths[0], 1.13636)
    ten = saved(low, "10x", Spacing(1.14, 1.14))
    assert find([ten], low).exact == (ten,)
    # The verified size stays the user's, and the tag never becomes a spacing.
    assert low.acquisition.spacing is None and ten.spacing == Spacing(1.14, 1.14)
    high = write_tag(paths[0], 0.1351)
    assert find([ten], high) == ((), ())
    assert "sampling" in " ".join(contradictions(ten, high))


@pytest.mark.parametrize("dpi", [72, 300, 1200])
def test_print_dpi_is_not_evidence(paths, dpi):
    tif.imwrite(paths[0], np.zeros((64, 64), "u1"), resolution=(dpi, dpi), resolutionunit="INCH")
    info = inspect_image(paths[0])
    assert fingerprint(info).sampling is None
    assert find([saved(info)], info) == ((), ())


def test_camera_alone_is_never_exact(paths):
    info = write_camera(paths[0])
    only = saved(info, "4x")
    assert find([only], info) == ((), (only,))
    other = replace(only, name="20x", profile_id="other")
    assert find([only, other], info).possible == (only, other)
    assert not contradictions(only, info)


def test_ome_fields_and_size(paths):
    write_ome(paths[0], 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    info = inspect_image(paths[0])
    profile = saved(info)
    assert find([profile], info).exact == (profile,)
    # Small recalibrations remain the same setup. Larger ones do not.
    near = replace(profile, fingerprint=replace(profile.fingerprint, sampling=Spacing(0.201, 0.201)))
    far = replace(profile, fingerprint=replace(profile.fingerprint, sampling=Spacing(0.21, 0.21)))
    assert find([near], info).exact and find([far], info) == ((), ())
    lens = replace(profile, fingerprint=replace(profile.fingerprint, objective="Test 40x"))
    assert find([lens], info) == ((), ()) and "objective" in contradictions(lens, info)[0]
    # A different size needs the crop or resize question.
    cropped = replace(info, width=100)
    assert find([profile], cropped) == ((), (profile,))
    # Metadata stripped by re-export weakens an exact match, never contradicts it.
    stripped = replace(profile, fingerprint=replace(profile.fingerprint, zoom="2"))
    assert find([stripped], info) == ((), (stripped,))


def test_resized_file_may_keep_or_update_its_tag(paths):
    profile = saved(write_tag(paths[0], 0.2, 64))
    for um in (0.2, 0.4):
        info = write_tag(paths[0], um, 32)
        candidate = profile.for_image(info, history="resize")
        assert not contradictions(profile, info, candidate)
    info = write_tag(paths[0], 0.4, 32)
    assert contradictions(profile, info, profile.for_image(info, history="crop"))


def test_fingerprint_round_trip_and_validation(paths):
    profile = saved(write_tag(paths[0], 0.2))
    raw = encode(Settings().put(profile))
    assert decode(raw).profiles == (profile,)
    data = json.loads(raw)
    for key, value in (("device", 4), ("size", [1]), ("sampling", {"x": -1, "y": 1})):
        bad = json.loads(raw)
        bad["profiles"][0]["fingerprint"][key] = value
        with pytest.raises(ValueError):
            decode(json.dumps(bad).encode())
    del data["profiles"][0]["fingerprint"]
    assert decode(json.dumps(data).encode()).profiles[0].fingerprint is None


def test_open_applies_only_a_unique_exact_match(window, paths):
    info = write_tag(paths[0], 0.2)
    profile = saved(info, spacing=Spacing(0.2, 0.2))
    window.settings = Settings().put(profile)
    assert window.open_path(paths[0])
    assert window.editor.spacing == Spacing(0.2, 0.2)
    assert window.calibration.profile == profile and window.export_button.isEnabled()
    window.settings = window.settings.remove([profile])
    assert window.close_all() and window.open_path(paths[0]) and window.editor.spacing is None
    window.settings = Settings().put(profile).put(replace(profile, name="Twin", profile_id="twin"))
    assert window.close_all() and window.open_path(paths[0]) and window.editor.spacing is None
    write_camera(paths[0])
    window.settings = Settings().put(saved(inspect_image(paths[0])))
    assert window.open_path(paths[0]) and window.editor.spacing is None


def test_contradiction_blocks_export_until_confirmed(window, paths):
    ten = saved(write_tag(paths[0], 1.13636), "10x", Spacing(1.13636, 1.13636))
    write_tag(paths[0], 0.1351)
    assert window.open_path(paths[0])
    panel = window.calibration
    panel.apply_profile(ten, ten.for_image(window.image.info, history="unchanged"))
    assert panel.pending and not window.export_button.isEnabled()
    assert "sampling" in panel.message.text()
    panel.override.click()
    assert window.editor.spacing == ten.spacing and window.export_button.isEnabled()


def test_match_brings_its_preset(window, paths):
    info = write_tag(paths[0], 0.2)
    preset = Preset("Black 2 µm", Style(color=(0, 0, 0, 255), label=True), 2)
    profile = replace(saved(info, spacing=Spacing(0.2, 0.2)), preset_id=preset.profile_id)
    window.settings = Settings().put(preset).put(profile)
    assert window.open_path(paths[0])
    assert window.editor.style_settings().color == (0, 0, 0, 255)
    assert window.editor.length.text() == "2"
    assert window.editor.annotation.geometry.width_px == 10
    # A preset length too wide for the image becomes Auto. A typed one reports the problem instead of exporting.
    window.settings = window.settings.put(replace(preset, length=2, unit="mm"))
    assert window.close_all() and window.open_path(paths[0])
    assert window.editor.unit == "mm" and window.export_button.isEnabled() and not window.editor.length.text()
    window.editor.length.setText("2")
    assert not window.export_button.isEnabled()
    assert "exceeds" in window.editor.message.text()
    # A missing preset leaves the current look alone.
    window.settings = Settings().put(profile)
    assert window.close_all() and window.open_path(paths[0]) and window.export_button.isEnabled()
    assert window.editor.length.text() == "" and window.editor.label.isChecked()


def test_missing_y_does_not_prove_a_full_field_rescan(paths):
    from microfig_studio.matching import rescanned

    write_ome(paths[0], 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    info = inspect_image(paths[0])
    profile = saved(info, spacing=Spacing(0.2, 0.2))
    partial = replace(info, acquisition=replace(info.acquisition, spacing=Spacing(0.2, None)))
    assert find([profile], partial) == ((), (profile,))
    assert not rescanned(profile, replace(partial, height=info.height // 2))
    assert not rescanned(saved(partial), replace(info, height=info.height // 2))


def test_inconsistent_reference_cannot_auto_apply(paths):
    info = write_tag(paths[0], 0.2)
    profile = saved(info)
    inconsistent = replace(profile, fingerprint=replace(profile.fingerprint, size=(32, 32)))
    assert find([inconsistent], info) == ((), (inconsistent,))


@pytest.mark.parametrize("text,parts", [
    ("Plan Apo Lambda S 40XC Sil", ("40x", "Silicone")), ("HC PL APO 63x/1.40 OIL CS2", ("63x", "Oil")),
    ("LD C-Apochromat 40x/1.1 W Korr", ("40x", "Water")), ("Apo LWD 25XW", ("25x", "Water")),
    ("HC PL FLUOTAR 10x/0.30 DRY", ("10x", "Air")), ("63x GLYC", ("63x", "Glycerol")),
    ("PLAN APO λD 10x OFN25 DIC N1", ("10x", "")), ("40x Oil", ("40x", "Oil")), ("2.5×", ("2.5x", "")),
    ("40xOil", ("40x", "Oil")), ("40", ("40x", "")), ("Lens A", ("Lens A", "")), ("", ("", ""))])
def test_split_lens(text, parts):
    assert split_lens(text) == parts
    assert lens_label(text) == " ".join(filter(None, parts))


@pytest.mark.parametrize("name,na,parts", [
    ("Plan 10x", "0.450000", ("10x", "Air")), ("Plan 40x", "1.250000", ("40x", "")), ("Plan 10x", "", ("10x", "")),
    ("Plan 10x", "bad", ("10x", "")), ("Plan 40XC Sil", "0.8", ("40x", "Silicone")), ("", "0.4", ("", ""))])
def test_suggest_lens(paths, name, na, parts):
    info = replace(write_tag(paths[0], 0.2), acquisition=Acquisition(objective=name, na=na))
    assert suggest_lens(info) == parts


def test_evidence_for_another_size(paths):
    info = write_tag(paths[0], 0.2)
    profile = replace(saved(info, spacing=Spacing(0.21, 0.21)), zoom=1)
    old = profile.fingerprint
    assert evidence_for(profile, (64, 64), 1, profile.spacing) == old
    new = evidence_for(profile, (128, 128), 1, Spacing(0.105, 0.105))
    assert new.size == (128, 128) and new.sampling.x == pytest.approx(old.sampling.x / 2)
    assert replace(new, size=old.size, sampling=old.sampling) == old
    assert evidence_for(profile, (64, 64), 2, Spacing(0.105, 0.105)) is not None
    # The file would record another zoom in its own words, which cannot be guessed.
    told = replace(profile, fingerprint=replace(old, zoom="1.0"))
    assert evidence_for(told, (64, 64), 2, Spacing(0.105, 0.105)) is None
    assert evidence_for(replace(profile, fingerprint=None), (64, 64), 1, profile.spacing) is None
    assert evidence_for(profile, None, 1, profile.spacing) is None
