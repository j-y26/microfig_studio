"""Collections published in the project's repository. Nothing is requested until the user asks."""

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

from PySide6.QtCore import QCoreApplication, QObject, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkProxyFactory, QNetworkReply, QNetworkRequest

from .profiles import decode

BASE = "https://raw.githubusercontent.com/j-y26/microfig_studio/master/profiles/"
INDEX = "index.json"
VERSION = 1
LIMIT = 5_000_000  # Bytes. A collection with thousands of profiles is far smaller.
TIMEOUT = 15_000  # Milliseconds without any data
FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.json")  # Never a path


@dataclass(frozen=True)
class Collection:
    name: str
    file: str
    microscopes: tuple[str, ...]
    profiles: int


def parse_index(raw: bytes) -> tuple[Collection, ...]:
    """Validate the whole list before offering any of it."""
    try:
        data = json.loads(raw)
        if type(data["version"]) is not int or data["version"] != VERSION:
            raise ValueError("It needs a newer version of MicroFig Studio.")
        result = []
        for row in data["collections"]:
            scopes = row["microscopes"]
            if (not isinstance(row["name"], str) or not row["name"].strip()
                    or not isinstance(row["file"], str) or not FILE.fullmatch(row["file"]) or row["file"] == INDEX
                    or not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes)
                    or type(row["profiles"]) is not int or row["profiles"] < 1):
                raise ValueError("Invalid collection.")
            result.append(Collection(row["name"], row["file"], tuple(scopes), row["profiles"]))
        return tuple(result)
    except (AttributeError, KeyError, TypeError, RecursionError, ValueError) as exc:
        detail = str(exc) if "newer version" in str(exc) else "It is damaged."
        raise ValueError(f"The online list cannot be read. {detail}") from exc


def build_index(folder: Path) -> tuple[bytes, list[str]]:
    """Check every collection in a folder and describe them. Returns the index and warnings."""
    rows, warnings, names, ids = [], [], set(), {}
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
            library = decode(raw)
            private = json.loads(raw).keys() & {"output_folder", "last_profile", "appearance"}
        except ValueError as exc:
            refuse(str(exc))
        if private:
            refuse("this is a settings file. Export the collection from the app instead.")
        found = {p.collection for p in library.profiles}
        if len(found) != 1 or not next(iter(found)).strip():
            refuse("export exactly one named collection per file.")
        name, = found
        if name.casefold() in names:
            refuse(f"another file already holds {name}.")
        names.add(name.casefold())
        for item in library.profiles:
            if item.profile_id in ids:
                refuse(f"{library.title(item)} is also in {ids[item.profile_id]}.")
            ids[item.profile_id] = where
            if "placeholder" in f"{item.name} {item.source} {item.notes} {item.configuration}".casefold():
                refuse(f"{library.title(item)} is a placeholder.")
            if item.verified_on is None or re.search(r"not\b.*\bverified", item.source, re.I):
                warnings.append(f"{where}: {library.title(item)} has no verification date or is marked as not verified.")
            if item.fingerprint is None:
                warnings.append(f"{where}: {library.title(item)} cannot recognise images.")
        scopes = sorted({p.instrument for p in library.profiles if p.instrument}, key=str.casefold)
        rows.append(asdict(Collection(name, where, tuple(scopes), len(library.profiles))))
    text = json.dumps({"version": VERSION, "collections": rows}, indent=2, ensure_ascii=False) + "\n"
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
    """Fetch small files by name. The request carries no information about the user or library."""

    received = Signal(str, bytes)
    failed = Signal(str)

    def __init__(self, base=BASE, parent=None):
        super().__init__(parent)
        self.base = base
        self.replies = set()

    def get(self, name):
        request = QNetworkRequest(QUrl(self.base + name))
        request.setTransferTimeout(TIMEOUT)
        request.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.SameOriginRedirectPolicy)
        # Replace the defaults, which would add the system language.
        request.setRawHeader(b"User-Agent", b"MicroFig-Studio")
        request.setRawHeader(b"Accept-Language", b"*")
        reply = network().get(request)
        self.replies.add(reply)
        reply.downloadProgress.connect(lambda size, _: size > LIMIT and reply.abort())
        reply.finished.connect(lambda: self.finish(name, reply))

    def finish(self, name, reply):
        if reply not in self.replies:
            return  # Stopped by the user
        self.replies.discard(reply)
        error, raw = reply.error(), bytes(reply.readAll())
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        reply.deleteLater()
        if error == QNetworkReply.NoError and len(raw) <= LIMIT:
            self.received.emit(name, raw)
            return
        self.stop()
        self.failed.emit(
            "The online profiles were not found. Try again later." if status == 404 else
            f"The server answered with an error ({status}). Try again later." if status and status >= 400 else
            "The download was stopped because the file is too large or the connection stalled."
            if error in (QNetworkReply.NoError, QNetworkReply.OperationCanceledError) else
            "Could not reach GitHub. Check the internet connection.")

    def stop(self):
        replies, self.replies = self.replies, set()
        for reply in replies:
            reply.abort()
            reply.deleteLater()
