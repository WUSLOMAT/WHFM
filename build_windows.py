"""Build the WHFM ZIP on Windows with a Windows x64 runtime and a macOS preview launcher."""

import argparse
import hashlib
from io import BytesIO
from pathlib import Path, PurePosixPath
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from whfm import __version__, texts
from whfm.distribution import PROGRAM
from desktop import build as desktop

ROOT = Path(__file__).resolve().parent
DOCS = ("README.md", "CHANGELOG.md", "TRANSLATING.md", "docs/guide.md", "docs/library.png", "docs/sharing.png",
        "desktop/README.md", "docs/macos.md", "PRIVACY.md", "THIRD_PARTY.md", "web/brand/README.md",
        *(f"docs/start/{language}.md" for language in ("es", "fr", "it", "nb", "pl", "pt-BR", "ru")))
# https://www.python.org/downloads/release/python-3153/
# https://pypi.org/project/pillow/12.3.0/#files
PYTHON = ("https://www.python.org/ftp/python/3.15.3/python-3.15.3-embed-amd64.zip",
          "7a81e95e5d28752c0a22b3eb6511738ce22749c78d58785bcd41678477b1be50")
PILLOW = ("https://files.pythonhosted.org/packages/3e/03/1846c49ba3b1d5550392a4bbd06d6fb4578e1cd91a803198b5c90f5f7d53/"
          "pillow-12.3.0-cp315-cp315-win_amd64.whl",
          "fa4ecea169a355be7a3ade2c783e2ed12f0e40d2c5621cda8b3297faf7fbb9f5")
CPYTHON = "https://raw.githubusercontent.com/python/cpython/v3.15.3/"
DEPS = "https://raw.githubusercontent.com/python/cpython-source-deps/"
# Preserve the license files inside both archives, plus Python's acknowledgements and component notices.
PILLOW_SOURCE = "https://raw.githubusercontent.com/python-pillow/Pillow/12.3.0/"
NOTICES = {
    "AOM.txt": (PILLOW_SOURCE + "wheels/dependency_licenses/AOM.txt", "60f3f7e003a4a7736aad7c008380fbfbcd3bf19544c589efebba824a2b9e145b"),
    "RAQM.txt": (PILLOW_SOURCE + "wheels/dependency_licenses/RAQM.txt", "bd20511a077235fa2c2eb45c0bc79da29f1f300bb2506faf26b1c6bd6246fd0c"),
    "LGPL-2.1.txt": ("https://raw.githubusercontent.com/fribidi/fribidi/v1.0.16/COPYING", "32434afcc8666ba060e111d715bfdb6c2d5dd8a35fa4d3ab8ad67d8f850d2f2b"),
    "fribidi-shim/fribidi.c": (PILLOW_SOURCE + "src/thirdparty/fribidi-shim/fribidi.c", "7e8cfa78dcd21cebeb0ad91c0cd23e0dba6496c0fbd66e1ec3d25c5b1b365d11"),
    "fribidi-shim/fribidi.h": (PILLOW_SOURCE + "src/thirdparty/fribidi-shim/fribidi.h", "1751c311ab8a3017e30cace05c48e08abe75a3597dd897c0f53d2dbee9293329"),
    "python.spdx.json": (PYTHON[0] + ".spdx.json", "7525b5159488197fee28d74baf85444bc4e94cd9edc8a74347f0427d81d4d330"),
    "python-acknowledgements.txt": (CPYTHON + "Doc/license.rst", "0d4c04850f7320219853c3c9d20cf9d2c6916524030e147f220f2b96b5ae8aeb"),
    "expat.txt": (CPYTHON + "Modules/expat/COPYING", "31b15de82aa19a845156169a17a5488bf597e561b2c318d159ed583139b25e87"),
    "hacl.txt": (CPYTHON + "Modules/_hacl/Hacl_Hash_SHA2.c", "f8af382de7e29a73c726f9c70770498ddd99e2c4702489ed6e634f0b68597c95"),
    "libtommath.txt": (DEPS + "tcl-9.0.5.0/libtommath/LICENSE", "2fa64b163659f41965c9815882a8296d3d03ff546b76153e11445f9bdecf955a"),
    "liblzma.txt": (DEPS + "xz-5.8.1.1/COPYING.0BSD", "54a423f7b2c890a1e4d6541f88f4e5702c0414988ba3f6247f4578d3b8bca5b7"),
    "mpdecimal.txt": (DEPS + "mpdecimal-4.0.0/COPYRIGHT.txt", "2713324211652ce4a60e6e21e54f9dc3004299e591b0933a352f1a89c5fb53c2"),
    "zlib-ng.txt": (DEPS + "zlib-ng-2.2.5/LICENSE.md", "6c9f0d975b41afaa34d22f55bb8986ce69e5cb7ad327cb2b28820cd425edf5ee"),
}
PIL_LICENSE = "pillow-12.3.0.dist-info/licenses/LICENSE"
PATHS = b"python315.zip\r\n.\r\n..\r\n"  # standard library, bundled native modules/Pillow, WHFM
ABOUT = """WHFM for Windows x64

WHFM code: see LICENSE in the application folder.
Microsoft WebView2 SDK: see licenses/WebView2-LICENSE.txt and licenses/WebView2-NOTICE.txt.
The WebView2 browser runtime is provided by Windows when available.
Python 3.15.3: see runtime/LICENSE.txt, including the Windows conditions.
The official Windows embeddable package is included with its module search
path adjusted to find WHFM. Interpreter binaries are unchanged.
Pillow 12.3.0 and its image libraries: see
runtime/pillow-12.3.0.dist-info/licenses/LICENSE.

This software is based in part on the work of the Independent JPEG Group.
Portions of this software are copyright © 2026 The FreeType Project
(https://freetype.org). All rights reserved. FreeType is used under the
FreeType Project License (FTL).
The TIFF component includes software developed by the University of
California, Berkeley.
For libaom and Raqm, see AOM.txt and RAQM.txt.
Pillow includes a shim that loads FriBidi dynamically (LGPL-2.1-or-later).
See LGPL-2.1.txt and the unmodified source files under fribidi-shim/.

Additional notices and Python's component inventory are in this directory.
SQLite is in the public domain (https://sqlite.org/copyright.html).
"""


