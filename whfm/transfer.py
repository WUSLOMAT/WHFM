"""One background file copy at a time (films can be over 100 MB), with progress in bytes."""

from contextlib import ExitStack
from datetime import datetime, timezone
from copy import deepcopy
import errno
import hashlib
import os
from stat import S_ISREG
import threading
import uuid

CHUNK = 1024 * 1024


def digest_file(path, check=None):
    """SHA-256 of a file, read in chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            if check:
                check()
            chunk = stream.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def keeps_file_ids(path):
    """Whether a file keeps its ID under a new name. NTFS and ReFS open files by ID. FAT and exFAT make it from the folder and
    the place in it, so that the same file has another one after a rename. Windows says which kind a volume is."""
    if os.name != "nt":
        return True
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    volume, flags = ctypes.create_unicode_buffer(32768), wintypes.DWORD()
    return not (kernel.GetVolumePathNameW(wintypes.LPCWSTR(str(path)), volume, len(volume))
                and kernel.GetVolumeInformationW(volume, None, 0, None, None, ctypes.byref(flags), None, 0)
                and not flags.value & 0x01000000)  # FILE_SUPPORTS_OPEN_BY_FILE_ID; unknown counts as NTFS, the strict way


def same_after_rename(path, now, before, fields=2):
    """Whether these are the first fields of one file_identity before and after WHFM renamed the file to path. Where the ID
    changes with the name, device, size and date have to do. The caller compares the content as well."""
    now, before = tuple(now[:fields]), tuple(before[:fields])
    return now == before or (now[0], now[2:]) == (before[0], before[2:]) and not keeps_file_ids(path)


def same_number(path, now, before):
    """As same_after_rename, for the bare file number that a journal keeps."""
    return now == before or not keeps_file_ids(path)


def renamed(target, opened):
    """What identifies a file after WHFM renamed it through a handle that is still open: nobody else can write, replace or
    remove it until then, so the name belongs to it. Only a volume with changing IDs needs the new one."""
    if keeps_file_ids(target):
        return opened
    try:
        return target.lstat()
    except OSError as error:
        raise UnconfirmedCopy(errno.EIO, "check destination", str(target)) from error


def file_identity(path, *, follow_symlinks=True):
    try:
        info = path.stat() if follow_symlinks else path.lstat()
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns
    except FileNotFoundError:
        return None


def remove_damaged_film(path, identity, damaged, replacement, expected, *, check=None):
    """After commit, remove only the exact damaged copy we checked under the other suffix."""
    if (identity is None or damaged == expected or path.parent != replacement.parent or
            {path.suffix.lower(), replacement.suffix.lower()} != {".mov", ".film"} or
            path.stem != expected or replacement.stem != expected):
        return False
    new = file_identity(replacement)
    if not new or path.resolve() != path or replacement.resolve() != replacement or file_identity(path) != identity:
        return False

    def still_good():
        check_published(replacement, new)
        if digest_file(replacement) != expected or (check and not check()):
            return False
        check_published(replacement, new)
        return replacement.resolve() == replacement and file_identity(path, follow_symlinks=False) == identity

    return take_back(path, damaged, identity, check=still_good)


def files_of(folder, suffix):
    """The paths of the files with this extension directly in a folder, as MCC counts them. A missing folder holds none. One
    that cannot be listed is an error: Path.glob calls it empty, and an installation would go beyond the limit."""
    try:
        with os.scandir(folder) as listing:
            return {item.path for item in listing if item.name.lower().endswith(suffix) and item.is_file()}
    except FileNotFoundError:
        return set()


def copy_file(source, target, progress=None, opened=None):
    """Copy to a new file, optionally reporting its identity before writing. Return the SHA-256."""
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("xb") as writer:
        if opened:
            opened(os.fstat(writer.fileno()))
        written, chunk = 0, None
        try:
            while chunk := reader.read(CHUNK):
                writer.write(chunk)
                digest.update(chunk)
                written += len(chunk)
                if progress:
                    progress(len(chunk))
            writer.flush()
            os.fsync(writer.fileno())
        except OSError as error:
            # Even a failed write may have put part of this block on disk. A caller
            # can safely clean up only bytes known to have come from this source.
            if opened:
                size = os.fstat(writer.fileno()).st_size
                if size == written:
                    error.partial_digest = digest.hexdigest()
                elif written < size <= written + len(chunk or b""):
                    digest.update(chunk[:size - written])
                    error.partial_digest = digest.hexdigest()
            raise
    return digest.hexdigest()


class PartExistsError(FileExistsError):
    """The temporary name is in use, independently of the final destination."""


class UnconfirmedCopy(OSError):
    """Publication took place, but the final file could not be verified or removed."""


def _win_file(path, *, change_name):
    """Deny writers and deleters until the checked handle is closed. Do not follow a reparse point."""
    import ctypes
    from ctypes import wintypes
    import msvcrt

    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    access = 0x80000000 | (0x10000 if change_name else 0)  # GENERIC_READ, optionally DELETE
    handle = create(str(path), access, 1, None, 3, 0x00200000, None)  # share read, OPEN_EXISTING
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        ctypes.windll.kernel32.CloseHandle(wintypes.HANDLE(handle))
        raise
    return os.fdopen(fd, "rb")


def _win_change(stream, target=None, *, replace=False):
    """Rename or mark for deletion through the same handle used to check the file."""
    import ctypes
    from ctypes import wintypes
    import msvcrt

    set_info = ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle
    set_info.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    set_info.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(stream.fileno())
    if target is None:
        kind, info = 4, wintypes.BOOL(True)  # FileDispositionInfo
    else:
        name = os.path.abspath(target)
        size = len(name.encode("utf-16-le", "surrogatepass"))

        class RenameInfo(ctypes.Structure):
            _fields_ = [("replace", wintypes.DWORD), ("root", wintypes.HANDLE), ("length", wintypes.DWORD),
                        ("name", wintypes.WCHAR * (size // 2 + 1))]

        kind, info = 3, RenameInfo(replace, None, size, name)  # FileRenameInfo
    if not set_info(handle, kind, ctypes.byref(info), ctypes.sizeof(info)):
        raise ctypes.WinError(ctypes.get_last_error())


def _identity(path, facts):
    if not facts.st_ino or not S_ISREG(facts.st_mode) or getattr(facts, "st_reparse_tag", 0):
        raise OSError(errno.EIO, "file identity unavailable", str(path))
    return facts.st_dev, facts.st_ino, facts.st_size, facts.st_mtime_ns, facts.st_ctime_ns


def verify_copy(path, opened, expected, *, stream=None):
    """Compare the recorded file, open handle and current name on both sides of the full read."""
    with ExitStack() as stack:
        if stream is None:
            stream = stack.enter_context(path.open("rb"))
        before = _identity(path, os.fstat(stream.fileno()))
        # On Windows fstat and lstat may disagree on ctime after a rename. Compare each
        # clock to itself across the read, and use the device and file ID across handles.
        named = _identity(path, path.lstat())
        if (before[:2] != (opened.st_dev, opened.st_ino) or named[:2] != before[:2]
                or hashlib.file_digest(stream, "sha256").hexdigest() != expected
                or _identity(path, os.fstat(stream.fileno())) != before or _identity(path, path.lstat()) != named):
            raise OSError(errno.EIO, "copy changed", str(path))
        return named


def rename_verified(source, target, identity, digest):
    """Windows rollback of an identified backup, without reopening it between verification and rename."""
    if os.name != "nt" or not identity or source.resolve() != source or target.parent.resolve() != target.parent:
        raise OSError(errno.EIO, "unverified backup", str(source))
    with _win_file(source, change_name=True) as stream:
        opened = os.fstat(stream.fileno())
        check_published(source, identity)
        if opened.st_nlink != 1 or verify_copy(source, opened, digest, stream=stream) != identity:
            raise OSError(errno.EIO, "backup changed", str(source))
        check_published(source, identity)
        _win_change(stream, target)


def require_source(source, expected, held, *, removing=None):
    """Verify an independent archive file only if rollback needs it. Keep the handle through deletion."""
    def check():
        try:
            if source.resolve() != source:
                return False
            facts = source.lstat()
            if removing and (facts.st_dev, facts.st_ino) == removing[:2]:
                return False
            check_published(source, _identity(source, facts))
            stream = held.enter_context(_win_file(source, change_name=False)) if os.name == "nt" else None
            verified = verify_copy(source, facts, expected, stream=stream)
            check_published(source, verified)
            return source.resolve() == source
        except (OSError, RuntimeError):
            return False

    return check


def _remove(path, expected, identity, required=False, *, check=None):
    def safe_to_remove():
        try:
            return check is None or check() is not False
        except OSError:
            # Even FileNotFoundError here is about the other copy, not our candidate.
            return False

    try:
        facts = path.lstat()
        if not expected or _identity(path, facts)[:2] != identity:
            raise OSError(errno.EIO, "unverified file", str(path))
        if os.name == "nt":
            with _win_file(path, change_name=True) as stream:
                verify_copy(path, facts, expected, stream=stream)
                if not safe_to_remove():
                    return False
                _win_change(stream)
        else:
            verified = verify_copy(path, facts, expected)
            if not safe_to_remove() or _identity(path, path.lstat()) != verified:
                raise OSError(errno.EIO, "copy no longer verified", str(path))
            path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError:
        if required:
            raise
        return False


def discard_part(part, opened, *, required=False, expected=None, check=None):
    """Leave an unowned or changed temporary file untouched, even when its ID still matches."""
    identity = (opened.st_dev, opened.st_ino) if opened is not None else None
    return _remove(part, expected, identity, required, check=check)


def publish_new(part, target, opened, expected, *, check=None, held=None, after_publish=None, rollback_check=None):
    """Verify before the last capacity check. On Windows protect the target through the caller's commit."""
    if os.name == "nt":
        with _win_file(part, change_name=True) as source:
            verify_copy(part, opened, expected, stream=source)
            if check:
                check()
            _win_change(source, target)
            opened = renamed(target, opened)
            if after_publish:
                try:
                    after_publish()
                except Exception:
                    # No other writer could have touched this handle since verification.
                    # Undo immediately, without a second full read of an over-limit film.
                    try:
                        if rollback_check is not None and rollback_check() is False:
                            raise OSError("no confirmed independent copy")
                        _win_change(source)
                    except OSError as error:
                        raise UnconfirmedCopy(errno.EIO, "check destination", str(target)) from error
                    raise
    else:
        verified = verify_copy(part, opened, expected)
        if check:
            check()
        check_published(part, verified)
        os.link(part, target)  # POSIX rename would replace it, even after an existence check.
    try:
        if os.name != "nt" and after_publish:
            after_publish()  # count a new MCC file before a potentially long read of the target
        with ExitStack() as protect:
            if os.name == "nt":
                stream = protect.enter_context(_win_file(target, change_name=False))
            else:
                # The capacity check or a concurrent write can leave the part as the only complete copy.
                # Check the other name after the last content read, immediately before unlinking the part.
                def still_linked():
                    facts = target.lstat()
                    return facts.st_nlink == 2 and os.path.samestat(opened, facts)

                discard_part(part, opened, required=True, expected=expected, check=still_linked)
                stream = None
            published = verify_copy(target, opened, expected, stream=stream)
            check_published(target, published)
            if held is not None:
                held.enter_context(protect.pop_all())
            return published
    except Exception as error:
        options = {"check": rollback_check} if rollback_check is not None else {}
        if not take_back(target, expected, (opened.st_dev, opened.st_ino), **options):
            raise UnconfirmedCopy(errno.EIO, "check destination", str(target)) from error
        raise


