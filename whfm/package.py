"""Read the data ZIP into a checked set of entries. No path in the ZIP is a local destination."""

from io import BytesIO
import hashlib
import json
import re
import struct
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from PIL import Image

from . import packs, sharing
from .games import film_digest
from .images import ahead
from .transfer import CHUNK
from .library import FOLDER_COLORS, LibraryError, valid_games

MAX_DETAIL_PICTURES = 8 * 1024 * 1024  # Raw WebP bytes before base64 encoding for the gallery.


def require(condition):
    if not condition:
        raise LibraryError("import_invalid")


def fields(row, *keys):
    require(isinstance(row, dict) and row.keys() == set(keys))


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def text(value, limit=80, empty=False):
    require(isinstance(value, str) and value == value.strip() and (empty or value) and len(value) <= limit)
    require("\0" not in value)
    value.encode("utf-8")


def sizes(stream):
    """Bound the central directory before ZipFile builds its records. One disk, no comment.
    For ZIP64 accept the fixed record and locator written by the WHFM writer."""
    length = stream.seek(0, 2)
    if length > sharing.MAX_LARGE_PACKAGE:
        raise LibraryError("share_size")
    stream.seek(0)
    require(length >= 22 and stream.read(4) == b"PK\x03\x04")
    end = length - 22
    stream.seek(end)
    magic, disk, first, here, count, size, offset, comment = struct.unpack("<4s4H2LH", stream.read(22))
    require(magic == b"PK\x05\x06" and not disk and not first and not comment and here == count)
    large = offset + size != end
    if large:
        require(end >= 76)
        end -= 76
        stream.seek(end)
        tag, n, _, _, disk, first, here, count, size, offset = struct.unpack("<4sQ2H2L4Q", stream.read(56))
        loc, number, position, disks = struct.unpack("<4sLQL", stream.read(20))
        require((loc, number, position, disks) == (b"PK\x06\x07", 0, end, 1))
        require(tag == b"PK\x06\x06" and n == 44 and not disk and not first and here == count and offset + size == end)
    if count > sharing.MAX_FILES or size > sharing.MAX_FILES * 144:
        raise LibraryError("share_size")
    stream.seek(offset)
    for _ in range(count):
        head = stream.read(46)
        require(head[:4] == b"PK\x01\x02" and len(head) == 46)
        name, extra, note = struct.unpack_from("<3H", head, 28)
        require(0 < name <= 64 and not note and not any(head[34:36]))
        stream.seek(name, 1)
        if extra:
            large = True
            require(extra in (12, 20, 28) and struct.unpack("<HH", stream.read(4)) == (1, extra - 4))
            stream.seek(extra - 4, 1)
        require(stream.tell() <= end)
    require(stream.tell() == end)
    return count, length, large


class Member:
    """Reference into the private ZIP. Every pass checks the bytes, including the final copy."""
    def __init__(self, archive, name, facts, check):
        self.check = check
        fields(facts, "size", "sha256")
        self.archive, self.name = archive, name
        self.size, self.digest = facts["size"], facts["sha256"]
        require(type(self.size) is int and self.size == archive.getinfo(name).file_size > 0)

    def transfer(self, target=None, advance=None):
        checksum = hashlib.sha256()
        size = 0
        head = bytearray()
        with self.archive.open(self.name) as source:
            while block := source.read(CHUNK):
                self.check()
                if target is not None:
                    target.write(block)
                elif len(head) < sharing.FILM_PREFIX:
                    head.extend(block[:sharing.FILM_PREFIX - len(head)])
                size += len(block)
                checksum.update(block)
                if advance is not None:
                    advance(len(block))
        require(size == self.size and checksum.hexdigest() == self.digest)
        return bytes(head)

    def read(self):
        # Only the small, size-limited variants and thumbnails can be read in full.
        require(not self.name.endswith(".mov"))
        data = BytesIO()
        self.transfer(data)
        return data.getvalue()


