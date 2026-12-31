"""Published collections, served by a local stand-in. Tests never contact GitHub."""

from dataclasses import replace
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import numpy as np
import pytest
import tifffile
from PySide6.QtCore import Qt, QUrl
from PySide6.QtNetwork import QNetworkAccessManager
from PySide6.QtWidgets import QDialog
from test_manager import full, record  # noqa: F401

from microfig_studio import online
from microfig_studio.calibration import Spacing
from microfig_studio.online import INDEX, Source, build_index, describe, parse_index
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
            if self.path in server.special:
                try:
                    server.special[self.path](self)
                except ConnectionError:
                    pass  # The app stopped the download
                return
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
    server.requests, server.folder, server.special = [], folder, {}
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


def fetch(qt, server, *names):
    """Download without a window. Returns the files and the messages."""
    source, files, messages = Source(server.base), [], []
    source.received.connect(lambda name, raw: files.append((name, raw)))
    source.failed.connect(messages.append)
    source.get(*names)
    wait(qt, lambda: messages or len(files) == len(names))
    for _ in range(20):
        qt.processEvents()  # Nothing may follow the outcome
    return files, messages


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
        assert browser.empty_online.isEnabled() and menu["Get online…"].isEnabled()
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


@pytest.mark.parametrize("entry", ["button", "menu"])
def test_get_online_asks_only_the_fixed_address(window, qt, server, monkeypatch, entry):
    (server.folder / INDEX).write_bytes(build_index(server.folder)[0])
    real, asked, notes = QNetworkAccessManager.get, [], []

    def get(manager, request, *args):
        asked.append(request.url().toString())
        request.setUrl(QUrl(server.base + INDEX))
        return real(manager, request, *args)

    def look(dialog):
        wait(qt, lambda: "Looking" not in dialog.note.text())
        notes.append(dialog.note.text())
        return False

    monkeypatch.setattr(QNetworkAccessManager, "get", get)
    monkeypatch.setattr(OnlineDialog, "exec", look)
    browser = LibraryDialog(window, True)
    assert asked == []
    if entry == "button":
        browser.empty_online.click()
    else:
        next(a for a in browser.library.menu_below.actions() if a.text() == "Get online…").trigger()
    assert asked == ["https://raw.githubusercontent.com/j-y26/microfig_studio/master/profiles/index.json"]
    assert notes == ["No collections have been published yet."]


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


def attempt(qt, window, server, *files):
    """Download the files and return the dialog with its outcome."""
    dialog = opened(qt, window, server)
    tick(dialog, *files)
    dialog.go.click()
    wait(qt, lambda: "Downloading" not in dialog.note.text() or dialog.result() == QDialog.Accepted)
    return dialog


def test_spacing_only_edit_is_refused(window, qt, published):
    write(published.folder, "north.json", checked("Low", um=0.51), checked("Mid", instrument="Beta"))
    dialog = attempt(qt, window, published, "north.json")
    assert "changed since the list was loaded" in dialog.note.text() and not dialog.retry.isHidden()
    assert dialog.library is None and dialog.result() != QDialog.Accepted


@pytest.mark.parametrize("change", [{"name": "West"}, {"microscopes": ["Alpha"]}, {"profiles": 3}])
def test_wrong_description_is_refused(window, qt, published, change):
    index = json.loads((published.folder / INDEX).read_bytes())
    index["collections"][0] |= change
    (published.folder / INDEX).write_text(json.dumps(index))
    dialog = attempt(qt, window, published, "north.json")
    assert "does not match the list" in dialog.note.text() and dialog.library is None


def publish(folder, **files):
    """List every file by itself, as separate edits could, without the checks across files."""
    rows = []
    for name, records in files.items():
        write(folder, f"{name}.json", *records)
        alone = folder / name
        alone.mkdir()
        (alone / f"{name}.json").write_bytes((folder / f"{name}.json").read_bytes())
        rows += json.loads(build_index(alone)[0])["collections"]
    (folder / INDEX).write_text(json.dumps({"version": 1, "collections": rows}))


def test_same_profile_in_two_downloads_is_refused(window, qt, server):
    low = checked("Low")
    publish(server.folder, a=[low], b=[replace(low, collection="South", spacing=Spacing(9, 9))])
    dialog = attempt(qt, window, server, "a.json", "b.json")
    assert "b.json: " in dialog.note.text() and "also in a.json" in dialog.note.text() and dialog.library is None


def test_shared_preset_must_be_identical(window, qt, server, tmp_path):
    look = Preset("Look", Style(), 5)
    first, second = (replace(checked("Low", place), preset_id=look.profile_id) for place in ("North", "South"))
    publish(server.folder, a=[look, first], b=[look, second])
    dialog = attempt(qt, window, server, "a.json", "b.json")
    assert dialog.library.presets == (look,) and len(dialog.library.profiles) == 2
    other = tmp_path / "other"
    other.mkdir()
    server.folder = other
    write(other, "a.json", look, first)
    write(other, "b.json", replace(look, length=10), second)
    with pytest.raises(ValueError, match="b.json: Look differs from the one in a.json"):
        build_index(other)


def test_too_many_records_together(window, qt, published, monkeypatch):
    monkeypatch.setattr(online, "IMPORT_RECORDS", 2, raising=False)
    dialog = attempt(qt, window, published, "north.json", "south.json")
    assert "Choose fewer collections" in dialog.note.text() and dialog.library is None


def test_no_connection(window, qt, server):
    server.shutdown()
    server.server_close()
    dialog = opened(qt, window, server)
    assert "internet connection" in dialog.note.text()


