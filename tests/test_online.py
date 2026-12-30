"""Published collections, served by a local stand-in. Tests never contact GitHub."""

from dataclasses import replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
from time import monotonic

import numpy as np
import pytest
import tifffile
from PySide6.QtCore import Qt
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtWidgets import QDialog
from test_manager import full, record  # noqa: F401

from microfig_studio import online
from microfig_studio.online import INDEX, Source, build_index, parse_index
from microfig_studio.profiles import Preset, Settings, encode
from microfig_studio.rendering import Style
from microfig_studio.ui.export import ExportDialog
from microfig_studio.ui.library import ImportDialog, LibraryDialog, OnlineDialog
from microfig_studio.ui.main_window import MainWindow


def checked(name, collection="North", **more):
    return replace(record(name, collection, **more), verified_on=date(2026, 12, 1))


def write(folder, file, *records):
    library = Settings()
    for item in records:
        library = library.put(item)
    (folder / file).write_bytes(encode(library, portable=True))


@pytest.fixture
def server(tmp_path):
    """Serve a folder and remember every request."""
    folder = tmp_path / "published"
    folder.mkdir()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            server.requests.append((self.path, dict(self.headers)))
            file = folder / self.path.lstrip("/")
            raw = file.read_bytes() if file.is_file() else b"missing"
            self.send_response(200 if file.is_file() else 404)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except ConnectionError:
                pass  # The app stopped a download that was too large

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    server.requests, server.folder = [], folder
    server.base = f"http://127.0.0.1:{server.server_port}/"
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def published(server):
    write(server.folder, "north.json", checked("Low"), checked("Mid", instrument="Beta"))
    write(server.folder, "south.json", checked("Far", "South"))
    (server.folder / INDEX).write_bytes(build_index(server.folder)[0])
    return server


def wait(qt, ready):
    end = monotonic() + 10
    while not ready():
        assert monotonic() < end, "Timed out"
        qt.processEvents()


def opened(qt, window, server):
    dialog = OnlineDialog(window, window.settings, Source(server.base))
    wait(qt, lambda: "Looking" not in dialog.note.text())
    return dialog


def tick(dialog, *files):
    for file in files:
        dialog.collections[file].setCheckState(0, Qt.Checked)


def test_choose_and_download(window, qt, published):
    dialog = opened(qt, window, published)
    rows = [[row.text(i) for i in range(4)] for row in dialog.collections.values()]
    assert rows == [["North", "Alpha, Beta", "2", "New"], ["South", "Alpha", "1", "New"]]
    assert not dialog.go.isEnabled() and dialog.retry.isHidden()
    tick(dialog, "north.json", "south.json")
    dialog.go.click()
    wait(qt, lambda: dialog.result() == QDialog.Accepted)
    assert sorted(p.name for p in dialog.library.profiles) == ["Far", "Low", "Mid"]
    # Only the chosen files were requested, with nothing that describes the user.
    assert [path for path, _ in published.requests][0] == "/index.json" and len(published.requests) == 3
    for _, headers in published.requests:
        assert headers["User-Agent"] == "MicroFig-Studio" and headers["Accept-Language"] == "*"
        assert not {"Cookie", "Referer", "Authorization"} & headers.keys()


def test_offline_workflow(qt, tmp_path, monkeypatch):
    """Intercept the actual Qt call before constructing the window, through close."""
    requests = []

    def block_get(manager, request, *args):
        requests.append(request.url().toString())
        raise AssertionError("Unexpected network request")

    monkeypatch.setattr(QNetworkAccessManager, "get", block_get)
    window = MainWindow(tmp_path / "settings.json")
    try:
        window.show()
        qt.processEvents()
        browser = LibraryDialog(window, True)
        menu = {item.text(): item for item in browser.library.menu_below.actions()}
        assert browser.empty_import.isEnabled() and menu["Import…"].isEnabled()
        assert not browser.empty_online.isEnabled()
        assert not menu["Get profiles online…"].isEnabled()
        browser.empty_online.click()
        menu["Get profiles online…"].trigger()
        assert LibraryDialog(window, False).empty_online.isHidden()

        path = tmp_path / "field.tif"
        tifffile.imwrite(path, np.zeros((128, 256), dtype="u1"), metadata=None)
        assert window.workspace.open([path])
        window.calibration.x.setText("0.25")
        window.calibration.apply_button.click()
        window.editor.length.setText("5")
        window.editor.label.setChecked(False)
        ExportDialog(window.workspace).accept()
        assert (tmp_path / "field_scaled_5um.tif").is_file()
    finally:
        window.close()
        window.deleteLater()
        qt.processEvents()
    assert requests == []


def test_download_requires_explicit_source(window, monkeypatch):
    monkeypatch.setattr(QNetworkAccessManager, "get", lambda *_: pytest.fail("Unexpected request"))
    with pytest.raises(TypeError):
        Source()
    with pytest.raises(TypeError):
        OnlineDialog(window, window.settings)


