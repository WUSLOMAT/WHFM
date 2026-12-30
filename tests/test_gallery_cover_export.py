"""Local publication ZIPs for creator-owned packs and public gallery collections."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import urlopen
from zipfile import ZipFile

from PIL.PngImagePlugin import PngInfo

import test_sharing
import test_workflow as fixtures
from whfm import gallery, package, sharing


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class GalleryCoverExportTest(unittest.TestCase):
    def setUp(self):
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(self.library.close)
        self.entry = fixtures.WorkflowTest.import_source(self)
        self.server, self.url, self.post = test_sharing.ShareTest.sharing_server(self)
        self.remote = self.enterContext(patch.object(gallery, "asset", side_effect=AssertionError("unexpected network")))

    def download(self, link):
        with urlopen(self.url + link["url"], timeout=5) as response:
            self.assertEqual(response.headers.get_content_type(), "application/zip")
            self.assertIn(link["filename"], response.headers["Content-Disposition"])
            return response.read()

    def save_pack(self):
        preview = self.post("export/preview", selection=[self.entry], pack={"name": "Private test"})
        data = self.download(self.post("export/link", id=preview["id"]))
        saved, = self.library.state()["packs"]
        return saved, data

    def cover(self, identifier="og-maps", kind="collection", image=fixtures.PNG, **values):
        return self.post("gallery/cover", image, id=identifier, kind=kind, **values)

    def refused(self, action, error):
        with self.assertRaises(HTTPError) as caught:
            action()
        with caught.exception as response:
            self.assertEqual((response.status, json.load(response)["error"]), (400, error))

    def test_collection_cover_is_a_single_use_metadata_free_zip_and_preserves_a_pending_export(self):
        info = PngInfo()
        info.add_text("Author", "Private Author")
        picture = fixtures.picture((600, 900), pnginfo=info)
        self.assertIn(b"Private Author", picture)
        original = self.post("export/preview", selection=[self.entry])
        before = fixtures.unnumbered(self.library.state())
        link = self.cover(image=picture)
        self.assertEqual(set(link), {"filename", "sha256", "url"})
        self.assertEqual(link["filename"], "WHFM-Gallery-og-maps.zip")
        self.assertTrue(link["url"].startswith("/api/export/download/"))
        data = self.download(link)
        self.assertNotIn(b"Private Author", data)
        with ZipFile(BytesIO(data)) as archive:
            self.assertEqual(sorted(archive.namelist()), ["cover.json", "og-maps.webp"])
            image = archive.read("og-maps.webp")
            self.assertEqual(package.picture(image), (320, 480))
            self.assertEqual(link["sha256"], hashlib.sha256(image).hexdigest())
            self.assertEqual(json.loads(archive.read("cover.json")), {
                "format": 1, "id": "og-maps", "kind": "collection", "thumbnail": link["sha256"]})
        self.refused(lambda: self.download(link), "export_expired")
        self.assertEqual(fixtures.unnumbered(self.library.state()), before)
        self.post("export/discard", id=original["id"])
        self.remote.assert_not_called()

    def test_public_id_of_saved_owned_pack_only(self):
        saved, data = self.save_pack()
        identifier = saved["source_id"]
        self.refused(lambda: self.cover(saved["id"], "pack"), "pack_changed")
        self.refused(lambda: self.cover(identifier), "invalid_request")
        link = self.cover(identifier, "pack")
        self.assertEqual(link["filename"], f"WHFM-Gallery-{identifier}.zip")
        with ZipFile(BytesIO(self.download(link))) as archive:
            self.assertEqual(set(archive.namelist()), {"cover.json", identifier + ".webp"})
            self.assertEqual(json.loads(archive.read("cover.json")), {
                "format": 1, "kind": "pack", "id": identifier, "thumbnail": link["sha256"]})
        self.assertEqual(self.library.state()["packs"], [saved])
        self.post("settings", archive_root=str(self.root / "other"))
        imported = self.post("import/preview", data)
        state = self.post("import/apply", id=imported["id"])
        self.assertFalse(state["packs"][0]["owned"])
        self.refused(lambda: self.cover(identifier, "pack"), "pack_changed")
        self.remote.assert_not_called()

    def test_invalid_images_names_and_stale_library_cannot_issue_links(self):
        for identifier in ("", "a" * 81, "bad/name", "test.webp", "ä"):
            self.refused(lambda: self.cover(identifier), "invalid_request")
        self.refused(lambda: self.cover(kind="map"), "invalid_request")
        self.refused(lambda: self.cover(archive="old"), "cover_library_changed")
        self.refused(lambda: self.cover(image=b"broken"), "invalid_image")
        with patch.object(sharing, "thumbnail", return_value=b"not a WebP"):
            self.refused(self.cover, "invalid_image")
        with patch.object(gallery, "MAX_THUMBNAIL", 10):
            self.refused(self.cover, "image_too_large")
        self.server.gallery.items["published"] = {}
        self.refused(lambda: self.cover("published"), "invalid_request")
        self.assertFalse(self.server.downloads)
        self.remote.assert_not_called()

    def test_switch_away_and_back_during_conversion_invalidates_upload_and_old_link(self):
        previous = self.cover()
        original = str(self.library.archive)
        started, finish = threading.Event(), threading.Event()
        thumbnail = sharing.thumbnail

        def delayed(data):
            started.set()
            finish.wait(5)
            return thumbnail(data)

        with patch.object(sharing, "thumbnail", delayed), ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.cover)
            try:
                self.assertTrue(started.wait(3))
                self.post("settings", archive_root=str(self.root / "other"))
                self.post("settings", archive_root=original)
            finally:
                finish.set()
        self.refused(result.result, "cover_library_changed")
        self.refused(lambda: self.download(previous), "cover_library_changed")
        self.assertFalse(self.server.downloads)

    def test_changed_pack_and_full_link_queue_are_rechecked(self):
        saved, _ = self.save_pack()
        link = self.cover(saved["source_id"], "pack")
        self.post("pack/remove", id=saved["id"], version=saved["version"])
        self.refused(lambda: self.download(link), "pack_changed")
        links = [self.cover() for _ in range(4)]
        self.refused(self.cover, "export_expired")
        for pending in links:
            self.download(pending)
        self.assertFalse(self.server.downloads)
