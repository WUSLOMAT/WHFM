"""Install a newer WHFM release in a folder next to this copy and hand over to it, when start.command on macOS started WHFM.

The Windows app has the same rules in desktop/ProgramUpdate.cs. The page can ask for an update, name its language, cancel, and
restart into a copy that was confirmed. It never supplies an address, a version or a path, and the confirmation is a dialog of
macOS, which no page can answer. WHFM never sets or removes the quarantine mark of macOS on these files."""

from contextlib import nullcontext, suppress
import base64
import hashlib
from importlib import metadata
from http.client import HTTPException
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from typing import NamedTuple
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener
import uuid
from zipfile import BadZipFile, ZipFile
import zlib

from . import __version__, texts, updates
from .library import LibraryError
from .sharing import CHUNK, check_space, storage_errors

ROOT = Path(__file__).resolve().parent.parent
STARTER = "start.command"
START_HOME = "WHFM_START_HOME"      # start.command gives WHFM a test profile as HOME and keeps the real one here
UPDATED_FROM = "WHFM_UPDATED_FROM"  # the folder a new copy was started from
NOT_STARTED = "WHFM_NOT_STARTED"    # why this copy is back instead of the new one, for the page
NOTE = "newer-version.txt"          # names the newer copy in the folder it was started from
DIALOG = "/usr/bin/osascript"
DOWNLOAD_HOSTS = ("release-assets.githubusercontent.com", "objects.githubusercontent.com")
MAX_FILES = 8192
MAX_UNPACKED = 512 * 1024 ** 2
REQUIRED = {STARTER, "requirements.txt", "whfm/__init__.py", "whfm/__main__.py", "web/index.html", "web/app.js"}
SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,149}(?<!\.)")
FOLDER = re.compile(rf"WHFM-({updates.VERSION_TAG.pattern.removeprefix('v?')})")
PIN = re.compile(r"Pillow==([0-9]+\.[0-9]+\.[0-9]+)")
UNFINISHED = ".venv-unfinished"  # lies beside .venv until that is complete
OURS = (".venv", UNFINISHED, NOTE)
# The texts are arguments of the script, never part of it.
CONFIRM = ("on run argv", "set reply to display dialog (item 1 of argv) with title (item 2 of argv) "
           "buttons {item 3 of argv, item 4 of argv} default button 1 cancel button 1 giving up after 120",
           'if gave up of reply then return "no"', 'return "yes"', "end run")


class Cancelled(Exception):
    pass


class Offer(NamedTuple):
    tag: str
    version: str
    size: int


class Prepared(NamedTuple):
    offer: Offer
    folder: Path
    files: dict


def nothing():
    pass


def read_offer(snapshot):
    """The release WHFM itself found and the page shows, or None."""
    release = snapshot["release"]
    if snapshot["preference"] is not True or snapshot["status"] != "available" or not release or "download_size" not in release:
        return None
    return Offer(release["url"].rsplit("/", 1)[1], release["version"], release["download_size"])


def opened(url, headers, redirects=0):
    """Each request and each redirect asks for consent again. A redirect leads to a download address of GitHub or nowhere."""
    for left in reversed(range(redirects + 1)):
        try:
            return build_opener(updates.NoRedirects).open(Request(url, headers={"User-Agent": "WHFM", **headers}), timeout=15)
        except HTTPError as error:
            target = urlsplit(error.headers.get("Location") or "")
            error.close()
            if error.code not in (301, 302, 303, 307, 308) or not left:
                raise
            if target.scheme != "https" or target.netloc not in DOWNLOAD_HOSTS:
                raise LibraryError("program_changed") from None
            url = target.geturl()


