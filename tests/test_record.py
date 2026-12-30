"""An export record describes how an image was made and is enough to make it again."""

import base64
from datetime import date
from functools import partial
from hashlib import sha256
import json
import shutil

import numpy as np
import pytest
import tifffile as tif

from microfig_studio import rendering
from microfig_studio.calibration import Calibration, CalibrationProfile, Spacing
from microfig_studio.image_io import Destination, ImageError, load_image
from microfig_studio.naming import Options
from microfig_studio.profiles import Settings, decode, encode as encode_settings
from microfig_studio.record import encode_record, read_record, rebuild
from microfig_studio.rendering import Style, composite, export, overlay_path, record_path, render
from microfig_studio.ui.export import ExportDialog
from microfig_studio.ui.main_window import MainWindow

PROFILE = CalibrationProfile("40x daily", "private configuration", Spacing(0.25, 0.3), "Stage micrometer",
                             instrument="Stellaris 8", objective="40x Oil", collection="private collection", zoom=2,
                             verified_on=date(2026, 12, 1), notes="private notes")


def source(path, rgb=False, dtype="uint16", icc=None):
    shape = (256, 512, 3) if rgb else (256, 512)
    pixels = np.random.default_rng(5).integers(0, np.iinfo(dtype).max + 1, shape, dtype=dtype)
    tif.imwrite(path, pixels, photometric="rgb" if rgb else "minisblack", metadata=None, iccprofile=icc)
    return load_image(path)


def draw(image, **style):
    candidate = PROFILE.for_image(image.info, history="unchanged")
    return render(Calibration((candidate,)), 25, "µm", Style(**style))


def encode(image, patch, **options):
    files = {image.info.path.with_name("figure.tif"): b"\1" * 32}
    return encode_record(patch, image.digest, files, compression="lzw", **options)


@pytest.mark.parametrize("rgb", [False, True])
@pytest.mark.parametrize("dtype", ["uint8", "uint16"])
def test_rebuild_matches_the_export(qt, paths, rgb, dtype):
    image = source(paths[0], rgb, dtype, b"synthetic ICC bytes")
    color = (23, 193, 164, 200) if rgb else (255, 255, 255, 200)
    patch = draw(image, color=color, background=(0, 0, 0, 128))
    again = rebuild(read_record(encode(image, patch)), paths[0])
    expected = composite(image, patch)
    assert again.pixels.dtype == dtype and np.array_equal(again.pixels, expected.pixels)
    assert not np.array_equal(again.pixels, image.pixels)
    assert again.icc_profile == b"synthetic ICC bytes"


def test_rebuild_needs_no_fonts(qt, paths, monkeypatch):
    image = source(paths[0])
    patch = draw(image)
    raw, expected = encode(image, patch), composite(image, patch).pixels

    def fail(*_, **__):
        raise AssertionError("The stored picture must be enough.")

    monkeypatch.setattr(rendering, "font_for", fail)
    monkeypatch.setattr(rendering, "render", fail)
    assert np.array_equal(rebuild(read_record(raw), paths[0]).pixels, expected)


def test_record_says_what_was_used(qt, paths):
    image = source(paths[0])
    patch = draw(image, font_family="No Such Typeface")
    data = json.loads(encode(image, patch, profile=PROFILE, title="Shown name"))
    assert data["format"] == "microfig-export" and data["version"] == 1
    assert data["source"] == dict(name=paths[0].name, sha256=image.digest.hex(), width=512, height=256, channels=1,
                                  dtype="uint16", photometric="minisblack")
    assert data["calibration"] == dict(
        x_um_per_px=0.25, y_um_per_px=0.3, method="Stage micrometer", history="unchanged", crop_size=None,
        metadata_um_per_px=None, profile=dict(id=PROFILE.profile_id, name="Shown name", instrument="Stellaris 8",
                                              objective="40x Oil", zoom=2, verified_on="2026-12-01"))
    bar = data["bar"]
    assert (bar["length"], bar["unit"], bar["width_px"], bar["drawn_um"]) == (25, "µm", 100, 25)
    assert (bar["x"], bar["y"]) == (patch.x, patch.y)
    assert bar["style"]["font_family"] == "No Such Typeface"
    assert bar["font"] == rendering.font_for("No Such Typeface") != "No Such Typeface"
    assert data["outputs"] == [dict(role="image", name="figure.tif", sha256="01" * 32, compression="lzw")]
    assert json.loads(encode(image, draw(image, label=False)))["bar"]["font"] == ""


