"""The update that start.command on macOS installs next to itself, with made-up releases, a stand-in for GitHub and no dialog."""

from email.message import Message
import hashlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import test_desktop_service as desktop
import test_workflow as fixtures
from whfm import __version__, program_update, texts, updates
from whfm.library import Library, LibraryError
from whfm.server import DesktopServer, Server

REPOSITORY = "WUSLOMAT/WHFM"
LATEST = f"https://api.github.com/repos/{REPOSITORY}/releases/latest"
STORE = "https://release-assets.githubusercontent.com/made-up"
NEW = "98.7.6"


setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


def contents(version=NEW, **changes):
    files = {"start.command": "#!/bin/zsh -f\n", "requirements.txt": "Pillow==12.3.0\n", "whfm/__main__.py": "print('new')\n",
             "whfm/__init__.py": f'"""WHFM."""\n\n__version__ = "{version}"\n', "web/index.html": "<p>new</p>", "web/app.js": "// new\n"}
    files.update(changes)
    return files


def release_zip(files, kinds=()):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in files.items() if isinstance(files, dict) else files:
            info = ZipInfo("placeholder")
            info.filename = name  # as it is, also with a backslash on Windows
            info.create_system = 3
            info.external_attr = dict(kinds).get(name, 0o100755 if name == "start.command" else 0) << 16
            archive.writestr(info, data, compress_type=ZIP_DEFLATED)
    return stream.getvalue()


class GitHub:
    """Answers the addresses of one release and keeps every request."""

    def __init__(self, data, version=NEW):
        self.data, self.tag, self.requests = data, "v" + version, []
        self.name = f"WHFM-{version}.zip"
        self.download = f"https://github.com/{REPOSITORY}/releases/download/{self.tag}/{self.name}"
        self.asset = {"name": self.name, "state": "uploaded", "size": len(data), "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                      "browser_download_url": self.download}
        self.release = {"tag_name": self.tag, "draft": False, "prerelease": False, "assets": [self.asset]}
        self.redirects = {self.download: STORE}
        self.before = lambda url: None

    def __call__(self, *handlers):
        assert handlers == (updates.NoRedirects,)
        return self

    def open(self, request, timeout):
        updates.request_allowed.get()()
        url = request.full_url
        self.requests.append(url)
        self.before(url)
        if url in self.redirects:
            headers = Message()
            headers["Location"] = self.redirects[url]
            raise HTTPError(url, 302, "Found", headers, BytesIO())
        return BytesIO(json.dumps(self.release).encode() if url == LATEST else self.data)


class UpdateFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-program-")
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name).resolve() / "Мои Programme"
        self.root = self.parent / f"WHFM-{__version__}"
        self.target = self.parent / f"WHFM-{NEW}"
        self.copy(self.root, __version__)
        self.github = GitHub(release_zip(contents()))
        self.answers, self.questions, self.commands = [True], [], []
        self.starter = lambda folder: (0, "--no-browser", "")
        for patch in (mock.patch.object(program_update, "run", self.run_program), mock.patch.object(program_update, "prepare_python"),
                      mock.patch.dict(os.environ, {program_update.START_HOME: str(self.parent), "HOME": str(self.parent / "profile")})):
            patch.start()
            self.addCleanup(patch.stop)
        self.python = program_update.prepare_python
        self.connect()

    def connect(self):
        patch = mock.patch.object(program_update, "build_opener", self.github)
        patch.start()
        self.addCleanup(patch.stop)
        self.updates = updates.UpdateCheck(REPOSITORY, True)
        self.updates.status = "available"
        self.updates.release = {"version": NEW, "url": f"https://github.com/{REPOSITORY}/releases/tag/v{NEW}",
                                "download_size": self.github.asset["size"]}
        self.program = program_update.ProgramUpdate(self.updates, self.root)

    def copy(self, folder, version, **changes):
        for name, data in contents(version, **changes).items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data.encode())

    def run_program(self, command, check=program_update.nothing, *, seconds, env=None):
        self.commands.append((command, env))
        if command[0] != program_update.DIALOG:
            return self.starter(Path(command[0]).parent)
        self.questions.append(command[-4:])
        answer = self.answers.pop(0)
        check()
        return {True: (0, "yes\n", ""), False: (1, "", "execution error: User canceled. (-128)"), "late": (0, "no\n", ""),
                None: (1, "", "execution error: No user interaction allowed. (-1713)")}[answer]

    def finish(self, language="en"):
        self.program.start(language)
        self.program.thread.join(20)
        self.assertFalse(self.program.thread.is_alive())
        return self.program.snapshot()

    def files(self, folder):
        return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    def untouched(self, *also):
        self.assertEqual({path.name for path in self.parent.iterdir()}, {self.root.name, *also})
        self.assertEqual(self.files(self.root), {name: data.encode() for name, data in contents(__version__).items()})


