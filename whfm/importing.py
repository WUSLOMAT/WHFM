"""Merge a checked package into the local library. Preview and commit use the same plan."""

from collections import defaultdict, namedtuple
from contextlib import ExitStack, contextmanager, suppress
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import sqlite3
import uuid

from . import package, packs, reclaimer, sharing
from .films import LAYOUT, starts_with_chunks
from .games import HALO2_SIZE, MEGALO, ODST_FILM, megalo_film_layout, variant_digest
from .images import ImageError, decode
from .transfer import (UnconfirmedCopy, check_published, copy_file, digest_file, discard_part, file_identity, publish_new,
                       remove_damaged_film, same_after_rename, same_number, take_back, verify_copy)
from .library import ENTRY_ID, LibraryError, archive_identity, connect, folder_games, now, own_mcc_file, padding_status, places_of


def recognizable_original(path, size):
    """Look at the bytes, not the extension or the game recorded for the displaced file."""
    with path.open("rb") as stream:
        data = stream.read(min(size, sharing.FILM_PREFIX))
        if any(sharing.inspect_film(data, size, game) for game in sharing.GAMES):
            return True
        # A damaged movie can easily exceed the variant limit. Only inspect a bounded prefix.
        # Large JSON documents are ambiguous. Leave them at their original path.
        if size > sharing.MAX_ORIGINAL and data.lstrip().startswith(b"{"):
            raise OSError("large JSON document")
        if size <= sharing.MAX_ORIGINAL:
            data += stream.read(size - len(data))
    if data.lstrip().startswith(b"{") and reclaimer.parse_reclaimer(data, "playlist")["metadata_status"] == "read":
        # All three Reclaimer formats use the same top-level name. No hosting or rules are needed.
        return True
    return any(sharing.parse_game_variant(data, kind, game)["metadata_status"] == "read"
               for game, kinds in sharing.GAMES.items() for kind in kinds if kind != "film")


@contextmanager
def file_errors(path):
    """Keep the blocking path, even when called from a repair of another entry."""
    try:
        with sharing.storage_errors():
            yield
    except LibraryError as error:
        if error.code == "share_space" and "path" not in error.values:
            raise LibraryError("share_space", path=str(path)) from error
        raise
    except (OSError, RuntimeError) as error:
        raise LibraryError("file_access", path=str(path)) from error


def require_repairable(path, identity):
    with file_errors(path):
        if not identity or file_identity(path) != identity or path.resolve() != path:
            raise LibraryError("import_expired")
    try:
        occupied = recognizable_original(path, identity[2])
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError, BufferError) as error:
        raise LibraryError("file_access", path=str(path)) from error
    if occupied:
        raise LibraryError("import_occupied", path=str(path))


def refuse_occupied(path, identity):
    """Report the actual obstacle, including an alternate suffix never registered by WHFM."""
    require_repairable(path, identity)
    raise LibraryError("file_access", path=str(path))