def test_nothing_private(qt, paths):
    image = source(paths[0])
    text = encode(image, draw(image), profile=PROFILE, title="Shown name").decode()
    for private in ("private", str(paths[0].parent.name), str(paths[0].parent.parent.name)):
        assert private not in text


def test_wrong_source(qt, paths):
    image = source(paths[0])
    record = read_record(encode(image, draw(image)))
    raw = bytearray(paths[0].read_bytes())
    raw[-1] ^= 1
    paths[0].write_bytes(raw)
    with pytest.raises(ImageError, match="not the original of this record"):
        rebuild(record, paths[0])


@pytest.fixture
def good(qt, paths):
    image = source(paths[0])
    return json.loads(encode(image, draw(image)))


@pytest.mark.parametrize("key, value", [
    (("version",), 2), (("version",), True), (("format",), "other"), (("source", "sha256"), "zz"),
    (("source", "width"), "512"), (("bar", "x"), -1), (("bar", "x"), 500), (("bar", "y"), 1.5),
    (("bar", "image"), "not base64!"), (("bar", "image"), base64.b64encode(b"not a PNG").decode()),
    (("bar", "style"), {}), (("bar",), None), (("outputs",), None),
], ids=str)
def test_bad_values(good, key, value):
    place = good
    for part in key[:-1]:
        place = place[part]
    place[key[-1]] = value
    with pytest.raises(ValueError, match="^Invalid MicroFig record"):
        read_record(json.dumps(good).encode())


@pytest.mark.parametrize("raw", [b"no", b"\xff", b"[]", b'{"version": 1, "version": 1}', b"[" * 100_000, b" " * 5_000_001],
                         ids=["text", "encoding", "list", "twice", "nested", "large"])
def test_bad_files(raw):
    with pytest.raises(ValueError, match="^Invalid MicroFig record"):
        read_record(raw)


def test_record_name(tmp_path):
    assert record_path(tmp_path / "Fig. 1.a.tif") == tmp_path / "Fig. 1.a.microfig.json"


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def names(folder):
    return sorted(p.name for p in folder.iterdir())


def test_record_is_published_last(qt, paths, monkeypatch):
    image, order, publish = source(paths[0]), [], Destination.publish
    patch = draw(image)
    monkeypatch.setattr(Destination, "publish", lambda item, temp: (order.append(item.path), publish(item, temp)))
    target = paths[1]
    record = partial(encode_record, patch, image.digest, compression="lzw")
    saved = export(image, patch, target, compression="lzw", overlay=True, record=record)
    assert list(saved) == order == [target, overlay_path(target), record_path(target)]
    outputs = read_record(record_path(target).read_bytes())["outputs"]
    assert [(o["name"], o["sha256"]) for o in outputs] == [(p.name, digest(p)) for p in saved[:2]]


def test_failed_record_publishes_nothing(qt, paths):
    image = source(paths[0])

    def fail(files):
        raise ImageError("No record")

    with pytest.raises(ImageError, match="No record"):
        export(image, draw(image), paths[1], overlay=True, record=fail)
    assert not names(paths[1].parent)


def test_exports_are_unchanged(qt, paths):
    image = source(paths[0])
    patch = draw(image)
    plain = [digest(p) for p in export(image, patch, paths[1], overlay=True)]
    record = partial(encode_record, patch, image.digest, compression="none")
    assert [digest(p) for p in export(image, patch, paths[1], overlay=True, overwrite=True, record=record)[:2]] == plain


@pytest.fixture
def one(window, tmp_path):
    """One open image with an applied pixel size and a 5 µm bar, in a folder of its own."""
    path = tmp_path / "one" / "a.tif"
    path.parent.mkdir()
    tif.imwrite(path, np.random.default_rng(1).integers(0, 65536, (128, 256), "u2"), metadata=None)
    assert window.workspace.open([path])
    window.calibration.x.setText("0.25")
    window.calibration.apply_button.click()
    window.editor.length.setText("5")
    window.editor.label.setChecked(False)
    return path


TIFF, RECORD = "a_scaled_5um.tif", "a_scaled_5um.microfig.json"