class InstallTest(UpdateFixture):
    def test_a_confirmed_release_lands_next_to_this_copy_and_only_then_restarts(self):
        with self.assertRaises(LibraryError):
            self.program.accept_restart()
        state = self.finish("de")
        self.assertEqual(state, {"phase": "ready", "version": NEW, "folder": str(self.target), "previous": str(self.root)})
        self.assertEqual(self.files(self.target), {name: data.encode() for name, data in contents().items()})
        if os.name != "nt":
            self.assertTrue(os.access(self.target / "start.command", os.X_OK))
            self.assertFalse(os.access(self.target / "web/app.js", os.X_OK))
        self.untouched(self.target.name)
        self.assertEqual(self.github.requests, [LATEST, self.github.download, STORE])
        (text, title, cancel, button), = self.questions
        self.assertEqual((title, cancel, button), ("WHFM", texts.text("de", "cancel"), texts.text("de", "program_confirm_button")))
        for part in (NEW, "github.com/" + REPOSITORY, str(self.target), "SHA-256"):
            self.assertIn(part, text)
        self.assertNotIn("{", text)
        self.assertNotIn(texts.text("de", "program_confirm_existing"), text)
        (probe, env), = [item for item in self.commands if item[0][0] != program_update.DIALOG]
        self.assertEqual(probe, [str(self.target / "start.command"), "--help"])
        self.assertEqual(env["HOME"], str(self.parent))
        self.assertNotIn(program_update.START_HOME, env)
        self.program.start("de")  # a second click finds the finished copy
        self.assertEqual((self.program.snapshot(), len(self.questions)), (state, 1))
        self.assertEqual(self.program.accept_restart(), {"version": NEW, "folder": str(self.target), "previous": str(self.root)})
        self.assertEqual(self.program.restart.folder, self.target)

    def test_nothing_is_requested_before_the_dialog_says_yes(self):
        for answer, phase in ((False, "idle"), ("late", "idle"), (None, "unavailable")):
            with self.subTest(answer=answer):
                self.answers = [answer]
                self.assertEqual(self.finish()["phase"], phase)
                self.assertEqual(self.github.requests, [])
                self.untouched()
                with self.assertRaises(LibraryError):
                    self.program.accept_restart()
        self.program.start("en")  # no dialog on this Mac: the page keeps the link and asks nothing in its place
        self.assertEqual((self.program.snapshot()["phase"], len(self.questions)), ("unavailable", 3))

    def test_an_unknown_language_asks_in_english(self):
        for language in ("xx", None, ["de"], '" & (do shell script "id") & "'):
            with self.subTest(language=language):
                self.answers = [False]
                self.finish(language)
                self.assertEqual(self.questions[-1][3], texts.text("en", "program_confirm_button"))

    def test_a_release_that_differs_from_the_dialog_is_not_installed(self):
        good = self.github
        other = release_zip(contents(**{"web/app.js": "// other\n"}))
        for change in ({"tag_name": "v98.7.7"}, {"draft": True}, {"prerelease": True}, {"assets": []}, {"assets": [good.asset] * 2},
                       *({"assets": [{**good.asset, **asset}]} for asset in
                         ({"size": 5}, {"digest": None}, {"digest": "sha256:" + "0" * 64}, {"state": "new"}, {"browser_download_url": STORE}))):
            with self.subTest(change=change):
                self.github = GitHub(good.data)
                self.github.release.update(change)
                self.answers = [True]
                self.connect()
                state = self.finish()
                self.assertEqual((state["phase"], state["error"]), ("failed", "program_changed"))
                self.untouched()
        for data in (other, good.data[:-1], good.data + b"x", b""):
            with self.subTest(length=len(data)):
                self.github = GitHub(good.data)
                self.github.data = data
                self.answers = [True]
                self.connect()
                self.assertEqual(self.finish()["error"], "program_changed")
                self.untouched()

    def test_redirects_lead_only_to_the_download_hosts_of_github(self):
        for url in ("http://release-assets.githubusercontent.com/x", "https://example.com/x", "https://github.com/x", "/relative",
                    "https://release-assets.githubusercontent.com:444/x", "https://me@release-assets.githubusercontent.com/x", ""):
            with self.subTest(url=url):
                self.github.redirects = {self.github.download: url}
                self.github.requests.clear()
                self.answers = [True]
                self.assertEqual(self.finish()["error"], "program_changed")
                self.assertEqual(self.github.requests, [LATEST, self.github.download])
                self.untouched()
        self.github.redirects = {self.github.download: STORE, STORE: STORE + "/2", STORE + "/2": STORE + "/3"}
        self.answers = [True]
        self.assertEqual(self.finish()["error"], "program_unavailable")
        self.untouched()

    def test_a_zip_with_unexpected_names_or_files_leaves_nothing_behind(self):
        plain = contents()
        for name in ("../outside", "/absolute", "web/../../outside", "web\\outside", "C:/outside", "web//x", "web/", "web/x.", "web/ x", ".venv/bin/python",
                     ".VENV/bin/python", "newer-version.txt", "WEB/app.js", "web/APP.js", "web/app.js/x", "web", "Ä.txt", "x" * 151, "a/" * 20 + "x"):
            with self.subTest(name=name):
                self.check_refused([*plain.items(), (name, "x")])
        for missing in plain:
            with self.subTest(missing=missing):
                self.check_refused({name: data for name, data in plain.items() if name != missing})
        self.check_refused(contents("98.7.5"))
        self.check_refused(plain, {"web/app.js": 0o120777})
        with mock.patch.object(program_update, "MAX_FILES", 5):
            self.check_refused(plain)
        with mock.patch.object(program_update, "MAX_UNPACKED", 50):
            self.check_refused(plain)

    def check_refused(self, files, kinds=()):
        self.github = GitHub(release_zip(files, kinds))
        self.answers = [True]
        self.connect()
        state = self.finish()
        self.assertEqual((state["phase"], state["error"]), ("failed", "program_changed"))
        self.untouched()

    def test_a_folder_already_there_is_taken_only_if_it_holds_this_release(self):
        self.copy(self.target, NEW)
        (self.target / ".DS_Store").write_bytes(b"Finder")
        (self.target / ".venv/bin").mkdir(parents=True)
        (self.target / ".venv/bin/python").write_bytes(b"prepared")
        before = {path: path.stat().st_mtime_ns for path in self.target.rglob("*")}
        self.assertEqual(self.finish()["phase"], "ready")
        self.assertIn(texts.text("en", "program_confirm_existing"), self.questions[0][0])
        self.assertEqual({path: path.stat().st_mtime_ns for path in self.target.rglob("*")}, before)
        self.untouched(self.target.name)
        for name, data in (("web/app.js", "// changed\n"), ("json.py", "print('loaded instead of the library')\n"), ("web/app.js", None)):
            with self.subTest(name=name, data=data):
                original = (self.target / name).read_bytes() if (self.target / name).exists() else None
                if data is None:
                    (self.target / name).unlink()
                else:
                    (self.target / name).write_text(data)
                files = self.files(self.target)
                self.answers = [True]
                self.connect()
                state = self.finish()
                self.assertEqual((state["error"], state["values"]), ("program_folder", {"path": str(self.target)}))
                self.assertEqual(self.files(self.target), files)
                self.untouched(self.target.name)
                if original is None:
                    (self.target / name).unlink()
                else:
                    (self.target / name).write_bytes(original)

    def test_cancel_and_withdrawn_consent_stop_every_step_without_leftovers(self):
        def withdraw():
            self.updates.configure(False)

        def other_release():
            self.updates.release = {**self.updates.release, "version": "98.7.7", "url": self.updates.release["url"] + "7"}
        for act in (lambda: self.program.cancel(), withdraw, other_release):
            for moment in (LATEST, self.github.download, STORE, "starter"):
                with self.subTest(moment=moment, act=act):
                    self.answers = [True]
                    self.connect()
                    self.github.before = lambda url: act() if url == moment else None
                    self.starter = lambda folder: (act() if moment == "starter" else None, (0, "", ""))[1]
                    self.assertEqual(self.finish()["phase"], "idle")
                    with self.assertRaises(LibraryError):
                        self.program.accept_restart()
                    if moment == "starter":  # complete and checked; the next update takes it
                        self.untouched(self.target.name)
                        for path in sorted(self.target.rglob("*"), reverse=True):
                            path.unlink() if path.is_file() else path.rmdir()
                        self.target.rmdir()
                    self.untouched()

    def test_a_later_check_that_only_fails_does_not_stop_the_download(self):
        def fail(url):
            self.updates.status, self.updates.release = "unavailable", None
        self.github.before = fail
        self.assertEqual(self.finish()["phase"], "ready")

    def test_a_copy_that_cannot_start_never_replaces_this_one(self):
        self.starter = lambda folder: (1, "", "Traceback\n  a long way\n\nInstall Python 3.14 or newer.\n")
        with mock.patch("sys.stderr") as terminal:
            state = self.finish()
        self.assertIn("a long way", "".join(str(call.args[0]) for call in terminal.write.call_args_list))
        self.assertEqual((state["phase"], state["error"], state["values"]), ("failed", "program_python", {"detail": "Install Python 3.14 or newer."}))
        with self.assertRaises(LibraryError):
            self.program.accept_restart()

    def test_an_environment_that_cannot_be_used_is_named_with_its_reason(self):
        printed = ("WHFM macOS preview. Use synthetic data only. Test home = /Users/x\nWHFM needs Pillow 12.3.0 with ImageCms and WebP.\n"
                   "Set up .venv in the WHFM folder and download Pillow if needed? [y/N]\nSetup cancelled. See docs/macos.md for manual setup.\n")
        self.starter = lambda folder: (1, "", printed)
        environment = self.target / ".venv"

        def there(made):
            def prepare(folder, confirm, check):
                environment.mkdir(exist_ok=True)
                return made
            return prepare
        for made, error in ((False, "program_environment"), (True, "program_python")):
            with self.subTest(made=made), mock.patch("sys.stderr", StringIO()) as terminal:
                self.python.side_effect = there(made)
                self.answers = [True]
                state = self.finish()
                detail = "WHFM needs Pillow 12.3.0 with ImageCms and WebP."
                self.assertEqual((state["error"], state["values"]), (error, {"detail": detail, **({} if made else {"path": str(self.target)})}))
                self.assertIn("Setup cancelled", terminal.getvalue())
                self.assertEqual(environment.exists(), not made)  # only our own is cleared for the next try
                self.assertFalse((self.target / program_update.UNFINISHED).exists())

    def test_sizes_read_as_on_the_page(self):
        for language, size, expected in (("en", 590_261, "576.4 KB"), ("de", 590_261, "576,4 KB"), ("de", 21_989_685, "21,0 MB"), ("fr", 21_989_685, "21,0 Mo")):
            self.assertEqual(program_update.size_text(language, size), expected)

    def test_a_file_changed_after_the_check_stops_the_restart(self):
        self.finish()
        (self.target / "whfm/__main__.py").write_text("print('changed')\n")
        with self.assertRaises(LibraryError) as caught:
            self.program.accept_restart()
        self.assertEqual(caught.exception.code, "program_folder")
        self.assertIsNone(self.program.restart)
        self.assertEqual(self.program.snapshot()["phase"], "failed")

    def test_a_slow_line_has_time_and_shows_every_part(self):
        seen, clock = [], time.monotonic

        class Slow(BytesIO):
            def read(self, size=-1):
                raise AssertionError("waits until the whole block is there")

            def read1(self, size=-1):
                seen.append(self_.program.snapshot().get("count"))
                return super().read1(min(size, 100))
        self_ = self
        github = self.github
        original = github.open
        github.open = lambda request, timeout: Slow(github.data) if request.full_url == STORE else original(request, timeout)
        with mock.patch.object(program_update.time, "monotonic", lambda: clock() + 1000 * len(seen)):
            self.assertEqual(self.finish()["phase"], "ready")
        self.assertEqual(seen[:3], [0, 100, 200])

    def test_no_space_and_no_network_are_named(self):
        with mock.patch.object(program_update, "check_space", side_effect=LibraryError("share_space")):
            self.assertEqual(self.finish()["error"], "share_space")
        self.answers = [True]

        def offline(url):
            raise OSError("no route")
        self.github.before = offline
        self.assertEqual(self.finish()["error"], "program_unavailable")
        self.untouched()


