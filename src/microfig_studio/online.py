"""Published collections: their list, their checks and a downloader that runs only on request."""

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from PySide6.QtCore import QCoreApplication, QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxyFactory, QNetworkReply, QNetworkRequest

from .calibration import CalibrationProfile
from .profiles import IMPORT_RECORDS, LIMIT, Settings, _once, decode_import

ONLINE = "https://raw.githubusercontent.com/j-y26/microfig_studio/master/profiles/"
INDEX = "index.json"
INDEX_VERSION = 1
TIMEOUT = 15_000  # Milliseconds without any data
DEADLINE = 60_000  # Milliseconds for everything the user chose
BUFFER = 65_536  # Bytes that Qt may hold before the app reads them
COLLECTIONS = 200  # In one list
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.json")  # Never a path


@dataclass(frozen=True)
class Collection:
    name: str
    file: str
    microscopes: tuple[str, ...]
    profiles: int
    sha256: str  # Of the file as published


def describe(file: str, raw: bytes, library: Settings) -> Collection:
    """What the list says about a file. Publishing writes it and a download must repeat it."""
    found = {p.collection for p in library.profiles}
    if len(found) != 1 or not next(iter(found)).strip():
        raise ValueError("export exactly one named collection per file.")
    scopes = sorted({p.instrument for p in library.profiles if p.instrument}, key=lambda s: (s.casefold(), s))
    return Collection(*found, file, tuple(scopes), len(library.profiles), sha256(raw).hexdigest())


def check(listed: Collection, raw: bytes) -> Settings:
    """Read a downloaded file only if it is the one that was listed."""
    if sha256(raw).hexdigest() != listed.sha256:
        # GitHub can serve the list and a file from different moments for a few minutes.
        raise ValueError("It changed since the list was loaded. Try again in a few minutes.")
    library = decode_import(raw)
    if describe(listed.file, raw, library) != listed:
        raise ValueError("It does not match the list.")
    return library


def distinct(libraries: dict[str, Settings]):
    """Refuse a profile in two files, and a preset that differs between them."""
    seen = {}
    for file, library in libraries.items():
        for item in library.profiles + library.presets:
            other, same = seen.setdefault(item.profile_id, (file, item))
            if other == file:
                continue
            if isinstance(item, CalibrationProfile):
                raise ValueError(f"{file}: {library.title(item)} is also in {other}.")
            if item != same:
                raise ValueError(f"{file}: {item.name} differs from the one in {other}.")


def combine(libraries: dict[str, Settings]) -> Settings:
    """Join the chosen collections for one import preview."""
    if sum(len(x.profiles) + len(x.presets) for x in libraries.values()) > IMPORT_RECORDS:
        raise ValueError(f"Choose fewer collections. One import holds up to {IMPORT_RECORDS:,} profiles and presets.")
    distinct(libraries)
    result = Settings()
    for library in libraries.values():
        result = result.merge(library)
    return result