def backup_path(root, old, digest):
    if (old.parent.parent != root / "files" or not ENTRY_ID.fullmatch(old.parent.name)
            or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise LibraryError("import_occupied", path=str(old))
    return root / "replaced-originals" / old.parent.name / (digest + old.suffix)


def backup_needed(saved, digest, rollback=None):
    """Charge only new backups. A verified previous one can be reused, never overwritten."""
    for folder in (saved.parent.parent, saved.parent):
        with file_errors(folder):
            if folder.resolve() != folder or folder.is_symlink() or folder.is_junction():
                raise LibraryError("import_occupied", path=str(folder))
            if file_identity(folder):
                if not folder.is_dir():
                    raise LibraryError("import_occupied", path=str(folder))
            elif rollback is not None:
                folder.mkdir()
                created = file_identity(folder)
                if not created or folder.resolve() != folder:
                    raise LibraryError("import_occupied", path=str(folder))
                rollback.callback(Staging.remove_empty, folder, created[:2])
    with file_errors(saved):
        if saved.resolve() != saved or saved.is_symlink() or saved.is_junction():
            raise LibraryError("import_occupied", path=str(saved))
        if not file_identity(saved):
            return True
        if not saved.is_file() or checked_copy(saved)[1] != digest:
            raise LibraryError("import_occupied", path=str(saved))
        return False


def remove_checked(source, identity, expected, survivors=(), *, film=None, check=None):
    """Keep the original proofs through the final source read, including every required independent copy."""
    if not identity or not expected or source.resolve() != source or file_identity(source) != identity:
        return False
    with ExitStack() as held:
        for path, before, _ in survivors:
            if not before or before[:2] == identity[:2] or path.resolve() != path:
                return False
            hold_read_only(path, held)
            check_published(path, before)

        def still_good():
            for path, before, raw in survivors:
                if checked_copy(path) != (before, raw):
                    return False
            if check and not check():
                return False
            for path, before, _ in survivors:
                check_published(path, before)
            return file_identity(source, follow_symlinks=False) == identity

        if film:
            hold_read_only(film[0], held)
            return remove_damaged_film(source, identity, expected, *film, check=still_good)
        return take_back(source, expected, identity, check=still_good)


def discard_duplicate(saved, created, old, identity, digest):
    """A failed batch can lose its new backup only while both verified copies are unchanged."""
    try:
        remove_checked(saved, created, digest, [(old, identity, digest)])
    except (OSError, RuntimeError):
        pass  # Keep a possibly unique copy.


def discard_backup_part(part, opened, expected, source, identity, digest):
    """Even a failed backup attempt may contain the only remaining copy of the displaced bytes."""
    try:
        current = file_identity(part, follow_symlinks=False)
        if not current:
            return True
        if current[:2] != (opened.st_dev, opened.st_ino):
            return False
        return remove_checked(part, current, expected, [(source, identity, digest)])
    except (OSError, RuntimeError):
        return False


def preserve_displaced(root, old, identity, digest, *, source=None, rollback=None, backups=None, unchecked=None):
    """Keep unknown bytes permanently, before a staging journal can publish over them or remove a backup."""
    saved = backup_path(root, old, digest)
    source = source or old
    with file_errors(source):
        if source.resolve() != source or file_identity(source) != identity:
            raise LibraryError("import_expired")
    with ExitStack() as cleanup, file_errors(saved):
        if backup_needed(saved, digest, rollback if rollback is not None else cleanup):
            part = saved.with_name(uuid.uuid4().hex + ".whfm-part")
            opened = []
            expected = digest
            try:
                try:
                    copied = copy_file(source, part, opened=opened.append)
                except OSError as error:
                    expected = getattr(error, "partial_digest", digest)
                    raise
                if copied != digest or file_identity(source) != identity:
                    raise LibraryError("import_expired")
                if saved.resolve() != saved or part.resolve() != part:
                    raise LibraryError("import_occupied", path=str(saved))
                written = verify_copy(part, opened[0], digest)
                check_published(part, written)
                move_new(part, saved)
                if unchecked is not None:
                    unchecked.add(str(saved))
                part = None
            except FileExistsError as error:
                raise LibraryError("import_occupied", path=str(saved)) from error
            finally:
                if part is not None and opened and not discard_backup_part(part, opened[0], expected, source, identity, digest):
                    if unchecked is not None:
                        unchecked.add(str(part))
            created, actual = checked_copy(saved)
            if not written or not created or not same_after_rename(saved, created, written) or actual != digest:
                raise LibraryError("file_access", path=str(saved))
            if rollback is not None:
                rollback.callback(discard_duplicate, saved, created, old, identity, digest)
        if unchecked is not None:
            unchecked.discard(str(saved))
        if backups is not None:
            backups.append(str(saved))  # Keep the verified path even if the source changes just after publication.
        if file_identity(source) != identity:
            raise LibraryError("import_expired")
        cleanup.pop_all()
        return saved, file_identity(saved), digest


def same_preview_file(path, stamp, digest):
    """Windows can preserve file ID, size and mtime across an in-place edit."""
    if stamp is None:
        return checked_copy(path)[1] == digest
    return archive_identity(path, path.lstat()) == stamp


@contextmanager
def preview_checks(library, root, stamps):
    """Publish the outcome of every attempted read, even when a later file prevents a preview."""
    verified = {}
    failure = None
    try:
        yield verified
    except LibraryError as error:
        failure = error
        raise
    finally:
        invalid = []
        with library.lock:
            for name, proof in verified.items():
                path = root / name
                try:
                    valid = False
                    if proof:
                        identity, digest = proof
                        check_published(path, identity)
                        valid = path.resolve() == path and same_preview_file(path, stamps[name], digest)
                except (OSError, RuntimeError):
                    valid = False
                library.record_check(root, name, valid)
                if not valid:
                    invalid.append(str(path))
        if failure is not None and invalid:
            # The last attempted read triggered the abort. Earlier failures only surfaced during the final sweep.
            failure.values.setdefault("path", invalid[-1])
            if invalid != [failure.values["path"]] or failure.code in ("file_access", "import_expired"):
                failure.values["unchecked"] = sorted(set(invalid).union(failure.values.get("unchecked", ())))


def checked_originals(library, archive, entries, check):
    """Hash local originals without the UI lock or an open database transaction."""
    wanted = {e["metadata"]["digest"]: e["metadata"]["raw_digest"] for e in entries}
    movies = {e["metadata"]["digest"] for e in entries if e["kind"] == "film"}
    checked, alternatives, stamps = {}, {}, {}
    if not wanted:
        return checked, alternatives, stamps
    with library.importing_to(archive) as root, preview_checks(library, root, stamps) as verified:
        with connect(root) as db:
            originals = db.execute("""SELECT e.id, e.digest, o.relative_path, o.raw_digest FROM entries e
                                      JOIN originals o ON o.entry_id = e.id""").fetchall()
        for row in originals:
            check()
            if row["digest"] not in wanted:
                continue
            path = root / row["relative_path"]
            with file_errors(path):
                verified[row["relative_path"]] = None
                if path.parent != root / "files" / row["id"] or path.resolve() != path:
                    raise LibraryError("file_access", path=str(path))
                before = file_identity(path)
                stamp = archive_identity(path, path.lstat()) if before else None
                try:
                    actual = digest_file(path, check) if before is not None else None
                except LibraryError as error:
                    # Superseding a preview cancels a read. It says nothing about unchanged bytes.
                    if (error.code == "import_expired" and before == file_identity(path)
                            and (stamp is None or archive_identity(path, path.lstat()) == stamp)):
                        del verified[row["relative_path"]]
                    raise
                if actual != row["raw_digest"] == wanted[row["digest"]]:
                    # A copy published before the catalog commit may already be the requested movie.
                    reuse = False
                    if row["digest"] in movies and path.suffix.lower() == ".film":
                        alternate = path.with_name(row["raw_digest"] + ".mov")
                        with file_errors(alternate):
                            other_stamp = archive_identity(alternate, alternate.lstat()) if file_identity(alternate) else None
                            other, found = checked_copy(alternate, check)
                        if found == row["raw_digest"]:
                            alternatives[alternate.relative_to(root).as_posix()] = (other, found)
                            stamps[alternate.relative_to(root).as_posix()] = other_stamp
                            reuse = True
                    if before and not reuse:
                        require_repairable(path, before)
                if before != file_identity(path) or (stamp and archive_identity(path, path.lstat()) != stamp):
                    raise LibraryError("import_expired", path=str(path))
                if actual == row["raw_digest"]:
                    verified[row["relative_path"]] = (before, actual)
                    stamps[row["relative_path"]] = stamp
            checked[(row["id"], row["relative_path"], row["raw_digest"])] = (before, actual)
    return checked, alternatives, stamps


def matches_picture(root, paths, wanted, checksums=None):
    for path in dict.fromkeys(paths):
        try:
            raw = sharing.read_file(root, path, 64 * 1024 * 1024)
            actual = sharing.digest(raw)
            if checksums and path in checksums and actual != checksums[path]:
                continue
            if actual in wanted:
                return actual
            converted = sharing.digest(sharing.thumbnail(raw))
            if converted in wanted:
                return converted
        except (OSError, ImageError):
            continue
    return None


class Plan:
    def __init__(self, library, db, source):
        self.db = db
        self.root = library.archive
        self.source = source
        self.sql, self.copy_sql, self.writes = [], [], {}
        self.summary = {"new": 0, "known": 0, "pictures": 0, "conflicts": [], "items": [], "names": []}
        self.summary.update(folders=0, labels=0, versions=0, ratings=0, enlarged=0, existing_labels=[], repairs=[], repair_backups=[], kept=[],
                            mcc_films=[])
        self.repairs = {}
        self.ids, self.names = {}, {}
        self.pack = "pack" in source.manifest
        self.entries()
        if self.pack and packs.plan_import(self) in ("older", "same"):
            return
        self.folders()
        self.labels()
        self.groups()

    def add(self, query, *params):
        self.sql.append((query, params))

    def add_copy(self, query, *params):
        self.copy_sql.append((query, params))

    def conflict(self, name, field, **details):
        self.summary["conflicts"].append({"name": name, "field": field, **details})

    def originals(self, key, raw):
        whole, damaged, missing = False, None, False
        for row in self.db.execute("SELECT * FROM originals WHERE entry_id = ?", (key,)):
            relative, expected = row["relative_path"], row["raw_digest"]
            check = self.source.originals.get((key, relative, expected))
            path = self.root / relative
            if check is None or path.resolve() != path or check[0] != file_identity(path):
                raise LibraryError("import_expired")
            if check[1] == expected:
                whole = True
            elif expected == raw and check[0] is not None:
                damaged = (relative, *check)
            elif expected == raw:
                missing = True
        return whole, damaged, missing

    def entries(self):
        existing = {row["digest"]: row for row in self.db.execute(
            "SELECT e.*, r.rating FROM entries e LEFT JOIN entry_ratings r ON e.id = r.entry_id")}
        photos = defaultdict(list)
        self.large_files, self.package_views = {}, {self.source.files[name].digest for name in self.source.large.values()}
        self.preview_digests = defaultdict(set)
        self.picture_files = defaultdict(dict)
        for shot, path, digest in self.db.execute("SELECT shot_id, path, digest FROM screenshot_files"):
            self.picture_files[shot][path] = digest
        for shot, digest in self.db.execute("SELECT shot_id, digest FROM screenshot_previews"):
            self.preview_digests[shot].add(digest)
        for row in self.db.execute("""SELECT s.*, t.digest AS thumbnail_digest, v.relative_path AS medium, g.width, g.height,
                    o.relative_path AS kept_original
                FROM screenshots s LEFT JOIN screenshot_thumbnails t ON t.shot_id=s.id AND t.path=s.thumbnail_path
                LEFT JOIN screenshot_variants v ON v.shot_id=s.id AND v.name='960'
                LEFT JOIN screenshot_variants g ON g.shot_id=s.id AND g.name='gr'
                LEFT JOIN screenshot_variants o ON o.shot_id=s.id AND o.name='original'"""):
            photos[row["entry_id"]].append(row)
        for item in self.source.manifest["entries"]:
            self.source.check()
            n, meta = item["id"], item["metadata"]
            row = existing.get(meta["digest"])
            key = self.ids[n] = row["id"] if row else self.source.key("entry", n)
            name = self.names[n] = meta["name"] or f"#{n}"
            self.summary["known" if row else "new"] += 1
            self.summary["items"].append({"name": name, "kind": item["kind"], "game": item["game"], "known": bool(row)})
            if row:
                old = json.loads(row["metadata"])
                if (old.get("game", "Halo3"), old.get("kind", "map")) != (item["game"], item["kind"]) or not ENTRY_ID.fullmatch(key):
                    raise LibraryError("import_mismatch")
            else:
                self.add("INSERT INTO entries (id, digest, metadata, archived_at) VALUES (?, ?, ?, ?)",
                         key, meta["digest"], json.dumps(meta), self.source.date)
            held, damaged, missing = self.originals(key, meta["raw_digest"]) if row else (False, None, False)
            available = held
            if not held or damaged or missing:
                file = meta["raw_digest"] + sharing.SUFFIX[item["kind"]]
                path = f"files/{key}/{file}"
                obstacle = self.root / path
                reuse = self.source.alternatives.get(path)
                if reuse and (file_identity(obstacle) != reuse[0] or obstacle.resolve() != obstacle):
                    raise LibraryError("import_expired")
                if row and not reuse and obstacle.exists() and (not damaged or self.root / damaged[0] != obstacle):
                    with file_errors(obstacle):
                        require_repairable(obstacle, file_identity(obstacle))
                    self.conflict(name, "original", path=str(obstacle))
                else:
                    if reuse:
                        if damaged:
                            self.summary["kept"].append(str(self.root / damaged[0]))
                        self.add("DELETE FROM file_hashes WHERE path = ?", str(obstacle))
                    elif damaged:
                        if self.source.files[item["file"]].digest != meta["raw_digest"]:
                            raise LibraryError("import_mismatch")
                        self.repairs[path] = damaged
                        old_path = self.root / damaged[0]
                        if old_path != obstacle and old_path.stem != meta["raw_digest"]:
                            self.summary["kept"].append(str(old_path))
                        self.summary["repair_backups"].append(str(backup_path(self.root, old_path, damaged[2])))
                    if row:
                        self.summary["repairs"].append(name)
                    available = True
                    if not reuse:
                        self.writes[path] = item["file"]
                    # Keep local names and dates. The package knows only a generated file name.
                    self.add("""INSERT INTO originals VALUES (?, ?, ?, ?, NULL)
                                ON CONFLICT(entry_id, raw_digest) DO UPDATE SET relative_path=excluded.relative_path""",
                             key, meta["raw_digest"], path, file)
            if row and available and item["kind"] == "film":
                originals = self.db.execute("SELECT relative_path FROM originals WHERE entry_id = ?", (key,))
                sources = self.db.execute("SELECT source_kind FROM sources WHERE entry_id = ?", (key,))
                if "mcc" not in places_of(old, originals, sources):
                    self.summary["mcc_films"].append(name)
                    old["imported_mcc"] = True
                    self.add("UPDATE entries SET metadata = ? WHERE id = ?", json.dumps(old), key)
            # Supplement missing images but leave personal ratings, labels and groups as the recipient arranged them.
            if self.pack and row:
                self.screenshots(key, item["pictures"], photos[key])
                if item["rating"] is not None and row["rating"] != item["rating"]:
                    self.conflict(name, "rating")
                continue
            if item["rating"] is not None:
                if not row or row["rating"] is None:
                    self.add("INSERT INTO entry_ratings VALUES (?, ?)", key, item["rating"])
                    self.summary["ratings"] += 1
                elif row["rating"] != item["rating"]:
                    self.conflict(name, "rating")
            self.screenshots(key, item["pictures"], photos[key])

    def large_file(self, row):
        """The checksum of a known picture's large file, None if nothing says it, and whether that file is whole, None if it
        cannot be read right now."""
        if row["id"] in self.large_files:
            return self.large_files[row["id"]]
        relative = row["relative_path"]
        expected, whole = self.picture_files[row["id"]].get(relative), False
        if (self.root / relative).is_file():
            try:
                data = sharing.read_file(self.root, relative, 64 * 1024 * 1024)
                actual = sharing.digest(data)
                if expected:
                    whole = actual == expected
                else:
                    if actual not in self.package_views:  # those were decoded already
                        decode(data)
                    expected, whole = actual, True
            except ImageError:
                pass
            except OSError:
                whole = None
        self.large_files[row["id"]] = expected, whole
        return expected, whole

    def large_wanted(self, row, path, absent):
        """Whether a known picture takes the package's large view: it came small from a package, or its own large file is gone
        or broken. Everything else stays as it is, whatever the package says: a whole picture of one's own is never replaced.
        absent: its card file is gone or broken. A narrow picture has one file for every size, and then all of it is gone."""
        relative = row["relative_path"]
        if path not in self.source.large:
            return False
        if relative == row["thumbnail_path"]:
            # WHFM keeps a checksum in screenshot_files for what it made itself, and none for what came small from a package.
            return absent or (row["filename"] == "preview.webp" and not row["kept_original"] and relative not in self.picture_files[row["id"]]
                    and max(row["width"] or 0, row["height"] or 0) <= sharing.SMALL_EDGE)
        _, whole = self.large_file(row)
        if whole is None:
            self.summary.setdefault("unchecked", []).append(str(self.root / relative))
        elif not whole and (self.root / relative).is_file():
            self.summary["kept"].append(str(self.root / relative))
            self.add("INSERT OR IGNORE INTO protected_images VALUES (?)", relative)
        return whole is False

    def add_large(self, key, path, row):
        """Beside the small file, which stays for the cards. Nothing is removed."""
        name = self.source.large[path]
        target = f"images/{key}/{self.source.key('large', (path, row['id']))}-gr.webp"
        self.writes[target] = name
        self.add("UPDATE screenshots SET relative_path=? WHERE id=?", target, row["id"])
        medium = row["medium"]
        shared = not medium or medium in (row["relative_path"], row["thumbnail_path"]) or not (self.root / medium).is_file()
        for size in ("gr", "960") if shared else ("gr",):
            self.add("INSERT OR REPLACE INTO screenshot_variants VALUES (?, ?, ?, ?, ?)",
                     row["id"], size, target, *self.source.pictures[name])
        self.add("INSERT OR REPLACE INTO screenshot_files VALUES (?, ?, ?)", row["id"], target, self.source.files[name].digest)
        self.summary["enlarged"] += 1

    def same_small(self, paths):
        """{checksum of a small picture: {checksum of its large view, or None: path}}. Two screenshots can differ in a detail and
        still look exactly the same when small."""
        found = defaultdict(dict)
        for path in paths:
            view = self.source.large.get(path)
            found[self.source.files[path].digest].setdefault(view and self.source.files[view].digest, path)
        for same in found.values():
            if len(same) > 1:
                same.pop(None, None)
        return found

    def pair(self, rows, same):
        """Which of these pictures of the package each known one is, as [(path, known one)]: by its large file, the rest in
        order. Also returns the paths of those that are new."""
        def possible(view, row):
            # The same small file comes from the same encoder, which makes the same large one from the same screenshot. So
            # another large file of the same size is another screenshot; one of another size can be the same.
            if view is None or row["relative_path"] == row["thumbnail_path"] or self.large_file(row)[0] in (None, view):
                return True
            return (row["width"], row["height"]) != self.source.pictures[self.source.large[same[view]]]

        pairs, taken = [], set()
        exact = lambda known: None not in same and self.large_file(known[0])[0] in same
        for known in sorted(rows, key=exact, reverse=True):
            row = known[0]
            fitting = [self.large_file(row)[0]] if exact(known) else [view for view in same if possible(view, row)]
            if fitting:
                view = next((view for view in fitting if view not in taken), fitting[0])
                taken.add(view)
                pairs.append((same[view], known))
        return pairs, [path for view, path in same.items() if view not in taken]

    def screenshots(self, key, paths, local):
        if not paths:
            return
        wanted = {self.source.files[p].digest for p in paths}
        # Either size of a picture names it. Everything below goes by the small one.
        views = {self.source.files[view].digest: self.source.files[p].digest for p in paths if (view := self.source.large.get(p))}
        missing, owners = defaultdict(list), defaultdict(list)
        for row in local:
            thumb, large = row["thumbnail_path"], row["relative_path"]
            absent = not (self.root / thumb).is_file()
            known = self.preview_digests[row["id"]] & wanted
            if row["thumbnail_digest"] in wanted:
                known.add(row["thumbnail_digest"])
            known.update(views[digest] for digest in self.picture_files[row["id"]].values() if digest in views)
            if not known:
                sources = [thumb, large]
                if row["medium"]:
                    sources.append(row["medium"])
                checksums = dict(self.picture_files[row["id"]])
                if row["thumbnail_digest"]:
                    checksums[thumb] = row["thumbnail_digest"]
                digest = matches_picture(self.root, sources, wanted | views.keys(), checksums)
                if digest:
                    known.add(views.get(digest, digest))
            if not known:
                continue
            if not absent:
                try:
                    data = sharing.read_file(self.root, thumb, 64 * 1024 * 1024)
                    actual = sharing.digest(data)
                    if not row["thumbnail_digest"]:
                        decode(data)
                    elif actual != row["thumbnail_digest"]:
                        raise ImageError("changed_image")
                except ImageError:
                    absent = True
                    self.summary["kept"].append(str(self.root / thumb))
                    self.add("INSERT OR IGNORE INTO protected_images VALUES (?)", thumb)
                except OSError:
                    self.summary.setdefault("unchecked", []).append(str(self.root / thumb))
                    for digest in known:
                        owners[digest].append((row, False, False))
                    continue
            # Prefer the last verified card file over any older fallback aliases.
            current = {row["thumbnail_digest"]} if row["thumbnail_digest"] in known else known
            for digest in sorted(known):
                if absent and digest in current:
                    missing[digest].append(row)
                owners[digest].append((row, absent, digest in current))
        enlarge, new = defaultdict(list), set()
        for digest, same in self.same_small(paths).items():
            pairs, unknown = self.pair(owners[digest], same)
            new.update(unknown)
            for path, (row, absent, current) in pairs:
                if current:
                    enlarge[path].append((row, absent))
        repaired, enlarged = set(), set()
        for path in paths:
            self.source.advance(2 if path in self.source.large else 1)
            digest = self.source.files[path].digest
            for row in missing.pop(digest, ()):
                saved = row["id"]
                if saved in repaired:
                    continue
                repaired.add(saved)
                # Different local originals can have identical thumbnails. Repair every known owner.
                shot = self.source.key("shot", (path, saved))
                target = f"images/{key}/{shot}-gr.webp"
                self.writes[target] = path
                if row["thumbnail_path"] == row["relative_path"]:
                    self.add("UPDATE screenshots SET thumbnail_path=?, relative_path=? WHERE id=?", target, target, saved)
                else:
                    self.add("UPDATE screenshots SET thumbnail_path=? WHERE id=?", target, saved)
                self.add("UPDATE screenshot_variants SET relative_path=?, width=?, height=? WHERE shot_id=? AND relative_path=?",
                         target, *self.source.pictures[path], saved, row["thumbnail_path"])
                self.add("INSERT OR REPLACE INTO screenshot_variants VALUES (?, '480', ?, ?, ?)",
                         saved, target, *self.source.pictures[path])
                self.add("INSERT OR REPLACE INTO screenshot_thumbnails VALUES (?, ?, ?)", saved, target, digest)
                self.add("INSERT OR IGNORE INTO screenshot_previews VALUES (?, ?)", saved, digest)
                self.summary["pictures"] += 1
            for row, absent in enlarge[path]:
                if row["id"] not in enlarged and self.large_wanted(row, path, absent):
                    enlarged.add(row["id"])
                    self.add_large(key, path, row)
                    self.summary["pictures"] += not absent
            if path not in new:
                continue
            view = self.source.large.get(path)
            shot = self.source.key("shot", path)
            # Both files keep the one name that a restart after an interruption knows, also in an older version.
            target = large = f"images/{key}/{shot}-gr.webp"
            self.writes[target] = path
            if view:
                large = f"images/{key}/{self.source.key('large', (path, shot))}-gr.webp"
                self.writes[large] = view
                self.add("INSERT INTO screenshot_files VALUES (?, ?, ?)", shot, large, self.source.files[view].digest)
            self.add("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)", shot, key, large, target, "preview.webp", self.source.date)
            self.add("INSERT INTO screenshot_thumbnails VALUES (?, ?, ?)", shot, target, digest)
            self.add("INSERT INTO screenshot_previews VALUES (?, ?)", shot, digest)
            for size, file, name in (("gr", large, view or path), ("960", large, view or path), ("480", target, path)):
                self.add("INSERT INTO screenshot_variants VALUES (?, ?, ?, ?, ?)", shot, size, file, *self.source.pictures[name])
            self.summary["pictures"] += 1

    def folders(self):
        existing = {(r["kind"], r["name"].casefold()): r for r in self.db.execute(
            "SELECT f.id, f.name, f.kind, d.color, c.cover_id FROM folders f "
            "LEFT JOIN folder_details d ON d.folder_id = f.id LEFT JOIN folder_covers c ON c.folder_id = f.id")}
        assigned = dict(self.db.execute("SELECT entry_id, folder_id FROM entry_folders"))
        allowed = folder_games(self.db)
        for index, folder in enumerate(self.source.manifest["folders"]):
            name, kind, color = folder["name"], folder["kind"], folder["color"]
            self.summary["names"].append(name)
            row = existing.get((kind, name.casefold()))
            # A pack never touches somebody's own folder that only has the same name. One of its maps in there says that it is
            # the same folder, as after importing that map alone: then the new ones join it. An empty one holds nothing to protect.
            filled = self.pack and row and row["id"] in assigned.values()  # then its color and picture stay as well
            if filled and not any(assigned.get(self.ids[n]) == row["id"] for n in folder["entries"]):
                self.conflict(name, "folder")
                continue
            key = row["id"] if row else self.source.key("folder", index)
            games = sorted(folder.get("games", []))
            local_games = allowed.get(key, []) if row else games
            if row and local_games != games:
                self.conflict(name, "games")
            members = []
            for n in folder["entries"]:
                entry = self.ids[n]
                game = self.source.manifest["entries"][n - 1]["game"]
                # A new folder brings its old members along, including ones from before its game restriction.
                if self.pack and self.summary["items"][n - 1]["known"]:
                    if not row or assigned.get(entry) != key:
                        self.conflict(self.names[n], "folder")
                elif assigned.get(entry) == key or entry not in assigned and (not row or not local_games or game in local_games):
                    members.append(entry)
                else:
                    self.conflict(self.names[n], "folder")
            if not members:
                if folder["cover"]:
                    self.source.advance(2 if folder["cover"] in self.source.large else 1)
                continue
            if not row:
                self.add("INSERT INTO folders VALUES (?, ?, ?, ?)", key, kind, name, self.source.date)
                for game in games:
                    self.add("INSERT INTO folder_games VALUES (?, ?)", key, game)
            if color and not filled:
                if not row or not row["color"]:
                    self.add("INSERT INTO folder_details VALUES (?, '', ?) ON CONFLICT(folder_id) DO UPDATE SET color=excluded.color", key, color)
                elif color != row["color"]:
                    self.conflict(name, "color")
            for entry in members:
                if entry not in assigned:
                    self.add("INSERT INTO entry_folders VALUES (?, ?)", entry, key)
                    self.summary["folders"] += 1
            cover = folder["cover"]
            if cover is None:
                continue
            old = row and row["cover_id"]
            lost = old and not (self.root / f"folder-images/{old}.webp").is_file()
            if filled and not lost:
                self.source.advance(2 if cover in self.source.large else 1)
                continue
            # A folder has one file for its picture, so the large view takes the small one's place.
            view = self.source.large.get(cover, cover)
            if old and not lost and not self.small_cover(old, cover, view):
                wanted = {self.source.files[cover].digest, self.source.files[view].digest}
                if matches_picture(self.root, [f"folder-images/{old}.webp"], wanted) not in wanted:
                    self.conflict(name, "cover")
            else:
                cover_id = self.source.key("cover", cover)
                self.writes[f"folder-images/{cover_id}.webp"] = view
                if old:
                    self.add("INSERT OR IGNORE INTO retired_covers VALUES (?)", old)
                    self.add("UPDATE folder_covers SET cover_id=? WHERE folder_id=?", cover_id, key)
                    self.summary["enlarged"] += not lost
                else:
                    self.add("INSERT INTO folder_covers VALUES (?, ?)", key, cover_id)
                self.summary["pictures"] += 1
            self.source.advance(2 if cover in self.source.large else 1)

    def small_cover(self, cover_id, cover, view):
        """Whether the folder shows exactly the package's small picture, while the package has the large one as well."""
        try:
            return view != cover and sharing.digest(sharing.read_file(
                self.root, f"folder-images/{cover_id}.webp", sharing.MAX_PREVIEW)) == self.source.files[cover].digest
        except OSError:
            return False

    def labels(self):
        existing = {r["name"].casefold(): r for r in self.db.execute("SELECT * FROM labels")}
        present = {tuple(r) for r in self.db.execute("SELECT label_id, entry_id FROM entry_labels")}
        plain = {r[0] for r in self.db.execute("SELECT label_id FROM plain_labels")}
        labels = self.source.manifest["labels"]
        on_maps = set()
        if self.pack:
            maps = {key for key, metadata in self.db.execute("SELECT id, metadata FROM entries WHERE id IN (SELECT entry_id FROM entry_labels)")
                    if json.loads(metadata).get("kind", "map") == "map"}
            on_maps = {label for label, entry in present if entry in maps}
        extra = self.source.gallery_label
        if extra is not None and extra["name"].casefold() not in {label["name"].casefold() for label in labels}:
            labels = [*labels, {**extra, "entries": [1]}]
        for label in labels:
            name = label["name"]
            self.summary["names"].append(name)
            local = existing.get(name.casefold())
            if self.pack:
                # As with folders: the new ones join a label of this name that a map of the pack already has, or that no map
                # has yet, as after importing a game type of the same list alone. A list is somebody's own selection. A label
                # that is none only describes, and two packs can share it, so the new ones always get that.
                has = {n for n in label["entries"] if local and (local["id"], self.ids[n]) in present}
                describes = local and local["id"] in plain and not label.get("as_list", True)
                if (local and not describes and local["id"] in on_maps
                        and not any(self.source.manifest["entries"][n - 1]["kind"] == "map" for n in has)):
                    self.conflict(name, "label")
                    continue
                numbers = [n for n in label["entries"] if not self.summary["items"][n - 1]["known"]]
                if len(set(numbers) | has) != len(label["entries"]):
                    self.conflict(name, "label")
                if not numbers:
                    continue
                label = {**label, "entries": numbers}
            before = self.summary["labels"]
            as_list = label.get("as_list", True)
            if local:
                key = local["id"]
                if as_list != (key not in plain):
                    self.conflict(name, "list")
            else:
                key = self.source.key("label", name)
                self.add("INSERT INTO labels VALUES (?, ?, ?)", key, name, self.source.date)
                if not as_list:
                    self.add("INSERT INTO plain_labels VALUES (?)", key)
            if extra is not None and name.casefold() == extra["name"].casefold():
                self.summary["gallery_label"] = {"name": local["name"] if local else name,
                                                 "as_list": key not in plain if local else as_list}
            for n in label["entries"]:
                if (key, self.ids[n]) not in present:
                    self.add("INSERT INTO entry_labels VALUES (?, ?)", key, self.ids[n])
                    self.summary["labels"] += 1
            if local and self.summary["labels"] > before:
                self.summary["existing_labels"].append({"name": local["name"], "count": self.summary["labels"] - before})

    def groups(self):
        # Names alone are ambiguous. Extend a local group only when shared entries identify it.
        current = {row["entry_id"]: row for row in self.db.execute(
            "SELECT m.*, g.name, g.game FROM map_versions m JOIN version_groups g ON m.group_id = g.id")}
        parents = {key: row["parent_id"] for key, row in current.items()}
        positions = dict(self.db.execute("SELECT entry_id, position FROM version_order"))
        last = {}
        for key, pos in positions.items():
            group_id = current[key]["group_id"]
            last[group_id] = max(last.get(group_id, -1), pos)
        changed = set()
        existing = {(r["game"], r["name"].casefold()) for r in current.values()} if self.pack else set()
        for index, group in enumerate(self.source.manifest["groups"]):
            name, members = group["name"], group["entries"]
            self.summary["names"].append(name)
            game = self.source.manifest["entries"][members[0]["id"] - 1]["game"]
            if self.pack and ((game, name.casefold()) in existing or
                              any(self.summary["items"][m["id"] - 1]["known"] for m in members)):
                self.conflict(name, "group")
                continue
            known = [row for member in members if (row := current.get(self.ids[member["id"]])) and row["game"] == game]
            options = {row["group_id"] for row in known}
            if len(options) > 1:
                options = {row["group_id"] for row in known if row["name"] == name}
            group_id = next(iter(options)) if len(options) == 1 else self.source.key("group", index)
            if len(options) == 1 and any(row["group_id"] == group_id and row["name"] != name for row in known):
                self.conflict(name, "group")
            accepted = {}
            local = len(options) == 1
            by_number = {member["id"]: member for member in members}
            order = group.get("order")
            # A local manual order takes precedence. New members join at the end in origin order.
            numbers = order or (origins_first(by_number) if group_id in last else by_number)
            for number in numbers:
                member = by_number[number]
                n, label = member["id"], member["designation"]
                key = self.ids[n]
                row = current.get(key)
                if row and row["group_id"] != group_id:
                    self.conflict(self.names[n], "group")
                    continue
                if not accepted and len(options) != 1:
                    self.add("INSERT INTO version_groups VALUES (?, ?, ?)", group_id, game, name)
                accepted[n] = member["parent"]
                if not row:
                    self.add("INSERT INTO map_versions (entry_id, group_id, designation) VALUES (?, ?, ?)", key, group_id, label)
                    if group_id in last:  # place_joining_version appends the new row
                        last[group_id] += 1
                        positions[key] = last[group_id]
                    changed.add(key)
                elif label and row["designation"] != label:
                    if row["designation"]:
                        self.conflict(self.names[n], "designation")
                    else:
                        self.add("UPDATE map_versions SET designation = ? WHERE entry_id = ?", label, key)
                        changed.add(key)
            if not local and order:
                for pos, n in enumerate(accepted):
                    self.add("INSERT INTO version_order VALUES (?, ?)", self.ids[n], pos)
            elif local and len(accepted) > 1:
                current_order = sorted(accepted, key=lambda n: positions[self.ids[n]]) if group_id in last else []
                if current_order != ([n for n in order if n in accepted] if order else []):
                    self.conflict(name, "order")
            # Never override a local origin or reverse a manual order. A local branch can make an incoming link cyclic.
            for n, parent in accepted.items():
                if parent is None:
                    continue
                key, desired = self.ids[n], self.ids[parent]
                if parents.get(key) == desired:
                    continue
                if (parent not in accepted or parents.get(key) or cyclic(parents, key, desired) or
                        key in positions and positions[desired] >= positions[key]):
                    self.conflict(self.names[n], "parent")
                    continue
                parents[key] = desired
                self.add("UPDATE map_versions SET parent_id = ? WHERE entry_id = ?", desired, key)
                changed.add(key)
        self.summary["versions"] = len(changed)


def origins_first(members):
    """Append older-package members to a manual order with each origin before its children."""
    placed = set()
    for number in members:
        chain = []
        while number is not None and number not in placed:
            placed.add(number)
            chain.append(number)
            number = members[number]["parent"]
        yield from reversed(chain)


def cyclic(parents, key, parent):
    visited = {key}
    while parent is not None:
        if parent in visited:
            return True
        visited.add(parent)
        parent = parents.get(parent)
    return False


def move_new(source, target):
    """Move within the library, never replacing an intervening file."""
    if os.name == "nt":
        source.rename(target)
    else:
        os.link(source, target)
        source.unlink()


def restore_verified(backup, path, identity, digest):
    """Restore only the verified backup, without replacing an intervening destination."""
    if backup.resolve() != backup or path.resolve() != path:
        raise OSError("redirected backup")
    if os.name == "nt":
        from .transfer import rename_verified
        rename_verified(backup, path, identity, digest)
    else:
        check_published(backup, identity)
        os.link(backup, path, follow_symlinks=False)
        if not finish_committed_part(backup, path, identity[1], digest, lambda: True):
            raise OSError("backup changed during restore")


def finish_repair(path, backup, digest, repair, recovered=None):
    """A same-name repair saved the old file before publishing. A .film stays in place until commit."""
    relative, identity, damaged = repair
    if not isinstance(identity, (list, tuple)) or len(identity) != 5:
        return
    old = path.parents[2] / relative
    if (old not in (path, path.with_suffix(".film"), path.with_suffix(".mov")) or path.stem != digest or path.resolve() != path or
            not re.fullmatch(r"[0-9a-f]{64}", digest) or damaged == digest):
        return
    if old != path:
        if file_identity(old) == tuple(identity):
            permanent = preserve_displaced(path.parents[2], old, tuple(identity), damaged, backups=recovered)
            if not remove_checked(old, tuple(identity), damaged, [permanent], film=(path, digest)):
                raise OSError("old film still needs verification")
        return
    saved = file_identity(backup)
    if not saved or backup.resolve() != backup or not same_after_rename(backup, saved, identity):
        return
    published = file_identity(path)
    if published and digest_file(path) != digest:
        return
    actual = digest_file(backup)
    if actual != digest and (actual != damaged or not same_after_rename(backup, saved, identity, 4)):
        return
    if file_identity(backup) != saved or file_identity(path) != published:
        return
    if published:
        survivors = [(path, published, digest)]
        if actual == damaged:
            survivors.append(preserve_displaced(path.parents[2], old, saved, damaged, source=backup, backups=recovered))
        remove_checked(backup, saved, actual, survivors)
    else:
        restore_verified(backup, path, saved, actual)


def checked_copy(path, check=None):
    """Distinguish a missing copy from one we cannot judge until the next opening."""
    if path.resolve() != path:
        raise OSError("redirected file")
    identity = file_identity(path)
    actual = None
    if identity:
        actual = digest_file(path, check) if check else digest_file(path)
    if file_identity(path) != identity:
        raise OSError("file changed while reading")
    return identity, actual


def deletion_originals(db, entry_id):
    """Use one inventory for preserving shared variants and for final removal, including blocked cleanup."""
    rows = db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id=?", (entry_id,)).fetchall()
    result = [(r[0], r[1]) for r in rows]
    for name, raw in db.execute("SELECT relative_path, candidate FROM padding_checks WHERE entry_id=?", (entry_id,)):
        if (valid_destination(name, raw) and name.startswith(f"files/{entry_id}/") and name.endswith((".mvar", ".bin"))
                and not db.execute("SELECT 1 FROM originals WHERE relative_path=?", (name,)).fetchone()):
            result.append((name, raw))
    return result


class Recovery:
    """Match complete copies to committed entries, even if a rename beat the catalog commit."""
    def __init__(self, root, db):
        self.root, self.db = root, db
        self.healed = set()
        self.backups = set()
        self.recovered = []
        self.kept = set()
        self.image_paths = set()
        self.image_journals = set()
        self.image_paths_unknown = False
        self.deletion_checks = {}
        self.deleting_originals = {}
        self.required = defaultdict(set)
        self.survivors = {}
        self.originals = defaultdict(list)
        self.variants = defaultdict(dict)
        self.sizes = set()
        self.indexed = False

    def index(self):
        """Read the catalog once per recovery or deletion."""
        if self.indexed:
            return
        for relative, raw in self.db.execute("SELECT relative_path, raw_digest FROM originals"):
            self.originals[raw].append(relative)
        for key, digest, metadata in self.db.execute("SELECT id, digest, metadata FROM entries"):
            saved = json.loads(metadata)
            self.sizes.add(saved.get("size"))
            if saved.get("kind") in ("map", "gametype") and saved.get("format") != "reclaimer":
                self.variants[saved.get("game", "Halo3")][digest] = (key, sharing.SUFFIX[saved["kind"]])
        self.indexed = True

    def registered(self, path, digest):
        """Use the host filesystem's spelling rules for journal and catalog paths alike."""
        return any(path == self.root / name for name in self.originals.get(digest, ()))

    def restore(self, part, digest, relative, new_entry=None):
        path = self.root / relative
        if path.parent.parent != self.root / "files" or not ENTRY_ID.fullmatch(path.parent.name):
            raise OSError("unrecognized recovery destination")
        current, actual = checked_copy(path)
        previous = None
        if not valid_destination(relative, digest):
            if (new_entry or not self.registered(path, digest) or path.suffix.lower() not in (".mvar", ".bin")
                    or not re.fullmatch(r"[a-f0-9]{64}", digest)):
                raise OSError("unrecognized recovery destination")
            if actual == digest:
                self.healed.add(relative)
                return
            # Preserve the old catalog file. Only a canonical destination can be replayed by the journal.
            previous, new_entry = relative, path.parent.name
            path = path.with_name(digest + path.suffix.lower())
            relative = path.relative_to(self.root).as_posix()
            current, actual = checked_copy(path)
        # Keep the source until every matching path is whole. An interruption here is itself recoverable.
        with ExitStack() as temporary, ExitStack() as rollback, ExitStack() as held:
            stage = None
            if actual != digest:
                if new_entry and current:
                    raise LibraryError("import_occupied", path=str(path))
                stage = Staging(self.root, temporary, archive_handles=held)
                if current:
                    stage.repairs[path] = (relative, current, actual)
                staged = stage.folder / "0.whfm-part"
                if copy_file(part, staged, None, lambda opened: stage.track(staged, opened, digest)) != digest:
                    raise OSError("part changed while copying")
                stage.ready.append((staged, path, digest))
                stage.remember_destinations()
                stage.publish(rollback)
            if new_entry:
                if previous:
                    self.db.execute("UPDATE originals SET relative_path=? WHERE entry_id=? AND raw_digest=? AND relative_path=?",
                                    (relative, new_entry, digest, previous))
                else:
                    self.db.execute("INSERT INTO originals VALUES (?, ?, ?, ?, NULL)", (new_entry, digest, relative, path.name))
            if stage or new_entry:
                self.db.execute("DELETE FROM file_hashes WHERE path = ?", (str(path),))
                if stage:
                    stage.verify_archive()
                self.db.commit()
                rollback.pop_all()
                if stage:
                    stage.committed = True
                    stage.check_committed()
                    self.recovered.extend(stage.backups)
                if new_entry:
                    if previous:
                        self.originals[digest].remove(previous)
                    self.originals[digest].append(relative)
        if stage and checked_copy(path)[1] != digest:
            raise OSError("incomplete recovery")
        self.healed.add(relative)

    def remember_file(self, path):
        """Only files already here may be considered by subsequent cleanup passes."""
        if path not in self.deletion_checks:
            try:
                self.deletion_checks[path] = file_identity(path, follow_symlinks=False)
            except (OSError, RuntimeError):
                self.deletion_checks[path] = None

    def plan_removals(self, deleting, confirmed):
        """Bind even absent originals before any shared-copy work, including absent directories."""
        self.deleting_originals = {key: deletion_originals(self.db, key) for key in deleting}
        self.confirmed = {}
        for key, originals in self.deleting_originals.items():
            for name, raw in originals:
                path = self.root / name
                if confirmed is None:
                    self.remember_file(path)
                    continue
                if path not in confirmed[key]:
                    raise LibraryError("delete_changed")
                identity, status = confirmed[key][path]
                self.confirmed[path] = (raw, identity, status)
                self.deletion_checks[path] = identity if status in ("original", "verified") else None

    def check_removals(self, mcc, mcc_root):
        """A returned or replaced copy needs a new question, even if its bytes are identical."""
        # Finish slow content checks first, then compare the identities and absences together.
        sources = {}
        for path, raw in mcc.items():
            try:
                if not own_mcc_file(path, mcc_root):
                    raise LibraryError("delete_changed")
                identity, actual = checked_copy(path)
                if not identity or actual != raw:
                    raise LibraryError("delete_changed")
                sources[path] = identity
            except (OSError, RuntimeError) as error:
                raise LibraryError("delete_changed") from error
        for path, (raw, identity, status) in self.confirmed.items():
            if status in ("verified", "changed") and padding_status(path, raw) != (identity, status):
                raise LibraryError("delete_changed")
        for path, identity in sources.items():
            try:
                if file_identity(path, follow_symlinks=False) != identity or not own_mcc_file(path, mcc_root):
                    raise LibraryError("delete_changed")
            except (OSError, RuntimeError) as error:
                raise LibraryError("delete_changed") from error
        for path, (_, identity, status) in self.confirmed.items():
            if status == "unreadable":
                continue  # never a removal target
            try:
                if file_identity(path, follow_symlinks=False) != identity:
                    raise LibraryError("delete_changed")
            except (OSError, RuntimeError) as error:
                raise LibraryError("delete_changed") from error

    def shared_destinations(self, deleting, unresolved):
        """Check the whole selection before copying or changing any survivor."""
        destinations = {}
        self.index()
        kinds = {key: (game, suffix) for game, variants in self.variants.items() for key, suffix in variants.values()}
        survivors = {key: kind for key, kind in kinds.items() if key not in deleting}
        for key in deleting:
            if key not in kinds or not ENTRY_ID.fullmatch(key):
                continue
            game, suffix = kinds[key]
            possible = [other for other, (title, ext) in survivors.items() if title != game and ext == suffix]
            if not possible:
                continue
            # Missing and redirected directories cannot authorize a later removal.
            planned = {}
            for relative, _ in self.deleting_originals[key]:
                source = self.root / relative
                planned[source] = self.deletion_checks[source]
                self.deletion_checks[source] = None
            # A different download trailer gives an interrupted repair a different name. The catalog
            # alone cannot tell us which originals have already been published into the entry folder.
            directory = self.root / "files" / key
            try:
                if directory.resolve() != directory:
                    continue  # deletion leaves a redirected directory alone
                files = list(directory.iterdir())
            except FileNotFoundError:
                continue
            except (OSError, RuntimeError) as error:
                raise LibraryError("shared_original", path=str(directory)) from error
            # Deletion uses the catalog path. On Windows the spelling in a directory listing can differ,
            # and early catalogs did not require a checksum in the filename.
            sources = {}
            for relative, raw in self.deleting_originals[key]:
                source = self.root / relative
                if source.parent != directory or source in sources or not re.fullmatch(r"[a-f0-9]{64}", raw):
                    raise LibraryError("shared_original", path=str(source))
                sources[source] = raw
            for source in files:
                if source.suffix == suffix and valid_destination(source.relative_to(self.root).as_posix(), source.stem):
                    sources.setdefault(source, source.stem)
            for source, raw in sources.items():
                try:
                    identity, actual = checked_copy(source)
                    if actual != raw or not identity[2]:
                        continue
                    matches = self.matches(source, identity, raw)
                    if source in planned:
                        if (key, suffix) not in matches:
                            raise ValueError("unconfirmed catalog variant")
                        if planned[source] == identity:
                            self.deletion_checks[source] = identity
                except (OSError, ValueError, TypeError, RuntimeError, MemoryError, BufferError, OverflowError) as error:
                    # An unrelated intact game is no reason to block deletion of a locked file.
                    if all(self.whole_variant(other, suffix) for other in possible):
                        continue
                    raise LibraryError("shared_original", path=str(source)) from error
                if (key, suffix) not in matches:
                    continue
                for other, ext in matches:
                    if other not in survivors or ext != suffix:
                        continue
                    self.required[source].add(other)
                    if other in destinations or self.whole_variant(other, ext):
                        continue
                    if unresolved:
                        raise LibraryError("repair_unreadable", path=str(min(unresolved)))
                    relative = f"files/{other}/{raw}{ext}"
                    target = self.root / relative
                    row = self.db.execute("SELECT relative_path FROM originals WHERE entry_id=? AND raw_digest=?",
                                          (other, raw)).fetchone()
                    previous = row[0] if row else None
                    if previous and self.root / previous != target:
                        old = self.root / previous
                        if old.parent != target.parent:
                            raise LibraryError("shared_original", path=str(old))
                        with file_errors(old):
                            if file_identity(old):
                                self.kept.add(old)
                    with file_errors(target):
                        current, found = checked_copy(target)
                        if current and found != raw:
                            if not previous or self.root / previous != target:
                                raise LibraryError("import_occupied", path=str(target))
                            require_repairable(target, current)
                            backup_needed(backup_path(self.root, target, found), found)
                    destinations[other] = (source, relative, raw, previous, current, found)
        return destinations

    def prepare_shared(self, destinations, stage, rollback):
        """Publish the survivors together. The caller commits them together with the deletion."""
        for key, (source, relative, raw, previous, current, found) in destinations.items():
            target = self.root / relative
            if found != raw:
                if current:
                    stage.repairs[target] = (relative, current, found)
                part = stage.folder / f"{len(stage.ready)}.whfm-part"
                try:
                    with sharing.storage_errors():
                        if copy_file(source, part, opened=lambda opened: stage.track(part, opened, raw)) != raw:
                            raise LibraryError("shared_original", path=str(source))
                        verify_copy(part, stage.owned[part][0], raw)
                except OSError as error:
                    if isinstance(error, FileExistsError):
                        stage.unchecked.add(str(part))
                    raise LibraryError("shared_original", path=str(source)) from error
                except LibraryError as error:
                    if error.code == "share_space":
                        raise LibraryError("share_space", path=str(target)) from error
                    raise
                stage.ready.append((part, target, raw))
            if previous != relative:
                self.db.execute("""INSERT INTO originals VALUES (?, ?, ?, ?, NULL)
                                   ON CONFLICT(entry_id, raw_digest) DO UPDATE SET relative_path=excluded.relative_path""",
                                (key, raw, relative, target.name))
                if previous:
                    self.originals[raw].remove(previous)
                self.originals[raw].append(relative)
            self.db.execute("DELETE FROM file_hashes WHERE path = ?", (str(target),))
        if stage.ready:
            stage.remember_destinations()
            stage.publish(rollback)
        for key, (_, relative, raw, *_) in destinations.items():
            target = self.root / relative
            self.survivors[key] = (target, raw)
            with file_errors(target):
                if checked_copy(target)[1] != raw:
                    raise LibraryError("shared_original", path=str(target))
            self.healed.add(relative)

    def whole_variant(self, key, suffix):
        rows = self.db.execute("SELECT relative_path, raw_digest FROM originals WHERE entry_id = ?", (key,))
        unreadable = None
        for name, raw in rows.fetchall():
            path = self.root / name
            if path.parent != self.root / "files" / key or not re.fullmatch(r"[a-f0-9]{64}", raw):
                raise LibraryError("shared_original", path=str(path))
            try:
                identity, actual = checked_copy(path)
                if actual == raw and identity[2] and (key, suffix) in self.matches(path, identity, raw):
                    self.healed.add(name)
                    self.survivors[key] = (path, raw)
                    return True
            except (OSError, ValueError, RuntimeError, BufferError, OverflowError):
                unreadable = path  # another original of this entry may still be whole
        if unreadable:
            raise LibraryError("shared_original", path=str(unreadable))
        return False

    def remove_original(self, source, identity, expected, *, reference=None):
        survivors = []
        if reference:
            path, raw = reference
            survivors.append((path, file_identity(path), raw))
        for key in self.required.get(source, ()):
            if key not in self.survivors:
                return False
            path, raw = self.survivors[key]
            survivors.append((path, file_identity(path), raw))
        return remove_checked(source, identity, expected, survivors)

    def supply_variant(self, source, digest, key, suffix):
        if self.whole_variant(key, suffix):
            return
        relative = f"files/{key}/{digest}{suffix}"
        registered = self.registered(self.root / relative, digest)
        self.restore(source, digest, relative, None if registered else key)

    def possible_variant(self, part):
        """For parts of an unexpected size, skip large incomplete movies without reading the whole file."""
        if not self.variants:
            return False
        with part.open("rb") as stream:
            head = stream.read(HALO2_SIZE)
        if head.startswith(b"_blf"):
            # Reach variants can contain the Halo 3 movie tags inside chdr. Require the exact layout through flmh.
            layouts = [LAYOUT, ODST_FILM, *(megalo_film_layout(game)[:4] for game in MEGALO)]
            return not any(starts_with_chunks(head, layout) for layout in layouts)
        return "Halo2" in self.variants and variant_digest(head, "Halo2") in self.variants["Halo2"]

    def matches(self, part, identity, digest):
        """Local copies can exceed the sharing limit. Use a read-only view, also for long runs of padding."""
        with part.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as mapped:
            with memoryview(mapped) as data:
                if sharing.digest(data) != digest:
                    raise OSError("part changed while reading")
                matches = [entries.get(variant_digest(data, game)) for game, entries in self.variants.items()]
        if file_identity(part) != identity:
            raise OSError("part changed while reading")
        return [match for match in matches if match]

    def recover(self, part, published=None):
        identity = file_identity(part)
        if not identity or part.resolve() != part:
            return
        size = identity[2]
        if published:
            inode, expected = published
            if not same_number(part, identity[1], inode):
                return
            variant = bool(size and self.variants and part.suffix in (".mvar", ".bin"))
        else:
            variant = size > 0 and self.possible_variant(part)
            if not variant and size not in self.sizes and None not in self.sizes:
                return
        digest = digest_file(part)
        if file_identity(part) != identity:
            raise OSError("file changed while reading")
        if published and digest != expected:
            return
        # A conflict at one game must not keep another from recovering the same bytes.
        failure = None
        for relative in tuple(self.originals.get(digest, ())):
            if part == self.root / relative:
                self.healed.add(relative)
            else:
                try:
                    self.restore(part, digest, relative)
                except (OSError, RuntimeError, LibraryError) as error:
                    failure = error
        if variant:
            # MCC appends a different _fsm block on each download. The content can still be identical.
            for key, suffix in self.matches(part, identity, digest):
                try:
                    self.supply_variant(part, digest, key, suffix)
                except (OSError, RuntimeError, LibraryError) as error:
                    failure = error
        if failure is not None:
            raise failure  # Keep the shared source and journal until every destination is available.
        # A published original with no catalog row can be the last copy left after a rollback
        # failed and MCC dropped its recording. The scan reports it as an unlisted original.


def verified_part(part, identity, path, raw):
    """Return the digest of the bytes actually matched against an independent, verified original."""
    if part.resolve() != part or path.resolve() != path or file_identity(part) != identity:
        return False
    if not identity:
        return False
    before, digest = checked_copy(path)
    if digest != raw or identity[2] > before[2]:
        return False
    check_published(path, before)
    if identity[2] == before[2]:
        if digest_file(part) != raw:
            return False
        matched = raw
    else:
        # A playable recording can itself be the prefix of a longer file. Keep it.
        if identity[2] and recognizable_original(part, identity[2]):
            return False
        prefix = hashlib.sha256()
        with part.open("rb") as left, path.open("rb") as right:
            while data := left.read(sharing.CHUNK):
                if data != right.read(len(data)):
                    return False
                prefix.update(data)
        matched = prefix.hexdigest()
    check_published(path, before)
    return file_identity(part) == identity and part.resolve() == part and matched


# The names WHFM gives to copies it has not finished: a random one in MCC and Reclaimer, and a number in the folder of an
# import. Up to 0.29.9 the random one followed the name of the destination. Other programs' files can look like that as well,
# so those are only named.
PLACED_PART = re.compile(r"[0-9a-f]{32}(?:\.(?:mvar|bin|mov|film|json))?\.whfm-part")
STAGED_PART = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:mvar|bin|json))?\.whfm-part")
FIRST_BYTES = 4096  # of a file, enough to tell nearly all apart