class PythonTest(unittest.TestCase):
    """The environment of the new copy. Pillow comes from this one, here with a real venv and no network."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-python-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve() / "WHFM тест"
        self.folder.mkdir()
        self.pin = (Path(program_update.ROOT) / "requirements.txt").read_text()
        (self.folder / "requirements.txt").write_text(self.pin)
        self.asked = []
        self.environment = self.folder / ".venv"

    def prepare(self):
        program_update.prepare_python(self.folder, self.asked.append, program_update.nothing)

    def test_the_same_pillow_is_taken_over_without_a_question_or_pip(self):
        commands, real = [], program_update.run

        def watch(command, *args, **options):
            commands.append(command)
            return real(command, *args, **options)
        with mock.patch.object(program_update, "run", watch):
            self.prepare()
        self.assertEqual(self.asked, [])
        self.assertFalse(any("install" in command for command in commands))
        python = self.environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        check = "from PIL import ImageCms, features, __version__; print(__version__, features.check('webp'))"
        result = subprocess.run([python, "-I", "-B", "-c", check], capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(result.stdout.split(), [self.pin.strip().removeprefix("Pillow=="), "True"], result.stderr)
        before = (self.environment / "pyvenv.cfg").stat().st_mtime_ns
        self.assertEqual({path.name for path in self.folder.iterdir()}, {".venv", "requirements.txt"})
        self.prepare()  # there already: left as it is
        self.assertEqual((self.environment / "pyvenv.cfg").stat().st_mtime_ns, before)

    def test_another_pillow_asks_first_and_a_failure_leaves_no_half_environment(self):
        (self.folder / "requirements.txt").write_text("Pillow==98.7.6\n")

        class No(Exception):
            pass

        def refuse(version):
            self.asked.append(version)
            raise No
        with self.assertRaises(No):
            program_update.prepare_python(self.folder, refuse, program_update.nothing)
        self.assertEqual(self.asked, ["98.7.6"])
        self.assertFalse(self.environment.exists())
        commands = []

        def fail(command, *args, **options):
            commands.append(command)
            (self.environment / "half").write_text("x")
            return (1, "", "No matching distribution") if "pip" in command else (0, "", "")
        with mock.patch.object(program_update, "run", fail), self.assertRaises(LibraryError) as caught:
            self.prepare()
        self.assertEqual((caught.exception.code, caught.exception.values), ("program_python", {"detail": "No matching distribution"}))
        self.assertEqual(commands[-1][-1], "Pillow==98.7.6")
        self.assertIn("--only-binary=:all:", commands[-1])
        self.assertFalse(self.environment.exists())

    def test_a_stop_at_any_moment_does_not_block_the_next_update(self):
        class Stop(Exception):
            pass
        real, rmtree = program_update.run, program_update.shutil.rmtree

        def stop(command, *args, **options):
            result = real(command, *args, **options)
            steps.append(command)
            if len(steps) == last:
                raise Stop
            return result

        def while_copying():
            files = list(self.environment.rglob("PIL/*")) if len(steps) == 2 else []
            if last == 3 and len(files) > 5:
                raise Stop
        for last in (1, 2, 3):  # after venv, before the first file of Pillow, and amid its files
            steps = []
            with self.subTest(last=last), mock.patch.object(program_update, "run", stop), self.assertRaises(Stop):
                program_update.prepare_python(self.folder, self.asked.append, while_copying)
            self.assertEqual({path.name for path in self.folder.iterdir()}, {"requirements.txt"})

        def killed(command, *args, **options):  # the process ends here, and nothing is cleared up
            real(command, *args, **options)
            raise Stop
        with mock.patch.object(program_update, "run", killed), mock.patch.object(program_update.shutil, "rmtree"), self.assertRaises(Stop):
            self.prepare()
        self.assertTrue((self.folder / program_update.UNFINISHED).exists() and self.environment.exists())
        with mock.patch.object(program_update.shutil, "rmtree"), self.assertRaises(LibraryError) as caught:
            self.prepare()  # somebody still holds a file in it
        self.assertEqual(caught.exception.values, {"detail": str(self.environment)})
        self.assertTrue((self.folder / program_update.UNFINISHED).exists())
        self.assertIs(program_update.shutil.rmtree, rmtree)
        self.prepare()
        self.assertEqual({path.name for path in self.folder.iterdir()}, {".venv", "requirements.txt"})
        self.assertEqual(len(list(self.environment.rglob("PIL/Image.py"))), 1)

    @unittest.skipIf(os.name == "nt", "process groups")
    def test_a_stop_also_ends_what_the_program_started(self):
        alive = self.folder / "alive"
        child = f"import time, pathlib\nwhile True: pathlib.Path({str(alive)!r}).write_text(str(time.time())); time.sleep(.05)"
        command = [sys.executable, "-c", f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"]

        class Stop(Exception):
            pass

        def check():
            if alive.exists():
                raise Stop
        with self.assertRaises(Stop):
            program_update.run(command, check, seconds=30)
        last = alive.read_text()
        time.sleep(.5)
        self.assertEqual(alive.read_text(), last)

    def test_an_environment_made_by_hand_meanwhile_is_never_marked(self):
        (self.folder / "requirements.txt").write_text("Pillow==98.7.6\n")

        def by_hand(version):  # start.command sets up the same folder while the dialog waits
            self.environment.mkdir()
            (self.environment / "own").write_text("x")
        with self.assertRaises(FileExistsError):
            program_update.prepare_python(self.folder, by_hand, program_update.nothing)
        self.prepare()
        self.assertEqual((self.environment / "own").read_text(), "x")
        self.assertFalse((self.folder / program_update.UNFINISHED).exists())

    def test_a_changed_pillow_file_is_not_taken_over(self):
        real = Path.read_bytes
        version = self.pin.strip().removeprefix("Pillow==")
        self.assertTrue(program_update.pillow_files(version))
        self.assertIsNone(program_update.pillow_files("1.2.3"))
        with mock.patch.object(Path, "read_bytes", lambda path: real(path) + (b"#" if path.name == "Image.py" else b"")):
            self.assertIsNone(program_update.pillow_files(version))

    def test_requirements_beyond_pillow_are_left_to_the_user(self):
        for text in ("Pillow==12.3.0\nother==1.0.0\n", "Pillow>=12\n", ""):
            (self.folder / "requirements.txt").write_text(text)
            with self.subTest(text=text), self.assertRaises(LibraryError) as caught:
                self.prepare()
            self.assertEqual(caught.exception.code, "program_python")
        self.assertEqual(self.asked, [])


class NewestCopyTest(UpdateFixture):
    """Whoever opens the old starter later."""

    def setUp(self):
        super().setUp()
        self.executed = []

        def execute(path, arguments, env):
            self.executed.append((Path(path).parent.name, arguments[1:], env))
        patch = mock.patch.object(os, "execve", execute)
        patch.start()
        self.addCleanup(patch.stop)

    def note(self, folder, name):
        (folder / program_update.NOTE).write_text(name + "\n")

    def open(self, *arguments):
        self.executed.clear()
        with mock.patch("sys.stdout"), mock.patch("sys.stderr", StringIO()) as terminal:
            program_update.open_newest(list(arguments), self.root)
        self.terminal = terminal.getvalue()
        return [name for name, _, _ in self.executed]

    def test_a_running_copy_leaves_its_name_in_the_folder_it_came_from(self):
        self.copy(self.target, NEW)
        with mock.patch.dict(os.environ, {program_update.UPDATED_FROM: str(self.root)}):
            program_update.note_previous(self.target)
            self.assertNotIn(program_update.UPDATED_FROM, os.environ)
        self.assertEqual((self.root / program_update.NOTE).read_text(), self.target.name + "\n")
        self.assertEqual(self.open("--port", "5181"), [self.target.name])
        _, arguments, env = self.executed[0]
        self.assertEqual((arguments, env["HOME"]), (["--port", "5181"], str(self.parent)))
        self.assertNotIn(program_update.START_HOME, env)

    def test_an_environment_completed_by_hand_is_no_longer_marked(self):
        self.copy(self.target, NEW)
        (self.target / program_update.UNFINISHED).touch()
        (self.target / ".venv").mkdir()
        program_update.note_previous(self.target)
        self.assertEqual([path.name for path in self.target.glob(".venv*")], [".venv"])

    def test_only_a_newer_sibling_that_starts_is_opened(self):
        self.note(self.root, self.target.name)
        self.assertEqual(self.open(), [])  # deleted again
        self.assertEqual(self.terminal.splitlines(), [f"{self.target} is missing or incomplete.", f"Opening WHFM {__version__} instead."])
        self.copy(self.target, NEW)
        self.assertEqual(self.open(), [self.target.name])
        self.assertEqual(self.terminal, "")
        self.starter = lambda folder: (1, "", "WHFM needs Python 3.14.\nSee docs/macos.md for setup.\n")
        self.assertEqual(self.open(), [])
        self.assertEqual(self.terminal.splitlines(), [f"{self.target} cannot start. WHFM needs Python 3.14.", f"Opening WHFM {__version__} instead."])
        self.starter = lambda folder: (0, "", "")
        (self.target / "whfm/__init__.py").write_text('__version__ = "98.7.5"\n')
        self.assertEqual(self.open(), [])
        older = self.parent / "WHFM-0.0.1"
        self.copy(older, "0.0.1")
        outside = self.parent.parent / "WHFM-99.0.0"
        self.copy(outside, "99.0.0")
        for name in (older.name, self.root.name, "../WHFM-99.0.0", str(outside), "WHFM-99.0.0/..", "", "x" * 500):
            with self.subTest(name=name):
                self.note(self.root, name)
                self.assertEqual(self.open(), [])

    def test_a_row_of_updates_opens_the_last_one_that_starts(self):
        third = self.parent / "WHFM-99.0.0"
        self.copy(self.target, NEW)
        self.copy(third, "99.0.0")
        self.note(self.root, self.target.name)
        self.note(self.target, third.name)
        self.note(third, self.target.name)  # a circle by hand ends
        self.assertEqual(self.open()[0], third.name)
        self.starter = lambda folder: (int(folder == third), "", "")
        self.assertEqual(self.open(), [self.target.name])

    def test_notes_go_only_from_a_release_folder_to_its_neighbour(self):
        elsewhere = self.parent.parent / "elsewhere"
        self.copy(elsewhere, "0.0.1")
        self.copy(self.target, NEW)
        for previous, root in ((elsewhere, self.target), (self.target, self.target), (self.parent / "missing", self.target), (self.root, self.root.rename(self.parent / "renamed"))):
            with self.subTest(previous=previous, root=root), mock.patch.dict(os.environ, {program_update.UPDATED_FROM: str(previous)}):
                program_update.note_previous(root)
        self.assertEqual(list(self.parent.parent.rglob(program_update.NOTE)), [])

    def test_the_switch_needs_a_clean_end_and_an_unchanged_copy(self):
        self.copy(self.target, NEW)
        files = {name: hashlib.sha256(data).hexdigest() for name, data in self.files(self.target).items()}
        prepared = program_update.Prepared(program_update.Offer("v" + NEW, NEW, 5), self.target, files)
        state = self.parent / "Stände"
        arguments = ["--port", "5181", "--state-dir", str(state), "--no-browser"]

        def switch(unfinished=""):
            calls.clear()
            with mock.patch.object(os, "execve", execute), mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                program_update.hand_over(prepared, 5181, state, unfinished, self.root)
            return calls

        calls = []

        class Replaced(Exception):
            """execve does not return."""

        def execute(path, arguments, env):
            calls.append((Path(path).parent, arguments[1:], env))
            if Path(path).parent == self.target:
                raise outcome
        outcome = Replaced()
        with self.assertRaises(Replaced):
            switch()
        (folder, given, env), = calls
        self.assertEqual((folder, given, env[program_update.UPDATED_FROM], env["HOME"]), (self.target, arguments, str(self.root), str(self.parent)))
        self.assertNotIn(program_update.NOT_STARTED, env)
        outcome = OSError("bad interpreter")
        tries = [(lambda: switch(), "program_python", {"detail": "bad interpreter"}, 2),
                 (lambda: switch("Check a.mvar"), "program_unfinished", {"detail": "Check a.mvar"}, 1),
                 (lambda: ((self.target / "web/app.js").write_text("// changed"), switch())[1], "program_folder", {"path": str(self.target)}, 1)]
        for act, error, values, count in tries:
            with self.subTest(error=error):
                act()
                self.assertEqual(len(calls), count)
                folder, given, env = calls[-1]
                self.assertEqual((folder, given), (self.root, [*arguments, "--this-version"]))
                self.assertNotIn(program_update.UPDATED_FROM, env)
                with mock.patch.dict(os.environ, {program_update.NOT_STARTED: env[program_update.NOT_STARTED]}):
                    again = program_update.ProgramUpdate(self.updates, self.root)
                    self.assertNotIn(program_update.NOT_STARTED, os.environ)
                self.assertEqual(again.snapshot(), {"phase": "failed", "version": NEW, "error": error, "values": values})
                self.assertIn("error_" + error, texts.TEXTS["en"])
                with self.assertRaises(LibraryError):
                    again.accept_restart()


class DialogTest(unittest.TestCase):
    def test_texts_are_arguments_and_never_part_of_the_script(self):
        text = 'x" & (do shell script "id") & "'
        with mock.patch.object(program_update, "run", return_value=(0, "yes\n", "")) as run, \
                mock.patch.dict(os.environ, {program_update.START_HOME: "/Users/x"}):
            self.assertTrue(program_update.ask("en", text, "Install", program_update.nothing))
        command = run.call_args.args[0]
        script = [command[index + 1] for index, part in enumerate(command) if part == "-e"]
        self.assertEqual(script, list(program_update.CONFIRM))
        self.assertEqual(command[1 + 2 * len(script):], [text, "WHFM", "Cancel", "Install"])
        self.assertIn("default button 1 cancel button 1", " ".join(script))  # Return in the browser a moment later cancels

    def test_every_language_names_source_folder_and_check(self):
        for language in texts.TEXTS:
            with self.subTest(language=language):
                own = texts.TEXTS[language]
                for part in ("{version}", "{size}", "{source}", "{path}", "SHA-256"):
                    self.assertIn(part, own["program_confirm"])
                for part in ("{version}", "{pillow}", "PyPI"):
                    self.assertIn(part, own["program_pillow"])

    def test_a_waiting_program_ends_with_the_cancelled_update(self):
        started = time.monotonic()

        def cancel():
            if time.monotonic() - started > .5:
                raise program_update.Cancelled
        with self.assertRaises(program_update.Cancelled):
            program_update.run([sys.executable, "-c", "import time; time.sleep(60)"], cancel, seconds=50)
        self.assertLess(time.monotonic() - started, 20)
        with self.assertRaises(TimeoutError):
            program_update.run([sys.executable, "-c", "import time; time.sleep(60)"], seconds=.3)
        children, real = [], subprocess.Popen.communicate

        def interrupted(child, *args, **options):
            children.append(child)
            if len(children) == 1:
                raise KeyboardInterrupt
            return real(child, *args, **options)
        started = time.monotonic()
        with mock.patch.object(subprocess.Popen, "communicate", interrupted), self.assertRaises(KeyboardInterrupt):
            program_update.run([sys.executable, "-c", "import time; time.sleep(60)"], seconds=50)
        self.assertIsNotNone(children[0].returncode)
        self.assertLess(time.monotonic() - started, 20)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-program-service-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        state = root / "State"
        state.mkdir()
        (root / "MCC").mkdir()
        (state / "settings.json").write_text(json.dumps({"archive_root": str(root / "Archive"), "mcc_root": str(root / "MCC"),
                                                         "reclaimer_root": str(root / "MCC"), "check_updates": True, "never_lookup": True}), encoding="utf-8")
        self.library = Library(state)
        self.addCleanup(self.library.close)

    def serve(self, kind):
        server = kind(("127.0.0.1", 0), self.library)
        server.updates.next_check = server.pack_updates.next_check = server.updates.next_wall = server.pack_updates.next_wall = float("inf")
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        return server

    def post(self, path, body, **headers):
        try:
            with urlopen(Request(self.url + path, json.dumps(body).encode(), {"Content-Type": "application/json", **headers}), timeout=10) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_other_starts_offer_no_update_of_their_own(self):
        self.assertFalse(program_update.available())
        self.serve(Server)
        with urlopen(self.url + "/api/program", timeout=10) as response:
            self.assertEqual(json.load(response), {"phase": "off"})
        for action in ("start", "cancel", "restart"):
            self.assertEqual(self.post("/api/program/" + action, {})[0], 404)

    def test_the_page_names_only_a_language_and_cannot_restart_unconfirmed(self):
        server = self.serve(DesktopServer)
        server.program = mock.Mock(spec=program_update.ProgramUpdate)
        server.program.snapshot.return_value = {"phase": "confirm"}
        self.assertEqual(self.post("/api/program/start", {"language": "de", "version": "9.9.9", "url": "https://example.com", "path": "/"}), (200, {"phase": "confirm"}))
        server.program.start.assert_called_once_with("de")
        self.assertEqual(self.post("/api/program/start", {}, Origin="https://example.com"), (403, {"error": "origin"}))
        self.assertEqual(self.post("/api/program/install", {})[0], 404)
        server.program.accept_restart.side_effect = LibraryError("program_changed")
        self.assertEqual(self.post("/api/program/restart", {}), (400, {"error": "program_changed", "values": {}}))
        self.assertFalse(server.stopping.is_set())
        server.program.start.assert_called_once()

    def test_an_accepted_restart_answers_and_then_ends_the_service(self):
        server = self.serve(DesktopServer)
        server.program = mock.Mock(spec=program_update.ProgramUpdate)
        server.program.accept_restart.return_value = {"version": NEW, "folder": "new", "previous": "old"}
        self.assertEqual(self.post("/api/program/restart", {}), (200, {"version": NEW, "folder": "new", "previous": "old"}))
        self.assertTrue(server.stopping.wait(5))


class Steps:
    """A stand-in for the installation. The test decides how far it is."""

    def __init__(self):
        self.calls, self.restart = [], None
        self.state = {"phase": "idle"}

    def snapshot(self):
        return dict(self.state)

    def start(self, language):
        self.calls.append(language)
        self.state = {"phase": "confirm", "version": NEW}

    def cancel(self):
        self.calls.append("cancel")
        self.state = {"phase": "idle", "version": NEW}

    def stop(self):
        pass

    def accept_restart(self):
        self.calls.append("restart")
        self.state = {**self.state, "phase": "restart"}
        return {"version": NEW, "folder": "/new", "previous": "/Users/someone/WHFM-old"}


class PageTest(ServiceTest):
    def setUp(self):
        from playwright.sync_api import sync_playwright
        super().setUp()
        self.server = self.serve(DesktopServer)
        self.server.updates.status = "available"
        self.server.updates.release = {"version": NEW, "url": f"https://github.com/{REPOSITORY}/releases/tag/v{NEW}", "download_size": 21_897_995}
        self.server.program = self.steps = Steps()
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
        browser = playwright.chromium.launch(headless=True, **({"executable_path": str(edge)} if edge.is_file() else {}))
        self.addCleanup(browser.close)
        self.context = browser.new_context(locale="en-US")
        self.context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
        self.errors = []
        self.page = self.tab()

    def tab(self):
        page = self.context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        page.goto(self.url)
        page.wait_for_function("!['unknown', 'off'].includes(programState.phase) && !!state")
        return page

    def show(self, page=None, **state):
        self.steps.state = state
        (page or self.page).evaluate("readProgram()")

    def visible(self, place="#update-notice"):
        """The same in the sidebar and in the settings, without the message, which stands in the status line there."""
        return set(self.page.evaluate("""place => [...document.querySelectorAll(`${place} [data-program], ${place} a, ${place} #update-message`)]
            .filter(item => item.checkVisibility()).map(item => item.dataset.program || item.id.replace(/^settings-/, ''))""", place)) - {"size"}

    def test_the_page_follows_an_installation_and_can_cancel_it(self):
        page, offer = self.page, {"install", "update-message", "update-release"}
        page.locator("#update-notice [data-program=install]").wait_for()
        self.assertEqual(self.visible(), offer)
        self.assertTrue(page.locator("#update-notice [data-program=size]").inner_text())
        self.assertTrue(page.locator("#update-install").is_hidden())
        page.evaluate("lang = 'de'")
        page.locator("#update-notice [data-program=install]").click()
        page.locator("#update-notice [data-program=cancel]").wait_for()
        self.assertEqual(self.steps.calls, ["de"])
        page.evaluate("lang = 'en'")
        self.assertEqual(self.visible(), {"status", "cancel"})
        self.show(phase="download", version=NEW, count=5_000_000, total=20_000_000)
        self.assertIn("25", page.locator("#update-notice [data-program=status]").inner_text())
        self.assertEqual(page.locator("#update-notice [data-program=progress]").evaluate("bar => bar.value / bar.max"), .25)
        self.assertEqual(self.visible(), {"status", "progress", "cancel"})
        self.show(phase="install", version=NEW)
        self.assertEqual(self.visible(), {"status", "cancel"})
        page.locator("#settings-button").click()
        page.locator("#tab-updates").click()
        self.assertEqual(self.visible("#settings-update-links"), {"status", "cancel"})
        self.show(phase="ready", version=NEW, folder="/new")
        self.assertEqual(self.visible("#settings-update-links"), {"status", "restart"})
        available = texts.text("en", "updates_available").replace("{version}", NEW)
        self.assertNotIn(available, page.locator("#update-settings").inner_text())
        self.show(phase="idle")
        self.assertIn(available, page.locator("#update-status").inner_text())
        self.assertEqual(self.visible("#settings-update-links"), {"install", "update-release"})
        page.locator("#settings-update-links [data-program=install]").click()
        page.locator("#settings-update-links [data-program=cancel]").click()
        page.locator("#settings-update-links [data-program=install]").wait_for()
        self.assertEqual(self.steps.calls, ["de", "en", "cancel"])
        self.steps.calls[1:] = []
        page.keyboard.press("Escape")
        self.show(phase="install", version=NEW)
        page.locator("#update-notice [data-program=cancel]").click()
        page.locator("#update-notice [data-program=install]").wait_for()
        self.assertEqual((self.steps.calls, self.visible()), (["de", "cancel"], offer))
        self.show(phase="failed", version=NEW, error="program_folder", values={"path": "/Users/<b>someone"})
        self.assertEqual(self.visible(), offer | {"status"})
        self.assertIn("/Users/<b>someone", page.locator("#update-notice [data-program=status]").inner_text())
        page.evaluate("release => { updateState.release = null; renderUpdates(); window.release = release; }", self.server.updates.release)
        self.assertEqual(self.visible(), {"status"})  # the reason is there before GitHub has answered again
        page.evaluate("updateState.release = window.release; renderUpdates()")
        self.show(phase="unavailable", version=NEW)  # no dialog on this Mac: the link is left, and a line that says so
        self.assertEqual(self.visible(), {"status", "update-message", "update-release"})
        self.assertIn("macOS", page.locator("#update-notice [data-program=status]").inner_text())
        self.show(phase="ready", version="98.7.5", folder="/old")  # a newer one came out since
        self.assertEqual(self.visible(), offer)
        self.show(phase="ready", version=NEW, folder="/new")
        self.assertEqual(self.visible(), {"status", "restart"})
        page.evaluate("updateState.release = null; updateState.status = 'unavailable'; renderUpdates()")
        self.assertEqual(self.visible(), {"status", "restart"})
        self.assertEqual(self.errors, [])

    def test_open_texts_here_or_in_another_tab_stop_the_restart(self):
        other = self.tab()
        draft = "versionDrafts.set('draft', {left: {changes: {}}})"
        self.show(phase="ready", version=NEW, folder="/new")
        for page in (self.page, other):
            page.evaluate(draft)
            self.page.locator("#update-notice [data-program=restart]").click()
            self.page.wait_for_function("text => $('#toast').textContent === text && !$('#update-notice [data-program=restart]').disabled", arg=texts.text("en", "program_restart_open"))
            self.assertEqual(self.steps.calls, [])
            page.evaluate("versionDrafts.clear()")
            self.page.evaluate("$('#toast').textContent = ''")
        self.assertFalse(self.server.stopping.is_set())
        self.assertEqual(self.errors, [])

    def second_tab_without_first_answer(self, recover=False):
        page = self.context.new_page()
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        lost = []

        def lose(route):
            if lost and recover:
                return route.continue_()
            lost.append(route.request.url)
            route.abort()
        page.route("**/api/program", lose)
        page.goto(self.url)
        page.wait_for_function("!!state && typeof desktopCloseState === 'function'")
        page.wait_for_timeout(300)
        self.assertTrue(lost)
        return page

    def test_a_tab_whose_first_request_failed_still_protects_its_texts(self):
        other = self.second_tab_without_first_answer()
        other.evaluate("versionDrafts.set('draft', {left: {changes: {}}})")
        self.show(phase="ready", version=NEW, folder="/new")
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#toast').textContent === text", arg=texts.text("en", "program_restart_open"))
        self.assertEqual(self.steps.calls, [])
        other.evaluate("versionDrafts.clear()")
        self.page.locator("#update-notice [data-program=restart]:enabled").click()
        for page in (self.page, other):
            page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.assertEqual(self.steps.calls[0], "restart")

    def test_a_failed_first_request_is_repeated(self):
        other = self.second_tab_without_first_answer(recover=True)
        other.locator("#update-notice [data-program=install]").wait_for(timeout=8000)
        self.assertEqual(self.errors, [])

    def test_a_first_request_that_hangs_is_repeated_too(self):
        other, held = self.context.new_page(), []
        other.route("**/api/program", lambda route: held.append(route) if not held else route.continue_())
        other.goto(self.url)
        other.locator("#update-notice [data-program=install]").wait_for(timeout=15_000)
        self.assertEqual(len(held), 1)
        other.unroute_all(behavior="ignoreErrors")

    def test_a_text_begun_while_the_other_tabs_are_asked_counts(self):
        other = self.tab()
        other.evaluate("programChannel.onmessage = null")  # so that this tab waits
        self.show(phase="ready", version=NEW, folder="/new")
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.evaluate("versionDrafts.set('draft', {left: {changes: {}}})")
        self.page.wait_for_function("text => $('#toast').textContent === text", arg=texts.text("en", "program_restart_open"))
        self.assertEqual(self.steps.calls, [])

    def test_a_tab_asleep_does_not_hold_up_the_restart(self):
        other = self.tab()
        other.evaluate("programChannel.onmessage = null; versionDrafts.set('draft', {left: {changes: {}}})")
        self.show(phase="ready", version=NEW, folder="/new")
        started = time.monotonic()
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.assertGreater(time.monotonic() - started, 2.5)
        self.assertTrue(other.evaluate("versionDrafts.has('draft')"))  # and keeps what it has

    def test_a_status_request_that_hangs_does_not_hide_the_message(self):
        self.show(phase="ready", version=NEW, folder="/new", previous="/Users/someone/WHFM-old")
        self.page.evaluate("() => { const now = Date.now; Date.now = () => now() + (window.later || 0); }")
        self.page.route("**/api/program", lambda route: None)
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.page.evaluate("window.later = 100000")
        self.page.wait_for_function("$('#update-notice [data-program=status]').textContent.includes('/Users/someone/WHFM-old')", timeout=12_000)
        self.page.unroute_all(behavior="ignoreErrors")

    def test_a_lost_answer_to_the_restart_is_followed_up(self):
        other = self.tab()
        self.show(phase="ready", version=NEW, folder="/new")
        sent = []

        def lose(route):
            sent.append(route.request.url)
            if len(sent) > 1:
                route.fetch()  # WHFM gets it, the page does not hear of it
            route.abort()
        self.page.route("**/api/program/restart", lose)
        button = self.page.locator("#update-notice [data-program=restart]:enabled")
        button.click()  # never arrived: everything stays as it is
        self.page.wait_for_function("text => $('#toast').textContent === text", arg=texts.text("en", "error_network"))
        self.assertEqual((self.steps.calls, self.visible()), ([], {"status", "restart"}))
        self.assertFalse(other.locator("#settings-button").is_disabled())
        button.click()
        for page in (self.page, other):
            page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.assertEqual((len(sent), self.steps.calls[0]), (2, "restart"))
        self.assertEqual(self.errors, [])

    def test_a_running_transfer_is_named_and_then_the_restart_goes_on(self):
        self.show(phase="ready", version=NEW, folder="/new")
        self.page.evaluate("uploads.current = {}")
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#toast').textContent === text", arg=texts.text("en", "program_restart_open"))
        self.assertTrue(self.page.locator("#update-notice [data-program=restart]").is_disabled())
        self.assertEqual(self.steps.calls, [])
        self.page.evaluate("uploads.current = null")
        self.page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.assertEqual(self.steps.calls[0], "restart")
        self.assertEqual(self.errors, [])

    def test_every_tab_loads_the_new_version_once_it_answers(self):
        other = self.tab()
        self.show(phase="ready", version=NEW, folder="/new")
        for page in (self.page, other):
            page.evaluate("window.before = true")
        self.page.locator("#update-notice [data-program=restart]").click()
        for page in (self.page, other):
            page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
            self.assertTrue(page.locator("#settings-button").is_disabled())
        self.assertEqual(self.steps.calls[0], "restart")
        self.assertTrue(self.server.stopping.wait(5))
        port = self.server.server_port
        self.server.shutdown()
        self.server.server_close()
        with mock.patch("whfm.server.__version__", NEW):
            new = DesktopServer(("127.0.0.1", port), self.library)
            new.updates.next_check = new.pack_updates.next_check = new.updates.next_wall = new.pack_updates.next_wall = float("inf")
            new.program = Steps()
            threading.Thread(target=new.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
            try:
                for page in (self.page, other):
                    page.wait_for_function("window.before === undefined && typeof programState === 'object' && programState.phase === 'idle'")
                    self.assertFalse(page.locator("#settings-button").is_disabled())
            finally:
                self.context.close()
                new.shutdown()
                new.server_close()
        self.assertEqual(self.errors, [])

    def test_this_version_coming_back_shows_why(self):
        self.show(phase="ready", version=NEW, folder="/new")
        self.page.evaluate("window.before = true")
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        port = self.server.server_port
        self.server.shutdown()
        self.server.server_close()
        again = DesktopServer(("127.0.0.1", port), self.library)
        again.updates.next_check = again.pack_updates.next_check = again.updates.next_wall = again.pack_updates.next_wall = float("inf")
        again.program = Steps()
        again.program.state = {"phase": "failed", "version": NEW, "error": "program_unfinished", "values": {"detail": "Check a.mvar"}}
        threading.Thread(target=again.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        try:
            self.page.wait_for_function("window.before === undefined && typeof $ === 'function' && !!$('#update-notice [data-program=status]')?.textContent.includes('Check a.mvar')")
            self.assertTrue(self.page.locator("#update-notice [data-program=status]").is_visible())
            self.assertFalse(self.page.locator("#settings-button").is_disabled())
        finally:
            self.context.close()
            again.shutdown()
            again.server_close()
        self.assertEqual(self.errors, [])

    def test_a_new_version_that_stays_silent_is_named_with_the_old_folder(self):
        self.show(phase="ready", version=NEW, folder="/new", previous="/Users/someone/WHFM-old")
        self.page.evaluate("() => { const now = Date.now; Date.now = () => now() * 1 + (window.later || 0); }")
        self.page.locator("#update-notice [data-program=restart]").click()
        self.page.wait_for_function("text => $('#update-notice [data-program=status]').textContent === text", arg=f"Starting WHFM {NEW}…")
        self.page.evaluate("window.later = 100000")
        self.page.wait_for_function("$('#update-notice [data-program=status]').textContent.includes('/Users/someone/WHFM-old')")
        self.assertIn("Terminal", self.page.locator("#update-notice [data-program=status]").inner_text())
        self.page.evaluate("window.before = true")
        self.steps.state = {"phase": "idle"}
        self.server.stopping.clear()  # it answers after all
        self.page.wait_for_function("window.before === undefined && typeof $ === 'function' && programState.phase === 'idle'")
        self.assertFalse(self.page.locator("#settings-button").is_disabled())

    def test_every_phase_fits_the_sidebar_in_every_language(self):
        for width in (1200, 320):
            self.page.set_viewport_size({"width": width, "height": 800})
            for language in texts.TEXTS:
                for state in ({"phase": "idle"}, {"phase": "confirm"}, {"phase": "download", "count": 999, "total": 1000}, {"phase": "install"}, {"phase": "ready"},
                              {"phase": "failed", "error": "program_python", "values": {"detail": "x y" * 300}}):
                    with self.subTest(width=width, language=language, phase=state["phase"]):
                        self.steps.state = {"version": NEW, **state}
                        self.assertEqual(self.page.evaluate("""async code => {
                            lang = code; translatePage(); await readProgram();
                            const box = $('#update-notice').getBoundingClientRect();
                            return [...$$('#update-notice > *, #update-notice .program-update > *')].filter(item => item.checkVisibility())
                                .filter(item => item.scrollWidth > item.clientWidth + 1 && getComputedStyle(item).display !== 'inline' || item.getBoundingClientRect().right > box.right + 1)
                                .map(item => item.id || item.dataset.program || item.className);
                        }""", language), [])
                        self.assertLess(self.page.locator("#update-notice").bounding_box()["height"], 420)
        self.assertEqual(self.errors, [])


class StartTest(desktop.DesktopServiceTest):
    """The process itself: what it hands over and how it ends. execve is replaced, as only macOS runs start.command."""

    PREPARE = """