def test_slow_server_is_stopped(qt, server, monkeypatch):
    def trickle(handler):
        handler.send_response(200)
        handler.send_header("Content-Length", "1000")
        handler.end_headers()
        for _ in range(100):
            handler.wfile.write(b"x")
            sleep(0.03)

    server.special["/a.json"] = trickle
    monkeypatch.setattr(online, "DEADLINE", 300)
    files, messages = fetch(qt, server, "a.json")
    assert files == [] and len(messages) == 1 and "too slow" in messages[0]


def test_unannounced_size_is_bounded(qt, server, monkeypatch):
    sent = []

    def endless(handler):
        handler.send_response(200)
        handler.end_headers()  # The size is only known when the connection closes
        for _ in range(200):
            handler.wfile.write(bytes(1_000_000))
            sent.append(1)

    server.special["/a.json"] = endless
    monkeypatch.setattr(online, "LIMIT", 20_000)
    files, messages = fetch(qt, server, "a.json")
    assert files == [] and len(messages) == 1 and "too large" in messages[0]
    assert len(sent) < 100  # System buffers take some of it


def test_total_size_is_bounded(qt, server, monkeypatch):
    for name in ("a.json", "b.json"):
        (server.folder / name).write_bytes(b"x" * 15_000)
    monkeypatch.setattr(online, "LIMIT", 20_000)
    files, messages = fetch(qt, server, "a.json", "b.json")
    assert [name for name, _ in files] == ["a.json"] and len(messages) == 1 and "too large" in messages[0]


def test_redirect_is_refused(qt, server):
    def redirect(handler):
        handler.send_response(302)
        handler.send_header("Location", "/other/b.json")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    server.special["/a.json"] = redirect
    files, messages = fetch(qt, server, "a.json")
    assert files == [] and len(messages) == 1
    assert [path for path, _ in server.requests] == ["/a.json"]


def test_one_request_at_a_time(qt, server):
    active, peak = [], []

    def answer(handler):
        active.append(1)
        peak.append(len(active))
        sleep(0.05)
        active.pop()
        handler.send_response(200)
        handler.send_header("Content-Length", "2")
        handler.end_headers()
        handler.wfile.write(b"{}")

    names = ["c.json", "a.json", "b.json"]
    server.special.update({f"/{name}": answer for name in names})
    files, messages = fetch(qt, server, *names)
    assert [name for name, _ in files] == names and messages == [] and max(peak) == 1


def test_compression_is_not_requested(qt, server):
    (server.folder / "a.json").write_bytes(b"{}")
    assert fetch(qt, server, "a.json") == ([("a.json", b"{}")], [])
    assert server.requests[0][1]["Accept-Encoding"] == "identity"


def test_secure_connection_error_is_explained(qt, server):
    server.base = server.base.replace("http:", "https:")  # The server answers without TLS
    files, messages = fetch(qt, server, "a.json")
    assert files == [] and len(messages) == 1 and "secure connection" in messages[0]


def test_restart_after_cancel(qt, server):
    for name in ("a.json", "b.json"):
        (server.folder / name).write_bytes(name.encode())
    source, files, messages = Source(server.base), [], []
    source.received.connect(lambda name, raw: files.append((name, raw)))
    source.failed.connect(messages.append)
    source.get("a.json")
    source.stop()
    source.get("b.json")
    wait(qt, lambda: files)
    for _ in range(20):
        qt.processEvents()
    assert files == [("b.json", b"b.json")] and messages == []


def test_closing_stops_the_download(window, qt, published):
    dialog = OnlineDialog(window, window.settings, Source(published.base))
    dialog.reject()
    assert dialog.source.reply is None
    for _ in range(20):
        qt.processEvents()
    assert not dialog.collections


ROW = {"name": "North", "file": "north.json", "microscopes": ["Alpha"], "profiles": 1, "sha256": "a" * 64}


def test_index_needs_a_digest_and_distinct_files():
    without = {key: value for key, value in ROW.items() if key != "sha256"}
    many = [ROW | {"file": f"{n}.json"} for n in range(201)]
    assert len(parse_index(json.dumps({"version": 1, "collections": many[:200]}).encode())) == 200
    for rows in ([without], [ROW, ROW], many):
        with pytest.raises(ValueError, match="damaged"):
            parse_index(json.dumps({"version": 1, "collections": rows}).encode())


@pytest.mark.parametrize("change", [
    {"file": "../secret.json"}, {"file": "https://example.org/a.json"}, {"file": INDEX}, {"file": "a.txt"},
    {"name": " "}, {"microscopes": "Alpha"}, {"microscopes": [1]}, {"profiles": 0}, {"profiles": True},
    {"sha256": None}, {"sha256": "ab"}, {"sha256": "A" * 64}, {"sha256": 1}])
def test_index_refuses_anything_unexpected(change):
    row = ROW
    assert parse_index(json.dumps({"version": 1, "collections": [row]}).encode())
    with pytest.raises(ValueError, match="damaged"):
        parse_index(json.dumps({"version": 1, "collections": [row | change]}).encode())


def test_names_that_differ_only_in_case_keep_one_order():
    """The list and a later download come from different runs, which must agree."""
    names = ["ZEN", "ZEn", "ZeN", "Zen", "zEN", "zEn", "zeN", "zen"]
    library = Settings(profiles=tuple(checked("Low", instrument=name) for name in reversed(names)))
    assert describe("a.json", b"", library).microscopes == tuple(names)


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
