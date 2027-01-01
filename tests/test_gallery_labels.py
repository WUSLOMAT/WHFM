"""Game type labels from a gallery visit, separate from the unchanged public ZIP."""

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
from zipfile import ZipFile

import test_workflow as fixtures
from whfm import gallery, sharing
from whfm.library import Library, LibraryError
from whfm.server import Server


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class GalleryLabelTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-gallery-labels-")))
        self.library = Library(root / "state")
        self.addCleanup(self.library.close)
        modes = root / "MCC" / "LocalFiles" / "test" / "Halo3" / "GameType"
        modes.mkdir(parents=True)
        (modes / "test.bin").write_bytes(fixtures.sample_gametype("Teams"))
        self.library.save_settings({"mcc_root": str(root / "MCC"), "never_lookup": True})
        ids = self.library.archive_sources(list(self.library.sources))["entry_ids"]
        package = sharing.prepare(self.library, selection=ids)
        try:
            package.file.seek(0)
            self.data = package.file.read()
        finally:
            package.close()
        self.library.save_settings({"archive_root": str(root / "recipient")})
        self.digest = hashlib.sha256(self.data).hexdigest()
        self.item = {"id": "teams", "name": "Teams", "kind": "gametype", "games": ["Halo3"], "version": 1,
                     "size": len(self.data), "sha256": self.digest, "description": "", "thumbnail": None}
        self.record = {"id": "teams", "sha256": self.digest, "label": "OG", "as_list": True}
        self.labels = {"format": 1, "items": [self.record]}
        self.calls = []
        self.enterContext(patch.object(gallery, "GALLERY_REPOSITORY", "Test/WHFM"))
        self.enterContext(patch.object(gallery, "asset", self.asset))
        self.server = Server(("127.0.0.1", 0), self.library)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .05}, daemon=True).start()

    @contextmanager
    def asset(self, repository, filename):
        self.calls.append(filename)
        if filename == "gallery-labels.json" and self.labels is None:
            raise LibraryError("gallery_unavailable")
        data = {"catalog.json": {"format": 1, "items": [self.item]}, "gallery-labels.json": self.labels,
                "gallery-layout.json": {"format": 1, "collections": [], "featured": []}, "teams.zip": self.data}[filename]
        with BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode()) as stream:
            yield stream

    def request(self, route, **fields):
        req = Request(f"http://127.0.0.1:{self.server.server_port}/api/{route}")
        if fields:
            req.add_header("Content-Type", "application/json")
            req.data = json.dumps({"archive": str(self.library.archive), **fields}).encode()
        with urlopen(req, timeout=5) as response:
            return json.load(response)

    def visit(self):
        result = self.request("gallery/list", connect=True)
        self.assertEqual(result["items"], [self.item])
        return result["session"]

    def preview(self, session):
        return self.request("gallery/preview", session="preview", gallery_session=session, id="teams",
                            sha256=self.digest, gallery_label={"name": "Injected", "as_list": False})

    def test_only_confirmed_import_applies_session_label_without_modifying_zip(self):
        session = self.visit()
        preview = self.preview(session)
        self.assertEqual(preview["gallery_label"], {"name": "OG", "as_list": True})
        self.assertEqual((preview["names"], preview["labels"]), (["OG"], 1))
        self.assertEqual(self.library.state()["labels"], [])
        self.request("import/discard", id=preview["id"])
        self.assertEqual(self.library.state()["entries"], [])
        self.assertEqual(self.library.state()["labels"], [])
        preview = self.preview(session)
        state = self.request("import/apply", id=preview["id"], gallery_label={"name": "Injected"})
        label, = state["labels"]
        self.assertEqual((label["name"], label["as_list"], label["count"], label["map_count"]), ("OG", True, 1, 0))
        self.assertEqual(state["entries"][0]["label_ids"], [label["id"]])
        self.assertFalse(self.preview(session)["changes"])
        with ZipFile(BytesIO(self.data)) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["labels"], [])
        self.assertEqual(hashlib.sha256(self.data).hexdigest(), self.digest)

    def test_new_label_data_invalidates_session_and_preserves_known_local_choices(self):
        self.labels = None
        first = self.visit()
        preview = self.preview(first)
        self.assertNotIn("gallery_label", preview)
        state = self.request("import/apply", id=preview["id"])
        entry = state["entries"][0]["id"]
        local, = self.library.label_entries([entry], name="og", as_list=False)["labels"]
        self.library.label_entries([entry], remove=[local["id"]])
        self.labels = {"format": 1, "items": [self.record]}
        second = self.visit()
        self.assertNotEqual(first, second)
        with self.assertRaises(HTTPError) as caught:
            self.preview(first)
        self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
        preview = self.preview(second)
        self.assertEqual(preview["gallery_label"], {"name": "og", "as_list": False})
        self.assertEqual((preview["new"], preview["known"], preview["labels"]), (0, 1, 1))
        self.assertEqual(preview["existing_labels"], [{"name": "og", "count": 1}])
        state = self.request("import/apply", id=preview["id"])
        self.assertEqual(state["entries"][0]["label_ids"], [local["id"]])
        self.assertFalse(state["labels"][0]["as_list"])

    def test_withdrawn_metadata_expires_an_open_preview(self):
        preview = self.preview(self.visit())
        self.labels = {"format": 1, "items": []}
        self.visit()
        with self.assertRaises(HTTPError) as caught:
            self.request("import/apply", id=preview["id"])
        self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
        self.assertFalse(self.library.state()["entries"])
        self.assertFalse(self.library.state()["labels"])

    def test_optional_labels_are_not_a_pack_check_or_client_input(self):
        self.request("settings", check_pack_updates=True, gallery_on_open=True, service=self.library.service,
                     check_pack_updates_epoch=self.request("gallery/status")["epoch"])
        deadline = time.monotonic() + 4
        while self.server.pack_updates.running:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        self.assertEqual(self.calls, ["catalog.json"])
        auto = self.request("gallery/list", automatic=True)
        self.assertEqual(self.request("gallery/list", automatic=True), auto)
        self.assertEqual(self.calls, ["catalog.json", "catalog.json", "gallery-layout.json", "gallery-labels.json"])
        self.assertNotIn("gallery_label", self.preview(None))
        self.assertEqual(self.preview(auto["session"])["gallery_label"]["name"], "OG")

    def test_malformed_or_unmatched_sidecar_leaves_normal_gallery_available(self):
        for labels in (None, b"{", b'{"format":1,"items":[],"items":[]}', {"format": 2, "items": [self.record]},
                       {"format": 1, "items": [self.record, self.record]},
                       json.dumps(self.labels).encode().ljust(65537),
                       *({"format": 1, "items": [dict(self.record, **change)]}
                         for change in ({"id": "other"}, {"sha256": "0"*64}, {"as_list": 1}, {"label": " OG "},
                                        {"label": "A  B"}, {"label": "x"*41}, {"label": ""}, {"extra": True}))):
            self.labels = labels
            self.visit()
            self.assertFalse(self.server.gallery.labels)
        self.assertNotIn("gallery_label", self.preview(self.visit()))
        self.labels = {"format": 1, "items": [self.record]}
        for kind in ("map", "film", "pack"):
            self.assertFalse(gallery.read_labels("Test/WHFM", [dict(self.item, kind=kind), dict(self.item, id="other")]))
        with patch.object(gallery, "asset") as asset:
            asset.return_value.__enter__.return_value.read.return_value = b""
            gallery.read_labels("Test/WHFM", [self.item])
            asset.return_value.__enter__.return_value.read.assert_called_once_with(65537)