def test_updates_go_through_the_import_preview(window, qt, published, monkeypatch):
    mine = checked("Low", um=9)
    window.settings = Settings().put(mine)
    seen = []

    def online_exec(dialog):
        wait(qt, lambda: "Looking" not in dialog.note.text())
        assert dialog.collections["north.json"].text(3) == "In your library"
        tick(dialog, "north.json")
        dialog.go.click()
        wait(qt, lambda: dialog.result() == QDialog.Accepted)
        return True

    monkeypatch.setattr(OnlineDialog, "exec", online_exec)
    monkeypatch.setattr(ImportDialog, "exec", lambda self: seen.append(
        {c.item.name: c.status for c in self.settings.compare(self.other)}) or False)
    browser = LibraryDialog(window, True)
    browser.import_online(Source(published.base))
    assert seen == [{"Low": "different", "Mid": "new"}]
    assert window.settings.profiles == (mine,)  # Cancelled in the preview


def test_empty_list(window, qt, server):
    (server.folder / INDEX).write_bytes(build_index(server.folder)[0])
    dialog = opened(qt, window, server)
    assert "No collections" in dialog.note.text() and not dialog.go.isEnabled()


def test_failures_explain_and_can_be_retried(window, qt, published, monkeypatch):
    index = published.folder / INDEX
    good = index.read_bytes()
    index.unlink()
    dialog = opened(qt, window, published)
    assert "not found" in dialog.note.text() and not dialog.retry.isHidden()
    for raw, message in ((b"<html>", "damaged"), (b'{"version": 2}', "newer version"), (b"x" * 40_000, "too large")):
        index.write_bytes(raw)
        with monkeypatch.context() as patch:
            patch.setattr(online, "LIMIT", 20_000)
            dialog.retry.click()
            wait(qt, lambda: "Looking" not in dialog.note.text())
        assert message in dialog.note.text() and not dialog.go.isEnabled()
    index.write_bytes(good)
    dialog.retry.click()
    wait(qt, lambda: dialog.collections)
    # One damaged file stops everything that was chosen.
    (published.folder / "south.json").write_bytes(b"damaged")
    tick(dialog, "north.json", "south.json")
    dialog.go.click()
    wait(qt, lambda: "Downloading" not in dialog.note.text())
    assert "south.json could not be imported" in dialog.note.text()
    assert dialog.library is None and dialog.result() != QDialog.Accepted


def test_no_connection(window, qt, server):
    server.shutdown()
    server.server_close()
    dialog = opened(qt, window, server)
    assert "internet connection" in dialog.note.text()


def test_closing_stops_the_download(window, qt, published):
    dialog = OnlineDialog(window, window.settings, Source(published.base))
    dialog.reject()
    assert not dialog.source.replies
    for _ in range(20):
        qt.processEvents()
    assert not dialog.collections


@pytest.mark.parametrize("change", [
    {"file": "../secret.json"}, {"file": "https://example.org/a.json"}, {"file": INDEX}, {"file": "a.txt"},
    {"name": " "}, {"microscopes": "Alpha"}, {"microscopes": [1]}, {"profiles": 0}, {"profiles": True}])
def test_index_refuses_anything_unexpected(change):
    row = {"name": "North", "file": "north.json", "microscopes": ["Alpha"], "profiles": 1}
    assert parse_index(json.dumps({"version": 1, "collections": [row]}).encode())
    with pytest.raises(ValueError, match="damaged"):
        parse_index(json.dumps({"version": 1, "collections": [row | change]}).encode())


def test_publishing_checks(tmp_path):
    write(tmp_path, "a.json", checked("Low"))
    raw, warnings = build_index(tmp_path)
    assert parse_index(raw)[0].name == "North" and len(warnings) == 1 and "recognise" in warnings[0]
    write(tmp_path, "a.json", record("Low"), replace(checked("Mid"), source="Not independently verified"))
    assert sum("verif" in w for w in build_index(tmp_path)[1]) == 2


@pytest.mark.parametrize("records,message", [
    ([checked("Low", notes="Placeholder, replace it")], "placeholder"),
    ([checked("Low", "")], "one named collection"),
    ([checked("Low"), checked("Far", "South")], "one named collection"),
    ([Preset("Look", Style())], "one named collection"),
])
def test_publishing_refuses(tmp_path, records, message):
    write(tmp_path, "a.json", *records)
    with pytest.raises(ValueError, match=message):
        build_index(tmp_path)


def test_publishing_refuses_duplicates_and_settings_files(tmp_path):
    write(tmp_path, "a.json", checked("Low"))
    write(tmp_path, "b.json", checked("Low"))
    with pytest.raises(ValueError, match="already holds"):
        build_index(tmp_path)
    write(tmp_path, "b.json", replace(checked("Low"), collection="South"))
    with pytest.raises(ValueError, match="also in a.json"):
        build_index(tmp_path)
    (tmp_path / "b.json").unlink()
    (tmp_path / "a.json").write_bytes(encode(Settings(output_folder="/private").put(checked("Low"))))
    with pytest.raises(ValueError, match="settings file"):
        build_index(tmp_path)


def test_published_index_is_current():
    """Fails when a collection was changed without running examples/build_profile_index.py."""
    folder = Path(__file__).resolve().parents[1] / "profiles"
    assert parse_index((folder / INDEX).read_bytes()) == parse_index(build_index(folder)[0])
