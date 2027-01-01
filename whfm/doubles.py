"""Merge, once per library, the entries that hold the same variant.

Until 0.19 the _fsm block that MCC appends to every download counted for the identity, so each download of one map became an
entry of its own. The merge can stop at any point and leaves a complete library: until its one database transaction the old
one, after it the new one. The next start goes on where it stopped.

1. Nothing is changed: every original is read and checked by its hash, the database is backed up.
2. Originals and screenshots are copied into the folders of the oldest entry and checked; the database does not know them yet.
3. One transaction moves everything to the oldest entry, removes the others and notes that this library is done.
4. The others' files are removed, each only while an identical copy lies in the oldest entry's folder.
"""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import PurePosixPath
import re
import sqlite3
import uuid

from . import texts, versions
from .parser import content_digest

IDENTITY = "2"  # the identity rule this library's digests follow; "1" (nothing stored) is the one up to 0.19
BACKUP = "catalog-before-0.20.0.sqlite3"
TABLES = """
    -- Facts about this library itself, such as the identity rule its digests follow (0.20.0).
    CREATE TABLE IF NOT EXISTS library_info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    -- Merged entries whose own folders still have to be removed; empty once that is done.
    CREATE TABLE IF NOT EXISTS merged_folders (old_id TEXT PRIMARY KEY, kept_id TEXT NOT NULL);
    -- Written with the clean original. A blocked cleanup can be retried after a restart.
    CREATE TABLE IF NOT EXISTS padding_checks (
        entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        plain TEXT NOT NULL, candidate TEXT NOT NULL, relative_path TEXT NOT NULL,
        PRIMARY KEY(entry_id, plain, candidate));
"""
PART = re.compile(r".+\.[0-9a-f]{32}\.part")  # what a copy is called until it is complete and checked


class MergeError(Exception):
    pass