def test_record_by_default(window, one):
    dialog = ExportDialog(window.workspace)
    assert dialog.record.isChecked() and dialog.record.isVisibleTo(dialog)
    dialog.accept()
    assert names(one.parent) == sorted(["a.tif", TIFF, RECORD])
    (one.parent / RECORD).unlink()
    (one.parent / TIFF).unlink()
    dialog = ExportDialog(window.workspace)
    dialog.record.setChecked(False)
    dialog.accept()
    assert names(one.parent) == ["a.tif", TIFF]
    assert window.close()
    again = MainWindow(window.settings_path)
    assert not again.export_options.record
    again.close()


def test_old_settings_save_records():
    data = json.loads(encode_settings(Settings(export=Options(compression="zip"))))
    del data["export"]["record"]
    assert decode(json.dumps(data).encode(), session=True).export == Options(compression="zip", record=True)
    data["export"]["record"] = "no"
    with pytest.raises(ValueError):
        decode(json.dumps(data).encode(), session=True)


def test_existing_record_asks(window, one, monkeypatch):
    old = one.parent / RECORD
    old.write_bytes(b"old")
    asked = []
    dialog = ExportDialog(window.workspace)
    monkeypatch.setattr(dialog, "ask_existing",
                        lambda output, _: (asked.extend(output.existing(dialog.options())), ("skip", False))[1])
    dialog.accept()
    assert asked == [old] and old.read_bytes() == b"old" and names(one.parent) == sorted(["a.tif", RECORD])


def test_old_record_is_mentioned(window, one):
    text = "The existing record will no longer match."
    dialog = ExportDialog(window.workspace)
    dialog.record.setChecked(False)
    assert text not in dialog.note.text()
    (one.parent / RECORD).write_bytes(b"old")
    dialog.refresh()
    assert text in dialog.note.text()
    dialog.record.setChecked(True)
    assert text not in dialog.note.text() and "Exists, will ask" in dialog.note.text()


def test_failure_publishing_the_record(window, one, monkeypatch):
    publish, reports = Destination.publish, []

    def fail(item, temporary):
        if item.path.name == RECORD:
            raise PermissionError("Read-only destination")
        publish(item, temporary)

    monkeypatch.setattr(Destination, "publish", fail)
    monkeypatch.setattr("microfig_studio.ui.export.report_dialog", lambda *args: reports.extend(args[-1]))
    ExportDialog(window.workspace).accept()
    assert f"Already saved: {one.parent / TIFF}" in reports[0]
    assert f"Failed to publish: {one.parent / RECORD}" in reports[0] and window.workspace.current.changed


def test_record_keeps_what_was_drawn(window, one, monkeypatch):
    """Changes made after the export was confirmed belong to the next one."""
    write, before = ExportDialog.write, window.workspace.current.edits.style

    def late(self, *args):
        window.editor.length.setText("10")
        window.editor.label.setChecked(True)
        window.workspace.capture()
        write(self, *args)

    monkeypatch.setattr(ExportDialog, "write", late)
    ExportDialog(window.workspace).accept()
    record = read_record((one.parent / RECORD).read_bytes())
    assert window.workspace.current.edits.length == "10" and window.workspace.current.edits.style != before
    assert record["bar"]["length"] == 5 and record["bar"]["style"]["label"] is before.label is False
    assert np.array_equal(rebuild(record, one).pixels, tif.imread(one.parent / TIFF))


def test_library_deleted(window, one):
    """The original and the record are enough, with a profile that no longer exists."""
    entry = window.workspace.current
    profile = CalibrationProfile("", "", Spacing(0.25), "Stage micrometer", instrument="Stellaris 8", objective="40x Oil")
    window.settings = window.settings.put(profile)
    candidate = profile.for_image(entry.info, history="unchanged")
    window.calibration.apply_profile(profile, candidate)
    window.editor.label.setChecked(True)
    ExportDialog(window.workspace).accept()
    title = window.settings.title(profile)
    window.close()
    shutil.rmtree(window.settings_path.parent, ignore_errors=True)
    record = read_record((one.parent / RECORD).read_bytes())
    assert record["calibration"]["profile"]["name"] == title != ""
    assert record["calibration"]["method"] == "Stage micrometer"
    assert np.array_equal(rebuild(record, one).pixels, tif.imread(one.parent / TIFF))
