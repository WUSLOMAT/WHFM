"""Gallery menu requests, cached catalogs and image reuse against local responses only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_workflow as fixtures
from whfm import gallery, sharing, updates
from whfm.library import Library, LibraryError
from whfm.server import Server


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class GalleryOpenTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-menu-")))
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        self.calls = []
        self.covers = None
        self.picture = sharing.thumbnail(fixtures.PNG)
        self.item = {"id": "test", "kind": "map", "name": "Test", "description": "", "games": ["Halo3"],
                     "version": 1, "size": 20, "sha256": "a" * 64, "thumbnail": hashlib.sha256(self.picture).hexdigest()}
        self.layout = {"format": 1, "collections": [{"id": "group", "kind": "map", "name": "Set", "items": ["test"]}],
                       "featured": ["group"]}
        self.clock = self.enterContext(patch.object(gallery, "monotonic", return_value=100))
        self.enterContext(patch.object(gallery, "GALLERY_REPOSITORY", "Test/WHFM"))
        self.enterContext(patch.object(gallery, "asset", self.asset))
        self.server = Server(("127.0.0.1", 0), self.library)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/"

    @contextmanager
    def asset(self, repository, filename):
        self.assertEqual(repository, "Test/WHFM")
        self.calls.append(filename)
        if filename == "catalog.json":
            data = json.dumps({"format": 1, "items": [self.item]}).encode()
        elif filename == "gallery-layout.json":
            data = json.dumps(self.layout).encode()
        elif filename == "gallery-covers.json":
            if self.covers is None:
                raise LibraryError("gallery_unavailable")
            data = json.dumps(self.covers).encode()
        else:
            self.assertIn(filename, ("test.webp", "group.webp"))
            data = self.picture
        with BytesIO(data) as stream:
            yield stream

    def request(self, route, **values):
        req = Request(self.url + route)
        if values:
            req.add_header("Content-Type", "application/json")
            req.data = json.dumps({"archive": str(self.library.archive), **values}).encode()
        with urlopen(req, timeout=5) as response:
            return response.read() if route.startswith("gallery/image/") else json.load(response)

    def visit(self):
        return self.request("gallery/list", automatic=True)

    def image(self, visit):
        return self.request(f"gallery/image/test?session={visit['session']}&revision={self.item['sha256']}")

    def rejected(self, action, error):
        with self.assertRaises(HTTPError) as caught:
            action()
        self.assertEqual(json.load(caught.exception)["error"], error)

    def test_only_a_confirmed_boolean_allows_an_automatic_visit(self):
        self.assertIs(self.request("gallery/status")["gallery_on_open"], False)
        self.rejected(self.visit, "invalid_request")
        for value in (1, "true", None):
            self.rejected(lambda: self.request("settings", gallery_on_open=value), "invalid_extra")
        with patch.object(self.library, "save_settings", side_effect=OSError()):
            self.rejected(lambda: self.request("settings", gallery_on_open=True), "file_access")
        self.rejected(self.visit, "invalid_request")
        self.request("gallery/list", connect=True)
        self.rejected(self.visit, "invalid_request")
        saved = self.request("settings", gallery_on_open=True)
        self.assertIs(saved["settings"]["gallery_on_open"], True)
        self.assertIs(self.request("gallery/status")["gallery_on_open"], True)
        reopened = Library(self.root / "state")
        self.addCleanup(reopened.close)
        self.assertIs(reopened.config["gallery_on_open"], True)
        self.rejected(lambda: self.request("gallery/list", automatic=True, connect=True), "invalid_request")
        self.rejected(lambda: self.request("gallery/list", automatic=1), "invalid_request")
        self.server.service_actions()
        self.visit()
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json"])
        self.assertIsNone(self.library.config["check_updates"])
        self.assertIs(self.library.config["check_pack_updates"], False)

    def test_expiry_manual_refresh_failure_and_layout_share_one_cache(self):
        self.request("settings", gallery_on_open=True)
        self.assertEqual(self.calls, [])
        first = self.visit()
        self.assertEqual(first["collections"], self.layout["collections"])
        self.assertEqual(first["featured"], ["group"])
        self.layout["featured"] = ["test"]
        self.clock.return_value += 299
        self.assertEqual(self.visit(), first)
        self.clock.return_value += 1
        self.assertEqual(self.visit()["featured"], ["test"])
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json"] * 2)
        self.item["version"] = 2
        second = self.request("gallery/list", connect=True)
        self.assertEqual(second["items"], [self.item])
        self.assertEqual(self.visit(), second)
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json"] * 3)
        with patch.object(gallery, "fetch_catalog", side_effect=LibraryError("gallery_unavailable")):
            self.rejected(lambda: self.request("gallery/list", connect=True), "gallery_unavailable")
            self.rejected(self.visit, "gallery_unavailable")
        self.item["version"] = 3
        self.assertEqual(self.visit()["items"], [self.item])
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json"] * 4)

    def test_thumbnail_cache_checks_session_and_is_cleared_on_switch_or_disable(self):
        self.request("settings", gallery_on_open=True)
        first = self.visit()
        self.assertEqual(self.image(first), self.picture)
        self.item["version"] += 1
        later = self.request("gallery/list", connect=True)
        self.rejected(lambda: self.image(first), "gallery_changed")
        self.assertEqual(self.image(later), self.picture)
        self.assertEqual(self.calls.count("test.webp"), 1)
        self.request("settings", archive_root=str(self.root / "other"))
        self.rejected(lambda: self.image(later), "gallery_changed")
        current = self.visit()
        self.assertEqual(self.image(current), self.picture)
        self.assertEqual(self.calls.count("test.webp"), 2)
        self.request("settings", gallery_on_open=False)
        self.rejected(self.visit, "invalid_request")
        self.rejected(lambda: self.image(current), "gallery_changed")
        self.assertEqual(self.calls.count("test.webp"), 2)
        self.assertEqual(self.calls.count("catalog.json"), 3)
        self.assertFalse(self.server.gallery.thumbnails)

    def test_collection_thumbnail_uses_the_current_layout_and_cannot_be_previewed_as_a_zip(self):
        group = self.layout["collections"][0]
        digest = self.item["thumbnail"]
        record = {"id": "group", "thumbnail": digest}
        self.covers = {"format": 1, "items": [record]}
        first = self.request("gallery/list", connect=True)
        self.assertEqual(first["collections"], [dict(group, thumbnail=digest)])
        self.assertNotIn("thumbnail", group)
        self.assertEqual(first["items"], [self.item])
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json"])

        def image(visit, revision):
            return self.request(f"gallery/image/group?session={visit['session']}&revision={revision}")

        self.rejected(lambda: image(first, self.item["sha256"]), "gallery_changed")
        self.rejected(lambda: self.request("gallery/preview", session="test", gallery_session=first["session"],
                                           id="group", sha256=digest), "gallery_changed")
        self.assertEqual(image(first, digest), self.picture)
        self.assertEqual(self.image(first), self.picture)
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json", "group.webp"])
        self.picture = sharing.thumbnail(fixtures.picture((32, 16)))
        new_digest = record["thumbnail"] = hashlib.sha256(self.picture).hexdigest()
        second = self.request("gallery/list", connect=True)
        self.assertNotEqual(first["session"], second["session"])
        self.rejected(lambda: image(first, digest), "gallery_changed")
        self.rejected(lambda: image(second, digest), "gallery_changed")
        self.assertEqual(image(second, new_digest), self.picture)
        self.covers = None
        third = self.request("gallery/list", connect=True)
        self.assertEqual(third["collections"], [group])
        self.assertEqual(third["featured"], ["group"])
        self.rejected(lambda: image(second, new_digest), "gallery_changed")
        self.rejected(lambda: image(third, new_digest), "gallery_changed")
        self.assertEqual(self.calls.count("group.webp"), 2)

    def test_invalid_covers_preserve_layout_and_empty_collections_skip_the_request(self):
        self.covers = {"format": 1, "items": [{"id": "group", "thumbnail": "invalid"}]}
        visit = self.request("gallery/list", connect=True)
        self.assertEqual(visit["collections"], self.layout["collections"])
        self.assertEqual(visit["featured"], ["group"])
        self.layout["collections"] = []
        self.layout["featured"] = ["test"]
        self.assertEqual(self.request("gallery/list", connect=True)["featured"], ["test"])
        self.assertEqual(self.calls.count("gallery-covers.json"), 1)

    def test_collection_images_require_verified_bounded_webp_bytes(self):
        for data, error in ((b"invalid", "image_missing"), (b"x" * (gallery.MAX_THUMBNAIL + 1), "gallery_changed")):
            self.picture = data
            digest = hashlib.sha256(data).hexdigest()
            self.covers = {"format": 1, "items": [{"id": "group", "thumbnail": digest}]}
            visit = self.request("gallery/list", connect=True)
            path = f"gallery/image/group?session={visit['session']}&revision={digest}"
            self.rejected(lambda: self.request(path), error)
            self.assertNotIn(digest, self.server.gallery.thumbnails)

    def test_only_verified_thumbnails_are_cached_and_old_images_are_evicted(self):
        first = self.picture
        second = sharing.thumbnail(fixtures.picture((32, 16)))
        with patch.object(gallery, "CACHED_THUMBNAILS", 1):
            visit = self.request("gallery/list", connect=True)
            self.assertEqual(self.image(visit), first)
            self.item["thumbnail"] = hashlib.sha256(second).hexdigest()
            visit = self.request("gallery/list", connect=True)
            self.rejected(lambda: self.image(visit), "gallery_changed")
            self.picture = second
            self.assertEqual(self.image(visit), second)
            self.assertEqual(self.image(visit), second)
            self.picture = first
            self.item["thumbnail"] = hashlib.sha256(first).hexdigest()
            self.assertEqual(self.image(self.request("gallery/list", connect=True)), first)
        self.assertEqual(self.calls.count("test.webp"), 4)

    def test_new_pack_check_cannot_be_rolled_back_by_a_cache_hit(self):
        self.request("settings", gallery_on_open=True)
        self.visit()
        self.item["version"] += 1
        self.request("settings", check_pack_updates=True, service=self.library.service,
                     check_pack_updates_epoch=self.request("gallery/status")["epoch"])
        deadline = time.monotonic() + 4
        while self.server.pack_updates.running:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertEqual(self.request("gallery/status")["items"], [self.item])
        self.assertEqual(self.calls, ["catalog.json", "gallery-layout.json", "gallery-covers.json", "catalog.json"])
        fresh = self.visit()
        self.assertEqual(fresh["items"], [self.item])
        self.assertEqual(self.visit(), fresh)
        self.assertEqual(self.request("gallery/status")["items"], [self.item])
        self.assertEqual(self.calls[-3:], ["catalog.json", "gallery-layout.json", "gallery-covers.json"])
        self.assertEqual(len(self.calls), 7)

    @contextmanager
    def delayed_catalog(self):
        started, finish = threading.Event(), threading.Event()

        def delayed(repository):
            if started.is_set():
                return [self.item.copy()]
            started.set()
            finish.wait(5)
            updates.request_allowed.get()()
            return [dict(self.item, version=1)]

        with patch.object(gallery, "fetch_catalog", delayed), ThreadPoolExecutor(max_workers=2) as pool:
            result = pool.submit(self.visit)
            try:
                self.assertTrue(started.wait(3))
                yield pool, result
            finally:
                finish.set()

    def test_revocation_or_library_switch_during_request_stops_before_layout(self):
        self.request("settings", gallery_on_open=True)
        for setting in ({"gallery_on_open": False}, {"archive_root": str(self.root / "other")}):
            with self.delayed_catalog() as (_, result):
                self.request("settings", **setting)
                self.request("settings", gallery_on_open=True)
            self.rejected(result.result, "library_changed")
            self.assertEqual(self.calls, [])

    def test_concurrent_menu_requests_reuse_the_first_success(self):
        self.request("settings", gallery_on_open=True)
        with self.delayed_catalog() as (pool, result):
            second = pool.submit(self.visit)
        self.assertEqual(result.result(), second.result())
        self.assertEqual(self.calls, ["gallery-layout.json", "gallery-covers.json"])

    def test_manual_refresh_does_not_wait_for_an_older_automatic_reply(self):
        self.request("settings", gallery_on_open=True)
        with self.delayed_catalog() as (_, result):
            self.item["version"] = 2
            latest = self.request("gallery/list", connect=True)
        self.rejected(result.result, "gallery_changed")
        self.assertEqual(self.visit(), latest)
        self.assertEqual(latest["items"], [self.item])
