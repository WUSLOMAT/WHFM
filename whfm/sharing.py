"""Export a data ZIP containing only the selected, verified files and their manifest."""

from collections import Counter
from contextlib import contextmanager
import errno
from functools import partial
import hashlib
from io import BytesIO
import os
import json
import sqlite3
from pathlib import Path
import tempfile
import unicodedata
from shutil import disk_usage
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED, ZIP_STORED

from PIL import Image

from .films import HEADER_SIZE, parse_film
from .games import FILM_HEADER, GAMES, film_digest, parse_game_film, parse_game_variant
from .transfer import CHUNK, _identity, file_identity
from .images import ahead, decode, encode, ImageError, LARGE_SIZES, target_size
from .library import LibraryError, plain_variant
from . import packs
from .parser import is_download


# "large" off: small pictures only, in a format that older versions read.
OPTIONS = {"folders": True, "labels": True, "groups": True, "ratings": False, "pictures": True, "large": True}
SUFFIX = {"map": ".mvar", "gametype": ".bin", "film": ".mov"}
MAX_PACKAGE = 512 * 1024 * 1024  # Compatibility ceiling for format 1
MAX_LARGE_PACKAGE = 64 * 1024 ** 3
MAX_CACHE = 32 * 1024 ** 2
FILM_PREFIX = max(HEADER_SIZE, FILM_HEADER)
MAX_FILES = 20000
MAX_LINKS = 100000
SPACE_RESERVE = 64 * 1024 ** 2
MAX_ORIGINAL = 16 * 1024 * 1024
MAX_MANIFEST = 8 * 1024 * 1024
MAX_PREVIEW = 2 * 1024 * 1024
SMALL_EDGE = 480
LARGE_EDGE = max(LARGE_SIZES)
MAX_LARGE_PICTURE = 8 * 1024 * 1024  # pure noise at the largest setting takes 4.4 MB


def check_space(folder, size):
    if disk_usage(folder).free < size + SPACE_RESERVE:
        raise LibraryError("share_space")


def check_links(manifest):
    total = 0
    for category in ("labels", "groups", "folders"):
        if len(manifest[category]) > MAX_FILES:
            raise LibraryError("share_size")
        for row in manifest[category]:
            total += len(row["entries"])
            if total > MAX_LINKS:
                raise LibraryError("share_size")


@contextmanager
def storage_errors():
    try:
        yield
    except OSError as error:
        if error.errno in (errno.ENOSPC, getattr(errno, "EDQUOT", -1)) or getattr(error, "winerror", None) in (39, 112):
            raise LibraryError("share_space") from error
        raise


def inspect_film(head, size, game):
    if "film" not in GAMES.get(game, ()):
        return None
    meta = parse_film(head, size) if game == "Halo3" else parse_game_film(head, size, game)
    return meta if meta["metadata_status"] == "read" else None


def film_system(head, game):
    """The recording system in flmh, for the sender's preview only. Do not put it into the manifest."""
    offset = 552 if game in ("Halo3", "Halo3ODST") else 984
    field = head[offset:offset + 128].partition(b"\0")[0]
    if not field:
        return None
    try:
        line = field.decode("utf-8")
    except UnicodeDecodeError:
        line = field.decode("mbcs" if os.name == "nt" else "cp1252", errors="replace")
    _, _, system = line.partition("@")
    if system == "unknown_system" or line == "unknown_system":
        return None
    _, _, names = system.partition("@")
    user, _, machine = names.rpartition("@")
    if not user or not machine:
        return line, "", False  # keep an unfamiliar field visible, even when it cannot be split
    local = (user.casefold() == os.environ.get("USERNAME", "").casefold()
             and machine.casefold() == os.environ.get("COMPUTERNAME", "").casefold())
    return user, machine, local


def digest(data):
    return hashlib.sha256(data).hexdigest()


class FileTooLarge(OSError):
    pass


