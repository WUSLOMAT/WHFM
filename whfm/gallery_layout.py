"""Optional grouping and featured links for a single visit to the WHFM gallery."""

from http.client import HTTPException
import json
import re

from . import gallery, package
from .library import LibraryError

MAX_LAYOUT = 256 * 1024
REPOSITORY = re.compile(r"[A-Za-z0-9](?:-?[A-Za-z0-9])*/[A-Za-z0-9_.-]+")
KINDS = ("map", "gametype", "film", "pack")


def references(values, known):
    """Retain display order and tolerate items that left the catalog."""
    package.require(isinstance(values, list))
    seen = set()
    for identifier in values:
        package.require(gallery.ITEM_ID.fullmatch(identifier) and identifier not in seen)
        seen.add(identifier)
        if identifier in known:
            yield identifier


def parse_layout(data, items):
    package.require(len(data) <= MAX_LAYOUT)
    layout = json.loads(data.decode("utf-8"), object_pairs_hook=package.unique)
    package.fields(layout, "format", "collections", "featured")
    package.require(type(layout["format"]) is int and layout["format"] == 1)
    package.require(isinstance(layout["collections"], list))
    # The catalog has already been validated. Groups can only refer to its items.
    kinds = {item["id"]: item["kind"] for item in items}
    used = set(kinds)
    collections = []
    for group in layout["collections"]:
        package.fields(group, "id", "name", "kind", "items")
        identifier, kind = group["id"], group["kind"]
        package.require(gallery.ITEM_ID.fullmatch(identifier) and identifier not in used)
        used.add(identifier)
        package.text(group["name"])
        package.require(kind in KINDS)
        members = list(references(group["items"], kinds))
        package.require(all(kinds[key] == kind for key in members))
        if members:
            collections.append({**group, "items": members})
    visible = kinds.keys() | {group["id"] for group in collections}
    return {"collections": collections, "featured": list(references(layout["featured"], visible))}


def read_optional(repository, filename, parse, empty):
    """Network or format errors in one optional file do not hide the rest of the gallery."""
    if not isinstance(repository, str) or not REPOSITORY.fullmatch(repository):
        return empty
    owner, name = repository.split("/")
    if len(owner) > 39 or len(name) > 100 or name in (".", ".."):
        return empty
    try:
        with gallery.asset(repository, filename) as response:
            data = response.read(MAX_LAYOUT + 1)
    except LibraryError as error:
        if error.code not in ("gallery_unavailable", "gallery_unconfigured"):
            raise  # Keep the active visit's cancellation or library switch.
        return empty
    except (OSError, HTTPException, ValueError):
        return empty
    try:
        return parse(data)
    except (ValueError, KeyError, TypeError, RecursionError):
        return empty


def read_layout(repository, items):
    return read_optional(repository, "gallery-layout.json", lambda data: parse_layout(data, items),
                         {"collections": [], "featured": []})


def read_covers(repository, collections):
    """Only existing collections can name a cover. The original layout stays compatible with older clients."""
    known = {group["id"] for group in collections}
    if not known:
        return {}

    def parse(data):
        package.require(len(data) <= MAX_LAYOUT)
        document = json.loads(data.decode("utf-8"), object_pairs_hook=package.unique)
        package.fields(document, "format", "items")
        package.require(type(document["format"]) is int and document["format"] == 1 and isinstance(document["items"], list))
        seen, images = set(), {}
        for record in document["items"]:
            package.fields(record, "id", "thumbnail")
            identifier, digest = record["id"], record["thumbnail"]
            package.require(gallery.ITEM_ID.fullmatch(identifier) and identifier not in seen and gallery.DIGEST.fullmatch(digest))
            seen.add(identifier)
            if identifier in known:
                images[identifier] = digest
        return images

    return read_optional(repository, "gallery-covers.json", parse, {})