def release_digest(offer):
    """Ask GitHub again. The release must still be the one in the dialog."""
    repository = updates.RELEASE_REPOSITORY
    with opened(f"https://api.github.com/repos/{repository}/releases/latest",
                {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}) as response:
        data = response.read(updates.MAX_RESPONSE + 1)
    try:
        release = json.loads(data) if len(data) <= updates.MAX_RESPONSE else None
    except (ValueError, RecursionError):
        release = None
    if (not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False
            or release.get("tag_name") != offer.tag
            or updates.program_zip_size(repository, offer.tag, release.get("assets")) != offer.size):
        raise LibraryError("program_changed")
    asset, = (item for item in release["assets"] if isinstance(item, dict) and item.get("name") == f"WHFM-{offer.version}.zip")
    return asset["digest"].removeprefix("sha256:").lower()


def receive(offer, digest, stream, check, progress):
    url = f"https://github.com/{updates.RELEASE_REPOSITORY}/releases/download/{offer.tag}/WHFM-{offer.version}.zip"
    checksum, count = hashlib.sha256(), 0
    with opened(url, {}, redirects=2) as response:
        while block := response.read1(65536):  # what has arrived, so that Cancel works on a slow line, too
            check()
            count += len(block)
            if count > offer.size:
                raise LibraryError("program_changed")
            stream.write(block)
            checksum.update(block)
            progress(count)
    if count != offer.size or checksum.hexdigest() != digest:
        raise LibraryError("program_changed")


def unpack(stream, folder, version, check=nothing):
    """Write the files of a ZIP whose checksum is known, or only read them without a folder. Returns their checksums."""
    try:
        with ZipFile(stream) as archive:
            entries, names, parents = archive.infolist(), set(), set()
            if len(entries) > MAX_FILES or sum(info.file_size for info in entries) > MAX_UNPACKED:
                raise BadZipFile
            for info in entries:
                parts, kind = info.filename.split("/"), info.external_attr >> 16 & 0o170000
                # macOS and Windows hold "a" and "A" for one file.
                if (kind not in (0, 0o100000) or info.orig_filename != info.filename or len(parts) > 20 or info.filename.lower() in names
                        or not all(SEGMENT.fullmatch(part) for part in parts) or parts[0].lower() in OURS):
                    raise BadZipFile
                names.add(info.filename.lower())
                parents.update("/".join(parts[:count]).lower() for count in range(1, len(parts)))
            if parents & names or not REQUIRED <= {info.filename for info in entries} or (
                    f'__version__ = "{version}"' not in archive.read("whfm/__init__.py").decode().splitlines()):
                raise BadZipFile
            files = {}
            for info in entries:
                checksum, path = hashlib.sha256(), Path(folder or "", info.filename)
                if folder:
                    path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as source, (path.open("xb") if folder else nullcontext()) as target:
                    while block := source.read(CHUNK):
                        check()
                        checksum.update(block)
                        if target:
                            target.write(block)
                files[info.filename] = checksum.hexdigest()
            if folder:
                (folder / STARTER).chmod(0o755)
            return files
    except (BadZipFile, zlib.error, NotImplementedError, EOFError, ValueError, RuntimeError) as error:
        raise LibraryError("program_changed") from error


def check_folder(folder, files, check=nothing):
    """Every file of the release is there and unchanged, and nothing else that Python could load."""
    found, pending = set(), [folder]
    try:
        while pending:
            with os.scandir(pending.pop()) as items:
                for item in items:
                    check()
                    name = Path(item.path).relative_to(folder).as_posix()
                    if item.is_symlink():
                        raise LibraryError("program_folder", path=str(folder))
                    if name in OURS or item.name == ".DS_Store" and item.is_file():
                        continue
                    if item.is_dir():
                        pending.append(item.path)
                    elif name not in files or file_digest(item.path) != files[name]:
                        raise LibraryError("program_folder", path=str(folder))
                    else:
                        found.add(name)
    except OSError as error:
        raise LibraryError("program_folder", path=str(folder)) from error
    if found != files.keys():
        raise LibraryError("program_folder", path=str(folder))