def read_identified_file(root, relative, limit):
    """Return bounded bytes and the identity of the archive path that supplied them."""
    path = root / relative
    if Path(relative).is_absolute() or not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
        raise OSError("Not an ordinary library file")
    with path.open("rb") as file:
        opened = _identity(path, os.fstat(file.fileno()))
        named = _identity(path, path.lstat())
        # Windows can report different ctimes for the handle and path after a rename.
        # Compare each identity to itself across the read and compare file IDs between them.
        if opened[:2] != named[:2]:
            raise OSError("File changed before reading")
        size = opened[2]
        if size > limit:
            raise FileTooLarge("File too large")
        data = file.read(size + 1)
        if (len(data) != size or _identity(path, os.fstat(file.fileno())) != opened
                or path.resolve() != path or _identity(path, path.lstat()) != named):
            raise OSError("File changed while reading")
    return data, named


def read_file(root, relative, limit):
    data, _ = read_identified_file(root, relative, limit)
    return data


def inspect_original(data, game, kind):
    """Use the same parser and content identity here and when reading a package."""
    if kind not in ("map", "gametype") or kind not in GAMES.get(game, ()):
        return None
    meta = parse_game_variant(data, kind, game)
    if meta["kind"] != kind or meta["placeholder"] or meta["metadata_status"] != "read":
        return None
    return meta


def original(root, entry, rows, report):
    """Prefer a plain original. Drop a download trailer only if this preserves the variant identity."""
    game, kind = entry["metadata"]["game"], entry["metadata"]["kind"]
    directory = root / "files" / entry["id"]
    fallback, reason, too_large = None, "missing", False
    for row in rows:
        try:
            path = root / row["relative_path"]
            if path.parent != directory or path.suffix.lower() != SUFFIX[kind]:
                continue
            data, before = read_identified_file(root, row["relative_path"], MAX_ORIGINAL)
            valid = digest(data) == row["raw_digest"]
            if valid != row.get("present"):
                report(root, row, before, valid)
            if not valid:
                reason = "damaged"
                continue
            meta = inspect_original(data, game, kind)
            if not meta or meta["digest"] != entry["digest"]:
                reason = "unknown"
                continue
            if plain_variant(meta):
                return data, None
            if not meta["unknown_trailer"]:
                if fallback is None or len(data) < len(fallback):
                    fallback = data
                continue
            plain = data[:meta["container_size"]]
            checked = inspect_original(plain, game, kind) if is_download(data) else None
            if checked and checked["digest"] == entry["digest"]:
                if fallback is None or len(plain) < len(fallback):
                    fallback = plain
            else:
                reason = "unknown"
        except FileTooLarge:
            too_large = True
        except OSError:
            continue
    return (fallback, None) if fallback is not None else (None, "too_large" if too_large else reason)


def simple_webp(data):
    """Only still image chunks, without metadata, unknown blocks or appended bytes."""
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP" or int.from_bytes(data[4:8], "little") + 8 != len(data):
        return False
    tags, offset = [], 12
    while offset + 8 <= len(data) and len(tags) < 3:
        tags.append(data[offset:offset + 4])
        size = int.from_bytes(data[offset + 4:offset + 8], "little")
        offset += 8 + size + size % 2
    return offset == len(data) and tags in ([b"VP8 "], [b"VP8L"], [b"VP8X", b"ALPH", b"VP8 "])


def thumbnail(source, generated=False):
    if generated and len(source) <= MAX_PREVIEW and simple_webp(source):
        try:
            with Image.open(BytesIO(source), formats=["WEBP"]) as image:
                if max(image.size) <= SMALL_EDGE:
                    image.load()
                    return source
        except Exception as error:
            raise ImageError("invalid_image") from error
    image = decode(source)
    return encode(image, target_size(image.size, SMALL_EDGE, "long"), "1x")


def large_picture(source, known=False):
    """The bytes of a large view for a package, or None when it is no larger than the small one. WHFM's own file goes as it is,
    decoded once unless its checksum is known. An original in a library from before 0.3.0 can carry metadata: converted."""
    if len(source) <= MAX_LARGE_PICTURE and simple_webp(source):
        try:
            with Image.open(BytesIO(source), formats=["WEBP"]) as image:
                edge = max(image.size)
                if edge <= SMALL_EDGE:
                    return None
                if edge <= LARGE_EDGE:
                    if not known:
                        image.load()
                    return source
        except Exception as error:
            raise ImageError("invalid_image") from error
    image = decode(source)
    size = target_size(image.size, LARGE_EDGE, "long", LARGE_EDGE)
    data = encode(image, size, "gr") if max(size) > SMALL_EDGE else None
    if data and len(data) > MAX_LARGE_PICTURE:
        raise ImageError("image_too_large")
    return data


