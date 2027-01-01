"""Labels on archived map variants, and optional lists to install into an MCC profile or to switch to.

Switching from list A to list B removes only variants of A that are not in B and that the library holds safely; whatever else
lies in the profile stays, also with other labels. It runs in this order, so that a failed copy never leaves variants
removed and the new ones missing:

1. Everything is checked again. When anything differs from the preview, nothing happens and the new preview is shown.
2. The new variants are written completely, under names MCC does not list (*.whfm-part).
3. The leaving ones go to the recycle bin, each read again right before; all copies of a variant or none.
4. The new ones get their names.

Before the first removal and before each new name the folders are read once more: when MCC or another WHFM changed something
there meanwhile, it stops.

Taking a list out of a profile is the same with nothing new: step three alone, for everything of the list that lies there."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from stat import S_ISREG
import uuid

from .games import variant_digest
from .parser import VariantError
from .transfer import UnconfirmedCopy, check_published, discard_part, files_of, publish_new, require_source, take_back, verify_copy

TABLES = """
    -- Labels (0.21.0). No reference to entries, so that older versions can still delete a labeled one.
    CREATE TABLE IF NOT EXISTS labels (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
    -- Labels from before 0.29.0 are lists. Only plain labels need a row.
    CREATE TABLE IF NOT EXISTS plain_labels (label_id TEXT PRIMARY KEY REFERENCES labels(id) ON DELETE CASCADE);
    CREATE TABLE IF NOT EXISTS entry_labels (label_id TEXT NOT NULL, entry_id TEXT NOT NULL, PRIMARY KEY(label_id, entry_id));
    -- The list installed or switched to last, per MCC folder and profile; only a suggestion for the next switch.
    CREATE TABLE IF NOT EXISTS installed_lists (
        mcc_root TEXT NOT NULL, profile TEXT NOT NULL, label_id TEXT NOT NULL, installed_at TEXT NOT NULL, PRIMARY KEY(mcc_root, profile));
"""
LIMIT = {"Halo3": 50}  # map variants per profile; not measured for the other games


class Changed(Exception):
    """The folders are no longer as they were when the plan was made."""


class Stopped(Exception):
    """A step failed; the message names the variant and why. partly: a variant of which only some copies are gone."""

    def __init__(self, name, error, path=None):
        super().__init__(name)
        self.gone, self.restores = set(), []
        self.path, self.kept = path, []
        self.name, self.partly = name, None
        in_use = 32 in (getattr(error, "winerror", None), getattr(error, "errno", None))
        self.reason = "database" if isinstance(error, sqlite3.Error) else getattr(error, "code", None) or ("in_use" if in_use else "file_access")


def name_of(entry):
    return entry["display_name"] or json.loads(entry["metadata"]).get("name") or ""


def members(library, db, label_id):
    """Only MCC maps are installed or removed, even if game types share this label."""
    rows = [dict(row) for row in db.execute("SELECT e.* FROM entry_labels l JOIN entries e ON e.id = l.entry_id WHERE l.label_id = ?", (label_id,))]
    maps = (row for row in rows if json.loads(row["metadata"]).get("kind") == "map" and library.can_be_labeled(db, row))
    return sorted(maps, key=lambda row: (name_of(row).casefold(), row["id"]))


def file_stamp(facts):
    return facts.st_dev, facts.st_ino, facts.st_size, facts.st_mtime_ns, facts.st_ctime_ns, facts.st_nlink


def files_in(library, root, profile, games):
    """Track changes of identity as well as size and time, including replacement under the same name."""
    found = {}
    for game in games:
        for path in files_of(library.mcc_folder(root, profile, game, "Map"), ".mvar"):
            found[path] = file_stamp(os.lstat(path))
    return found


def source_files(sources):
    return sorted((source["path"], source["metadata"]["raw_digest"]) for source in sources)


def as_planned(library, plan, root, gone=(), new=()):
    """Raises Changed unless the folders hold what the plan saw, without what is gone since and with what is new."""
    try:
        now = files_in(library, root, plan["profile"], {place["game"] for place in plan["places"]})
    except OSError as error:  # a file that went away while it was looked at
        raise Changed from error
    expected = {path: facts for path, facts in plan["seen"].items() if path not in gone}
    if set(new) - now.keys() or {path: facts for path, facts in now.items() if path not in new} != expected:
        raise Changed


def verify_staying(plan):
    """A map can change in place without changing its size or modification time."""
    for item in plan["staying"]:
        for name, digest in item["files"]:
            path = Path(name)
            try:
                verify_copy(path, path.lstat(), digest)
            except OSError as error:
                raise Changed from error


def original_matches(item):
    facts = os.lstat(item["original"])
    return (S_ISREG(facts.st_mode) and facts.st_ino and facts.st_nlink == 1 and not getattr(facts, "st_reparse_tag", 0)
            and file_stamp(facts) == item["stamp"])


def original_bytes(item):
    if original_matches(item):
        data = Path(item["original"]).read_bytes()
        if hashlib.sha256(data).hexdigest() == item["sha256"] and original_matches(item):
            return data
    return None


def make_plan(library, label_id, profile, from_id=None):
    """What installing the list label_id (or, with from_id, switching from that list to it) would do in this profile now.
    Without label_id: what taking the list from_id out of the profile would do."""
    from .library import plain_source
    if Path(str(profile)).name != profile:
        raise library.error("select_profile")
    root = Path(library.config["mcc_root"]).expanduser().resolve()
    with library.db() as db:
        games = {json.loads(entry["metadata"]).get("game", "Halo3") for key in (label_id, from_id) if key for entry in members(library, db, key)}
    seen = {game: files_in(library, root, profile, [game]) for game in games}  # before the scan, so that nothing slips in between
    library.read_folders()
    if profile not in library.scan_result["profiles"]:
        library.require_listing(root / "LocalFiles")
        raise library.error("select_profile")
    for game in games:
        library.require_listing(library.mcc_folder(root, profile, game, "Map"))
    if from_id == label_id:
        raise library.error("list_same")
    there = {}
    for source in library.sources.values():
        if source["source_kind"] == "local" and source["profile"] == profile and source["metadata"]["kind"] == "map":
            there.setdefault(source["metadata"]["digest"], []).append(source)
    coming, leaving, staying, problems = [], [], [], []
    with library.db() as db:
        target, start = library.label(db, label_id) if label_id else None, library.label(db, from_id) if from_id else None
        if db.execute("SELECT 1 FROM plain_labels WHERE label_id IN (?, ?)", (label_id, from_id)).fetchone():
            raise library.error("not_list")
        wanted = members(library, db, label_id) if target else []
        if target and not wanted:
            raise library.error("list_empty")
        wanted_ids = {entry["id"] for entry in wanted}
        # A second list does not protect a map from removal. Include that fact
        # in the confirmed plan, so a change also invalidates the preview.
        shared = {row[0] for row in db.execute("""
            SELECT l.entry_id FROM entry_labels l JOIN labels ON labels.id=l.label_id
            LEFT JOIN plain_labels p ON p.label_id=l.label_id
            WHERE l.label_id<>? AND p.label_id IS NULL""", (from_id,))} if start else set()
        for entry in wanted:
            item = {"id": entry["id"], "name": name_of(entry), "game": json.loads(entry["metadata"]).get("game", "Halo3"), "digest": entry["digest"]}
            if entry["digest"] in there:
                item["files"] = source_files(there[entry["digest"]])
                staying.append(item)
                continue
            original = library.original_for(db, entry["id"], "mcc")
            path = library.archive / original["relative_path"]
            item.update(original=str(path), sha256=original["raw_digest"])
            try:
                item["stamp"] = file_stamp(path.lstat())
                reason = "archive_changed" if original_bytes(item) is None else None
            except FileNotFoundError:
                reason = "archive_missing"
            except OSError:
                reason = "file_access"
            if reason:
                problems.append({"name": item["name"], "reason": reason})
            coming.append(item)
        for entry in members(library, db, from_id) if start else []:
            if entry["id"] in wanted_ids or entry["digest"] not in there:
                continue
            item = {"id": entry["id"], "name": name_of(entry), "game": json.loads(entry["metadata"]).get("game", "Halo3"), "digest": entry["digest"],
                    "files": source_files(there[entry["digest"]]), "shared": entry["id"] in shared}
            # A matching download cannot stand in for the only original without a trailer.
            item["plain"] = [s["metadata"]["raw_digest"] for s in there[entry["digest"]] if plain_source(s)]
            if not library.holds(db, entry["id"]) or any(
                    not library.holds(db, entry["id"], required_raw=raw) for raw in set(item["plain"])):
                problems.append({"name": item["name"], "reason": "not_held"})
            leaving.append(item)
    if leaving:
        try:
            library.check_trash([Path(path) for item in leaving for path, _ in item["files"]])
        except library.error as error:
            problems.append({"name": "", "reason": error.code, "values": error.values})
        for item in leaving:
            for path, _ in item["files"]:
                try:
                    os.rename(path, path)  # nothing changes; Windows refuses while another program holds the file
                except OSError as error:
                    problems.append({"name": item["name"], "reason": Stopped("", error).reason})
                    break
    places = []
    for game in sorted({item["game"] for item in coming + leaving + staying}):
        used = len(seen[game])
        after = used - sum(len(item["files"]) for item in leaving if item["game"] == game) + sum(item["game"] == game for item in coming)
        limit = LIMIT.get(game)
        known = {path for digest in {item["digest"] for item in staying + leaving if item["game"] == game} for path in [source["path"] for source in there[digest]]}
        places.append({"game": game, "used": used, "after": after, "limit": limit, "missing": max(0, after - limit) if limit and after > used else 0,
                       "others": used - len(known)})
    plan = {"label_id": label_id, "from_id": from_id, "name": target["name"] if target else "", "from_name": start["name"] if start else "", "profile": profile, "coming": coming, "leaving": leaving, "staying": staying, "problems": problems, "places": places}
    plan["seen"] = {path: facts for place in places for path, facts in seen[place["game"]].items()}
    facts = [str(library.archive), str(root), plan]
    plan["token"] = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    plan["blocked"] = bool(problems) or any(place["missing"] for place in places)
    return plan


def shown(plan):
    """The plan for the page: names instead of paths and hashes."""
    result = {key: plan[key] for key in ("label_id", "from_id", "name", "from_name", "profile", "problems", "places", "token", "blocked")}
    for key in ("coming", "staying"):
        result[key] = [{"name": item["name"], "game": item["game"]} for item in plan[key]]
    result["leaving"] = [{"name": item["name"], "game": item["game"], "copies": len(item["files"]), "shared": item["shared"]}
                         for item in plan["leaving"]]
    return result


def prepare(part, data, expected, facts=None, *, source=None):
    """Own a temporary name only after exclusive creation. Use the open file for the identity and timestamps."""
    opened = None
    try:
        with part.open("xb") as stream:
            opened = os.fstat(stream.fileno())
            stream.write(data)
            stream.flush()
            if facts and os.utime in os.supports_fd:
                os.utime(stream.fileno(), ns=(facts.st_atime_ns, facts.st_mtime_ns))
            os.fsync(stream.fileno())
        verify_copy(part, opened, expected)
        if facts and os.utime not in os.supports_fd:
            os.utime(part, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        return opened
    except BaseException:
        if opened is not None:
            if source is None:
                discard_part(part, opened, expected=expected)
            elif not discard_prepared(part, opened, source, expected):
                raise UnconfirmedCopy("check prepared copy") from None
        raise


def lay_ready(library, plan, root):
    """Step two: every new variant complete and checked in its folder."""
    ready = []
    try:
        for item in plan["coming"]:
            try:
                data = original_bytes(item)
                if data is None:
                    raise library.error("archive_changed")
                folder = library.mcc_folder(root, plan["profile"], item["game"], "Map")
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / f"{uuid.uuid4()}.mvar"
                part = folder / f"{uuid.uuid4().hex}.whfm-part"
                opened = prepare(part, data, item["sha256"], source=Path(item["original"]))
                ready.append((item, part, target, opened))
            except UnconfirmedCopy as error:
                failure = Stopped(item["name"], error)
                failure.kept.append({"name": item["name"], "path": str(part), "reason": "batch_check"})
                raise failure from error
            except (OSError, library.error) as error:
                raise Stopped(item["name"], error) from error
        return ready
    except BaseException as error:
        kept = clear(ready)
        if isinstance(error, Stopped):
            error.kept.extend(kept)
        raise


def discard_prepared(part, opened, source, digest):
    try:
        part.lstat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    with ExitStack() as held:
        identity = opened.st_dev, opened.st_ino
        return take_back(part, digest, identity, check=require_source(source, digest, held, removing=identity))


def clear(ready):
    kept = []
    for item, part, _, opened in ready:
        if not discard_prepared(part, opened, Path(item["original"]), item["sha256"]):
            kept.append({"name": item["name"], "path": str(part), "reason": "batch_check"})
    return kept


def remove(library, item, root, check_ready, protect):
    """Step three for one variant: all its copies in this profile into the recycle bin. When one cannot go, those already
    gone are written back as they were, so that the variant is there as before or not at all. When even that fails, the
    answer says how many copies are gone."""
    gone = []
    try:
        for path_string, raw_digest in item["files"]:
            path = Path(path_string)
            if not library.own_mcc_file(path, root):
                raise library.error("mcc_file")
            facts = path.lstat()
            with ExitStack() as held:
                with library.db() as db:
                    if raw_digest in item["plain"]:
                        saved = library.held_archive_copy(db, item["id"], held, raw_digest)
                    else:
                        saved = library.held_archive_copy(db, item["id"], held)
                    if not saved:
                        raise library.error("not_held")
                    protect(db, item, *saved)
                check_ready(path_string, facts)
                library.check_archive_copy(library.archive, *saved)
                # A different file could have taken the name while checking the archive and prepared copies.
                with path.open("rb") as stream:
                    if not facts.st_ino or not os.path.samestat(facts, os.fstat(stream.fileno())):
                        raise library.error("file_changed")
                    data = stream.read()
                if (hashlib.sha256(data).hexdigest() != raw_digest or not library.own_mcc_file(path, root)
                        or file_stamp(path.lstat()) != file_stamp(facts)):
                    raise library.error("file_changed")
                library.move_to_trash(path)
                gone.append((path, data, facts))
    except (OSError, VariantError, library.error, sqlite3.Error, Stopped) as error:
        failure = error if isinstance(error, Stopped) else Stopped(item["name"], error)
        written, blocked = [], {}
        for path, data, facts in gone:
            expected = {"name": item["name"], "sha256": hashlib.sha256(data).hexdigest()}
            try:
                published = put_back(path, data, facts)
            except UnconfirmedCopy:
                failure.restores.append({"name": item["name"], "path": str(path), "reason": "batch_check"})
            except OSError as problem:
                reason = "target_exists" if isinstance(problem, FileExistsError) else Stopped(item["name"], problem).reason
                blocked[path] = (expected, reason)
            else:
                written.append((expected, path, published))
        # A later read can outlast the first check. Hold all readable restorations
        # while validating them together on Windows, even if a neighbour failed.
        from .importing import hold_read_only

        with ExitStack() as held:
            readable = []
            # A copy can return from the recycle bin before we try to recreate it.
            # Count what remains at the end, even when the name was occupied.
            for path, (expected, _) in blocked.items():
                try:
                    if library.own_mcc_file(path, root):
                        hold_read_only(path, held)
                        identity = verify_copy(path, path.lstat(), expected["sha256"])
                        readable.append((expected, path, identity))
                except (OSError, RuntimeError):
                    continue
            for copy in written:
                try:
                    hold_read_only(copy[1], held)
                except OSError:
                    continue
                readable.append(copy)
            valid = confirmed(readable)
        for path, (_, reason) in blocked.items():
            if path not in valid:
                failure.restores.append({"name": item["name"], "path": str(path), "reason": reason})
                failure.gone.add(str(path))
        for _, path, _ in written:
            if path not in valid:
                failure.restores.append({"name": item["name"], "path": str(path), "reason": "batch_check"})
        if failure.gone:
            failure.partly = {"name": item["name"], "gone": len(failure.gone), "copies": len(item["files"])}
        if failure is error:
            raise
        raise failure from error


def put_back(path, data, facts):
    """Keep the identity for a joint check after restoring the last copy."""
    part = path.with_name(f"{uuid.uuid4().hex}.whfm-part")
    expected = hashlib.sha256(data).hexdigest()
    opened = None
    try:
        opened = prepare(part, data, expected, facts)
        return publish_new(part, path, opened, expected)
    finally:
        if opened is not None:
            discard_part(part, opened, expected=expected)


def confirmed(copies):
    """Keep the paths distinct even when multiple variants have the same display name."""
    names = {}
    for item, target, published in copies:
        try:
            check_published(target, published)
            if hashlib.sha256(target.read_bytes()).hexdigest() != item["sha256"]:
                continue
            check_published(target, published)
        except OSError:
            continue
        names[target] = item["name"]
    # A later read can outlast the file we checked first, even while reporting a failure.
    for _, target, published in copies:
        if target in names:
            try:
                check_published(target, published)
            except OSError:
                del names[target]
    return names


def remove_leaving(library, plan, root, ready, gone, removed, protect):
    """Keep the replacement files intact while the old copies are being removed."""
    from .importing import hold_read_only

    prepared = []

    def check_ready(outgoing, facts):
        if file_stamp(facts) != plan["seen"].get(outgoing):
            raise library.error("file_changed")
        for item, part, identity in prepared:
            try:
                check_published(part, identity)
                if not original_matches(item):
                    raise library.error("archive_changed")
            except (OSError, library.error) as error:
                raise Stopped(item["name"], error) from error
        for item in plan["staying"]:
            for path, _ in item["files"]:
                try:
                    if file_stamp(os.lstat(path)) != plan["seen"].get(path):
                        raise library.error("file_changed")
                except (OSError, library.error) as error:
                    raise Stopped(item["name"], error) from error

    with ExitStack() as held:
        for item, part, _, opened in ready:
            try:
                hold_read_only(part, held)
                prepared.append((item, part, verify_copy(part, opened, item["sha256"])))
            except OSError as error:
                raise Stopped(item["name"], error) from error
        for item in plan["leaving"]:
            as_planned(library, plan, root, gone)
            remove(library, item, root, check_ready, protect)
            removed.append(item["name"])
            gone.update(path for path, _ in item["files"])
            try:
                with library.db() as db:
                    db.executemany("DELETE FROM installations WHERE path = ?", [(path,) for path, _ in item["files"]])
            except sqlite3.Error as error:
                raise Stopped(item["name"], error) from error


def remember_list(library, root, plan, copies, unchanged, originals):
    """Keep the previous suggestion if the last publication check fails while SQLite commits."""
    def validate():
        unchanged()
        for _, target, published in copies:
            check_published(target, published)

    def verify_originals():
        # A non-Windows writer can change the only surviving copy during publication.
        for path, (name, identity, raw) in originals.items():
            try:
                check_published(path, identity)
                verify_copy(path, path.lstat(), raw)
            except OSError as error:
                library.record_check(library.archive, path.relative_to(library.archive).as_posix(), False)
                raise Stopped(name, library.error("not_held")) from error

    key = str(root), plan["profile"]
    verify_staying(plan)  # Keep the full reads outside the write transaction.
    verify_originals()
    if not plan["label_id"]:
        # Another list remembered for this profile is still there.
        with library.db() as db:
            db.execute("DELETE FROM installed_lists WHERE mcc_root=? AND profile=? AND label_id=?", (*key, plan["from_id"]))
            validate()
        return
    with library.db() as db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute("SELECT label_id, installed_at FROM installed_lists WHERE mcc_root=? AND profile=?", key).fetchone()
        written = (*key, plan["label_id"], library.now())
        rowid = db.execute("INSERT OR REPLACE INTO installed_lists VALUES (?, ?, ?, ?)", written).lastrowid
        validate()
    try:
        verify_staying(plan)
        verify_originals()
        validate()
    except (OSError, Changed, Stopped):
        with library.db() as db:
            removed = db.execute("""DELETE FROM installed_lists WHERE mcc_root=? AND profile=?
                                    AND label_id=? AND installed_at=? AND rowid=?""", (*written, rowid))
            if removed.rowcount and previous:
                db.execute("""INSERT INTO installed_lists SELECT ?, ?, id, ? FROM labels
                              WHERE id=? AND id NOT IN (SELECT label_id FROM plain_labels)""",
                           (*key, previous["installed_at"], previous["label_id"]))
        raise


def retract_excess(plan, copies, unconfirmed):
    """Undo only the latest excess publications. Never trade a blocked rollback for an earlier valid map."""
    from .importing import surviving_copy, verified_survivor

    pending = set()
    limits = {place["game"]: max(place["after"], place["limit"]) for place in plan["places"] if place["limit"]}
    if unconfirmed:
        # Publication itself can fail to roll back. This path was never added to copies.
        for row in unconfirmed:
            folder = Path(row["path"]).parent
            pending.add(folder)
            limit = LIMIT.get(folder.parent.name)
            if limit:
                try:
                    count = len(files_of(folder, ".mvar"))
                except OSError:
                    continue
                if count > limit:
                    row.update(count=count, limit=limit)
    retracted = set()
    for item, target, published in reversed(copies):
        limit = limits.get(item["game"])
        folder = target.parent
        if not limit or folder in pending:
            continue
        try:
            current = files_of(folder, ".mvar")
            if len(current) <= limit:
                pending.add(folder)
                continue
            if str(target) not in current:
                continue
            source, raw = Path(item["original"]), item["sha256"]
            with verified_survivor(source, raw) as before:
                def safe():
                    return surviving_copy(source, raw) == before and len(files_of(folder, ".mvar")) > limit

                if before and take_back(target, raw, published, check=safe):
                    retracted.add(target)
                    continue
            count = len(files_of(folder, ".mvar"))
            if count > limit:
                unconfirmed.append({"name": item["name"], "path": str(target), "reason": "batch_check",
                                    "count": count, "limit": LIMIT[item["game"]]})
        except (OSError, RuntimeError):
            unconfirmed.append({"name": item["name"], "path": str(target), "reason": "batch_check"})
        pending.add(folder)
    return retracted


def apply_plan(library, label_id, profile, from_id, token):
    """Install the list or switch to it, exactly as the preview with this token showed it. The answer says what was done:
    {"done", "installed", "removed", "failed", "partly"}; without the preview still being right it is only the new preview."""
    from .importing import hold_read_only

    plan = make_plan(library, label_id, profile, from_id)
    if plan["token"] != token or plan["blocked"]:
        return {"done": False, "changed": plan["token"] != token, "plan": shown(plan)}
    root = Path(library.config["mcc_root"]).expanduser().resolve()
    copies, removed, failed, partly, ready, gone, new, name = [], [], None, None, [], set(), set(), ""
    recorded, unconfirmed, restores, catalog_errors = {}, [], [], []
    originals = {}

    def protect(db, item, path, identity):
        # Take over protection before the per-removal guard releases the file.
        if path not in originals:
            relative = path.relative_to(library.archive).as_posix()
            row = db.execute("SELECT raw_digest FROM originals WHERE entry_id=? AND relative_path=?",
                             (item["id"], relative)).fetchone()
            if not row:
                raise library.error("not_held")
            hold_read_only(path, held)
            originals[path] = item["name"], identity, row[0]

    def unchanged(extra=None):
        as_planned(library, plan, root, gone, new if extra is None else new | {str(extra)})
        if not all(original_matches(item) for item in plan["coming"]):
            raise Changed
        for path, (title, identity, _) in originals.items():
            try:
                library.check_archive_copy(library.archive, path, identity)
            except library.error as error:
                raise Stopped(title, library.error("not_held")) from error

    try:
        ready = lay_ready(library, plan, root)
        with ExitStack() as held:
            for item in plan["staying"]:
                for path, _ in item["files"]:
                    try:
                        hold_read_only(Path(path), held)
                    except OSError as error:
                        raise Stopped(item["name"], error, path) from error
            verify_staying(plan)
            if plan["leaving"]:
                remove_leaving(library, plan, root, ready, gone, removed, protect)
            for item, part, target, opened in ready:
                name = item["name"]
                try:
                    published = publish_new(part, target, opened, item["sha256"], check=unchanged, held=held,
                                            rollback_check=require_source(Path(item["original"]), item["sha256"], held,
                                                                          removing=(opened.st_dev, opened.st_ino)),
                                            after_publish=lambda: unchanged(target))
                except FileExistsError as error:
                    raise Changed from error
                copies.append((item, target, published))
                new.add(str(target))
                row = (str(target), item["id"], item["sha256"], profile, str(root))
                with library.db() as db:
                    cursor = db.execute("INSERT OR REPLACE INTO installations VALUES (?, ?, ?, ?, ?)", row)
                    check_published(target, published)
                recorded[target] = (*row, cursor.lastrowid)
            name = ""
            if len(confirmed(copies)) != len(copies):
                raise Changed
            remember_list(library, root, plan, copies, unchanged, originals)
    except UnconfirmedCopy as error:
        unconfirmed.append({"name": name, "path": error.filename, "reason": "batch_check"})
        failed = {"name": name, "reason": "file_access"}
    except OSError as error:
        failed = {"name": name, "reason": Stopped(name, error).reason}
    except Stopped as error:
        failed, partly = {"name": error.name, "reason": error.reason}, error.partly
        if error.path:
            failed["path"] = error.path
        unconfirmed.extend(error.kept)
        gone.update(error.gone)
        restores = error.restores
    except Changed:
        failed = {"name": "", "reason": "changed"}
    except sqlite3.Error:  # the files are as the lists say, only the catalog could not be written
        failed = {"name": name, "reason": "database"}
    finally:
        kept = clear(ready)
    installed = [item["name"] for item, _, _ in copies]
    if failed:
        retracted = retract_excess(plan, copies, unconfirmed)
        excluded = retracted | {Path(row["path"]) for row in unconfirmed}
        valid = confirmed([copy for copy in copies if copy[1] not in excluded])
        installed = list(valid.values())
        invalid = {}
        for item, target, _ in copies:
            if target not in valid:
                if target not in excluded:
                    unconfirmed.append({"name": item["name"], "path": str(target), "reason": "batch_check"})
                if target in recorded:
                    invalid[target] = item["name"]
        if invalid:
            try:
                with library.db() as db:
                    db.executemany("DELETE FROM installations WHERE path=? AND entry_id=? AND raw_digest=? "
                                   "AND profile=? AND mcc_root=? AND rowid=?", [recorded[path] for path in invalid])
            except sqlite3.Error:
                failed["reason"] = "database"
                catalog_errors = [{"name": title, "path": str(path)} for path, title in invalid.items()]
    if kept:
        failed = failed or {"name": kept[0]["name"], "reason": "file_access"}
        unconfirmed.extend(kept)
    if failed and failed["reason"] == "changed" and not installed and not removed and not unconfirmed:
        return {"done": False, "changed": True, "plan": shown(make_plan(library, label_id, profile, from_id))}
    return {"done": failed is None, "changed": False, "installed": installed, "removed": removed, "failed": failed,
            "partly": partly, "gone": gone, "removed_files": len(gone), "unconfirmed": unconfirmed, "unconfirmed_restores": restores,
            "catalog_errors": catalog_errors}
