"""Generic synthetic instruments only. No personal profiles or vendor defaults."""

import numpy as np
import pytest
import tifffile as tif

from microfig_studio.calibration import CalibrationProfile, Spacing
from microfig_studio.image_io import inspect_image
from microfig_studio.matching import find, fingerprint
from microfig_studio.profiles import Settings, decode, encode
from microfig_studio.ui.library import LibraryDialog, RecordDialog


LINKED = """<OME><Instrument ID="i"><Microscope Model="Scope"/>
<Objective ID="o" Model="Lens"/><Detector ID="d" Model="Camera"/></Instrument>
<Image><InstrumentRef ID="i"/><ObjectiveSettings ID="o"/>
<Pixels SizeX="16" SizeY="8" SizeZ="1" SizeT="1" SizeC="3" Type="uint8"
PhysicalSizeX="400" PhysicalSizeXUnit="nm">
<Channel><DetectorSettings ID="d" Binning="2x2"/></Channel><TiffData/>
</Pixels></Image></OME>"""


def write_description(path, xml):
    tif.imwrite(path, np.ones((8, 16, 3), "u1"), photometric="rgb", description=xml, metadata=None)


@pytest.mark.parametrize("old,new,field", [
    ('<Image>', '<Instrument ID="i"/><Image>', "instrument"),
    ('<InstrumentRef ID="i"/>', '<InstrumentRef/>', "instrument"),
    ('<ObjectiveSettings ID="o"/>', '<ObjectiveSettings ID="x"/>', "objective"),
    ('<ObjectiveSettings ID="o"/>', '<ObjectiveSettings ID="o"/>' * 2, "objective"),
    ('<Image>', '<Instrument ID="other"><Objective ID="o"/></Instrument><Image>', "objective"),
    ('<Detector ID="d"', '<Detector ID="d"/><Detector ID="d"', "device"),
    ('<Channel>', '<Channel><DetectorSettings ID="d"/>', "device"),
    ('<DetectorSettings ID="d"', '<DetectorSettings ID="absent"', "device"),
])
def test_ambiguous_ome_links(paths, old, new, field):
    source, _ = paths
    write_description(source, LINKED.replace(old, new))
    info = inspect_image(source)
    meta = info.acquisition
    assert not getattr(meta, field) and meta.warning
    assert meta.spacing == Spacing(0.4)
    profile = CalibrationProfile("Setup", "Scope", Spacing(0.4, 0.4), "Test", (16, 8),
                                 fingerprint=fingerprint(info))
    assert not find([profile], info).exact
    if field == "device":
        assert not meta.binning


def test_ome_is_parsed_once(paths, monkeypatch):
    from xml.etree import ElementTree
    original = ElementTree.fromstring
    calls = []

    def parse(*args, **kwargs):
        calls.append(True)
        return original(*args, **kwargs)

    source, _ = paths
    write_description(source, LINKED)
    monkeypatch.setattr(ElementTree, "fromstring", parse)
    meta = inspect_image(source).acquisition
    assert (meta.instrument, meta.objective, meta.device) == ("Scope", "Lens", "Camera")
    assert not meta.warning and len(calls) == 1


@pytest.mark.parametrize("xml", [
    '<!DOCTYPE OME [<!ENTITY name "Scope">]>' + LINKED.replace("Scope", "&name;"),
    '<!DOCTYPE OME SYSTEM "companion.dtd">' + LINKED,
    LINKED.replace("<TiffData/>", '<TiffData><UUID FileName="other.tif"/></TiffData>'),
    LINKED.replace("</OME>", ""),
    LINKED.replace("<OME>", "<OME><BinaryOnly MetadataFile=\"companion.xml\"/>"),
], ids=["entity", "external-dtd", "linked-file", "truncated", "binary-only"])
def test_invalid_or_external_ome(paths, xml, monkeypatch):
    source, _ = paths
    write_description(source, xml)
    monkeypatch.setattr(tif.TiffFile, "series", property(lambda _: pytest.fail("Discovered series")))
    info = inspect_image(source)
    assert not info.supported and info.acquisition is None


def test_audit_keeps_error_rows_and_escapes_text(tmp_path, monkeypatch):
    import csv
    from pathlib import Path
    import runpy
    import sys

    folder, report = tmp_path / "inputs", tmp_path / "review.csv"
    folder.mkdir()
    (folder / "=bad.tif").write_bytes(b"not a TIFF")
    write_description(folder / "ok.tif", LINKED.replace("Scope", "  +formula"))
    script = Path(__file__).resolve().parents[1] / "examples" / "audit_metadata.py"
    monkeypatch.setattr(sys, "argv", [str(script), str(folder), str(report), "--facility", "@facility"])
    runpy.run_path(str(script), run_name="__main__")
    with report.open(encoding="utf-8-sig", newline="") as stream:
        bad, good = csv.DictReader(stream)
    assert bad.keys() == good.keys() and "TIFF" in bad["review"]
    assert bad["file"] == "'=bad.tif" and bad["candidate_x_um_px"] == ""
    assert good["microscope"] == "'  +formula" and good["facility_supplied"] == "'@facility"
    assert good["candidate_x_um_px"] == "0.4"


def write_ome(path, sizes, version="2015-01"):
    # The first instrument is deliberately unrelated to this acquisition.
    xml = f"""<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/{version}">
    <Instrument ID="unused"><Microscope Model="Other"/></Instrument>
    <Instrument ID="active"><Microscope Model="Test scope"/>
      <Objective Model="Test 25x" NominalMagnification="1" LensNA="0.75"/>
    </Instrument><Image><InstrumentRef ID="active"/>
    <Pixels SizeX="512" SizeY="128" SizeZ="1" SizeT="1" SizeC="3" Type="uint8" {sizes}>
    <Channel><DetectorSettings Binning="2x2"/></Channel><TiffData/>
    </Pixels></Image></OME>"""
    tif.imwrite(path, np.zeros((128, 512, 3), "u1"), photometric="rgb",
                description=xml, metadata=None)


