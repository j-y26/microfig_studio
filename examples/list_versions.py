"""List the runtime and bundled library versions to compare with security notices. Uses no network."""

import platform
import ssl
import sys
from xml.parsers import expat
import zlib

import imagecodecs
from PySide6.QtCore import QCoreApplication, qVersion
from PySide6.QtNetwork import QSslSocket
import numpy
import shiboken6
import tifffile


def versions():
    app = QCoreApplication.instance() or QCoreApplication([])  # Qt loads its TLS plugins through it
    codecs = dict(part.strip().rsplit("-", 1) for part in imagecodecs.version().split(",") if "-" in part)
    return {
        "System": f"{platform.system()} {platform.release()} {platform.machine()}",
        "Python": sys.version.split()[0],
        "Expat": expat.EXPAT_VERSION.removeprefix("expat_"),
        "OpenSSL (Python)": ssl.OPENSSL_VERSION,
        "zlib (Python)": zlib.ZLIB_RUNTIME_VERSION,
        "Qt": qVersion(),
        "Shiboken": shiboken6.__version__,
        "TLS (Qt)": f"{QSslSocket.activeBackend()}, {QSslSocket.sslLibraryVersionString()}",
        "NumPy": numpy.__version__,
        "tifffile": tifffile.__version__,
        "imagecodecs": imagecodecs.__version__,
        # The codecs that MicroFig reads and writes. The wheel bundles many more.
        **{f"{name} (imagecodecs)": codecs.get(name, "unknown") for name in ("imcd", "zlib", "libdeflate")},
    }


if __name__ == "__main__":
    for name, version in versions().items():
        print(f"{name:26}{version}")