import json, os, socket, sys, threading
from pathlib import Path
from whfm import __main__ as app, program_update
os.environ[program_update.START_HOME] = "/Users/someone"
program_update.available = lambda: True
def execute(path, arguments, env):
    with socket.socket() as probe:  # free again at the handover
        if os.name != "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # as the service does there
        probe.bind(("127.0.0.1", int(arguments[arguments.index("--port") + 1])))
    app.Library(Path(arguments[arguments.index("--state-dir") + 1])).close()
    print("EXEC " + json.dumps([path, arguments, env["HOME"], env.get(program_update.UPDATED_FROM)]), flush=True)
    raise SystemExit
os.execve = execute
class Ready(program_update.ProgramUpdate):
    def __init__(self, check):
        super().__init__(check)
        self.prepared = program_update.Prepared(program_update.Offer("v98.7.6", "98.7.6", 5), Path("new folder"), {})
        self.state = {"phase": "ready", "version": "98.7.6"}
program_update.ProgramUpdate = Ready
program_update.check_folder = lambda folder, files: None
"""

    def ready(self, prepare="", *extra):
        child = self.launch(0, *extra, desktop=False, prepare=self.PREPARE + prepare)
        line = self.read_line(child)
        self.assertRegex(line, r"^WHFM .*: http://127\.0\.0\.1:[1-9][0-9]{0,4}\s*$", child.stderr.read() if child.poll() else "")
        return child, line.strip().rsplit(" ", 1)[1]

    def test_restart_hands_over_port_profile_and_a_free_library(self):
        child, url = self.ready()
        with urlopen(Request(url + "/api/program/restart", b"{}", {"Content-Type": "application/json"}), timeout=10) as response:
            self.assertEqual(json.load(response)["version"], "98.7.6")
        output, error = child.communicate(timeout=20)
        self.assertEqual((child.returncode, error), (0, ""))
        line, = [line for line in output.splitlines() if line.startswith("EXEC ")]
        path, arguments, home, previous = json.loads(line[5:])
        starter = str(Path("new folder") / "start.command")
        self.assertEqual((path, arguments), (starter, [starter, "--port", url.rsplit(":", 1)[1], "--state-dir", str(self.state), "--no-browser"]))
        self.assertEqual((home, previous), ("/Users/someone", str(program_update.ROOT)))

    def test_an_unfinished_copy_keeps_this_version_and_reaches_the_page(self):
        child, url = self.ready("""