def protected_pictures(library):
    """Return absolute paths. If ownership cannot be checked, export no pictures."""
    try:
        with library.db() as db:
            return library.protected_image_paths(db)
    except (OSError, sqlite3.Error, LibraryError, RuntimeError):
        return None


def in_filename(name):
    """A pack's name as a part of a file name on every system: no reserved or invisible characters, no spaces, not too long."""
    visible = "".join(" " if letter in '<>:"/\\|?*' or unicodedata.category(letter)[0] in "CZ" else letter for letter in unicodedata.normalize("NFC", name))
    return "-".join(visible.split())[:60].strip("-.")


class Package:
    """An immutable download once the preview is ready. Temporary files close on discard or server exit."""

    def __init__(self):
        # Unlinked immediately on POSIX, delete-on-close on Windows, even on forced termination.
        self.file = tempfile.TemporaryFile(prefix="whfm-export-")
        self.project = None
        self.filename = "WHFM-Daten.zip"
        self.images = {}
        self.picture_sources = set()
        self.preview = {"maps": 0, "gametypes": 0, "films": 0, "pictures": 0, "skipped": [], "images": [], "names": {}, "items": []}

    def check_pictures(self, library, archive):
        if not self.picture_sources:
            return
        with library.lock:
            if str(library.archive) != str(archive):
                raise LibraryError("export_expired")
            protected = protected_pictures(library)
            if protected is None or self.picture_sources.intersection(protected):
                raise LibraryError("export_expired")

    def image(self, name):
        if name in self.images:
            offset, length = self.images[name]
            self.file.seek(offset)
            return self.file.read(length)

    def close(self):
        self.file.close()
        self.images.clear()