def read_files(archive, count, length, large, check):
    rows = archive.infolist()
    names = {r.filename for r in rows}
    require(len(names) == len(rows) == count and "manifest.json" in names)
    total = sum(row.file_size for row in rows)
    if total > sharing.MAX_LARGE_PACKAGE:
        raise LibraryError("share_size")
    for row in rows:
        require(row.filename == row.orig_filename and not row.flag_bits & 1 and row.compress_type in (ZIP_STORED, ZIP_DEFLATED))
        if row.filename == "manifest.json":
            limit = sharing.MAX_MANIFEST
        elif re.fullmatch(r"pictures/[1-9][0-9]*\.webp", row.filename):
            limit = sharing.MAX_LARGE_PICTURE
        elif re.fullmatch(r"files/[1-9][0-9]*\.mov", row.filename):
            require(row.compress_type == ZIP_STORED and row.compress_size == row.file_size)
            limit = sharing.MAX_LARGE_PACKAGE
        else:
            require(re.fullmatch(r"files/[1-9][0-9]*\.(?:mvar|bin)", row.filename))
            limit = sharing.MAX_ORIGINAL
        if row.file_size > limit:
            raise LibraryError("share_size")
    manifest = json.loads(archive.read("manifest.json").decode("utf-8"), object_pairs_hook=unique)
    if isinstance(manifest, dict) and type(manifest.get("format")) is int and manifest["format"] > 6:
        raise LibraryError("import_newer")
    require(isinstance(manifest, dict) and type(manifest.get("format")) is int and 1 <= manifest["format"] <= 6)
    number = manifest["format"]
    pack = number in (4, 5) or number == 6 and "pack" in manifest
    fields(manifest, "format", "entries", "folders", "labels", "groups", "files", *(["pack"] if pack else []),
           *(["large"] if number == 6 else []))
    large_views = manifest.get("large", {})
    require(isinstance(large_views, dict) and all(isinstance(name, str) for name in large_views.values()))
    # A large view belongs to one small picture, and no picture is both.
    views = set(large_views.values())
    require(len(views) == len(large_views) and not views & large_views.keys())
    if any(row.file_size > sharing.MAX_PREVIEW for row in rows if row.filename.startswith("pictures/") and row.filename not in views):
        raise LibraryError("share_size")
    if manifest["format"] == 1:
        if max(length, total) > sharing.MAX_PACKAGE:
            raise LibraryError("share_size")
        require(not large and not any(name.endswith(".mov") for name in names))
    for category in ("entries", "folders", "labels", "groups"):
        require(isinstance(manifest[category], list) and len(manifest[category]) <= sharing.MAX_FILES)
    if pack:
        named = number == 5 or number == 6 and isinstance(manifest["pack"], dict) and bool(manifest["pack"].get("history"))
        packs.validate(manifest["pack"], len(manifest["entries"]), named)
    sharing.check_links(manifest)
    files = manifest.pop("files")
    require(isinstance(files, dict) and files.keys() == names - {"manifest.json"})
    return manifest, {name: Member(archive, name, facts, check) for name, facts in files.items()}


def picture(data, edge=sharing.SMALL_EDGE):
    require(sharing.simple_webp(data))
    with Image.open(BytesIO(data), formats=["WEBP"]) as image:
        require(image.n_frames == 1 and max(image.size) <= edge)
        require(not {"exif", "icc_profile", "xmp"}.intersection(image.info))
        image.load()
        return image.size


def enlarges(large, small):
    """Whether these can be two sizes of one picture. Each side was rounded to whole pixels, twice at most."""
    scale = max(large) / max(small)
    return scale > 1 and all(abs(long - short * scale) <= 2 * scale for long, short in zip(large, small))


