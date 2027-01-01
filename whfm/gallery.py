"""Public WHFM gallery. Only the configured GitHub release supplies catalog and assets."""

from base64 import b64encode
from collections import OrderedDict
from contextlib import contextmanager, suppress
import hashlib
from http.client import HTTPException
from io import BytesIO
import json
import re
import tempfile
import threading
from time import monotonic
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

from . import package, sharing, updates
from .games import GAMES
from .library import LibraryError, MAP_NAMES

# Chosen at publication, independently of the program's latest release.
GALLERY_REPOSITORY = "WUSLOMAT/WHFM"
MAX_CATALOG = 2 * 1024 * 1024
MAX_LABELS = 64 * 1024
MAX_THUMBNAIL = 256 * 1024
CACHED_THUMBNAILS = 64  # At most 16 MiB of verified WebP bytes per library.
MAX_DETAIL = 8 * 1024 * 1024
ZIP_CACHE = 32 * 1024 * 1024
CATALOG_SECONDS = 5 * 60
MAX_ASSET = 2 * 1024 ** 3 - 1
ITEM_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")
DIGEST = re.compile(r"[a-f0-9]{64}")


class ReleaseRedirects(HTTPRedirectHandler):
    def https_request(self, req):
        updates.request_allowed.get()()
        return req

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        updates.request_allowed.get()()
        target = urlsplit(newurl)
        if target.scheme != "https" or target.netloc not in {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}:
            raise LibraryError("gallery_unavailable")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@contextmanager
def asset(repository, filename):
    if not repository:
        raise LibraryError("gallery_unconfigured")
    url = f"https://github.com/{repository}/releases/download/whfm-gallery/{filename}"
    request = Request(url, headers={"User-Agent": "WHFM"})
    try:
        opener = build_opener(ReleaseRedirects)
        updates.request_allowed.get()()
        with opener.open(request, timeout=15) as response:
            yield response
    except (OSError, HTTPException) as error:
        raise LibraryError("gallery_unavailable") from error


def parse_catalog(data):
    try:
        if len(data) > MAX_CATALOG:
            raise ValueError
        catalog = json.loads(data, object_pairs_hook=package.unique)
        package.fields(catalog, "format", "items")
        package.require(type(catalog["format"]) is int and catalog["format"] == 1)
        items = catalog["items"]
        package.require(isinstance(items, list) and len(items) <= 1000)
        seen = set()
        for item in items:
            package.fields(item, "id", "name", "version", "kind", "games", "description", "size", "sha256", "thumbnail")
            identifier = item["id"]
            package.require(ITEM_ID.fullmatch(identifier) and identifier not in seen)
            seen.add(identifier)
            package.text(item["name"])
            package.text(item["description"], 600, empty=True)
            package.require(type(item["version"]) is int and 0 < item["version"] <= 2 ** 31 - 1)
            package.require(type(item["size"]) is int and 0 < item["size"] <= MAX_ASSET)
            package.require(DIGEST.fullmatch(item["sha256"]))
            package.require(item["thumbnail"] is None or DIGEST.fullmatch(item["thumbnail"]))
            games, kind = item["games"], item["kind"]
            package.require(isinstance(games, list) and games and len(set(games)) == len(games))
            package.require(all(game in GAMES for game in games))
            if kind != "pack":
                package.require(len(games) == 1 and kind in GAMES[games[0]])
        return items
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise LibraryError("gallery_invalid") from error


def fetch_catalog(repository):
    with asset(repository, "catalog.json") as response:
        return parse_catalog(response.read(MAX_CATALOG + 1))


def read_labels(repository, items):
    """Optional labels are separate from the catalog and tied to one published game type ZIP."""
    games = {item["id"]: item["sha256"] for item in items if item["kind"] == "gametype"}
    if not games:
        return {}
    try:
        with asset(repository, "gallery-labels.json") as response:
            data = response.read(MAX_LABELS + 1)
    except LibraryError as error:
        if error.code not in ("gallery_unavailable", "gallery_unconfigured"):
            raise
        return {}
    except (OSError, HTTPException):
        return {}
    try:
        package.require(len(data) <= MAX_LABELS)
        labels = json.loads(data.decode("utf-8"), object_pairs_hook=package.unique)
        package.fields(labels, "format", "items")
        package.require(type(labels["format"]) is int and labels["format"] == 1 and isinstance(labels["items"], list))
        seen, result = set(), {}
        for record in labels["items"]:
            package.fields(record, "id", "sha256", "label", "as_list")
            key, name = record["id"], record["label"]
            package.require(ITEM_ID.fullmatch(key) and key not in seen and DIGEST.fullmatch(record["sha256"]))
            seen.add(key)
            package.text(name, 40)
            package.require(" ".join(name.split()) == name and type(record["as_list"]) is bool)
            if games.get(key) == record["sha256"]:
                result[key] = {"name": name, "as_list": record["as_list"]}
        return result
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}