def check_published(path, published):
    """Only one directory entry may still refer to the verified file."""
    facts = path.lstat()
    if facts.st_nlink != 1 or _identity(path, facts) != published:
        raise OSError(errno.EIO, "installation changed", str(path))


def write_whole(target, data, part=None, replace=False, check=None, *, held=None, rollback_check=None):
    """Write and verify a complete file. Only replace an existing target when explicitly requested."""
    part = part or target.with_name(f"{uuid.uuid4().hex}{target.suffix}.whfm-part")
    opened = None
    expected = hashlib.sha256(data).hexdigest()
    try:
        try:
            stream = part.open("xb")
        except FileExistsError as error:
            raise PartExistsError(errno.EEXIST, "temporary name in use", str(part)) from error
        with stream:
            opened = os.fstat(stream.fileno())
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            except OSError:
                expected = hashlib.sha256(data[:os.fstat(stream.fileno()).st_size]).hexdigest()
                raise
        if replace:
            if check:
                check()
            if os.name == "nt":
                with _win_file(part, change_name=True) as source:
                    verify_copy(part, opened, expected, stream=source)
                    _win_change(source, target, replace=True)
                    moved = renamed(target, opened)
            else:
                verify_copy(part, opened, expected)
                part.replace(target)
                moved = opened
            verify_copy(target, moved, expected)
        else:
            options = {"rollback_check": rollback_check} if rollback_check is not None else {}
            return publish_new(part, target, opened, expected, check=check, held=held, **options)
    finally:
        if opened is not None:
            if rollback_check is None:
                discard_part(part, opened, expected=expected)
            elif not take_back(part, expected, (opened.st_dev, opened.st_ino), check=rollback_check):
                raise UnconfirmedCopy(errno.EIO, "check temporary file", str(part))


