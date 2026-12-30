"""Run the macOS starter with private folders and a stand-in for the browser."""

from http.client import HTTPConnection
import json
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest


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
