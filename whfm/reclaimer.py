"""Project Reclaimer's files: where they are and what a map or game-type JSON holds.

Measured on files of Reclaimer 0.9.5 and 0.9.22. A map JSON (version 1) has name, base_map {id, stem, title}, hosting
(server settings, with a password field), mode, rules and map {name, engine_build, data, objects, author, frozen}.
map.data (base64) is an unpacked Halo 3 map variant, little-endian: 8 zero bytes, the base map's name (UTF-16, 32 bytes),
its description (128 bytes), the author field (16 bytes), the edit time (Unix seconds, u32 at 208), the map ID (u32 at
224), the number of the map's own objects (u16 at 250) and of all objects (u16 at 252). From 304 on every object has 84
bytes and starts with flags: objects of the map have 0x89 or 0x09, objects placed in Forge 0x83, empty slots 0. Bit
0x80 varies on its own (0x89 and 0x09 are both objects of the map), so a placed object is 0x03 without that bit.
map.frozen ("FRZ1") holds Reclaimer's own building blocks; how many it places is not read, only that there are some.
A game-type JSON has name, mode (text such as "Slayer" or "Forge"), base_map, rules, options and author, no map data.
A playlist (Playlists/<name>.playlist.json, version 2) has name, vote_seconds and games, each a map and a game type by
their names only; Reclaimer also keeps weights and anti-cheat there, which WHFM leaves as they are.
Neither has a XUID: the author is the name the player chose in Reclaimer, which can change at any time.
"""
import base64
import binascii
import hashlib
import json
import os
import struct
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

FOLDERS = {"map": "Maps", "gametype": "Game Modes", "film": "Films", "playlist": "Playlists"}
# Reclaimer also takes MCC's .mvar and .bin in Maps and Game Modes (its README); films are BLF like MCC's .mov.
SUFFIXES = {"map": (".json", ".mvar"), "gametype": (".json", ".bin"), "film": (".film",), "playlist": (".json",)}
PLAYLIST = ".playlist.json"
# Reclaimer's own game types, which it writes there itself, like the game types MCC ships.
OWN_GAME_TYPES = "project reclaimer"
MODS = "Mods"
# Files in the Reclaimer folder WHFM never opens: they hold the player's private keys.
PRIVATE = {"profile.json", "stats-key.json"}
# Reclaimer's mode text, without spaces and case, as Halo 3 base mode; other texts stay text.
MODES = {"ctf": 1, "capturetheflag": 1, "slayer": 2, "oddball": 3, "koth": 4, "kingofthehill": 4, "forge": 5,
         "sandbox": 5, "vip": 6, "juggernaut": 7, "territories": 8, "assault": 9, "infection": 10, "gungame": 12}
OBJECTS, OBJECT_SIZE = 304, 84
PLACED, VARYING = 0x03, 0x80  # an object placed in Forge, apart from the bit that varies on its own
DOCUMENTS = uuid.UUID("FDD39AD0-238F-46AF-ADB4-6C85480369C7")  # FOLDERID_Documents


def documents_folder():
    """The Windows Documents folder, also where it was moved (to OneDrive, for example)."""
    if sys.platform == "win32":
        import ctypes
        try:
            guid = (ctypes.c_char * 16).from_buffer_copy(DOCUMENTS.bytes_le)
            path = ctypes.c_wchar_p()
            shell32 = ctypes.windll.shell32
            shell32.SHGetKnownFolderPath.restype = ctypes.c_long
            if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(path)) == 0:
                try:
                    return Path(path.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path)
        except (OSError, AttributeError, ValueError):
            pass
    return Path.home() / "Documents"


def default_root():
    return documents_folder() / "My Games" / "Project Reclaimer"


def walk(base, failed=None):
    """Every file below a folder, not through junctions or symbolic links (a link back to the top level would read it)."""
    found, folders = [], [base]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError as error:
            if failed and not (folder == base and isinstance(error, FileNotFoundError)):
                failed(folder, error)
            continue
        for entry in entries:
            if entry.is_symlink() or entry.is_junction():
                continue
            if entry.is_dir(follow_symlinks=False):
                folders.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                found.append(Path(entry.path))
    return sorted(found)


def files(root, failed=None):
    """The map variants, game types and films in Reclaimer's folders, subfolders included, as (path, kind). Never the
    folder's top level (where profile.json and stats-key.json are), never Reclaimer's own game types."""
    for kind, folder in FOLDERS.items():
        base = root / folder
        if base.is_symlink() or base.is_junction():
            continue
        for path in walk(base, failed):
            relative = path.relative_to(base).parts
            if path.suffix.lower() not in SUFFIXES[kind] or path.name.lower() in PRIVATE or not path.is_file():
                continue
            if kind == "playlist" and not path.name.lower().endswith(PLAYLIST):
                continue
            if kind == "gametype" and len(relative) > 1 and relative[0].lower() == OWN_GAME_TYPES:
                continue
            yield path, kind


def own_file(path, root):
    """A file WHFM may move out of Reclaimer's folder: of a kind it reads, inside Maps, Game Modes or Films by its plain
    path, not reached through a junction, a symbolic link or "..", an existing file and none of the private ones."""
    plain = Path(os.path.abspath(path))
    folders = [os.path.normcase(str(Path(root) / folder)) + os.sep for folder in FOLDERS.values()]
    inside = any(os.path.normcase(str(plain)).startswith(folder) for folder in folders)
    return (".." not in Path(path).parts and inside and plain.suffix.lower() in {".json", ".mvar", ".bin", ".film"}
            and plain.name.lower() not in PRIVATE and plain.is_file() and not plain.is_symlink()
            and os.path.normcase(str(plain.resolve())) == os.path.normcase(str(plain)))


