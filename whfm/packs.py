"""Local pack projects and their immutable editions. Only content, never a library key, crosses the ZIP boundary."""

import hashlib
import json
import re
import uuid

from .library import LibraryError


TABLES = """
    CREATE TABLE IF NOT EXISTS packs (
        id TEXT PRIMARY KEY, source_id TEXT UNIQUE NOT NULL, owned INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS pack_history (
        pack_id TEXT NOT NULL REFERENCES packs(id), version INTEGER NOT NULL, digest TEXT NOT NULL,
        PRIMARY KEY (pack_id, version));
    CREATE TABLE IF NOT EXISTS pack_actions (
        operation TEXT PRIMARY KEY, kind TEXT NOT NULL, request TEXT NOT NULL, preview TEXT NOT NULL,
        pack_id TEXT REFERENCES packs(id) ON DELETE SET NULL, version INTEGER NOT NULL,
        manifest TEXT NOT NULL, options TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS pack_copy_previews (
        operation TEXT NOT NULL REFERENCES pack_actions(operation) ON DELETE CASCADE,
        preview TEXT NOT NULL, PRIMARY KEY (operation, preview));
    CREATE TABLE IF NOT EXISTS pack_action_locations (
        operation TEXT PRIMARY KEY REFERENCES pack_actions(operation) ON DELETE CASCADE,
        location TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS pack_stamps (
        pack_id TEXT NOT NULL, version INTEGER NOT NULL, named TEXT NOT NULL,
        PRIMARY KEY (pack_id, version),
        FOREIGN KEY (pack_id, version) REFERENCES pack_history(pack_id, version) ON DELETE CASCADE);
    CREATE TABLE IF NOT EXISTS pack_versions (
        pack_id TEXT NOT NULL, version INTEGER NOT NULL, name TEXT NOT NULL, items TEXT NOT NULL,
        PRIMARY KEY (pack_id, version), FOREIGN KEY (pack_id, version) REFERENCES pack_history(pack_id, version));
"""

MAX_VERSIONS = 20000
ID = re.compile("[0-9a-f]{32}")
DIGEST = re.compile("[0-9a-f]{64}")


def valid_name(value):
    return (isinstance(value, str) and 1 <= len(value) <= 80 and value == value.strip()
            and all(c.isprintable() or c == "\u200d" for c in value))


def validate(info, count, named):
    """The pack descriptor refers to the same complete, checked set as the regular import."""
    def require(condition):
        if not condition:
            raise LibraryError("import_invalid")

    require(isinstance(info, dict) and info.keys() == {"id", "name", "version", "history", "items"})
    require(valid_name(info["name"]) and ID.fullmatch(info["id"]))
    number, history, items = info["version"], info["history"], info["items"]
    require(type(number) is int and 1 <= number <= MAX_VERSIONS)
    require(isinstance(history, list) and len(history) == number - 1)
    require(not named or history)
    for n, link in enumerate(history, 1):
        keys = {"version", "digest", "named"} if named else {"version", "digest"}
        require(isinstance(link, dict) and link.keys() == keys)
        require(not named or DIGEST.fullmatch(link["named"]))
        require(type(link["version"]) is int and link["version"] == n and DIGEST.fullmatch(link["digest"]))
    require(isinstance(items, list) and len(items) == count)
    slots, numbers = set(), set()
    for item in items:
        require(isinstance(item, dict) and item.keys() == {"id", "slot"})
        n, slot = item["id"], item["slot"]
        require(type(n) is int and 1 <= n <= count and n not in numbers)
        require(ID.fullmatch(slot) and slot not in slots)
        numbers.add(n)
        slots.add(slot)


