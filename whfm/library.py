"""Persistent library and deliberately separate MCC copy operations."""

from collections import Counter
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from functools import cache
import hashlib
import itertools
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
from stat import S_ISDIR, S_ISREG
import subprocess
import sys
import threading
import time
import uuid

from .creators import CreatorScan
from . import doubles, lists, rules, texts, versions
from .films import HEADER_SIZE, parse_film
from .games import GAMES, HALO2_SIZE, film_digest, film_header_size, parse_game_film, parse_game_variant, variant_digest
from .hold import hold, release
from .images import LARGE_SIZES, ImageError, cover_edge, make_folder_cover, make_variants, original_facts, target_size
from .mapnames import MapNames
from .names import LocalNames, XUID
from .parser import READER, is_download, parse_variant
from .rebuild import Rebuild
from . import reclaimer
from .reclaimer import parse_reclaimer
from .transfer import (PartExistsError, Transfer, UnconfirmedCopy, check_published, copy_file, digest_file, file_identity,
                       files_of, publish_new, require_source, take_back, verify_copy, write_whole)


# What a folder consists of, apart from its entries.
FOLDER_FIELDS = ("name", "description", "color", "cover_id", "games")
# Variant kinds: MCC folder below LocalFiles/<profile>/<game> and Temporary/UserContent/<game>, file suffix.
KINDS = {"map": ("Map", ".mvar"), "gametype": ("GameType", ".bin")}
# Films exist only in Temporary/UserContent/<game>; they are copied back there under their original name.
FILMS = ("Movie", ".mov")
MAP_NAMES = MapNames()
# The Halo 3 game types MCC ships, by name, for telling which game types of a Reclaimer playlist exist.
SHIPPED_GAME_TYPES = json.loads((Path(__file__).resolve().parent / "resources" / "shipped_gametypes.json").read_text(encoding="utf-8"))["names"]
# Folders exist per type in the library only; the files are never moved.
KEEP_COVER = object()
FOLDER_KINDS = ("map", "gametype", "film", "playlist")
# A folder's optional color, one of a fixed set so that every style shows it well; "" is none.
FOLDER_COLORS = ("red", "orange", "yellow", "green", "teal", "blue", "purple", "pink")
# Entry IDs as WHFM gives them (32 hex digits, or a UUID with hyphens); only such a plain name is used as a folder.
ENTRY_ID = re.compile(r"[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# Only names WHFM generates may be cleaned up without a database reference. Rebuilds add a revision before the size.
IMAGE_FILE = re.compile(r"[0-9a-f]{32}-(?:(?:[0-9a-f]{32}-)?(?:gr|960|480)\.webp|original\.(?:png|jpg|webp|gif|avif|bmp|tif))")


def show_in_file_manager(path):
    """Open the system file manager at a file: Explorer selects it, macOS reveals it, elsewhere its folder opens.
    Never through a shell. Explorer splits its switches at commas, so the path is quoted inside one command line;
    Windows paths cannot contain quotes."""
    if sys.platform == "win32":
        from . import winfront
        before = winfront.explorer_windows()
        subprocess.Popen(f'explorer.exe /select,"{path}"')
        # Started from the background service, Explorer would open behind the browser; the window of the folder is brought forward.
        threading.Thread(target=winfront.front_folder_window, args=(path.parent, before), daemon=True).start()
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def now():
    return datetime.now(timezone.utc).isoformat()


def file_date(path):
    """When a file was last written; None for a date no calendar here holds. Counted from 1970, which also works before it."""
    return file_timestamp(path.stat().st_mtime)


def file_timestamp(seconds):
    try:
        return (datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat()
    except OverflowError:
        return None


# MCC's limits per folder. Observed on Windows in September 2026: 12 films (with a 13th one film disappeared from disk;
# which one was not checked) and 50 map variants (51 in a profile: all 51 files stay on disk, MCC's counter shows 50/50).
# That MCC then saves no new variants comes from a community guide, not measured. Expected, not measured: 50 game types,
# treated like map variants.
BADGES = ("installed", "archived", "temporary", "profiles", "folder", "reclaimer", "labels")
PICTURE_HEIGHTS = (200, 225, 250, 275, 300, 325, 350)
# The fields a card's three places (a below the type line, b bottom left, c bottom right) may show, per type; "none"
# leaves a place empty. Only choices that differ from the default card are stored.
CARD_FIELDS = {
    "map": ("map", "creator", "variant_date", "file_date", "archived_date", "file_size", "map_id", "xuid"),
    "gametype": ("base_mode", "creator", "variant_date", "file_date", "archived_date", "file_size", "xuid"),
    "film": ("map", "film_length", "film_start", "players", "creator", "file_size"),
}


def card_fields_valid(value):
    return isinstance(value, dict) and all(
        kind in CARD_FIELDS and isinstance(places, dict) and all(
            place in ("a", "b", "c") and isinstance(field, str) and (field == "none" or field in CARD_FIELDS[kind])
            for place, field in places.items())
        for kind, places in value.items())


def is_bool(value):
    return type(value) is bool


def card_type_labels_valid(value):
    return isinstance(value, dict) and all(kind in CARD_FIELDS and is_bool(label) for kind, label in value.items())


# What each stored setting may hold. settings.json is checked against these when it is loaded, and every save too.
SETTING_RULES = {
    "mcc_root": lambda value: isinstance(value, str) and bool(value.strip()),
    "archive_root": lambda value: isinstance(value, str) and bool(value.strip()),
    "reclaimer_root": lambda value: isinstance(value, str) and bool(value.strip()),
    "profile": lambda value: isinstance(value, str),
    "language": lambda value: isinstance(value, str) and value in texts.TEXTS,
    "languages": lambda value: isinstance(value, list) and all(isinstance(code, str) and code in texts.TEXTS for code in value) and len(set(value)) == len(value),
    "style": lambda value: value in ("green", "blue", "mono"),
    "theme": lambda value: value in ("dark", "light"),
    "detail": lambda value: type(value) is int and 1 <= value <= 5,
    "map_names": lambda value: isinstance(value, str) and value in ("auto", "file", *texts.TEXTS),
    "time_basis": lambda value: value in ("then", "mcc", "utc"),
    "tile_colors": lambda value: value in ("varied", "uniform"),
    "version_cards": lambda value: value in ("oldest", "newest"),
    "name_display": lambda value: value in ("own", "own_original"),
    "large_size": lambda value: type(value) is int and value in LARGE_SIZES,
    "detail_image_height": lambda value: type(value) is int and value in PICTURE_HEIGHTS,
    "hidden_badges": lambda value: isinstance(value, list) and all(isinstance(badge, str) and badge in BADGES for badge in value),
    "card_fields": card_fields_valid,
    "card_type_labels": card_type_labels_valid,
    "check_updates": lambda value: value is None or is_bool(value),
    "check_pack_updates": is_bool,
    "gallery_on_open": is_bool,
    **{key: is_bool for key in ("show_date", "show_time", "show_seconds", "allow_over_limit", "keep_originals", "never_lookup", "show_ratings", "half_stars", "show_reclaimer")},
}
LIMITS = {"map": 50, "gametype": 50, "film": 12}
MCC_SUFFIXES = {".mvar", ".bin", ".mov"}


def move_to_trash(path):
    """Put a file into the recycle bin, from where it can be restored; only Windows has one here."""
    if sys.platform != "win32":
        raise LibraryError("trash_unavailable", reason="no_bin")
    from . import wintrash
    wintrash.to_trash(path)


def check_trash(paths):
    """Refuses before the first file moves when the recycle bin would not keep them all: where the bin is switched off or
    too small, Windows deletes for good, without asking."""
    if sys.platform != "win32":
        raise LibraryError("trash_unavailable", reason="no_bin")
    from . import wintrash
    reason = wintrash.refusal(paths)
    if reason:
        raise LibraryError("trash_unavailable", reason=reason)


def own_mcc_file(path, root):
    """A file WHFM may move out of MCC: of a kind WHFM reads, inside the MCC folder by its plain path, not reached
    through a junction, a symbolic link or "..", and an existing file."""
    plain = Path(os.path.abspath(path))
    inside = os.path.normcase(str(plain)).startswith(os.path.normcase(str(root)) + os.sep)
    return (".." not in Path(path).parts and plain.suffix.lower() in MCC_SUFFIXES and inside and plain.is_file()
            and not plain.is_symlink() and os.path.normcase(str(plain.resolve())) == os.path.normcase(str(plain)))


def source_id(path, raw_digest):
    """A file in MCC or Reclaimer, named by its place and its content: when it changes it is another source, and what was
    asked and confirmed about the old one no longer finds it."""
    return hashlib.sha256(f"{path}\0{raw_digest}".encode()).hexdigest()


def still_the_same(path, raw_digest):
    """Whether a file has exactly these bytes, read right now."""
    try:
        return digest_file(path) == raw_digest
    except OSError:
        return False


@cache
def windows_file_info():
    import ctypes
    from ctypes import wintypes

    class BasicInfo(ctypes.Structure):
        _fields_ = [("created", ctypes.c_longlong), ("accessed", ctypes.c_longlong),
                    ("written", ctypes.c_longlong), ("changed", ctypes.c_longlong), ("attributes", wintypes.DWORD)]

    get_info = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    get_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.POINTER(BasicInfo), wintypes.DWORD]
    get_info.restype = wintypes.BOOL
    return get_info, BasicInfo


def windows_stamp(stream):
    """FILE_BASIC_INFO.ChangeTime also moves when a writer restores LastWriteTime."""
    import ctypes
    import msvcrt
    get_info, basic_info = windows_file_info()
    fields = basic_info()
    if get_info(msvcrt.get_osfhandle(stream.fileno()), 0, ctypes.byref(fields), ctypes.sizeof(fields)) and fields.changed:
        return f"win:{fields.created}:{fields.changed}"
    return None


def archive_change_time(path, facts):
    if os.name != "nt":
        return facts.st_ctime_ns
    with path.open("rb") as stream:
        if not os.path.samestat(facts, os.fstat(stream.fileno())):
            return None
        return windows_stamp(stream)


def archive_identity(path, facts):
    """Keep large device and file IDs as text. Unknown identities require a full read."""
    stamp = archive_change_time(path, facts)
    if not facts.st_ino or stamp is None or abs(facts.st_mtime_ns) >= 1 << 63:
        return None
    return f"1:{facts.st_dev}:{facts.st_ino}:{stamp}"


def file_facts(path):
    """Size and date of a skipped or unreadable file, for the list in the interface; empty if the file is gone."""
    try:
        return {"size": path.stat().st_size, "file_date": file_date(path)}
    except OSError:
        return {}


class LibraryError(ValueError):
    def __init__(self, code, **values):
        super().__init__(code)
        self.code = code
        self.values = values  # shown in the message, such as which MCC folder is full


def default_state_dir():
    return Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local" / "share")) / "WHFM"


def default_mcc_root():
    return Path.home() / "AppData" / "LocalLow" / "MCC"


def clean_path(value):
    """A folder as typed or pasted (also in quotes, as File Explorer copies it), made absolute; "" when empty."""
    path = str(value).strip()
    if len(path) >= 2 and path[0] == path[-1] and path[0] in ('"', "'"):
        path = path[1:-1]
    return str(Path(path).expanduser().resolve()) if path else ""


def default_reclaimer_root():
    return reclaimer.default_root()


def plain_variant(metadata):
    """Only a recognized MCC variant ending exactly at its own boundary is an upgrade."""
    if metadata.get("kind") not in KINDS or metadata.get("metadata_status") != "read" or metadata.get("placeholder"):
        return False
    boundary = HALO2_SIZE if metadata.get("game") == "Halo2" else metadata.get("container_size")
    return boundary is not None and metadata["size"] == boundary


def plain_source(source):
    return source["source_kind"] in ("temporary", "local") and plain_variant(source["metadata"])


def original_place(relative_path):
    """Where an archived original can go back to: a Reclaimer JSON or film only into Reclaimer's folder, an MCC .mvar,
    .bin or .mov into MCC."""
    return "reclaimer" if PurePosixPath(relative_path).suffix.lower() in (".json", ".film") else "mcc"


def places_of(metadata, originals, sources):
    """Where an entry can be copied back to: "mcc", "reclaimer" or both. A map variant or game type goes where its original
    belongs. A film has the same bytes in both places, so one original serves every place it was seen in."""
    places = {original_place(original["relative_path"]) for original in originals}
    if metadata.get("kind") == "film":
        places |= {"reclaimer" if source["source_kind"] == "reclaimer" else "mcc" for source in sources}
        if metadata.get("imported_mcc"):
            places.add("mcc")
    return sorted(places)


def revision_of(entry, member, pending=(), mcc=()):
    """What deleting an entry would destroy (versions.stamp); member: its place in a version group. A film archived again has
    its old ID, and an original that is whole again its old hash, so whether it is there and whole counts, too. The rating
    stays out: the page notes it by itself, without a new state."""
    fields = [entry["archived_at"], entry["display_name"], entry["creator"], entry["notes"], entry["folder_id"], entry["label_ids"],
              [[original[key] for key in ("raw_digest", "relative_path", "there", "present")] for original in entry["originals"]],
              sorted(shot["id"] for shot in entry["screenshots"]), member and member["revision"]]
    if pending:
        fields.append(pending)
        fields.append(sorted(source["id"] for source in mcc))
    return versions.stamp(fields)


def padding_status(path, raw):
    """Keep missing and unreadable distinct from a positively identified cleanup copy."""
    from .importing import checked_copy
    try:
        facts = path.lstat()
        if not S_ISREG(facts.st_mode) or facts.st_nlink != 1:
            raise OSError("not an independent original")
        identity, actual = checked_copy(path)
        return identity, "missing" if identity is None else "verified" if actual == raw else "changed"
    except FileNotFoundError:
        return None, "missing"
    except (OSError, RuntimeError):
        return None, "unreadable"


def padding_revisions(root, db):
    """Check all pending files even if the corresponding clean original is currently unavailable."""
    from .importing import valid_destination
    result = {}
    for key, name, raw, plain in db.execute(
            "SELECT entry_id, relative_path, candidate, plain FROM padding_checks ORDER BY entry_id, relative_path, candidate"):
        if not valid_destination(name, raw) or not name.startswith(f"files/{key}/") or not name.endswith((".bin", ".mvar")):
            continue
        identity, status = padding_status(root / name, raw)
        result.setdefault(key, []).append((name, raw, plain, identity, status))
    return result


def pending_paths(root, copies):
    """Report the spelling on disk, including a Windows filename such as ABC.BIN."""
    paths = set()
    for name, _, _, identity, status in copies:
        if status != "verified":
            continue
        try:
            path = root / name
            actual = path.resolve(strict=True)
            if actual == path and file_identity(actual, follow_symlinks=False) == identity:
                paths.add(str(actual))
        except (OSError, RuntimeError):
            continue
    return sorted(paths)


def batch_place(kind, places, target):
    """Where a batch copies an entry, "mcc" or "reclaimer", from the places it can go to (places_of) and the chosen target."""
    if kind == "film":
        return "reclaimer" if target == "reclaimer" and "reclaimer" in places else next(iter(places), "mcc")
    return "mcc" if "mcc" in places else "reclaimer"


def part_warnings(folder):
    """Age alone cannot prove ownership. An interrupted or concurrent copy may belong to another library."""
    for part in folder.glob("*.whfm-part") if folder.is_dir() else ():
        try:
            facts = part.lstat()
            if S_ISREG(facts.st_mode) and time.time() - max(facts.st_mtime, getattr(facts, "st_birthtime", facts.st_ctime)) > 600:
                yield {"code": "unverified_part", "path": str(part)}
        except FileNotFoundError:
            pass
        except OSError as error:
            yield {"code": "scan_file", "path": str(part), "detail": str(error)}


@contextmanager
def connect(archive):
    connection = sqlite3.connect(archive / "catalog.sqlite3")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def folder_games(db):
    """No rows means all games, including games added in later versions."""
    allowed = {}
    for folder_id, game in db.execute("SELECT folder_id, game FROM folder_games ORDER BY folder_id, game"):
        allowed.setdefault(folder_id, []).append(game)
    return allowed


def valid_games(kind, games):
    return (isinstance(games, list) and len(games) <= len(GAMES)
            and all(isinstance(game, str) and kind in GAMES.get(game, ()) for game in games)
            and len(set(games)) == len(games))


class StartupCancelled(BaseException):
    """Unwind the initial scan without treating each remaining file as unreadable."""


class Library:
    def __init__(self, state_dir=None):
        self.startup_stop = None
        self.state_dir = Path(state_dir or default_state_dir()).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config_file = self.state_dir / "settings.json"
        self.config = {
            "mcc_root": str(default_mcc_root()), "reclaimer_root": str(default_reclaimer_root()),
            "archive_root": str(self.state_dir / "Library"), "profile": "", "language": "en",
            # The languages in the box at the top, in this order; with fewer than two there is no box.
            "languages": [code for code in texts.IN_THE_BOX if code in texts.TEXTS],
            "style": "green", "theme": "dark", "detail": 3, "map_names": "auto",
            # Shown times: local time on that day ("then"), as MCC shows them, or UTC.
            "time_basis": "then",
            # Display: card colors, which card of a version group comes first (oldest: as in its timeline), which parts of a date
            # show, own name alone or with the original name.
            "tile_colors": "varied", "version_cards": "oldest", "show_date": True, "show_time": True, "show_seconds": False, "name_display": "own",
            "allow_over_limit": False,  # install into a full MCC folder after asking once
            # Screenshots: keep the received file next to the WebP versions, long edge of the large view, picture height in the details.
            "keep_originals": False, "large_size": 1920, "detail_image_height": 300,
            # Card badges switched off, and never asking PlayerDB for creator names.
            "hidden_badges": [], "never_lookup": False,
            "check_updates": None,  # ask before the first GitHub release check
            "check_pack_updates": False,
            "gallery_on_open": False,
            "show_reclaimer": True,
            "show_ratings": False, "half_stars": False,
            # The fields chosen for the cards' three places, per type, where they differ from the default card.
            "card_fields": {},
            "card_type_labels": {kind: True for kind in CARD_FIELDS},
        }
        self.settings_problem = None
        data = self.read_settings()
        if data is not None:
            try:
                stored = json.loads(data.decode("utf-8"))
            except (ValueError, RecursionError):
                stored = None  # a damaged file: the defaults
            # A value that was edited by hand or damaged falls back to its default instead of breaking the page. The file
            # is saved aside before a save could overwrite it, and the page says what fell back and where the file is.
            if isinstance(stored, dict):
                # Before 0.28 the middle three buttons offered different heights. Keep the nearest one.
                height = stored.get("detail_image_height")
                if type(height) is int:
                    stored["detail_image_height"] = {230: 225, 260: 250, 280: 275}.get(height, height)
                if isinstance(stored.get("languages"), list):  # a language whose file is gone just leaves the box
                    stored["languages"] = [code for code in stored["languages"] if isinstance(code, str) and code in texts.TEXTS]
                self.config.update({key: value for key, value in stored.items() if key not in SETTING_RULES or SETTING_RULES[key](value)})
                fallen = [key for key, value in stored.items() if key in SETTING_RULES and not SETTING_RULES[key](value)]
            else:
                fallen = ["file"]
            if fallen:
                self.settings_problem = {"fields": fallen, "backup": str(self.keep_broken_settings(data))}
        self.sources = {}
        self.unreadable_originals = set()  # kept originals that could not be read when making a screenshot again
        self.scan_result = self.nothing_read()
        self.local_names = LocalNames()
        self.creator_ids = set()
        self.creator_counts = Counter()
        self.creator_scan = CreatorScan(allowed=lambda: not self.config["never_lookup"], ended=lambda: self.let_go())
        self.transfer = Transfer()
        self.rebuild = Rebuild()
        # Held by the service for every request, and by the rebuild for storing one screenshot, so that neither ever meets
        # the other halfway: no entry goes, no file is cleared and no other library opens while new pictures are written.
        self.lock = threading.RLock()
        self.merge_problems = {}  # per library opened since the start: why its double entries could not be merged, "" if all is well
        # The open library and the locks (whfm.hold): its own, and that of a library left while something was still written there.
        self.archive, self.locks, self.copying = None, {}, None
        self.import_roots = set()
        self.recovered_backups = {}
        self.unverified_import_images = set()  # absolute paths when recording an import warning in SQLite failed
        self.import_stages = set()  # only these folders can still be waiting for their first part
        self.damaged = set()  # archived originals whose content is no longer the one that was stored
        self.unchecked_originals = set()  # pre-existing files still awaiting verification after opening an archive
        # Every state gets a number, so that the page can tell the older of two answers. A new start counts from 1 again.
        self.service, self.numbers = uuid.uuid4().hex, itertools.count(1)
        try:
            self.open_archive()
        except BaseException:
            self.close()
            raise

    def nothing_read(self):
        """What a refresh tells before the first one."""
        return {"sources": [], "warnings": [], "scan_failed": False, "unreadable_folders": [], "profiles": [], "profile_names": {},
                "installed_count": 0, "installed_counts": {kind: 0 for kind in (*KINDS, "film")}, "skipped": 0,
                "skipped_files": [], "folder_counts": {}, "game_counts": {"temporary": {}},
                "reclaimer": {"root": self.config["reclaimer_root"], "present": False, "counts": {}}}

    def close(self):
        """Lets go of the library, so that another WHFM can open it. Ending WHFM does the same."""
        with self.lock:
            self.archive = None
            self.let_go()

    def let_go(self):
        """Lets go of every library but the open one and those a copy or a lookup of names started in and still writes to."""
        with self.lock:
            lookup = self.creator_scan.snapshot()
            busy = {self.archive, self.copying, Path(lookup["library"]) if lookup["running"] else None}
            for folder in set(self.locks) - busy - self.import_roots:
                release(self.locks.pop(folder))

    @contextmanager
    def importing_to(self, archive):
        """Keep the original folder locked but let the UI read, change settings and switch libraries."""
        with self.lock:
            root = self.archive
            if root is None or str(root) != archive or root in self.import_roots:
                raise LibraryError("import_expired")
            self.import_roots.add(root)
        try:
            yield root
        finally:
            with self.lock:
                self.import_roots.remove(root)
                self.let_go()

    def start_transfer(self, action, files_total, bytes_total, work, destination=None):
        """One background copy (whfm.transfer). It stays with the library it started in, which stays locked until it ends."""
        def job(transfer):
            try:
                work(transfer)
            finally:
                self.copying = None
                self.let_go()
        with self.lock:
            if self.copying is not None or self.transfer.snapshot()["running"]:
                raise LibraryError("transfer_running")
            self.copying = self.archive
            try:
                self.transfer.start(action, files_total, bytes_total, job, destination)
            except BaseException:
                self.copying = None
                raise

    def read_settings(self):
        """The settings file as it is, None if there is none. One that cannot be read ends the start: with the defaults instead,
        the next click would store them over it, and the own library folder would be forgotten."""
        for wait in (*[.2] * 9, None):
            try:
                return self.config_file.read_bytes()
            except FileNotFoundError:
                return None
            except OSError as error:
                if wait is None:
                    raise LibraryError("settings_unreadable") from error
                time.sleep(wait)

    def open_archive(self):
        archive = Path(self.config["archive_root"]).expanduser().resolve()
        mcc = Path(self.config["mcc_root"]).expanduser().resolve()
        repo = Path(__file__).resolve().parent.parent
        if archive.is_relative_to(mcc) or archive.is_relative_to(repo):
            raise LibraryError("archive_location")
        archive.mkdir(parents=True, exist_ok=True)
        for folder in list(self.locks):  # the same folder by another way is the same library
            try:
                if folder != archive and os.path.samefile(folder, archive):
                    archive = folder
            except OSError:
                pass  # the library open until now is out of reach (its drive is gone): not this one
        if archive not in self.locks:
            held = hold(archive)
            if held is None:
                raise LibraryError("library_in_use", path=str(archive))
            self.locks[archive] = held  # save_settings lets go of the library open before, once everything about the new one is stored
        opening = self.archive != archive
        if opening:
            self.damaged = set()
        self.archive = archive
        from . import packs
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS entries (
                    id TEXT PRIMARY KEY, digest TEXT UNIQUE NOT NULL, metadata TEXT NOT NULL,
                    display_name TEXT NOT NULL DEFAULT '', creator TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '', archived_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS originals (
                    entry_id TEXT NOT NULL REFERENCES entries(id), raw_digest TEXT NOT NULL,
                    relative_path TEXT NOT NULL, filename TEXT NOT NULL, file_date TEXT,
                    PRIMARY KEY(entry_id, raw_digest));
                CREATE TABLE IF NOT EXISTS sources (
                    entry_id TEXT NOT NULL REFERENCES entries(id), path TEXT NOT NULL,
                    source_kind TEXT NOT NULL, profile TEXT NOT NULL, seen_at TEXT NOT NULL,
                    PRIMARY KEY(entry_id, path));
                CREATE TABLE IF NOT EXISTS installations (
                    path TEXT PRIMARY KEY, entry_id TEXT NOT NULL REFERENCES entries(id),
                    raw_digest TEXT NOT NULL, profile TEXT NOT NULL, mcc_root TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS screenshots (
                    id TEXT PRIMARY KEY, entry_id TEXT NOT NULL REFERENCES entries(id),
                    relative_path TEXT NOT NULL, thumbnail_path TEXT NOT NULL,
                    filename TEXT NOT NULL, added_at TEXT NOT NULL);
                -- Separate table without a foreign key: 0.2 code keeps inserting and deleting
                -- screenshots rows unchanged if the library is opened by an older version.
                CREATE TABLE IF NOT EXISTS screenshot_variants (
                    shot_id TEXT NOT NULL, name TEXT NOT NULL, relative_path TEXT NOT NULL,
                    width INTEGER NOT NULL, height INTEGER NOT NULL, PRIMARY KEY(shot_id, name));
                CREATE TABLE IF NOT EXISTS screenshot_thumbnails (
                    shot_id TEXT PRIMARY KEY, path TEXT NOT NULL, digest TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS screenshot_previews (
                    shot_id TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(shot_id, digest));
                CREATE TABLE IF NOT EXISTS screenshot_files (
                    shot_id TEXT NOT NULL, path TEXT NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(shot_id, path));
                CREATE TRIGGER IF NOT EXISTS forget_screenshot_files AFTER DELETE ON screenshots
                    BEGIN DELETE FROM screenshot_files WHERE shot_id=OLD.id; END;
                CREATE TRIGGER IF NOT EXISTS forget_previews AFTER DELETE ON screenshots
                    BEGIN DELETE FROM screenshot_previews WHERE shot_id=OLD.id; END;
                CREATE TRIGGER IF NOT EXISTS forget_thumbnail AFTER DELETE ON screenshots
                    BEGIN DELETE FROM screenshot_thumbnails WHERE shot_id=OLD.id; END;
                -- Files moved to legacy-images by --migrate-images; only these can be cleaned up.
                CREATE TABLE IF NOT EXISTS legacy_images (
                    relative_path TEXT PRIMARY KEY, shot_id TEXT NOT NULL, sha256 TEXT NOT NULL,
                    moved_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS protected_images (relative_path TEXT PRIMARY KEY);
                -- A failed import check can invalidate a path even after the image was catalogued.
                -- Keep that evidence independent of screenshot and folder deletion.
                CREATE TABLE IF NOT EXISTS unverified_images (relative_path TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS migrated_views (
                    shot_id TEXT NOT NULL, name TEXT NOT NULL, width INTEGER NOT NULL,
                    height INTEGER NOT NULL, digest TEXT NOT NULL, PRIMARY KEY(shot_id, name));
                CREATE TRIGGER IF NOT EXISTS forget_migrated_views AFTER DELETE ON screenshots
                    BEGIN DELETE FROM migrated_views WHERE shot_id=OLD.id; END;
                -- One row per creator XUID. gamertag keeps the last found name; status is the last
                -- result: open, found, not_found (confirmed by the provider) or error (unclear).
                CREATE TABLE IF NOT EXISTS creator_names (
                    xuid TEXT PRIMARY KEY, gamertag TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open', found_at TEXT, tried_at TEXT, detail TEXT NOT NULL DEFAULT '');
                -- Whole-file hashes by path, size and modification time. Film sources also check their header.
                CREATE TABLE IF NOT EXISTS file_hashes (
                    path TEXT PRIMARY KEY, size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL, sha256 TEXT NOT NULL);
                -- Keep old file_hashes compatible with earlier versions, which write four columns.
                CREATE TABLE IF NOT EXISTS film_headers (
                    path TEXT PRIMARY KEY, sha256 TEXT NOT NULL, header TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS archive_identities (
                    path TEXT PRIMARY KEY REFERENCES file_hashes(path) ON DELETE CASCADE,
                    sha256 TEXT NOT NULL, identity TEXT NOT NULL);
                -- Folders per type (one level); an entry lies in at most one folder. Separate tables, so that
                -- older versions keep opening the library.
                CREATE TABLE IF NOT EXISTS folders (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS folder_games (
                    folder_id TEXT NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
                    game TEXT NOT NULL, PRIMARY KEY(folder_id, game));
                CREATE TABLE IF NOT EXISTS entry_folders (
                    entry_id TEXT PRIMARY KEY REFERENCES entries(id), folder_id TEXT NOT NULL REFERENCES folders(id));
                -- The order of an entry's screenshots (0.12.0). A table of its own, so that older versions keep adding
                -- screenshots; a screenshot without a row here (new, or added by an older version) comes after the ordered ones.
                CREATE TABLE IF NOT EXISTS screenshot_order (shot_id TEXT PRIMARY KEY, position INTEGER NOT NULL);
                -- A folder's description and color (0.15.0). A table of its own, so that older versions keep creating
                -- folders with their four values; a folder without a row here has neither.
                CREATE TABLE IF NOT EXISTS folder_details (folder_id TEXT PRIMARY KEY, description TEXT NOT NULL, color TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS folder_covers (
                    folder_id TEXT PRIMARY KEY REFERENCES folders(id) ON DELETE CASCADE, cover_id TEXT UNIQUE NOT NULL);
                CREATE TABLE IF NOT EXISTS retired_covers (cover_id TEXT PRIMARY KEY);
                -- One to ten half stars. An unrated entry has no row.
                CREATE TABLE IF NOT EXISTS entry_ratings (
                    entry_id TEXT PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
                    rating INTEGER NOT NULL CHECK(typeof(rating) = 'integer' AND rating BETWEEN 1 AND 10));
            """ + doubles.TABLES + lists.TABLES + versions.TABLES + packs.TABLES)
        # The library lock is held, so another WHFM cannot be filling one of these folders.
        from .importing import discard_parts
        if self.archive not in self.import_roots and self.archive != self.copying:
            with self.db() as db:
                recovered = self.recovered_backups.setdefault(self.archive, set())
                healed = discard_parts(self.archive, db, recovered, unverified_images=self.unverified_import_images)
                self.damaged = self.damaged.difference(healed)
        self.cleanup_covers()
        # A library from before 0.20.0 brings entries of the same variant together, once. When that fails, everything is as
        # before; the page says so, and the next start tries again.
        if self.archive not in self.merge_problems:
            try:
                doubles.merge(self.archive, connect, self.config["language"])
                self.merge_problems[self.archive] = ""
            except Exception as error:
                self.merge_problems[self.archive] = str(error) or type(error).__name__
            self.index_thumbnails()
        if opening:
            with self.db() as db:
                self.unchecked_originals = {row[0] for row in db.execute("SELECT relative_path FROM originals")}

    def db(self):
        return connect(self.archive)

    def keep_broken_settings(self, data):
        """Keeps a settings file that could not be used fully next to it, once per content, as settings.json.broken-<time>."""
        for path in sorted(self.state_dir.glob("settings.json.broken*")):
            try:
                if path.read_bytes() == data:
                    return path
            except OSError:
                pass
        stamp, number = time.strftime("%Y%m%d-%H%M%S"), 2
        path = self.state_dir / f"settings.json.broken-{stamp}"
        while path.exists():  # never over another copy
            path, number = self.state_dir / f"settings.json.broken-{stamp}-{number}", number + 1
        path.write_bytes(data)
        return path

    def save_settings(self, values):
        if values.get("never_lookup") is True:
            self.creator_scan.cancel()
        updated = dict(self.config)
        for key in ("check_updates", "check_pack_updates", "gallery_on_open"):
            if key in values:
                updated[key] = values[key]
        for key in ("mcc_root", "archive_root", "reclaimer_root", "profile", "language", "style", "theme", "map_names", "time_basis"):
            if key in values:
                updated[key] = str(values[key]).strip()
        for key in ("archive_root", "mcc_root", "reclaimer_root"):
            updated[key] = clean_path(updated[key])
            if not updated[key]:
                raise LibraryError("missing_path")
        if "languages" in values:
            updated["languages"] = values["languages"]
        if not all(SETTING_RULES[key](updated[key]) for key in ("language", "languages")):
            raise LibraryError("invalid_language")
        if updated["style"] not in ("green", "blue", "mono") or updated["theme"] not in ("dark", "light"):
            raise LibraryError("invalid_look")
        # How much the page shows: 1 starter, 2 simple, 3 normal, 4 more, 5 debug.
        if "detail" in values:
            updated["detail"] = values["detail"]
        if type(updated["detail"]) is not int or not 1 <= updated["detail"] <= 5:
            raise LibraryError("invalid_detail")
        # Map names as the .map file name or in a language of their own; auto follows the interface language.
        if not SETTING_RULES["map_names"](updated["map_names"]):
            raise LibraryError("invalid_map_names")
        for key in ("show_date", "show_time", "show_seconds", "allow_over_limit", "keep_originals", "never_lookup", "show_ratings", "half_stars", "show_reclaimer"):
            if key in values:
                updated[key] = values[key]
            if type(updated[key]) is not bool:
                raise LibraryError("invalid_extra")
        for key, allowed in (("tile_colors", ("varied", "uniform")), ("version_cards", ("oldest", "newest")), ("name_display", ("own", "own_original"))):
            if key in values:
                updated[key] = str(values[key])
            if updated[key] not in allowed:
                raise LibraryError("invalid_extra")
        if "hidden_badges" in values:
            hidden = values["hidden_badges"]
            if not isinstance(hidden, list) or not all(isinstance(badge, str) and badge in BADGES for badge in hidden):
                raise LibraryError("invalid_extra")
            updated["hidden_badges"] = [badge for badge in BADGES if badge in hidden]
        if "card_fields" in values:
            if not card_fields_valid(values["card_fields"]):
                raise LibraryError("invalid_extra")
            updated["card_fields"] = {kind: dict(places) for kind, places in values["card_fields"].items() if places}
        if "card_type_labels" in values:
            if not card_type_labels_valid(values["card_type_labels"]):
                raise LibraryError("invalid_extra")
            updated["card_type_labels"] = {kind: values["card_type_labels"].get(kind, True) for kind in CARD_FIELDS}
        for key, allowed in (("large_size", LARGE_SIZES), ("detail_image_height", PICTURE_HEIGHTS)):
            if key in values:
                updated[key] = values[key]
            if type(updated[key]) is not int or updated[key] not in allowed:
                raise LibraryError("invalid_extra")
        if not all(rule(updated[key]) for key, rule in SETTING_RULES.items()):
            raise LibraryError("invalid_extra")
        kept = ("config", "archive", "sources", "scan_result", "damaged", "unchecked_originals", "creator_ids", "creator_counts")
        before = {name: getattr(self, name) for name in kept}
        self.config = updated
        try:
            self.open_archive()
            # Only the settings' own form sends the folders; a click on the language or the detail level reads no folder again.
            if {"mcc_root", "archive_root", "reclaimer_root", "profile"} & set(values):
                self.sources, self.scan_result = {}, self.nothing_read()
                self.creator_ids, self.creator_counts = set(), Counter()
                state = self.scan()
            else:
                state = self.state()
            temp = self.config_file.with_suffix(".tmp")
            temp.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
            temp.replace(self.config_file)
        except BaseException:  # whatever fails, also a full disk while storing: everything stays with the library that was open
            for name, value in before.items():
                setattr(self, name, value)
            self.let_go()
            raise
        self.let_go()
        self.settings_problem = None  # the file is whole again; a kept copy stays
        if self.config["never_lookup"]:
            self.creator_scan.cancel()  # a lookup still running stops at once, also in the middle of a pause
        return {**state, "first_start": False, "settings_problem": None}

    def check_startup(self):
        if self.startup_stop is not None and self.startup_stop.is_set():
            raise StartupCancelled()

    def scan(self):
        """Read MCC's and Reclaimer's folders again; returns the state. When that fails as a whole, the page says so and shows
        what was read before. Previews use read_folders, which changes no file."""
        try:
            self.read_folders()
            self.clear_known_parts()
        except Exception as error:
            self.scan_warning(error)
        return self.state()

    def scan_warning(self, error):
        path = str(self.archive / "catalog.sqlite3") if isinstance(error, sqlite3.Error) else self.config["mcc_root"]
        warning = {"code": "scan_file", "path": path, "detail": str(error)}
        warnings = self.scan_result["warnings"]
        self.scan_result = {**self.scan_result, "scan_failed": True, "unreadable_folders": [],
                            "warnings": warnings if warning in warnings else [*warnings, warning]}

    def read_folders(self):
        """What scan() does without building the state, for actions that read the folders and go on."""
        self.scan_result = {**self.scan_result, "scan_failed": True, "unreadable_folders": []}
        root = Path(self.config["mcc_root"]).expanduser().resolve()
        local = root / "LocalFiles"
        # One file or folder that cannot be read, whatever its content does to a reader, is named in the warnings and never stops
        # the refresh.
        sources, warnings, skipped = {}, [], []
        unreadable, counts_by_folder = set(), {}

        def failed(folder, error):
            if str(folder) not in unreadable:
                unreadable.add(str(folder))
                warnings.append({"code": "scan_file", "path": str(folder), "detail": str(error)})

        def listed(folder, suffix):
            try:
                with os.scandir(folder) as listing:
                    entries = [item for item in listing if item.name.lower().endswith(suffix)]
                # A directory with a game-file extension still deserves a warning, but takes no slot.
                counts_by_folder[folder] = sum(item.is_file() for item in entries)
                return sorted(Path(item.path) for item in entries)
            except FileNotFoundError:
                counts_by_folder[folder] = 0
                return []
            except OSError as error:
                failed(folder, error)
                counts_by_folder[folder] = None
                return []

        try:
            profiles = sorted(p.name for p in local.iterdir() if p.is_dir())
        except FileNotFoundError:
            profiles = []
        except OSError as error:
            profiles = []
            failed(local, error)
        directories = []
        for game, kinds in GAMES.items():
            for variant_kind, (subfolder, suffix) in KINDS.items():
                if variant_kind in kinds:
                    directories += [(self.mcc_folder(root, profile, game, subfolder), "local", profile, variant_kind, suffix, game) for profile in profiles]
                    directories.append((self.mcc_folder(root, "temporary", game, subfolder), "temporary", "", variant_kind, suffix, game))
        if profiles and not self.config["profile"]:
            self.config["profile"] = profiles[0]  # nobody chose one: the first one found stays it, also when others come later
        if not root.is_dir():
            warnings.append({"code": "mcc_missing", "path": str(root)})
        # The batch worker's final scan follows its last copy, before it reports completion.
        copying = self.transfer.snapshot()["running"] and threading.current_thread() is not self.transfer.thread
        if not copying:
            for folder in {folder for folder, *_ in directories}:
                warnings.extend(part_warnings(folder))
        for folder, kind, profile, variant_kind, suffix, game in directories:
            self.check_startup()
            for path in listed(folder, suffix):
                self.check_startup()
                try:
                    metadata = parse_game_variant(path.read_bytes(), variant_kind, game)
                    if metadata["placeholder"]:  # an untouched base map: 304 bytes that only name the map
                        skipped.append({"path": str(path), "map": MAP_NAMES.resolve(metadata), "sha256": metadata["raw_digest"], **file_facts(path)})
                        continue
                    key = source_id(path, metadata["raw_digest"])
                    sources[key] = {
                        "id": key, "path": str(path), "filename": path.name,
                        "source_kind": kind, "profile": profile, "file_date": file_date(path),
                        "metadata": metadata,
                    }
                except Exception as error:
                    warnings.append({"code": "scan_file", "path": str(path), "detail": str(error), **file_facts(path)})
        films = []
        for game in (game for game, kinds in GAMES.items() if "film" in kinds):
            movies = self.mcc_folder(root, "temporary", game, FILMS[0])
            films += [(path, game) for path in listed(movies, FILMS[1])]
            if not copying:
                warnings.extend(part_warnings(movies))
        # A cache read can fail before the new sources and counts are ready. Keep this scan's file warnings
        # alongside the previous snapshot, so scan_warning can add the catalog problem without hiding a locked file.
        self.scan_result = {**self.scan_result, "warnings": warnings}
        with self.db() as db:
            cached = {row["path"]: row for row in db.execute("""
                SELECT f.*, h.header, a.identity FROM file_hashes f
                LEFT JOIN film_headers h ON f.path=h.path AND f.sha256=h.sha256
                LEFT JOIN archive_identities a ON f.path=a.path AND f.sha256=a.sha256""")}
        for path, game in films:
            self.check_startup()
            try:
                metadata = self.read_film(path, cached, warnings, game)
                key = source_id(path, metadata["raw_digest"])
                sources[key] = {
                    "id": key, "path": str(path), "filename": path.name,
                    "source_kind": "temporary", "profile": "", "file_date": file_date(path),
                    "metadata": metadata,
                }
            except Exception as error:
                warnings.append({"code": "scan_file", "path": str(path), "detail": str(error), **file_facts(path)})
        # Project Reclaimer: map variants and game types as its JSON (or MCC's .mvar and .bin, which it also takes), films
        # as .film, each from Maps, Game Modes and Films with their subfolders; never the private files at its top level.
        reclaimer_root = Path(self.config["reclaimer_root"]).expanduser()
        reclaimer_counts = {kind: 0 for kind in reclaimer.FOLDERS}
        try:
            reclaimer_present = S_ISDIR(reclaimer_root.stat().st_mode)
        except FileNotFoundError:
            reclaimer_present = False
        except OSError as error:
            failed(reclaimer_root, error)
            reclaimer_present = False
        if reclaimer_present:
            if not copying:
                for folder in reclaimer.FOLDERS.values():
                    warnings.extend(part_warnings(reclaimer_root / folder))
            for path, variant_kind in reclaimer.files(reclaimer_root, failed):
                self.check_startup()
                try:
                    if variant_kind == "film":
                        metadata = self.read_film(path, cached, warnings)
                    elif path.suffix.lower() == ".json":
                        metadata = parse_reclaimer(path.read_bytes(), variant_kind)
                    else:
                        metadata = parse_variant(path.read_bytes(), variant_kind)
                        if metadata["placeholder"]:
                            continue
                    key = source_id(path, metadata["raw_digest"])
                    sources[key] = {"id": key, "path": str(path), "filename": path.name, "source_kind": "reclaimer",
                                    "profile": "", "file_date": file_date(path), "metadata": metadata}
                except Exception as error:
                    warnings.append({"code": "scan_file", "path": str(path), "detail": str(error), **file_facts(path)})
                    continue
                reclaimer_counts[metadata["kind"] if metadata["kind"] in reclaimer_counts else variant_kind] += 1
        for kind, subfolder in reclaimer.FOLDERS.items():
            if str(reclaimer_root) in unreadable or any(Path(path).is_relative_to(reclaimer_root / subfolder) for path in unreadable):
                reclaimer_counts[kind] = None
        self.damaged, checked = self.damaged_originals(cached, warnings)
        self.unchecked_originals = set()
        warnings.extend(self.unlisted_originals())
        warnings.extend(self.backup_warnings())
        # Files per place (Temporary and every profile), game and kind, shown next to the install target.
        game_counts = {name: {} for name in ("temporary", *profiles)}
        for game, kinds in GAMES.items():
            for name, counted in game_counts.items():
                counted[game] = {}
                for variant_kind in kinds if name == "temporary" else [kind for kind in kinds if kind != "film"]:
                    subfolder, suffix = FILMS if variant_kind == "film" else KINDS[variant_kind]
                    folder = self.mcc_folder(root, name, game, subfolder)
                    counted[game][variant_kind] = counts_by_folder[folder]
        folder_counts = {name: counted["Halo3"] for name, counted in game_counts.items()}  # checked against MCC's limits
        fallback = None if str(local) in unreadable else 0
        counts = {kind: folder_counts.get(self.profile(profiles), {}).get(kind, fallback) for kind in KINDS}
        counts["film"] = folder_counts["temporary"]["film"]
        for source in sources.values():
            source["metadata"]["map"] = MAP_NAMES.resolve(source["metadata"])
        # Keep the new sources and their counts together even if the following catalog updates fail.
        result = {"sources": list(sources.values()), "profiles": profiles, "scan_failed": True,
                  "unreadable_folders": [],
                  "profile_names": {key: name for key, name in self.scan_result["profile_names"].items() if key in profiles},
                  "warnings": warnings, "skipped": len(skipped), "skipped_files": skipped, "installed_count": counts["map"],
                  "installed_counts": counts, "folder_counts": folder_counts, "game_counts": game_counts,
                  "reclaimer": {"root": str(reclaimer_root), "present": reclaimer_present, "counts": reclaimer_counts},
                  "names": self.playlist_names(sources.values(), reclaimer_root if reclaimer_present else None)}
        self.sources, self.scan_result = sources, result
        try:
            with self.db() as db:
                self.complete_metadata(db)
                known = {row["digest"]: row["id"] for row in db.execute("SELECT id, digest FROM entries")}
                for source in sources.values():
                    entry_id = known.get(source["metadata"]["digest"])
                    if entry_id:
                        self.record_source(db, entry_id, source)
            self.count_creators()
            local = self.local_names.lookup(root, set(profiles) | self.creator_ids)
            result["profile_names"] = {profile: local[profile][0] for profile in profiles if profile in local}
            self.adopt_local_names({xuid: local[xuid] for xuid in self.creator_ids if xuid in local})
        finally:
            # Hashing the remaining films or waiting for the catalog may have taken minutes.
            for relative, expected in checked.items():
                self.check_startup()
                path = self.archive / relative
                try:
                    facts = path.stat()
                    named = os.lstat(path)
                    if (named.st_nlink == 1 and S_ISREG(named.st_mode)
                            and (facts.st_size, facts.st_mtime_ns, archive_identity(path, facts)) == expected):
                        continue
                except OSError:
                    pass
                self.damaged.add(relative)
            if self.damaged:
                with self.db() as db:
                    db.executemany("DELETE FROM file_hashes WHERE path = ?", [(str(self.archive / name),) for name in self.damaged])
        # Only a completed scan can attribute an incomplete inventory to specific folders.
        result["unreadable_folders"] = sorted(unreadable)
        result["scan_failed"] = bool(unreadable)

    def count_creators(self):
        """Map variants and game types per creator XUID, each distinct variant counted once; the online lookup asks the busiest
        creators first."""
        maps = {source["metadata"]["digest"]: source["metadata"].get("xuid") for source in self.sources.values()}
        with self.db() as db:
            maps.update({row["digest"]: json.loads(row["metadata"]).get("xuid") for row in db.execute("SELECT digest, metadata FROM entries")})
        self.creator_counts = Counter(xuid for xuid in maps.values() if xuid and XUID.match(xuid))
        self.creator_ids = set(self.creator_counts)

    def profile(self, profiles=None):
        """The default install target: the profile chosen in the settings or Temporary. While the chosen one is not there it is
        the first one, without changing the choice."""
        profiles = self.scan_result["profiles"] if profiles is None else profiles
        chosen = self.config["profile"]
        return chosen if chosen == "temporary" or chosen in profiles else profiles[0] if profiles else ""

    @staticmethod
    def playlist_names(sources, reclaimer_root):
        """Where the maps and game types a playlist names can be found, by name without case. A map: Reclaimer's maps, then
        the maps of Reclaimer's mods, then MCC's map variants, then the base maps of the map list. A game type: Reclaimer's
        game types (its own too), then MCC's, then the ones MCC ships. A name found nowhere may still be there (a Steam
        Workshop map, for one), which WHFM cannot check."""
        names = {"maps": {}, "games": {}}

        def add(group, found, place):  # later calls take precedence
            for name in found:
                if (name or "").strip():
                    names[group][name.strip().lower()] = place

        def files(place, kind):
            return [source["metadata"].get("name") for source in sources
                    if source["metadata"].get("game") == "Halo3" and (source["source_kind"] == "reclaimer") == (place == "reclaimer") and source["metadata"]["kind"] == kind]

        add("maps", MAP_NAMES.names("Halo3"), "base")
        add("maps", files("mcc", "map"), "mcc")
        add("maps", reclaimer.mod_map_names(reclaimer_root) if reclaimer_root else [], "mod")
        add("maps", files("reclaimer", "map"), "reclaimer")
        add("games", SHIPPED_GAME_TYPES, "shipped")
        add("games", files("mcc", "gametype"), "mcc")
        add("games", files("reclaimer", "gametype") + (reclaimer.own_game_type_names(reclaimer_root) if reclaimer_root else []), "reclaimer")
        return names

    @staticmethod
    def mcc_folder(root, target, game, subfolder):
        """MCC's folder for one game: of a profile, or "temporary"."""
        return (root / "Temporary" / "UserContent" if target == "temporary" else root / "LocalFiles" / target) / game / subfolder

    def read_film(self, path, cached, warnings, game="Halo3"):
        """An older, header-only fingerprint is unverified even if the name, size and time still match."""
        str(path).encode()  # half a character in a file name fits into no database
        length = film_header_size(game)
        for attempt in range(2):
            with path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                stamp = windows_stamp(stream) if os.name == "nt" else stat.st_ctime_ns
                head = stream.read(length)
            metadata = parse_film(head, stat.st_size) if game == "Halo3" else parse_game_film(head, stat.st_size, game)
            file_id = f"{stat.st_dev}:{stat.st_ino}:{stamp}"
            fingerprint = f"verified:2:{file_id}:" + hashlib.sha256(head).hexdigest()
            row = cached.get(str(path))
            cacheable = bool(stat.st_ino) and stamp is not None and abs(stat.st_mtime_ns) < 1 << 63
            reuse = cacheable and row and (row["size"], row["mtime_ns"], row["header"]) == (
                stat.st_size, stat.st_mtime_ns, fingerprint)
            if reuse:
                digest = row["sha256"]
            else:
                digest = digest_file(path, self.check_startup) if self.startup_stop is not None else digest_file(path)
                # Replacing a file between the two reads must not bind the old title to the new bytes.
                with path.open("rb") as stream:
                    if stream.read(length) != head:
                        continue
            current = path.stat()
            if (not os.path.samestat(stat, current) or stat.st_size != current.st_size
                    or stat.st_mtime_ns != current.st_mtime_ns or archive_change_time(path, current) != stamp):
                continue
            if cacheable and not reuse:
                # A restart resumes with the first unverified movie. Hold no transaction across the file read.
                try:
                    with self.db() as db:
                        db.execute("PRAGMA busy_timeout = 0")
                        db.execute("INSERT OR REPLACE INTO file_hashes VALUES (?, ?, ?, ?)",
                                   (str(path), stat.st_size, stat.st_mtime_ns, digest))
                        db.execute("INSERT OR REPLACE INTO film_headers VALUES (?, ?, ?)", (str(path), digest, fingerprint))
                except sqlite3.Error as error:
                    warning = {"code": "scan_file", "path": str(self.archive / "catalog.sqlite3"), "detail": str(error)}
                    if warning not in warnings:
                        warnings.append(warning)
            metadata.update(digest=film_digest(digest, game), raw_digest=digest)
            return metadata
        raise LibraryError("source_changed")

    def backup_warnings(self):
        """Show residual drafts and backups of failed repairs even across a full program restart."""
        root = self.archive / "replaced-originals"
        try:
            if not root.is_dir() or root.resolve() != root:
                return
            recovered = self.recovered_backups.get(self.archive, ())
            damaged_folders = {(self.archive / name).parent.name for name in self.damaged}
            for directory in root.iterdir():
                if not ENTRY_ID.fullmatch(directory.name) or directory.resolve() != directory or not directory.is_dir():
                    continue
                for path in directory.iterdir():
                    if path.is_symlink() or not path.is_file():
                        continue
                    if re.fullmatch(r"[a-f0-9]{32}\.whfm-part", path.name):
                        yield {"code": "unlisted_original", "path": str(path)}
                    elif str(path) in recovered or (re.fullmatch(r"[a-f0-9]{64}\.(?:mvar|bin|mov|film|json)", path.name, re.IGNORECASE)
                                                    and directory.name in damaged_folders):
                        yield {"code": "recovered_backup", "path": str(path)}
        except (OSError, RuntimeError) as error:
            yield {"code": "scan_file", "path": str(root), "detail": str(error)}

    def clear_known_parts(self):
        """What an interrupted installation left in MCC or Reclaimer goes if the library still has all of it; the rest stays named."""
        from .importing import PLACED_PART, remove_known_parts
        warnings = self.scan_result["warnings"]
        parts = {warning["path"] for warning in warnings if warning["code"] == "unverified_part" and not Path(warning["path"]).is_relative_to(self.archive)}
        if not parts:
            return
        try:
            with self.db() as db:
                left = {str(part) for part in remove_known_parts(self.archive, db, map(Path, sorted(parts)), PLACED_PART)}
        except sqlite3.Error:
            return  # only named then
        self.scan_result = {**self.scan_result, "warnings": [warning for warning in warnings if warning["code"] != "unverified_part"
                                                             or warning["path"] not in parts - left]}

    def unlisted_originals(self):
        """Report unregistered originals even beside registered files. Never adopt or delete them here."""
        from .importing import journal_warnings, pending_image_paths, valid_destination
        # A committed image can be disputed even after its import journal has gone.
        try:
            with self.db() as db:
                disputed = self.unverified_image_paths(db)
                disputed.update(pending_image_paths(self.archive, db))
        except sqlite3.Error as error:
            yield {"code": "scan_file", "path": str(self.archive / "catalog.sqlite3"), "detail": str(error)}
            disputed = {path for path in self.unverified_import_images if path.is_relative_to(self.archive)}
        reported = set()
        for path in sorted(disputed):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                pass  # An unreadable path still needs checking.
            reported.add(str(path))
            yield {"code": "repair_unreadable", "path": str(path)}
        # A running film copy hides only its own working folder, not earlier interrupted imports.
        for folder in self.archive.glob(".whfm-import-*"):
            if not re.fullmatch(r"\.whfm-import-[0-9a-f]{32}", folder.name):
                continue
            try:
                # The worker creates the marker and registers the folder under this lock.
                # Opening it in between can prevent cleanup on Windows.
                with self.lock:
                    if folder in self.import_stages or folder.resolve() != folder or not folder.is_dir():
                        continue
                    warnings = list(journal_warnings(folder))
                    warnings.extend({"code": "unverified_part", "path": str(part)}
                                    for part in folder.glob("*.whfm-part") if S_ISREG(part.lstat().st_mode))
                for warning in warnings:
                    if warning["path"] not in reported:
                        reported.add(warning["path"])
                        yield warning
            except FileNotFoundError:
                continue
            except (OSError, RuntimeError) as error:
                yield {"code": "scan_file", "path": str(folder), "detail": str(error)}
        root = self.archive / "files"
        try:
            if not root.is_dir() or root.resolve() != root:
                return
            with self.db() as db:
                registered = {self.archive / row[0] for row in db.execute("SELECT relative_path FROM originals")}
                film_folders = {path.parent for path in registered if path.suffix.lower() in (".mov", ".film")}
            for folder in root.iterdir():
                if not ENTRY_ID.fullmatch(folder.name):
                    continue
                try:
                    if folder.resolve() != folder or not folder.is_dir():
                        continue
                    for path in folder.iterdir():
                        if path in registered:
                            continue
                        # Preserve the warning for historical film names in known film folders.
                        legacy = folder in film_folders and path.name.lower().endswith((".mov", ".film", ".mov.part", ".film.part"))
                        # This is only a warning, not permission to remove the listed file.
                        filename = path.name.lower() if os.name == "nt" else path.name
                        if (not legacy and not valid_destination(path.relative_to(self.archive).as_posix(), path.stem)
                                and not re.fullmatch(r"[0-9a-f]{64}\.(?:mvar|bin|mov|film|json)(?:\.part)?", filename)):
                            continue
                        try:
                            # Only the path is reported. Never read a whole movie for this warning.
                            if path.resolve() == path and S_ISREG(path.stat().st_mode):
                                yield {"code": "unlisted_original", "path": str(path)}
                        except (OSError, RuntimeError) as error:
                            yield {"code": "scan_file", "path": str(path), "detail": str(error)}
                except (OSError, RuntimeError) as error:
                    yield {"code": "scan_file", "path": str(folder), "detail": str(error)}
        except (OSError, RuntimeError, sqlite3.Error) as error:
            yield {"code": "scan_file", "path": str(root), "detail": str(error)}

    def cache_original(self, path, facts, digest, identity, warnings):
        """Keep each finished verification across restarts without holding a writer during file reads."""
        try:
            with self.db() as db:
                db.execute("PRAGMA busy_timeout = 0")
                db.execute("INSERT OR REPLACE INTO file_hashes VALUES (?, ?, ?, ?)",
                           (str(path), facts.st_size, facts.st_mtime_ns, digest))
                db.execute("INSERT OR REPLACE INTO archive_identities VALUES (?, ?, ?)", (str(path), digest, identity))
        except sqlite3.Error as error:
            warning = {"code": "scan_file", "path": str(self.archive / "catalog.sqlite3"), "detail": str(error)}
            if warning not in warnings:
                warnings.append(warning)

    def damaged_originals(self, cached, warnings):
        """Only reuse a verified hash for the same readable original. A restored or damaged copy
        can have the same size and modification time, so always recheck it in full."""
        damaged, checked = set(), {}
        with self.db() as db:
            originals = db.execute("SELECT relative_path, raw_digest FROM originals").fetchall()
        for row in originals:
            self.check_startup()
            path = self.archive / row["relative_path"]
            try:
                facts = path.stat()
                named = os.lstat(path)
                if named.st_nlink != 1 or not S_ISREG(named.st_mode):
                    damaged.add(row["relative_path"])
                    continue
                identity = archive_identity(path, facts)
                known = cached.get(str(path))
                reuse = (identity and known and row["relative_path"] not in self.damaged
                         and (known["size"], known["mtime_ns"], known["sha256"], known["identity"])
                         == (facts.st_size, facts.st_mtime_ns, row["raw_digest"], identity))
                if reuse:
                    with path.open("rb") as stream:  # A cached copy must still be readable.
                        if not os.path.samestat(facts, os.fstat(stream.fileno())):
                            damaged.add(row["relative_path"])
                            continue
                    digest = known["sha256"]
                else:
                    digest = digest_file(path, self.check_startup) if self.startup_stop is not None else digest_file(path)
                current = path.stat()
                if (not os.path.samestat(facts, current) or current.st_size != facts.st_size
                        or current.st_mtime_ns != facts.st_mtime_ns or archive_identity(path, current) != identity):
                    damaged.add(row["relative_path"])
                    continue
                if not reuse and identity and digest == row["raw_digest"]:
                    self.cache_original(path, facts, digest, identity, warnings)
                    # A different writer may have exchanged the file during the SQLite commit.
                    after = path.lstat()
                    if (after.st_nlink != 1 or after.st_size != facts.st_size or after.st_mtime_ns != facts.st_mtime_ns
                            or archive_identity(path, after) != identity):
                        damaged.add(row["relative_path"])
            except OSError:
                damaged.add(row["relative_path"])  # presence alone cannot establish that the copy is whole
                continue
            if digest != row["raw_digest"]:
                damaged.add(row["relative_path"])
            elif row["relative_path"] not in damaged:
                checked[row["relative_path"]] = facts.st_size, facts.st_mtime_ns, identity
        return damaged, checked

    def complete_metadata(self, db):
        """Entries archived by an older version lack what WHFM reads since: the map ID (0.8.1), date and creator ID of every
        map variant (0.19.5), everything about a map variant from the Xbox 360 (0.20.0), the texts of Escalation Slayer
        (0.23.0). It is read once from the archived original; the identity stays as it is."""
        for row in db.execute("SELECT id, metadata FROM entries").fetchall():
            metadata = json.loads(row["metadata"])
            film = metadata.get("kind") == "film"
            if metadata.get("format") == "reclaimer" or metadata.get("kind") not in (*KINDS, "film") or (
                    "map_id" in metadata if film else metadata.get("reader") == READER):
                continue
            fresh = None
            for original in db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id = ? ORDER BY rowid", (row["id"],)).fetchall():
                path = self.archive / original["relative_path"]
                try:
                    if original["relative_path"] in self.damaged:
                        continue  # what a damaged original says may belong to another variant
                    if film:
                        with path.open("rb") as stream:
                            fresh = parse_film(stream.read(HEADER_SIZE), path.stat().st_size)
                    else:
                        data = path.read_bytes()
                        if hashlib.sha256(data).hexdigest() != original["raw_digest"]:
                            continue
                        fresh = parse_game_variant(data, metadata["kind"], metadata.get("game", "Halo3"))
                    break
                except Exception:
                    pass  # not readable now: tried again with the next scan
            if film and fresh:
                metadata["map_id"] = fresh.get("map_id")
            elif fresh:
                metadata.update({key: fresh[key] for key in ("name", "description", "author_field", "map_id", "xuid", "variant_date",
                                                             "metadata_status", "container_size", "trailer_bytes", "unknown_trailer", "reader")})
            else:
                continue
            db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(metadata), row["id"]))

    def adopt_local_names(self, names):
        """Take creator names found locally (no network).

        A name found online is never replaced here, whatever its last lookup status; only a
        later matching online answer updates it. An older local name is refreshed without
        changing the result of the last online lookup.
        """
        stamp = now()
        with self.db() as db:
            rows = {row["xuid"]: row for row in db.execute("SELECT * FROM creator_names")}
            for xuid, (name, source) in names.items():
                row = rows.get(xuid)
                if row and row["gamertag"] and (row["source"] == "playerdb" or row["gamertag"] == name):
                    continue
                if row and row["gamertag"]:
                    db.execute("UPDATE creator_names SET gamertag = ?, source = ? WHERE xuid = ?", (name, source, xuid))
                    continue
                db.execute("INSERT OR IGNORE INTO creator_names (xuid, status) VALUES (?, 'open')", (xuid,))
                db.execute("UPDATE creator_names SET gamertag = ?, source = ?, status = 'found', found_at = ?, detail = '' "
                           "WHERE xuid = ?", (name, source, stamp, xuid))

    def start_creator_scan(self, everything=False, *, generation=None, operation_id=None, operation_epoch=0):
        """Look up creator names online in the background; only called on the user's request.

        Normally only XUIDs of the current maps without a known name that are still open or
        failed are asked; a known name whose last lookup failed is kept without asking again.
        everything=True asks every current XUID and every XUID already stored, even if its
        map is no longer found.
        """
        if generation is None:
            generation = self.creator_scan.prepare()
        if self.config["never_lookup"]:
            raise LibraryError("lookup_off")  # switched off in the settings: nothing goes online
        if self.scan_result["scan_failed"]:
            folders = self.scan_result.get("unreadable_folders")
            if folders:
                raise LibraryError("scan_incomplete", unreadable_folders=folders)
            raise LibraryError("scan_incomplete")
        self.count_creators()  # use only current sources and the catalog this request will write to
        with self.db() as db:
            rows = {row["xuid"]: (row["status"], row["gamertag"]) for row in db.execute("SELECT xuid, status, gamertag FROM creator_names")}
        xuids = self.creator_ids | set(rows) if everything else self.missing_creators(rows)
        ordered = sorted(xuids, key=lambda xuid: (-self.creator_counts.get(xuid, 0), xuid))
        # A failed catalog read must never leave an invisible background lookup.
        state = self.state()
        outcome = self.creator_scan.start(self.archive / "catalog.sqlite3", ordered, generation=generation,
                                          operation_id=operation_id, operation_epoch=operation_epoch)
        if outcome == "cancelled":
            raise LibraryError("creator_cancelled")
        if outcome == "busy":
            raise LibraryError("creator_scan_running")
        try:
            state["creator_scan"] = self.creator_scan.snapshot()
            return state
        except BaseException:
            self.creator_scan.cancel(operation_id=operation_id)
            raise

    def missing_creators(self, rows):
        """XUIDs of the current maps without a known name that are still open or failed: what a normal lookup asks.
        rows: {xuid: (status, gamertag)} from creator_names."""
        return {xuid for xuid in self.creator_ids
                if rows.get(xuid, ("open", ""))[0] in ("open", "error") and not rows.get(xuid, ("open", ""))[1]}

    def cancel_creator_scan(self):
        self.creator_scan.cancel()
        return self.state()

    def record_source(self, db, entry_id, source):
        db.execute("INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?)",
                   (entry_id, source["path"], source["source_kind"], source["profile"], now()))
        if source["source_kind"] == "local":
            try:
                if Path(source["path"]).lstat().st_nlink != 1:
                    return  # a temporary hard link can still change this copy
            except OSError:
                return
            db.execute("INSERT OR REPLACE INTO installations VALUES (?, ?, ?, ?, ?)",
                       (source["path"], entry_id, source["metadata"]["raw_digest"], source["profile"],
                        str(Path(self.config["mcc_root"]).expanduser().resolve())))

    def state(self, *, deletion=None, mcc_checks=None):
        image_root = os.fspath(self.archive)

        @cache
        def picture_there(relative):
            """Its size in bytes, 0 when it is not there."""
            # Several display sizes share a file. Check it once per response, then recheck on the next refresh.
            try:
                facts = os.stat(os.path.join(image_root, relative))
            except (OSError, ValueError):
                return 0
            return facts.st_size if S_ISREG(facts.st_mode) else 0

        def original_status(path, relative, checks):
            # Also used before the first scan and between scans after a failed import.
            try:
                facts = os.lstat(path)
            except OSError as error:
                if checks is not None and path not in checks:
                    checks[path] = (None, "missing" if isinstance(error, FileNotFoundError) else "unreadable")
                return False, False
            there = S_ISREG(facts.st_mode)
            if checks is not None and path not in checks:
                identity = (facts.st_dev, facts.st_ino, facts.st_size, facts.st_mtime_ns, facts.st_ctime_ns)
                checks[path] = (identity, "original") if there and facts.st_nlink == 1 else (None, "unreadable")
            return there, there and facts.st_nlink == 1 and relative not in self.damaged and relative not in self.unchecked_originals

        # A previous installation can have the same path as a different film today. Reuse the current
        # scan's raw hashes. Verify unscanned files directly, including films just copied back.
        scanned = {source["path"]: source["metadata"]["raw_digest"] for source in self.sources.values()}

        roots = {place: Path(self.config[place + "_root"]).expanduser().resolve() for place in ("mcc", "reclaimer")}

        def installed(item):
            path = Path(item["path"])
            root = Path(item["mcc_root"])
            if root != roots[original_place(path.name)] or not path.is_relative_to(root) or ".." in path.parts:
                return False
            try:
                facts = path.lstat()
                if not S_ISREG(facts.st_mode) or facts.st_nlink != 1:
                    return False
            except OSError:
                return False
            digest = scanned.get(item["path"])
            return digest == item["raw_digest"] if digest is not None else still_the_same(path, item["raw_digest"])

        entries = []
        saved_variants = {}
        with self.db() as db:
            pending = padding_revisions(self.archive, db)
            mcc = {}
            if pending:
                for source in self.scan_result["sources"]:
                    if source["source_kind"] != "reclaimer":
                        mcc.setdefault(source["metadata"]["digest"], []).append(source)
            cleanup = set()
            # Every table is read once and sorted by entry; asking per entry took longer and longer with a growing library.
            def by_entry(query):
                found = {}
                for item in db.execute(query):
                    found.setdefault(item["entry_id"], []).append(dict(item))
                return found
            belongings = {table: by_entry(f"SELECT * FROM {table} ORDER BY {order}")
                          for table, order in (("sources", "entry_id, path"), ("originals", "entry_id, raw_digest"), ("installations", "rowid"))}
            # The first screenshot is the title picture on the card.
            belongings["screenshots"] = by_entry("SELECT s.* FROM screenshots s LEFT JOIN screenshot_order o ON o.shot_id = s.id "
                                                 "ORDER BY o.position IS NULL, o.position, s.added_at, s.rowid")
            # A local upload can itself be called preview.webp. Only received card files lack a local rendition checksum.
            unnamed = {row[0] for row in db.execute("""SELECT id FROM screenshots s WHERE filename='preview.webp'
                AND NOT EXISTS (SELECT 1 FROM screenshot_files f WHERE f.shot_id=s.id AND f.path=s.thumbnail_path)
                AND NOT EXISTS (SELECT 1 FROM screenshot_variants v WHERE v.shot_id=s.id AND v.name='original')""")}
            variants, sizes = {}, {}
            for item in db.execute("SELECT shot_id, name, width, height, relative_path FROM screenshot_variants ORDER BY shot_id, name"):
                shown = item["name"] in ("480", "960", "gr")
                size = shown and picture_there(item["relative_path"])
                if shown and not size:
                    continue
                variants.setdefault(item["shot_id"], {})[item["name"]] = {"width": item["width"], "height": item["height"]}
                if item["name"] in ("480", "gr"):
                    sizes.setdefault(item["shot_id"], {})[item["name"]] = size
            in_folder = {item["entry_id"]: item["folder_id"] for item in db.execute("SELECT entry_id, folder_id FROM entry_folders")}
            label_ids = by_entry("SELECT entry_id, label_id FROM entry_labels ORDER BY label_id")
            for row in db.execute("SELECT e.*, r.rating FROM entries e LEFT JOIN entry_ratings r ON e.id = r.entry_id ORDER BY e.archived_at DESC"):
                entry = dict(row)
                entry["metadata"] = json.loads(entry["metadata"])
                entry["metadata"]["map"] = MAP_NAMES.resolve(entry["metadata"])
                for table, items in belongings.items():
                    entry[table] = items.get(entry["id"], [])
                entry["installations"] = [item for item in entry["installations"] if installed(item)]
                for shot in entry["screenshots"]:
                    if shot["id"] in unnamed:
                        shot["unnamed"] = True
                    shot["variants"] = variants.get(shot["id"], {})
                    shot["bytes"] = sizes.get(shot["id"], {})  # an export tells beforehand how large it gets
                    if not picture_there(shot["thumbnail_path"]):
                        shot["thumbnail_available"] = False
                    if not picture_there(shot["relative_path"]):
                        shot["large_available"] = False
                checks = deletion.get(entry["id"]) if deletion is not None else None
                for original in entry["originals"]:
                    path = self.archive / original["relative_path"]
                    # Whether it is still there, and whole as of the last refresh: archiving writes a missing or damaged one again.
                    there, present = original_status(path, original["relative_path"], checks)
                    original.update(path=str(path), there=there, present=present,
                                    place=original_place(original["relative_path"]))
                    if present and original["place"] == "mcc" and entry["metadata"].get("kind") in KINDS:
                        saved_variants.setdefault(entry["digest"], set()).add(original["raw_digest"])
                copies = pending.get(entry["id"], ())
                entry["pending_paths"] = pending_paths(self.archive, copies)
                entry["pending_copies"] = len(entry["pending_paths"])
                if checks is not None:
                    for name, _, _, identity, status in copies:
                        path = self.archive / name
                        if path in checks and checks[path][0] != identity:
                            raise LibraryError("delete_changed")
                        if path not in checks or checks[path][1] == "original":
                            checks[path] = (identity, status)
                    if copies and mcc_checks is not None:
                        for source in mcc.get(entry["digest"], ()):
                            mcc_checks[Path(source["path"])] = source["metadata"]["raw_digest"]
                plain = next((p[2] for p in copies if p[2] in saved_variants.get(entry["digest"], ())), None)
                if plain and plain in saved_variants.get(entry["digest"], ()):
                    entry["archive_cleanup"] = plain
                    cleanup.add((entry["digest"], plain))
                entry["places"] = places_of(entry["metadata"], entry["originals"], entry["sources"])
                entry["folder_id"] = in_folder.get(entry["id"])
                entry["label_ids"] = [item["label_id"] for item in label_ids.get(entry["id"], [])]
                entries.append(entry)
            creators = {row["xuid"]: {"name": row["gamertag"], "status": row["status"], "source": row["source"]}
                        for row in db.execute("SELECT * FROM creator_names")}
            folders = [dict(row) for row in db.execute(
                "SELECT f.*, COALESCE(d.description, '') AS description, COALESCE(d.color, '') AS color, c.cover_id FROM folders f "
                "LEFT JOIN folder_details d ON d.folder_id = f.id LEFT JOIN folder_covers c ON c.folder_id = f.id ORDER BY f.name COLLATE NOCASE")]
            allowed = folder_games(db)
            filed, given = {}, {}
            map_ids = {entry["id"] for entry in entries if entry["metadata"].get("kind") == "map"
                       and any(original["place"] == "mcc" for original in entry["originals"])}
            for entry_id, folder_id in in_folder.items():
                filed.setdefault(folder_id, []).append(entry_id)
            for entry_id, rows in label_ids.items():
                for row in rows:
                    given.setdefault(row["label_id"], []).append(entry_id)
            for folder in folders:
                folder["games"] = allowed.get(folder["id"], [])
                if folder["cover_id"]:
                    folder["cover_bytes"] = self.cover_bytes(folder["cover_id"])
                folder["revision"] = versions.stamp([folder[key] for key in FOLDER_FIELDS] + [sorted(filed.get(folder["id"], []))])
            plain = {row[0] for row in db.execute("SELECT label_id FROM plain_labels")}
            labels = [dict(row, as_list=row["id"] not in plain) for row in db.execute(
                "SELECT l.id, l.name, COUNT(e.id) AS count FROM labels l LEFT JOIN entry_labels m ON m.label_id = l.id LEFT JOIN entries e ON e.id = m.entry_id "
                "GROUP BY l.id ORDER BY l.name COLLATE NOCASE")]
            for label in labels:
                members = given.get(label["id"], [])
                label["map_count"] = sum(key in map_ids for key in members)
                label["revision"] = versions.stamp([label["name"], label["as_list"], sorted(members)])
            installed_lists = {row["profile"]: row["label_id"] for row in db.execute(
                "SELECT profile, label_id FROM installed_lists WHERE mcc_root = ?", (str(Path(self.config["mcc_root"]).expanduser().resolve()),))}
            from . import packs
            pack_list = packs.listing(db, entries)
            version_groups = versions.groups(db, picture_there)
            members = {member["entry_id"]: member for group in version_groups for member in group["members"]}
            for entry in entries:
                entry["revision"] = revision_of(entry, members.get(entry["id"]), pending.get(entry["id"]),
                                                mcc.get(entry["digest"], ()))
            rebuild = len(self.screenshots_to_rebuild(db)[0])
        sources = []
        for source in self.scan_result["sources"]:
            metadata = source["metadata"]
            saved = saved_variants.get(metadata["digest"])
            upgrade = bool(saved and plain_source(source) and metadata["raw_digest"] not in saved)
            retry = plain_source(source) and (metadata["digest"], metadata["raw_digest"]) in cleanup
            sources.append({**source, "archive_upgrade": upgrade, "archive_cleanup": retry})
        return {"service": self.service, "number": next(self.numbers), "archive": str(self.archive), "settings": {**self.config, "profile": self.profile()}, "chosen_profile": self.config["profile"], "first_start": not self.config_file.exists(), "languages": texts.languages(),
                "entries": entries, "creator_names": creators, "folders": folders, "folder_kinds": GAMES, "labels": labels, "installed_lists": installed_lists, "screenshots_to_rebuild": rebuild,
                "version_groups": version_groups, "packs": pack_list, "settings_problem": self.settings_problem, "merge_problem": self.merge_problems.get(self.archive, ""),
                "creator_scan": self.creator_scan.snapshot(), "transfer": self.transfer.snapshot(), "rebuild": self.rebuild.snapshot(), **self.scan_result, "sources": sources}

    def check_archive_copy(self, root, path, identity):
        """Check the file across commit and invalidate the displayed status immediately on a mismatch."""
        try:
            check_published(path, identity)
        except OSError as error:
            self.record_check(root, path.relative_to(root).as_posix(), False)
            raise LibraryError("file_access", path=str(path)) from error

    @contextmanager
    def guard_original(self, root, path, identity, raw):
        """Hold an existing original through commit. Recheck even if SQLite refuses the transaction."""
        from .importing import hold_read_only
        name = path.relative_to(root).as_posix()
        with ExitStack() as held:
            try:
                hold_read_only(path, held)
                check_published(path, identity)
                if digest_file(path) != raw:
                    raise OSError("archive changed")
                check_published(path, identity)
            except OSError as error:
                self.record_check(root, name, False)
                raise LibraryError("file_access", path=str(path)) from error
            try:
                yield
            except BaseException:
                try:
                    self.check_archive_copy(root, path, identity)
                except LibraryError:
                    pass  # the status is invalidated, preserve the original error
                raise
            else:
                self.check_archive_copy(root, path, identity)

    def held_archive_copy(self, db, entry_id, held, required_raw=None):
        """Return the checked path and identity, including earlier downloads of this same variant."""
        for row in db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id = ? ORDER BY rowid", (entry_id,)):
            if required_raw is not None and row["raw_digest"] != required_raw:
                continue
            path = self.archive / row["relative_path"]
            try:
                identity = file_identity(path)
            except OSError:
                continue
            if identity:
                try:
                    held.enter_context(self.guard_original(self.archive, path, identity, row["raw_digest"]))
                except LibraryError:
                    continue
                self.record_check(self.archive, row["relative_path"], True)
                return path, identity
        return None

    def confirm_archive_copy(self, root, target, identity, stage):
        """Only report success after cleanup, which can itself encounter a displaced target."""
        try:
            self.check_archive_copy(root, target, identity)
        except LibraryError as error:
            if stage:
                error.values["unchecked"] = sorted(stage.unchecked | {str(target)})
                if stage.backups:
                    error.values["repair_backups"] = sorted(stage.backups)
            raise
        self.record_check(root, target.relative_to(root).as_posix(), True)

    def retry_padding(self, entry_id, raw):
        """Retry only previously recorded candidates, even when the MCC source is gone."""
        from .importing import checked_copy, valid_destination
        from .sharing import MAX_ORIGINAL, read_file
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        if not isinstance(entry_id, str) or not isinstance(raw, str):
            raise LibraryError("invalid_request")
        with self.db() as db:
            row = db.execute("SELECT relative_path FROM originals WHERE entry_id=? AND raw_digest=?", (entry_id, raw)).fetchone()
            pending = db.execute("SELECT 1 FROM padding_checks WHERE entry_id=? AND plain=?", (entry_id, raw)).fetchone()
        if not row or not valid_destination(row[0], raw):
            raise LibraryError("archive_missing")
        name = row[0]
        target = self.archive / name
        if target.parent != self.archive / "files" / entry_id or target.suffix not in (".mvar", ".bin"):
            raise LibraryError("archive_missing")
        try:
            data = read_file(self.archive, name, MAX_ORIGINAL)
            identity, actual = checked_copy(target)
            if not identity or actual != raw or hashlib.sha256(data).hexdigest() != raw:
                raise LibraryError("archive_changed")
            kept = doubles.retire_padding(self, entry_id, target, identity, data) if pending else []
            self.confirm_archive_copy(self.archive, target, identity, None)
        except (OSError, sqlite3.Error, RuntimeError) as error:
            raise LibraryError("file_access", path=str(target)) from error
        return {"state": self.scan(), "kept": kept}

    def archive_sources(self, source_ids):
        """Store a plain MCC variant when available. Further downloads only add source records.
        Films are copied in the background."""
        from .importing import Staging, checked_copy, file_errors, refuse_occupied
        for source_id in source_ids:
            if source_id not in self.sources:
                raise LibraryError("source_missing")
        films = [self.sources[source_id] for source_id in source_ids if self.sources[source_id]["metadata"]["kind"] == "film"]
        transfer = self.transfer.snapshot()
        if transfer["running"]:
            if films:
                raise LibraryError("transfer_running")
            if transfer["action"] == "install_batch":
                # The worker may still need a padded copy from its installation plan.
                planned = {self.sources[key]["metadata"]["digest"] for key in source_ids if plain_source(self.sources[key])}
                if planned:
                    with self.db() as db:
                        if any(db.execute("SELECT 1 FROM entries WHERE digest=?", (digest,)).fetchone() for digest in planned):
                            raise LibraryError("transfer_running")
        # What was chosen is archived, not what lies there by now: one changed file stops it before anything is stored.
        for source_id in source_ids:
            source = self.sources[source_id]
            if source["metadata"]["kind"] != "film":
                path = Path(source["path"])
                if not path.is_file():
                    self.read_folders()
                    raise LibraryError("source_missing")
                if not still_the_same(path, source["metadata"]["raw_digest"]):
                    self.read_folders()
                    raise LibraryError("source_changed")
        # A selected copy may be the only proof of what a missing or damaged file used to contain.
        # Run the normal repair (including its backup) before considering it for padding cleanup.
        archived = [key for key in source_ids if self.sources[key]["metadata"]["kind"] != "film"]
        repair = set()
        upgrades = {self.sources[key]["metadata"]["digest"] for key in archived if plain_source(self.sources[key])}
        if upgrades:
            with self.db() as db:
                for key in archived:
                    source = self.sources[key]
                    meta = source["metadata"]
                    if (meta["digest"] not in upgrades or plain_source(source) or source["source_kind"] == "reclaimer"
                            or meta.get("unknown_trailer") or meta.get("metadata_status") != "read"):
                        continue
                    saved = db.execute("""SELECT o.relative_path, o.raw_digest FROM originals o
                                          JOIN entries e ON e.id=o.entry_id WHERE e.digest=? AND o.raw_digest=?""",
                                       (meta["digest"], meta["raw_digest"])).fetchone()
                    if saved and not self.verified_original(self.archive, saved):
                        repair.add(key)
        # Prefer the plain copy within each remaining group. Receipts stay in input order.
        ordered = list(archived)
        first = {}
        for index, key in enumerate(archived):
            source = self.sources[key]
            start = first.setdefault(source["metadata"]["digest"], index)
            if start != index and plain_source(source) and not plain_source(self.sources[ordered[start]]):
                ordered[start], ordered[index] = ordered[index], ordered[start]
        if repair:
            ordered.sort(key=lambda key: key not in repair)
        imported, backups, kept = {}, [], set()
        for source_id in ordered:
            source = dict(self.sources[source_id])
            path = Path(source["path"])
            try:
                with path.open("rb") as stream:
                    data = stream.read()
                    source["file_date"] = file_timestamp(os.fstat(stream.fileno()).st_mtime)
                if source["metadata"].get("format") == "reclaimer":
                    metadata = parse_reclaimer(data, source["metadata"]["kind"])
                else:
                    metadata = parse_game_variant(data, source["metadata"]["kind"], source["metadata"]["game"])
            except Exception as error:
                raise LibraryError("source_unreadable") from error
            if metadata["raw_digest"] != source["metadata"]["raw_digest"]:
                raise LibraryError("source_changed")
            if metadata["placeholder"]:
                raise LibraryError("placeholder")
            source["metadata"] = metadata
            with ExitStack() as committed, ExitStack() as temporary, ExitStack() as rollback, ExitStack() as held:
                stage = None
                with self.db() as db:
                    row = db.execute("SELECT id FROM entries WHERE digest = ?", (metadata["digest"],)).fetchone()
                    entry_id = row["id"] if row else uuid.uuid4().hex
                    if not row:
                        db.execute("INSERT INTO entries (id, digest, metadata, archived_at) VALUES (?, ?, ?, ?)",
                                   (entry_id, metadata["digest"], json.dumps(metadata), now()))
                    # Library files: one folder per entry, files/<entry ID>/, because an entry can hold several originals of
                    # the same variant (from before 0.20.0, or when the first one was lost); each original is named after the
                    # SHA-256 of its bytes.
                    required_raw = metadata["raw_digest"] if plain_source(source) or source_id in repair else None
                    existing = self.held_archive_copy(db, entry_id, held, required_raw=required_raw) if row else None
                    if existing:
                        target, identity = existing
                    else:
                        relative = Path("files") / entry_id / (metadata["raw_digest"] + path.suffix.lower())
                        target, raw = self.archive / relative, metadata["raw_digest"]
                        try:
                            identity, actual = checked_copy(target)
                        except (OSError, RuntimeError) as error:
                            raise LibraryError("file_access", path=str(target)) from error
                        registered = db.execute("SELECT relative_path FROM originals WHERE entry_id = ? AND raw_digest = ?",
                                                (entry_id, raw)).fetchone()
                        previous = self.archive / registered[0] if registered else None
                        if previous and previous != target and previous.parent == target.parent:
                            try:
                                previous.lstat()
                            except FileNotFoundError:
                                pass
                            except OSError as error:
                                raise LibraryError("file_access", path=str(previous)) from error
                            else:
                                kept.add(str(previous))
                        if actual != raw:
                            if identity and previous != target:
                                refuse_occupied(target, identity)
                            with file_errors(target):
                                stage = Staging(self.archive, temporary, archive_handles=held)
                            stage.archive_source = path
                            if identity:
                                stage.repairs[target] = (relative.as_posix(), identity, actual)
                            part = stage.folder / "0.whfm-part"
                            # Track the first and only temporary name before writing any bytes.
                            # A nested write_whole could roll back the last intact copy on its own.
                            if any(stage.folder.glob("*.whfm-part")):
                                raise LibraryError("file_access", path=str(stage.folder))
                            with file_errors(target), part.open("xb") as stream:
                                opened = os.fstat(stream.fileno())
                                stage.track(part, opened, raw)
                                try:
                                    stream.write(data)
                                    stream.flush()
                                    os.fsync(stream.fileno())
                                except OSError:
                                    size = os.fstat(stream.fileno()).st_size
                                    if size < len(data):
                                        stage.partial_digest = hashlib.sha256(data[:size]).hexdigest()
                                    raise
                            with file_errors(target):
                                verify_copy(part, opened, raw)
                                stage.ready.append((part, target, raw))
                                stage.remember_destinations()
                                stage.publish(rollback)
                        else:
                            held.enter_context(self.guard_original(self.archive, target, identity, raw))
                        db.execute("DELETE FROM file_hashes WHERE path = ?", (str(target),))
                        db.execute("""INSERT INTO originals VALUES (?, ?, ?, ?, ?)
                                      ON CONFLICT(entry_id, raw_digest) DO UPDATE SET relative_path=excluded.relative_path""",
                                   (entry_id, metadata["raw_digest"], relative.as_posix(), path.name, source["file_date"]))
                    if row and plain_source(source):
                        # Metadata and outstanding checks survive a stop before the optional cleanup.
                        previous_meta = json.loads(self.entry(db, entry_id)["metadata"])
                        previous_meta.update({k: metadata[k] for k in ("raw_digest", "size", "container_size", "trailer_bytes", "unknown_trailer")})
                        db.execute("UPDATE entries SET metadata=? WHERE id=?", (json.dumps(previous_meta), entry_id))
                        db.execute("""INSERT OR IGNORE INTO padding_checks
                                      SELECT entry_id, ?, raw_digest, relative_path FROM originals
                                      WHERE entry_id=? AND raw_digest!=?""",
                                   (metadata["raw_digest"], entry_id, metadata["raw_digest"]))
                    self.record_source(db, entry_id, source)
                    if stage:
                        stage.verify_archive()
                        identity = stage.published[target][0]
                    else:
                        self.check_archive_copy(self.archive, target, identity)
                rollback.pop_all()
                if stage:
                    # Release before rollback on failure, after Staging.finish on success.
                    committed.enter_context(held.pop_all())
                    stage.committed = True
                    backups.extend(stage.backups)
            if stage:
                kept.update(stage.unchecked)
            self.confirm_archive_copy(self.archive, target, identity, stage)
            if row and plain_source(source):
                # The plain copy is already committed and verified. Only now may an older padded one go.
                # Retry on an explicit repeat too, in case the earlier request stopped between the commits.
                try:
                    kept.update(doubles.retire_padding(self, entry_id, target, identity, data))
                except (OSError, sqlite3.Error, RuntimeError):
                    # The verified file was saved. Preserve the receipt and continue the batch.
                    kept.add(str(target.parent))
                self.confirm_archive_copy(self.archive, target, identity, stage)
            imported[source_id] = entry_id
        if films:
            self.archive_films(films)
        report = {"entry_ids": [imported[key] for key in archived], "archived_sources": archived,
                  "repair_backups": backups, "kept": sorted(kept)}
        try:
            with self.lock:
                state = self.scan()  # a failed refresh cannot undo a committed archival
        except (sqlite3.Error, LibraryError, OSError) as error:
            self.scan_warning(error)
            return {**report, "state": None,
                    "service": self.service, "number": next(self.numbers), "transfer": self.transfer.snapshot()}
        return {**report, "state": state}

    def archive_films(self, sources):
        """Copy outside the UI lock. Recheck the catalog under it before publishing each film."""
        from .importing import Staging, backup_needed, backup_path, file_errors, old_film_parts, refuse_occupied, require_repairable
        archive = self.archive

        def record(db, key, source):
            db.execute("INSERT OR REPLACE INTO sources VALUES (?, ?, ?, ?, ?)",
                       (key, source["path"], source["source_kind"], "", now()))

        def finish_stage(folder):
            with self.lock:
                self.import_stages.discard(folder)

        def snapshot(db, digest, raw):
            row = db.execute("""SELECT e.id, o.relative_path FROM entries e LEFT JOIN originals o
                                ON o.entry_id = e.id AND o.raw_digest = ? WHERE e.digest = ?""", (raw, digest)).fetchone()
            if not row or not row["relative_path"]:
                return (row["id"] if row else None), None, None
            original = archive / row["relative_path"]
            with file_errors(original):
                if original.parent != archive / "files" / row["id"] or original.resolve() != original:
                    raise LibraryError("file_access", path=str(original))
                return row["id"], original, file_identity(original)

        def record_existing(expected, digest, raw, source):
            key, original, found = expected
            with self.guard_original(archive, original, found, raw), self.lock:
                with connect(archive) as db:
                    if snapshot(db, digest, raw) != expected:
                        raise LibraryError("source_changed")
                    record(db, key, source)
                    self.check_archive_copy(archive, original, found)
                self.check_archive_copy(archive, original, found)
                self.record_check(archive, original.relative_to(archive).as_posix(), True)

        def work(transfer):
            for source in sources:
                path, metadata = Path(source["path"]), dict(source["metadata"])
                metadata.pop("map", None)
                transfer.begin(path.name)
                digest, raw = metadata["digest"], metadata["raw_digest"]
                with connect(archive) as db:
                    before = snapshot(db, digest, raw)
                entry_id, old, identity = before
                actual = None
                if old:
                    try:
                        with file_errors(old):
                            actual = digest_file(old) if identity else None
                    finally:
                        if actual != raw:
                            with self.lock:
                                self.record_check(archive, old.relative_to(archive).as_posix(), False)
                if actual == raw:
                    if not still_the_same(path, raw):
                        raise LibraryError("source_changed")
                    record_existing(before, digest, raw, source)
                    transfer.report_files(kept=old_film_parts(old, raw))
                    transfer.progress(metadata["size"])
                    transfer.done(entry_id, source["id"])
                    continue
                # A deterministic folder lets us resume an archive interrupted before the catalog commit.
                key = entry_id or digest[:32]
                relative = Path("files") / key / (raw + path.suffix.lower())
                target = archive / relative
                # A pre-journal copy may already be whole. Never replace an unrelated file at the other suffix.
                with file_errors(target):
                    if target.resolve() != target:
                        raise LibraryError("file_access", path=str(target))
                    initial = file_identity(target)
                reuse = target != old and initial and still_the_same(target, raw)
                if target != old and initial and not reuse:
                    refuse_occupied(target, initial)
                if identity and not reuse:
                    require_repairable(old, identity)  # before copying a potentially large recording
                    backup_needed(backup_path(archive, old, actual), actual)
                with ExitStack() as active, ExitStack() as temporary:
                    held = ExitStack()
                    if reuse:
                        if not still_the_same(path, raw):
                            raise LibraryError("source_changed")
                        transfer.progress(metadata["size"])
                    else:
                        with self.lock, file_errors(target):
                            stage = Staging(archive, temporary, archive_handles=held)
                            stage.archive_source = path
                            self.import_stages.add(stage.folder)
                            active.callback(finish_stage, stage.folder)
                        if identity:
                            stage.repairs[target] = (old.relative_to(archive).as_posix(), identity, actual)
                        part = stage.folder / "0.whfm-part"
                        with file_errors(target):
                            try:
                                copied = copy_file(path, part, transfer.progress, lambda opened: stage.track(part, opened, raw))
                            except OSError as error:
                                stage.partial_digest = getattr(error, "partial_digest", None)
                                raise
                            if copied != raw:
                                raise LibraryError("source_changed")
                            if digest_file(part) != raw:
                                raise LibraryError("file_access", path=str(target))
                        stage.ready.append((part, target, raw))
                        with file_errors(stage.folder / "destinations.jsonl"):
                            stage.remember_destinations()
                    if reuse:
                        temporary.enter_context(self.guard_original(archive, target, initial, raw))
                    with self.lock, ExitStack() as rollback, held:
                        with connect(archive) as db:
                            db.execute("BEGIN IMMEDIATE")
                            current = snapshot(db, digest, raw)
                            if current == before:
                                if target.resolve() != target or file_identity(target) != initial:
                                    raise LibraryError("source_changed")
                                if not entry_id:
                                    db.execute("INSERT INTO entries (id, digest, metadata, archived_at) VALUES (?, ?, ?, ?)",
                                               (key, digest, json.dumps(metadata), now()))
                                elif old and old.suffix.lower() == ".mov" and target.suffix == ".film":
                                    # A package can be the only evidence that this film also belongs in MCC.
                                    saved = json.loads(self.entry(db, key)["metadata"])
                                    saved["imported_mcc"] = True
                                    db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(saved), key))
                                if not reuse:
                                    with file_errors(target):
                                        stage.publish(rollback)
                                db.execute("""INSERT INTO originals VALUES (?, ?, ?, ?, ?)
                                              ON CONFLICT(entry_id, raw_digest) DO UPDATE SET relative_path=excluded.relative_path,
                                              filename=excluded.filename, file_date=excluded.file_date""",
                                           (key, raw, relative.as_posix(), path.name, source["file_date"]))
                                db.execute("DELETE FROM file_hashes WHERE path = ?", (str(target),))
                                record(db, key, source)
                                if reuse:
                                    self.check_archive_copy(archive, target, initial)
                                else:
                                    stage.verify_archive()
                        rollback.pop_all()
                        if current == before:
                            if not reuse:
                                active.enter_context(held.pop_all())
                                stage.committed = True
                                transfer.report_files(backups=stage.backups)
                            if identity and old != target and reuse:
                                transfer.report_files(kept=[str(old)])
                if current == before:
                    if not reuse:
                        transfer.report_files(kept=sorted(stage.retained() | stage.unchecked))
                    with self.lock:
                        self.confirm_archive_copy(archive, target, initial if reuse else stage.published[target][0],
                                                  None if reuse else stage)
                if current != before:
                    # An import may have created or repaired this very entry while we were copying.
                    key, original, found = current
                    if not key:
                        raise LibraryError("entry_missing")
                    if not found:
                        raise LibraryError("source_changed")
                    record_existing(current, digest, raw, source)
                # A legacy part can be the last complete copy until the catalog commit succeeds.
                transfer.report_files(kept=old_film_parts(target if current == before else original, raw))
                transfer.done(key, source["id"])

        def copy_and_refresh(transfer):
            try:
                work(transfer)
            finally:
                # MCC can rotate a recording after the initial scan. Publish the final
                # inventory before the job ends, preserving any earlier transfer error.
                with self.lock:
                    if self.archive == archive:
                        try:
                            self.read_folders()
                        except Exception as error:
                            self.scan_warning(error)

        self.start_transfer("archive", len(sources), sum(source["metadata"]["size"] for source in sources), copy_and_refresh)

    def entry(self, db, entry_id):
        row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if row is None:
            raise LibraryError("entry_missing")
        return row

    def rate_entry(self, entry_id, rating, archived_at=None):
        """Store whole half steps. Hiding half stars never rounds an earlier rating."""
        if not self.config["show_ratings"] or (rating is not None and (
                type(rating) is not int or not 1 <= rating <= 10 or (rating % 2 and not self.config["half_stars"]))):
            raise LibraryError("invalid_rating")
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.entry(db, entry_id)
            if archived_at is not None and row["archived_at"] != archived_at:
                raise LibraryError("entry_missing")
            if rating is None:
                db.execute("DELETE FROM entry_ratings WHERE entry_id = ?", (entry_id,))
            else:
                db.execute("INSERT OR REPLACE INTO entry_ratings VALUES (?, ?)", (entry_id, rating))
        return {"rating": rating, "service": self.service, "number": next(self.numbers)}  # no state, but where it belongs among them

    def edit_entry(self, entry_id, values, previous=None, archived_at=None):
        """Your own name, creator and note for an entry; stored only in the library, never in the files. values holds the
        fields to store, all others stay. previous holds what the page showed for them before: a field that another window
        has changed since is not written over."""
        fields = ("display_name", "creator", "notes")
        for given in (values, previous or {}):
            if not isinstance(given, dict) or not all(key in fields and isinstance(value, str) for key, value in given.items()):
                raise LibraryError("invalid_request")
        with self.db() as db:
            row = self.entry(db, entry_id)
            if archived_at is not None and row["archived_at"] != archived_at:
                raise LibraryError("entry_changed", fields=list(values))
            conflicts = [key for key, value in (previous or {}).items() if key in values and row[key] not in (value, values[key])]
            if conflicts:
                raise LibraryError("entry_changed", fields=conflicts)
            stored = {key: values.get(key, row[key]) for key in fields}
            db.execute("UPDATE entries SET display_name = ?, creator = ?, notes = ? WHERE id = ?", (*stored.values(), entry_id))
        return self.state()

    def folder(self, db, folder_id):
        row = db.execute("SELECT * FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if row is None:
            raise LibraryError("folder_missing")
        return row

    def folder_name(self, db, kind, name, keep=None):
        """A trimmed, non-empty name, unique per type regardless of case."""
        name = str(name).strip()
        if not name or len(name) > 80:
            raise LibraryError("folder_name")
        for row in db.execute("SELECT id, name FROM folders WHERE kind = ?", (kind,)):
            if row["id"] != keep and row["name"].casefold() == name.casefold():
                raise LibraryError("folder_exists")
        return name

    @staticmethod
    def folder_details(description, color):
        """An optional short description (up to 200 characters) and an optional color from FOLDER_COLORS."""
        if not isinstance(description, str) or not isinstance(color, str):
            raise LibraryError("invalid_request")
        description = " ".join(description.split())
        if len(description) > 200:
            raise LibraryError("folder_description")
        if color and color not in FOLDER_COLORS:
            raise LibraryError("folder_color")
        return description, color

    @staticmethod
    def set_folder_games(db, folder_id, kind, games):
        if not valid_games(kind, games):
            raise LibraryError("folder_game")
        db.execute("DELETE FROM folder_games WHERE folder_id = ?", (folder_id,))
        db.executemany("INSERT INTO folder_games VALUES (?, ?)", [(folder_id, game) for game in games])

    def create_folder(self, kind, name, description="", color="", *, games=None):
        if kind not in FOLDER_KINDS:
            raise LibraryError("folder_kind")
        details = self.folder_details(description, color)
        with self.db() as db:
            folder_id = uuid.uuid4().hex
            db.execute("INSERT INTO folders VALUES (?, ?, ?, ?)", (folder_id, kind, self.folder_name(db, kind, name), now()))
            db.execute("INSERT INTO folder_details VALUES (?, ?, ?)", (folder_id, *details))
            if games is not None:
                self.set_folder_games(db, folder_id, kind, games)
        return {"folder_id": folder_id, "state": self.state()}

    @staticmethod
    def check_folder_shot(db, folder_id, shot_id):
        if not db.execute("SELECT 1 FROM screenshots s JOIN entry_folders f ON s.entry_id = f.entry_id "
                          "WHERE f.folder_id = ? AND s.id = ?", (folder_id, shot_id)).fetchone():
            raise LibraryError("image_missing")

    def folder_screenshot(self, folder_id, shot_id):
        """Read a screenshot from a member of this folder. Check membership again when saving."""
        with self.db() as db:
            self.check_folder_shot(db, folder_id, shot_id)
        for size in ("gr", "960", "480"):
            try:
                return self.screenshot_path(shot_id, size).read_bytes()
            except FileNotFoundError:
                continue
        raise LibraryError("image_missing")

    @staticmethod
    def convert_folder_cover(data):
        try:
            return make_folder_cover(data)
        except ImageError as error:
            raise LibraryError("invalid_image") from error

    def cover_file(self, cover_id):
        if not isinstance(cover_id, str) or not re.fullmatch("[0-9a-f]{32}", cover_id):
            raise LibraryError("image_missing")
        path = self.archive / "folder-images" / f"{cover_id}.webp"
        if path.resolve() != path:
            raise LibraryError("file_access")
        return path

    def cover_bytes(self, cover_id):
        """A folder has just one file. Estimate its smaller copy without decoding or resizing on each refresh."""
        from .sharing import SMALL_EDGE
        try:
            path = self.cover_file(cover_id)
            facts = path.lstat()
            if not S_ISREG(facts.st_mode):
                return {}
            with path.open("rb", buffering=0) as file:
                edge = cover_edge(file.read(30))
        except (LibraryError, OSError, RuntimeError):
            return {}
        if not edge:
            return {}
        if edge <= SMALL_EDGE:
            return {"480": facts.st_size}
        return {"480": round(facts.st_size * SMALL_EDGE / edge), "gr": facts.st_size}

    def folder_image_path(self, cover_id):
        with self.db() as db:
            if not db.execute("SELECT 1 FROM folder_covers WHERE cover_id = ?", (cover_id,)).fetchone():
                raise LibraryError("image_missing")
        return self.cover_file(cover_id)

    @staticmethod
    def retire_cover(db, folder_id):
        db.execute("INSERT OR IGNORE INTO retired_covers SELECT cover_id FROM folder_covers WHERE folder_id = ?", (folder_id,))
        db.execute("DELETE FROM folder_covers WHERE folder_id = ?", (folder_id,))

    def unverified_image_paths(self, db):
        """Only valid library image names may be reported or exempted from cleanup."""
        from .importing import valid_destination
        paths = {path for path in self.unverified_import_images if path.is_relative_to(self.archive)}
        paths.update(self.archive / name for name, in db.execute("SELECT relative_path FROM unverified_images")
                     if isinstance(name, str) and name.startswith(("images/", "folder-images/")) and valid_destination(name, ""))
        return paths

    def protected_image_paths(self, db, pending=None):
        """Return absolute paths to exclude from cleanup and export, or None if the journal is unreadable."""
        if pending is None:
            from .importing import pending_repairs
            pending = pending_repairs(self.archive, db, (), self.import_stages)
        if pending.recovery.image_paths_unknown:
            return None
        paths = self.unverified_image_paths(db).union(pending.recovery.image_paths)
        paths.update(self.archive / name for name, in db.execute("SELECT relative_path FROM protected_images"))
        return paths

    def cleanup_covers(self, *, find_orphans=False, pending=None):
        """Retry locked files at startup. A rebuild also finds abandoned writes or deletions by an older WHFM."""
        with self.db() as db:
            if find_orphans:
                # A writer updates its folder before creating the file. Hold the same write lock while finding
                # orphans so that we never remove another instance's new file before its transaction commits.
                db.execute("BEGIN IMMEDIATE")
            elif not db.execute("SELECT 1 FROM retired_covers LIMIT 1").fetchone():
                return
            protected = self.protected_image_paths(db, pending)
            if protected is None:
                return
            if find_orphans:
                root = self.archive / "folder-images"
                if root.is_dir() and root.resolve() == root:
                    used = {row[0] for row in db.execute("SELECT cover_id FROM folder_covers")}
                    for path in root.iterdir():
                        if (path not in protected and re.fullmatch(r"[0-9a-f]{32}\.webp", path.name) and path.stem not in used
                                and not path.is_symlink() and path.is_file()):
                            db.execute("INSERT OR IGNORE INTO retired_covers VALUES (?)", (path.stem,))
            for row in db.execute("SELECT cover_id FROM retired_covers").fetchall():
                try:
                    path = self.cover_file(row[0])
                    if path not in protected:
                        path.unlink(missing_ok=True)
                except (LibraryError, OSError):
                    continue
                db.execute("DELETE FROM retired_covers WHERE cover_id = ?", (row[0],))

    def edit_folder(self, folder_id, name, description="", color="", *, cover=KEEP_COVER, shot_id=None, games=None):
        """One commit for the folder and its new WebP. None removes it, omitting it keeps the current picture."""
        details = self.folder_details(description, color)
        created = None
        try:
            with self.db() as db:
                row = self.folder(db, folder_id)
                db.execute("UPDATE folders SET name = ? WHERE id = ?", (self.folder_name(db, row["kind"], name, folder_id), folder_id))
                db.execute("INSERT OR REPLACE INTO folder_details VALUES (?, ?, ?)", (folder_id, *details))
                if games is not None:
                    self.set_folder_games(db, folder_id, row["kind"], games)
                if shot_id is not None:
                    self.check_folder_shot(db, folder_id, shot_id)
                if cover is not KEEP_COVER:
                    self.retire_cover(db, folder_id)
                    if cover is not None:
                        cover_id = uuid.uuid4().hex
                        path = self.cover_file(cover_id)
                        path.parent.mkdir(exist_ok=True)
                        with path.open("xb") as file:
                            created = path
                            file.write(cover)
                        db.execute("INSERT INTO folder_covers VALUES (?, ?)", (folder_id, cover_id))
        except Exception:
            if created:
                created.unlink(missing_ok=True)
            raise
        self.cleanup_covers()
        return self.state()

    def delete_folder(self, folder_id):
        """Only the folder and its cover go. Its entries become loose again."""
        with self.db() as db:
            self.folder(db, folder_id)
            db.execute("DELETE FROM entry_folders WHERE folder_id = ?", (folder_id,))
            db.execute("DELETE FROM folder_details WHERE folder_id = ?", (folder_id,))
            self.retire_cover(db, folder_id)
            db.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
        self.cleanup_covers()
        return self.state()

    def move_to_folder(self, entry_ids, folder_id):
        """Put entries into a folder of their own type, or with folder_id None take them out; all or nothing."""
        with self.db() as db:
            kind = self.folder(db, folder_id)["kind"] if folder_id else None
            games = {row[0] for row in db.execute("SELECT game FROM folder_games WHERE folder_id = ?", (folder_id,))}
            for entry_id in entry_ids:
                metadata = json.loads(self.entry(db, entry_id)["metadata"])
                if folder_id is None:
                    db.execute("DELETE FROM entry_folders WHERE entry_id = ?", (entry_id,))
                elif metadata.get("kind", "map") != kind:
                    raise LibraryError("folder_kind")
                elif games and metadata.get("game", "Halo3") not in games:
                    raise LibraryError("folder_game")
                else:
                    db.execute("INSERT OR REPLACE INTO entry_folders VALUES (?, ?)", (entry_id, folder_id))
        return self.state()

    # What whfm.lists needs from here.
    error = LibraryError
    now = staticmethod(now)

    @staticmethod
    def own_mcc_file(path, root):
        return own_mcc_file(path, root)

    @staticmethod
    def check_trash(paths):
        check_trash(paths)

    @staticmethod
    def move_to_trash(path):
        move_to_trash(path)

    def label(self, db, label_id):
        row = db.execute("SELECT * FROM labels WHERE id = ?", (label_id,)).fetchone()
        if row is None:
            raise LibraryError("label_missing")
        return row

    def label_name(self, db, name, keep=None):
        """A trimmed, non-empty name, unique regardless of case."""
        name = " ".join(str(name).split())
        if not name or len(name) > 40:
            raise LibraryError("label_name")
        if any(row["id"] != keep and row["name"].casefold() == name.casefold() for row in db.execute("SELECT id, name FROM labels")):
            raise LibraryError("label_exists")
        return name

    def can_be_labeled(self, db, entry):
        """MCC map variants and game types may share a label. Only maps participate in list actions."""
        return json.loads(entry["metadata"]).get("kind") in ("map", "gametype") and any(original_place(row["relative_path"]) == "mcc" for row in db.execute(
            "SELECT relative_path FROM originals WHERE entry_id = ?", (entry["id"],)))

    @staticmethod
    def set_list(db, label_id, as_list):
        if type(as_list) is not bool:
            raise LibraryError("invalid_request")
        if as_list:
            db.execute("DELETE FROM plain_labels WHERE label_id = ?", (label_id,))
        else:
            db.execute("INSERT OR IGNORE INTO plain_labels VALUES (?)", (label_id,))
            db.execute("DELETE FROM installed_lists WHERE label_id = ?", (label_id,))

    def edit_label(self, label_id, name=None, *, as_list=None):
        with self.db() as db:
            self.label(db, label_id)
            if name is not None:
                db.execute("UPDATE labels SET name = ? WHERE id = ?", (self.label_name(db, name, label_id), label_id))
            if as_list is not None:
                self.set_list(db, label_id, as_list)
            elif name is None:
                raise LibraryError("invalid_request")
        return self.state()

    def delete_label(self, label_id):
        """Only the label goes, with where it was given; entries and MCC's files stay."""
        with self.db() as db:
            self.label(db, label_id)
            for table in ("entry_labels", "installed_lists"):
                db.execute(f"DELETE FROM {table} WHERE label_id = ?", (label_id,))
            db.execute("DELETE FROM labels WHERE id = ?", (label_id,))
        return self.state()

    def label_entries(self, entry_ids, add=(), remove=(), name="", *, as_list=False):
        """Give and take labels of map variants, together with a new one by name; all or nothing."""
        with self.db() as db:
            entries = [self.entry(db, entry_id) for entry_id in dict.fromkeys(entry_ids)]
            if not entries or not all(self.can_be_labeled(db, entry) for entry in entries):
                raise LibraryError("label_only_maps")
            add = [self.label(db, label_id)["id"] for label_id in add]
            if str(name).strip():
                add.append(uuid.uuid4().hex)
                db.execute("INSERT INTO labels VALUES (?, ?, ?)", (add[-1], self.label_name(db, name), now()))
                self.set_list(db, add[-1], as_list)
            for entry in entries:
                db.executemany("DELETE FROM entry_labels WHERE label_id = ? AND entry_id = ?", [(self.label(db, label_id)["id"], entry["id"]) for label_id in remove])
                db.executemany("INSERT OR IGNORE INTO entry_labels VALUES (?, ?)", [(label_id, entry["id"]) for label_id in add])
        return self.state()

    def change_versions(self, operation, **values):
        with self.db() as db:
            versions.change(self, db, operation, values)
        return self.state()

    def plan_list(self, label_id, profile, from_id=None):
        """The preview of installing a list into a profile, or with from_id of switching from that list, without label_id of
        taking that list out."""
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        return lists.shown(lists.make_plan(self, label_id, profile, from_id))

    def apply_list(self, label_id, profile, from_id, token):
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        result = lists.apply_plan(self, label_id, profile, from_id, token)
        gone = result.pop("gone", set())
        moved = [key for key, source in self.sources.items() if source["path"] in gone]
        return {**result, "moved": moved, **self.after_deletion(moved)}

    def check_same(self, kind, revisions, code="delete_changed"):
        """The user confirmed for these "folders", "labels", "version_groups" or "members", as {ID: revision}, what the page
        showed; when one is another by now, nothing happens. One that is gone is told by the action itself."""
        state = self.state()
        there = {member["entry_id"]: member for group in state["version_groups"] for member in group["members"]} if kind == "members" else {
            item["id"]: item for item in state[kind]}
        if any(key in there and there[key]["revision"] != revision for key, revision in revisions.items()):
            raise LibraryError(code)

    def check_folder(self, folder_id, previous):
        """The fields of a folder as its window opened with them; another window's change is not overwritten."""
        folder = next((item for item in self.state()["folders"] if item["id"] == folder_id), None)
        if folder and {key: folder[key] for key in FOLDER_FIELDS} != previous:
            raise LibraryError("edit_changed")

    def check_label(self, label_id, previous):
        if any(label["id"] == label_id and label["name"] != previous for label in self.state()["labels"]):
            raise LibraryError("edit_changed")

    def check_roots(self, shown, *places):
        """An old window would copy into folders it never showed. shown: the folders it did show, None for a call from here;
        places: which of them this uses, "mcc" or "reclaimer"."""
        if shown is not None and any(shown.get(f"{place}_root") != self.config[f"{place}_root"] for place in places):
            raise LibraryError("batch_location_changed")

    def check_shown(self, entry_ids, revisions):
        """The user confirmed deleting these entries as the page showed them; one that is another by now is not deleted."""
        if not isinstance(revisions, dict):
            raise LibraryError("invalid_request")
        deletion = {key: {} for key in entry_ids}
        with self.db() as db:
            for key, checks in deletion.items():
                for name, raw in db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id=?", (key,)):
                    if name not in self.damaged and name not in self.unchecked_originals:
                        continue
                    # Preserve the identity of the bytes actually checked. A later stat alone
                    # cannot authorize removing an original repaired during another check.
                    path = self.archive / name
                    try:
                        before = file_identity(path, follow_symlinks=False)
                        if before is None:
                            checks[path] = (None, "missing")
                            continue
                        if path.resolve() != path:
                            raise OSError("redirected original")
                        check_published(path, before)
                    except (OSError, RuntimeError):
                        checks[path] = (None, "unreadable")
                        continue
                    try:
                        valid = digest_file(path) == raw
                        check_published(path, before)
                    except (OSError, RuntimeError) as error:
                        raise LibraryError("delete_changed") from error
                    checks[path] = (before, "verified" if valid else "changed")
                    if valid:
                        self.damaged.discard(name)
                        self.unchecked_originals.discard(name)
        mcc = {}
        current = self.state(deletion=deletion, mcc_checks=mcc)
        now_there = {entry["id"]: entry["revision"] for entry in current["entries"]}
        if any(revisions.get(entry_id) != now_there.get(entry_id) or entry_id not in now_there for entry_id in entry_ids):
            raise LibraryError("delete_changed")
        return deletion, mcc

    def refresh_delete_question(self, entry_ids):
        """A new confirmation needs current archive and MCC information, even after a failed scan."""
        try:
            self.read_folders()
        except Exception as error:
            self.scan_warning(error)
            # A failed scan can leave the entire old snapshot in place. Do not retain
            # unverified claims about MCC locations for the entries being reconsidered.
            try:
                with self.db() as db:
                    digests = {row["digest"] for key in entry_ids for row in db.execute(
                        "SELECT digest FROM entries WHERE id=?", (key,))}
            except (OSError, sqlite3.Error):
                return  # Keep the original refusal and the scan warning.
            self.forget_moved([key for key, source in self.sources.items()
                               if source["source_kind"] != "reclaimer" and source["metadata"]["digest"] in digests])

    def delete_entries(self, entry_ids, *, confirmed=None):
        """Remove entries from the library: archived originals, screenshots, own name, creator, note, folder, labels, rating and
        installation records. Files in MCC stay. Only own files and positively identified pending copies may go."""
        from .importing import checked_copy, deletion_plan, hold_read_only, remove_repairs, verified_part
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        removed, registered = [], {}
        deleting = dict.fromkeys(entry_ids)
        image_backups = []
        with deletion_plan(self, deleting, confirmed) as (db, pending):
            self.protect_legacy_targets(db)
            protected_images = self.protected_image_paths(db, pending)
            for entry_id in deleting:
                originals = dict(pending.recovery.deleting_originals[entry_id])
                registered.update((self.archive / name, raw) for name, raw in originals.items())
                shots = [row["id"] for row in db.execute("SELECT id FROM screenshots WHERE entry_id = ?", (entry_id,))]
                paths = set(originals)
                for row in db.execute("SELECT relative_path, thumbnail_path FROM screenshots WHERE entry_id = ?", (entry_id,)):
                    paths |= {row["relative_path"], row["thumbnail_path"]}
                for shot in shots:
                    image_backups.extend(self.archive / "legacy-images" / row[0] for row in db.execute(
                        "SELECT relative_path FROM legacy_images WHERE shot_id=?", (shot,)))
                    paths |= {row["relative_path"] for row in db.execute("SELECT relative_path FROM screenshot_variants WHERE shot_id = ?", (shot,))}
                    db.execute("DELETE FROM screenshot_variants WHERE shot_id = ?", (shot,))
                    db.execute("DELETE FROM screenshot_order WHERE shot_id = ?", (shot,))
                for table in ("screenshots", "sources", "originals", "installations", "entry_folders", "entry_labels"):
                    db.execute(f"DELETE FROM {table} WHERE entry_id = ?", (entry_id,))
                db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
                parts = {}
                for relative, raw in originals.items():
                    parts[relative + ".part"] = (relative, raw)
                    if re.fullmatch(r"files/[0-9a-f-]{32,36}/[0-9a-f]{64}\.(?:mov|film)", relative):
                        for suffix in (".mov.part", ".film.part"):
                            parts[str(PurePosixPath(relative).with_suffix(suffix))] = (relative, raw)
                for relative in parts:
                    pending.recovery.remember_file(self.archive / relative)
                removed.append((entry_id, paths, parts))
        protected = remove_repairs(pending, deleting, registered)
        kept = [str(path) for path in protected]
        for entry_id, paths, parts_to_check in removed:
            own = {"files": self.archive / "files" / entry_id, "images": self.archive / "images" / entry_id}
            # Nothing outside the library: a plain ID, own folders that are real folders inside the library and
            # not links, and only files lying directly in them. Anything else stays and is reported.
            if not ENTRY_ID.fullmatch(entry_id):
                continue
            try:
                if any(folder.is_symlink() or folder.is_junction() or folder.resolve() != folder for folder in own.values()):
                    kept.extend(str(folder) for folder in own.values() if folder.exists() or folder.is_symlink())
                    continue
            except (OSError, RuntimeError):
                kept.extend(str(folder) for folder in own.values())
                continue
            # Compare legacy partial files before their reference original can disappear.
            for relative in (*parts_to_check, *paths):
                parts = PurePosixPath(relative).parts
                if len(parts) != 3 or parts[0] not in own or parts[1] != entry_id or parts[2] in ("", ".", ".."):
                    continue  # not one of this entry's own files
                path = own[parts[0]] / parts[2]
                if path in protected or (parts[0] == "images" and (protected_images is None or path in protected_images)):
                    continue
                try:
                    if parts[0] == "files":
                        if relative in parts_to_check:
                            reference, raw = parts_to_check[relative]
                            identity = file_identity(path)
                            if not identity:
                                continue
                            if identity != pending.recovery.deletion_checks.get(path):
                                kept.append(str(path))
                                continue
                            with ExitStack() as held:
                                original = self.archive / reference
                                hold_read_only(original, held)
                                # A truncated part must match the verified prefix, not a later read.
                                matched = verified_part(path, identity, original, raw)
                                if not matched or not pending.recovery.remove_original(
                                        path, identity, matched, reference=(original, raw)):
                                    kept.append(str(path))
                        elif path in registered:
                            identity, actual = checked_copy(path)
                            if not identity:
                                continue
                            if (actual != registered[path] or pending.recovery.deletion_checks.get(path) != identity
                                    or not pending.recovery.remove_original(path, identity, registered[path])):
                                kept.append(str(path))
                        else:
                            kept.append(str(path))
                        continue
                    path.unlink(missing_ok=True)
                except (OSError, RuntimeError):
                    kept.append(str(path))
            for folder in own.values():
                try:
                    if folder.is_dir() and not any(folder.iterdir()):
                        folder.rmdir()
                except OSError:
                    pass
        # Old image versions may have been locked when a rebuild tried to remove them.
        try:
            if not pending.unresolved:
                self.cleanup_image_files(list(deleting), pending=pending)
        except (OSError, RuntimeError, sqlite3.Error):
            pass  # The last check below also covers a skipped cleanup and a retry that did succeed.
        kept, unchecked, other = self.deletion_leftovers(deleting, kept)
        for backup in image_backups:
            try:
                if backup.is_relative_to(self.archive / "legacy-images") and backup.resolve() == backup and backup.is_file():
                    other.add(str(backup))
            except (OSError, RuntimeError):
                unchecked.add(str(backup))
        unchecked.update(str(folder) for folder in pending.unresolved)
        # A known image conflict should warn its own entry without blocking unrelated game repairs.
        unchecked.update(str(folder) for path, folder in pending.recovery.image_journals
                         if path.parent.parent == self.archive / "images" and path.parent.name in deleting)
        backups = pending.recovery.backups
        survivors = {key for keys in pending.recovery.required.values() for key in keys}
        for key in set(deleting) | survivors:
            if not ENTRY_ID.fullmatch(key):
                continue
            folder = self.archive / "replaced-originals" / key
            try:
                if folder.resolve() != folder:
                    unchecked.add(str(folder))
                    continue
                for path in folder.iterdir():
                    if re.fullmatch(r"[0-9a-f]{32}\.whfm-part", path.name):
                        unchecked.add(str(path))
                    elif re.fullmatch(r"[0-9a-f]{64}\.(?:mvar|bin|mov|film|json)", path.name, re.IGNORECASE) and path.is_file():
                        backups.add(str(path))
                    elif key in deleting:
                        other.add(str(path))
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError):
                unchecked.add(str(folder))
        return {"deleted": list(deleting), "kept": sorted(kept), "unchecked": sorted(unchecked), "repair_backups": sorted(backups),
                "other_files": sorted(other), **self.after_deletion()}

    def deletion_leftovers(self, deleting, candidates):
        """Check again after cleanup. Report a folder only when it has no more specific reported paths."""
        confirmed, unchecked, other = set(), set(), set()
        images = self.archive / "images"
        folders = {images / key for key in deleting if ENTRY_ID.fullmatch(key)}
        for path in map(Path, candidates):
            if path in folders or path.parent in folders:
                continue  # the final directory listing covers these, including retries
            try:
                if path.parent.resolve() != path.parent:
                    unchecked.add(str(path))
                    continue
                path.lstat()
                confirmed.add(str(path))
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError):
                unchecked.add(str(path))
        for folder in folders:
            try:
                if images.resolve() != images:
                    unchecked.add(str(folder))
                    continue
                folder.lstat()
                if folder.resolve() != folder:
                    confirmed.add(str(folder))  # never look behind a junction
                    continue
                for path in folder.iterdir():
                    (confirmed if IMAGE_FILE.fullmatch(path.name) else other).add(str(path))
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError):
                unchecked.add(str(folder))
        # Match Windows catalog spellings by Path, but report the name in the directory.
        known = {Path(name): name for name in confirmed}
        uncertain = {Path(name): name for name in unchecked}
        # A published original can lack both the catalog row and its import journal.
        for key in deleting:
            if not ENTRY_ID.fullmatch(key):
                continue
            folder = self.archive / "files" / key
            try:
                if folder.resolve() != folder:
                    continue
                for path in folder.iterdir():
                    if path in known or re.fullmatch(r"[0-9a-f]{64}\.(?:mvar|bin|mov|film|json)", path.name):
                        known[path] = str(path)
                        uncertain.pop(path, None)
                    elif path in uncertain:
                        uncertain[path] = str(path)
                    elif S_ISREG(path.lstat().st_mode):
                        other.add(str(path))
            except FileNotFoundError:
                pass
            except (OSError, RuntimeError):
                uncertain[folder] = str(folder)
        return set(known.values()), set(uncertain.values()), other

    def after_deletion(self, moved=()):
        """Failure to refresh cannot undo a deletion or hide the paths that remain."""
        previous = self.sources
        try:
            self.read_folders()
            return {"state": self.state()}
        except Exception as error:  # mirror scan(): a failed refresh must not shadow the deletion
            if moved and self.sources is previous:
                self.forget_moved(moved)
            self.creator_ids, self.creator_counts = set(), Counter()
            try:
                self.count_creators()
            except (OSError, sqlite3.Error, ValueError):
                pass  # both lookups stay disabled until a complete scan
            self.scan_warning(error)
            return {"state": None, "service": self.service, "number": next(self.numbers)}

    def forget_moved(self, moved):
        """A scan failed before replacing the old snapshot. Drop confirmed removals from that snapshot only."""
        gone = set(moved)
        result = self.scan_result
        counts = {profile: {game: values.copy() for game, values in games.items()}
                  for profile, games in result["game_counts"].items()}
        reclaimer_counts = result["reclaimer"]["counts"].copy()

        def subtract(values, kind):
            if values.get(kind) is not None:
                values[kind] = max(0, values[kind] - 1)

        for key in gone.intersection(self.sources):
            source = self.sources[key]
            kind, game = source["metadata"]["kind"], source["metadata"].get("game", "Halo3")
            if source["source_kind"] == "reclaimer":
                subtract(reclaimer_counts, kind)
            else:
                subtract(counts.get(source["profile"] or "temporary", {}).get(game, {}), kind)
        skipped = []
        for item in result["skipped_files"]:
            if item["path"] not in gone:
                skipped.append(item)
                continue
            folder = Path(item["path"])
            profile = "temporary" if folder.parents[3].name == "Temporary" else folder.parents[2].name
            subtract(counts.get(profile, {}).get(folder.parents[1].name, {}), "map")
        folders = {profile: games.get("Halo3", {}) for profile, games in counts.items()}
        installed = {kind: folders.get(self.profile(), {}).get(kind, result["installed_counts"][kind]) for kind in KINDS}
        installed["film"] = folders.get("temporary", {}).get("film", 0)
        self.sources = {key: source for key, source in self.sources.items() if key not in gone}
        self.scan_result = {**result, "sources": list(self.sources.values()), "skipped": len(skipped), "skipped_files": skipped,
                            "game_counts": counts, "folder_counts": folders, "installed_counts": installed,
                            "installed_count": installed["map"], "reclaimer": {**result["reclaimer"], "counts": reclaimer_counts}}
        # Resolving playlist names may itself need the unavailable drive. Never show stale locations.
        self.scan_result.pop("names", None)

    def reveal_entry(self, entry_id):
        """Prefer an archived original, then a verified pending copy, then a current game file."""
        with self.db() as db:
            entry = self.entry(db, entry_id)
            rows = db.execute("SELECT * FROM originals WHERE entry_id = ? ORDER BY rowid DESC", (entry_id,)).fetchall()
        for row in rows:
            path = self.archive / row["relative_path"]
            try:
                if (path.parent == self.archive / "files" / entry_id and path.resolve() == path
                        and self.verified_original(self.archive, row)):
                    return self.reveal(path)
            except (OSError, RuntimeError, LibraryError):
                continue
        with self.db() as db:
            copies = padding_revisions(self.archive, db).get(entry_id, ())
        for path in pending_paths(self.archive, copies):
            try:
                return self.reveal(path)
            except (OSError, RuntimeError, LibraryError):
                continue
        sources = (source for source in self.sources.values() if source["metadata"]["digest"] == entry["digest"])
        for source in sorted(sources, key=lambda item: item["source_kind"] == "reclaimer"):
            try:
                root_name = "reclaimer_root" if source["source_kind"] == "reclaimer" else "mcc_root"
                root = Path(self.config[root_name]).expanduser().resolve(strict=True)
                path = Path(source["path"]).resolve(strict=True)
                if not path.is_relative_to(root):
                    continue
                before = file_identity(path)
                if (before and still_the_same(path, source["metadata"]["raw_digest"])
                        and file_identity(path) == before and path.resolve(strict=True) == path):
                    return self.reveal(path)
            except (OSError, RuntimeError, LibraryError):
                continue
        raise LibraryError("reveal_denied")

    def reveal(self, path_string):
        """Show a file in the file manager; only existing files inside the MCC folder or the library."""
        try:
            path = Path(str(path_string)).resolve(strict=True)
        except (OSError, RuntimeError):
            raise LibraryError("reveal_denied") from None
        roots = [Path(self.config["mcc_root"]).expanduser().resolve(), self.archive,
                 Path(self.config["reclaimer_root"]).expanduser().resolve()]
        if not path.is_file() or not any(path.is_relative_to(root) for root in roots):
            raise LibraryError("reveal_denied")
        show_in_file_manager(path)
        return {"shown": str(path)}

    def require_listing(self, folder):
        """A missing destination may be created. A destination skipped during this scan cannot be trusted."""
        for problem in self.scan_result.get("unreadable_folders", ()):
            if folder.is_relative_to(problem) or Path(problem).is_relative_to(folder):
                raise LibraryError("file_access", path=problem)

    @staticmethod
    def target_files(folder, suffix):
        try:
            return files_of(folder, suffix)
        except OSError as error:
            raise LibraryError("file_access", path=str(folder)) from error

    def commit_installation(self, archive, path, original, entry_id, profile, root, publish, check_room=None):
        """Keep slow copy checks outside the write transaction. Confirm the same target after commit."""
        digest = original["raw_digest"]
        row = (str(path), entry_id, digest, profile, str(root))
        published = None
        committed = None
        try:
            with ExitStack() as held:
                published = publish(held)
                if check_room:
                    check_room()
                with connect(archive) as db:
                    cursor = db.execute("INSERT OR REPLACE INTO installations VALUES (?, ?, ?, ?, ?)", row)
                    check_published(path, published)
                    if check_room:
                        check_room()  # the writer may have waited for a lock
                committed = cursor.lastrowid
                if check_room:
                    check_room()
                check_published(path, published)  # a hard link may have appeared during the last count
        except UnconfirmedCopy as error:
            raise LibraryError("batch_check", path=error.filename) from error
        except BaseException as error:
            if published is None:
                raise
            # A past installation at a previously vacant name cannot own a replacement.
            # Restrict the cleanup after a successful commit to the row we just wrote.
            details = {"path": str(path)}
            try:
                with connect(archive) as db:
                    db.execute("DELETE FROM installations WHERE path=? AND entry_id=? AND raw_digest=? "
                               "AND profile=? AND mcc_root=? AND (? IS NULL OR rowid=?)", (*row, committed, committed))
            except (OSError, sqlite3.Error):
                if committed is not None:
                    details["catalog_error"] = True
            with ExitStack() as guard:
                check = require_source(archive / original["relative_path"], digest, guard, removing=published)
                removed = take_back(path, digest, published, check=check)
            if not removed:
                try:
                    check_published(path, published)
                    whole = still_the_same(path, digest)
                    check_published(path, published)
                except OSError:
                    whole = False
                raise LibraryError("batch_rollback" if whole else "batch_check", **details) from error
            if details.get("catalog_error"):
                if not isinstance(error, LibraryError):
                    raise LibraryError("batch_check", **details) from error
                error.values.update(details)
            raise

    def check_room(self, folder, suffix, kind, label, over_limit, *, installed=False):
        """MCC's limit for the folder (LIMITS), counting every file of the kind, the untouched base maps of 304 bytes too, as
        MCC does (measured: 9 of them, and it showed 41 of 50 places free). A full folder takes more only when the extra setting allows it and the user confirmed
        (over_limit): MCC then removes a film (measured; which one is not checked); map variants all stay, with 51 its
        counter showed 50/50 (measured), and according to a community guide MCC then saves no new ones; game types probably
        alike (not measured)."""
        files = self.target_files(folder, suffix)
        empty = len(files & {item["path"] for item in self.scan_result.get("skipped_files", [])})
        if len(files) - int(installed) >= LIMITS[kind] and not (over_limit and self.config["allow_over_limit"]):
            raise LibraryError("target_full", game="Halo3", folder=label, count=len(files), limit=LIMITS[kind], kind=kind, empty=empty)

    def install(self, entry_id, target=None, over_limit=False, shown=None):
        """Copy an archived variant into MCC: into a profile (the one from the settings unless another is given) or into
        Temporary ("temporary"); films always go back to Temporary. A variant already in the target is not copied again.
        shown: see check_roots."""
        transfer = self.transfer.snapshot()
        if transfer["running"] and transfer["action"] == "install_batch":
            raise LibraryError("transfer_running")
        with self.db() as db:
            if json.loads(self.entry(db, entry_id)["metadata"]).get("kind") == "film":
                return self.restore_film(entry_id, over_limit, target, shown)
        with self.db() as db:
            playlist = json.loads(self.entry(db, entry_id)["metadata"]).get("kind") == "playlist"
        self.check_roots(shown, "reclaimer" if target == "reclaimer" or playlist else "mcc")
        if target == "reclaimer" or playlist:
            return self.install_reclaimer(entry_id)
        self.read_folders()  # first, so that a profile that is gone by now is no target
        root = self.mcc_root()
        target = target or self.profile()
        if target != "temporary" and (not target or target not in self.scan_result["profiles"]):
            self.require_listing(root / "LocalFiles")
            raise LibraryError("select_profile")
        with self.db() as db:
            entry = self.entry(db, entry_id)
            metadata = json.loads(entry["metadata"])
            variant_kind, game = metadata.get("kind", "map"), metadata.get("game", "Halo3")
            subfolder, suffix = KINDS[variant_kind]
            folder = self.mcc_folder(root, target, game, subfolder)  # always the variant's own game
            self.require_listing(folder)
            for source in self.sources.values():
                there = source["source_kind"] == "temporary" if target == "temporary" else (
                    source["source_kind"] == "local" and source["profile"] == target)
                if there and source["metadata"]["digest"] == entry["digest"]:
                    return self.state()
            original = self.original_for(db, entry_id, "mcc")
            if original is None:
                raise LibraryError("reclaimer_only")
            def room(*, installed=False):
                if game == "Halo3":
                    self.check_room(folder, suffix, variant_kind, target, over_limit, installed=installed)
                else:
                    self.target_files(folder, suffix)
            room()
            self.require_original(self.archive, original)
            source = self.archive / original["relative_path"]
            before = file_identity(source)
            data = source.read_bytes()
            if hashlib.sha256(data).hexdigest() != original["raw_digest"]:
                self.original_checked(self.archive, original, before, False)
                raise LibraryError("archive_changed", path=str(source))
            folder.mkdir(parents=True, exist_ok=True)
            if target == "temporary":
                # MCC names its temporary files "asq" + 8 zeros + the Unix time in hex (measured on 98 files: the time equals
                # the file time); WHFM does the same, counting on while a name is taken. Not tested yet: whether MCC lists
                # a map variant or game type that WHFM put there.
                stamp = int(time.time())
                while (folder / f"asq00000000{stamp:08X}{suffix}").exists():
                    stamp += 1
                path = folder / f"asq00000000{stamp:08X}{suffix}"
            else:
                path = folder / (str(uuid.uuid4()) + suffix)
            def publish(held):
                try:
                    return write_whole(path, data, check=room, held=held,
                                       rollback_check=require_source(source, original["raw_digest"], held))
                except PartExistsError as error:
                    raise LibraryError("file_access", path=error.filename) from None
                except FileExistsError:
                    raise LibraryError("target_exists", destination="MCC") from None

            self.commit_installation(self.archive, path, original, entry_id, "" if target == "temporary" else target,
                                     root, publish, lambda: room(installed=True))
        return self.scan()

    def original_checked(self, root, row, before, valid):
        """Apply a complete read from a copy or export only while it describes this library and this file."""
        name = row["relative_path"]
        with self.lock:
            if self.archive != root:
                return
            try:
                if file_identity(root / name) != before:
                    return
            except OSError:
                return
            self.record_check(root, name, valid)

    def record_check(self, root, name, valid):
        """Hash maintenance cannot turn a read-only safety check into a failing write transaction."""
        if self.archive == root:
            self.unchecked_originals.discard(name)
            if valid:
                self.damaged.discard(name)
            else:
                self.damaged.add(name)
        if not valid:
            try:
                with connect(root) as cache:
                    cache.execute("PRAGMA busy_timeout = 0")
                    cache.execute("DELETE FROM file_hashes WHERE path = ?", (str(root / name),))
            except sqlite3.Error:
                pass  # the next scan still ignores this path while marked damaged

    def verified_original(self, root, row):
        name = row["relative_path"]
        path = root / name
        try:
            before = file_identity(path)
            valid = bool(before and path.lstat().st_nlink == 1 and still_the_same(path, row["raw_digest"])
                         and file_identity(path) == before and path.lstat().st_nlink == 1)
        except OSError:
            valid = False
        self.record_check(root, name, valid)
        return valid

    def require_original(self, archive, original, *, show_path=True):
        """Before an installation: the original is whole and has no second name, through which it could change."""
        path = archive / original["relative_path"]
        if not path.is_file():
            raise LibraryError("archive_missing")
        try:
            path.open("rb").close()
        except OSError:  # held by another program, a virus scanner for example: nothing says that it changed
            raise LibraryError("file_access", path=str(path)) from None
        if not self.verified_original(archive, original):
            if show_path:
                raise LibraryError("archive_changed", path=str(path))
            raise LibraryError("archive_changed")

    def holds(self, db, entry_id, archive=None, required_raw=None):
        """Whether the archive has at least one original of this entry, unchanged by its hash."""
        rows = db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id = ? ORDER BY rowid", (entry_id,)).fetchall()
        return any((required_raw is None or row["raw_digest"] == required_raw) and
                   self.verified_original(archive or self.archive, row) for row in rows)

    def original_for(self, db, entry_id, place):
        """The archived original of an entry that goes to this place ("mcc" or "reclaimer"; None: any), or None. Of several with
        the same content prefer the whole plain variant, then padding, then a download."""
        rows = [row for row in db.execute("SELECT * FROM originals WHERE entry_id = ? ORDER BY rowid", (entry_id,)).fetchall()
                if place in (None, original_place(row["relative_path"]))]
        if len(rows) < 2:
            return rows[0] if rows else None
        whole = [row for row in rows if self.verified_original(self.archive, row)]

        metadata = json.loads(self.entry(db, entry_id)["metadata"])

        def rank(row):
            path = self.archive / row["relative_path"]
            if path.suffix.lower() not in (".mvar", ".bin"):
                return 0
            try:
                data = path.read_bytes()
                parsed = parse_game_variant(data, metadata.get("kind", "map"), metadata.get("game", "Halo3"))
                if plain_variant(parsed):
                    return 0
                return 2 if is_download(data) else 1
            except OSError:
                self.record_check(self.archive, row["relative_path"], False)
                return 3
        return min(whole, key=rank) if whole else rows[0]

    def film_for(self, db, entry_id, place=None):
        """An archived film for copying back, as (place, original, file name); without a place where it is missing now, MCC
        first, and place None when it is everywhere. Each place has its own name for the same recording."""
        entry = self.entry(db, entry_id)
        original = self.original_for(db, entry_id, None)
        if original is None:
            raise LibraryError("archive_missing")
        seen = db.execute("SELECT * FROM sources WHERE entry_id = ? ORDER BY seen_at DESC", (entry_id,)).fetchall()
        places = places_of(json.loads(entry["metadata"]), [original], seen)
        if place and place not in places:
            raise LibraryError("reclaimer_only" if place == "mcc" else "mcc_only")
        there = {"reclaimer" if source["source_kind"] == "reclaimer" else "mcc" for source in self.sources.values()
                 if source["metadata"]["digest"] == entry["digest"]}
        place = next((name for name in ([place] if place else places) if name not in there), None)
        suffix = ".film" if place == "reclaimer" else FILMS[1]
        names = [original["filename"], *(Path(source["path"]).name for source in seen)]
        if place == "mcc":
            names = [name for name in names if name.lower() != original["raw_digest"] + ".mov"]
        fallback = original["raw_digest"] if place == "mcc" else PurePosixPath(original["filename"]).stem
        name = next((name for name in names if name.lower().endswith(suffix)), fallback + suffix)
        return place, original, name

    def mcc_root(self):
        """For writing into MCC's folder: it has to be there, WHFM never makes one."""
        root = Path(self.config["mcc_root"]).expanduser().resolve()
        if not root.is_dir():
            raise LibraryError("mcc_missing")
        return root

    def reclaimer_root(self):
        root = Path(self.config["reclaimer_root"]).expanduser().resolve()
        if not root.is_dir():
            raise LibraryError("reclaimer_missing")
        return root

    def install_reclaimer(self, entry_id):
        """Copy an archived Reclaimer map variant or game type back into Reclaimer's Maps or Game Modes under a new GUID
        name. Nothing is overwritten, and one Reclaimer already has (same content) is not copied again. MCC's .mvar and
        .bin are not copied into Reclaimer in this version."""
        transfer = self.transfer.snapshot()
        if transfer["running"] and transfer["action"] == "install_batch":
            raise LibraryError("transfer_running")
        root = self.reclaimer_root()
        self.read_folders()
        with self.db() as db:
            entry = self.entry(db, entry_id)
            kind = json.loads(entry["metadata"]).get("kind", "map")
            if any(source["source_kind"] == "reclaimer" and source["metadata"]["digest"] == entry["digest"]
                   for source in self.sources.values()):
                return self.state()
            original = self.original_for(db, entry_id, "reclaimer")
            if original is None:
                raise LibraryError("mcc_only")
            self.require_original(self.archive, original)
            source = self.archive / original["relative_path"]
            before = file_identity(source)
            try:
                data = source.read_bytes()
            except FileNotFoundError:
                raise LibraryError("archive_missing") from None
            if hashlib.sha256(data).hexdigest() != original["raw_digest"]:
                self.original_checked(self.archive, original, before, False)
                raise LibraryError("archive_changed", path=str(source))
            folder = root / reclaimer.FOLDERS[kind]
            self.require_listing(folder)
            self.target_files(folder, ".json")
            folder.mkdir(parents=True, exist_ok=True)
            if kind == "playlist":
                # Reclaimer names a playlist's file after it; another file of that name is never overwritten.
                path = folder / Path(original["filename"]).name
                if not path.name.lower().endswith(reclaimer.PLAYLIST):
                    raise LibraryError("invalid_request")
            else:
                path = folder / (str(uuid.uuid4()) + PurePosixPath(original["relative_path"]).suffix.lower())
            def publish(held):
                try:
                    return write_whole(path, data, check=lambda: self.target_files(folder, ".json"), held=held,
                                       rollback_check=require_source(source, original["raw_digest"], held))
                except PartExistsError as error:
                    raise LibraryError("file_access", path=error.filename) from None
                except FileExistsError:
                    raise LibraryError("target_exists", destination="Project Reclaimer") from None

            self.commit_installation(self.archive, path, original, entry_id, "", root, publish)
        return self.scan()

    @contextmanager
    def installation_copy(self, archive, original, target, progress):
        """Keep the unfinished copy out of MCC and Reclaimer. Other libraries can use this folder too."""
        self.require_original(archive, original, show_path=False)
        source = archive / original["relative_path"]
        before = file_identity(source)
        part = target.with_name(f"{uuid.uuid4().hex}.whfm-part")
        opened, digest = None, None
        survivor = original["raw_digest"]

        def remember(info):
            nonlocal opened
            opened = info

        try:
            try:
                digest = copy_file(source, part, progress, remember)
            except FileExistsError:
                raise LibraryError("file_access", path=str(part)) from None
            except OSError as error:
                digest = getattr(error, "partial_digest", None)
                raise
            if digest != original["raw_digest"]:
                # The read completed, but these were not the catalogued bytes.
                # Only a second complete copy of the actual bytes permits cleanup.
                survivor = digest
                self.original_checked(archive, original, before, False)
                raise LibraryError("archive_changed")
            yield part, opened
        finally:
            current = None
            if opened is not None:
                try:
                    current = part.lstat()
                except FileNotFoundError:
                    pass
                except OSError as error:
                    raise LibraryError("batch_check", path=str(part)) from error
            if current is not None and os.path.samestat(opened, current):
                with ExitStack() as guard:
                    check = require_source(source, survivor, guard, removing=(opened.st_dev, opened.st_ino))
                    if not take_back(part, digest, (opened.st_dev, opened.st_ino), check=check):
                        if survivor != original["raw_digest"]:
                            raise LibraryError("archive_changed", unchecked=[str(part)])
                        if still_the_same(part, original["raw_digest"]):
                            # A failed POSIX rollback may have left both names. Only
                            # assert that no installation exists when the target is absent.
                            try:
                                visible = target.lstat()
                            except FileNotFoundError:
                                try:
                                    identity = verify_copy(part, opened, original["raw_digest"])
                                    check_published(part, identity)
                                    if file_identity(target, follow_symlinks=False) is None:
                                        raise LibraryError("batch_check", path=str(part), part_only=True)
                                except OSError:
                                    pass
                            except OSError:
                                pass
                            else:
                                if os.path.samestat(current, visible):
                                    raise LibraryError("batch_check", path=str(target), unchecked=[str(part)])
                            raise LibraryError("batch_check", path=str(part))

    def restore_film(self, entry_id, over_limit=False, target=None, shown=None):
        """Copy an archived film back in the background under its original name: into MCC's temporary film folder
        ("temporary") or Reclaimer's Films ("reclaimer", never Films/Recent, Reclaimer's own recordings), without a target
        where it is missing. Nothing is overwritten, and a film a place already has (same content) is not copied again.
        Only copies placed this way are recorded as installations, so only they can be removed again."""
        self.read_folders()
        with self.db() as db:
            entry = self.entry(db, entry_id)
            place, original, name = self.film_for(db, entry_id, {"temporary": "mcc", "reclaimer": "reclaimer"}.get(target))
        if place is None:
            return self.state()
        self.check_roots(shown, place)
        limited = False
        if place == "reclaimer":
            root = self.reclaimer_root()
            folder = root / reclaimer.FOLDERS["film"]
        else:
            root = self.mcc_root()
            game = json.loads(entry["metadata"]).get("game", "Halo3")
            folder = self.mcc_folder(root, "temporary", game, FILMS[0])
            limited = game == "Halo3"
        self.require_listing(folder)
        if limited:
            self.check_room(folder, FILMS[1], "film", "temporary", over_limit)
        else:
            self.target_files(folder, Path(name).suffix)
        source, target = self.archive / original["relative_path"], folder / name
        if not source.is_file():
            raise LibraryError("archive_missing")
        destination = "Project Reclaimer" if place == "reclaimer" else "MCC"
        if target.exists():
            raise LibraryError("target_exists", destination=destination)
        archive = self.archive

        def work(transfer):
            transfer.begin(target.name)
            folder.mkdir(parents=True, exist_ok=True)
            def capacity(*, installed=False):
                if limited:
                    self.check_room(folder, FILMS[1], "film", "temporary", over_limit, installed=installed)
                else:
                    self.target_files(folder, target.suffix)

            try:
                with self.installation_copy(archive, original, target, transfer.progress) as (part, opened):
                    def publish(held):
                        try:
                            return publish_new(part, target, opened, original["raw_digest"], check=capacity, held=held,
                                               rollback_check=require_source(source, original["raw_digest"], held,
                                                                             removing=(opened.st_dev, opened.st_ino)),
                                               after_publish=lambda: capacity(installed=True))
                        except FileExistsError:
                            raise LibraryError("target_exists", destination=destination) from None

                    self.commit_installation(archive, target, original, entry_id, "", root, publish,
                                             lambda: capacity(installed=True))
            except LibraryError as error:
                # Cleanup can still report a retained temporary name after publication.
                if limited and error.code in ("target_full", "batch_rollback", "batch_check"):
                    try:
                        error.values["count"] = len(self.target_files(folder, FILMS[1]))
                    except LibraryError:
                        if error.code == "target_full" and not error.values.get("catalog_error"):
                            raise
                        error.values.pop("count", None)
                    error.values["limit"] = LIMITS["film"]
                raise
            transfer.done(entry_id)

        state = self.state()
        self.start_transfer("restore", 1, source.stat().st_size, work, place)
        state["transfer"] = self.transfer.snapshot()
        return state

    def plan_install_batch(self, entry_ids, target=None, shown=None):
        """Snapshot a selection and its destinations. Capacity counts new copies together per type and folder. shown: what the
        page showed, the folders (check_roots) and in "places" where each entry could go: an import can open MCC for a film."""
        if not isinstance(entry_ids, list) or not entry_ids or not all(isinstance(key, str) for key in entry_ids):
            raise LibraryError("invalid_request")
        self.read_folders()
        root, archive = Path(self.config["mcc_root"]).expanduser().resolve(), self.archive
        reclaimer_root = Path(self.config["reclaimer_root"]).expanduser().resolve()
        target = target or self.profile()
        items, groups, used, moved = [], {}, set(), False
        if shown is not None and not isinstance(shown["places"], dict):
            raise LibraryError("invalid_request")
        skipped = {item["path"] for item in self.scan_result.get("skipped_files", [])}
        with self.db() as db:
            for entry_id in dict.fromkeys(entry_ids):
                item = {"entry_id": entry_id, "name": "", "status": "ready", "reason": "", "values": {},
                        "place": "reclaimer" if target == "reclaimer" else "mcc"}
                items.append(item)
                try:
                    entry = self.entry(db, entry_id)
                    meta = json.loads(entry["metadata"])
                    kind, game = meta.get("kind", "map"), meta.get("game", "Halo3")
                    item["name"] = entry["display_name"] or meta.get("name") or ""
                    # Reclaimer's own files (JSON, .film) go back into its folder, whatever MCC target was chosen.
                    if kind == "film":
                        seen = db.execute("SELECT * FROM sources WHERE entry_id = ?", (entry_id,)).fetchall()
                        originals = db.execute("SELECT * FROM originals WHERE entry_id = ?", (entry_id,)).fetchall()
                        place = batch_place(kind, places_of(meta, originals, seen), target)
                    else:
                        place = "reclaimer" if self.original_for(db, entry_id, "mcc") is None else "mcc"
                    item["place"] = place
                    used.add(place)
                    if shown is not None and batch_place(kind, shown["places"].get(entry_id, []), target) != place:
                        moved = True
                    if kind != "film" and place == "mcc" and target == "reclaimer":
                        raise LibraryError("mcc_only")
                    destination = "reclaimer" if place == "reclaimer" else "temporary" if kind == "film" else target
                    if destination == "reclaimer":
                        if not reclaimer_root.is_dir():
                            raise LibraryError("reclaimer_missing")
                        folder = reclaimer_root / reclaimer.FOLDERS[kind]
                        suffix = ".film" if kind == "film" else ".json"  # playlists keep their name, see below
                    else:
                        self.mcc_root()
                        if destination != "temporary" and destination not in self.scan_result["profiles"]:
                            self.require_listing(root / "LocalFiles")
                            raise LibraryError("select_profile")
                        subfolder, suffix = FILMS if kind == "film" else KINDS[kind]
                        folder = self.mcc_folder(root, destination, game, subfolder)
                    self.require_listing(folder)
                    if any(source["metadata"]["digest"] == entry["digest"] and
                           (source["source_kind"] == "reclaimer" if destination == "reclaimer" else
                            source["source_kind"] == "temporary" if destination == "temporary" else
                            source["source_kind"] == "local" and source["profile"] == destination)
                           for source in self.sources.values()):
                        item["status"] = "present"
                        continue
                    row = self.original_for(db, entry_id, None if kind == "film" else place)
                    if not row or not (archive / row["relative_path"]).is_file():
                        raise LibraryError("archive_missing")
                    original = dict(row)
                    if kind == "film":
                        original["filename"] = self.film_for(db, entry_id, place)[2]
                    if kind == "film" and (Path(original["filename"]).name != original["filename"] or not original["filename"]):
                        raise LibraryError("invalid_request")
                    item.update(kind=kind, game=game, folder=folder, original=original, destination=destination, suffix=suffix,
                                root=reclaimer_root if destination == "reclaimer" else root, limited=destination != "reclaimer" and game == "Halo3",
                                size=(archive / original["relative_path"]).stat().st_size)
                    if not item["limited"]:
                        continue  # Reclaimer has no known limit, and the other games' limits are not measured
                    if str(folder) not in groups:
                        files = self.target_files(folder, suffix)
                        groups[str(folder)] = {"folder": destination, "kind": kind, "game": game, "limit": LIMITS[kind],
                            "count": len(files), "needed": 0, "empty": len(files & skipped)}
                    groups[str(folder)]["needed"] += 1
                except (LibraryError, OSError) as error:
                    item.update(status="rejected", reason=getattr(error, "code", "file_access"), values=getattr(error, "values", {}))
        self.check_roots(shown, *used)
        if moved:
            raise LibraryError("install_changed")
        return {"archive": archive, "root": root, "items": items, "groups": groups, "skipped": skipped,
                "full": [group for group in groups.values() if group["count"] + group["needed"] > group["limit"]]}

    def preview_install_batch(self, entry_ids, target=None, shown=None):
        plan = self.plan_install_batch(entry_ids, target, shown)
        return {"full": plan["full"], "count": len(plan["items"])}

    @staticmethod
    def base_maps(files):
        """Count the 304-byte placeholders in the folder as it stands at refusal."""
        count = 0
        for name in files:
            try:
                path = Path(name)
                if path.stat().st_size == 304:
                    with path.open("rb") as stream:
                        count += int(parse_variant(stream.read(305))["placeholder"])
            except OSError:
                continue
        return count

    def install_batch(self, entry_ids, target=None, over_limit=(), shown=None):
        """One background job, bound to its starting library and MCC root, with an outcome for every selected entry.
        over_limit: the full folders the user confirmed, as the preview named them. Another one that fills up meanwhile takes
        nothing beyond its limit: who agreed to a 51st map variant did not agree to a 13th film."""
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        if not isinstance(over_limit, (list, tuple)):
            raise LibraryError("invalid_request")
        confirmed = set()
        for group in over_limit:
            if (not isinstance(group, dict) or
                    not all(isinstance(group.get(key), str) and group[key].strip() for key in ("game", "folder", "kind")) or
                    group["kind"] not in GAMES.get(group["game"], ())):
                raise LibraryError("invalid_request")
            if self.config["allow_over_limit"]:
                confirmed.add((group["game"], group["folder"], group["kind"]))
        plan = self.plan_install_batch(entry_ids, target, shown)
        archive, root, items = plan["archive"], plan["root"], plan["items"]

        def work(transfer):
            remaining = Counter(str(item["folder"]) for item in items if item["status"] == "ready")
            refused = {}
            for item in items:
                entry_id, name = item["entry_id"], item["name"]
                if item["status"] != "ready":
                    transfer.outcome(entry_id, name, item["place"], item["status"], item["reason"], item["values"])
                    continue
                folder, original = item["folder"], item["original"]
                group_key = str(folder)
                transfer.begin(name)
                def check_capacity(*, installed=False):
                    # Check again immediately before publishing a copy: MCC may have added files since the preview.
                    if not item["limited"] or (item["game"], item["destination"], item["kind"]) in confirmed:
                        self.target_files(folder, item["suffix"])
                        return
                    if group_key not in refused:
                        files = self.target_files(folder, item["suffix"])
                        needed = 0 if installed else remaining[group_key]
                        if len(files) + needed > LIMITS[item["kind"]]:
                            refused[group_key] = {**plan["groups"][group_key], "count": len(files),
                                                  "needed": remaining[group_key],
                                                  "empty": self.base_maps(files) if item["kind"] == "map" else 0}
                    if group_key in refused:
                        raise LibraryError("target_full", **refused[group_key])
                try:
                    check_capacity()
                    folder.mkdir(parents=True, exist_ok=True)
                    if item["kind"] in ("film", "playlist"):
                        target_path = folder / Path(original["filename"]).name
                    elif item["destination"] == "temporary":
                        stamp = int(time.time())
                        while (folder / f"asq00000000{stamp:08X}{item['suffix']}").exists():
                            stamp += 1
                        target_path = folder / f"asq00000000{stamp:08X}{item['suffix']}"
                    else:
                        target_path = folder / (str(uuid.uuid4()) + item["suffix"])
                    if target_path.exists():
                        raise LibraryError("target_exists")
                    with self.installation_copy(archive, original, target_path, transfer.progress) as (part, opened):
                        def publish(held):
                            return publish_new(part, target_path, opened, original["raw_digest"], check=check_capacity, held=held,
                                               rollback_check=require_source(archive / original["relative_path"], original["raw_digest"],
                                                                             held, removing=(opened.st_dev, opened.st_ino)),
                                               after_publish=lambda: check_capacity(installed=True))

                        profile = "" if item["destination"] in ("temporary", "reclaimer") else item["destination"]
                        self.commit_installation(archive, target_path, original, entry_id, profile, item["root"],
                                                 publish, lambda: check_capacity(installed=True))
                    transfer.outcome(entry_id, name, item["place"], "installed")
                except (LibraryError, OSError, sqlite3.Error) as error:
                    reason = getattr(error, "code", None) or ("target_exists" if isinstance(error, FileExistsError) else "file_access")
                    values = getattr(error, "values", {})
                    if item["limited"] and item["kind"] == "film" and reason in ("target_full", "batch_rollback", "batch_check"):
                        try:
                            values["count"] = len(self.target_files(folder, item["suffix"]))
                            values["limit"] = LIMITS["film"]
                            if group_key in refused:
                                refused[group_key].update(count=values["count"])
                                if reason in ("batch_rollback", "batch_check"):
                                    # This copy has its own outcome. Only the rest of the
                                    # group still needs room after an unconfirmed rollback.
                                    refused[group_key]["needed"] = remaining[group_key] - 1
                        except LibraryError:
                            if values.get("catalog_error") or reason != "target_full":
                                values.pop("count", None)
                            else:
                                reason, values = "file_access", {"path": str(folder)}
                    if reason == "target_exists":
                        values = {"destination": "Project Reclaimer" if item["destination"] == "reclaimer" else "MCC"}
                    status = "unconfirmed" if reason in ("batch_rollback", "batch_check") else "rejected"
                    transfer.outcome(entry_id, name, item["place"], status, reason, values)
                finally:
                    remaining[group_key] -= 1
            # MCC may have filled the last slot and caused every installation to be refused.
            with self.lock:
                if self.archive == archive:
                    try:
                        self.scan()
                    except (OSError, sqlite3.Error, LibraryError) as error:
                        # Keep the completed per-entry results even when rebuilding the view fails.
                        self.scan_warning(error)

        total = sum(item.get("size", 0) for item in items if item["status"] == "ready")
        # A failed catalog read must happen before accepting the job. The accepted ID needs no further database access.
        with self.lock:
            state = self.state()
            self.start_transfer("install_batch", len(items), total, work)
            state["transfer"] = self.transfer.snapshot()
            return state

    def rules(self, entry_id=None, source_id=None):
        """What whfm.rules tells about a Halo 3 game type, from its archived original or, without an entry, from the file in
        MCC. None for everything else, and for a file that is no longer the one the page shows."""
        if entry_id:
            with self.db() as db:
                entry, original = self.entry(db, entry_id), self.original_for(db, entry_id, "mcc")
            metadata, digest = json.loads(entry["metadata"]), entry["digest"]
            path = self.archive / original["relative_path"] if original else None
        else:
            source = self.sources.get(source_id)
            if not source:
                raise LibraryError("source_missing")
            metadata, digest, path = source["metadata"], source["metadata"]["digest"], Path(source["path"])
        if (metadata.get("kind"), metadata.get("game", "Halo3"), metadata.get("metadata_status")) != ("gametype", "Halo3", "read") or path is None:
            return None
        data = path.read_bytes()
        return rules.describe(data) if variant_digest(data, "Halo3") == digest else None

    def unarchived(self, source_ids):
        """The MCC files among these whose content the archive does not hold safely: no entry, or no original that is in the
        archive and unchanged by its hash. The delete confirmation counts them, so that the number never reassures wrongly."""
        holds, result = {}, []
        with self.db() as db:
            for source_id in dict.fromkeys(source_ids):
                source = self.sources.get(source_id)
                if not source:
                    raise LibraryError("source_missing")
                digest = source["metadata"]["digest"]
                if source["metadata"]["kind"] == "film" and not still_the_same(Path(source["path"]), source["metadata"]["raw_digest"]):
                    result.append(source_id)
                    continue
                # The only copy without a trailer is still needed even if a download was archived.
                required = source["metadata"]["raw_digest"] if plain_source(source) else None
                key = digest, required
                if key not in holds:
                    row = db.execute("SELECT id FROM entries WHERE digest = ?", (digest,)).fetchone()
                    holds[key] = bool(row) and self.holds(db, row["id"], None, required)
                if not holds[key]:
                    result.append(source_id)
        return {"unarchived": result}

    def check_confirmed(self, source_ids, unarchived):
        """The user confirmed deleting with these files named as not safe in the archive; when more are by now, it asks again."""
        if not isinstance(unarchived, list) or set(self.unarchived(source_ids)["unarchived"]) - set(unarchived):
            raise LibraryError("confirm_changed")

    def delete_archived_files(self, source_ids):
        """Move those of these MCC files into the recycle bin whose content the library holds; the others stay and are
        counted. Both sides are read again right now: the archived original, and each file in MCC right before it moves, as it
        may have changed since the scan. The page asks no question first, so nothing here relies on what it shows."""
        if self.transfer.snapshot()["running"]:
            raise LibraryError("transfer_running")
        source_ids = list(dict.fromkeys(source_ids))
        stay = set(self.unarchived(source_ids)["unarchived"])
        if any(self.sources[key]["source_kind"] == "reclaimer" for key in source_ids):
            raise LibraryError("mcc_file")
        archived = [key for key in source_ids if key not in stay]
        result = self.delete_mcc_files(archived, leave_changed=True, saved=archived) if archived else {"state": self.scan(), "moved": [], "failed": []}
        changed = [item for item in result["failed"] if item["reason"] == "changed"]
        return {**result, "failed": [item for item in result["failed"] if item not in changed], "stayed": len(stay) + len(changed)}

    def delete_empty_files(self, files):
        """Move untouched base maps (the 304-byte files the last scan listed) into the recycle bin, named by path and by the
        SHA-256 the page showed, so that an old question means no other base map at the same place: only listed ones, unchanged
        since the scan by size, date and content, with a plain path inside the MCC folder, and only if the recycle bin keeps
        them all; all is checked before one moves, and each one's content again right before it does. The answer says which
        moved and which did not, and why."""
        root = Path(self.config["mcc_root"]).expanduser().resolve()
        listed = {item["path"]: item for item in self.scan_result.get("skipped_files", [])}
        checked = []
        for path_string, shown in {file["path"]: file["sha256"] for file in files}.items():
            item = listed.get(path_string)
            if item is None:
                raise LibraryError("source_missing")
            if item["sha256"] != shown:
                raise LibraryError("file_changed")
            path = Path(path_string)
            try:
                if not path.exists():
                    raise LibraryError("file_changed")
                if not own_mcc_file(path, root):
                    raise LibraryError("mcc_file")
                if file_date(path) != item.get("file_date") or path.stat().st_size != item.get("size") or digest_file(path) != item["sha256"]:
                    raise LibraryError("file_changed")
            except OSError as error:
                raise LibraryError("file_access", path=path_string) from error
            checked.append(path)
        check_trash(checked)
        moved, failed = [], []
        for path in checked:
            try:
                if not (own_mcc_file(path, root) and still_the_same(path, listed[str(path)]["sha256"])):
                    failed.append({"path": str(path), "reason": "changed", "code": None})
                    continue
                move_to_trash(path)
            except OSError as error:
                failed.append({"path": str(path), "reason": "in_use" if error.errno == 32 else "error", "code": error.errno})
                continue
            moved.append(str(path))
        return self.deletion_result(moved, failed)

    def deletion_result(self, moved, failed):
        return {**self.after_deletion(moved), "moved": moved, "failed": failed}

    def delete_mcc_files(self, source_ids, leave_changed=False, saved=()):
        """Move MCC files into the recycle bin, archived or not. Only files the last scan found, unchanged since then, with
        a plain path inside the MCC folder, and only if the recycle bin keeps them all; all is checked before one moves.
        Right before each one moves its content is read again: MCC may be writing it while the others go, and size and date
        alone do not tell. A file that does not move (changed, or open in another program) does not stop the others; the answer
        says which moved and which did not, and why. leave_changed: also a file that changed before leaves the others alone.
        saved: those the user knows to be safe in the library; its original is read again right before, too."""
        root = Path(self.config["mcc_root"]).expanduser().resolve()
        reclaimer_root = Path(self.config["reclaimer_root"]).expanduser().resolve()
        paths, moved, failed = {}, [], []

        def own_file(source, path):
            return reclaimer.own_file(path, reclaimer_root) if source["source_kind"] == "reclaimer" else own_mcc_file(path, root)

        def changed(key):
            failed.append({"id": key, "reason": "changed", "code": None})
        for key in dict.fromkeys(source_ids):
            source = self.sources.get(key)
            if not source:
                raise LibraryError("source_missing")
            path = Path(source["path"])
            if leave_changed and not path.exists():
                changed(key)
                continue
            if not own_file(source, path):
                raise LibraryError("mcc_file")
            if file_date(path) != source["file_date"] or path.stat().st_size != source["metadata"].get("size"):
                if not leave_changed:
                    raise LibraryError("file_changed")
                changed(key)
                continue
            paths[key] = path
        check_trash(list(paths.values()))
        for key, path in paths.items():
            try:
                if key in saved and self.unarchived([key])["unarchived"]:
                    changed(key)
                    continue
                if not (own_file(self.sources[key], path) and still_the_same(path, self.sources[key]["metadata"]["raw_digest"])):
                    changed(key)
                    continue
                move_to_trash(path)
            except sqlite3.Error:
                failed.append({"id": key, "reason": "database", "code": None})
                continue
            except OSError as error:
                failed.append({"id": key, "reason": "in_use" if error.errno == 32 else "error", "code": error.errno})
                continue
            moved.append(key)
        try:
            with self.db() as db:
                db.executemany("DELETE FROM installations WHERE path = ?", [(str(paths[key]),) for key in moved])
        except sqlite3.Error:
            pass  # the files are gone either way; a row without its file is not shown
        return self.deletion_result(moved, failed)

    def add_screenshot(self, entry_id, filename, data):
        """A screenshot in PNG, JPEG (also MPO), WebP, GIF, AVIF, BMP or TIFF becomes WebP versions; with "keep originals"
        the received file stays next to them, unchanged (with its EXIF data), and goes with the screenshot. The server runs
        the three steps itself, converting without the library lock (a 48 MP photo takes seconds)."""
        large_size = self.screenshot_upload(entry_id)
        return self.store_screenshot(entry_id, filename, data, self.convert_screenshot(data, large_size), large_size)

    def switches_archive(self, value):
        """Whether saving this library folder would open another library (the settings send it with every save)."""
        try:
            return clean_path(value) != str(self.archive)
        except (OSError, ValueError, RuntimeError):
            return True

    def screenshot_upload(self, entry_id, archived_at=None):
        """Step one, under the library lock: the entry exists; the large-view size the conversion uses."""
        with self.db() as db:
            entry = self.entry(db, entry_id)
            if archived_at is not None and entry["archived_at"] != archived_at:
                raise LibraryError("entry_missing")
        return self.config["large_size"]

    @staticmethod
    def convert_screenshot(data, large_size):
        """Step two, without the lock: decoding, sRGB and WebP in memory only; no file is written."""
        try:
            return original_facts(data), make_variants(data, large_size)
        except ImageError as error:
            raise LibraryError("invalid_image") from error

    def store_screenshot(self, entry_id, filename, data, converted, large_size, archived_at=None):
        """Step three, under the lock again: the entry must still exist (deleted meanwhile: nothing is written), a large
        view size changed meanwhile converts once more, as making the screenshots again would. If storing fails, the
        files of this screenshot are removed, so that nothing half stored stays behind."""
        facts, variants = converted
        if large_size != self.config["large_size"]:
            facts, variants = self.convert_screenshot(data, self.config["large_size"])
        shot_id = uuid.uuid4().hex
        try:
            with self.db() as db:
                entry = self.entry(db, entry_id)
                if archived_at is not None and entry["archived_at"] != archived_at:
                    raise LibraryError("entry_missing")
                paths = self.store_variants(db, entry_id, shot_id, variants)
                if self.config["keep_originals"]:
                    relative = Path("images") / entry_id / f"{shot_id}-original.{facts['extension']}"
                    (self.archive / relative).write_bytes(data)
                    db.execute("INSERT OR REPLACE INTO screenshot_variants VALUES (?, ?, ?, ?, ?)",
                               (shot_id, "original", relative.as_posix(), facts["width"], facts["height"]))
                # The large view and the card file also fill the 0.2 columns, so an older version still shows them.
                db.execute("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)",
                           (shot_id, entry_id, paths["gr"], paths["480"], Path(filename).name, now()))
        except BaseException:
            for path in (self.archive / "images" / entry_id).glob(f"{shot_id}-*"):
                try:
                    path.unlink()
                except OSError:
                    pass
            raise
        return self.state()

    def index_thumbnails(self):
        """Index both the stored thumbnail and the representation used in ZIPs, after any entry merge."""
        from . import sharing
        with self.db() as db:
            missing = db.execute("""SELECT s.id, s.thumbnail_path, v.shot_id IS NOT NULL AS generated
                FROM screenshots s LEFT JOIN screenshot_variants v ON v.shot_id=s.id AND v.name='480'
                LEFT JOIN screenshot_thumbnails t ON t.shot_id=s.id AND s.thumbnail_path=t.path
                WHERE t.shot_id IS NULL OR NOT EXISTS
                    (SELECT 1 FROM screenshot_previews p WHERE p.shot_id=s.id)""").fetchall()
            indexed = []
            previews = []
            for shot_id, relative, generated in missing:
                path = self.archive / relative
                try:
                    if not path.is_relative_to(self.archive / "images"):
                        continue
                    data = sharing.read_file(self.archive, relative, 64 * 1024 * 1024)
                    preview = sharing.thumbnail(data, generated)
                    prior = db.execute("""SELECT digest FROM screenshot_thumbnails WHERE shot_id=? AND path=?
                        UNION SELECT digest FROM screenshot_files WHERE shot_id=? AND path=?""", (shot_id, relative) * 2).fetchall()
                    if any(row[0] != sharing.digest(data) for row in prior):
                        continue
                    indexed.append((shot_id, relative, sharing.digest(data)))
                    previews.append((shot_id, sharing.digest(preview)))
                except (OSError, ImageError):
                    continue
            if indexed:
                db.executemany("INSERT OR REPLACE INTO screenshot_thumbnails VALUES (?, ?, ?)", indexed)
                db.executemany("INSERT OR IGNORE INTO screenshot_previews VALUES (?, ?)", previews)

    def store_variants(self, db, entry_id, shot_id, variants, file_id=None, *, rollback=None):
        """Write a screenshot's versions and note them. The database's write lock is taken before the first file: a second
        WHFM on the same library clears files that nothing names, and it holds the same lock while it looks for them."""
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        folder = Path("images") / entry_id
        (self.archive / folder).mkdir(parents=True, exist_ok=True)
        paths = {}
        for name, variant in variants.items():
            if "share" in variant:
                paths[name] = paths[variant["share"]]
            else:
                relative = folder / f"{file_id or shot_id}-{name}.webp"
                target = self.archive / relative
                if rollback is None:
                    target.write_bytes(variant["data"])
                else:
                    self.write_migration_file(target, variant["data"], rollback)
                paths[name] = relative.as_posix()
            db.execute("INSERT OR REPLACE INTO screenshot_variants VALUES (?, ?, ?, ?, ?)",
                       (shot_id, name, paths[name], variant["width"], variant["height"]))
            if "data" in variant:
                db.execute("INSERT OR REPLACE INTO screenshot_files VALUES (?, ?, ?)",
                           (shot_id, paths[name], hashlib.sha256(variant["data"]).hexdigest()))
        thumbnail = variants["480"]
        data = variants[thumbnail.get("share", "480")]["data"]
        from . import sharing
        exported = sharing.thumbnail(data, generated=True)
        db.execute("INSERT OR IGNORE INTO screenshot_previews VALUES (?, ?)", (shot_id, sharing.digest(exported)))
        db.execute("INSERT OR REPLACE INTO screenshot_thumbnails VALUES (?, ?, ?)",
                   (shot_id, paths["480"], hashlib.sha256(data).hexdigest()))
        return paths

    @staticmethod
    def write_migration_file(target, data, rollback):
        from .importing import move_new
        digest = hashlib.sha256(data).hexdigest()
        if target.resolve() != target:
            raise FileExistsError(str(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f"{uuid.uuid4().hex}.whfm-part")
        # A partial write must not block a later migration or look like a complete backup.
        with ExitStack() as cleanup:
            with part.open("xb") as stream:
                cleanup.callback(part.unlink, missing_ok=True)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if digest_file(part) != digest or target.resolve() != target:
                raise OSError(str(target))
            move_new(part, target)
            rollback.callback(take_back, target, digest)
        return digest

    def migrate_screenshot(self, row, retained):
        folder = self.archive / "images" / row["entry_id"]
        if folder.parent != self.archive / "images" or folder.resolve() != folder:
            raise OSError(str(folder))
        source = self.archive / row["relative_path"]
        old_files = {}
        for relative in dict.fromkeys((row["relative_path"], row["thumbnail_path"])):
            path = self.archive / relative
            if path.parent != folder or path.resolve() != path:
                raise OSError(str(path))
            if path == source or path.exists():
                old_files[relative] = path.read_bytes()
        variants = make_variants(old_files[row["relative_path"]])
        # New files follow WHFM's lowercase naming scheme. Keep the original catalog ID.
        file_id = os.path.normcase(row["id"]) if re.fullmatch("[0-9A-Fa-f]{32}", row["id"]) else row["id"]
        targets = [folder / f"{file_id}-{name}.webp" for name, variant in variants.items() if "data" in variant]
        if any(path.parent != folder for path in targets):
            raise OSError(str(source))
        backups = {relative: self.archive / "legacy-images" / relative for relative in old_files}
        for target in [*targets, *backups.values()]:
            if target.resolve() != target or target.exists() or target.is_symlink():
                if target in targets:
                    with self.db() as db:
                        db.execute("INSERT OR IGNORE INTO protected_images VALUES (?)",
                                   (target.relative_to(self.archive).as_posix(),))
                raise FileExistsError(str(target))
        # Keep the originals in place until the backup copies and the new catalog rows are durable.
        with ExitStack() as rollback:
            def report_leftovers():
                for path in [*targets, *backups.values()]:
                    try:
                        path.lstat()
                    except FileNotFoundError:
                        continue
                    except OSError:
                        pass
                    retained.append(str(path))

            rollback.callback(report_leftovers)
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT * FROM screenshots WHERE id=?", (row["id"],)).fetchone() != row:
                    raise OSError(str(source))
                for relative, target in backups.items():
                    digest = self.write_migration_file(target, old_files[relative], rollback)
                    db.execute("INSERT OR REPLACE INTO legacy_images VALUES (?, ?, ?, ?)",
                               (relative, row["id"], digest, now()))
                paths = self.store_variants(db, row["entry_id"], row["id"], variants, file_id=file_id, rollback=rollback)
                for target in targets:
                    db.execute("DELETE FROM protected_images WHERE relative_path=?",
                               (target.relative_to(self.archive).as_posix(),))
                    if file_id != row["id"]:
                        former = target.with_name(row["id"] + target.name[len(file_id):])
                        db.execute("DELETE FROM protected_images WHERE relative_path=?", (former.relative_to(self.archive).as_posix(),))
                for name, variant in variants.items():
                    data = variants[variant.get("share", name)]["data"]
                    db.execute("INSERT OR REPLACE INTO migrated_views VALUES (?, ?, ?, ?, ?)",
                               (row["id"], name, variant["width"], variant["height"], hashlib.sha256(data).hexdigest()))
                db.execute("UPDATE screenshots SET relative_path = ?, thumbnail_path = ? WHERE id = ?",
                           (paths["gr"], paths["480"], row["id"]))
            rollback.pop_all()
        for relative, target in backups.items():
            path = self.archive / relative
            try:
                digest = hashlib.sha256(old_files[relative]).hexdigest()
                if path.resolve() == path and target.resolve() == target and digest_file(target) == digest:
                    take_back(path, digest)
                path.lstat()
            except FileNotFoundError:
                if not path.exists():
                    continue
            except OSError:
                pass  # A file in use can stay beside the verified copy.
            retained.append(str(path))

    def migrate_images(self):
        """Create display variants for screenshots stored before 0.3.0.

        Shot IDs and entry links stay. Replaced files move to legacy-images/ in the library
        folder instead of being deleted, so the step can be checked and undone; each moved file
        is recorded with its hash for cleanup_legacy_images().
        """
        report = {"converted": 0, "already": 0, "failed": []}
        retained = []
        with self.db() as db:
            self.protect_legacy_targets(db)
            rows = db.execute("SELECT * FROM screenshots ORDER BY added_at").fetchall()
            done = {row["shot_id"] for row in db.execute("SELECT shot_id FROM screenshot_variants WHERE name='gr'")}
        for row in rows:
            if row["id"] in done:
                report["already"] += 1
                continue
            try:
                self.migrate_screenshot(row, retained)
            except (OSError, ImageError, sqlite3.Error) as error:
                report["failed"].append(getattr(error, "filename", None) or (str(error) if isinstance(error, FileExistsError) else row["relative_path"]))
                continue
            report["converted"] += 1
        if retained:
            report["retained"] = sorted(set(retained))
        return report

    def complete_display_files(self, db, shot):
        from .images import decode
        from .sharing import read_file
        # A ZIP may replace all three rows with one small preview. Only the original migration
        # can attest to the intended sizes and contents, even when the roles share one file.
        rows = db.execute("""SELECT v.relative_path, m.name, m.width, m.height, m.digest
            FROM migrated_views m JOIN screenshot_variants v ON m.shot_id=v.shot_id AND m.name=v.name
                AND m.width=v.width AND m.height=v.height
            WHERE m.shot_id=? AND m.name IN ('gr', '960', '480')""", (shot["id"],)).fetchall()
        versions = {row["name"]:row["relative_path"] for row in rows}
        if (len(versions) != 3 or versions["gr"] != shot["relative_path"]
                or versions["480"] != shot["thumbnail_path"]):
            return False
        sizes = {}
        for row in rows:
            relative = row["relative_path"]
            path = self.archive / relative
            try:
                if path.parent != self.archive / "images" / shot["entry_id"] or path.resolve() != path:
                    return False
                if relative not in sizes:
                    data = read_file(self.archive, relative, 64 * 1024 * 1024)
                    sizes[relative] = (*decode(data).size, hashlib.sha256(data).hexdigest())
                if sizes[relative] != (row["width"], row["height"], row["digest"]):
                    return False
            except (ImageError, OSError, RuntimeError):
                return False
        return True

    def cleanup_legacy_images(self):
        """Delete files that --migrate-images moved, once their replacement is complete.

        A recorded file is deleted only if it is unchanged (same SHA-256) and its screenshot
        either has all display versions on disk or was removed by the user. Anything else in
        legacy-images, including files WHFM did not move there, stays.
        """
        report = {"deleted": 0, "kept": []}
        legacy = self.archive / "legacy-images"
        with self.db() as db:
            rows = db.execute("SELECT * FROM legacy_images ORDER BY relative_path").fetchall()
        for row in rows:
            path = legacy / row["relative_path"]
            try:
                with self.db() as db:
                    if not path.is_relative_to(legacy) or path.resolve() != path:
                        report["kept"].append((row["relative_path"], "not_moved_by_whfm"))
                        continue
                    if not path.is_file():
                        db.execute("DELETE FROM legacy_images WHERE relative_path = ?", (row["relative_path"],))
                        continue
                    shot = db.execute("SELECT * FROM screenshots WHERE id = ?", (row["shot_id"],)).fetchone()
                    if shot and not self.complete_display_files(db, shot):
                        report["kept"].append((row["relative_path"], "replacement_incomplete"))
                    elif hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                        report["kept"].append((row["relative_path"], "changed_since_move"))
                    else:
                        path.unlink()
                        db.execute("DELETE FROM legacy_images WHERE relative_path = ?", (row["relative_path"],))
                        report["deleted"] += 1
            except (OSError, RuntimeError):
                report["kept"].append((row["relative_path"], "file_access"))
        if legacy.is_dir():
            with self.db() as db:
                recorded = {row["relative_path"] for row in db.execute("SELECT relative_path FROM legacy_images")}
            for path in sorted(item for item in legacy.rglob("*") if item.is_file()):
                relative = path.relative_to(legacy).as_posix()
                if relative not in recorded:
                    report["kept"].append((relative, "not_moved_by_whfm"))
            for folder in sorted((item for item in legacy.rglob("*") if item.is_dir()), key=lambda item: len(item.parts), reverse=True):
                if not any(folder.iterdir()):
                    folder.rmdir()
            if not any(legacy.iterdir()):
                legacy.rmdir()
        return report

    def order_screenshots(self, entry_id, shot_ids):
        """A new order for an entry's screenshots, given as all their IDs; the first is the title picture on the card."""
        with self.db() as db:
            self.entry(db, entry_id)
            current = [row["id"] for row in db.execute("SELECT id FROM screenshots WHERE entry_id = ?", (entry_id,))]
            if not isinstance(shot_ids, list) or sorted(current) != sorted(map(str, shot_ids)):
                raise LibraryError("shot_order")
            db.executemany("INSERT OR REPLACE INTO screenshot_order VALUES (?, ?)", [(shot_id, index) for index, shot_id in enumerate(shot_ids)])
        return self.state()

    def screenshots_to_rebuild(self, db):
        """Screenshots with a kept original whose large view differs from the size set now, as two lists: those that can be
        made again, and those whose original file is gone or could not be read."""
        rows = db.execute("SELECT o.shot_id, o.relative_path, o.width, o.height, g.width AS gr_width, g.height AS gr_height "
                          "FROM screenshot_variants o JOIN screenshot_variants g ON g.shot_id = o.shot_id AND g.name = 'gr' "
                          "WHERE o.name = 'original'").fetchall()
        size = self.config["large_size"]
        differing = [row for row in rows if target_size((row["width"], row["height"]), size, "long", size) != (row["gr_width"], row["gr_height"])]
        ready = [row["shot_id"] for row in differing
                 if row["shot_id"] not in self.unreadable_originals and (self.archive / row["relative_path"]).is_file()]
        made = set(ready)
        return ready, [row["shot_id"] for row in differing if row["shot_id"] not in made]

    def protect_legacy_targets(self, db):
        """A pre-existing migration target has no owner. Remember it even if the old entry is deleted later."""
        for shot, entry in db.execute("""SELECT id, entry_id FROM screenshots s WHERE NOT EXISTS
                (SELECT 1 FROM screenshot_variants v WHERE v.shot_id=s.id AND v.name='gr')"""):
            if not ENTRY_ID.fullmatch(entry) or not re.fullmatch("[0-9a-fA-F]{32}", shot):
                continue
            for name in ("gr", "960", "480"):
                relative = f"images/{entry}/{shot}-{name}.webp"
                path = self.archive / relative
                try:
                    if path.resolve() == path and not path.is_file():
                        continue
                except (OSError, RuntimeError):
                    pass
                db.execute("INSERT OR IGNORE INTO protected_images VALUES (?)", (relative,))

    def cleanup_image_files(self, entry_ids=None, *, pending=None):
        """Retry removing unreferenced WHFM image files, including incomplete preparations and old locked versions.

        Only WHFM filenames directly inside an entry's own image folder; no recursion or junction traversal.
        Foreign files stay; when deleting an entry their remaining folder is reported in kept.
        With entry_ids, only those entries are considered (also after their database rows were deleted).
        """
        images = self.archive / "images"
        same_path = lambda path: os.path.normcase(str(path.resolve())) == os.path.normcase(str(path))
        if not images.is_dir() or not same_path(images):
            return []
        with self.db() as db:
            try:
                db.execute("BEGIN IMMEDIATE")  # nobody stores a picture between reading the names and clearing the files
            except sqlite3.OperationalError:
                return []  # another WHFM is storing something for seconds; cleared the next time
            self.protect_legacy_targets(db)
            protected = self.protected_image_paths(db, pending)
            if protected is None:
                return []
            referenced = {os.path.normcase(os.path.abspath(self.archive / row[0])) for row in db.execute(
                "SELECT relative_path FROM screenshot_variants UNION SELECT relative_path FROM screenshots "
                "UNION SELECT thumbnail_path FROM screenshots")}
            folders = ([images / entry_id for entry_id in entry_ids if isinstance(entry_id, str) and ENTRY_ID.fullmatch(entry_id)]
                       if entry_ids is not None else list(images.iterdir()))
            kept = []
            for folder in folders:
                if not ENTRY_ID.fullmatch(folder.name) or not folder.is_dir() or not same_path(folder):
                    continue
                try:
                    for path in folder.iterdir():
                        if (path in protected or os.path.normcase(str(path)) in referenced or not IMAGE_FILE.fullmatch(path.name)
                                or not (path.is_file() or path.is_symlink())):
                            continue
                        try:
                            path.unlink()
                        except OSError:
                            kept.append(str(path))  # retry on the next rebuild or entry deletion
                    if not any(folder.iterdir()):
                        folder.rmdir()
                    elif entry_ids is not None:
                        kept.append(str(folder))
                except OSError:
                    kept.append(str(folder))
        return kept

    def start_rebuild(self):
        """Makes the WebP versions again from kept originals, for the large view size set now, in the background (whfm.rebuild).
        What no version and no folder uses any more is cleared first, while nothing of a run is being written."""
        if not self.rebuild.snapshot()["running"]:
            from .importing import pending_repairs
            with self.db() as db:
                pending = pending_repairs(self.archive, db, (), self.import_stages)
            if not pending.unresolved:
                self.cleanup_covers(find_orphans=True, pending=pending)
                self.cleanup_image_files(pending=pending)
            archive, size = self.archive, self.config["large_size"]
            with self.db() as db:
                ready = self.screenshots_to_rebuild(db)[0]
            self.rebuild.start(str(archive), ready, lambda shot_id: self.rebuild_screenshot(archive, size, shot_id), lambda: self.without_original(archive))
        return self.state()

    def cancel_rebuild(self):
        self.rebuild.cancel()
        return self.state()

    def rebuild_screenshot(self, archive, size, shot_id):
        """One screenshot of a run, for the answers see Rebuild.start. Making the pictures takes seconds and needs no lock;
        they are stored under the lock and only when everything is still as it was. Fresh file names keep the old versions
        intact until the database is committed, whatever happens in between; only then the old files go."""
        def current():
            """The screenshot's entry and files, or the answer that ends this one."""
            if self.archive != archive or self.config["large_size"] != size:
                return "changed", None
            with self.db() as db:
                shot = db.execute("SELECT entry_id FROM screenshots WHERE id = ?", (shot_id,)).fetchone()
                rows = {row["name"]: row["relative_path"] for row in db.execute("SELECT name, relative_path FROM screenshot_variants WHERE shot_id = ?", (shot_id,))}
            return (shot["entry_id"], rows) if shot and "original" in rows else ("skipped", None)
        with self.lock:
            entry_id, rows = current()
        if rows is None:
            return entry_id
        try:
            variants = make_variants((archive / rows["original"]).read_bytes(), size)
        except Exception:  # whatever a broken file does to a reader, it never stops the others
            with self.lock:
                self.unreadable_originals.add(shot_id)  # its screenshot stays as it is and is not offered again
            return "skipped"
        with self.lock:
            before = (entry_id, rows)
            entry_id, rows = current()
            if rows is None:
                return entry_id
            if (entry_id, rows) != before:
                return "skipped"
            file_id = f"{shot_id}-{uuid.uuid4().hex}"
            prepared = [archive / "images" / entry_id / f"{file_id}-{name}.webp" for name, variant in variants.items() if "data" in variant]
            try:
                with self.db() as db:
                    protected = self.protected_image_paths(db)
                    paths = self.store_variants(db, entry_id, shot_id, variants, file_id=file_id)
                    db.execute("UPDATE screenshots SET relative_path = ?, thumbnail_path = ? WHERE id = ?",
                               (paths["gr"], paths["480"], shot_id))
            except Exception:
                # The transaction rolled back. Only our new, unreferenced files may go, including a partial write.
                for path in prepared:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass  # a leftover new file cannot break the old screenshot
                raise
            for relative in {path for name, path in rows.items() if name != "original"} - set(paths.values()):
                if protected is None or archive / relative in protected:
                    continue
                try:
                    (archive / relative).unlink(missing_ok=True)
                except OSError:
                    pass  # a locked old file is retried by cleanup_image_files; other images still finish
        return "made"

    def without_original(self, archive):
        """The screenshots that would need another large view but have no readable original, by entry and file name."""
        with self.lock:
            if self.archive != archive:
                return []
            with self.db() as db:
                missing = set(self.screenshots_to_rebuild(db)[1])
                rows = db.execute("SELECT s.id, s.filename, e.display_name, e.metadata FROM screenshots s JOIN entries e ON e.id = s.entry_id ORDER BY s.added_at, s.rowid").fetchall()
        return [{"entry": row["display_name"] or json.loads(row["metadata"]).get("name") or "", "file": row["filename"]} for row in rows if row["id"] in missing]

    def remove_screenshot(self, entry_id, shot_id):
        with self.db() as db:
            row = db.execute("SELECT * FROM screenshots WHERE id = ? AND entry_id = ?", (shot_id, entry_id)).fetchone()
            if not row:
                raise LibraryError("image_missing")
            self.protect_legacy_targets(db)
            protected = self.protected_image_paths(db)
            files = {row["relative_path"], row["thumbnail_path"]}
            files |= {item["relative_path"] for item in db.execute(
                "SELECT relative_path FROM screenshot_variants WHERE shot_id = ?", (shot_id,))}
            db.execute("DELETE FROM screenshot_variants WHERE shot_id = ?", (shot_id,))
            db.execute("DELETE FROM screenshots WHERE id = ?", (shot_id,))
            db.execute("DELETE FROM screenshot_order WHERE shot_id = ?", (shot_id,))
        # Only now that nothing names them any more the files go; one in use is cleared later (cleanup_image_files).
        for relative in files:
            if protected is None or self.archive / relative in protected:
                continue
            try:
                (self.archive / relative).unlink(missing_ok=True)
            except OSError:
                pass
        return self.state()

    def screenshot_path(self, shot_id, size="gr"):
        with self.db() as db:
            row = db.execute("SELECT * FROM screenshots WHERE id = ?", (shot_id,)).fetchone()
            if not row:
                raise LibraryError("image_missing")
            variant = db.execute("SELECT relative_path FROM screenshot_variants WHERE shot_id = ? AND name = ?",
                                 (shot_id, size)).fetchone()
            if variant:
                return self.archive / variant["relative_path"]
            # Screenshots from 0.2 keep their original file and one browser-made preview.
            return self.archive / row["relative_path" if size == "gr" else "thumbnail_path"]