def take_back(path, raw_digest, published=None, *, check=None):
    """Remove only our unchanged copy. A retained or inaccessible path needs a warning."""
    if published is None:
        try:
            published = _identity(path, path.lstat())
        except FileNotFoundError:
            return True
        except OSError:
            return False
    return _remove(path, raw_digest, published[:2], check=check)


class Transfer:
    """Runs work(transfer) in a thread. action is "archive" (films into the library) or "restore" (a film
    back to MCC or Reclaimer). The work reports files and bytes; an exception with a code attribute ends it with that code.
    Each start gets a new id, so the page can tell its own copy from an earlier one, even one that has already ended."""

    def __init__(self):
        self.lock = threading.Lock()
        self.thread = None
        self.completed = {}  # Recent results are addressable while a page is still polling the previous job.
        self.status = {"id": "", "running": False, "action": "", "file": "", "files_done": 0, "files_total": 0,
                       "bytes_done": 0, "bytes_total": 0, "entry_ids": [], "archived_sources": [], "kept": [], "repair_backups": [], "results": [], "error": "", "error_values": {}, "finished_at": None}

    def snapshot(self, job=None):
        with self.lock:
            if job is not None and job != self.status["id"]:
                return deepcopy(self.completed.get(job))
            return deepcopy(self.status)

    def start(self, action, files_total, bytes_total, work, destination=None):
        with self.lock:
            if self.status["running"]:
                return "busy"
            if self.status["id"]:
                self.completed[self.status["id"]] = self.status
                if len(self.completed) > 16:
                    self.completed.pop(next(iter(self.completed)))
            self.status = {"id": uuid.uuid4().hex, "running": True, "action": action, "destination": destination, "file": "", "files_done": 0,
                           "files_total": files_total, "bytes_done": 0, "bytes_total": bytes_total, "entry_ids": [], "archived_sources": [], "kept": [], "repair_backups": [],
                           "results": [], "error": "", "error_values": {}, "finished_at": None}
            self.thread = threading.Thread(target=self.run, args=(work,), daemon=True)
            try:
                self.thread.start()
            except BaseException:  # the system gives no more threads: nothing runs, and the next try can
                self.status.update(running=False, error="operation_failed", finished_at=datetime.now(timezone.utc).isoformat())
                raise
        return "started"

    def run(self, work):
        error, values = "", {}
        try:
            work(self)
        except Exception as problem:  # the reason is shown to the user; the next transfer can start
            error = getattr(problem, "code", None) or ("file_access" if isinstance(problem, OSError) else "operation_failed")
            values = getattr(problem, "values", {})
        with self.lock:
            self.status.update(running=False, error=error, error_values=values, finished_at=datetime.now(timezone.utc).isoformat())

    def begin(self, name):
        with self.lock:
            self.status["file"] = name

    def progress(self, count):
        with self.lock:
            self.status["bytes_done"] += count

    def report_files(self, *, kept=(), backups=()):
        with self.lock:
            self.status["kept"].extend(kept)
            self.status["repair_backups"].extend(backups)

    def done(self, entry_id, archived_source=None):
        with self.lock:
            self.status["files_done"] += 1
            self.status["entry_ids"].append(entry_id)
            if archived_source is not None:
                self.status["archived_sources"].append(archived_source)

    def outcome(self, entry_id, name, destination, status, reason="", values=None):
        """One selected entry finished, including a skipped or refused entry."""
        with self.lock:
            self.status["results"].append({"entry_id": entry_id, "name": name, "status": status,
                                           "destination": destination, "reason": reason, "values": values or {}})
            self.status["files_done"] += 1
            if status == "installed":
                self.status["entry_ids"].append(entry_id)