def fingerprint(source, version, items):
    """Edition equality ignores file order, MCC download trailers and optional decorations. It proves no authorship."""
    pairs = sorted((item["slot"], item["digest"]) for item in items)
    data = json.dumps([source, version, pairs], separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def named_stamp(digest, name):
    """Format 5 binds the previous content comparison to the exact public title of that edition."""
    data = json.dumps(["WHFM edition 2", digest, name], separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def public_item(item, entries):
    return {key: item[key] for key in ("slot", "name", "kind", "game")} | {"entry_id": entries.get(item["digest"])}


def listing(db, entries):
    """Resolve by content so old editions survive deletion and can find a later restoration."""
    ids = {e["digest"]: e["id"] for e in entries}
    packs = {}
    for row in db.execute("""SELECT p.*, v.version, v.name, v.items FROM packs p JOIN pack_versions v
                             ON p.id=v.pack_id ORDER BY p.rowid DESC, v.version DESC"""):
        pack = packs.setdefault(row["id"], {"id": row["id"], "name": row["name"], "source_id": row["source_id"],
                                             "owned": bool(row["owned"]), "version": row["version"], "versions": []})
        pack["versions"].append({"version": row["version"], "name": row["name"],
                                 "items": [public_item(item, ids) for item in json.loads(row["items"])]})
    return list(packs.values())


def project(db, *, local=None, source=None):
    row = db.execute("SELECT * FROM packs WHERE id = ?" if local else "SELECT * FROM packs WHERE source_id = ?",
                     (local or source,)).fetchone()
    if not row:
        return None
    # Old projects know the name of every installed edition. A skipped format-4 ancestor
    # supplies only its content digest. Never invent a name for one of those.
    history = []
    for version, digest, name, stamp in db.execute("""
            SELECT h.version, h.digest, v.name, s.named FROM pack_history h
            LEFT JOIN pack_versions v USING(pack_id, version)
            LEFT JOIN pack_stamps s USING(pack_id, version)
            WHERE h.pack_id=? ORDER BY h.version""", (row["id"],)):
        link = {"version": version, "digest": digest}
        if name is not None or stamp:
            link["named"] = named_stamp(digest, name) if name is not None else stamp
        history.append(link)
    name, items = db.execute("SELECT name, items FROM pack_versions WHERE pack_id=? ORDER BY version DESC LIMIT 1",
                             (row["id"],)).fetchone()
    return dict(row, name=name, version=len(history), history=history, items=json.loads(items))


def remove(library, local, version):
    """Forget one pack, including its local ownership. No entry or file belongs to this operation."""
    if not isinstance(local, str) or not ID.fullmatch(local) or type(version) is not int:
        raise LibraryError("pack_changed")
    with library.db() as db:
        db.execute("BEGIN IMMEDIATE")
        current, = db.execute("SELECT MAX(version) FROM pack_versions WHERE pack_id=?", (local,)).fetchone()
        if current != version:
            raise LibraryError("pack_changed")
        db.execute("DELETE FROM pack_versions WHERE pack_id=?", (local,))
        db.execute("DELETE FROM pack_history WHERE pack_id=?", (local,))
        db.execute("DELETE FROM pack_copy_previews WHERE operation IN (SELECT operation FROM pack_actions WHERE pack_id=?)", (local,))
        db.execute("DELETE FROM pack_action_locations WHERE operation IN (SELECT operation FROM pack_actions WHERE pack_id=?)", (local,))
        db.execute("UPDATE pack_actions SET request='', preview='', manifest='', options='' WHERE pack_id=?", (local,))
        db.execute("DELETE FROM packs WHERE id=?", (local,))
    return library.state()


def export_status(library, body):
    """Locate a completed save without assuming that the browser received its answer."""
    with library.lock:
        if str(library.archive) != body.get("archive"):
            raise LibraryError("export_expired")
        with library.db() as db:
            row = db.execute("""SELECT a.pack_id, a.version, p.source_id FROM pack_actions a
                               JOIN pack_action_locations l USING(operation)
                               JOIN packs p ON p.id=a.pack_id
                               WHERE a.operation=? AND a.kind='export' AND l.location=?""",
                             (operation(body.get("operation_id")), preview_stamp(db, None))).fetchone()
            return dict(row) if row else {"pack_id": None}


def save(add, local, source, name, items, history, previous, owned):
    """Add only. A complete later ZIP carries fingerprints, never files or instructions for historical editions."""
    if not previous:
        add("INSERT INTO packs VALUES (?, ?, ?)", local, source, int(owned))
    version = len(history) + 1
    for link in history[previous["version"] if previous else 0:]:
        add("INSERT INTO pack_history VALUES (?, ?, ?)", local, link["version"], link["digest"])
    if not owned:
        for link in history:
            if "named" in link and (not previous or link["version"] > previous["version"]
                                    or "named" not in previous["history"][link["version"] - 1]):
                add("INSERT INTO pack_stamps VALUES (?, ?, ?)", local, link["version"], link["named"])
    add("INSERT INTO pack_history VALUES (?, ?, ?)", local, version, fingerprint(source, version, items))
    add("INSERT INTO pack_versions VALUES (?, ?, ?, ?)", local, version, name, json.dumps(items, ensure_ascii=False))


def compare(preview, source, name, version, items, status, previous, ids, reason=None):
    old = {i["slot"]: i for i in previous["items"]} if previous else {}
    result = {"name": name, "version": version, "status": status, "reason": reason, "can_copy": status == "conflict",
              "source_id": source, "previous_id": previous["id"] if previous else None,
              "previous_name": previous["name"] if previous else None, "previous_version": previous["version"] if previous else None,
              "new": 0, "changed": 0, "unchanged": 0, "history_added": 0}
    for incoming, row in zip(items, preview["items"], strict=True):
        prior = old.pop(incoming["slot"], None)
        change = "new" if not prior else "unchanged" if prior["digest"] == incoming["digest"] else "changed"
        result[change] += 1
        row.update(pack_status=change, slot=incoming["slot"], previous_name=prior["name"] if prior else None,
                   previous_entry_id=ids.get(prior["digest"]) if prior else None)
    result["removed_items"] = [public_item(i, ids) for i in old.values()]
    result["removed"] = len(old)
    preview["pack"] = result


def item(slot, digest, row):
    return {"slot": slot, "digest": digest, "name": row["name"], "game": row["game"], "kind": row["kind"]}


def new_id():
    return uuid.uuid4().hex


def operation(value):
    """Client-generated, per action. Distinct actions on identical selections must stay independent."""
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", value):
        raise LibraryError("pack_changed")
    return uuid.UUID(value).hex


def signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def preview_stamp(db, preview):
    # A backup restored to a different directory carries all the same rows but is a different target.
    file = db.execute("PRAGMA database_list").fetchone()["file"]
    return signature([file, preview])


def receipt(db, op, kind, *, request=None, preview=None):
    if not op:
        return None
    row = db.execute("SELECT * FROM pack_actions WHERE operation=?", (op,)).fetchone()
    if not row:
        return None
    if (row["kind"] != kind or request is not None and row["request"] != request
            or preview is not None and row["preview"] != preview_stamp(db, preview) or not row["pack_id"]):
        raise LibraryError("pack_changed")
    return row


def record(db, op, kind, request, preview, local, version, manifest, options=None):
    # This row and the edition always commit together. Removal leaves the operation spent.
    db.execute("""INSERT INTO pack_actions VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
               (op, kind, request, preview_stamp(db, preview), local, version, manifest, json.dumps(options)))
    if kind == "export":
        db.execute("INSERT INTO pack_action_locations VALUES (?, ?)", (op, preview_stamp(db, None)))


def copy_status(library, body):
    """Resolve an unanswered copy against the same source and local library."""
    with library.lock:
        if str(library.archive) != body.get("archive"):
            raise LibraryError("import_expired")
        with library.db() as db:
            row = receipt(db, operation(body["operation_id"]), "copy", request=body["copy_key"])
            if not row:
                return {"pack": None}
            target = project(db, local=row["pack_id"])
            return {"pack": {key: target[key] for key in ("id", "source_id", "name", "version")}}


def completed_copy(library, body):
    """A second click after the first apply already consumed its preview."""
    if (body.get("copy_pack") is not True or body.get("confirm_pack") or body.get("restore_pack")
            or not body.get("id") or not body.get("operation_id")):
        raise LibraryError("import_expired")
    with library.lock:
        if str(library.archive) != body.get("archive"):
            raise LibraryError("import_expired")
        with library.db() as db:
            op = operation(body["operation_id"])
            row = receipt(db, op, "copy")
            stamp = preview_stamp(db, body["id"])
            if not row or (row["preview"] != stamp and not db.execute(
                    "SELECT 1 FROM pack_copy_previews WHERE operation=? AND preview=?", (op, stamp)).fetchone()):
                raise LibraryError("import_expired")
        return library.state()


def retry_download(library, body):
    """Resolve the saved edition locally. No unapproved bytes may be downloaded on a direct retry."""
    with library.lock:
        op = operation(body.get("operation_id"))
        if not op or not body.get("id") or str(library.archive) != body.get("archive"):
            raise LibraryError("export_expired")
        with library.db() as db:
            saved = receipt(db, op, "export", preview=body["id"])
            if not saved:
                raise LibraryError("export_expired")
            current = project(db, local=saved["pack_id"])
            if not current or current["version"] != saved["version"]:
                raise LibraryError("pack_changed")
            ids = dict(db.execute("SELECT digest, id FROM entries"))
            selected = [ids.get(m["digest"]) for m in current["items"]]
            if not all(selected):
                raise LibraryError("pack_changed")
        args = {"name":current["name"], "id":current["id"], "version":current["version"]}
        return saved, selected, args


class Export:
    """The preview is private until the user asks for its download link."""

    def __init__(self, library, request, selection, state, options, operation_id):
        if not isinstance(request, dict) or not valid_name(request.get("name")):
            raise LibraryError("pack_name")
        self.operation = operation(operation_id)
        self.options = options
        self.request = signature([str(library.archive), request, sorted(selection or ()), options])
        with library.db() as db:
            self.saved = receipt(db, self.operation, "export", request=self.request)
        if self.saved:
            request = {"name":request["name"], "id":self.saved["pack_id"], "version":self.saved["version"]}
        self.name = request["name"]
        self.previous = None
        if request.keys() == {"name"}:
            self.local, self.source = new_id(), new_id()
        else:
            if (request.keys() - {"name", "id", "version", "replacements"} or not isinstance(request.get("id"), str)
                    or not ID.fullmatch(request["id"]) or type(request.get("version")) is not int):
                raise LibraryError("pack_changed")
            self.local = request["id"]
            with library.db() as db:
                self.previous = project(db, local=self.local)
            if not self.previous or not self.previous["owned"] or self.previous["version"] != request["version"]:
                raise LibraryError("pack_changed")
            self.source = self.previous["source_id"]
        old = self.previous["items"] if self.previous else []
        slots = {m["slot"]: m for m in old}
        by_digest = {m["digest"]: m["slot"] for m in old}
        self.ids = {e["digest"]: e["id"] for e in state["entries"]}
        entries = {e["id"]: e for e in state["entries"]}
        if not selection or not set(selection) <= entries.keys():
            raise LibraryError("pack_selection")
        self.selection = {key: entries[key]["digest"] for key in selection}
        self.slots = {}
        replacements = request.get("replacements", {})
        if not isinstance(replacements, dict):
            raise LibraryError("pack_selection")
        for slot, key in replacements.items():
            if slot not in slots or not isinstance(key, str) or key not in self.selection:
                raise LibraryError("pack_selection")
            meta = entries[key]["metadata"]
            if (key in self.slots or by_digest.get(self.selection[key], slot) != slot or
                    any(slots[slot][k] != meta[k] for k in ("kind", "game"))):
                raise LibraryError("pack_selection")
            self.slots[key] = slot
        for key, digest in self.selection.items():
            # If both are selected the explicit successor keeps its slot. The original gets a free one.
            if key not in self.slots:
                slot = by_digest.get(digest)
                self.slots[key] = None if slot in replacements else slot
        # A player may omit a map for one release. Reuse its last free slot, after reserving
        # every unchanged member and every explicit replacement in the current selection.
        if self.previous and None in self.slots.values():
            reserved = set(slots) | set(self.slots.values())  # a predecessor slot is not a free historical slot
            pack = next(p for p in state["packs"] if p["id"] == self.local)
            for edition in pack["versions"][1:]:
                for member in edition["items"]:
                    key, slot = member["entry_id"], member["slot"]
                    if key in self.slots and self.slots[key] is None and slot not in reserved:
                        self.slots[key] = slot
                        reserved.add(slot)
        self.slots = {key: slot or new_id() for key, slot in self.slots.items()}
        if len(set(self.slots.values())) != len(selection):
            raise LibraryError("pack_selection")

    def describe(self, preview, keys):
        if self.selection.keys() != keys.keys():
            raise LibraryError("pack_incomplete")
        self.items = [item(self.slots[k], self.selection[k], row) for k, row in zip(keys, preview["items"], strict=True)]
        old = self.previous
        history = old["history"] if old else []
        status = "update" if old else "new"
        if old and self.name == old["name"] and fingerprint(self.source, old["version"], self.items) == history[-1]["digest"]:
            history = history[:-1]
            status = "same"
        version = len(history) + 1
        if version > MAX_VERSIONS:
            raise LibraryError("share_size")
        compare(preview, self.source, self.name, version, self.items, status, old, self.ids)
        self.repeat = status == "same"
        return {"id": self.source, "name": self.name, "version": version, "history": history,
                "items": [{"id": number, "slot": self.slots[k]} for k, number in keys.items()]}

    def commit(self, library, archive, preview=None):
        with library.lock:
            if str(library.archive) != archive:
                raise LibraryError("export_expired")
            with library.db() as db:
                db.execute("BEGIN IMMEDIATE")
                current = project(db, local=self.local)
                available = dict(db.execute("SELECT id, digest FROM entries"))
                if current != self.previous or not self.selection.items() <= available.items():
                    raise LibraryError("pack_changed")
                if self.operation:
                    saved = receipt(db, self.operation, "export", request=self.request)
                    if saved:
                        if not self.repeat or saved["pack_id"] != self.local or saved["version"] != current["version"]:
                            raise LibraryError("pack_changed")
                        db.execute("UPDATE pack_actions SET preview=?, manifest=? WHERE operation=?",
                                   (preview_stamp(db, preview), self.manifest, self.operation))
                        return
                if not self.repeat:
                    save(lambda sql, *params: db.execute(sql, params), self.local, self.source, self.name, self.items,
                         current["history"] if current else [], current, True)
                if self.operation:
                    version = current["version"] if self.repeat else (current["version"] + 1 if current else 1)
                    record(db, self.operation, "export", self.request, preview, self.local, version, self.manifest, self.options)


def relation(previous, info, items):
    """Match the entire local lineage before offering to append, even if some versions were skipped."""
    if not previous:
        return "new", None
    version = info["version"]
    current = previous["version"]
    history = previous["history"]
    common = min(version - 1, current)
    for incoming, prior in zip(info["history"][:common], history[:common]):
        if incoming["digest"] != prior["digest"] or (
                "named" in incoming and "named" in prior and incoming["named"] != prior["named"]):
            return "conflict", "history"
    if version <= current:
        prior = history[version - 1]
        digest = fingerprint(info["id"], version, items)
        if digest != prior["digest"] or ("named" in prior and named_stamp(digest, info["name"]) != prior["named"]):
            return "conflict", "version"
        if version < current:
            return "older", None
        if previous["name"] != info["name"]:
            return "conflict", "version"
        return "same", None
    if previous["owned"]:
        return "conflict", "owned"
    slots = {m["slot"]: m for m in previous["items"]}
    # Across a gap, a replacement may now occupy the old slot and the original may have returned separately.
    contents = {m["digest"]: m["slot"] for m in previous["items"]} if version == current + 1 else {}
    incoming_slots = {m["slot"] for m in items}
    for m in items:
        old = slots.get(m["slot"])
        if old and any(m[k] != old[k] for k in ("kind", "game")):
            return "conflict", "slot"
        original = contents.get(m["digest"])
        if original and original != m["slot"] and (original not in incoming_slots or old):
            return "conflict", "slot"
    return "update", None


def plan_import(plan):
    """Only add a project or edition via the checked import transaction, never by supplied local IDs."""
    pending = plan.source
    manifest = pending.manifest
    info = manifest["pack"]
    previous = project(plan.db, source=info["id"])
    slots = {row["id"]: row["slot"] for row in info["items"]}
    items = [item(slots[e["id"]], e["metadata"]["digest"], row)
             for e, row in zip(manifest["entries"], plan.summary["items"], strict=True)]
    status, reason = relation(previous, info, items)
    ids = dict(plan.db.execute("SELECT digest, id FROM entries"))
    compare(plan.summary, info["id"], info["name"], info["version"], items, status, previous, ids, reason)
    if status in ("same", "older"):
        # A confirmed restoration can supply names for ancestors skipped by a format-4 import.
        digest = previous["history"][info["version"] - 1]["digest"]
        current = {"version": info["version"], "named": named_stamp(digest, info["name"])}
        for link in [*info["history"], current]:
            if "named" in link and "named" not in previous["history"][link["version"] - 1]:
                plan.add("INSERT INTO pack_stamps VALUES (?, ?, ?)", previous["id"], link["version"], link["named"])
                plan.summary["pack"]["history_added"] += 1
    elif status == "conflict":
        plan.summary["pack"]["copy_key"] = signature([pending.archive, previous["id"], previous["version"],
                                                       pending.manifest_digest])
        # The only offered alternative is an independent local project. No incoming ID survives.
        for n, member in enumerate(items):
            member["slot"] = pending.key("copy_slot", n)
        save(plan.add_copy, pending.key("pack", 0), pending.key("copy_source", 0), info["name"], items, [], None, True)
    else:
        local = previous["id"] if previous else pending.key("pack", 0)
        save(plan.add, local, info["id"], info["name"], items, info["history"], previous, False)
    return status


def check_choice(summary, confirm_pack, copy_pack, restore_pack, changes):
    status = summary.get("pack", {}).get("status")
    if status == "conflict" and copy_pack is not True:
        raise LibraryError("pack_conflict")
    if status == "update" and confirm_pack is not True:
        raise LibraryError("pack_confirm")
    restoring = status == "older" or status == "same" and summary["pack"]["history_added"] > 0
    if restoring and changes and restore_pack is not True:
        raise LibraryError("pack_confirm")
    if (confirm_pack and status != "update") or (copy_pack and status != "conflict") or (restore_pack and not restoring):
        raise LibraryError("pack_changed")
