"""Manually grouped library map variants. A version always refers to one archived entry."""

import hashlib
import json
from pathlib import Path
import uuid


TABLES = """
    CREATE TABLE IF NOT EXISTS version_groups (
        id TEXT PRIMARY KEY, game TEXT NOT NULL, name TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS map_versions (
        entry_id TEXT PRIMARY KEY REFERENCES entries(id) ON DELETE CASCADE,
        group_id TEXT NOT NULL REFERENCES version_groups(id) ON DELETE CASCADE,
        designation TEXT NOT NULL DEFAULT '',
        parent_id TEXT REFERENCES map_versions(entry_id) ON DELETE SET NULL ON UPDATE CASCADE,
        CHECK (entry_id != parent_id));
    CREATE INDEX IF NOT EXISTS versions_by_group ON map_versions(group_id);
    CREATE INDEX IF NOT EXISTS versions_by_parent ON map_versions(parent_id);
    -- Keep the original three-column version_groups table for older clients and imports.
    -- Moving a version removes the membership first, so a later return cannot revive its cover.
    CREATE TABLE IF NOT EXISTS version_covers (
        group_id TEXT PRIMARY KEY REFERENCES version_groups(id) ON DELETE CASCADE,
        entry_id TEXT NOT NULL REFERENCES map_versions(entry_id) ON DELETE CASCADE ON UPDATE CASCADE,
        shot_id TEXT NOT NULL REFERENCES screenshots(id) ON DELETE CASCADE);
    CREATE TRIGGER IF NOT EXISTS drop_empty_version_group AFTER DELETE ON map_versions
    BEGIN
        DELETE FROM version_groups WHERE id = OLD.group_id
            AND NOT EXISTS (SELECT 1 FROM map_versions WHERE group_id = OLD.group_id);
    END;
    CREATE TABLE IF NOT EXISTS version_order (
        entry_id TEXT PRIMARY KEY REFERENCES map_versions(entry_id) ON DELETE CASCADE ON UPDATE CASCADE,
        position INTEGER NOT NULL);
    CREATE TRIGGER IF NOT EXISTS place_joining_version AFTER INSERT ON map_versions
    WHEN EXISTS (SELECT 1 FROM version_order o JOIN map_versions v ON v.entry_id = o.entry_id WHERE v.group_id = NEW.group_id)
    BEGIN
        INSERT INTO version_order SELECT NEW.entry_id, MAX(o.position) + 1
            FROM version_order o JOIN map_versions v ON v.entry_id = o.entry_id WHERE v.group_id = NEW.group_id;
    END;
"""


def stamp(parts):
    """What a deletion would destroy, as one short value. The page sends it back with the confirmation; when something else is
    there by now, the old question counts no more."""
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def covers(db, picture_there, group_id=None):
    """Only show a screenshot still owned by the selected member with a usable card preview."""
    query = """SELECT c.group_id, c.entry_id, c.shot_id, s.thumbnail_path FROM version_covers c
               JOIN map_versions m ON m.entry_id = c.entry_id AND m.group_id = c.group_id
               JOIN screenshots s ON s.id = c.shot_id AND s.entry_id = c.entry_id"""
    rows = db.execute(query) if group_id is None else db.execute(query + " WHERE c.group_id = ?", (group_id,))
    return {row["group_id"]: row for row in rows if picture_there(row["thumbnail_path"])}