real = app.DesktopServer.server_close
def close(server):
    real(server)
    server.close_error = "Check /Users/someone/a.mvar"
app.DesktopServer.server_close = close
def execute(path, arguments, env):
    print("EXEC " + json.dumps([arguments[-1], json.loads(env[program_update.NOT_STARTED])]), flush=True)
os.execve = execute
""")
        with urlopen(Request(url + "/api/program/restart", b"{}", {"Content-Type": "application/json"}), timeout=10):
            pass
        output, error = child.communicate(timeout=20)
        line, = [line for line in output.splitlines() if line.startswith("EXEC ")]
        self.assertEqual(json.loads(line[5:]), ["--this-version", {"error": "program_unfinished", "values": {"detail": "Check /Users/someone/a.mvar"}, "version": NEW}])
        self.assertIn("Check /Users/someone/a.mvar", error)

    def test_the_first_ctrl_c_finishes_work_and_the_second_ends_at_once(self):
        busy = """
worker = threading.Thread(target=lambda: (release.wait(), print("WORK DONE", flush=True)))
release = threading.Event()
def interrupted(server):
    worker.start()
    server.library.transfer.thread = worker
    SECOND
    raise KeyboardInterrupt
app.serve = interrupted
"""
        child, _ = self.ready(busy.replace("SECOND", "threading.Timer(1, release.set).start()"))
        output, error = child.communicate(timeout=20)
        self.assertEqual((child.returncode, error), (0, ""))
        self.assertLess(output.index("Press Ctrl+C again"), output.index("WORK DONE"))
        child, _ = self.ready(busy.replace("SECOND", "worker.join = lambda *args: (_ for _ in ()).throw(KeyboardInterrupt())"))
        started = time.monotonic()
        output, error = child.communicate(timeout=20)
        self.assertEqual((child.returncode, error), (130, ""))
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("Stopped.", output)
        self.assertNotIn("WORK DONE", output)

    BUSY = """