@pytest.mark.parametrize("sizes,expected", [
    ('PhysicalSizeX="0.4" PhysicalSizeY="0.5"', Spacing(0.4, 0.5)),
    ('PhysicalSizeX="400" PhysicalSizeXUnit="nm"', Spacing(0.4)),
    ('PhysicalSizeX="0.0004" PhysicalSizeXUnit="mm"', Spacing(0.4)),
    ('PhysicalSizeX="nan"', None),
    ('PhysicalSizeX="0"', None),
    ('PhysicalSizeX="4" PhysicalSizeXUnit="unsupported"', None),
    ('PhysicalSizeY="2"', None),
])
def test_acquisition_fields(paths, sizes, expected):
    source, _ = paths
    write_ome(source, sizes)
    info = inspect_image(source)
    meta = info.acquisition
    assert meta.instrument == "Test scope" and meta.binning == "2x2"
    assert "disagree" in meta.warning and meta.objective == "Test 25x"
    assert meta.spacing == expected
    assert info.spacing_x_um is None and info.spacing_y_um is None


def test_unknown_schema_no_unit_assumption(paths):
    source, _ = paths
    write_ome(source, 'PhysicalSizeX="0.3"', "unknown")
    assert inspect_image(source).acquisition.spacing is None


def test_confirm_override_and_reset(window, paths):
    source, other = paths
    write_ome(source, 'PhysicalSizeX="0.2" PhysicalSizeY="0.2"')
    assert window.open_path(source)
    window.calibration_tab.click()
    panel = window.calibration
    assert panel.x.text() == "0.2" and panel.apply_button.isVisible()
    assert not window.export_button.isEnabled()
    panel.apply_button.click()
    assert window.editor.spacing == Spacing(0.2, 0.2)
    assert panel.values["Field"].text() == "102.4 × 25.6 µm"
    assert window.editor.candidate.source == "OME physical pixel size"
    record = RecordDialog(window, True)
    assert record.fields["instrument"].text() == "Test scope"
    assert record.fields["source"].text() == "OME physical pixel size"
    panel.x.setText("0.4")
    assert panel.override.isVisible() and window.viewer.annotation is None
    panel.override.click()
    assert window.editor.spacing == Spacing(0.4, 0.4)
    assert not window.export_button.isEnabled()
    panel.apply_button.click()
    assert window.export_button.isEnabled()
    panel.use_detected.click()
    panel.apply_button.click()
    assert window.editor.spacing == Spacing(0.2, 0.2)
    assert not window.settings.profiles
    tif.imwrite(other, np.zeros((512, 512), "u1"), resolution=(5555, 5555),
                resolutionunit="CENTIMETER")
    assert window.open_path(other)
    assert panel.detected is None and panel.use_detected.isHidden()
    assert "Test scope" not in panel.values["Microscope"].text()
    assert window.editor.spacing is None


def test_library_hierarchy_and_name_scope(window, paths):
    source, _ = paths
    tif.imwrite(source, np.zeros((512, 512), "u1"))
    assert window.open_path(source)
    settings = Settings()
    for collection, instrument in [("North", "Alpha"), ("North", "Beta"), ("South", "Alpha")]:
        settings = settings.put(CalibrationProfile("Same name", "Test", Spacing(1, 1), "Test",
            (512, 512), collection=collection, instrument=instrument, zoom=1.25))
    window.settings = decode(encode(settings))
    browser = LibraryDialog(window, True)
    tree = browser.groups
    places = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())]
    assert [(p.text(0), p.text(1)) for p in places] == [
        ("All profiles", "3"), ("Fits this image", "0"), ("North", "2"), ("South", "1")]
    assert [places[2].child(i).text(0) for i in range(2)] == ["Alpha", "Beta"]
    tree.setCurrentItem(places[3].child(0))
    (_, row), = browser.rows
    assert row.text(2) == "1.25"
    # Nothing identifies this file, so no profile is preselected.
    assert browser.item is None and not browser.apply_button.isEnabled()
    browser.search.setText("Beta")
    assert browser.item.collection == "North" and browser.item.instrument == "Beta"
    assert browser.apply_button.isEnabled() and browser.history.isHidden()


@pytest.mark.parametrize("width", [512, 1024, 2048])
def test_dimensions_and_print_resolution_never_establish_calibration(paths, width):
    source, _ = paths
    tif.imwrite(source, np.zeros((width, width), "u1"), resolution=(10000, 10000),
                resolutionunit="CENTIMETER")
    info = inspect_image(source)
    assert (info.width, info.height) == (width, width)
    assert info.acquisition.spacing is None and not info.acquisition.instrument


def test_unknown_y_and_profile_conflict(window, paths):
    source, _ = paths
    write_ome(source, 'PhysicalSizeX="0.25"')
    assert window.open_path(source)
    panel = window.calibration
    panel.apply_button.click()
    assert window.editor.spacing == Spacing(0.25, None)
    assert panel.values["Field"].text() == "128 × ? µm"
    profile = CalibrationProfile("Setup", "Test setup", Spacing(0.5, 0.5), "Test measurement")
    panel.apply_profile(profile, profile.for_image(window.image.info, history="unchanged"))
    assert not window.export_button.isEnabled() and panel.pending.profile_id == profile.profile_id
    panel.override.click()
    assert window.editor.candidate.profile_id == profile.profile_id
    assert window.editor.spacing == profile.spacing
