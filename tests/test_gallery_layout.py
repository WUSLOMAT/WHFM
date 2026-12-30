"""The optional gallery layout uses in-memory responses and a synthetic catalog."""

from http.client import IncompleteRead
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from whfm import gallery, gallery_layout
from whfm.library import LibraryError

EMPTY = {"collections": [], "featured": []}
REPO = "Example/WHFM"


class GalleryLayoutTest(unittest.TestCase):
    def setUp(self):
        self.items = [{"id": name, "kind": kind} for name, kind in (
            ("east", "map"), ("west", "map"), ("mode", "gametype"), ("movie", "film"), ("bundle", "pack"))]
        self.group = {"id": "og-maps", "name": "Halo 3 – OG", "kind": "map", "items": ["west", "east"]}
        self.layout = {"format": 1, "collections": [self.group], "featured": ["bundle", "og-maps", "east"]}

    def read(self, payload):
        data = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
        with patch.object(gallery, "asset", return_value=BytesIO(data)) as asset:
            result = gallery_layout.read_layout(REPO, self.items)
            asset.assert_called_once_with(REPO, "gallery-layout.json")
        return result

    def test_only_catalog_members_in_display_order(self):
        before = json.dumps(self.items)
        group = dict(self.group, items=["missing", "west", "east"])
        empty = dict(self.group, id="empty", items=["gone"])
        groups = [group, empty, dict(empty, id="blank", items=[])]
        for kind, name in (("gametype", "mode"), ("film", "movie"), ("pack", "bundle")):
            groups.append(dict(self.group, kind=kind, id="group-" + name, items=[name]))
        result = self.read(dict(self.layout, collections=groups,
                                featured=["missing", "bundle", "empty", "og-maps", "east", "blank"]))
        self.assertEqual(result, {"collections": [self.group, *groups[3:]], "featured": self.layout["featured"]})
        self.assertEqual(json.dumps(self.items), before)
        self.items.clear()
        self.assertEqual(self.read(self.layout), EMPTY)

    def test_no_repository_does_not_connect(self):
        with patch.object(gallery, "asset") as asset:
            for source in (None, False, "", "WHFM", " A/B", "A/B/C", "A/..", "A/.", "A/B?x", "A/" + "b" * 101):
                self.assertEqual(gallery_layout.read_layout(source, self.items), EMPTY)
            asset.assert_not_called()

    def test_invalid_or_ambiguous_layout_keeps_the_catalog(self):
        for bad in (b"", b"\xff", b'{"format":1,"format":1,"collections":[],"featured":["east"]}',
                    b"[" * 2000, [], {}, dict(self.layout, format=True), dict(self.layout, format=1.0),
                    dict(self.layout, format=2), dict(self.layout, more=[]), dict(self.layout, collections={}),
                    dict(self.layout, collections=[self.group, self.group]), dict(self.layout, featured="east"),
                    dict(self.layout, featured=["bundle", "bundle"]), dict(self.layout, featured=["ä"]),
                    dict(self.layout, featured=[{}])):
            with self.subTest(payload=str(bad)[:70]):
                self.assertEqual(self.read(bad), EMPTY)
        for changes in ({"id": "east"}, {"id": "bad/id"}, {"id": "ö"}, {"id": "x"*81}, {"id": None},
                        {"kind": "folder"}, {"name": ""}, {"name": "x"*81}, {"items": "west"}, {"items": [None]},
                        {"items": ["east", "east"]}, {"items": ["east", "mode"]}, {"url": "unknown"}):
            with self.subTest(changes=changes):
                self.assertEqual(self.read(dict(self.layout, collections=[dict(self.group, **changes)])), EMPTY)

    def test_collection_images_are_separate_and_only_match_current_collections(self):
        record = {"id": self.group["id"], "thumbnail": "0123456789abcdef" * 4}
        self.assertEqual(self.read(dict(self.layout, collections=[{**self.group, **record}])), EMPTY)
        with patch.object(gallery, "asset") as asset:
            self.assertEqual(gallery_layout.read_covers(REPO, []), {})
            asset.assert_not_called()

        def read(payload):
            data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            with patch.object(gallery, "asset", return_value=BytesIO(data)) as asset:
                result = gallery_layout.read_covers(REPO, [self.group])
                asset.assert_called_once_with(REPO, "gallery-covers.json")
            return result

        for invalid in (None, "", "a" * 63, "g" * 64, 1, [], {"url": "other.webp"}):
            self.assertEqual(read({"format": 1, "items": [dict(record, thumbnail=invalid)]}), {})
        self.assertEqual(read({"format": 1, "items": [record, record]}), {})
        self.assertEqual(read({"format": True, "items": [record]}), {})
        self.assertEqual(read({"format": 1, "items": [dict(record, url="other")]}), {})
        data = json.dumps({"format": 1, "items": [record, dict(record, id="east")]}).encode()
        self.assertEqual(read(data), {"og-maps": record["thumbnail"]})
        self.assertEqual(read(data.ljust(gallery_layout.MAX_LAYOUT + 1)), {})

    def test_bounded_read(self):
        data = json.dumps(self.layout).encode().ljust(256 * 1024)
        self.assertEqual(self.read(data)["featured"], self.layout["featured"])
        with patch.object(gallery, "asset") as asset:
            read = asset.return_value.__enter__.return_value.read
            read.return_value = data + b" "
            self.assertEqual(gallery_layout.read_layout(REPO, self.items), EMPTY)
            read.assert_called_once_with(256 * 1024 + 1)

    def test_unavailable_but_not_cancelled(self):
        for error in (OSError(), IncompleteRead(b""), LibraryError("gallery_unavailable")):
            with patch.object(gallery, "asset", side_effect=error):
                self.assertEqual(gallery_layout.read_layout(REPO, self.items), EMPTY)
        with patch.object(gallery, "asset", side_effect=LibraryError("library_changed")):
            with self.assertRaisesRegex(LibraryError, "library_changed"):
                gallery_layout.read_layout(REPO, self.items)

    def test_featured_individual_and_pack_without_collections(self):
        self.assertEqual(self.read(dict(self.layout, collections=[])),
                         {"collections": [], "featured": ["bundle", "east"]})