import signal
release, real = threading.Event(), app.serve
worker = threading.Thread(target=lambda: (release.wait(), Path(DONE).write_text("x")))
def busy(server):
    worker.start()
    server.library.transfer.thread = worker
    print("BUSY", flush=True)
    real(server)
app.serve = busy
"""

    def test_ctrl_c_after_restart_now_finishes_and_starts_no_new_version(self):
        done = self.root / "done"
        child, url = self.ready(self.BUSY.replace("DONE", repr(str(done))) + """
def stop():
    while not servers or not servers[0].stopping.is_set():
        time.sleep(.05)
    signal.raise_signal(signal.SIGINT)
    release.set()
import time
servers, original = [], app.DesktopServer.attach
def attach(server, library):
    servers.append(server)
    original(server, library)
app.DesktopServer.attach = attach
threading.Thread(target=stop, daemon=True).start()
""")
        with urlopen(Request(url + "/api/program/restart", b"{}", {"Content-Type": "application/json"}), timeout=10):
            pass
        output, error = child.communicate(timeout=20)
        self.assertEqual((child.returncode, error), (0, ""))
        self.assertTrue(done.exists())
        self.assertNotIn("EXEC ", output)

    @unittest.skipIf(os.name == "nt", "a Terminal window")
    def test_a_closed_terminal_ends_as_cleanly_as_ctrl_c(self):
        import signal
        done = self.root / "done"
        child, _ = self.ready(self.BUSY.replace("DONE", repr(str(done))) + """
