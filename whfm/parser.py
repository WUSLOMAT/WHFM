"""Read Halo 3 BLF map variants (.mvar) and game types (.bin) without changing their bytes."""

from datetime import datetime, timezone
import hashlib
import re
import struct
import zlib

# Observed layouts: the variant chunk decides the kind.
LAYOUTS = {
    "map": [(b"_blf", 1, 2), (b"athr", 3, 1), (b"mvar", 12, 1), (b"_eof", 1, 1)],
    "gametype": [(b"_blf", 1, 2), (b"athr", 3, 1), (b"gvar", 10, 1), (b"_eof", 1, 1)],
}
# Map variants from the Xbox 360, as MCC still hands them out: the header in the clear, the variant itself compressed.
OLD_MAP = [(b"_blf", 1, 2), (b"chdr", 9, 2), (b"_cmp", 1, 1), (b"_eof", 1, 1)]
OLD_MAP_SIZE = 57504  # of the unpacked variant, always
TAG = re.compile(rb"^[_a-z][_a-z0-9]{3}$")


class VariantError(ValueError):
    pass


def chunks(data):
    """Yield validated BLF chunks, stopping at the declared end-of-file chunk."""
    position = 0
    while position + 12 <= len(data):
        tag, size, major, minor = struct.unpack_from(">4sIHH", data, position)
        if size < 12 or position + size > len(data):
            raise VariantError("invalid_chunk")
        yield tag, position, size, major, minor
        position += size
        if tag == b"_eof":
            return
    raise VariantError("missing_eof")


def complete_blocks_after(data, position):
    """End of the complete chunks that follow _eof (for example _fsm)."""
    while position + 12 <= len(data):
        tag, size = struct.unpack_from(">4sI", data, position)
        if not TAG.match(tag) or size < 12 or position + size > len(data):
            break
        position += size
    return position


def identity(data, blocks):
    """SHA-256 of what makes a variant the same one: its bytes up to and including _eof, and whatever follows except the
    _fsm block and zeros. MCC appends _fsm to every download, each time a different one (who uploaded it, a file ID, a
    signature); the hash of the bytes up to _eof stands in it, so MCC tells variants apart the same way."""
    position = blocks[-1][1] + blocks[-1][2]
    end = complete_blocks_after(data, position)
    digest = hashlib.sha256(data[:position])
    while position < end:
        tag, size = struct.unpack_from(">4sI", data, position)
        if tag != b"_fsm":
            digest.update(data[position:position + size])
        position += size
    if any(data[end:]):
        digest.update(data[end:])
    return digest.hexdigest()


def content_digest(data):
    """The identity of a file's content; the whole file's hash when it is not a BLF container."""
    try:
        blocks = list(chunks(data))
    except VariantError:
        blocks = []
    return identity(data, blocks) if blocks and blocks[0][0] == b"_blf" else hashlib.sha256(data).hexdigest()


def is_download(data):
    """Whether MCC's _fsm block follows _eof, as in every file downloaded from a file share."""
    try:
        blocks = list(chunks(data))
    except VariantError:
        return False
    position = blocks[-1][1] + blocks[-1][2]
    end = complete_blocks_after(data, position)
    while position < end:
        tag, size = struct.unpack_from(">4sI", data, position)
        if tag == b"_fsm":
            return True
        position += size
    return False


# What parse_variant reads from a header, counted up when that grows: entries archived before are read again once.
READER = 5


def text_end(payload, cursor, width, most):
    """Where a text of the header ends and where the next field begins: at its zero, or at its full length of most characters
    without one. None for both when the file ends before."""
    for end in range(cursor, cursor + width * most, width):
        if end + width > len(payload):
            return None, None
        if not any(payload[end:end + width]):
            return end, end + width
    return cursor + width * most, cursor + width * most


# A game type has a four-bit prefix. Only realign the shared header, never the rule data.
# 8 ID bytes, at most 64 + 128 + 16 text bytes, 61 field bytes, one optional byte and one for the shift.
GAMETYPE_PREFIX = 8 + 64 + 128 + 16 + 61 + 2


def read_header(payload, result, is_map):
    """Name, description, author, creator XUID and date from the shared variant header. True for an untouched base map: no
    text, creator or date at all, only the map, and that in the second of its two places (all nine at hand were like this)."""
    if len(payload) < 8 or payload[:8] != bytes(8):
        return
    # Packed metadata starts with an eight-byte identifier, followed by text: name, description and author.
    cursor = 8
    for field, width, most, encoding in (("name", 2, 32, "utf-16-be"), ("description", 1, 128, "utf-8"), ("author_field", 1, 16, "utf-8")):
        end, following = text_end(payload, cursor, width, most)
        if end is None:
            return
        result[field] = payload[cursor:end].decode(encoding, errors="replace")
        cursor = following
    result["metadata_status"] = "read"
    bitstream = payload[cursor:]
    if len(bitstream) * 8 >= 198:
        bits = int.from_bytes(bitstream[:61], "big")
        width = len(bitstream[:61]) * 8
        def read_bits(start, length):
            return (bits >> (width - start - length)) & ((1 << length) - 1)
        xuid = read_bits(6, 64)
        # A map variant names its map twice as a 32-bit map ID (bits 262 and 450); only matching values count.
        # It is read whatever the marker and XUID say: all 90 real map variants carry two matching, known IDs,
        # also those with another marker or without a creator.
        if is_map and width >= 482:
            first, second = read_bits(262, 32), read_bits(450, 32)
            untouched = bool(second) and not any((first, xuid, read_bits(134, 64), result["name"], result["description"], result["author_field"]))
            if first == second or untouched:
                result["map_id"] = second or None
            if untouched:
                return True
        # Creator ID and date stand on their own, whatever the six bits in front say: measured on 131 map variants, all have a
        # date, also those with other bits (Bungie's own among them) and those without a creator ID.
        if xuid >> 48 == 0x0009:
            result["xuid"] = f"{xuid:016x}"
        if read_bits(134, 32) == 0:
            timestamp = read_bits(166, 32)
            if timestamp:  # zero is an empty field, not 1970
                result["variant_date"] = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def old_map_header(head):
    """The 248 header bytes that an old map variant holds twice, in chdr and in the compressed variant."""
    text = lambda raw: raw.split(b"\0")[0].decode("utf-8", errors="replace")
    xuid, date = struct.unpack_from(">Q", head, 0xC0)[0], struct.unpack_from(">Q", head, 0xD0)[0]
    return {"name": head[0x08:0x28].decode("utf-16-be", errors="replace").split("\0")[0], "description": text(head[0x28:0xA8]),
            "map_id": struct.unpack_from(">i", head, 0xE0)[0], "xuid": f"{xuid:016x}" if xuid >> 48 == 0x0009 else None,
            "variant_date": datetime.fromtimestamp(date, timezone.utc).isoformat() if 0 < date < 1 << 32 else None}