def parse_index(raw: bytes) -> tuple[Collection, ...]:
    """Validate the whole list before offering any of it."""
    try:
        data = json.loads(raw, object_pairs_hook=_once)
        if type(data["version"]) is not int or data["version"] != INDEX_VERSION:
            raise ValueError("It needs a newer version of MicroFig Studio.")
        result = []
        for row in data["collections"]:
            scopes = row["microscopes"]
            if (not isinstance(row["name"], str) or not row["name"].strip()
                    or not isinstance(row["file"], str) or not FILE.fullmatch(row["file"]) or row["file"] == INDEX
                    or not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes)
                    or type(row["profiles"]) is not int or row["profiles"] < 1
                    or not isinstance(row["sha256"], str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"])):
                raise ValueError("Invalid collection.")
            result.append(Collection(row["name"], row["file"], tuple(scopes), row["profiles"], row["sha256"]))
        if len(result) > COLLECTIONS or len({c.file for c in result}) < len(result):
            raise ValueError("Too many or repeated collections.")
        return tuple(result)
    except (AttributeError, KeyError, TypeError, RecursionError, ValueError) as exc:
        detail = str(exc) if "newer version" in str(exc) else "It is damaged."
        raise ValueError(f"The online list cannot be read. {detail}") from exc


def build_index(folder: Path) -> tuple[bytes, list[str]]:
    """Check every collection in a folder and describe them. Returns the index and warnings."""
    rows, warnings, names, libraries = [], [], set(), {}
    for path in sorted(Path(folder).glob("*.json"), key=lambda p: p.name.casefold()):
        if path.name == INDEX:
            continue
        where = path.name

        def refuse(reason):
            raise ValueError(f"{where}: {reason}")

        if not FILE.fullmatch(where):
            refuse("use only letters, digits, dots, dashes and underscores in the file name.")
        raw = path.read_bytes()
        if len(raw) > LIMIT:
            refuse("the file is too large.")
        try:
            library = decode_import(raw)
            private = json.loads(raw).keys() & {"output_folder", "last_profile", "appearance"}
            row = None if private else describe(where, raw, library)
        except ValueError as exc:
            refuse(str(exc))
        if private:
            refuse("this is a settings file. Export the collection from the app instead.")
        if row.name.casefold() in names:
            refuse(f"another file already holds {row.name}.")
        names.add(row.name.casefold())
        libraries[where] = library
        for item in library.profiles:
            if "placeholder" in f"{item.name} {item.source} {item.notes} {item.configuration}".casefold():
                refuse(f"{library.title(item)} is a placeholder.")
            if item.verified_on is None or re.search(r"not\b.*\bverified", item.source, re.I):
                warnings.append(f"{where}: {library.title(item)} has no verification date or is marked as not verified.")
            if item.fingerprint is None:
                warnings.append(f"{where}: {library.title(item)} cannot recognise images.")
        rows.append(asdict(row))
    distinct(libraries)
    text = json.dumps({"version": INDEX_VERSION, "collections": rows}, indent=2, ensure_ascii=False) + "\n"
    parse_index(text.encode())
    return text.encode(), warnings


def network():
    """One manager for the whole session. Qt on Windows can crash if it is destroyed after a download."""
    app = QCoreApplication.instance()
    manager = app.findChild(QNetworkAccessManager)
    if manager is None:
        QNetworkProxyFactory.setUseSystemConfiguration(True)  # Many institutions need their proxy
        manager = QNetworkAccessManager(app)
    return manager


class Source(QObject):
    """Fetch small files by name, one at a time. The request carries no information about the user or library."""

    received = Signal(str, bytes)
    failed = Signal(str)

    def __init__(self, base, parent=None):
        super().__init__(parent)
        self.base = base
        self.names, self.reply, self.raw, self.left = [], None, b"", 0
        self.timer = QTimer(self, singleShot=True)
        self.timer.timeout.connect(lambda: self.fail("The download was too slow. Try again later."))

    def get(self, *names):
        """Fetch files in order. They share one limit for size and one for time."""
        self.stop()
        self.names, self.left = list(names), LIMIT
        self.timer.start(DEADLINE)
        self.next()

    def next(self):
        name = self.names.pop(0)
        request = QNetworkRequest(QUrl(self.base + name))
        request.setTransferTimeout(TIMEOUT)
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        request.setAttribute(QNetworkRequest.Http2AllowedAttribute, False)  # Small files gain nothing from it
        # Replace the defaults, which would add the system language and ask for compressed data.
        request.setRawHeader(b"User-Agent", b"MicroFig-Studio")
        request.setRawHeader(b"Accept-Language", b"*")
        request.setRawHeader(b"Accept-Encoding", b"identity")
        reply = network().get(request)
        reply.setReadBufferSize(BUFFER)  # The server waits while the app reads
        self.reply, self.raw = reply, b""
        reply.readyRead.connect(lambda: self.read(reply))
        reply.finished.connect(lambda: self.finish(name, reply))

    def read(self, reply):
        if reply is not self.reply:
            return  # Stopped
        self.raw += bytes(reply.readAll())
        if len(self.raw) > self.left:
            self.fail("The download was stopped because it is too large.")

    def finish(self, name, reply):
        self.read(reply)
        if reply is not self.reply:
            return
        error, status = reply.error(), reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        if error != QNetworkReply.NoError or status != 200:
            self.fail(
                "The online profiles were not found. Try again later." if status == 404 else
                f"The server answered with an error ({status}). Try again later." if status and status >= 400 else
                "The secure connection could not be verified. Your network may be intercepting it."
                if error == QNetworkReply.SslHandshakeFailedError else
                "The download was too slow. Try again later." if error == QNetworkReply.OperationCanceledError else
                "Could not reach GitHub. Check the internet connection." if error != QNetworkReply.NoError else
                "The server gave an unexpected answer. Try again later.")
            return
        self.reply = None
        reply.deleteLater()
        self.left -= len(self.raw)
        more = bool(self.names)
        if not more:
            self.timer.stop()
        self.received.emit(name, self.raw)
        if more and self.names:  # The receiver may have stopped the rest
            self.next()

    def fail(self, text):
        self.stop()
        self.failed.emit(text)

    def stop(self):
        self.timer.stop()
        reply, self.reply, self.names = self.reply, None, []
        if reply:
            reply.abort()
            reply.deleteLater()
