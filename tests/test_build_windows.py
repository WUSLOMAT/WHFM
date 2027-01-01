"""The offline distribution uses pinned downloads and only the listed WHFM files."""

from hashlib import sha256
from io import BytesIO
from pathlib import Path
import posixpath
import re
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import build_windows as release
from whfm import texts


def archive(names):
    raw = BytesIO()
    with ZipFile(raw, "w") as package:
        for name in names:
            package.writestr(name, name.encode())
    return raw.getvalue()


class WindowsDownloadTest(unittest.TestCase):
    def test_download_checks_the_exact_bytes(self):
        digest = sha256(b"download").hexdigest()
        with patch.object(release, "urlopen", side_effect=[BytesIO(b"download"), BytesIO(b"damaged")]):
            self.assertEqual(release.download("example", digest), b"download")
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                release.download("example", digest)

    def test_output_must_be_separate_from_the_source_tree(self):
        with patch.object(release, "prepare") as prepare, self.assertRaisesRegex(ValueError, "outside"):
            release.build(release.ROOT / "output")
        prepare.assert_not_called()

    def test_only_the_verified_file_gets_the_zip_extension(self):
        with tempfile.TemporaryDirectory() as output, patch.object(release, "prepare", return_value={"example": b"data"}):
            with patch.object(Path, "replace", autospec=True) as publish:
                target = release.build(Path(output))
                draft, destination = publish.call_args.args
                self.assertEqual(draft.suffix, ".partial")
                self.assertEqual(destination, target)
                self.assertEqual(target.suffix, ".zip")

    def test_program_files_licenses_and_the_standalone_guide(self):
        python = ["python.exe", "python315.dll", "python315.zip", "python315._pth", "LICENSE.txt"]
        pillow = ["PIL/Image.py", release.PIL_LICENSE]
        downloads = {release.PYTHON: archive(python), release.PILLOW: archive(pillow)}
        downloads.update({spec: b"/* License */\nsource" for spec in release.NOTICES.values()})
        desktop = {name: name.encode() for name in release.desktop.OUTPUTS}
        with tempfile.TemporaryDirectory() as output, patch.object(release, "download", lambda *spec: downloads[spec]), \
                patch.object(release.desktop, "build", return_value=desktop):
            path = release.build(Path(output))
            self.assertEqual(path.name, f"WHFM-{release.__version__}.zip")
            with ZipFile(path) as package:
                expected = {*release.PROGRAM, *release.DOCS, "licenses/README.txt", *desktop}
                self.assertIn("WHFM.exe", package.namelist())
                self.assertIn("start.cmd", package.namelist())
                launcher = package.getinfo("start.command")
                self.assertEqual(launcher.create_system, 3)
                self.assertEqual(launcher.external_attr >> 16, 0o100755)
                self.assertEqual(package.read(launcher), (release.ROOT / "start.command").read_bytes())
                self.assertNotIn(b"\r", package.read(launcher))
                self.assertIn("docs/macos.md", package.namelist())
                self.assertIn("requirements.txt", package.namelist())
                self.assertIn("whfm/__main__.py", package.namelist())
                self.assertIn("web/index.html", package.namelist())
                self.assertIn("runtime/desktop/WebView2Loader.dll", package.namelist())
                expected.update("runtime/" + name for name in python + pillow)
                expected.update("licenses/" + name for name in release.NOTICES)
                self.assertEqual(set(package.namelist()), expected)
                self.assertFalse(any(name.startswith(("tests/", ".venv/", ".git/")) for name in expected))
                self.assertIn("LICENSE", package.namelist())
                self.assertIn("whfm/updates.py", package.namelist())
                self.assertIn("web/updates.js", package.namelist())
                for module in ("web/packs.js", "web/gallery.js", "whfm/packs.py", "whfm/gallery.py", "whfm/gallery_layout.py"):
                    self.assertIn(module, package.namelist())
                self.assertNotIn("WHFM-Daten.zip", package.namelist())
                # Who reads the documents from the ZIP follows their links there as well.
                documents = [name for name in package.namelist() if name.endswith(".md")]
                self.assertIn("docs/start/pt-BR.md", documents)
                for name in documents:
                    for link in re.findall(r"\]\((?!https?:|mailto:|#)([^)#]+)", package.read(name).decode()):
                        with self.subTest(document=name, link=link):
                            self.assertIn(posixpath.normpath(posixpath.join(posixpath.dirname(name), link)), package.namelist())
                self.assertEqual(package.read("runtime/python315._pth").splitlines(), [b"python315.zip", b".", b".."])
                self.assertEqual(package.read("licenses/hacl.txt"), b"/* License */\n")
                for credit in (b"Independent JPEG Group", b"FreeType Project", b"Berkeley", b"FriBidi", b"LGPL-2.1-or-later"):
                    self.assertIn(credit, package.read("licenses/README.txt"))
                guide = package.read("START.txt").decode()
                self.assertIn("start.command", guide)
                self.assertIn("docs/macos.md", guide)
                self.assertIn("https://support.apple.com/en-us/102445", package.read("docs/macos.md").decode())
                for language, words in texts.TEXTS.items():
                    for key in ("portable_guide", "start_guide"):
                        with self.subTest(language=language, guide=key):
                            if words.get(key):
                                for term in ("start.command", "Apple", "docs/macos.md"):
                                    self.assertIn(term, words[key])
                self.assertNotEqual(guide, texts.start_guide())
                for words in texts.TEXTS.values():
                    if words.get("portable_guide"):
                        self.assertIn(words["portable_guide"].strip(), guide)
            # A failed rebuild must preserve an existing download.
            original = path.read_bytes()
            downloads[release.PILLOW] = archive(["PIL/Image.py"])
            with self.assertRaisesRegex(ValueError, "Missing runtime file"):
                release.build(Path(output))
            self.assertEqual(path.read_bytes(), original)