class Writer:
    def __init__(self, file, package, options, cache, progress, checked, protected, library=None):
        self.library = library
        self.options, self.cache, self.progress = options, cache, progress
        self.jobs = []
        self.previews = []
        self.views = []
        self.pictures = 0
        self.checked = checked
        self.protected = protected
        self.systems = Counter()
        self.zip = file
        self.package = package
        self.cache_size = sum(map(len, cache.values()))
        self.preview = package.preview
        self.manifest = {"format": 1, "entries": [], "folders": [], "labels": [], "groups": [], "files": {}}
        self.total = 0

    def need(self, number):
        self.manifest["format"] = max(self.manifest["format"], number)

    def reserve(self, size):
        self.total += size
        if self.total > MAX_LARGE_PACKAGE or len(self.manifest["files"]) + 2 > MAX_FILES:
            raise LibraryError("share_size")

    def add(self, path, data):
        self.reserve(len(data))
        if path.endswith(".webp"):
            # Keep pictures uncompressed so the preview can read their byte ranges directly.
            with self.zip.open(ZipInfo(path), "w") as member:
                self.package.images[path] = self.package.file.tell(), len(data)
                member.write(data)
        else:
            self.zip.writestr(path, data, compress_type=ZIP_DEFLATED)
        self.manifest["files"][path] = {"size": len(data), "sha256": digest(data)}

    def picture(self, root, paths, name, generated=False, shot=None):
        for path in dict.fromkeys(paths):
            if self.protected is None or root / path in self.protected:
                continue
            try:
                source = read_file(root, path, 64 * 1024 * 1024)
                key = digest(source), generated
                expected = shot["checksums"].get(path) if shot else None
                if expected and key[0] != expected:
                    # A different valid image could belong to an entry the user did not select.
                    break
                raw = self.cache.get(key)
                if raw is None:
                    raw = thumbnail(source, generated)
                    if self.cache_size + len(raw) <= MAX_CACHE:
                        self.cache[key] = raw
                        self.cache_size += len(raw)
            except (ImageError, OSError):
                continue
            if len(raw) > MAX_PREVIEW:
                raise LibraryError("share_size")
            self.preview["pictures"] += 1
            file = self.add_picture(raw, root / path)
            self.preview["images"].append({"name": name, "file": file})
            return file, bool(expected)
        self.preview["skipped"].append({"name": name, "reason": "picture"})
        return None, False

    def add_picture(self, data, source):
        # Large ones are named like small ones: older versions refuse other names as invalid instead of asking for an update.
        self.pictures += 1
        file = f"pictures/{self.pictures}.webp"
        self.add(file, data)
        self.package.picture_sources.add(source)
        return file

    def read_large(self, root, job):
        """The large view of a picture in the package: its bytes, whether they are the stored file, and whether its checksum was
        known. None when the small one is all there is; an ImageError when it cannot go along. Runs beside the writer."""
        *_, shot, path = job
        if not self.options["large"] or path is None:
            return None
        if self.protected is None or root / path in self.protected:
            return ImageError("protected_image")
        try:
            source = read_file(root, path, 64 * 1024 * 1024)
            expected = shot["checksums"].get(path) if shot else None
            if expected and digest(source) != expected:
                return ImageError("changed_image")
            data = large_picture(source, known=bool(expected))
        except (ImageError, OSError) as error:
            return ImageError(str(error))
        if data is None and shot and shot["received"]:
            return ImageError("received_small")  # who passes it on would take it for the full size
        return data and (data, data is source, bool(expected))

    def large(self, root, file, name, shot, path, found):
        if isinstance(found, ImageError):
            self.preview.setdefault("small_only", []).append(name)
            return
        data, stored, known = found
        target = self.manifest.setdefault("large", {})[file] = self.add_picture(data, root / path)
        self.need(6)
        self.preview["images"][-1]["large"] = target
        if shot and stored and not known:
            # Decoded just now. The checksum spares the next export that, and tells a later import whether the file is still whole.
            self.views.append((path, self.manifest["files"][target]["sha256"], shot["id"], path))

    def film(self, root, entry, rows, name):
        # A .film is eligible only when this very film has an MCC source too (same whole-file identity).
        game, directory = entry["metadata"]["game"], root / "files" / entry["id"]
        title = entry["display_name"] or entry["metadata"]["name"] or entry["digest"][:12]
        reason = "missing"
        for row in rows:
            path = root / row["relative_path"]
            if path.parent != directory or path.suffix.lower() not in (".mov", ".film"):
                continue
            try:
                if path.resolve() != path or not path.is_file():
                    continue
                before = file_identity(path)
                stream = path.open("rb")
            except OSError:
                continue
            with stream:
                size = path.stat().st_size
                if size != entry["metadata"]["size"] or film_digest(row["raw_digest"], game) != entry["digest"]:
                    reason = "damaged"
                    continue
                # A backup may have restored this recording since the last scan.
                if not row["present"]:
                    try:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != row["raw_digest"]:
                            reason = "damaged"
                            continue
                        stream.seek(0)
                    except OSError:
                        continue
                head = stream.read(FILM_PREFIX)
                meta = inspect_film(head, size, game)
                if not meta:
                    reason = "unknown"
                    continue
                self.reserve(size)
                check_space(tempfile.gettempdir(), size)
                info = ZipInfo(name)
                info.file_size = size
                checksum = hashlib.sha256()
                written = 0
                with self.zip.open(info, "w") as member:
                    block = head
                    while block:
                        written += len(block)
                        if written > size:
                            raise LibraryError("share_film_changed", name=title)
                        checksum.update(block)
                        member.write(block)
                        block = stream.read(CHUNK)
                valid = written == size and checksum.hexdigest() == row["raw_digest"]
                if valid != row["present"]:
                    self.checked(root, row, before, valid)
                if not valid:
                    raise LibraryError("share_film_changed", name=title)
                system = film_system(head, game)
                if system:
                    self.systems[system] += 1
                self.manifest["files"][name] = {"size": size, "sha256": checksum.hexdigest()}
                return meta, None
        return None, reason

    def write(self, root, state, types, selection, large):
        entries = self.manifest["entries"]
        ids, seen = {}, set()
        for entry in state["entries"]:
            meta, key = entry["metadata"], entry["id"]
            kind = meta.get("kind")
            if kind not in SUFFIX or meta.get("format") == "reclaimer" or entry["places"] == ["reclaimer"]:
                continue
            if selection is not None:
                if key not in selection:
                    continue
                selection.remove(key)
            elif kind == "gametype" and key in types:
                types.remove(key)
            elif kind != "map":
                continue
            identity = (meta["game"], kind, entry["digest"])
            if identity in seen:
                continue
            number = len(entries) + 1
            file = f"files/{number}{SUFFIX[kind]}"
            rows = entry["originals"]
            if kind == "film":
                checked, reason = self.film(root, entry, rows, file)
            else:
                data, reason = original(root, entry, rows, self.checked)
                if reason and self.library is not None:
                    # The snapshot can predate an archive upgrade which has since retired this path.
                    with self.library.lock:
                        if root != self.library.archive:
                            raise LibraryError("export_expired")
                        with self.library.db() as db:
                            current = [dict(row) for row in db.execute(
                                """SELECT o.* FROM originals o JOIN entries e ON o.entry_id=e.id
                                   WHERE e.id=? AND e.digest=?""", (key, entry["digest"]))]
                        # The catalog has no current status. Report the result of reading each retried file,
                        # including repairs at the same path.
                        if current:
                            data, reason = original(root, entry, current, self.checked)
                if not reason:
                    checked = inspect_original(data, meta["game"], kind)
                    self.add(file, data)
            if reason:
                name = entry["display_name"] or meta.get("name") or entry["digest"][:12]
                self.preview["skipped"].append({"name": name, "reason": reason, "kind": kind})
                continue
            seen.add(identity)
            ids[key] = number
            meta = checked
            self.preview[kind + "s"] += 1
            name = meta.get("name") or f"#{number}"
            item = {"id": number, "game": meta["game"], "kind": kind, "file": file,
                    "rating": entry["rating"] if self.options["ratings"] else None, "pictures": []}
            entries.append(item)
            self.preview["items"].append({"name": name, "game": meta["game"], "kind": kind, "rating": item["rating"],
                                          "description": meta["description"], "labels": [], "plain_labels": []})
            if self.options["pictures"]:
                for shot in entry["screenshots"]:
                    paths = [path for path in (shot["thumbnail_path"], shot["relative_path"], shot.get("medium_path"))
                             if path and (root / path).parent == root / "images" / key]
                    self.jobs.append((item, paths, name, "480" in shot["variants"], shot,
                                      shot["relative_path"] if shot["relative_path"] in paths else None))
        if types or selection:
            raise LibraryError("share_selection")
        self.preview["systems"] = [{"user": user, "machine": machine, "local": local, "count": count}
                                   for (user, machine, local), count in self.systems.items()]
        included = [e for e in state["entries"] if e["id"] in ids]
        for folder in state["folders"] if self.options["folders"] else ():
            members = [ids[e["id"]] for e in included if e["folder_id"] == folder["id"]]
            if members:
                name = folder["name"]
                item = {"name": name, "kind": folder["kind"], "color": folder["color"], "entries": members, "cover": None}
                if folder["games"]:
                    item["games"] = folder["games"]
                    self.need(3)
                self.manifest["folders"].append(item)
                for n in members:
                    self.preview["items"][n - 1].update(folder=name, color=folder["color"], folder_games=folder["games"])
                if folder["cover_id"] and self.options["pictures"]:
                    path = f"folder-images/{folder['cover_id']}.webp"
                    self.jobs.append((item, [path], name, True, None, path))
        # Formats 1–5 only allow map references in labels. With small pictures, which are for them, report omitted
        # names locally, without adding them to the ZIP or changing the pack version.
        omitted = []
        for label in state["labels"] if self.options["labels"] else ():
            assigned = [e for e in included if label["id"] in e["label_ids"]]
            modes = any(e["metadata"]["kind"] == "gametype" for e in assigned)
            if modes and not self.options["large"]:
                omitted.append(label["name"])
                modes = False
            members = [ids[e["id"]] for e in assigned if e["metadata"]["kind"] == "map" or modes and e["metadata"]["kind"] == "gametype"]
            if members:
                item = {"name": label["name"], "entries": members}
                if not label["as_list"]:
                    item["as_list"] = False
                    self.need(3)
                if modes:
                    self.need(6)
                self.manifest["labels"].append(item)
                for n in members:
                    preview = self.preview["items"][n - 1]
                    preview["labels"].append(label["name"])
                    if not label["as_list"]:
                        preview["plain_labels"].append(label["name"])
        if omitted:
            self.preview["omitted_gametype_labels"] = sorted(omitted, key=str.casefold)
        for group in state["version_groups"] if self.options["groups"] else ():
            chosen = [v for v in group["members"] if v["entry_id"] in ids]
            if chosen:
                members = [{"id": ids[v["entry_id"]], "designation": v["designation"], "parent": ids.get(v["parent_id"])}
                           for v in chosen]
                info = {"name": group["name"], "entries": members}
                if len(chosen) > 1 and all(v["position"] is not None for v in chosen):
                    info["order"] = [ids[v["entry_id"]] for v in sorted(chosen, key=lambda v: v["position"])]
                    self.need(3)
                    for position, n in enumerate(info["order"], 1):
                        self.preview["items"][n - 1]["position"] = position
                self.manifest["groups"].append(info)
                versions = {member["id"]: member["designation"] for member in members}
                for member in members:
                    item = self.preview["items"][member["id"] - 1]
                    parent = member["parent"]
                    if parent:
                        name = self.preview["items"][parent - 1]["name"]
                        parent = " · ".join(dict.fromkeys(filter(None, (versions[parent], name))))
                    item.update(group=group["name"], designation=member["designation"], parent=parent)
        for category in ("folders", "labels", "groups"):
            names = self.preview["names"][category] = []
            for row in self.manifest[category]:
                versions = ", ".join(v["designation"] for v in row["entries"] if v["designation"]) if category == "groups" else ""
                names.append(row["name"] + (f" ({versions})" if versions else ""))
        check_links(self.manifest)
        self.progress(0, len(self.jobs))
        found = ahead(partial(self.read_large, root), self.jobs)
        for index, ((item, paths, name, generated, shot, source), view) in enumerate(zip(self.jobs, found, strict=True), 1):
            path, verified = self.picture(root, paths, name, generated, shot)
            if path:
                if view:
                    self.large(root, path, name, shot, source, view)
                if "cover" in item:
                    item["cover"] = path
                else:
                    item["pictures"].append(path)
                    if verified:
                        self.previews.append((self.manifest["files"][path]["sha256"], shot["id"],
                                              shot["thumbnail_path"], shot["relative_path"]))
            self.progress(index, len(self.jobs))
        if self.manifest["format"] == 6:
            self.manifest.setdefault("large", {})
        # Only count ratings and pictures that made it into the package.
        self.preview["names"]["ratings"] = [item["name"] for item in self.preview["items"] if item["rating"]]
        self.preview["names"]["pictures"] = [preview["name"] for preview, item in zip(self.preview["items"], entries)
                                               if item["pictures"]]
        self.preview["names"]["pictures"].extend(folder["name"] for folder in self.manifest["folders"] if folder["cover"])
        if self.package.project:
            info = self.package.project.describe(self.preview, ids)
            self.need(5 if info["history"] else 4)
            self.manifest["pack"] = info
            self.package.project.manifest = packs.signature(self.manifest)
            self.package.filename = "-".join(filter(None, ("WHFM-Pack", in_filename(info["name"]), f"v{info['version']}.zip")))
        data = json.dumps(self.manifest, ensure_ascii=False, separators=(",", ":")).encode()
        if self.manifest["format"] == 1 and (large or self.preview["films"] or len(data) + self.total > MAX_PACKAGE):
            self.manifest["format"] = 2
            data = json.dumps(self.manifest, ensure_ascii=False, separators=(",", ":")).encode()
        self.preview["format"] = self.manifest["format"]
        if len(data) > MAX_MANIFEST or len(data) + self.total > MAX_LARGE_PACKAGE:
            raise LibraryError("share_size")
        self.zip.writestr("manifest.json", data, compress_type=ZIP_DEFLATED)


