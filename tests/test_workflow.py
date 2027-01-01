"""End-to-end file operations in temporary MCC and archive directories."""

import base64
import builtins
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import warnings
from zipfile import ZipFile
import zlib
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
import http.client

from io import BytesIO
import sqlite3

from PIL import Image

# Nothing in this suite may reach the network or real user data. PlayerDB points at a closed local port
# (read when whfm.creators is imported); setUpModule also blocks urlopen and the default user locations.
os.environ["WHFM_PLAYERDB_URL"] = "http://127.0.0.1:9/"

from whfm import __version__
from whfm.__main__ import open_library
from whfm.films import HEADER_SIZE, parse_film
from whfm.games import FILM_HEADER, MEGALO, parse_game_film, parse_game_variant
from whfm import doubles, library as whfm_library, lists, parser as whfm_parser, rules as whfm_rules, texts as whfm_texts, versions
from whfm.library import Library, LibraryError
from whfm.mapnames import MapNames
from whfm.transfer import copy_file, digest_file
from whfm.parser import content_digest, is_download, parse_variant
from whfm import reclaimer as reclaimer_module
from whfm.reclaimer import parse_reclaimer
from whfm.creators import CreatorScan, playerdb_result, playerdb_url, retry_after
from whfm.names import LocalNames
from whfm.server import Server

GUARD = {}


class NetworkBlocked(OSError):
    """What urlopen in whfm.creators raises for the whole suite."""


TRASHED = []


def fake_trash(path):
    """Stand-in for the recycle bin, so that tests never fill the real one: the file is moved aside, not deleted."""
    target = GUARD["root"] / "trash" / f"{len(TRASHED)}-{Path(path).name}"
    target.parent.mkdir(exist_ok=True)
    Path(path).replace(target)
    TRASHED.append((str(path), target))


def normal_bin(path):
    """Stand-in for the drive's recycle bin settings: switched on and large enough."""
    return {"volume": "{test}", "off": False, "capacity": 1 << 40}


@contextmanager
def blocked_removal(blocked):
    """Simulate a scanner holding a file on both the unlink and Windows handle paths."""
    from whfm import transfer
    unlink, remove = Path.unlink, transfer._remove

    def deny_unlink(path, *args, **kwargs):
        if blocked(path):
            raise PermissionError("locked")
        return unlink(path, *args, **kwargs)

    def deny_removal(path, *args, **kwargs):
        if os.name == "nt" and blocked(path) and path.exists():
            # A normal reader shares read access but not DELETE access on Windows.
            with path.open("rb"):
                return remove(path, *args, **kwargs)
        return remove(path, *args, **kwargs)

    with mock.patch.object(Path, "unlink", deny_unlink), mock.patch.object(transfer, "_remove", deny_removal):
        yield


def assert_unverified_part(test, lib, part):
    """Recovery can repair known originals without acquiring ownership of unlogged files."""
    test.assertTrue(part.is_file())
    test.assertIn({"code": "unverified_part", "path": str(part)}, lib.scan()["warnings"])


def assert_known_part_gone(test, lib, part):
    """Its content is whole in the library, so nothing is left to keep or to report."""
    test.assertFalse(part.exists())
    test.assertNotIn(str(part), [warning["path"] for warning in lib.scan()["warnings"]])


def unnumbered(state):
    """A whole state to compare with another one; each has a number of its own."""
    return json.dumps({key: value for key, value in state.items() if key != "number"}, sort_keys=True)


def setUpModule():
    folder = tempfile.TemporaryDirectory(prefix="whfm-guard-")
    root = Path(folder.name)
    GUARD.update(root=root, folder=folder)
    import whfm.library
    import whfm.wintrash
    GUARD["real_trash"], GUARD["real_bin_settings"] = whfm.library.move_to_trash, whfm.wintrash.bin_settings
    mock.patch("whfm.library.move_to_trash", fake_trash).start()
    mock.patch("whfm.wintrash.bin_settings", normal_bin).start()
    # Tests open one library several times in one process, as after a restart. The real lock has its own tests (OneWhfmTest).
    GUARD["real_hold"] = whfm.library.hold
    mock.patch("whfm.library.hold", lambda folder: BytesIO()).start()
    for patch in (mock.patch("whfm.creators.urlopen", side_effect=NetworkBlocked("network blocked in tests")),
                  mock.patch("whfm.updates.build_opener", side_effect=NetworkBlocked("network blocked in tests")),
                  mock.patch("whfm.gallery.build_opener", side_effect=NetworkBlocked("network blocked in tests")),
                  mock.patch("whfm.program_update.build_opener", side_effect=NetworkBlocked("network blocked in tests")),
                  mock.patch("whfm.library.default_mcc_root", return_value=root / "no-real-MCC"),
                  mock.patch("whfm.library.default_state_dir", return_value=root / "no-real-state"),
                  mock.patch("whfm.library.default_reclaimer_root", return_value=root / "no-real-Reclaimer"),
                  mock.patch("whfm.names.xbox_app_cache", return_value=root / "no-real-xbox-cache.db")):
        patch.start()


def tearDownModule():
    mock.patch.stopall()
    GUARD["folder"].cleanup()


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jWZkAAAAASUVORK5CYII=")


@contextmanager
def full_disk(*names):
    """Writing a new file whose name holds one of these ends after twelve bytes, as on a full disk."""
    real = Path.open

    class Full:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *problem):
            self.stream.close()

        def __getattr__(self, name):
            return getattr(self.stream, name)

        def write(self, data):
            self.stream.write(data[:12])
            self.stream.flush()
            raise OSError(28, "No space left on device")

    def opened(path, mode="r", *args, **kwargs):
        stream = real(path, mode, *args, **kwargs)
        return Full(stream) if mode in ("wb", "xb") and any(name in path.name for name in names) else stream
    with mock.patch.object(Path, "open", opened):
        yield


def minutes_later(minutes):
    """The service's clock, that much later."""
    return mock.patch("whfm.library.time.time", return_value=time.time() + minutes * 60)


def picture(size, fmt="PNG", **options):
    buffer = BytesIO()
    Image.new("RGB", size, (40, 120, 200)).save(buffer, fmt, **options)
    return buffer.getvalue()


def is_webp(data):
    return data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def chunk(tag, payload, major, minor):
    return struct.pack(">4sIHH", tag, len(payload) + 12, major, minor) + payload


FSM = struct.pack(">4sIHH", b"_fsm", 464, 1, 1) + b"X" * 452


def download(data, number):
    """The same variant downloaded again: MCC appends an _fsm block that is different every time."""
    return data + struct.pack(">4sIHH", b"_fsm", 464, 1, 1) + bytes([number]) * 452


def sample_gametype(name="Test type", description="A test type", mode=2, xuid=0x00090123456789AB, author="", marker=0b010010,
                    stamp=1788087211):
    """A synthetic Halo 3 game type: four mode bits, then the variant header shifted by four bits."""
    fields = f"{marker:06b}{xuid:064b}" + "0" * 96 + f"{stamp:032b}" + "00"
    header = (bytes(8) + name.encode("utf-16-be") + b"\0\0" + description.encode() + b"\0" + author.encode() + b"\0"
              + int(fields, 2).to_bytes(25, "big") + b"settings")
    payload = (((mode << (8 * len(header))) | int.from_bytes(header, "big")) << 4).to_bytes(len(header) + 1, "big")
    return (chunk(b"_blf", bytes(36), 1, 2) + chunk(b"athr", bytes(68), 3, 1)
            + chunk(b"gvar", payload, 10, 1) + chunk(b"_eof", bytes(5), 1, 1))


def sample_rules(mode=2, rules=None, name="Rules", description="", author="", standard=False, prefix=1, more="", stamp=1788087211):
    """A Halo 3 game type with all its rules, {field: number}; the others are 0 or, with standard, as MCC ships the mode."""
    numbers = {**(whfm_rules.TABLE["standards"][str(mode)]["values"] if standard else {}), **(rules or {})}

    def write(layout, group=""):
        return "".join(write(width, f"{group}{field}.") if isinstance(width, list) else f"{numbers.pop(group + field, 0) & ((1 << abs(width)) - 1):0{abs(width)}b}"
                       for field, width in layout)
    texts = bytes(8) + name.encode("utf-16-be") + b"\0\0" + description.encode() + b"\0" + author.encode() + b"\0"
    bits = f"{mode:04b}" + (f"{prefix:08b}" if mode == 12 else "") + "".join(f"{byte:08b}" for byte in texts)
    bits += (f"{0b010010:06b}{0x00090123456789AB:064b}" + "0" * 96 + f"{stamp:032b}").ljust(381, "0") + write(whfm_rules.SHARED)
    if mode in whfm_rules.MODES:
        own, layout = whfm_rules.MODES[mode]
        bits += write(layout, own + ".")
    assert not numbers, numbers  # every field given has its place
    bits += more
    payload = int(bits.ljust((len(bits) + 7) // 8 * 8, "0"), 2).to_bytes((len(bits) + 7) // 8, "big")
    return chunk(b"_blf", bytes(36), 1, 2) + chunk(b"athr", bytes(68), 3, 1) + chunk(b"gvar", payload, 10, 1) + chunk(b"_eof", bytes(5), 1, 1)


def said(value, language="en"):
    """What the page shows for a map or for a value of the rules in one language."""
    if isinstance(value, dict) and "key" in value:
        return whfm_texts.text(language, value["key"])
    if isinstance(value, str):
        return whfm_texts.text(language, value)
    return whfm_texts.text(language, f"unit_{value['unit']}").replace("{value}", str(value["number"])) if value["unit"] else str(value["number"])


def rebuild(library, workers=1):
    """Make the screenshots again and wait for the end; one after another unless told otherwise."""
    library.rebuild.workers = workers
    library.start_rebuild()
    for thread in library.rebuild.threads:
        thread.join(60)
    job = library.rebuild.snapshot()
    assert not job["running"]
    return {"rebuilt": job["rebuilt"], "without_original": len(job["missing"]), "error": job["error"], "job": job, "state": library.state()}


def sample_film(title="Test film", summary="Test film on Construct", xuid=0x00090123456789AB, started=1790000000,
                length=277, base_map="halo3\\maps\\construct", players=("Alpha", "", "Bravo"), data=b"film data", map_id=300):
    """A synthetic Halo 3 film: big-endian chunk headers, little-endian chdr and flmh contents, then flmd with a little-endian length."""
    chdr = bytearray(252)  # offsets below are from the chunk start minus its 12-byte header
    chdr[12:12 + 2 * len(title)] = title.encode("utf-16-le")
    chdr[44:44 + len(summary)] = summary.encode()
    struct.pack_into("<Q", chdr, 196, xuid)
    struct.pack_into("<I", chdr, 212, started)
    struct.pack_into("<I", chdr, 220, length)
    struct.pack_into("<I", chdr, 228, map_id)
    flmh = bytearray(64628)
    struct.pack_into("<I", flmh, 140, length * 60)
    flmh[344:344 + len(base_map)] = base_map.encode()
    for slot, name in enumerate(players):
        flmh[796 + slot * 184:796 + slot * 184 + 2 * len(name)] = name.encode("utf-16-le")
    flmh[796 + 29 * 184:796 + 29 * 184 + 10] = b"\xff\xff\xff\xff\xff\xff\xff\xff\n\x00"  # other data after the player slots
    return (chunk(b"_blf", bytes(36), 1, 2) + chunk(b"chdr", bytes(chdr), 9, 2) + chunk(b"athr", bytes(68), 3, 1)
            + chunk(b"flmh", bytes(flmh), 10, 1) + film_data(data))


def sample(name="Test map", description="A test map", marker=22, xuid=0x00090123456789AB, map_id=0, second_map_id=None,
           author="Bungie", stamp=1788087211):
    """A minimal fixture using the independently documented Halo 3 header layout; the map ID sits at bits 262 and 450."""
    second = map_id if second_map_id is None else second_map_id
    fields = (f"{marker:06b}{xuid:064b}" + "0" * 96 + f"{stamp:032b}" + "0" * 64 + f"{map_id:032b}"
              + "0" * 156 + f"{second:032b}" + "0" * 6)
    metadata = bytes(8) + name.encode("utf-16-be") + b"\0\0" + description.encode() + b"\0" + author.encode() + b"\0"
    return (chunk(b"_blf", bytes(36), 1, 2) + chunk(b"athr", bytes(68), 3, 1)
            + chunk(b"mvar", metadata + int(fields, 2).to_bytes(61, "big") + b"payload", 12, 1)
            + chunk(b"_eof", bytes(5), 1, 1))


def sample_old_map(name="Old map", description="From the Xbox 360", author="Player", xuid=0x00090123456789AB, stamp=1204422120, map_id=400,
                   inner=None, unpacked=57504, kind=10, padding=8192):
    """A synthetic map variant from the Xbox 360: the header in chdr and, with another ID in front, in the compressed mapv.
    inner: other header values inside, as in a file whose two halves do not belong together."""
    def header(number, **values):
        head = bytearray(248)
        head[:8] = bytes([number]) * 8
        head[0x08:0x08 + 2 * len(values["name"])] = values["name"].encode("utf-16-be")
        for place, value in ((0x28, values["description"].encode()), (0xA8, values["author"].encode())):
            head[place:place + len(value)] = value
        struct.pack_into(">i", head, 0xB8, values["kind"])
        struct.pack_into(">Q", head, 0xC0, values["xuid"])
        struct.pack_into(">Q", head, 0xD0, values["stamp"])
        struct.pack_into(">i", head, 0xE0, values["map_id"])
        return bytes(head)
    values = {"name": name, "description": description, "author": author, "xuid": xuid, "stamp": stamp, "map_id": map_id, "kind": kind}
    variant = struct.pack(">4sIHHI", b"mapv", 57504, 12, 1, 0) + header(2, **{**values, **(inner or {})})
    variant += bytes(unpacked - len(variant))
    data = (chunk(b"_blf", bytes(36), 1, 2) + chunk(b"chdr", bytes(4) + header(1, **values), 9, 2)
            + chunk(b"_cmp", struct.pack(">BI", 0, 57504) + zlib.compress(variant), 1, 1) + chunk(b"_eof", bytes(5), 1, 1))
    return data + bytes(max(0, padding - len(data)))


def sample_chdr(name, description, map_id, category, xuid, author, stamp, length=0):
    """The header chunk Reach, Halo 4 and Halo 2: Anniversary share, 704 bytes, its contents little-endian."""
    data = bytearray(chunk(b"chdr", bytes(692), 10, 2))
    struct.pack_into("<i", data, 60, map_id)
    struct.pack_into("<b", data, 64, category)
    struct.pack_into("<Q", data, 72, stamp)
    struct.pack_into("<Q", data, 80, xuid)
    data[88:88 + len(author)] = author
    data[144:144 + 2 * len(name)] = name.encode("utf-16-le")
    data[400:400 + 2 * len(description)] = description.encode("utf-16-le")
    struct.pack_into("<i", data, 656, length)
    return bytes(data)


def sample_game(game, kind="map", name="Game map", description="For another game", map_id=3006, category=-1, engine=2, xuid=0x00090123456789AB,
                author=b"", stamp=1790000000, size=None):
    """A synthetic map variant or game type of Reach, Halo 4 or Halo 2: Anniversary; size: of the chunk with the variant."""
    tag = b"mvar" if kind == "map" else b"mpvr"
    size = {"HaloReach": (28712, 20520), "Halo4": (28712, 31784), "Halo2A": (29736, 31784)}[game][kind == "gametype"] if size is None else size
    content = (bytes(28) + bytes([engine << 4]) + b"rules or objects").ljust(size - 12, b"\0")[:size - 12]
    variant = chunk(tag, content, *MEGALO[game][tag.decode()])
    return (chunk(b"_blf", bytes(36), 1, 2) + sample_chdr(name, description, map_id, category, xuid, author, stamp) + variant
            + chunk(b"_eof", bytes(5), 1, 1))


def sample_odst(name="Firefight type", description="Waves", mode=11, xuid=0x00090123456789AB):
    """An ODST game type: Halo 3's, with eight more bits after the mode in Firefight and Gun Game."""
    if mode not in (11, 12):
        return sample_gametype(name, description, mode=mode, xuid=xuid)
    plain = sample_gametype(name, description, mode=0, xuid=xuid)
    start, size = plain.index(b"gvar"), struct.unpack_from(">I", plain, plain.index(b"gvar") + 4)[0]
    payload = int.from_bytes(plain[start + 12:start + size], "big")  # four zero bits, then the header
    longer = ((mode << 8 | 2) << (8 * (size - 12) - 4) | payload).to_bytes(size - 11, "big")
    return plain[:start] + chunk(b"gvar", longer, 10, 1) + plain[start + size:]


def sample_halo2(name="Classic", description="100 points", mode=2, xuid=0x00090123456789AB, stamp=1790000000):
    data = bytearray(848)
    for place in (4, 304):
        data[place:place + 2 * len(name)] = name.encode("utf-16-le")
    data[560:560 + 2 * len(description)] = description.encode("utf-16-le")
    struct.pack_into("<I", data, 68, mode)
    struct.pack_into("<QQ", data, 816, stamp, xuid)
    return bytes(data)


def film_data(data):
    """flmd with its length little-endian, and the few bytes that follow it."""
    return b"flmd" + struct.pack("<I", 12 + len(data)) + struct.pack(">HH", 1, 1) + data + bytes(24)


def sample_game_film(game, title="Slayer", summary="Slayer on Ridge, Sunday December 13, 2026 01:28:38", map_id=3006, path="levels\\multi\\ridge", length=45,
                     xuid=0x00090123456789AB, stamp=1790000000, data=b"film data"):
    if game == "Halo3ODST":
        film = bytearray(sample_film(title, summary, xuid=xuid, started=stamp, length=length, base_map=path, map_id=map_id, data=data))
        struct.pack_into(">H", film, 48 + 10, 3)  # chdr 9.3, and a flmh 10.2 that is 256 bytes shorter
        start = 48 + 264 + 80
        head = bytearray(film[start:start + 64384])
        struct.pack_into(">IHH", head, 4, 64384, 10, 2)
        return bytes(film[:start] + head) + film_data(data)
    major, minor, size = MEGALO[game]["flmh"]
    flmh = bytearray(chunk(b"flmh", bytes(size - 12), major, minor))
    place = MEGALO[game]["map_path"]
    flmh[place:place + len(path)] = path.encode()
    return (chunk(b"_blf", bytes(36), 1, 2) + sample_chdr(title, summary, map_id, -1, xuid, b"", stamp, length) + chunk(b"athr", bytes(68), 3, 1)
            + bytes(flmh) + chunk(b"ssig", bytes(44), 1, 1) + film_data(data))


def reclaimer_map(name="Reclaimer map", map_id=320, author="Player", description="Base map text", stamp=1792680045,
                  base=3, placed=1, empty=0, blocks=False, password="", flags=(0x89, 0x83)):
    """A Project Reclaimer map JSON as measured on Reclaimer's files: map.data is an unpacked, little-endian Halo 3 map
    variant whose objects start at 304, 84 bytes each, with the flag 0x83 for an object placed in Forge."""
    total = base + placed + empty
    data = bytearray(304 + total * 84 + 64)
    data[8:22] = "Basemap".encode("utf-16-le")
    data[40:40 + len(description)] = description.encode()
    data[168:174] = b"Bungie"
    struct.pack_into("<I", data, 208, stamp)
    struct.pack_into("<I", data, 224, map_id)
    struct.pack_into("<HH", data, 250, base, total)
    for index in range(total):
        struct.pack_into("<I", data, 304 + index * 84, flags[0] if index < base else flags[1] if index < base + placed else 0)
    content = {"name": name, "engine_build": "b209", "data": base64.b64encode(bytes(data)).decode(),
               "objects": [{"code": 262239, "donor": "descent", "name": "objects\\power_core"}], "author": author}
    if blocks:
        content["frozen"] = base64.b64encode(b"FRZ1" + bytes(12)).decode()
    return json.dumps({"version": 1, "name": name, "base_map": {"id": map_id, "stem": "guardian", "title": "Guardian"},
                       "hosting": {"name": "Server", "password": password, "max_players": 16}, "mode": "Forge",
                       "rules": {"score_to_win": 25}, "map": content}, indent=2).encode()


def reclaimer_gametype(name="Reclaimer type", mode="Slayer", author="Player", password=""):
    return json.dumps({"version": 1, "name": name, "base_map": {"id": 320, "stem": "guardian", "title": "Guardian"},
                       "hosting": {"name": "Server", "password": password}, "mode": mode, "rules": {"score_to_win": 25},
                       "options": {"rounds.minutes": 3}, "map": None, "author": author}, indent=2).encode()


def sample_base_map(map_id=520):
    """An untouched base map as MCC writes it: 304 bytes in which only the second map ID stands."""
    data = sample("", "", xuid=0, stamp=0, author="", second_map_id=map_id)
    return data + bytes(304 - len(data))


def reclaimer_playlist(name, games, vote=20):
    """A Reclaimer playlist as measured: version 2, name, vote time and games naming a map and a game type."""
    return json.dumps({"version": 2, "name": name, "vote_seconds": vote,
                       "games": [{"map": map_name, "game": game} for map_name, game in games]}, indent=2).encode()


def mod_map(path, title):
    """The JSON a Reclaimer mod keeps for one of its maps (multiplayer/<map>.json); its name is Title.Neutral."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps({"MapGuid": "00000000-0000-0000-0000-000000000000", "ScenarioFile": "levels/multi/x/x",
                                 "Title": {"Neutral": title}, "Description": {"Neutral": "A mod map"}}).encode())


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="whfm-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.mcc = self.root / "MCC"
        self.maps = self.mcc / "LocalFiles" / "test-profile" / "Halo3" / "Map"
        self.maps.mkdir(parents=True)
        self.temporary = self.mcc / "Temporary" / "UserContent" / "Halo3" / "Map"
        self.temporary.mkdir(parents=True)
        self.original = sample()
        self.source = self.temporary / "temporary.mvar"
        self.source.write_bytes(self.original)
        self.unrelated = self.maps / "keep.mvar"
        self.unrelated.write_bytes(sample("Unrelated map"))
        self.library = Library(self.root / "state")
        self.library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Archive")})

    def import_source(self):
        source = next(source for source in self.library.sources.values() if source["path"] == str(self.source))
        result = self.library.archive_sources([source["id"]])
        return result["entry_ids"][0]

    def listed(self, *paths):
        """Untouched base maps as the page names them: by path and by the content it showed."""
        shown = {item["path"]: item["sha256"] for item in self.library.scan_result["skipped_files"]}
        return [{"path": str(path), "sha256": shown.get(str(path), "")} for path in paths]

    def delete_from_mcc(self, *paths):
        """Deletes MCC files as the interface does: by their ids from a fresh scan."""
        ids = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        return self.library.delete_mcc_files([ids[str(path)] for path in paths])

    def test_ratings_require_exact_half_steps_and_survive_restarts_and_switches(self):
        library = self.library
        for key in ("show_ratings", "half_stars"):
            self.assertIs(library.config[key], False)
            for value in (1, "true", None):
                with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                    library.save_settings({key: value})
        (self.maps / "third.mvar").write_bytes(sample("Third"))
        library.scan()
        ids = library.archive_sources(list(library.sources))["entry_ids"]
        self.assertEqual(len(ids), 3)
        first = ids[0]
        with self.assertRaisesRegex(LibraryError, "invalid_rating"):
            library.rate_entry(first, 2)
        library.save_settings({"show_ratings": True})
        with self.assertRaisesRegex(LibraryError, "invalid_rating"):
            library.rate_entry(first, 7)
        library.save_settings({"half_stars": True})
        for entry_id, value in zip(ids, [1, 7, 10]):
            library.rate_entry(entry_id, value)
        for value in (False, True, 0, -1, 11, 3.5, 5.0, "4", [], {}):
            with self.assertRaisesRegex(LibraryError, "invalid_rating"):
                library.rate_entry(first, value)
        with self.assertRaisesRegex(LibraryError, "entry_missing"):
            library.rate_entry("missing", 8)
        library.save_settings({"show_ratings": False, "half_stars": False})
        library = Library(self.root / "state")
        self.assertIs(library.config["show_ratings"], False)
        library.save_settings({"show_ratings": True})

        def ratings():
            by_id = {entry["id"]: entry["rating"] for entry in library.state()["entries"]}
            return [by_id[key] for key in ids]

        self.assertEqual(ratings(), [1, 7, 10])
        library.rate_entry(first, 2)
        library.rate_entry(ids[1], None)
        self.assertEqual(ratings(), [2, None, 10])
        library.delete_entries([first])
        with library.db() as db:
            self.assertEqual(list(map(tuple, db.execute("SELECT * FROM entry_ratings"))), [(ids[2], 10)])

    def test_complete_copy_edit_image_reimport_install_remove_cycle(self):
        before = self.source.read_bytes()
        entry_id = self.import_source()
        # Legacy notes stay stored when supported fields are edited or reimported.
        with self.library.db() as db:
            db.execute("UPDATE entries SET notes = ? WHERE id = ?", ("For game night", entry_id))
        self.library.edit_entry(entry_id, {"display_name": "My favourite", "creator": "My attribution"})
        self.library.add_screenshot(entry_id, "first.png", PNG)
        self.library.add_screenshot(entry_id, "second.png", PNG)
        # The same variant with padding shares the stable entry, manual fields and screenshots; it is not stored again.
        padded = self.temporary / "padded.mvar"
        padded.write_bytes(self.original + bytes((-len(self.original)) % 16))
        self.library.scan()
        source_ids = [source["id"] for source in self.library.sources.values() if source["source_kind"] == "temporary"]
        self.library.archive_sources(source_ids)
        self.assertEqual(len(self.library.state()["entries"]), 1)
        entry = self.library.state()["entries"][0]
        self.assertEqual(entry["id"], entry_id)
        self.assertEqual(entry["creator"], "My attribution")
        self.assertEqual(entry["display_name"], "My favourite")
        self.assertEqual(entry["notes"], "For game night")
        self.assertEqual(len(entry["screenshots"]), 2)
        self.assertEqual(len(entry["originals"]), 1)
        for original in entry["originals"]:
            content = (self.library.archive / original["relative_path"]).read_bytes()
            self.assertEqual(hashlib.sha256(content).hexdigest(), original["raw_digest"])
        self.assertEqual(self.source.read_bytes(), before)
        installed = self.library.install(entry_id)
        copies = [path for path in self.maps.glob("*.mvar") if path != self.unrelated]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0].read_bytes(), before)
        self.assertEqual(installed["installed_count"], 2)
        self.library.install(entry_id)
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 2)
        self.delete_from_mcc(copies[0])
        self.assertFalse(copies[0].exists())
        self.assertEqual(self.unrelated.read_bytes(), sample("Unrelated map"))
        reloaded = Library(self.root / "state")
        entry = reloaded.state()["entries"][0]
        self.assertEqual(len(entry["screenshots"]), 2)
        self.assertTrue(is_webp(reloaded.screenshot_path(entry["screenshots"][0]["id"]).read_bytes()))
        self.assertEqual(entry["display_name"], "My favourite")
        reloaded.remove_screenshot(entry_id, entry["screenshots"][0]["id"])
        self.assertEqual(len(reloaded.state()["entries"][0]["screenshots"]), 1)

    def test_existing_matching_private_file_is_linked_without_an_extra_copy(self):
        entry_id = self.import_source()
        existing = self.maps / "already-here.mvar"
        existing.write_bytes(self.original + bytes((-len(self.original)) % 16))
        self.library.install(entry_id)
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 2)
        self.delete_from_mcc(existing)
        self.assertFalse(existing.exists())
        self.assertTrue(self.source.exists())

    def test_more_than_fifty_files_and_alternate_archive(self):
        for index in range(51):
            (self.maps / f"other-{index}.mvar").write_bytes(sample(f"Map {index}"))
        entry_id = self.import_source()
        self.assertEqual(self.library.state()["installed_count"], 52)  # all files are read and counted
        with self.assertRaisesRegex(LibraryError, "target_full"):  # the full profile takes no more by default
            self.library.install(entry_id)
        self.library.save_settings({"allow_over_limit": True})
        self.library.install(entry_id, over_limit=True)
        self.assertEqual(self.library.state()["installed_count"], 53)
        old_archive = self.library.archive
        self.library.save_settings({"archive_root": str(self.root / "Other library")})
        self.assertEqual(self.library.state()["entries"], [])
        self.library.save_settings({"archive_root": str(old_archive)})
        self.assertEqual(self.library.state()["entries"][0]["id"], entry_id)

    def test_explorer_quoted_paths_with_spaces(self):
        mcc = self.root / "MCC with spaces"
        folder = mcc / "LocalFiles" / "quoted-profile" / "Halo3" / "Map"
        folder.mkdir(parents=True)
        (folder / "map.mvar").write_bytes(self.original)
        archive = self.root / "Library with spaces"
        state = self.library.save_settings({
            "mcc_root": f'  "{mcc}"  ', "archive_root": f'  "{archive}"  '
        })
        self.assertEqual(state["settings"]["mcc_root"], str(mcc))
        self.assertEqual(state["settings"]["archive_root"], str(archive))
        self.assertEqual(state["profiles"], ["quoted-profile"])
        self.assertEqual(len(state["sources"]), 1)
        self.assertEqual(state["warnings"], [])
        result = self.library.archive_sources([state["sources"][0]["id"]])
        original = result["state"]["entries"][0]["originals"][0]
        self.assertEqual((archive / original["relative_path"]).read_bytes(), self.original)

    def test_extra_settings_have_defaults_and_are_validated(self):
        settings = self.library.state()["settings"]
        self.assertEqual({key: settings[key] for key in ("tile_colors", "show_date", "show_time", "show_seconds", "name_display")},
                         {"tile_colors": "varied", "show_date": True, "show_time": True, "show_seconds": False, "name_display": "own"})
        state = self.library.save_settings({"tile_colors": "uniform", "show_seconds": True, "name_display": "own_original"})
        self.assertEqual([state["settings"][key] for key in ("tile_colors", "show_seconds", "name_display")], ["uniform", True, "own_original"])
        for values in ({"tile_colors": "red"}, {"show_date": "yes"}, {"name_display": "both"}):
            with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings(values)
        self.assertTrue(Library(self.root / "state").config["show_seconds"])

    def test_screenshots_keep_an_order_that_can_be_changed(self):
        entry_id = self.import_source()
        for name, size in (("a.png", (64, 48)), ("b.png", (80, 48)), ("c.png", (96, 48))):
            state = self.library.add_screenshot(entry_id, name, picture(size))
        names = lambda state: [shot["filename"] for shot in next(e for e in state["entries"] if e["id"] == entry_id)["screenshots"]]
        ids = {shot["filename"]: shot["id"] for shot in next(e for e in state["entries"] if e["id"] == entry_id)["screenshots"]}
        self.assertEqual(names(state), ["a.png", "b.png", "c.png"])
        state = self.library.order_screenshots(entry_id, [ids["c.png"], ids["a.png"], ids["b.png"]])
        self.assertEqual(names(state), ["c.png", "a.png", "b.png"])  # the first is the picture on the card
        self.assertEqual(names(self.library.add_screenshot(entry_id, "d.png", picture((112, 48)))), ["c.png", "a.png", "b.png", "d.png"])
        for wrong in ([ids["a.png"], ids["b.png"]], [ids["a.png"]] * 4, "abc"):
            with self.assertRaisesRegex(LibraryError, "shot_order"):
                self.library.order_screenshots(entry_id, wrong)
        with self.library.db() as db:  # a screenshot added by an older version (no order row) comes after the ordered ones
            db.execute("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)", ("old", entry_id, "x.webp", "x-480.webp", "e.png", "2100-01-01T00:00:00+00:00"))
        self.assertEqual(names(self.library.state()), ["c.png", "a.png", "b.png", "d.png", "e.png"])

    def test_look_preferences_persist_and_are_validated(self):
        self.assertEqual((self.library.config["style"], self.library.config["theme"]), ("green", "dark"))
        self.assertEqual(self.library.save_settings({"style": "mono"})["settings"]["style"], "mono")  # black and white
        state = self.library.save_settings({"style": "blue", "theme": "light"})
        self.assertEqual((state["settings"]["style"], state["settings"]["theme"]), ("blue", "light"))
        for values in ({"style": "red"}, {"theme": "dim"}):
            with self.assertRaisesRegex(LibraryError, "invalid_look"):
                self.library.save_settings(values)
        reloaded = Library(self.root / "state")
        self.assertEqual((reloaded.config["style"], reloaded.config["theme"]), ("blue", "light"))

    def test_detail_level_persists_and_is_validated(self):
        self.assertEqual(self.library.config["detail"], 3)
        self.assertEqual(self.library.save_settings({"detail": 1})["settings"]["detail"], 1)
        for value in (0, 6, "3", 2.5, None, True):
            with self.assertRaisesRegex(LibraryError, "invalid_detail"):
                self.library.save_settings({"detail": value})
        self.assertEqual(Library(self.root / "state").config["detail"], 1)

    def test_own_name_creator_and_note_stay_in_the_library(self):
        entry_id = self.import_source()
        with self.library.db() as db:  # a note stored by 0.1.0 is still there
            db.execute("UPDATE entries SET notes = 'kept from 0.1' WHERE id = ?", (entry_id,))
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        self.assertEqual(entry["notes"], "kept from 0.1")
        self.library.edit_entry(entry_id, {"display_name": "Sniper on Cyberdyne", "creator": "Me", "notes": "2025 best shot\nsecond line"})
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        self.assertEqual((entry["display_name"], entry["creator"], entry["notes"]), ("Sniper on Cyberdyne", "Me", "2025 best shot\nsecond line"))
        self.library.edit_entry(entry_id, {"display_name": "Renamed", "creator": "Me"})  # a request without a note keeps it
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        self.assertEqual((entry["display_name"], entry["notes"]), ("Renamed", "2025 best shot\nsecond line"))
        self.library.edit_entry(entry_id, {"display_name": "Renamed", "notes": "n"})  # detail level 1 shows no creator field
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        self.assertEqual(entry["creator"], "Me")
        self.assertEqual(self.source.read_bytes(), self.original)  # nothing is written into the file

    def test_map_names_come_from_the_map_id_and_follow_the_setting(self):
        self.assertEqual(parse_variant(sample(map_id=340))["map_id"], 340)
        self.assertIsNone(parse_variant(sample(map_id=340, second_map_id=341))["map_id"])  # both fields must agree
        self.assertIsNone(parse_variant(sample())["map_id"])
        other = parse_variant(sample(marker=23, xuid=0, map_id=590))  # another marker, no creator: the map is still known
        self.assertEqual((other["map_id"], other["xuid"], other["variant_date"]), (590, None, "2026-08-30T10:53:31+00:00"))
        film = sample_film(map_id=390)
        self.assertEqual(parse_film(film, len(film))["map_id"], 390)
        names = MapNames()
        self.assertEqual(names.resolve({"game": "Halo3", "kind": "map", "map_id": 340}), {"key": "map.Halo3.riverworld", "file": "riverworld"})
        self.assertEqual([said({"key": "map.Halo3.riverworld"}, language) for language in ("en", "de")], ["Valhalla", "Walhalla"])
        self.assertEqual(said(names.resolve({"game": "Halo3", "kind": "film", "map_id": None, "base_map": "construct"}), "de"), "Konstrukt")
        for metadata in ({"game": "Halo3", "kind": "gametype", "map_id": 340}, {"game": "Halo3", "kind": "map", "map_id": 999},
                         {"game": "HaloReach", "kind": "map", "map_id": 340}):
            self.assertIsNone(names.resolve(metadata))
        self.assertEqual([said(names.by_file[(game, "lockout")]) for game in ("Halo2", "Halo3")], ["Lockout", "Blackout"])  # one .map name, two games
        film = {"game": "Halo3", "kind": "film", "map_id": 300, "base_map": "construct"}
        self.assertEqual(said(names.resolve(film), "en"), "Construct")
        self.assertIsNone(names.resolve(dict(film, map_id=390)))  # chdr and flmh disagree: unknown
        self.assertEqual(said(names.resolve(dict(film, base_map="")), "en"), "Construct")
        self.source.write_bytes(sample(map_id=706))
        source = next(item for item in self.library.scan()["sources"] if item["path"] == str(self.source))
        self.assertEqual(source["metadata"]["map"], {"key": "map.Halo3.s3d_waterfall", "file": "s3d_waterfall"})
        entry_id = self.library.archive_sources([source["id"]])["entry_ids"][0]
        with self.library.db() as db:  # an entry archived before 0.8.1 has no map ID
            row = db.execute("SELECT digest, metadata FROM entries WHERE id = ?", (entry_id,)).fetchone()
            metadata = json.loads(row["metadata"])
            del metadata["map_id"], metadata["reader"]
            db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(metadata), entry_id))
        entry = next(entry for entry in self.library.scan()["entries"] if entry["id"] == entry_id)
        self.assertEqual((entry["metadata"]["map_id"], said(entry["metadata"]["map"]), entry["digest"]), (706, "Waterfall", row["digest"]))
        self.assertEqual(self.library.save_settings({"map_names": "de"})["settings"]["map_names"], "de")
        with self.assertRaisesRegex(LibraryError, "invalid_map_names"):
            self.library.save_settings({"map_names": "xx"})

    def test_folder_covers_are_independent_and_only_the_folders_own_picture_is_deleted(self):
        library = self.library
        entry = self.import_source()
        library.add_screenshot(entry, "source.png", picture((1440, 900)))
        library.add_screenshot(entry, "keep.png", PNG)
        shot, keep = library.state()["entries"][0]["screenshots"]
        first = library.create_folder("map", "Forts")["folder_id"]
        other = library.create_folder("map", "Other")["folder_id"]
        library.move_to_folder([entry], first)
        with self.assertRaisesRegex(LibraryError, "image_missing"):
            library.folder_screenshot(other, shot["id"])
        source = library.folder_screenshot(first, shot["id"])
        cover = library.convert_folder_cover(source)
        library.edit_folder(first, "Forts", "One", "teal", cover=cover, shot_id=shot["id"])
        library = Library(self.root / "state")

        def current():
            return next(f for f in library.state()["folders"] if f["id"] == first)

        saved = current()
        path = library.folder_image_path(saved["cover_id"])
        self.assertNotEqual(path, library.screenshot_path(shot["id"], "960"))
        with Image.open(path) as image:
            self.assertEqual((image.format, image.size), ("WEBP", (960, 600)))
        library.move_to_folder([entry], other)
        with self.assertRaisesRegex(LibraryError, "image_missing"):
            library.edit_folder(first, "Too late", cover=cover, shot_id=shot["id"])
        self.assertEqual({**current(), "revision": ""}, {**saved, "revision": ""})  # it holds one entry less, nothing else
        library.remove_screenshot(entry, shot["id"])
        library.cleanup_image_files()
        self.assertEqual(path.read_bytes(), cover)
        before = {p: p.read_bytes() for name in ("files", "images") for p in (library.archive / name).rglob("*") if p.is_file()}
        library.edit_folder(other, "Other", cover=cover)
        other_id = next(f["cover_id"] for f in library.state()["folders"] if f["id"] == other)
        library.edit_folder(first, "Renamed")
        self.assertEqual(current()["cover_id"], saved["cover_id"])
        library.edit_folder(first, "Renamed", cover=None)
        self.assertIsNone(current()["cover_id"])
        self.assertFalse(path.exists())
        small = library.convert_folder_cover(PNG)
        library.edit_folder(first, "Renamed", cover=small)
        old = library.folder_image_path(current()["cover_id"])
        library.edit_folder(first, "Renamed", cover=cover)
        self.assertFalse(old.exists())
        own = library.folder_image_path(current()["cover_id"])
        library.move_to_folder([entry], first)
        library.delete_folder(first)
        self.assertFalse(own.exists())
        self.assertEqual(library.folder_image_path(other_id).read_bytes(), cover)
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        remaining = library.state()["entries"][0]
        self.assertEqual((remaining["id"], remaining["folder_id"], remaining["screenshots"]), (entry, None, [keep]))

    def test_a_failed_folder_cover_change_leaves_the_old_picture_and_details(self):
        library = self.library
        folder = library.create_folder("map", "Original")["folder_id"]
        old = library.convert_folder_cover(PNG)
        saved = library.edit_folder(folder, "Original", "Keep", "blue", cover=old)["folders"]
        path = library.folder_image_path(saved[0]["cover_id"])
        with self.assertRaisesRegex(LibraryError, "invalid_image"):
            library.convert_folder_cover(b"Not a picture")
        with library.db() as db:
            db.execute("CREATE TRIGGER reject_cover BEFORE INSERT ON folder_covers BEGIN SELECT RAISE(ABORT, 'failed'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            library.edit_folder(folder, "Different", cover=library.convert_folder_cover(picture((150, 100))))
        self.assertEqual(library.state()["folders"], saved)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(path.read_bytes(), old)

    def test_folder_cover_cancelled_when_library_changes_during_conversion(self):
        library = self.library
        original = library.archive
        folder = library.create_folder("map", "Forts")["folder_id"]
        server = Server(("127.0.0.1", 0), library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        edit = {"folder_id": folder, "name": "Changed", "archive": str(original)}
        upload = Request(url + "/api/folder/upload?edit=" + quote(json.dumps(edit)), PNG, {"Content-Type": "application/octet-stream"})
        convert = library.convert_folder_cover

        def switch(data):
            # Settings can still be saved while a large photo is being converted.
            change = json.dumps({"archive": str(library.archive), "archive_root": str(self.root / "Other")}).encode()
            with urlopen(Request(url + "/api/settings", change, {"Content-Type": "application/json"}), timeout=10) as response:
                self.assertEqual(response.status, 200)
            return convert(data)

        with mock.patch.object(library, "convert_folder_cover", side_effect=switch), self.assertRaises(HTTPError) as failed:
            urlopen(upload, timeout=15)
        self.assertEqual(json.loads(failed.exception.read())["error"], "cover_library_changed")
        self.assertFalse((library.archive / "folder-images").exists())
        self.assertFalse((original / "folder-images").exists())
        library.save_settings({"archive_root": str(original)})
        saved = library.state()["folders"][0]
        self.assertEqual((saved["name"], saved["cover_id"]), ("Forts", None))

    def test_folder_cover_locked_on_deletion_is_retried_without_touching_other_files(self):
        library = self.library
        folder = library.create_folder("map", "Forts")["folder_id"]
        saved = library.edit_folder(folder, "Forts", cover=library.convert_folder_cover(PNG))
        path = library.folder_image_path(saved["folders"][0]["cover_id"])
        unrelated = path.parent / ("a" * 32 + ".webp")
        unrelated.write_bytes(b"keep")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("locked")):
            library.delete_folder(folder)
        self.assertTrue(path.is_file())
        self.assertFalse(Library(self.root / "state").state()["folders"])
        self.assertFalse(path.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")

    def test_rebuild_removes_orphaned_folder_covers_only(self):
        library = self.library
        for name in ("Keep", "Deleted by an older version"):
            folder = library.create_folder("map", name)["folder_id"]
            library.edit_folder(folder, name, cover=library.convert_folder_cover(PNG))
        covers = {f["name"]: library.folder_image_path(f["cover_id"]) for f in library.state()["folders"]}
        with library.db() as db:
            db.execute("DELETE FROM folders WHERE id = ?", (folder,))
        kept = covers["Keep"]
        root = kept.parent
        interrupted = root / ("b" * 32 + ".webp")
        interrupted.write_bytes(kept.read_bytes())
        foreign = [root / "my-photo.webp", root / ("a" * 32 + ".jpg"), root / ("c" * 31 + ".webp")]
        for path in foreign:
            path.write_bytes(b"keep")
        directory = root / ("e" * 32 + ".webp")
        directory.mkdir()
        (directory / interrupted.name).write_bytes(b"keep")
        before = kept.read_bytes()
        rebuild(library)
        self.assertFalse(interrupted.exists())
        self.assertFalse(covers["Deleted by an older version"].exists())
        self.assertEqual(kept.read_bytes(), before)
        self.assertTrue(all(path.read_bytes() == b"keep" for path in [*foreign, directory / interrupted.name]))

    def test_folders_per_type_are_unique_and_leave_the_files_alone(self):
        entry_id = self.import_source()
        created = self.library.create_folder("map", "  August  ")
        folder_id = created["folder_id"]
        self.assertEqual([(f["name"], f["kind"]) for f in created["state"]["folders"]], [("August", "map")])
        for kind, name, code in (("map", "august", "folder_exists"), ("map", "   ", "folder_name"), ("mode", "X", "folder_kind")):
            with self.assertRaisesRegex(LibraryError, code):
                self.library.create_folder(kind, name)
        self.library.create_folder("film", "August")  # the same name in another type is fine
        self.library.create_folder("map", "Äpfel")
        with self.assertRaisesRegex(LibraryError, "folder_exists"):
            self.library.create_folder("map", "äPFEL")
        before = {path: path.read_bytes() for path in self.library.archive.rglob("*") if path.is_file() and path.suffix == ".mvar"}
        state = self.library.move_to_folder([entry_id], folder_id)
        self.assertEqual(next(e for e in state["entries"] if e["id"] == entry_id)["folder_id"], folder_id)
        self.assertEqual({path: path.read_bytes() for path in before}, before)  # nothing moves on disk
        film_folder = next(f["id"] for f in state["folders"] if f["kind"] == "film")
        with self.assertRaisesRegex(LibraryError, "folder_kind"):
            self.library.move_to_folder([entry_id], film_folder)
        self.assertEqual(next(e for e in self.library.state()["entries"] if e["id"] == entry_id)["folder_id"], folder_id)
        state = self.library.edit_folder(folder_id, "Best", "  Maps for   game night ", "teal")
        edited = next(f for f in state["folders"] if f["id"] == folder_id)
        self.assertEqual((edited["name"], edited["description"], edited["color"]), ("Best", "Maps for game night", "teal"))
        with self.assertRaisesRegex(LibraryError, "folder_exists"):
            self.library.edit_folder(folder_id, "äpfel")
        for description, color, error in (("x" * 201, "", "folder_description"), ("", "black", "folder_color"), (5, "", "invalid_request")):
            with self.assertRaisesRegex(LibraryError, error):
                self.library.edit_folder(folder_id, "Best", description, color)
        state = self.library.edit_folder(folder_id, "Best")  # description and color can be taken away again
        self.assertEqual({k: v for k, v in next(f for f in state["folders"] if f["id"] == folder_id).items() if k in ("description", "color")},
                         {"description": "", "color": ""})
        with self.library.db() as db:  # a folder as an older version creates it: four values, no details
            db.execute("INSERT INTO folders VALUES ('old', 'map', 'Older', '2026-09-01T00:00:00+00:00')")
        old = next(f for f in self.library.state()["folders"] if f["id"] == "old")
        self.assertEqual((old["description"], old["color"]), ("", ""))
        self.library.delete_folder("old")
        state = self.library.delete_folder(folder_id)
        self.assertNotIn(folder_id, [f["id"] for f in state["folders"]])
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT * FROM folder_details WHERE folder_id = ?", (folder_id,)).fetchone())
        self.assertIsNone(next(e for e in state["entries"] if e["id"] == entry_id)["folder_id"])  # loose again, still archived
        other = self.library.create_folder("map", "Other")["folder_id"]
        self.library.move_to_folder([entry_id], other)
        self.assertIsNone(next(e for e in self.library.move_to_folder([entry_id], None)["entries"] if e["id"] == entry_id)["folder_id"])
        with self.assertRaisesRegex(LibraryError, "folder_missing"):
            self.library.move_to_folder([entry_id], folder_id)

    def test_deleting_from_the_library_removes_only_its_own_files(self):
        first = self.import_source()
        self.library.add_screenshot(first, "shot.png", picture((1600, 900)))
        keep_source = next(source for source in self.library.sources.values() if source["path"] == str(self.unrelated))
        second = self.library.archive_sources([keep_source["id"]])["entry_ids"][0]
        self.library.add_screenshot(second, "other.png", picture((800, 600)))
        folder = self.library.create_folder("map", "August")["folder_id"]
        self.library.move_to_folder([first], folder)
        self.library.edit_entry(first, {"display_name": "Mine", "creator": "Me", "notes": "note"})
        original = next(e for e in self.library.state()["entries"] if e["id"] == first)["originals"][0]["relative_path"]
        (self.library.archive / (original + ".part")).write_bytes(self.original[:32])  # its own interrupted copy
        mcc = {path: path.read_bytes() for path in self.mcc.rglob("*") if path.is_file()}
        other = {path: path.read_bytes() for path in self.library.archive.rglob("*")
                 if path.is_file() and second in path.parts}
        result = self.library.delete_entries([first])
        self.assertEqual(result["kept"], [])
        self.assertFalse((self.library.archive / "files" / first).exists())
        self.assertFalse((self.library.archive / "images" / first).exists())
        self.assertEqual({path: path.read_bytes() for path in other}, other)  # the other entry is untouched
        self.assertEqual({path: path.read_bytes() for path in self.mcc.rglob("*") if path.is_file()}, mcc)  # MCC too
        with self.library.db() as db:
            for table in ("entries", "originals", "sources", "installations", "screenshots", "entry_folders"):
                column = "id" if table == "entries" else "entry_id"
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {column} = ?", (first,)).fetchone()[0], 0, table)
            self.assertEqual(db.execute("SELECT count(*) FROM screenshot_variants WHERE shot_id NOT IN (SELECT id FROM screenshots)").fetchone()[0], 0)
        state = result["state"]
        self.assertEqual([entry["id"] for entry in state["entries"]], [second])
        self.assertIn(str(self.source), [source["path"] for source in state["sources"]])  # the MCC file shows up again
        with self.assertRaisesRegex(LibraryError, "entry_missing"):
            self.library.delete_entries([first])

    def test_deleting_never_leaves_the_library(self):
        entry_id = self.import_source()
        own = self.library.archive / "files" / entry_id
        (own / "download.part").write_bytes(b"not ours")  # a .part that is not this entry's own copy
        victim = self.root / "outside" / "victim"
        victim.mkdir(parents=True)
        (victim / "data.bin").write_bytes(b"keep")
        (victim / "old.part").write_bytes(b"keep")
        with self.library.db() as db:  # an ID that would lead out of the library, as in a changed database
            db.execute("INSERT INTO entries (id, digest, metadata, archived_at) VALUES (?, 'x', '{}', 'now')", ("../../outside/victim",))
            db.execute("INSERT INTO originals VALUES (?, 'x', ?, 'data.bin', NULL)", ("../../outside/victim", "files/../../outside/victim/data.bin"))
        self.library.delete_entries(["../../outside/victim"])
        self.assertEqual(sorted(path.name for path in victim.iterdir()), ["data.bin", "old.part"])
        result = self.library.delete_entries([entry_id])
        self.assertEqual(sorted(path.name for path in own.iterdir()), ["download.part"])  # only its own files went
        self.assertEqual(result["kept"], [])

    @unittest.skipUnless(sys.platform == "win32", "junctions are a Windows feature")
    def test_deleting_does_not_follow_a_junction(self):
        entry_id = self.import_source()
        own = self.library.archive / "files" / entry_id
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "keep.txt").write_bytes(b"keep")
        for path in own.iterdir():
            path.replace(elsewhere / path.name)
        own.rmdir()
        subprocess.run(["cmd", "/c", "mklink", "/J", str(own), str(elsewhere)], check=True, capture_output=True)
        self.assertTrue(own.is_junction())
        result = self.library.delete_entries([entry_id])
        self.assertEqual(len(list(elsewhere.iterdir())), 2)  # the archived file and keep.txt behind the junction stay
        self.assertIn(str(own), result["kept"])
        self.assertNotIn(entry_id, [entry["id"] for entry in result["state"]["entries"]])
        own.rmdir()  # removes only the junction

    def test_show_file_quotes_the_path_for_explorer_and_brings_it_forward(self):
        from whfm import library as library_module, winfront
        with mock.patch("whfm.library.subprocess.Popen") as popen, mock.patch("whfm.library.sys.platform", "win32"), \
                mock.patch("whfm.winfront.explorer_windows", return_value={7}), mock.patch("whfm.library.threading.Thread") as thread:
            library_module.show_in_file_manager(Path(r"C:\MCC maps\a,b.mvar"))
        self.assertEqual(popen.call_args.args[0], r'explorer.exe /select,"C:\MCC maps\a,b.mvar"')
        self.assertNotIn("shell", popen.call_args.kwargs)
        # the Explorer window of the file's folder is brought to the front, in the background
        self.assertEqual(thread.call_args.kwargs, {"target": winfront.front_folder_window, "args": (Path(r"C:\MCC maps"), {7}), "daemon": True})
        thread.return_value.start.assert_called_once_with()
        # the window chosen: a new one showing the folder before one that showed it already; another new window never
        self.assertEqual(winfront.pick(before={1, 2}, visible={1, 2, 3, 4}, showing=[2, 4], settled=False), 4)
        self.assertIsNone(winfront.pick(before={1, 2}, visible={1, 2, 3}, showing=[2], settled=False))  # 3 still opening
        self.assertEqual(winfront.pick(before={1, 2}, visible={1, 2}, showing=[2], settled=True), 2)  # Explorer reused it
        self.assertIsNone(winfront.pick(before={1}, visible={1, 3}, showing=[], settled=True))  # 3 shows another folder
        self.assertIsNone(winfront.pick(before=set(), visible=set(), showing=[5], settled=True))  # not a visible window

    def test_empty_mcc_files_are_skipped_and_listed_with_unreadable_files(self):
        data = sample_base_map()
        empty = self.temporary / "empty.mvar"
        empty.write_bytes(data)
        broken = self.temporary / "broken.mvar"
        broken.mkdir()  # cannot be read as a file; content that is only unknown stays a source with "unknown format"
        state = self.library.scan()
        self.assertEqual(state["skipped"], 1)
        self.assertEqual([(item["path"], item["size"]) for item in state["skipped_files"]], [(str(empty), 304)])
        self.assertTrue(state["skipped_files"][0]["file_date"])
        self.assertNotIn(str(empty), [source["path"] for source in state["sources"]])
        self.assertEqual([(item["path"], "size" in item, bool(item["file_date"])) for item in state["warnings"] if item["code"] == "scan_file"],
                         [(str(broken), True, True)])

    def test_an_untouched_base_map_is_listed_with_its_map(self):
        (self.temporary / "blackout.mvar").write_bytes(sample_base_map(520))
        listed = self.library.scan()["skipped_files"]
        self.assertEqual([said(item["map"]) for item in listed], ["Blackout"])
        self.assertIsNone(parse_variant(sample("Named", "", second_map_id=520))["map_id"])  # any other map still needs both to agree
        # Whatever else stands in it makes it a variant like any other, also without a name and with the same size.
        pad = lambda data: data + bytes(304 - len(data))
        nothing = {"xuid": 0, "stamp": 0, "author": "", "second_map_id": 520}
        for data in (sample("", "", **{**nothing, "xuid": 0x0009000000000001}), sample("", "", **{**nothing, "stamp": 1}), sample("", "", **{**nothing, "author": "x"}),
                     sample("", "", **{**nothing, "map_id": 520}), sample("", "", **{**nothing, "second_map_id": 0}), sample("", "x", **nothing),
                     sample_gametype("", "", xuid=0, stamp=0)):
            self.assertFalse(parse_variant(pad(data))["placeholder"])
        (self.temporary.parent / "GameType").mkdir()
        (self.temporary.parent / "GameType" / "nameless.bin").write_bytes(pad(sample_gametype("", "", xuid=0, stamp=0)))
        state = self.library.scan()
        self.assertEqual((state["skipped"], [source["filename"] for source in state["sources"] if source["metadata"]["kind"] == "gametype"]), (1, ["nameless.bin"]))

    def test_empty_mcc_files_go_to_the_recycle_bin_the_careful_way(self):
        shell = sample_base_map()
        empty, other = self.temporary / "empty.mvar", self.maps / "empty-too.mvar"
        for path in (empty, other):
            path.write_bytes(shell)
        self.library.scan()
        facts = other.stat()
        named = sample("Mine", "")
        other.write_bytes(named + bytes(304 - len(named)))  # a named variant of the same size and date took its place
        os.utime(other, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        with self.assertRaisesRegex(LibraryError, "file_changed"):
            self.library.delete_empty_files(self.listed(empty, other))
        self.assertTrue(empty.is_file() and other.is_file())
        other.write_bytes(shell)
        self.library.scan()
        TRASHED.clear()
        for path in (self.source, self.root / "elsewhere.mvar"):  # only what the last scan listed as empty
            with self.assertRaisesRegex(LibraryError, "source_missing"):
                self.library.delete_empty_files(self.listed(path))
        other.write_bytes(shell + bytes(1))  # changed since the scan: checked before anything moves
        with self.assertRaisesRegex(LibraryError, "file_changed"):
            self.library.delete_empty_files(self.listed(empty, other))
        with mock.patch("whfm.wintrash.bin_settings", return_value={"volume": "{v}", "off": True, "capacity": 1 << 40}), \
                self.assertRaisesRegex(LibraryError, "trash_unavailable"):
            self.library.delete_empty_files(self.listed(empty))
        self.assertEqual(TRASHED, [])
        result = self.library.delete_empty_files(self.listed(empty))
        self.assertEqual((result["moved"], result["failed"]), ([str(empty)], []))
        self.assertEqual([path for path, _ in TRASHED], [str(empty)])
        self.assertNotIn(str(empty), [item["path"] for item in result["state"]["skipped_files"]])  # counted anew

    def test_deleting_from_mcc_uses_the_recycle_bin_and_checks_every_file(self):
        state = self.library.scan()
        ids = {source["path"]: source["id"] for source in state["sources"]}
        TRASHED.clear()
        self.unrelated.write_bytes(sample("Unrelated map, changed since the scan"))
        with self.assertRaisesRegex(LibraryError, "file_changed"):  # all are checked before one moves
            self.library.delete_mcc_files([ids[str(self.source)], ids[str(self.unrelated)]])
        self.assertEqual(TRASHED, [])
        self.assertTrue(self.source.exists())
        elsewhere = self.root / "elsewhere" / "Halo3" / "Map"
        elsewhere.mkdir(parents=True)
        (elsewhere / "far.mvar").write_bytes(sample("Far away"))
        linked = self.mcc / "LocalFiles" / "linked"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(linked), str(self.root / "elsewhere")], check=True, capture_output=True)
        try:
            state = self.library.scan()
            ids = {source["path"]: source["id"] for source in state["sources"]}
            far = str(linked / "Halo3" / "Map" / "far.mvar")
            with self.assertRaisesRegex(LibraryError, "mcc_file"):  # reached through a junction
                self.library.delete_mcc_files([ids[far]])
            outside = self.root / "outside.mvar"
            outside.write_bytes(sample("Outside"))
            for forged in (str(outside), str(self.maps / ".." / "Map" / "keep.mvar")):
                self.library.sources["forged"] = {**self.library.sources[ids[str(self.source)]], "id": "forged", "path": forged}
                with self.assertRaisesRegex(LibraryError, "mcc_file"):
                    self.library.delete_mcc_files(["forged"])
            self.assertEqual(TRASHED, [])
            self.assertTrue((elsewhere / "far.mvar").exists() and outside.exists())
        finally:
            linked.rmdir()  # removes only the junction
        state = self.library.scan()
        ids = {source["path"]: source["id"] for source in state["sources"]}
        result = self.library.delete_mcc_files([ids[str(self.source)]])
        self.assertFalse(self.source.exists())
        self.assertEqual([(path, target.read_bytes()) for path, target in TRASHED], [(str(self.source), self.original)])  # recycled, not gone
        self.assertEqual((result["moved"], result["failed"]), ([ids[str(self.source)]], []))
        self.assertNotIn(str(self.source), [source["path"] for source in result["state"]["sources"]])
        with self.assertRaisesRegex(LibraryError, "source_missing"):
            self.library.delete_mcc_files(["no-such-id"])
        with mock.patch("whfm.library.sys.platform", "linux"), self.assertRaisesRegex(LibraryError, "trash_unavailable"):
            GUARD["real_trash"](self.unrelated)
        self.assertTrue(self.unrelated.exists())

    def test_nothing_is_deleted_when_the_recycle_bin_would_not_keep_the_files(self):
        # Where the bin is switched off, missing or too small, Windows deletes for good without asking (FOF_NOCONFIRMATION).
        ids = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        both = [ids[str(self.source)], ids[str(self.unrelated)]]
        size = self.source.stat().st_size + self.unrelated.stat().st_size
        TRASHED.clear()
        for settings, reason in (({"volume": "{v}", "off": True, "capacity": 1 << 40}, "off"), (None, "no_bin"),
                                 ({"volume": "{v}", "off": None, "capacity": None}, "no_settings"),
                                 ({"volume": "{v}", "off": False, "capacity": size}, "too_big")):  # each fits, both do not
            with mock.patch("whfm.wintrash.bin_settings", return_value=settings), self.assertRaises(LibraryError) as caught:
                self.library.delete_mcc_files(both)
            self.assertEqual((caught.exception.code, caught.exception.values), ("trash_unavailable", {"reason": reason}))
        self.assertEqual(TRASHED, [])
        self.assertTrue(self.source.exists() and self.unrelated.exists())
        # The Shell call itself checks again and passes on its answer; a stand-in takes the place of shell32 here.
        from whfm import wintrash
        shell = mock.Mock(**{"SHFileOperationW.return_value": 0})
        with mock.patch.object(wintrash, "shell32", shell):
            with mock.patch.object(wintrash, "bin_settings", return_value={"volume": "{v}", "off": True, "capacity": 1 << 40}), \
                    self.assertRaises(OSError):
                wintrash.to_trash(self.source)
            shell.SHFileOperationW.assert_not_called()
            shell.SHFileOperationW.return_value = 32
            with self.assertRaises(OSError) as caught:
                wintrash.to_trash(self.source)
            self.assertEqual(caught.exception.errno, 32)  # what the Shell answers for a file another program has open
        self.assertTrue(self.source.exists())

    def test_the_recycle_bin_settings_come_from_the_drive_and_the_policies(self):
        from whfm import wintrash
        read = GUARD["real_bin_settings"]  # the real drive lookup; the registry values are given
        def registry(values):
            return mock.patch.object(wintrash, "registry_value", lambda hive, key, name: values.get(
                ("policy" if key == wintrash.POLICIES else "drive", name)))
        with registry({("drive", "MaxCapacity"): 100, ("drive", "NukeOnDelete"): 0}):
            settings = read(self.source)
        self.assertEqual((settings["off"], settings["capacity"]), (False, 100 * 1024 * 1024))
        self.assertRegex(settings["volume"], r"^\{[0-9a-f-]{36}\}$")
        for values in ({("drive", "MaxCapacity"): 100, ("drive", "NukeOnDelete"): 1}, {("drive", "MaxCapacity"): 100, ("policy", "NoRecycleFiles"): 1}):
            with registry(values):
                self.assertTrue(read(self.source)["off"])
        with registry({("drive", "MaxCapacity"): 100, ("policy", "RecycleBinSize"): 0}):  # the policy's percentage limits it
            self.assertEqual(read(self.source)["capacity"], 0)
        with registry({}), mock.patch.object(wintrash, "bin_settings", read):  # no settings stored for the drive: refused with that reason
            self.assertEqual(read(self.source)["capacity"], None)
            self.assertEqual(wintrash.refusal([self.source]), "no_settings")

    def test_the_delete_confirmation_counts_as_archived_only_an_unchanged_archive_original(self):
        self.import_source()
        ids = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        archived, other = ids[str(self.source)], ids[str(self.unrelated)]
        self.assertEqual(self.library.unarchived([archived, other]), {"unarchived": [other]})
        original = self.library.archive / self.library.state()["entries"][0]["originals"][0]["relative_path"]
        content = original.read_bytes()
        original.write_bytes(content + b"changed")  # the archive copy is damaged
        self.assertEqual(self.library.unarchived([archived]), {"unarchived": [archived]})
        original.unlink()  # the archive copy is missing
        self.assertEqual(self.library.unarchived([archived]), {"unarchived": [archived]})
        original.write_bytes(content)
        self.assertEqual(self.library.unarchived([archived]), {"unarchived": []})
        with self.assertRaisesRegex(LibraryError, "source_missing"):
            self.library.unarchived(["no-such-id"])

    def served(self, library=None):
        """POST to a service of its own, as (status, answer)."""
        server = Server(("127.0.0.1", 0), library or self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

        def ask(route, body=None):
            data = None if body is None else json.dumps(body).encode()
            try:
                with urlopen(Request(f"http://127.0.0.1:{server.server_port}/api/{route}", data, {"Content-Type": "application/json"}), timeout=10) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as error:
                with error:
                    return error.code, json.loads(error.read())
        return ask

    def test_a_page_of_another_library_changes_nothing(self):
        # A copy of a library has the same IDs: a window that still shows the first one deleted the entry in the second.
        entry_id = self.import_source()
        first = self.library.archive
        shutil.copytree(first, self.root / "Copy")
        self.library.save_settings({"archive_root": str(self.root / "Copy")})
        self.library.edit_entry(entry_id, {"notes": "only here"})
        folder = self.library.create_folder("map", "Forts")["folder_id"]
        before = unnumbered(self.library.state())
        source_id = next(iter(self.library.sources))
        ask = self.served()
        for archive in ({"archive": str(first)}, {}):
            for route, body in {"entry/delete": {"entry_ids": [entry_id]}, "entry": {"entry_id": entry_id, "values": {"notes": "x"}, "previous": {"notes": "only here"}},
                                "settings": {"archive_root": str(first)}, "archive": {"source_ids": [source_id]}, "install": {"entry_id": entry_id}, "scan": {},
                                "mcc/delete": {"source_ids": [source_id], "unarchived": [source_id]}, "mcc/delete-archived": {"source_ids": [source_id]},
                                "mcc/delete-empty": {"files": []}, "folder/delete": {"folder_id": folder}, "folder/move": {"entry_ids": [entry_id], "folder_id": folder},
                                "label/assign": {"entry_ids": [entry_id], "name": "New"}, "screenshots/rebuild": {}, "creators/scan": {}}.items():
                self.assertEqual(ask(route, {**body, **archive}), (400, {"error": "library_changed", "values": {}}), route)
        self.assertEqual(unnumbered(self.library.state()), before)
        self.assertTrue(self.source.is_file())
        revisions = {entry_id: self.library.state()["entries"][0]["revision"]}
        self.assertEqual(ask("entry/delete", {"entry_ids": [entry_id], "revisions": revisions, "archive": str(self.root / "Copy")})[0], 200)

    def test_only_changed_fields_of_an_entry_are_stored_and_never_over_another_window(self):
        entry_id = self.import_source()
        self.library.edit_entry(entry_id, {"display_name": "Mine", "creator": "Me", "notes": "old"})
        ask = self.served()
        opened = self.library.state()["entries"][0]["archived_at"]
        save = lambda values, previous: ask("entry", {"archive": str(self.library.archive), "entry_id": entry_id,
                                                       "archived_at": opened, "values": values, "previous": previous})
        fields = lambda: tuple(self.library.state()["entries"][0][key] for key in ("display_name", "creator", "notes"))
        self.assertEqual(save({"notes": "new"}, {"notes": "old"})[0], 200)
        self.assertEqual(save({"display_name": "Other"}, {"display_name": "Mine"})[0], 200)  # a second window with the old note
        self.assertEqual(fields(), ("Other", "Me", "new"))
        self.assertEqual(save({"notes": "mine", "creator": "You"}, {"notes": "old", "creator": "Me"}), (400, {"error": "entry_changed", "values": {"fields": ["notes"]}}))
        self.assertEqual(fields(), ("Other", "Me", "new"))
        self.assertEqual(save({"notes": "new"}, {"notes": "old"})[0], 200)  # both windows wrote the same
        for wrong in ({"notes": 1}, {"digest": "x"}, []):
            self.assertEqual(save(wrong, {})[1]["error"], "invalid_request")

    def test_a_source_is_its_content_not_only_its_place(self):
        old = {source["path"]: source["id"] for source in self.library.scan()["sources"]}[str(self.source)]
        facts = self.source.stat()
        self.assertIn(old, {source["id"] for source in self.library.scan()["sources"]})
        self.source.write_bytes(sample("Another map!"[:len("Test map")].ljust(8), description="A map tesT"))
        os.utime(self.source, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        self.library.scan()
        with self.assertRaisesRegex(LibraryError, "source_missing"):  # what an old confirmation names is gone
            self.library.delete_mcc_files([old])
        self.assertTrue(self.source.is_file())

    def test_a_file_changed_after_the_question_stays(self):
        """Each file is read right before it moves, whatever its size and date say."""
        self.import_source()
        ids = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        facts, content = self.source.stat(), self.source.read_bytes()
        changed = content.replace(b"T\0e\0s\0t", b"B\0e\0s\0t") if b"T\0e\0s\0t" in content else content[:-1] + b"\1"
        self.source.write_bytes(changed)
        os.utime(self.source, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        result = self.library.delete_mcc_files([ids[str(self.source)]])
        self.assertEqual((result["moved"], result["failed"]), ([], [{"id": ids[str(self.source)], "reason": "changed", "code": None}]))
        self.assertEqual(self.source.read_bytes(), changed)

    def test_a_file_written_while_others_are_deleted_stays(self):
        second = self.temporary / "zz-second.mvar"
        second.write_bytes(sample("Second map"))
        state = self.library.scan()
        ids = {source["path"]: source["id"] for source in state["sources"]}
        both = [ids[str(self.source)], ids[str(second)]]
        self.library.archive_sources(both)
        empty = [self.maps / f"empty-{number}.mvar" for number in (1, 2)]
        for path in empty:
            path.write_bytes(sample_base_map())
        self.library.scan()
        for delete, wanted, late, said in ((lambda: self.library.delete_archived_files(both), self.source, second, "stayed"),
                                           (lambda: self.library.delete_empty_files(self.listed(*empty)), *empty, "failed")):
            def trash(path):
                fake_trash(path)
                late.write_bytes(sample("A new and longer map that nobody archived"))  # MCC saves while the first one moves
            with mock.patch("whfm.library.move_to_trash", trash):
                result = delete()
            self.assertEqual((wanted.exists(), late.is_file(), len(result["moved"])), (False, True, 1))
            self.assertEqual(result["stayed"] if said == "stayed" else result["failed"], 1 if said == "stayed" else [{"path": str(late), "reason": "changed", "code": None}])
        self.assertEqual(result["moved"], [str(empty[0])])

    def test_deleting_what_became_unsaved_since_the_question_asks_again(self):
        entry_id = self.import_source()
        source_id = {source["path"]: source["id"] for source in self.library.scan()["sources"]}[str(self.source)]
        ask = self.served()
        send = lambda route, **body: ask(route, {"archive": str(self.library.archive), "source_ids": [source_id], **body})
        self.assertEqual(send("mcc/delete/check"), (200, {"unarchived": []}))
        self.library.delete_entries([entry_id])  # in a second window, while the first one asks
        self.assertEqual(send("mcc/delete", unarchived=[]), (400, {"error": "confirm_changed", "values": {}}))
        self.assertTrue(self.source.is_file())
        self.assertEqual(send("mcc/delete")[1]["error"], "invalid_request")
        self.assertEqual(send("mcc/delete", unarchived=[source_id, "one more"])[1]["moved"], [source_id])

    def test_a_policy_that_cannot_be_read_refuses_the_recycle_bin(self):
        from whfm import wintrash
        real = wintrash.winreg.OpenKey

        def denied(hive, key, *rest):
            if key == wintrash.POLICIES:
                raise PermissionError(5, "access denied")
            return real(hive, key, *rest)
        with self.assertRaises(PermissionError), mock.patch.object(wintrash.winreg, "OpenKey", denied):
            wintrash.registry_value(wintrash.winreg.HKEY_CURRENT_USER, wintrash.POLICIES, "NoRecycleFiles")
        self.assertIsNone(wintrash.registry_value(wintrash.winreg.HKEY_CURRENT_USER, r"Software\WHFM-no-such-key", "Value"))
        capacity = lambda hive, key, name: 100 if name == "MaxCapacity" else (_ for _ in ()).throw(PermissionError(5, "access denied")) if key == wintrash.POLICIES else 0
        with mock.patch.object(wintrash, "registry_value", capacity), mock.patch.object(wintrash, "bin_settings", GUARD["real_bin_settings"]):
            self.assertEqual(wintrash.refusal([self.source]), "no_settings")

    def test_answers_name_no_frame_and_survive_half_an_emoji_and_a_locked_database(self):
        ask = self.served()
        reclaimer_root = self.root / "Reclaimer"
        (reclaimer_root / "Playlists").mkdir(parents=True)
        (reclaimer_root / "Playlists/night.playlist.json").write_text('{"name": "Night \\ud83d", "games": [{"map": "A \\ud83d", "game": "B"}]}', encoding="utf-8")
        self.library.save_settings({"reclaimer_root": str(reclaimer_root)})
        status, state = ask("state")
        self.assertEqual((status, [source["metadata"]["name"] for source in state["sources"] if source["source_kind"] == "reclaimer"]), (200, ["Night \ufffd"]))
        # Whatever else brings half a character: the answer is complete all the same.
        with mock.patch.object(self.library, "state", return_value={"name": "half \ud83d"}):
            self.assertEqual(ask("state"), (200, {"name": "half \ud83d"}))
        with mock.patch.object(self.library, "state", side_effect=sqlite3.OperationalError("database is locked")):
            self.assertEqual(ask("state"), (500, {"error": "operation_failed"}))
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for route in ("/", "/app.js", "/api/health", "/api/no-such"):
            try:
                answer = urlopen(f"http://127.0.0.1:{server.server_port}{route}", timeout=10)
            except HTTPError as error:
                answer = error
            with answer:
                self.assertEqual((answer.headers["Content-Security-Policy"], answer.headers["X-Frame-Options"]), ("frame-ancestors 'none'", "DENY"), route)

    def test_no_single_file_stops_the_start_or_a_refresh(self):
        reclaimer_root, movies = self.root / "Reclaimer", self.temporary.parent / "Movie"
        for folder in ("Maps", "Game Modes/Project Reclaimer", "Playlists", "Mods/deep/multiplayer", "Films"):
            (reclaimer_root / folder).mkdir(parents=True)
        movies.mkdir()
        deep = b"[" * 200_000
        for name in ("Maps/deep.json", "Game Modes/deep.json", "Game Modes/Project Reclaimer/deep.json", "Playlists/deep.playlist.json", "Mods/deep/multiplayer/deep.json"):
            (reclaimer_root / name).write_bytes(deep)
        (self.mcc / "Temporary/mpcarnagereport1.xml").write_bytes(b'<?xml version="1.0" encoding="no-such-encoding"?><a/>')
        (self.mcc / "Temporary/mpcarnagereport2.xml").write_bytes(b'<?xml version="1.0" encoding="utf-32"?><a/>')
        for number, (folder, suffix, stamp) in enumerate(((movies, ".mov", -86400 * 400), (movies, ".mov", 884_541_600_000), (reclaimer_root / "Films", ".film", 884_541_600_000),
                                                          (self.maps, ".mvar", 884_541_600_000), (self.maps, ".mvar", -86400 * 400))):
            path = folder / f"dated-{number}{suffix}"
            path.write_bytes(sample(f"Dated {number}") if suffix == ".mvar" else sample_film(f"Dated {number}", data=bytes([number])))
            os.utime(path, (stamp, stamp))
        for folder, suffix in ((self.maps, ".mvar"), (movies, ".mov"), (reclaimer_root / "Films", ".film")):  # Windows takes half a character in a name
            (folder / f"half \ud83d{suffix}").write_bytes(sample("Half a name") if suffix == ".mvar" else sample_film("Half a name", data=b"half"))
        self.library.save_settings({"reclaimer_root": str(reclaimer_root)})
        library = Library(self.root / "state")
        state = library.scan()
        dates = {source["metadata"]["name"]: source["file_date"] for source in state["sources"]}
        self.assertEqual({name: date and date[:10] for name, date in dates.items() if name.startswith("Dated")},
                         {"Dated 0": "1968-11-27", "Dated 1": None, "Dated 2": None, "Dated 3": None, "Dated 4": "1968-11-27"})
        self.assertIn("Test map", dates)
        said = [Path(warning["path"]).name for warning in state["warnings"]]
        self.assertEqual((said.count("deep.json"), said.count("deep.playlist.json"), len([name for name in said if name.startswith("half ")])), (2, 1, 3))
        json.dumps(state)
        # A file that goes while it is read, and a folder that cannot be listed.
        real, listed = whfm_library.parse_film, Path.iterdir
        with mock.patch("whfm.library.parse_film", lambda head, size: [path.unlink() for path in movies.glob("dated-1.mov")] and real(head, size)):
            library.scan()
        with mock.patch.object(Path, "iterdir", lambda path: (_ for _ in ()).throw(PermissionError(5, "denied")) if path.name == "LocalFiles" else listed(path)):
            state = library.scan()
        self.assertEqual(state["profiles"], [])
        self.assertIn("LocalFiles", [Path(warning["path"]).name for warning in state["warnings"]])

    def test_the_service_starts_even_when_the_first_refresh_fails(self):
        import whfm.__main__ as start
        served = []
        with mock.patch.object(sys, "argv", ["whfm", "--state-dir", str(self.root / "state"), "--no-browser", "--port", "0"]), mock.patch("builtins.print"), \
                mock.patch.object(start, "existing_service", return_value=False), mock.patch.object(Library, "read_folders", side_effect=RuntimeError("something new")), \
                mock.patch.object(Server, "serve_forever", lambda server: served.append(server.library.state()["warnings"])):
            start.main()
        self.assertEqual([(warning["code"], warning["detail"]) for warning in served[0]], [("scan_file", "something new")])

    def test_another_program_on_the_port_is_not_taken_for_whfm(self):
        from whfm.__main__ import existing_service
        for answer, same in ((b"[]", False), (b'"WHFM"', False), (b'{"app": "WHFM", "state_dir": 5}', False), (b'{"app": "Other"}', False), (b"<html>", False),
                             (json.dumps({"app": "WHFM", "version": __version__, "state_dir": str(self.root)}).encode(), True)):
            with mock.patch("whfm.__main__.HTTPConnection") as connect:
                response = connect.return_value.getresponse.return_value
                response.status = 200
                response.read.return_value = answer
                self.assertEqual(existing_service(9, self.root), same, answer)
                connect.return_value.close.assert_called_once()

    def test_a_file_that_does_not_move_does_not_stop_the_others_and_is_reported(self):
        entry_id = self.import_source()
        self.library.install(entry_id)  # a copy in the profile next to the file in Temporary
        copy = next(path for path in self.maps.glob("*.mvar") if path != self.unrelated)
        ids = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        TRASHED.clear()
        def trash(path):
            if Path(path) == self.source:
                raise OSError(32, "open in another program")
            if Path(path) == self.unrelated:
                raise OSError(5, "access denied")
            fake_trash(path)
        with mock.patch("whfm.library.move_to_trash", trash):
            result = self.library.delete_mcc_files([ids[str(self.source)], ids[str(copy)], ids[str(self.unrelated)]])
        self.assertEqual(result["moved"], [ids[str(copy)]])
        self.assertEqual(result["failed"], [{"id": ids[str(self.source)], "reason": "in_use", "code": 32},
                                            {"id": ids[str(self.unrelated)], "reason": "error", "code": 5}])
        self.assertEqual([path for path, _ in TRASHED], [str(copy)])
        self.assertTrue(self.source.exists() and self.unrelated.exists())
        self.assertEqual(sorted(source["path"] for source in result["state"]["sources"]), sorted([str(self.source), str(self.unrelated)]))
        self.assertNotIn(str(copy), [row["path"] for row in result["state"]["entries"][0]["installations"]])

    def test_installing_chooses_the_target_and_respects_mcc_limits_per_folder_and_kind(self):
        entry_id = self.import_source()
        self.source.unlink()  # the variant is only in the archive now
        TRASHED.clear()
        self.library.install(entry_id, "temporary")
        copies = list(self.temporary.glob("*.mvar"))
        self.assertEqual(len(copies), 1)
        self.assertRegex(copies[0].name, r"^asq00000000[0-9A-F]{8}\.mvar$")  # named as MCC names its temporary files
        self.assertEqual(copies[0].read_bytes(), self.original)
        result = self.delete_from_mcc(copies[0])  # a copy in Temporary is deleted the same way
        self.assertEqual([path for path, _ in TRASHED], [str(copies[0])])
        self.assertEqual(result["state"]["entries"][0]["installations"], [])
        with self.assertRaisesRegex(LibraryError, "select_profile"):
            self.library.install(entry_id, "no-such-profile")
        for index in range(46):  # keep.mvar, 46 more and 3 empty shells: the profile's map folder is full
            (self.maps / f"filler-{index}.mvar").write_bytes(sample(f"Filler {index}"))
        for index in range(3):  # untouched base maps count as well, and are named
            (self.maps / f"empty-{index}.mvar").write_bytes(sample_base_map())
        state = self.library.scan()
        self.assertEqual(state["folder_counts"]["test-profile"]["map"], 50)
        with self.assertRaises(LibraryError) as full:
            self.library.install(entry_id, "test-profile", over_limit=True)  # the extra setting is off
        self.assertEqual((full.exception.code, full.exception.values), ("target_full", {"folder": "test-profile", "game": "Halo3", "count": 50, "limit": 50, "kind": "map", "empty": 3}))
        self.library.install(entry_id, "temporary")  # another folder has room
        types = self.temporary.parent / "GameType"
        types.mkdir()
        (types / "type.bin").write_bytes(sample_gametype())
        state = self.library.scan()
        type_entry = self.library.archive_sources([next(s["id"] for s in state["sources"] if s["metadata"]["kind"] == "gametype")])["entry_ids"][0]
        self.library.install(type_entry, "test-profile")  # the full map folder does not block game types
        self.assertEqual(len(list((self.maps.parent / "GameType").glob("*.bin"))), 1)
        self.library.save_settings({"allow_over_limit": True})
        with self.assertRaisesRegex(LibraryError, "target_full"):
            self.library.install(entry_id, "test-profile")  # still asked for once
        self.library.install(entry_id, "test-profile", over_limit=True)
        self.assertEqual(self.library.state()["folder_counts"]["test-profile"]["map"], 51)

    def test_copying_a_film_back_respects_the_limit_of_twelve(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        (movies / "asq_film.mov").write_bytes(sample_film("Twelve", data=b"film"))
        state = self.library.scan()
        self.library.archive_sources([source["id"] for source in state["sources"] if source["metadata"]["kind"] == "film"])
        self.library.transfer.thread.join(10)
        entry_id = next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film")
        (movies / "asq_film.mov").unlink()
        for index in range(12):
            (movies / f"asq_other_{index}.mov").write_bytes(sample_film(f"Other {index}", data=bytes([index])))
        with self.assertRaises(LibraryError) as full:
            self.library.install(entry_id, "test-profile")  # films go back to Temporary whatever is asked
        self.assertEqual(full.exception.values, {"folder": "temporary", "game": "Halo3", "count": 12, "limit": 12, "kind": "film", "empty": 0})
        (movies / "asq_other_0.mov").unlink()
        self.library.install(entry_id)
        self.library.transfer.thread.join(10)
        self.assertTrue((movies / "asq_film.mov").exists())

    def test_show_file_accepts_only_existing_files_in_mcc_or_the_library(self):
        entry_id = self.import_source()
        original = next(e for e in self.library.state()["entries"] if e["id"] == entry_id)["originals"][0]["path"]
        outside = self.root / "outside.txt"
        outside.write_text("x")
        with mock.patch("whfm.library.show_in_file_manager") as show:
            for path in (str(self.source), original):
                self.assertEqual(self.library.reveal(path)["shown"], str(Path(path).resolve()))
            for path in (str(outside), str(self.mcc / "missing.mvar"), str(self.maps), str(self.maps / ".." / ".." / ".." / ".." / ".." / "outside.txt"), ""):
                with self.assertRaisesRegex(LibraryError, "reveal_denied"):
                    self.library.reveal(path)
        self.assertEqual([call.args[0] for call in show.call_args_list], [self.source.resolve(), Path(original).resolve()])

    def serve(self):
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_a_port_in_use_is_refused(self):
        # On Windows SO_REUSEADDR would let a second WHFM share the port, and the first one would keep answering.
        port = self.serve().server_port
        with self.assertRaises(OSError):
            Server(("127.0.0.1", port), self.library).server_close()

    def test_only_this_computers_own_address_is_answered(self):
        # DNS rebinding: a foreign page whose name points at 127.0.0.1 sends its own name as Host, with a matching Origin.
        port = self.serve().server_port

        def ask(method, path, host, body=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            connection.request(method, path, body, {"Host": host, "Origin": f"http://{host}", "Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, response.read()
        for host in (f"evil.example:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", f"127.0.0.1.evil.example:{port}"):
            for path in ("/api/state", "/", "/api/health"):
                self.assertEqual(ask("GET", path, host), (403, b'{"error": "origin"}'), (host, path))
            self.assertEqual(ask("POST", "/api/settings", host, json.dumps({"detail": 5}))[0], 403, host)
        # What was sent is read before the refusal; otherwise Windows cuts the connection before the answer arrives.
        for host in (f"evil.example:{port}", f"127.0.0.1:{port}"):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            self.addCleanup(connection.close)
            connection.request("POST", "/api/settings", b" " * 3_000_000, {"Host": host, "Content-Type": "text/plain"})
            self.assertEqual(connection.getresponse().status, 403 if "evil" in host else 400)
        self.assertEqual(self.library.config["detail"], 3)
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}"):
            self.assertEqual(ask("GET", "/api/health", host)[0], 200, host)
        self.assertEqual(ask("POST", "/api/settings", f"localhost:{port}", json.dumps({"detail": 5, "archive": str(self.library.archive)}))[0], 200)

    def test_many_connections_at_once_wait_instead_of_being_refused(self):
        # A page with many pictures opens several connections at once; Python lets only 5 wait, and Windows refuses the rest.
        server = Server(("127.0.0.1", 0), self.library)  # not serving yet, so every connection has to wait
        self.addCleanup(server.server_close)
        for _ in range(60):
            self.addCleanup(socket.create_connection(("127.0.0.1", server.server_port), timeout=5).close)

    def test_files_are_served_with_their_types_whatever_the_registry_says(self):
        entry_id = self.import_source()
        shot = self.library.add_screenshot(entry_id, "a.png", PNG)["entries"][0]["screenshots"][0]
        url = f"http://127.0.0.1:{self.serve().server_port}"
        with mock.patch("mimetypes.guess_type", return_value=("text/plain", None)):  # as a changed Windows registry would
            types = {}
            for path in (f"/api/image/{shot['id']}", "/", "/app.js", "/styles.css", "/brand/favicon.svg", "/locales/en.json"):
                with urlopen(url + path) as response:
                    types[path] = response.headers["Content-Type"]
        self.assertEqual(list(types.values()), ["image/webp", "text/html", "text/javascript", "text/css", "image/svg+xml", "application/json"])

    def test_an_image_pillow_refuses_in_its_own_way_is_an_invalid_image(self):
        # A PNG whose compressed text is above Pillow's limit raises ValueError, none of the errors usual for a broken image.
        text = b"note" + bytes(2) + zlib.compress(b"x" * 3_000_000)
        odd = PNG[:33] + struct.pack(">I", len(text)) + b"zTXt" + text + struct.pack(">I", zlib.crc32(b"zTXt" + text)) + PNG[33:]
        entry_id = self.import_source()
        with self.assertRaisesRegex(LibraryError, "invalid_image"):
            self.library.add_screenshot(entry_id, "odd.png", odd)
        self.library.save_settings({"keep_originals": True})
        for name in ("first.png", "second.png"):
            self.library.add_screenshot(entry_id, name, picture((3000, 1500)))
        with self.library.db() as db:
            kept = db.execute("SELECT relative_path FROM screenshot_variants WHERE name = 'original' ORDER BY rowid").fetchall()
        (self.library.archive / kept[0]["relative_path"]).write_bytes(odd)
        self.library.save_settings({"large_size": 1080})
        self.assertEqual(rebuild(self.library)["rebuilt"], 1)  # the other one is still made again

    def test_entries_archived_before_get_date_and_creator_from_their_original_once(self):
        self.source.write_bytes(sample("Heretic", marker=23))
        self.library.scan()
        entry_id = self.import_source()
        entry = lambda: next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        archived_at, digest = entry()["archived_at"], entry()["digest"]

        def as_before(**values):  # what 0.19.4 stored for this file
            with self.library.db() as db:
                metadata = json.loads(db.execute("SELECT metadata FROM entries WHERE id = ?", (entry_id,)).fetchone()["metadata"])
                metadata.pop("reader", None)
                metadata.update(values)
                db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(metadata), entry_id))
        original = self.library.archive / entry()["originals"][0]["relative_path"]
        as_before(xuid=None, variant_date=None)
        aside = original.with_suffix(".aside")
        original.rename(aside)
        self.source.unlink()
        self.library.scan()
        self.assertIsNone(entry()["metadata"]["xuid"])  # not readable now: tried again later, not given up
        aside.rename(original)
        self.library.scan()
        metadata = entry()["metadata"]
        self.assertEqual((metadata["xuid"], metadata["variant_date"]), ("00090123456789ab", "2026-08-30T10:53:31+00:00"))
        self.assertEqual((entry()["archived_at"], entry()["digest"], metadata["name"]), (archived_at, digest, "Heretic"))
        with mock.patch("whfm.library.parse_variant", side_effect=AssertionError("read again")), \
                mock.patch.object(Path, "glob", return_value=iter(())):
            self.library.scan()  # once is enough
        as_before(variant_date="1970-01-01T00:00:00+00:00")
        undated = sample("Heretic", marker=23, stamp=0)
        original.write_bytes(undated)
        with self.library.db() as db:  # archived like this, so it is a whole original
            db.execute("UPDATE originals SET raw_digest = ? WHERE entry_id = ?", (hashlib.sha256(undated).hexdigest(), entry_id))
        self.library.scan()
        self.assertIsNone(entry()["metadata"]["variant_date"])

    def test_an_archived_old_map_gets_its_name_from_the_original_which_stays_as_it_is(self):
        data = sample_old_map("Test Bay", map_id=480)
        self.source.write_bytes(data)
        with mock.patch("whfm.parser.read_old_map", return_value=None), mock.patch("whfm.parser.READER", 2):  # as 0.19.5 read it
            self.library.scan()
            entry_id = self.import_source()
            entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
            self.assertEqual((entry["metadata"]["name"], entry["metadata"]["metadata_status"], entry["metadata"]["reader"]), ("", "unknown", 2))
        self.library.edit_entry(entry_id, {"display_name": "My test bay"})
        self.source.unlink()
        entry = next(item for item in self.library.scan()["entries"] if item["id"] == entry_id)
        self.assertEqual((entry["metadata"]["name"], said(entry["metadata"]["map"]), entry["metadata"]["metadata_status"], entry["digest"], entry["display_name"]),
                         ("Test Bay", "Foundry", "read", entry["metadata"]["digest"], "My test bay"))
        self.assertEqual(Path(entry["originals"][0]["path"]).read_bytes(), data)
        self.library.install(entry_id, "test-profile")
        self.assertIn(data, [path.read_bytes() for path in self.maps.glob("*.mvar")])

    def test_a_temporary_name_used_before_can_be_installed_again(self):
        # Temporary names carry the time; the row of a copy deleted outside WHFM must not stand in the way of the same name.
        entry_id = self.import_source()
        self.source.unlink()
        with mock.patch("whfm.library.time.time", return_value=1_800_000_000):
            for _ in range(2):
                self.library.install(entry_id, "temporary")
                copy = self.source.parent / "asq000000006B49D200.mvar"
                self.assertTrue(copy.is_file())
                copy.unlink()

    def test_unverified_copies_are_reported_in_every_installation_folder(self):
        local, reclaimer = self.mcc / "LocalFiles" / "test-profile" / "Halo3", self.root / "Project Reclaimer"
        folders = [local / "Map", local / "GameType", self.mcc / "Temporary/UserContent/Halo3/Map",
                   *(reclaimer / name for name in ("Maps", "Game Modes", "Films", "Playlists"))]
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
            for name in ("left.whfm-part", "dated.whfm-part", "foreign.part"):
                (folder / name).write_bytes(b"part")
            os.utime(folder / "dated.whfm-part", (1_600_000_000,) * 2)  # as if a copy had taken over the date of its source
        there = lambda name: [folder for folder in folders if (folder / name).exists()]
        self.library.save_settings({"reclaimer_root": str(reclaimer)})
        with minutes_later(9):
            self.library.scan()
        self.assertEqual((there("left.whfm-part"), there("dated.whfm-part")), (folders, folders))  # maybe another WHFM's running copy
        with minutes_later(11):
            with mock.patch.object(self.library.transfer, "snapshot", return_value={"running": True, "action": "install_batch"}):
                busy = self.library.scan()
            self.assertFalse(any(w["code"] == "unverified_part" for w in busy["warnings"]))
            warnings = self.library.scan()["warnings"]
        self.assertEqual({w["path"] for w in warnings if w["code"] == "unverified_part"},
                         {str(folder / name) for folder in folders for name in ("left.whfm-part", "dated.whfm-part")})
        self.assertEqual((there("left.whfm-part"), there("dated.whfm-part"), there("foreign.part")), (folders, folders, folders))

    def test_a_second_whfm_on_the_same_mcc_folder_leaves_a_running_copy_alone(self):
        entry_id = self.import_source()
        second = Library(self.root / "second-state")
        second.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Second-Archive")})

        def copy_then_other_scan(source, target, progress=None, opened=None):
            digest = copy_file(source, target, progress, opened)
            second.scan()  # between the finished copy and its final name
            return digest
        with mock.patch("whfm.library.copy_file", copy_then_other_scan):
            self.library.install_batch([entry_id], "test-profile")
            self.library.transfer.thread.join(10)
        self.assertEqual([(result["status"], result["reason"]) for result in self.library.transfer.snapshot()["results"]], [("installed", "")])

    def test_http_workflow_and_images(self):
        server = Server(("127.0.0.1", 0), self.library)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        def request(route, body=None):
            data = json.dumps({"archive": str(self.library.archive), **body}).encode() if body is not None else None
            with urlopen(Request(url + route, data, {"Content-Type": "application/json"})) as response:
                return response.read()
        self.assertIn(b"Wuslo's Halo File Manager", request("/"))
        self.assertIn(f"<span>v{__version__}</span>".encode(), request("/"))
        self.assertIn(b'<link id="favicon" rel="icon" type="image/svg+xml" href="/brand/favicon.svg">', request("/"))
        self.assertIn(b'stroke="#e6e6e6"', request("/brand/favicon-mono.svg"))  # the grey favicon of the black and white style
        self.assertTrue(request("/brand/favicon.svg").startswith(b"<svg"))
        self.assertFalse(json.loads(request("/api/transfer/status"))["running"])
        scanned = json.loads(request("/api/scan", {}))
        source_id = next(source["id"] for source in scanned["sources"] if source["source_kind"] == "temporary")
        result = json.loads(request("/api/archive", {"source_ids": [source_id]}))
        entry_id = result["entry_ids"][0]
        def upload(route, data, content_type="application/octet-stream"):
            with urlopen(Request(url + route, data, {"Content-Type": content_type})) as response:
                return response.read()
        # A screenshot comes as its own bytes, not as Base64 in JSON; the entry and the name are in the address.
        opened = next(e["archived_at"] for e in self.library.state()["entries"] if e["id"] == entry_id)
        address = f"/api/screenshot/upload?entry_id={entry_id}&archived_at={quote(opened)}&filename={quote('Bild 1 & Co.png')}&archive={quote(str(self.library.archive))}"
        for route, data, content_type in ((address, PNG, "application/json"), ("/api/scan", b"{}", "application/octet-stream"),
                                          ("/api/screenshot", json.dumps({"entry_id": entry_id, "archive": str(self.library.archive)}).encode(), "application/json")):
            with self.assertRaises(HTTPError) as caught:
                upload(route, data, content_type)
            self.assertEqual(caught.exception.code, 404 if route == "/api/screenshot" else 400)  # the Base64 route is gone
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port)  # over 64 MB: refused before anything is read
        connection.putrequest("POST", address)
        connection.putheader("Content-Type", "application/octet-stream")
        connection.putheader("Content-Length", str(64 * 1024 * 1024 + 1))
        connection.endheaders()
        answer = connection.getresponse()
        self.assertEqual((answer.status, json.loads(answer.read())["error"]), (400, "image_too_large"))
        connection.close()
        state = json.loads(upload(address, PNG))
        self.assertEqual(state["entries"][0]["screenshots"][0]["filename"], "Bild 1 & Co.png")
        shot_id = state["entries"][0]["screenshots"][0]["id"]
        self.assertTrue(is_webp(request("/api/image/" + shot_id)))
        self.assertEqual(request("/api/image/" + shot_id + "?size=480"), request("/api/image/" + shot_id + "?thumbnail=1"))
        request("/api/install", {"entry_id": entry_id, **{root: self.library.config[root] for root in ("mcc_root", "reclaimer_root")}})
        copy = next(path for path in self.maps.glob("*.mvar") if path != self.unrelated)
        scanned = json.loads(request("/api/scan", {}))
        copy_id = next(source["id"] for source in scanned["sources"] if source["path"] == str(copy))
        self.assertEqual(json.loads(request("/api/mcc/delete/check", {"source_ids": [copy_id]})), {"unarchived": []})
        self.assertEqual(json.loads(request("/api/mcc/delete", {"source_ids": [copy_id], "unarchived": []}))["moved"], [copy_id])
        self.assertFalse(copy.exists())

    def test_screenshot_variants_follow_orientation_sizes_and_drop_metadata(self):
        entry_id = self.import_source()
        exif = Image.Exif()
        exif[0x0112] = 6  # stored landscape, shown portrait
        state = self.library.add_screenshot(entry_id, "photo.jpg", picture((4000, 2000), "JPEG", exif=exif.tobytes()))
        shot = state["entries"][0]["screenshots"][0]
        self.assertEqual(shot["variants"], {"gr": {"width": 960, "height": 1920}, "960": {"width": 960, "height": 1920},
                                            "480": {"width": 480, "height": 960}})
        self.assertEqual(self.library.screenshot_path(shot["id"], "960"), self.library.screenshot_path(shot["id"], "gr"))
        for size in ("gr", "480"):
            with Image.open(self.library.screenshot_path(shot["id"], size)) as image:
                self.assertEqual(image.format, "WEBP")
                self.assertFalse(image.getexif())
                self.assertNotIn("icc_profile", image.info)
        small = self.library.add_screenshot(entry_id, "small.png", picture((300, 200)))
        shot = next(item for item in small["entries"][0]["screenshots"] if item["filename"] == "small.png")
        self.assertEqual({item["width"] for item in shot["variants"].values()}, {300})
        self.assertEqual(len(list((self.library.archive / "images" / entry_id).glob(shot["id"] + "*"))), 1)
        tall = self.library.add_screenshot(entry_id, "tall.png", picture((1000, 4000)))
        shot_tall = next(item for item in tall["entries"][0]["screenshots"] if item["filename"] == "tall.png")
        self.assertEqual({(item["width"], item["height"]) for item in shot_tall["variants"].values()}, {(480, 1920)})
        self.assertEqual(len(list((self.library.archive / "images" / entry_id).glob(shot_tall["id"] + "*"))), 1)
        for broken in (b"not an image", picture((50, 50))[:40]):
            with self.assertRaisesRegex(LibraryError, "invalid_image"):
                self.library.add_screenshot(entry_id, "broken.png", broken)
        self.library.remove_screenshot(entry_id, shot["id"])
        self.assertEqual(list((self.library.archive / "images" / entry_id).glob(shot["id"] + "*")), [])

    def test_screenshots_take_more_formats_keep_the_original_on_request_and_follow_the_large_view_size(self):
        entry_id = self.import_source()
        folder = self.library.archive / "images" / entry_id
        for fmt in ("AVIF", "BMP", "TIFF"):
            state = self.library.add_screenshot(entry_id, "shot." + fmt.lower(), picture((3000, 1500), fmt))
            shot = state["entries"][0]["screenshots"][-1]
            self.assertEqual(shot["variants"]["gr"], {"width": 1920, "height": 960}, fmt)
            self.assertNotIn("original", shot["variants"])  # not kept by default
        eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n"  # other formats are not even tried
        with self.assertRaisesRegex(LibraryError, "invalid_image"):
            self.library.add_screenshot(entry_id, "vector.eps", eps)
        self.library.save_settings({"keep_originals": True, "large_size": 1080})
        exif = Image.Exif()
        exif[0x0112] = 6  # stored landscape, shown portrait
        photo = picture((3000, 1500), "JPEG", exif=exif.tobytes())
        state = self.library.add_screenshot(entry_id, "photo.jpg", photo)
        shot = next(item for item in state["entries"][0]["screenshots"] if item["filename"] == "photo.jpg")
        self.assertEqual(shot["variants"]["gr"], {"width": 540, "height": 1080})
        self.assertEqual(shot["variants"]["original"], {"width": 1500, "height": 3000})  # as shown
        original = folder / f"{shot['id']}-original.jpg"
        self.assertEqual(original.read_bytes(), photo)  # unchanged, EXIF included
        self.assertEqual(state["screenshots_to_rebuild"], 0)
        state = self.library.save_settings({"large_size": 2560})
        self.assertEqual(state["screenshots_to_rebuild"], 1)  # only a screenshot with its original can be made again
        result = rebuild(self.library)
        state = result["state"]
        self.assertEqual((result["rebuilt"], result["without_original"]), (1, 0))
        shot = next(item for item in state["entries"][0]["screenshots"] if item["filename"] == "photo.jpg")
        self.assertEqual((shot["variants"]["gr"], state["screenshots_to_rebuild"]), ({"width": 1280, "height": 2560}, 0))
        with Image.open(self.library.screenshot_path(shot["id"], "gr")) as image:
            self.assertEqual(image.size, (1280, 2560))
        with self.library.db() as db:
            stored = {self.library.archive / row[0] for row in db.execute(
                "SELECT relative_path FROM screenshot_variants WHERE shot_id = ?", (shot["id"],))}
        self.assertEqual(set(folder.glob(shot["id"] + "*")), stored)  # no replaced files left beside the new versions
        self.assertEqual(len(stored), 4)
        original.write_bytes(b"not an image any more")  # unreadable: tried once, reported, then not offered again
        self.assertEqual(self.library.save_settings({"large_size": 1600})["screenshots_to_rebuild"], 1)
        result = rebuild(self.library)
        self.assertEqual((result["rebuilt"], result["without_original"], result["state"]["screenshots_to_rebuild"]), (0, 1, 0))
        original.unlink()  # gone: never offered
        self.library.unreadable_originals.clear()
        self.assertEqual(self.library.save_settings({"large_size": 1080})["screenshots_to_rebuild"], 0)
        self.assertEqual(rebuild(self.library)["without_original"], 1)
        original.write_bytes(photo)
        self.library.remove_screenshot(entry_id, shot["id"])
        self.assertEqual(list(folder.glob(shot["id"] + "*")), [])  # the original goes with the screenshot
        for values in ({"large_size": 1234}, {"large_size": "1920"}, {"detail_image_height": 240}, {"keep_originals": "yes"}):
            with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings(values)

    def check_rebuild_write_failure(self, failed_index):
        entry_id = self.import_source()
        self.library.save_settings({"keep_originals": True, "large_size": 2560})
        for index in range(2):
            self.library.add_screenshot(entry_id, f"picture-{index}.png", picture((1000, 4000)))
        shots = self.library.state()["entries"][0]["screenshots"]
        old = {}
        for shot in shots:
            with self.library.db() as db:
                rows = [dict(row) for row in db.execute("SELECT * FROM screenshot_variants WHERE shot_id = ?", (shot["id"],))]
            old[shot["id"]] = [(row, (self.library.archive / row["relative_path"]).read_bytes()) for row in rows]
        self.library.save_settings({"large_size": 1080})
        write = Path.write_bytes
        failed_id = shots[failed_index]["id"]

        def partial_write(path, data):
            if path.suffix == ".webp" and path.name.startswith(failed_id):
                write(path, b"incomplete")
                raise OSError(28, "simulated full disk while writing a WebP")
            return write(path, data)

        with mock.patch.object(Path, "write_bytes", partial_write):
            result = rebuild(self.library)
        self.assertEqual((result["error"], result["rebuilt"], result["job"]["reason"]), ("file_access", failed_index, "error"))
        # The failed image keeps every old byte and DB field; earlier images stay fully committed.
        for index, shot in enumerate(shots):
            with self.library.db() as db:
                rows = [dict(row) for row in db.execute("SELECT * FROM screenshot_variants WHERE shot_id = ?", (shot["id"],))]
            if index >= failed_index:
                self.assertEqual(rows, [row for row, _ in old[shot["id"]]])
                for row, data in old[shot["id"]]:
                    self.assertEqual((self.library.archive / row["relative_path"]).read_bytes(), data)
            for row in rows:
                with Image.open(self.library.archive / row["relative_path"]) as image:
                    self.assertEqual(image.size, (row["width"], row["height"]))
            if index < failed_index:
                self.assertEqual(next(row["height"] for row in rows if row["name"] == "gr"), 1080)
            self.assertTrue(self.library.screenshot_path(shot["id"], "480").is_file())
        # Failed preparations leave no partial image files beside the referenced versions.
        with self.library.db() as db:
            referenced = {self.library.archive / row[0] for row in db.execute("SELECT relative_path FROM screenshot_variants")}
        self.assertEqual(set((self.library.archive / "images" / entry_id).iterdir()), referenced)

    def test_rebuild_failure_inside_first_image_preserves_the_old_versions(self):
        self.check_rebuild_write_failure(0)

    def test_rebuild_failure_in_second_image_keeps_the_first_committed(self):
        self.check_rebuild_write_failure(1)

    def test_rebuild_database_failure_preserves_old_files_and_cleans_preparations(self):
        entry_id = self.import_source()
        self.library.save_settings({"keep_originals": True, "large_size": 2560})
        self.library.add_screenshot(entry_id, "picture.png", picture((1000, 4000)))
        folder = self.library.archive / "images" / entry_id
        before = {path: path.read_bytes() for path in folder.iterdir()}
        shot = self.library.state()["entries"][0]["screenshots"][0]
        self.library.save_settings({"large_size": 1080})
        real_db = self.library.db

        @contextmanager
        def fail_commit():
            with real_db() as db:
                yield db
                if db.total_changes:
                    raise sqlite3.OperationalError("simulated failed transaction commit")

        self.library.rebuild.workers = 1
        with mock.patch.object(self.library, "db", fail_commit):
            self.library.start_rebuild()
            self.library.rebuild.threads[0].join(60)
        self.assertEqual((self.library.rebuild.snapshot()["error"], self.library.rebuild.snapshot()["rebuilt"]), ("operation_failed", 0))
        self.assertEqual({path: path.read_bytes() for path in folder.iterdir()}, before)
        self.assertEqual(self.library.state()["entries"][0]["screenshots"][0], shot)

    def check_rebuild_locked_old_file(self, cleanup):
        entry_id = self.import_source()
        self.library.save_settings({"keep_originals": True, "large_size": 1920})
        for index in range(3):
            self.library.add_screenshot(entry_id, f"picture-{index}.png", picture((2400, 1600)))
        first = self.library.state()["entries"][0]["screenshots"][0]
        old_file = self.library.screenshot_path(first["id"], "960")
        self.library.save_settings({"large_size": 1080})
        # A real Windows read handle prevents unlinking the old file, but not writing fresh versions.
        with old_file.open("rb"):
            result = rebuild(self.library)
            self.assertEqual(result["rebuilt"], 3)
            self.assertEqual(result["state"]["screenshots_to_rebuild"], 0)
            self.assertTrue(old_file.is_file())
            for shot in result["state"]["entries"][0]["screenshots"]:
                self.assertEqual(shot["variants"]["gr"]["width"], 1080)
                self.assertTrue(self.library.screenshot_path(shot["id"], "gr").is_file())
        if cleanup == "rebuild":
            self.assertEqual(rebuild(self.library)["rebuilt"], 0)
            self.assertFalse(old_file.exists())
            with self.library.db() as db:
                referenced = {self.library.archive / row[0] for row in db.execute("SELECT relative_path FROM screenshot_variants")}
            self.assertEqual(set((self.library.archive / "images" / entry_id).iterdir()), referenced)
        else:
            self.assertEqual(self.library.delete_entries([entry_id])["kept"], [])
            self.assertFalse((self.library.archive / "images" / entry_id).exists())

    @unittest.skipUnless(sys.platform == "win32", "real Windows file sharing lock")
    def test_locked_old_image_does_not_stop_rebuild_and_is_cleaned_on_retry(self):
        self.check_rebuild_locked_old_file("rebuild")

    @unittest.skipUnless(sys.platform == "win32", "real Windows file sharing lock")
    def test_deleting_an_entry_also_cleans_a_previously_locked_old_image(self):
        self.check_rebuild_locked_old_file("delete")

    @unittest.skipUnless(sys.platform == "win32", "junctions are a Windows feature")
    def test_image_cleanup_stays_inside_its_own_folders(self):
        entry_id = self.import_source()
        images = self.library.archive / "images"
        images.mkdir()
        outside = self.root / ("a" * 32)
        outside.mkdir()
        protected = outside / "keep.webp"
        protected.write_bytes(b"keep")
        # Even an absolute path with a valid-looking basename is not an entry ID.
        self.library.cleanup_image_files([str(outside), "../../" + outside.name])
        self.assertEqual(protected.read_bytes(), b"keep")
        junction = images / entry_id
        subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(outside)], check=True, capture_output=True)
        try:
            rebuild(self.library)
            self.library.delete_entries([entry_id])
            self.assertEqual(protected.read_bytes(), b"keep")
        finally:
            junction.rmdir()  # remove the link, never its target

    def test_image_cleanup_preserves_foreign_files_and_reports_them_separately(self):
        entry_id = self.import_source()
        self.library.add_screenshot(entry_id, "picture.png", PNG)
        folder = self.library.archive / "images" / entry_id
        foreign = folder / "keep.txt"
        foreign.write_bytes(b"not a WHFM image")
        stale = folder / (("a" * 32) + "-" + ("b" * 32) + "-gr.webp")
        stale.write_bytes(b"an unreferenced WHFM version")
        rebuild(self.library)
        self.assertEqual(foreign.read_bytes(), b"not a WHFM image")
        self.assertFalse(stale.exists())
        shot = self.library.state()["entries"][0]["screenshots"][0]
        self.assertTrue(self.library.screenshot_path(shot["id"]).is_file())
        stale.write_bytes(b"another old version")
        result = self.library.delete_entries([entry_id])
        self.assertEqual(foreign.read_bytes(), b"not a WHFM image")
        self.assertEqual(list(folder.iterdir()), [foreign])
        self.assertEqual(result["kept"], [])
        self.assertEqual(result["other_files"], [str(foreign)])

    def test_upload_refuses_a_different_library_even_for_the_same_film_id(self):
        movie = self.mcc / "Temporary/UserContent/Halo3/Movie/film.mov"
        movie.parent.mkdir(parents=True)
        movie.write_bytes(sample_film())
        original_archive = str(self.library.archive)
        ids = []
        for archive in (original_archive, str(self.root / "SecondArchive")):
            self.library.save_settings({"archive_root": archive})
            source = next(source for source in self.library.sources.values() if source["metadata"]["kind"] == "film")
            self.library.archive_sources([source["id"]])
            self.library.transfer.thread.join(5)
            self.assertFalse(self.library.transfer.snapshot()["error"])
            ids.append(next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film"))
        self.assertEqual(ids[0], ids[1])
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        route = f"http://127.0.0.1:{server.server_port}/api/screenshot/upload?entry_id={ids[0]}&archive={quote(original_archive)}"
        with self.assertRaises(HTTPError) as caught:
            with urlopen(Request(route, PNG, {"Content-Type": "application/octet-stream"})) as response:
                response.read()
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(json.loads(caught.exception.read())["error"], "upload_library_changed")
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM screenshots").fetchone()[0], 0)

    def test_temporary_as_default_target_badges_to_choose_and_never_looking_up(self):
        entry_id = self.import_source()
        self.source.unlink()  # Temporary is empty now
        state = self.library.save_settings({"profile": "temporary"})
        self.assertEqual((state["settings"]["profile"], state["installed_counts"]["map"]), ("temporary", 0))  # kept by the scan
        self.library.install(entry_id)  # no target given: the default, Temporary
        copies = list(self.temporary.glob("*.mvar"))
        self.assertEqual(len(copies), 1)
        self.assertRegex(copies[0].name, r"^asq00000000[0-9A-F]{8}\.mvar$")
        self.assertEqual(self.library.scan()["installed_counts"]["map"], 1)  # the counts follow the default target
        self.assertEqual(self.library.save_settings({"profile": "gone"})["settings"]["profile"], "test-profile")  # a vanished profile falls back
        state = self.library.save_settings({"hidden_badges": ["folder", "temporary"]})
        self.assertEqual(state["settings"]["hidden_badges"], ["temporary", "folder"])  # in a fixed order
        for values in ({"hidden_badges": ["nope"]}, {"hidden_badges": "folder"}, {"hidden_badges": [1]}, {"never_lookup": "yes"}):
            with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings(values)
        self.library.save_settings({"never_lookup": True})
        for everything in (False, True):  # nothing goes online, whichever button
            with self.assertRaisesRegex(LibraryError, "lookup_off"):
                self.library.start_creator_scan(everything)
        self.assertFalse(self.library.creator_scan.snapshot()["running"])

    def test_never_looking_up_stops_a_running_lookup_before_its_next_request(self):
        asked, first, release = [], threading.Event(), threading.Event()
        def query(xuid):
            asked.append(xuid)
            first.set()
            release.wait(5)  # the request is still out while the switch changes
            return "found", "Name"
        scan = self.library.creator_scan
        scan.query = query
        for index in range(1, 9):
            (self.maps / f"{index}.mvar").write_bytes(sample(f"Map {index}", xuid=0x0009000000000000 + index))
        self.library.scan()
        self.library.start_creator_scan(everything=True)
        self.assertTrue(first.wait(5))
        self.library.config["never_lookup"] = True  # the switch alone, without saving: asked before every request
        release.set()
        scan.thread.join(5)
        self.assertEqual((len(asked), scan.snapshot()["reason"]), (1, "cancelled"))
        # Saved while PlayerDB's pause runs: the lookup ends at once, not after the pause.
        self.library.config["never_lookup"] = False
        asked.clear()
        scan.query = lambda xuid: (asked.append(xuid), ("rate_limited", 100))[1]
        self.library.start_creator_scan(everything=True)
        deadline = time.monotonic() + 5
        while scan.snapshot()["phase"] != "pause" and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(scan.snapshot()["phase"], "pause")
        self.library.save_settings({"never_lookup": True})
        scan.thread.join(3)
        self.assertFalse(scan.thread.is_alive())
        self.assertEqual((len(asked), scan.snapshot()["reason"]), (1, "cancelled"))

    def test_detail_image_height_keeps_the_nearest_of_seven_choices(self):
        field = "detail_image_height"
        self.assertEqual(self.library.config[field], 300)
        for old, expected in ((200, 200), (230, 225), (250, 250), (260, 250), (280, 275), (300, 300)):  # a stored one stays
            folder = self.root / str(old)
            folder.mkdir()
            config = folder / "settings.json"
            config.write_text(json.dumps({field: old}), encoding="utf-8")
            reopened = Library(folder)
            try:
                self.assertIsNone(reopened.settings_problem)
                self.assertEqual(reopened.config[field], expected)
                reopened.save_settings({})
                self.assertEqual(json.loads(config.read_bytes())[field], expected)
            finally:
                reopened.close()
        for value in range(200, 351, 25):
            self.assertEqual(self.library.save_settings({field: value})["settings"][field], value)

    def test_settings_json_is_checked_when_it_is_loaded(self):
        state_dir = self.root / "state"
        config = json.loads((state_dir / "settings.json").read_text(encoding="utf-8"))
        config.update(hidden_badges=5, language="xx", detail="3", large_size=1234, style=["x"], never_lookup="yes",
                      tile_colors="uniform", future_key="kept")
        written = json.dumps(config).encode("utf-8")
        (state_dir / "settings.json").write_bytes(written)
        library = Library(state_dir)
        loaded = library.config  # invalid values fall back to their defaults, valid ones stay
        self.assertEqual({key: loaded[key] for key in ("hidden_badges", "language", "detail", "large_size", "style", "never_lookup")},
                         {"hidden_badges": [], "language": "en", "detail": 3, "large_size": 1920, "style": "green", "never_lookup": False})
        self.assertEqual((loaded["tile_colors"], loaded["mcc_root"], loaded["future_key"]), ("uniform", config["mcc_root"], "kept"))
        # The file is kept as it was before a save could overwrite it, and the page is told what fell back.
        problem = library.state()["settings_problem"]
        self.assertEqual(sorted(problem["fields"]), sorted(["hidden_badges", "language", "detail", "large_size", "style", "never_lookup"]))
        self.assertRegex(Path(problem["backup"]).name, r"^settings\.json\.broken-\d{8}-\d{6}$")
        self.assertEqual(Path(problem["backup"]).read_bytes(), written)
        Library(state_dir)  # opened again with the same file: no second copy
        self.assertEqual(len(list(state_dir.glob("settings.json.broken*"))), 1)
        self.assertIsNone(library.save_settings({})["settings_problem"])  # saved whole again; the copy stays
        self.assertEqual(Path(problem["backup"]).read_bytes(), written)
        for broken in ("{broken", "[1, 2]", "5"):
            (state_dir / "settings.json").write_text(broken, encoding="utf-8")
            reopened = Library(state_dir)
            self.assertEqual(reopened.config["language"], "en")  # a damaged file gives the defaults
            problem = reopened.state()["settings_problem"]
            self.assertEqual((problem["fields"], Path(problem["backup"]).read_text(encoding="utf-8")), (["file"], broken))
        self.assertEqual(len(list(state_dir.glob("settings.json.broken*"))), 4)  # one copy per content, none overwritten

    def test_the_sidebar_symbols_stay_as_chosen(self):
        # Verify the icon checksums and compare each inline SVG with its file, once per area
        # and theme, once per type under each area that has the type (playlists: library and Project Reclaimer).
        icons = Path(__file__).resolve().parent.parent / "web" / "icons"
        chosen = {"library-dark": "994998f539eb", "library-light": "7519e2583b1d", "map": "617e4ad9b047", "gametype": "15bc5b371af4",
                  "film": "37b782a21900", "mcc-dark": "42abc522201e", "mcc-light": "f3545be32431",
                  "reclaimer-dark": "914272e39926", "reclaimer-light": "fdb9b7e2d9f3", "playlist": "4f6e3ee2b6b1"}
        page = (icons.parent / "index.html").read_text(encoding="utf-8")
        for name, checksum in chosen.items():
            data = (icons / f"{name}.svg").read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest()[:12], checksum, name)
            element = data.decode("utf-8").rstrip("\r\n")
            self.assertNotIn(" id=", element)  # placed several times on one page
            self.assertEqual(page.count(element), 3 if name in ("map", "gametype", "film") else 2 if name == "playlist" else 1, name)
        self.assertEqual(sorted(path.stem for path in icons.glob("*.svg")), sorted(chosen))
        for sign in ("▦", "⌕"):  # the former area signs in the sidebar (the search field keeps its ⌕)
            self.assertNotIn(f'<span class="nav-icon">{sign}</span>', page)

    def test_a_phone_photo_with_an_appended_image_is_taken(self):
        entry_id = self.import_source()
        self.library.save_settings({"keep_originals": True})
        buffer = BytesIO()  # MPO: a JPEG with a second image appended, as phones with Ultra HDR write them
        Image.new("RGB", (40, 30), (200, 0, 0)).save(buffer, "MPO", save_all=True, append_images=[Image.new("RGB", (20, 15), (0, 200, 0))])
        mpo = buffer.getvalue()
        with Image.open(BytesIO(mpo)) as check:
            self.assertEqual((check.format, check.n_frames), ("MPO", 2))
        state = self.library.add_screenshot(entry_id, "phone.jpg", mpo)
        shot = state["entries"][0]["screenshots"][0]
        with self.library.db() as db:
            rows = {row["name"]: row for row in db.execute("SELECT * FROM screenshot_variants WHERE shot_id = ?", (shot["id"],))}
        self.assertTrue(rows["original"]["relative_path"].endswith("-original.jpg"))
        self.assertEqual((self.library.archive / rows["original"]["relative_path"]).read_bytes(), mpo)
        self.assertEqual((rows["gr"]["width"], rows["gr"]["height"]), (40, 30))  # the photo itself, not the appended image
        with Image.open(self.library.archive / rows["gr"]["relative_path"]) as large:
            red, green, _ = large.convert("RGB").getpixel((20, 15))
            self.assertGreater(red, 150)
            self.assertLess(green, 60)

    def test_a_screenshot_is_converted_without_holding_up_the_rest(self):
        entry_id = self.import_source()
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        opened = next(e["archived_at"] for e in self.library.state()["entries"] if e["id"] == entry_id)
        address = f"{url}/api/screenshot/upload?entry_id={entry_id}&archived_at={quote(opened)}&filename=shot.png&archive={quote(str(self.library.archive))}"
        started, release, results = threading.Event(), threading.Event(), []
        real = whfm_library.make_variants

        def held(*args, **kwargs):
            started.set()
            release.wait(10)
            return real(*args, **kwargs)

        def upload():
            try:
                with urlopen(Request(address, PNG, {"Content-Type": "application/octet-stream"})) as response:
                    results.append((response.status, json.loads(response.read())))
            except HTTPError as error:
                results.append((error.code, json.loads(error.read())))

        def images():
            return [path for path in (self.library.archive / "images").rglob("*") if path.is_file()]

        with mock.patch("whfm.library.make_variants", side_effect=held):
            # 1 while a screenshot is converted, the state still answers at once
            thread = threading.Thread(target=upload)
            thread.start()
            self.assertTrue(started.wait(5))
            begin = time.monotonic()
            with urlopen(url + "/api/state", timeout=5) as response:
                self.assertEqual(response.status, 200)
            self.assertLess(time.monotonic() - begin, 1)
            # Saving the settings with the same library folder (the page always sends it) does not wait either.
            begin = time.monotonic()
            same = Request(url + "/api/settings", json.dumps({"archive": str(self.library.archive), "archive_root": f'"{self.library.archive}"'}).encode(), {"Content-Type": "application/json"})
            with urlopen(same, timeout=5) as response:
                self.assertEqual(response.status, 200)
            self.assertLess(time.monotonic() - begin, 1)
            self.assertTrue(self.library.switches_archive(str(self.root / "Other library")))
            release.set()
            thread.join(10)
            self.assertEqual(results.pop()[0], 200)
            self.assertEqual(len(self.library.state()["entries"][0]["screenshots"]), 1)
            # 2 the entry is deleted meanwhile: refused, and no file stays behind
            started.clear(), release.clear()
            before = images()
            thread = threading.Thread(target=upload)
            thread.start()
            self.assertTrue(started.wait(5))
            with server.library_lock:
                self.library.delete_entries([entry_id])
            release.set()
            thread.join(10)
            status, answer = results.pop()
            self.assertEqual((status, answer["error"]), (400, "entry_missing"))
            self.assertEqual([path for path in images() if path not in before], [])
        # 3 storing fails half way: the files written for it are removed again
        entry_id = self.import_source()
        real_store = Library.store_variants

        def failing(library, *args, **kwargs):
            real_store(library, *args, **kwargs)
            raise OSError("disk full")

        opened = next(e["archived_at"] for e in self.library.state()["entries"] if e["id"] == entry_id)
        address = f"{url}/api/screenshot/upload?entry_id={entry_id}&archived_at={quote(opened)}&filename=shot.png&archive={quote(str(self.library.archive))}"
        with mock.patch.object(Library, "store_variants", failing):
            upload()
        self.assertEqual(results.pop()[1]["error"], "file_access")
        self.assertEqual([path for path in images() if entry_id in path.parts], [])
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM screenshots WHERE entry_id = ?", (entry_id,)).fetchone()[0], 0)

    def test_the_time_basis_is_one_of_three(self):
        self.assertEqual(self.library.config["time_basis"], "then")
        for value in ("mcc", "utc", "then"):
            self.assertEqual(self.library.save_settings({"time_basis": value})["settings"]["time_basis"], value)
        for value in ("local", "", 5, None):
            with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings({"time_basis": value})
        self.assertEqual(Library(self.root / "state").config["time_basis"], "then")

    def test_card_fields_are_chosen_per_type_and_checked(self):
        state = self.library.save_settings({"card_fields": {"film": {"c": "film_length", "a": "none"}, "map": {}}})
        self.assertEqual(state["settings"]["card_fields"], {"film": {"c": "film_length", "a": "none"}})  # an empty type is dropped
        for value in ({"gametype": {"a": "map"}}, {"gametype": {"c": "map_id"}}, {"film": {"b": "map_id"}}, {"map": {"d": "map"}},
                      {"map": {"a": "players"}}, {"poster": {"a": "map"}}, {"map": {"a": 5}}, {"map": ["a"]}, ["map"], "map"):
            with self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings({"card_fields": value})
        self.assertEqual(self.library.config["card_fields"], {"film": {"c": "film_length", "a": "none"}})  # refusals change nothing
        self.assertEqual(Library(self.root / "state").config["card_fields"], {"film": {"c": "film_length", "a": "none"}})
        state_dir = self.root / "state"
        config = json.loads((state_dir / "settings.json").read_text(encoding="utf-8"))
        config["card_fields"] = {"map": {"a": "nonsense"}}
        (state_dir / "settings.json").write_text(json.dumps(config), encoding="utf-8")
        loaded = Library(state_dir)  # a damaged choice falls back to the default card and is reported
        self.assertEqual(loaded.config["card_fields"], {})
        self.assertIn("card_fields", loaded.state()["settings_problem"]["fields"])

    def test_card_type_labels_are_boolean_per_type_and_checked_on_load(self):
        defaults = {"map": True, "gametype": True, "film": True}
        self.assertEqual(self.library.config.get("card_type_labels"), defaults)
        values = {"map": False, "gametype": True, "film": False}
        self.library.save_settings({"card_type_labels": values})
        self.assertEqual(Library(self.root / "state").config["card_type_labels"], values)
        before = self.library.config_file.read_bytes()
        for invalid in (None, [], True, "map", {"map": 0}, {"film": "false"}, {"film": None}, {"other": False}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(LibraryError, "invalid_extra"):
                self.library.save_settings({"card_type_labels": invalid})
            self.assertEqual(self.library.config_file.read_bytes(), before)
        config = json.loads(before)
        config["card_type_labels"] = {"map": "damaged"}
        damaged = json.dumps(config).encode()
        self.library.config_file.write_bytes(damaged)
        loaded = Library(self.root / "state")
        self.assertEqual(loaded.config["card_type_labels"], defaults)
        self.assertIn("card_type_labels", loaded.settings_problem["fields"])
        self.assertEqual(Path(loaded.settings_problem["backup"]).read_bytes(), damaged)

    def legacy_shot(self, entry_id, shot_id):
        folder = self.library.archive / "images" / entry_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{shot_id}.png").write_bytes(picture((2400, 1200)))
        (folder / f"{shot_id}-thumb.webp").write_bytes(picture((640, 320), "WEBP"))
        with self.library.db() as db:
            db.execute("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)", (shot_id, entry_id, f"images/{entry_id}/{shot_id}.png",
                       f"images/{entry_id}/{shot_id}-thumb.webp", f"{shot_id}.png", "2026-09-01T00:00:00+00:00"))
        return folder

    def test_migrating_screenshots_from_0_2_keeps_ids_and_moves_old_files(self):
        entry_id = self.import_source()
        folder = self.legacy_shot(entry_id, "old")
        self.assertEqual(self.library.screenshot_path("old", "480"), folder / "old-thumb.webp")
        self.assertEqual(self.library.screenshot_path("old", "gr"), folder / "old.png")
        report = self.library.migrate_images()
        self.assertEqual((report["converted"], report["failed"]), (1, []))
        shot = self.library.state()["entries"][0]["screenshots"][0]
        self.assertEqual((shot["id"], shot["filename"]), ("old", "old.png"))
        self.assertEqual(shot["variants"]["gr"], {"width": 1920, "height": 960})
        self.assertTrue(is_webp(self.library.screenshot_path("old", "gr").read_bytes()))
        legacy = self.library.archive / "legacy-images" / "images" / entry_id
        self.assertEqual(sorted(path.name for path in legacy.iterdir()), ["old-thumb.webp", "old.png"])
        self.assertFalse((folder / "old.png").exists())
        self.assertEqual(self.library.migrate_images()["already"], 1)

    def test_migration_leaves_existing_backups_and_variant_files_intact(self):
        entry = self.import_source()
        folder = self.legacy_shot(entry, "old")
        legacy = self.library.archive / "legacy-images" / "images" / entry
        legacy.mkdir(parents=True)
        old = (folder / "old.png").read_bytes()
        for blocked in (legacy / "old.png", folder / "old-960.webp"):
            with self.subTest(path=blocked):
                blocked.write_bytes(b"another picture")
                report = self.library.migrate_images()
                self.assertEqual(report, {"converted":0, "already":0, "failed":[str(blocked)]})
                self.assertEqual(blocked.read_bytes(), b"another picture")
                self.assertEqual((folder / "old.png").read_bytes(), old)
                self.assertFalse((folder / "old-gr.webp").exists())
                blocked.unlink()
        self.assertEqual(self.library.migrate_images()["converted"], 1)
        self.assertEqual((legacy / "old.png").read_bytes(), old)

    def test_interrupted_migration_can_be_retried_without_replacing_files(self):
        entry = self.import_source()
        folder = self.legacy_shot(entry, "old")
        before = {p.name:p.read_bytes() for p in folder.iterdir()}
        legacy = self.library.archive / "legacy-images" / "images" / entry
        # Both backup copies have completed when writing the first new WebP fails.
        with mock.patch("os.fsync", side_effect=[None, None, OSError("disk full")]):
            self.assertEqual(self.library.migrate_images()["converted"], 0)
        self.assertEqual({p.name:p.read_bytes() for p in folder.iterdir()}, before)
        self.assertEqual(list(legacy.iterdir()), [])
        self.assertEqual(self.library.screenshot_path("old", "gr"), folder / "old.png")
        self.assertEqual(self.library.migrate_images()["converted"], 1)

    def test_migration_conflict_survives_rebuild_and_entry_deletion(self):
        entry = self.import_source()
        shot = "c" * 32
        folder = self.legacy_shot(entry, shot)
        with self.library.db() as db:
            db.execute("INSERT INTO screenshot_variants VALUES (?, '480', ?, 640, 320)",
                       (shot, f"images/{entry}/{shot}-thumb.webp"))
        conflict = folder / f"{shot}-960.webp"
        data = picture((960, 540), "WEBP")
        conflict.write_bytes(data)
        self.assertEqual(self.library.migrate_images()["failed"], [str(conflict)])
        self.library.save_settings({"keep_originals":True, "large_size":1920})
        self.library.add_screenshot(entry, "other.png", picture((2400, 1200)))
        self.library.save_settings({"large_size":1080})
        self.assertEqual(rebuild(self.library)["rebuilt"], 1)
        self.assertEqual(conflict.read_bytes(), data)
        self.assertIn(str(conflict), self.library.delete_entries([entry])["kept"])
        self.assertEqual(conflict.read_bytes(), data)

    @unittest.skipUnless(sys.platform == "win32", "case-insensitive paths and sharing locks")
    def test_uppercase_legacy_conflict_stays_until_the_migration_reuses_its_free_path(self):
        entry = self.import_source()
        shot = "C" * 32
        folder = self.legacy_shot(entry, shot)
        path = folder / f"{shot.lower()}-960.webp"
        other = picture((960, 570), "WEBP")
        path.write_bytes(other)
        self.assertEqual(len(self.library.migrate_images()["failed"]), 1)
        rebuild(self.library)
        self.assertEqual(path.read_bytes(), other)
        path.rename(self.root / "other.webp")
        self.assertEqual(self.library.migrate_images()["converted"], 1)
        self.assertNotEqual(path.read_bytes(), other)
        with path.open("rb"):
            self.library.delete_entries([entry])
        self.library.cleanup_image_files()
        self.assertFalse(path.exists())
        self.assertEqual((self.root / "other.webp").read_bytes(), other)

    @unittest.skipUnless(sys.platform == "win32", "Windows sharing locks")
    def test_cleanup_reports_locked_legacy_backup_and_continues(self):
        entry = self.import_source()
        self.legacy_shot(entry, "old")
        self.assertEqual(self.library.migrate_images()["converted"], 1)
        relative = f"images/{entry}/old-thumb.webp"
        path = self.library.archive / "legacy-images" / relative
        with path.open("rb"):
            report = self.library.cleanup_legacy_images()
        self.assertEqual(report, {"deleted":1, "kept":[(relative, "file_access")]})
        self.assertEqual(self.library.cleanup_legacy_images()["deleted"], 1)

    def test_cleanup_requires_all_three_decodable_variants_and_reports_legacy_backups(self):
        entry = self.import_source()
        self.legacy_shot(entry, "old")
        self.assertEqual(self.library.migrate_images()["converted"], 1)
        backups = self.library.archive / "legacy-images" / "images" / entry
        original = {p:p.read_bytes() for p in backups.iterdir()}
        full = self.library.screenshot_path("old", "gr")
        image = full.read_bytes()
        full.write_bytes(image[:32])
        self.assertEqual(self.library.cleanup_legacy_images()["deleted"], 0)
        full.write_bytes(image)
        with self.library.db() as db:
            db.execute("DELETE FROM screenshot_variants WHERE shot_id='old' AND name != '480'")
        self.assertEqual(self.library.cleanup_legacy_images()["deleted"], 0)
        self.assertEqual({p:p.read_bytes() for p in backups.iterdir()}, original)
        report = self.library.delete_entries([entry])
        self.assertTrue(set(map(str, original)).issubset(report["other_files"]))

    @unittest.skipUnless(sys.platform == "win32", "real Windows file sharing lock")
    def test_migration_reports_a_locked_original_in_place(self):
        entry = self.import_source()
        source = self.legacy_shot(entry, "old") / "old.png"
        with source.open("rb"):
            result = self.library.migrate_images()
        self.assertEqual(result["converted"], 1)
        self.assertEqual(result["retained"], [str(source)])
        saved = self.library.archive / "legacy-images" / "images" / entry / source.name
        self.assertEqual(saved.read_bytes(), source.read_bytes())

    def test_zip_repair_cannot_authorize_deletion_of_high_resolution_backups(self):
        from whfm import sharing
        from whfm.importing import Import
        entry = self.import_source()
        lib = self.library
        # With small pictures only those come back. At full size the large view does, but the card file is still another one.
        for large, width, back in ((False, 424, (127, 480)), (True, 400, (400, 1600))):
            with self.subTest(large=large):
                shot = f"portrait-{width}"
                folder = self.legacy_shot(entry, shot)
                (folder / f"{shot}.png").write_bytes(picture((width, 1600)))
                self.assertEqual(lib.migrate_images()["converted"], 1)
                originals = lib.archive / "legacy-images" / "images" / entry
                before = {p:p.read_bytes() for p in originals.iterdir()}
                with closing(sharing.prepare(lib, selection=[entry], options={**sharing.OPTIONS, "large": large})) as package:
                    package.file.seek(0)
                    payload = package.file.read()
                lib.screenshot_path(shot, "gr").unlink()
                with closing(Import(lib, str(lib.archive), payload)) as plan:
                    plan.apply()
                with Image.open(lib.screenshot_path(shot, "gr")) as image:
                    self.assertEqual(image.size, back)
                self.assertEqual(lib.cleanup_legacy_images()["deleted"], 0)
                self.assertEqual({p:p.read_bytes() for p in originals.iterdir()}, before)

    def test_cleanup_deletes_only_recorded_unchanged_files_with_a_complete_replacement(self):
        entry_id = self.import_source()
        for shot_id in ("clean", "changed", "incomplete"):
            self.legacy_shot(entry_id, shot_id)
        self.library.migrate_images()
        legacy = self.library.archive / "legacy-images" / "images" / entry_id
        (legacy / "changed.png").write_bytes(b"edited after the move")
        self.library.screenshot_path("incomplete", "480").unlink()
        (legacy / "foreign.png").write_bytes(b"not moved by WHFM")
        report = self.library.cleanup_legacy_images()
        self.assertEqual(report["deleted"], 3)
        self.assertEqual(sorted(report["kept"]), [(f"images/{entry_id}/changed.png", "changed_since_move"),
                                                  (f"images/{entry_id}/foreign.png", "not_moved_by_whfm"),
                                                  (f"images/{entry_id}/incomplete-thumb.webp", "replacement_incomplete"),
                                                  (f"images/{entry_id}/incomplete.png", "replacement_incomplete")])
        self.assertEqual(sorted(path.name for path in legacy.iterdir()),
                         ["changed.png", "foreign.png", "incomplete-thumb.webp", "incomplete.png"])
        for entry in self.library.state()["entries"]:
            for shot in entry["screenshots"]:
                if shot["id"] != "incomplete":
                    self.assertTrue(is_webp(self.library.screenshot_path(shot["id"], "gr").read_bytes()))

    def test_profile_names_come_from_local_caches_and_keep_the_id(self):
        profile = "0009000000000a01"
        (self.mcc / "LocalFiles" / profile / "Halo3" / "Map").mkdir(parents=True)
        cache = self.root / "AsyncCache.db"
        with sqlite3.connect(cache) as db:
            db.execute("CREATE TABLE AsyncCache(scope TEXT, scopeVersion INTEGER, key TEXT, value TEXT)")
            db.execute("INSERT INTO AsyncCache VALUES ('user_profile', 1, ?, ?)", (str(int(profile, 16)), json.dumps(
                {"xuid": str(int(profile, 16)), "realName": "not read", "gamertag": {"legacyGamertag": "Old", "uniqueGamertag": "Cached"}})))
        db.close()
        report = self.mcc / "Temporary" / "mpcarnagereport1_1_0_0.xml"
        report.write_text('<MultiplayerCarnageReport><Players><Player mXboxUserId="0x0009000000000B02" mGamertagText="FromReport"/>'
                          '</Players></MultiplayerCarnageReport>', encoding="utf-8")
        (self.mcc / "LocalFiles" / "0009000000000b02").mkdir()
        self.library.local_names = LocalNames(cache_path=cache)
        state = self.library.save_settings({"profile": "test-profile"})
        self.assertEqual(state["profile_names"], {profile: "Cached", "0009000000000b02": "FromReport"})
        self.assertEqual(state["settings"]["profile"], "test-profile")
        report.write_text("<broken", encoding="utf-8")
        self.assertEqual(self.library.scan()["profile_names"], {profile: "Cached"})
        self.assertEqual(LocalNames(cache_path=self.root / "missing.db").lookup(self.mcc, [profile, "test-profile"]), {})

    A, B, C = "0009000000000a01", "0009000000000b02", "0009000000000c03"

    def creator_library(self, query, local=None, maps=None):
        """Maps by three creators (A made two). C can be known from a local Xbox app cache.

        The lookup gets a fake clock: a wait advances it instead of sleeping; self.waits records
        each wait and self.pause_views what the status showed at that moment.
        """
        self.source.unlink()
        self.unrelated.unlink()
        for name, xuid in maps or (("By A", self.A), ("Also by A", self.A), ("By B", self.B), ("By C", self.C)):
            (self.temporary / f"{name}.mvar").write_bytes(sample(name, xuid=int(xuid, 16)))
        cache = self.root / "creators-cache.db"
        with sqlite3.connect(cache) as db:
            db.execute("CREATE TABLE AsyncCache(scope TEXT, scopeVersion INTEGER, key TEXT, value TEXT)")
            for xuid, name in (local or {}).items():
                decimal = str(int(xuid, 16))
                db.execute("INSERT INTO AsyncCache VALUES ('user_profile', 1, ?, ?)",
                           (decimal, json.dumps({"xuid": decimal, "gamertag": {"legacyGamertag": name}})))
        db.close()
        self.library.local_names = LocalNames(cache_path=cache)
        self.now, self.waits, self.pause_views, self.cancel_in_wait = [0.0], [], [], False
        def wait(seconds):
            view = self.library.creator_scan.snapshot()
            self.pause_views.append((view["phase"], view["wait_seconds"]))
            self.waits.append(seconds)
            self.now[0] += seconds
            return self.cancel_in_wait
        self.library.creator_scan = CreatorScan(query=query, clock=lambda: self.now[0], wait=wait)
        state = self.library.scan()
        self.library.archive_sources([source["id"] for source in state["sources"]])

    def lookup(self, everything=False):
        self.library.start_creator_scan(everything)
        if self.library.creator_scan.thread:
            self.library.creator_scan.thread.join(10)
        return self.library.state()

    def recording(self, answers):
        calls = []
        def query(xuid):
            calls.append(xuid)
            answer = answers[xuid]
            return answer.pop(0) if isinstance(answer, list) else answer
        return query, calls

    def test_scoped_creator_lookup_cannot_use_an_old_library_after_a_failed_switch(self):
        lib = self.library
        query, calls = self.recording({self.A: ("found", "Old"), self.B: ("found", "New")})
        self.creator_library(query, maps=(("Old", self.A),))
        other = self.root / "Other-MCC"
        folder = other / "Temporary/UserContent/Halo3/Map"
        folder.mkdir(parents=True)
        (folder / "New.mvar").write_bytes(sample("New", xuid=int(self.B, 16)))
        with mock.patch.object(lib, "read_folders", side_effect=sqlite3.OperationalError("locked")):
            state = lib.save_settings({"archive_root": str(self.root / "Other"), "mcc_root": str(other)})
        self.assertTrue(state["scan_failed"])
        for everything in (False, True):
            with self.assertRaisesRegex(LibraryError, "scan_incomplete"):
                lib.start_creator_scan(everything)
        self.assertEqual((lib.creator_ids, lib.creator_counts, calls), (set(), {}, []))
        self.assertFalse(lib.scan()["scan_failed"])
        self.assertEqual(self.lookup()["creator_names"][self.B]["name"], "New")
        self.assertEqual(calls, [self.B])
        self.assertNotIn(self.A, lib.state()["creator_names"])

    def test_scoped_creator_lookup_drops_removed_sources_even_on_early_scan_failure(self):
        lib = self.library
        query, calls = self.recording({self.A: ("found", "Old"), self.B: ("found", "New")})
        self.creator_library(query, maps=(("Old", self.A), ("New", self.B)))
        old = next(e for e in lib.state()["entries"] if e["metadata"]["xuid"] == self.A)
        source = next(s for s in lib.sources.values() if s["metadata"]["xuid"] == self.A)
        for action in (lambda: lib.delete_mcc_files([source["id"]]), lambda: lib.delete_entries([old["id"]])):
            with mock.patch.object(lib, "read_folders", side_effect=sqlite3.OperationalError("locked")):
                self.assertIsNone(action()["state"])
            for everything in (False, True):
                with self.assertRaisesRegex(LibraryError, "scan_incomplete"):
                    lib.start_creator_scan(everything)
        self.assertEqual((lib.creator_ids, lib.creator_counts, calls), ({self.B}, {self.B: 1}, []))
        lib.scan()
        lib.creator_ids.add(self.A)  # a stale in-memory count cannot authorize a query
        self.lookup()
        self.assertEqual(calls, [self.B])

    def test_scoped_creator_lookup_stops_after_a_failed_mcc_switch_with_the_same_catalog(self):
        lib = self.library
        query, calls = self.recording({self.A: ("found", "Old"), self.B: ("found", "New")})
        self.creator_library(query, maps=(("Old", self.A),))
        with mock.patch.object(lib, "read_folders", side_effect=OSError("busy")):
            lib.save_settings({"mcc_root": str(self.root / "Other-MCC")})
        self.assertFalse(lib.creator_ids)
        with self.assertRaisesRegex(LibraryError, "scan_incomplete"):
            lib.start_creator_scan(True)
        self.assertEqual(calls, [])

    def test_creator_names_are_asked_once_per_xuid_and_keep_known_names(self):
        answers = {}
        query, calls = self.recording(answers)
        self.creator_library(query, local={self.C: "LocalC"})
        state = self.library.state()
        self.assertEqual(calls, [])  # refreshing and opening never go online
        self.assertEqual(state["creator_names"], {self.C: {"name": "LocalC", "status": "found", "source": "xbox_app"}})
        answers.update({self.A: [("found", "Alpha")], self.B: [("error", "network"), ("error", "network"), ("not_found", "")]})
        state = self.lookup()
        self.assertEqual(calls, [self.A, self.B, self.B])  # A once for two maps; B failed, one retry after 5 s
        self.assertEqual(self.waits, [5])
        self.assertEqual(state["creator_names"][self.A], {"name": "Alpha", "status": "found", "source": "playerdb"})
        self.assertEqual(state["creator_names"][self.B]["status"], "error")
        self.assertEqual({key: state["creator_scan"][key] for key in ("running", "done", "total", "found", "error", "open", "reason")},
                         {"running": False, "done": 2, "total": 2, "found": 1, "error": 1, "open": 0, "reason": "finished"})
        state = self.lookup()
        self.assertEqual(state["creator_names"][self.B]["status"], "not_found")
        self.assertEqual(calls, [self.A, self.B, self.B, self.B])  # only the failed one again
        self.assertEqual(self.lookup()["creator_scan"]["total"], 0)  # confirmed not-found waits for a full lookup
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["xuid"] == self.A)
        self.library.edit_entry(entry["id"], {"display_name": "", "creator": "My attribution"})
        answers.update({self.A: [("error", "http_503"), ("error", "http_503")], self.B: [("found", "Bravo")], self.C: [("found", "Charlie")]})
        state = self.lookup(everything=True)
        self.assertEqual(calls[4:], [self.A, self.A, self.B, self.C])
        self.assertEqual(state["creator_names"][self.A], {"name": "Alpha", "status": "error", "source": "playerdb"})
        self.assertEqual(state["creator_names"][self.B]["name"], "Bravo")
        self.assertEqual(state["creator_names"][self.C], {"name": "Charlie", "status": "found", "source": "playerdb"})
        self.assertEqual(next(e for e in state["entries"] if e["id"] == entry["id"])["creator"], "My attribution")
        self.assertEqual(self.library.scan()["creator_names"][self.C]["name"], "Charlie")  # local name does not replace it
        asked = len(calls)
        self.assertEqual(self.lookup()["creator_scan"]["total"], 0)  # A failed but has a known name: not asked again
        self.assertEqual(len(calls), asked)

    def test_rate_limit_is_waited_out_and_the_same_xuid_asked_again(self):
        query, calls = self.recording({self.A: [("rate_limited", 13), ("found", "Alpha")],
                                       self.B: [("rate_limited", None), ("found", "Bravo")], self.C: ("found", "Charlie")})
        self.creator_library(query)
        state = self.lookup()
        self.assertEqual(calls, [self.A, self.A, self.B, self.B, self.C])
        self.assertEqual(self.waits, [14, 31])  # Retry-After + 1 s, 30 + 1 s without it; an answer resets the doubling
        self.assertEqual(self.pause_views, [("pause", 14), ("pause", 31)])  # the countdown shown while waiting
        self.assertEqual({key: state["creator_scan"][key] for key in ("found", "pauses", "reason", "open")},
                         {"found": 3, "pauses": 2, "reason": "finished", "open": 0})

    def test_repeated_rate_limits_double_the_pause_and_stop_after_three(self):
        query, calls = self.recording({self.A: ("rate_limited", 13), self.B: ("found", "B"), self.C: ("found", "C")})
        self.creator_library(query)
        state = self.lookup()
        self.assertEqual(self.waits, [14, 28, 56])
        self.assertEqual(calls, [self.A] * 4)
        self.assertEqual({key: state["creator_scan"][key] for key in ("reason", "done", "open")},
                         {"reason": "stopped_pauses", "done": 0, "open": 3})
        self.assertEqual(state["creator_names"], {})  # nothing stored for the unanswered IDs
        self.assertEqual(state["creator_scan"]["wait_seconds"], 14)  # the 4th 429's pause still holds for the next click
        self.library.creator_scan.query, self.waits[:] = (lambda xuid: ("rate_limited", 50)), []
        state = self.lookup()
        self.assertEqual(self.waits, [14, 51, 102, 120])  # first the rest of that pause; doubled up to 120 s, never below Retry-After
        self.assertEqual((state["creator_scan"]["reason"], state["creator_scan"]["wait_seconds"]), ("stopped_pauses", 51))

    def test_a_long_pause_is_cut_at_the_ten_minute_limit(self):
        calls = []
        self.creator_library(lambda xuid: (calls.append(xuid), ("rate_limited", 3600))[1])
        state = self.lookup()
        self.assertEqual((calls, self.waits), ([self.A], [600]))  # waited only until the limit
        self.assertEqual({key: state["creator_scan"][key] for key in ("reason", "wait_seconds")},
                         {"reason": "stopped_time", "wait_seconds": 3001})  # PlayerDB's full pause is kept
        state = self.lookup()
        self.assertEqual((calls, self.waits), ([self.A], [600, 600]))  # a new start waits within its own limit, asks nothing
        self.assertEqual(state["creator_scan"]["reason"], "stopped_time")

    def test_lookup_stops_after_ten_minutes(self):
        def query(xuid):
            self.now[0] += 250
            return "found", "Name"
        self.creator_library(query)
        with self.library.db() as db:
            for stored in ("0009000000000d04", "0009000000000e05"):
                db.execute("INSERT INTO creator_names (xuid, status) VALUES (?, 'open')", (stored,))
        state = self.lookup(everything=True)
        self.assertEqual({key: state["creator_scan"][key] for key in ("reason", "done", "open")},
                         {"reason": "stopped_time", "done": 3, "open": 2})

    def test_cancel_during_a_request_keeps_its_answer_and_cancel_during_a_pause_stops_at_once(self):
        calls = []
        def query(xuid):
            calls.append(xuid)
            self.library.creator_scan.cancel()
            return "found", "Alpha"
        self.creator_library(query)
        state = self.lookup()
        self.assertEqual(calls, [self.A])
        self.assertEqual(state["creator_names"][self.A]["name"], "Alpha")  # saved right away
        self.assertEqual({key: state["creator_scan"][key] for key in ("reason", "done", "open")}, {"reason": "cancelled", "done": 1, "open": 2})
        self.library.creator_scan.query = lambda xuid: (calls.append(xuid), ("rate_limited", 13))[1]
        self.cancel_in_wait = True
        state = self.lookup()
        self.assertEqual((calls, self.waits), ([self.A, self.B], [14]))
        self.assertEqual({key: state["creator_scan"][key] for key in ("reason", "done")}, {"reason": "cancelled", "done": 0})

    def test_order_by_map_count_and_start_within_a_remaining_pause(self):
        busy, single, double = "0009000000000f0f", "0009000000000011", "0009000000000022"
        query, calls = self.recording({busy: ("found", "Busy"), single: ("found", "Single"), double: ("found", "Double")})
        maps = (("F1", busy), ("F2", busy), ("F3", busy), ("S1", single), ("D1", double), ("D2", double))
        self.creator_library(query, maps=maps)
        self.library.creator_scan.resume_at = self.now[0] + 20  # PlayerDB's pause from an earlier run is not over
        state = self.lookup()
        self.assertEqual(calls, [busy, double, single])  # most maps first
        self.assertEqual(self.waits, [20])  # not refused: the rest of the pause is waited out first
        self.assertEqual(self.pause_views, [("pause", 20)])
        self.assertEqual(state["creator_scan"]["reason"], "finished")

    def test_creator_lookup_runs_once_and_writes_to_the_library_it_started_in(self):
        gate = threading.Event()
        def query(xuid):
            gate.wait(10)
            return "found", "Name " + xuid[-2:]
        self.creator_library(query)
        first = self.library.archive / "catalog.sqlite3"
        self.library.start_creator_scan()
        with self.assertRaisesRegex(LibraryError, "creator_scan_running"):
            self.library.start_creator_scan(everything=True)
        self.library.save_settings({"archive_root": str(self.root / "Other library")})
        gate.set()
        self.library.creator_scan.thread.join(10)
        self.assertEqual(self.library.state()["creator_names"], {})
        with sqlite3.connect(first) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM creator_names WHERE status = 'found'").fetchone()[0], 3)
        db.close()

    def test_full_lookup_also_asks_stored_creators_no_longer_found(self):
        calls, stored = [], "0009000000000d04"
        def query(xuid):
            calls.append(xuid)
            return "found", "Name " + xuid[-2:]
        self.creator_library(query)
        with self.library.db() as db:
            db.execute("INSERT INTO creator_names (xuid, gamertag, source, status) VALUES (?, 'Old', 'playerdb', 'error')", (stored,))
        self.lookup()
        self.assertEqual(calls, [self.A, self.B, self.C])  # the normal lookup stays with the current maps
        calls.clear()
        state = self.lookup(everything=True)
        self.assertEqual(calls, [self.A, self.B, self.C, stored])  # stored creators without maps come last
        self.assertEqual(state["creator_names"][stored]["name"], "Name 04")

    def test_creator_lookup_counts_game_types_and_nothing_goes_online_at_start(self):
        types = self.temporary.parent / "GameType"
        types.mkdir()
        for name, xuid in (("B type 1", self.B), ("B type 2", self.B), ("C type", self.C)):
            (types / f"{name}.bin").write_bytes(sample_gametype(name, xuid=int(xuid, 16)))
        query, calls = self.recording({self.A: ("found", "Alpha"), self.B: ("found", "Bravo"), self.C: ("found", "Charlie")})
        self.creator_library(query, maps=(("A1", self.A), ("A2", self.A), ("B1", self.B)))
        self.assertEqual(calls, [])
        self.assertEqual(self.library.creator_counts, {self.A: 2, self.B: 3, self.C: 1})
        state = self.lookup()
        self.assertEqual(calls, [self.B, self.A, self.C])  # counted over map variants and game types together
        self.assertEqual({entry["metadata"]["name"]: entry["metadata"]["kind"] for entry in state["entries"]}["C type"], "gametype")
        self.assertEqual(state["creator_names"][self.C]["name"], "Charlie")
        with mock.patch("whfm.creators.urlopen", side_effect=AssertionError("online at start")) as online:
            library = Library(self.root / "state")
            server = Server(("127.0.0.1", 0), library)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for route in ("/", "/api/state"):
                    with urlopen(f"http://127.0.0.1:{server.server_port}{route}") as response:
                        response.read()
                with urlopen(Request(f"http://127.0.0.1:{server.server_port}/api/scan", json.dumps({"archive": str(library.archive)}).encode(), {"Content-Type": "application/json"})) as response:
                    self.assertEqual(json.loads(response.read())["installed_counts"], {"map": 0, "gametype": 0, "film": 0})
            finally:
                server.shutdown()
                server.server_close()
        online.assert_not_called()

    def test_refresh_keeps_an_online_name_after_a_failed_or_not_found_full_lookup(self):
        answers = []
        self.creator_library(lambda xuid: answers.pop(0) if xuid == self.C else ("found", "Other"), local={self.C: "LocalC"})
        answers.append(("found", "OnlineC"))
        self.lookup(everything=True)
        for added, status in (([("error", "http_503")] * 2, "error"), ([("not_found", "")], "not_found")):
            answers.extend(added)
            self.assertEqual(self.lookup(everything=True)["creator_names"][self.C], {"name": "OnlineC", "status": status, "source": "playerdb"})
            self.assertEqual(self.library.scan()["creator_names"][self.C], {"name": "OnlineC", "status": status, "source": "playerdb"})

    def test_game_types_are_archived_installed_counted_and_removed_like_maps(self):
        types_temp = self.temporary.parent / "GameType"
        types_local = self.maps.parent / "GameType"
        types_temp.mkdir()
        types_local.mkdir()
        (types_temp / "slayer.bin").write_bytes(sample_gametype("Team Slayer", mode=2))
        (types_temp / "infection-temp.bin").write_bytes(sample_gametype("Infection", mode=10) + FSM + bytes(562))
        (types_local / "infection.bin").write_bytes(sample_gametype("Infection", mode=10) + FSM)
        (types_temp / "other.bin").write_bytes(sample_gametype("Other creator", mode=3, xuid=0x0009000000000777))
        state = self.library.scan()
        kinds = {source["filename"]: (source["metadata"]["kind"], source["metadata"]["mode"]) for source in state["sources"]}
        self.assertEqual(kinds["slayer.bin"], ("gametype", 2))
        self.assertEqual(kinds["temporary.mvar"], ("map", None))
        infection = [source["metadata"]["digest"] for source in state["sources"] if source["filename"].startswith("infection")]
        self.assertEqual(len(set(infection)), 1)  # neither _fsm nor the zero rest behind it counts
        self.assertEqual(state["installed_counts"], {"map": 1, "gametype": 1, "film": 0})
        self.assertEqual(state["installed_count"], 1)
        self.assertIn("0009000000000777", self.library.creator_ids)  # game type creators join the same lookup
        self.assertEqual(self.library.creator_counts["00090123456789ab"], 4)  # two maps and two game types
        slayer = next(source for source in state["sources"] if source["filename"] == "slayer.bin")
        entry_id = self.library.archive_sources([slayer["id"]])["entry_ids"][0]
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        self.assertEqual((entry["metadata"]["kind"], entry["metadata"]["mode"]), ("gametype", 2))
        self.assertTrue(entry["originals"][0]["relative_path"].endswith(".bin"))
        self.assertEqual((self.library.archive / entry["originals"][0]["relative_path"]).read_bytes(), sample_gametype("Team Slayer", mode=2))
        state = self.library.install(entry_id)
        installed = [path for path in types_local.glob("*.bin") if path.name != "infection.bin"]
        self.assertEqual(len(installed), 1)
        self.assertRegex(installed[0].name, r"^[0-9a-f-]{36}\.bin$")
        self.assertEqual(installed[0].read_bytes(), sample_gametype("Team Slayer", mode=2))
        self.assertEqual(state["installed_counts"], {"map": 1, "gametype": 2, "film": 0})
        self.assertEqual(list(self.maps.glob("*.bin")), [])  # nothing lands in the map folder
        state = self.delete_from_mcc(installed[0])["state"]
        self.assertFalse(installed[0].exists())
        self.assertTrue((types_local / "infection.bin").exists())
        self.assertEqual(state["installed_counts"], {"map": 1, "gametype": 1, "film": 0})

    def test_the_suite_cannot_reach_the_network_or_real_user_data(self):
        from whfm import creators, library, names
        self.assertEqual(creators.PLAYERDB_URL, "http://127.0.0.1:9/")
        with self.assertRaises(NetworkBlocked):
            creators.urlopen("https://playerdb.co/api/player/xbox/1")
        self.assertEqual(creators.query_playerdb(self.A)[0], "error")  # the real client meets the block
        guard = GUARD["root"]
        self.assertEqual((library.default_mcc_root(), library.default_state_dir(), names.xbox_app_cache()),
                         (guard / "no-real-MCC", guard / "no-real-state", guard / "no-real-xbox-cache.db"))
        self.assertEqual(Library(self.root / "fresh").config["mcc_root"], str(guard / "no-real-MCC"))
        self.assertEqual(library.default_reclaimer_root(), guard / "no-real-Reclaimer")  # never the player's Reclaimer folder
        self.assertEqual(Library(self.root / "fresh-2").config["reclaimer_root"], str(guard / "no-real-Reclaimer"))
        from whfm import library as library_module
        self.assertIs(library_module.move_to_trash, fake_trash)  # nothing reaches the real recycle bin
        from whfm import wintrash
        self.assertIs(wintrash.bin_settings, normal_bin)  # nor depends on how this machine's bin is set
        self.assertEqual(Path(self.library.config["mcc_root"]).resolve(), self.mcc.resolve())
        self.assertTrue(self.library.archive.is_relative_to(self.root.resolve()))

    def test_films_are_hashed_once_archived_in_the_background_and_copied_back(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        big = sample_film("Big Team '26", players=("Alpha",), data=bytes(range(256)) * 12000)  # about 3 MB, several chunks
        small = sample_film("$GT_INFECT", xuid=0x0009000000000F11, data=b"short film")
        (movies / "asq_big.mov").write_bytes(big)
        (movies / "asq_small.mov").write_bytes(small)
        hashed = []
        with mock.patch("whfm.library.digest_file", side_effect=lambda path: hashed.append(path.name) or digest_file(path)):
            state = self.library.scan()
            films = {source["filename"]: source["metadata"] for source in state["sources"] if source["metadata"]["kind"] == "film"}
            self.assertEqual({name: metadata["digest"] for name, metadata in films.items()},
                             {"asq_big.mov": hashlib.sha256(big).hexdigest(), "asq_small.mov": hashlib.sha256(small).hexdigest()})
            self.assertEqual(films["asq_big.mov"]["size"], len(big))
            self.assertEqual(state["installed_counts"]["film"], 2)
            self.library.scan()
            self.assertEqual(sorted(hashed), ["asq_big.mov", "asq_small.mov"])  # unchanged films come from the cache
            os.utime(movies / "asq_small.mov", ns=(10**18, 10**18))
            self.library.scan()
            self.assertEqual(sorted(hashed), ["asq_big.mov", "asq_small.mov", "asq_small.mov"])
        self.assertEqual(self.library.creator_counts["0009000000000f11"], 1)  # film creators join the lookup
        state = self.library.scan()
        result = self.library.archive_sources([source["id"] for source in state["sources"] if source["metadata"]["kind"] == "film"])
        self.assertEqual(result["entry_ids"], [])  # films are copied in the background
        self.library.transfer.thread.join(10)
        status = self.library.transfer.snapshot()
        self.assertEqual({key: status[key] for key in ("running", "action", "error", "files_done", "files_total", "bytes_done", "bytes_total")},
                         {"running": False, "action": "archive", "error": "", "files_done": 2, "files_total": 2,
                          "bytes_done": len(big) + len(small), "bytes_total": len(big) + len(small)})
        entries = {entry["metadata"]["name"]: entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film"}
        original = entries["Big Team '26"]["originals"][0]
        self.assertEqual(((self.library.archive / original["relative_path"]).read_bytes(), original["filename"]), (big, "asq_big.mov"))
        self.assertEqual(list(self.library.archive.rglob("*.part")), [])
        big_entry = entries["Big Team '26"]["id"]
        (movies / "asq_big.mov").unlink()  # MCC dropped the film
        self.library.install(big_entry)
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        self.assertEqual((movies / "asq_big.mov").read_bytes(), big)  # back under its original name
        self.assertEqual(sorted(path.name for path in movies.iterdir()), ["asq_big.mov", "asq_small.mov"])
        state = self.library.scan()
        self.assertEqual(state["installed_counts"]["film"], 2)
        installed = next(entry for entry in state["entries"] if entry["id"] == big_entry)["installations"]
        self.assertEqual([(item["path"], item["profile"]) for item in installed], [(str(movies / "asq_big.mov"), "")])
        running = self.library.transfer.thread
        self.library.install(big_entry)  # MCC has it: nothing is copied
        self.assertIs(self.library.transfer.thread, running)
        self.delete_from_mcc(movies / "asq_big.mov")
        self.assertFalse((movies / "asq_big.mov").exists())
        (movies / "asq_big.mov").write_bytes(small + b"other")  # a different film under the same name
        with self.assertRaisesRegex(LibraryError, "target_exists"):
            self.library.install(big_entry)
        self.assertEqual((movies / "asq_big.mov").read_bytes(), small + b"other")

    def test_a_full_disk_leaves_no_half_file(self):
        entry_id = self.import_source()
        archived = self.library.state()["entries"][0]["originals"][0]
        original = Path(archived["path"])
        before = sorted(self.maps.iterdir())
        with full_disk(".mvar"), self.assertRaises(OSError):
            self.library.install(entry_id)
        self.assertEqual(sorted(self.maps.iterdir()), before)
        self.library.install(entry_id)
        self.assertEqual(len(list(self.maps.iterdir())), len(before) + 1)
        # A missing original is written again, and a failure does not stand in the way of the next attempt.
        source_id = next(source["id"] for source in self.library.scan()["sources"] if source["path"] == str(self.source))
        original.unlink()
        with full_disk("0.whfm-part"), self.assertRaisesRegex(LibraryError, "share_space") as error:
            self.library.archive_sources([source_id])
        self.assertEqual(error.exception.values, {"path": str(original)})
        self.assertEqual(list(original.parent.iterdir()), [])
        self.assertFalse(list(self.library.archive.glob(".whfm-import-*")))
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertFalse(self.library.scan()["entries"][0]["originals"][0]["present"])
        self.library.archive_sources([source_id])
        self.assertEqual(original.read_bytes(), self.original)

    def test_a_damaged_original_counts_as_missing_and_is_replaced(self):
        entry_id = self.import_source()
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        # A readable variant with a changed trailer is now protected. Exercise unrecognizable damage of equal length.
        original.write_bytes(self.original[:-1] + b"\1")
        requested = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(self.source))
        with self.assertRaisesRegex(LibraryError, "import_occupied"):
            self.library.archive_sources([requested])
        self.assertEqual(original.read_bytes(), self.original[:-1] + b"\1")
        for broken in (b"twelve bytes", b"?" + self.original[1:]):
            original.write_bytes(broken)
            state = self.library.scan()
            self.assertEqual([item["present"] for item in state["entries"][0]["originals"]], [False])  # so the page offers archiving
            with self.assertRaisesRegex(LibraryError, "archive_changed") as caught:
                self.library.install(entry_id)
            self.assertEqual(caught.exception.values["path"], str(original))
            source_id = next(source["id"] for source in state["sources"] if source["path"] == str(self.source))
            state = self.library.archive_sources([source_id])["state"]
            self.assertEqual((original.read_bytes(), [item["present"] for item in state["entries"][0]["originals"]]), (self.original, [True]))
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        (movies / "asq_film.mov").write_bytes(sample_film(data=b"whole"))
        for _ in range(2):
            source = next(source for source in self.library.scan()["sources"] if source["metadata"]["kind"] == "film")
            self.library.archive_sources([source["id"]])
            self.library.transfer.thread.join(10)
            self.assertEqual(self.library.transfer.snapshot()["error"], "")
            film = next(entry for entry in self.library.scan()["entries"] if entry["metadata"]["kind"] == "film")
            path = Path(film["originals"][0]["path"])
            self.assertEqual((path.read_bytes(), film["originals"][0]["present"]), (sample_film(data=b"whole"), True))
            path.write_bytes(b"broken")

    def test_the_whole_original_is_installed_when_another_one_is_damaged(self):
        entry_id = self.import_source()
        first = self.library.state()["entries"][0]["originals"][0]
        Path(first["path"]).write_bytes(b"damaged")
        self.source.write_bytes(download(self.original, 7))  # the same variant with MCC's download block
        source_id = next(source["id"] for source in self.library.scan()["sources"] if source["path"] == str(self.source))
        self.library.archive_sources([source_id])
        self.source.unlink()
        self.assertEqual(len(self.library.scan()["entries"][0]["originals"]), 2)
        installed = lambda: [path for path in self.maps.iterdir() if path != self.unrelated]
        self.library.install(entry_id)
        self.assertEqual([path.read_bytes() for path in installed()], [download(self.original, 7)])
        installed()[0].unlink()
        self.library.install_batch([entry_id], "test-profile")
        self.library.transfer.thread.join(10)
        self.assertEqual([(result["status"], result["reason"]) for result in self.library.transfer.snapshot()["results"]], [("installed", "")])
        installed()[0].unlink()
        label = self.library.label_entries([entry_id], [], [], "List", as_list=True)["labels"][0]["id"]
        self.assertEqual(self.library.plan_list(label, "test-profile")["problems"], [])

    def test_a_screenshot_whose_file_is_in_use_goes_from_the_library_and_leaves_no_broken_one(self):
        entry_id = self.import_source()
        for name in ("one.png", "two.png"):
            self.library.add_screenshot(entry_id, name, picture((1200, 700)))
        shot = self.library.state()["entries"][0]["screenshots"][0]
        folder = self.library.archive / "images" / entry_id
        others = {path.name for path in folder.iterdir() if not path.name.startswith(shot["id"])}
        unlink, held = Path.unlink, []

        def in_use(path, *args, **kwargs):
            if path.name.startswith(shot["id"]) and (held or len(list(folder.glob(f"{shot['id']}-*"))) == 2):
                held.append(path)
                raise PermissionError(13, "in use")
            return unlink(path, *args, **kwargs)
        with mock.patch.object(Path, "unlink", in_use):
            state = self.library.remove_screenshot(entry_id, shot["id"])
        self.assertTrue(held)
        self.assertNotIn(shot["id"], [item["id"] for item in state["entries"][0]["screenshots"]])
        with self.library.db() as db:
            self.assertEqual([db.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (shot["id"],)).fetchone()[0]
                              for table, column in (("screenshots", "id"), ("screenshot_variants", "shot_id"))], [0, 0])
        self.library.cleanup_image_files()  # the next time nobody uses it
        self.assertEqual({path.name for path in folder.iterdir()}, others)

    def test_a_library_left_while_films_are_copied_stays_locked_until_they_are(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        (movies / "asq_film.mov").write_bytes(sample_film(data=b"x" * 5000))
        held, gate = {}, threading.Event()

        def hold(folder):
            stream = held[Path(folder).name] = BytesIO()
            return stream
        with mock.patch("whfm.library.hold", hold), mock.patch("whfm.library.copy_file", side_effect=lambda *args: gate.wait(10) and copy_file(*args)):
            library = Library(self.root / "other-state")
            library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "First")})
            library.archive_sources([source["id"] for source in library.sources.values() if source["metadata"]["kind"] == "film"])
            library.save_settings({"archive_root": str(self.root / "Second")})
            first = held["First"]
            self.assertEqual((first.closed, held["Second"].closed), (False, False))
            library.save_settings({"archive_root": str(self.root / "First")})  # back again: it is still the own one
            self.assertIs(held["First"], first)
            self.assertTrue(held["Second"].closed)
            library.save_settings({"archive_root": str(self.root / "Second")})
            gate.set()
            library.transfer.thread.join(10)
            self.assertEqual((library.transfer.snapshot()["error"], first.closed, held["Second"].closed), ("", True, False))
            # A lookup of names goes on in the library it started in, too.
            asked, answer = threading.Event(), threading.Event()
            library.creator_scan.query = lambda xuid: asked.set() or answer.wait(10) and ("not_found", None)
            library.creator_ids = {"0009000000000777"}
            library.start_creator_scan()
            self.assertTrue(asked.wait(10))
            library.save_settings({"archive_root": str(self.root / "Third")})
            self.assertFalse(held["Second"].closed)
            answer.set()
            library.creator_scan.thread.join(10)
            self.assertTrue(held["Second"].closed)
            library.close()
            self.assertTrue(held["Third"].closed)

    def test_a_film_that_changed_since_the_scan_is_not_archived_and_one_copy_runs_at_a_time(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        film = sample_film(data=b"x" * 5000)
        path = movies / "asq_test.mov"
        path.write_bytes(film)
        source = next(item for item in self.library.scan()["sources"] if item["metadata"]["kind"] == "film")
        path.write_bytes(film[:-1] + b"y")  # same size, other bytes
        before = self.library.state()["transfer"]["id"]
        result = self.library.archive_sources([source["id"]])
        self.library.transfer.thread.join(10)
        status = self.library.transfer.snapshot()
        # The answer names the copy it started, so the page can report that copy's error even when it ended first.
        self.assertEqual((result["state"]["transfer"]["id"], status["error"]), (status["id"], "source_changed"))
        self.assertNotIn(status["id"], ("", before))
        self.assertEqual([entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film"], [])
        self.assertEqual(list((self.library.archive / "files").glob("*")), [])  # no file and no empty entry folder left
        os.utime(path, ns=(10**18, 10**18))
        gate = threading.Event()
        with mock.patch("whfm.library.copy_file", side_effect=lambda *args: gate.wait(10) and copy_file(*args)):
            source = next(item for item in self.library.scan()["sources"] if item["metadata"]["kind"] == "film")
            self.library.archive_sources([source["id"]])
            with self.assertRaisesRegex(LibraryError, "transfer_running"):
                self.library.archive_sources([source["id"]])
            gate.set()
            self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        self.assertEqual(len([entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film"]), 1)

    def test_an_interrupted_film_archive_is_continued_in_the_same_folder(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        film = sample_film(data=b"f" * 4000)
        (movies / "asq_film.mov").write_bytes(film)
        raw = hashlib.sha256(film).hexdigest()
        folder = self.library.archive / "files" / raw[:32]
        folder.mkdir(parents=True)
        (folder / (raw + ".mov.part")).write_bytes(film[:32])  # WHFM was stopped while copying
        source = next(item for item in self.library.scan()["sources"] if item["metadata"]["kind"] == "film")
        self.library.archive_sources([source["id"]])
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        self.assertEqual(sorted(item.name for item in folder.iterdir()), [raw + ".mov"])
        self.assertEqual((folder / (raw + ".mov")).read_bytes(), film)
        entry = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film")
        self.assertEqual(entry["id"], raw[:32])
        with self.library.db() as db:  # the copy is complete but its entry was never written
            for table in ("sources", "originals", "entries"):
                db.execute(f"DELETE FROM {table} WHERE {'id' if table == 'entries' else 'entry_id'} = ?", (raw[:32],))
        copies = []
        with mock.patch("whfm.library.copy_file", side_effect=lambda *args: copies.append(args) or copy_file(*args)):
            self.library.archive_sources([source["id"]])
            self.library.transfer.thread.join(10)
        self.assertEqual((copies, self.library.transfer.snapshot()["error"]), ([], ""))  # checked and taken over, not copied again
        self.assertEqual([entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film"], [raw[:32]])

    def test_leftover_film_copies_are_reported_only_while_no_copy_runs(self):
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        (movies / "asq_film.mov").write_bytes(sample_film())
        for name in ("keep.part", "keep.whfm-part.txt"):
            (movies / name).write_bytes(b"not ours")
        source = next(item for item in self.library.scan()["sources"] if item["metadata"]["kind"] == "film")
        gate = threading.Event()
        with mock.patch("whfm.library.copy_file", side_effect=lambda *args: gate.wait(10) and copy_file(*args)):
            self.library.archive_sources([source["id"]])
            (movies / "asq_old.mov.whfm-part").write_bytes(b"cut off")
            with minutes_later(11):
                busy = self.library.scan()
            self.assertFalse(any(w["code"] == "unverified_part" for w in busy["warnings"]))
            self.assertTrue((movies / "asq_old.mov.whfm-part").exists())
            gate.set()
            self.library.transfer.thread.join(10)
        with minutes_later(11):
            warnings = self.library.scan()["warnings"]
        self.assertEqual([w["path"] for w in warnings if w["code"] == "unverified_part"], [str(movies / "asq_old.mov.whfm-part")])
        self.assertEqual(sorted(item.name for item in movies.iterdir()),
                         ["asq_film.mov", "asq_old.mov.whfm-part", "keep.part", "keep.whfm-part.txt"])

    def test_playerdb_answers_are_classified_strictly(self):
        xuid = "0009000000000abc"
        self.assertTrue(playerdb_url(xuid).endswith("/2533274790398652"))
        found = json.dumps({"code": "player.found", "success": True,
                            "data": {"player": {"id": "2533274790398652", "username": "Some Player"}}})
        self.assertEqual(playerdb_result(200, found, xuid), ("found", "Some Player"))
        self.assertEqual(playerdb_result(200, found.replace("2533274790398652", "1"), xuid), ("error", "id_mismatch"))
        self.assertEqual(playerdb_result(400, json.dumps({"code": "xbox.not_found", "success": False}), xuid), ("not_found", ""))
        for status, body in ((404, "{}"), (500, json.dumps({"code": "xbox.not_found"})), (502, "<html>"), (200, json.dumps({"success": False}))):
            self.assertEqual(playerdb_result(status, body, xuid)[0], "error")
        self.assertEqual((retry_after("30"), retry_after(None), retry_after("soon")), (30, None, None))



class ReclaimerTest(unittest.TestCase):
    def test_strict_reclaimer_film_conflict_names_the_right_target(self):
        lib = self.library
        lib.archive_sources([self.ids()["saved.film"]])
        lib.transfer.thread.join(10)
        key, = lib.transfer.snapshot()["entry_ids"]
        movie = self.films / "saved.film"
        movie.write_bytes(sample_film("Other"))
        with self.assertRaisesRegex(LibraryError, "target_exists") as refused:
            lib.install(key, "reclaimer")
        self.assertEqual(refused.exception.values["destination"], "Project Reclaimer")
        lib.install_batch([key], "reclaimer")
        lib.transfer.thread.join(10)
        result, = lib.transfer.snapshot()["results"]
        self.assertEqual(result["reason"], "target_exists")
        self.assertEqual(result["values"]["destination"], "Project Reclaimer")
        self.assertEqual(result["destination"], "reclaimer")
        self.assertEqual(movie.read_bytes(), sample_film("Other"))
        movie.unlink()
        Path(lib.state()["entries"][0]["originals"][0]["path"]).unlink()
        lib.install_batch([key], "reclaimer")
        lib.transfer.thread.join(10)
        result, = lib.transfer.snapshot()["results"]
        self.assertEqual((result["reason"], result["destination"]), ("archive_missing", "reclaimer"))

    def test_hotfix_reclaimer_counts_and_sources_survive_catalog_write_failure(self):
        lib = self.library
        key, = lib.archive_sources([self.ids()["castle.json"]])["entry_ids"]
        (self.maps / "castle.json").unlink()
        initial = lib.scan()["reclaimer"]["counts"]["map"]
        record = lib.record_source

        def busy(db, entry_id, source):
            if source["source_kind"] == "reclaimer" and entry_id == key:
                raise sqlite3.OperationalError("locked")
            record(db, entry_id, source)

        with mock.patch.object(lib, "record_source", busy):
            lib.install_batch([key], "reclaimer")
            lib.transfer.thread.join(10)
        state = lib.state()
        self.assertEqual(lib.transfer.snapshot()["results"][0]["status"], "installed")
        self.assertEqual(state["warnings"][0]["path"], str(lib.archive / "catalog.sqlite3"))
        self.assertEqual(state["reclaimer"]["counts"]["map"], initial + 1)
        self.assertTrue(any(s["metadata"]["name"] == "Castle" and s["source_kind"] == "reclaimer" for s in state["sources"]))

    def test_a_film_both_places_have_goes_back_to_each_of_them(self):
        film, movies = sample_film("Saved film", data=b"saved"), self.mcc / "Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True)
        (movies / "asq_saved.mov").write_bytes(film)
        in_reclaimer, in_mcc = self.films / "saved.film", movies / "asq_saved.mov"
        sources = [source["id"] for source in self.library.scan()["sources"] if source["path"] in (str(in_reclaimer), str(in_mcc))]
        self.library.archive_sources(sources)
        self.library.transfer.thread.join(10)
        entry = next(entry for entry in self.library.scan()["entries"] if entry["metadata"]["kind"] == "film")
        self.assertEqual((entry["places"], len(entry["originals"])), (["mcc", "reclaimer"], 1))
        self.assertEqual(len(list((self.library.archive / "files" / entry["id"]).iterdir())), 1)  # one copy serves both

        restores = []

        def back(target=None):
            expected = "reclaimer" if target == "reclaimer" or (target is None and in_mcc.exists()) else "mcc"
            status = self.library.install(entry["id"], target)["transfer"]
            self.assertEqual(status["destination"], expected)
            restores.append((status["id"], expected))
            self.library.transfer.thread.join(10)
            self.assertEqual(self.library.transfer.snapshot()["error"], "")
        mcc_id = next(source["id"] for source in self.library.scan()["sources"] if source["path"] == str(in_mcc))
        self.assertEqual(self.library.delete_archived_files([mcc_id])["moved"], [mcc_id])
        back()  # where it is missing
        self.assertEqual((in_mcc.read_bytes(), in_reclaimer.read_bytes()), (film, film))
        for path, target in ((in_mcc, "temporary"), (in_reclaimer, "reclaimer")):
            in_mcc.unlink()
            in_reclaimer.unlink()
            back(target)
            self.assertEqual([item for item in (in_mcc, in_reclaimer) if item.exists()], [path])
            back()
            self.assertEqual((in_mcc.read_bytes(), in_reclaimer.read_bytes()), (film, film))
        for job, expected in restores:
            self.assertEqual(self.library.transfer.snapshot(job)["destination"], expected)
        for target, path, other in (("test-profile", in_mcc, in_reclaimer), ("reclaimer", in_reclaimer, in_mcc)):  # a selection, too
            in_mcc.unlink()
            in_reclaimer.unlink()
            self.library.install_batch([entry["id"]], target)
            self.library.transfer.thread.join(10)
            self.assertEqual((self.library.transfer.snapshot()["results"][0]["status"], path.read_bytes(), other.exists()), ("installed", film, False))
            other.write_bytes(film)
        shared = self.library.archive_sources([self.ids()["shared.mvar"]])["entry_ids"][0]
        self.library.install_batch([shared], "reclaimer")  # MCC's own files are not copied there
        self.library.transfer.thread.join(10)
        self.assertEqual([(item["status"], item["reason"]) for item in self.library.transfer.snapshot()["results"]], [("rejected", "mcc_only")])
        only = next(source["id"] for source in self.library.scan()["sources"] if source["filename"] == "auto.film")
        self.library.archive_sources([only])
        self.library.transfer.thread.join(10)
        auto = next(entry for entry in self.library.scan()["entries"] if entry["metadata"]["name"] == "Auto film")
        self.assertEqual(auto["places"], ["reclaimer"])
        with self.assertRaisesRegex(LibraryError, "reclaimer_only"):
            self.library.install(auto["id"], "temporary")

    def test_a_full_disk_leaves_no_half_file_in_reclaimer(self):
        source_id = self.ids()["castle.json"]
        entry_id = self.library.archive_sources([source_id])["entry_ids"][0]
        (self.maps / "castle.json").unlink()
        before = sorted(path.name for path in self.maps.iterdir())
        with full_disk(".json"), self.assertRaises(OSError):
            self.library.install(entry_id, "reclaimer")
        self.assertEqual(sorted(path.name for path in self.maps.iterdir()), before)
        self.library.install(entry_id, "reclaimer")
        self.assertEqual(len(list(self.maps.iterdir())), len(before) + 1)

    PASSWORD = "secret-host-password"
    PRIVATE = ("profile.json", "stats-key.json")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-reclaimer-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc = self.root / "MCC"
        self.profile = self.mcc / "LocalFiles" / "test-profile" / "Halo3" / "Map"
        self.profile.mkdir(parents=True)
        self.reclaimer = self.root / "Project Reclaimer"
        self.maps, self.modes, self.films = (self.reclaimer / name for name in ("Maps", "Game Modes", "Films"))
        for folder in (self.maps / "Shared", self.modes / "Project Reclaimer", self.films / "Recent"):
            folder.mkdir(parents=True)
        self.castle = reclaimer_map("Castle", placed=2, password=self.PASSWORD)
        (self.maps / "castle.json").write_bytes(self.castle)
        (self.maps / "Shared" / "blocks.json").write_bytes(reclaimer_map("Blocks", map_id=730, placed=0, empty=2, blocks=True))
        (self.maps / "mcc-copy.mvar").write_bytes(sample("Shared map", map_id=300))
        (self.profile / "shared.mvar").write_bytes(sample("Shared map", map_id=300))
        (self.modes / "rounds.json").write_bytes(reclaimer_gametype("Rounds", mode="Gun Game", password=self.PASSWORD))
        (self.modes / "Project Reclaimer" / "growth.json").write_bytes(reclaimer_gametype("Growth"))  # Reclaimer's own
        (self.films / "saved.film").write_bytes(sample_film("Saved film", data=b"saved"))
        (self.films / "Recent" / "auto.film").write_bytes(sample_film("Auto film", data=b"auto"))
        for folder in (self.reclaimer, self.maps):
            for name in self.PRIVATE:
                (folder / name).write_bytes(b'{"private_key": "never read"}')
        self.library = Library(self.root / "state")
        self.library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Archive"),
                                    "reclaimer_root": str(self.reclaimer)})

    def ids(self):
        return {source["filename"]: source["id"] for source in self.library.scan()["sources"]}

    def entry(self, **match):
        return next(entry for entry in self.library.state()["entries"]
                    if all(entry["metadata"].get(key) == value for key, value in match.items()))

    def test_inventory_denied_reclaimer_folder_prevents_new_copy_even_if_locked_at_publish(self):
        lib = self.library
        key, = lib.archive_sources([self.ids()["castle.json"]])["entry_ids"]
        listing, sync, written = os.scandir, os.fsync, []

        def denied(folder="."):
            if Path(folder) == self.maps and written:
                raise PermissionError(13, "locked", str(folder))
            return listing(folder)

        def after(fd):
            sync(fd)
            written.append(True)

        written.append(True)
        with mock.patch("os.scandir", denied):
            state = lib.scan()
            self.assertTrue(state["scan_failed"])
            self.assertIsNone(state["reclaimer"]["counts"]["map"])
            self.assertIn(str(self.maps), [w["path"] for w in state["warnings"]])
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                lib.install(key, "reclaimer")
            self.assertEqual(error.exception.values["path"], str(self.maps))
        path = self.maps / "castle.json"
        self.assertEqual(path.read_bytes(), self.castle)
        path.unlink()
        before = set(self.maps.iterdir())
        written.clear()
        with mock.patch("os.scandir", denied), mock.patch("os.fsync", after):
            with self.assertRaisesRegex(LibraryError, "file_access"):
                lib.install(key, "reclaimer")
        self.assertEqual(set(self.maps.iterdir()), before)

    def test_inventory_denied_reclaimer_root_keeps_mcc_and_reports_unknown_counts(self):
        stat = Path.stat

        def denied(path, *args, **kwargs):
            if path == self.reclaimer:
                raise PermissionError("locked")
            return stat(path, *args, **kwargs)

        with mock.patch.object(Path, "stat", denied):
            state = self.library.scan()
        self.assertTrue(state["scan_failed"])
        self.assertEqual({s["filename"] for s in state["sources"]}, {"shared.mvar"})
        self.assertEqual(state["reclaimer"]["counts"], dict.fromkeys(reclaimer_module.FOLDERS))
        self.assertIn(str(self.reclaimer), [w["path"] for w in state["warnings"]])

    def test_reclaimer_files_are_read_and_the_private_ones_never_opened(self):
        opened = []
        real_read, real_open, real_builtin = Path.read_bytes, Path.open, builtins.open

        def spy_read(file, *args, **kwargs):
            opened.append(Path(file).name)
            return real_read(file, *args, **kwargs)

        def spy_open(file, *args, **kwargs):
            opened.append(Path(file).name)
            return real_open(file, *args, **kwargs)

        def spy_builtin(file, *args, **kwargs):
            if isinstance(file, (str, os.PathLike)):
                opened.append(Path(file).name)
            return real_builtin(file, *args, **kwargs)

        with mock.patch.object(Path, "read_bytes", spy_read), mock.patch.object(Path, "open", spy_open), \
                mock.patch("builtins.open", spy_builtin):
            state = self.library.scan()
            self.library.archive_sources([source["id"] for source in state["sources"] if source["source_kind"] == "reclaimer"])
            self.library.transfer.thread.join(5)
            state = self.library.state()
        self.assertTrue(opened)
        self.assertFalse(set(self.PRIVATE) & set(opened), opened)
        sources = [source for source in state["sources"] if source["source_kind"] == "reclaimer"]
        self.assertEqual(sorted(source["filename"] for source in sources),
                         ["auto.film", "blocks.json", "castle.json", "mcc-copy.mvar", "rounds.json", "saved.film"])
        self.assertEqual(state["reclaimer"], {"root": self.library.config["reclaimer_root"], "present": True,
                                              "counts": {"map": 3, "gametype": 1, "film": 2, "playlist": 0}})
        castle = next(source["metadata"] for source in sources if source["filename"] == "castle.json")
        self.assertEqual({key: castle.get(key) for key in ("format", "kind", "name", "map_id", "creator_name", "description",
                                                           "placed_objects", "xuid", "metadata_status")},
                         {"format": "reclaimer", "kind": "map", "name": "Castle", "map_id": 320, "creator_name": "Player",
                          "description": "Base map text", "placed_objects": 2, "xuid": None, "metadata_status": "read"})
        self.assertEqual(castle["variant_date"], "2026-10-22T14:40:45+00:00")
        self.assertEqual(castle["digest"], hashlib.sha256(self.castle).hexdigest())
        blocks = next(source["metadata"] for source in sources if source["filename"] == "blocks.json")
        self.assertEqual((blocks["placed_objects"], blocks["reclaimer_blocks"]), (0, True))
        rounds = next(source["metadata"] for source in sources if source["filename"] == "rounds.json")
        self.assertEqual((rounds["kind"], rounds["mode"], rounds["creator_name"]), ("gametype", 12, "Player"))
        # The host password stays in the archived file (unchanged), never in the state or the database.
        self.assertNotIn(self.PASSWORD, json.dumps(state))
        with closing(sqlite3.connect(self.root / "Archive" / "catalog.sqlite3")) as db:
            self.assertNotIn(self.PASSWORD, "\n".join(db.iterdump()))
        entry = self.entry(name="Castle")
        self.assertEqual([(original["place"], Path(original["path"]).suffix) for original in entry["originals"]], [("reclaimer", ".json")])
        self.assertEqual(Path(entry["originals"][0]["path"]).read_bytes(), self.castle)

    def test_placed_objects_are_counted_by_their_bits_and_links_are_not_followed(self):
        # Bit 0x80 varies on its own (objects of the map have 0x89 and 0x09): a placed object without it still counts.
        data = reclaimer_map("Bits", base=4, placed=2, flags=(0x09, 0x03))
        self.assertEqual(parse_reclaimer(data, "map")["placed_objects"], 2)
        if sys.platform == "win32":
            import _winapi
            (self.reclaimer / "settings.json").write_bytes(b"{}")
            _winapi.CreateJunction(str(self.reclaimer), str(self.maps / "loop"))
            found = [path for path, kind in reclaimer_module.files(self.reclaimer)]
            self.assertFalse([path for path in found if "loop" in path.parts], found)
            self.assertNotIn("settings.json", [path.name for path in found])

    def test_reclaimer_modes_and_unreadable_json(self):
        for mode, expected in (("Forge", 5), ("King of the Hill", 4), ("ctf", 1), ("Gun Game", 12)):
            self.assertEqual(parse_reclaimer(reclaimer_gametype(mode=mode), "gametype")["mode"], expected, mode)
        custom = parse_reclaimer(reclaimer_gametype(mode="Zone Control"), "gametype")
        self.assertEqual((custom.get("mode"), custom["mode_text"]), (None, "Zone Control"))
        broken = parse_reclaimer(b"{not json", "map")
        self.assertEqual((broken["metadata_status"], broken["placeholder"]), ("unknown", False))

    def test_reclaimer_entries_go_back_only_to_reclaimer_and_mcc_ones_to_mcc(self):
        ids = self.ids()
        self.library.archive_sources([ids["castle.json"], ids["mcc-copy.mvar"], ids["saved.film"]])
        self.library.transfer.thread.join(5)
        castle, shared, film = self.entry(name="Castle"), self.entry(name="Shared map"), self.entry(kind="film")
        with self.assertRaises(LibraryError) as refused:
            self.library.install(castle["id"], "test-profile")
        self.assertEqual(refused.exception.code, "reclaimer_only")
        decoys = {self.maps / name for name in self.PRIVATE}
        before = set(self.maps.glob("*.json")) - decoys
        self.library.install(castle["id"], "reclaimer")  # Reclaimer has it already: nothing is copied
        self.assertEqual(set(self.maps.glob("*.json")) - decoys, before)
        (self.maps / "castle.json").unlink()
        self.library.install(castle["id"], "reclaimer")
        added = set(self.maps.glob("*.json")) - decoys - before
        self.assertEqual(len(added), 1)
        copy = added.pop()
        self.assertRegex(copy.stem, r"^[0-9a-f-]{36}$")
        self.assertEqual(copy.read_bytes(), self.castle)
        # The same .mvar in MCC and in Reclaimer's Maps: one entry with both sources, installable into MCC.
        self.assertEqual(sorted(source["source_kind"] for source in self.library.scan()["sources"]
                                if source["metadata"]["digest"] == shared["digest"]), ["local", "reclaimer"])
        self.assertEqual([original["place"] for original in shared["originals"]], ["mcc"])
        (self.profile / "shared.mvar").unlink()
        self.library.install(shared["id"], "test-profile")
        self.assertEqual(len(list(self.profile.glob("*.mvar"))), 1)
        (self.maps / "mcc-copy.mvar").unlink()
        with self.assertRaises(LibraryError) as refused:
            self.library.install(shared["id"], "reclaimer")  # MCC to Reclaimer is not a way in this version
        self.assertEqual(refused.exception.code, "mcc_only")
        # A Reclaimer film goes back into Films, never into Films/Recent.
        (self.films / "saved.film").unlink()
        self.library.install(film["id"])
        self.library.transfer.thread.join(5)
        self.assertEqual((self.films / "saved.film").read_bytes(), sample_film("Saved film", data=b"saved"))
        self.assertEqual(sorted(path.name for path in (self.films / "Recent").iterdir()), ["auto.film"])
        # A batch with an MCC target: the Reclaimer entry still goes into Reclaimer's Maps.
        copy.unlink()
        self.library.install_batch([castle["id"], shared["id"]], "test-profile")
        self.library.transfer.thread.join(5)
        again = set(self.maps.glob("*.json")) - decoys - before
        self.assertEqual([path.read_bytes() for path in again], [self.castle])
        self.assertEqual(len(list(self.profile.glob("*.mvar"))), 1)  # already there

    def test_without_a_reclaimer_folder_nothing_is_offered(self):
        ids = self.ids()
        self.library.archive_sources([ids["castle.json"]])
        self.library.save_settings({"reclaimer_root": str(self.root / "no Reclaimer here")})
        state = self.library.state()
        self.assertEqual(state["reclaimer"]["present"], False)
        self.assertEqual(state["reclaimer"]["counts"], {"map": 0, "gametype": 0, "film": 0, "playlist": 0})
        self.assertFalse([source for source in state["sources"] if source["source_kind"] == "reclaimer"])
        with self.assertRaises(LibraryError) as refused:
            self.library.install(self.entry(name="Castle")["id"], "reclaimer")
        self.assertEqual(refused.exception.code, "reclaimer_missing")

    def test_reclaimer_files_are_deleted_into_the_recycle_bin_never_the_private_ones(self):
        for name in self.PRIVATE:
            self.assertFalse(reclaimer_module.own_file(self.reclaimer / name, self.reclaimer))
            self.assertFalse(reclaimer_module.own_file(self.maps / name, self.reclaimer))
        self.assertTrue(reclaimer_module.own_file(self.maps / "castle.json", self.reclaimer))
        self.assertFalse(reclaimer_module.own_file(self.maps / ".." / "profile.json", self.reclaimer))
        count = len(TRASHED)
        result = self.library.delete_mcc_files([self.ids()["castle.json"]])
        self.assertEqual(len(result["moved"]), 1)
        self.assertEqual(TRASHED[count][0], str(self.maps / "castle.json"))
        self.assertFalse((self.maps / "castle.json").exists())
        self.assertTrue(all((folder / name).is_file() for folder in (self.reclaimer, self.maps) for name in self.PRIVATE))

    def playlist(self, *games, name="Night", filename="night.playlist.json"):
        folder = self.reclaimer / "Playlists"
        folder.mkdir(exist_ok=True)
        data = reclaimer_playlist(name, games)
        (folder / filename).write_bytes(data)
        return data

    def test_a_playlists_names_are_found_in_every_source_and_the_others_are_not_found(self):
        mods = self.reclaimer / "Mods" / "Downloaded"
        mod_map(mods / "Fort-Apache-1" / "multiplayer" / "fortapache.json", "Fort Apache")
        mod_map(mods / "Pack-2" / "multiplayer" / "cold.json", "COLD STORAGE")  # a mod's map before the base map
        mod_map(mods / "Pack-2" / "multiplayer" / "castle.json", "Castle")  # Reclaimer's own map before a mod's
        mod_map(mods / "Campaign-3" / "campaign" / "mission.json", "Mission")  # not a multiplayer map
        (mods / "Pack-2" / "multiplayer" / "broken.json").write_bytes(b"{not json")
        (mods / "Pack-2" / "multiplayer" / "plain.json").write_bytes(b'{"Title": "Plain"}')
        (self.profile / "mcc-only.mvar").write_bytes(sample("MCC only", map_id=310))
        (self.profile.parent / "GameType").mkdir()
        (self.profile.parent / "GameType" / "mcc.bin").write_bytes(sample_gametype("MCC type"))
        self.playlist(("castle", "Rounds"), ("Fort Apache", "Growth"), ("Cold Storage", "MCC TYPE"), ("MCC only", "duel"),
                      ("Citadel", "Slayer"), ("Hugeass Remastered", "No such type"))
        (self.reclaimer / "Playlists" / "notes.json").write_bytes(b"{}")  # not a playlist
        if sys.platform == "win32":
            import _winapi
            elsewhere = self.root / "elsewhere"
            mod_map(elsewhere / "multiplayer" / "far.json", "Far map")
            (elsewhere / "far.playlist.json").write_bytes(reclaimer_playlist("Far", [("Citadel", "Slayer")]))
            _winapi.CreateJunction(str(elsewhere), str(mods / "linked"))
            _winapi.CreateJunction(str(elsewhere), str(self.reclaimer / "Playlists" / "linked"))
        state = self.library.scan()
        playlists = [source for source in state["sources"] if source["metadata"]["kind"] == "playlist"]
        self.assertEqual([source["filename"] for source in playlists], ["night.playlist.json"])
        self.assertEqual(state["reclaimer"]["counts"]["playlist"], 1)
        night = playlists[0]["metadata"]
        self.assertEqual((night["name"], night["vote_seconds"], night["metadata_status"], len(night["rotation"])), ("Night", 20, "read", 6))
        names = state["names"]
        self.assertEqual([(names["maps"].get(game["map"].lower()), names["games"].get(game["game"].lower())) for game in night["rotation"]],
                         [("reclaimer", "reclaimer"), ("mod", "reclaimer"), ("mod", "mcc"), ("mcc", "shipped"), ("base", "shipped"),
                          (None, None)])
        for name in ("mission", "plain", "far map"):
            self.assertNotIn(name, names["maps"])

    def test_a_playlist_goes_back_under_its_name_and_never_over_another_file(self):
        data = self.playlist(("Castle", "Rounds"))
        target = self.reclaimer / "Playlists" / "night.playlist.json"
        self.library.archive_sources([self.ids()["night.playlist.json"]])  # at once, as map variants are
        night = self.entry(kind="playlist")
        self.assertEqual([original["place"] for original in night["originals"]], ["reclaimer"])
        self.assertEqual(Path(night["originals"][0]["path"]).read_bytes(), data)
        self.library.install(night["id"], "reclaimer")  # Reclaimer has it already: nothing is copied
        self.assertEqual([path.name for path in target.parent.iterdir()], ["night.playlist.json"])
        target.unlink()
        self.library.install(night["id"], "test-profile")  # a playlist only ever goes into Reclaimer
        self.assertEqual(target.read_bytes(), data)
        self.assertFalse(list(self.profile.parent.rglob("*.json")))
        other = reclaimer_playlist("Night", [("Citadel", "Slayer")])
        target.write_bytes(other)
        with self.assertRaises(LibraryError) as refused:
            self.library.install(night["id"])
        self.assertEqual(refused.exception.code, "target_exists")
        self.library.install_batch([night["id"]], "test-profile")
        self.library.transfer.thread.join(5)
        self.assertEqual([(result["status"], result["reason"]) for result in self.library.transfer.snapshot()["results"]],
                         [("rejected", "target_exists")])
        self.assertEqual(target.read_bytes(), other)
        self.assertEqual([path.name for path in target.parent.iterdir()], ["night.playlist.json"])
        target.unlink()
        self.library.install_batch([night["id"]], "test-profile")
        self.library.transfer.thread.join(5)
        self.assertEqual(target.read_bytes(), data)

    def test_without_a_playlists_folder_and_deleting_a_playlist(self):
        state = self.library.scan()
        self.assertEqual(state["reclaimer"]["counts"]["playlist"], 0)
        self.assertEqual((state["names"]["maps"].get("citadel"), state["names"]["games"].get("slayer")), ("base", "shipped"))
        self.assertNotIn("mod", state["names"]["maps"].values())  # no Mods folder
        self.playlist(("Citadel", "Slayer"))
        count = len(TRASHED)
        result = self.library.delete_mcc_files([self.ids()["night.playlist.json"]])
        self.assertEqual(len(result["moved"]), 1)
        self.assertEqual(TRASHED[count][0], str(self.reclaimer / "Playlists" / "night.playlist.json"))
        self.assertEqual(list((self.reclaimer / "Playlists").iterdir()), [])
        self.assertTrue(all((self.reclaimer / name).is_file() for name in self.PRIVATE))

    def test_a_playlist_deleted_outside_whfm_is_installed_again(self):
        data = self.playlist(("Citadel", "Slayer"))
        target = self.reclaimer / "Playlists" / "night.playlist.json"
        self.library.archive_sources([self.ids()["night.playlist.json"]])
        entry = self.entry(kind="playlist")
        for _ in range(3):
            target.unlink()
            self.library.install(entry["id"])
            self.assertEqual(target.read_bytes(), data)

    def test_a_playlist_takes_only_what_it_can_read(self):
        odd = parse_reclaimer(json.dumps({"name": "Odd", "vote_seconds": -1, "weights": [1], "games": [
            {"map": "Citadel"}, "Citadel", {"map": " ", "game": "Slayer"}, {"map": "Citadel", "game": "Slayer", "weight": 2}]}).encode(), "playlist")
        self.assertEqual((odd["kind"], odd["name"], odd.get("vote_seconds"), odd["rotation"]),
                         ("playlist", "Odd", None, [{"map": "Citadel", "game": "Slayer"}]))
        self.assertNotIn("vote_seconds", parse_reclaimer(b'{"name": "Odd", "vote_seconds": true}', "playlist"))
        for data in (b"{not json", b"[1]", b'{"games": []}'):
            self.assertEqual(parse_reclaimer(data, "playlist")["metadata_status"], "unknown", data)


class OtherGamesTest(unittest.TestCase):
    """Halo: Reach, Halo 4, Halo 2: Anniversary, Halo 3: ODST and Halo 2, from MCC's folders of each game."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-games-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc = self.root / "MCC"
        self.local, self.temporary = self.mcc / "LocalFiles" / "test-profile", self.mcc / "Temporary" / "UserContent"
        self.local.mkdir(parents=True)
        self.library = Library(self.root / "state")
        self.library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Archive")})

    def put(self, base, game, folder, name, data):
        path = base / game / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def files(self):
        return sorted(path.relative_to(self.mcc).as_posix() for path in self.mcc.rglob("*") if path.is_file())

    def test_inventory_unlisted_movie_warns_by_path_without_opening_it(self):
        lib = self.library
        folder = lib.archive / "files" / ("a" * 32)
        folder.mkdir(parents=True)
        path = folder / ("b" * 64 + ".mov")
        path.write_bytes(b"unknown content")
        (folder / ("c" * 64 + ".mov")).mkdir()
        (folder / "other.mov").write_bytes(b"other")
        warning = {"code": "unlisted_original", "path": str(path)}
        opened, real_open = [], Path.open

        def watch(file, *args, **kwargs):
            if file.parent == folder:
                opened.append(file)
            return real_open(file, *args, **kwargs)

        with mock.patch.object(Path, "open", watch):
            for _ in range(2):
                self.assertEqual([w for w in lib.scan()["warnings"] if w["code"] == "unlisted_original"], [warning])
            self.assertEqual(opened, [])
            path.unlink()
            self.assertNotIn(warning, lib.scan()["warnings"])

    def test_inventory_denied_reach_map_folder_is_unknown_and_blocks_single_and_batch_install(self):
        lib = self.library
        map_path = self.put(self.local, "HaloReach", "Map", "mine.mvar", sample_game("HaloReach"))
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        listing = os.scandir

        def denied(folder="."):
            if Path(folder) == map_path.parent:
                raise PermissionError(13, "locked", str(folder))
            return listing(folder)

        with mock.patch("os.scandir", denied):
            state = lib.scan()
            self.assertTrue(state["scan_failed"])
            self.assertIsNone(state["game_counts"]["test-profile"]["HaloReach"]["map"])
            self.assertIn(str(map_path.parent), [w["path"] for w in state["warnings"]])
            with self.assertRaisesRegex(LibraryError, "scan_incomplete"):
                lib.start_creator_scan(True)
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                lib.install(key, "test-profile")
            self.assertEqual(error.exception.values, {"path": str(map_path.parent)})
            lib.install_batch([key], "test-profile")
            lib.transfer.thread.join(10)
            result, = lib.transfer.snapshot()["results"]
            self.assertEqual((result["reason"], result["values"]), ("file_access", {"path": str(map_path.parent)}))
        self.assertEqual(list(map_path.parent.iterdir()), [map_path])
        self.assertFalse(lib.scan()["scan_failed"])

    def test_inventory_failed_profile_listing_keeps_counts_unknown(self):
        lib = self.library
        self.put(self.local, "Halo3", "Map", "mine.mvar", sample())
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        listing = Path.iterdir

        def denied(folder):
            if folder == self.local.parent:
                raise PermissionError("locked")
            return listing(folder)

        with mock.patch.object(Path, "iterdir", denied):
            state = lib.scan()
            self.assertTrue(state["scan_failed"])
            self.assertIsNone(state["installed_count"])
            self.assertIn(str(self.local.parent), [w["path"] for w in state["warnings"]])
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                lib.install(key, "test-profile")
            self.assertEqual(error.exception.values["path"], str(self.local.parent))

    def test_inventory_late_listing_failure_before_reach_publish_leaves_no_copy(self):
        lib = self.library
        original = self.put(self.temporary, "HaloReach", "Map", "mine.mvar", sample_game("HaloReach"))
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        folder = self.local / "HaloReach/Map"
        folder.mkdir(parents=True)
        listing, sync, written = os.scandir, os.fsync, []

        def denied(path="."):
            if Path(path) == folder and written:
                raise PermissionError("locked")
            return listing(path)

        def after(fd):
            sync(fd)
            written.append(True)

        with mock.patch("os.scandir", denied), mock.patch("os.fsync", after):
            with self.assertRaisesRegex(LibraryError, "file_access"):
                lib.install(key, "test-profile")
        self.assertEqual(list(folder.iterdir()), [])
        self.assertTrue(original.is_file())

    def test_variants_of_every_game_are_read(self):
        keys = ("game", "kind", "name", "description", "map_id", "xuid", "variant_date", "metadata_status")
        common = ("For another game", "00090123456789ab", "2026-09-21T14:13:20+00:00", "read")
        for game, map_id, english in (("HaloReach", 3006, "Forge World"), ("Halo4", 10091, "Ragnarok"), ("Halo2A", 15050, "Lockdown")):
            result = parse_game_variant(sample_game(game, map_id=map_id), "map", game)
            self.assertEqual([result[key] for key in keys], [game, "map", "Game map", common[0], map_id, *common[1:]], game)
            self.assertEqual(said(MapNames().resolve(result), "en"), english)
            result = parse_game_variant(sample_game(game, "gametype", category=1, map_id=-1), "gametype", game)
            self.assertEqual(([result[key] for key in keys], result["mode"]), ([game, "gametype", "Game map", common[0], None, *common[1:]], 2), game)
        for game, category, engine, mode, text in (("HaloReach", 0, 2, 1, None), ("HaloReach", 6, 2, 9, None), ("Halo4", 6, 2, None, "Ricochet"), ("HaloReach", 9, 2, None, "Invasion"),
                                                   ("HaloReach", -1, 4, None, "Firefight"), ("Halo2A", -1, 1, 5, None), ("Halo4", 4, 2, None, None), ("Halo4", 1, 3, None, None)):
            result = parse_game_variant(sample_game(game, "gametype", category=category, engine=engine), "gametype", game)
            self.assertEqual((result["mode"], result.get("mode_text"), result["metadata_status"]), (mode, text, "read"), (game, category, engine))
        for mode, number, text in ((11, None, "Firefight"), (12, 12, None), (2, 2, None)):
            result = parse_game_variant(sample_odst(mode=mode), "gametype", "Halo3ODST")
            self.assertEqual([result[key] for key in keys], ["Halo3ODST", "gametype", "Firefight type", "Waves", None, "00090123456789ab", "2026-08-30T10:53:31+00:00", "read"])
            self.assertEqual((result["mode"], result.get("mode_text")), (number, text))
        result = parse_game_variant(sample_halo2(), "gametype", "Halo2")
        self.assertEqual(([result[key] for key in keys], result["mode"]), (["Halo2", "gametype", "Classic", "100 points", None, *common[1:]], 2))

    def test_what_a_file_does_not_say_stays_empty(self):
        read = lambda **values: parse_game_variant(sample_game("HaloReach", **values), "map", "HaloReach")
        bare = read(map_id=-1, xuid=0, stamp=0, author=b"343 Industries")
        self.assertEqual((bare["map_id"], bare["xuid"], bare["variant_date"], bare["author_field"]), (None, None, None, "343 Industries"))
        self.assertEqual(read(author=b"343 Industries")["author_field"], "")  # with an ID the written name can be somebody else's
        self.assertEqual(read(xuid=0, author=b"\xa6" * 15)["author_field"], "")  # a filler
        self.assertEqual((read(name="$hr_mvar_Hardcore_Countdown")["name"], read(description="$hr_desc")["description"]), ("Hardcore Countdown", ""))
        good = sample_game("HaloReach")
        for data, kind, game in ((good, "map", "Halo4"), (sample_game("Halo4", "gametype"), "gametype", "Halo2A"), (good[:-3], "map", "HaloReach"), (sample(), "map", "HaloReach"),
                                 (sample_halo2(mode=6), "gametype", "Halo2"), (sample_halo2()[:-1], "gametype", "Halo2"), (sample_halo2() + b"x", "gametype", "Halo2"),
                                 (bytes(848), "gametype", "Halo2"), (sample_halo2()[:304] + b"X" + sample_halo2()[305:], "gametype", "Halo2"), (b"", "gametype", "Halo3ODST")):
            result = parse_game_variant(data, kind, game)
            self.assertEqual((result["metadata_status"], result["name"], result["game"], result["kind"]), ("unknown", "", game, kind))

    def test_cut_files_are_an_unknown_format_and_stop_no_refresh(self):
        for game in MEGALO:
            for kind, folder, suffix in (("map", "Map", "mvar"), ("gametype", "GameType", "bin")):
                for size in (12, 13, 40, 41, 20000):
                    result = parse_game_variant(sample_game(game, kind, size=size, map_id=-1), kind, game)
                    self.assertEqual((result["metadata_status"], result["name"], result["mode"]), ("unknown", "", None), (game, kind, size))
                self.put(self.local, game, folder, f"cut.{suffix}", sample_game(game, kind, size=30))
        for game in (*MEGALO, "Halo3ODST"):
            film = sample_game_film(game, data=b"z" * 1000)
            start = film.index(b"flmd")
            for size in (start + 4, start + 11, start + 12, start + 1000, len(film) - 30):
                self.assertEqual(parse_game_film(film[:size][:FILM_HEADER], size, game)["metadata_status"], "unknown", (game, size))
            self.assertEqual(parse_game_film(film[:FILM_HEADER], len(film), game)["metadata_status"], "read")
        self.put(self.local, "Halo3", "Map", "good.mvar", sample("Good"))
        state = self.library.scan()
        self.assertEqual((len(state["sources"]), state["warnings"]), (7, []))
        self.assertEqual({source["metadata"]["metadata_status"] for source in state["sources"] if source["filename"].startswith("cut")}, {"unknown"})

    def test_whatever_a_reader_does_with_one_file_the_others_are_still_listed(self):
        reclaimer = self.root / "Project Reclaimer"
        (reclaimer / "Maps").mkdir(parents=True)
        (reclaimer / "Maps" / "bad.json").write_bytes(reclaimer_map("Bad"))
        (reclaimer / "Maps" / "good.json").write_bytes(reclaimer_map("Good"))
        for name in ("bad", "good"):
            self.put(self.local, "Halo3", "Map", f"{name}.mvar", sample(name.title()))
            self.put(self.local, "Halo4", "Map", f"{name}.mvar", sample_game("Halo4", name=name.title()))
            self.put(self.temporary, "HaloReach", "Movie", f"{name}.mov", sample_game_film("HaloReach", title=name.title()))
        self.library.save_settings({"reclaimer_root": str(reclaimer)})

        def failing(real, place=0):
            def read(*args):
                if b"B\0a\0d\0" in args[place] or b"\0B\0a\0d" in args[place] or b'"name": "Bad"' in args[place]:
                    raise IndexError("index out of range")
                return real(*args)
            return read
        with mock.patch("whfm.library.parse_game_variant", failing(parse_game_variant)), mock.patch("whfm.library.parse_game_film", failing(parse_game_film)), \
                mock.patch("whfm.library.parse_reclaimer", failing(parse_reclaimer)):
            state = self.library.scan()
            self.assertEqual(sorted(source["filename"] for source in state["sources"]), ["good.json", "good.mov", "good.mvar", "good.mvar"])
            self.assertEqual(sorted(Path(item["path"]).name for item in state["warnings"]), ["bad.json", "bad.mov", "bad.mvar", "bad.mvar"])
        ids = [source["id"] for source in self.library.scan()["sources"] if source["filename"] == "bad.mvar"]
        self.library.archive_sources(ids)
        with self.library.db() as db:
            for row in db.execute("SELECT id, metadata FROM entries").fetchall():
                metadata = json.loads(row["metadata"])
                metadata["reader"] = 1
                db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(metadata), row["id"]))
        with mock.patch("whfm.library.parse_game_variant", failing(parse_game_variant)):
            self.assertEqual(len(self.library.scan()["entries"]), 2)  # nor does an archived one when it is read again
            with self.assertRaisesRegex(LibraryError, "source_missing|source_unreadable"):
                self.library.archive_sources(ids)

    def test_a_film_belongs_to_the_game_of_its_folder(self):
        data = sample_game_film("HaloReach")
        for game in ("HaloReach", "Halo4"):  # the second one copied there by mistake
            self.put(self.temporary, game, "Movie", "asq_film.mov", data)
        three = self.put(self.temporary, "Halo3", "Movie", "asq_three.mov", sample_film())
        sources = {source["metadata"]["game"]: source for source in self.library.scan()["sources"]}
        self.assertEqual(sources["Halo3"]["metadata"]["digest"], hashlib.sha256(three.read_bytes()).hexdigest())  # as before
        self.assertEqual(len({source["metadata"]["digest"] for source in sources.values()}), 3)
        self.library.archive_sources([source["id"] for source in sources.values()])
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        entries = {entry["metadata"]["game"]: entry for entry in self.library.scan()["entries"]}
        self.assertEqual((set(entries), entries["HaloReach"]["metadata"]["metadata_status"]), ({"Halo3", "HaloReach", "Halo4"}, "read"))
        result = self.library.delete_archived_files([source["id"] for source in sources.values()])
        self.assertEqual((len(result["moved"]), result["stayed"], self.files()), (3, 0, []))
        for game, entry in entries.items():
            self.library.install(entry["id"])
            self.library.transfer.thread.join(10)
        self.assertEqual(self.files(), [f"Temporary/UserContent/{game}/Movie/{name}" for game, name in (("Halo3", "asq_three.mov"), ("Halo4", "asq_film.mov"), ("HaloReach", "asq_film.mov"))])

    def test_films_of_every_game_are_read(self):
        for game, map_id, english in (("HaloReach", 3006, "Forge World"), ("Halo4", 10091, "Ragnarok"), ("Halo2A", 15050, "Lockdown"), ("Halo3ODST", 6110, "Uplift Reserve")):
            catalog = next(names["file"] for (_, number), names in MapNames().by_id.items() if number == map_id)
            data = sample_game_film(game, map_id=map_id, path=f"levels\\multi\\{catalog}", data=b"z" * 300000)
            result = parse_game_film(data[:FILM_HEADER], len(data), game)
            self.assertEqual([result[key] for key in ("game", "kind", "name", "length_seconds", "map_id", "base_map", "xuid", "variant_date", "size", "metadata_status")],
                             [game, "film", "Slayer", 45, map_id, catalog, "00090123456789ab", "2026-09-21T14:13:20+00:00", len(data), "read"])
            self.assertEqual(said(MapNames().resolve(result), "en"), english)
            for other in (data[:5000], sample_film(), data.replace(b"flmd", b"flmx", 1)):
                self.assertEqual(parse_game_film(other, len(other), game)["metadata_status"], "unknown", game)

    def test_hotfix_reach_repair_with_movie_tags_inside_chdr_survives_publication(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        data = bytearray(sample_game("HaloReach"))
        data[312:316], data[392:396] = b"athr", b"flmh"
        self.assertEqual(parse_game_variant(data, "map", "HaloReach")["metadata_status"], "read")
        source = self.put(self.local, "HaloReach", "Map", "reach.mvar", data)
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        source.unlink()
        for step, size in (("written", 0), ("recorded", 16777217), ("published", 16777217)):
            with self.subTest(step=step):
                folder = lib.archive / "files" / key
                for path in folder.glob("*.mvar"):
                    path.unlink()
                stage = Staging(lib.archive, ExitStack())
                part = stage.folder / "0.whfm-part"
                with part.open("xb") as file:
                    file.write(download(data, len(step)))
                    if size:
                        file.truncate(size)
                raw = digest_file(part)
                target = folder / (raw + ".mvar")
                stage.ready.append((part, target, raw))
                if step != "written":
                    stage.remember_destinations()
                if step == "published":
                    stage.publish(ExitStack())
                lib.open_archive()
                self.assertTrue(target.is_file())
                self.assertEqual(digest_file(target), raw)
                assert_known_part_gone(self, lib, part)
                self.assertFalse(stage.folder.exists())

    def test_a_crash_before_anything_was_published_does_not_block_deleting(self):
        import uuid
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        for number in range(12):
            self.put(self.local, "Halo3", "GameType", f"{number}.bin", sample_gametype(f"Crash {number}"))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        left = [entry["id"] for entry in lib.state()["entries"]]
        cuts = {"whole": lambda data: data, "end missing": lambda data: data[:-5], "second line begun": lambda data: data[:data.index(b"\n") + 9],
                "first line only begun": lambda data: data[:9], "empty": lambda data: b"", "zeros": lambda data: bytes(len(data))}
        for how, cut in cuts.items():
            with self.subTest(how):
                stage = Staging(lib.archive, ExitStack())
                for number in range(2):
                    part = stage.folder / f"{number}.whfm-part"
                    part.write_bytes(sample_gametype(f"Never imported {how} {number}"))
                    raw = digest_file(part)
                    stage.ready.append((part, lib.archive / "files" / str(uuid.uuid4()) / (raw + ".bin"), raw))
                stage.remember_destinations()
                journal = stage.folder / "destinations.jsonl"
                journal.write_bytes(cut(journal.read_bytes()))
                lib.open_archive()
                key = left.pop()
                lib.delete_entries([key])
                self.assertEqual({entry["id"] for entry in lib.state()["entries"]}, set(left))
                for part, _, raw in stage.ready:
                    self.assertEqual(digest_file(part), raw)
                    assert_unverified_part(self, lib, part)
        for how, data in (("empty marker", b""), ("zeros in the marker", bytes(32))):
            with self.subTest(how):
                stage = Staging(lib.archive, ExitStack())
                (stage.folder / "0.whfm-part").write_bytes(sample_gametype(f"Never imported {how}"))
                stage.marker.write_bytes(data)
                lib.open_archive()
                key = left.pop()
                lib.delete_entries([key])
                self.assertEqual({entry["id"] for entry in lib.state()["entries"]}, set(left))

    def test_strict_marker_is_durable_before_the_first_part(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        root = self.library.archive
        observed = []
        sync = os.fsync

        def check(fd):
            sync(fd)
            marker, = root.glob(".whfm-import-*/import.whfm")
            self.assertEqual(os.fstat(fd).st_size, 40)
            self.assertEqual(marker.read_text("ascii"), "staging " + marker.parent.name[-32:])
            self.assertFalse((marker.parent / "destinations.jsonl").exists())
            observed.append(marker)

        with ExitStack() as cleanup, mock.patch("os.fsync", check):
            stage = Staging(root, cleanup)
            self.assertEqual(observed, [stage.marker])
        with ExitStack() as cleanup, mock.patch("os.fsync", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                Staging(root, cleanup)
            self.assertEqual(Path(error.exception.values["path"]).name, "import.whfm")
        self.assertFalse(list(root.glob(".whfm-import-*")))

    def test_strict_long_zero_tail_can_only_retire_before_publication(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        for length in (1024, 65537, 132000):
            with self.subTest(length=length):
                stage = Staging(lib.archive, ExitStack())
                for number in range(8):
                    part = stage.folder / f"{number}.whfm-part"
                    part.write_bytes(sample_gametype(f"Unpublished {number}"))
                    raw = digest_file(part)
                    stage.ready.append((part, lib.archive / "files" / ("b" * 32) / (raw + ".bin"), raw))
                stage.remember_destinations()
                journal = stage.folder / "destinations.jsonl"
                first = journal.read_bytes().splitlines(keepends=True)[0] if length > 1024 else b""
                journal.write_bytes(first + bytes(length) + b"x")
                lib.open_archive()
                self.assertTrue(journal.exists())
                journal.write_bytes(first + bytes(length))
                lib.open_archive()
                assert_unverified_part(self, lib, stage.folder / "7.whfm-part")
                self.assertEqual((stage.folder / "7.whfm-part").read_bytes(), sample_gametype("Unpublished 7"))

                # Keeping a complete copy must not leave a proven unpublished plan active.
                self.assertFalse(journal.exists())
                for part, _, raw in stage.ready:
                    self.assertEqual(digest_file(part), raw)
        # A damaged *published* plan in the same library must still block deletion.
        a, b, folder, target = self.pending_shared_copy()
        journal, marker = folder / "destinations.jsonl", folder / "import.whfm"
        data = journal.read_bytes()
        for damaged, broken in ((journal, bytes(70000)), (marker, bytes(32)), (marker, b"")):
            before = damaged.read_bytes()
            damaged.write_bytes(broken)
            lib.open_archive()
            with self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
                lib.delete_entries([a])
            self.assertEqual(error.exception.values["path"], str(folder))
            self.assertTrue(target.is_file())
            self.assertTrue(journal.is_file())
            damaged.write_bytes(before)
        self.assertEqual(journal.read_bytes(), data)
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_strict_real_partial_journal_write_recovers_staged_files_before_deletion(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        a, b, _, target = self.pending_shared_copy()
        lib.open_archive()
        stage = Staging(lib.archive, ExitStack())
        for i in range(2):
            part = stage.folder / f"{i}.whfm-part"
            part.write_bytes(target.read_bytes() if i == 1 else sample_gametype("First"))
            raw = digest_file(part)
            stage.ready.append((part, target.with_name(raw + ".bin"), raw))
        target.unlink()
        journal = stage.folder / "destinations.jsonl"
        real_open = Path.open

        @contextmanager
        def short_write(path, *args, **kwargs):
            with real_open(path, *args, **kwargs) as stream:
                if path == journal:
                    write = stream.write

                    def interrupt(line):
                        if stream.tell():
                            write(line[:23])
                            stream.flush()
                            raise OSError("interrupted")
                        return write(line)
                    stream.write = interrupt
                yield stream

        with mock.patch.object(Path, "open", short_write), mock.patch("os.fsync") as sync:
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                stage.remember_destinations()
            self.assertEqual(error.exception.values, {"path": str(journal)})
            sync.assert_not_called()
        self.assertEqual(len(journal.read_bytes().splitlines()), 2)
        lib.open_archive()
        self.assertTrue(target.is_file())
        assert_known_part_gone(self, lib, stage.folder / "1.whfm-part")
        assert_unverified_part(self, lib, stage.folder / "0.whfm-part")  # never imported
        self.assertEqual(lib.delete_entries([a])["deleted"], [a])
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_strict_interrupted_journal_does_not_discard_changed_or_missing_parts(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        stage = Staging(lib.archive, ExitStack())
        for i in range(3):
            part = stage.folder / f"{i}.whfm-part"
            part.write_bytes(sample_gametype(f"Unpublished {i}"))
            raw = digest_file(part)
            stage.ready.append((part, lib.archive / "files" / ("a" * 32) / (raw + ".bin"), raw))
        stage.remember_destinations()
        journal = stage.folder / "destinations.jsonl"
        full = journal.read_bytes()
        tail = full[:-2]
        journal.write_bytes(tail)
        for part, _, _ in stage.ready:
            with self.subTest(name=part.name):
                hidden = self.root / part.name
                part.rename(hidden)
                lib.open_archive()
                self.assertEqual(journal.read_bytes(), tail)
                part.write_bytes(hidden.read_bytes())
                lib.open_archive()
                self.assertEqual(part.read_bytes(), hidden.read_bytes())
                self.assertEqual(journal.read_bytes(), tail)
                hidden.replace(part)
        old = stage.folder / "0.old"
        old.write_bytes(b"ambiguous")
        lib.open_archive()
        self.assertEqual(journal.read_bytes(), tail)
        old.unlink()
        stage.ready[-1][0].write_bytes(b"changed")
        lib.open_archive()
        self.assertEqual(journal.read_bytes(), tail)
        self.assertEqual(stage.ready[-1][0].read_bytes(), b"changed")

    def test_strict_published_prefix_is_recovered_but_missing_tail_stays_protected(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        journal = folder / "destinations.jsonl"
        with journal.open("ab") as file:
            file.write(b'["files/')
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))
        self.assertTrue(target.is_file())
        self.assertTrue(journal.exists())
        result = lib.delete_entries([a])
        self.assertEqual((result["deleted"], result["unchecked"]), ([a], [str(folder)]))
        self.assertTrue(journal.exists())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def interrupted_pair(self):
        """Stop a real two-entry import after both renames but before the catalog commit."""
        from contextlib import ExitStack
        from whfm import importing, sharing
        lib = self.library
        data = sample_gametype("Shared", mode=2)
        paths = [self.put(self.local, game, "GameType", name + ".bin", raw) for game, name, raw in (
            ("Halo3", "shared", data), ("Halo3ODST", "shared", download(data, 2)),
            ("Halo3", "other", sample_gametype("Other")))]
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        for path in paths:
            path.unlink()
        entries = {(e["metadata"]["game"], e["metadata"]["name"]): e for e in lib.state()["entries"]}
        a, b = entries["Halo3", "Shared"], entries["Halo3ODST", "Shared"]
        first = entries["Halo3", "Other"]
        with lib.db() as db:
            db.execute("UPDATE entries SET archived_at = '2099-01-01' WHERE id = ?", (first["id"],))
        package = sharing.prepare(lib, [], selection=[first["id"], a["id"]])
        self.addCleanup(package.close)
        package.file.seek(0)
        payload = package.file.read()
        for entry in (first, a, b):
            Path(entry["originals"][0]["path"]).unlink()
        plan = importing.Import(lib, str(lib.archive), payload)
        self.addCleanup(plan.close)
        stage = importing.Staging(lib.archive, ExitStack(), repairs=plan.repairs)
        for relative, name in plan.writes.items():
            importing.write(lib.archive, relative, plan.files[name], stage)
        stage.remember_destinations()
        stage.publish(ExitStack())
        self.assertEqual([path.parent.name for _, path, _ in stage.ready], [first["id"], a["id"]])
        return a["id"], b["id"], stage.folder, stage.ready[1][1]

    def test_seal_lost_whole_last_record_or_journal_protects_both_publications(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        journal = folder / "destinations.jsonl"
        full = journal.read_bytes()
        first, second = full.splitlines(keepends=True)
        for broken in (first, second + first, None):
            if broken is None:
                journal.unlink()
            else:
                journal.write_bytes(broken)
            for restart in (False, True):
                with self.subTest(length=len(broken or b""), restart=restart):
                    if restart:
                        lib.open_archive()
                    with self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
                        lib.delete_entries([a])
                    self.assertEqual(error.exception.values["path"], str(folder))
                    self.assertTrue((folder / "import.whfm").is_file())
                    self.assertTrue(target.is_file())
                    self.assertEqual(len(lib.state()["entries"]), 3)
        journal.write_bytes(full)
        lib.open_archive()
        self.assertFalse(folder.exists())
        self.assertEqual(lib.delete_entries([a])["deleted"], [a])
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_seal_entire_stage_lost_preserves_the_only_shared_original(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        lib.open_archive()
        original = target.read_bytes()
        self.assertEqual(lib.delete_entries([a])["deleted"], [a])
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))
            self.assertEqual((lib.archive / lib.original_for(db, b, "mcc")["relative_path"]).read_bytes(), original)

    def test_seal_validate_journal_and_marker_before_first_publication(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        for problem in ("marker", "journal", "part"):
            with self.subTest(problem=problem), ExitStack() as cleanup:
                stage = importing.Staging(lib.archive, cleanup)
                for index in range(2):
                    part = stage.folder / f"{index}.whfm-part"
                    part.write_bytes(sample_gametype(f"Unpublished {index}"))
                    raw = digest_file(part)
                    stage.parts.append(part)
                    stage.ready.append((part, lib.archive / "files" / ("a" * 32) / (raw + ".bin"), raw))
                stage.remember_destinations()
                journal = stage.folder / "destinations.jsonl"
                switch = importing.write_marker

                def change(*args):
                    switch(*args)
                    if problem == "marker":
                        stage.marker.write_bytes(stage.marker.read_bytes()[:-1])
                    elif problem == "journal":
                        journal.write_bytes(journal.read_bytes().splitlines(keepends=True)[0])
                    else:
                        replacement = self.root / "replacement"
                        replacement.write_bytes(part.read_bytes())
                        replacement.replace(part)

                with mock.patch.object(importing, "write_marker", change), self.assertRaisesRegex(LibraryError, "repair_unreadable"):
                    stage.publish(ExitStack())
                self.assertTrue(all(source.exists() and not target.exists() for source, target, _ in stage.ready))

    def test_seal_changed_after_renaming_preserves_evidence_during_cleanup(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        with ExitStack() as cleanup:
            stage = importing.Staging(lib.archive, cleanup)
            part = stage.folder / "0.whfm-part"
            part.write_bytes(sample_gametype("Last"))
            raw = digest_file(part)
            target = lib.archive / "files" / ("a" * 32) / (raw + ".bin")
            stage.ready.append((part, target, raw))
            stage.remember_destinations()
            stage.publish(ExitStack())
            stage.committed = True
            (stage.folder / "destinations.jsonl").unlink()
        self.assertTrue(stage.retry)
        lib.open_archive()
        self.assertTrue(stage.marker.is_file())
        self.assertTrue(target.is_file())

    def test_seal_legacy_published_prefix_and_lost_journal_stay_protected(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        marker, journal = folder / "import.whfm", folder / "destinations.jsonl"
        marker.write_bytes(folder.name[-32:].encode("ascii"))
        full = journal.read_bytes()
        for data in (full.splitlines(keepends=True)[0], None):
            if data is None:
                journal.unlink()
            else:
                journal.write_bytes(data)
            lib.open_archive()
            with self.assertRaisesRegex(LibraryError, "repair_unreadable"):
                lib.delete_entries([a])
            self.assertTrue(marker.exists())
            self.assertTrue(target.is_file())
        journal.write_bytes(full)
        lib.open_archive()
        self.assertFalse(folder.exists())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_seal_legacy_whole_parts_can_still_be_recovered(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        stage = importing.Staging(lib.archive, ExitStack())
        stage.marker.write_bytes(stage.folder.name[-32:].encode("ascii"))
        part = stage.folder / "0.whfm-part"
        (stage.folder / "marker.tmp").write_bytes(b"interrupted")
        part.write_bytes(sample_gametype("Never published"))
        digest = digest_file(part)
        stage.ready.append((part, lib.archive / "files" / ("a" * 32) / (digest + ".bin"), digest))
        stage.remember_destinations()
        lib.open_archive()
        self.assertEqual(digest_file(part), digest)
        assert_unverified_part(self, lib, part)

    def test_seal_shared_residue_is_named_when_deleting_the_other_game_first(self):
        a, b, folder, target = self.pending_shared_copy(registered=False)
        part = folder / "0.whfm-part"
        kept = self.library.delete_entries([b])["kept"]
        if os.name == "nt":
            self.assertEqual(kept, [str(target)])
            self.assertFalse(part.exists())
        else:
            # The interrupted POSIX publication left both names for the same file.
            self.assertCountEqual(kept, [str(target), str(part)])
            self.assertTrue(part.samefile(target))
            self.assertEqual(target.stat().st_nlink, 2)
        self.assertTrue(target.is_file())
        self.assertEqual(self.library.delete_entries([a])["kept"], [])
        self.assertFalse(target.exists())
        self.assertFalse(part.exists())

    def shared_pairs(self):
        lib = self.library
        for name in ("One", "Two"):
            for game in ("Halo3", "Halo3ODST"):
                self.put(self.local, game, "GameType", name + ".bin", sample_gametype(name))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        entries = {(e["metadata"]["game"], e["metadata"]["name"]): e for e in lib.state()["entries"]}
        deleting = [entries["Halo3", name]["id"] for name in ("One", "Two")]
        remaining = [Path(entries["Halo3ODST", name]["originals"][0]["path"]) for name in ("One", "Two")]
        for path in remaining:
            path.write_bytes(b"damaged")
        return deleting, remaining

    def rename_registered(self, path, name, update=True):
        lib = self.library
        target = path.with_name(name)
        path.rename(target)
        if update:
            with lib.db() as db:
                db.execute("UPDATE originals SET relative_path=? WHERE relative_path=?",
                           (target.relative_to(lib.archive).as_posix(), path.relative_to(lib.archive).as_posix()))
        return target

    def delete_shared_names(self, names, update):
        lib = self.library
        deleting, targets = self.shared_pairs()
        sources = {e["id"]: Path(e["originals"][0]["path"]) for e in lib.state()["entries"]}
        for path in self.mcc.rglob("*.bin"):
            path.unlink()
        for key, name in zip(deleting, names):
            self.rename_registered(sources[key], name(sources[key]), update)
        state = lib.scan()
        self.assertTrue(all(e["originals"][0]["present"] for e in state["entries"] if e["id"] in deleting))
        post = WorkflowTest.served(self)
        status, result = post("entry/delete", {"entry_ids": deleting, "archive": str(lib.archive),
                                              "revisions": {e["id"]: e["revision"] for e in state["entries"] if e["id"] in deleting}})
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], deleting)
        self.assertEqual([p.read_bytes() for p in targets], [sample_gametype("One"), sample_gametype("Two")])
        self.assertEqual([Path(p).read_bytes() for p in result["repair_backups"]], [b"damaged"] * 2)
        self.assertEqual(len(result["state"]["entries"]), 2)

    @unittest.skipUnless(os.name == "nt", "Windows resolves a different spelling of the same file")
    def test_protect305_shared_changed_case_on_disk_preserves_the_last_whole_copy(self):
        self.delete_shared_names((lambda p: p.stem + ".BIN", lambda p: p.stem.upper() + ".bin"), update=False)

    def test_protect305_shared_registered_historical_names_preserve_the_last_whole_copy(self):
        self.delete_shared_names((lambda p: "historical.bin", lambda p: "old.BIN"), update=True)

    def test_protect305_shared_historical_survivor_is_registered_once_and_its_old_file_reported(self):
        lib = self.library
        deleting, targets = self.shared_pairs()
        historical = self.rename_registered(targets[0], "Old.BIN")
        intact = self.rename_registered(targets[1], "intact.bin")
        intact.write_bytes(sample_gametype("Two"))
        for path in self.mcc.rglob("*.bin"):
            path.unlink()
        lib.scan()
        result = lib.delete_entries(deleting)
        self.assertEqual(result["deleted"], deleting)
        self.assertEqual(result["kept"], [str(historical)])
        self.assertEqual(historical.read_bytes(), b"damaged")
        self.assertEqual(targets[0].read_bytes(), sample_gametype("One"))
        self.assertEqual(intact.read_bytes(), sample_gametype("Two"))
        self.assertFalse(targets[1].exists())
        self.assertEqual(len(result["state"]["entries"]), 2)
        for e in result["state"]["entries"]:
            original, = e["originals"]
            self.assertTrue(original["present"])
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(all(lib.holds(db, e["id"]) for e in result["state"]["entries"]))

    def test_protect305_failed_shared_marker_does_not_repair_on_restart(self):
        import errno
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        switch = importing.write_marker

        def no_space(folder, phase, seal=None):
            if phase == "delete":
                raise OSError(errno.ENOSPC, "full")
            return switch(folder, phase, seal)

        with mock.patch.object(importing, "write_marker", no_space):
            with self.assertRaisesRegex(LibraryError, "share_space") as error:
                lib.delete_entries(deleting)
        self.assertEqual(Path(error.exception.values["path"]).name, "marker.tmp")
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        lib.open_archive()
        self.assertEqual(len(lib.state()["entries"]), 4)
        self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)
        self.assertFalse(list(lib.archive.rglob("replaced-originals/*/*.bin")))

    def test_protect305_shared_rename_lock_names_original_and_temporary_files_are_reported(self):
        lib = self.library
        deleting, targets = self.shared_pairs()
        post = WorkflowTest.served(self)
        body = {"entry_ids": deleting, "archive": str(lib.archive),
                "revisions": {e["id"]: e["revision"] for e in lib.state()["entries"] if e["id"] in deleting}}
        if os.name == "nt":
            with targets[1].open("rb"):
                status, error = post("entry/delete", body)
            self.assertEqual((status, error["error"]), (400, "file_access"))
            self.assertEqual(error["values"]["path"], str(targets[1]))
            self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)
        with blocked_removal(lambda path: path.suffix == ".old"):
            status, result = post("entry/delete", body)
        self.assertEqual(status, 200)
        leftover = sorted(lib.archive.glob(".whfm-import-*/*.old"))
        self.assertEqual(len(leftover), 2)
        self.assertEqual(result["kept"], list(map(str, leftover)))
        self.assertEqual(len(result["repair_backups"]), 2)
        for saved in result["repair_backups"]:
            Path(saved).unlink()
        lib.open_archive()
        warnings = lib.scan()["warnings"]
        for saved in result["repair_backups"]:
            self.assertIn({"code": "recovered_backup", "path": saved}, warnings)
            self.assertEqual(Path(saved).read_bytes(), b"damaged")
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_protect305_shared_interrupted_import_restores_historical_survivor(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        historic = self.rename_registered(targets[0], "before.BIN")
        entry = next(e for e in lib.state()["entries"] if e["id"] == deleting[0])
        source = Path(entry["originals"][0]["path"])
        data = source.read_bytes()
        source.write_bytes(b"damaged too")
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        stage.ready.append((part, source, digest_file(part)))
        stage.remember_destinations()
        lib.open_archive()
        self.assertEqual(source.read_bytes(), data)
        self.assertEqual(targets[0].read_bytes(), data)
        self.assertEqual(historic.read_bytes(), b"damaged")
        self.assertFalse(stage.folder.exists())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, targets[0].parent.name))
        saved, = lib.archive.glob("replaced-originals/*/*.bin")
        self.assertIn({"code": "recovered_backup", "path": str(saved)}, lib.scan()["warnings"])

    def test_protect305_failed_shared_switch_and_busy_part_never_apply_the_failed_request(self):
        import errno
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        switch = importing.write_marker

        def no_space(folder, phase, seal=None):
            if phase == "delete":
                raise OSError(errno.ENOSPC, "full")
            return switch(folder, phase, seal)

        with mock.patch.object(importing, "write_marker", no_space), blocked_removal(lambda path: path.name == "0.whfm-part"):
            with self.assertRaisesRegex(LibraryError, "share_space") as error:
                lib.delete_entries(deleting)
        folder, = lib.archive.glob(".whfm-import-*")
        self.assertIn(str(folder), error.exception.values["unchecked"])
        lib.open_archive()
        self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)
        self.assertEqual(len(lib.state()["entries"]), 4)
        self.assertFalse(folder.exists())

    def test_protect305_shared_unverified_new_backup_is_reported_as_unchecked(self):
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        saved = importing.backup_path(lib.archive, targets[1], digest_file(targets[1]))
        check = importing.checked_copy

        def locked(path, *args):
            if path == saved:
                raise PermissionError("locked during verification")
            return check(path, *args)

        with mock.patch.object(importing, "checked_copy", locked), self.assertRaisesRegex(LibraryError, "file_access") as error:
            lib.delete_entries(deleting)
        self.assertEqual(error.exception.values["path"], str(saved))
        self.assertIn(str(saved), error.exception.values["unchecked"])
        self.assertEqual(saved.read_bytes(), b"damaged")
        self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)

    @unittest.skipUnless(os.name == "nt", "Windows case and locks")
    def test_protect306_shared_retry_before_restart_keeps_uppercase_catalog_original(self):
        from contextlib import ExitStack
        lib = self.library
        deleting, targets = self.shared_pairs()
        for path in self.mcc.rglob("*.bin"):
            path.unlink()
        self.rename_registered(targets[0], targets[0].name.upper())
        first = next(e for e in lib.state()["entries"] if e["id"] == deleting[0])
        self.rename_registered(Path(first["originals"][0]["path"]), "legacy.bin")
        post = WorkflowTest.served(self)

        def delete():
            state = lib.scan()
            return post("entry/delete", {"entry_ids": deleting, "archive": str(lib.archive),
                                         "revisions": {e["id"]: e["revision"] for e in state["entries"] if e["id"] in deleting}})

        rename = Path.rename
        with ExitStack() as locks:
            locks.enter_context(targets[1].open("rb"))

            def block_rollback(part, target):
                result = rename(part, target)
                if part.suffix == ".whfm-part" and target == targets[0]:
                    locks.enter_context(target.open("rb"))
                return result

            with mock.patch.object(Path, "rename", block_rollback):
                self.assertEqual(delete()[0], 400)
        self.assertEqual(len(lib.state()["entries"]), 4)
        self.assertEqual(delete()[0], 200)
        for _ in range(2):
            lib.open_archive()
            self.assertEqual([p.read_bytes() for p in targets], [sample_gametype("One"), sample_gametype("Two")])
            self.assertTrue(all(e["originals"][0]["present"] for e in lib.scan()["entries"]))
            with lib.db() as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    @unittest.skipUnless(os.name == "nt", "Windows locks")
    def test_protect306_failed_second_shared_publication_stays_rolled_back_at_restart(self):
        from contextlib import ExitStack
        lib = self.library
        deleting, targets = self.shared_pairs()
        rename = Path.rename
        with ExitStack() as locks:
            def hold(part, path):
                if part.name == "1.whfm-part":
                    locks.enter_context(part.open("rb"))
                return rename(part, path)
            with mock.patch.object(Path, "rename", hold), self.assertRaisesRegex(LibraryError, "file_access"):
                lib.delete_entries(deleting)
        self.assertTrue(list(lib.archive.glob(".whfm-import-*/1.whfm-part")))
        for _ in range(2):
            lib.open_archive()
            self.assertEqual(len(lib.state()["entries"]), 4)
            self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        self.assertEqual(lib.delete_entries(deleting)["deleted"], deleting)

    def test_protect306_failed_deletion_without_journal_keeps_what_is_not_in_the_library(self):
        import errno
        lib = self.library
        deleting, targets = self.shared_pairs()
        opened, unlink = Path.open, Path.unlink

        def no_space(path, mode="r", *args, **kwargs):
            if path.name == "destinations.jsonl" and "x" in mode:
                raise OSError(errno.ENOSPC, "full")
            return opened(path, mode, *args, **kwargs)

        def busy(path, *args, **kwargs):
            if path.suffix == ".whfm-part" and path.parent.name.startswith(".whfm-import-"):
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)

        locked = (mock.patch("whfm.importing.discard_part", return_value=False) if os.name == "nt"
                  else mock.patch.object(Path, "unlink", busy))
        with mock.patch.object(Path, "open", no_space), locked:
            with self.assertRaisesRegex(LibraryError, "share_space"):
                lib.delete_entries(deleting)
        folder, = lib.archive.glob(".whfm-import-*")
        self.assertFalse((folder / "destinations.jsonl").exists())
        first = folder / "0.whfm-part"
        original = first.read_bytes()
        second = folder / "1.whfm-part"
        duplicate = second.read_bytes()
        whole = [Path(entry["originals"][0]["path"]) for entry in lib.state()["entries"] if entry["id"] in deleting]
        first.write_bytes(b"unknown")
        lib.open_archive()  # the first start only notes that nothing was published
        self.assertEqual((first.read_bytes(), second.read_bytes()), (b"unknown", duplicate))
        assert_unverified_part(self, lib, second)
        lib.open_archive()
        self.assertEqual(first.read_bytes(), b"unknown")
        assert_unverified_part(self, lib, first)
        assert_known_part_gone(self, lib, second)
        first.write_bytes(original)
        lib.open_archive()
        assert_known_part_gone(self, lib, first)
        self.assertCountEqual([path.read_bytes() for path in whole], [original, duplicate])
        self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)
        self.assertEqual(lib.delete_entries(deleting)["deleted"], deleting)
        self.assertCountEqual([path.read_bytes() for path in lib.archive.rglob("*.bin") if path.read_bytes() != b"damaged"], [original, duplicate])

    def test_protect306_late_change_of_shared_copy_preserves_each_last_good_source(self):
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        sources = {e["id"]: Path(e["originals"][0]["path"]) for e in lib.state()["entries"]}
        targets[0] = self.rename_registered(targets[0], "legacy.bin")
        targets[0].write_bytes(sample_gametype("One"))
        remove = importing.remove_repairs

        def change(*args):
            protected = remove(*args)
            for path in targets:
                stamp = path.stat()
                path.write_bytes(b"x" * stamp.st_size)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return protected

        with mock.patch.object(importing, "remove_repairs", change):
            result = lib.delete_entries(deleting)
        self.assertTrue(all(str(sources[key]) in result["kept"] for key in deleting))
        lib.open_archive()
        self.assertEqual([sources[key].read_bytes() for key in deleting], [sample_gametype("One"), sample_gametype("Two")])

    @unittest.skipUnless(os.name == "nt", "Windows locks")
    def test_protect306_shared_locked_backup_draft_is_named_after_failure_restart_and_retry(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        move = importing.move_new
        locked = []
        with ExitStack() as locks:
            def hold(source, target):
                if target.parent.parent.name == "replaced-originals":
                    locked.append(source)
                    locks.enter_context(source.open("rb"))
                return move(source, target)
            with mock.patch.object(importing, "move_new", hold), self.assertRaisesRegex(LibraryError, "file_access") as error:
                lib.delete_entries(deleting)
            part, = locked
            self.assertIn(str(part), error.exception.values["unchecked"])
            self.assertEqual(error.exception.values["path"], str(part))
        self.assertEqual(part.read_bytes(), b"damaged")
        lib.open_archive()
        self.assertIn(str(part), [w["path"] for w in lib.scan()["warnings"]])
        result = lib.delete_entries(deleting)
        self.assertIn(str(part), result["unchecked"])
        self.assertEqual(len(result["repair_backups"]), 2)
        self.assertEqual(part.read_bytes(), b"damaged")

    @unittest.skipUnless(os.name == "nt", "Windows case")
    def test_protect306_uppercase_catalog_suffix_allows_zip_repair_and_groups_its_backup(self):
        from whfm import importing, sharing
        lib = self.library
        self.put(self.local, "Halo3", "GameType", "x.bin", sample_gametype("Personal"))
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        package = sharing.prepare(lib, selection=[key])
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()
        target = Path(lib.state()["entries"][0]["originals"][0]["path"])
        other = self.rename_registered(target, target.name.upper())
        other.write_bytes(b"old")
        plan = importing.Import(lib, str(lib.archive), data)
        self.addCleanup(plan.close)
        saved, = plan.preview["repair_backups"]
        plan.apply()
        self.assertEqual(target.read_bytes(), sample_gametype("Personal"))
        result = lib.delete_entries([key])
        self.assertEqual(result["repair_backups"], [saved])
        self.assertEqual(Path(saved).read_bytes(), b"old")
        self.assertFalse(result["other_files"])

    def test_protect304_shared_backup_report_includes_survivors_and_checks_all_destinations_first(self):
        from whfm import importing
        lib = self.library
        deleting, (first, second) = self.shared_pairs()
        backups = [importing.backup_path(lib.archive, path, digest_file(path)) for path in (first, second)]
        second.write_bytes(sample_gametype("Personal"))
        for blocked in (second, backups[1]):
            if blocked != second:
                second.write_bytes(b"damaged")
                blocked.mkdir(parents=True)
            with mock.patch.object(importing, "copy_file", wraps=copy_file) as copy:
                with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                    lib.delete_entries(deleting)
                self.assertEqual(error.exception.values, {"path": str(blocked)})
                copy.assert_not_called()
            self.assertEqual(first.read_bytes(), b"damaged")
            self.assertFalse(backups[0].exists())
            self.assertEqual(len(lib.state()["entries"]), 4)
        backups[1].rmdir()
        result = lib.delete_entries(deleting)
        self.assertEqual(result["deleted"], deleting)
        self.assertEqual(result["repair_backups"], sorted(map(str, backups)))
        self.assertEqual([p.read_bytes() for p in backups], [b"damaged"] * 2)
        self.assertEqual([first.read_bytes(), second.read_bytes()], [sample_gametype("One"), sample_gametype("Two")])
        self.assertEqual(len(lib.state()["entries"]), 2)

    def test_protect304_shared_failure_after_backup_reports_only_the_remaining_paths(self):
        from whfm import importing
        lib = self.library
        deleting, (first, second) = self.shared_pairs()
        saved = importing.backup_path(lib.archive, first, digest_file(first))

        def interrupted(source, target, progress=None, opened=None):
            if source == second:
                first.write_bytes(b"changed by another process")
                raise PermissionError("locked second backup")
            return copy_file(source, target, progress, opened)

        with mock.patch.object(importing, "copy_file", interrupted):
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                lib.delete_entries(deleting)
        self.assertEqual(error.exception.values["repair_backups"], [str(saved)])
        self.assertEqual(saved.read_bytes(), b"damaged")
        self.assertEqual(first.read_bytes(), b"changed by another process")
        self.assertEqual(second.read_bytes(), b"damaged")
        self.assertEqual(len(lib.state()["entries"]), 4)

    def test_protect304_shared_late_publish_error_rolls_back_deletion_and_both_repairs(self):
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        publish = importing.Staging.publish

        def late_error(stage, rollback):
            publish(stage, rollback)
            raise LibraryError("operation_failed")

        with mock.patch.object(importing.Staging, "publish", late_error):
            with self.assertRaises(LibraryError):
                lib.delete_entries(deleting)
        self.assertEqual(len(lib.state()["entries"]), 4)
        self.assertEqual([path.read_bytes() for path in targets], [b"damaged"] * 2)
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        with lib.db() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")

    def test_protect304_shared_catalog_failure_restores_both_survivors_and_reports_backup_residue(self):
        from whfm import importing
        lib = self.library
        deleting, targets = self.shared_pairs()
        backups = [importing.backup_path(lib.archive, path, digest_file(path)) for path in targets]
        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE DELETE ON entries BEGIN SELECT RAISE(FAIL, 'busy'); END")
        # A scanner locks the backup while the failed deletion is being unwound.
        post = WorkflowTest.served(self)
        body = {"entry_ids": deleting, "archive": str(lib.archive),
                "revisions": {e["id"]: e["revision"] for e in lib.state()["entries"] if e["id"] in deleting}}
        with blocked_removal(lambda path: path in backups):
            status, error = post("entry/delete", body)
        self.assertEqual((status, error["error"]), (400, "operation_failed"))
        self.assertEqual(error["values"]["repair_backups"], sorted(map(str, backups)))
        self.assertEqual(len(lib.state()["entries"]), 4)
        self.assertEqual([path.read_bytes() for path in targets + backups], [b"damaged"] * 4)
        with lib.db() as db:
            db.execute("DROP TRIGGER blocked")
        status, result = post("entry/delete", body)
        self.assertEqual(status, 200)
        self.assertEqual(result["repair_backups"], sorted(map(str, backups)))
        self.assertEqual([p.read_bytes() for p in targets], [sample_gametype("One"), sample_gametype("Two")])

    def test_protect303_shared_repair_names_the_occupied_destination(self):
        lib = self.library
        data = sample_gametype("Shared")
        for game in ("Halo3", "Halo3ODST"):
            self.put(self.local, game, "GameType", "x.bin", data)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        a, b = sorted(lib.state()["entries"], key=lambda e: e["metadata"]["game"])
        raw, target = (Path(e["originals"][0]["path"]) for e in (a, b))
        other = sample_gametype("Personal")
        target.write_bytes(other)
        with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
            lib.delete_entries([a["id"]])
        self.assertEqual(error.exception.values, {"path":str(target)})
        self.assertEqual((raw.read_bytes(), target.read_bytes()), (data, other))
        self.assertEqual(len(lib.state()["entries"]), 2)

    def test_seal_no_import_needed_to_protect_a_shared_variant(self):
        lib = self.library
        data = sample_gametype("No import")
        for game, raw in (("Halo3", data), ("Halo3ODST", download(data, 7))):
            self.put(self.local, game, "GameType", "x.bin", raw)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        a, b = sorted(lib.state()["entries"], key=lambda e: e["metadata"]["game"])
        raw = Path(a["originals"][0]["path"])
        Path(b["originals"][0]["path"]).write_bytes(b"damaged")
        with mock.patch("whfm.importing.copy_file", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(LibraryError, "shared_original") as error:
                lib.delete_entries([a["id"]])
        self.assertEqual(error.exception.values["path"], str(raw))
        self.assertEqual(raw.read_bytes(), data)
        self.assertEqual(len(lib.state()["entries"]), 2)
        lib.delete_entries([a["id"]])
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b["id"]))

    def test_seal_no_recovery_from_foreign_bytes(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        target.write_bytes(sample_gametype("Unrelated"))
        lib.delete_entries([a])
        with lib.db() as db:
            self.assertFalse(lib.holds(db, b))

    def test_seal_unresolved_journal_allows_unrelated_delete_and_reports_existing_folder(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        (folder / "destinations.jsonl").unlink()
        lib.open_archive()
        other, = [e["id"] for e in lib.state()["entries"] if e["id"] not in (a, b)]
        result = lib.delete_entries([other])
        self.assertEqual(result["deleted"], [other])
        self.assertEqual((result["kept"], result["unchecked"]), ([], [str(folder)]))
        self.assertTrue(folder.is_dir())
        with self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
            lib.delete_entries([a])
        self.assertEqual(error.exception.values, {"path": str(folder)})
        self.assertTrue(target.is_file())

    def test_seal_unregistered_shared_publication_stays_protected_without_journal(self):
        lib = self.library
        a, _, folder, target = self.pending_shared_copy(registered=False)
        (folder / "destinations.jsonl").unlink()
        lib.open_archive()
        with self.assertRaisesRegex(LibraryError, "repair_unreadable"):
            lib.delete_entries([a])
        self.assertTrue(target.is_file())

    def test_seal_legacy_verified_publication_can_retire_after_update(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        (folder / "import.whfm").write_bytes(folder.name[-32:].encode("ascii"))
        (folder / "marker.tmp").write_bytes(b"unfinished switch")
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))
        self.assertFalse(folder.exists())
        self.assertEqual(lib.delete_entries([a])["unchecked"], [])
        self.assertFalse(target.exists())

    def test_seal_unreadable_potentially_shared_original_stops_deletion_with_file_path(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        with mock.patch("whfm.importing.digest_file", side_effect=PermissionError("locked")):
            with self.assertRaisesRegex(LibraryError, "shared_original") as error:
                lib.delete_entries([a])
        self.assertEqual(error.exception.values, {"path": str(target)})
        self.assertEqual({e["id"] for e in lib.state()["entries"]}, {a, b})
        self.assertTrue(target.is_file())

    def test_seal_legacy_unlisted_image_waits_with_the_marker(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        (folder / "import.whfm").write_bytes(folder.name[-32:].encode("ascii"))
        image = lib.archive / "images" / b / ("c" * 32 + "-gr.webp")
        image.parent.mkdir(parents=True)
        image.write_bytes(b"unfinished import")
        lib.open_archive()
        self.assertTrue(folder.exists())
        self.assertTrue(image.exists())
        image.unlink()
        lib.open_archive()
        self.assertFalse(folder.exists())

    def test_seal_unresolved_plan_does_not_clean_unlisted_pictures(self):
        lib = self.library
        a, b, folder, _ = self.interrupted_pair()
        (folder / "destinations.jsonl").unlink()
        other, = [e["id"] for e in lib.state()["entries"] if e["id"] not in (a, b)]
        image = lib.archive / "images" / other / ("a" * 32 + "-gr.webp")
        image.parent.mkdir(parents=True)
        image.write_bytes(b"unfinished import")
        result = lib.delete_entries([other])
        self.assertEqual(result["kept"], [str(image)])
        self.assertEqual(result["unchecked"], [str(folder)])
        self.assertTrue(image.exists())

    def test_seal_unresolved_plan_only_allowed_with_verified_independent_original(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        (folder / "destinations.jsonl").unlink()
        other = Path(next(e for e in lib.state()["entries"] if e["id"] == b)["originals"][0]["path"])
        data = download(target.read_bytes(), 2)
        for condition in ("missing", "damaged", "unreadable"):
            with self.subTest(condition=condition):
                if condition != "missing":
                    other.write_bytes(data)
                    stamp = other.stat().st_mtime_ns
                    if condition == "damaged":
                        other.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                        os.utime(other, ns=(stamp, stamp))

                def blocked(path):
                    if condition == "unreadable" and path == other:
                        raise PermissionError("locked")
                    return digest_file(path)

                with mock.patch("whfm.importing.digest_file", blocked), self.assertRaises(LibraryError) as error:
                    lib.delete_entries([a])
                if condition == "unreadable":
                    self.assertEqual((error.exception.code, error.exception.values), ("shared_original", {"path": str(other)}))
                else:
                    self.assertEqual((error.exception.code, error.exception.values), ("repair_unreadable", {"path": str(folder)}))
                self.assertTrue(target.is_file())
                self.assertEqual({e["id"] for e in lib.state()["entries"]}, {a, b})
        other.write_bytes(data)
        lib.open_archive()
        result = lib.delete_entries([a])
        self.assertEqual((result["deleted"], result["kept"], result["unchecked"]), ([a], [], [str(folder)]))
        self.assertFalse(target.exists())
        self.assertEqual(other.read_bytes(), data)
        self.assertTrue((folder / "import.whfm").is_file())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def legacy_folder(self):
        import uuid
        name = uuid.uuid4().hex
        folder = self.library.archive / (".whfm-import-" + name)
        folder.mkdir()
        (folder / "import.whfm").write_bytes(name.encode("ascii"))
        return folder

    def test_upgrade_legacy_clears_only_the_empty_marker_and_keeps_unlogged_films(self):
        lib = self.library
        for parts in ((), ("0.whfm-part",), ("0.whfm-part", "1.whfm-part")):
            folder = self.legacy_folder()
            for name in parts:
                (folder / name).write_bytes(sample_film("Incomplete")[:300])
            lib.open_archive()
            if parts:
                for name in parts:
                    assert_unverified_part(self, lib, folder / name)
            else:
                self.assertFalse(folder.exists())

    def test_upgrade_legacy_no_journal_recovers_whole_files_and_keeps_unverified_parts(self):
        lib = self.library
        data = sample_gametype("Restore")
        path = self.put(self.local, "Halo3", "GameType", "x.bin", data)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        path.unlink()
        key = lib.state()["entries"][0]["id"]
        for name, copy in (("0.whfm-part", data), ("0.bin.whfm-part", download(data, 7))):
            with self.subTest(name=name):
                for original in (lib.archive / "files" / key).iterdir():
                    original.unlink()
                folder = self.legacy_folder()
                (folder / name).write_bytes(copy)
                lib.open_archive()
                with lib.db() as db:
                    self.assertTrue(lib.holds(db, key))
                assert_unverified_part(self, lib, folder / name)

    def test_upgrade_legacy_missing_zero_gaps_backups_and_replacements_keep_the_evidence(self):
        lib = self.library
        for names in (("1.whfm-part",), ("0.whfm-part", "2.whfm-part"), ("0.whfm-part", "0.old"),
                      ("0.whfm-part", "0.bin.whfm-part"), ("0.whfm-part", "foreign.txt")):
            with self.subTest(names=names):
                folder = self.legacy_folder()
                for name in names:
                    (folder / name).write_bytes(b"uncertain")
                lib.open_archive()
                self.assertTrue((folder / "import.whfm").is_file())
                self.assertTrue(all((folder / name).read_bytes() == b"uncertain" for name in names))

    def test_upgrade_legacy_only_marker_cannot_hide_a_lost_publication(self):
        lib = self.library
        a, b, folder, target = self.interrupted_pair()
        (folder / "destinations.jsonl").unlink()
        (folder / "import.whfm").write_bytes(folder.name[-32:].encode("ascii"))
        lib.open_archive()
        self.assertTrue(folder.is_dir())
        with self.assertRaisesRegex(LibraryError, "repair_unreadable"):
            lib.delete_entries([a])
        self.assertTrue(target.is_file())

    def test_upgrade_legacy_replaced_part_before_cleanup_is_kept(self):
        from whfm import importing
        lib = self.library
        folder = self.legacy_folder()
        part = folder / "0.whfm-part"
        part.write_bytes(sample_gametype("First"))
        replacement = self.root / "replacement"
        replacement.write_bytes(b"replacement")
        recover = importing.Recovery.recover

        def change(recovery, path, *args, **kwargs):
            result = recover(recovery, path, *args, **kwargs)
            if path == part and replacement.exists():
                replacement.replace(part)
            return result

        with mock.patch.object(importing.Recovery, "recover", change):
            lib.open_archive()
        self.assertTrue((folder / "import.whfm").exists())
        self.assertEqual(part.read_bytes(), b"replacement")

    def test_upgrade_legacy_backup_before_or_after_publication_needs_the_logged_copy(self):
        from whfm.transfer import file_identity
        lib = self.library
        data = sample_gametype("Restore")
        self.put(self.local, "Halo3", "GameType", "x.bin", data)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        for published in (False, True):
            with self.subTest(published=published):
                folder = self.legacy_folder()
                part = folder / "0.whfm-part"
                part.write_bytes(data)
                original.write_bytes(b"damaged")
                relative = original.relative_to(lib.archive).as_posix()
                row = [relative, part.stat().st_ino, digest_file(part), [relative, file_identity(original), digest_file(original)]]
                (folder / "destinations.jsonl").write_bytes(json.dumps(row).encode() + b"\n")
                original.rename(folder / "0.old")
                if published:
                    part.rename(original)
                lib.open_archive()
                self.assertEqual(original.read_bytes(), data)
                self.assertFalse(folder.exists())

    def test_upgrade_legacy_keeps_uncommitted_originals_and_replacements(self):
        import uuid
        lib = self.library
        for swapped in (False, True):
            with self.subTest(swapped=swapped):
                folder = self.legacy_folder()
                part = folder / "0.whfm-part"
                part.write_bytes(sample_film("Never committed"))
                raw = digest_file(part)
                target = lib.archive / "files" / str(uuid.uuid4()) / (raw + ".mov")
                target.parent.mkdir(parents=True)
                row = [target.relative_to(lib.archive).as_posix(), part.stat().st_ino, raw]
                (folder / "destinations.jsonl").write_bytes(json.dumps(row).encode() + b"\n")
                part.rename(target)
                if swapped:
                    replacement = self.root / "replacement"
                    replacement.write_bytes(target.read_bytes())
                    replacement.replace(target)
                for _ in range(2):
                    lib.open_archive()
                    self.assertEqual(digest_file(target), raw)
                    self.assertIn({"code": "unlisted_original", "path": str(target)}, lib.scan()["warnings"])
                    self.assertTrue(folder.exists())  # the unregistered legacy destination is still unresolved

    def test_upgrade_legacy_unrelated_missing_original_does_not_pin_an_empty_marker(self):
        lib = self.library
        self.put(self.local, "Halo3", "GameType", "x.bin", sample_gametype("Not shared"))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        Path(lib.state()["entries"][0]["originals"][0]["path"]).unlink()
        folder = self.legacy_folder()
        lib.open_archive()
        self.assertFalse(folder.exists())

    def test_guard_different_download_without_a_working_folder_repairs_the_other_game(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy(registered=False)
        for path in folder.iterdir():
            path.unlink()
        folder.rmdir()
        lib.open_archive()
        original = target.read_bytes()
        result = lib.delete_entries([a])
        self.assertIn(str(target), result["kept"])
        self.assertEqual(target.read_bytes(), original)
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))
        lib.open_archive()
        lib.install(b, "test-profile")
        path, = (self.local / "Halo3ODST/GameType").glob("*.bin")
        self.assertEqual(path.read_bytes(), original)

    def test_guard_unlisted_copy_with_torn_or_missing_journal_blocks_loss(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy(registered=False)
        journal = folder / "destinations.jsonl"
        full = journal.read_bytes()
        for data in (full[:-1], None):
            if data is None:
                journal.unlink()
            else:
                journal.write_bytes(data)
            lib.open_archive()
            with self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
                lib.delete_entries([a])
            self.assertEqual(error.exception.values, {"path": str(folder)})
            self.assertTrue(target.is_file())
        journal.write_bytes(full)
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, a))
            self.assertTrue(lib.holds(db, b))

    def test_guard_unrelated_whole_game_does_not_block_a_locked_original(self):
        lib = self.library
        self.put(self.local, "Halo3", "Map", "a.mvar", sample())
        self.put(self.local, "Halo4", "Map", "b.mvar", sample_game("Halo4"))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        a, b = sorted(lib.state()["entries"], key=lambda e: e["metadata"]["game"])
        first = Path(a["originals"][0]["path"])
        unlink = Path.unlink

        def busy(path, *args, **kwargs):
            if path == first:
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)

        def read(path):
            if path == first:
                raise PermissionError("locked")
            return digest_file(path)

        with mock.patch.object(Path, "unlink", busy), mock.patch("whfm.importing.digest_file", read):
            result = lib.delete_entries([a["id"]])
        self.assertEqual(result["kept"], [str(first)])
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b["id"]))

    def test_guard_rebuild_preserves_unconfirmed_import_images_and_covers(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        self.put(self.local, "Halo3", "Map", "a.mvar", sample())
        key, = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        lib.add_screenshot(key, "recorded.png", PNG)
        stage = importing.Staging(lib.archive, ExitStack())
        paths = [lib.archive / "images" / key / (letter * 32 + "-gr.webp") for letter in ("a", "b")]
        paths.append(lib.archive / "folder-images" / ("c" * 32 + ".webp"))
        for index, path in enumerate(paths):
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(lib.convert_folder_cover(PNG))
            stage.ready.append((part, path, digest_file(part)))
        stage.remember_destinations()
        stage.publish(ExitStack())
        journal = stage.folder / "destinations.jsonl"
        full = journal.read_bytes()
        journal.write_bytes(b"".join(full.splitlines(keepends=True)[:-1]))
        lib.open_archive()
        rebuild(lib)
        self.assertTrue(all(path.is_file() for path in paths))
        self.assertTrue(stage.marker.is_file())
        journal.write_bytes(full)
        lib.open_archive()
        self.assertFalse(any(path.exists() for path in paths))

    def pending_shared_copy(self, registered=True):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        data = sample_gametype("Shared", mode=2)
        paths = [self.put(self.local, game, "GameType", "x.bin", raw)
                 for game, raw in (("Halo3", data if registered else download(data, 1)), ("Halo3ODST", download(data, 2)))]
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        for path in paths:
            path.unlink()
        a, b = sorted(lib.state()["entries"], key=lambda e: e["metadata"]["game"])
        for entry in (a, b):
            Path(entry["originals"][0]["path"]).unlink()
        stage = Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        raw = digest_file(part)
        target = lib.archive / "files" / a["id"] / (raw + ".bin")
        stage.ready.append((part, target, raw))
        stage.remember_destinations()
        stage.publish(ExitStack())
        return a["id"], b["id"], stage.folder, target

    @unittest.skipUnless(sys.platform == "win32", "exclusive Windows file handles")
    def test_strict_locked_journal_or_marker_stops_deletion_before_commit(self):
        import ctypes
        from ctypes import wintypes
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        post = WorkflowTest.served(self)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                           wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        create.restype = wintypes.HANDLE
        for file in ("destinations.jsonl", "import.whfm"):
            path = folder / file
            handle = create(str(path), 0x80000000, 0, None, 3, 0, None)
            self.assertNotEqual(handle, wintypes.HANDLE(-1).value)
            try:
                lib.open_archive()
                revisions = {e["id"]: e["revision"] for e in lib.scan()["entries"]}
                for busy in (False, True):
                    if busy:
                        lib.import_roots.add(lib.archive)
                    try:
                        status, result = post("entry/delete", {"entry_ids": [a], "revisions": revisions, "archive": str(lib.archive)})
                    finally:
                        lib.import_roots.discard(lib.archive)
                    self.assertEqual((status, result.get("error")), (400, "repair_unreadable"))
                    self.assertEqual(result["values"]["path"], str(folder))
                    self.assertTrue(target.is_file())
                    self.assertEqual({e["id"] for e in lib.state()["entries"]}, {a, b})
            finally:
                kernel.CloseHandle(wintypes.HANDLE(handle))
        lib.open_archive()
        lib.delete_entries([a])
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_strict_corrupt_or_partial_journal_cannot_hide_a_published_repair(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        journal = folder / "destinations.jsonl"
        full = journal.read_bytes()
        for data in (b"", full[:-1], full + b"[", b"[]\n", b"null\n", b"{}\n", b"invalid\n",
                     b"x" * 1024 + b"\n", json.dumps(["files/bad", 1, target.stem]).encode() + b"\n"):
            journal.write_bytes(data)
            lib.open_archive()
            # A fully recorded prefix can heal the other game. Test losing its last copy in every case.
            with lib.db() as db:
                for row in db.execute("SELECT relative_path FROM originals WHERE entry_id = ?", (b,)):
                    (lib.archive / row[0]).unlink(missing_ok=True)
            with self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
                lib.delete_entries([a])
            self.assertEqual(error.exception.values, {"path": str(folder)})
            self.assertTrue(target.is_file())
            self.assertEqual(journal.read_bytes(), data)
        journal.write_bytes(full)
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_strict_missing_journal_after_publication_or_unreadable_directory_is_not_an_empty_plan(self):
        lib = self.library
        a, b, folder, target = self.pending_shared_copy()
        journal = folder / "destinations.jsonl"
        iterdir = Path.iterdir

        def denied(path):
            if path == folder:
                raise PermissionError("locked")
            return iterdir(path)

        with mock.patch.object(Path, "iterdir", denied), self.assertRaisesRegex(LibraryError, "repair_unreadable") as error:
            lib.delete_entries([a])
        self.assertEqual(error.exception.values["path"], str(folder))
        journal_data = journal.read_bytes()
        journal.unlink()
        for during_import in (False, True):
            with self.subTest(during_import=during_import):
                if during_import:
                    lib.import_roots.add(lib.archive)
                try:
                    with self.assertRaisesRegex(LibraryError, "repair_unreadable") as missing:
                        lib.delete_entries([a])
                    self.assertEqual(missing.exception.values["path"], str(folder))
                finally:
                    lib.import_roots.discard(lib.archive)
        journal.write_bytes(journal_data)
        lib.open_archive()
        self.assertTrue(target.is_file())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_strict_sequential_deletions_also_report_the_shared_copy_the_second_time(self):
        a, b, _, target = self.pending_shared_copy(registered=False)
        self.assertIn(str(target), self.library.delete_entries([a])["kept"])
        self.assertIn(str(target), self.library.delete_entries([b])["kept"])
        expected = sample_gametype("Shared", mode=2)
        self.assertEqual(target.read_bytes(), expected)
        for _ in range(2):
            self.library.open_archive()
            state = self.library.scan()
            self.assertEqual(state["entries"], [])
            self.assertEqual(target.read_bytes(), expected)
            self.assertIn({"code": "unlisted_original", "path": str(target)}, state["warnings"])

    def test_hotfix_deleting_one_game_preserves_a_shared_pending_repair(self):
        lib = self.library
        a, b, _, target = self.pending_shared_copy(registered=False)
        result = lib.delete_entries([a])
        self.assertIn(str(target), result["kept"])
        self.assertEqual(target.read_bytes(), sample_gametype("Shared", mode=2))
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, b))

    def test_service_published_copy_recovers_every_game_with_matching_originals(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        data = sample_gametype("Shared", mode=2)
        paths = [self.put(self.local, game, "GameType", "shared.bin", raw)
                 for game, raw in (("Halo3", download(data, 4)), ("Halo3ODST", data))]
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        for path in paths:
            path.unlink()
        entries = lib.state()["entries"]
        for entry in entries:
            Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
        key = next(e["id"] for e in entries if e["metadata"]["game"] == "Halo3")
        digest = hashlib.sha256(data).hexdigest()
        target = lib.archive / "files" / key / (digest + ".bin")
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        stage.ready.append((part, target, digest))
        stage.remember_destinations()
        stage.publish(ExitStack())
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(all(lib.holds(db, entry["id"]) for entry in entries))
        self.assertFalse(stage.folder.exists())

    def test_recovery_shared_halo3_and_odst_bytes_repair_both_catalog_paths(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        shared = sample_gametype("Shared", mode=2)
        paths = [self.put(self.local, game, "GameType", "shared.bin", shared) for game in ("Halo3", "Halo3ODST")]
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        for path in paths:
            path.unlink()
        a, b = [Path(e["originals"][0]["path"]) for e in lib.state()["entries"]]
        self.assertNotEqual(a.parent, b.parent)
        self.assertEqual(a.name, b.name)
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    a.unlink()
                    b.write_bytes(b"damaged")
                stage = Staging(lib.archive, ExitStack())
                (stage.folder / "0.whfm-part").write_bytes(shared)
                lib.open_archive()
                self.assertEqual(a.read_bytes(), shared)
                self.assertEqual(b.read_bytes(), shared)
                assert_known_part_gone(self, lib, stage.folder / "0.whfm-part")

    def test_every_variant_goes_back_only_into_its_own_games_folder(self):
        shared = sample_gametype("Shared", mode=2)  # the same bytes as a game type of Halo 3 and of ODST
        placed = [self.put(self.local, "HaloReach", "Map", "reach.mvar", sample_game("HaloReach")), self.put(self.local, "Halo4", "GameType", "four.bin", sample_game("Halo4", "gametype")),
                  self.put(self.local, "Halo2A", "Map", "anniversary.mvar", sample_game("Halo2A", map_id=15050)), self.put(self.local, "Halo2", "GameType", "classic.bin", sample_halo2()),
                  self.put(self.local, "Halo3", "GameType", "three.bin", shared), self.put(self.local, "Halo3ODST", "GameType", "odst.bin", shared),
                  self.put(self.temporary, "HaloReach", "Movie", "asq_reach.mov", sample_game_film("HaloReach")), self.put(self.temporary, "Halo3ODST", "Movie", "asq_odst.mov", sample_game_film("Halo3ODST"))]
        state = self.library.scan()
        self.assertEqual(len({source["metadata"]["digest"] for source in state["sources"]}), 8)  # the shared one is two variants
        self.library.archive_sources([source["id"] for source in state["sources"]])
        self.library.transfer.thread.join(10)
        entries = self.library.state()["entries"]
        self.assertEqual(len(entries), 8)
        expected = {}
        for entry in entries:
            expected[entry["id"]] = (entry["metadata"]["game"], (self.library.archive / entry["originals"][0]["relative_path"]).read_bytes())
        for path in placed:
            path.unlink()
        folder_of = {"map": "Map", "gametype": "GameType", "film": "Movie"}

        def check(base):
            for entry in entries:
                game, data = expected[entry["id"]]
                kind = entry["metadata"]["kind"]
                folder = (self.temporary if kind == "film" else base) / game / folder_of[kind]
                self.assertIn(data, [path.read_bytes() for path in folder.iterdir()], (game, kind))
            self.assertEqual(len(self.files()), 8)
        for entry in entries:
            self.library.install(entry["id"], "test-profile")
            if entry["metadata"]["kind"] == "film":
                self.library.transfer.thread.join(10)
        check(self.local)
        for path in self.files():
            (self.mcc / path).unlink()
        self.library.install_batch([entry["id"] for entry in entries], "temporary")
        self.library.transfer.thread.join(10)
        self.assertEqual({result["status"] for result in self.library.transfer.snapshot()["results"]}, {"installed"})
        check(self.temporary)
        self.assertTrue(all(path.name.startswith("asq") for path in self.temporary.rglob("*.mvar")))
        state = self.library.scan()
        self.assertEqual(state["game_counts"]["temporary"]["HaloReach"], {"map": 1, "gametype": 0, "film": 1})
        self.assertEqual((state["game_counts"]["temporary"]["Halo2"], state["folder_counts"]["temporary"]), ({"gametype": 1}, {"map": 0, "gametype": 1, "film": 0}))
        result = self.library.delete_archived_files([source["id"] for source in state["sources"]])
        self.assertEqual((len(result["moved"]), result["stayed"], self.files()), (8, 0, []))

    def test_the_limit_of_50_holds_only_for_halo_3(self):
        for index in range(50):
            self.put(self.local, "HaloReach", "Map", f"{index}.mvar", sample_game("HaloReach", name=f"Reach {index}"))
            self.put(self.local, "Halo3", "Map", f"{index}.mvar", sample(f"Three {index}"))
        new = [self.put(self.temporary, "HaloReach", "Map", "new.mvar", sample_game("HaloReach", name="New")), self.put(self.temporary, "Halo3", "Map", "new.mvar", sample("New"))]
        ids = [source["id"] for source in self.library.scan()["sources"] if source["path"] in map(str, new)]
        self.library.archive_sources(ids)
        reach, three = (next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["game"] == game) for game in ("HaloReach", "Halo3"))
        self.assertEqual([group["kind"] for group in self.library.preview_install_batch([reach, three], "test-profile")["full"]], ["map"])
        self.library.install_batch([reach, three], "test-profile")
        self.library.transfer.thread.join(10)
        self.assertEqual({result["entry_id"]: result["status"] for result in self.library.transfer.snapshot()["results"]}, {reach: "installed", three: "rejected"})
        self.assertEqual(len(list((self.local / "HaloReach" / "Map").iterdir())), 51)
        with self.assertRaisesRegex(LibraryError, "target_full"):
            self.library.install(three, "test-profile")

    def test_a_reclaimer_playlist_does_not_find_maps_of_other_games(self):
        self.put(self.local, "HaloReach", "Map", "a.mvar", sample_game("HaloReach", name="Only in Reach"))
        self.put(self.local, "Halo3", "Map", "b.mvar", sample("In Halo 3"))
        names = self.library.scan()["names"]["maps"]
        self.assertEqual((names.get("only in reach"), names.get("in halo 3")), (None, "mcc"))


class ParserTest(unittest.TestCase):
    def test_documented_metadata_and_unknown_date(self):
        result = parse_variant(sample("Mint Ruins ¤", "₄ever"))
        self.assertEqual(result["name"], "Mint Ruins ¤")
        self.assertEqual(result["description"], "₄ever")
        self.assertEqual(result["author_field"], "Bungie")
        self.assertEqual(result["xuid"], "00090123456789ab")
        self.assertEqual(result["variant_date"], "2026-08-30T10:53:31+00:00")
        # Date and creator ID each stand on their own: the bits in front of them decide nothing, and one does not need the other.
        for data, xuid in ((sample(marker=23), "00090123456789ab"), (sample(marker=0), "00090123456789ab"),
                           (sample(xuid=0xE000000000000000), None), (sample(xuid=0, marker=63), None)):
            result = parse_variant(data)
            self.assertEqual((result["name"], result["xuid"], result["variant_date"]), ("Test map", xuid, "2026-08-30T10:53:31+00:00"))

    def test_a_date_of_zero_is_no_date(self):
        empty = parse_variant(sample("No date", stamp=0))
        self.assertEqual((empty["name"], empty["xuid"], empty["variant_date"]), ("No date", "00090123456789ab", None))
        gametype = parse_variant(sample_gametype("No date", stamp=0), "gametype")
        self.assertEqual((gametype["name"], gametype["variant_date"]), ("No date", None))

    def test_identity_keeps_complete_chunks_and_ignores_a_zero_rest(self):
        original = sample()
        parsed = parse_variant(original)
        padding = bytes((-len(original)) % 16)
        self.assertEqual(parse_variant(original + padding)["digest"], parsed["digest"])
        self.assertEqual(parse_variant(original + bytes(562))["digest"], parsed["digest"])  # a zero rest of any length
        with_fsm = parse_variant(original + FSM)
        self.assertTrue(with_fsm["unknown_trailer"])
        for same in (original + FSM, original + FSM + bytes(562), download(original, 1), download(original, 2) + bytes(9)):  # MCC's download block
            self.assertEqual((parse_variant(same)["digest"], content_digest(same), is_download(same)), (parsed["digest"], parsed["digest"], True))
        self.assertEqual((parsed["digest"], is_download(original), is_download(original + bytes(9))), (hashlib.sha256(original).hexdigest(), False, False))
        self.assertNotEqual(parse_variant(original + FSM + b"\x01")["digest"], with_fsm["digest"])  # any other rest counts
        other = chunk(b"abcd", b"something", 1, 1)  # and any other chunk, wherever the download block stands
        self.assertEqual(len({content_digest(data) for data in (original, original + other, original + other + b"\x01")}), 3)
        self.assertEqual(len({content_digest(data) for data in (original + other, original + other + FSM, original + FSM + other + bytes(5))}), 1)
        unread = chunk(b"_blf", bytes(36), 1, 2) + chunk(b"zzzz", b"a layout WHFM does not read", 7, 7) + chunk(b"_eof", bytes(5), 1, 1)
        self.assertEqual(parse_variant(unread + bytes(99))["digest"], parse_variant(download(unread, 3))["digest"])
        self.assertEqual(content_digest(b"no container" + FSM), hashlib.sha256(b"no container" + FSM).hexdigest())
        self.assertNotEqual(parse_variant(original + b"\x00\x01")["digest"], parsed["digest"])
        self.assertNotEqual(parse_variant(sample(description="Changed"))["digest"], parsed["digest"])
        truncated = original[:-3]
        result = parse_variant(truncated)
        self.assertEqual(result["digest"], hashlib.sha256(truncated).hexdigest())
        self.assertEqual(result["metadata_status"], "unknown")

    def test_map_variants_from_the_xbox_360_are_read(self):
        data = sample_old_map("Trial Ridge", "Örtchen", "Old Player", stamp=1204422120, map_id=400)
        result = parse_variant(data)
        self.assertEqual({key: result[key] for key in ("kind", "name", "description", "author_field", "xuid", "variant_date", "map_id", "metadata_status", "unknown_trailer")},
                         {"kind": "map", "name": "Trial Ridge", "description": "Örtchen", "author_field": "Old Player", "xuid": "00090123456789ab",
                          "variant_date": "2008-03-02T01:42:00+00:00", "map_id": 400, "metadata_status": "read", "unknown_trailer": False})
        self.assertEqual(said(MapNames().resolve(result), "en"), "Sandtrap")
        end = data.index(b"_eof") + 17
        self.assertEqual(result["digest"], hashlib.sha256(data[:end]).hexdigest())  # as every variant: up to _eof
        self.assertEqual(parse_variant(download(data[:end], 1))["digest"], result["digest"])
        bare = parse_variant(sample_old_map(author="", xuid=0, stamp=0))
        self.assertEqual((bare["metadata_status"], bare["author_field"], bare["xuid"], bare["variant_date"]), ("read", "", None, None))

    def test_texts_of_a_header_end_at_their_full_length(self):
        """A name holds 32 characters, a description 128 and an author 16, up to a zero or without one. A small package once
        brought maps with descriptions of 15 MB, and every answer carried them."""
        full = sample("N" * 32, "D" * 128, author="A" * 16)
        for text in ("N" * 32, "D" * 128, "A" * 16):
            full = full.replace(text.encode("utf-16-be") + b"\0\0", text.encode("utf-16-be")).replace(text.encode() + b"\0", text.encode())
        size = len(full) - 144 - 17 + 4
        full = full[:128] + struct.pack(">4sI", b"mvar", len(full) - 128 - 17) + full[136:]
        result = parse_variant(full)
        self.assertEqual((result["name"], result["description"], result["author_field"], result["xuid"], result["metadata_status"]),
                         ("N" * 32, "D" * 128, "A" * 16, "00090123456789ab", "read"), size)
        for data in (sample("N" * 100_000), sample(description="D" * 15_000_000), sample(author="A" * 1_000_000)):
            result = parse_variant(data)
            self.assertLessEqual((len(result["name"]), len(result["description"]), len(result["author_field"])), (32, 128, 16))
            self.assertLess(len(json.dumps(result)), 3000)
        playlist = parse_reclaimer(json.dumps({"name": "Long", "games": [{"map": "M" * 500, "game": "G"}] * 50_000}).encode(), "playlist")
        self.assertEqual((len(playlist["rotation"]), len(playlist["rotation"][0]["map"])), (1000, 200))

    def test_a_name_of_halo_2_can_fill_its_field(self):
        full = bytearray(sample_halo2("N" * 32))
        struct.pack_into("<I", full, 68, 2)
        result = parse_game_variant(bytes(full), "gametype", "Halo2")
        self.assertEqual((result["name"], result["mode"], result["metadata_status"]), ("N" * 32, 2, "read"))

    def test_a_damaged_or_foreign_old_map_stays_an_unknown_format(self):
        good, unknown = sample_old_map(), {"name": "", "description": "", "xuid": None, "variant_date": None, "map_id": None, "metadata_status": "unknown"}
        start = good.index(b"_cmp") + 17
        packed = bytearray(good)
        packed[start + 20] ^= 0xFF  # a byte inside the compressed part
        cut = bytearray(good)
        cut[start + 30:good.index(b"_eof")] = bytes(good.index(b"_eof") - start - 30)
        cases = {"a changed byte": bytes(packed), "a cut stream": bytes(cut), "unpacks to more": sample_old_map(unpacked=57505), "unpacks to far more": sample_old_map(unpacked=60_000_000),
                 "unpacks to less": sample_old_map(unpacked=57503), "another size named": good[:start - 4] + struct.pack(">I", 57505) + good[start:], "no map variant": sample_old_map(kind=9),
                 "a map variant outside only": sample_old_map(inner={"kind": 9}), "a map variant inside only": sample_old_map(kind=9, inner={"kind": 10})}
        for field, value in (("name", "Other"), ("description", "Other"), ("map_id", 401), ("xuid", 0x0009000000000001), ("stamp", 1)):
            cases[f"another {field} inside"] = sample_old_map(inner={field: value})
        cases["two creators that are no Xbox ID"] = sample_old_map(xuid=1, inner={"xuid": 2})
        cases["two dates out of range"] = sample_old_map(stamp=1 << 40, inner={"stamp": 1 << 41})
        for name, data in cases.items():
            result = parse_variant(data)
            self.assertEqual({key: result[key] for key in unknown}, unknown, name)
            self.assertEqual(result["raw_digest"], hashlib.sha256(data).hexdigest(), name)
        self.assertEqual(parse_variant(sample_old_map(inner={"author": "Other"}))["metadata_status"], "read")  # the author does not decide

    def test_game_types_read_the_mode_and_the_shifted_header(self):
        data = sample_gametype("MODE Q", "Test score rules", mode=10, xuid=0x0009000000000d44, author="File Author", marker=0b001000)
        result = parse_variant(data, "gametype")
        self.assertEqual({key: result[key] for key in ("kind", "mode", "name", "description", "author_field", "xuid", "variant_date", "metadata_status")},
                         {"kind": "gametype", "mode": 10, "name": "MODE Q", "description": "Test score rules", "author_field": "File Author",
                          "xuid": "0009000000000d44", "variant_date": "2026-08-30T10:53:31+00:00", "metadata_status": "read"})
        unknown_creator = parse_variant(sample_gametype(xuid=0xE000000000000000), "gametype")
        self.assertIsNone(unknown_creator["xuid"])  # creator unknown without the 0x0009 prefix
        self.assertEqual(unknown_creator["variant_date"], "2026-08-30T10:53:31+00:00")  # the date stands on its own
        self.assertEqual(parse_variant(sample(), "gametype")["kind"], "map")  # the chunk decides, not the folder
        self.assertEqual(parse_variant(data, "map")["kind"], "gametype")
        self.assertEqual(parse_variant(b"unknown", "gametype")["kind"], "gametype")

    def test_films_read_the_header_contract(self):
        started = int(datetime(2026, 9, 26, 3, 37, 58, tzinfo=timezone.utc).timestamp())
        data = sample_film("$GT_INFECT", "$GT_INFECT on Construct, Saturday", xuid=0x0009000000000A01, started=started,
                           players=("Player One 01", "", "SecondPlayer", "", "ThirdPlayer003"), data=b"z" * 3000)
        result = parse_film(data[:HEADER_SIZE], len(data))
        keys = ("kind", "metadata_status", "name", "description", "xuid", "variant_date", "length_seconds", "base_map", "players", "size")
        self.assertEqual({key: result[key] for key in keys},
                         {"kind": "film", "metadata_status": "read", "name": "$GT_INFECT", "description": "$GT_INFECT on Construct, Saturday",
                          "xuid": "0009000000000a01", "variant_date": "2026-09-26T03:37:58+00:00", "length_seconds": 277,
                          "base_map": "construct", "players": ["Player One 01", "SecondPlayer", "ThirdPlayer003"], "size": len(data)})
        self.assertIsNone(parse_film(sample_film(xuid=0xE000000000000001), len(data))["xuid"])  # creator unknown without 0x0009
        ends = data.index(b"flmd") + 12 + 3000  # the length of flmd names this place; the file goes on a little
        self.assertEqual([parse_film(data[:HEADER_SIZE], size)["metadata_status"] for size in (ends, ends - 1, HEADER_SIZE)], ["read", "unknown", "unknown"])  # cut off
        for film, read in ((data, parse_film), (sample_game_film("HaloReach"), lambda head, size: parse_game_film(head, size, "HaloReach"))):
            for length, status in ((0, "unknown"), (1, "unknown"), (11, "unknown"), (12, "read")):  # the length counts its own 12-byte header
                odd = bytearray(film)
                struct.pack_into("<I", odd, film.index(b"flmd") + 4, length)
                self.assertEqual(read(bytes(odd), len(odd))["metadata_status"], status, length)
        changed = bytearray(data)
        changed[48 + 8:48 + 10] = struct.pack(">H", 8)  # another chdr version
        for other in (data[:5000], bytes(changed), data.replace(b"flmd", b"flmx", 1), sample(), b"not a film"):
            self.assertEqual(parse_film(other, len(other))["metadata_status"], "unknown")

    def test_unknown_files_remain_archivable_and_modes_keep_their_names(self):
        result = parse_variant(b"unknown .mvar format")
        self.assertEqual(result["metadata_status"], "unknown")
        en, de = whfm_texts.TEXTS["en"], whfm_texts.TEXTS["de"]
        # Base modes 1-10 keep their English Halo 3 names in both languages; other values show their number.
        modes = {f"mode_{mode}" for mode in range(1, 11)}
        self.assertEqual({key: en[key] for key in modes}, {key: de[key] for key in modes})
        self.assertEqual((en["mode_2"], en["mode_10"]), ("Slayer", "Infection"))
        self.assertIn("{mode}", en["mode_unknown"])
        self.assertIn("{mode}", de["mode_unknown"])
        # Base mode 12 matches MCC's shipped gun_game_* game types.
        self.assertEqual((en["mode_12"], de["mode_12"]), ("Gun Game", "Gun Game"))
        # Beyond the film limit one film disappeared; which one was not checked, so no text names it.
        for text in (en["over_limit_warning"], en["over_limit_confirm_film"]):
            self.assertNotIn("oldest", text)
            self.assertIn("which one has not been checked", text)
        for text in (de["over_limit_warning"], de["over_limit_confirm_film"]):
            self.assertNotIn("ältesten", text)
            self.assertIn("welchen, ist nicht geprüft", text)



def old_identity(data, blocks):
    """The rule up to 0.19: a complete chunk after _eof counted, so every download was a variant of its own."""
    end = whfm_parser.complete_blocks_after(data, blocks[-1][1] + blocks[-1][2])
    return hashlib.sha256(data if any(data[end:]) else data[:end]).hexdigest()


class DoublesTest(unittest.TestCase):
    """Entries of the same variant from before 0.20.0 become one, and every way of stopping leaves a complete library."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-doubles-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc = self.root / "MCC"
        self.maps = self.mcc / "LocalFiles" / "test-profile" / "Halo3" / "Map"
        self.maps.mkdir(parents=True)
        self.archive = self.root / "Archive"

    def library(self):
        """WHFM started: a new Library on the same state folder."""
        return Library(self.root / "state")

    def old_library(self):
        """A library as 0.19 left it. Castle: three entries (a download, the map itself, another download) with own texts,
        folders and screenshots; Maze: two downloads; Single: one download; Other: untouched by all this."""
        castle, maze = sample("Castle"), sample("Maze", description="Another map")
        self.files = {"castle-1": download(castle, 1), "castle-2": castle, "castle-3": download(castle, 3) + bytes(8),
                      "maze-1": download(maze, 1), "maze-2": download(maze, 2), "single": download(sample("Single"), 5), "other": sample("Other")}
        with mock.patch("whfm.parser.identity", old_identity):
            library = self.library()
            library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.archive), "keep_originals": True, "language": "en"})
            self.ids = {}
            for day, (name, data) in enumerate(self.files.items(), 1):
                (self.maps / f"{name}.mvar").write_bytes(data)
                source = next(source for source in library.scan()["sources"] if source["filename"] == f"{name}.mvar")
                self.ids[name] = library.archive_sources([source["id"]])["entry_ids"][0]
                with library.db() as db:
                    db.execute("UPDATE entries SET archived_at = ? WHERE id = ?", (f"2026-10-{day:02d}T10:00:00+00:00", self.ids[name]))
            self.assertEqual(len(set(self.ids.values())), 7)
            blue, red, wide = picture((40, 30)), picture((30, 40)), picture((90, 20))
            for name, shots in (("castle-1", (blue, red)), ("castle-2", (wide, blue)), ("castle-3", (picture((10, 90)),)), ("maze-2", (red,))):
                for index, data in enumerate(shots):
                    library.add_screenshot(self.ids[name], f"{name}-{index}.png", data)
            second = [shot["id"] for shot in self.entry(library, "castle-2")["screenshots"]]
            library.order_screenshots(self.ids["castle-2"], second[::-1])
            for name in ("Forts", "Mazes"):
                library.create_folder("map", name)
            folders = {folder["name"]: folder["id"] for folder in library.state()["folders"]}
            library.move_to_folder([self.ids["castle-2"]], folders["Forts"])
            library.move_to_folder([self.ids["castle-3"], self.ids["maze-2"]], folders["Mazes"])
            library.edit_entry(self.ids["castle-1"], {"display_name": "", "creator": "Me", "notes": "first note"})
            library.edit_entry(self.ids["castle-2"], {"display_name": "My castle", "creator": "Me", "notes": "second note"})
            library.label_entries([self.ids["castle-1"], self.ids["castle-2"]], name="Both")
            library.label_entries([self.ids["castle-3"], self.ids["maze-2"]], name="From the others")
            library.edit_entry(self.ids["castle-3"], {"display_name": "Third name", "creator": "Someone", "notes": "first note"})
            with library.db() as db:
                db.execute("DELETE FROM library_info")
        return library

    def entry(self, library, name):
        return next(entry for entry in library.state()["entries"] if entry["id"] == self.ids[name])

    def test_map_versions_merge_keeps_oldest_or_inherits_membership_and_references(self):
        old = self.old_library()
        ids = self.ids
        old.change_versions("assign", entry_ids=[ids["castle-1"], ids["single"]], name="Keep")
        old.change_versions("assign", entry_ids=[ids["castle-2"], ids["maze-2"], ids["other"]], name="Later")
        later = next(g["id"] for g in old.state()["version_groups"] if g["name"] == "Later")
        old.change_versions("update", group_id=later, changes={
            ids["other"]: {"designation": ["", "Child"], "parent_id": [None, ids["maze-2"]]},
            ids["maze-2"]: {"designation": ["", "Maze"], "parent_id": [None, ids["castle-2"]]}})
        merged = self.library()
        self.assert_merged(merged)
        members = {v["entry_id"]: (group["name"], v["designation"], v["parent_id"])
                   for group in merged.state()["version_groups"] for v in group["members"]}
        self.assertEqual(members[ids["castle-1"]], ("Keep", "", None))
        self.assertEqual(members[ids["maze-1"]], ("Later", "Maze", None))
        self.assertEqual(members[ids["other"]], ("Later", "Child", ids["maze-1"]))
        self.assertEqual(len(members), 4)

    def test_merging_ratings_keeps_the_oldest_or_inherits_the_first_available(self):
        old = self.old_library()
        old.config.update(show_ratings=True, half_stars=True)  # saving settings would already reopen and merge
        for name, value in (("castle-1", 1), ("castle-2", 7), ("maze-2", 10)):
            old.rate_entry(self.ids[name], value)
        merged = self.library()
        self.assert_merged(merged)
        self.assertEqual(self.entry(merged, "castle-1")["rating"], 1)
        self.assertEqual(self.entry(merged, "maze-1")["rating"], 10)
        with merged.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entry_ratings").fetchone()[0], 2)

    def contents(self):
        """Everything a stop must not touch: all rows, and every file they name with its content."""
        with closing(sqlite3.connect(self.archive / "catalog.sqlite3")) as db:
            tables = ("entries", "originals", "sources", "installations", "screenshots", "screenshot_variants", "screenshot_order", "folders", "entry_folders", "entry_labels", "entry_ratings", "version_groups", "map_versions", "library_info")
            rows = {table: sorted(map(str, db.execute(f"SELECT * FROM {table}"))) for table in tables}
            paths = [path for query in ("SELECT relative_path FROM originals", "SELECT relative_path FROM screenshot_variants", "SELECT thumbnail_path FROM screenshots")
                     for path, in db.execute(query)]
        rows["sources"] = [row.rsplit(", ", 1)[0] for row in rows["sources"]]  # without the time it was last seen
        return rows, {path: hashlib.sha256((self.archive / path).read_bytes()).hexdigest() for path in paths}

    def assert_merged(self, library):
        entries = {entry["id"]: entry for entry in library.state()["entries"]}
        self.assertEqual(library.state()["merge_problem"], "")
        self.assertEqual(set(entries), {self.ids[name] for name in ("castle-1", "maze-1", "single", "other")})  # the oldest of each stays
        castle, maze = entries[self.ids["castle-1"]], entries[self.ids["maze-1"]]
        self.assertEqual((castle["digest"], castle["metadata"]["digest"]), (hashlib.sha256(sample("Castle")).hexdigest(),) * 2)
        self.assertEqual(entries[self.ids["single"]]["digest"], hashlib.sha256(sample("Single")).hexdigest())
        self.assertEqual(castle["archived_at"], "2026-10-01T10:00:00+00:00")
        self.assertEqual({(self.archive / original["relative_path"]).read_bytes() for original in castle["originals"]},
                         {self.files[name] for name in ("castle-1", "castle-2", "castle-3")})
        self.assertEqual({(self.archive / original["relative_path"]).read_bytes() for original in maze["originals"]}, {self.files["maze-1"], self.files["maze-2"]})
        # Own pictures first, then the others' in their order; the blue one was there twice, byte for byte.
        self.assertEqual([shot["filename"] for shot in castle["screenshots"]], ["castle-1-0.png", "castle-1-1.png", "castle-2-0.png", "castle-3-0.png"])
        self.assertEqual([shot["filename"] for shot in maze["screenshots"]], ["maze-2-0.png"])
        for entry in entries.values():
            for shot in entry["screenshots"]:
                self.assertEqual(set(shot["variants"]), {"gr", "960", "480", "original"})
                for size in ("gr", "960", "480", "original"):
                    path = library.screenshot_path(shot["id"], size)
                    self.assertEqual((path.parent.name, path.is_file()), (entry["id"], True))
        self.assertEqual((castle["display_name"], castle["creator"]), ("My castle", "Me"))
        self.assertEqual(castle["notes"], "first note\n\nsecond note\n\nOther name: Third name\n\nOther creator: Someone\n\nOther folder: Mazes")
        folders = {folder["id"]: folder["name"] for folder in library.state()["folders"]}
        self.assertEqual((folders[castle["folder_id"]], folders[maze["folder_id"]]), ("Forts", "Mazes"))
        labels = {label["id"]: (label["name"], label["count"]) for label in library.state()["labels"]}
        self.assertEqual(sorted(labels[label_id] for label_id in castle["label_ids"]), [("Both", 1), ("From the others", 2)])  # the labels of all three
        self.assertEqual([labels[label_id] for label_id in maze["label_ids"]], [("From the others", 2)])
        self.assertEqual({Path(item["path"]).name for item in castle["sources"]}, {f"castle-{number}.mvar" for number in (1, 2, 3)})
        self.assertEqual({Path(item["path"]).name for item in castle["installations"]}, {f"castle-{number}.mvar" for number in (1, 2, 3)})
        gone = [name for name in self.ids if self.ids[name] not in entries]
        self.assertEqual([(base, name) for base in ("files", "images") for name in gone if (self.archive / base / self.ids[name]).exists()], [])
        self.assertEqual(list(self.archive.rglob("*.part")), [])
        with closing(sqlite3.connect(self.archive / doubles.BACKUP)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entries").fetchone()[0], 7)
        with library.db() as db:
            self.assertEqual((db.execute("SELECT COUNT(*) FROM merged_folders").fetchone()[0], db.execute("PRAGMA foreign_key_check").fetchall()), (0, []))

    def test_entries_of_the_same_variant_become_one_without_losing_anything(self):
        self.old_library()
        library = self.library()
        self.assert_merged(library)
        with library.db() as db:
            indexed = db.execute("""SELECT s.id FROM screenshots s JOIN screenshot_thumbnails t
                ON s.id=t.shot_id AND s.thumbnail_path=t.path JOIN screenshot_previews p ON p.shot_id=s.id""")
            self.assertEqual(len(set(row["id"] for row in indexed)), 5)
        with mock.patch("whfm.doubles.make_plan", side_effect=AssertionError("planned again")):
            self.assert_merged(self.library())  # only once

    def test_a_stop_at_any_point_leaves_a_complete_library_and_the_next_start_goes_on(self):
        class Stopped(Exception):
            pass

        def nth(name, number, before=True):
            """Fails at the number-th call of this step, before or after its work."""
            real, calls = getattr(doubles, name), []

            def step(*args, **kwargs):
                calls.append(1)
                if before and len(calls) == number:
                    raise Stopped("stopped here")
                result = real(*args, **kwargs)
                if len(calls) == number:
                    raise Stopped("stopped here")
                return result
            return mock.patch.object(doubles, name, step)
        self.old_library()
        before = self.contents()
        stops = [nth("back_up", 1), nth("copy_checked", 1), nth("copy_checked", 4, before=False), nth("copy_files", 2, before=False),
                 nth("fingerprint", 2), nth("move_rows", 1, before=False), nth("move_rows", 2, before=False)]
        stored = lambda contents: ({table: rows for table, rows in contents[0].items() if table not in ("sources", "installations")}, contents[1])
        for index, stop in enumerate(stops):
            just_before = self.contents()
            with stop:
                library = self.library()
                self.assertEqual(library.state()["merge_problem"], "stopped here", index)
                self.assertEqual(self.contents(), just_before, index)
                self.assertEqual(len(library.scan()["entries"]), 7, index)  # it works on; a refresh only notes where files were seen
                self.assertEqual(stored(self.contents()), stored(before), index)
        kept = self.archive / "files" / self.ids["castle-1"]
        (kept / ("half.mvar." + "a" * 32 + ".part")).write_bytes(b"cut off")  # as a power cut leaves it
        with nth("clean_up", 1), self.assertRaises(Stopped):  # after the transaction: the new state stands already
            doubles.merge(self.archive, whfm_library.connect)
        self.assertEqual(len(self.contents()[0]["entries"]), 4)
        self.assertTrue((self.archive / "files" / self.ids["castle-2"]).is_dir())
        self.assert_merged(self.library())

    def test_an_old_file_goes_only_while_its_copy_is_intact(self):
        self.old_library()
        with mock.patch.object(doubles, "clean_up"):
            self.library()  # merged, the old folders are still there
        name = hashlib.sha256(self.files["castle-2"]).hexdigest() + ".mvar"
        old, copy = (self.archive / "files" / self.ids[entry] / name for entry in ("castle-2", "castle-1"))
        copy.write_bytes(b"damaged")
        self.assertEqual(self.library().state()["merge_problem"], "")
        self.assertEqual(old.read_bytes(), self.files["castle-2"])  # now the only good one
        self.assertFalse((self.archive / "files" / self.ids["castle-3"]).exists())  # the others are done
        copy.write_bytes(old.read_bytes())
        self.assert_merged(self.library())

    def test_a_file_that_changes_while_merging_stops_it(self):
        self.old_library()
        before, real = self.contents()[0], doubles.make_plan
        original = self.archive / "files" / self.ids["castle-3"] / (hashlib.sha256(self.files["castle-3"]).hexdigest() + ".mvar")

        def plan_then_change(db, archive):
            groups = real(db, archive)
            original.write_bytes(b"changed after the check")
            return groups
        with mock.patch.object(doubles, "make_plan", plan_then_change):
            self.assertIn("changed", self.library().state()["merge_problem"])
        self.assertEqual(self.contents()[0], before)
        original.write_bytes(self.files["castle-3"])
        self.assert_merged(self.library())

    def test_every_copy_is_on_the_disk_before_an_old_file_goes(self):
        self.old_library()
        events, real_sync, real_unlink, real_rename = [], os.fsync, Path.unlink, Path.rename
        in_library = lambda path: Path(path).parent.parent.name in ("files", "images")
        with mock.patch.object(doubles.os, "fsync", lambda number: (events.append("synced"), real_sync(number))), \
                mock.patch.object(Path, "rename", lambda path, target: (in_library(path) and events.append("named"), real_rename(path, target))[1]), \
                mock.patch.object(Path, "unlink", lambda path, missing_ok=False: (in_library(path) and path.exists() and events.append("deleted"), real_unlink(path, missing_ok))[1]):
            self.assert_merged(self.library())
        copies = events.count("named")
        self.assertGreater(copies, 5)
        self.assertEqual(events[:2 * copies], ["synced", "named"] * copies)  # each copy first, and all of them before the first deletion
        self.assertEqual(set(events[2 * copies:]), {"deleted"})

    def test_a_failed_merge_belongs_to_its_own_library(self):
        self.old_library()
        with mock.patch.object(doubles, "copy_files", side_effect=OSError("disk full")):
            library = self.library()
        self.assertEqual(library.state()["merge_problem"], "disk full")
        self.assertEqual(library.save_settings({"archive_root": str(self.root / "Another")})["merge_problem"], "")
        self.assertEqual(library.save_settings({"archive_root": str(self.archive)})["merge_problem"], "disk full")

    def test_the_backup_is_the_state_before_the_first_attempt(self):
        self.old_library()
        with mock.patch.object(doubles, "copy_files", side_effect=OSError("disk full")):
            self.library().edit_entry(self.ids["other"], {"display_name": "Changed later"})
        self.assert_merged(self.library())
        with closing(sqlite3.connect(self.archive / doubles.BACKUP)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entries WHERE display_name = 'Changed later'").fetchone()[0], 0)

    def test_an_entry_whose_original_is_missing_or_changed_stays_as_it_is(self):
        self.old_library()
        original = lambda name: self.archive / "files" / self.ids[name] / (hashlib.sha256(self.files[name]).hexdigest() + ".mvar")
        original("castle-3").unlink()
        original("maze-2").write_bytes(b"changed on disk")
        before = self.contents_of("castle-1", "castle-2", "maze-1", "maze-2")
        library = self.library()
        self.assertEqual(library.state()["merge_problem"], "")
        self.assertEqual(len(library.state()["entries"]), 6)  # Castle: the two whole ones
        self.assertEqual(self.contents_of("maze-2"), before[-1:])  # untouched, also its digest
        self.assertEqual(self.contents_of("maze-1")[0][1], content_digest(self.files["maze-1"]))  # the whole one follows the new rule
        self.assertEqual(original("maze-2").read_bytes(), b"changed on disk")

    def contents_of(self, *names):
        with closing(sqlite3.connect(self.archive / "catalog.sqlite3")) as db:
            return [row for name in names for row in db.execute("SELECT id, digest, archived_at FROM entries WHERE id = ?", (self.ids[name],))]

    def test_a_download_of_an_archived_variant_is_not_stored_again_and_the_plain_file_is_installed(self):
        library = self.library()
        library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.archive)})
        plain = sample("Castle")
        for name, data in (("a", download(plain, 1)), ("b", plain), ("c", download(plain, 2))):
            (self.maps / f"{name}.mvar").write_bytes(data)
        sources = library.scan()["sources"]
        self.assertEqual(len({source["metadata"]["digest"] for source in sources}), 1)
        by_name = {source["filename"]: source["id"] for source in sources}
        result = library.archive_sources([by_name["a.mvar"], by_name["c.mvar"]])
        entry, = result["state"]["entries"]
        self.assertEqual((len(set(result["entry_ids"])), len(entry["originals"]), len(entry["sources"])), (1, 1, 3))
        (library.archive / entry["originals"][0]["relative_path"]).unlink()  # the only original is lost: the next one is stored
        entry, = library.archive_sources([by_name["b.mvar"]])["state"]["entries"]
        self.assertEqual(len(entry["originals"]), 2)
        (library.archive / entry["originals"][0]["relative_path"]).write_bytes(download(plain, 1))  # and back again: both are there
        for path in self.maps.glob("*.mvar"):
            path.unlink()
        library.install(entry["id"], "test-profile")
        self.assertEqual([path.read_bytes() for path in self.maps.glob("*.mvar")], [plain])  # as MCC itself saves it
        self.assertEqual(library.preview_install_batch([entry["id"]], "test-profile")["full"], [])

    def test_only_what_the_library_holds_right_now_is_deleted_from_mcc(self):
        library = self.library()
        library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.archive)})
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True)
        (movies / "film.mov").write_bytes(sample_film())
        for name in ("kept", "changed", "lost", "new"):
            (self.maps / f"{name}.mvar").write_bytes(sample(name.title()))
        (self.maps / "again.mvar").write_bytes(download(sample("Kept"), 7))  # the same variant as kept.mvar
        sources = {source["filename"]: source["id"] for source in library.scan()["sources"]}
        library.archive_sources([sources[f"{name}"] for name in ("kept.mvar", "changed.mvar", "lost.mvar", "film.mov")])
        library.transfer.thread.join(10)
        lost = next(entry for entry in library.scan()["entries"] if entry["metadata"]["name"] == "Lost")
        (library.archive / lost["originals"][0]["relative_path"]).write_bytes(b"damaged")
        changed = self.maps / "changed.mvar"
        facts = changed.stat()
        data = bytearray(changed.read_bytes())
        data[70] ^= 1  # another content with the same size and date, unseen since the scan
        changed.write_bytes(data)
        os.utime(changed, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        count = len(TRASHED)
        result = library.delete_archived_files(list(sources.values()))
        self.assertEqual(sorted(Path(path).name for path, _ in TRASHED[count:]), ["again.mvar", "film.mov", "kept.mvar"])
        self.assertEqual((len(result["moved"]), result["failed"], result["stayed"]), (3, [], 3))
        self.assertEqual(sorted(path.name for path in self.maps.iterdir()), ["changed.mvar", "lost.mvar", "new.mvar"])
        left = {source["filename"]: source["id"] for source in result["state"]["sources"]}
        self.assertEqual(library.delete_archived_files([left["new.mvar"]])["stayed"], 1)
        self.assertEqual(len(TRASHED), count + 3)
        with self.assertRaisesRegex(LibraryError, "source_missing"):
            library.delete_archived_files(["unknown"])


class SpeedTest(unittest.TestCase):
    """What a click costs: how often the folders are read and the state is built, not milliseconds."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-speed-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "MCC/LocalFiles/profile/Halo3/Map"
        self.folder.mkdir(parents=True)
        for number in range(4):
            (self.folder / f"{number}.mvar").write_bytes(sample(f"Map {number}"))
        self.library = Library(self.root / "state")
        self.folders = {"mcc_root": str(self.root / "MCC"), "archive_root": str(self.root / "Library"), "profile": "profile"}
        self.library.save_settings(self.folders)
        self.counted = {"read_folders": 0, "state": 0}

    def cost(self, call):
        """(times the folders were read, times the state was built)"""
        before = dict(self.counted)

        def counting(name):
            real = getattr(Library, name)

            def counted(library, *arguments):
                self.counted[name] += 1
                return real(library, *arguments)
            return mock.patch.object(Library, name, counted)
        with counting("read_folders"), counting("state"):
            call()
        return tuple(self.counted[name] - before[name] for name in ("read_folders", "state"))

    def test_a_click_reads_the_folders_only_when_it_has_to(self):
        library = self.library
        for values in ({"language": "de"}, {"detail": 4}, {"style": "blue", "theme": "light"}, {"hidden_badges": ["labels"]}, {"large_size": 1600}):
            self.assertEqual(self.cost(lambda: library.save_settings(values)), (0, 1), values)
        self.assertEqual(library.state()["settings"]["detail"], 4)
        (self.folder / "new.mvar").write_bytes(sample("New"))
        self.assertEqual(self.cost(lambda: library.save_settings({**self.folders, "language": "en"})), (1, 1))  # the settings' form, also with the same folders
        self.assertEqual(len(library.state()["sources"]), 5)
        ids = {source["filename"]: source["id"] for source in library.state()["sources"]}
        made = []
        self.assertEqual(self.cost(lambda: made.extend(library.archive_sources(list(ids.values()))["entry_ids"])), (1, 1))
        (self.folder / "new.mvar").unlink()
        entry = next(entry["id"] for entry in library.state()["entries"] if entry["metadata"]["name"] == "New")
        self.assertEqual(self.cost(lambda: library.install(entry, "profile")), (2, 1))  # before, to see what is there, and after
        self.assertEqual(self.cost(lambda: library.install(entry, "profile")), (1, 1))  # there already
        self.assertEqual(self.cost(lambda: library.delete_entries([entry])), (1, 1))
        self.assertEqual(self.cost(lambda: library.edit_entry(made[0], {"notes": "a note"})), (0, 1))

    def test_installing_never_brings_back_a_profile_that_is_gone(self):
        library = self.library
        ids = {source["filename"]: source["id"] for source in library.state()["sources"]}
        entry = library.archive_sources([ids["0.mvar"]])["entry_ids"][0]
        other = self.root / "MCC/LocalFiles/other/Halo3/Map"
        other.mkdir(parents=True)
        library.scan()
        gone = self.root / "MCC/LocalFiles/profile"
        gone.rename(self.root / "moved away")  # outside WHFM
        self.assertIn("profile", library.save_settings({"language": "de"})["profiles"])  # a click on the language reads no folder
        with self.assertRaisesRegex(LibraryError, "select_profile"):
            library.install(entry, "profile")
        self.assertFalse(gone.exists())
        library.install(entry)  # the default target is another profile by now
        self.assertEqual((len(list(other.iterdir())), gone.exists()), (1, False))

    def test_nothing_makes_a_missing_mcc_folder_again(self):
        library, movies = self.library, self.root / "MCC/Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True)
        (movies / "film.mov").write_bytes(sample_film())
        library.scan()
        library.archive_sources([source["id"] for source in library.state()["sources"]])
        library.transfer.thread.join(20)
        entries = {entry["metadata"]["kind"]: entry["id"] for entry in library.state()["entries"]}
        (self.root / "MCC").rename(self.root / "moved away")
        for entry, target in ((entries["map"], "temporary"), (entries["map"], "profile"), (entries["film"], None)):
            with self.assertRaisesRegex(LibraryError, "mcc_missing"):
                library.install(entry, target)
            self.assertFalse((self.root / "MCC").exists())
        library.install_batch([entries["map"], entries["film"]], "temporary")
        library.transfer.thread.join(20)
        self.assertEqual([(result["status"], result["reason"]) for result in library.transfer.snapshot()["results"]], [("rejected", "mcc_missing")] * 2)
        self.assertFalse((self.root / "MCC").exists())

    def test_the_state_asks_the_database_as_often_with_more_entries(self):
        library, asked = self.library, []
        real = library.db

        @contextmanager
        def listened():
            with real() as db:
                db.set_trace_callback(asked.append)
                yield db

        def questions():
            asked.clear()
            with mock.patch.object(library, "db", listened):
                library.state()
            return len(asked)
        ids = [source["id"] for source in library.state()["sources"]]
        library.archive_sources(ids[:1])
        one = questions()
        library.archive_sources(ids[1:])
        for entry in library.state()["entries"]:
            library.add_screenshot(entry["id"], "a.png", PNG)
        self.assertEqual((len(library.state()["entries"]), questions()), (4, one))

    def test_what_belongs_to_an_entry_keeps_its_order(self):
        library = self.library
        ids = {source["filename"]: source["id"] for source in library.state()["sources"]}
        first, second = library.archive_sources([ids["0.mvar"], ids["1.mvar"]])["entry_ids"]
        for name in ("z.mvar", "b.mvar"):
            (self.folder / name).write_bytes(sample("Map 0"))
        library.scan()
        shots = [next(entry for entry in library.add_screenshot(first, name, PNG)["entries"] if entry["id"] == first)["screenshots"][-1]["id"] for name in ("1.png", "2.png", "3.png")]
        library.add_screenshot(second, "other.png", PNG)
        library.order_screenshots(first, [shots[2], shots[0], shots[1]])
        with library.db() as db:  # two originals from before 0.20.0, the later one with the smaller hash
            relative = db.execute("SELECT relative_path FROM originals WHERE entry_id = ?", (first,)).fetchone()[0]
            db.execute("INSERT INTO originals VALUES (?, ?, ?, 'old.mvar', '')", (first, "0" * 64, relative))
        found = {entry["id"]: entry for entry in library.state()["entries"]}
        self.assertEqual([Path(source["path"]).name for source in found[first]["sources"]], ["0.mvar", "b.mvar", "z.mvar"])
        self.assertEqual([shot["id"] for shot in found[first]["screenshots"]], [shots[2], shots[0], shots[1]])
        self.assertEqual(found[first]["originals"][0]["raw_digest"], "0" * 64)
        self.assertEqual((len(found[second]["screenshots"]), len(found[second]["sources"]), len(found[second]["originals"])), (1, 1, 1))
        self.assertEqual(set(found[second]["screenshots"][0]["variants"]), {"gr", "960", "480"})


class RebuildTest(unittest.TestCase):
    """Making screenshots again in the background."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-rebuild-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.folder = self.root / "MCC/LocalFiles/profile/Halo3/Map"
        self.folder.mkdir(parents=True)
        for name in ("Alpha", "Beta"):
            (self.folder / f"{name}.mvar").write_bytes(sample(name))
        self.library = Library(self.root / "state")
        self.library.save_settings({"mcc_root": str(self.root / "MCC"), "archive_root": str(self.root / "Library"), "keep_originals": True, "large_size": 1080})
        self.library.archive_sources([source["id"] for source in self.library.sources.values()])
        self.alpha, self.beta = (next(entry["id"] for entry in self.library.state()["entries"] if entry["metadata"]["name"] == name) for name in ("Alpha", "Beta"))
        for entry_id in (self.alpha, self.beta):
            for index in range(3):
                self.library.add_screenshot(entry_id, f"{index}.png", picture((1700 + index, 900)))
        self.library.save_settings({"large_size": 1600})

    def whole(self, library=None):
        """Every version in the database is a file that opens with the size noted for it, and nothing else lies in the folders."""
        library = library or self.library
        with library.db() as db:
            rows = db.execute("SELECT * FROM screenshot_variants").fetchall()
        for row in rows:
            with Image.open(library.archive / row["relative_path"]) as image:
                image.load()
                self.assertEqual(image.size, (row["width"], row["height"]))
        self.assertEqual({path for path in (library.archive / "images").rglob("*") if path.is_file()}, {library.archive / row["relative_path"] for row in rows})
        return sorted(row["width"] for row in rows if row["name"] == "gr")

    def paused(self, workers=1):
        """Starts a run whose first picture waits; returns (goes on, end of the run)."""
        started, go, real = threading.Event(), threading.Event(), whfm_library.make_variants
        self.addCleanup(go.set)

        def slow(data, size):
            started.set()
            self.assertTrue(go.wait(30))
            return real(data, size)
        patcher = mock.patch("whfm.library.make_variants", slow)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.library.rebuild.workers = workers
        self.library.start_rebuild()
        self.assertTrue(started.wait(10))

        def end():
            go.set()
            for thread in self.library.rebuild.threads:
                thread.join(60)
            return self.library.rebuild.snapshot()
        return end

    def test_pictures_are_made_by_the_threads_that_start(self):
        real, started = threading.Thread.start, []

        def only(count):
            started.clear()

            def start(thread):
                if len(started) >= count:
                    raise RuntimeError("can't start new thread")
                started.append(thread)
                real(thread)
            return mock.patch("threading.Thread.start", start)
        self.library.rebuild.workers = 3
        with only(0):
            job = self.library.start_rebuild()["rebuild"]
        self.assertEqual((job["running"], job["reason"], job["error"], job["rebuilt"]), (False, "error", "operation_failed", 0))
        with only(1):
            self.library.start_rebuild()
        started[0].join(60)
        job = self.library.rebuild.snapshot()
        self.assertEqual((job["running"], job["reason"], job["rebuilt"]), (False, "finished", 6))

    def test_the_service_goes_on_while_pictures_are_made(self):
        end = self.paused(3)
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(path, body=None):
            request = Request(f"http://127.0.0.1:{server.server_port}/api/{path}", None if body is None else json.dumps({"archive": str(self.library.archive), **body}).encode(), {"Content-Type": "application/json"})
            with urlopen(request, timeout=5) as response:
                return json.load(response)
        job = ask("screenshots/status")
        self.assertEqual((job["running"], job["done"], job["total"]), (True, 0, 6))
        state = ask("state")
        self.assertEqual(state["rebuild"], job)
        opened = next(e for e in state["entries"] if e["id"] == self.alpha)
        saved = ask("entry", {"entry_id": self.alpha, "archived_at": opened["archived_at"],
                              "values": {"notes": "written meanwhile"}, "previous": {"notes": opened["notes"]}})
        self.assertEqual(next(e["notes"] for e in saved["entries"] if e["id"] == self.alpha), "written meanwhile")
        self.assertEqual(ask("screenshots/rebuild", {})["rebuild"]["id"], job["id"])  # a second start changes nothing
        (self.folder / "Alpha.mvar").unlink()
        ask("install", {"entry_id": self.alpha, "target": "profile", **{root: self.library.config[root] for root in ("mcc_root", "reclaimer_root")}})
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        job = end()
        self.assertEqual((job["running"], job["rebuilt"], job["reason"], job["missing"]), (False, 6, "finished", []))
        self.assertEqual((ask("state")["screenshots_to_rebuild"], self.whole()), (0, [1600] * 6))

    def test_what_goes_or_changes_meanwhile_is_not_stored(self):
        end = self.paused(3)  # three pictures of Alpha are being made
        shot = next(entry for entry in self.library.state()["entries"] if entry["id"] == self.beta)["screenshots"][0]
        self.library.delete_entries([self.alpha])
        self.library.remove_screenshot(self.beta, shot["id"])
        self.library.cleanup_image_files()
        job = end()
        self.assertEqual((job["rebuilt"], job["done"], job["reason"]), (2, 6, "finished"))
        self.assertEqual(self.whole(), [1600] * 2)
        self.assertFalse((self.library.archive / "images" / self.alpha).exists())

    def test_another_size_or_library_ends_the_run(self):
        end = self.paused(2)
        self.library.save_settings({"large_size": 1920})
        job = end()
        self.assertEqual((job["rebuilt"], job["reason"], job["error"]), (0, "changed", ""))
        self.assertEqual((self.whole(), self.library.state()["screenshots_to_rebuild"]), ([1080] * 6, 6))
        first = self.library.archive
        end = self.paused(2)
        self.library.save_settings({"archive_root": str(self.root / "Other")})
        job = end()
        self.assertEqual((job["rebuilt"], job["reason"], job["missing"], job["library"]), (0, "changed", [], str(first)))
        self.assertFalse((self.root / "Other/images").exists())
        self.library.save_settings({"archive_root": str(first)})
        self.assertEqual(rebuild(self.library, 3)["rebuilt"], 6)
        self.assertEqual(len(self.whole()), 6)

    def test_cancelling_keeps_what_is_done_and_the_next_start_does_the_rest(self):
        covers = self.library.archive / "folder-images"
        folder_id = self.library.create_folder("map", "Forts")["folder_id"]
        self.library.edit_folder(folder_id, "Forts", cover=self.library.convert_folder_cover(picture((900, 600))))
        kept, orphan = next(covers.iterdir()), covers / ("b" * 32 + ".webp")
        orphan.write_bytes(b"left by a folder that is gone")
        end = self.paused(2)
        self.assertEqual(list(covers.iterdir()), [kept])  # cleared at the start already, whatever becomes of the run
        self.assertEqual(self.library.cancel_rebuild()["rebuild"]["reason"], "cancelled")
        job = end()
        self.assertEqual((job["rebuilt"], job["done"], job["reason"]), (2, 2, "cancelled"))  # those being made are finished
        self.assertEqual(self.whole(), [1080] * 4 + [1600] * 2)
        self.assertEqual(rebuild(self.library, 3)["rebuilt"], 4)
        self.assertEqual(self.whole(), [1600] * 6)

    def test_broken_originals_do_not_stop_the_others_and_are_named(self):
        with self.library.db() as db:
            rows = db.execute("SELECT v.relative_path, s.entry_id, s.filename FROM screenshot_variants v JOIN screenshots s ON s.id = v.shot_id WHERE v.name = 'original' ORDER BY s.rowid").fetchall()
        (self.library.archive / rows[0]["relative_path"]).write_bytes(b"not a picture")
        (self.library.archive / rows[4]["relative_path"]).unlink()
        real = whfm_library.make_variants

        def out_of_memory_first(data, size):
            if data == b"not a picture":
                raise MemoryError()  # nothing a reader of pictures usually says
            return real(data, size)
        with mock.patch("whfm.library.make_variants", out_of_memory_first):
            job = rebuild(self.library)["job"]
        self.assertEqual((job["total"], job["done"], job["rebuilt"], job["reason"], job["error"]), (5, 5, 4, "finished", ""))
        names = {self.alpha: "Alpha", self.beta: "Beta"}
        self.assertEqual(job["missing"], [{"entry": names[rows[index]["entry_id"]], "file": rows[index]["filename"]} for index in (0, 4)])
        self.assertEqual(self.library.state()["screenshots_to_rebuild"], 0)

    def beside_another_whfm(self, action):
        """Runs action, which stores pictures, and lets a second WHFM on the same library clear unused files after the first one is written."""
        other = Library(self.root / "other")
        other.save_settings({"mcc_root": str(self.root / "MCC"), "archive_root": str(self.library.archive)})
        real, threads = Path.write_bytes, []

        def write(path, data):
            count = real(path, data)
            if path.suffix == ".webp" and not threads:
                threads.append(threading.Thread(target=other.cleanup_image_files))
                threads[0].start()
                threads[0].join(.6)  # it has to wait for the first one's transaction
            return count
        with mock.patch.object(Path, "write_bytes", write):
            action()
        threads[0].join(20)
        self.assertFalse(threads[0].is_alive())

    def test_a_second_whfm_never_clears_what_is_being_stored(self):
        self.beside_another_whfm(lambda: self.assertEqual(rebuild(self.library)["rebuilt"], 6))
        self.assertEqual(self.whole(), [1600] * 6)
        self.beside_another_whfm(lambda: self.library.add_screenshot(self.alpha, "new.png", picture((1650, 900))))
        self.assertEqual(self.whole(), [1600] * 7)

    def test_ending_whfm_in_the_middle_leaves_every_screenshot_whole(self):
        script = ("import sys, time\nfrom whfm import library\nreal = library.Path.write_bytes\n"
                  "def slow(path, data):\n    with path.open('wb') as stream:\n        for start in range(0, len(data), 2000):\n            stream.write(data[start:start + 2000]); stream.flush(); time.sleep(.002)\n"
                  "library.Path.write_bytes = slow\nbook = library.Library(sys.argv[1])\nbook.rebuild.workers = 3\nbook.start_rebuild()\nprint('started', flush=True)\ntime.sleep(60)\n")
        finished = 0
        for done in (1, 3):  # killed while the files of a later screenshot are being written
            process = subprocess.Popen([sys.executable, "-c", script, str(self.root / "state")], cwd=Path(__file__).resolve().parent.parent, stdout=subprocess.PIPE)
            self.assertEqual(process.stdout.readline().strip(), b"started")
            deadline, unnamed = time.monotonic() + 40, set()
            while (finished < done or not unnamed) and time.monotonic() < deadline:
                files = set((self.library.archive / "images").rglob("*.webp"))
                with self.library.db() as db:
                    rows = db.execute("SELECT * FROM screenshot_variants").fetchall()
                finished, unnamed = sum(row["name"] == "gr" and row["width"] == 1600 for row in rows), files - {self.library.archive / row["relative_path"] for row in rows}
            process.kill()
            process.wait(10)
            process.stdout.close()
            self.assertGreaterEqual(finished, done)
            self.assertTrue(unnamed)  # it was writing
            with self.library.db() as db:
                rows = db.execute("SELECT * FROM screenshot_variants").fetchall()
            for row in rows:  # what the database names is whole; half written files are named nowhere
                with Image.open(self.library.archive / row["relative_path"]) as image:
                    image.load()
                    self.assertEqual(image.size, (row["width"], row["height"]))
        left = self.library.state()["screenshots_to_rebuild"]
        self.assertEqual(rebuild(self.library, 3)["rebuilt"], left)
        self.assertEqual(self.whole(), [1600] * 6)  # and the next start has cleared them


class SecondLookTest(WorkflowTest):
    """What two reviews found in 0.28.0, one test each."""

    def film(self, name, data, library=None):
        """A film in MCC and in the library, as its entry's ID and its file."""
        library = library or self.library
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True, exist_ok=True)
        path = movies / f"{name}.mov"
        path.write_bytes(sample_film(name, data=data))
        source = next(source for source in library.scan()["sources"] if source["path"] == str(path))
        library.archive_sources([source["id"]])
        library.transfer.thread.join(10)
        self.assertEqual(library.transfer.snapshot()["error"], "")
        return next(entry["id"] for entry in library.state()["entries"] if entry["digest"] == source["metadata"]["digest"]), path

    def fail_on(self, table, library=None):
        """From now on the catalog refuses new rows here, as on a full disk."""
        with (library or self.library).db() as db:
            db.execute(f"CREATE TRIGGER refused BEFORE INSERT ON {table} BEGIN SELECT RAISE(ABORT, 'disk full'); END")

    def works_again(self):
        with self.library.db() as db:
            db.execute("DROP TRIGGER refused")

    def test_an_old_question_does_not_delete_an_entry_that_was_made_anew(self):
        entry_id, path = self.film("asq_film", b"again")
        ask = self.served()
        revision = lambda: next(entry["revision"] for entry in self.library.state()["entries"] if entry["id"] == entry_id)
        shown = revision()
        self.library.delete_entries([entry_id])  # a second window deletes it, archives it again and writes a note
        self.assertEqual(self.film("asq_film", b"again")[0], entry_id)
        self.library.edit_entry(entry_id, {"notes": "new"})
        send = lambda revisions: ask("entry/delete", {"archive": str(self.library.archive), "entry_ids": [entry_id], "revisions": revisions})
        for old in ({entry_id: shown}, {}):
            self.assertEqual(send(old), (400, {"error": "delete_changed", "values": {}}))
        self.assertEqual(ask("entry/delete", {"archive": str(self.library.archive), "entry_ids": [entry_id]})[1]["error"], "invalid_request")
        self.assertEqual(send([entry_id])[1]["error"], "invalid_request")
        self.assertTrue(self.library.unarchived([source["id"] for source in self.library.sources.values() if source["path"] == str(path)])["unarchived"] == [])
        self.library.save_settings({"show_ratings": True})
        now_shown = revision()
        self.library.rate_entry(entry_id, 8)  # the page notes a rating by itself, without a new state
        self.assertEqual(send({entry_id: now_shown})[0], 200)

    def revisions(self, kind="entries"):
        return {item["id"]: item["revision"] for item in self.library.state()[kind]}

    def test_an_original_put_back_by_hand_needs_a_new_question(self):
        entry_id = self.import_source()
        film_id, _ = self.film("asq_back", b"by hand")
        ask = self.served()
        delete = lambda key, revision: ask("entry/delete", {"archive": str(self.library.archive), "entry_ids": [key], "revisions": {key: revision}})
        for key in (entry_id, film_id):
            original = Path(next(entry for entry in self.library.state()["entries"] if entry["id"] == key)["originals"][0]["path"])
            whole = original.read_bytes()
            original.write_bytes(b"damaged")
            self.library.scan()
            shown = self.revisions()[key]
            original.write_bytes(whole)  # from a backup, without a refresh
            self.assertEqual(delete(key, shown), (400, {"error": "delete_changed", "values": {}}))
            self.assertEqual(original.read_bytes(), whole)
            self.assertEqual([item["present"] for entry in self.library.state()["entries"] if entry["id"] == key for item in entry["originals"]], [True])
            original.write_bytes(b"damaged")
            self.library.scan()
            status, result = delete(key, self.revisions()[key])  # still damaged, as the question said
            self.assertEqual(status, 200)
            self.assertEqual(result["deleted"], [key])
            self.assertEqual(result["kept"], [str(original)])
            self.assertEqual(original.read_bytes(), b"damaged")
            self.assertNotIn(key, self.revisions())

    def test_a_damaged_original_is_read_again_at_every_refresh(self):
        self.import_source()
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        whole, facts = original.read_bytes(), original.stat()
        present = lambda: self.library.state()["entries"][0]["originals"][0]["present"]
        original.write_bytes(whole[:-1] + bytes([whole[-1] ^ 1]))
        self.library.scan()
        self.assertFalse(present())
        damaged = original.stat()
        original.write_bytes(whole)
        os.utime(original, ns=(damaged.st_atime_ns, damaged.st_mtime_ns))  # a backup can bring the old date, and the size is the same
        self.assertEqual((original.stat().st_size, original.stat().st_mtime_ns), (facts.st_size, damaged.st_mtime_ns))
        self.library.scan()
        self.assertTrue(present())

    def test_a_list_asks_only_for_the_folders_of_its_games(self):
        entry_id = self.import_source()
        reach, listing = self.maps.parent.parent / "HaloReach/Map", os.scandir
        reach.mkdir(parents=True)
        label = self.library.label_entries([entry_id], [], [], "Night", as_list=True)["labels"][0]["id"]
        self.source.unlink()

        def refused(folder="."):
            if Path(folder) == reach:
                raise PermissionError(13, "Access denied", str(folder))
            return listing(folder)
        with mock.patch("os.scandir", refused):
            plan = self.library.plan_list(label, "test-profile")
            self.assertEqual(([place["game"] for place in plan["places"]], plan["blocked"]), (["Halo3"], False))
            self.assertTrue(self.library.apply_list(label, "test-profile", None, plan["token"])["done"])

    def test_a_single_installation_counts_the_folder_again_at_the_end(self):
        entry_id = self.import_source()
        self.source.unlink()
        for number in range(49 - len(list(self.maps.glob("*.mvar")))):
            (self.maps / f"full{number}.mvar").write_bytes(sample(f"Full {number}"))
        sync = os.fsync

        def sync_while_mcc_saves(handle):
            (self.maps / "new.mvar").write_bytes(sample("New"))
            return sync(handle)
        with mock.patch("whfm.transfer.os.fsync", sync_while_mcc_saves), self.assertRaises(LibraryError) as full:
            self.library.install(entry_id, "test-profile")
        self.assertEqual((full.exception.code, full.exception.values), ("target_full", {"folder": "test-profile", "game": "Halo3", "count": 50, "limit": 50, "kind": "map", "empty": 0}))
        self.assertEqual((len(list(self.maps.iterdir())), self.library.state()["entries"][0]["installations"]), (50, []))

    def test_a_folder_that_cannot_be_listed_is_not_an_empty_one(self):
        entry_id, film_id, films = self.full_maps_and_eleven_films()
        (films / "asq_twelve.mov").write_bytes(sample_film(data=b"twelve"))
        label = self.library.label_entries([entry_id], [], [], "Night", as_list=True)["labels"][0]["id"]
        before, listing = {path for folder in (self.maps, films) for path in folder.iterdir()}, os.scandir

        def refused(folder="."):
            if Path(folder) in (self.maps, films):
                raise PermissionError(13, "Access denied", str(folder))
            return listing(folder)
        with mock.patch("os.scandir", refused):
            for key in (entry_id, film_id):
                with self.assertRaisesRegex(LibraryError, "file_access") as error:
                    self.library.install(key, "test-profile")
                self.assertIn(error.exception.values["path"], (str(self.maps), str(films)))
            self.library.install_batch([entry_id, film_id], "test-profile")
            self.library.transfer.thread.join(10)
            self.assertEqual([item["reason"] for item in self.library.transfer.snapshot()["results"]], ["file_access"] * 2)
            with self.assertRaises(PermissionError):
                self.library.plan_list(label, "test-profile")
        self.assertEqual({path for folder in (self.maps, films) for path in folder.iterdir()}, before)

    def test_a_folder_named_like_a_film_takes_no_place(self):
        entry_id, film_id, films = self.full_maps_and_eleven_films()
        (films / "backup.mov").mkdir()
        next(self.maps.glob("full*.mvar")).unlink()
        (self.maps / "backup.mvar").mkdir()
        label = self.library.label_entries([entry_id], [], [], "Night", as_list=True)["labels"][0]["id"]
        counts = self.library.scan()["folder_counts"]
        self.assertEqual((counts["temporary"]["film"], counts["test-profile"]["map"]), (11, 49))
        self.assertEqual(self.library.preview_install_batch([entry_id, film_id], "test-profile")["full"], [])
        self.assertEqual([(place["used"], place["after"], place["missing"]) for place in self.library.plan_list(label, "test-profile")["places"]], [(49, 50, 0)])
        self.library.install(entry_id, "test-profile")
        self.library.install(film_id)
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")

    def test_an_entry_is_changed_only_with_what_the_page_showed_for_every_field(self):
        entry_id, ask = self.import_source(), self.served()
        entry = self.library.state()["entries"][0]
        self.library.edit_entry(entry_id, {"notes": "newer"})
        body = {"archive": str(self.library.archive), "entry_id": entry_id, "archived_at": entry["archived_at"], "values": {"notes": "older", "creator": "Me"}}
        for previous in ({}, None, {"creator": ""}, [], "notes"):
            self.assertEqual(ask("entry", {**body, "previous": previous})[1].get("error"), "invalid_request", previous)
        self.assertEqual(ask("entry", {**body, "previous": {"creator": "", "notes": ""}})[1]["error"], "entry_changed")
        self.assertEqual([self.library.state()["entries"][0][key] for key in ("notes", "creator")], ["newer", ""])
        self.assertEqual(ask("entry", {**body, "previous": {"creator": "", "notes": "newer"}})[0], 200)

    def test_an_old_question_does_not_take_away_a_renamed_group(self):
        a, b = self.library.archive_sources([source["id"] for source in self.library.scan()["sources"]])["entry_ids"]
        change, ask = self.library.change_versions, self.served()
        members = lambda: {member["entry_id"]: member["revision"] for group in self.library.state()["version_groups"] for member in group["members"]}
        send = lambda route, **body: ask(route, {"archive": str(self.library.archive), **body})[1].get("error")
        for ids in ([a], [a, b]):  # with its last versions a group goes, too
            group = change("assign", entry_ids=[a, b], name="Castle")["version_groups"][0]["id"]
            for other in {a, b} - set(ids):
                change("remove", group_id=group, entry_id=other)
            shown, entries = members(), self.revisions()
            change("update", group_id=group, name="Fortress", previous_name="Castle", changes={})
            self.assertEqual(send("versions", operation="assign", entry_ids=ids if len(ids) > 1 else [a, b], name="Other", previous=dict.fromkeys(ids, group), revisions=shown), "version_changed")
            self.assertEqual(send("versions", operation="remove", group_id=group, entry_id=a, revision=shown[a]), "version_changed")
            self.assertEqual(send("entry/delete", entry_ids=[a], revisions=entries), "delete_changed")
            self.assertEqual([group["name"] for group in self.library.state()["version_groups"]], ["Fortress"])
            self.assertIsNone(send("versions", operation="remove", group_id=group, entry_id=a, revision=members()[a]))
            for group in self.library.state()["version_groups"]:
                change("dissolve", group_id=group["id"])

    def test_deleting_during_an_import_names_only_the_inactive_parts(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        key = self.import_source()
        lib = self.library
        with lib.importing_to(str(lib.archive)), ExitStack() as cleanup:
            old, running = [Staging(lib.archive, cleanup) for _ in range(2)]
            for stage in (old, running):
                part = stage.folder / "0.whfm-part"
                part.write_bytes(b"partial")
                stage.parts.append(part)
            lib.import_stages.add(running.folder)
            cleanup.callback(lib.import_stages.discard, running.folder)
            self.assertEqual(lib.delete_entries([key])["kept"], [str(old.parts[0])])
            self.assertTrue(all(stage.parts[0].is_file() for stage in (old, running)))

    def test_a_repaired_original_needs_a_new_question(self):
        entry_id = self.import_source()
        film_id, film = self.film("asq_rev", b"revision")
        ask = self.served()
        delete = lambda key, revision: ask("entry/delete", {"archive": str(self.library.archive), "entry_ids": [key], "revisions": {key: revision}})
        for key, source in ((entry_id, self.source), (film_id, film)):
            original = Path(next(entry for entry in self.library.state()["entries"] if entry["id"] == key)["originals"][0]["path"])
            seen = [self.revisions()[key]]
            for lose in (lambda: original.unlink(), lambda: original.write_bytes(b"damaged")):
                lose()
                self.library.scan()
                shown = self.revisions()[key]
                self.assertNotIn(shown, seen)  # whole, missing and damaged are three things
                seen.append(shown)
                self.library.archive_sources([item["id"] for item in self.library.sources.values() if item["path"] == str(source)])
                if self.library.transfer.thread:
                    self.library.transfer.thread.join(10)
                self.library.scan()
                self.assertEqual(delete(key, shown), (400, {"error": "delete_changed", "values": {}}))
                self.assertTrue(original.is_file())
                self.assertEqual(self.revisions()[key], seen[0])
            self.assertEqual(delete(key, seen[0])[0], 200)

    def test_a_question_about_a_version_counts_its_group_and_what_is_based_on_it(self):
        for number in range(3):
            (self.maps / f"more{number}.mvar").write_bytes(sample(f"More {number}"))
        ids = self.library.archive_sources([source["id"] for source in self.library.scan()["sources"]])["entry_ids"]
        a, b, c, d, e = ids
        change = lambda operation, **values: self.library.change_versions(operation, **values)
        first = change("assign", entry_ids=[a, b, c], name="Castle")["version_groups"][0]["id"]
        shown = self.revisions()
        change("assign", entry_ids=[d], group_id=first)  # one more in the group is nothing that a would lose
        self.assertEqual(self.revisions()[a], shown[a])
        change("update", group_id=first, changes={d: {"parent_id": [None, a]}})
        self.assertNotEqual(self.revisions()[a], shown[a])  # now d would lose its origin
        self.assertEqual(self.revisions()[b], shown[b])
        change("assign", entry_ids=[b, e], name="Other", previous={b: first})
        self.assertNotEqual(self.revisions()[b], shown[b])
        change("update", group_id=first, changes={}, order=[None, [c, a, d]])
        change("remove", group_id=first, entry_id=c)
        shown = self.revisions()
        change("update", group_id=first, changes={a: {"designation": ["", "v1"]}})  # the places are counted anew, d stays as it is
        self.assertEqual(self.revisions()[d], shown[d])

    def test_old_questions_delete_no_changed_folder_label_or_group(self):
        (self.maps / "extra.mvar").write_bytes(sample("Extra"))
        by_name = {source["metadata"]["name"]: source["id"] for source in self.library.scan()["sources"]}
        extra = self.library.archive_sources([by_name.pop("Extra")])["entry_ids"][0]
        ids = self.library.archive_sources(list(by_name.values()))["entry_ids"]
        library, ask = self.library, self.served()
        send = lambda route, **body: ask(route, {"archive": str(library.archive), **body})
        folder = library.create_folder("map", "Forts")["folder_id"]
        shown = self.revisions("folders")[folder]
        for change in (lambda: library.edit_folder(folder, "Castles"), lambda: library.edit_folder(folder, "Castles", games=["Halo3"]),
                       lambda: library.edit_folder(folder, "Castles", cover=library.convert_folder_cover(PNG)), lambda: library.move_to_folder([ids[0]], folder)):
            before = self.revisions("folders")[folder]
            change()
            self.assertNotEqual(self.revisions("folders")[folder], before)
            self.assertEqual(send("folder/delete", folder_id=folder, revision=shown)[1]["error"], "delete_changed")
        self.assertEqual(send("folder/delete", folder_id=folder)[1]["error"], "invalid_request")
        self.assertEqual(send("folder/delete", folder_id=folder, revision=self.revisions("folders")[folder])[0], 200)
        self.assertEqual(send("folder/delete", folder_id=folder, revision=shown)[1]["error"], "folder_missing")
        label = library.label_entries([ids[0]], [], [], "Friday", as_list=True)["labels"][0]["id"]
        shown = self.revisions("labels")[label]
        for change in (lambda: library.edit_label(label, "Saturday"), lambda: library.edit_label(label, as_list=False), lambda: library.label_entries([ids[1]], [label], [])):
            before = self.revisions("labels")[label]
            change()
            self.assertNotEqual(self.revisions("labels")[label], before)
            self.assertEqual(send("label/delete", label_id=label, revision=shown)[1]["error"], "delete_changed")
        self.assertEqual(send("label/delete", label_id=label, revision=self.revisions("labels")[label])[0], 200)
        group = library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]
        member = lambda: {item["entry_id"]: item["revision"] for item in library.state()["version_groups"][0]["members"]}
        shown, old = group["revision"], member()
        library.change_versions("update", group_id=group["id"], changes={ids[0]: {"designation": ["", "v2"]}})
        for operation, values in (("dissolve", {"revision": shown}), ("remove", {"entry_id": ids[0], "revision": old[ids[0]]})):
            self.assertEqual(send("versions", operation=operation, group_id=group["id"], **values)[1]["error"], "version_changed")
            self.assertEqual(send("versions", operation=operation, group_id=group["id"], entry_id=ids[0])[1]["error"], "invalid_request")
        self.assertEqual(len(library.state()["version_groups"][0]["members"]), 2)
        self.assertEqual(send("versions", operation="remove", group_id=group["id"], entry_id=ids[1], revision=old[ids[1]])[0], 200)  # as it was shown
        self.assertEqual(send("versions", operation="dissolve", group_id=group["id"], revision=self.revisions("version_groups")[group["id"]])[0], 200)
        # Moving to another group: what is based on the version by now would lose its origin.
        group = library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]["id"]
        old = member()
        library.change_versions("update", group_id=group, changes={ids[1]: {"parent_id": [None, ids[0]]}})
        move = {"operation": "assign", "entry_ids": [ids[0], extra], "name": "Tower", "previous": {ids[0]: group}}
        self.assertEqual(send("versions", **move, revisions={ids[0]: old[ids[0]]})[1]["error"], "version_changed")
        self.assertEqual(send("versions", **move)[1]["error"], "invalid_request")
        self.assertEqual({item["entry_id"]: item["parent_id"] for item in library.state()["version_groups"][0]["members"]}, {ids[0]: None, ids[1]: ids[0]})
        self.assertEqual(send("versions", **move, revisions={ids[0]: member()[ids[0]]})[0], 200)
        self.assertEqual({item["name"]: len(item["members"]) for item in library.state()["version_groups"]}, {"Castle": 1, "Tower": 2})
        for item in library.state()["version_groups"]:
            library.change_versions("dissolve", group_id=item["id"])
        # The order by hand is something to lose, too.
        group = library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]
        library.change_versions("update", group_id=group["id"], changes={}, order=[None, ids])
        shown = self.revisions("version_groups")[group["id"]]
        library.change_versions("update", group_id=group["id"], changes={}, order=[ids, ids[::-1]])
        self.assertEqual(send("versions", operation="dissolve", group_id=group["id"], revision=shown)[1]["error"], "version_changed")

    def test_saving_a_folder_or_a_label_overwrites_no_other_window(self):
        library, ask = self.library, self.served()
        send = lambda route, **body: ask(route, {"archive": str(library.archive), **body})
        folder = library.create_folder("map", "Forts", "old", "teal")["folder_id"]
        shown = lambda: {key: value for key, value in library.state()["folders"][0].items() if key in ("name", "description", "color", "cover_id", "games")}
        opened = shown()
        library.edit_folder(folder, "Forts", "written meanwhile", "teal")
        edit = {"folder_id": folder, "name": "Castles", "description": "old", "color": "teal"}
        self.assertEqual(send("folder/edit", **edit, previous=opened)[1]["error"], "edit_changed")
        self.assertEqual(send("folder/edit", **edit)[1]["error"], "invalid_request")
        values = json.dumps({**edit, "archive": str(library.archive), "previous": opened})
        address = f"http://127.0.0.1:{self.port}/api/folder/upload?edit={quote(values)}"
        with self.assertRaises(HTTPError) as refused:
            urlopen(Request(address, PNG, {"Content-Type": "application/octet-stream"}), timeout=10)
        self.assertEqual(json.loads(refused.exception.read())["error"], "edit_changed")
        refused.exception.close()
        self.assertEqual((shown()["name"], shown()["description"], shown()["cover_id"]), ("Forts", "written meanwhile", None))
        self.assertEqual(send("folder/edit", **edit, previous=shown())[0], 200)
        entry_id = self.import_source()
        label = library.label_entries([entry_id], [], [], "Friday")["labels"][0]["id"]
        library.edit_label(label, "Saturday")
        self.assertEqual(send("label/edit", label_id=label, name="Sunday", previous="Friday")[1]["error"], "edit_changed")
        self.assertEqual(send("label/edit", label_id=label, name="Sunday", previous="Saturday")[0], 200)
        self.assertEqual(send("label/edit", label_id=label, as_list=True)[0], 200)

    def full_maps_and_eleven_films(self):
        """A map variant and a film for one installation: the profile holds 50 map variants, Temporary 11 films."""
        entry_id = self.import_source()
        film_id, film = self.film("asq_batch", b"batch")
        film.unlink()
        self.source.unlink()
        for number in range(50 - len(list(self.maps.glob("*.mvar")))):
            (self.maps / f"full{number}.mvar").write_bytes(sample(f"Full {number}"))
        for number in range(11):
            (film.parent / f"asq_{number}.mov").write_bytes(sample_film(data=bytes([number])))
        self.library.save_settings({"allow_over_limit": True})
        return entry_id, film_id, film.parent

    def test_a_confirmed_folder_does_not_open_another_one(self):
        entry_id, film_id, films = self.full_maps_and_eleven_films()
        ask = self.served()
        body = {"archive": str(self.library.archive), "entry_ids": [entry_id, film_id], "target": "test-profile", "places": {entry_id: ["mcc"], film_id: ["mcc"]},
                **{key: self.library.config[key] for key in ("mcc_root", "reclaimer_root")}}
        full = ask("install/batch/check", body)[1]["full"]
        self.assertEqual([(group["folder"], group["kind"]) for group in full], [("test-profile", "map")])
        (films / "asq_new.mov").write_bytes(sample_film(data=b"new"))  # while the question about the map variants stands there
        for old in (True, "true", {"folder": "temporary"}, ["map"]):
            self.assertEqual(ask("install/batch", {**body, "over_limit": old})[1].get("error"), "invalid_request", old)
        self.assertEqual(ask("install/batch", {**body, "over_limit": full})[0], 200)
        self.library.transfer.thread.join(10)
        self.assertEqual([(item["status"], item["reason"]) for item in self.library.transfer.snapshot()["results"]], [("installed", ""), ("rejected", "target_full")])
        self.assertEqual((len(list(films.glob("*.mov"))), len(list(self.maps.glob("*.mvar")))), (12, 51))
        full = ask("install/batch/check", {**body, "entry_ids": [film_id]})[1]["full"]
        ask("install/batch", {**body, "entry_ids": [film_id], "over_limit": full})  # now it was asked about the films
        self.library.transfer.thread.join(10)
        self.assertEqual(len(list(films.glob("*.mov"))), 13)

    def test_the_last_count_comes_after_waiting_for_the_catalog(self):
        _, film_id, films = self.full_maps_and_eleven_films()
        self.library.save_settings({"allow_over_limit": False})
        busy, copied = sqlite3.connect(self.library.archive / "catalog.sqlite3", check_same_thread=False, isolation_level=None), threading.Event()
        self.addCleanup(busy.close)

        def then_wait(source, part, progress, opened):
            digest = copy_file(source, part, progress, opened)
            busy.execute("BEGIN IMMEDIATE")  # another program writes to the catalog now
            copied.set()
            return digest
        with mock.patch("whfm.library.copy_file", then_wait):
            self.library.install_batch([film_id], "temporary")
            self.assertTrue(copied.wait(10))
            time.sleep(.3)
            (films / "asq_new.mov").write_bytes(sample_film(data=b"new"))
            busy.execute("COMMIT")
            self.library.transfer.thread.join(20)
        self.assertEqual([(item["status"], item["reason"]) for item in self.library.transfer.snapshot()["results"]], [("rejected", "target_full")])
        self.assertEqual(len(list(films.iterdir())), 12)
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM installations WHERE entry_id = ?", (film_id,)).fetchone()[0], 0)

    def test_only_true_goes_beyond_the_limit(self):
        entry_id, _, _ = self.full_maps_and_eleven_films()
        ask = self.served()
        body = {"archive": str(self.library.archive), "entry_id": entry_id, "target": "test-profile", **{key: self.library.config[key] for key in ("mcc_root", "reclaimer_root")}}
        for value in ("false", "true", 1, [1], None, False):
            self.assertEqual(ask("install", {**body, "over_limit": value})[1].get("error"), "target_full", value)
        self.assertEqual(ask("install", {**body, "over_limit": True})[0], 200)

    def test_a_selection_goes_where_it_was_shown_to_go(self):
        folder = self.root / "Own-Reclaimer/Films"
        folder.mkdir(parents=True)
        self.library.save_settings({"reclaimer_root": str(folder.parent)})
        (folder / "Night.film").write_bytes(sample_film("Night", data=b"night"))
        sources = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        entry_id = self.library.archive_sources([sources[str(self.source)]])["entry_ids"][0]
        self.library.archive_sources([sources[str(folder / "Night.film")]])
        self.library.transfer.thread.join(10)
        film = next(entry for entry in self.library.state()["entries"] if entry["metadata"]["kind"] == "film")
        (folder / "Night.film").unlink()
        shown = {entry["id"]: entry["places"] for entry in self.library.state()["entries"]}
        self.assertEqual(shown, {entry_id: ["mcc"], film["id"]: ["reclaimer"]})
        with self.library.db() as db:  # an import made the film usable in MCC, too
            db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps({**film["metadata"], "imported_mcc": True}), film["id"]))
        ask = self.served()
        body = {"archive": str(self.library.archive), "entry_ids": [entry_id, film["id"]], "target": "temporary", **{key: self.library.config[key] for key in ("mcc_root", "reclaimer_root")}}
        for route in ("install/batch/check", "install/batch"):
            self.assertEqual(ask(route, {**body, "places": shown})[1]["error"], "install_changed", route)
            self.assertEqual(ask(route, body)[1]["error"], "invalid_request", route)
        now = {entry["id"]: entry["places"] for entry in self.library.state()["entries"]}
        self.assertEqual(ask("install/batch", {**body, "target": "reclaimer", "entry_ids": [film["id"]], "places": now})[0], 200)
        self.library.transfer.thread.join(10)
        self.assertTrue((folder / "Night.film").is_file())

    def test_an_old_question_does_not_delete_what_was_noted_about_a_version(self):
        ids = self.library.archive_sources([source["id"] for source in self.library.scan()["sources"]])["entry_ids"]
        group = self.library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]
        shown = {entry["id"]: entry["revision"] for entry in self.library.state()["entries"]}
        self.library.change_versions("update", group_id=group["id"], changes={ids[0]: {"designation": ["", "v2"]}})
        ask = self.served()
        send = lambda entry_id: ask("entry/delete", {"archive": str(self.library.archive), "entry_ids": [entry_id], "revisions": {entry_id: shown[entry_id]}})
        self.assertEqual(send(ids[0]), (400, {"error": "delete_changed", "values": {}}))
        self.assertEqual(send(ids[1])[0], 200)  # the other one is as it was shown

    def test_copying_a_film_back_counts_the_folder_again_at_the_end(self):
        entry_id, path = self.film("asq_back", b"back")
        path.unlink()
        for number in range(11):
            (path.parent / f"asq_{number}.mov").write_bytes(sample_film(data=bytes([number])))

        def copy_while_mcc_saves(source, part, progress, opened):
            digest = copy_file(source, part, progress, opened)
            (path.parent / "asq_new.mov").write_bytes(sample_film(data=b"new"))
            return digest
        with mock.patch("whfm.library.copy_file", copy_while_mcc_saves):
            self.library.install(entry_id)
            self.library.transfer.thread.join(10)
        status = self.library.transfer.snapshot()
        self.assertEqual((status["error"], status["error_values"]), ("target_full", {"folder": "temporary", "game": "Halo3", "count": 12, "limit": 12, "kind": "film", "empty": 0}))
        self.assertEqual((path.exists(), len(list(path.parent.iterdir()))), (False, 12))

    def test_two_libraries_copying_back_the_same_name_do_not_mix_their_films(self):
        other = Library(self.root / "other-state")
        other.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Other")})
        mine, path = self.film("asq_same", b"mine")
        path.unlink()
        theirs, _ = self.film("asq_same", b"theirs", other)
        path.unlink()
        copied, go = threading.Event(), threading.Event()

        def held(source, part, progress, opened):
            digest = copy_file(source, part, progress, opened)
            copied.set()
            go.wait(10)
            return digest
        with mock.patch("whfm.library.copy_file", held):
            self.library.install(mine)
            self.assertTrue(copied.wait(10))
        other.install(theirs)
        other.transfer.thread.join(10)
        go.set()
        self.library.transfer.thread.join(10)
        self.assertEqual((other.transfer.snapshot()["error"], self.library.transfer.snapshot()["error"]), ("", "target_exists"))
        self.assertEqual((path.read_bytes(), [item.name for item in path.parent.iterdir()]), (sample_film("asq_same", data=b"theirs"), ["asq_same.mov"]))

    def test_an_installation_goes_only_into_the_folders_the_page_showed(self):
        entry_id = self.import_source()
        ask = self.served()
        roots = {key: self.library.config[key] for key in ("mcc_root", "reclaimer_root")}
        other = self.root / "Other-MCC"
        (other / "LocalFiles/test-profile/Halo3/Map").mkdir(parents=True)
        places = {"places": {entry_id: ["mcc"]}}
        self.library.save_settings({"mcc_root": str(other)})
        for route, body in (("install", {"entry_id": entry_id}), ("install/batch/check", {"entry_ids": [entry_id], **places}), ("install/batch", {"entry_ids": [entry_id], **places})):
            self.assertEqual(ask(route, {"archive": str(self.library.archive), "target": "test-profile", **body, **roots})[1].get("error"), "batch_location_changed", route)
        self.library.save_settings({**roots, "reclaimer_root": str(self.root / "Other-Reclaimer")})  # not used here
        self.assertEqual(ask("install/batch/check", {"archive": str(self.library.archive), "target": "test-profile", "entry_ids": [entry_id], **places, **roots})[0], 200)
        self.assertEqual(list((other / "LocalFiles/test-profile/Halo3/Map").iterdir()), [])
        self.assertEqual(ask("install", {"archive": str(self.library.archive), "entry_id": entry_id, "target": "test-profile", **roots})[0], 200)

    def test_an_original_lost_while_deleting_keeps_the_file_in_mcc(self):
        entry_id = self.import_source()
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        source_id = next(source["id"] for source in self.library.scan()["sources"] if source["path"] == str(self.source))
        content, ask = original.read_bytes(), self.served()
        for delete, said in ((lambda: self.library.delete_archived_files([source_id]), "stayed"),
                             (lambda: ask("mcc/delete", {"archive": str(self.library.archive), "source_ids": [source_id], "unarchived": []})[1], "failed")):
            with mock.patch("whfm.library.check_trash", lambda paths: original.unlink()):  # after the question, before the file moves
                result = delete()
            self.assertTrue(self.source.is_file())
            self.assertEqual((result["moved"], result[said]), ([], 1 if said == "stayed" else [{"id": source_id, "reason": "changed", "code": None}]))
            original.write_bytes(content)
        self.assertEqual(ask("mcc/delete", {"archive": str(self.library.archive), "source_ids": [source_id], "unarchived": [source_id]})[1]["moved"], [source_id])
        self.assertTrue(entry_id)

    def test_an_old_question_about_a_base_map_does_not_delete_another_one(self):
        path = self.maps / "empty.mvar"
        path.write_bytes(sample_base_map(map_id=300))
        shown = self.library.scan()["skipped_files"][0]
        path.write_bytes(sample_base_map(map_id=470))
        self.library.scan()  # a second window refreshes
        ask = self.served()
        send = lambda file: ask("mcc/delete-empty", {"archive": str(self.library.archive), "files": [{"path": file["path"], "sha256": file["sha256"]}]})
        self.assertEqual(send(shown)[1]["error"], "file_changed")
        self.assertTrue(path.is_file())
        self.assertEqual(send(self.library.scan_result["skipped_files"][0])[1]["moved"], [str(path)])

    def test_archiving_stores_what_was_chosen_or_nothing(self):
        source_ids = [source["id"] for source in self.library.scan()["sources"]]
        self.source.write_bytes(sample("Another map"))
        with self.assertRaisesRegex(LibraryError, "source_changed"):
            self.library.archive_sources(source_ids)
        self.assertEqual((self.library.state()["entries"], list((self.library.archive).glob("files/*"))), ([], []))
        self.assertIn("Another map", [source["metadata"]["name"] for source in self.library.state()["sources"]])  # shown as it is now
        self.library.archive_sources([source["id"] for source in self.library.sources.values()])
        self.assertEqual({entry["metadata"]["name"] for entry in self.library.state()["entries"]}, {"Another map", "Unrelated map"})

    def test_metadata_come_from_a_whole_original_only(self):
        entry_id = self.import_source()
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        content = original.read_bytes()
        with self.library.db() as db:  # archived by an older version
            metadata = json.loads(db.execute("SELECT metadata FROM entries").fetchone()[0])
            db.execute("UPDATE entries SET metadata = ?", (json.dumps({**metadata, "reader": 1, "map_id": None}),))
        original.write_bytes(sample("A map that does not belong here", map_id=470))
        self.assertEqual(self.library.scan()["entries"][0]["metadata"]["name"], "Test map")
        original.write_bytes(content)
        fresh = self.library.scan()["entries"][0]["metadata"]
        self.assertEqual((fresh["name"], fresh["reader"]), ("Test map", whfm_parser.READER))
        film_id, _ = self.film("asq_meta", b"film")
        film = next(entry for entry in self.library.state()["entries"] if entry["id"] == film_id)
        with self.library.db() as db:
            old = {key: value for key, value in film["metadata"].items() if key not in ("map_id", "map")}
            db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(old), film_id))
        path = Path(film["originals"][0]["path"])
        content = path.read_bytes()
        path.write_bytes(sample_film(map_id=999, data=b"other"))
        self.library.scan()
        path.write_bytes(content)
        self.assertEqual(next(entry for entry in self.library.scan()["entries"] if entry["id"] == film_id)["metadata"]["map_id"], film["metadata"]["map_id"])
        self.assertTrue(entry_id)

    def test_switching_lists_leaves_a_copy_whose_download_block_changed(self):
        installed = self.maps / "listed.mvar"
        installed.write_bytes(download(sample("Listed"), 1))
        sources = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        first = self.library.archive_sources([sources[str(installed)]])["entry_ids"][0]
        second = self.library.archive_sources([sources[str(self.source)]])["entry_ids"][0]
        labels = {}
        for name, entry in (("Old", first), ("New", second)):
            labels[name] = next(label["id"] for label in self.library.label_entries([entry], [], [], name, as_list=True)["labels"] if label["name"] == name)
        plan = self.library.plan_list(labels["New"], "test-profile", labels["Old"])
        self.assertEqual([item["name"] for item in plan["leaving"]], ["Listed"])
        holds, later = Library.held_archive_copy, download(sample("Listed"), 2)

        def replaced(library, *args):
            if self.go:
                installed.write_bytes(later)  # MCC writes it anew, right before it would go
            return holds(library, *args)
        self.go = False
        real = lists.as_planned

        def planned(*args):
            real(*args)
            self.go = True
        with mock.patch.object(Library, "held_archive_copy", replaced), mock.patch("whfm.lists.as_planned", planned):
            result = self.library.apply_list(labels["New"], "test-profile", labels["Old"], plan["token"])
        self.assertEqual((installed.read_bytes(), result["removed"], result["failed"]), (later, [], {"name": "Listed", "reason": "file_changed"}))

    def test_switching_lists_checks_the_original_before_every_copy(self):
        copies = [self.maps / name for name in ("one.mvar", "two.mvar")]
        for number, path in enumerate(copies):
            path.write_bytes(download(sample("Listed"), number))
        before = [path.read_bytes() for path in copies]
        sources = {source["path"]: source["id"] for source in self.library.scan()["sources"]}
        first = self.library.archive_sources([sources[str(path)] for path in copies])["entry_ids"][0]
        second = self.library.archive_sources([sources[str(self.source)]])["entry_ids"][0]
        labels = {}
        for name, entry in (("Old", first), ("New", second)):
            labels[name] = next(label["id"] for label in self.library.label_entries([entry], [], [], name, as_list=True)["labels"] if label["name"] == name)
        plan = self.library.plan_list(labels["New"], "test-profile", labels["Old"])
        originals = [Path(original["path"]) for entry in self.library.state()["entries"] if entry["id"] == first for original in entry["originals"]]
        hold, trashed = self.library.held_archive_copy, []

        def lost(*args):
            if trashed:  # after the first protected removal, before the second one
                for original in originals:
                    original.unlink(missing_ok=True)
            return hold(*args)

        def trash(path):
            fake_trash(path)
            trashed.append(path)

        with mock.patch.object(self.library, "move_to_trash", trash), mock.patch.object(self.library, "held_archive_copy", lost), \
                mock.patch("whfm.importing.hold_read_only"):  # Exercise a filesystem without Windows sharing restrictions.
            result = self.library.apply_list(labels["New"], "test-profile", labels["Old"], plan["token"])
        self.assertEqual((len(trashed), result["removed"], result["failed"], result["partly"]), (1, [], {"name": "Listed", "reason": "not_held"}, None))
        self.assertEqual([path.read_bytes() for path in copies], before)  # the first one was written back

    def test_hotfix_film_cache_write_error_leaves_movie_in_the_scan(self):
        lib = self.library
        movie = self.temporary.parent / "Movie" / "new.mov"
        movie.parent.mkdir()
        movie.write_bytes(sample_film("One"))
        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON film_headers BEGIN SELECT RAISE(FAIL, 'busy'); END")
        state = lib.scan()
        self.assertIn(str(movie), [item["path"] for item in state["sources"]])
        self.assertEqual(state["folder_counts"]["temporary"]["film"], 1)
        self.assertEqual(state["warnings"][0]["path"], str(lib.archive / "catalog.sqlite3"))

    def test_hotfix_game_mismatch_and_malformed_confirmations_keep_the_limit(self):
        lib = self.library
        key, _, _ = self.full_maps_and_eleven_films()
        ask = self.served()
        body = {"archive": str(lib.archive), "entry_ids": [key], "target": "test-profile", "places": {key: ["mcc"]},
                **{name: lib.config[name] for name in ("mcc_root", "reclaimer_root")}}
        group, = ask("install/batch/check", body)[1]["full"]
        self.assertEqual(group["game"], "Halo3")
        for bad in (None, {}, {"kind": "map", "folder": "test-profile"}, {**group, "game": []}, {**group, "folder": 2},
                    {**group, "kind": {}}, {**group, "game": ""}, {**group, "kind": "other"}):
            self.assertEqual(ask("install/batch", {**body, "over_limit": [bad]})[1].get("error"), "invalid_request", bad)
        self.assertEqual(ask("install/batch", {**body, "over_limit": [{**group, "game": "HaloReach"}]})[0], 200)
        lib.transfer.thread.join(10)
        result, = lib.transfer.snapshot()["results"]
        self.assertEqual((result["status"], result["reason"]), ("rejected", "target_full"))
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 50)

    def test_action_archive_reports_committed_entries_despite_failed_final_refresh(self):
        lib = self.library
        ids = list(lib.sources)
        with mock.patch.object(lib, "read_folders", side_effect=OSError("locked")):
            result = lib.archive_sources(ids)
        self.assertEqual(result["archived_sources"], ids)
        self.assertTrue(result["state"]["scan_failed"])
        self.assertEqual({e["id"] for e in result["state"]["entries"]}, set(result["entry_ids"]))
        self.assertEqual(len(result["entry_ids"]), 2)
        with lib.db() as db:
            self.assertTrue(all(lib.holds(db, key) for key in result["entry_ids"]))

    def test_action_archive_without_state_includes_the_receipt_and_source_ids(self):
        lib = self.library
        ids = list(lib.sources)
        before = lib.state()
        with mock.patch.object(lib, "state", side_effect=sqlite3.OperationalError("locked")):
            result = lib.archive_sources(ids)
        self.assertIsNone(result["state"])
        self.assertEqual(result["service"], before["service"])
        self.assertGreater(result["number"], before["number"])
        self.assertEqual(result["archived_sources"], ids)
        self.assertTrue(lib.state()["scan_failed"])
        self.assertEqual(len(result["entry_ids"]), 2)

    def test_action_film_archive_only_confirms_finished_sources(self):
        lib = self.library
        folder = self.temporary.parent / "Movie"
        folder.mkdir()
        for name in ("First", "Second", "Third"):
            (folder / (name + ".mov")).write_bytes(sample_film(name, data=name.encode()))
        films = [s for s in lib.scan()["sources"] if s["metadata"]["kind"] == "film"]
        ids = [s["id"] for s in films]
        Path(films[1]["path"]).unlink()
        result = lib.archive_sources(ids)
        lib.transfer.thread.join(10)
        self.assertEqual(result["archived_sources"], [])
        transfer = lib.transfer.snapshot()
        self.assertTrue(transfer["error"])
        self.assertEqual(transfer["archived_sources"], ids[:1])
        self.assertEqual(transfer["files_done"], 1)

    def test_action_base_map_recheck_failure_after_a_move_preserves_report(self):
        lib = self.library
        paths = [self.maps / f"{n}.mvar" for n in range(3)]
        for path in paths:
            path.write_bytes(sample_base_map())
        lib.scan()
        own = whfm_library.own_mcc_file

        def busy(path, root):
            if path == paths[1] and not paths[0].exists():
                raise PermissionError(13, "locked")
            return own(path, root)

        with mock.patch.object(whfm_library, "own_mcc_file", busy):
            result = lib.delete_empty_files(self.listed(*paths))
        self.assertEqual(result["moved"], [str(paths[0]), str(paths[2])])
        self.assertEqual(result["failed"], [{"path": str(paths[1]), "reason": "error", "code": 13}])
        self.assertEqual(result["state"]["skipped"], 1)
        self.assertTrue(paths[1].exists())

    def test_receipt_images_use_final_files_even_if_cleanup_is_busy(self):
        lib = self.library
        for failure in (False, True):
            with self.subTest(failure=failure):
                key = self.import_source()
                directory = lib.archive / "images" / key
                directory.mkdir(parents=True)
                old = directory / ("a" * 32 + "-gr.webp")
                old.write_bytes(b"old version")
                error = sqlite3.OperationalError("locked") if failure else None
                with mock.patch.object(lib, "cleanup_image_files", return_value=[], side_effect=error):
                    result = lib.delete_entries([key])
                self.assertEqual(result["kept"], [str(old)])
                self.assertEqual(result["unchecked"], [])
                self.assertEqual(list(directory.iterdir()), [old])

    def test_receipt_images_report_neither_retried_paths_nor_nonexistent_folders(self):
        lib = self.library
        key = self.import_source()
        lib.add_screenshot(key, "shot.png", PNG)
        directory = lib.archive / "images" / key
        path = next(directory.iterdir())
        unlink, count = Path.unlink, 0

        def busy(candidate, *args, **kwargs):
            nonlocal count
            if candidate == path:
                count += 1
                if count == 1:
                    raise PermissionError("locked")
            return unlink(candidate, *args, **kwargs)

        with mock.patch.object(Path, "unlink", busy):
            result = lib.delete_entries([key])
        self.assertEqual(count, 2)
        self.assertFalse(directory.exists())
        self.assertEqual((result["kept"], result["unchecked"]), ([], []))
        key = self.import_source()
        with mock.patch.object(lib, "cleanup_image_files", side_effect=sqlite3.OperationalError("locked")):
            result = lib.delete_entries([key])
        self.assertEqual((result["kept"], result["unchecked"]), ([], []))

    def test_receipt_locked_picture_is_counted_once_and_an_unreadable_folder_is_separate(self):
        lib = self.library
        key = self.import_source()
        lib.add_screenshot(key, "shot.png", PNG)
        directory = lib.archive / "images" / key
        path = next(directory.iterdir())
        unlink = Path.unlink

        def busy(candidate, *args, **kwargs):
            if candidate == path:
                raise PermissionError("locked")
            return unlink(candidate, *args, **kwargs)

        foreign = directory / "manual.txt"
        foreign.write_bytes(b"keep")
        with mock.patch.object(Path, "unlink", busy):
            result = lib.delete_entries([key])
        self.assertEqual(result["other_files"], [str(foreign)])
        self.assertEqual((result["kept"], result["unchecked"]), ([str(path)], []))
        key = self.import_source()
        directory = lib.archive / "images" / key
        directory.mkdir(parents=True)
        iterdir = Path.iterdir

        def denied(candidate):
            if candidate == directory:
                raise PermissionError("locked")
            return iterdir(candidate)

        with mock.patch.object(Path, "iterdir", denied):
            result = lib.delete_entries([key])
        self.assertEqual((result["kept"], result["unchecked"]), ([], [str(directory)]))

    def test_receipt_missing_scan_after_partial_base_map_removal_keeps_correct_counts(self):
        lib = self.library
        paths = [self.maps / "first.mvar", self.temporary / "second.mvar"]
        for path in paths:
            path.write_bytes(sample_base_map())
        before = lib.scan()
        self.assertFalse(before["scan_failed"])

        def trash(path):
            if path == paths[1]:
                raise OSError(32, "locked")
            fake_trash(path)

        with mock.patch("whfm.library.move_to_trash", trash), mock.patch.object(lib, "read_folders", side_effect=sqlite3.OperationalError("busy")):
            result = lib.delete_empty_files(self.listed(*paths))
        self.assertIsNone(result["state"])
        self.assertEqual(result["service"], before["service"])
        self.assertGreater(result["number"], before["number"])
        self.assertEqual(result["moved"], [str(paths[0])])
        self.assertEqual(result["failed"], [{"path": str(paths[1]), "reason": "in_use", "code": 32}])
        after = lib.state()
        self.assertTrue(after["scan_failed"])
        self.assertEqual(after["skipped"], 1)
        self.assertEqual([item["path"] for item in after["skipped_files"]], [str(paths[1])])
        self.assertEqual(after["installed_count"], before["installed_count"] - 1)
        self.assertEqual(after["game_counts"]["test-profile"]["Halo3"]["map"], after["installed_count"])
        refreshed = lib.scan()
        self.assertFalse(refreshed["scan_failed"])
        self.assertEqual(after["game_counts"], refreshed["game_counts"])

    def test_receipt_unreadable_base_map_names_the_path_before_any_move(self):
        lib = self.library
        first, second = self.maps / "first.mvar", self.maps / "second.mvar"
        for path in (first, second):
            path.write_bytes(sample_base_map())
        lib.scan()

        def busy(path):
            if path == second:
                raise PermissionError("locked")
            return digest_file(path)

        with mock.patch.object(whfm_library, "digest_file", busy), self.assertRaisesRegex(LibraryError, "file_access") as error:
            lib.delete_empty_files(self.listed(first, second))
        self.assertEqual(error.exception.values, {"path": str(second)})
        self.assertTrue(first.exists() and second.exists())

    def test_receipt_early_catalog_error_cannot_bring_back_deleted_mcc_files(self):
        lib = self.library
        key = self.import_source()
        before = lib.scan()
        source = next(s for s in before["sources"] if s["path"] == str(self.source))
        original = lib.db
        calls = 0

        def unavailable():
            nonlocal calls
            calls += 1
            if calls == 2:  # installations were removed, now the first read inside read_folders fails
                raise sqlite3.OperationalError("busy")
            return original()

        with mock.patch.object(lib, "db", unavailable):
            result = lib.delete_mcc_files([source["id"]])
        self.assertEqual(result["moved"], [source["id"]])
        self.assertIsNone(result["state"])
        self.assertEqual(result["service"], before["service"])
        self.assertGreater(result["number"], before["number"])
        state = lib.edit_entry(key, {"notes": "after"})
        self.assertGreater(state["number"], result["number"])
        self.assertTrue(state["scan_failed"])
        self.assertNotIn(source["id"], lib.sources)
        self.assertNotIn(source, state["sources"])
        self.assertEqual(state["folder_counts"]["temporary"]["map"], 0)
        self.assertFalse(lib.scan()["scan_failed"])

    def test_strict_library_delete_survives_late_catalog_write_failure(self):
        self.delete_with_late_catalog_failure(lock_original=False)

    def test_protect303_late_catalog_failure_still_reports_both_unchecked_copies(self):
        self.delete_with_late_catalog_failure(lock_original=True)

    def delete_with_late_catalog_failure(self, lock_original):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        key = self.import_source()
        target = Path(lib.state()["entries"][0]["originals"][0]["path"])
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(download(self.original, 8))
        digest = digest_file(part)
        stage.ready.append((part, target.with_name(digest + ".mvar"), digest))
        stage.remember_destinations()
        other = self.unrelated
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["path"] == str(other)])
        post = self.served()
        revision = self.revisions()[key]
        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON sources BEGIN SELECT RAISE(FAIL, 'busy'); END")

        def lock_part(path):
            if path == part or lock_original and path == target:
                raise PermissionError("busy")
            return digest_file(path)

        with mock.patch.object(importing, "digest_file", lock_part):
            status, result = post("entry/delete", {"archive": str(lib.archive), "entry_ids": [key], "revisions": {key: revision}})
        self.assertEqual(status, 200)
        self.assertEqual(result["deleted"], [key])
        self.assertEqual(result["kept"], sorted([str(part), str(target)]) if lock_original else [str(part)])
        self.assertIsNone(result["state"])
        self.assertEqual(result["service"], lib.service)
        self.assertGreater(lib.state()["number"], result["number"])
        self.assertTrue(lib.state()["scan_failed"])
        if lock_original:
            self.assertEqual(target.read_bytes(), self.original)
        else:
            self.assertFalse(target.exists())
        self.assertEqual(part.read_bytes(), download(self.original, 8))
        self.assertTrue(self.source.exists())
        self.assertNotIn(key, {e["id"] for e in lib.state()["entries"]})

    def test_strict_rating_cannot_follow_a_rearchived_film_with_the_same_id(self):
        lib = self.library
        lib.save_settings({"show_ratings": True})
        key, _ = self.film("Again", b"match")
        post = self.served()
        body = {"entry_id": key, "archive": str(lib.archive), "rating": 10}
        first, = lib.state()["entries"]
        self.assertEqual(post("entry/rating", body)[1].get("error"), "invalid_request")
        old = {**body, "archived_at": first["archived_at"]}
        self.assertEqual(post("entry/rating", old)[0], 200)
        lib.check_shown([key], {key: first["revision"]})
        lib.delete_entries([key])
        again, _ = self.film("Again", b"match")
        self.assertEqual(again, key)
        self.assertEqual(post("entry/rating", old)[1].get("error"), "entry_missing")
        current, = lib.state()["entries"]
        self.assertIsNone(current["rating"])
        self.assertEqual(post("entry/rating", {**body, "archived_at": current["archived_at"]})[0], 200)

    @unittest.skipUnless(sys.platform == "win32", "Windows junctions")
    def test_strict_reveal_follows_only_a_verified_internal_game_junction(self):
        lib = self.library
        key = self.import_source()
        Path(lib.state()["entries"][0]["originals"][0]["path"]).unlink()
        inside, outside = self.mcc / "inside", self.root / "outside"
        self.temporary.rename(inside)
        outside.mkdir()
        (outside / self.source.name).write_bytes(self.original)
        with mock.patch.object(whfm_library, "show_in_file_manager") as show:
            for folder in (inside, outside):
                subprocess.run(["cmd", "/c", "mklink", "/J", str(self.temporary), str(folder)], capture_output=True, check=True)
                try:
                    lib.scan()
                    if folder == inside:
                        self.assertEqual(lib.reveal_entry(key), {"shown": str(inside / self.source.name)})
                        self.source.write_bytes(sample("replacement"))
                    with self.assertRaisesRegex(LibraryError, "reveal_denied"):
                        lib.reveal_entry(key)
                finally:
                    self.temporary.rmdir()
            show.assert_called_once_with(inside / self.source.name)

    def test_inventory_lookup_only_reports_folders_from_a_completed_inventory(self):
        lib = self.library
        ask = self.served()
        listing = os.scandir
        blocked = {self.maps.parent.parent / game / "Map" for game in ("HaloReach", "Halo3")}
        for folder in blocked:
            folder.mkdir(parents=True, exist_ok=True)
        paths = sorted(map(str, blocked))

        def denied(folder="."):
            if Path(folder) in blocked:
                raise PermissionError("locked")
            return listing(folder)

        def verify(state, folders):
            self.assertTrue(state["scan_failed"])
            self.assertEqual(state.get("unreadable_folders"), folders)
            with mock.patch.object(lib.creator_scan, "start") as start:
                for everything in (False, True):
                    answer = ask("creators/scan", {"all": everything, "archive": str(lib.archive),
                                "operation_id": "inventory", "service": lib.service,
                                "operation_epoch": lib.creator_scan.snapshot()["operation_epoch"]})
                    values = {"unreadable_folders": folders} if folders else {}
                    self.assertEqual(answer, (400, {"error": "scan_incomplete", "values": values}))
                start.assert_not_called()

        with mock.patch("os.scandir", denied):
            partial = lib.scan()
            verify(partial, paths)
            self.assertTrue(set(paths).issubset({w["path"] for w in partial["warnings"]}))
            with mock.patch.object(lib, "count_creators", side_effect=sqlite3.OperationalError("locked")):
                verify(lib.scan(), [])
            verify(lib.scan(), paths)
        with mock.patch.object(lib, "read_folders", side_effect=sqlite3.OperationalError("locked")):
            verify(lib.scan(), [])
        self.assertFalse(lib.scan()["scan_failed"])
        self.assertEqual(partial["unreadable_folders"], paths)

    def test_receipt_early_catalog_error_preserves_new_file_warning(self):
        lib = self.library
        before = lib.scan()
        self.assertFalse(before["warnings"])
        read, connect = Path.read_bytes, lib.db

        def busy(path):
            if path == self.unrelated:
                raise PermissionError("locked")
            return read(path)

        for _ in range(2):
            with mock.patch.object(Path, "read_bytes", busy), mock.patch.object(
                    lib, "db", side_effect=[sqlite3.OperationalError("locked"), connect()]):
                state = lib.scan()
            self.assertTrue(state["scan_failed"])
            self.assertEqual(state["sources"], before["sources"])
            self.assertEqual([w["path"] for w in state["warnings"]], [str(self.unrelated), str(lib.archive / "catalog.sqlite3")])
        self.assertEqual(lib.scan()["warnings"], [])

    def test_strict_catalog_warning_does_not_replace_a_scan_file_error(self):
        lib = self.library
        self.import_source()
        read = Path.read_bytes

        def busy(path):
            if path == self.unrelated:
                raise PermissionError("locked")
            return read(path)

        with mock.patch.object(Path, "read_bytes", busy), mock.patch.object(lib, "record_source", side_effect=sqlite3.OperationalError("locked")):
            state = lib.scan()
            lib.scan_warning(sqlite3.OperationalError("locked"))
        self.assertEqual([w["path"] for w in state["warnings"]], [str(self.unrelated), str(lib.archive / "catalog.sqlite3")])
        self.assertEqual(lib.state()["warnings"], state["warnings"])
        self.assertTrue(state["scan_failed"])
        self.assertFalse(lib.scan()["scan_failed"])

    def test_hotfix_cache_eviction_cannot_break_the_protection_check_under_a_writer(self):
        lib = self.library
        key = self.import_source()
        first = Path(lib.state()["entries"][0]["originals"][0]["path"])
        first.unlink()
        self.source.write_bytes(download(self.original, 7))
        lib.scan()
        self.import_source()
        with lib.db() as writer, lib.db() as db:
            writer.execute("BEGIN IMMEDIATE")
            db.execute("PRAGMA busy_timeout=0")
            self.assertTrue(lib.holds(db, key))
            self.assertFalse(db.in_transaction)
            self.assertEqual(lib.unarchived(list(s["id"] for s in lib.sources.values() if s["path"] == str(self.source))), {"unarchived": []})

    def test_hotfix_late_database_failure_keeps_mcc_deletion_results(self):
        lib = self.library
        self.import_source()
        duplicate = self.maps / "duplicate.mvar"
        duplicate.write_bytes(self.original)
        ids = {s["path"]: s["id"] for s in lib.scan()["sources"]}
        first, second = ids[str(self.source)], ids[str(duplicate)]
        holds = lib.holds

        def late(*args):
            if not self.source.exists():
                raise sqlite3.OperationalError("locked")
            return holds(*args)

        with mock.patch.object(lib, "holds", late), mock.patch.object(lib, "read_folders", side_effect=sqlite3.OperationalError("locked")):
            result = lib.delete_archived_files([first, second])
        self.assertEqual(result["moved"], [first])
        self.assertEqual(result["failed"], [{"id": second, "reason": "database", "code": None}])
        self.assertTrue(duplicate.exists())
        self.assertIsNone(result["state"])

    def test_hotfix_status_denied_does_not_block_an_edit_or_the_remaining_files(self):
        lib = self.library
        key = self.import_source()
        entry, = lib.install(key, "test-profile")["entries"]
        first = Path(entry["originals"][0]["path"])
        installed = Path(entry["installations"][0]["path"])
        stat, is_file = Path.stat, Path.is_file
        lstat = os.lstat

        def denied_lstat(candidate, *args, **kwargs):
            if candidate in (first, installed):
                raise PermissionError("locked")
            return lstat(candidate, *args, **kwargs)

        def denied(candidate, *args, **kwargs):
            if candidate in (first, installed):
                raise PermissionError("locked")
            return stat(candidate, *args, **kwargs)

        def denied_file(candidate, *args, **kwargs):
            # Some Python versions implement Path.is_file without calling Path.stat.
            if candidate in (first, installed):
                raise PermissionError("locked")
            return is_file(candidate, *args, **kwargs)

        with mock.patch.object(Path, "stat", denied), mock.patch.object(Path, "is_file", denied_file), \
                mock.patch.object(os, "lstat", denied_lstat):
            self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])
            entry, = lib.edit_entry(key, {"notes": "saved"})["entries"]
            self.assertFalse(entry["originals"][0]["there"])
            self.assertFalse(entry["installations"])
        self.assertEqual(lib.scan()["entries"][0]["notes"], "saved")

    def test_hotfix_reveal_checks_archive_then_source_and_rejects_replaced_files(self):
        lib = self.library
        key = self.import_source()
        first = Path(lib.state()["entries"][0]["originals"][0]["path"])
        first.unlink()
        self.source.write_bytes(download(self.original, 7))
        lib.scan()
        self.import_source()
        second, = first.parent.glob("*.mvar")
        first.write_bytes(self.original)
        lib.scan()
        stamp = first.stat().st_mtime_ns
        first.write_bytes(self.original[:-1] + b"X")
        os.utime(first, ns=(stamp, stamp))
        with lib.db() as db:
            self.assertEqual(lib.archive / lib.original_for(db, key, "mcc")["relative_path"], second)
        by_path = {o["path"]: o["present"] for o in lib.state()["entries"][0]["originals"]}
        self.assertEqual(by_path, {str(first): False, str(second): True})
        post = self.served()
        request = {"archive": str(lib.archive), "entry_id": key}
        with mock.patch.object(whfm_library, "show_in_file_manager") as show:
            self.assertEqual(post("reveal", request), (200, {"shown": str(second)}))
            show.assert_called_once_with(second)
            second.unlink()
            self.assertEqual(post("reveal", request), (200, {"shown": str(self.source)}))
            self.source.write_bytes(sample("replacement"))
            self.assertEqual(post("reveal", request)[1]["error"], "reveal_denied")
            self.assertEqual(show.call_count, 2)
            self.assertEqual(post("reveal", {"archive": str(lib.archive), "path": str(first)}), (200, {"shown": str(first)}))

    def test_hotfix_delete_only_verified_pending_originals_and_report_blocked_or_unclear(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        key = self.import_source()
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.unlink()
        self.source.unlink()
        candidates = {}
        for i, step in enumerate(("published", "recorded", "busy", "unrecorded", "swapped", "unrelated")):
            stage = Staging(lib.archive, ExitStack())
            part = stage.folder / "0.whfm-part"
            part.write_bytes(download(self.original if step != "unrelated" else sample("Other"), i))
            raw = digest_file(part)
            target = original.with_name(raw + ".mvar")
            stage.ready.append((part, target, raw))
            if step != "unrecorded":
                stage.remember_destinations()
            if step in ("published", "busy", "unrelated"):
                stage.publish(ExitStack())
                part = target
            if step == "swapped":
                other = self.root / "replacement"
                other.write_bytes(part.read_bytes())
                other.replace(part)
            candidates[step] = part
        read = digest_file

        def busy(path, *args):
            if path == candidates["busy"]:
                raise PermissionError("locked")
            return read(path, *args)

        with mock.patch("whfm.importing.digest_file", busy):
            result = lib.delete_entries([key])
        for step, path in candidates.items():
            with self.subTest(step=step):
                if step in ("published", "recorded"):
                    self.assertFalse(path.exists())
                    self.assertNotIn(str(path), result["kept"])
                else:
                    self.assertTrue(path.is_file())
                    self.assertIn(str(path), result["kept"])

    def test_hotfix_wrong_size_movie_part_skips_whole_file_read_with_maps_present(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        self.import_source()
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        with part.open("xb") as file:
            file.write(sample_film("Cut"))
            file.truncate(20 * 1024 * 1024)
        with mock.patch.object(importing, "digest_file", wraps=digest_file) as read:
            lib.open_archive()
        self.assertNotIn(mock.call(part), read.call_args_list)
        assert_unverified_part(self, lib, part)

    def test_service_replaced_movie_with_original_size_and_time_is_not_archived_under_the_old_id(self):
        lib = self.library
        key, movie = self.film("Alpha", b"one")
        original = movie.read_bytes()
        stamp = movie.stat().st_mtime_ns
        movie.write_bytes(sample_film("Bravo", data=b"two"))
        self.assertEqual(len(original), movie.stat().st_size)
        os.utime(movie, ns=(stamp, stamp))
        state = lib.scan()
        fresh = next(s["metadata"] for s in state["sources"] if s["path"] == str(movie))
        self.assertEqual(fresh["name"], "Bravo")
        self.assertEqual(fresh["raw_digest"], digest_file(movie))
        self.assertNotEqual(fresh["digest"], state["entries"][0]["digest"])
        self.assertEqual(state["entries"][0]["id"], key)
        self.assertEqual(Path(state["entries"][0]["originals"][0]["path"]).read_bytes(), original)
        lib.open_archive()
        with mock.patch.object(whfm_library, "digest_file", wraps=digest_file) as check:
            lib.scan()
        self.assertNotIn(mock.call(movie), check.call_args_list)

    def test_patch_large_local_repair_survives_before_and_after_publication(self):
        from contextlib import ExitStack
        from whfm import importing, sharing
        lib = self.library
        key = self.import_source()
        self.source.unlink()
        for index, step in enumerate(("published", "written", "recorded")):
            with self.subTest(step=step):
                folder = lib.archive / "files" / key
                for path in folder.glob("*.mvar"):
                    path.write_bytes(b"bad")
                stage = importing.Staging(lib.archive, ExitStack())
                part = stage.folder / "0.whfm-part"
                with part.open("xb") as file:
                    file.write(download(self.original, index + 1))
                    file.truncate(16 * 1024 * 1024 + 1)
                raw = digest_file(part)
                target = folder / (raw + ".mvar")
                stage.ready.append((part, target, raw))
                if step != "written":
                    stage.remember_destinations()
                if step == "published":
                    stage.publish(ExitStack())
                lib.open_archive()
                with lib.db() as db:
                    self.assertTrue(lib.holds(db, key))
                self.assertEqual(digest_file(target), raw)
                assert_known_part_gone(self, lib, part)
                self.assertFalse(stage.folder.exists())
                with self.assertRaises(OSError):
                    sharing.read_file(lib.archive, target.relative_to(lib.archive), sharing.MAX_ORIGINAL)

    def test_patch_recovery_retains_unchecked_variant_and_journal(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        key = self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.write_bytes(b"bad")
        data = download(self.original, 5)
        digest = hashlib.sha256(data).hexdigest()
        target = path.with_name(digest + ".mvar")
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        stage.ready.append((part, target, digest))
        stage.remember_destinations()
        stage.publish(ExitStack())
        with mock.patch.object(importing, "variant_digest", side_effect=OSError("cannot read")):
            lib.open_archive()
        self.assertEqual(target.read_bytes(), data)
        self.assertTrue((stage.folder / "destinations.jsonl").exists())
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, key))
        self.assertFalse(stage.folder.exists())

    def test_patch_recovery_recognizes_restored_original_and_retains_unlogged_download(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.write_bytes(b"bad")
        self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])
        path.write_bytes(self.original)
        stage = importing.Staging(lib.archive, ExitStack())
        (stage.folder / "0.whfm-part").write_bytes(download(self.original, 7))
        lib.open_archive()
        original, = lib.state()["entries"][0]["originals"]
        self.assertTrue(original["present"])
        assert_unverified_part(self, lib, stage.folder / "0.whfm-part")

    def test_patch_old_film_hash_and_0294_pair_are_checked_once_even_with_unchanged_dates(self):
        lib = self.library
        key, movie = self.film("Alpha", b"one")
        other = movie.with_name("unarchived.mov")
        other.write_bytes(sample_film("Other", data=b"two"))
        lib.scan()
        for path in (movie, other):
            stamp = path.stat().st_mtime_ns
            original = path.read_bytes()
            # This byte is in the header, outside the fields compared in 0.29.4.
            changed = bytearray(original)
            changed[37] ^= 1
            changed[-3] ^= 1
            path.write_bytes(changed)
            os.utime(path, ns=(stamp, stamp))
        with lib.db() as db:
            db.execute("DELETE FROM film_headers")
            db.execute("INSERT INTO film_headers SELECT path, sha256, ? FROM file_hashes WHERE path=?",
                       (hashlib.sha256(movie.read_bytes()[:HEADER_SIZE]).hexdigest(), str(movie)))
        with mock.patch.object(whfm_library, "digest_file", wraps=digest_file) as check:
            sources = {s["path"]: s for s in lib.scan()["sources"]}
            lib.open_archive()
            lib.scan()
        for path in (movie, other):
            with self.subTest(path=path):
                self.assertEqual(sources[str(path)]["metadata"]["raw_digest"], digest_file(path))
                self.assertEqual(check.call_args_list.count(mock.call(path)), 1)
        self.assertNotEqual(sources[str(movie)]["metadata"]["digest"], lib.state()["entries"][0]["digest"])
        self.assertEqual(lib.state()["entries"][0]["id"], key)

    def test_patch_film_upgrade_resumes_at_first_unverified_file(self):
        lib = self.library
        folder = self.temporary.parent / "Movie"
        folder.mkdir()
        a, b = folder / "a.mov", folder / "b.mov"
        a.write_bytes(sample_film("One"))
        b.write_bytes(sample_film("Two"))
        lib.scan()
        with lib.db() as db:
            db.execute("DELETE FROM film_headers")

        def interrupted(path):
            if path == b:
                raise KeyboardInterrupt
            return digest_file(path)

        with mock.patch.object(whfm_library, "digest_file", interrupted), self.assertRaises(KeyboardInterrupt):
            lib.scan()
        lib.open_archive()
        with mock.patch.object(whfm_library, "digest_file", wraps=digest_file) as read:
            lib.scan()
        self.assertNotIn(mock.call(a), read.call_args_list)
        self.assertIn(mock.call(b), read.call_args_list)

    def test_movie_replaced_with_same_header_size_and_time_is_rehashed_once(self):
        key, movie = self.film("same", b"x" * 8192)
        original = movie.read_bytes()
        movie.unlink()
        self.library.install(key)
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [key])
        reclaimer = self.root / "Reclaimer"
        second = reclaimer / "Films" / "same.film"
        second.parent.mkdir(parents=True)
        second.write_bytes(original)
        self.library.save_settings({"reclaimer_root": str(reclaimer)})
        state = self.library.scan()
        self.assertEqual([row["path"] for row in state["entries"][0]["installations"]], [str(movie)])
        changed = original[:-1] + b"y"
        self.assertEqual(original[:HEADER_SIZE], changed[:HEADER_SIZE])
        self.assertNotEqual(original, changed)
        for path in (movie, second):
            old = path.stat()
            new = path.with_suffix(".new")
            new.write_bytes(changed)
            os.utime(new, ns=(old.st_atime_ns, old.st_mtime_ns))
            new.replace(path)
            self.assertFalse(os.path.samestat(old, path.stat()))
            self.assertEqual((old.st_size, old.st_mtime_ns), (path.stat().st_size, path.stat().st_mtime_ns))
        self.library.close()
        with mock.patch.object(whfm_library, "digest_file", wraps=digest_file) as check:
            for _ in range(2):
                lib = Library(self.root / "state")
                try:
                    state = lib.scan()
                    self.assertFalse(state["scan_failed"])
                    self.assertEqual(state["entries"][0]["installations"], [])
                    for path in (movie, second):
                        source = next(s for s in state["sources"] if s["path"] == str(path))
                        self.assertEqual(source["metadata"]["raw_digest"], hashlib.sha256(changed).hexdigest())
                        self.assertEqual(check.call_args_list.count(mock.call(path)), 1)
                finally:
                    lib.close()

    def test_header_only_cache_upgrade_resumes_after_restart(self):
        lib = self.library
        folder = self.temporary.parent / "Movie"
        folder.mkdir()
        a, b = folder / "a.mov", folder / "b.mov"
        for path in (a, b):
            path.write_bytes(sample_film(path.stem, data=b"x" * 8192))
        lib.scan()
        with lib.db() as db:
            for path in (a, b):
                old = "verified:" + hashlib.sha256(path.read_bytes()[:HEADER_SIZE]).hexdigest()
                db.execute("UPDATE film_headers SET header = ? WHERE path = ?", (old, str(path)))

        def interrupted(path):
            if path == b:
                raise KeyboardInterrupt
            return digest_file(path)

        with mock.patch.object(whfm_library, "digest_file", interrupted), self.assertRaises(KeyboardInterrupt):
            lib.scan()
        lib.close()
        restarted = Library(self.root / "state")
        self.addCleanup(restarted.close)
        with mock.patch.object(whfm_library, "digest_file", wraps=digest_file) as read:
            for _ in range(2):
                self.assertFalse(restarted.scan()["scan_failed"])
        self.assertNotIn(mock.call(a), read.call_args_list)
        self.assertEqual(read.call_args_list.count(mock.call(b)), 1)

    def test_movie_without_file_id_never_reuses_cache(self):
        path = self.root / "no-id.mov"
        data = sample_film("No ID")
        path.write_bytes(data)
        info = mock.Mock(st_dev=1, st_ino=0, st_size=len(data), st_mtime_ns=1, st_ctime_ns=2, st_birthtime_ns=2)
        cached = {str(path): {"size": len(data), "mtime_ns": 1, "sha256": "stale",
                              "header": "verified:2:1:0:2:" + hashlib.sha256(data[:HEADER_SIZE]).hexdigest()}}
        with mock.patch("os.fstat", return_value=info), mock.patch.object(Path, "stat", return_value=info):
            metadata = self.library.read_film(path, cached, [])
        self.assertEqual(metadata["raw_digest"], hashlib.sha256(data).hexdigest())
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT header FROM film_headers WHERE path = ?", (str(path),)).fetchone())

    def test_patch_cached_films_read_only_the_header_of_each_game(self):
        lib = self.library
        sizes = {}
        for game, expected in (("HaloReach", 129188), ("Halo3ODST", 64788), ("Halo4", 186468), ("Halo2A", 186468)):
            path = self.temporary.parent.parent / game / "Movie" / "test.mov"
            path.parent.mkdir(parents=True)
            path.write_bytes(sample_game_film(game, data=bytes(24000)))
            sizes[path] = expected
        lib.scan()
        seen = {}
        original = Path.open

        def measure(path, *args, **kwargs):
            stream = original(path, *args, **kwargs)
            if path in sizes:
                read = stream.read

                def count(length=-1):
                    block = read(length)
                    seen[path] = seen.get(path, 0) + len(block)
                    return block
                stream.read = count
            return stream

        with mock.patch.object(Path, "open", measure):
            state = lib.scan()
        self.assertEqual(seen, sizes)
        self.assertEqual([s["metadata"]["metadata_status"] for s in state["sources"]
                          if s["metadata"]["kind"] == "film"], ["read"] * 4)

    def test_patch_missing_unreadable_or_disproved_hash_cannot_be_reused(self):
        lib = self.library
        key = self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        for cause in ("missing", "unreadable", "disproved"):
            with self.subTest(cause=cause):
                path.write_bytes(self.original)
                self.assertTrue(lib.scan()["entries"][0]["originals"][0]["present"])
                stamp = path.stat().st_mtime_ns
                if cause == "missing":
                    path.unlink()
                    lib.scan()
                elif cause == "unreadable":
                    stat = Path.stat

                    def busy(candidate, *args, **kwargs):
                        if candidate == path:
                            raise PermissionError("locked")
                        return stat(candidate, *args, **kwargs)

                    with mock.patch.object(Path, "stat", busy):
                        lib.read_folders()
                path.write_bytes(self.original[:-1] + b"X")
                os.utime(path, ns=(stamp, stamp))
                if cause == "disproved":
                    with lib.db() as db:
                        self.assertFalse(lib.holds(db, key))
                    self.assertFalse(lib.state()["entries"][0]["originals"][0]["present"])
                lib.open_archive()
                self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])

    def test_service_movie_changed_between_header_and_hash_is_not_mixed(self):
        lib = self.library
        path = self.temporary.parent / "Movie" / "new.mov"
        path.parent.mkdir()
        path.write_bytes(sample_film("Alpha", data=b"one"))
        stamp = path.stat().st_mtime_ns
        changed = []

        def replace(movie, *args):
            if movie == path and not changed:
                movie.write_bytes(sample_film("Bravo", data=b"two"))
                os.utime(movie, ns=(stamp, stamp))
                changed.append(True)
            return digest_file(movie, *args)

        with mock.patch.object(whfm_library, "digest_file", replace):
            state = lib.scan()
        self.assertTrue(changed)
        for source in state["sources"]:
            if source["path"] == str(path):
                self.assertEqual(source["metadata"]["name"], "Bravo")
                self.assertEqual(source["metadata"]["raw_digest"], digest_file(path))
        next_read = next(s for s in lib.scan()["sources"] if s["path"] == str(path))
        self.assertEqual(next_read["metadata"]["name"], "Bravo")
        self.assertEqual(next_read["metadata"]["raw_digest"], digest_file(path))

    def test_service_unreadable_damaged_copy_never_appears_healthy(self):
        lib = self.library
        self.import_source()
        entry, = lib.state()["entries"]
        path = Path(entry["originals"][0]["path"])
        path.write_bytes(b"damaged")
        self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])
        actual = whfm_library.digest_file

        def busy(candidate):
            if candidate == path:
                raise PermissionError("locked")
            return actual(candidate)

        with mock.patch.object(whfm_library, "digest_file", busy):
            self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])

    def test_service_damage_does_not_follow_a_failed_scan_after_a_switch(self):
        lib = self.library
        self.import_source()
        entry, = lib.state()["entries"]
        relative = entry["originals"][0]["relative_path"]
        other = self.root / "Other"
        import shutil
        shutil.copytree(lib.archive, other, ignore=shutil.ignore_patterns("whfm.lock"))
        (lib.archive / relative).write_bytes(b"damaged")
        self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])
        with mock.patch.object(lib, "read_folders", side_effect=OSError("unavailable")):
            state = lib.save_settings({"archive_root": str(other)})
        self.assertTrue(state["warnings"])
        self.assertTrue(state["entries"][0]["originals"][0]["there"])
        self.assertFalse(state["entries"][0]["originals"][0]["present"])  # new archive still unverified
        self.assertTrue(lib.scan()["entries"][0]["originals"][0]["present"])

    def test_service_repair_on_settings_change_is_visible_at_once(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        key, movie = self.film("Settings", b"copy")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"damaged")
        self.assertFalse(lib.scan()["entries"][0]["originals"][0]["present"])
        stage = Staging(lib.archive, ExitStack())
        (stage.folder / "0.whfm-part").write_bytes(movie.read_bytes())
        state = lib.save_settings({"detail": 2})
        self.assertEqual(original.read_bytes(), movie.read_bytes())
        self.assertTrue(state["entries"][0]["originals"][0]["present"])

    def test_protect303_delete_refuses_changed_unreadable_or_swapped_originals(self):
        from whfm import importing
        lib = self.library
        for reason in ("different", "unreadable", "swapped", "same"):
            with self.subTest(reason=reason):
                key = self.import_source()
                target = Path(lib.state()["entries"][0]["originals"][0]["path"])
                other = sample("Other")
                if reason == "different":
                    target.write_bytes(other)

                def checked(path):
                    if path == target and reason == "unreadable":
                        raise PermissionError("locked")
                    digest = digest_file(path)
                    if path == target and reason == "swapped":
                        path.write_bytes(other)
                    return digest

                with mock.patch.object(importing, "digest_file", checked):
                    result = lib.delete_entries([key])
                self.assertEqual(result["deleted"], [key])
                if reason == "same":
                    self.assertFalse(target.exists())
                else:
                    self.assertEqual(target.read_bytes(), self.original if reason == "unreadable" else other)
                    self.assertIn(str(target), result["kept"] + result["unchecked"])
                    self.assertEqual((result["kept"] + result["unchecked"]).count(str(target)), 1)
                    self.assertFalse(result["state"]["entries"])

    def test_protect303_delete_keeps_repair_backups_separate_from_changed_originals(self):
        lib = self.library
        key = self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.write_bytes(b"damaged")
        source = next(s for s in lib.scan()["sources"] if s["path"] == str(self.source))
        repaired = lib.archive_sources([source["id"]])
        saved, = repaired["repair_backups"]
        path.write_bytes(sample("Keep"))
        result = lib.delete_entries([key])
        self.assertEqual(result["repair_backups"], [saved])
        self.assertEqual(result["kept"], [str(path)])
        self.assertEqual(Path(saved).read_bytes(), b"damaged")
        self.assertEqual(path.read_bytes(), sample("Keep"))
        self.assertFalse(result["unchecked"] or result["other_files"])

    def test_protect303_film_parts_require_their_own_content_check(self):
        lib = self.library
        key, movie = self.film("Original", b"mine")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        different = sample_film("Other", data=b"keep")
        parts = [original.with_suffix(ext) for ext in (".mov.part", ".film.part")]
        for part in parts:
            part.write_bytes(different)
        lib.open_archive()
        state = lib.scan()
        for part in parts:
            self.assertEqual(part.read_bytes(), different)
            self.assertIn(str(part), [entry["path"] for entry in state["warnings"]])
        source = next(s for s in state["sources"] if s["path"] == str(movie))
        lib.archive_sources([source["id"]])
        lib.transfer.thread.join(10)
        self.assertCountEqual(lib.transfer.snapshot()["kept"], list(map(str, parts)))
        parts[0].write_bytes(original.read_bytes())
        lib.open_archive()
        self.assertFalse(parts[0].exists())
        result = lib.delete_entries([key])
        self.assertFalse(original.exists())
        self.assertEqual(parts[1].read_bytes(), different)
        self.assertEqual(result["kept"], [str(parts[1])])

    def test_protect303_foreign_reclaimer_json_stays_at_any_archive_path(self):
        lib = self.library
        folder = self.root / "TestReclaimer" / "Maps"
        folder.mkdir(parents=True)
        local = folder / "first.json"
        local.write_bytes(reclaimer_map("Stored"))
        lib.save_settings({"reclaimer_root":str(folder.parent)})
        for source_path in (local, self.source):
            source = next(s for s in lib.scan()["sources"] if s["path"] == str(source_path))
            key, = lib.archive_sources([source["id"]])["entry_ids"]
            entry = next(e for e in lib.state()["entries"] if e["id"] == key)
            path = Path(entry["originals"][0]["path"])
            for other in (reclaimer_map("Other"), reclaimer_gametype("Personal"), b'{"name":"List","games":[]}'):
                path.write_bytes(other)
                lib.scan()
                with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                    lib.archive_sources([source["id"]])
                self.assertEqual(error.exception.values, {"path":str(path)})
                self.assertEqual(path.read_bytes(), other)
                self.assertFalse((lib.archive / "replaced-originals").exists())

    def test_protect303_large_film_damage_is_backed_up_before_zip_or_mcc_repair(self):
        from whfm import sharing, importing
        lib = self.library
        key, movie = self.film("Large", b"stored")
        entry, = lib.state()["entries"]
        path = Path(entry["originals"][0]["path"])
        package = sharing.prepare(lib, selection=[key])
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()
        source = next(s for s in lib.scan()["sources"] if s["path"] == str(movie))
        for archive in (False, True):
            with path.open("wb") as file:
                file.write(b"incomplete")
                file.truncate(16 * 1024 * 1024 + 1 + archive)
            expected = digest_file(path)
            if archive:
                lib.archive_sources([source["id"]])
                lib.transfer.thread.join(15)
                status = lib.transfer.snapshot()
                self.assertEqual(status["error"], "")
                saved, = status["repair_backups"]
            else:
                plan = importing.Import(lib, str(lib.archive), data)
                self.addCleanup(plan.close)
                saved, = plan.preview["repair_backups"]
                plan.apply()
            self.assertEqual(digest_file(Path(saved)), expected)
            self.assertEqual(path.read_bytes(), movie.read_bytes())
        path.write_bytes(sample_film("Other"))
        with mock.patch.object(whfm_library, "copy_file", wraps=copy_file) as copy:
            lib.archive_sources([source["id"]])
            lib.transfer.thread.join(10)
            status = lib.transfer.snapshot()
            self.assertEqual((status["error"], status["error_values"]), ("import_occupied", {"path":str(path)}))
            copy.assert_not_called()

    def test_protect303_rearchive_reconnects_a_legacy_catalog_path(self):
        lib = self.library
        key = self.import_source()
        entry, = lib.state()["entries"]
        registered = Path(entry["originals"][0]["path"])
        wrong = registered.with_name("old.mvar")
        registered.unlink()
        with lib.db() as db:
            db.execute("UPDATE originals SET relative_path=? WHERE entry_id=?", (wrong.relative_to(lib.archive).as_posix(), key))
        registered.write_bytes(sample("Keep"))
        with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
            self.import_source()
        self.assertEqual(error.exception.values["path"], str(registered))
        self.assertEqual(registered.read_bytes(), sample("Keep"))
        registered.unlink()
        self.assertEqual(self.import_source(), key)
        with lib.db() as db:
            self.assertTrue(lib.holds(db, key))
        self.assertEqual(registered.read_bytes(), self.original)
        original, = lib.state()["entries"][0]["originals"]
        self.assertEqual(original["path"], str(registered))

    def test_protect303_film_unregistered_occupied_path_is_reported_before_copy(self):
        lib = self.library
        folder = self.mcc / "Temporary/UserContent/Halo3/Movie"
        folder.mkdir(parents=True)
        movie = folder / "movie.mov"
        movie.write_bytes(sample_film("My movie"))
        source = next(s for s in lib.scan()["sources"] if s["path"] == str(movie))
        raw = source["metadata"]["raw_digest"]
        blocked = lib.archive / "files" / raw[:32] / (raw + ".mov")
        blocked.parent.mkdir(parents=True)
        blocked.write_bytes(sample_film("Unregistered"))
        lib.archive_sources([source["id"]])
        lib.transfer.thread.join(10)
        status = lib.transfer.snapshot()
        self.assertEqual((status["error"], status["error_values"]), ("import_occupied", {"path":str(blocked)}))
        self.assertEqual(blocked.read_bytes(), sample_film("Unregistered"))
        self.assertFalse(lib.state()["entries"])

    def repair_package(self, keys):
        from whfm import importing, sharing
        package = sharing.prepare(self.library, selection=keys)
        self.addCleanup(package.close)
        package.file.seek(0)
        data = package.file.read()

        def preview():
            plan = importing.Import(self.library, str(self.library.archive), data)
            self.addCleanup(plan.close)
            return plan
        return preview

    def test_protect303_backup_blockers_name_the_actual_path(self):
        import errno
        from whfm import importing
        lib = self.library
        preview = self.repair_package([self.import_source()])
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"unknown")
        plan = preview()
        saved, = map(Path, plan.preview["repair_backups"])
        saved.mkdir(parents=True)
        for action in (preview, plan.apply, self.import_source):
            with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                action()
            self.assertEqual(error.exception.values, {"path":str(saved)})
            self.assertTrue(saved.is_dir())
            self.assertEqual(original.read_bytes(), b"unknown")
        saved.rmdir()
        for cause, code in ((PermissionError("blocked"), "file_access"), (OSError(errno.ENOSPC, "full"), "share_space")):
            with mock.patch.object(importing, "copy_file", side_effect=cause):
                for action in (plan.apply, self.import_source):
                    with self.assertRaisesRegex(LibraryError, code) as error:
                        action()
                    self.assertEqual(error.exception.values, {"path":str(saved)})
                    self.assertEqual(original.read_bytes(), b"unknown")
                    self.assertFalse(any(saved.parent.iterdir()))
        saved.parent.rmdir()
        saved.parent.write_bytes(b"foreign")
        with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
            preview()
        self.assertEqual(error.exception.values, {"path":str(saved.parent)})
        self.assertEqual(saved.parent.read_bytes(), b"foreign")

    def test_protect303_reuse_verified_backup_and_recheck_space_when_applying(self):
        from whfm import sharing
        lib = self.library
        preview = self.repair_package([self.import_source()])
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"damaged")
        plan = preview()
        saved, = map(Path, plan.preview["repair_backups"])
        extra = plan.preview["added_size"] - len(b"damaged")
        self.assertEqual(extra, len(self.original))
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"damaged")
        self.assertEqual(preview().preview["added_size"], extra)
        with mock.patch.object(sharing, "check_space") as check:
            plan.apply()
        check.assert_called_once_with(lib.archive, extra)
        self.assertEqual((saved.read_bytes(), original.read_bytes()), (b"damaged", self.original))

    def test_protect303_failed_second_backup_rolls_back_only_our_redundant_copy(self):
        from whfm import importing
        lib = self.library
        keys = lib.archive_sources([s["id"] for s in lib.scan()["sources"]])["entry_ids"]
        preview = self.repair_package(keys)
        paths = [Path(e["originals"][0]["path"]) for e in lib.state()["entries"]]
        for path in paths:
            path.write_bytes(b"unknown")
        for changed in (False, True):
            plan = preview()
            first, second = map(Path, plan.preview["repair_backups"])
            attempts = []

            def fail(source, target, *, opened):
                if not attempts:
                    attempts.append(source)
                    return copy_file(source, target, opened=opened)
                if changed:
                    attempts[0].write_bytes(b"changed")
                with target.open("xb") as stream:
                    opened(os.fstat(stream.fileno()))
                    stream.write(b"partial")
                error = PermissionError("cannot finish second backup")
                error.partial_digest = hashlib.sha256(b"partial").hexdigest()
                raise error

            with mock.patch.object(importing, "copy_file", side_effect=fail):
                with self.assertRaisesRegex(LibraryError, "file_access") as error:
                    plan.apply()
            expected = {"path": str(second)}
            if changed:
                expected["repair_backups"] = [str(first)]
            self.assertEqual(error.exception.values, expected)
            self.assertFalse(second.exists())
            self.assertFalse(list((lib.archive / "replaced-originals").rglob("*.whfm-part")))
            if changed:
                self.assertEqual(attempts[0].read_bytes(), b"changed")
                self.assertEqual(first.read_bytes(), b"unknown")
            else:
                self.assertFalse((lib.archive / "replaced-originals").exists())
                self.assertEqual([p.read_bytes() for p in paths], [b"unknown", b"unknown"])

    def test_protect303_film_repair_refuses_a_blocked_backup_before_copying(self):
        from whfm import importing
        lib = self.library
        key, movie = self.film("Blocked", b"stored")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"damaged")
        saved = importing.backup_path(lib.archive, original, digest_file(original))
        saved.mkdir(parents=True)
        source = next(s for s in lib.scan()["sources"] if s["path"] == str(movie))
        with mock.patch.object(whfm_library, "copy_file", wraps=copy_file) as copy:
            lib.archive_sources([source["id"]])
            lib.transfer.thread.join(10)
            status = lib.transfer.snapshot()
            self.assertEqual((status["error"], status["error_values"]), ("import_occupied", {"path":str(saved)}))
            copy.assert_not_called()
        self.assertEqual(original.read_bytes(), b"damaged")
        self.assertTrue(saved.is_dir())

    def alternative_movie(self, *, mcc_source=True):
        lib = self.library
        movie_id, movie = self.film("Archive", b"stored")
        map_id = self.import_source()
        preview = self.repair_package([movie_id, map_id])
        lib.delete_entries([movie_id, map_id])
        folder = self.root / "Reclaimer" / "Films"
        folder.mkdir(parents=True)
        source = folder / "first.film"
        source.write_bytes(movie.read_bytes())
        if not mcc_source:
            # The final archive scan now records every place where the same film exists.
            # Keep the fixture bytes outside MCC when only the ZIP should introduce MCC.
            movie = movie.rename(self.root / "archive-copy.mov")
        lib.save_settings({"reclaimer_root": str(folder.parent)})
        sources = {s["path"]: s["id"] for s in lib.scan()["sources"]}
        lib.archive_sources([sources[str(source)]])
        lib.transfer.thread.join(10)
        before, = lib.state()["entries"]
        path = Path(before["originals"][0]["path"])
        self.assertEqual(path.suffix, ".film")
        path.write_bytes(b"old")
        return path, movie, sources[str(movie)] if mcc_source else None, preview

    def test_protect304_reuse_alternative_film_for_mixed_zip_and_revalidate_before_commit(self):
        lib = self.library
        old, movie, _, preview = self.alternative_movie(mcc_source=False)
        self.assertEqual(lib.state()["entries"][0]["places"], ["reclaimer"])
        target = old.with_suffix(".mov")
        target.write_bytes(movie.read_bytes())
        stale = preview()
        self.assertEqual(stale.preview["kept"], [str(old)])
        self.assertEqual(stale.preview["repair_backups"], [])
        self.assertEqual(stale.preview["added_size"], len(self.original))
        self.assertEqual(stale.preview["mcc_films"], ["Archive"])
        self.assertEqual(stale.preview["new"], 1)
        self.assertFalse(any(name.endswith(".mov") for name in stale.writes))
        target.write_bytes(sample_film("Other"))
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            stale.apply()
        self.assertEqual(target.read_bytes(), sample_film("Other"))
        self.assertEqual(len(lib.state()["entries"]), 1)
        with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
            preview()
        self.assertEqual(error.exception.values, {"path": str(target)})
        target.write_bytes(b"unknown")
        blocked = preview()
        self.assertEqual(blocked.preview["conflicts"], [{"name": "Archive", "field": "original", "path": str(target)}])
        self.assertFalse(blocked.preview["mcc_films"])
        target.write_bytes(movie.read_bytes())
        identity = target.stat().st_ino
        state = preview().apply()
        self.assertEqual(len(state["entries"]), 2)
        film = next(e for e in state["entries"] if e["metadata"]["kind"] == "film")
        self.assertEqual(film["originals"][0]["path"], str(target))
        self.assertTrue(film["originals"][0]["present"])
        self.assertEqual(film["places"], ["mcc", "reclaimer"])
        self.assertEqual(target.stat().st_ino, identity)
        self.assertEqual(old.read_bytes(), b"old")
        self.assertIn({"code": "unlisted_original", "path": str(old)}, state["warnings"])
        self.assertFalse(preview().changes)

    def test_protect304_reuse_alternative_film_reports_old_path_and_checks_first_copy_space(self):
        import errno
        lib = self.library
        old, movie, source_id, _ = self.alternative_movie()
        self.assertEqual(lib.state()["entries"][0]["places"], ["mcc", "reclaimer"])
        target = old.with_suffix(".mov")
        with mock.patch.object(whfm_library, "copy_file", side_effect=OSError(errno.ENOSPC, "full")):
            lib.archive_sources([source_id])
            lib.transfer.thread.join(10)
            status = lib.transfer.snapshot()
            self.assertEqual((status["error"], status["error_values"]), ("share_space", {"path": str(target)}))
        self.assertEqual(old.read_bytes(), b"old")
        self.assertFalse(target.exists())
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        target.write_bytes(movie.read_bytes())
        with mock.patch.object(whfm_library, "copy_file", side_effect=AssertionError("unnecessary copy")):
            lib.archive_sources([source_id])
            lib.transfer.thread.join(10)
            status = lib.transfer.snapshot()
        self.assertEqual(status["error"], "")
        self.assertEqual(status["kept"], [str(old)])
        self.assertEqual(status["repair_backups"], [])
        self.assertEqual(old.read_bytes(), b"old")
        state = lib.scan()
        self.assertEqual(state["entries"][0]["originals"][0]["path"], str(target))
        self.assertIn({"code": "unlisted_original", "path": str(old)}, state["warnings"])

    def test_protect304_historical_original_stays_visible_on_archive_and_delete(self):
        lib = self.library
        key = self.import_source()
        target = Path(lib.state()["entries"][0]["originals"][0]["path"])
        old = target.with_name("old.mvar")
        target.unlink()
        old.write_bytes(sample("Keep"))
        with lib.db() as db:
            db.execute("UPDATE originals SET relative_path=? WHERE entry_id=?", (old.relative_to(lib.archive).as_posix(), key))
        source = next(s for s in lib.scan()["sources"] if s["path"] == str(self.source))
        result = lib.archive_sources([source["id"]])
        self.assertEqual(result["kept"], [str(old)])
        self.assertEqual(target.read_bytes(), self.original)
        result = lib.delete_entries([key])
        self.assertEqual(result["other_files"], [str(old)])
        self.assertFalse(target.exists())
        self.assertEqual(old.read_bytes(), sample("Keep"))

    def test_protect305_reused_film_replaced_while_publishing_map_aborts_the_whole_zip(self):
        from whfm import importing
        lib = self.library
        old, movie, _, preview = self.alternative_movie()
        target = old.with_suffix(".mov")
        target.write_bytes(movie.read_bytes())
        plan = preview()
        publish = importing.Staging.publish
        foreign = sample_film("Another", data=b"stored")

        def swap(stage, rollback):
            publish(stage, rollback)
            before = target.stat()
            self.assertEqual(len(foreign), before.st_size)
            target.write_bytes(foreign)
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

        with mock.patch.object(importing.Staging, "publish", swap), self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()
        self.assertEqual((old.read_bytes(), target.read_bytes()), (b"old", foreign))
        entry, = lib.state()["entries"]
        self.assertEqual(entry["originals"][0]["path"], str(old))
        self.assertFalse(list((lib.archive / "files").rglob("*.mvar")))
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def verify_historical_film(self, archive):
        lib = self.library
        old, movie, source_id, preview = self.alternative_movie()
        name = old.with_name("before.film")
        old.rename(name)
        with lib.db() as db:
            db.execute("UPDATE originals SET relative_path=?", (name.relative_to(lib.archive).as_posix(),))
        if archive:
            lib.archive_sources([source_id])
            lib.transfer.thread.join(10)
            status = lib.transfer.snapshot()
            self.assertEqual(status["error"], "")
        else:
            plan = preview()
            status = plan.preview
            self.assertIn({"code": "unlisted_original", "path": str(name)}, plan.apply()["warnings"])
        self.assertEqual(status["kept"], [str(name)])
        saved, = status["repair_backups"]
        self.assertEqual((name.read_bytes(), Path(saved).read_bytes()), (b"old", b"old"))
        self.assertEqual(old.with_suffix(".mov").read_bytes(), movie.read_bytes())
        lib.open_archive()
        self.assertIn({"code": "unlisted_original", "path": str(name)}, lib.scan()["warnings"])

    def test_protect305_historical_film_retained_when_archiving(self):
        self.verify_historical_film(True)

    def test_protect305_historical_film_retained_after_zip_repair(self):
        self.verify_historical_film(False)

    def test_protect305_movie_space_errors_cover_staging_journal_and_publish(self):
        import errno
        lib = self.library
        old, movie, source_id, _ = self.alternative_movie()
        target = old.with_suffix(".mov")
        real = Path.open
        for fail in ("import.whfm", "destinations.jsonl", "marker.tmp"):
            with self.subTest(fail=fail):
                def blocked(path, mode="r", *args, **kwargs):
                    if path.name == fail and "x" in mode:
                        raise OSError(errno.ENOSPC, "full")
                    return real(path, mode, *args, **kwargs)

                with mock.patch.object(Path, "open", blocked):
                    lib.archive_sources([source_id])
                    lib.transfer.thread.join(10)
                    status = lib.transfer.snapshot()
                self.assertEqual(status["error"], "share_space")
                self.assertEqual(Path(status["error_values"]["path"]).name, fail)
                self.assertFalse(target.exists())
                lib.open_archive()
                self.assertEqual(old.read_bytes(), b"old")
                self.assertFalse(target.exists())
                self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_protect306_registered_film_at_commit_checks_bytes_invalidates_cache_and_counts_progress(self):
        from whfm import importing
        lib = self.library
        movie_id, movie = self.film("Archive", b"stored")
        map_id = self.import_source()
        preview = self.repair_package([movie_id, map_id])
        lib.delete_entries([map_id])
        entry, = lib.scan()["entries"]
        target = Path(entry["originals"][0]["path"])
        foreign = sample_film("Another", data=b"stored")
        original = movie.read_bytes()
        self.assertEqual(len(foreign), len(original))
        publish = importing.Staging.publish

        def change():
            before = target.stat()
            target.write_bytes(foreign)
            os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))

        def swap(stage, rollback):
            publish(stage, rollback)
            change()

        for before in (True, False):
            with self.subTest(before=before):
                target.write_bytes(original)
                lib.scan()
                plan = preview()
                progress = []
                plan.progress = lambda done, total: progress.append((done, total))
                if before:
                    change()
                with mock.patch.object(importing.Staging, "publish", publish if before else swap):
                    with self.assertRaisesRegex(LibraryError, "import_expired"):
                        plan.apply()
                self.assertEqual(target.read_bytes(), foreign)
                self.assertFalse(list((lib.archive / "files").rglob("*.mvar")))
                with lib.db() as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM file_hashes WHERE path=?", (str(target),)).fetchone())
                lib.open_archive()
                entry, = lib.scan()["entries"]
                self.assertFalse(entry["originals"][0]["present"])
        target.write_bytes(original)
        lib.scan()
        steps = []
        plan = preview()
        plan.progress = lambda done, total: steps.append((done, total))
        self.assertEqual(len(plan.apply()["entries"]), 2)
        self.assertEqual((steps[0], steps[-1]), ((0, len(original)), (len(original), len(original))))

    def test_protect306_completed_zip_and_archive_report_the_locked_old_film(self):
        lib = self.library
        old, movie, source_id, preview = self.alternative_movie()
        target = old.with_suffix(".mov")
        with blocked_removal(lambda path: path == old):
            result = preview().apply()
        self.assertEqual(result["kept"], [str(old)])
        self.assertIn({"code": "unlisted_original", "path": str(old)}, result["warnings"])
        self.assertEqual(old.read_bytes(), b"old")
        lib.open_archive()
        self.assertFalse(old.exists())
        self.assertEqual(target.read_bytes(), movie.read_bytes())
        target.rename(old)
        old.write_bytes(b"damaged")
        with lib.db() as db:
            db.execute("UPDATE originals SET relative_path=? WHERE relative_path=?",
                       (old.relative_to(lib.archive).as_posix(), target.relative_to(lib.archive).as_posix()))
        with blocked_removal(lambda path: path == old):
            lib.archive_sources([source_id])
            lib.transfer.thread.join(10)
        status = lib.transfer.snapshot()
        self.assertEqual((status["error"], status["kept"]), ("", [str(old)]))
        self.assertEqual(old.read_bytes(), b"damaged")
        self.assertEqual(target.read_bytes(), movie.read_bytes())

    def test_protect306_zip_and_movie_journal_errors_report_the_locked_backup(self):
        import errno
        lib = self.library
        old, _, source_id, preview = self.alternative_movie()
        plan = preview()
        saved, = map(Path, plan.preview["repair_backups"])
        opened = Path.open

        def full(path, mode="r", *args, **kwargs):
            if path.name == "destinations.jsonl" and "x" in mode:
                raise OSError(errno.ENOSPC, "full")
            return opened(path, mode, *args, **kwargs)

        for archive in (False, True):
            with self.subTest(archive=archive):
                with mock.patch.object(Path, "open", full), blocked_removal(lambda path: path == saved):
                    if archive:
                        lib.archive_sources([source_id])
                        lib.transfer.thread.join(10)
                        status = lib.transfer.snapshot()
                        self.assertEqual(status["error"], "share_space")
                        values = status["error_values"]
                    else:
                        with self.assertRaisesRegex(LibraryError, "share_space") as error:
                            plan.apply()
                        values = error.exception.values
                self.assertEqual(Path(values["path"]).name, "destinations.jsonl")
                self.assertEqual(values["repair_backups"], [str(saved)])
                self.assertEqual((old.read_bytes(), saved.read_bytes()), (b"old", b"old"))
                saved.unlink()

    def test_service_legacy_movie_parts_are_removed_only_next_to_a_whole_original(self):
        lib = self.library
        key, movie = self.film("Legacy", b"recording")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        parts = [original.with_suffix(ext) for ext in (".mov.part", ".film.part")]
        for part in parts:
            part.write_bytes(movie.read_bytes()[:32])
        original.write_bytes(b"damaged")
        lib.open_archive()
        self.assertTrue(all(p.exists() for p in parts))
        original.write_bytes(movie.read_bytes())
        lib.open_archive()
        self.assertFalse(any(p.exists() for p in parts))

    def test_service_skips_hashing_a_part_too_large_for_any_recorded_original(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        self.film("Small", b"recording")
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        with part.open("xb") as file:
            file.truncate(20 * 1024 * 1024)
        with mock.patch.object(importing, "digest_file", wraps=digest_file) as read:
            lib.open_archive()
        self.assertNotIn(mock.call(part), read.call_args_list)
        assert_unverified_part(self, lib, part)

    def test_service_busy_legacy_part_does_not_stop_the_next_film(self):
        lib = self.library
        key, first = self.film("First", b"recording")
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.unlink()
        part = path.with_suffix(".mov.part")
        part.write_bytes(first.read_bytes()[:32])
        other = first.with_name("another.mov")
        other.write_bytes(sample_film("Two", data=b"two"))
        ids = {s["path"]: s["id"] for s in lib.scan()["sources"]}
        with blocked_removal(lambda path: path == part):
            lib.archive_sources([ids[str(first)], ids[str(other)]])
            lib.transfer.thread.join(10)
        self.assertFalse(lib.transfer.snapshot()["error"])
        self.assertEqual(len(lib.state()["entries"]), 2)
        self.assertEqual(part.read_bytes(), first.read_bytes()[:32])
        lib.open_archive()
        self.assertFalse(part.exists())

    def test_service_copy_file_syncs_before_returning(self):
        target = self.root / "part"
        with mock.patch("os.fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            copy_file(self.source, target)
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_service_recovery_leaves_an_intact_variant_and_an_occupied_target_alone(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        self.import_source()
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        data = download(self.original, 7)
        target = original.with_name(hashlib.sha256(data).hexdigest() + ".mvar")
        stage = Staging(lib.archive, ExitStack())
        (stage.folder / "0.mvar.whfm-part").write_bytes(data)
        lib.open_archive()
        assert_unverified_part(self, lib, stage.folder / "0.mvar.whfm-part")
        self.assertFalse(target.exists())
        self.assertEqual(original.read_bytes(), self.original)
        original.write_bytes(b"damaged")
        target.write_bytes(b"keep")
        stage = Staging(lib.archive, ExitStack())
        part = stage.folder / "0.mvar.whfm-part"
        part.write_bytes(data)
        lib.open_archive()
        self.assertEqual(target.read_bytes(), b"keep")
        self.assertEqual(part.read_bytes(), data)
        target.unlink()
        lib.open_archive()
        self.assertEqual(target.read_bytes(), data)
        assert_known_part_gone(self, lib, part)

    def test_service_pending_variant_survives_another_failed_recovery(self):
        import sqlite3
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        self.import_source()
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.unlink()
        self.source.unlink()
        data = download(self.original, 9)
        target = original.with_name(hashlib.sha256(data).hexdigest() + ".mvar")
        stage = Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        self.fail_on("originals")
        with self.assertRaises(sqlite3.IntegrityError):
            lib.open_archive()
        self.assertFalse(target.exists())
        self.assertEqual(part.read_bytes(), data)
        self.works_again()
        lib.open_archive()
        self.assertEqual(target.read_bytes(), data)
        assert_known_part_gone(self, lib, part)

    def test_service_recovers_an_interrupted_download_with_different_raw_bytes(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        key = self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        self.source.unlink()
        for step in ("written", "recorded", "published"):
            with self.subTest(step=step):
                for original in path.parent.glob("*.mvar"):
                    original.write_bytes(b"damaged")
                data = download(self.original, ("written", "recorded", "published").index(step) + 1)
                digest = hashlib.sha256(data).hexdigest()
                target = path.with_name(digest + ".mvar")
                stage = importing.Staging(lib.archive, ExitStack())
                part = stage.folder / "0.whfm-part"
                part.write_bytes(data)
                stage.ready.append((part, target, digest))
                if step != "written":
                    stage.remember_destinations()
                if step == "published":
                    stage.publish(ExitStack())
                lib.open_archive()
                with lib.db() as db:
                    self.assertTrue(lib.holds(db, key))
                self.assertEqual(target.read_bytes(), data)
                assert_known_part_gone(self, lib, part)
                self.assertFalse(stage.folder.exists())

    def test_recovery_blocked_original_keeps_a_published_repair_and_its_journal(self):
        from contextlib import ExitStack
        from whfm import importing
        from whfm.transfer import file_identity
        lib = self.library
        key, movie = self.film("Again", b"film")
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        alternate = path.with_suffix(".film")
        path.write_bytes(b"damaged")
        stage = importing.Staging(lib.archive, ExitStack())
        stage.repairs[alternate] = (path.relative_to(lib.archive).as_posix(), file_identity(path), digest_file(path))
        part = stage.folder / "0.whfm-part"
        raw = movie.read_bytes()
        part.write_bytes(raw)
        stage.ready.append((part, alternate, path.stem))
        stage.remember_destinations()
        stage.publish(ExitStack())
        movie.unlink()

        def blocked(candidate, *args):
            if candidate == path:
                raise PermissionError("scanner")
            return digest_file(candidate, *args)

        with mock.patch.object(importing, "digest_file", blocked):
            lib.open_archive()
        self.assertTrue(alternate.exists())
        self.assertEqual(alternate.read_bytes(), raw)
        self.assertTrue((stage.folder / "destinations.jsonl").is_file())
        lib.open_archive()
        self.assertFalse(stage.folder.exists())
        with lib.db() as db:
            self.assertTrue(lib.holds(db, key))

    def test_recovery_blocked_part_waits_and_a_second_interruption_keeps_the_only_copy(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        _, movie = self.film("pending", b"recording")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"damaged")
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        raw = movie.read_bytes()
        part.write_bytes(raw)
        stage.ready.append((part, original, original.stem))
        stage.remember_destinations()
        movie.unlink()

        def blocked(candidate, *args):
            if candidate == original:
                raise PermissionError("scanner")
            return digest_file(candidate, *args)

        with mock.patch.object(importing, "digest_file", blocked):
            lib.open_archive()
        self.assertEqual(part.read_bytes(), raw)
        self.assertTrue((stage.folder / "destinations.jsonl").exists())
        with mock.patch.object(importing, "copy_file", side_effect=OSError("disk full")):
            lib.open_archive()
        self.assertEqual(part.read_bytes(), raw)
        self.assertEqual(original.read_bytes(), b"damaged")
        lib.open_archive()
        self.assertEqual(original.read_bytes(), raw)
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_recovery_complete_legacy_part_survives_without_a_movie_source(self):
        lib = self.library
        key, movie = self.film("legacy", b"recording")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.write_bytes(b"damaged")
        part = original.with_suffix(".film.part")
        raw = movie.read_bytes()
        part.write_bytes(raw)
        movie.unlink()
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, key))
        self.assertEqual(Path(lib.state()["entries"][0]["originals"][0]["path"]).read_bytes(), raw)
        self.assertFalse(part.exists())

    def test_recovery_complete_part_before_the_journal_repairs_a_registered_movie(self):
        from contextlib import ExitStack
        from whfm.importing import Staging
        lib = self.library
        key, movie = self.film("staged", b"recording")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        original.unlink()
        stage = Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        raw = movie.read_bytes()
        part.write_bytes(raw)
        movie.unlink()
        lib.open_archive()
        self.assertTrue(original.exists())
        self.assertEqual(original.read_bytes(), raw)
        assert_known_part_gone(self, lib, part)

    def test_recovery_film_source_checked_even_when_the_archive_is_whole(self):
        lib = self.library
        key, movie = self.film("before", b"recording")
        archived = Path(lib.state()["entries"][0]["originals"][0]["path"])
        source = next(s for s in lib.scan()["sources"] if s["filename"] == movie.name)
        movie.write_bytes(sample_film("after", data=b"other"))
        lib.archive_sources([source["id"]])
        lib.transfer.thread.join(10)
        self.assertEqual(lib.transfer.snapshot()["error"], "source_changed")
        self.assertEqual(digest_file(archived), archived.stem)

    def test_recovery_screenshot_checks_the_film_before_and_after_conversion(self):
        lib = self.library
        key, movie = self.film("again", b"another")
        opened = lib.state()["entries"][0]["archived_at"]
        server = Server(("127.0.0.1", 0), lib)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/api/screenshot/upload?entry_id={key}&archive={quote(str(lib.archive))}"
        convert = lib.convert_screenshot

        def replace(*args):
            converted = convert(*args)
            with lib.lock:
                lib.delete_entries([key])
                source = next(s for s in lib.scan()["sources"] if s["filename"] == movie.name)
                lib.archive_sources([source["id"]])
            lib.transfer.thread.join(10)
            return converted

        def upload():
            query = url + "&archived_at=" + quote(opened)
            with self.assertRaises(HTTPError) as caught, urlopen(Request(query, PNG, {"Content-Type": "application/octet-stream"}), timeout=15):
                pass
            with caught.exception as response:
                self.assertEqual(json.load(response)["error"], "entry_missing")

        with mock.patch.object(lib, "convert_screenshot", replace):
            upload()
        with mock.patch.object(lib, "convert_screenshot", side_effect=AssertionError("stale upload should not start")):
            upload()
        new, = lib.state()["entries"]
        self.assertEqual(new["id"], key)
        self.assertNotEqual(new["archived_at"], opened)
        self.assertEqual(new["screenshots"], [])

    def test_recovery_creator_status_is_a_single_snapshot(self):
        scan = CreatorScan()
        entered, finished = threading.Event(), threading.Event()
        seen = []

        def observe():
            entered.set()
            seen.append(scan.snapshot())
            finished.set()

        with scan.lock:
            scan.status.update(total=1, found=1)
            thread = threading.Thread(target=observe)
            thread.start()
            self.assertTrue(entered.wait(2))
            partial = finished.wait(0.1)
            scan.status["done"] = 1
        thread.join(3)
        self.assertFalse(partial)
        self.assertEqual((seen[0]["found"], seen[0]["done"], seen[0]["open"]), (1, 1, 0))

    def test_patch_old_form_cannot_save_a_draft_onto_a_new_film(self):
        lib = self.library
        key, movie = self.film("again", b"test")
        old, = lib.state()["entries"]
        lib.delete_entries([key])
        self.assertEqual(self.film("again", b"test")[0], key)
        status, result = self.served()("entry", {"archive": str(lib.archive), "entry_id": key,
                                                 "archived_at": old["archived_at"], "values": {"notes": "old"},
                                                 "previous": {"notes": ""}})
        self.assertEqual(status, 400)
        self.assertEqual(result["error"], "entry_changed")
        self.assertEqual(lib.state()["entries"][0]["notes"], "")

    def test_safeload_uncommitted_map_is_recovered_by_the_import_journal(self):
        from whfm.importing import Staging
        lib = self.library
        self.fail_on("sources")
        with mock.patch.object(Staging, "undo"), mock.patch.object(Staging, "finish"), self.assertRaises(sqlite3.Error):
            self.import_source()
        self.assertEqual(len(list(lib.archive.glob(".whfm-import-*/destinations.jsonl"))), 1)
        target, = (lib.archive / "files").rglob("*.mvar")
        self.source.unlink()
        for _ in range(2):
            lib.open_archive()
            self.assertEqual(target.read_bytes(), self.original)
            self.assertIn({"code": "unlisted_original", "path": str(target)}, lib.scan()["warnings"])
            self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_safeload_part_of_an_interrupted_map_is_in_a_marked_folder(self):
        lib = self.library
        observed = []
        fsync = os.fsync

        def observe(fd):
            fsync(fd)
            if not observed:
                observed.extend(lib.archive.rglob("*.whfm-part"))

        with mock.patch("os.fsync", observe):
            self.import_source()
        self.assertTrue(observed)
        self.assertTrue(observed[0].parent.name.startswith(".whfm-import-"))

    def test_safeload_after_commit_cleans_only_the_recorded_damaged_film(self):
        from whfm.importing import Staging
        lib = self.library
        key, movie = self.film("original", b"first")
        damaged = Path(lib.state()["entries"][0]["originals"][0]["path"])
        damaged.write_bytes(b"damaged")
        films = self.root / "Reclaimer" / "Films"
        films.mkdir(parents=True)
        (films / "original.film").write_bytes(movie.read_bytes())
        lib.save_settings({"reclaimer_root": str(films.parent)})
        item = next(s for s in lib.scan()["sources"] if s["filename"] == "original.film")
        with mock.patch.object(Staging, "finish"):
            lib.archive_sources([item["id"]])
            lib.transfer.thread.join(10)
        self.assertTrue(damaged.exists())
        self.assertEqual(damaged.with_suffix(".film").read_bytes(), movie.read_bytes())
        lib.open_archive()
        self.assertFalse(damaged.exists())
        self.assertEqual(damaged.with_suffix(".film").read_bytes(), movie.read_bytes())
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_safeload_missing_map_stops_the_whole_selection(self):
        lib = self.library
        ids = {s["path"]: s["id"] for s in lib.scan()["sources"]}
        self.unrelated.unlink()
        with self.assertRaisesRegex(LibraryError, "source_missing"):
            lib.archive_sources([ids[str(self.source)], ids[str(self.unrelated)]])
        self.assertFalse(lib.state()["entries"])
        self.assertNotIn(ids[str(self.unrelated)], lib.sources)

    def test_safeload_map_restored_while_writing_survives_catalog_failure(self):
        lib = self.library
        self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.unlink()
        fsync, restored = os.fsync, []

        def restore(fd):
            fsync(fd)
            if not restored:
                path.write_bytes(self.original)
                restored.append(path.stat().st_ino)

        self.fail_on("sources")
        with mock.patch("os.fsync", restore), self.assertRaises((LibraryError, OSError, sqlite3.Error)):
            self.import_source()
        self.assertTrue(restored)
        self.assertTrue(path.exists())
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (restored[0], self.original))

    def test_safeload_rollback_leaves_an_identical_replacement(self):
        from whfm import importing
        lib = self.library
        self.import_source()
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        path.unlink()
        replacement = self.root / "replacement"
        replacement.write_bytes(self.original)
        original_id = replacement.stat().st_ino
        take_back = importing.take_back

        def fail(*args):
            self.assertTrue(path.is_file())
            if os.name == "nt":
                with self.assertRaises(PermissionError):
                    replacement.replace(path)  # protected until the failed transaction releases the handle
            else:
                replacement.replace(path)
            raise sqlite3.OperationalError("catalog failure")

        def rollback(target, digest, published, *, check):
            self.assertEqual(target, path)
            self.assertTrue(callable(check))
            if os.name == "nt":
                replacement.replace(path)  # now the rollback must detect the new file ID
            return take_back(target, digest, published, check=check)

        with mock.patch.object(lib, "record_source", fail), mock.patch.object(importing, "take_back", rollback), \
                self.assertRaises((LibraryError, sqlite3.Error)):
            self.import_source()
        self.assertTrue(path.exists())
        self.assertEqual((path.stat().st_ino, path.read_bytes()), (original_id, self.original))

    def test_safeload_film_preserves_unregistered_file_of_the_other_type(self):
        lib = self.library
        key, movie = self.film("original", b"first")
        target = Path(lib.state()["entries"][0]["originals"][0]["path"])
        target.write_bytes(b"damaged")
        other = target.with_suffix(".film")
        foreign = sample_film("Another", data=b"not the recorded film")
        other.write_bytes(foreign)
        reclaimer = self.root / "Reclaimer"
        films = reclaimer / "Films"
        films.mkdir(parents=True)
        (films / "original.film").write_bytes(movie.read_bytes())
        lib.save_settings({"reclaimer_root": str(reclaimer)})
        item = next(s for s in lib.scan()["sources"] if s["filename"] == "original.film")
        lib.archive_sources([item["id"]])
        lib.transfer.thread.join(10)
        self.assertEqual(other.read_bytes(), foreign)
        self.assertTrue(lib.transfer.snapshot()["error"])
        self.assertEqual(Path(lib.state()["entries"][0]["originals"][0]["path"]), target)

    def test_safeload_restored_film_with_same_date_survives_catalog_failure(self):
        lib = self.library
        key, movie = self.film("again", b"abc")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        raw = movie.read_bytes()
        # A readable changed film must stop before copying. Use a broken header for the in-flight repair.
        original.write_bytes(b"!" + raw[1:])
        stamp = original.stat().st_mtime_ns
        source = next(s for s in lib.scan()["sources"] if s["filename"] == movie.name)
        self.fail_on("sources")

        def repaired(*args):
            digest = copy_file(*args)
            original.write_bytes(raw)
            os.utime(original, ns=(stamp, stamp))
            movie.unlink()
            return digest

        with mock.patch("whfm.library.copy_file", repaired), mock.patch.object(lib, "read_folders"):
            lib.archive_sources([source["id"]])
            lib.transfer.thread.join(10)
        self.assertFalse(movie.exists())
        self.assertTrue(original.exists())
        self.assertEqual(original.read_bytes(), raw)

    def test_safeload_restart_finds_a_whole_alternate_film_and_cleans_only_its_parts(self):
        lib = self.library
        key, movie = self.film("again", b"abc")
        original = Path(lib.state()["entries"][0]["originals"][0]["path"])
        raw = movie.read_bytes()
        original.write_bytes(b"broken")
        alternate = original.with_suffix(".film")
        alternate.write_bytes(raw)  # stopped immediately before the catalog commit
        movie.unlink()
        foreign = original.parent / "other.film.part"
        foreign.write_bytes(b"unrelated")
        for path in (original, alternate):
            path.with_name(path.name + ".part").write_bytes(raw)
        lib.open_archive()
        with lib.db() as db:
            self.assertTrue(lib.holds(db, key))
        self.assertEqual([p for p in original.parent.glob("*.part")], [foreign])
        self.assertEqual(foreign.read_bytes(), b"unrelated")
        self.assertEqual(sum(p.read_bytes() == raw for p in original.parent.iterdir()), 1)
        self.assertIn("mcc", lib.state()["entries"][0]["places"])

    def test_safeload_delete_removes_an_interrupted_part_of_the_other_suffix(self):
        lib = self.library
        key, movie = self.film("again", b"abc")
        path = Path(lib.state()["entries"][0]["originals"][0]["path"])
        part = path.with_suffix(".film.part")
        part.write_bytes(movie.read_bytes())
        lib.delete_entries([key])
        self.assertFalse(part.exists())

    def test_a_catalog_that_cannot_be_written_leaves_no_file_behind(self):
        source_id = next(source["id"] for source in self.library.scan()["sources"] if source["path"] == str(self.source))
        self.fail_on("sources")
        with self.assertRaises(sqlite3.Error):
            self.library.archive_sources([source_id])
        self.assertEqual([path for path in (self.library.archive / "files").rglob("*")], [])
        self.works_again()
        entry_id = self.library.archive_sources([source_id])["entry_ids"][0]
        film_id, film = self.film("asq_catalog", b"catalog")
        film.unlink()
        before = {path for path in self.mcc.rglob("*") if path.is_file()}
        self.fail_on("installations")
        for target in ("test-profile", "temporary"):
            self.source.unlink(missing_ok=True)
            with self.assertRaises(sqlite3.Error):
                self.library.install(entry_id, target)
        with mock.patch.object(Library, "read_folders"):  # the profile's own files are noted there, too
            self.library.restore_film(film_id)
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "operation_failed")
        self.assertEqual({path for path in self.mcc.rglob("*") if path.is_file()}, before - {self.source})

    def test_a_copy_whose_thread_does_not_start_blocks_nothing(self):
        entry_id = self.import_source()
        held = {}

        def hold(folder):
            stream = held[Path(folder).name] = BytesIO()
            return stream
        with mock.patch("whfm.library.hold", hold):
            library = Library(self.root / "state")
            library.scan()
            library.creator_ids = {"0009000000000777"}
            with mock.patch("threading.Thread.start", side_effect=RuntimeError("can't start new thread")):
                with self.assertRaises(RuntimeError):
                    library.install_batch([entry_id], "test-profile")
                with self.assertRaises(RuntimeError):
                    library.start_creator_scan()
            self.assertEqual((library.transfer.snapshot()["running"], library.creator_scan.snapshot()["running"]), (False, False))
            first = held["Archive"]
            library.save_settings({"archive_root": str(self.root / "Next")})
            self.assertTrue(first.closed)
            library.save_settings({"archive_root": str(self.root / "Archive")})
            library.install_batch([entry_id], "test-profile")  # and the next one runs
            library.transfer.thread.join(10)
            self.assertEqual([item["status"] for item in library.transfer.snapshot()["results"]], ["installed"])

    def test_both_names_of_a_halo_2_game_type_are_compared_in_full(self):
        name = "\U0001F600\U0001F600 one"
        good = bytearray(sample_halo2(name))
        self.assertEqual(parse_game_variant(bytes(good), "gametype", "Halo2")["name"], name)
        other = "\U0001F600\U0001F600 onx".encode("utf-16-le")
        good[304:304 + len(other)] = other
        self.assertEqual(parse_game_variant(bytes(good), "gametype", "Halo2")["metadata_status"], "unknown")

    def test_another_library_can_be_opened_while_the_old_drive_is_away(self):
        self.import_source()
        self.library.archive.rename(self.root / "drive-away")
        state = self.library.save_settings({"archive_root": str(self.root / "New")})
        self.assertEqual((state["archive"], state["entries"]), (str(self.root / "New"), []))


# Only the new tests: everything WorkflowTest itself holds runs there.
for name in [name for name in dir(WorkflowTest) if name.startswith("test_")]:
    setattr(SecondLookTest, name, None)


class OneWhfmTest(unittest.TestCase):
    """Two WHFM on one library undid each other's work; the second one now opens nothing."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="whfm-one-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def other(self, archive):
        """Another WHFM, a process of its own, with this library open until it is ended."""
        code = ("import sys; from pathlib import Path; from whfm.hold import hold; held = hold(Path(sys.argv[1])); "
                "print(bool(held), flush=True); sys.stdin.read()")
        archive.mkdir(parents=True, exist_ok=True)
        process = subprocess.Popen([sys.executable, "-c", code, str(archive)], cwd=whfm_texts.ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.stdin.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.assertEqual(process.stdout.readline().strip(), "True")
        return process

    def test_a_library_open_in_another_whfm_is_not_opened(self):
        archive = self.root / "state/Library"
        process = self.other(archive)
        with mock.patch("whfm.library.hold", GUARD["real_hold"]):
            with self.assertRaisesRegex(LibraryError, "library_in_use"):
                Library(self.root / "state")
            self.assertEqual([path.name for path in archive.iterdir()], ["whfm.lock"])  # nothing was begun
            with self.assertRaisesRegex(SystemExit, "already open in another WHFM"):
                open_library(self.root / "state")
            process.kill()  # as after a crash: the lock goes by itself, once the process has ended
            process.wait()
            library = Library(self.root / "state")
            self.addCleanup(library.close)
            self.assertIsNone(GUARD["real_hold"](archive))
            library.save_settings({"theme": "light"})  # the own library is not in its own way
            library.close()
            GUARD["real_hold"](archive).close()

    def test_an_open_library_can_be_read_and_packed(self):
        """Backups read every file; one that lets nobody else in ends them (Compress-Archive in PowerShell did)."""
        held = GUARD["real_hold"](self.root)
        self.addCleanup(held.close)
        shell = shutil.which("powershell")
        code = f"$s = [IO.File]::Open('{self.root / 'whfm.lock'}', 'Open', 'Read', 'Read'); $s.Length; $s.Close()" if shell else ""
        if shell:  # the way .NET opens a file for reading, allowing others to read only
            self.assertEqual(subprocess.run([shell, "-NoProfile", "-Command", code], capture_output=True, text=True, timeout=60).stdout.strip(), "0")
        with ZipFile(self.root / "copy.zip", "w") as pack:
            pack.write(self.root / "whfm.lock", "whfm.lock")
        self.assertIsNone(GUARD["real_hold"](self.root))

    def test_no_file_of_whfm_warns_when_it_is_compiled(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            for path in sorted((whfm_texts.ROOT / "whfm").glob("*.py")):
                compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_switching_to_a_library_in_use_or_failing_to_store_it_changes_nothing(self):
        first, second = self.root / "First", self.root / "Second"
        with mock.patch("whfm.library.hold", GUARD["real_hold"]):
            library = Library(self.root / "state")
            self.addCleanup(library.close)
            library.save_settings({"mcc_root": str(self.root / "MCC"), "archive_root": str(first)})
            stored = library.config_file.read_bytes()
            process = self.other(second)
            with self.assertRaisesRegex(LibraryError, "library_in_use"):
                library.save_settings({"archive_root": str(second)})
            process.kill()
            process.wait()
            replace = Path.replace

            def full(path, target):
                if Path(target).name == "settings.json":
                    raise OSError(28, "No space left on device")
                return replace(path, target)
            with mock.patch.object(Path, "replace", full), self.assertRaises(OSError):
                library.save_settings({"archive_root": str(second), "theme": "light"})
            # The first library is still the open one, in every respect.
            self.assertEqual((library.archive, library.config["archive_root"], library.config["theme"]), (first, str(first), "dark"))
            self.assertEqual(library.config_file.read_bytes(), stored)
            self.assertIsNone(GUARD["real_hold"](first))
            GUARD["real_hold"](second).close()
            library.create_folder("map", "Forts")
            with closing(sqlite3.connect(first / "catalog.sqlite3")) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM folders").fetchone()[0], 1)
            library.save_settings({"archive_root": str(second)})  # and later it works
            self.assertEqual(library.archive, second)
            GUARD["real_hold"](first).close()

    def test_settings_in_use_at_the_start_end_it_instead_of_being_replaced(self):
        library = Library(self.root / "state")
        library.save_settings({"archive_root": str(self.root / "Mine"), "theme": "light"})
        stored = library.config_file.read_bytes()
        read, tries = Path.read_bytes, []

        def locked(path, times):
            if path.name == "settings.json" and len(tries) < times:
                tries.append(path)
                raise PermissionError(13, "in use")
            return read(path)
        with mock.patch("whfm.library.time.sleep"):
            with mock.patch.object(Path, "read_bytes", lambda path: locked(path, 3)):  # for a moment only
                self.assertEqual(Library(self.root / "state").archive, self.root / "Mine")
            tries.clear()
            with mock.patch.object(Path, "read_bytes", lambda path: locked(path, 10 ** 6)), self.assertRaisesRegex(SystemExit, "cannot read its settings"):
                open_library(self.root / "state")
        self.assertEqual(library.config_file.read_bytes(), stored)

    def test_the_default_profile_comes_back_with_its_folder(self):
        mcc = self.root / "MCC"
        for profile in ("p1", "p2"):
            (mcc / "LocalFiles" / profile / "Halo3/Map").mkdir(parents=True)
        library = Library(self.root / "state")
        library.save_settings({"mcc_root": str(mcc), "profile": "p2"})
        mcc.rename(self.root / "away")
        library = Library(self.root / "state")
        self.assertEqual(library.scan()["settings"]["profile"], "")
        library.save_settings({"theme": "light"})
        self.assertEqual(library.state()["chosen_profile"], "p2")  # the form shows and sends the choice, not what stands in for it
        library.save_settings({"mcc_root": str(mcc), "profile": "p2"})
        (self.root / "away").rename(mcc)
        self.assertEqual(library.scan()["settings"]["profile"], "p2")
        self.assertEqual(Library(self.root / "state").scan()["settings"]["profile"], "p2")
        (mcc / "LocalFiles/p2").rename(self.root / "p2")  # another one chosen while it is away: that one stays
        self.assertEqual(library.scan()["settings"]["profile"], "p1")
        library.save_settings({"mcc_root": str(mcc), "profile": "p1"})
        (self.root / "p2").rename(mcc / "LocalFiles/p2")
        self.assertEqual(Library(self.root / "state").scan()["settings"]["profile"], "p1")

    def test_a_second_profile_does_not_become_the_default_by_itself(self):
        mcc = self.root / "MCC"
        (mcc / "LocalFiles/p5/Halo3/Map").mkdir(parents=True)
        library = Library(self.root / "state")
        self.assertEqual(library.save_settings({"mcc_root": str(mcc)})["settings"]["profile"], "p5")  # nobody chose one
        (mcc / "LocalFiles/p1/Halo3/Map").mkdir(parents=True)
        self.assertEqual(library.scan()["settings"]["profile"], "p5")
        library.save_settings({"theme": "light"})
        self.assertEqual(Library(self.root / "state").scan()["settings"]["profile"], "p5")

    def test_a_switch_that_fails_at_any_step_leaves_the_library_that_was_open(self):
        mcc, first, second = self.root / "MCC", self.root / "First", self.root / "Second"
        (mcc / "LocalFiles/p1/Halo3/Map").mkdir(parents=True)
        (mcc / "LocalFiles/p1/Halo3/Map/a.mvar").write_bytes(sample())
        library = Library(self.root / "state")
        library.save_settings({"mcc_root": str(mcc), "archive_root": str(first)})
        library.archive_sources(list(library.sources))
        stored, before, real = library.config_file.read_bytes(), unnumbered(library.state()), Library.state

        def broken(library):  # the answer about the new library cannot be made
            if library.archive == second:
                raise sqlite3.DatabaseError("file is not a database")
            return real(library)
        with mock.patch.object(Library, "state", broken), self.assertRaises(sqlite3.DatabaseError):
            library.save_settings({"mcc_root": str(self.root / "Other"), "archive_root": str(second)})
        self.assertEqual((library.archive, library.config_file.read_bytes()), (first, stored))
        self.assertEqual(unnumbered(library.state()), before)
        self.assertEqual(len(library.sources), 1)
        # A folder that cannot be read does not keep anybody from switching; the page says what was not read.
        with mock.patch.object(Library, "read_folders", side_effect=OSError(5, "no answer")):
            state = library.save_settings({"archive_root": str(second)})
        self.assertEqual((state["archive"], state["sources"], [warning["code"] for warning in state["warnings"]]), (str(second), [], ["scan_file"]))
        self.assertEqual(json.loads(library.config_file.read_text(encoding="utf-8"))["archive_root"], str(second))
        self.assertEqual((state["first_start"], state["settings_problem"]), (False, None))

    def test_a_folder_of_reclaimer_that_cannot_be_listed_does_not_stop_a_refresh(self):
        reclaimer_root, listed = self.root / "Reclaimer", Path.iterdir
        (reclaimer_root / "Game Modes").mkdir(parents=True)
        library = Library(self.root / "state")
        with mock.patch.object(Path, "iterdir", lambda path: (_ for _ in ()).throw(OSError(5, "no answer")) if path.name == "Game Modes" else listed(path)):
            state = library.save_settings({"mcc_root": str(self.root / "MCC"), "reclaimer_root": str(reclaimer_root)})
        self.assertTrue(state["reclaimer"]["present"])


class LanguagesTest(unittest.TestCase):
    """One file per language, English where a text is missing."""

    def test_every_language_file_fits_english(self):
        self.assertEqual({"en", "de", "es", "fr", "it", "nb", "pl", "pt-BR", "ru"} - set(whfm_texts.TEXTS), set())
        self.assertEqual({path.stem for path in whfm_texts.LOCALES.glob("*.json")}, set(whfm_texts.TEXTS))  # none that WHFM would leave out
        for language in whfm_texts.TEXTS:
            keys = []  # a key that stands twice is no error for a reader of JSON: the first text is simply lost
            json.loads((whfm_texts.LOCALES / f"{language}.json").read_text(encoding="utf-8"), object_pairs_hook=lambda pairs: keys.extend(key for key, _ in pairs))
            self.assertEqual(sorted(key for key in set(keys) if keys.count(key) > 1), [], language)
            found = whfm_texts.problems(language)
            self.assertEqual((found["unknown"], found["placeholders"]), ([], []), language)
            # The page leaves out the parts with 0, so each needs its own number between the dots.
            parts = whfm_texts.text(language, "import_links").split(" · ")
            self.assertEqual([part.count("{") for part in parts], [0, 1, 1, 1, 1], language)
            if language in ("en", "de"):
                self.assertEqual(found["missing"], [], language)
            elif found["missing"]:
                print(f"{language}: {len(found['missing'])} of {len(whfm_texts.TEXTS['en'])} texts are still in English", file=sys.stderr)

    def test_only_the_very_first_start_is_one(self):
        with tempfile.TemporaryDirectory(prefix="whfm-first-") as temp:
            folder = Path(temp) / "state"
            library = Library(folder)
            self.assertEqual((library.state()["first_start"], library.state()["settings"]["language"]), (True, "en"))
            self.assertTrue(Library(folder).state()["first_start"])  # looking alone stores nothing
            library.save_settings({"theme": "light"})
            self.assertFalse(library.state()["first_start"])
            self.assertFalse(Library(folder).state()["first_start"])
            (folder / "settings.json").write_text("{broken", encoding="utf-8")  # damaged settings are no first start
            self.assertFalse(Library(folder).state()["first_start"])

    def test_no_name_stands_in_capitals(self):
        """MCC writes some map names in capitals, beside others that are not. Short forms such as NMPD stay."""
        loud = [(language, key, text) for language, words in whfm_texts.TEXTS.items() for key, text in words.items()
                if key.startswith(("map.", "mcc.")) and any(len(word) > 4 and word.isalpha() and word.isupper() for word in re.split(r"[^\w]+", text))]
        self.assertEqual(loud, [])

    def test_the_start_guide_and_the_start_script_speak_every_language(self):
        for path, content in whfm_texts.start_files().items():
            self.assertEqual(path.read_bytes(), content, f"{path.name} is older than the texts: python -m whfm.texts --write")
        script = (whfm_texts.ROOT / "start.cmd").read_bytes().decode("utf-8")
        long = [(language, line) for language, words in whfm_texts.TEXTS.items() for key in ("start_guide", "portable_guide", "start_installing", "start_no_python", "start_failed")
                for line in words.get(key, "").split("\n") if len(line) > 78]
        self.assertEqual(long, [])  # a window of the command line has 80 columns
        for language in [language for language, words in whfm_texts.TEXTS.items() if words.get("start_guide")]:
            self.assertIn(whfm_texts.TEXTS[language]["start_guide"].split("\n")[0], (whfm_texts.ROOT / "START.txt").read_text(encoding="utf-8"))
            for key in ("start_installing", "start_no_python", "start_failed"):
                self.assertIn(f"echo {whfm_texts.TEXTS[language][key].splitlines()[0]}", script)
        with mock.patch.dict(whfm_texts.TEXTS, {"es": {**whfm_texts.TEXTS["es"], "start_failed": "a & b"}}):
            with self.assertRaisesRegex(ValueError, "start_failed"):  # cmd would run b
                whfm_texts.start_files()

    def test_what_is_missing_is_named_and_shown_in_english(self):
        with tempfile.TemporaryDirectory(prefix="whfm-languages-") as temp:
            root = Path(temp)
            english = {"language_name": "English", "language_short": "EN", "a": "A {name}", "maps": "{count} maps", "maps_one": "1 map", "b": "B"}
            polish = {"language_name": "Polski", "language_short": "PL", "a": "A bez nazwy", "maps": "{count} map", "maps_one": "1 mapa", "maps_few": "{count} mapy", "maps_many": "map", "extra": "x"}
            french = {"language_name": "Français", "a": "A {name}", "maps": "{count} cartes", "maps_one": "1 carte", "b": ""}
            for name, content in {"en": english, "pl": polish, "fr": french, "xx-nothing": english, "de": {"a": "no name"}, "it": {"language_name": "Italiano", "a": 1}}.items():
                (root / f"{name}.json").write_text(json.dumps(content), encoding="utf-8")
            (root / "nb.json").write_text("{broken", encoding="utf-8")
            with mock.patch.object(whfm_texts, "TEXTS", whfm_texts.load(root)):
                self.assertEqual([{key: value for key, value in language.items() if key != "unavailable"} for language in whfm_texts.languages()], [{"code": "en", "name": "English", "short": "EN"}, {"code": "fr", "name": "Français", "short": "FR"}, {"code": "pl", "name": "Polski", "short": "PL"}])
                self.assertEqual(whfm_texts.problems("pl"), {"missing": ["b"], "unknown": ["extra"], "placeholders": ["a", "maps_many"]})
                self.assertEqual(whfm_texts.problems("fr"), {"missing": ["language_short", "b"], "unknown": [], "placeholders": ["maps_one"]})  # also said for 0
                self.assertEqual((whfm_texts.text("fr", "b"), whfm_texts.text("pl", "b"), whfm_texts.text("sv", "a"), whfm_texts.text("en", "nowhere")), ("B", "B", "A {name}", "nowhere"))
                self.assertEqual(whfm_texts.every("maps"), ["{count} maps", "{count} cartes", "{count} map"])

    def test_the_box_and_the_language_are_settings(self):
        with tempfile.TemporaryDirectory(prefix="whfm-languages-") as temp:
            state = Path(temp) / "state"
            library = Library(state)
            self.assertEqual((library.config["language"], library.config["languages"]), ("en", ["en", "es", "de"]))
            settings = library.save_settings({"languages": ["fr", "de", "es"], "language": "nb", "map_names": "fr"})["settings"]
            self.assertEqual((settings["languages"], settings["language"], settings["map_names"]), (["fr", "de", "es"], "nb", "fr"))  # in the order chosen; the language need not be in it
            self.assertEqual(library.save_settings({"languages": []})["settings"]["languages"], [])
            for values in ({"language": "xx"}, {"language": ["de"]}, {"languages": ["de", "xx"]}, {"languages": ["de", "de"]}, {"languages": "de"}, {"languages": [["de"]]}):
                with self.assertRaisesRegex(LibraryError, "invalid_language"):
                    library.save_settings(values)
            self.assertEqual((library.config["language"], library.config["languages"]), ("nb", []))
            # Settings from before keep their language and get the usual box; a language whose file is gone leaves it quietly.
            file = state / "settings.json"
            stored = json.loads(file.read_text(encoding="utf-8"))
            stored.update(language="de")
            del stored["languages"]
            file.write_text(json.dumps(stored), encoding="utf-8")
            library = Library(state)
            self.assertEqual((library.config["language"], library.config["languages"], library.settings_problem), ("de", ["en", "es", "de"], None))
            file.write_text(json.dumps({**stored, "languages": ["de", "xx", "fr"]}), encoding="utf-8")
            library = Library(state)
            self.assertEqual((library.config["languages"], library.settings_problem), (["de", "fr"], None))
            self.assertEqual([language["code"] for language in library.state()["languages"]][0], "en")

    def test_the_maps_of_a_playlist_are_found_in_every_language(self):
        names = whfm_library.MAP_NAMES.names("Halo3")
        self.assertTrue({"riverworld", "Valhalla", "Walhalla"} <= set(names))
        with mock.patch.dict(whfm_texts.TEXTS, {"es": {**whfm_texts.TEXTS["es"], "map.Halo3.riverworld": "Valhalla del sur"}}):
            self.assertIn("Valhalla del sur", whfm_library.MAP_NAMES.names("Halo3"))


class RulesTest(unittest.TestCase):
    """The rules of Halo 3 game types."""
    INFECTION = {"round.limit": 9, "round.minutes": 7, "respawn.lives": 7, "respawn.seconds": 4, "powerup.custom_seconds": 5, "powerup.red_seconds": 15,
                 "powerup.blue_seconds": 90, "infection.initial_zombies": 1, "base_traits.damage_resistance": 5, "base_traits.gravity": 4}

    @staticmethod
    def rows(told, language="en", only=lambda row: True):
        rows = {said(group["name"], language): {said(row["label"], language): said(row["value"], language) for row in group["rows"] if only(row)} for group in told["groups"]}
        return {group: found for group, found in rows.items() if found}

    def test_the_fields_lie_where_measured(self):
        # Offsets from the start of the shared rules and of the mode's own, as the research found them in 432 files.
        def places(layout, group="", at=0):
            for field, width in layout:
                if isinstance(width, list):
                    yield from places(width, f"{group}{field}.", at)
                    at += 71
                else:
                    yield group + field, (at, width)
                    at += abs(width)
            yield group, at
        shared = dict(places(whfm_rules.SHARED))
        self.assertEqual(shared[""], 476)
        for field, place in {"round.minutes": (4, 8), "round.limit": (12, 4), "respawn.lives": (24, 6), "respawn.seconds": (37, 8), "social.flag_0": (145, 1), "base_traits.damage_resistance": (152, 4),
                             "base_traits.primary_weapon": (172, -8), "base_traits.speed": (196, 4), "custom_traits.speed": (425, 4), "powerup.red_seconds": (452, 7), "powerup.custom_seconds": (466, 7)}.items():
            self.assertEqual(shared[field], place, field)
        lengths, own = {1: 108, 2: 146, 3: 120, 4: 108, 5: 80, 6: 279, 7: 126, 8: 163, 9: 187, 10: 331}, {}
        for mode, (name, layout) in whfm_rules.MODES.items():
            found = dict(places(layout, name + "."))
            self.assertEqual(found.pop(name + "."), lengths.pop(mode), name)
            own.update(found)
        self.assertEqual(lengths, {})
        for field, place in {"slayer.death_points": (20, -5), "ctf.score_to_win": (7, 6), "ctf.carrier_traits.speed": (81, 4), "ctf.carrier_traits.primary_weapon": (57, -8), "oddball.ball_count": (33, 2), "king.score_to_win": (1, 10),
                             "sandbox.edit_mode": (1, 2), "juggernaut.flag_2": (2, 1), "territories.capture_time": (4, 7), "assault.score_to_win": (9, 6), "infection.initial_zombies": (5, 5),
                             "infection.points_suicide": (32, -5), "infection.zombie_traits.gravity": (95, 3), "infection.infection_role_2_traits.gravity": (237, 3)}.items():
            self.assertEqual(own[field], place, field)

    def test_an_infection_variant_tells_its_rules_whatever_its_texts_are(self):
        for name, description, author in (("INFECTION-TEST1", "", ""), ("I", "A longer description, with äöü", "sixteen-letters!"[:15]), ("X" * 31, "d" * 127, "")):
            told = whfm_rules.describe(sample_rules(10, self.INFECTION, name=name, description=description, author=author, standard=True))
            self.assertEqual([(said(row["label"], "en"), said(row["value"], "en")) for row in told["basics"]],
                             [("Rounds", "9"), ("Time Limit", "7 min"), ("Lives per Round", "7"), ("Respawn Time", "4 s"), ("Initial Zombie Count", "50%")], name)
            self.assertEqual([said(row["value"], "de") for row in told["basics"]], ["9", "7 Min.", "7", "4 s", "50 %"])
            rows = self.rows(told, "de")
            self.assertEqual([rows[group]["Dauer"] for group in ("Benutzerdefinierte Extra-Eigenschaften", "Eigenschaften roter Extras", "Eigenschaften blauer Extras")], ["5 s", "15 s", "90 s"])
            self.assertEqual({key: value for key, value in rows["Spieler-Eigenschaften"].items() if key in ("Schaden-Widerstand", "Spielergravitation")},
                             {"Schaden-Widerstand": "110 %", "Spielergravitation": "150 %"})
            self.assertEqual((sum("standard" in row for group in told["groups"] for row in group["rows"]), told["unknown"]), (10, 0))
        self.assertEqual(self.rows(told, only=lambda row: "standard" in row)["General Settings"], {"Rounds": "9", "Time Limit": "7 min"})
        self.assertEqual(next(row["standard"] for group in told["groups"] for row in group["rows"] if said(row["label"], "en") == "Rounds"), {"number": 3, "unit": None})

    def test_a_standard_game_type_of_each_mode_has_no_differences(self):
        for mode in range(1, 11):
            told = whfm_rules.describe(sample_rules(mode, standard=True))
            self.assertEqual((told["compared"], told["unknown"], [row for group in told["groups"] for row in group["rows"] if "standard" in row]), (True, 0, []), mode)
            self.assertGreater(sum(len(group["rows"]) for group in told["groups"]), 25, mode)
            self.assertTrue(all(group["rows"] for group in told["groups"]))

    def test_zero_signs_and_codes(self):
        told = whfm_rules.describe(sample_rules(2, {"slayer.kill_points": 1, "slayer.suicide_points": -1, "base_traits.damage_resistance": 12, "base_traits.secondary_weapon": -2,
                                                    "slayer.leader_traits.primary_weapon": -2, "slayer.leader_traits.secondary_weapon": -2}))
        rows = self.rows(told)
        self.assertEqual((rows["General Settings"]["Time Limit"], rows["Respawn Settings"]["Lives per Round"], rows["Respawn Settings"]["Respawn Time"]), ("No Limit", "Unlimited", "0 s"))
        self.assertEqual((rows["Slayer Settings"]["Kill Points"], rows["Slayer Settings"]["Suicide Points"], rows["Player Traits"]["Damage Resistance"]), ("1", "-1", "Invulnerable"))
        self.assertEqual((rows["Player Traits"]["Primary Weapon"], rows["Red Powerup Traits"]["Primary Weapon"]), ("Battle Rifle",) * 2)  # its code is 0; "unchanged" is -2
        self.assertNotIn("Leader Traits", rows)  # nothing in it differs from "unchanged", here and in the standard

    def test_what_is_not_proven_is_counted_and_never_shown(self):
        proven = whfm_rules.describe(sample_rules(2, standard=True))
        # A speed code nobody checked, a weapon that does not exist, a score without a meaning, a field without a name.
        odd = whfm_rules.describe(sample_rules(2, {"base_traits.speed": 15, "base_traits.primary_weapon": 99, "slayer.score_to_win": -2, "social.flag_4": 1}, standard=True))
        self.assertEqual((odd["unknown"], [row for group in odd["groups"] for row in group["rows"] if "standard" in row]), (4, []))
        self.assertEqual(set(self.rows(proven)["Slayer Settings"]) - set(self.rows(odd)["Slayer Settings"]), {"Score to Win"})
        self.assertNotIn("Player Speed", self.rows(odd)["Player Traits"])
        # -1 and 0 are both the map's own weapons for MCC, so nobody would see a difference.
        default = whfm_rules.TABLE["standards"]["2"]["values"]["map.vehicle_set"]
        self.assertIn(default, (-1, 0))
        same = whfm_rules.describe(sample_rules(2, {"map.vehicle_set": -1 - default}, standard=True))
        self.assertEqual((same["unknown"], [row for group in same["groups"] for row in group["rows"] if "standard" in row]), (0, []))
        # A trait the standard sets and this variant leaves alone is a difference with a name.
        plain = whfm_rules.describe(sample_rules(2, {"base_traits.gravity": 0}, standard=True))
        self.assertEqual(self.rows(plain, only=lambda row: "standard" in row)["Player Traits"], {"Player Gravity": "Unchanged"})

    def test_weapons_and_sets_have_mcc_s_names(self):
        rules = {"base_traits.primary_weapon": 12, "base_traits.secondary_weapon": -3, "map.weapon_set": 2, "map.vehicle_set": 9, "slayer.leader_traits.primary_weapon": 13}
        told = whfm_rules.describe(sample_rules(2, rules, standard=True))
        self.assertEqual((told["unknown"], self.rows(told, only=lambda row: "standard" in row)), (0, {
            "Player Traits": {"Primary Weapon": "Sniper Rifle", "Secondary Weapon": "Random"}, "Leader Traits": {"Primary Weapon": "Brute Shot"},
            "Weapons and Vehicles": {"Weapons on Map": "Duals", "Vehicle Set": "All Vehicles"}}))
        self.assertEqual(self.rows(told, "de")["Spieler-Eigenschaften"]["Primärwaffe"], "Scharfschützengewehr")

    def test_the_score_to_win_stands_above_in_every_mode_that_has_one(self):
        fields = {2: "slayer.score_to_win", 1: "ctf.score_to_win", 3: "oddball.score_to_win", 4: "king.score_to_win", 6: "vip.score_to_win_round", 7: "juggernaut.score_to_win_round", 9: "assault.score_to_win"}
        for mode, field in fields.items():
            told = whfm_rules.describe(sample_rules(mode, {field: 40}, standard=True))
            self.assertIn("40", [said(row["value"], "en") for row in told["basics"]], field)
            self.assertLessEqual(len(told["basics"]), 6)
        for mode in (3, 4):
            row = whfm_rules.describe(sample_rules(mode, {fields[mode]: 250}, standard=True))["basics"][2]
            self.assertEqual((said(row["label"]), said(row["label"], "de"), said(row["value"], "de")), ("Score to Win", "Punktzahl zum Sieg", "250"))

        for mode, field in ((2, "slayer.score_to_win"), (3, "oddball.score_to_win")):
            self.assertEqual(whfm_rules.describe(sample_rules(mode, {field: -1}, standard=True))["basics"][2]["value"], "mcc.G:6294AFCD")
        bonus = whfm_rules.describe(sample_rules(2, {"slayer.leader_killed_points": 1}, standard=True))
        self.assertEqual((self.rows(bonus, "de", lambda row: "standard" in row), bonus["unknown"]), ({"Showdown-Einstellungen": {"Anführer-Abschussbonus": "1"}}, 0))

    def test_the_codes_added_by_mcc_and_its_own_words(self):
        told = whfm_rules.describe(sample_rules(10, {"infection.next_zombie": 3, "base_traits.infinite_ammo": 3, "base_traits.recharge_grenades": 3, "base_traits.color": 10, "base_traits.speed": 7,
                                                     "base_traits.damage_resistance": 13, "base_traits.waypoint": 3, "respawn.flag_0": 1, "blue_traits.color": 5, "red_traits.color": 7,
                                                     "respawn_traits.waypoint": 2, "custom_traits.active_camo": 4, "respawn_traits.active_camo": 3,
                                                     "base_traits.active_camo": 2, "map.flag_0": 0}, standard=True))
        rows = self.rows(told, "de")
        expected = {"Unbegrenzte Munition": "Endlos-Magazin", "Granaten-Regeneration": "Aktiviert (MCC)", "Erzwungene Farbe": "Weiß", "Spielergeschwindigkeit": "125 %",
                    "Schaden-Widerstand": "Unverwundbar (MCC)", "Wegpunkt": "Für alle sichtbar"}
        self.assertEqual({key: rows["Spieler-Eigenschaften"].get(key) for key in expected}, expected)
        self.assertEqual((rows["Infektion-Einstellungen"]["Nächster Zombie"], rows["Respawn-Modifikatoren"]["Mit Team synchronisieren"]), ("Zufällig", "Aktiviert"))
        self.assertEqual((rows["Eigenschaften blauer Extras"]["Erzwungene Farbe"], rows["Eigenschaften roter Extras"]["Erzwungene Farbe"]), ("Orange", "Gold"))
        self.assertEqual(rows["Respawn-Eigenschaften"]["Wegpunkt"], "Für Verbündete")
        self.assertEqual(self.rows(told)["Player Traits"]["Player Speed"], "125%")
        self.assertEqual((rows["Benutzerdefinierte Extra-Eigenschaften"]["Aktive Tarnung"], rows["Respawn-Eigenschaften"]["Aktive Tarnung"], rows["Waffen und Fahrzeuge"]["Granaten auf der Karte"]),
                         ("Gut", "Schlecht", "Keine"))
        self.assertNotIn("Aktive Tarnung", rows["Spieler-Eigenschaften"])  # 2 is in no menu
        self.assertEqual(told["unknown"], 1)

    def test_the_roles_of_infection_and_vip_have_their_names(self):
        for mode, names in ((10, {"zombie": "Zombie Traits", "first_zombie": "Alpha Zombie Traits", "infection_role_2": "Safe Haven Traits", "infection_role_3": "Last Man Traits"}),
                            (6, {"vip_role_0": "VIP Team Traits", "vip_influence": "VIP Proximity Traits", "vip_role_2": "VIP Traits"})):
            for block, name in names.items():
                field = f"{whfm_rules.MODES[mode][0]}.{block}_traits.gravity"
                told = whfm_rules.describe(sample_rules(mode, {field: 5}, standard=True))
                self.assertEqual((self.rows(told, only=lambda row: "standard" in row), told["unknown"]), ({name: {"Player Gravity": "200%"}}, 0), field)

    def test_only_a_file_that_fits_exactly_is_read(self):
        good = {mode: sample_rules(mode) for mode in range(1, 11)}
        self.assertTrue(all(whfm_rules.describe(data) for data in good.values()))
        for mode, data in good.items():
            start = data.index(b"gvar")
            size = struct.unpack_from(">I", data, start + 4)[0]
            block = lambda payload: data[:start] + chunk(b"gvar", payload, 10, 1) + data[start + size:]
            payload = data[start + 12:start + size]
            self.assertEqual(whfm_rules.describe(block(payload)), whfm_rules.describe(data))
            for broken in (payload[:-1], payload[:40], b"", payload + b"\0", payload[:-1] + bytes([payload[-1] | 1]) if mode not in (8, 9, 10) else payload + b"\1"):
                self.assertIsNone(whfm_rules.describe(block(broken)), mode)
            self.assertIsNone(whfm_rules.describe(data[:-1]))
        data = good[2]
        for start, size in ((0, 48), (48, 80), (len(data) - 17, 17)):  # _blf, athr and _eof without their contents: an unknown format, so no rules either
            broken = data[:start] + data[start:start + 4] + struct.pack(">I", 12) + data[start + 8:start + 12] + data[start + size:]
            self.assertEqual((parse_variant(broken, "gametype")["metadata_status"], whfm_rules.describe(broken)), ("unknown", None))
        shared = whfm_rules.describe(sample_rules(12, {"round.minutes": 12, "respawn.seconds": 5}, more="1" * 1891))
        self.assertEqual(([said(row["value"], "en") for row in shared["basics"]], shared["compared"], shared["unknown"]), (["0", "12 min", "Unlimited", "5 s"], False, 0))
        for other in (sample_rules(12, prefix=2, more="1" * 1891), sample_rules(11), sample_rules(13), sample(), sample_film(), sample_game("HaloReach", "gametype"), reclaimer_gametype("G"), b"", b"text"):
            self.assertIsNone(whfm_rules.describe(other))

    def test_every_word_of_the_table_has_a_text(self):
        table = whfm_rules.TABLE
        words = [group["name"] for group in table["groups"]] + [field[key] for field in table["fields"].values() for key in ("label", "zero") if key in field]
        words += [code for values in table["values"].values() for code in values.get("codes", {}).values() if isinstance(code, str)]
        self.assertGreater(len(set(words)), 200)
        for language in ("en", "de"):
            self.assertEqual([word for word in words if word not in whfm_texts.TEXTS[language]], [], language)
        units = {values.get("unit") for values in table["values"].values()} | {code.get("unit") for values in table["values"].values() for code in values.get("codes", {}).values() if isinstance(code, dict)}
        self.assertEqual([unit for unit in units if unit and f"unit_{unit}" not in whfm_texts.TEXTS["en"]], [])
        every = {name for mode in (*range(1, 11), 12) for name in whfm_rules.read_rules(sample_rules(mode, more="1" * 1891 if mode == 12 else ""))[1]}
        for group in table["groups"]:
            self.assertTrue(set(group["fields"]) <= every & set(table["fields"]), group["name"])
            self.assertTrue("traits" not in group or f"{group['traits']}.speed" in every, group["name"])
        self.assertTrue(set(whfm_rules.BASICS) <= set(table["fields"]))
        self.assertTrue(all(field["values"] in table["values"] for field in table["fields"].values()))

    def test_the_service_reads_an_entry_or_a_file_and_changes_nothing(self):
        with tempfile.TemporaryDirectory(prefix="whfm-rules-") as temp:
            root = Path(temp)
            folder = root / "MCC/LocalFiles/profile/Halo3/GameType"
            folder.mkdir(parents=True)
            (root / "MCC/LocalFiles/profile/HaloReach/GameType").mkdir(parents=True)
            (folder / "a.bin").write_bytes(download(sample_rules(10, self.INFECTION), 1))
            (folder / "b.bin").write_bytes(sample_gametype("Cut"))  # read by WHFM, but without its rules
            odd = bytearray(sample_rules(2, name="Odd"))
            odd[odd.index(b"gvar") + 12] |= 1  # a bit in the eight empty bytes before the name: an unknown format, though its blocks fit
            (folder / "d.bin").write_bytes(odd)
            (root / "MCC/LocalFiles/profile/HaloReach/GameType/c.bin").write_bytes(sample_game("HaloReach", "gametype"))
            library = Library(root / "state")
            library.save_settings({"mcc_root": str(root / "MCC"), "archive_root": str(root / "Library")})
            files = {source["filename"]: source["id"] for source in library.scan()["sources"]}
            self.assertEqual(library.rules(source_id=files["a.bin"])["basics"][0]["value"], {"number": 9, "unit": None})
            self.assertEqual(next(source["metadata"]["metadata_status"] for source in library.sources.values() if source["filename"] == "d.bin"), "unknown")
            self.assertEqual([library.rules(source_id=files[name]) for name in ("b.bin", "c.bin", "d.bin")], [None] * 3)
            entry_id = library.archive_sources([files["a.bin"]])["entry_ids"][0]
            before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file() and path.suffix != ".sqlite3"}
            server = Server(("127.0.0.1", 0), library)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/api/rules"
            with urlopen(f"{url}?entry={entry_id}") as response:
                self.assertEqual(json.load(response)["rules"], library.rules(entry_id=entry_id))
            for query in ("?entry=missing", "?source=missing", ""):
                with self.assertRaises(HTTPError) as refused:
                    urlopen(url + query)
                self.assertEqual(refused.exception.code, 400)
                refused.exception.close()
            self.assertEqual({path: path.read_bytes() for path in before}, before)
            (folder / "a.bin").write_bytes(sample_rules(10))  # another variant under the same name since the last refresh
            self.assertIsNone(library.rules(source_id=files["a.bin"]))

    def test_escalation_slayer_tells_its_name_also_when_archived_before(self):
        data = sample_rules(12, name="GUN GAME", description="Get a kill with each weapon", more="1" * 1891)
        read = parse_variant(data, "gametype")
        self.assertEqual((read["mode"], read["name"], read["description"], read["metadata_status"], read["xuid"]), (12, "GUN GAME", "Get a kill with each weapon", "read", "00090123456789ab"))
        self.assertEqual(parse_variant(sample_rules(12, prefix=2), "gametype")["metadata_status"], "unknown")
        with tempfile.TemporaryDirectory(prefix="whfm-rules-") as temp:
            root = Path(temp)
            folder = root / "MCC/LocalFiles/profile/Halo3/GameType"
            folder.mkdir(parents=True)
            (folder / "gun.bin").write_bytes(data)
            library = Library(root / "state")
            library.save_settings({"mcc_root": str(root / "MCC"), "archive_root": str(root / "Library")})
            entry_id = library.archive_sources([source["id"] for source in library.scan()["sources"]])["entry_ids"][0]
            with library.db() as db:  # as 0.21.0 read it
                old = {**json.loads(library.entry(db, entry_id)["metadata"]), "name": "", "description": "", "metadata_status": "unknown", "xuid": None, "reader": 3}
                db.execute("UPDATE entries SET metadata = ? WHERE id = ?", (json.dumps(old), entry_id))
            entry = Library(root / "state").scan()["entries"][0]
            self.assertEqual((entry["id"], entry["metadata"]["name"], entry["metadata"]["metadata_status"]), (entry_id, "GUN GAME", "read"))


class ListsTest(unittest.TestCase):
    """Labels as lists: list A holds 1 to 5, list B 1, 2, 7 and 8. 9 is archived with another label, 10 is not archived."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-lists-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc, self.archive = self.root / "MCC", self.root / "Archive"
        self.folders = {profile: self.mcc / "LocalFiles" / profile / "Halo3" / "Map" for profile in ("first", "second")}
        for folder in self.folders.values():
            folder.mkdir(parents=True)
        self.temporary = self.mcc / "Temporary/UserContent/Halo3/Map"
        self.temporary.mkdir(parents=True)
        self.start()
        self.library.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.archive), "profile": "first"})
        for number in range(1, 11):
            (self.temporary / f"{number}.mvar").write_bytes(self.map(number))
        by_name = {source["filename"]: source["id"] for source in self.library.scan()["sources"]}
        self.library.archive_sources([by_name[f"{number}.mvar"] for number in range(1, 10)])
        for path in self.temporary.iterdir():
            path.unlink()
        self.ids = {int(entry["metadata"]["name"].split()[1]): entry["id"] for entry in self.library.scan()["entries"]}
        self.a, self.b, self.best = self.new_label("List A", 1, 2, 3, 4, 5), self.new_label("List B", 1, 2, 7, 8), self.new_label("best maps", 3, 9)
        TRASHED.clear()

    def start(self):
        self.library = Library(self.root / "state")
        self.library.scan()

    @staticmethod
    def map(number):
        return sample(f"Map {number:02d}", map_id=300)

    def new_label(self, name, *numbers):
        state = self.library.label_entries([self.ids[number] for number in numbers], name=name, as_list=True)
        return next(label["id"] for label in state["labels"] if label["name"] == name)

    def put(self, profile, *numbers):
        for number in numbers:
            (self.folders[profile] / f"own-{number}.mvar").write_bytes(self.map(number))

    def there(self, profile="first"):
        """The numbers of the maps in a profile, each as often as it lies there."""
        return sorted(int(parse_variant(path.read_bytes())["name"].split()[1]) for path in self.folders[profile].iterdir())

    def everything(self):
        return {path.relative_to(self.mcc).as_posix(): path.read_bytes() for path in self.mcc.rglob("*") if path.is_file()}

    def run_list(self, label, profile="first", start=None):
        plan = self.library.plan_list(label, profile, start)
        return plan, self.library.apply_list(label, profile, start, plan["token"])

    names = staticmethod(lambda items: [int(item["name"].split()[1]) for item in items])

    def test_map_versions_keep_every_entry_and_install_only_the_version_on_a_list(self):
        library = self.library
        ids = [self.ids[i] for i in range(1, 6)]
        library.save_settings({"show_ratings": True, "half_stars": True})
        for i, (entry, name, creator) in enumerate(zip(ids, ["Mint Valley 2.0", "Mint Valley v2", "Mintvalley v3", "MintValley v4", "Snow"],
                                                       ["Player A", "Player B", "Player B", "Player C", "Player D"])):
            library.edit_entry(entry, {"display_name": name, "creator": creator, "notes": f"Note {i}"})
            library.rate_entry(entry, i + 1)
            library.add_screenshot(entry, name + ".png", PNG)
        for name, entry in zip(["A", "B"], ids):
            library.move_to_folder([entry], library.create_folder("map", name)["folder_id"])
        chosen = self.new_label("Only one v2", 2)
        before = library.state()
        self.assertEqual(before["version_groups"], [])
        self.assertEqual(self.everything(), {})
        group = library.change_versions("assign", entry_ids=ids[:3], name="Mint Valley")["version_groups"][0]["id"]
        library.change_versions("assign", entry_ids=ids[3:], group_id=group)
        for entry, label, parent in zip(ids, ["v2", "v2", "v3", "v4", "Holiday"], [None, None, ids[1], ids[2], ids[2]]):
            library.change_versions("update", group_id=group, changes={entry: {"designation": ["", label], "parent_id": [None, parent]}})
        self.start()
        library = self.library
        current = library.state()
        plain = lambda state: [{key: value for key, value in entry.items() if key != "revision"} for entry in state["entries"]]
        self.assertEqual(plain(current), plain(before))  # the revision counts the place in the group, too
        self.assertEqual(current["labels"], before["labels"])
        self.assertEqual(self.everything(), {})
        members = lambda: {v["entry_id"]: (v["designation"], v["parent_id"]) for v in library.state()["version_groups"][0]["members"]}
        self.assertEqual(members(), dict(zip(ids, [("v2", None), ("v2", None), ("v3", ids[1]), ("v4", ids[2]), ("Holiday", ids[2])])))
        for parent in (ids[1], ids[3], ids[4], self.ids[9]):
            with self.assertRaisesRegex(LibraryError, "version_parent"):
                library.change_versions("update", group_id=group, changes={ids[1]: {"designation": ["v2", "Invalid"], "parent_id": [None, parent]}})
        self.assertEqual(members()[ids[1]], ("v2", None))
        self.assertTrue(self.run_list(chosen)[1]["done"])
        self.assertEqual(self.there(), [2])
        library.change_versions("remove", group_id=group, entry_id=ids[2])
        self.assertEqual([members()[e][1] for e in ids[3:]], [None, None])
        library.change_versions("update", group_id=group, changes={ids[4]: {"parent_id": [None, ids[3]]}})
        library.delete_entries([ids[3]])
        self.assertEqual(members()[ids[4]], ("Holiday", None))
        self.assertNotIn(ids[3], members())
        left = plain(library.state())
        self.assertEqual(len(left), 8)
        library.change_versions("dissolve", group_id=group)
        self.assertEqual(plain(library.state()), left)
        self.assertEqual(library.state()["version_groups"], [])

    def test_map_version_edit_checks_changed_fields_and_commits_the_whole_draft(self):
        library = self.library
        a, b, c = [self.ids[i] for i in range(1, 4)]
        group = library.change_versions("assign", entry_ids=[a, b, c], name="Original")["version_groups"][0]["id"]

        def update(changes, **values):
            return library.change_versions("update", group_id=group, changes=changes, **values)["version_groups"][0]

        def current():
            return library.state()["version_groups"][0]

        update({}, name="Renamed", previous_name="Original")
        update({a: {"designation": ["", "v2"]}, b: {"parent_id": [None, a]}})
        self.assertEqual(current()["name"], "Renamed")
        before = current()
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            update({c: {"designation": ["", "lost"]}}, name="My name", previous_name="Original")
        for conflict in ({a: {"designation": ["", "v1"]}}, {b: {"parent_id": [None, c]}}, {"missing": {"designation": ["", "x"]}}):
            with self.assertRaisesRegex(LibraryError, "version_changed"):
                update({c: {"designation": ["", "lost"]}, **conflict}, name="Changed", previous_name="Renamed")
            self.assertEqual(current(), before)
        with self.assertRaisesRegex(LibraryError, "version_parent"):
            update({a: {"parent_id": [None, c]}, c: {"parent_id": [None, b]}})
        self.assertEqual(current(), before)
        # Reversing an edge in one save is valid even when applying the first change alone would create a cycle.
        result = update({a: {"parent_id": [None, b]}, b: {"parent_id": [a, None], "designation": ["", "v2"]}})
        self.assertEqual({m["entry_id"]: (m["designation"], m["parent_id"]) for m in result["members"]},
                         {a: ("v2", b), b: ("v2", None), c: ("", None)})
        for bad in (None, [], {a: {"designation": "12"}}, {a: {"parent_id": [b]}}, {a: {"name": ["a", "b"]}}):
            with self.assertRaises(LibraryError):
                update(bad)
            self.assertEqual(current(), result)

    def test_the_order_of_a_version_group_is_kept_compared_and_reset(self):
        library = self.library
        a, b, c, d = [self.ids[i] for i in range(1, 5)]
        group = library.change_versions("assign", entry_ids=[a, b, c], name="Castle")["version_groups"][0]["id"]

        def positions(state=None):
            return {member["entry_id"]: member["position"] for member in (state or library.state())["version_groups"][0]["members"]}

        def sort(before, after, **values):
            return positions(library.change_versions("update", group_id=group, order=[before, after], **{"changes": {}, **values}))
        self.assertEqual(positions(), {a: None, b: None, c: None})  # by date
        self.assertEqual(sort(None, [c, a, b]), {c: 0, a: 1, b: 2})
        self.start()
        library = self.library
        self.assertEqual(positions(), {c: 0, a: 1, b: 2})
        # Another window sorted or added something since: nothing of the draft is stored. What joins gets the last place at once.
        library.change_versions("assign", entry_ids=[d], group_id=group)
        self.assertEqual(positions(), {c: 0, a: 1, b: 2, d: 3})
        for before, after, code in ((None, [a, b, c, d], "version_changed"), ([c, a, b], [c, a, b], "version_changed"), ([c, b, a, d], [a, b, c, d], "version_changed"),
                                    ([c, a, b, d], [a, b, c], "version_changed"), ([c, a, b, d], [a, b, c, c], "version_changed"), ([c, a, b, d], [a, b, c, "missing"], "version_changed"),
                                    ([c, a, b, d], [a, b, c, 4], "invalid_request"), ([c, a, b, d], "abcd", "invalid_request")):
            with self.assertRaisesRegex(LibraryError, code):
                sort(before, after, changes={a: {"designation": ["", "lost"]}})
        with self.assertRaisesRegex(LibraryError, "invalid_request"):
            library.change_versions("update", group_id=group, changes={}, order=[a, b, c])
        self.assertEqual(positions(), {c: 0, a: 1, b: 2, d: 3})
        self.assertEqual({member["designation"] for member in library.state()["version_groups"][0]["members"]}, {""})
        self.assertEqual(sort([c, a, b, d], [d, c, a, b], changes={d: {"designation": ["", "v1"]}}), {d: 0, c: 1, a: 2, b: 3})
        # An origin that stands behind: the order of the dialog, in which the version goes behind it, comes along.
        library.change_versions("update", group_id=group, changes={c: {"parent_id": [None, d]}})  # fits already
        self.assertEqual(positions(), {d: 0, c: 1, a: 2, b: 3})
        self.assertEqual(sort([d, c, a, b], [a, d, c, b], changes={d: {"parent_id": [None, a]}}), {a: 0, d: 1, c: 2, b: 3})
        self.assertEqual(sort([a, d, c, b], [c, a, d, b], changes={c: {"parent_id": [d, None]}}), {c: 0, a: 1, d: 2, b: 3})
        # An order made without knowing the origin that another window has set is refused.
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            sort([c, a, d, b], [c, d, a, b])
        self.assertEqual(positions(), {c: 0, a: 1, d: 2, b: 3})
        sort([c, a, d, b], [d, c, a, b], changes={d: {"parent_id": [a, None]}})
        library.change_versions("update", group_id=group, changes={a: {"parent_id": [None, d]}})  # the order fits already
        sort([d, c, a, b], [d, c, a, b], changes={a: {"parent_id": [d, None]}, d: {"parent_id": [None, None]}})
        library.change_versions("remove", group_id=group, entry_id=c)
        self.assertEqual(positions(), {d: 0, a: 2, b: 3})  # the others stay in order
        library.change_versions("assign", entry_ids=[c], group_id=group)
        library.change_versions("assign", entry_ids=[self.ids[5]], group_id=group)
        for gone in (d, a, b):  # the order by hand stays when all that were sorted are gone
            library.change_versions("remove", group_id=group, entry_id=gone)
        self.assertEqual(positions(), {c: 4, self.ids[5]: 5})
        library.change_versions("assign", entry_ids=[a, b, d], group_id=group)
        library.change_versions("remove", group_id=group, entry_id=c)
        library.change_versions("remove", group_id=group, entry_id=self.ids[5])
        self.assertEqual(sort([a, b, d], None), {d: None, a: None, b: None})
        sort(None, [b, a, d])
        library.change_versions("dissolve", group_id=group)
        with library.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM version_order").fetchone()[0], 0)

    def test_merging_keeps_every_origin_that_makes_no_loop(self):
        library = self.library
        a, b, c, d, x = [self.ids[i] for i in range(1, 6)]
        group = library.change_versions("assign", entry_ids=[a, b, c, d, x], name="Castle")["version_groups"][0]["id"]
        origin = lambda parent: {"parent_id": [None, parent]}
        library.change_versions("update", group_id=group, changes={a: origin(x), b: origin(a), c: origin(a), d: origin(b)}, order=[None, [x, a, b, c, d]])
        with library.db() as db:
            versions.merge(db, b, a)  # b was based on a, and so was c
            db.execute("DELETE FROM map_versions WHERE entry_id = ?", (a,))
        members = {member["entry_id"]: member["parent_id"] for member in library.state()["version_groups"][0]["members"]}
        self.assertEqual(members, {x: None, b: x, c: b, d: b})

    def test_a_list_goes_only_into_the_folder_the_window_showed(self):
        library = self.library
        shown, second = library.config["mcc_root"], self.root / "Second-MCC"
        shutil.copytree(shown, second)
        server = Server(("127.0.0.1", 0), library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def ask(route, **body):
            request = Request(f"http://127.0.0.1:{server.server_port}/api/{route}", json.dumps({"archive": str(library.archive), "label_id": self.b, "profile": "first",
                              "from_id": self.a, **body}).encode(), {"Content-Type": "application/json"})
            try:
                with urlopen(request, timeout=10) as response:
                    return json.load(response)
            except HTTPError as error:
                with error:
                    return json.load(error)
        token = ask("list/plan", mcc_root=shown)["token"]
        library.save_settings({"mcc_root": str(second)})  # another window
        files = {path: path.read_bytes() for path in second.rglob("*.mvar")}
        for route, body in (("list/plan", {}), ("list/apply", {"token": token}), ("list/apply", {"token": ask("list/plan", mcc_root=str(second))["token"]})):
            self.assertEqual(ask(route, mcc_root=shown, **body).get("error"), "batch_location_changed", route)
            self.assertEqual(ask(route, **body).get("error"), "batch_location_changed", route)  # without it, too
        self.assertEqual({path: path.read_bytes() for path in second.rglob("*.mvar")}, files)

    def test_a_new_origin_moves_no_order_that_the_window_did_not_show(self):
        library = self.library
        a, b, c = ids = [self.ids[i] for i in range(1, 4)]
        group = library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]["id"]
        shown = lambda: [(member["entry_id"], member["parent_id"]) for member in sorted(library.state()["version_groups"][0]["members"], key=lambda member: member["position"])]
        library.change_versions("update", group_id=group, changes={}, order=[None, [c, b, a]])  # another window; this one still shows a, b, c
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            library.change_versions("update", group_id=group, changes={b: {"parent_id": [None, a]}})
        self.assertEqual(shown(), [(c, None), (b, None), (a, None)])
        library.change_versions("update", group_id=group, changes={b: {"parent_id": [None, c], "designation": ["", "v2"]}})  # fits this order, too
        self.assertEqual(shown(), [(c, None), (b, c), (a, None)])

    def test_merging_a_double_moves_what_was_based_on_it_behind_the_new_origin(self):
        library = self.library
        a, b, c, d, x = ids = [self.ids[i] for i in range(1, 6)]
        group = library.change_versions("assign", entry_ids=ids, name="Castle")["version_groups"][0]["id"]
        library.change_versions("update", group_id=group, changes={b: {"parent_id": [None, a]}, c: {"parent_id": [None, b]}, d: {"parent_id": [None, a]}}, order=[None, ids])
        # b and d get the same new origin: they keep their order behind it, and c comes along with b.
        with library.db() as db:
            versions.merge(db, x, a)
            db.execute("DELETE FROM map_versions WHERE entry_id = ?", (a,))
        members = sorted(library.state()["version_groups"][0]["members"], key=lambda member: member["position"])
        self.assertEqual([(member["entry_id"], member["parent_id"]) for member in members], [(x, None), (b, x), (c, b), (d, x)])

    def test_merging_double_entries_keeps_their_place_in_the_order(self):
        library = self.library
        a, b, c, d = [self.ids[i] for i in range(1, 5)]
        group = library.change_versions("assign", entry_ids=[a, b, c], name="Castle")["version_groups"][0]["id"]
        library.change_versions("update", group_id=group, changes={}, order=[None, [c, a, b]])
        library.change_versions("assign", entry_ids=[d], group_id=group)
        with library.db() as db:
            versions.merge(db, d, a)  # its own place stays
            db.execute("DELETE FROM map_versions WHERE entry_id = ?", (a,))
            self.assertEqual([tuple(row) for row in db.execute("SELECT entry_id, position FROM version_order ORDER BY position")], [(c, 0), (b, 2), (d, 3)])
            other = next(iter(self.ids[i] for i in range(5, 6)))
            versions.merge(db, other, b)  # not in a group: it takes the whole membership
            self.assertEqual([tuple(row) for row in db.execute("SELECT entry_id, position FROM version_order ORDER BY position")], [(c, 0), (other, 2), (d, 3)])
            db.execute("UPDATE map_versions SET parent_id = ? WHERE entry_id = ?", (c, other))
            versions.merge(db, d, c)  # what was based on c is now based on d, so it goes behind d
            db.execute("DELETE FROM map_versions WHERE entry_id = ?", (c,))
            self.assertEqual([row["entry_id"] for row in db.execute("SELECT entry_id FROM version_order ORDER BY position")], [d, other])

    def test_map_versions_require_a_confirmed_move_and_one_game(self):
        library = self.library
        change = library.change_versions
        ids = [self.ids[i] for i in range(1, 6)]
        for chosen in ([], ids[:1], [ids[0], ids[0]], ids[0], [True, None]):
            with self.assertRaises(LibraryError):
                change("assign", entry_ids=chosen, name="New")
        group = change("assign", entry_ids=ids[:2], name="Invisible Maze")["version_groups"][0]["id"]
        change("update", group_id=group, changes={ids[1]: {"designation": ["", "Fork"], "parent_id": [None, ids[0]]}})
        groups = change("assign", entry_ids=ids[2:4], name="Other")["version_groups"]
        other = next(g["id"] for g in groups if g["id"] != group)
        change("update", group_id=other, name="Other Maze", previous_name="Other", changes={})
        with self.assertRaisesRegex(LibraryError, "version_parent"):
            change("update", group_id=group, changes={ids[0]: {"parent_id": [None, ids[2]]}})
        for previous in ({}, {ids[0]: other}, {ids[0]: True}):
            with self.assertRaisesRegex(LibraryError, "version_changed"):
                change("assign", entry_ids=[ids[4], ids[0]], group_id=other, previous=previous)
        self.assertEqual(sum(len(g["members"]) for g in library.state()["version_groups"]), 4)
        change("assign", entry_ids=[ids[0]], group_id=other, previous={ids[0]: group})
        remaining = next(g for g in library.state()["version_groups"] if g["id"] == group)
        self.assertEqual(remaining["members"], [{"entry_id": ids[1], "designation": "Fork", "parent_id": None, "position": None, "revision": remaining["members"][0]["revision"]}])
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            change("remove", group_id=group, entry_id=ids[0])
        library.delete_entries([ids[1]])
        self.assertEqual([g["name"] for g in library.state()["version_groups"]], ["Other Maze"])
        reach = self.mcc / "LocalFiles/first/HaloReach/Map"
        reach.mkdir(parents=True)
        (reach / "game.mvar").write_bytes(sample_game("HaloReach"))
        types = self.folders["first"].parent / "GameType"
        types.mkdir()
        (types / "type.bin").write_bytes(sample_gametype())
        sources = library.scan()["sources"]
        for source in sources:
            entry = library.archive_sources([source["id"]])["entry_ids"][0]
            with self.assertRaisesRegex(LibraryError, "version_maps"):
                change("assign", entry_ids=[entry, ids[4]], name="Mixed")
            with self.assertRaisesRegex(LibraryError, "version_maps"):
                change("assign", entry_ids=[entry], group_id=other)
        self.assertEqual(len(sources), 2)
        self.assertEqual(len(library.state()["version_groups"]), 1)

    def test_installing_a_list_adds_what_is_missing_and_removes_nothing(self):
        self.put("first", 1, 2, 3, 4, 5, 9, 10)
        plan, result = self.run_list(self.b)
        self.assertEqual((self.names(plan["coming"]), self.names(plan["staying"]), plan["leaving"], plan["blocked"]), ([7, 8], [1, 2], [], False))
        self.assertEqual((result["done"], result["installed"], result["removed"], result["failed"]), (True, ["Map 07", "Map 08"], [], None))
        self.assertEqual((self.there(), TRASHED), ([1, 2, 3, 4, 5, 7, 8, 9, 10], []))
        self.assertEqual(result["state"]["installed_lists"], {"first": self.b})
        plan, result = self.run_list(self.b)  # again: everything is there
        self.assertEqual((plan["coming"], result["done"], self.there()), ([], True, [1, 2, 3, 4, 5, 7, 8, 9, 10]))

    def test_action_list_switch_forgets_confirmed_removals_if_the_final_scan_fails(self):
        lib = self.library
        self.run_list(self.a)
        plan = lib.plan_list(self.b, "first", self.a)
        before = lib.state()
        gone = {s["id"] for s in before["sources"] if s["metadata"]["name"] in ("Map 03", "Map 04", "Map 05")}
        self.assertEqual(len(gone), 3)
        scan = lib.read_folders

        def fail_after_removal():
            if TRASHED:
                raise OSError("locked")
            return scan()

        with mock.patch.object(lib, "read_folders", fail_after_removal):
            result = lib.apply_list(self.b, "first", self.a, plan["token"])
        self.assertTrue(result["done"])
        self.assertEqual(set(result["moved"]), gone)
        self.assertIsNone(result["state"])
        self.assertGreater(result["number"], before["number"])
        self.assertEqual(result["service"], before["service"])
        state = lib.state()
        self.assertTrue(state["scan_failed"])
        self.assertTrue(gone.isdisjoint(lib.sources))
        self.assertFalse(any(s["id"] in gone for s in state["sources"]))
        self.assertEqual(self.there(), [1, 2, 7, 8])
        self.assertFalse(lib.scan()["scan_failed"])

    def test_switching_removes_only_what_belongs_to_the_start_list(self):
        self.run_list(self.a)
        self.run_list(self.best, "second")
        self.put("first", 9, 10)  # 9 carries a third label, 10 is not archived at all
        (self.folders["first"] / "base.mvar").write_bytes(sample_base_map())
        (self.temporary / "3.mvar").write_bytes(self.map(3))
        types = self.folders["first"].parent / "GameType"
        types.mkdir()
        (types / "type.bin").write_bytes(sample_gametype())
        self.start()  # after a restart the last list is still known, per profile
        self.assertEqual(self.library.state()["installed_lists"], {"first": self.a, "second": self.best})
        second = {path.name: path.read_bytes() for path in self.folders["second"].iterdir()}
        plan, result = self.run_list(self.b, start=self.a)
        self.assertEqual((self.names(plan["leaving"]), self.names(plan["staying"]), self.names(plan["coming"])), ([3, 4, 5], [1, 2], [7, 8]))
        self.assertEqual(plan["places"], [{"game": "Halo3", "used": 8, "after": 7, "limit": 50, "missing": 0, "others": 3}])
        self.assertEqual((result["done"], result["removed"], result["installed"]), (True, ["Map 03", "Map 04", "Map 05"], ["Map 07", "Map 08"]))
        (self.folders["first"] / "base.mvar").unlink()
        self.assertEqual(self.there(), [1, 2, 7, 8, 9, 10])
        self.assertEqual(sorted(parse_variant(target.read_bytes())["name"] for _, target in TRASHED), ["Map 03", "Map 04", "Map 05"])
        self.assertTrue((self.temporary / "3.mvar").is_file() and (types / "type.bin").is_file())
        self.assertEqual({path.name: path.read_bytes() for path in self.folders["second"].iterdir()}, second)
        self.assertEqual(result["state"]["installed_lists"], {"first": self.b, "second": self.best})
        plan, result = self.run_list(self.b, start=self.a)
        self.assertEqual((plan["leaving"], plan["coming"], result["done"], self.there()), ([], [], True, [1, 2, 7, 8, 9, 10]))
        # Another start list by hand: only its own maps are up for removal, 9 but not 7 and 8.
        self.assertEqual(self.names(self.library.plan_list(self.a, "first", self.best)["leaving"]), [9])

    def test_strict_list_preview_names_a_locked_original(self):
        lib = self.library
        path, = (lib.archive / "files" / self.ids[3]).glob("*.mvar")
        read = Path.read_bytes

        def busy(candidate):
            if candidate == path:
                raise PermissionError("locked")
            return read(candidate)

        with mock.patch.object(Path, "read_bytes", busy):
            plan, result = self.run_list(self.a)
        self.assertTrue(plan["blocked"])
        self.assertEqual(plan["problems"], [{"name": "Map 03", "reason": "file_access"}])
        self.assertFalse(result["done"])
        self.assertEqual(self.there(), [])

    def test_hotfix_list_rolls_back_on_database_error_and_counts_unrestored_copies(self):
        lib = self.library
        self.put("first", 3)
        (self.folders["first"] / "again.mvar").write_bytes(download(self.map(3), 7))
        before = self.everything()
        holds = lib.held_archive_copy
        restore = lists.put_back

        def late(*args):
            if TRASHED:
                raise sqlite3.OperationalError("locked")
            return holds(*args)

        for blocked in (False, True):
            TRASHED.clear()
            with mock.patch.object(lib, "held_archive_copy", late), mock.patch.object(
                    lists, "put_back", side_effect=PermissionError("blocked") if blocked else restore):
                _, result = self.run_list(self.b, start=self.a)
            self.assertEqual(result["failed"], {"name": "Map 03", "reason": "database"})
            self.assertEqual(result["removed"], [])
            if blocked:
                self.assertEqual(result["partly"], {"name": "Map 03", "gone": 1, "copies": 2})
                self.assertEqual(result["unconfirmed_restores"][0]["reason"], "file_access")
                self.assertEqual(self.there(), [3])
            else:
                self.assertIsNone(result["partly"])
                self.assertEqual(self.everything(), before)

    def test_two_copies_of_a_map_go_both_or_not_at_all(self):
        self.put("first", 1, 3)
        plain, again = self.folders["first"] / "own-3.mvar", self.folders["first"] / "downloaded.mvar"
        again.write_bytes(download(self.map(3), 1))
        os.utime(again, (1_700_000_000,) * 2)
        plan = self.library.plan_list(self.b, "first", self.a)
        self.assertEqual((self.names(plan["leaving"]), plan["places"][0]["after"]), ([3], 4))
        before, real = self.everything(), fake_trash

        def second_is_locked(path):
            if TRASHED:
                raise OSError(32, "in use")
            real(path)
        with mock.patch("whfm.library.move_to_trash", second_is_locked):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["removed"], result["installed"], result["failed"]), (False, [], [], {"name": "Map 03", "reason": "in_use"}))
        self.assertEqual(self.everything(), before)  # the first copy is back as it was, and nothing new is left behind
        self.assertEqual(int(again.stat().st_mtime), 1_700_000_000)
        self.assertEqual(result["state"]["installed_lists"], {})
        TRASHED.clear()
        self.assertTrue(self.run_list(self.b, start=self.a)[1]["done"])
        self.assertEqual((len(TRASHED), plain.exists(), again.exists(), self.there()), (2, False, False, [1, 2, 7, 8]))

    def test_without_enough_places_nothing_changes(self):
        self.put("first", 1, 3)
        for index in range(48):
            (self.folders["first"] / f"other-{index}.mvar").write_bytes(sample(f"Other {index}"))
        self.library.save_settings({"allow_over_limit": True})  # does not count here
        before = self.everything()
        plan, result = self.run_list(self.b, start=self.a)  # 50 there, 3 goes, 2, 7 and 8 would come
        self.assertEqual((plan["places"][0]["used"], plan["places"][0]["after"], plan["places"][0]["missing"], plan["blocked"]), (50, 52, 2, True))
        self.assertEqual((result["done"], result["changed"], self.everything(), TRASHED), (False, False, before, []))
        self.assertEqual(self.run_list(self.b)[0]["places"][0]["missing"], 3)
        (self.folders["first"] / "other-0.mvar").unlink()
        (self.folders["first"] / "other-1.mvar").unlink()
        self.assertTrue(self.run_list(self.b, start=self.a)[1]["done"])
        self.assertEqual(len(list(self.folders["first"].iterdir())), 50)

    def test_a_missing_or_damaged_archive_file_or_no_recycle_bin_changes_nothing(self):
        self.put("first", 1, 3, 4)
        original = lambda number: self.archive / next(entry for entry in self.library.state()["entries"] if entry["id"] == self.ids[number])["originals"][0]["relative_path"]
        before = self.everything()
        for number, reason in ((3, "not_held"), (7, "archive_changed")):  # one that would go, one that would come
            path, data = original(number), original(number).read_bytes()
            path.write_bytes(b"damaged")
            plan, result = self.run_list(self.b, start=self.a)
            self.assertEqual((plan["problems"], plan["blocked"], result["done"]), ([{"name": f"Map {number:02d}", "reason": reason}], True, False))
            path.unlink()
            self.assertEqual(self.library.plan_list(self.b, "first", self.a)["problems"][0]["reason"], "archive_missing" if number == 7 else "not_held")
            path.write_bytes(data)
        with mock.patch("whfm.wintrash.bin_settings", return_value={"volume": "{v}", "off": True, "capacity": 1 << 40}):
            plan, result = self.run_list(self.b, start=self.a)
            self.assertEqual((plan["problems"][0]["reason"], result["done"]), ("trash_unavailable", False))
            self.assertFalse(self.library.plan_list(self.b, "first")["blocked"])  # adding needs no recycle bin
        with mock.patch("whfm.lists.os.rename", side_effect=OSError(32, "in use")):  # another program holds the file
            self.assertEqual({problem["reason"] for problem in self.library.plan_list(self.b, "first", self.a)["problems"]}, {"in_use"})
        self.assertEqual((self.everything(), TRASHED), (before, []))

    def test_anything_changed_since_the_preview_shows_a_new_one_first(self):
        self.put("first", 1, 3)
        changes = (lambda: self.put("first", 10), lambda: self.library.label_entries([self.ids[4]], add=[self.b]), lambda: (self.folders["first"] / "own-3.mvar").write_bytes(download(self.map(3), 9)),
                   lambda: self.library.label_entries([self.ids[3]], remove=[self.a]), lambda: self.library.edit_label(self.b, "Tuesday"))
        for index, change in enumerate(changes):
            plan = self.library.plan_list(self.b, "first", self.a)
            change()
            before = self.everything()
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
            self.assertEqual((result["done"], result["changed"], self.everything()), (False, True, before), index)
            self.assertEqual(result["plan"], self.library.plan_list(self.b, "first", self.a), index)
        self.assertEqual(TRASHED, [])

    def test_a_failed_copy_comes_before_anything_is_removed(self):
        self.put("first", 1, 3)
        before, real = self.everything(), os.fsync
        plan, calls = self.library.plan_list(self.b, "first", self.a), []

        def disk_full(number):
            calls.append(1)
            if len(calls) == 2:
                raise OSError(28, "no space left")
            real(number)
        with mock.patch("whfm.lists.os.fsync", disk_full):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["failed"], result["installed"], result["removed"]), (False, {"name": "Map 07", "reason": "file_access"}, [], []))
        self.assertEqual((self.everything(), TRASHED), (before, []))

    def test_a_copy_that_cannot_be_brought_back_is_named(self):
        self.put("first", 1, 3)
        first, again = self.folders["first"] / "again.mvar", self.folders["first"] / "own-3.mvar"
        first.write_bytes(self.map(3))
        plan, real = self.library.plan_list(self.b, "first", self.a), fake_trash

        def second_is_locked(path):
            if TRASHED:
                first.mkdir()  # its place is taken, so it cannot be written back either
                raise OSError(32, "in use")
            real(path)
        with mock.patch("whfm.library.move_to_trash", second_is_locked):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["removed"], result["failed"]), (False, [], {"name": "Map 03", "reason": "in_use"}))
        self.assertEqual((result["partly"], len(TRASHED), again.is_file()), ({"name": "Map 03", "gone": 1, "copies": 2}, 1, True))
        self.assertEqual(list(self.mcc.rglob("*.whfm-part")), [])
        first.rmdir()
        result = self.run_list(self.b, start=self.a)[1]
        self.assertEqual((result["done"], result["partly"], self.there()), (True, None, [1, 2, 7, 8]))

    def test_a_profile_that_changes_while_the_new_maps_are_written_gets_a_new_preview(self):
        for index in range(48):
            (self.folders["first"] / f"other-{index}.mvar").write_bytes(sample(f"Other {index}"))
        two = self.new_label("Two", 7, 8)
        other = Library(self.root / "other")  # a second WHFM with its own library, on the same MCC folder
        other.save_settings({"mcc_root": str(self.mcc), "archive_root": str(self.root / "Other archive"), "profile": "first"})
        for number in (7, 8):
            (self.temporary / f"{number}.mvar").write_bytes(self.map(number))
        sources = [source["id"] for source in other.scan()["sources"] if source["source_kind"] == "temporary"]
        ids = other.archive_sources(sources)["entry_ids"]
        for path in self.temporary.iterdir():
            path.unlink()
        label = other.label_entries(ids, name="Two", as_list=True)["labels"][0]["id"]
        plan, real = self.library.plan_list(two, "first"), lists.lay_ready

        def other_is_faster(library, plan, root):
            ready = real(library, plan, root)
            if library is self.library:
                self.assertTrue(other.apply_list(label, "first", None, other.plan_list(label, "first")["token"])["done"])
            return ready
        with mock.patch("whfm.lists.lay_ready", other_is_faster):
            result = self.library.apply_list(two, "first", None, plan["token"])
        self.assertEqual((result["done"], result["changed"], result["plan"]["coming"], self.names(result["plan"]["staying"])), (False, True, [], [7, 8]))
        self.assertEqual((len(list(self.folders["first"].iterdir())), result["state"]["installed_lists"]), (50, {}))

    def test_a_profile_that_changes_between_removing_and_adding_stops_with_a_report(self):
        self.put("first", 1, 3, 4, 5)
        plan, real = self.library.plan_list(self.b, "first", self.a), lists.remove

        def mcc_saves(library, item, root, check_ready, protect):
            real(library, item, root, check_ready, protect)
            if item["name"] == "Map 05":
                self.put("first", 10)
        with mock.patch("whfm.lists.remove", mcc_saves):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["removed"], result["installed"], result["failed"]),
                         (False, ["Map 03", "Map 04", "Map 05"], [], {"name": "", "reason": "changed"}))
        self.assertEqual((self.there(), list(self.mcc.rglob("*.whfm-part"))), ([1, 10], []))
        self.assertTrue(self.run_list(self.b, start=self.a)[1]["done"])
        self.assertEqual(self.there(), [1, 2, 7, 8, 10])

    def test_a_database_that_fails_in_the_middle_does_not_lose_the_report(self):
        self.put("first", 1, 3, 4, 5)
        plan, real = self.library.plan_list(self.b, "first", self.a), self.library.db

        def fails_when(reached):
            def db():
                if reached():
                    raise sqlite3.OperationalError("database is locked")
                return real()
            return db
        with mock.patch.object(self.library, "db", fails_when(lambda: TRASHED)):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["removed"], result["installed"], result["failed"], result["state"]),
                         (False, ["Map 03"], [], {"name": "Map 03", "reason": "database"}, None))
        self.assertEqual((self.there(), list(self.mcc.rglob("*.whfm-part"))), ([1, 4, 5], []))
        plan = self.library.plan_list(self.b, "first", self.a)
        with mock.patch.object(self.library, "db", fails_when(lambda: len(list(self.folders["first"].glob("*.mvar"))) == 4)):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["removed"], result["installed"], result["failed"]["reason"]),
                         (False, ["Map 04", "Map 05"], ["Map 02", "Map 07", "Map 08"], "database"))
        self.assertEqual(self.there(), [1, 2, 7, 8])

    def test_a_file_that_changes_after_the_last_check_stays(self):
        self.put("first", 1, 3)
        plan, real = self.library.plan_list(self.b, "first", self.a), lists.as_planned
        changing = self.folders["first"] / "own-3.mvar"

        def change_after(*arguments):
            real(*arguments)
            changing.write_bytes(self.map(10))  # MCC saved something else under this name, which nobody archived
        with mock.patch("whfm.lists.as_planned", change_after):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["failed"], result["removed"], result["installed"]), (False, {"name": "Map 03", "reason": "file_changed"}, [], []))
        self.assertEqual((changing.read_bytes(), self.there(), TRASHED), (self.map(10), [1, 10], []))

    def test_a_stop_in_the_middle_tells_what_was_done_and_a_second_try_does_the_rest(self):
        self.put("first", 1, 3, 4, 5)
        plan, real = self.library.plan_list(self.b, "first", self.a), fake_trash

        def fourth_is_locked(path):
            if parse_variant(Path(path).read_bytes())["name"] == "Map 04":
                raise OSError(32, "in use")
            real(path)
        with mock.patch("whfm.library.move_to_trash", fourth_is_locked):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["removed"], result["installed"], result["failed"]), (["Map 03"], [], {"name": "Map 04", "reason": "in_use"}))
        self.assertEqual((self.there(), list(self.mcc.rglob("*.whfm-part"))), ([1, 4, 5], []))
        plan, publish, calls = self.library.plan_list(self.b, "first", self.a), lists.publish_new, []

        def second_name_fails(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise OSError(5, "access denied")
            return publish(*args, **kwargs)
        with mock.patch.object(lists, "publish_new", second_name_fails):
            result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertEqual((result["removed"], result["installed"], result["failed"]), (["Map 04", "Map 05"], ["Map 02"], {"name": "Map 07", "reason": "file_access"}))
        self.assertEqual((self.there(), list(self.mcc.rglob("*.whfm-part")), result["state"]["installed_lists"]), ([1, 2], [], {}))
        plan, result = self.run_list(self.b, start=self.a)
        self.assertEqual((plan["leaving"], self.names(plan["coming"]), result["done"], self.there()), ([], [7, 8], True, [1, 2, 7, 8]))

    def test_only_a_list_can_be_installed_switched_or_suggested(self):
        lib = self.library
        label = lambda name: next(item for item in lib.state()["labels"] if item["name"] == name)
        lib.label_entries([self.ids[1]], name="Tag")
        self.assertFalse(label("Tag")["as_list"])
        tag = label("Tag")["id"]
        with lib.db() as db:
            db.execute("INSERT INTO labels VALUES ('old', 'Existing', '2020')")
        self.assertTrue(label("Existing")["as_list"])
        for target, source in ((tag, None), (self.a, tag), (tag, self.b)):
            with self.assertRaisesRegex(LibraryError, "not_list"):
                lib.plan_list(target, "first", source)
        lib.edit_label(tag, "Tag", as_list=True)
        self.assertTrue(self.run_list(tag)[1]["done"])
        self.assertEqual(lib.state()["installed_lists"]["first"], tag)
        plan = lib.plan_list(self.a, "first", tag)
        before = self.everything()
        lib.edit_label(tag, "Tag", as_list=False)
        self.assertNotIn("first", lib.state()["installed_lists"])
        self.assertFalse(label("Tag")["as_list"])
        with self.assertRaisesRegex(LibraryError, "not_list"):
            lib.apply_list(self.a, "first", tag, plan["token"])
        self.assertEqual(self.everything(), before)
        with self.assertRaisesRegex(LibraryError, "invalid_request"):
            lib.edit_label(tag, "Tag", as_list=1)
        self.assertEqual(label("Tag")["count"], 1)
        lib.delete_label(tag)
        with lib.db() as db:
            self.assertFalse(db.execute("SELECT * FROM plain_labels WHERE label_id=?", (tag,)).fetchall())

    def test_labels_alone_never_touch_mcc_and_go_with_their_entries(self):
        self.put("first", 1, 3, 9)
        before = self.everything()
        state = self.library.edit_label(self.best, "  Hiding   maps ")
        self.assertEqual([(label["name"], label["count"]) for label in state["labels"]], [("Hiding maps", 2), ("List A", 5), ("List B", 4)])
        for name, code in (("", "label_name"), ("x" * 41, "label_name"), ("LIST a", "label_exists")):
            with self.assertRaisesRegex(LibraryError, code):
                self.library.edit_label(self.best, name)
        entry = lambda number: next(entry for entry in self.library.state()["entries"] if entry["id"] == self.ids[number])
        self.assertEqual(set(entry(3)["label_ids"]), {self.a, self.best})
        self.library.label_entries([self.ids[3], self.ids[9]], add=[self.b], remove=[self.best])
        self.assertEqual((set(entry(3)["label_ids"]), entry(9)["label_ids"]), ({self.a, self.b}, [self.b]))
        self.library.delete_entries([self.ids[3]])
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM entry_labels WHERE entry_id = ?", (self.ids[3],)).fetchone()[0], 0)
        self.assertEqual({label["name"]: label["count"] for label in self.library.delete_label(self.a)["labels"]}, {"Hiding maps": 0, "List B": 5})
        self.assertEqual(len(self.library.state()["entries"]), 8)
        self.assertEqual((self.everything(), TRASHED), (before, []))
        for call, code in ((lambda: self.library.plan_list(self.best, "first"), "list_empty"), (lambda: self.library.plan_list(self.b, "first", self.b), "list_same"),
                           (lambda: self.library.plan_list(self.b, "temporary"), "select_profile"), (lambda: self.library.plan_list(self.a, "first"), "label_missing")):
            with self.assertRaisesRegex(LibraryError, code):
                call()

    def test_reclaimer_only_maps_and_game_types_and_films_cannot_be_labeled(self):
        reclaimer = self.root / "Project Reclaimer"
        (reclaimer / "Maps").mkdir(parents=True)
        (reclaimer / "Maps" / "castle.json").write_bytes(reclaimer_map("Castle"))
        (reclaimer / "Game Modes").mkdir()
        (reclaimer / "Game Modes" / "type.json").write_bytes(reclaimer_gametype("Type"))
        movies = self.temporary.parent / "Movie"
        movies.mkdir()
        (movies / "asq_film.mov").write_bytes(sample_film("Film", data=b"test"))
        self.library.save_settings({"reclaimer_root": str(reclaimer)})
        self.library.archive_sources(list(self.library.sources))
        self.library.transfer.thread.join(10)
        entries = {entry["metadata"]["name"]: entry["id"] for entry in self.library.state()["entries"]}
        for name in ("Castle", "Type", "Film"):
            with self.assertRaisesRegex(LibraryError, "label_only_maps"):
                self.library.label_entries([entries["Map 01"], entries[name]], name="New")
        self.assertEqual(len(self.library.state()["labels"]), 3)  # all or nothing

    def test_mixed_label_marks_mcc_game_types_but_lists_only_manage_maps(self):
        types = self.temporary.parent / "GameType"
        types.mkdir()
        (types / "type.bin").write_bytes(sample_gametype("Type"))
        self.library.scan()
        game_type, = self.library.archive_sources(list(self.library.sources))["entry_ids"]
        state = self.library.label_entries([self.ids[1], game_type], name="OG", as_list=True)
        og = next(label for label in state["labels"] if label["name"] == "OG")
        self.assertEqual((og["count"], og["map_count"]), (2, 1))
        self.assertCountEqual([row["id"] for row in state["entries"] if og["id"] in row["label_ids"]],
                              [self.ids[1], game_type])
        plan, result = self.run_list(og["id"])
        self.assertEqual((self.names(plan["coming"]), result["installed"], self.there()), ([1], ["Map 01"], [1]))
        self.assertFalse((self.folders["first"].parent / "GameType").exists())
        state = self.library.label_entries([self.ids[1]], remove=[og["id"]])
        only_type = next(label for label in state["labels"] if label["id"] == og["id"])
        self.assertEqual((only_type["count"], only_type["map_count"]), (1, 0))
        with self.assertRaisesRegex(LibraryError, "list_empty"):
            self.library.plan_list(og["id"], "first", self.b)
        self.assertEqual(self.there(), [1])

    def test_a_list_may_hold_maps_of_several_games(self):
        reach = self.mcc / "LocalFiles/first/HaloReach/Map"
        reach.mkdir(parents=True)
        (reach / "a.mvar").write_bytes(sample_game("HaloReach", name="Map 21"))
        source = next(source["id"] for source in self.library.scan()["sources"] if source["metadata"]["game"] == "HaloReach")
        self.ids[21] = self.library.archive_sources([source])["entry_ids"][0]
        self.library.label_entries([self.ids[21]], add=[self.b])
        (reach / "a.mvar").unlink()
        for index in range(60):
            (reach / f"{index}.mvar").write_bytes(sample_game("HaloReach", name=f"Other {index}"))
        plan, result = self.run_list(self.b)
        self.assertEqual([(place["game"], place["after"], place["limit"], place["missing"]) for place in plan["places"]], [("Halo3", 4, 50, 0), ("HaloReach", 61, None, 0)])
        self.assertEqual((result["done"], self.there(), len(list(reach.iterdir()))), (True, [1, 2, 7, 8], 61))
        plan, result = self.run_list(self.a, start=self.b)
        self.assertEqual((self.names(plan["leaving"]), result["done"], len(list(reach.iterdir())), self.there()), ([7, 8, 21], True, 60, [1, 2, 3, 4, 5]))


class StartTest(unittest.TestCase):
    """python -m whfm as its own process, always with a state folder of its own; none of these gets as far as serving."""

    def start(self, settings, prepare="pass"):
        temp = tempfile.TemporaryDirectory(prefix="whfm-start-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "a file").write_bytes(b"")
        (root / "MCC").mkdir()
        (root / "state").mkdir()
        places = {"mcc_root": str(root / "MCC"), "reclaimer_root": str(root / "none")}
        places.update({key: str(root / value) for key, value in settings.items()})
        (root / "state" / "settings.json").write_text(json.dumps(places), encoding="utf-8")
        code = (f"import runpy, sys; {prepare}; sys.argv = ['whfm', '--no-browser', '--port', '0', '--state-dir', {str(root / 'state')!r}]; "
                "runpy.run_module('whfm', run_name='__main__')")
        done = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=60, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("Traceback", done.stderr)
        return root, done.stderr

    def test_a_library_folder_that_cannot_be_used_is_named_and_the_settings_stay(self):
        for folder, words in (("a file/Library", "cannot open the library folder"), ("MCC/Library", "must not lie inside")):
            root, message = self.start({"archive_root": folder})
            for part in (words, str((root / folder).resolve()), str((root / "state" / "settings.json").resolve())):
                self.assertIn(part, message, folder)
            stored = json.loads((root / "state" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual(stored["archive_root"], str(root / folder))  # never replaced by another library

    def test_an_older_python_is_named(self):
        message = self.start({}, "sys.version_info = (3, 11, 9, 'final', 0)")[1]
        self.assertIn("needs Python 3.12", message)
        self.assertIn("3.11", message)


if __name__ == "__main__":
    unittest.main()