def remove_known_parts(root, db, parts, own):
    """A leftover of an interrupted copy goes once everything in it also stands at the start of an original, or is a picture,
    that is whole in the library right now, by its stored checksum. Anything else could be the only copy, and a name that is
    not WHFM's own (own, one of the patterns above) somebody else's file. Returns what is left."""
    left, originals, pictures = [], None, {}
    for part in parts:
        try:
            if not own.fullmatch(part.name):
                raise OSError("not a name of WHFM")
            identity = file_identity(part, follow_symlinks=False)
            if not identity:
                continue
            if part.resolve() != part or not part.is_file() or part.lstat().st_nlink != 1:
                raise OSError("not a plain copy")
            with part.open("rb") as stream:
                start = stream.read(65536)
            if originals is None:
                # Read once for all parts: with many of both, a start would take minutes. Sizes and first bytes only rule
                # files out; remove_known_part reads what fits again.
                originals, registered = [], {root / name: raw for name, raw in db.execute("SELECT relative_path, raw_digest FROM originals")}
                disputed = {root / row[0] for row in db.execute("SELECT relative_path FROM unverified_images")}
                checksums = defaultdict(set)
                for name, raw in db.execute("SELECT path, digest FROM screenshot_files UNION SELECT path, digest FROM screenshot_thumbnails"):
                    checksums[root / name].add(raw)
                for path in registered.keys() | referenced_paths(root, db) & checksums.keys() - disputed:
                    try:
                        size = path.lstat().st_size
                        if path in registered:
                            with path.open("rb") as stream:
                                originals.append((size, stream.read(FIRST_BYTES), path, registered[path]))
                        else:
                            pictures.setdefault(size, []).extend((path, raw) for raw in checksums[path])
                    except OSError:
                        continue
            fitting = [(path, raw) for size, first, path, raw in originals if size >= identity[2] and first.startswith(start[:FIRST_BYTES])]
            # A picture has to be the same as a whole.
            if any(remove_known_part(part, identity, start, path, raw) for path, raw in fitting + pictures.get(identity[2], [])):
                continue
        except (OSError, RuntimeError):
            pass
        left.append(part)
    return left


