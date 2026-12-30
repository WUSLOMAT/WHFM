"""Read Halo 3 films (.mov) from their header only; the recorded film data is never parsed."""

from datetime import datetime, timezone
import struct

# Observed layout: big-endian BLF chunk headers as in map variants, but the contents of chdr and flmh are
# little-endian, and so is the length of the flmd chunk that follows: in all films at hand _eof comes right after it.
LAYOUT = [(b"_blf", 48, 1, 2), (b"chdr", 264, 9, 2), (b"athr", 80, 3, 1), (b"flmh", 64640, 10, 1)]
CHDR, FLMH = 48, 392
HEADER_SIZE = FLMH + 64640 + 16  # through the header of the flmd chunk
# Players: UTF-16LE gamertags in 184-byte slots; only the first 16 slots hold names, later ones hold other data.
PLAYER_SLOTS, PLAYER_OFFSET, PLAYER_STRIDE, PLAYER_NAME = 16, 808, 184, 64


def starts_with_chunks(head, expected):
    """Check each chunk header at the boundary given by the preceding one, even for an incomplete film."""
    position = 0
    for tag, length, major, minor in expected:
        if len(head) < position + 12 or struct.unpack_from(">4sIHH", head, position) != (tag, length, major, minor):
            return False
        position += length
    return True


def layout_of(head, expected, size):
    """The expected chunks, then flmd, whose little-endian length includes its own 12-byte header."""
    position = sum(length for _, length, *_ in expected)
    return (starts_with_chunks(head, expected) and len(head) >= position + 12 and head[position:position + 4] == b"flmd"
            and 12 <= struct.unpack_from("<I", head, position + 4)[0] <= size - position)


def utf16_bytes(data, start, limit):
    """A text of a field of limit bytes, up to its zero or the field's end."""
    end = start
    while end + 2 <= min(len(data), start + limit) and data[end:end + 2] != b"\0\0":
        end += 2
    return data[start:end]


def utf16_text(data, start, limit):
    return utf16_bytes(data, start, limit).decode("utf-16-le", errors="replace")


def byte_text(data, start, limit):
    field = data[start:start + limit]
    end = field.find(b"\0")
    return field[:end if end >= 0 else len(field)].decode("utf-8", errors="replace")


def parse_film(head, size):
    """head: the first HEADER_SIZE bytes of the file (or all of it); size: the real file size.

    The identity of a film is the SHA-256 of the whole file; the caller adds digest and raw_digest.
    """
    result = {
        "size": size, "game": "Halo3", "kind": "film",
        "name": "", "description": "", "author_field": "",
        "variant_date": None, "metadata_status": "unknown",
        "xuid": None, "container_size": None,
        "trailer_bytes": None, "unknown_trailer": False,
        "placeholder": False, "mode": None,
        "length_seconds": None, "base_map": "", "base_map_path": "", "players": [], "map_id": None,
    }
    if not layout_of(head, LAYOUT, size):
        return result
    # chdr, offsets from the start of the chunk: title, MCC's summary, creator, round start, length in seconds, map ID.
    result["name"] = utf16_text(head, CHDR + 24, 32)
    result["description"] = byte_text(head, CHDR + 56, 152)
    xuid = struct.unpack_from("<Q", head, CHDR + 208)[0]
    started, length = struct.unpack_from("<I", head, CHDR + 224)[0], struct.unpack_from("<I", head, CHDR + 232)[0]
    if xuid >> 48 == 0x0009:
        result["xuid"] = f"{xuid:016x}"
    if started:
        result["variant_date"] = datetime.fromtimestamp(started, timezone.utc).isoformat()
    result["length_seconds"] = length
    result["map_id"] = struct.unpack_from("<I", head, CHDR + 240)[0] or None
    # flmh: the base map as halo3\maps\<name>, then the players.
    result["base_map_path"] = byte_text(head, FLMH + 356, 256)
    result["base_map"] = result["base_map_path"].replace("/", "\\").rsplit("\\", 1)[-1]
    for slot in range(PLAYER_SLOTS):
        name = utf16_text(head, FLMH + PLAYER_OFFSET + slot * PLAYER_STRIDE, PLAYER_NAME)
        if name:
            result["players"].append(name)
    result["metadata_status"] = "read"
    return result