def read_old_map(data, blocks):
    """What an old map variant tells about itself, or None when anything differs from the measured layout or the two headers
    disagree. The first eight header bytes always differ and are left out. Never unpacks more than one variant's size."""
    if [size for _, _, size, _, _ in blocks[:2]] != [48, 264] or blocks[-1][2] != 17:
        return None
    clear, (_, start, size, _, _) = data[64:312], blocks[2]
    packed = data[start + 12:start + size]
    if packed[:5] != struct.pack(">BI", 0, OLD_MAP_SIZE):
        return None
    stream = zlib.decompressobj()
    try:
        variant = stream.decompress(packed[5:], OLD_MAP_SIZE + 1)
    except zlib.error:
        return None
    if len(variant) != OLD_MAP_SIZE or not stream.eof or variant[:12] != struct.pack(">4sIHH", b"mapv", OLD_MAP_SIZE, 12, 1):
        return None
    header, inner = old_map_header(clear), variant[16:264]
    # Creator, date and map as they stand there: two different values that both mean nothing are no agreement.
    if header != old_map_header(inner) or any(clear[start:end] != inner[start:end] for start, end in ((0xC0, 0xC8), (0xD0, 0xD8), (0xE0, 0xE4))) or any(struct.unpack_from(">i", head, 0xB8)[0] != 10 for head in (clear, inner)):  # 10: a map variant
        return None
    return {**header, "author_field": clear[0xA8:0xB8].split(b"\0")[0].decode("utf-8", errors="replace"), "metadata_status": "read"}


def known_layout(blocks):
    """"map" or "gametype" when a file has exactly the blocks of a Halo 3 variant, with their sizes; otherwise None."""
    layout = [(tag, major, minor) for tag, _, _, major, minor in blocks]
    found = next((name for name, expected in LAYOUTS.items() if layout == expected), None)
    return found if found and (blocks[0][2], blocks[1][2], blocks[-1][2]) == (48, 80, 17) else None


def parse_variant(data, kind="map"):
    """kind is only used when the layout is unknown; a known layout decides it."""
    result = {
        "digest": content_digest(data), "raw_digest": hashlib.sha256(data).hexdigest(),
        "size": len(data), "game": "Halo3", "kind": kind,
        "name": "", "description": "", "author_field": "",
        "variant_date": None, "metadata_status": "unknown",
        "xuid": None, "container_size": None,
        "trailer_bytes": None, "unknown_trailer": False,
        "placeholder": False, "mode": None, "map_id": None, "reader": READER,
    }
    try:
        blocks = list(chunks(data))
    except VariantError:
        return result
    layout = [(tag, major, minor) for tag, _, _, major, minor in blocks]
    old_map = read_old_map(data, blocks) if layout == OLD_MAP else None
    if old_map:
        eof = blocks[-1][1] + blocks[-1][2]
        end = complete_blocks_after(data, eof)
        result.update(old_map, kind="map", container_size=eof, trailer_bytes=len(data) - eof, unknown_trailer=end > eof or any(data[end:]))
        return result
    found = known_layout(blocks)
    if found is None:
        return result
    result["kind"] = found
    eof = blocks[-1][1] + blocks[-1][2]
    end = complete_blocks_after(data, eof)
    result.update(container_size=eof, trailer_bytes=len(data) - eof, unknown_trailer=end > eof or any(data[end:]))
    _, start, size, _, _ = blocks[2]
    payload = data[start + 12:min(start + size, start + 12 + GAMETYPE_PREFIX)] if found == "gametype" else data[start + 12:start + size]
    if found == "gametype":
        if not payload:
            return result
        # Game types: the first four bits are the base mode; the header follows four bits later, in Escalation Slayer (12)
        # after one more byte, a 1 in all eleven files at hand.
        result["mode"] = payload[0] >> 4
        payload = bytes(((payload[i] << 4) | (payload[i + 1] >> 4)) & 0xFF for i in range(len(payload) - 1))
        if result["mode"] == 12 and payload[:1] == b"\x01":
            payload = payload[1:]
    result["placeholder"] = bool(read_header(payload, result, is_map=found == "map")) and len(data) == 304
    return result
