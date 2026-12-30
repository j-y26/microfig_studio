"""Keep one MicroFig per user. A second start hands its files to the open window and ends."""

from hashlib import sha256
import json
from pathlib import Path
import sys
import time

from PySide6.QtCore import QLockFile, QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

LIMIT = 1_000_000  # Bytes of file paths in one message


class SingleInstance(QObject):
    """The lock decides who is first. The local connection only carries file paths."""

    opened = Signal(list)

    def __init__(self, folder: Path):
        super().__init__()
        self.path = Path(folder) / "app.lock"
        self.lock = QLockFile(str(self.path))
        self.lock.setStaleLockTime(0)  # Only a process that has ended loses its lock, however long it runs
        self.name = "microfig-" + sha256(str(self.path.absolute()).encode()).hexdigest()[:16]
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        self.server.newConnection.connect(self.welcome)

    def acquire(self) -> bool:
        """Return False only when another launch owns the lock and can receive paths."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.lock.tryLock(0):
            if self.lock.error() == QLockFile.LockFailedError:
                return False
            # An unlocked window would have an incomplete list of protected sources.
            raise OSError(f"Cannot lock {self.path}. Check the folder permissions.")
        QLocalServer.removeServer(self.name)  # Left behind by a crash
        if not self.server.listen(self.name):
            self.lock.unlock()
            raise OSError(f"Cannot receive files from other launches. {self.server.errorString()}")
        return True

    def send(self, paths, timeout_ms: int = 5000) -> bool:
        """Hand over the paths. False if the running copy does not confirm them in time."""
        if sys.platform == "win32":
            # Windows lets a program come forward only with permission from the one the user just started.
            from ctypes import windll
            windll.user32.AllowSetForegroundWindow(-1)
        end = time.monotonic() + timeout_ms / 1000

        def left():
            return max(1, round((end - time.monotonic()) * 1000))

        socket = QLocalSocket()
        socket.connectToServer(self.name)
        if not socket.waitForConnected(left()):
            return False
        # Resolve here, because the other copy may run in another folder.
        socket.write(json.dumps([str(Path(p).resolve()) for p in paths]).encode() + b"\n")
        while not socket.bytesAvailable() and time.monotonic() < end:
            if not socket.waitForReadyRead(left()):
                break
        return bytes(socket.readAll()) == b"ok"

    def welcome(self):
        while socket := self.server.nextPendingConnection():
            socket.disconnected.connect(socket.deleteLater)
            socket.readyRead.connect(lambda s=socket: self.read(s))
            self.read(socket)

    def read(self, socket):
        if not socket.canReadLine():
            if socket.bytesAvailable() > LIMIT:
                socket.abort()
            return
        try:
            paths = json.loads(bytes(socket.readLine()))
            if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
                raise ValueError("Expected a list of paths.")
        except (ValueError, RecursionError):
            socket.abort()
            return
        socket.write(b"ok")
        socket.waitForBytesWritten(1000)  # Confirm first. Opening large files can take longer.
        socket.disconnectFromServer()
        self.opened.emit(paths)

    def close(self):
        self.server.close()
        self.lock.unlock()