def groups(db, picture_there=None):
    """Every group with its members. position: the place in the order set by hand, from the oldest to the newest; None in a
    group sorted by date. What joins a group sorted by hand gets the last place, whichever way it comes (a trigger).
    revision: for a member what goes with it, its name, origin and what is based on it, and its group with that one's name,
    because with its last members a group goes, too; for a group all of that and the order by hand. Only the order counts, not
    the numbers of the places."""
    if picture_there is None:
        archive = Path(db.execute("PRAGMA database_list").fetchone()["file"]).parent
        picture_there = lambda relative: (archive / relative).is_file()
    chosen = covers(db, picture_there)
    result = {row["id"]: {**row, "members": []} for row in db.execute("SELECT * FROM version_groups ORDER BY name COLLATE NOCASE")}
    for row in db.execute("SELECT v.*, o.position FROM map_versions v LEFT JOIN version_order o ON o.entry_id = v.entry_id ORDER BY v.rowid"):
        member = dict(row)
        result[member.pop("group_id")]["members"].append(member)
    for group in result.values():
        cover = chosen.get(group["id"])
        group["cover_id"] = cover["shot_id"] if cover else None
        members, children = group["members"], {}
        for member in members:
            children.setdefault(member["parent_id"], []).append(member["entry_id"])
        for member in members:
            fields = [group["id"], group["name"], member["designation"], member["parent_id"], sorted(children.get(member["entry_id"], []))]
            if cover and cover["entry_id"] == member["entry_id"]:
                fields.append(cover["shot_id"])  # Removing this version also loses the fixed cover.
            member["revision"] = stamp(fields)
        placed = sorted((member for member in members if member["position"] is not None), key=lambda member: member["position"])
        group["revision"] = stamp([sorted([member["entry_id"], member["revision"]] for member in members), [member["entry_id"] for member in placed]])
    return list(result.values())


def membership(db, entry_id):
    return db.execute("SELECT * FROM map_versions WHERE entry_id = ?", (entry_id,)).fetchone()


def allowed_parent(db, entry_id, parent_id, group_id):
    """Walk back from the proposed parent. A dangling, foreign or cyclic chain is never a valid origin."""
    seen = {entry_id}
    while parent_id is not None:
        if not isinstance(parent_id, str) or parent_id in seen:
            return False
        seen.add(parent_id)
        row = membership(db, parent_id)
        if not row or row["group_id"] != group_id:
            return False
        parent_id = row["parent_id"]
    return True


def merge(db, kept_id, old_id):
    """The oldest membership wins. Redirect children only within its group and never create a cycle."""
    old = membership(db, old_id)
    if not old:
        return
    kept = membership(db, kept_id)
    if not kept:
        # ON UPDATE CASCADE keeps the existing branches attached.
        db.execute("UPDATE map_versions SET entry_id = ? WHERE entry_id = ?", (kept_id, old_id))
    elif kept["group_id"] == old["group_id"]:
        # Each on its own: one that would make a loop loses its origin, the others keep theirs. The kept one, when it was based
        # on its double, is based on that one's origin.
        moved = []
        for row in db.execute("SELECT entry_id FROM map_versions WHERE parent_id = ?", (old_id,)).fetchall():
            child, origin = row["entry_id"], old["parent_id"] if row["entry_id"] == kept_id else kept_id
            if origin and allowed_parent(db, child, origin, kept["group_id"]):
                db.execute("UPDATE map_versions SET parent_id = ? WHERE entry_id = ?", (origin, child))
                moved.append(child)
        settle(db, kept["group_id"], moved)
    # Otherwise ON DELETE SET NULL clears the references when the duplicate entry goes.


def assign(library, db, values, group):
    ids, previous = values.get("entry_ids"), values.get("previous", {})
    if not isinstance(ids, list) or not all(isinstance(key, str) for key in ids) or not isinstance(previous, dict):
        raise library.error("invalid_request")
    ids = list(dict.fromkeys(ids))
    if len(ids) < (1 if group else 2):
        raise library.error("version_minimum")
    game = group["game"] if group else None
    target = group["id"] if group else uuid.uuid4().hex
    moving, new = {}, []
    for key in ids:
        meta = json.loads(library.entry(db, key)["metadata"])
        game = game or meta.get("game", "Halo3")
        if meta.get("kind", "map") != "map" or meta.get("game", "Halo3") != game:
            raise library.error("version_maps")
        row = membership(db, key)
        if row and row["group_id"] == target:
            continue
        if row:
            moving[key] = row["group_id"]
        new.append((key, target, row["designation"] if row else ""))
    # The dialog must have shown the precise old groups, even if a different tab has edited them since.
    if previous != moving:
        raise library.error("version_changed")
    if not group:
        db.execute("INSERT INTO version_groups VALUES (?, ?, ?)", (target, game, group_name(library, values)))
    # Removing a member detaches its children and clears its own origin. Other entries keep their version labels.
    db.executemany("DELETE FROM map_versions WHERE entry_id = ?", [(key,) for key in moving])
    db.executemany("INSERT INTO map_versions (entry_id, group_id, designation) VALUES (?, ?, ?)", new)


