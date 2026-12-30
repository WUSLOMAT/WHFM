"""Public WHFM gallery. Only the configured GitHub release supplies catalog and assets."""

from contextlib import contextmanager, suppress
import hashlib
from http.client import HTTPException
import json
import re
import tempfile
import threading
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

from . import package, sharing, updates
from .games import GAMES
from .library import LibraryError

# Chosen at publication, independently of the program's latest release.
GALLERY_REPOSITORY = "WUSLOMAT/WHFM"
MAX_CATALOG = 2 * 1024 * 1024
MAX_THUMBNAIL = 256 * 1024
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


class Gallery:
    """An explicit gallery visit authorizes loading the pictures for that catalog."""

    def __init__(self, repository):
        self.repository = repository
        self.lock = threading.Lock()
        self.session = None
        self.items = {}
        self.visits = 0
        self.latest_visit = 0
        self.generation = 0

    def reset(self):
        with self.lock:
            self.generation += 1
            self.session = None
            self.items = {}

    @contextmanager
    def active_request(self, generation):
        def check():
            if self.generation != generation:
                raise LibraryError("library_changed")

        context = updates.request_allowed.set(check)
        try:
            check()
            yield
            check()
        finally:
            updates.request_allowed.reset(context)

    def visit(self, generation=None, *, pack_updates=None):
        with self.lock:
            if generation is None:
                generation = self.generation
            self.visits += 1
            visit = self.visits
            ticket = pack_updates.begin_manual_check() if pack_updates else None
        with self.active_request(generation):
            items = fetch_catalog(self.repository)
        by_id = {item["id"]: item for item in items}
        with self.lock:
            if generation != self.generation:
                raise LibraryError("library_changed")
            if visit < self.latest_visit and self.items != by_id:
                raise LibraryError("gallery_changed")
            if ticket is not None and not pack_updates.finish_check(ticket, items):
                raise LibraryError("gallery_changed")
            self.latest_visit = max(self.latest_visit, visit)
            if self.session is None or self.items != by_id:
                self.session = uuid.uuid4().hex
                self.items = by_id
            return {"session": self.session, "items": items}

    def item(self, identifier, digest, session, updates):
        with self.lock:
            if session is not None:
                if not session or session != self.session:
                    raise LibraryError("gallery_changed")
                item = self.items.get(identifier)
            else:
                item = next((entry for entry in updates or () if entry["id"] == identifier), None)
        if not item or item["sha256"] != digest:
            raise LibraryError("gallery_changed")
        return item

    def thumbnail(self, identifier, digest, session):
        generation = self.generation
        item = self.item(identifier, digest, session, None)
        if not item["thumbnail"]:
            raise LibraryError("image_missing")
        with self.active_request(generation), asset(self.repository, identifier + ".webp") as response:
            data = response.read(MAX_THUMBNAIL + 1)
        self.item(identifier, digest, session, None)
        if len(data) > MAX_THUMBNAIL or hashlib.sha256(data).hexdigest() != item["thumbnail"]:
            raise LibraryError("gallery_changed")
        try:
            package.picture(data)
        except (OSError, ValueError) as error:
            raise LibraryError("image_missing") from error
        return data

    def download(self, item, check):
        length = item["size"]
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
