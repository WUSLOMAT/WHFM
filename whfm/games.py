"""Read map variants, game types and films of the other MCC games: Halo: Reach, Halo 4, Halo 2: Anniversary, Halo 3: ODST and
Halo 2. Only the header fields that were measured on real files; what a file does not say stays empty.

The game always comes from MCC's folder. A file counts as read only when it also has that game's layout."""

from datetime import datetime, timezone
import hashlib
import re
import struct

from .films import HEADER_SIZE, byte_text, layout_of, utf16_bytes, utf16_text
from .parser import GAMETYPE_PREFIX, READER, VariantError, chunks, complete_blocks_after, content_digest, parse_variant, read_header

# MCC's folder below LocalFiles/<profile> and Temporary/UserContent, and what WHFM reads there.
GAMES = {"Halo3": ("map", "gametype", "film"), "HaloReach": ("map", "gametype", "film"), "Halo4": ("map", "gametype", "film"),
         "Halo2A": ("map", "gametype", "film"), "Halo3ODST": ("gametype", "film"), "Halo2": ("gametype",)}
# Reach, Halo 4 and Halo 2: Anniversary share one header (chdr 10.2, little-endian); the versions of the other chunks, the place
# of the map's file path in flmh, and the mode by category (engine 2) or, without a category, by engine. Compared with the game
# types MCC ships (473, 157 and 261 files); category 0 is a mode like the others, a number that is not listed stays out.
# "sizes" are those of the whole chunks, always the same; a shorter one is a cut file.
MEGALO = {
    "HaloReach": {"mvar": (31, 1), "mpvr": (54, 1), "sizes": {"mvar": 28712, "mpvr": 20520}, "flmh": (13838, 2, 128288), "map_path": 1516, "engines": {1: "Forge", 3: "Campaign", 4: "Firefight"},
                  "modes": {0: "Capture the Flag", 1: "Slayer", 2: "Oddball", 3: "King of the Hill", 4: "Juggernaut", 5: "Territories", 6: "Assault",
                            7: "Infection", 9: "Invasion", 10: "Stockpile", 11: "Action Sack", 12: "Race", 13: "Headhunter", 16: "Action Sack"}},
    "Halo4": {"mvar": (50, 1), "mpvr": (132, 1), "sizes": {"mvar": 28712, "mpvr": 31784}, "flmh": (19599, 1, 185568), "map_path": 119300, "engines": {1: "Forge"},
              "modes": {0: "Capture the Flag", 1: "Slayer", 2: "Oddball", 3: "King of the Hill", 5: "Flood", 6: "Ricochet", 7: "Extraction",
                        8: "Dominion", 9: "Regicide", 11: "Grifball"}},
    "Halo2A": {"mvar": (52, 1), "mpvr": (137, 1), "sizes": {"mvar": 29736, "mpvr": 31784}, "flmh": (21808, 1, 185568), "map_path": 119300, "engines": {1: "Forge"},
               "modes": {0: "Capture the Flag", 1: "Slayer", 2: "Oddball", 3: "King of the Hill", 4: "Juggernaut", 5: "Infection", 6: "Ricochet",
                         7: "Assault", 8: "Territories", 9: "Race"}},
}
HALO2_MODES = {1: "Capture the Flag", 2: "Slayer", 3: "Oddball", 4: "King of the Hill", 7: "Juggernaut", 8: "Territories", 9: "Assault"}
# The modes Halo 3 has too keep its number, so that one filter finds them in every game.
SHARED_MODES = {"Capture the Flag": 1, "Slayer": 2, "Oddball": 3, "King of the Hill": 4, "Forge": 5, "VIP": 6, "Juggernaut": 7, "Territories": 8,
                "Assault": 9, "Infection": 10, "Gun Game": 12}
CHDR, FLMH = 48, 48 + 704 + 80  # in films athr stands between chdr and flmh
ODST_FILM = [(b"_blf", 48, 1, 2), (b"chdr", 264, 9, 3), (b"athr", 80, 3, 1), (b"flmh", 64384, 10, 2)]
FILM_HEADER = FLMH + 185568 + 56 + 12  # the longest film header, through the start of flmd
HALO2_SIZE = 848


def megalo_film_layout(game):
    major, minor, length = MEGALO[game]["flmh"]
    return [(b"_blf", 48, 1, 2), (b"chdr", 704, 10, 2), (b"athr", 80, 3, 1), (b"flmh", length, major, minor), (b"ssig", 56, 1, 1)]