def free():
    while signal.getsignal(signal.SIGINT) is not app.stop_now:
        time.sleep(.05)
    time.sleep(.5)
    release.set()
import time
threading.Thread(target=free, daemon=True).start()
""")
        while self.read_line(child) != "BUSY\n":
            pass
        child.stdout.close()  # nobody reads any more
        child.stdout = open(os.devnull)
        child.send_signal(signal.SIGHUP)
        time.sleep(.2)
        child.send_signal(signal.SIGHUP)  # Terminal and the system both send one
        self.assertEqual(child.wait(timeout=20), 0)
        self.assertTrue(done.exists())

    @unittest.skipIf(os.name == "nt", "a real Ctrl+C needs a terminal of its own on Windows")
    def test_ctrl_c_while_the_newer_copy_is_tested_leaves_nothing_running(self):
        import signal
        folder = self.root / "WHFM-98.7.6"
        folder.mkdir()
        starter, alive = folder / "start.command", folder / "alive"
        starter.write_text(f"#!/bin/sh\nn=0\nwhile true; do n=$((n+1)); echo $n > '{alive}'; sleep 0.05; done\n")
        starter.chmod(0o755)
        child = self.launch(0, desktop=False, prepare=self.PREPARE + f"""
program_update.newer_copies = lambda root: ([Path({str(folder)!r})], None)
""")
        deadline = time.monotonic() + 15
        while not alive.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        child.send_signal(signal.SIGINT)
        output, error = child.communicate(timeout=15)
        self.assertEqual((child.returncode, output, error), (0, "", ""))
        last = alive.read_text()
        time.sleep(.5)
        self.assertEqual(alive.read_text(), last)

    @unittest.skipIf(os.name == "nt", "a real Ctrl+C needs a terminal of its own on Windows")
    def test_two_real_interrupts_end_a_copy_that_hangs(self):
        import signal
        child, _ = self.ready("""