def group_name(library, values):
    name = values.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise library.error("version_name")
    return name.strip()


def settle(db, group_id, keys):
    """After a double went and these versions got another origin: in a group sorted by hand each that stands before its origin
    goes right behind it, in one block with all that is based on it. So what is stored always is what is shown."""
    rows = db.execute("SELECT v.entry_id, v.parent_id FROM map_versions v JOIN version_order o ON o.entry_id = v.entry_id "
                      "WHERE v.group_id = ? ORDER BY o.position", (group_id,)).fetchall()
    order, origins = [row["entry_id"] for row in rows], {row["entry_id"]: row["parent_id"] for row in rows}
    # The last one first, so that several with the same new origin keep their order behind it.
    for key in sorted((key for key in keys if key in origins), key=order.index, reverse=True):
        origin = origins[key]
        if not origin or order.index(origin) < order.index(key):
            continue
        family = [key]
        for one in family:
            family += [child for child, parent in origins.items() if parent == one]
        block = [one for one in order[:order.index(origin)] if one in family]
        order = [one for one in order if one not in block]
        behind = order.index(origin) + 1
        order[behind:behind] = block
    db.executemany("UPDATE version_order SET position = ? WHERE entry_id = ?", list(enumerate(order)))


def set_cover(library, db, group_id, pair):
    if not isinstance(pair, list) or len(pair) != 2 or not all(key is None or isinstance(key, str) for key in pair):
        raise library.error("invalid_request")
    before, after = pair
    current = covers(db, lambda path: (library.archive / path).is_file(), group_id).get(group_id)
    if before != (current["shot_id"] if current else None):
        raise library.error("version_changed")
    db.execute("DELETE FROM version_covers WHERE group_id = ?", (group_id,))
    if after is not None:
        shot = db.execute("""SELECT s.entry_id, s.thumbnail_path FROM screenshots s
                             JOIN map_versions v ON v.entry_id = s.entry_id
                             WHERE s.id = ? AND v.group_id = ?""", (after, group_id)).fetchone()
        if not shot or not (library.archive / shot["thumbnail_path"]).is_file():
            raise library.error("version_changed")
        db.execute("INSERT INTO version_covers VALUES (?, ?, ?)", (group_id, shot["entry_id"], after))