def prepare(library, types=None, archive=None, *, selection=None, options=None, pack=None, operation_id=None, cache=None, progress=lambda count, total: None):
    options = OPTIONS if options is None else options
    if isinstance(options, dict):
        options = {"large": False, **options}  # an edition saved before 0.33.0 is fetched again as it was
    if not isinstance(options, dict) or options.keys() != OPTIONS.keys() or not all(type(v) is bool for v in options.values()):
        raise LibraryError("share_selection")
    if cache is None:
        cache = {}
    chosen = types if selection is None else selection
    if (not isinstance(chosen, list) or not all(isinstance(key, str) for key in chosen)
            or selection is not None and (types or not selection or len(set(selection)) != len(selection))):
        raise LibraryError("share_selection")
    with library.lock:
        if archive is not None and archive != str(library.archive):
            raise LibraryError("export_expired")
        state, root = library.state(), library.archive
        protected = protected_pictures(library) if options["pictures"] else set()
        if options["pictures"]:
            with library.db() as db:
                medium = dict(db.execute("SELECT shot_id, relative_path FROM screenshot_variants WHERE name='960'"))
                # As in an import: small from a package, one file for every size and no checksum of WHFM's own making. A picture
                # below the small size was never reduced, so the sender had no larger one either.
                received = {row[0] for row in db.execute("""SELECT id FROM screenshots s WHERE filename='preview.webp' AND relative_path=thumbnail_path
                    AND NOT EXISTS (SELECT 1 FROM screenshot_files f WHERE f.shot_id=s.id AND f.path=s.relative_path)
                    AND NOT EXISTS (SELECT 1 FROM screenshot_variants v WHERE v.shot_id=s.id AND v.name='gr' AND max(v.width, v.height) < ?)""",
                    (SMALL_EDGE,))}
                checksums = {}
                for table in ("screenshot_files", "screenshot_thumbnails"):
                    for shot_id, path, value in db.execute(f"SELECT shot_id, path, digest FROM {table}"):
                        checksums.setdefault(shot_id, {})[path] = value
            for entry in state["entries"]:
                for shot in entry["screenshots"]:
                    shot["medium_path"] = medium.get(shot["id"])
                    shot["checksums"] = checksums.get(shot["id"], {})
                    shot["received"] = shot["id"] in received
        project = packs.Export(library, pack, selection, state, options, operation_id) if pack is not None else None
    # The uncompressed total and actual ZIP size must both fit the older reader. If just the directory
    # overhead breaks that limit, rebuild once with format 2. Formats 2 and 3 allow ZIP64.
    with storage_errors():
        for large in (False, True):
            package = Package()
            package.project = project
            try:
                with ZipFile(package.file, "w") as data:
                    writer = Writer(data, package, options, cache, progress, library.original_checked, protected, library)
                    writer.write(root, state, set(types or ()), None if selection is None else set(selection), large)
                package.check_pictures(library, root)
                size = package.preview["data_size"] = package.file.tell()
                if size > MAX_LARGE_PACKAGE:
                    raise LibraryError("share_size")
                if size <= MAX_PACKAGE or package.preview["format"] >= 2:
                    # Remember an actual export from a fallback size, even if that file is later lost.
                    if writer.previews or writer.views:
                        with library.lock:
                            if root != library.archive:
                                raise LibraryError("export_expired")
                            with library.db() as db:
                                db.executemany("""INSERT OR IGNORE INTO screenshot_previews (shot_id, digest)
                                    SELECT id, ? FROM screenshots WHERE id=? AND thumbnail_path=? AND relative_path=?""",
                                               writer.previews)
                                db.executemany("""INSERT OR IGNORE INTO screenshot_files (shot_id, path, digest)
                                    SELECT id, ?, ? FROM screenshots WHERE id=? AND relative_path=?""", writer.views)
                    return package
            except BaseException:
                package.close()
                raise
            package.close()
