"""Run the macOS starter with private folders and a stand-in for the browser."""

from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request, urlopen
from zipfile import ZipFile, ZipInfo

NEW = "98.7.6"
# Imported by WHFM in place of the browser. The release comes from files, and a script answers in place of the dialog of macOS.
STAND_IN = '''
from email.message import Message
from io import BytesIO
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from whfm import program_update, updates

def open(url):
    print("BROWSER", url, flush=True)
    return True

class GitHub:
    def __init__(self, *handlers):
        pass
    def open(self, request, timeout):
        url, data = request.full_url, Path(os.environ["TEST_RELEASE"])
        if url.startswith("https://github.com/"):
            headers = Message()
            headers["Location"] = "https://release-assets.githubusercontent.com/made-up"
            raise HTTPError(url, 302, "Found", headers, BytesIO())
        return BytesIO((data / ("release.json" if url.startswith("https://api.github.com/") else "release.zip")).read_bytes())

program_update.DIALOG = os.environ["TEST_DIALOG"]
program_update.build_opener = updates.build_opener = GitHub
'''


@unittest.skipUnless(sys.platform == "darwin", "macOS source launcher")
class MacStartTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-mac-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        source = Path(__file__).resolve().parents[1]
        app = self.root / "WHFM für Mac Я"
        app.mkdir()
        self.start = app / "start.command"
        shutil.copy2(source / "start.command", self.start)
        shutil.copy2(source / "requirements.txt", app)
        for folder in ("whfm", "web"):
            (app / folder).symlink_to(source / folder)
        self.python = app / ".venv/bin/python"
        # Intercept webbrowser.open before Python can choose a system browser.
        (app / "webbrowser.py").write_text(
            'def open(url):\n    print("BROWSER", url, flush=True)\n    return True\n', encoding="utf-8")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "TMPDIR": str(self.root),
                    "LOCALAPPDATA": str(self.root / "Local"), "no_proxy": "*", "BROWSER": "/usr/bin/true %s",
                    "WHFM_PLAYERDB_URL": "http://127.0.0.1:9/", "TEST_PYTHON": sys.executable}

    def interpreter(self, flags=""):
        self.python.parent.mkdir(parents=True)
        self.python.write_text(f'#!/bin/sh\nexec "$TEST_PYTHON" {flags} "$@"\n', encoding="utf-8")
        self.python.chmod(0o755)

    def test_missing_python_and_pillow(self):
        for message in ("Python 3.12", "Pillow"):
            if message == "Pillow":
                self.interpreter("-S")  # no site-packages
            result = self.launch_help()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)
            self.assertIn("docs/macos.md", result.stderr)

    def setup_python(self):
        # Create a real, empty venv. Only the local pip stand-in can supply Pillow.
        import PIL

        tools = self.root / "Test tools"
        tools.mkdir()
        self.env["PATH"] = str(tools) + ":/usr/bin:/bin"
        self.env["TEST_PACKAGES"] = str(Path(PIL.__file__).parent.parent)
        self.env["TEST_LOG"] = str(self.root / "steps")
        self.env["TEST_PIP"] = str(tools / "pip.py")
        (tools / "pip.py").write_text(
            'import os, sys\n'
            'from pathlib import Path\n'
            'with open(os.environ["TEST_LOG"], "a") as log:\n'
            '    print("pip", *sys.argv[1:], file=log)\n'
            'if os.environ.get("TEST_FAIL"):\n'
            '    sys.exit(1)\n'
            'Path(__file__).with_suffix(".pth").write_text(os.environ["TEST_PACKAGES"] + "\\n")\n',
            encoding="utf-8")
        executable = tools / "python3.12"
        executable.write_text(
            '#!/bin/sh\nset -e\n'
            'if [ "$4" = venv ]; then\n'
            '    echo venv >> "$TEST_LOG"\n'
            '    "$TEST_PYTHON" "$@" --without-pip\n'
            '    packages=$("$5/bin/python" -I -c \'import sysconfig; print(sysconfig.get_path("purelib"))\')\n'
            '    cp "$TEST_PIP" "$packages/pip.py"\n'
            'else\n'
            '    exec "$TEST_PYTHON" "$@"\n'
            'fi\n', encoding="utf-8")
        executable.chmod(0o755)
        return Path(self.env["TEST_LOG"])

    def launch_help(self, answer=""):
        return subprocess.run([self.start, "--help"], cwd=self.root, env=self.env, input=answer,
                              capture_output=True, encoding="utf-8", timeout=15)

    def test_setup_needs_consent_and_reuses_the_private_environment(self):
        log = self.setup_python()
        for answer in ("", "\n", "no\n", "maybe\n"):
            result = self.launch_help(answer)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Setup cancelled", result.stderr)
            self.assertFalse(log.exists())
            self.assertFalse((self.start.parent / ".venv").exists())
        first = self.launch_help("Yes\n")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("--no-browser", first.stdout)
        steps = log.read_text().splitlines()
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0], "venv")
        self.assertIn((self.start.parent / "requirements.txt").read_text().strip(), steps[1].split())
        self.env["PATH"] = "/usr/bin:/bin"
        second = self.launch_help()
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertNotIn("[y/N]", second.stderr)
        self.assertEqual(log.read_text().splitlines(), steps)

    def test_other_pillow_version_requires_consent(self):
        self.interpreter()
        (self.start.parent / "requirements.txt").write_text("Pillow==0.0.1\n", encoding="utf-8")
        result = self.launch_help("n\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pillow 0.0.1", result.stderr)
        self.assertIn("Setup cancelled", result.stderr)

    def test_does_not_install_into_a_linked_environment(self):
        log = self.setup_python()
        self.env["TEST_FAIL"] = "1"
        self.assertIn("Pillow installation failed", self.launch_help("y\n").stderr)
        previous = log.read_text()
        environment = self.start.parent / ".venv"
        moved = environment.rename(self.root / "shared")
        environment.symlink_to(moved)
        result = self.launch_help("y\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("its own .venv", result.stderr)
        self.assertEqual(log.read_text(), previous)

    def test_interrupted_setup_without_pip_suggests_a_fresh_copy(self):
        subprocess.run([sys.executable, "-I", "-B", "-m", "venv", "--without-pip", self.start.parent / ".venv"],
                       cwd=self.root, env=self.env, check=True, timeout=15)
        result = self.launch_help("y\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("pip", result.stderr)
        self.assertIn("fresh copy", result.stderr)
        self.assertNotIn("Check your connection", result.stderr)

    def test_failed_install_requires_consent_before_retry(self):
        log = self.setup_python()
        self.env["TEST_FAIL"] = "1"
        result = self.launch_help("y\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Pillow installation failed", result.stderr)
        del self.env["TEST_FAIL"]
        steps = log.read_text()
        self.assertNotEqual(self.launch_help("n\n").returncode, 0)
        self.assertEqual(log.read_text(), steps)
        retry = self.launch_help("y\n")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual([line.split()[0] for line in log.read_text().splitlines()], ["venv", "pip", "pip"])

    def get(self, path):
        connection = HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            return response.read()
        finally:
            connection.close()

    @contextmanager
    def service(self, *arguments):
        """start.command in the foreground, until Ctrl+C ends it without an error."""
        child = subprocess.Popen([self.start, "--port", str(self.port), *arguments], cwd=self.root, env=self.env,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
        try:
            yield child
            child.send_signal(signal.SIGINT)
            output, error = child.communicate(timeout=20)
            self.assertEqual(child.returncode, 0, error)
            self.output, self.error = output, error
        finally:
            if child.poll() is None:
                child.kill()
                print(*child.communicate(), sep="\n")

    def wait_for(self, path, accept, child, seconds):
        deadline = time.monotonic() + seconds
        answer = None
        while time.monotonic() < deadline:
            self.assertIsNone(child.poll(), "WHFM ended")
            try:
                answer = json.loads(self.get(path))
                if accept(answer):
                    return answer
            except OSError:
                pass
            time.sleep(0.1)
        self.fail(f"{path}: {answer}")

    def post(self, path, **body):
        with urlopen(Request(f"http://127.0.0.1:{self.port}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"}), timeout=30) as response:
            return json.load(response)

    def test_an_update_replaces_the_process_and_the_old_starter_opens_it_later(self):
        from whfm import __version__
        from whfm.distribution import PROGRAM
        source, app = Path(__file__).resolve().parents[1], self.start.parent
        for folder in ("whfm", "web"):  # real copies, as WHFM looks for its own folder
            (app / folder).unlink()
            shutil.copytree(source / folder, app / folder, ignore=shutil.ignore_patterns("__pycache__"))
        (app / "webbrowser.py").write_text(STAND_IN, encoding="utf-8")
        self.interpreter()
        release = self.root / "release"
        release.mkdir()
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            for name in PROGRAM:
                data = (source / name).read_bytes()
                if name == "whfm/__init__.py":
                    data = data.replace(__version__.encode(), NEW.encode())
                info = ZipInfo(name)
                info.external_attr = (0o100755 if name == "start.command" else 0) << 16
                archive.writestr(info, data)
        package, name = stream.getvalue(), f"WHFM-{NEW}.zip"
        (release / "release.zip").write_bytes(package)
        (release / "release.json").write_text(json.dumps({"tag_name": "v" + NEW, "draft": False, "prerelease": False, "assets": [
            {"name": name, "state": "uploaded", "size": len(package), "digest": "sha256:" + hashlib.sha256(package).hexdigest(),
             "browser_download_url": f"https://github.com/WUSLOMAT/WHFM/releases/download/v{NEW}/{name}"}]}))
        dialog = self.root / "dialog"
        dialog.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$TEST_RELEASE/asked"\necho yes\n')
        dialog.chmod(0o755)
        # The new copy has no stand-in. Its own check of GitHub ends at a closed port.
        self.env.update(TEST_RELEASE=str(release), TEST_DIALOG=str(dialog), https_proxy="http://127.0.0.1:9", no_proxy="127.0.0.1")
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        new = self.root / f"WHFM-{NEW}"
        with self.service() as child:
            self.wait_for("/api/health", lambda health: health["version"] == __version__, child, 30)
            before = json.loads(self.get("/api/state"))
            self.post("/api/settings", archive=before["archive"], check_updates=True, language="fr", service=before["service"],
                      check_updates_epoch=json.loads(self.get("/api/updates")).get("epoch"))
            self.wait_for("/api/updates", lambda state: state["status"] == "available", child, 15)
            self.assertEqual(self.post("/api/program/start", language="en")["phase"], "confirm")
            state = self.wait_for("/api/program", lambda state: state["phase"] in ("ready", "failed"), child, 120)
            self.assertEqual(state, {"phase": "ready", "version": NEW, "folder": str(new), "previous": str(app)})
            self.assertIn(str(new), (release / "asked").read_text())
            self.assertFalse((app / "newer-version.txt").exists())  # only a running copy is named there
            self.post("/api/program/restart")
            health = self.wait_for("/api/health", lambda health: health["version"] == NEW, child, 60)
            after = json.loads(self.get("/api/state"))
            self.assertEqual(after["archive"], before["archive"])
            self.assertEqual((after["settings"]["language"], after["settings"]["mcc_root"]), ("fr", before["settings"]["mcc_root"]))
            self.assertEqual(Path(health["state_dir"]), self.root / "Library/Application Support/WHFM Mac Test/AppData/Local/WHFM")
            self.wait_for("/api/health", lambda health: (app / "newer-version.txt").exists(), child, 10)
        self.assertEqual((app / "newer-version.txt").read_text(), new.name + "\n")
        self.assertNotIn("BROWSER", self.output.partition("Starting WHFM")[2])
        self.assertTrue(os.access(new / "start.command", os.X_OK))
        for arguments, version in ((["--no-browser"], NEW), (["--no-browser", "--this-version"], __version__)):
            with self.subTest(arguments=arguments), self.service(*arguments) as child:
                self.assertEqual(self.wait_for("/api/health", lambda health: True, child, 40)["version"], version)
        (new / ".venv/bin/python").unlink()
        for reason in (f"{new} cannot start.", f"{new} is missing or incomplete."):
            with self.subTest(reason=reason), self.service("--no-browser") as child:
                self.assertEqual(self.wait_for("/api/health", lambda health: True, child, 30)["version"], __version__)
            self.assertIn(reason, self.error)
            self.assertIn(f"Opening WHFM {__version__} instead.", self.error)
            if new.exists():
                shutil.rmtree(new)

    def test_start_reuse_and_stop(self):
        self.interpreter()
        home = self.root / "Library/Application Support/WHFM Mac Test"
        custom = self.root / "Stände тест"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.assertNotEqual(self.port, 5179)
        url = f"http://127.0.0.1:{self.port}"
        command = [self.start, "--port", str(self.port)]
        for state, extra in ((home / "AppData/Local/WHFM", []), (custom, ["--state-dir", custom.name, "--no-browser"])):
            with self.subTest(extra=extra):
                child = subprocess.Popen(command + extra, cwd=self.root, env=self.env,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8")
                try:
                    deadline = time.monotonic() + 10
                    while child.poll() is None and time.monotonic() < deadline:
                        try:
                            health = json.loads(self.get("/api/health"))
                            break
                        except ConnectionRefusedError:
                            time.sleep(0.05)
                    else:
                        self.fail("WHFM did not start")
                    self.assertEqual(health["state_dir"], str(state))
                    self.assertIn(b"Wuslo's Halo File Manager", self.get("/"))
                    data = json.loads(self.get("/api/state"))
                    self.assertTrue(data["first_start"])
                    self.assertEqual(data["archive"], str(state / "Library"))
                    self.assertEqual(Path(data["settings"]["mcc_root"]), home / "AppData/LocalLow/MCC")
                    self.assertEqual(Path(data["settings"]["reclaimer_root"]), home / "Documents/My Games/Project Reclaimer")
                    second = subprocess.run(command + extra, cwd=self.root, env=self.env,
                                            capture_output=True, encoding="utf-8", timeout=10)
                    self.assertEqual(second.returncode, 0, second.stderr)
                    self.assertEqual(json.loads(self.get("/api/state"))["service"], data["service"])
                finally:
                    child.send_signal(signal.SIGINT)
                    try:
                        output, error = child.communicate(timeout=10)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.communicate()
                        raise
                self.assertEqual(child.returncode, 0, error)
                self.assertIn(str(home), error)
                self.assertFalse((self.root / "Local").exists())
                for text in (output, second.stdout):
                    self.assertEqual([line for line in text.splitlines() if line.startswith("BROWSER ")],
                                     [] if "--no-browser" in extra else ["BROWSER " + url])