def references(manifest, entries, take_picture):
    def optional(row, key):
        return [key] if manifest["format"] >= 3 and key in row else []

    folders, labels, assigned = set(), set(), set()
    for folder in manifest["folders"]:
        fields(folder, "name", "kind", "color", "entries", "cover", *optional(folder, "games"))
        text(folder["name"])
        kind = folder["kind"]
        key = kind, folder["name"].casefold()
        require(kind in sharing.SUFFIX and key not in folders and folder["color"] in ("", *FOLDER_COLORS))
        require(valid_games(kind, folder.get("games", [])))
        folders.add(key)
        if folder["cover"] is not None:
            take_picture(folder["cover"])
        require(isinstance(folder["entries"], list) and folder["entries"])
        for n in folder["entries"]:
            require(type(n) is int and n not in assigned and entries[n]["kind"] == kind)
            assigned.add(n)
    for label in manifest["labels"]:
        fields(label, "name", "entries", *optional(label, "as_list"))
        require(type(label.get("as_list", True)) is bool)
        text(label["name"], 40)
        key = label["name"].casefold()
        require(key not in labels and " ".join(label["name"].split()) == label["name"])
        labels.add(key)
        ids = label["entries"]
        require(isinstance(ids, list) and ids and len(ids) == len(set(ids)))
        kinds = ("map", "gametype") if manifest["format"] >= 6 else ("map",)
        require(all(type(n) is int and entries[n]["kind"] in kinds for n in ids))
    grouped = set()
    for group in manifest["groups"]:
        fields(group, "name", "entries", *optional(group, "order"))
        text(group["name"])
        require(isinstance(group["entries"], list) and group["entries"])
        game, parents = None, {}
        for member in group["entries"]:
            fields(member, "id", "designation", "parent")
            text(member["designation"], empty=True)
            n, parent = member["id"], member["parent"]
            require(type(n) is int and n not in grouped and entries[n]["kind"] == "map")
            game = game or entries[n]["game"]
            require(game == entries[n]["game"] and (parent is None or type(parent) is int))
            grouped.add(n)
            parents[n] = parent
        if "order" in group:
            order = group["order"]
            require(isinstance(order, list) and len(order) == len(parents))
            require(all(type(n) is int for n in order) and set(order) == parents.keys())
            positions = {n: pos for pos, n in enumerate(order)}
            require(all(parent is None or positions[parent] < positions[n] for n, parent in parents.items()))
        checked = set()
        for n in parents:
            chain = set()
            while n is not None and n not in checked:
                require(n in parents and n not in chain)
                chain.add(n)
                n = parents[n]
            checked.update(chain)


def variant_selection(rows, length):
    """Only sizes, kinds and optional game choices cross the wire. File names stay in the window."""
    require(isinstance(rows, list) and rows)
    if len(rows) >= sharing.MAX_FILES:
        raise LibraryError("share_size")
    total = 0
    for row in rows:
        fields(row, "size", "kind", "game")
        require(row["kind"] in ("map", "gametype") and type(row["size"]) is int and row["size"] > 0)
        require(row["game"] is None or isinstance(row["game"], str) and row["game"] in sharing.GAMES)
        if row["size"] > sharing.MAX_ORIGINAL:
            raise LibraryError("share_size")
        total += row["size"]
    require(total == length)
    return rows


def variant_games(data, kind):
    """Use the game readers, never a guess based on a directory or name."""
    matches = {}
    for game, kinds in sharing.GAMES.items():
        if kind not in kinds:
            continue
        try:
            meta = sharing.inspect_original(data, game, kind)
            if not meta:
                continue
            if meta["unknown_trailer"]:
                # MCC appends a download record. Keep it locally only when the plain variant
                # has exactly the same identity, as required for the existing ZIP export.
                plain = sharing.inspect_original(data[:meta["container_size"]], game, kind) if sharing.is_download(data) else None
                if not plain or plain["digest"] != meta["digest"]:
                    continue
            matches[game] = meta
        except (ValueError, IndexError, OverflowError, OSError, struct.error):
            continue
    if "Halo3" in matches:
        matches.pop("Halo3ODST", None)  # ODST also reads Halo 3's standard game types.
    return matches


def pack_variants(target, selection, read, check):
    """Make a private data ZIP from the accepted original bytes. Indices refer to the current upload."""
    entries, files, seen, downloads = [], {}, set(), {}
    result = {"indices": [], "skipped": [], "choices": []}
    with ZipFile(target, "w") as archive:
        for index, row in enumerate(selection):
            check()
            kind = row["kind"]
            data = read(row["size"])
            require(len(data) == row["size"])
            matches = variant_games(data, kind)
            if not matches:
                result["skipped"].append({"index": index, "reason": "export_unknown"})
                continue
            if len(matches) > 1 and row["game"] not in matches:
                result["choices"].append({"index": index, "games": list(matches)})
                continue
            game = next(iter(matches)) if len(matches) == 1 else row["game"]
            meta = matches[game]
            if meta["digest"] in seen:
                result["skipped"].append({"index": index, "reason": "import_duplicate"})
                continue
            seen.add(meta["digest"])
            number = len(entries) + 1
            name = f"files/{number}{sharing.SUFFIX[kind]}"
            archive.writestr(name, data)
            files[name] = {"size": len(data), "sha256": meta["raw_digest"]}
            if meta["unknown_trailer"]:
                downloads[name] = meta["raw_digest"]
            entries.append({"id": number, "game": game, "kind": kind, "file": name, "rating": None, "pictures": []})
            result["indices"].append(index)
        manifest = {"format": 2, "entries": entries, "folders": [], "labels": [], "groups": [], "files": files}
        archive.writestr("manifest.json", json.dumps(manifest, separators=(",", ":")))
    return result, downloads