def film_header_size(game):
    """Read through the start of flmd in the format of this game."""
    if game == "Halo3":
        return HEADER_SIZE
    if game == "Halo3ODST":
        return sum(length for _, length, *_ in ODST_FILM) + 12
    return FLMH + MEGALO[game]["flmh"][2] + 56 + 12


def film_digest(sha256, game):
    """A film's identity: the hash of the whole file, and for every game but Halo 3 the game too, as for variants."""
    return sha256 if game == "Halo3" else hashlib.sha256(f"{game}\0{sha256}".encode()).hexdigest()


def variant_digest(data, game):
    """A variant's identity: its content, and for every game but Halo 3 the game too, so that a file two games share (some of
    ODST's game types) stays two variants and never goes into the other game's folder."""
    if game == "Halo2" and not any(data[HALO2_SIZE:]):
        data = data[:HALO2_SIZE]  # no container: zeros behind the measured size do not count, as after _eof
    digest = content_digest(data)
    return digest if game == "Halo3" else hashlib.sha256(f"{game}\0{digest}".encode()).hexdigest()


def set_mode(result, name):
    if name in SHARED_MODES:
        result["mode"] = SHARED_MODES[name]
    elif name:
        result["mode_text"] = name


def seconds(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if 0 < value < 1 << 32 else None


def plain(text):
    """A text as shown: MCC's keys for its own translated texts ("$...") and fillers that are no text stay out."""
    text = text.strip()
    return "" if text.startswith("$") or not all(char.isprintable() and char != "\ufffd" or char in "\r\n\t" for char in text) else text


def name_of(text):
    """A name; of a key such as "$hr_gvar_Team_Snipers" the words."""
    text = text.strip()
    return plain(re.sub(r"^\$(?:[a-z0-9]+_)?(?:[gm]var_)?", "", text).replace("_", " ")) if text.startswith("$") else plain(text)


def read_chdr(data, result):
    """The header Reach, Halo 4 and Halo 2: Anniversary share. The creator's name in it can be a filler, empty or another one
    than the ID's ("343 Industries" in a player's own map), so it counts only without an ID."""
    at = lambda layout, offset: struct.unpack_from(layout, data, CHDR + offset)[0]
    map_id, xuid = at("<i", 60), at("<Q", 80)
    result.update(name=name_of(utf16_text(data, CHDR + 144, 256)), description=plain(utf16_text(data, CHDR + 400, 256)),
                  variant_date=seconds(at("<Q", 72)), map_id=map_id if map_id > 0 else None, metadata_status="read")
    if xuid >> 48 == 0x0009:
        result["xuid"] = f"{xuid:016x}"
    else:
        result["author_field"] = plain(byte_text(data, CHDR + 88, 16))


def read_megalo(data, blocks, game, result):
    """A map variant or game type of Reach, Halo 4 or Halo 2: Anniversary."""
    layout, rules = [(tag, (major, minor)) for tag, _, _, major, minor in blocks], MEGALO[game]
    kind = next((kind for kind, tag in (("map", "mvar"), ("gametype", "mpvr"))
                 if layout == [(b"_blf", (1, 2)), (b"chdr", (10, 2)), (tag.encode(), rules[tag]), (b"_eof", (1, 1))]
                 and blocks[2][2] >= rules["sizes"][tag]), None)
    if not kind or [block[2] for block in blocks[:2]] != [48, 704] or blocks[-1][2] != 17:
        return False
    read_chdr(data, result)
    result["kind"] = kind
    if kind == "gametype":
        category, engine = struct.unpack_from("<b", data, CHDR + 64)[0], data[blocks[2][1] + 40] >> 4
        set_mode(result, rules["modes"].get(category) if engine == 2 else rules["engines"].get(engine) if category == -1 else None)
    return True


def read_odst(data, blocks, result):
    """A game type of ODST: Halo 3's layout. In Firefight (mode 11) and Gun Game (12) eight more bits stand between the mode
    and the header."""
    layout = [(tag, major, minor) for tag, _, _, major, minor in blocks]
    if layout != [(b"_blf", 1, 2), (b"athr", 3, 1), (b"gvar", 10, 1), (b"_eof", 1, 1)] or [block[2] for block in blocks[:2]] != [48, 80] or blocks[-1][2] != 17:
        return False
    start = blocks[2][1] + 12
    payload = data[start:min(start + GAMETYPE_PREFIX, blocks[2][1] + blocks[2][2])]
    mode = payload[0] >> 4 if payload else 0
    if mode in (11, 12):
        payload = payload[1:]
    read_header(bytes(((payload[i] << 4) | (payload[i + 1] >> 4)) & 0xFF for i in range(len(payload) - 1)), result, is_map=False)
    if result["metadata_status"] != "read":
        return False
    result.update(kind="gametype", name=name_of(result["name"]), description=plain(result["description"]), author_field=plain(result["author_field"]))
    if mode in SHARED_MODES.values():
        result["mode"] = mode
    elif mode == 11:
        result["mode_text"] = "Firefight"
    return True


def read_halo2(data, result):
    """A game type of Halo 2 as MCC saves it: 848 bytes, no container. The name stands in it twice."""
    if len(data.rstrip(b"\0")) > HALO2_SIZE or len(data) < HALO2_SIZE:
        return False
    name, mode = utf16_text(data, 4, 64), struct.unpack_from("<I", data, 68)[0]
    xuid = struct.unpack_from("<Q", data, 824)[0]
    # Both names as they stand there, up to their zero; what follows it, or the field after a full one, does not count.
    if not plain(name) or utf16_bytes(data, 4, 64) != utf16_bytes(data, 304, 64) or mode not in HALO2_MODES:
        return False
    result.update(kind="gametype", name=plain(name), description=plain(utf16_text(data, 560, 256)), metadata_status="read",
                  variant_date=seconds(struct.unpack_from("<Q", data, 816)[0]), xuid=f"{xuid:016x}" if xuid >> 48 == 0x0009 else None)
    set_mode(result, HALO2_MODES[mode])
    return True


def parse_game_variant(data, kind, game):
    """parse_variant for the game of the folder the file lies in. Halo 3 is read as before."""
    if game == "Halo3":
        return parse_variant(data, kind)
    result = {"digest": variant_digest(data, game), "raw_digest": hashlib.sha256(data).hexdigest(), "size": len(data), "game": game, "kind": kind,
              "name": "", "description": "", "author_field": "", "variant_date": None, "metadata_status": "unknown", "xuid": None,
              "container_size": None, "trailer_bytes": None, "unknown_trailer": False, "placeholder": False, "mode": None, "map_id": None, "reader": READER}
    if game == "Halo2":
        read_halo2(data, result)
        return result
    try:
        blocks = list(chunks(data))
    except VariantError:
        return result
    if read_odst(data, blocks, result) if game == "Halo3ODST" else read_megalo(data, blocks, game, result):
        eof = blocks[-1][1] + blocks[-1][2]
        end = complete_blocks_after(data, eof)
        result.update(container_size=eof, trailer_bytes=len(data) - eof, unknown_trailer=end > eof or any(data[end:]))
    return result


def parse_game_film(head, size, game):
    """parse_film for the other games. head: at least film_header_size(game) bytes, or the whole file."""
    result = {"size": size, "game": game, "kind": "film", "name": "", "description": "", "author_field": "", "variant_date": None,
              "metadata_status": "unknown", "xuid": None, "container_size": None, "trailer_bytes": None, "unknown_trailer": False,
              "placeholder": False, "mode": None, "length_seconds": None, "base_map": "", "base_map_path": "", "players": [], "map_id": None}
    if game == "Halo3ODST":
        if not layout_of(head, ODST_FILM, size):
            return result
        # chdr as in Halo 3's films. Players are not read: only one film was there to compare.
        at = lambda layout, offset: struct.unpack_from(layout, head, CHDR + offset)[0]
        xuid = at("<Q", 208)
        result.update(name=utf16_text(head, CHDR + 24, 32).strip(), description=byte_text(head, CHDR + 56, 152), variant_date=seconds(at("<I", 224)),
                      length_seconds=at("<I", 232), map_id=at("<I", 240) or None, xuid=f"{xuid:016x}" if xuid >> 48 == 0x0009 else None)
        path = byte_text(head, CHDR + 264 + 80 + 356, 256)
    elif game in MEGALO:
        rules = MEGALO[game]
        if not layout_of(head, megalo_film_layout(game), size):
            return result
        read_chdr(head, result)
        duration = struct.unpack_from("<i", head, CHDR + 656)[0]
        result["length_seconds"] = duration if duration >= 0 else None
        path = byte_text(head, FLMH + rules["map_path"], 256)
    else:
        return result
    result.update(base_map_path=path, base_map=path.replace("/", "\\").rsplit("\\", 1)[-1], metadata_status="read")
    return result