def own_game_type_names(root):
    """The names of Reclaimer's own game types (Game Modes/Project Reclaimer), which a playlist may use; WHFM does not list
    them as files, as it does not list the game types MCC ships."""
    names = []
    base = Path(root) / FOLDERS["gametype"]
    try:
        own = next((folder for folder in base.iterdir() if folder.is_dir() and folder.name.lower() == OWN_GAME_TYPES), None) if base.is_dir() else None
    except OSError:
        own = None
    for path in walk(own) if own and not own.is_symlink() and not own.is_junction() else []:
        if path.suffix.lower() == ".json":
            try:
                name = text(json.loads(path.read_text(encoding="utf-8")).get("name"))
            except Exception:  # whatever one file holds
                continue
            if name:
                names.append(name)
    return names


def mod_map_names(root):
    """The names of the maps Reclaimer's mods bring (Mods/**/multiplayer/<map>.json, Title.Neutral), which a playlist may
    use. Nothing else in Mods is read, and WHFM does not list these maps."""
    names = []
    base = Path(root) / MODS
    if not base.is_dir() or base.is_symlink() or base.is_junction():
        return names
    for path in walk(base):
        if path.suffix.lower() == ".json" and path.parent.name.lower() == "multiplayer":
            try:
                name = text(json.loads(path.read_text(encoding="utf-8-sig")).get("Title").get("Neutral"))
            except Exception:  # whatever one file holds
                continue
            if name:
                names.append(name)
    return names


def parse_playlist(data):
    """What a Reclaimer playlist tells: name, vote time and its games as pairs of a map and a game type, both by name.
    Only pairs with two names are taken; every other field stays in the file as it is."""
    digest = hashlib.sha256(data).hexdigest()
    result = {"digest": digest, "raw_digest": digest, "size": len(data), "game": "Halo3", "kind": "playlist",
              "format": "reclaimer", "name": "", "description": "", "author_field": "", "creator_name": "",
              "variant_date": None, "metadata_status": "unknown", "xuid": None, "container_size": None,
              "placeholder": False, "rotation": []}
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return result
    if not isinstance(document, dict):
        return result
    result["name"] = text(document.get("name"))
    if type(document.get("vote_seconds")) is int and document["vote_seconds"] >= 0:
        result["vote_seconds"] = document["vote_seconds"]
    games = document["games"][:1000] if isinstance(document.get("games"), list) else []  # a longer list would only slow down every answer
    result["rotation"] = [{"map": text(game.get("map")), "game": text(game.get("game"))} for game in games
                          if isinstance(game, dict) and text(game.get("map")) and text(game.get("game"))]
    result["metadata_status"] = "read" if result["name"] else "unknown"
    return result


def text(value, limit=200):
    """A text without half characters, which JSON can hold (a cut emoji) but no database and no page can."""
    return "".join("\ufffd" if "\ud800" <= character <= "\udfff" else character for character in value.strip()[:limit]) if isinstance(value, str) else ""


def parse_reclaimer(data, kind):
    """What a Reclaimer map or game-type JSON tells about itself. The identity is the SHA-256 of the whole file; hosting
    (with its password) and rules are not taken over."""
    if kind == "playlist":
        return parse_playlist(data)
    digest = hashlib.sha256(data).hexdigest()
    result = {"digest": digest, "raw_digest": digest, "size": len(data), "game": "Halo3", "kind": kind,
              "format": "reclaimer", "name": "", "description": "", "author_field": "", "creator_name": "",
              "variant_date": None, "metadata_status": "unknown", "xuid": None, "container_size": None,
              "placeholder": False}
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return result
    if not isinstance(document, dict):
        return result
    result["name"] = text(document.get("name"))
    base = document.get("base_map") if isinstance(document.get("base_map"), dict) else {}
    if type(base.get("id")) is int:
        result["map_id"] = base["id"]
    if kind == "map":
        content = document.get("map") if isinstance(document.get("map"), dict) else {}
        result["creator_name"] = text(content.get("author"), 64)
        try:
            raw = base64.b64decode(content.get("data") or "", validate=True)
        except (binascii.Error, ValueError, TypeError):
            raw = b""
        if len(raw) >= OBJECTS and raw[:8] == bytes(8):
            result["description"] = raw[40:168].split(b"\0", 1)[0].decode("utf-8", "replace").strip()
            stamp = struct.unpack_from("<I", raw, 208)[0]
            if stamp:
                result["variant_date"] = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
            if "map_id" not in result and struct.unpack_from("<I", raw, 224)[0]:
                result["map_id"] = struct.unpack_from("<I", raw, 224)[0]
            total = struct.unpack_from("<H", raw, 252)[0]
            if OBJECTS + total * OBJECT_SIZE <= len(raw):
                result["placed_objects"] = sum((struct.unpack_from("<I", raw, OBJECTS + index * OBJECT_SIZE)[0] & ~VARYING) == PLACED
                                               for index in range(total))
        frozen = content.get("frozen")
        if isinstance(frozen, str) and frozen:
            try:
                result["reclaimer_blocks"] = base64.b64decode(frozen, validate=True)[:4] == b"FRZ1"
            except (binascii.Error, ValueError):
                pass
    else:
        result["creator_name"] = text(document.get("author"), 64)
        mode = text(document.get("mode"), 40)
        key = "".join(character for character in mode.lower() if character.isalnum())
        if key in MODES:
            result["mode"] = MODES[key]
        elif mode:
            result["mode_text"] = mode
    result["metadata_status"] = "read" if result["name"] else "unknown"
    return result