def file_digest(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def start_env():
    """What start.command was started with. Its changes would otherwise be made twice, and the test profile would be empty."""
    env = dict(os.environ)
    env["HOME"] = env.pop(START_HOME)
    for name in (UPDATED_FROM, NOT_STARTED, "LOCALAPPDATA", "PYTHONPATH"):
        env.pop(name, None)
    return env


def run(command, check=nothing, *, seconds, env=None):
    """The return code and both outputs of a program that gets no input. It ends with a cancelled update, and with it
    whatever it started itself."""
    group = {} if os.name == "nt" else {"process_group": 0}
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                          encoding="utf-8", errors="replace", **group) as child:
        until = time.monotonic() + seconds
        try:
            while True:
                try:
                    output, error = child.communicate(timeout=.2)
                    return child.returncode, output, error
                except subprocess.TimeoutExpired:
                    check()
                    if time.monotonic() > until:
                        raise TimeoutError(f"{command[0]} took too long")
        except BaseException:  # also Ctrl+C
            if group:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
            child.kill()
            child.communicate()
            raise


def ask(language, text, button, check):
    """True or False, or None where macOS cannot show a dialog, such as in a session without a screen."""
    command = [DIALOG, *(part for line in CONFIRM for part in ("-e", line)), text, "WHFM", texts.text(language, "cancel"), button]
    try:
        code, output, error = run(command, check, seconds=150, env=start_env())
    except OSError:
        return None
    if code == 0:
        return output.strip() == "yes"
    return False if "(-128)" in error else None  # the number of macOS for Cancel


def starts(folder, check=nothing):
    """Whether start.command there finds Python and Pillow and can load WHFM. --help ends before anything is opened."""
    try:
        code, _, error = run([str(folder / STARTER), "--help"], check, seconds=120, env=start_env())
    except OSError as problem:
        return str(problem)
    return None if code == 0 else error.strip()[-2000:] or f"{STARTER} --help: {code}"


