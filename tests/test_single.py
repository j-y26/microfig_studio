"""MicroFig runs once. A second start hands its files to the open window."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import numpy as np
import pytest
import tifffile as tif
from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QDialog

from microfig_studio.single import SingleInstance

SRC = Path(__file__).resolve().parents[1] / "src"
START = """
import os, sys, time
from pathlib import Path
from PySide6.QtCore import QCoreApplication
from microfig_studio.single import SingleInstance
app = QCoreApplication([])
one = SingleInstance(Path(sys.argv[1]))
"""

MAIN = """
import sys
from pathlib import Path
from microfig_studio.app import main
sys.exit(main(Path(sys.argv.pop(1))))
"""


def run(code, *args, **options):
    """Start a separate Python process, as a second launch would be."""
    env = {**os.environ, "PYTHONPATH": str(SRC), "PYTHONUTF8": "1"}
    if sys.platform != "win32":
        env["QT_QPA_PLATFORM"] = "offscreen"
    return subprocess.Popen([sys.executable, "-B", "-c", code, *map(str, args)], env=env, stdout=subprocess.PIPE,
                            text=True, encoding="utf-8", **options)


def until(qt, done, seconds=20):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "Timed out"
        qt.processEvents()
        time.sleep(0.01)


@pytest.fixture
def first(qt, tmp_path):
    one = SingleInstance(tmp_path / "settings")
    assert one.acquire()
    one.received = []
    one.opened.connect(one.received.append)
    yield one
    one.close()


def test_second_copy_hands_over(first, qt, tmp_path):
    folder = tmp_path / "原始 files"
    folder.mkdir()
    child = run(START + "print(one.acquire(), one.send(sys.argv[2:]))", tmp_path / "settings", "μ test.tif", cwd=folder)
    until(qt, lambda: child.poll() is not None)
    assert child.stdout.read().split() == ["False", "True"]
    until(qt, lambda: first.received)
    assert first.received == [[str((folder / "μ test.tif").resolve())]]


def test_two_starts_at_once(tmp_path):
    code = START + "print(one.acquire(), flush=True); time.sleep(3)"
    children = [run(code, tmp_path) for _ in range(2)]
    assert sorted(child.communicate(timeout=30)[0].strip() for child in children) == ["False", "True"]


def test_restart_after_a_crash(qt, tmp_path):
    child = run(START + "print(one.acquire(), flush=True); os._exit(1)", tmp_path)
    assert child.communicate(timeout=30)[0].strip() == "True"
    assert (tmp_path / "app.lock").exists()
    one = SingleInstance(tmp_path)
    assert one.acquire()
    one.close()


def test_no_answer(first, tmp_path):
    first.server.close()
    second = SingleInstance(tmp_path / "settings")
    start = time.monotonic()
    assert not second.acquire() and not second.send([], 300)
    assert time.monotonic() - start < 3


def test_unusable_folder_blocks_start(qt, tmp_path):
    (tmp_path / "file").write_text("")
    one = SingleInstance(tmp_path / "file" / "settings")
    with pytest.raises(OSError):
        one.acquire()
    assert not one.lock.isLocked() and not one.server.isListening()


def test_lock_permission_failure_blocks_start(qt, tmp_path, monkeypatch):
    one = SingleInstance(tmp_path)
    monkeypatch.setattr(one.lock, "tryLock", lambda timeout: False)
    monkeypatch.setattr(one.lock, "error", lambda: type(one.lock).PermissionError)
    with pytest.raises(OSError, match="Cannot lock"):
        one.acquire()
    assert not one.server.isListening()


def test_server_failure_releases_lock(qt, tmp_path, monkeypatch):
    one = SingleInstance(tmp_path)
    monkeypatch.setattr(one.server, "listen", lambda name: False)
    with pytest.raises(OSError, match="Cannot receive"):
        one.acquire()
    assert not one.lock.isLocked()


@pytest.mark.parametrize("message", [b"not JSON\n", b'{"a": 1}\n', b"[1]\n", b"\xff\n", b"x" * 1_100_000],
                         ids=["text", "object", "numbers", "bytes", "size"])
def test_bad_message(first, qt, message):
    socket = QLocalSocket()
    socket.connectToServer(first.name)
    assert socket.waitForConnected(2000)
    socket.write(message)
    until(qt, lambda: socket.state() == QLocalSocket.UnconnectedState)
    assert not first.received
    good = QLocalSocket()
    good.connectToServer(first.name)
    good.write(json.dumps(["a.tif"]).encode() + b"\n")
    until(qt, lambda: first.received)
    assert first.received == [["a.tif"]]


def test_main_starts_once(tmp_path):
    """The real entry point: the second start ends by itself and leaves the first one running."""
    one = run(MAIN, tmp_path)
    try:
        end = time.monotonic() + 30
        while not (tmp_path / "app.lock").exists():
            assert time.monotonic() < end and one.poll() is None
            time.sleep(0.05)
        assert run(MAIN, tmp_path).wait(timeout=30) == 0
        assert one.poll() is None
    finally:
        one.kill()
        one.communicate()


def test_main_keeps_every_letter(qt, first, tmp_path):
    """Qt alone turns letters outside the Windows code page into question marks."""
    names = ["Δ control.tif", "原始 a.tif", "µ.tif"]
    child = run(MAIN, tmp_path / "settings", "-style", "fusion", *names, cwd=tmp_path)
    until(qt, lambda: child.poll() is not None)
    assert child.returncode == 0
    assert first.received == [[str(tmp_path.resolve() / name) for name in names]]


@pytest.fixture
def tiff(tmp_path):
    path = tmp_path / "later.tif"
    tif.imwrite(path, np.zeros((64, 64), "u1"), metadata=None)
    return path


@pytest.mark.parametrize("maximized", [False, True])
def test_window_comes_forward(window, qt, tiff, maximized):
    if maximized:
        window.showMaximized()
    window.setWindowState(window.windowState() | Qt.WindowMinimized)
    qt.processEvents()
    window.arrive([str(tiff)])
    qt.processEvents()
    assert not window.isMinimized() and window.isMaximized() == maximized
    assert [e.info.path for e in window.workspace.entries] == [tiff.resolve()]
    window.arrive([])
    assert len(window.workspace.entries) == 1


def test_files_wait_for_the_dialog(window, qt, tiff):
    dialog = QDialog(window)
    dialog.open()
    qt.processEvents()
    window.arrive([str(tiff)])
    time.sleep(0.3)
    qt.processEvents()
    assert dialog.isVisible() and not window.workspace.entries
    dialog.close()
    until(qt, lambda: window.workspace.entries)
    assert window.image.info.path == tiff.resolve()