def update(library, db, group, values):
    """Compare only edited fields with their values when the dialog opened. Apply the complete draft or none of it."""
    group_id = group["id"]
    if "name" in values:
        if values.get("previous_name") != group["name"]:
            raise library.error("version_changed")
        db.execute("UPDATE version_groups SET name = ? WHERE id = ?", (group_name(library, values), group_id))
    if "order" in values:
        sort(library, db, group_id, values["order"])
    if "cover_id" in values:
        set_cover(library, db, group_id, values["cover_id"])
    changes = values.get("changes")
    if not isinstance(changes, dict):
        raise library.error("invalid_request")
    members = {row["entry_id"]: dict(row) for row in db.execute("SELECT * FROM map_versions WHERE group_id = ?", (group_id,))}
    for key, fields in changes.items():
        if key not in members:
            raise library.error("version_changed")
        if not isinstance(fields, dict) or not fields or set(fields) - {"designation", "parent_id"}:
            raise library.error("invalid_request")
        for field, pair in fields.items():
            if not isinstance(pair, list) or len(pair) != 2:
                raise library.error("invalid_request")
            before, after = pair
            if members[key][field] != before:
                raise library.error("version_changed")
            if field == "designation":
                if not isinstance(after, str) or len(after.strip()) > 80:
                    raise library.error("version_designation")
                after = after.strip()
            elif after is not None and (not isinstance(after, str) or after not in members):
                raise library.error("version_parent", entry_id=key)
            members[key][field] = after
    # Check the final graph, not intermediate links. A draft can reverse a branch in one save.
    checked = set()
    for key in changes:
        path = set()
        while key is not None and key not in checked:
            if key in path:
                # Point the editor to an edited link in the cycle, not to an unchanged child.
                for _ in range(len(path)):
                    if "parent_id" in changes.get(key, {}):
                        break
                    key = members[key]["parent_id"]
                raise library.error("version_parent", entry_id=key)
            path.add(key)
            key = members[key]["parent_id"]
        checked.update(path)
    # An origin stands before what is based on it. The dialog keeps to that and sends the order when it had to change it. So
    # another window has sorted the group or set an origin since.
    place = {key: index for index, key in enumerate(by_hand(db, group_id))}
    moved = members if "order" in values else [key for key, fields in changes.items() if "parent_id" in fields]
    if place and any(members[key]["parent_id"] and place[members[key]["parent_id"]] > place[key] for key in moved):
        raise library.error("version_changed")
    db.executemany("UPDATE map_versions SET designation = :designation, parent_id = :parent_id WHERE entry_id = :entry_id",
                   [members[key] for key in changes])


def by_hand(db, group_id):
    """The order set by hand, from the oldest to the newest; empty in a group sorted by date."""
    return [row["entry_id"] for row in db.execute(
        "SELECT o.entry_id FROM version_order o JOIN map_versions v ON v.entry_id = o.entry_id WHERE v.group_id = ? ORDER BY o.position", (group_id,))]


def sort(library, db, group_id, pair):
    """pair: the order by hand the dialog opened with and the new one, both from the oldest to the newest; None is by date."""
    if not isinstance(pair, list) or len(pair) != 2 or not all(
            order is None or isinstance(order, list) and all(isinstance(key, str) for key in order) for order in pair):
        raise library.error("invalid_request")
    before, after = pair
    members = [row["entry_id"] for row in db.execute("SELECT entry_id FROM map_versions WHERE group_id = ?", (group_id,))]
    if (before or []) != by_hand(db, group_id) or after is not None and sorted(after) != sorted(members):
        raise library.error("version_changed")
    db.executemany("DELETE FROM version_order WHERE entry_id = ?", [(key,) for key in members])
    db.executemany("INSERT INTO version_order VALUES (?, ?)", [(key, place) for place, key in enumerate(after or [])])


def change(library, db, operation, values):
    """Check all memberships and ancestry under the same lock as the write."""
    db.execute("BEGIN IMMEDIATE")
    group_id = values.get("group_id")
    group = None
    if group_id is not None or operation != "assign":
        if not isinstance(group_id, str):
            raise library.error("invalid_request")
        group = db.execute("SELECT * FROM version_groups WHERE id = ?", (group_id,)).fetchone()
        if not group:
            raise library.error("version_changed")
    if operation == "assign":
        assign(library, db, values, group)
    elif operation == "update":
        update(library, db, group, values)
    elif operation == "dissolve":
        db.execute("DELETE FROM version_groups WHERE id = ?", (group_id,))
    elif operation == "remove":
        key = values.get("entry_id")
        row = membership(db, key) if isinstance(key, str) else None
        if not row or row["group_id"] != group_id:
            raise library.error("version_changed")
        db.execute("DELETE FROM map_versions WHERE entry_id = ?", (key,))
    else:
        raise library.error("invalid_request")