def reason(text):
    """The one line that says why, out of everything start.command or Python printed."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    general = ("docs/macos.md", "[y/N]", "WHFM macOS preview")
    return ([line for line in lines if not any(part in line for part in general)] or lines or [""])[-1]


def pillow_files(version):
    """The installed Pillow as {path: bytes}, or None unless it is this version and every file matches the checksums it came with."""
    try:
        distribution = metadata.distribution("Pillow")
        if distribution.version != version:
            return None
        files = {}
        for item in distribution.files or ():
            path = PurePosixPath(item.as_posix())
            if item.hash is None and path.suffix == ".pyc":
                continue
            if path.is_absolute() or ".." in path.parts:
                return None
            data = Path(distribution.locate_file(item)).read_bytes()
            if item.hash is None:
                if path.name != "RECORD":
                    return None
            elif item.hash.mode != "sha256" or base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode() != item.hash.value:
                return None
            files[path] = data
        return files or None
    except (OSError, metadata.PackageNotFoundError):
        return None


def discard(environment, mark):
    """The mark goes last. If something of a half environment stays, the next update still knows that it is one."""
    shutil.rmtree(environment, ignore_errors=True)
    if not os.path.lexists(environment):
        mark.unlink(missing_ok=True)


def prepare_python(folder, confirm, check):
    """A private environment as start.command makes it. The same Pillow comes from this copy and needs no network.
    Returns whether it was made now."""
    environment, mark = folder / ".venv", folder / UNFINISHED
    if mark.exists():
        discard(environment, mark)
        if mark.exists():
            raise LibraryError("program_python", detail=str(environment))
    if os.path.lexists(environment):
        return False  # from an earlier start of that copy; the test run decides
    pin = PIN.fullmatch((folder / "requirements.txt").read_text(encoding="utf-8").strip())
    if not pin:
        raise LibraryError("program_python", detail="requirements.txt")
    installed = pillow_files(pin[1])
    if installed is None:
        confirm(pin[1])

    def done(command, seconds):
        try:
            code, output, error = run([str(part) for part in command], check, seconds=seconds)
        except OSError as problem:
            raise LibraryError("program_python", detail=str(problem)) from problem
        if code:
            raise LibraryError("program_python", detail=error.strip()[-600:] or str(code))
        return output.strip()

    mark.touch()
    try:
        environment.mkdir()
    except OSError:
        mark.unlink(missing_ok=True)  # start.command made one meanwhile, and no later update may clear it
        raise
    try:
        # pip is only needed to download Pillow.
        done([sys.executable, "-I", "-B", "-m", "venv", *(["--without-pip"] if installed else []), environment], 300)
        python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if installed is None:
            done([python, "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input", "install",
                  "--only-binary=:all:", f"Pillow=={pin[1]}"], 600)
            mark.unlink()
            return True
        packages = Path(done([python, "-I", "-B", "-X", "utf8", "-c", "import sysconfig; print(sysconfig.get_path('platlib'))"], 60)).resolve()
        if not packages.is_relative_to(environment.resolve()):
            raise LibraryError("program_python", detail=str(packages))
        for path, data in installed.items():
            check()
            (packages / path).parent.mkdir(parents=True, exist_ok=True)
            (packages / path).write_bytes(data)
        mark.unlink()
        return True
    except BaseException:
        discard(environment, mark)  # start.command takes no half environment
        raise


class ProgramUpdate:
    """One update at a time. What it does runs in its own thread, and the page asks how far it is."""

    def __init__(self, check, root=ROOT):
        self.updates, self.root = check, root
        self.lock = threading.Lock()
        self.cancelled = threading.Event()
        self.offer = self.thread = self.prepared = self.restart = None
        self.state = {"phase": "idle"}
        if problem := os.environ.pop(NOT_STARTED, None):
            self.state = {"phase": "failed", **json.loads(problem)}

    def snapshot(self):
        with self.lock:
            return dict(self.state)

    def show(self, phase, **values):
        with self.lock:
            self.state = {"phase": phase, "version": self.offer.version, **values}

    def check(self):
        """Consent or the release can change meanwhile. A later check that only failed changes neither."""
        found = self.updates.snapshot()
        if (self.cancelled.is_set() or found["preference"] is not True
                or found["status"] != "unavailable" and read_offer(found) != self.offer):
            raise Cancelled

    def start(self, language):
        language = language if isinstance(language, str) and language in texts.TEXTS else "en"
        offer = read_offer(self.updates.snapshot())
        with self.lock:
            if self.state["phase"] not in ("idle", "ready", "failed"):
                return  # running, or macOS cannot show the dialog
            if offer is None:
                raise LibraryError("program_changed")
            if self.prepared and self.prepared.offer == offer:
                return
            self.offer, self.prepared = offer, None
            self.cancelled.clear()
            self.state = {"phase": "confirm", "version": offer.version}
            self.thread = threading.Thread(target=self.work, args=(language,), daemon=True, name="whfm-program")
            self.thread.start()

    def cancel(self):
        self.cancelled.set()

    def stop(self):
        """For the end of WHFM: no half folder stays behind."""
        self.cancel()
        if self.thread and self.thread.ident:
            self.thread.join(15)

    def work(self, language):
        context = updates.request_allowed.set(self.check)
        try:
            self.prepare(language)
        except Cancelled:
            self.show("idle")
        except LibraryError as error:
            values = dict(error.values)
            if "\n" in (detail := str(values.get("detail", "")).strip()):  # the output of a program: all of it in Terminal
                print(f"WHFM update:\n{detail}", file=sys.stderr, flush=True)
                values["detail"] = reason(detail)
            self.show("failed", error=error.code, values=values)
        except (OSError, HTTPException) as error:
            network = self.snapshot()["phase"] == "download"
            self.show("failed", error="program_unavailable" if network else "program_write", values={"path": str(self.root.parent), "detail": str(error)})
        except Exception as error:
            self.show("failed", error="operation_failed", values={"detail": str(error)})
        finally:
            updates.request_allowed.reset(context)

    def confirm(self, language, key, button, more="", **values):
        self.show("confirm")
        text = fill(texts.text(language, key), version=self.offer.version, **values) + more
        answer = ask(language, text, texts.text(language, button), self.check)
        if answer is None:
            self.show("unavailable")
        return answer

    def prepare(self, language):
        offer, parent = self.offer, self.root.parent
        folder = parent / f"WHFM-{offer.version}"
        existing = "\n\n" + texts.text(language, "program_confirm_existing") if os.path.lexists(folder) else ""
        answer = self.confirm(language, "program_confirm", "program_confirm_button", existing, size=size_text(language, offer.size),
                              source=f"github.com/{updates.RELEASE_REPOSITORY}", path=str(folder))
        if answer is None:
            return
        if not answer:
            raise Cancelled
        self.show("download", count=0, total=offer.size)
        digest = release_digest(offer)
        with storage_errors(), tempfile.TemporaryFile(prefix="whfm-update-") as stream:
            check_space(tempfile.gettempdir(), offer.size)
            receive(offer, digest, stream, self.check, lambda count: self.show("download", count=count, total=offer.size))
            self.show("install")
            files = self.install(stream, folder)

        def pillow(version):
            answer = self.confirm(language, "program_pillow", "program_pillow_button", pillow=version)
            if answer is None:
                raise LibraryError("program_python", detail=f"Pillow {version}")
            if not answer:
                raise Cancelled
            self.show("install")

        with storage_errors():
            made = prepare_python(folder, pillow, self.check)
        problem = starts(folder, self.check)
        if problem is not None:
            environment = folder / ".venv"
            if not made:
                raise LibraryError("program_environment", path=str(folder), detail=problem)  # Finder hides names with a dot
            (folder / UNFINISHED).touch()
            discard(environment, folder / UNFINISHED)
            raise LibraryError("program_python", detail=problem)
        check_folder(folder, files, self.check)
        self.check()
        with self.lock:
            self.prepared = Prepared(offer, folder, files)
            self.state = {"phase": "ready", "version": offer.version, "folder": str(folder), "previous": str(self.root)}

    def install(self, stream, folder):
        """A folder that is already there stays as it is. It is taken only if it holds exactly this release."""
        if os.path.lexists(folder):
            files = unpack(stream, None, self.offer.version, self.check)
            if folder.is_symlink() or not folder.is_dir():
                raise LibraryError("program_folder", path=str(folder))
            check_folder(folder, files, self.check)
            return files
        staging = folder.parent / f".whfm-update-{uuid.uuid4().hex}"
        staging.mkdir()
        try:
            files = unpack(stream, staging, self.offer.version, self.check)
            check_folder(staging, files, self.check)
            if os.path.lexists(folder):
                raise LibraryError("program_folder", path=str(folder))
            staging.rename(folder)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)  # a name of its own, made above
            raise
        return files

    def accept_restart(self):
        """Only a copy confirmed in the dialog, and only as it was checked then."""
        with self.lock:
            prepared = self.prepared
            if not prepared or self.state["phase"] != "ready":
                raise LibraryError("program_changed")
        try:
            check_folder(prepared.folder, prepared.files)
        except LibraryError as error:
            with self.lock:
                self.prepared = None
                self.state = {"phase": "failed", "version": prepared.offer.version, "error": error.code, "values": error.values}
            raise
        with self.lock:
            self.state = {**self.state, "phase": "restart"}
            self.restart = prepared
        return {"version": prepared.offer.version, "folder": str(prepared.folder), "previous": str(self.root)}


def size_text(language, size):
    """As the page shows it."""
    unit, name = (1024 ** 2, "unit_mb") if size >= 1024 ** 2 else (1024, "unit_kb")
    number = f"{size / unit:.1f}"
    return f"{number if language == 'en' else number.replace('.', ',')} {texts.text(language, name)}"


def fill(text, **values):
    for name, value in values.items():
        text = text.replace(f"{{{name}}}", str(value))
    return text


def available(root=ROOT):
    """Started by start.command on macOS, in a folder beside which another one fits."""
    return (sys.platform == "darwin" and os.environ.get(START_HOME, "").startswith("/") and os.access(root / STARTER, os.X_OK)
            and os.access(DIALOG, os.X_OK) and os.access(root.parent, os.W_OK))


def execute(folder, arguments, env):
    starter = str(folder / STARTER)
    sys.stdout.flush()
    sys.stderr.flush()
    os.execve(starter, [starter, *arguments], env)


def hand_over(prepared, port, state_dir, unfinished="", root=ROOT):
    """Replace this process, after its library and port are free. The Terminal window, its Ctrl+C and the page stay. The new
    copy starts only after a clean end of this one and unchanged up to now. Otherwise this version comes back and says why."""
    arguments, env = ["--port", str(port), "--state-dir", str(state_dir), "--no-browser"], start_env()
    try:
        if unfinished:
            raise LibraryError("program_unfinished", detail=unfinished[:4000])
        check_folder(prepared.folder, prepared.files)
        print(f"Starting WHFM {prepared.offer.version} from {prepared.folder}")
        execute(prepared.folder, arguments, {**env, UPDATED_FROM: str(root)})
    except LibraryError as error:
        problem = {"error": error.code, "values": error.values}
    except OSError as error:
        problem = {"error": "program_python", "values": {"detail": str(error)}}
    problem["version"] = prepared.offer.version
    print(f"WHFM {prepared.offer.version} was not started. {fill(texts.text('en', 'error_' + problem['error']), **problem['values'])}\n"
          f"Starting WHFM {__version__} again.", file=sys.stderr)
    execute(root, [*arguments, "--this-version"], {**env, NOT_STARTED: json.dumps(problem)})


def release_folder(folder):
    """The version parts of an unchanged-looking WHFM-x.y.z folder with a starter, or None."""
    match = FOLDER.fullmatch(folder.name)
    try:
        if (not match or folder.is_symlink() or not (folder / STARTER).is_file()
                or f'__version__ = "{match[1]}"' not in (folder / "whfm" / "__init__.py").read_text(encoding="utf-8").splitlines()):
            return None
    except (OSError, ValueError):
        return None
    return updates.version_parts(match[1])


def note_previous(root=ROOT):
    """This copy runs. Whoever opens the old starter from now on gets here, see open_newest."""
    with suppress(OSError):
        (root / UNFINISHED).unlink(missing_ok=True)  # somebody completed the environment by hand, and no update may clear it
    previous = os.environ.pop(UPDATED_FROM, None)
    if not previous or not release_folder(root):
        return
    previous = Path(previous)
    with suppress(OSError):
        if previous.parent != root.parent or previous == root or not (previous / STARTER).is_file() or os.path.lexists(previous / NOTE) and not (previous / NOTE).is_file():
            return
        draft = previous / f".{NOTE}-{uuid.uuid4().hex}"
        draft.write_text(root.name + "\n", encoding="ascii")
        draft.replace(previous / NOTE)


def newer_copies(root=ROOT):
    """What the notes lead to, each strictly newer than the one before, and the name of a copy that is not there any more."""
    found, version = [], updates.version_parts(__version__)
    while True:
        try:
            with (root / NOTE).open("rb") as stream:
                name = stream.read(80).decode("ascii").strip()
        except (OSError, ValueError):
            return found, None
        match = FOLDER.fullmatch(name)
        if not match or updates.version_parts(match[1]) <= version:
            return found, None
        root = root.parent / name
        newer = release_folder(root)
        if newer is None:
            return found, root
        found.append(root)
        version = newer


def open_newest(arguments, root=ROOT):
    """The old starter opens the newest copy an update left beside it, if that one starts. Otherwise this version opens as always
    and Terminal says why."""
    copies, missing = newer_copies(root)
    problems = [f"{missing} is missing or incomplete."] if missing else []
    for folder in reversed(copies):
        problem = starts(folder)
        if problem is None:
            print(f"{folder.name} is installed next to this folder and opens now.\nFor this version run ./{STARTER} --this-version", flush=True)
            try:
                return execute(folder, arguments, start_env())
            except OSError as error:
                problem = str(error)
        problems.append(f"{folder} cannot start. {reason(problem)}")
    if problems:
        print(*problems, f"Opening WHFM {__version__} instead.", sep="\n", file=sys.stderr, flush=True)