def remove_known_part(part, identity, start, path, raw):
    """raw: the stored checksum of the original or picture at path."""
    try:
        if path.lstat().st_size < identity[2]:
            return False
        with path.open("rb") as stream:  # nearly all differ here already
            if stream.read(len(start)) != start:
                return False
        with ExitStack() as held:
            hold_read_only(path, held)
            matched = verified_part(part, identity, path, raw)
            return bool(matched) and take_back(part, matched, identity, check=lambda: bool(surviving_copy(path, raw)))
    except (OSError, ValueError, RuntimeError):
        return False


def old_film_parts(path, raw, recovery=None, metadata=None):
    """Until a whole recording is available, even a pre-journal part may be the only copy."""
    kept = []
    for suffix in (".mov.part", ".film.part"):
        part = path.with_suffix(suffix)
        try:
            identity = file_identity(part)
            if not identity:
                continue
            if (recovery and part.resolve() == part and json.loads(metadata).get("size") in (None, identity[2])
                    and checked_copy(path)[1] != raw and checked_copy(part)[1] == raw):
                recovery.restore(part, raw, path.relative_to(recovery.root).as_posix())
            with ExitStack() as held:
                hold_read_only(path, held)
                matched = verified_part(part, identity, path, raw)
                if (matched and file_identity(part) == identity and
                        take_back(part, matched, identity, check=lambda: bool(surviving_copy(path, raw)))):
                    if recovery:
                        recovery.healed.add(path.relative_to(recovery.root).as_posix())
                    continue
        except (OSError, ValueError, RuntimeError):
            pass  # keep a busy part for the next opening
        kept.append(str(part))
    return kept


def discard_orphan_backup(path, backup, digest, repair, recovered=None):
    """A scanner held the damaged backup until after the repaired entry was deleted."""
    relative, identity, damaged = repair
    if (path.parents[2] / relative != path or digest == damaged or path.stem != digest or
            not isinstance(identity, list) or len(identity) != 5 or file_identity(path) is not None):
        return
    saved, actual = checked_copy(backup)
    if saved and same_after_rename(backup, saved, identity, 4) and actual == damaged:
        permanent = preserve_displaced(path.parents[2], path, saved, damaged, source=backup, backups=recovered)
        remove_checked(backup, saved, damaged, [permanent], check=lambda: file_identity(path) is None)


def film_originals(root, db):
    rows = db.execute("""SELECT o.entry_id, o.relative_path, o.raw_digest, e.metadata FROM originals o
                         JOIN entries e ON e.id = o.entry_id WHERE o.relative_path LIKE '%.mov'
                         OR o.relative_path LIKE '%.film'""").fetchall()
    for key, relative, raw, metadata in rows:
        path = root / relative
        if (not ENTRY_ID.fullmatch(key) or not re.fullmatch(r"[0-9a-f]{64}", raw)
                or path.parent != root / "files" / key or path.stem != raw):
            continue
        yield key, path, raw, metadata


def recover_films(root, db, healed):
    """0.29.1 could stop with a verified second suffix but only the damaged first one in the catalog."""
    for key, path, raw, metadata in film_originals(root, db):
        alternate = path.with_suffix(".film" if path.suffix.lower() == ".mov" else ".mov")
        try:
            if not alternate.is_file() or alternate.resolve() != alternate or path.resolve() != path:
                continue
            identity = file_identity(path)
            damaged = digest_file(path) if identity else None
            alternate_id = file_identity(alternate)
            if (damaged == raw or digest_file(alternate) != raw or file_identity(alternate) != alternate_id
                    or file_identity(path) != identity):
                continue
            # Adopt the complete recording without overwriting anything. Preserve the old MCC destination.
            if path.suffix.lower() == ".mov":
                saved = json.loads(metadata)
                saved["imported_mcc"] = True
                db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(saved), key))
            db.execute("UPDATE originals SET relative_path = ? WHERE entry_id = ? AND raw_digest = ?",
                       (alternate.relative_to(root).as_posix(), key, raw))
            db.execute("DELETE FROM file_hashes WHERE path = ?", (str(alternate),))
            healed.add(alternate.relative_to(root).as_posix())
        except (OSError, ValueError):
            continue


def valid_destination(relative, digest):
    if relative.startswith("files/"):
        match = re.fullmatch(r"files/([^/]+)/([0-9a-f]{64})\.(?:mvar|bin|mov|film|json)", relative)
        return bool(match and ENTRY_ID.fullmatch(match[1]) and match[2] == digest)
    return bool(re.fullmatch(r"images/[0-9a-f-]{32,36}/[0-9a-f]{32}-gr\.webp|folder-images/[0-9a-f]{32}\.webp", relative))


def read_marker(folder):
    """The first word is the phase. No truncated publication marker is a staging or legacy marker."""
    path = folder / "import.whfm"
    before = file_identity(path)
    if not before or before[2] > 128 or path.resolve() != path:
        raise ValueError("unavailable marker")
    data = path.read_bytes()
    if len(data) != before[2] or file_identity(path) != before:
        raise ValueError("changed marker")
    name = folder.name[-32:].encode("ascii")
    if data == name:  # pre-0.29.8: a publication without a completeness check is possible
        return "legacy", None
    for phase in ("staging", "deleting", "retired"):
        if data == phase.encode("ascii") + b" " + name:
            return phase, None
    match = re.fullmatch(rb"(publish|delete|retired) " + name + rb" ([1-9][0-9]{0,5}) ([0-9a-f]{64})", data)
    if not match:
        raise ValueError("invalid marker")
    return match[1].decode("ascii"), (int(match[2]), match[3].decode("ascii"))