real, worker = app.serve, threading.Thread(target=threading.Event().wait)
def busy(server):
    worker.start()
    server.library.transfer.thread = worker
    print("BUSY", flush=True)
    real(server)
app.serve = busy
""")
        limit = threading.Timer(20, child.kill)
        limit.start()
        self.addCleanup(limit.cancel)
        for line in iter(child.stdout.readline, ""):
            if line == "BUSY\n" or "Press Ctrl+C again" in line:
                child.send_signal(signal.SIGINT)
        self.assertEqual(child.wait(timeout=10), 130)

    def test_ctrl_c_while_opening_the_library_is_a_normal_exit(self):
        child = self.launch(desktop=False, prepare=self.PREPARE + """
def interrupt(self):
    raise KeyboardInterrupt
app.Library.scan = interrupt
""")
        self.stopped(child)

    def test_this_version_ignores_the_note(self):
        prepare = """
def newest(arguments):
    print("NEWEST " + json.dumps(arguments), flush=True)
    raise SystemExit
program_update.open_newest = newest
"""
        child = self.launch(0, desktop=False, prepare=self.PREPARE + prepare)
        self.assertTrue(child.communicate(timeout=15)[0].startswith("NEWEST "))
        child, url = self.ready(prepare, "--this-version")
        with urlopen(Request(url + "/api/program/restart", b"{}", {"Content-Type": "application/json"}), timeout=10):
            pass
        self.assertEqual(child.wait(timeout=20), 0)


# Only the helpers of the base classes are wanted here, not their tests a second time.
for case, base in ((StartTest, desktop.DesktopServiceTest), (PageTest, ServiceTest)):
    for name in [name for name in dir(base) if name.startswith("test_") and name not in vars(case)]:
        setattr(case, name, None)


if __name__ == "__main__":
    unittest.main()