def digest_of(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def retire_padding(library, entry_id, target, identity, data):
    """Only after an explicit archive of an intact unpadded variant. Never trim, rewrite or remove a source.

    Keep the saved candidate's path and digest until a checked removal succeeds. An unrelated
    unlisted file is never a cleanup instruction. Do not lose the saved original on cleanup failure.
    """
    from .importing import checked_copy, hold_read_only, remove_checked, valid_destination
    from .library import plain_variant
    from .sharing import inspect_original
    from .transfer import check_published

    root = library.archive
    raw = hashlib.sha256(data).hexdigest()
    if target.parent != root / "files" / entry_id or target.suffix not in (".mvar", ".bin") or target.stem != raw:
        # A nonstandard legacy path is never a candidate for automatic removal.
        with library.db() as db:
            db.execute("DELETE FROM padding_checks WHERE entry_id=? AND plain=?", (entry_id, raw))
        return [str(target)]
    relative = target.relative_to(root).as_posix()
    if not valid_destination(relative, raw):
        return []
    redundant, kept, finished = [], [], []
    with ExitStack() as held:
        hold_read_only(target, held)
        check_published(target, identity)
        if checked_copy(target) != (identity, raw):
            raise OSError("the new original changed")
        with library.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT e.digest, e.metadata FROM entries e JOIN originals o ON e.id=o.entry_id
                                WHERE e.id=? AND o.raw_digest=? AND o.relative_path=?""", (entry_id, raw, relative)).fetchone()
            if not row:
                return []
            meta = json.loads(row["metadata"])
            if meta.get("format") == "reclaimer" or meta.get("kind") not in ("map", "gametype"):
                return []
            game, kind = meta.get("game", "Halo3"), meta["kind"]
            fresh = inspect_original(data, game, kind)
            if not fresh or fresh["digest"] != row["digest"] or not plain_variant(fresh):
                return []
            others = db.execute("SELECT relative_path, candidate FROM padding_checks WHERE entry_id=? AND plain=?",
                                (entry_id, raw)).fetchall()
            for name, old_raw in others:
                path = root / name
                if path.parent != target.parent or path.suffix != target.suffix or not valid_destination(name, old_raw):
                    kept.append(str(path))
                    finished.append(old_raw)
                    continue
                try:
                    before, actual = checked_copy(path)
                    if not before:
                        # The unlink may have finished before the receipt was recorded.
                        finished.append(old_raw)
                        continue
                    if actual != old_raw:
                        kept.append(str(path))
                        finished.append(old_raw)
                        continue
                    if before[2] <= len(data):
                        finished.append(old_raw)
                        continue
                    check_published(path, before)
                    with path.open("rb") as stream:
                        if stream.read(len(data)) != data or any(any(chunk) for chunk in iter(lambda: stream.read(65536), b"")):
                            finished.append(old_raw)
                            continue
                    if checked_copy(path) != (before, old_raw):
                        kept.append(str(path))
                        continue
                except (OSError, RuntimeError):
                    kept.append(str(path))
                    continue
                owner = db.execute("SELECT entry_id,raw_digest FROM originals WHERE relative_path=?", (name,)).fetchall()
                if any(tuple(item) != (entry_id, old_raw) for item in owner):
                    kept.append(str(path))
                    continue
                redundant.append((path, before, old_raw))
                db.execute("DELETE FROM originals WHERE entry_id=? AND raw_digest=? AND relative_path=?", (entry_id, old_raw, name))
                db.execute("DELETE FROM file_hashes WHERE path=?", (str(path),))
            check_published(target, identity)
        for path, before, old_raw in redundant:
            try:
                if remove_checked(path, before, old_raw, [(target, identity, raw)]):
                    finished.append(old_raw)
                    continue
            except (OSError, RuntimeError):
                pass
            kept.append(str(path))
        if finished:
            with library.db() as db:
                db.executemany("DELETE FROM padding_checks WHERE entry_id=? AND plain=? AND candidate=?",
                               [(entry_id, raw, key) for key in finished])
        return kept


def fingerprint(db):
    """Everything the merge moves, so that a change by another WHFM between planning and moving is noticed."""
    return [[tuple(row) for row in db.execute(query)] for query in (
        "SELECT id, digest, display_name, creator, notes, archived_at FROM entries ORDER BY id",
        "SELECT entry_id, raw_digest, relative_path FROM originals ORDER BY entry_id, raw_digest",
        "SELECT id, entry_id, relative_path, thumbnail_path FROM screenshots ORDER BY id",
        "SELECT shot_id, name, relative_path FROM screenshot_variants ORDER BY shot_id, name",
        "SELECT shot_id, position FROM screenshot_order ORDER BY shot_id",
        "SELECT entry_id, folder_id FROM entry_folders ORDER BY entry_id",
        "SELECT id, game, name FROM version_groups ORDER BY id",
        "SELECT entry_id, group_id, designation, parent_id FROM map_versions ORDER BY entry_id",
        "SELECT entry_id, position FROM version_order ORDER BY entry_id",
        "SELECT entry_id, rating FROM entry_ratings ORDER BY entry_id",
        "SELECT entry_id, label_id FROM entry_labels ORDER BY entry_id, label_id")]


def shots_of(db, entry_id):
    """An entry's screenshots in their order, each with the paths of all its files by name."""
    shots = []
    for row in db.execute("SELECT s.* FROM screenshots s LEFT JOIN screenshot_order o ON o.shot_id = s.id WHERE s.entry_id = ? "
                          "ORDER BY o.position IS NULL, o.position, s.added_at, s.rowid", (entry_id,)).fetchall():
        files = {"large": row["relative_path"], "small": row["thumbnail_path"]}
        files.update({item["name"]: item["relative_path"] for item in db.execute(
            "SELECT name, relative_path FROM screenshot_variants WHERE shot_id = ?", (row["id"],))})
        shots.append({"id": row["id"], "files": files})
    return shots


def own_path(relative, base, entry_id):
    """Whether this is a plain file directly in the entry's own folder files/<id> or images/<id>."""
    parts = PurePosixPath(relative).parts
    return len(parts) == 3 and parts[:2] == (base, entry_id) and parts[2] not in ("", ".", "..")


def moved(relative, kept_id):
    base, _, name = PurePosixPath(relative).parts
    return f"{base}/{kept_id}/{name}"


def make_plan(db, archive):
    """The groups of entries with the same content, the oldest first, and the digest of each under the new rule. An entry
    with a missing or changed original is left as it is, together with those that would have to join it."""
    members, taken = {}, {}
    for row in db.execute("SELECT * FROM entries ORDER BY archived_at, rowid").fetchall():
        taken[row["digest"]] = row["id"]
        metadata = json.loads(row["metadata"])
        if metadata.get("kind") not in ("map", "gametype") or metadata.get("format") == "reclaimer" or metadata.get("game", "Halo3") != "Halo3":
            continue  # the other games came with this rule
        digests, whole = set(), True
        originals = [dict(item) for item in db.execute("SELECT * FROM originals WHERE entry_id = ? ORDER BY rowid", (row["id"],))]
        for original in originals:
            try:
                data = (archive / original["relative_path"]).read_bytes()
            except OSError:
                whole = False
                continue
            if hashlib.sha256(data).hexdigest() != original["raw_digest"]:
                whole = False
                continue
            digests.add(content_digest(data))
        if len(digests) == 1:
            members.setdefault(digests.pop(), []).append(
                {"id": row["id"], "row": dict(row), "metadata": metadata, "originals": originals, "whole": whole, "shots": shots_of(db, row["id"])})
    groups = []
    for digest, group in members.items():
        ids = {member["id"] for member in group}
        if len(group) == 1 and group[0]["row"]["digest"] == digest or taken.get(digest, group[0]["id"]) not in ids:
            continue
        others_fit = all(member["whole"] and all(own_path(item["relative_path"], "files", member["id"]) for item in member["originals"])
                         and all(own_path(path, "images", member["id"]) and (archive / path).is_file()
                                 for shot in member["shots"] for path in shot["files"].values()) for member in group[1:])
        if others_fit:
            groups.append({"digest": digest, "kept": group[0], "others": group[1:]})
    return groups


def clear_parts(folder):
    """Incomplete copies left by an attempt that was cut off."""
    for path in folder.iterdir() if folder.is_dir() else ():
        if PART.fullmatch(path.name) and path.is_file():
            path.unlink()


def back_up(archive, connect):
    """A complete copy of the database by SQLite itself. One from an earlier attempt stays: it is the state before the merge."""
    target = archive / BACKUP
    for path in archive.glob(f"{BACKUP}.*.part"):
        path.unlink()
    if target.exists():
        return
    part = archive / f"{BACKUP}.{uuid.uuid4().hex}.part"
    try:
        copy = sqlite3.connect(part)
        try:
            with connect(archive) as db:
                db.backup(copy)
            if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise MergeError("backup")
        finally:
            copy.close()
        part.rename(target)
    finally:
        part.unlink(missing_ok=True)


def copy_checked(archive, relative, kept_id, expected=None):
    """One file into the kept entry's folder, checked by its hash; a copy from an earlier attempt is checked and kept."""
    source, target = archive / relative, archive / moved(relative, kept_id)
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if expected and digest != expected:
        raise MergeError(f"changed: {relative}")
    if target.exists():
        if digest_of(target) != digest:
            raise MergeError(f"another file is there: {moved(relative, kept_id)}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f"{target.name}.{uuid.uuid4().hex}.part")
    try:
        with part.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())  # on the disk itself: soon after, the file it was copied from is deleted
        if digest_of(part) != digest:
            raise MergeError(f"not copied: {relative}")
        part.rename(target)
    finally:
        part.unlink(missing_ok=True)


def same_picture(archive, one, other):
    """Whether two screenshots are the same picture: the same versions, all byte for byte. Sizes first, they rarely agree."""
    if one["files"].keys() != other["files"].keys():
        return False
    pairs = {(archive / path, archive / other["files"][name]) for name, path in one["files"].items()}
    try:
        return (all(a.stat().st_size == b.stat().st_size for a, b in pairs) and all(digest_of(a) == digest_of(b) for a, b in pairs))
    except OSError:
        return False


def copy_files(archive, group):
    """Step two for one group. Screenshots that are byte for byte the same are kept once."""
    kept_id = group["kept"]["id"]
    for base in ("files", "images"):
        clear_parts(archive / base / kept_id)
    seen = list(group["kept"]["shots"])
    for member in group["others"]:
        for original in member["originals"]:
            copy_checked(archive, original["relative_path"], kept_id, original["raw_digest"])
        for shot in member["shots"]:
            shot["double"] = any(same_picture(archive, shot, other) for other in seen)
            seen.append(shot)
            if not shot["double"]:
                for path in set(shot["files"].values()):
                    copy_checked(archive, path, kept_id)


def move_rows(db, group, language):
    """Step three for one group: rows, order of the screenshots, own entries, folder and the new digest."""
    kept, kept_id = group["kept"], group["kept"]["id"]
    own = {"display_name": kept["row"]["display_name"], "creator": kept["row"]["creator"]}
    notes = [kept["row"]["notes"]] if kept["row"]["notes"].strip() else []
    folder = lambda entry_id: db.execute("SELECT f.id, f.name FROM entry_folders e JOIN folders f ON f.id = e.folder_id WHERE e.entry_id = ?", (entry_id,)).fetchone()
    own_folder = folder(kept_id)
    order = [shot["id"] for shot in kept["shots"]]
    add = lambda note: notes.append(note) if note.strip() and note not in notes else None
    for member in group["others"]:
        old_id = member["id"]
        for field, label in (("display_name", "merged_name"), ("creator", "merged_creator")):
            value = member["row"][field]
            if value.strip() and not own[field].strip():
                own[field] = value
            elif value.strip() and value != own[field]:
                add(texts.text(language, label).replace("{value}", value))
        other_folder = folder(old_id)
        if other_folder and not own_folder:
            db.execute("INSERT INTO entry_folders VALUES (?, ?)", (kept_id, other_folder["id"]))
            own_folder = other_folder
        elif other_folder and other_folder["id"] != own_folder["id"]:
            add(texts.text(language, "merged_folder").replace("{value}", other_folder["name"]))
        add(member["row"]["notes"])
        for original in member["originals"]:
            db.execute("INSERT OR IGNORE INTO originals VALUES (?, ?, ?, ?, ?)", (kept_id, original["raw_digest"],
                       moved(original["relative_path"], kept_id), original["filename"], original["file_date"]))
        db.execute("INSERT OR IGNORE INTO sources SELECT ?, path, source_kind, profile, seen_at FROM sources WHERE entry_id = ?", (kept_id, old_id))
        db.execute("UPDATE installations SET entry_id = ? WHERE entry_id = ?", (kept_id, old_id))
        for shot in member["shots"]:
            db.execute("DELETE FROM screenshot_order WHERE shot_id = ?", (shot["id"],))
            if shot["double"]:
                db.execute("DELETE FROM screenshot_variants WHERE shot_id = ?", (shot["id"],))
                db.execute("DELETE FROM screenshots WHERE id = ?", (shot["id"],))
                continue
            order.append(shot["id"])
            db.execute("UPDATE screenshots SET entry_id = ?, relative_path = ?, thumbnail_path = ? WHERE id = ?",
                       (kept_id, moved(shot["files"]["large"], kept_id), moved(shot["files"]["small"], kept_id), shot["id"]))
            db.execute("UPDATE screenshot_thumbnails SET path=? WHERE shot_id=? AND path=?",
                       (moved(shot["files"]["small"], kept_id), shot["id"], shot["files"]["small"]))
            for name, path in shot["files"].items():
                db.execute("UPDATE screenshot_files SET path=? WHERE shot_id=? AND path=?",
                           (moved(path, kept_id), shot["id"], path))
                db.execute("UPDATE screenshot_variants SET relative_path = ? WHERE shot_id = ? AND name = ?", (moved(path, kept_id), shot["id"], name))
        db.execute("INSERT OR IGNORE INTO entry_labels SELECT label_id, ? FROM entry_labels WHERE entry_id = ?", (kept_id, old_id))
        versions.merge(db, kept_id, old_id)
        # Oldest first. Only take over a later rating when the kept entry still has none.
        db.execute("INSERT OR IGNORE INTO entry_ratings SELECT ?, rating FROM entry_ratings WHERE entry_id = ?", (kept_id, old_id))
        for table in ("originals", "sources", "entry_folders", "entry_labels"):
            db.execute(f"DELETE FROM {table} WHERE entry_id = ?", (old_id,))
        db.execute("DELETE FROM entries WHERE id = ?", (old_id,))
        db.execute("INSERT OR REPLACE INTO merged_folders VALUES (?, ?)", (old_id, kept_id))
    if group["others"]:
        db.executemany("INSERT OR REPLACE INTO screenshot_order VALUES (?, ?)", [(shot_id, index) for index, shot_id in enumerate(order)])
    metadata = {**kept["metadata"], "digest": group["digest"]}
    db.execute("UPDATE entries SET digest = ?, metadata = ?, display_name = ?, creator = ?, notes = ? WHERE id = ?",
               (group["digest"], json.dumps(metadata), own["display_name"], own["creator"], "\n\n".join(notes), kept_id))


def clean_up(archive, connect):
    """Step four, also for what an earlier start could not remove (a file in use): a merged entry's file goes only while the
    same content lies in the kept entry's folder. Anything else in its folders stays."""
    with connect(archive) as db:
        rows = db.execute("SELECT old_id, kept_id FROM merged_folders").fetchall()
    for row in rows:
        left = False
        for base in ("files", "images"):
            folder, kept = archive / base / row["old_id"], archive / base / row["kept_id"]
            if not folder.exists():
                continue
            if folder.is_symlink() or folder.is_junction() or not folder.resolve().is_relative_to(archive):
                left = True
                continue
            try:
                there = {path.name: path.stat().st_size for path in kept.iterdir() if path.is_file()} if kept.is_dir() else {}
                for path in list(folder.iterdir()):
                    if not path.is_file():
                        continue
                    # The copy has the same name; a picture kept once has another one.
                    size, digest = path.stat().st_size, digest_of(path)
                    names = [path.name] if path.name in there else [name for name, other in there.items() if other == size]
                    if any(digest_of(kept / name) == digest for name in names):
                        path.unlink()
                if not any(folder.iterdir()):
                    folder.rmdir()
            except OSError:
                pass  # tried again with the next start
            left = left or folder.exists()
        if not left:
            with connect(archive) as db:
                db.execute("DELETE FROM merged_folders WHERE old_id = ?", (row["old_id"],))


def merge(archive, connect, language="en"):
    """Bring a library to the identity rule of 0.20.0; does nothing but clean up once that is done. Returns how many entries
    joined another one. Raises with the library unchanged when a step before the end of the transaction fails."""
    with connect(archive) as db:
        done = db.execute("SELECT value FROM library_info WHERE key = 'identity'").fetchone()
        before = None if done and done["value"] == IDENTITY else fingerprint(db)
        groups = make_plan(db, archive) if before is not None else []
    if before is not None:
        if groups:
            back_up(archive, connect)
        for group in groups:
            copy_files(archive, group)
        with connect(archive) as db:
            db.execute("BEGIN IMMEDIATE")
            if fingerprint(db) != before:
                raise MergeError("the library changed meanwhile")
            # The others go first, so that a digest they carry is free for the entry that is kept.
            for group in groups:
                move_rows(db, group, language)
            db.execute("INSERT OR REPLACE INTO library_info VALUES ('identity', ?)", (IDENTITY,))
    try:
        clean_up(archive, connect)
    except (OSError, sqlite3.Error):
        pass  # the library is complete either way; the next start tries again
    return sum(len(group["others"]) for group in groups)