def write_marker(folder, phase, seal=None):
    """Flush before switching phases. An interruption leaves either the old or the complete new marker."""
    marker = folder / "import.whfm"
    path = marker if phase in ("staging", "deleting") and not file_identity(marker) else folder / "marker.tmp"
    data = f"{phase} {folder.name[-32:]}"
    if seal:
        data += f" {seal[0]} {seal[1]}"
    if path != marker:
        path.unlink(missing_ok=True)  # a previous phase switch may itself have been interrupted
    with path.open("xb") as file:
        file.write(data.encode("ascii"))
        file.flush()
        os.fsync(file.fileno())
    if path != marker:
        path.replace(marker)


def retire(folder, phase, seal=None):
    """First retire the entire plan, then remove its files. A restart can finish either half."""
    marker, journal = folder / "import.whfm", folder / "destinations.jsonl"
    if any(p.suffix in (".old", ".whfm-part") for p in folder.iterdir()):
        raise OSError("unfinished cleanup")
    if phase != "retired" and (phase != "staging" or file_identity(journal)):
        write_marker(folder, "retired", seal)
        if read_marker(folder) != ("retired", seal):
            raise OSError("incomplete retirement")
    else:
        (folder / "marker.tmp").unlink(missing_ok=True)
    journal.unlink(missing_ok=True)
    marker.unlink(missing_ok=True)
    folder.rmdir()


def retired_journal_changed(folder, expected, identity, seal, tail):
    """Keep the original publication seal until unlink. Older writers left only the marker's time."""
    if expected:
        return bool(tail) or seal != expected
    marker = file_identity(folder / "import.whfm", follow_symlinks=False)
    # A later edit is evidence of damage. Equal or preserved times cannot prove completeness.
    return not marker or not identity[2] or identity[3] > marker[3]