class Gallery:
    """An explicit gallery visit authorizes loading the pictures for that catalog."""

    def __init__(self, repository, *, on_open=False):
        self.repository = repository
        self.lock = threading.Lock()
        self.automatic_lock = threading.Lock()
        self.on_open = on_open
        self.cached = None
        self.thumbnails = OrderedDict()
        self.session = None
        self.zips = OrderedDict()
        self.zip_locks = {}
        self.items = {}
        self.labels = {}
        self.collection_images = {}
        self.visits = 0
        self.latest_visit = 0
        self.generation = 0

    def _clear(self):
        self.generation += 1
        self.session = None
        self.zips.clear()
        self.zip_locks.clear()
        self.items = {}
        self.labels = {}
        self.collection_images = {}
        self.cached = None
        self.thumbnails.clear()

    def reset(self):
        with self.lock:
            self._clear()

    def configure(self, on_open):
        with self.lock:
            if self.on_open and not on_open:
                self._clear()
            self.on_open = on_open

    @contextmanager
    def active_request(self, generation):
        def check():
            if self.generation != generation:
                raise LibraryError("library_changed")

        context = updates.request_allowed.set(check)
        try:
            check()
            yield check
            check()
        finally:
            updates.request_allowed.reset(context)

    def visit(self, generation=None, *, automatic=False, pack_updates=None):
        if generation is None:
            generation = self.generation
        if not automatic:
            return self._load(generation, pack_updates)
        # Multiple tabs opening the menu at once can reuse the first successful result.
        # Neither an explicit refresh nor a revocation waits for this network request.
        with self.automatic_lock:
            with self.lock:
                if generation != self.generation:
                    raise LibraryError("library_changed")
                if not self.on_open:
                    raise LibraryError("invalid_request")
                if self.cached is not None and monotonic() < self.valid_until:
                    status = pack_updates.snapshot() if pack_updates else None
                    if not status or not status["preference"] or status["release"] == self.cached["items"]:
                        return self.cached
            return self._load(generation, pack_updates)

    def _load(self, generation, pack_updates):
        from .gallery_layout import read_covers, read_layout

        with self.lock:
            if generation != self.generation:
                raise LibraryError("library_changed")
            self.visits += 1
            visit = self.visits
            self.cached = None  # A failed refresh must not make the old result look fresh.
            ticket = pack_updates.begin_manual_check() if pack_updates else None
        with self.active_request(generation) as check:
            items = fetch_catalog(self.repository)
            check()
            layout = read_layout(self.repository, items)
            check()
            images = read_covers(self.repository, layout["collections"])
            check()
            labels = read_labels(self.repository, items)
        by_id = {item["id"]: item for item in items}
        collections = [{**group, "thumbnail": images[group["id"]]} if group["id"] in images else group
                       for group in layout["collections"]]
        with self.lock:
            if generation != self.generation:
                raise LibraryError("library_changed")
            if visit < self.latest_visit:
                if self.cached is None or self.items != by_id:
                    raise LibraryError("gallery_changed")
                return self.cached
            if ticket is not None and not pack_updates.finish_check(ticket, items):
                raise LibraryError("gallery_changed")
            self.latest_visit = visit
            if self.session is None or self.items != by_id or self.labels != labels or self.collection_images != images:
                self.session = uuid.uuid4().hex
                self.zips.clear()
                self.zip_locks.clear()
                self.items = by_id
                self.labels = labels
                self.collection_images = images
            self.cached = {"session": self.session, "items": items, "collections": collections, "featured": layout["featured"]}
            self.valid_until = monotonic() + CATALOG_SECONDS
            return self.cached

    def item(self, identifier, digest, session, updates):
        with self.lock:
            if session is not None:
                if not session or session != self.session:
                    raise LibraryError("gallery_changed")
                item = self.items.get(identifier)
                if item and identifier in self.labels:
                    item = {**item, "gallery_label": self.labels[identifier]}
            else:
                item = next((entry for entry in updates or () if entry["id"] == identifier), None)
        if not item or item["sha256"] != digest:
            raise LibraryError("gallery_changed")
        return item

    def thumbnail(self, identifier, digest, session):
        generation = self.generation
        with self.lock:
            if not session or session != self.session:
                raise LibraryError("gallery_changed")
            # A collection names only a WebP. Never include it in the downloadable catalog.
            if identifier in self.collection_images:
                key = self.collection_images[identifier]
                if digest != key:
                    raise LibraryError("gallery_changed")
            else:
                item = self.items.get(identifier)
                if not item or item["sha256"] != digest:
                    raise LibraryError("gallery_changed")
                key = item["thumbnail"]
                if not key:
                    raise LibraryError("image_missing")
            if key in self.thumbnails:
                self.thumbnails.move_to_end(key)
                return self.thumbnails[key]
        with self.active_request(generation), asset(self.repository, identifier + ".webp") as response:
            data = response.read(MAX_THUMBNAIL + 1)
        if len(data) > MAX_THUMBNAIL or hashlib.sha256(data).hexdigest() != key:
            raise LibraryError("gallery_changed")
        try:
            package.picture(data)
        except (OSError, ValueError) as error:
            raise LibraryError("image_missing") from error
        with self.lock:
            if session != self.session:
                raise LibraryError("gallery_changed")
            self.thumbnails[key] = data
            if len(self.thumbnails) > CACHED_THUMBNAILS:
                self.thumbnails.popitem(last=False)
        return data

    def detail(self, identifier, digest, session):
        if not session:
            raise LibraryError("gallery_changed")
        item = self.item(identifier, digest, session, None)
        if not small_variant(item):
            raise LibraryError("invalid_request")

        def check():
            if self.session != session:
                raise LibraryError("gallery_changed")

        with self.download(item, check, memory=True) as stream:
            manifest, files, _, archive = package.unpack(stream, lambda *_: None, check, single_variant=True)
            with archive:
                check_contents(item, manifest)
                entry, = manifest["entries"]
                meta = entry["metadata"]
                fields = ("digest", "kind", "game", "name", "description", "author_field", "xuid",
                          "map_id", "mode", "mode_text", "size", "variant_date")
                metadata = {key: meta[key] for key in fields if key in meta}
                metadata["map"] = MAP_NAMES.resolve(meta)
                pictures = [b64encode(files[name].read()).decode("ascii") for name in entry["pictures"]]
                # The import reader has verified both sizes and the mapping. Keep the
                # small images for the strip, and the same indices for the lightbox.
                large = manifest.get("large", {})
                full = {i: b64encode(files[large[name]].read()).decode("ascii")
                        for i, name in enumerate(entry["pictures"]) if name in large}
        check()
        return {"metadata": metadata, "pictures": pictures, "large": full}

    def download(self, item, check, *, memory=False):
        # Only small variants from the current gallery visit are shared. Concurrent opens
        # wait for this one ZIP, never for a different file or for a library lock.
        check()
        if not small_variant(item):
            return self._download(item, check)
        key = item["id"]
        with self.lock:
            session = self.session
            current = self.items.get(key)
            cacheable = (session and current and small_variant(current)
                         and current["sha256"] == item["sha256"] and current["size"] == item["size"])
            if cacheable:
                gate = self.zip_locks.setdefault(key, threading.Lock())
        if not cacheable:
            return self._download(item, check, memory=memory)
        with gate:
            check()
            with self.lock:
                if session != self.session:
                    raise LibraryError("gallery_changed")
                if key in self.zips:
                    return BytesIO(self.zips[key])
            stream = self._download(item, check, memory=memory)
            try:
                if memory:
                    data = stream.getvalue()
                else:
                    data = stream.read()
                    stream.seek(0)
                    if len(data) != item["size"] or hashlib.sha256(data).hexdigest() != item["sha256"]:
                        raise LibraryError("gallery_changed")
                check()
                with self.lock:
                    if session != self.session:
                        raise LibraryError("gallery_changed")
                    self.zips[key] = data
                    while sum(map(len, self.zips.values())) > ZIP_CACHE:
                        self.zips.popitem(last=False)
                return stream
            except BaseException:
                stream.close()
                raise

    def _download(self, item, check, *, memory=False):
        length = item["size"]
        if memory:
            stream = BytesIO()
        else:
            sharing.check_space(tempfile.gettempdir(), length)
            check()
            with sharing.storage_errors():
                stream = tempfile.TemporaryFile(prefix="whfm-gallery-")
        context = updates.request_allowed.set(check)
        try:
            checksum = hashlib.sha256()
            check()
            with asset(self.repository, item["id"] + ".zip") as response:
                remaining = length
                while remaining:
                    check()
                    block = response.read(min(remaining, sharing.CHUNK))
                    if not block:
                        raise LibraryError("gallery_changed")
                    with sharing.storage_errors():
                        stream.write(block)
                    checksum.update(block)
                    remaining -= len(block)
                if response.read(1) or checksum.hexdigest() != item["sha256"]:
                    raise LibraryError("gallery_changed")
            check()
            with sharing.storage_errors():
                stream.seek(0)
            return stream  # The import preview owns this file until application, discard or expiry.
        except BaseException:
            with suppress(OSError):
                stream.close()
            raise
        finally:
            updates.request_allowed.reset(context)


def small_variant(item):
    return item["kind"] in ("map", "gametype") and item["size"] <= MAX_DETAIL


def check_contents(item, manifest):
    entries = manifest["entries"]
    if set(item["games"]) != {entry["game"] for entry in entries}:
        raise LibraryError("gallery_changed")
    pack = manifest.get("pack")
    if item["kind"] == "pack":
        if not pack or (pack["id"], pack["version"], pack["name"]) != (item["id"], item["version"], item["name"]):
            raise LibraryError("gallery_changed")
    elif pack or len(entries) != 1 or entries[0]["kind"] != item["kind"]:
        raise LibraryError("gallery_changed")
