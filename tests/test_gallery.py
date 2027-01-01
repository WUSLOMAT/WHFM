"""Gallery and import use a private library, a loopback service and in-memory release assets."""

from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import errno
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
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


class GalleryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-gallery-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        mcc = self.root / "MCC"
        folder = mcc / "LocalFiles" / "test" / "Halo3" / "Map"
        folder.mkdir(parents=True)
        (folder / "test.mvar").write_bytes(fixtures.sample("Castle", map_id=300))
        self.library.save_settings({"mcc_root":str(mcc), "never_lookup":True})
        self.library.archive_sources(list(self.library.sources))
        entry, = self.library.state()["entries"]
        package = sharing.prepare(self.library, selection=[entry["id"]])
        try:
            package.file.seek(0)
            data = package.file.read()
        finally:
            package.close()
        self.library.save_settings({"archive_root":str(self.root / "recipient")})
        self.map = {"id":"castle", "name":"Castle", "kind":"map", "games":["Halo3"], "version":1,
                    "size":len(data), "sha256":hashlib.sha256(data).hexdigest(), "description":"Friday", "thumbnail":None}
        self.assets = {"castle.zip":data}
        self.catalog = [self.map]
        self.requested = []
        self.enterContext(patch.object(gallery, "GALLERY_REPOSITORY", "Test/WHFM"))
        self.enterContext(patch.object(gallery, "asset", self.asset))
        self.enterContext(patch("whfm.gallery_layout.read_layout", return_value={"collections": [], "featured": []}))
        self.enterContext(patch.object(gallery, "read_labels", return_value={}))
        self.server = Server(("127.0.0.1", 0), self.library)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    @contextmanager
    def asset(self, repository, filename):
        self.assertEqual(repository, "Test/WHFM")
        self.requested.append(filename)
        if filename == "catalog.json":
            data = json.dumps({"format":1, "items":self.catalog}).encode()
        else:
            data = self.assets[filename]
        with BytesIO(data) as stream:
            yield stream

    def request(self, route, **values):
        if values.get("check_pack_updates") is True:
            values.update(service=self.library.service, check_pack_updates_epoch=self.request("gallery/status")["epoch"])
        request = Request(self.url + "/api/" + route)
        if values:
            request.add_header("Content-Type", "application/json")
            request.data = json.dumps({"archive":str(self.library.archive), **values}).encode()
        with urlopen(request, timeout=5) as response:
            return json.load(response)

    def detail_request(self):
        catalog = self.request("gallery/list", connect=True)
        return {"gallery_session":catalog["session"], "id":"castle", "sha256":self.map["sha256"]}

    def publish_variant(self, data, kind="map", game="Halo3", pictures=()):
        source = self.root / "author" / "LocalFiles" / "author" / game / ("Map" if kind == "map" else "GameType")
        source.mkdir(parents=True)
        (source / ("example.mvar" if kind == "map" else "example.bin")).write_bytes(data)
        creator = Library(self.root / "publisher")
        self.addCleanup(creator.close)
        creator.save_settings({"mcc_root":str(self.root / "author"), "never_lookup":True})
        key, = creator.archive_sources(list(creator.sources))["entry_ids"]
        for i, picture in enumerate(pictures):
            creator.add_screenshot(key, f"shot{i}.png", picture)
        package = sharing.prepare(creator, selection=[key])
        try:
            package.file.seek(0)
            raw = package.file.read()
        finally:
            package.close()
        self.assets["castle.zip"] = raw
        self.map.update(kind=kind, games=[game], size=len(raw), sha256=hashlib.sha256(raw).hexdigest())

    def test_gallery_detail_reads_only_original_and_verified_pictures_and_reuses_zip(self):
        data = fixtures.sample("Fort", description="The original", author="Creator", map_id=300)
        self.publish_variant(data, pictures=[fixtures.picture((160, 80)), fixtures.picture((100, 200))])
        values = self.detail_request()
        with patch.object(tempfile, "TemporaryFile", side_effect=AssertionError("no temporary file for details")):
            details = self.request("gallery/detail", **values)
            self.assertEqual(self.request("gallery/detail", **values), details)
        self.assertEqual([gallery.package.picture(b64decode(p)) for p in details["pictures"]], [(160, 80), (100, 200)])
        meta = details["metadata"]
        self.assertEqual((meta["name"], meta["description"], meta["map_id"], meta["author_field"], meta["size"]),
                         ("Fort", "The original", 300, "Creator", len(data)))
        self.assertTrue(meta["map"]["key"].startswith("map.Halo3."))
        self.assertEqual(meta["digest"], sharing.inspect_original(data, "Halo3", "map")["digest"])
        self.assertIsNone(self.server.pending_import)
        self.assertFalse(self.library.state()["entries"])
        preview = self.request("gallery/preview", session="preview", **values)
        self.request("gallery/detail", **values)
        self.assertEqual(self.requested, ["catalog.json", "castle.zip"])
        self.assertEqual(self.request("import/apply", id=preview["id"])["entries"][0]["digest"], meta["digest"])

    def test_gallery_detail_returns_full_size_and_small_images_in_the_same_order(self):
        self.publish_variant(fixtures.sample("Fort", map_id=300),
                             pictures=[fixtures.picture((160, 80)), fixtures.picture((1920, 1080))])
        values = self.detail_request()
        details = self.request("gallery/detail", **values)
        with ZipFile(BytesIO(self.assets["castle.zip"])) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            self.assertEqual(manifest["format"], 6)
            names = manifest["entries"][0]["pictures"]
            self.assertEqual([b64decode(data) for data in details["pictures"]], [archive.read(name) for name in names])
            self.assertEqual([gallery.package.picture(b64decode(data)) for data in details["pictures"]],
                             [(160, 80), (480, 270)])
            self.assertEqual(b64decode(details["large"]["1"]), archive.read(manifest["large"][names[1]]))
        self.assertIsNone(self.server.pending_import)
        self.assertFalse(self.library.state()["entries"])
        preview = self.request("gallery/preview", session="preview", **values)
        self.assertEqual(preview["pictures"], 2)
        self.assertEqual(self.requested, ["catalog.json", "castle.zip"])

    def test_gallery_detail_for_game_types_and_session_change(self):
        self.publish_variant(fixtures.sample_game("HaloReach", "gametype", name="Slayer", category=1),
                             "gametype", "HaloReach")
        values = self.detail_request()
        self.assertEqual(self.request("gallery/detail", **values)["metadata"]["name"], "Slayer")
        self.assertEqual(self.detail_request(), values)
        self.request("gallery/detail", **values)
        self.assertEqual(self.requested.count("castle.zip"), 1)
        self.map["name"] = "New edition"
        changed = self.detail_request()
        for stale in (None, "", values["gallery_session"]):
            with self.assertRaises(HTTPError):
                self.request("gallery/detail", **dict(values, gallery_session=stale))
        self.request("gallery/detail", **changed)
        self.assertEqual(self.requested.count("castle.zip"), 2)
        self.request("settings", archive_root=str(self.root / "another"))
        self.assertFalse(self.server.gallery.zips)
        with self.assertRaises(HTTPError):
            self.request("gallery/detail", **changed)

    def test_gallery_detail_needs_small_single_variant_and_current_session(self):
        self.assertEqual(gallery.MAX_DETAIL, 8 * 1024 * 1024)
        self.assertTrue(gallery.small_variant(dict(self.map, size=gallery.MAX_DETAIL)))
        for changes in ({"kind":"film"}, {"kind":"pack"}, {"size":gallery.MAX_DETAIL + 1}):
            self.catalog = [dict(self.map, **changes)]
            with self.assertRaises(HTTPError):
                self.request("gallery/detail", **self.detail_request())
        self.catalog = [self.map]
        values = self.detail_request()
        for changes in ({"gallery_session":None}, {"sha256":"0" * 64}, {"id":"absent"}, {"archive":"other"}):
            with self.assertRaises(HTTPError):
                self.request("gallery/detail", **dict(values, **changes))
        self.assertEqual(set(self.requested), {"catalog.json"})
        data = self.assets["castle.zip"]
        self.assets["castle.zip"] = data[:-1] + bytes([data[-1] ^ 1])
        with self.assertRaises(HTTPError):
            self.request("gallery/detail", **values)
        self.assertFalse(self.server.gallery.zips)
        self.assets["castle.zip"] = data
        self.map["kind"] = "gametype"
        with self.assertRaises(HTTPError):
            self.request("gallery/detail", **self.detail_request())
        self.assertIsNone(self.server.pending_import)

    def test_gallery_detail_stops_on_revocation_and_does_not_restore_cached_bytes(self):
        self.request("settings", gallery_on_open=True)
        values = self.detail_request()
        started, release = threading.Event(), threading.Event()

        @contextmanager
        def delayed(*args):
            with self.asset(*args) as stream:
                started.set()
                release.wait(5)
                yield stream

        with patch.object(gallery, "asset", side_effect=delayed), ThreadPoolExecutor(1) as pool:
            details = pool.submit(self.request, "gallery/detail", **values)
            try:
                self.assertTrue(started.wait(3))
                self.request("settings", gallery_on_open=False)
            finally:
                release.set()
            with self.assertRaises(HTTPError) as caught:
                details.result()
            self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
        self.assertFalse(self.server.gallery.zips)
        self.assertIsNone(self.server.pending_import)

    def test_gallery_detail_checks_picture_bytes_before_returning_anything(self):
        self.publish_variant(fixtures.sample("Castle"), pictures=[fixtures.PNG])
        values = self.detail_request()
        with patch.object(gallery.package, "MAX_DETAIL_PICTURES", 1), self.assertRaises(HTTPError) as caught:
            self.request("gallery/detail", **values)
        self.assertEqual(json.load(caught.exception)["error"], "share_size")
        with patch.object(gallery.package, "picture", side_effect=ValueError()), self.assertRaises(HTTPError) as caught:
            self.request("gallery/detail", **values)
        self.assertEqual(json.load(caught.exception)["error"], "import_invalid")
        self.assertFalse(self.library.state()["entries"])
        self.assertIsNone(self.server.pending_import)

    def test_gallery_detail_and_concurrent_preview_share_a_bounded_cache(self):
        self.catalog.append(dict(self.map, id="other"))
        self.assets["other.zip"] = self.assets["castle.zip"]
        values = self.detail_request()
        started, release = threading.Event(), threading.Event()

        @contextmanager
        def delayed(*args):
            with self.asset(*args) as stream:
                started.set()
                release.wait(5)
                yield stream

        with patch.object(gallery, "ZIP_CACHE", self.map["size"]), ThreadPoolExecutor(2) as pool:
            with patch.object(gallery, "asset", side_effect=delayed):
                details = pool.submit(self.request, "gallery/detail", **values)
                self.assertTrue(started.wait(3))
                preview = pool.submit(self.request, "gallery/preview", session="check", **values)
                release.set()
                details.result()
                self.request("import/discard", id=preview.result()["id"])
            self.request("gallery/detail", **dict(values, id="other"))
            self.request("gallery/detail", **values)
        self.assertEqual(self.requested, ["catalog.json", "castle.zip", "other.zip", "castle.zip"])

    def test_visit_and_download_need_separate_actions_and_preview_before_apply(self):
        self.assertFalse(self.request("gallery/status")["preference"])
        with self.assertRaises(HTTPError):
            self.request("gallery/list", connect=False)
        self.assertEqual(self.requested, [])
        catalog = self.request("gallery/list", connect=True)
        self.assertEqual(self.requested, ["catalog.json"])
        self.assertEqual(catalog["items"], [self.map])
        values = {"session":"check", "gallery_session":catalog["session"], "id":"castle", "sha256":self.map["sha256"]}
        with self.assertRaises(HTTPError):
            self.request("gallery/preview", **dict(values, sha256="0" * 64))
        self.assertEqual(self.requested, ["catalog.json"])
        preview = self.request("gallery/preview", **values)
        self.assertEqual(preview["new"], 1)
        self.assertEqual(self.requested, ["catalog.json", "castle.zip"])
        self.assertFalse(self.library.state()["entries"])
        result = self.request("import/apply", id=preview["id"])
        self.assertEqual(result["entries"][0]["metadata"]["name"], "Castle")
        self.assertFalse(result["packs"])
        with self.assertRaises(HTTPError):
            self.request("import/apply", id=preview["id"])

    def test_single_variants_and_pack_share_entries_originals_and_pictures_in_either_order(self):
        creator = Library(self.root / "creator")
        self.addCleanup(creator.close)
        mcc = self.root / "author-mcc"
        folder = mcc / "LocalFiles" / "author" / "Halo3" / "Map"
        folder.mkdir(parents=True)
        variants = {"alpha": fixtures.sample("Alpha", map_id=300), "beta": fixtures.sample("Beta", map_id=300)}
        for name, data in variants.items():
            (folder / f"{name}.mvar").write_bytes(data)
        creator.save_settings({"mcc_root": str(mcc), "never_lookup": True})
        ids = creator.archive_sources(list(creator.sources))["entry_ids"]
        self.assertEqual(len(ids), 2)
        for key in ids:
            creator.add_screenshot(key, "example.png", fixtures.PNG)

        self.catalog = []

        def publish(selection, name, as_pack=False):
            package = sharing.prepare(creator, selection=selection, pack={"name": name} if as_pack else None)
            try:
                self.assertEqual(package.preview["pictures"], len(selection))
                identifier = package.project.source if as_pack else name.lower()
                package.file.seek(0)
                data = package.file.read()
            finally:
                package.close()
            self.assets[identifier + ".zip"] = data
            item = dict(self.map, id=identifier, name=name, kind="pack" if as_pack else "map",
                        size=len(data), sha256=hashlib.sha256(data).hexdigest())
            self.catalog.append(item)
            return item

        singles = [publish([e["id"]], e["metadata"]["name"]) for e in creator.state()["entries"]]
        pack = publish(ids, "Both variants", as_pack=True)
        for order, additions in (([*singles, pack], [1, 1, 0]), ([pack, *singles], [2, 0, 0])):
            first = order[0]["kind"]
            with self.subTest(first=first):
                self.request("settings", archive_root=str(self.root / f"recipient-{first}"))
                catalog = self.request("gallery/list", connect=True)
                self.assertEqual(catalog["items"], self.catalog)
                seen = {}
                for item, added in zip(order, additions, strict=True):
                    preview = self.request("gallery/preview", session=f"visit-{first}-{item['id']}",
                                           gallery_session=catalog["session"], id=item["id"], sha256=item["sha256"])
                    self.assertEqual((preview["new"], preview["pictures"]), (added, added))
                    self.assertEqual(preview["changes"], bool(added) or item is pack)
                    if preview["changes"]:
                        self.request("import/apply", id=preview["id"])
                    else:
                        self.request("import/discard", id=preview["id"])
                    state = self.library.state()
                    self.assertEqual(len(state["entries"]), len(seen) + added)
                    for entry in state["entries"]:
                        name = entry["metadata"]["name"].lower()
                        original, = entry["originals"]
                        shot, = entry["screenshots"]
                        self.assertEqual(Path(original["path"]).read_bytes(), variants[name])
                        self.assertTrue(self.library.screenshot_path(shot["id"]).is_file())
                        identity = entry["id"], original["path"], shot["id"]
                        self.assertEqual(seen.setdefault(name, identity), identity)
                self.assertEqual(set(seen), set(variants))
                received, = state["packs"]
                self.assertFalse(received["owned"])
                self.assertEqual(received["source_id"], pack["id"])
                edition, = received["versions"]
                self.assertCountEqual([row["entry_id"] for row in edition["items"]], [v[0] for v in seen.values()])
                self.assertEqual(len(list((self.library.archive / "files").glob("*/*.mvar"))), 2)
                self.assertEqual(len(list((self.library.archive / "images").glob("*/*.webp"))), 2)
                self.assertFalse(self.request("gallery/status")["preference"])
                self.assertIsNone(self.request("updates")["preference"])

    def test_changed_bytes_and_wrong_type_never_become_an_import(self):
        for mismatch in ("contents", "type"):
            with self.subTest(mismatch=mismatch):
                self.map["kind"] = "gametype" if mismatch == "type" else "map"
                data = self.assets["castle.zip"]
                catalog = self.request("gallery/list", connect=True)
                if mismatch == "contents":
                    self.assets["castle.zip"] = data[:-1] + bytes([data[-1] ^ 1])
                with self.assertRaises(HTTPError) as caught:
                    self.request("gallery/preview", session="preview", gallery_session=catalog["session"],
                                 id="castle", sha256=self.map["sha256"])
                self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
                self.assertIsNone(self.server.pending_import)
                self.assertFalse(self.library.state()["entries"])
                self.assets["castle.zip"] = data

    def test_a_full_temporary_drive_reports_storage_instead_of_network_failure(self):
        with patch.object(gallery.tempfile, "TemporaryFile") as temporary:
            stream = temporary.return_value
            stream.write.side_effect = OSError(errno.ENOSPC, "full")
            with self.assertRaisesRegex(LibraryError, "share_space"):
                self.server.gallery.download(self.map, lambda: None)
            stream.close.assert_called_once()

    def test_identical_visits_share_the_catalog_but_stale_sessions_cannot_use_automatic_results(self):
        catalog = self.request("gallery/list", connect=True)
        again = self.request("gallery/list", connect=True)
        self.assertEqual(catalog["session"], again["session"])
        self.map["name"] = "Another map"
        changed = self.request("gallery/list", connect=True)
        self.assertNotEqual(catalog["session"], changed["session"])
        with self.assertRaisesRegex(LibraryError, "gallery_changed"):
            self.server.gallery.item("castle", self.map["sha256"], catalog["session"], catalog["items"])

    def test_abort_while_checking_space_prevents_download_and_redirect(self):
        cancelled = threading.Event()

        def check():
            if cancelled.is_set():
                raise LibraryError("import_expired")

        with patch.object(sharing, "check_space", side_effect=lambda *args: cancelled.set()):
            with self.assertRaisesRegex(LibraryError, "import_expired"):
                self.server.gallery.download(self.map, check)
        self.assertEqual(self.requested, [])
        token = gallery.updates.request_allowed.set(check)
        try:
            with self.assertRaisesRegex(LibraryError, "import_expired"):
                gallery.ReleaseRedirects().redirect_request(None, None, 302, "", {}, "https://github.com/download")
        finally:
            gallery.updates.request_allowed.reset(token)

    def test_gallery_preview_reuses_the_downloaded_file_until_discard(self):
        catalog = self.request("gallery/list", connect=True)
        with patch.object(tempfile, "TemporaryFile", wraps=tempfile.TemporaryFile) as create:
            preview = self.request("gallery/preview", session="one-zip", gallery_session=catalog["session"],
                                   id="castle", sha256=self.map["sha256"])
        self.assertEqual(create.call_count, 1)
        with self.server.import_lock:
            self.assertEqual(self.server.pending_import[0], preview["id"])
            stream = self.server.pending_import[1].data
        self.assertFalse(stream.closed)
        self.request("import/discard", id=preview["id"])
        self.assertTrue(stream.closed)

    def test_cancel_before_registration_and_switch_after_preview_release_the_gallery(self):
        catalog = self.request("gallery/list", connect=True)
        values = {"session":"early", "gallery_session":catalog["session"], "id":"castle", "sha256":self.map["sha256"]}
        self.request("import/cancel", session="early")
        with self.assertRaises(HTTPError) as caught:
            self.request("gallery/preview", **values)
        self.assertEqual(json.load(caught.exception)["error"], "import_expired")
        self.assertEqual(self.requested, ["catalog.json"])
        preview = self.request("gallery/preview", **dict(values, session="current"))
        with self.server.import_lock:
            self.assertEqual(self.server.pending_import[0], preview["id"])
            raw = self.server.pending_import[1].data
        self.request("settings", archive_root=str(self.root / "other"))
        self.assertTrue(raw.closed)
        self.assertIsNone(self.server.pending_import)

    def test_an_older_catalog_reply_cannot_replace_the_latest_visit(self):
        first = threading.Event()
        release = threading.Event()
        errors = []

        def delayed(repository):
            if not first.is_set():
                first.set()
                release.wait(5)
                return [dict(self.map, name="Earlier")]
            return [self.map]

        def visit():
            try:
                self.server.gallery.visit()
            except LibraryError as error:
                errors.append(error.code)

        with patch.object(gallery, "fetch_catalog", side_effect=delayed):
            worker = threading.Thread(target=visit)
            worker.start()
            try:
                self.assertTrue(first.wait(3))
                current = self.server.gallery.visit()
            finally:
                release.set()
                worker.join(5)
        self.assertEqual(errors, ["gallery_changed"])
        self.assertEqual(self.server.gallery.item("castle", self.map["sha256"], current["session"], None), self.map)

    def test_switching_library_revokes_catalog_and_thumbnail_requests(self):
        catalog = self.request("gallery/list", connect=True)
        self.map["thumbnail"] = "0" * 64
        generation = self.server.gallery.generation
        self.request("settings", archive_root=str(self.root / "other"))
        with self.assertRaisesRegex(LibraryError, "library_changed"):
            self.server.gallery.visit(generation)
        with self.assertRaisesRegex(LibraryError, "gallery_changed"):
            self.server.gallery.thumbnail("castle", self.map["sha256"], catalog["session"])
        self.assertEqual(self.requested, ["catalog.json"])

    def test_late_gallery_download_preserves_the_newer_preview(self):
        catalog = self.request("gallery/list", connect=True)
        started = threading.Event()
        release = threading.Event()
        errors = []
        original = self.server.gallery.download

        def delayed(item, check):
            stream = original(item, check)
            started.set()
            release.wait(5)
            return stream

        def request(session):
            return self.request("gallery/preview", session=session, gallery_session=catalog["session"],
                                id="castle", sha256=self.map["sha256"])

        def older():
            try:
                request("older")
            except HTTPError as error:
                errors.append(json.load(error)["error"])

        with patch.object(self.server.gallery, "download", side_effect=delayed):
            worker = threading.Thread(target=older)
            worker.start()
            self.assertTrue(started.wait(4))
        try:
            current = request("newer")
        finally:
            release.set()
            worker.join(6)
        self.assertEqual(errors, ["import_expired"])
        self.assertEqual(self.request("import/apply", id=current["id"])["entries"][0]["metadata"]["name"], "Castle")

    def test_rejected_late_upload_cannot_expire_a_gallery_download(self):
        catalog = self.request("gallery/list", connect=True)
        self.request("import/cancel", session="cancelled")
        original = self.server.gallery.download

        def delayed(item, check):
            for archive, session in ((self.library.archive, "cancelled"), (self.root / "previous", "older")):
                query = urlencode({"archive":str(archive), "session":session})
                upload = Request(self.url + "/api/import/preview?" + query, data=self.assets["castle.zip"],
                                 headers={"Content-Type":"application/octet-stream"})
                with self.assertRaises(HTTPError) as caught:
                    urlopen(upload, timeout=5).close()
                with caught.exception as response:
                    self.assertEqual(json.load(response)["error"], "import_expired")
            return original(item, check)

        with patch.object(self.server.gallery, "download", side_effect=delayed):
            current = self.request("gallery/preview", session="current", gallery_session=catalog["session"],
                                   id="castle", sha256=self.map["sha256"])
        self.assertEqual(self.request("import/apply", id=current["id"])["entries"][0]["metadata"]["name"], "Castle")

    def test_checked_upload_from_prior_visit_or_before_gallery_cannot_replace_it(self):
        data = self.assets["castle.zip"]
        archive = str(self.library.archive)
        tickets = {}
        def reserve(name):
            tickets[name] = self.request("import/check", size=len(data), session=name)["ticket"]

        def reject(name, content, error):
            fields = {"archive":archive, "session":name}
            if name in tickets:
                fields["ticket"] = tickets[name]
            upload = Request(self.url + "/api/import/preview?" + urlencode(fields), data=content,
                             headers={"Content-Type":"application/octet-stream"})
            with self.assertRaises(HTTPError) as caught:
                urlopen(upload, timeout=5).close()
            with caught.exception as response:
                self.assertEqual(json.load(response)["error"], error)

        reserve("first-visit")
        self.request("settings", archive_root=str(self.root / "other"))
        self.request("settings", archive_root=archive)
        reject("first-visit", data, "import_expired")
        reserve("previous")
        catalog = self.request("gallery/list", connect=True)
        original = self.server.gallery.download
        def delayed(item, check):
            reject("previous", data, "import_expired")
            reject("empty", b"", "share_size")
            reject("broken", data[:-12], "import_invalid")
            return original(item, check)

        with patch.object(self.server.gallery, "download", side_effect=delayed):
            current = self.request("gallery/preview", session="current", gallery_session=catalog["session"],
                                   id="castle", sha256=self.map["sha256"])
        reject("broken-again", data[:-12], "import_invalid")
        self.assertEqual(self.request("import/apply", id=current["id"])["entries"][0]["metadata"]["name"], "Castle")

    def test_late_upload_space_check_cannot_undo_a_cancel_or_switch_back(self):
        from whfm.server import Handler
        data = self.assets["castle.zip"]
        archive = str(self.library.archive)
        original = Handler.check_upload
        for scenario in ("cancel", "switch", "supersede"):
            session = "old-" + scenario
            current = "new-" + scenario
            replies = []
            def delayed(handler, root, size):
                original(handler, root, size)
                if size != len(data) + 1:
                    return
                if scenario == "cancel":
                    self.request("import/cancel", session=session)
                if scenario == "switch":
                    self.request("settings", archive_root=str(self.root / "other"))
                    self.request("settings", archive_root=archive)
                if scenario != "switch":
                    replies.append(self.request("import/check", session=current, size=len(data)))

            with patch.object(Handler, "check_upload", delayed), self.assertRaises(HTTPError) as caught:
                self.request("import/check", session=session, size=len(data)+1)
            with caught.exception as response:
                self.assertEqual(json.load(response)["error"], "import_expired")
            if replies:
                query = urlencode({"archive":archive, "session":current, "ticket":replies[0]["ticket"]})
                upload = Request(self.url + "/api/import/preview?" + query, data=data,
                                 headers={"Content-Type":"application/octet-stream"})
                with urlopen(upload, timeout=5) as response:
                    self.request("import/discard", id=json.load(response)["id"])

    def test_disconnected_replacement_leaves_the_previous_gallery_preview_usable(self):
        from whfm.server import Handler
        catalog = self.request("gallery/list", connect=True)
        current = self.request("gallery/preview", session="current", gallery_session=catalog["session"],
                               id="castle", sha256=self.map["sha256"])
        handler = object.__new__(Handler)
        handler.server = self.server
        raw = self.assets["castle.zip"]
        query = {"archive":[str(self.library.archive)], "session":["new"]}
        with patch.object(handler, "respond", side_effect=ConnectionAbortedError()), self.assertRaises(ConnectionAbortedError):
            handler.preview_import(query, len(raw), stream=BytesIO(raw))
        self.assertEqual(self.request("import/apply", id=current["id"])["entries"][0]["metadata"]["name"], "Castle")

    def test_failed_disable_keeps_the_confirmed_preference_and_existing_schedule(self):
        self.request("settings", check_pack_updates=True)
        self.wait_for_check()
        scheduled = self.server.pack_updates.next_check
        with patch.object(self.library, "save_settings", side_effect=OSError("cannot write")):
            for _ in range(3):
                with self.assertRaises(HTTPError) as caught:
                    self.request("settings", check_pack_updates=False)
                caught.exception.close()
                self.server.service_actions()
        self.assertTrue(self.request("gallery/status")["preference"])
        self.assertEqual(self.server.pack_updates.next_check, scheduled)
        self.assertEqual(self.requested, ["catalog.json"])

    def wait_for_check(self):
        deadline = time.monotonic() + 4
        while self.server.pack_updates.running:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.01)
        return self.request("gallery/status")

    def test_manual_catalog_replaces_update_list_and_preview_without_extra_requests(self):
        old = dict(self.map, kind="pack", sha256="0" * 64)
        self.catalog = [old]
        self.request("settings", check_pack_updates=True)
        self.assertEqual(self.wait_for_check()["items"], [old])
        self.catalog = [dict(old, version=2, sha256="a" * 64)]
        self.request("gallery/list", connect=True)
        self.assertEqual(self.request("gallery/status")["items"], self.catalog)
        with self.assertRaises(HTTPError) as caught:
            self.request("gallery/preview", session="withdrawn", id="castle", sha256=old["sha256"])
        self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
        self.catalog = [self.map]
        self.request("gallery/list", connect=True)
        preview = self.request("gallery/preview", session="new", id="castle", sha256=self.map["sha256"])
        self.request("import/discard", id=preview["id"])
        self.catalog = []
        self.request("gallery/list", connect=True)
        status = self.request("gallery/status")
        self.assertEqual((status["status"], status["items"]), ("current", []))
        self.assertEqual(self.requested, ["catalog.json"] * 3 + ["castle.zip", "catalog.json"])
        self.request("settings", check_pack_updates=False)
        self.catalog = [self.map]
        self.request("gallery/list", connect=True)
        self.assertEqual(self.request("gallery/status")["items"], [])

    def test_late_automatic_catalog_cannot_replace_a_newer_visit(self):
        started, finish = threading.Event(), threading.Event()

        def delayed(repository):
            started.set()
            finish.wait(5)
            return [dict(self.map, version=1)]

        with patch.object(self.server.pack_updates, "fetch", delayed):
            try:
                self.request("settings", check_pack_updates=True)
                self.assertTrue(started.wait(3))
                self.catalog = [dict(self.map, version=2)]
                self.request("gallery/list", connect=True)
                self.assertEqual(self.request("gallery/status")["items"], self.catalog)
            finally:
                finish.set()
            self.assertEqual(self.wait_for_check()["items"], self.catalog)

    @contextmanager
    def delayed_visit(self):
        started, finish = threading.Event(), threading.Event()

        def delayed(repository):
            started.set()
            finish.wait(5)
            return [dict(self.map, version=2)]

        with patch.object(gallery, "fetch_catalog", delayed), ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.request, "gallery/list", connect=True)
            try:
                self.assertTrue(started.wait(3))
                yield result
            finally:
                finish.set()

    def test_manual_catalog_cannot_cross_a_library_switch_or_a_new_consent(self):
        self.request("settings", check_pack_updates=True)
        self.assertEqual(self.wait_for_check()["items"], [self.map])
        with self.delayed_visit() as first:
            self.request("settings", archive_root=str(self.root / "other"))
        with self.assertRaises(HTTPError) as caught:
            first.result()
        self.assertEqual(json.load(caught.exception)["error"], "library_changed")
        self.assertEqual(self.request("gallery/status")["items"], [self.map])
        with self.delayed_visit() as second:
            self.request("settings", check_pack_updates=False)
            self.request("settings", check_pack_updates=True)
            self.assertEqual(self.wait_for_check()["items"], [self.map])
        self.assertEqual(second.result()["items"][0]["version"], 2)
        self.assertEqual(self.request("gallery/status")["items"], [self.map])

    def test_older_manual_reply_cannot_replace_newer_automatic_results(self):
        self.request("settings", check_pack_updates=True)
        self.assertEqual(self.wait_for_check()["items"], [self.map])
        with self.delayed_visit() as older:
            self.catalog = [dict(self.map, version=3)]
            self.server.pack_updates.next_check = 0
            self.server.pack_updates.start_if_due()
            self.assertEqual(self.wait_for_check()["items"], self.catalog)
        with self.assertRaises(HTTPError) as caught:
            older.result()
        self.assertEqual(json.load(caught.exception)["error"], "gallery_changed")
        self.assertEqual(self.request("gallery/status")["items"], self.catalog)

    def test_only_the_catalog_is_checked_when_pack_updates_are_enabled(self):
        self.request("settings", check_pack_updates=True)
        deadline = time.monotonic() + 4
        while not self.request("gallery/status")["items"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(.02)
        self.assertEqual(self.requested, ["catalog.json"])
        self.assertIsNone(self.library.config["check_updates"])
        self.request("settings", check_pack_updates=False)
        self.assertFalse(self.request("gallery/status")["items"])
        self.server.service_actions()
        self.assertEqual(self.requested, ["catalog.json"])

    def test_reject_ambiguous_or_invalid_catalog_records(self):
        for change in ({"id":"../abc"}, {"kind":"unknown"}, {"size":False}, {"sha256":"wrong"}, {"games":["Other"]}):
            with self.subTest(change=change), self.assertRaisesRegex(LibraryError, "gallery_invalid"):
                gallery.parse_catalog(json.dumps({"format":1, "items":[dict(self.map, **change)]}).encode())
        with self.assertRaisesRegex(LibraryError, "gallery_invalid"):
            gallery.parse_catalog(json.dumps({"format":1, "items":[self.map, self.map]}).encode())

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_uses_library_grid_filter_spacing_and_equal_card_rows(self):
        from playwright.sync_api import sync_playwright
        self.catalog = [
            dict(self.map, id=str(i), kind="map" if i else "pack", name="Variant " + str(i),
                 description=("Different lengths " * 28).strip() if not i else "Short",
                 games=["Halo3" if i != 3 else "HaloReach"])
            for i in range(12)
        ]
        gallery.parse_catalog(json.dumps({"format":1, "items":self.catalog}).encode())
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            self.assertFalse(self.requested)
            page.click("#gallery-connect")
            page.wait_for_selector('[data-gallery-category="map"]')
            self.assertEqual(page.locator("#gallery-tiles button").count(), 2)
            self.assertTrue(page.is_hidden("#pack-filter"))
            self.assertTrue(page.is_hidden("#pack-type-bar"))
            page.click('[data-gallery-category="map"]')
            page.wait_for_selector(".gallery-card")
            for width in (2120, 1360, 1150, 768, 390, 320):
                with self.subTest(width=width):
                    page.set_viewport_size({"width":width, "height":920})
                    layout = page.evaluate("""() => {
                        const box = s => document.querySelector(s).getBoundingClientRect();
                        const cards = [...document.querySelectorAll(".gallery-card")];
                        const controls = [...document.querySelectorAll("#pack-filters select, #pack-filters .search, #pack-type-bar")];
                        const library = document.createElement("div");
                        library.className="grid";
                        document.querySelector("#packs-view").append(library);
                        // Edge distributes fractional pixels slightly differently in an empty reference grid.
                        const columns = el => getComputedStyle(el).gridTemplateColumns.split(' ').map(parseFloat);
                        const actual = columns(document.querySelector("#pack-list")), reference = columns(library);
                        const matches = actual.length === reference.length &&
                            actual.every((width, i) => Math.abs(width - reference[i]) < 0.1);
                        library.remove();
                        return {matches, overflow:document.documentElement.scrollWidth > innerWidth,
                            heights:[...new Set(controls.filter(el=>el.offsetWidth).map(el=>el.offsetHeight))],
                            gap:box("#pack-list").top-box("#pack-filters").bottom,
                            rows:new Set(cards.map(el=>el.offsetHeight)).size,
                            aligned:new Set(cards.map(el=>Math.round(el.querySelector("[data-gallery-item]").getBoundingClientRect().bottom-
                                el.getBoundingClientRect().bottom))).size,
                            inset:box(".gallery-card .card-visual").left-box(".gallery-card").left};
                    }""")
                    self.assertTrue(layout["matches"])
                    self.assertFalse(layout["overflow"])
                    self.assertEqual(layout["heights"], [40])
                    self.assertGreaterEqual(layout["gap"], 20)
                    self.assertEqual((layout["rows"], layout["aligned"], layout["inset"]), (1, 1, 1))
            self.assertEqual(page.locator(".gallery-card").count(), 11)
            page.focus("#pack-search")
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate("document.activeElement.id === 'pack-game'"))
            self.assertTrue(page.is_hidden("#clear-pack-filters"))
            page.select_option("#pack-game", "HaloReach")
            self.assertTrue(page.is_visible("#clear-pack-filters"))
            page.fill("#pack-search", "absent")
            page.keyboard.press("Tab")
            page.keyboard.press("Tab")
            self.assertTrue(page.evaluate("document.activeElement.id === 'clear-pack-filters'"))
            page.keyboard.press("Enter")
            self.assertTrue(page.evaluate("document.activeElement.id === 'pack-search'"))
            self.assertTrue(page.is_hidden("#clear-pack-filters"))
            self.assertEqual(page.locator(".gallery-card").count(), 11)
            page.set_viewport_size({"width":1600,"height":920})
            self.assertTrue(page.is_hidden("#pack-type-bar"))
            self.assertEqual(page.get_attribute('[data-gallery-kind="map"]', "aria-current"), "page")
            page.click("#gallery-back")
            page.click('[data-gallery-category="pack"]')
            self.assertEqual(page.locator(".gallery-card").count(), 1)
            page.set_viewport_size({"width":320,"height":920})
            page.focus(".gallery-info")
            page.keyboard.press("Enter")
            self.assertTrue(page.is_visible("#gallery-info-dialog"))
            self.assertEqual(page.inner_text("#gallery-info-description"), self.catalog[0]["description"])
            page.keyboard.press("Escape")
            page.wait_for_selector("#gallery-info-dialog", state="hidden")
            page.add_style_tag(content=".gallery-card .card-meta span {font-size:34px!important}")
            self.assertTrue(page.locator(".gallery-card .card-meta span").evaluate_all(
                "els => els.length===2 && els.every(el => el.scrollWidth <= el.clientWidth + 1 && getComputedStyle(el).overflow !== 'hidden')"))
            page.fill("#pack-search", "absent")
            self.assertTrue(page.is_hidden("#clear-pack-filters"))
            self.assertTrue(page.is_visible("#pack-status"))
            self.assertTrue(page.is_hidden("#pack-results"))
            self.assertEqual(self.requested, ["catalog.json"])
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_retry_filter_counts_and_reachable_details_after_failure(self):
        from playwright.sync_api import sync_playwright
        from whfm.library import LibraryError
        self.map["description"] = ("Long text " * 56).strip()
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page(viewport={"width":680,"height":450})
            page.set_default_timeout(6500)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            self.assertFalse(self.requested)
            with patch.object(gallery, "fetch_catalog", side_effect=LibraryError("gallery_unavailable")):
                page.click("#gallery-connect")
                page.wait_for_function("!!galleryError && !galleryBusy")
            page.click("#refresh-button")
            page.click('[data-gallery-category="map"]')
            page.click("[data-gallery-info]")
            page.wait_for_selector("#gallery-info-fields")
            close = page.locator("#gallery-info-dialog .close-dialog")
            before = close.bounding_box()
            page.eval_on_selector("#gallery-info-content", "el => el.scrollTop = el.scrollHeight")
            self.assertGreater(page.eval_on_selector("#gallery-info-content", "el => el.scrollTop"), 0)
            self.assertEqual(close.bounding_box(), before)
            close.click()
            with patch.object(gallery, "fetch_catalog", side_effect=LibraryError("gallery_unavailable")):
                page.click("#refresh-button")
                page.wait_for_function("!!galleryError && !galleryBusy")
            self.assertTrue(page.is_visible("#pack-results"))
            page.fill("#pack-search", "no matches")
            self.assertTrue(page.evaluate("['empty_search_title', galleryError].every(key => document.querySelector('#pack-status').textContent.includes(t(key)))"))
            self.assertEqual(self.requested, ["catalog.json", "castle.zip"])
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_collection_image_and_fallback_in_featured_and_category_tiles(self):
        from playwright.sync_api import sync_playwright
        group = {"id":"forts", "kind":"map", "name":"Forts", "items":["castle"]}
        self.enterContext(patch("whfm.gallery_layout.read_layout", return_value={"collections":[group], "featured":["forts"]}))
        self.assets["forts.webp"] = sharing.thumbnail(fixtures.picture((640, 320)))
        self.assets["castle.webp"] = sharing.thumbnail(fixtures.PNG)
        self.map["thumbnail"] = hashlib.sha256(self.assets["castle.webp"]).hexdigest()
        def cover(data):
            self.assets["gallery-covers.json"] = json.dumps({"format":1,"items":[
                {"id":"forts", "thumbnail":hashlib.sha256(data).hexdigest()}]}).encode()
        cover(self.assets["forts.webp"])
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.set_default_timeout(6500)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            tile = '[data-gallery-collection="forts"]'
            loaded = "sel => document.querySelector(sel)?.naturalWidth > 0"
            page.wait_for_function(loaded, arg=tile + " .gallery-cover")
            page.click('[data-gallery-category="map"]')
            page.wait_for_function(loaded, arg=tile + " .gallery-cover")
            cover(b"different")
            page.click("#refresh-button")
            page.wait_for_function(loaded, arg=tile + ' img[src*="/image/castle?"]')
            self.assertEqual(page.locator(tile + " .gallery-cover").count(), 0)
            self.assertNotIn("castle.zip", self.requested)
            page.click(tile)
            page.wait_for_selector('[data-gallery-item="castle"]')
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_the_label_of_the_gallery_stands_once_in_the_import_preview(self):
        from playwright.sync_api import sync_playwright
        self.publish_variant(fixtures.sample("Castle"), pictures=[])

        def with_labels(route):
            response = route.fetch()
            route.fulfill(response=response, json={**response.json(), "names": ["ModeOnly", "TEAM"], "labels": 2,
                                                   "gallery_label": {"name": "Team", "as_list": True}})
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.route("**/api/gallery/preview", with_labels)
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            page.click('[data-gallery-category="map"]')
            page.click('button[data-gallery-item="castle"]')
            page.wait_for_selector("#import-apply:visible")
            text = page.inner_text("#import-preview")
            self.assertEqual((text.lower().count("team"), text.count("ModeOnly")), (1, 1), text)
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_detail_shows_the_text_of_mcc_for_a_name_from_the_game_files(self):
        from playwright.sync_api import sync_playwright
        self.publish_variant(fixtures.sample("Castle", description="$H1_GVAR_SLAYER_DESC"), pictures=[])
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            page.click('[data-gallery-category="map"]')
            page.click(".gallery-card .card-visual")
            page.wait_for_selector("#gallery-info-fields")
            self.assertNotIn("GVAR", page.inner_text("#gallery-info-dialog"))
            self.assertIn("Score points by killing opposing players.", page.inner_text("#gallery-info-description"))
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_detail_card_pictures_and_exact_library_match(self):
        from playwright.sync_api import sync_playwright
        # A different original with the same title is already in the library.
        self.library.archive_sources(list(self.library.sources))
        data = fixtures.sample("Castle", description="<b>Original</b>", author="Builder", xuid=0, map_id=470)
        self.publish_variant(data, pictures=[fixtures.picture((1920, 1080)), fixtures.picture((100, 200))])
        self.library.save_settings({"detail":5, "show_ratings":True})
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page(viewport={"width":320, "height":640})
            page.set_default_timeout(8000)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            page.click('[data-gallery-category="map"]')
            page.click(".gallery-card .card-visual")
            page.wait_for_selector("#gallery-info-fields")
            self.assertTrue(page.is_hidden("#detail-dialog"))
            self.assertTrue(page.inner_text("#gallery-info-type").startswith("HALO 3"))
            self.assertEqual(page.inner_text("#gallery-info-heading"), "Description")
            self.assertIn("<b>Original</b>", page.text_content("#gallery-info-description"))
            self.assertFalse(page.locator("#gallery-info-description b").count())
            self.assertIn("Builder", page.inner_text("#gallery-info-fields"))
            self.assertIn("470", page.inner_text("#gallery-info-fields"))
            self.assertIn("Original file size", page.inner_text("#gallery-info-fields"))
            self.assertTrue(page.eval_on_selector("#gallery-info-content", "el => el.scrollWidth <= el.clientWidth"))
            self.assertEqual(page.locator("#gallery-info-pictures .shot-open").count(), 2)
            page.wait_for_function("document.querySelector('#gallery-info-image').naturalWidth === 1920")
            page.wait_for_function("document.querySelector('#gallery-info-pictures img').naturalWidth === 480")
            page.locator("#gallery-info-pictures .shot-open").last.click()
            page.wait_for_function("document.querySelector('#lightbox-image').naturalHeight === 200")
            self.assertEqual(page.inner_text("#lightbox-caption"), "Castle")
            self.assertEqual(page.inner_text("#lightbox-counter"), "2 / 2")
            page.keyboard.press("ArrowLeft")
            page.wait_for_function("document.querySelector('#lightbox-image').naturalHeight === 1080")
            page.keyboard.press("Escape")
            self.assertEqual(len(self.library.state()["entries"]), 1)
            self.assertIsNone(self.server.pending_import)
            for level in (1, 3):
                page.keyboard.press("Escape")
                page.evaluate("level => setDetail(level)", level)
                page.click(".gallery-card .card-visual")
                page.wait_for_selector("#gallery-info-fields")
                self.assertNotIn("470", page.inner_text("#gallery-info-fields"))
                self.assertNotIn("Original file size", page.inner_text("#gallery-info-fields"))
                self.assertIn("KB", page.inner_text("#gallery-info-preview"))
            page.click("#gallery-info-preview")
            page.click("#import-apply")
            page.click("#import-close")
            page.click('[data-gallery-kind="map"]')
            page.focus(".gallery-info")
            page.keyboard.press("Space")
            page.wait_for_selector("#detail-dialog #edit-labels")
            self.assertTrue(page.is_hidden("#gallery-info-dialog"))
            self.assertTrue(page.is_visible("#detail-dialog #install-button"))
            self.assertEqual(page.evaluate("currentItem().metadata.map_id"), 470)
            self.assertEqual(self.requested, ["catalog.json", "castle.zip"])
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_creator_lightbox_and_invalid_zip_after_refresh(self):
        from playwright.sync_api import sync_playwright
        self.publish_variant(fixtures.sample("Castle", author="Bungie", map_id=300), pictures=[fixtures.PNG])
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.set_default_timeout(8000)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            page.click('[data-gallery-category="map"]')
            page.click(".gallery-card .card-visual")
            page.wait_for_selector("#gallery-info-fields")
            self.assertNotIn("Bungie", page.inner_text("#gallery-info-fields"))
            page.click("#gallery-info-pictures .shot-open")
            page.wait_for_selector("#lightbox")
            broken = b"invalid WHFM archive"
            self.assets["castle.zip"] = broken
            self.map.update(size=len(broken), sha256=hashlib.sha256(broken).hexdigest())
            page.evaluate("loadGallery()")
            page.wait_for_selector("#gallery-info-dialog", state="hidden")
            page.wait_for_selector("#lightbox", state="hidden")
            self.assertEqual(page.text_content("#lightbox-counter"), "")
            self.assertEqual(page.text_content("#lightbox-caption"), "")
            page.click(".gallery-card .card-visual")
            page.wait_for_selector("#gallery-info-status.notice")
            self.assertIn("gallery ZIP", page.inner_text("#gallery-info-status"))
            self.assertNotIn("WHFM-Daten.zip", page.inner_text("#gallery-info-dialog"))
            self.assertIsNone(self.server.pending_import)
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_detail_late_reply_and_failed_download_keep_current_card(self):
        from playwright.sync_api import sync_playwright
        self.catalog.append(dict(self.map, id="large", name="Large", size=gallery.MAX_DETAIL + 1))
        self.library.archive_sources(list(self.library.sources))
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page()
            page.set_default_timeout(8000)
            held = []
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.route("**/api/gallery/detail", lambda route: held.append(route))
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            page.click("#gallery-connect")
            page.click('[data-gallery-category="map"]')
            with page.expect_request("**/api/gallery/detail"):
                page.evaluate("() => { window.firstDetail = showGalleryInfo('castle'); }")
            self.assertEqual(page.inner_text("#gallery-info-title"), "Castle")
            page.keyboard.press("Escape")
            page.click('[data-gallery-info="large"]')
            held[0].continue_()
            page.evaluate("window.firstDetail")
            self.assertEqual(page.inner_text("#gallery-info-title"), "Large")
            self.assertTrue(page.is_hidden("#gallery-info-fields"))
            self.assertTrue(page.is_hidden("#detail-dialog"))
            self.assertEqual(len(held), 1)
            page.keyboard.press("Escape")
            page.unroute("**/api/gallery/detail")
            page.route("**/api/gallery/detail", lambda route: route.abort())
            page.click('[data-gallery-info="castle"]')
            page.wait_for_selector("#gallery-info-status.notice")
            self.assertEqual(page.inner_text("#gallery-info-description"), "Friday")
            self.assertTrue(page.is_visible("#gallery-info-preview"))
            self.assertIsNone(self.server.pending_import)
            browser.close()

    @unittest.skipUnless(os.environ.get("WHFM_BROWSER_TESTS") == "1", "enable headless browser checks")
    def test_gallery_browser_opens_only_on_request_and_imports_a_single_variant(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            edge = Path(os.environ.get("WHFM_TEST_BROWSER", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))
            browser = pw.chromium.launch(headless=True, **({"executable_path":str(edge)} if edge.is_file() else {}))
            page = browser.new_page(viewport={"width":390, "height":800})
            page.set_default_timeout(7000)
            page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(self.url + "/") else route.abort())
            page.goto(self.url)
            page.click('[data-pack-view="gallery"]')
            self.assertEqual(self.requested, [])
            page.click("#gallery-connect")
            page.wait_for_selector('[data-gallery-category="map"]')
            self.assertEqual(self.requested, ["catalog.json"])
            for kind in ("gametype", "film", "pack"):
                self.assertTrue(page.is_hidden(f'[data-gallery-kind="{kind}"]'))
                self.assertEqual(page.locator(f'[data-gallery-category="{kind}"]').count(), 0)
            page.click('[data-gallery-kind="map"]')
            self.assertEqual(page.locator("[data-gallery-item]").count(), 1)
            self.assertEqual(page.locator("[data-gallery-kind=playlist]").count(), 0)
            page.fill("#pack-search", "absent")
            self.assertEqual(page.locator("[data-gallery-item]").count(), 0)
            page.fill("#pack-search", "castle")
            page.click("[data-gallery-item]")
            page.wait_for_selector("#import-apply")
            self.assertTrue(page.is_hidden("#share-dialog .tabs"))
            self.assertEqual(page.inner_text("#gallery-download-title"), "Download map")
            self.assertEqual(page.inner_text("#gallery-download-name"), "Castle")
            self.assertIn("New to your library", page.inner_text(".gallery-import-state"))
            self.assertTrue(page.is_visible("#import-preview .share-counts"))
            self.assertFalse(self.library.state()["entries"])
            page.click("#import-apply")
            page.click("#import-close")
            self.assertIn("Castle", page.inner_text("#grid"))
            self.assertEqual(self.requested, ["catalog.json", "castle.zip"])
            page.click('[data-gallery-kind="map"]')
            page.click("[data-gallery-item]")
            page.wait_for_selector(".gallery-import-state.known")
            self.assertEqual(page.locator("#import-preview .share-counts").count(), 0)
            self.assertTrue(page.is_hidden("#import-apply"))
            self.assertIn("Already in your library", page.inner_text("#import-preview"))
            self.assertEqual(page.inner_text("#import-cancel"), "Close")
            page.click("#import-cancel")
            page.click("#share-button")
            self.assertTrue(page.is_visible("#share-title"))
            self.assertTrue(page.is_visible("#share-dialog .tabs"))
            self.assertTrue(page.is_visible("#import-file"))
            browser.close()