def unpack(data, progress, check=lambda: None, *, single_variant=False, downloads=None):
    archive = None
    try:
        stream = BytesIO(data) if isinstance(data, bytes) else data
        limits = sizes(stream)
        archive = ZipFile(stream)
        check()
        manifest, files = read_files(archive, *limits, check)
        if single_variant:
            # The gallery detail is a small JSON response. Reject other contents before
            # decoding originals or expanding a highly compressed set of pictures.
            if (manifest.get("pack") or len(manifest["entries"]) != 1
                    or manifest["entries"][0]["kind"] not in ("map", "gametype")):
                raise LibraryError("gallery_changed")
            if sum(member.size for name, member in files.items() if name.startswith("pictures/")) > MAX_DETAIL_PICTURES:
                raise LibraryError("share_size")
        entries, pictures, used, contents = {}, {}, set(), set()
        film_bytes = sum(member.size for name, member in files.items() if name.endswith(".mov"))
        steps = film_bytes + 2 * sum(name.startswith("pictures/") for name in files)
        done = 0
        progress(0, steps)

        def advance(count):
            nonlocal done
            done += count
            progress(done, steps)

        def take_picture(name):
            require(name not in used and name.startswith("pictures/"))
            pictures[name] = picture(files[name].read())
            advance(1)
            used.add(name)

        for number, item in enumerate(manifest["entries"], 1):
            check()
            fields(item, "id", "kind", "game", "file", "rating", "pictures")
            require(type(item["id"]) is int and item["id"] == number)
            kind, name, rating = item["kind"], item["file"], item["rating"]
            require(name == f"files/{number}{sharing.SUFFIX[kind]}")
            require(rating is None or type(rating) is int and 1 <= rating <= 10)
            if kind == "film":
                member = files[name]
                head = member.transfer(advance=advance)
                meta = sharing.inspect_film(head, member.size, item["game"])
                require(meta)
                meta.update(digest=film_digest(member.digest, item["game"]), raw_digest=member.digest)
            else:
                meta = sharing.inspect_original(files[name].read(), item["game"], kind)
            require(meta and meta["digest"] not in contents)
            # Only exact files just recognized by pack_variants can carry a download record.
            if meta["unknown_trailer"]:
                require(downloads and downloads.get(name) == meta["raw_digest"])
            contents.add(meta["digest"])
            used.add(name)
            require(isinstance(item["pictures"], list))
            for path in item["pictures"]:
                take_picture(path)
            item["metadata"] = meta
            entries[number] = item
        references(manifest, entries, take_picture)
        # Decoding a large view takes a tenth of a second. The ZIP itself is read here, by one thread.
        large = manifest.get("large", {})
        require(large.keys() <= pictures.keys() and used.isdisjoint(large.values()))
        sizes_found = ahead(lambda data: picture(data, sharing.LARGE_EDGE), (files[name].read() for name in large.values()))
        for name, size in zip(large.values(), sizes_found, strict=True):
            check()
            pictures[name] = size
            used.add(name)
            advance(1)
        if large:  # only a larger picture of the same shape is a large view
            manifest["large"] = {small: name for small, name in large.items() if enlarges(pictures[name], pictures[small])}
        require(entries and used == files.keys())
        result = manifest, files, pictures, archive
        archive = None  # The preview now owns it.
        return result
    except LibraryError:
        raise
    except Exception as error:  # Archive, JSON, variant and image decoders can all refuse malformed input.
        raise LibraryError("import_invalid") from error
    finally:
        if archive is not None:
            archive.close()