def download(url, checksum):
    with urlopen(url, timeout=60) as response:
        data = response.read(32 * 1024 * 1024)
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ValueError(f"SHA-256 mismatch for {url}")
    return data


def prepare():
    if (ROOT / "requirements.txt").read_text().strip() != "Pillow==12.3.0":
        raise ValueError("Update the Windows wheel and its license path to match requirements.txt")
    if set(texts.TEXTS) != {p.stem for p in texts.LOCALES.glob("*.json")}:
        raise ValueError("Unreadable language file")
    files = {}
    for name in (*PROGRAM, *DOCS):
        source = ROOT / name
        if source.resolve() != source or not source.is_file():
            raise ValueError(f"Missing or redirected file: {name}")
        files[name] = source.read_bytes()
    if not files["start.command"].startswith(b"#!/bin/zsh") or b"\r" in files["start.command"]:
        raise ValueError("The Mac launcher needs a zsh shebang and LF line endings")
    files["START.txt"] = texts.start_guide("portable_guide").encode()
    files.update(desktop.build(download, __version__))
    for spec in (PYTHON, PILLOW):
        with ZipFile(BytesIO(download(*spec))) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                path = PurePosixPath(info.filename)
                name = "runtime/" + info.filename
                if path.is_absolute() or ".." in path.parts or ":" in name or "\\" in name or name in files:
                    raise ValueError(f"Unexpected file: {name}")
                files[name] = archive.read(info)
    for name in ("python.exe", "python315.dll", "python315.zip", "python315._pth", "LICENSE.txt", "PIL/Image.py", PIL_LICENSE):
        if not files.get("runtime/" + name):
            raise ValueError(f"Missing runtime file: {name}")
    files["runtime/python315._pth"] = PATHS
    files["licenses/README.txt"] = ABOUT.encode()
    for name, spec in NOTICES.items():
        data = download(*spec)
        if name == "hacl.txt":  # take only the MIT notice at the head of the bundled source
            data = data[:data.index(b"*/") + 2] + b"\n"
        files["licenses/" + name] = data
    return files


def build(output):
    output = output.expanduser().resolve()
    if output.is_relative_to(ROOT):
        raise ValueError("Choose an output directory outside the source tree")
    target = output / f"WHFM-{__version__}.zip"
    files = prepare()
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        draft = Path(temp) / (target.name + ".partial")
        with ZipFile(draft, "w") as archive:
            for name, data in sorted(files.items()):
                info = ZipInfo(name)
                if name == "start.command":
                    info.create_system = 3  # Store the executable flag for macOS extractors.
                    info.external_attr = 0o100755 << 16
                else:
                    info.create_system = 0
                archive.writestr(info, data, compress_type=ZIP_DEFLATED)
        with ZipFile(draft) as archive:
            if set(archive.namelist()) != files.keys() or archive.testzip() is not None:
                raise ValueError("ZIP verification failed")
            if "start.command" in files:
                launcher = archive.getinfo("start.command")
                if launcher.create_system != 3 or launcher.external_attr >> 16 != 0o100755:
                    raise ValueError("Mac launcher lost its executable flag")
        draft.replace(target)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path.home() / "WHFM-Fertig")
    path = build(parser.parse_args().output)
    print(path)
    print("SHA-256", hashlib.sha256(path.read_bytes()).hexdigest())