def journal_record(line):
    record = json.loads(line)
    if not isinstance(record, list) or len(record) not in (3, 4):
        raise ValueError("invalid record")
    relative, inode, digest, *repairs = record
    if (not isinstance(relative, str) or type(inode) is not int or inode <= 0 or
            not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        raise ValueError("invalid destination")
    if not valid_destination(relative, digest):
        raise ValueError("invalid destination")
    if repairs:
        old, facts, damaged = repairs[0]
        if (not relative.startswith("files/") or not isinstance(old, str) or
                not isinstance(facts, list) or len(facts) != 5 or not all(type(v) is int for v in facts)
                or not isinstance(damaged, str) or not re.fullmatch(r"[0-9a-f]{64}", damaged)):
            raise ValueError("invalid repair")
    return record


def read_journal(journal):
    """Validate complete records and return the unfinished tail separately. Never silently accept a short read."""
    before = file_identity(journal)
    if not before or journal.resolve() != journal or not journal.is_file():
        raise ValueError("unavailable journal")
    records, length, tail = [], 0, b""
    checksum = hashlib.sha256()
    with journal.open("rb") as file:
        while line := file.readline(1024):
            length += len(line)
            if len(records) >= sharing.MAX_FILES:
                raise ValueError("journal too long")
            if not line.endswith(b"\n"):
                if len(line) == 1024:
                    # A power loss can leave a zero-filled extent much longer than a record. Bound memory
                    # and require every remaining byte to be zero, even beyond the first buffer.
                    if line[-1]:
                        raise ValueError("invalid journal line")
                    while block := file.read(65536):
                        length += len(block)
                        if block.strip(b"\0"):
                            raise ValueError("invalid journal tail")
                tail = line
                break
            checksum.update(line)
            records.append(journal_record(line))
    if length != before[2] or file_identity(journal) != before:
        raise ValueError("changed journal")
    return records, tail, before, (len(records), checksum.hexdigest())


def referenced_paths(root, db):
    return {root / row[0] for row in db.execute(
        "SELECT relative_path FROM originals UNION SELECT relative_path FROM screenshots "
        "UNION SELECT thumbnail_path FROM screenshots UNION SELECT relative_path FROM screenshot_variants "
        "UNION SELECT 'folder-images/' || cover_id || '.webp' FROM folder_covers "
        "UNION SELECT relative_path FROM protected_images")}


def remaining_images(root, records, db):
    """Keep ambiguous image paths out of the general orphan cleanup, including during rebuilds."""
    referenced = None
    for relative, *_ in records:
        if relative.startswith("files/"):
            continue
        if referenced is None:
            referenced = referenced_paths(root, db)
        path = root / relative
        if path not in referenced:
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                pass  # Also protect an unreadable path.
            yield path


IMAGE_FIELD = re.compile(rb'\[\s*"(images/[^"\x00\n]{1,96}|folder-images/[^"\x00\n]{1,48})(?:"|$)')


def image_tail(tail):
    """A torn line can identify a path for protection, never for deletion."""
    match = IMAGE_FIELD.match(tail.lstrip())
    if match:
        relative = match[1].decode("ascii", "replace")
        if valid_destination(relative, ""):
            return relative


def readable_images(folder, recovery=None):
    """Salvage only validated image names, even after an unreadable line. Never authorize a removal here."""
    names = set()
    journal = folder / "destinations.jsonl"
    try:
        before = file_identity(journal, follow_symlinks=False)
        if not before or folder.resolve() != folder or journal.resolve() != journal or not journal.is_file():
            raise OSError("unavailable image journal")
        length = 0
        prefix = b""
        with journal.open("rb") as stream:
            for _ in range(sharing.MAX_FILES + 1):
                line = stream.readline(1024)
                if not line:
                    break
                length += len(line)
                try:
                    if prefix or not line.endswith(b"\n"):
                        raise ValueError("partial record")
                    relative = journal_record(line)[0]
                    if not relative.startswith("files/"):
                        names.add(relative)
                except (ValueError, TypeError, RecursionError):
                    # A lost separator can join several records. A complete byte count alone proves nothing.
                    if recovery is not None:
                        recovery.image_paths_unknown = True
                    for field in IMAGE_FIELD.finditer(prefix + line):
                        relative = field[1].decode("ascii", "replace")
                        if valid_destination(relative, ""):
                            names.add(relative)
                prefix = b"" if line.endswith(b"\n") else line[-128:]
        if length != before[2] or file_identity(journal, follow_symlinks=False) != before:
            raise OSError("incomplete image journal")
    except (OSError, RuntimeError):
        if recovery is not None:
            recovery.image_paths_unknown = True  # Preserve the recognized names and protect the unread remainder.
    return names


def save_image_warnings(root, db, disputed, unverified_images):
    if not disputed:
        return True
    db.commit()  # A failed warning write must not roll back a previous independent repair.
    try:
        with db:
            db.executemany("INSERT OR IGNORE INTO unverified_images VALUES (?)", ((name,) for name in disputed))
    except sqlite3.Error:
        if unverified_images is None:
            raise
        unverified_images.update(root / name for name in disputed)
        return False  # Keep the durable evidence until the warning can be saved.
    return True


def disputed_journal_images(root, records, tail, confirmed=None):
    """Compare image names with the recorded files without granting ownership to any path."""
    disputed = set()
    checked = {}
    for relative, inode, digest, *_ in records:
        if relative.startswith("files/"):
            continue
        path = root / relative
        try:
            identity = file_identity(path, follow_symlinks=False)
            if not identity:
                continue
            if same_number(path, identity[1], inode) and path.resolve() == path and path.is_file():
                stamp = archive_identity(path, path.lstat())
                if checked_copy(path) == (identity, digest):
                    checked[relative] = identity, stamp, digest
                    continue
        except (OSError, RuntimeError):
            pass
        disputed.add(relative)
    for relative, (identity, stamp, digest) in checked.items():
        path = root / relative
        try:
            check_published(path, identity)
            if same_preview_file(path, stamp, digest):
                if confirmed is not None:
                    confirmed[relative] = identity
                continue
        except (OSError, RuntimeError):
            pass
        disputed.add(relative)
    last = image_tail(tail)
    if last:
        try:
            if file_identity(root / last, follow_symlinks=False):
                disputed.add(last)
        except (OSError, RuntimeError):
            disputed.add(last)
    return disputed


def remember_image_check(db, relative, identity, digest):
    """Keep the proof in the catalog until the final check after journal removal."""
    db.execute("INSERT OR REPLACE INTO library_info VALUES (?, ?)",
               ("zip-image:" + relative, f"{identity[1]}:{digest}"))


def catalog_image_checks(db):
    """Pending catalog proofs are available to readers even before a restart can resolve them."""
    records = []
    for key, value in db.execute("SELECT key, value FROM library_info WHERE key GLOB 'zip-image:*'"):
        relative = key.removeprefix("zip-image:")
        if not valid_destination(relative, ""):
            continue
        match = re.fullmatch(r"([0-9]{1,40}):([0-9a-f]{64})", value) if isinstance(value, str) else None
        inode, digest = (int(match[1]), match[2]) if match else (0, "")
        records.append((relative, inode, digest))
    return records


def pending_image_paths(root, db):
    """Check outstanding catalog evidence without writing warnings or consuming the evidence."""
    return {root / name for name in disputed_journal_images(root, catalog_image_checks(db), b"")}


def recover_image_checks(root, db, unverified_images):
    """The catalog commit outlives removal of the journal. These records authorize protection only."""
    records = catalog_image_checks(db)
    if records and save_image_warnings(root, db, disputed_journal_images(root, records, b""), unverified_images):
        db.executemany("DELETE FROM library_info WHERE key=?", (("zip-image:" + name,) for name, *_ in records))
        db.commit()


def journal_warnings(folder):
    """Report retained backups and an unusable publication plan without trusting its paths."""
    for backup in folder.glob("*.old"):
        yield {"code": "repair_unreadable", "path": str(backup)}
    checked = folder / "import.whfm"
    try:
        phase, expected = read_marker(folder)
        if phase in ("publish", "delete") or (phase in ("staging", "legacy", "retired")
                                              and file_identity(folder / "destinations.jsonl")):
            checked = folder / "destinations.jsonl"
            records, tail, identity, seal = read_journal(checked)
            changed = (tail or retired_journal_changed(folder, expected, identity, seal, tail)
                       if phase == "retired" else expected and (tail or seal != expected))
            if changed:
                yield {"code": "repair_unreadable", "path": str(checked)}
                paths = {folder.parent / name for name in readable_images(folder)}
            else:
                paths = {folder.parent / name for name in disputed_journal_images(folder.parent, records, tail)}
                if phase != "retired" and any(not row[0].startswith("files/") for row in records):
                    with connect(folder.parent) as db:
                        paths.update(remaining_images(folder.parent, records, db))
            for path in sorted(paths):
                yield {"code": "repair_unreadable", "path": str(path)}
    except (OSError, ValueError, TypeError, RuntimeError, OverflowError, sqlite3.Error):
        yield {"code": "repair_unreadable", "path": str(checked)}
        for name in sorted(readable_images(folder)):
            yield {"code": "repair_unreadable", "path": str(folder.parent / name)}


def unpublished_parts(folder, records, tail):
    """Publication starts at part 0, after the last journal line is durable. Verify the entire sequence before
    retiring a torn journal. A published prefix, a replacement or a gap leaves the evidence for the next opening."""
    files = set(folder.iterdir())
    if any(p.suffix == ".old" for p in files):
        return False
    parts = {p for p in files if re.fullmatch(r"[0-9]+\.whfm-part", p.name)}
    if not parts or len(parts) < len(records) + bool(tail) or len(parts) > sharing.MAX_FILES:
        return False
    for index in range(len(parts)):
        part = folder / f"{index}.whfm-part"
        if part not in parts or part.resolve() != part or not part.is_file():
            return False
        identity = file_identity(part)
        if not identity:
            return False
        relative = None
        if index < len(records):
            relative, inode, digest, *_ = records[index]
            if identity[1] != inode or checked_copy(part) != (identity, digest):
                return False
        elif index == len(records) and tail.strip(b"\0"):
            # Compare as much as was written, including a partial ID or digest, against this very part.
            prefix = tail.rstrip(b"\0")
            if not any(start.startswith(prefix) or prefix.startswith(start)
                       for start in (b'["files/', b'["images/', b'["folder-images/')):
                return False
            if b'",' in prefix:
                relative = prefix[2:prefix.index(b'",')].decode("ascii")
                current, digest = checked_copy(part)
                if current != identity or not valid_destination(relative, digest):
                    return False
                expected = json.dumps([relative, identity[1], digest]).encode("ascii")
                if not (expected.startswith(prefix) or prefix.startswith(expected[:-1] + b',')):
                    return False
            elif not prefix.startswith(b'["files/') and not image_tail(tail):
                return False  # The image location cannot yet be protected independently.
        if relative:
            target = folder.parent / relative
            if target.resolve() != target:
                return False
            current = file_identity(target)
            if current and current[1] == identity[1]:
                return False  # a hard link could already have been published
        with part.open("rb"):
            pass
    return True


Pending = namedtuple("Pending", "recovery candidates kept unresolved")


def pending_repairs(root, db, deleting, active):
    """Resolve plans independently. An unreadable one protects its folder and possibly shared originals."""
    recovery = Recovery(root, db)
    recovery.image_paths.update(root / name for name, in db.execute("SELECT relative_path FROM unverified_images")
                                if valid_destination(name, ""))
    recovery.image_paths.update(pending_image_paths(root, db))
    candidates, kept = {}, set()
    unresolved = set()
    try:
        folders = list(root.iterdir())
    except OSError as error:
        raise LibraryError("repair_unreadable", path=str(root)) from error
    for folder in folders:
        if not re.fullmatch(r"\.whfm-import-[0-9a-f]{32}", folder.name) or folder in active:
            continue
        try:
            if folder.resolve() != folder or not folder.is_dir():
                continue
            files = set(folder.iterdir())
            marker, journal = folder / "import.whfm", folder / "destinations.jsonl"
            if marker not in files and journal not in files and not any(p.suffix == ".old" for p in files):
                continue  # no sign of publication, possibly a folder that does not belong to WHFM
            before = file_identity(marker)
            if (journal not in files and not any(p.suffix == ".old" for p in files) and before and marker.resolve() == marker
                    and before[2] <= 40 and not marker.read_bytes().strip(b"\0") and file_identity(marker) == before):
                continue  # interrupted marker creation, no journal or backup. Leave these unowned files alone.
            phase, expected = read_marker(folder)
            if phase == "retired":
                if journal in files:
                    records, tail, identity, seal = read_journal(journal)
                    if retired_journal_changed(folder, expected, identity, seal, tail):
                        recovery.image_paths_unknown = True
                        raise ValueError("changed retired journal")
                    images = disputed_journal_images(root, records, tail)
                    if tail:
                        images.update(readable_images(folder, recovery))
                    for name in images:
                        recovery.image_paths.add(root / name)
                        recovery.image_journals.add((root / name, folder))
                continue
            if phase == "deleting":
                raise ValueError("unpublished deletion")
            parts = {p for p in files if re.fullmatch(r"[0-9]+(?:\.(?:mvar|bin|json))?\.whfm-part", p.name)}
            if journal not in files:
                if phase != "staging" or any(p.suffix == ".old" for p in files):
                    raise ValueError("missing repair journal")
                kept.update(parts)
                continue
            records, tail, _, seal = read_journal(journal)
            if expected and seal != expected:
                # Even a set of valid rows can omit a destination or name a different one.
                recovery.image_paths_unknown = True
                raise ValueError("unverified publication plan")
            images = set(remaining_images(root, records, db))
            images.update(root / name for name in disputed_journal_images(root, records, tail))
            images.update(root / name for name, *_ in records if root / name in recovery.image_paths)
            last = image_tail(tail)
            if last:
                images.add(root / last)
            recovery.image_paths.update(images)
            recovery.image_journals.update((path, folder) for path in images)
            if phase == "staging" and last and unpublished_parts(folder, records, tail):
                kept.update(parts)
                continue
            if tail or not records:
                raise ValueError("incomplete journal")
            if phase == "legacy" and not unpublished_parts(folder, records, tail):
                raise ValueError("uncertain legacy publication")
            for index, (relative, inode, digest, *_) in enumerate(records):
                part = folder / f"{index}.whfm-part"
                parts.discard(part)
                if not relative.startswith("files/"):
                    continue
                target = root / relative
                key = target.parent.name
                for path in (part, target):
                    if path in candidates:
                        if path in files or path == target and file_identity(path):
                            kept.add(path)
                    else:
                        candidates[path] = (target, inode, digest)
                backup = folder / f"{index}.old"
                if backup in files and key in deleting:
                    kept.add(backup)
            kept.update(parts)
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as error:
            if isinstance(error, (OSError, RuntimeError)):
                recovery.image_paths_unknown = True
            for relative in readable_images(folder, recovery):
                recovery.image_paths.add(root / relative)
                recovery.image_journals.add((root / relative, folder))
            unresolved.add(folder)  # never remove a file based on an unverified plan
    return Pending(recovery, candidates, kept, unresolved)


@contextmanager
def deletion_plan(library, deleting, confirmed=None):
    """Keep repair rollback available until the catalog has committed every deletion."""
    stage = None
    files, mcc = confirmed if confirmed is not None else (None, {})
    try:
        mcc_root = Path(library.config["mcc_root"]).expanduser().resolve(strict=True) if mcc else None
    except (OSError, RuntimeError) as error:
        raise LibraryError("delete_changed") from error
    with ExitStack() as temporary, ExitStack() as rollback:
        with library.db() as db:
            for key in deleting:
                library.entry(db, key)
            pending = pending_repairs(library.archive, db, deleting, library.import_stages)
            recovery = pending.recovery
            recovery.plan_removals(deleting, files)
            for path in pending.candidates:
                recovery.remember_file(path)
            recovery.check_removals(mcc, mcc_root)
            destinations = recovery.shared_destinations(deleting, pending.unresolved) if deleting else {}
            if destinations:
                with file_errors(library.archive):
                    stage = Staging(library.archive, temporary, deleting=True)
                recovery.prepare_shared(destinations, stage, rollback)
                if stage.ready:
                    decision = "delete:" + stage.folder.name[-32:]
                    db.execute("INSERT INTO library_info VALUES (?, ?)", (decision, stage.seal[1]))
                recovery.backups.update(stage.backups)
                pending.kept.update(recovery.kept)
            yield db, pending
            recovery.check_removals(mcc, mcc_root)
        rollback.pop_all()
        if stage:
            stage.committed = True
        library.damaged.difference_update(recovery.healed)
    if stage and stage.ready and not stage.retry:
        with suppress(sqlite3.Error, OSError), library.db() as db:
            db.execute("DELETE FROM library_info WHERE key=?", (decision,))
    if stage and stage.retry:
        try:
            leftovers = {p for p in stage.folder.iterdir() if p.suffix in (".old", ".whfm-part")}
            pending.kept.update(leftovers or {stage.folder})
        except OSError:
            pending.unresolved.add(stage.folder)


def remove_repairs(snapshot, deleting, registered=()):
    """Require the journal, the same file, and content owned exclusively by the deleted entries."""
    recovery, candidates, kept, _ = snapshot
    for path, (target, inode, digest) in candidates.items():
        if path in registered and registered[path] != digest:
            kept.add(path)  # a journal alone cannot authorize removing a different registered original
            continue
        if path in kept or path.parent in kept:
            kept.add(path)
            continue
        try:
            identity = file_identity(path)
            if not identity:
                continue
            if path in recovery.deletion_checks and recovery.deletion_checks[path] != identity:
                kept.add(path)
                continue
            if not same_number(path, identity[1], inode) or path.resolve() != path or digest_file(path) != digest:
                if target.parent.name in deleting:
                    kept.add(path)
                continue
            owners = {(recovery.root / name).parent.name for name in recovery.originals.get(digest, ())}
            if target.suffix in (".mvar", ".bin") and identity[2]:
                matches = recovery.matches(path, identity, digest)
                owners.update(key for key, suffix in matches if suffix == target.suffix)
            if target.parent.name not in deleting:
                # The other owner may be deleted first or last. Never take its copy.
                if owners.intersection(deleting):
                    kept.add(path)
                continue
            if (target.parent.name not in owners or not owners.issubset(deleting)
                    or not recovery.remove_original(path, identity, digest)):
                kept.add(path)
        except (OSError, ValueError, TypeError, RuntimeError, MemoryError, BufferError, OverflowError):
            if target.parent.name in deleting:
                kept.add(path)
    return kept


def legacy_parts(folder, recovery):
    """No journal. Recover from a contiguous, unchanged sequence without discarding evidence of a publication."""
    parts = {p for p in folder.iterdir() if p.name not in ("import.whfm", "marker.tmp")}
    if len(parts) > sharing.MAX_FILES:
        return None
    if not (len(parts) == 1 and re.fullmatch(r"0\.(mvar|bin|json)\.whfm-part", next(iter(parts)).name)):
        if parts != {folder / f"{index}.whfm-part" for index in range(len(parts))}:
            return None
    saved = {}
    for part in parts:
        if part.resolve() != part or not part.is_file() or part.stat().st_nlink != 1:
            return None
        saved[part] = file_identity(part)
        if not saved[part]:
            return None
    for part, identity in saved.items():
        if file_identity(part) != identity:
            return None
        recovery.recover(part)
    return saved


def remove_redundant_part(part, identity, digest, target, recovery):
    """Keep the other verified copy available through the removal, including the final part read."""
    candidates = [target, *(recovery.root / name for name in recovery.originals.get(digest, ()))]
    for survivor in dict.fromkeys(candidates):
        if survivor == part:
            continue
        with verified_survivor(survivor, digest, removing=identity) as before:
            if not before:
                continue

            def still_good():
                return surviving_copy(survivor, digest, removing=identity) == before

            return file_identity(part) == identity and take_back(part, digest, identity, check=still_good)
    return False


def restore_logged_part(folder, index, record, recovery, *, keep=False):
    """Return False to retry a local failure without retiring the journal or touching this target."""
    relative, inode, digest, *_ = record
    part = folder / f"{index}.whfm-part"
    try:
        identity = file_identity(part)
        if not identity:
            return True
        if identity[1] != inode or part.resolve() != part or checked_copy(part) != (identity, digest):
            return True  # Leave foreign parts in place. The target may still repair a registered original.
        recovery.recover(part)
        if keep:
            return True
        return remove_redundant_part(part, identity, digest, recovery.root / relative, recovery)
    except (OSError, RuntimeError, LibraryError):
        return False


def restore_unlogged_parts(folder, records, recovery):
    """Even a journal ending on a complete line may be missing later entries. Never delete those parts."""
    logged = {f"{index}.whfm-part" for index in range(len(records))}
    retry = False
    for part in folder.glob("*.whfm-part"):
        if part.name in logged or not re.fullmatch(r"[0-9]+(?:\.(?:mvar|bin|json))?\.whfm-part", part.name):
            continue
        try:
            if part.is_file():
                recovery.recover(part)
        except (OSError, RuntimeError, LibraryError):
            retry = True
    return retry


def legacy_resolved(folder, records, recovery, referenced, parts=()):
    """Old writers had no seal. Confirm the files independently, including possible unlisted variant repairs."""
    if any(item not in parts and item.name not in ("import.whfm", "destinations.jsonl", "marker.tmp") for item in folder.iterdir()):
        return False
    root = recovery.root
    for relative, inode, digest, *_ in records:
        identity, actual = checked_copy(root / relative)
        if root / relative not in referenced and not identity:
            continue  # a verified publication without a committed entry was already removed
        if actual != digest or (not same_number(root / relative, identity[1], inode) and not any(root / n == root / relative for n in recovery.healed)):
            return False
        if relative.startswith("files/") and not recovery.registered(root / relative, digest):
            return False
    # A whole line might be missing. A publication outside the catalog or an unresolved shared copy
    # keeps the marker. An unrelated broken entry alone is no evidence that anything was published.
    variants = {key for entries in recovery.variants.values() for key, _ in entries.values()}
    available = []
    originals = {root / name: raw for raw, names in recovery.originals.items() for name in names}
    files = root / "files"
    if files.resolve() != files:
        return False
    for directory in files.iterdir() if files.exists() else ():
        if not ENTRY_ID.fullmatch(directory.name):
            continue
        if directory.resolve() != directory or not directory.is_dir():
            return False
        for path in directory.iterdir():
            if not re.fullmatch(r"[0-9a-f]{64}\.(?:mvar|bin|mov|film|json)", path.name):
                continue
            raw = originals.get(path)
            if not raw or path.stem != raw:
                return False
            if path.suffix not in (".mvar", ".bin"):
                continue
            identity, actual = checked_copy(path)
            if actual == raw:
                variants.discard(directory.name)
                available.append((path, identity, raw))
    if variants:
        for path, identity, raw in available:
            if any(key in variants and suffix == path.suffix for key, suffix in recovery.matches(path, identity, raw)):
                return False
    for name in ("images", "folder-images"):
        images = root / name
        if images.resolve() != images:
            return False
        for item in images.iterdir() if images.exists() else ():
            if name == "images" and not ENTRY_ID.fullmatch(item.name):
                continue
            if item.resolve() != item:
                return False
            for path in item.iterdir() if name == "images" else (item,):
                relative = path.relative_to(root).as_posix()
                if valid_destination(relative, "") and path not in referenced:
                    return False
    return True


def hold_read_only(path, held):
    """Keep the Windows file open without write or delete sharing through commit or counterpart removal."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.restype = wintypes.HANDLE
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        handle = create(str(path), 0x80000000, 1, None, 3, 0x80, None)  # read, share read, open existing
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        held.callback(kernel.CloseHandle, wintypes.HANDLE(handle))


def surviving_copy(path, digest, removing=None):
    """The surviving original must have exactly one name after removal of the logged part."""
    before, actual = checked_copy(path)
    if not before or not before[1] or actual != digest:
        return None
    if removing and before[:2] == removing[:2]:
        # A POSIX crash between link and unlink left exactly these two names for one file.
        if os.name == "nt" or path.lstat().st_nlink != 2 or file_identity(path) != before:
            return None
    else:
        check_published(path, before)
    return before


@contextmanager
def verified_survivor(path, digest, removing=None):
    with ExitStack() as held:
        try:
            if path.resolve() != path:
                raise OSError("redirected copy")
            hold_read_only(path, held)
            good = surviving_copy(path, digest, removing)
        except (OSError, RuntimeError):
            good = False
        yield good


@contextmanager
def duplicate_guard(recovery, digest, exclude):
    """A journal copy is expendable only while another registered file has the same bytes."""
    for name in recovery.originals.get(digest, ()):
        path = recovery.root / name
        if path == exclude or path.parent.parent != recovery.root / "files":
            continue
        with verified_survivor(path, digest) as good:
            if good:
                yield path, good, digest
                return
    yield None


def finish_committed_part(part, path, inode, digest, unchanged):
    """Collapse only the logged POSIX pair left by a crash between the catalog commit and cleanup."""
    identity = file_identity(part, follow_symlinks=False)
    if not identity:
        return True
    if (os.name == "nt" or identity[1] != inode or part.resolve() != part or
            file_identity(path) != identity or surviving_copy(path, digest, removing=identity) != identity):
        return False

    def still_good():
        return (unchanged() and surviving_copy(path, digest, removing=identity) == identity
                and file_identity(part, follow_symlinks=False) == identity)

    return take_back(part, digest, identity, check=still_good)


def discard_deletion(folder, recovery, phase, expected):
    """Never replay a deletion as a new import. A committed deletion may only need backup cleanup."""
    journal = folder / "destinations.jsonl"
    before = file_identity(journal)
    records = []
    if before:
        records, tail, before, seal = read_journal(journal)
        if expected and (tail or seal != expected):
            return
    elif expected:
        return
    root, db = recovery.root, recovery.db
    decision = "delete:" + folder.name[-32:]
    committed = expected and db.execute("SELECT 1 FROM library_info WHERE key=? AND value=?", (decision, expected[1])).fetchone()

    def unchanged():
        return (file_identity(journal) == before and read_marker(folder) == (phase, expected)
                and folder.resolve() == folder)

    if expected:
        for index, (relative, inode, digest, *repairs) in enumerate(records):
            path = root / relative
            if not relative.startswith("files/") or path.suffix not in (".mvar", ".bin") or not unchanged():
                return
            backup = folder / f"{index}.old"
            if committed:
                try:
                    if not recovery.registered(path, digest):
                        continue
                    if not finish_committed_part(folder / f"{index}.whfm-part", path, inode, digest, unchanged):
                        continue
                    if repairs and unchanged():
                        finish_repair(path, backup, digest, repairs[0], recovery.recovered)
                except (OSError, RuntimeError, LibraryError):
                    pass  # The remaining .old or part retains this record for the next opening.
                continue
            current, actual = checked_copy(path)
            # A failed rollback may leave a published copy locked in place. If a later successful
            # retry now depends on it, preserve it and finish the old backup instead.
            if current and same_number(path, current[1], inode) and actual == digest:
                if repairs:
                    old, facts, damaged = repairs[0]
                    saved, found = checked_copy(backup)
                    if root / old != path or not saved or found != damaged or not same_after_rename(backup, saved, facts, 4):
                        continue
                with duplicate_guard(recovery, digest, path) as survivor:
                    if survivor:
                        remove_checked(path, current, digest, [survivor], check=unchanged)
                    elif recovery.registered(path, digest) and repairs:
                        finish_repair(path, backup, digest, repairs[0], recovery.recovered)
            if repairs and not file_identity(path) and file_identity(backup) and unchanged():
                old, facts, damaged = repairs[0]
                saved, found = checked_copy(backup)
                if root / old == path and saved and found == damaged and same_after_rename(backup, saved, facts, 4):
                    restore_verified(backup, path, saved, damaged)
    if committed:
        if unchanged():
            retire(folder, phase)  # refuses to retire while any backup or part remains
            db.execute("DELETE FROM library_info WHERE key=?", (decision,))
        return
    # Even a failed first journal write can leave a locked part. A missing line alone
    # never proves that the part can be deleted.
    for part in folder.iterdir():
        if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})\.whfm-part", part.name) or part.is_symlink():
            continue
        index = int(part.name.split(".")[0])
        if index >= len(records):
            continue  # Equal bytes alone do not prove ownership of an unlogged part.
        identity, actual = checked_copy(part)
        if not identity or records[index][1:3] != [identity[1], actual]:
            continue
        with duplicate_guard(recovery, actual, part) as survivor:
            if survivor:
                remove_checked(part, identity, actual, [survivor], check=unchanged)
    if unchanged():
        if phase == "deleting" and not before and not any(folder.glob("*.old")) and any(folder.glob("*.whfm-part")):
            write_marker(folder, "retired")  # Publication never started. Preserve unowned parts and allow another request.
            return
        retire(folder, phase)


def discard_parts(root, db, recovered=None, *, unverified_images=None):
    """Only our marked folders. A crash may leave staged parts or published files awaiting commit."""
    recovery = Recovery(root, db)
    recover_films(root, db, recovery.healed)
    db.commit()  # A recovered film must be reachable before its old journal can be retired.
    referenced = None
    confirmed_images = {}
    for folder in root.glob(".whfm-import-*"):
        if not re.fullmatch(r"\.whfm-import-[0-9a-f]{32}", folder.name):
            continue
        verified_plan = False
        try:
            if folder.resolve() != folder or not folder.is_dir():
                continue
            if not any(folder.iterdir()):  # stopped immediately before creating or after removing the marker
                folder.rmdir()
                continue
            phase, expected = read_marker(folder)
            if phase == "retired":
                # The marker is written before unlinking the journal. A locked journal may outlive the import.
                journal = folder / "destinations.jsonl"
                if file_identity(journal):
                    records, tail, before, seal = read_journal(journal)
                    if retired_journal_changed(folder, expected, before, seal, tail):
                        raise ValueError("changed retired journal")
                    if tail and (not image_tail(tail) or b"[" in tail[1:]):
                        # A retired marker by itself does not identify a truncated or merged destination.
                        raise ValueError("unresolved retired journal tail")
                    confirmed = {}
                    disputed = disputed_journal_images(root, records, tail, confirmed)
                    if not save_image_warnings(root, db, disputed, unverified_images):
                        continue
                    for relative, inode, digest, *_ in records:
                        if relative in confirmed and same_number(root / relative, confirmed[relative][1], inode):
                            remember_image_check(db, relative, confirmed[relative], digest)
                    db.commit()
                    if before != file_identity(journal) or read_marker(folder) != (phase, expected):
                        continue
                    verified_plan = True
                remove_known_parts(root, db, folder.glob("*.whfm-part"), STAGED_PART)
                retire(folder, phase)
                continue
            recovery.index()
            if phase in ("deleting", "delete"):
                discard_deletion(folder, recovery, phase, expected)
                continue
            journal = folder / "destinations.jsonl"
            records, partial, before = [], False, None
            journal_present = file_identity(journal)
            if (phase == "legacy" or journal_present) and referenced is None:
                referenced = referenced_paths(root, db)
            deferred = set()
            unpublished = False
            if journal_present:
                records, tail, before, seal = read_journal(journal)
                # The seal covers every complete line. A torn suffix permits recovery
                # from those lines only, while partial keeps the entire plan intact.
                if expected and seal != expected:
                    raise ValueError("unverified publication plan")
                verified_plan = True
                partial = bool(tail) or not records
                if phase == "legacy" or partial and phase == "staging":
                    try:
                        unpublished = unpublished_parts(folder, records, tail)
                    except (OSError, RuntimeError):
                        unpublished = False
                    if file_identity(journal) != before:
                        continue
                    if unpublished and phase == "legacy":
                        write_marker(folder, "staging")
                        phase = "staging"
            elif phase == "legacy":
                saved = legacy_parts(folder, recovery)
                if saved is None or not legacy_resolved(folder, (), recovery, referenced, saved):
                    continue
                if file_identity(journal) or read_marker(folder) != (phase, expected):
                    continue
                if any(file_identity(part) != identity for part, identity in saved.items()):
                    continue
                if saved:
                    write_marker(folder, "retired")  # Recovered, but no logged identity authorizes deletion.
                    continue
            elif phase != "staging":
                continue
            # A previous recovery can leave gaps in a torn journal. Try the unlogged tail as
            # well as every surviving verified part, even after an unrelated repair failed.
            retry_unlogged = phase == "staging" and restore_unlogged_parts(folder, records, recovery)
            for index, record in enumerate(records):
                # Preserve the entire sequence for a torn journal. A later opening can
                # still prove that publication never started, even after a blocked repair.
                # A sole surviving part is not itself a reason to block unrelated deletions.
                if not restore_logged_part(folder, index, record, recovery, keep=partial):
                    deferred.add(index)
            warnings_saved = True
            if before:
                confirmed = confirmed_images if phase == "publish" and not partial else None
                disputed = disputed_journal_images(root, records, tail, confirmed)
                warnings_saved = save_image_warnings(root, db, disputed, unverified_images)
            if (phase == "staging" and warnings_saved and not retry_unlogged and not deferred
                    and (not before or (partial and unpublished))):
                if file_identity(journal) != before or read_marker(folder) != (phase, expected):
                    continue
                if before:
                    journal.unlink()
                if remove_known_parts(root, db, folder.glob("*.whfm-part"), STAGED_PART):
                    write_marker(folder, "retired")
                    continue
                retire(folder, phase)
                continue
            if before:
                for index, (relative, identity, digest, *repairs) in enumerate(records):
                    if index in deferred:
                        continue  # Keep the destination and any repair backup with the unreadable part.
                    path = root / relative
                    removed = False
                    if relative.startswith("files/"):
                        if path.stem != digest:
                            continue
                        registered = recovery.registered(path, digest)
                        if not registered and path in referenced:
                            continue
                        backup = folder / f"{index}.old"
                        try:
                            if not partial and not registered and repairs and file_identity(backup):
                                discard_orphan_backup(path, backup, digest, repairs[0], recovery.recovered)
                            recovery.recover(path, (identity, digest))
                            if not partial and registered and repairs:
                                finish_repair(path, backup, digest, repairs[0], recovery.recovered)
                        except (OSError, RuntimeError, LibraryError):
                            deferred.add(index)
                            continue
                    elif warnings_saved and not partial and path not in referenced:
                        try:
                            current = file_identity(path, follow_symlinks=False)
                            if not current:
                                continue
                            if same_number(path, current[1], identity) and path.resolve() == path and path.is_file():
                                if checked_copy(path) == (current, digest):
                                    removed = remove_checked(path, current, digest, check=lambda: (
                                        file_identity(journal) == before and read_marker(folder) == (phase, expected)))
                        except (OSError, RuntimeError, ValueError):
                            pass
                        if not removed:
                            deferred.add(index)
                    if removed and path.parent.parent != root and path.parent.resolve() == path.parent:
                        try:
                            path.parent.rmdir()  # only when empty
                        except OSError:
                            pass
                if not partial and phase == "legacy":
                    partial = not legacy_resolved(folder, records, recovery, referenced)
                if (not warnings_saved or retry_unlogged or deferred or partial or file_identity(journal) != before
                        or read_marker(folder) != (phase, expected) or any(folder.glob("*.old"))):
                    continue  # retain unresolved tails, changed records and pending backups
                if phase == "publish":
                    # Older writers did not include image proofs in the catalog commit.
                    for relative, inode, digest, *_ in records:
                        verified = confirmed_images.get(relative)
                        if verified and same_number(root / relative, verified[1], inode) and root / relative in referenced:
                            remember_image_check(db, relative, verified, digest)
                    db.commit()
            if (phase == "publish" and any(folder.glob("*.whfm-part"))
                    and all(not relative.startswith("files/") or root / relative in referenced
                            for relative, *_ in records)):
                # All destinations are settled. Leftover foreign parts must not claim a later publication.
                write_marker(folder, "retired", expected)
                if read_marker(folder) == ("retired", expected) and file_identity(journal) == before:
                    journal.unlink()  # Keep the unrelated parts, not a stale claim on new catalog images.
                continue
            retire(folder, phase, expected)
        except (OSError, ValueError, TypeError, MemoryError, OverflowError, BufferError, RuntimeError):
            # The seal or a line may be unusable, but other image names must still be protected.
            if not verified_plan:
                save_image_warnings(root, db, readable_images(folder), unverified_images)
    # A verified current publication takes precedence over stale journals for the same catalog path.
    for relative, identity in confirmed_images.items():
        path = root / relative
        if path in referenced:
            try:
                check_published(path, identity)
            except (OSError, RuntimeError):
                continue
            db.execute("DELETE FROM unverified_images WHERE relative_path=?", (relative,))
            if unverified_images is not None:
                unverified_images.discard(path)
    recover_image_checks(root, db, unverified_images)
    for _, path, raw, metadata in film_originals(root, db):
        old_film_parts(path, raw, recovery, metadata)
    if recovered is not None:
        recovered.update(recovery.recovered)
    return recovery.healed


class Staging:
    """Finish and verify every part before the first destination is made visible."""
    def __init__(self, root, cleanup, advance=None, repairs=None, *, deleting=False, archive_handles=None):
        self.root, self.advance = root, advance
        self.archive_handles = archive_handles
        self.archive_source = None
        self.partial_digest = None  # Known bytes of a single direct archival interrupted during writing.
        self.owned = {}
        self.published = {}
        self.ready = []
        self.backups = []
        self.unchecked = set()
        self.backup_rollback = ExitStack()
        self.repairs = {root / target: facts for target, facts in (repairs or {}).items()}
        self.committed = False
        identity = uuid.uuid4().hex
        self.folder = root / (".whfm-import-" + identity)
        self.folder.mkdir()
        self.retry, self.parts = False, []
        self.marker = self.folder / "import.whfm"
        cleanup.push(self.report_failure)
        cleanup.callback(self.finish)
        self.publication = "delete" if deleting else "publish"
        self.phase = "deleting" if deleting else "staging"
        with file_errors(self.marker):
            write_marker(self.folder, self.phase)

    def track(self, part, opened, digest):
        """Keep the original file ID even if the temporary name is replaced before journaling."""
        if not opened.st_ino:
            raise LibraryError("file_access", path=str(part))
        self.owned[part] = (opened, digest)

    def verify_archive(self, *, committed_library=None):
        """Keep rollback active until the first check. After commit invalidate every changed original instead."""
        failures = {}
        # Reading a later film can take seconds. Recheck all directory entries together after the full reads.
        for full in (True, False):
            for path, (published, digest) in self.published.items():
                if path in failures:
                    continue
                try:
                    check_published(path, published)
                    if full and checked_copy(path) != (published, digest):
                        raise OSError("archive copy changed")
                except (OSError, RuntimeError) as error:
                    if committed_library is None:
                        raise LibraryError("file_access", path=str(path)) from error
                    failures[path] = error
        self.unchecked.update(map(str, failures))
        if committed_library is not None:
            for path in self.published:
                relative = path.relative_to(self.root).as_posix()
                if relative.startswith("files/"):
                    committed_library.record_check(self.root, relative, path not in failures)
            self.record_images(committed_library, failures)
        if failures:
            first = next(iter(failures))
            raise LibraryError("file_access", path=str(first)) from failures[first]

    def remember_images(self, db):
        """Commit the last image checks with the catalog, before any journal names can be retired."""
        for path, (identity, digest) in self.published.items():
            relative = path.relative_to(self.root).as_posix()
            if valid_destination(relative, ""):
                remember_image_check(db, relative, identity, digest)

    def record_images(self, library, failures, *, confirm=True):
        images = {path: path.relative_to(self.root).as_posix() for path in self.published
                  if path.is_relative_to(self.root / "images") or path.is_relative_to(self.root / "folder-images")}
        if not images:
            return
        try:
            with connect(self.root) as db:
                for path, relative in images.items():
                    if path in failures:
                        db.execute("INSERT OR IGNORE INTO unverified_images VALUES (?)", (relative,))
                    elif confirm:
                        db.execute("DELETE FROM unverified_images WHERE relative_path=?", (relative,))
                    if not confirm and not self.retry:
                        db.execute("DELETE FROM library_info WHERE key=?", ("zip-image:" + relative,))
        except sqlite3.Error as error:
            disputed = images.keys() & failures
            library.unverified_import_images.update(disputed)
            self.unchecked.update(map(str, disputed))
            self.retry = True  # The journal or catalog evidence must survive until the warning can be saved.
            if failures:
                raise LibraryError("file_access", path=str(min(failures)), unchecked=sorted(self.unchecked)) from error
            raise
        if confirm:
            library.unverified_import_images.difference_update(images.keys() - failures)

    def finish_import(self, library, temporary):
        """Always check changes observed during cleanup, retaining the first error and every affected path."""
        self.committed = True
        try:
            with temporary:
                self.verify_archive(committed_library=library)
        except (LibraryError, OSError, RuntimeError, sqlite3.Error) as error:
            with suppress(LibraryError, OSError, RuntimeError, sqlite3.Error):
                self.check_cleanup(library)
            if isinstance(error, LibraryError) and self.unchecked:
                error.values["unchecked"] = sorted(self.unchecked.union(error.values.get("unchecked", ())))
            raise
        self.check_cleanup(library)

    def check_cleanup(self, library):
        """Repair cleanup can take time after the post-commit read. Never report stale success."""
        failures = {path for path in self.published if str(path) in self.unchecked}
        for path, proof in self.published.items():
            if valid_destination(path.relative_to(self.root).as_posix(), ""):
                try:
                    if checked_copy(path) != proof:
                        failures.add(path)
                except (OSError, RuntimeError):
                    failures.add(path)
        for path, (identity, _) in self.published.items():
            try:
                check_published(path, identity)
            except (OSError, RuntimeError):
                failures.add(path)
            if path in failures and path.is_relative_to(self.root / "files"):
                library.record_check(self.root, path.relative_to(self.root).as_posix(), False)
        self.unchecked.update(map(str, failures))
        self.record_images(library, failures, confirm=False)
        if failures:
            raise LibraryError("file_access", path=str(min(failures)), unchecked=sorted(self.unchecked))

    def check_committed(self):
        # A writer may have replaced a target while SQLite waited. Do not undo a committed transaction.
        for path, (published, _) in self.published.items():
            with file_errors(path):
                check_published(path, published)

    def report_failure(self, kind, error, traceback):
        """Run after rollback and cleanup so only actual leftovers appear in the error report."""
        if error is None or not isinstance(error, (LibraryError, OSError, sqlite3.Error, RuntimeError)):
            return
        remaining = set()
        for saved in self.backups:
            try:
                (self.root / saved).lstat()
            except FileNotFoundError:
                continue
            except OSError:
                self.unchecked.add(saved)
            else:
                remaining.add(saved)
        if self.retry and self.archive_handles is not None:
            self.unchecked.update(str(p) for p in self.folder.glob("*.whfm-part"))
        if self.retry and (self.publication == "delete" or self.repairs):
            self.unchecked.add(str(self.folder))
        details = {}
        if remaining:
            details["repair_backups"] = sorted(remaining)
        if self.unchecked:
            details["unchecked"] = sorted(self.unchecked)
        if not details:
            return
        if isinstance(error, LibraryError):
            if self.unchecked:
                details["unchecked"] = sorted(self.unchecked.union(error.values.get("unchecked", ())))
            error.values.update(details)
            if error.code == "file_access" and error.values.get("path"):
                for part in self.unchecked:
                    if part.endswith(".whfm-part") and (self.root / part).parent == (self.root / error.values["path"]).parent:
                        error.values["path"] = part
                        break
            return
        if isinstance(error, OSError):
            try:
                with sharing.storage_errors():
                    raise error
            except LibraryError as problem:
                raise LibraryError(problem.code, **details) from error
            except OSError:
                raise LibraryError("file_access", **details) from error
        raise LibraryError("operation_failed", **details) from error

    def retained(self):
        """Report old originals still in place after the final cleanup attempt."""
        kept = set()
        for target, (relative, _, _) in self.repairs.items():
            previous = self.root / relative
            if previous == target:
                continue
            try:
                previous.lstat()
            except FileNotFoundError:
                continue
            except OSError:
                self.unchecked.add(str(previous))
            else:
                kept.add(str(previous))
        return kept

    def source_guard(self, held, digest):
        """Only open the external source when an archive rollback actually needs to discard a copy."""
        def check():
            hold_read_only(self.archive_source, held)
            return bool(surviving_copy(self.archive_source, digest))
        return check

    def discard_owned(self, part, opened, digest):
        if self.committed:
            if self.publication == "delete":
                target = self.ready[int(part.stem)][1]
                return finish_committed_part(part, target, opened.st_ino, digest, self.check_publication)
            # publish_new already retired our temporary name. It may now be the only complete copy.
            return file_identity(part, follow_symlinks=False) is None
        if self.archive_source is None:
            return discard_part(part, opened, expected=digest)
        with ExitStack() as held:
            # A prefix can authorize removal of that part only. The source must still
            # match the full original, including bytes we never managed to write.
            if self.partial_digest:
                try:
                    hold_read_only(self.archive_source, held)
                    if verified_part(part, file_identity(part), self.archive_source, digest) != self.partial_digest:
                        return False
                except (OSError, ValueError, RuntimeError):
                    return False
            return take_back(part, self.partial_digest or digest, (opened.st_dev, opened.st_ino),
                             check=self.source_guard(held, digest))

    def finish(self):
        if self.committed:
            self.backup_rollback.pop_all()
        else:
            self.backup_rollback.close()
        # Keep the marker and journal for another attempt if cleanup is blocked by a scanner.
        if self.retry:
            return
        try:
            if self.phase == self.publication:
                self.check_publication()
            # POSIX shared repairs keep a second name until commit. Release it before checking independence.
            for part, (opened, digest) in self.owned.items():
                if str(part) not in self.unchecked and not self.discard_owned(part, opened, digest):
                    self.unchecked.add(str(part))
            if self.committed:
                for part, path, digest in self.ready:
                    if path in self.published:
                        try:
                            check_published(path, self.published[path][0])
                        except (OSError, RuntimeError):
                            self.unchecked.add(str(path))
                    if str(path) in self.unchecked or str(part) in self.unchecked:
                        self.retry = True
                        continue
                    if path in self.repairs:
                        finish_repair(path, part.with_suffix(".old"), digest, self.repairs[path])
                for path, (identity, _) in self.published.items():
                    try:
                        check_published(path, identity)
                    except (OSError, RuntimeError):
                        self.unchecked.add(str(path))
                        self.retry = True
            for part in self.parts:
                part.unlink(missing_ok=True)
            if self.retry or any(self.folder.glob("*.old")):
                self.retry = True
                return
            retire(self.folder, self.phase, self.seal if self.phase == "publish" else None)
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError):
            self.retry = True

    def undo(self, path, identity, digest):
        if path in self.published:
            published, _ = self.published[path]
            with ExitStack() as held:
                options = {"check": self.source_guard(held, digest)} if self.archive_source is not None else {}
                removed = take_back(path, digest, published, **options)
            if not removed:
                self.retry = True
                self.unchecked.add(str(path))
                with suppress(OSError):
                    if checked_copy(path) != (published, digest):
                        raise LibraryError("import_replaced", path=str(path))
            return
        try:
            current, actual = checked_copy(path)
            if not current:
                return
            if not same_number(path, current[1], identity) or actual != digest:
                self.retry = True
                self.unchecked.add(str(path))
                raise LibraryError("delete_rollback" if self.publication == "delete" else "import_replaced", path=str(path))
            if remove_checked(path, current, digest):
                return
        except (OSError, RuntimeError):
            pass
        self.unchecked.add(str(path))
        self.retry = True  # Leave the journal for recovery after a lock or read failure.

    @staticmethod
    def remove_empty(folder, created=None):
        try:
            if created and (folder.resolve() != folder or (file_identity(folder) or ())[:2] != created):
                return
            folder.rmdir()
        except (OSError, RuntimeError):
            pass  # The folder can contain a replacement file that we must keep.

    def remember_destinations(self):
        for relative, identity, digest in self.repairs.values():
            old = self.root / relative
            require_repairable(old, identity)
            preserve_displaced(self.root, old, identity, digest, rollback=self.backup_rollback,
                               backups=self.backups, unchecked=self.unchecked)
        # Record our own file identities before the first rename. The file ID survives a rename within this volume.
        journal = self.folder / "destinations.jsonl"
        checksum = hashlib.sha256()
        with file_errors(journal), journal.open("x", encoding="ascii", newline="\n") as file:
            for part, path, digest in self.ready:
                if part in self.owned:
                    opened, raw = self.owned[part]
                    if raw != digest or not os.path.samestat(part.lstat(), opened):
                        raise LibraryError("file_access", path=str(part))
                    inode = opened.st_ino
                else:
                    inode = part.stat().st_ino
                fact = (path.relative_to(self.root).as_posix(), inode, digest)
                if path in self.repairs:
                    fact += (self.repairs[path],)
                line = json.dumps(fact) + "\n"
                checksum.update(line.encode("ascii"))
                file.write(line)
            file.flush()
            os.fsync(file.fileno())
        self.seal = len(self.ready), checksum.hexdigest()

    def restore(self, backup, path):
        try:
            _, identity, digest = self.repairs[path]
            saved, actual = checked_copy(backup)
            if (not saved or not same_after_rename(backup, saved, identity, 4) or actual != digest
                    or path.resolve() != path or file_identity(path, follow_symlinks=False)):
                self.retry = True
                self.unchecked.add(str(backup))
                raise LibraryError("delete_rollback" if self.publication == "delete" else "import_replaced", path=str(path))
            check_published(backup, saved)
            restore_verified(backup, path, saved, digest)
        except (OSError, RuntimeError):
            self.retry = True
            self.unchecked.add(str(backup))

    def check_publication(self):
        journal = self.folder / "destinations.jsonl"
        checked = self.marker
        try:
            if read_marker(self.folder) != (self.publication, self.seal):
                raise ValueError("invalid publication marker")
            checked = journal
            records, tail, _, seal = read_journal(journal)
            if tail or seal != self.seal or len(records) != len(self.ready):
                raise ValueError("incomplete publication plan")
            return records
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as error:
            raise LibraryError("repair_unreadable", path=str(checked)) from error

    def publish(self, rollback):
        if not self.ready:
            return
        self.retry = True
        try:
            if read_marker(self.folder) != (self.phase, None):
                raise ValueError("unexpected import phase")
        except (OSError, ValueError, RuntimeError) as error:
            raise LibraryError("repair_unreadable", path=str(self.marker)) from error
        # A failed switch still has no published destinations. Clean up the parts rather than
        # treating an aborted deletion as a request to repair those files on the next opening.
        self.retry = False
        with file_errors(self.folder / "marker.tmp"):
            write_marker(self.folder, self.publication, self.seal)
        self.retry = True
        records = self.check_publication()
        try:
            for (part, path, digest), (relative, inode, raw, *_) in zip(self.ready, records):
                if (self.root / relative != path or digest != raw or part.resolve() != part
                        or part.stat().st_ino != inode):
                    raise ValueError("changed publication plan")
        except (OSError, ValueError, TypeError, RuntimeError, OverflowError) as error:
            raise LibraryError("repair_unreadable", path=str(self.folder)) from error
        self.phase = self.publication
        self.retry = False
        for (part, path, digest), (_, identity, *_) in zip(self.ready, records):
            if part.stat().st_ino != identity:
                self.retry = True
                raise LibraryError("import_expired")
            if path.resolve() != path:
                raise LibraryError("file_access", path=str(path))
            repair = self.repairs.get(path)
            if part in self.owned:
                opened, _ = self.owned[part]
            if repair and self.root / repair[0] == path:
                if part in self.owned:
                    with file_errors(part):
                        verify_copy(part, opened, digest)  # before moving the old copy aside
                if file_identity(path) != repair[1] or digest_file(path) != repair[2]:
                    raise LibraryError("import_expired")
                backup = part.with_suffix(".old")
                with file_errors(path):
                    move_new(path, backup)
                rollback.callback(self.restore, backup, path)
                if not same_number(backup, backup.stat().st_ino, repair[1][1]) or digest_file(backup) != repair[2]:
                    raise LibraryError("import_expired")
            elif path.exists():
                raise LibraryError("file_access", path=str(path))
            for folder in reversed(path.parents):
                if folder.is_relative_to(self.root) and not folder.exists():
                    folder.mkdir()
                    rollback.callback(self.remove_empty, folder)
            with file_errors(path):
                if self.archive_handles is not None:
                    try:
                        with ExitStack() as held:
                            options = {}
                            if self.archive_source is not None:
                                options["rollback_check"] = self.source_guard(held, digest)
                            published = publish_new(part, path, opened, digest, held=self.archive_handles, **options)
                    except UnconfirmedCopy:
                        self.unchecked.add(str(path))
                        self.retry = True
                        raise
                    self.published[path] = (published, digest)
                elif os.name == "nt":
                    part.rename(path)  # On Windows this refuses an existing destination.
                else:
                    os.link(part, path)
            rollback.callback(self.undo, path, identity, digest)


def write(root, relative, member, staging):
    path = root / relative
    if not path.is_relative_to(root) or path.resolve() != path or (path.exists() and path not in staging.repairs):
        raise LibraryError("file_access", path=str(path))
    part = staging.folder / f"{len(staging.ready)}.whfm-part"
    with part.open("xb") as file:
        staging.track(part, os.fstat(file.fileno()), member.digest)
        member.transfer(file, staging.advance if member.name.endswith(".mov") else None)
        file.flush()
        os.fsync(file.fileno())
    with file_errors(path):
        try:
            verify_copy(part, staging.owned[part][0], member.digest)
        except OSError:
            staging.unchecked.add(str(part))
            raise
    if path in staging.repairs:
        relative, identity, damaged = staging.repairs[path]
        old = root / relative
        with file_errors(old):
            if (old.resolve() != old or file_identity(old) != identity or damaged == member.digest
                    or digest_file(old) != damaged or file_identity(old) != identity):
                raise LibraryError("import_expired")
    staging.ready.append((part, path, member.digest))


class Import:
    """Preview keeps the exact validated bytes and locally generated IDs until confirmation or cancellation."""

    def __init__(self, library, archive, data, progress=lambda count, total: None, *, check=lambda: None, gallery_label=None, downloads=None):
        self.check = check
        self.progress = progress
        self.data = data
        self.manifest, self.files, self.pictures, self.zip = package.unpack(data, progress, check, downloads=downloads)
        self.large = self.manifest.get("large", {})  # the large view of a small picture, by their names in the ZIP
        try:
            self.gallery_label = gallery_label
            if gallery_label is not None:
                entries = self.manifest["entries"]
                if "pack" in self.manifest or len(entries) != 1 or entries[0]["kind"] != "gametype":
                    raise LibraryError("gallery_changed")
            self.plan(library, archive)
        except BaseException:
            self.close()
            raise

    def close(self):
        self.zip.close()
        if not isinstance(self.data, bytes):
            self.data.close()

    def plan(self, library, archive):
        film_bytes = sum(member.size for name, member in self.files.items() if name.endswith(".mov"))
        self.processed, self.total = film_bytes + len(self.pictures), film_bytes + 2 * len(self.pictures)
        self.library, self.archive = library, archive
        self.keys, self.date = {}, now()
        if "pack" in self.manifest:
            self.manifest_digest = sharing.digest(self.zip.read("manifest.json"))
        self.originals, self.alternatives, self.stamps = checked_originals(library, archive, self.manifest["entries"], self.check)
        self.reused = dict(self.alternatives)
        for (_, name, raw), facts in self.originals.items():
            if facts[1] == raw:
                self.reused[name] = facts
        with self.invalidate_failed_originals(Path(archive)):
            with library.lock:
                self.check_archive()
                self.check_reused(library.archive)
                with library.db() as db:
                    db.execute("BEGIN")
                    plan = self.planned(db)
            self.summary, self.sql, self.writes = plan.summary, plan.sql, plan.writes
            self.repairs, self.copy_sql = plan.repairs, plan.copy_sql
            self.preview = dict(self.summary)
            self.preview["unpacked_size"] = sum(member.file_size for member in self.zip.infolist())
            self.preview["added_size"] = self.added_size(plan.root)
            if self.writes:
                sharing.check_space(plan.root, self.preview["added_size"])
            self.check_reused(plan.root)

    def planned(self, db):
        """Each picture of the ZIP counts once here, also where nothing is to be done with it, as in an edition already there."""
        end = self.processed + len(self.pictures)
        plan = Plan(self.library, db, self)
        self.advance(end - self.processed)
        return plan

    def added_size(self, root):
        size = sum(self.files[name].size for name in self.writes.values())
        for relative, identity, digest in self.repairs.values():
            if backup_needed(backup_path(root, root / relative, digest), digest):
                size += identity[2]
        return size

    def advance(self, count):
        self.processed += count
        self.progress(self.processed, self.total)

    def key(self, category, number):
        key = (category, number)
        if key not in self.keys:
            self.keys[key] = uuid.uuid4().hex
        return self.keys[key]

    @property
    def changes(self):
        """Whether the import would write anything. The numbers do not tell: a new folder colour is in none of them."""
        return self.summary.get("pack", {}).get("status") != "conflict" and bool(self.sql or self.writes)

    def check_archive(self):
        if str(self.library.archive) != self.archive:
            raise LibraryError("import_expired")

    def changed_reused(self, root):
        """Check every reused name together after the last long read, including imports without writes."""
        for name, (identity, digest) in self.reused.items():
            path = root / name
            try:
                check_published(path, identity)
                if path.resolve() != path or not same_preview_file(path, self.stamps[name], digest):
                    yield name
            except (OSError, RuntimeError):
                yield name

    def check_reused(self, root):
        changed = next(self.changed_reused(root), None)
        if changed:
            raise LibraryError("import_expired", path=str(root / changed))

    def verify_reused(self, root, invalid, held):
        """Check the actual contents after publication and hold all verified originals through commit."""
        failure = None
        for name, (identity, expected) in self.reused.items():
            path = root / name
            invalid.add(name)
            try:
                with file_errors(path):
                    if path.resolve() != path or file_identity(path) != identity:
                        raise LibraryError("import_expired", path=str(path))
                    hold_read_only(path, held)
                    check_published(path, identity)
                    digest = hashlib.sha256()
                    with path.open("rb") as stream:
                        while block := stream.read(sharing.CHUNK):
                            self.check()
                            digest.update(block)
                            if path.suffix.lower() in (".mov", ".film"):
                                self.advance(len(block))
                    if file_identity(path) != identity or digest.hexdigest() != expected or path.resolve() != path:
                        raise LibraryError("import_expired", path=str(path))
            except LibraryError as error:
                if error.code not in ("import_expired", "file_access") or "path" not in error.values:
                    raise
                failure = failure or error
                continue
            invalid.discard(name)
        if failure:
            raise failure

    @contextmanager
    def invalidate_failed_originals(self, root):
        invalid = set()
        try:
            yield invalid
        except Exception as error:
            # Another destination may have failed first. Invalidate all changed originals after rollback.
            invalid.update(self.changed_reused(root))
            with self.library.lock:
                for name in invalid:
                    self.library.record_check(root, name, False)
            if invalid and isinstance(error, LibraryError):
                paths = {str(root / name) for name in invalid}
                error.values["unchecked"] = sorted(paths.union(error.values.get("unchecked", ())))
            raise

    def refresh_warnings(self, root):
        """Refresh archive warnings only. MCC and Reclaimer can have unrelated temporary files."""
        scan = self.library.scan_result
        warnings = [w for w in scan["warnings"] if w["code"] not in ("unlisted_original", "recovered_backup")
                    and not (w["code"] in ("unverified_part", "repair_unreadable") and Path(w["path"]).is_relative_to(root))]
        warnings.extend(self.library.backup_warnings())
        warnings.extend(self.library.unlisted_originals())
        self.library.scan_result = {**scan, "warnings": warnings}

    def finish_stage(self, root, folder):
        with self.library.lock:
            self.library.import_stages.discard(folder)
            if self.library.archive == root:
                self.refresh_warnings(root)

    def apply(self, *, confirm_pack=False, copy_pack=False, restore_pack=False, operation_id=None, preview_id=None):
        packs.check_choice(self.summary, confirm_pack, copy_pack, restore_pack, self.changes)
        op = packs.operation(operation_id)
        replay = None
        if op:
            if not copy_pack:
                raise LibraryError("pack_changed")
            copy_key = self.summary["pack"]["copy_key"]
            with self.library.lock:
                self.check_archive()
                with self.library.db() as db:
                    replay = packs.receipt(db, op, "copy", request=copy_key)
        film_bytes = sum(self.files[name].size for name in self.writes.values() if name.endswith(".mov"))
        film_bytes += sum(identity[2] for name, (identity, _) in self.reused.items() if name.lower().endswith((".mov", ".film")))
        self.processed, self.total = 0, film_bytes + len(self.pictures) + sum(name in self.pictures for name in self.writes.values())
        self.progress(0, self.total)
        with (self.library.importing_to(self.archive) as root, self.invalidate_failed_originals(root) as invalid,
              sharing.storage_errors(), ExitStack() as active, ExitStack() as temporary):
            held = ExitStack()
            # No UI lock or open database transaction during long copies. The library's on-disk lock stays held.
            if self.writes:
                sharing.check_space(root, self.added_size(root))
                with self.library.lock:
                    staging = Staging(root, temporary, self.advance, self.repairs, archive_handles=held)
                    self.library.import_stages.add(staging.folder)
                    active.callback(self.finish_stage, root, staging.folder)
                for target, name in self.writes.items():
                    write(root, target, self.files[name], staging)
                    if name in self.pictures:
                        self.advance(1)
            with self.library.lock:
                self.check_archive()
                if self.writes:
                    staging.remember_destinations()  # a concurrent deletion must not see a half-written journal
                with ExitStack() as cleanup, held:
                    self.check_reused(root)
                    with self.library.db() as db:
                        db.execute("BEGIN IMMEDIATE")
                        checked = self.planned(db)
                        if (checked.summary != self.summary or checked.sql != self.sql or
                                checked.writes != self.writes or checked.repairs != self.repairs or checked.copy_sql != self.copy_sql):
                            raise LibraryError("import_expired")
                        if op and packs.receipt(db, op, "copy", request=copy_key) != replay:
                            raise LibraryError("import_expired")
                        # A new preview may repair newly missing files even if creation of this copy already committed.
                        for query, params in self.sql:
                            db.execute(query, params)
                        if not replay:
                            for query, params in self.copy_sql:
                                db.execute(query, params)
                        if replay:
                            db.execute("INSERT OR IGNORE INTO pack_copy_previews VALUES (?, ?)",
                                       (op, packs.preview_stamp(db, preview_id or "")))
                        elif op:
                            packs.record(db, op, "copy", copy_key, preview_id or "", self.key("pack", 0), 1, self.manifest_digest)
                        if self.writes:
                            staging.publish(cleanup)
                            db.executemany("DELETE FROM file_hashes WHERE path = ?", ((str(root / p),) for p in self.writes))
                        self.verify_reused(root, invalid, held)
                        if self.writes:
                            staging.verify_archive()
                            staging.remember_images(db)
                        self.check_reused(root)
                    cleanup.pop_all()
                    try:
                        if self.writes:
                            staging.finish_import(self.library, temporary)
                    finally:
                        # A failed publication must not hide valid reused originals, or vice versa.
                        invalid.update(self.changed_reused(root))
                        for name in self.reused.keys() - invalid:
                            self.library.record_check(root, name, True)
                    if invalid:
                        raise LibraryError("file_access", path=str(root / min(invalid)))
                temporary.close()
                active.close()
                self.library.count_creators()  # the lookup of names knows the new ones at once
                if not self.writes:
                    self.refresh_warnings(root)
                result = self.library.state()
            if self.writes and staging.retry:
                result["import_cleanup"] = True
            kept = set(self.summary["kept"])
            if self.writes:
                kept.update(staging.retained())
                if staging.unchecked:
                    result["unchecked"] = sorted(staging.unchecked)
            if kept:
                result["kept"] = sorted(kept)
                warnings = list(result["warnings"])
                for name in sorted(kept):
                    warning = {"code": "unlisted_original", "path": name}
                    if warning not in warnings:
                        warnings.append(warning)
                result["warnings"] = warnings
            return result
