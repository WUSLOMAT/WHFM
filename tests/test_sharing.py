"""Round trips in isolated libraries. Markers in private state must never enter a data ZIP."""

import os
import subprocess
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.request import Request, urlopen
from zipfile import ZipFile

from PIL import Image

import test_workflow as fixtures
from whfm.library import Library, LibraryError


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class ShareTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-private-share-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc = self.root / "MCC"
        self.maps = self.mcc / "LocalFiles" / "PrivateProfileID" / "Halo3" / "Map"
        self.reclaimer = self.root / "Reclaimer"
        for folder in (self.maps, self.maps.parent / "GameType", self.maps.parent.parent / "HaloReach/Map",
                       self.mcc / "Temporary/UserContent/Halo3/Movie", self.reclaimer / "Maps", self.reclaimer / "Playlists"):
            folder.mkdir(parents=True)
        self.first = fixtures.sample("Castle", map_id=300, author="FileAuthor")
        self.second = fixtures.sample("Castle v2", map_id=300)
        (self.maps / "PrivateMapFile.mvar").write_bytes(self.first)
        (self.maps / "download.mvar").write_bytes(fixtures.download(self.first, 1))
        (self.maps / "second.mvar").write_bytes(self.second)
        (self.maps.parent / "GameType/PrivateModeFile.bin").write_bytes(fixtures.sample_gametype("My mode"))
        (self.maps.parent / "GameType/Other.bin").write_bytes(fixtures.sample_gametype("Other"))
        (self.maps.parent.parent / "HaloReach/Map/reach.mvar").write_bytes(fixtures.sample_game("HaloReach", name="Reach map"))
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").write_bytes(fixtures.sample_film("PrivateFilm"))
        (self.reclaimer / "Maps/PrivateMap.json").write_bytes(fixtures.reclaimer_map("PrivateMap", password="PrivateServer"))
        (self.reclaimer / "Playlists/Private.playlist.json").write_text('{"version":2,"name":"PrivateList","games":[]}')
        lib = self.library = Library(self.root / "sender")
        lib.save_settings({"mcc_root": str(self.mcc), "profile": "PrivateProfileID", "reclaimer_root": str(self.reclaimer),
                           "archive_root": str(self.root / "sender-library"), "show_ratings": True, "half_stars": True,
                           "keep_originals": True, "never_lookup": True})
        sources = list(lib.sources.values())
        sources.sort(key=lambda s: s["filename"] != "PrivateMapFile.mvar")
        lib.archive_sources([s["id"] for s in sources])
        lib.transfer.thread.join(10)
        state = lib.state()
        self.ids = {e["metadata"]["name"]: e["id"] for e in state["entries"]}
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        lib.edit_entry(a, {"display_name": "PrivateAlias", "creator": "PrivateCreator", "notes": "PrivateNote"})
        lib.rate_entry(a, 7)
        lib.label_entries([a, b], name="Friday", as_list=True)
        lib.label_entries([b], name="Other list", as_list=True)
        folder = lib.create_folder("map", "Forts", "PrivateDescription", "green")["folder_id"]
        lib.move_to_folder([a], folder)
        lib.create_folder("map", "PrivateUnused")
        self.photo = fixtures.picture((1300, 900)) + b"PrivatePhoto"
        lib.add_screenshot(a, "PrivatePhotoName.png", self.photo)
        lib.edit_folder(folder, "Forts", "PrivateDescription", "green", cover=lib.convert_folder_cover(self.photo))
        group = lib.change_versions("assign", entry_ids=[a, b], name="Castle versions")["version_groups"][0]
        lib.change_versions("update", group_id=group["id"], changes={b: {"parent_id": [None, a], "designation": ["", "v2"]}})
        lib.scan_result["profile_names"] = {"PrivateProfileID": "PrivateGamertag"}
        with lib.db() as db:
            db.execute("INSERT INTO creator_names(xuid, gamertag) VALUES ('0009123400001234', 'PrivateCache')")

    def export(self, types=(), **kwargs):
        from whfm import sharing
        package = sharing.prepare(self.library, list(types), **kwargs)
        self.addCleanup(package.close)
        return package

    def data_zip(self, package):
        package.file.seek(0)
        data = package.file.read()
        self.assertEqual(len(data), package.preview["data_size"])
        return data

    def test_a_pack_names_its_file(self):
        from contextlib import closing
        from whfm import sharing
        for name, part in (("Halo 3 OG", "-Halo-3-OG"), ("Best: 1/2 <new>.", "-Best-1-2-new"), ("Карты №1", "-Карты-№1"), ("x" * 80, "-" + "x" * 60), ("?", "")):
            with closing(sharing.prepare(self.library, selection=[self.ids["Castle"]], pack={"name": name})) as package:
                self.assertEqual(package.filename, f"WHFM-Pack{part}-v1.zip")
        self.assertEqual([sharing.in_filename(name) for name in ("a\u202eexe", "a\tb\x7f", " .. ")], ["a-exe", "a-b", ""])
        server, url, post = self.sharing_server()
        for name, header in (("Halo 3", 'attachment; filename="WHFM-Pack-Halo-3-v1.zip"'),
                             ("Карты", "attachment; filename=\"WHFM.zip\"; filename*=UTF-8''WHFM-Pack-%D0%9A%D0%B0%D1%80%D1%82%D1%8B-v1.zip")):
            preview = post("export/preview", selection=[self.ids["Castle"]], pack={"name": name})
            link = post("export/link", id=preview["id"])
            with urlopen(url + link["url"]) as response:
                self.assertEqual(response.headers["Content-Disposition"], header)

    def test_export_never_includes_a_disputed_cover_from_memory_or_catalog(self):
        from unittest.mock import patch
        from whfm import sharing
        lib = self.library
        folder = next(f for f in lib.state()["folders"] if f["name"] == "Forts")
        name = f"folder-images/{folder['cover_id']}.webp"
        path = lib.archive / name
        path.write_bytes(lib.convert_folder_cover(fixtures.picture((111, 172))))
        selection = [self.ids["Castle"]]
        cache = {}
        self.assertEqual(self.export(selection=selection, cache=cache).preview["pictures"], 2)
        read = sharing.read_file
        for memory in (True, False):
            if memory:
                lib.unverified_import_images.add(path)
            else:
                lib.unverified_import_images.clear()
                with lib.db() as db:
                    db.execute("INSERT INTO unverified_images VALUES (?)", (name,))
            with patch.object(sharing, "read_file", wraps=read) as access:
                package = self.export(selection=selection, cache=cache)
            self.assertFalse(any(call.args[1] == name for call in access.call_args_list))
            self.assertIn({"name":"Forts", "reason":"picture"}, package.preview["skipped"])
            self.assertEqual(package.preview["pictures"], 1)
            with ZipFile(BytesIO(self.data_zip(package))) as data:
                manifest = json.loads(data.read("manifest.json"))
                self.assertIsNone(manifest["folders"][0]["cover"])
                self.assertNotIn(path.read_bytes(), [data.read(n) for n in data.namelist()])

    def test_export_omits_all_pictures_if_protected_names_cannot_be_read(self):
        from unittest.mock import patch
        for failure in ({"return_value":None}, {"side_effect":PermissionError("locked")}):
            with patch.object(self.library, "protected_image_paths", **failure):
                package = self.export(selection=[self.ids["Castle"]])
            self.assertEqual(package.preview["pictures"], 0)
            self.assertCountEqual([row["name"] for row in package.preview["skipped"]], ["Castle", "Forts"])
            self.assertEqual(package.preview["maps"], 1)
            with ZipFile(BytesIO(self.data_zip(package))) as data:
                self.assertFalse(any(name.startswith("pictures/") for name in data.namelist()))

    def test_new_picture_protection_expires_prepared_and_linked_exports(self):
        from urllib.error import HTTPError
        server, url, post = self.sharing_server()
        lib = self.library
        folder = next(f for f in lib.state()["folders"] if f["name"] == "Forts")
        path = lib.archive / "folder-images" / (folder["cover_id"] + ".webp")
        for linked in (False, True):
            lib.unverified_import_images.clear()
            preview = post("export/preview", selection=[self.ids["Castle"]])
            self.assertEqual(preview["pictures"], 2)
            if linked:
                link = post("export/link", id=preview["id"])["url"]
            lib.unverified_import_images.add(path)
            with self.assertRaises(HTTPError) as caught:
                if linked:
                    urlopen(url + link, timeout=5).close()
                else:
                    post("export/link", id=preview["id"])
            with caught.exception as response:
                self.assertEqual(json.load(response)["error"], "export_expired")

    def test_hotfix_large_variant_is_named_as_too_large_instead_of_missing(self):
        from whfm import sharing
        key = self.ids["Castle v2"]
        row = next(e for e in self.library.state()["entries"] if e["id"] == key)["originals"][0]
        path = Path(row["path"])
        with path.open("ab") as file:
            file.truncate(sharing.MAX_ORIGINAL + 1)
        raw = hashlib.sha256(path.read_bytes()).hexdigest()
        with self.library.db() as db:
            db.execute("UPDATE originals SET raw_digest = ? WHERE entry_id = ?", (raw, key))
        result = self.export(selection=[key]).preview
        self.assertEqual(result["skipped"][0]["reason"], "too_large")
        self.assertEqual(result["maps"], 0)

    def test_patch_export_discards_disproved_hash_and_recognizes_restored_map(self):
        lib, key = self.library, self.ids["Castle v2"]
        original = next(e for e in lib.scan()["entries"] if e["id"] == key)["originals"][0]
        path = Path(original["path"])
        stamp = path.stat().st_mtime_ns
        path.write_bytes(self.second[:-1] + bytes([self.second[-1] ^ 1]))
        os.utime(path, ns=(stamp, stamp))
        self.assertEqual(self.export(selection=[key]).preview["skipped"][0]["reason"], "damaged")
        self.assertFalse(next(e for e in lib.scan()["entries"] if e["id"] == key)["originals"][0]["present"])
        path.write_bytes(self.second)
        self.assertEqual(self.export(selection=[key]).preview["maps"], 1)
        self.assertTrue(next(e for e in lib.state()["entries"] if e["id"] == key)["originals"][0]["present"])

    def test_service_repaired_film_can_be_exported_without_another_scan(self):
        lib = self.library
        key = self.ids["PrivateFilm"]
        with lib.db() as db:
            path = lib.archive / lib.original_for(db, key, "mcc")["relative_path"]
        data = path.read_bytes()
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        lib.scan()
        self.assertEqual(self.export(selection=[key]).preview["skipped"][0]["reason"], "damaged")
        path.write_bytes(data)
        preview = self.export(selection=[key]).preview
        self.assertEqual((preview["films"], preview["skipped"]), (1, []))
        entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
        self.assertTrue(entry["originals"][0]["present"])

    def test_service_known_mcc_name_beats_the_generated_name_after_import_and_repair(self):
        from whfm.importing import Import
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        entry, = Import(lib, str(lib.archive), payload).apply()["entries"]
        lib.scan()
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").unlink()
        Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
        lib.scan()
        Import(lib, str(lib.archive), payload).apply()
        with lib.db() as db:
            self.assertEqual(lib.film_for(db, entry["id"], "mcc")[2], "movie.mov")

    def test_recovery_orphaned_backup_is_removed_only_when_still_the_damaged_file(self):
        from whfm import importing
        lib = self.library
        payload = self.data_zip(self.export(selection=[self.ids["Castle v2"]]))
        with lib.db() as db:
            path = lib.archive / lib.original_for(db, self.ids["Castle v2"], "mcc")["relative_path"]
        path.write_bytes(b"damaged")
        plan = importing.Import(lib, str(lib.archive), payload)
        with fixtures.blocked_removal(lambda path: path.suffix == ".old"):
            self.assertTrue(plan.apply()["import_cleanup"])
        folder, = lib.archive.glob(".whfm-import-*")
        backup = folder / "0.old"
        self.assertEqual(backup.read_bytes(), b"damaged")
        lib.delete_entries([self.ids["Castle v2"]])
        lib.open_archive()
        self.assertFalse(folder.exists())

    def test_recovery_export_preview_identifies_the_parent_version(self):
        lib = self.library
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        group, = lib.state()["version_groups"]
        lib.change_versions("update", group_id=group["id"], changes={a: {"designation": ["", "Alpha-1"]}})
        preview = self.export(selection=[a, b]).preview
        second = next(item for item in preview["items"] if item["name"] == "Castle v2")
        self.assertEqual(second["parent"], "Alpha-1 · Castle")

    def test_recovery_export_ratings_and_picture_names_follow_the_actual_package(self):
        from whfm import sharing
        lib = self.library
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        options = {**sharing.OPTIONS, "ratings": True}
        preview = self.export(selection=[a, b], options=options).preview
        self.assertEqual(preview["names"]["ratings"], ["Castle"])
        self.assertCountEqual(preview["names"]["pictures"], ["Castle", "Forts"])
        with lib.db() as db:
            (lib.archive / lib.original_for(db, a, "mcc")["relative_path"]).unlink()
        preview = self.export(selection=[a, b], options=options).preview
        self.assertEqual(preview["names"]["ratings"], [])
        self.assertEqual(preview["names"]["pictures"], [])
        self.assertTrue(preview["skipped"])

    def reclaimer_film_repair(self):
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").unlink()
        source = self.reclaimer / "Films" / "recording.film"
        source.parent.mkdir()
        source.write_bytes(fixtures.sample_film("PrivateFilm"))
        source_id = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(source))
        lib.archive_sources([source_id])
        lib.transfer.thread.join(10)
        before, = lib.state()["entries"]
        path = Path(before["originals"][0]["path"])
        path.write_bytes(b"damaged")
        return lib, before["id"], path, payload

    def test_recovery_reclaimer_film_without_mcc_name_uses_the_checksum_after_import(self):
        from whfm.importing import Import
        lib, key, path, payload = self.reclaimer_film_repair()
        Import(lib, str(lib.archive), payload).apply()
        (self.reclaimer / "Films" / "recording.film").unlink()
        lib.scan()
        with lib.db() as db:
            self.assertEqual(lib.film_for(db, key, "mcc")[2], path.stem + ".mov")
            self.assertEqual(lib.film_for(db, key, "reclaimer")[2], "recording.film")

    def test_recovery_import_does_not_offer_mcc_when_the_repair_is_blocked(self):
        from whfm.importing import Import
        lib, key, path, payload = self.reclaimer_film_repair()
        path.with_suffix(".mov").write_bytes(b"foreign")
        plan = Import(lib, str(lib.archive), payload)
        self.assertEqual(plan.preview["conflicts"], [{"name": "PrivateFilm", "field": "original",
                                                       "path": str(path.with_suffix(".mov"))}])
        self.assertEqual(plan.preview["mcc_films"], [])
        self.assertFalse(plan.changes)
        entry, = plan.apply()["entries"]
        self.assertEqual(entry["places"], ["reclaimer"])

    def test_patch_import_restart_removes_an_empty_staging_directory(self):
        lib = self.library
        empty = lib.archive / (".whfm-import-" + "7" * 32)
        empty.mkdir()
        lib.open_archive()
        self.assertFalse(empty.exists())

    def test_patch_import_of_a_film_already_seen_in_both_places_is_a_noop(self):
        from whfm.importing import Import
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        source = self.reclaimer / "Films" / "recording.film"
        source.parent.mkdir()
        source.write_bytes(fixtures.sample_film("PrivateFilm"))
        for path in (source, self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov"):
            item = next(s for s in lib.scan()["sources"] if s["path"] == str(path))
            lib.archive_sources([item["id"]])
            lib.transfer.thread.join(10)
        self.assertEqual(lib.state()["entries"][0]["places"], ["mcc", "reclaimer"])
        self.assertFalse(Import(lib, str(lib.archive), payload).changes)

    def test_patch_import_fills_a_missing_raw_file_beside_a_whole_download(self):
        from whfm.importing import Import
        lib = self.library
        key = self.ids["Castle v2"]
        data = self.data_zip(self.export(selection=[key]))
        with lib.db() as db:
            path = lib.archive / lib.original_for(db, key, "mcc")["relative_path"]
            download = fixtures.download(self.second, 8)
            sha = hashlib.sha256(download).hexdigest()
            relative = f"files/{key}/{sha}.mvar"
            (lib.archive / relative).write_bytes(download)
            db.execute("INSERT INTO originals VALUES (?, ?, ?, ?, NULL)", (key, sha, relative, "other.mvar"))
        path.unlink()
        plan = Import(lib, str(lib.archive), data)
        self.assertEqual(plan.preview["repairs"], ["Castle v2"])
        plan.apply()
        self.assertEqual(path.read_bytes(), self.second)
        self.assertEqual((lib.archive / relative).read_bytes(), download)
        self.assertFalse(Import(lib, str(lib.archive), data).changes)

    def test_patch_import_keeps_the_local_mcc_film_name(self):
        from whfm.importing import Import
        lib, key = self.library, self.ids["PrivateFilm"]
        data = self.data_zip(self.export(selection=[key]))
        with lib.db() as db:
            row = lib.original_for(db, key, "mcc")
        (lib.archive / row["relative_path"]).write_bytes(b"damaged")
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").unlink()
        lib.scan()
        Import(lib, str(lib.archive), data).apply()
        with lib.db() as db:
            self.assertEqual(lib.film_for(db, key, "mcc")[2], "movie.mov")

    def test_patch_import_one_version_has_no_order_conflict(self):
        from whfm.importing import Import
        lib = self.library
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        group, = lib.state()["version_groups"]
        lib.change_versions("update", group_id=group["id"], changes={}, order=[None, [a, b]])
        data = self.data_zip(self.export(selection=[a]))
        self.assertFalse(Import(lib, str(lib.archive), data).preview["conflicts"])

    def test_patch_import_cleans_a_verified_duplicate_backup_after_interruption(self):
        from contextlib import ExitStack
        from whfm import importing
        lib, key = self.library, self.ids["Castle v2"]
        payload = self.data_zip(self.export(selection=[key]))
        with lib.db() as db:
            target = lib.archive / lib.original_for(db, key, "mcc")["relative_path"]
        target.write_bytes(b"?" + self.second[1:])  # unrecognizable damage of the same size
        old_stamp = target.stat().st_mtime_ns
        plan = importing.Import(lib, str(lib.archive), payload)
        stage = importing.Staging(lib.archive, ExitStack(), repairs=plan.repairs)
        for relative, name in plan.writes.items():
            importing.write(lib.archive, relative, plan.files[name], stage)
        stage.remember_destinations()
        target.write_bytes(self.second)
        os.utime(target, ns=(old_stamp, old_stamp))
        target.rename(stage.folder / "0.old")
        stage.ready[0][0].rename(target)
        lib.open_archive()
        self.assertEqual(target.read_bytes(), self.second)
        self.assertFalse(stage.folder.exists())

    def test_patch_import_refuses_a_same_size_repair_after_staging(self):
        from unittest.mock import patch
        from whfm import importing
        lib, key = self.library, self.ids["Castle v2"]
        payload = self.data_zip(self.export(selection=[key]))
        with lib.db() as db:
            target = lib.archive / lib.original_for(db, key, "mcc")["relative_path"]
        target.write_bytes(b"?" + self.second[1:])  # unrecognizable damage of the same size
        before = target.stat()
        plan = importing.Import(lib, str(lib.archive), payload)
        publish = importing.Staging.publish

        def restored(stage, stack):
            target.write_bytes(self.second)
            os.utime(target, ns=(before.st_mtime_ns, before.st_mtime_ns))
            return publish(stage, stack)

        with patch.object(importing.Staging, "publish", restored), self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()
        self.assertEqual(target.stat().st_ino, before.st_ino)
        self.assertEqual(target.read_bytes(), self.second)
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_patch_export_shows_the_three_shared_settings(self):
        lib = self.library
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        group, = lib.state()["version_groups"]
        lib.change_versions("update", group_id=group["id"], changes={}, order=[None, [a, b]])
        folder = next(f for f in lib.state()["folders"] if f["name"] == "Forts")
        lib.edit_folder(folder["id"], "Forts", games=["Halo3", "HaloReach"])
        lib.label_entries([a,b], name="Tag")
        items = {item["name"]: item for item in self.export(selection=[a,b]).preview["items"]}
        self.assertEqual(items["Castle"]["folder_games"], ["Halo3", "HaloReach"])
        self.assertEqual(items["Castle"]["plain_labels"], ["Tag"])
        self.assertEqual([items[name]["position"] for name in ("Castle", "Castle v2")], [1, 2])

    def test_patch_export_limits_label_count_like_the_package_reader(self):
        from whfm import sharing
        from unittest.mock import patch
        lib = self.library
        for n in range(2):
            lib.label_entries([self.ids["Castle v2"]], name=f"Extra {n}")
        with patch.object(sharing, "MAX_FILES", 3), self.assertRaisesRegex(LibraryError, "share_size"):
            self.export(selection=[self.ids["Castle v2"]])

    def test_patch_two_pending_download_links_are_independent(self):
        server, url, post = self.sharing_server()
        links = []
        for name in ("Castle v2", "PrivateFilm"):
            preview = post("export/preview", selection=[self.ids[name]])
            links.append(post("export/link", id=preview["id"])["url"])
        for link, kind in zip(links, ["map", "film"]):
            with urlopen(url + link, timeout=5) as response, ZipFile(BytesIO(response.read())) as data:
                self.assertEqual(json.loads(data.read("manifest.json"))["entries"][0]["kind"], kind)

    def test_patch_legacy_post_download_is_retired(self):
        from urllib.error import HTTPError
        server, url, post = self.sharing_server()
        preview = post("export/preview", selection=[self.ids["Castle v2"]])
        req = Request(url + "/api/export/download", json.dumps({"archive": str(self.library.archive), "id":preview["id"]}).encode(),
                      {"Content-Type":"application/json"})
        with self.assertRaises(HTTPError) as error, urlopen(req, timeout=5):
            pass
        error.exception.close()
        post("export/discard", id=preview["id"])
        self.assertIsNone(server.export)

    def test_patch_get_responses_never_write_under_the_library_lock(self):
        from unittest.mock import patch
        from whfm.server import Handler
        server, url, post = self.sharing_server()
        state = self.library.state()
        image = next(e for e in state["entries"] if e["screenshots"])["screenshots"][0]["id"]
        cover = next(f["cover_id"] for f in state["folders"] if f["cover_id"])
        original, locked = Handler.send_response, []

        def observe(handler, *args, **kwargs):
            if server.library_lock._is_owned():
                locked.append(handler.path)
            return original(handler, *args, **kwargs)

        with patch.object(Handler, "send_response", observe):
            for path in ("/api/state", "/api/image/" + image, "/api/folder-image/" + cover):
                with urlopen(url + path, timeout=5) as response:
                    response.read()
        self.assertEqual(locked, [])

    def test_patch_status_and_static_resources_do_not_take_the_library_lock(self):
        from unittest.mock import patch
        server, url, post = self.sharing_server()
        with patch.object(server, "library_lock") as lock:
            for path in ("/styles.css", "/api/health", "/api/creators/status", "/api/screenshots/status", "/api/transfer/status"):
                with urlopen(url + path, timeout=5) as response:
                    response.read()
        lock.__enter__.assert_not_called()

    def test_import_never_reverses_local_manual_order_for_an_incoming_parent(self):
        from whfm.importing import Import
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        lib = self.recipient()
        root = str(lib.archive)
        data = self.data_zip(self.export(selection=[a, b]))
        result = Import(lib, root, data).apply()
        ids = {e["metadata"]["name"]: e["id"] for e in result["entries"]}
        parent, child = ids["Castle"], ids["Castle v2"]
        group, = result["version_groups"]
        lib.change_versions("update", group_id=group["id"], order=[None, [child, parent]],
                            changes={child: {"parent_id": [parent, None]}})
        pending = Import(lib, root, data)
        self.assertEqual({row["field"] for row in pending.preview["conflicts"]}, {"order", "parent"})
        self.assertFalse(pending.changes)
        current, = lib.state()["version_groups"]
        self.assertEqual([m["entry_id"] for m in sorted(current["members"], key=lambda m: m["position"])], [child, parent])
        self.assertFalse(any(m["parent_id"] for m in current["members"]))

    def test_import_extends_local_manual_order_in_ancestry_order(self):
        from whfm.importing import Import
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        lib = self.recipient()
        root = str(lib.archive)
        state = Import(lib, root, self.data_zip(self.export(selection=[a]))).apply()
        first = state["entries"][0]["id"]
        group, = state["version_groups"]
        lib.change_versions("update", group_id=group["id"], order=[None, [first]], changes={})
        (self.maps / "next.mvar").write_bytes(fixtures.sample("Castle v3"))
        source = next(s for s in self.library.scan()["sources"] if s["filename"] == "next.mvar")
        third = self.library.archive_sources([source["id"]])["entry_ids"][0]
        sender, = self.library.state()["version_groups"]
        self.library.change_versions("assign", group_id=sender["id"], entry_ids=[third])
        self.library.change_versions("update", group_id=sender["id"], changes={
            third: {"parent_id": [None, a]}, b: {"parent_id": [a, third]}})
        payload = self.data_zip(self.export(selection=[a, b, third]))
        plan = Import(lib, root, payload)
        self.assertNotIn("parent", [item["field"] for item in plan.preview["conflicts"]])
        state = plan.apply()
        names = {e["id"]:e["metadata"]["name"] for e in state["entries"]}
        ordered = sorted(state["version_groups"][0]["members"], key=lambda m: m["position"])
        self.assertEqual([names[m["entry_id"]] for m in ordered], ["Castle", "Castle v3", "Castle v2"])
        self.assertEqual([m["parent_id"] for m in ordered], [None, first, ordered[1]["entry_id"]])
        self.assertFalse(Import(lib, root, payload).changes)

    def test_import_preserves_preexisting_members_when_creating_a_restricted_folder(self):
        from whfm.importing import Import
        lib = self.recipient()
        root = str(lib.archive)
        folder = next(f for f in self.library.state()["folders"] if f["name"] == "Forts")
        self.library.edit_folder(folder["id"], "Forts", games=["HaloReach"])
        data = self.data_zip(self.export(selection=[self.ids["Castle"]]))
        plan = Import(lib, root, data)
        self.assertFalse(plan.preview["conflicts"])
        state = plan.apply()
        imported, = state["folders"]
        self.assertEqual(imported["games"], ["HaloReach"])
        self.assertEqual(state["entries"][0]["folder_id"], imported["id"])
        self.assertFalse(Import(lib, root, data).changes)
        lib.move_to_folder([state["entries"][0]["id"]], None)
        self.assertIn({"name":"Castle", "field":"folder"}, Import(lib, root, data).preview["conflicts"])

    def test_share_format3_only_for_selected_features_and_partial_order(self):
        from whfm import sharing, importing
        lib = self.library
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        group, = lib.state()["version_groups"]
        lib.change_versions("update", group_id=group["id"], changes={}, order=[None, [a, b]])
        folder, = [f for f in lib.state()["folders"] if f["name"] == "Forts"]
        lib.edit_folder(folder["id"], "Forts", games=["Halo3", "HaloReach"])
        lib.label_entries([a, b], name="Tag")
        no_meta = {**sharing.OPTIONS, "folders": False, "labels": False, "groups": False, "large": False}
        for field in ("folders", "labels", "groups"):
            package = self.export(selection=[a, b], options={**no_meta, field: True})
            self.assertEqual(package.preview["format"], 3, field)
        self.assertEqual(self.export(selection=[a], options=no_meta).preview["format"], 1)
        self.assertEqual(self.export(selection=[a, self.ids["PrivateFilm"]], options=no_meta).preview["format"], 2)
        self.assertEqual(self.export(selection=[self.ids["Reach map"]]).preview["format"], 1)
        self.assertEqual(self.export(selection=[b], options={**no_meta, "groups":True}).preview["format"], 1)
        partial = self.data_zip(self.export(selection=[b]))
        with ZipFile(BytesIO(partial)) as data:
            row, = json.loads(data.read("manifest.json"))["groups"]
            self.assertNotIn("order", row)
            self.assertIsNone(row["entries"][0]["parent"])
        self.assertEqual(self.export(selection=[a, b, self.ids["PrivateFilm"]]).preview["format"], 6)
        package = self.export(selection=[a, b, self.ids["PrivateFilm"]], options={**sharing.OPTIONS, "large": False})
        self.assertEqual(package.preview["format"], 3)
        payload = self.data_zip(package)
        with ZipFile(BytesIO(payload)) as data:
            manifest = json.loads(data.read("manifest.json"))
            self.assertEqual(manifest["format"], 3)
            self.assertEqual(manifest["folders"][0]["games"], ["Halo3", "HaloReach"])
            self.assertFalse(next(l["as_list"] for l in manifest["labels"] if l["name"] == "Tag"))
            self.assertNotIn(a, json.dumps(manifest))
        recipient = self.recipient()
        root = str(recipient.archive)
        result = importing.Import(recipient, root, payload).apply()
        names = {e["id"]:e["metadata"]["name"] for e in result["entries"]}
        members = sorted(result["version_groups"][0]["members"], key=lambda v: v["position"])
        self.assertEqual([names[m["entry_id"]] for m in members], ["Castle", "Castle v2"])
        self.assertEqual(members[1]["parent_id"], members[0]["entry_id"])
        self.assertEqual(result["folders"][0]["games"], ["Halo3", "HaloReach"])
        self.assertEqual({l["name"]:l["as_list"] for l in result["labels"]}, {"Friday":True, "Other list":True, "Tag":False})
        again = importing.Import(recipient, root, payload)
        self.assertFalse(again.changes)
        self.assertFalse(again.preview["conflicts"])
        recipient.edit_folder(result["folders"][0]["id"], "Forts", games=["Halo4"])
        recipient.edit_label(next(l["id"] for l in result["labels"] if l["name"] == "Tag"), as_list=True)
        recipient.change_versions("update", group_id=result["version_groups"][0]["id"], changes={},
                                  order=[[m["entry_id"] for m in members], None])
        again = importing.Import(recipient, root, payload)
        self.assertFalse(again.changes)
        self.assertEqual({c["field"] for c in again.preview["conflicts"]}, {"games", "list", "order"})

    def test_share_respects_local_folder_games_and_list_setting_for_legacy_package(self):
        from whfm.importing import Import
        lib = self.recipient()
        key = lib.create_folder("map", "Forts", games=["HaloReach"])["folder_id"]
        with lib.db() as db:
            db.execute("INSERT INTO labels VALUES ('local', 'Friday', '2020')")
            db.execute("INSERT INTO plain_labels VALUES ('local')")
        data = self.data_zip(self.export(selection=[self.ids["Castle"]]))
        plan = Import(lib, str(lib.archive), data)
        self.assertEqual({c["field"] for c in plan.preview["conflicts"]}, {"games", "list", "folder"})
        state = plan.apply()
        self.assertEqual(state["folders"][0]["id"], key)
        self.assertEqual(state["folders"][0]["games"], ["HaloReach"])
        self.assertIsNone(state["entries"][0]["folder_id"])
        self.assertFalse(state["labels"][0]["as_list"])

    def test_folder_games_keep_old_members_and_refuse_a_mixed_move(self):
        lib = self.library
        halo, reach = self.ids["Castle v2"], self.ids["Reach map"]
        create = lib.create_folder("map", "Local")
        key = create["folder_id"]
        folder = lambda: next(f for f in lib.state()["folders"] if f["id"] == key)
        self.assertEqual(folder()["games"], [])
        lib.move_to_folder([halo], key)
        lib.edit_folder(key, "Local", games=["HaloReach"])
        self.assertEqual(folder()["games"], ["HaloReach"])
        assignments = lambda: {e["id"]: e["folder_id"] for e in lib.state()["entries"]}
        self.assertEqual(assignments()[halo], key)
        before = assignments()
        with self.assertRaisesRegex(LibraryError, "folder_game"):
            lib.move_to_folder([reach, self.ids["Castle"]], key)
        self.assertEqual(assignments(), before)
        for invalid in ("Halo3", ["Halo3", "Halo3"], [None], ["unknown"], ["Halo2"]):
            with self.assertRaises(LibraryError):
                lib.edit_folder(key, "Changed", games=invalid)
        lib.edit_folder(key, "Local", cover=lib.convert_folder_cover(self.photo))
        self.assertEqual(folder()["games"], ["HaloReach"])
        lib.move_to_folder([reach], key)
        lib.move_to_folder([halo], None)
        with self.assertRaisesRegex(LibraryError, "folder_game"):
            lib.move_to_folder([halo], key)
        lib.edit_folder(key, "Local", games=[])
        lib.move_to_folder([reach, halo], key)
        lib.delete_folder(key)
        with lib.db() as db:
            self.assertFalse(db.execute("SELECT * FROM folder_games WHERE folder_id=?", (key,)).fetchall())

    def test_import_includes_missing_original_in_repair_notice(self):
        from whfm.importing import Import
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        entry, = Import(lib, str(lib.archive), payload).apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        target.unlink()
        plan = Import(lib, str(lib.archive), payload)
        self.assertEqual(plan.preview["repairs"], ["PrivateFilm"])
        plan.apply()
        self.assertTrue(target.is_file())
        self.assertFalse(Import(lib, str(lib.archive), payload).preview["repairs"])

    def test_import_repair_recovers_before_and_after_the_final_rename(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["Castle v2"]]))
        root = lib.archive
        entry, = importing.Import(lib, str(root), payload).apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        for published in (False, True):
            target.write_bytes(b"damaged")
            plan = importing.Import(lib, str(root), payload)
            stage = importing.Staging(root, ExitStack(), repairs=plan.repairs)
            for relative, name in plan.writes.items():
                importing.write(root, relative, plan.files[name], stage)
            stage.remember_destinations()
            if published:
                stage.publish(ExitStack())
            else:
                target.rename(stage.folder / "0.old")  # interrupted before publishing the replacement
            lib.open_archive()
            self.assertFalse(stage.folder.exists())
            self.assertEqual(target.read_bytes(), self.second)

    def test_recovery_does_not_remove_an_unrelated_backup_after_deletion(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.library
        key = self.ids["Castle v2"]
        payload = self.data_zip(self.export(selection=[key]))
        with lib.db() as db:
            target = lib.archive / lib.original_for(db, key, "mcc")["relative_path"]
        target.write_bytes(b"damaged")
        plan = importing.Import(lib, str(lib.archive), payload)
        stage = importing.Staging(lib.archive, ExitStack(), repairs=plan.repairs)
        for relative, name in plan.writes.items():
            importing.write(lib.archive, relative, plan.files[name], stage)
        stage.remember_destinations()
        stage.publish(ExitStack())
        backup = stage.folder / "0.old"
        other = self.root / "other"
        other.write_bytes(b"damaged")
        other.replace(backup)
        lib.delete_entries([key])
        lib.open_archive()
        self.assertEqual(backup.read_bytes(), b"damaged")
        self.assertTrue((stage.folder / "import.whfm").is_file())

    def test_import_repair_wins_race_with_reclaimer_rearchive_of_same_entry(self):
        from unittest.mock import patch
        from whfm import importing, library
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").unlink()
        source = self.reclaimer / "Films" / "again.film"
        source.parent.mkdir()
        source.write_bytes(fixtures.sample_film("PrivateFilm"))
        film = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(source))
        lib.archive_sources([film])
        lib.transfer.thread.join(10)
        before, = lib.state()["entries"]
        Path(before["originals"][0]["path"]).unlink()
        plan = importing.Import(lib, str(lib.archive), payload)
        copied, resume = threading.Event(), threading.Event()
        real = library.copy_file

        def paused(*args):
            result = real(*args)
            copied.set()
            resume.wait(10)
            return result

        with patch.object(library, "copy_file", paused):
            try:
                lib.archive_sources([film])
                self.assertTrue(copied.wait(5))
                plan.apply()
            finally:
                resume.set()
                lib.transfer.thread.join(10)
        entry, = lib.state()["entries"]
        self.assertEqual(entry["id"], before["id"])
        self.assertEqual(entry["places"], ["mcc", "reclaimer"])
        self.assertEqual(list((lib.archive / "files" / entry["id"]).iterdir()), [Path(entry["originals"][0]["path"])])
        self.assertFalse(lib.transfer.snapshot()["error"])

    def test_import_cancellation_stops_inside_known_local_film(self):
        from unittest.mock import patch
        from whfm import importing, sharing
        lib = self.library
        movie = self.mcc / "Temporary/UserContent/Halo3/Movie/long.mov"
        movie.write_bytes(fixtures.sample_film("Long", data=b"x" * (sharing.CHUNK * 3)))
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["filename"] == "long.mov"])
        lib.transfer.thread.join(10)
        entry = next(e for e in lib.state()["entries"] if e["metadata"]["name"] == "Long")
        original = Path(entry["originals"][0]["path"])
        payload = self.data_zip(self.export(selection=[entry["id"]]))
        reads = []
        real = Path.open

        def check():
            if reads:
                raise LibraryError("import_expired")

        def opened(path, *args, **kwargs):
            stream = real(path, *args, **kwargs)
            if path == original:
                read = stream.read

                def tracked(size):
                    reads.append(size)
                    return read(size)
                stream.read = tracked
            return stream

        with patch.object(Path, "open", opened), self.assertRaisesRegex(LibraryError, "import_expired"):
            importing.Import(lib, str(lib.archive), payload, check=check)
        self.assertEqual(reads, [sharing.CHUNK])

    def test_import_repair_removes_damaged_other_suffix_and_keeps_mcc_target(self):
        from whfm.importing import Import
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        entry, = Import(lib, str(lib.archive), payload).apply()["entries"]
        movie = Path(entry["originals"][0]["path"])
        movie.write_bytes(b"damaged")
        source = self.reclaimer / "Films" / "again.film"
        source.parent.mkdir()
        source.write_bytes(fixtures.sample_film("PrivateFilm"))
        film = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(source))
        lib.archive_sources([film])
        lib.transfer.thread.join(10)
        repaired, = lib.state()["entries"]
        archived = Path(repaired["originals"][0]["path"])
        self.assertEqual(archived.read_bytes(), source.read_bytes())
        self.assertFalse(movie.exists())
        self.assertEqual(repaired["places"], ["mcc", "reclaimer"])
        archived.write_bytes(b"broken again")
        plan = Import(lib, str(lib.archive), payload)
        self.assertEqual(plan.preview["repairs"], ["PrivateFilm"])
        imported, = plan.apply()["entries"]
        self.assertTrue(imported["originals"][0]["present"])
        self.assertEqual(imported["places"], ["mcc", "reclaimer"])
        self.assertFalse(archived.exists())
        self.assertEqual(movie.read_bytes(), source.read_bytes())
        # If something else re-creates the old file before cleanup it no longer belongs to this repair.
        from whfm.transfer import file_identity, remove_damaged_film
        archived.write_bytes(b"damaged")
        identity = file_identity(archived)
        archived.write_bytes(b"other content")
        remove_damaged_film(archived, identity, hashlib.sha256(b"damaged").hexdigest(), movie, movie.stem)
        self.assertEqual(archived.read_bytes(), b"other content")

    def test_import_repairs_only_confirmed_damaged_originals_and_rolls_back(self):
        from unittest.mock import patch
        from whfm.importing import Import, Staging
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids[n] for n in ("PrivateFilm", "Castle v2", "My mode")]))
        root = str(lib.archive)
        entries = Import(lib, root, payload).apply()["entries"]
        expected = {}
        for entry in entries:
            path = Path(entry["originals"][0]["path"])
            expected[path] = path.read_bytes()
            path.write_bytes(b"damaged")
        plan = Import(lib, root, payload)
        self.assertCountEqual(plan.preview["repairs"], ["PrivateFilm", "Castle v2", "My mode"])
        self.assertFalse(plan.preview["conflicts"])
        self.assertTrue(plan.changes)
        path.write_bytes(b"changed by someone else")
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()
        self.assertEqual(path.read_bytes(), b"changed by someone else")
        path.write_bytes(b"damaged")
        publish = Staging.publish

        def fail(stage, rollback):
            publish(stage, rollback)
            raise LibraryError("file_access")

        with patch.object(Staging, "publish", fail), self.assertRaisesRegex(LibraryError, "file_access"):
            Import(lib, root, payload).apply()
        self.assertTrue(all(path.read_bytes() == b"damaged" for path in expected))
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        Import(lib, root, payload).apply()
        self.assertEqual({path: path.read_bytes() for path in expected}, expected)
        self.assertFalse(Import(lib, root, payload).changes)

    def test_import_adds_mcc_target_and_repairs_other_film_suffix(self):
        from whfm.importing import Import
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        (self.mcc / "Temporary/UserContent/Halo3/Movie/movie.mov").unlink()
        source = self.reclaimer / "Films" / "recording.film"
        source.parent.mkdir()
        source.write_bytes(fixtures.sample_film("PrivateFilm"))
        source_id = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(source))
        lib.archive_sources([source_id])
        lib.transfer.thread.join(10)
        before, = lib.state()["entries"]
        self.assertEqual(before["places"], ["reclaimer"])
        with self.subTest("intact"):
            plan = Import(lib, str(lib.archive), payload)
            self.assertTrue(plan.changes)
            self.assertFalse(plan.writes)
            self.assertEqual(plan.preview["mcc_films"], ["PrivateFilm"])
            entry, = plan.apply()["entries"]
            self.assertEqual(entry["places"], ["mcc", "reclaimer"])
            with lib.db() as db:
                lib.film_for(db, entry["id"], "mcc")
        with self.subTest("missing"):
            Path(before["originals"][0]["path"]).unlink()
            entry, = Import(lib, str(lib.archive), payload).apply()["entries"]
            self.assertTrue(entry["originals"][0]["present"])
            self.assertEqual(entry["places"], ["mcc", "reclaimer"])
            self.assertFalse(Import(lib, str(lib.archive), payload).changes)
        with self.subTest("damaged archive"):
            second = lib
            entry, = second.state()["entries"]
            Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
            second.archive_sources([next(s["id"] for s in second.scan()["sources"] if s["path"] == str(source))])
            second.transfer.thread.join(10)
            repaired, = second.state()["entries"]
            self.assertTrue(repaired["originals"][0]["present"])
            self.assertEqual(repaired["places"], ["mcc", "reclaimer"])
            with second.db() as db:
                self.assertTrue(second.holds(db, repaired["id"]))

    def test_import_rollback_preserves_swapped_target(self):
        from unittest.mock import patch
        from whfm import importing
        lib = self.recipient()
        plan = importing.Import(lib, str(lib.archive), self.data_zip(self.export()))
        publish = importing.Staging.publish
        replaced = []

        def fail(staging, rollback):
            publish(staging, rollback)
            target = staging.ready[0][1]
            if os.name == "nt":
                with self.assertRaises(PermissionError):
                    target.write_bytes(b"belongs to someone else")
                staging.archive_handles.close()  # exercise rollback after the Windows guard has closed
            target.write_bytes(b"belongs to someone else")
            replaced.append(target)
            raise OSError("catalog interrupted")

        with patch.object(importing.Staging, "publish", fail):
            with self.assertRaises((OSError, LibraryError)) as caught:
                plan.apply()
        self.assertTrue(replaced[0].is_file())
        self.assertEqual(replaced[0].read_bytes(), b"belongs to someone else")
        self.assertEqual(caught.exception.code, "import_replaced")
        self.assertEqual(caught.exception.values["path"], str(replaced[0]))
        self.assertFalse(lib.state()["entries"])

    def test_import_retains_marker_for_busy_parts_and_journal(self):
        from unittest.mock import patch
        from whfm import importing
        lib = self.recipient()
        plan = importing.Import(lib, str(lib.archive), self.data_zip(self.export()))
        unlink = Path.unlink

        # A retained original is not disposable simply because its name was journaled.
        with patch.object(importing, "discard_part", return_value=False), patch.object(importing.Staging, "publish", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(LibraryError, "file_access"):
                plan.apply()
        directory, = lib.archive.glob(".whfm-import-*")
        self.assertTrue((directory / "import.whfm").is_file())
        parts = {p: p.read_bytes() for p in directory.glob("*.whfm-part")}
        self.assertTrue(parts)
        for _ in range(2):
            lib.open_archive()
            for part, data in parts.items():
                self.assertEqual(part.read_bytes(), data)
                fixtures.assert_unverified_part(self, lib, part)

        # A locked journal after all data has been published can still be cleaned up on restart.
        def journal_busy(path, *args, **kwargs):
            if path.name == "destinations.jsonl":
                raise PermissionError("scanner")
            return unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", journal_busy):
            result = plan.apply()
        self.assertTrue(result["import_cleanup"])
        for words in fixtures.whfm_texts.TEXTS.values():
            self.assertNotIn(words["import_done"], words["import_cleanup"])
        committed, = [p for p in lib.archive.glob(".whfm-import-*") if p != directory]
        self.assertTrue((committed / "import.whfm").is_file())
        lib.open_archive()
        self.assertFalse(committed.exists())
        self.assertEqual(len(result["entries"]), len(lib.state()["entries"]))

    def sharing_server(self):
        from whfm.server import Server
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"

        def post(route, raw=None, **values):
            if raw is not None:
                from urllib.parse import urlencode
                route += "?" + urlencode({"archive": str(self.library.archive), **values})
                kind = "application/octet-stream"
            else:
                raw = json.dumps({"archive": str(self.library.archive), **values}).encode()
                kind = "application/json"
            with urlopen(Request(url + "/api/" + route, raw, {"Content-Type":kind}), timeout=10) as response:
                return json.load(response)
        return server, url, post

    def test_direct_variants_use_the_same_preview_and_keep_download_bytes_only_locally(self):
        from urllib.error import HTTPError
        server, _, post = self.sharing_server()
        plain = fixtures.sample("Fort", map_id=300)
        downloaded = fixtures.download(plain, 8)
        files = [downloaded, self.first, b"broken", plain, fixtures.sample_gametype("Duel"), fixtures.sample_odst(),
                 fixtures.sample_halo2(), fixtures.sample_game("HaloReach"), fixtures.sample_game("Halo2A"),
                 fixtures.sample_game("Halo4"), fixtures.sample("Trailer") + b"unexpected", fixtures.sample_base_map()]
        kinds = ["gametype" if index in (4, 5, 6) else "map" for index in range(len(files))]
        rows = [dict(kind=kind, size=len(data), game=None) for data, kind in zip(files, kinds)]
        raw = b"".join(files)

        def preview(session):
            issued = post("import/check", session=session, size=len(raw), variants=rows)
            return post("import/preview", raw, session=session, **issued)

        before = self.library.state()["entries"]
        draft = preview("cancel")
        self.assertEqual(self.library.state()["entries"], before)
        self.assertEqual(draft["variants"]["indices"], [0, 1, 4, 5, 6, 7, 8, 9])
        self.assertEqual([row["game"] for row in draft["items"]],
                         ["Halo3", "Halo3", "Halo3", "Halo3ODST", "Halo2", "HaloReach", "Halo2A", "Halo4"])
        self.assertEqual([s["reason"] for s in draft["variants"]["skipped"]],
                         ["export_unknown", "import_duplicate", "export_unknown", "export_unknown"])
        self.assertEqual(draft["variants"]["entries"][0]["map"]["file"], "construct")
        self.assertTrue(draft["items"][1]["known"])
        self.assertEqual((draft["new"], draft["known"]), (7, 1))
        with server.import_lock:
            temp = server.pending_import[1].data
            temp.seek(0)
            internal = temp.read()
        post("import/discard", id=draft["id"])
        self.assertTrue(temp.closed)
        self.assertEqual(self.library.state()["entries"], before)
        # A regular data ZIP still refuses the download record, even this exact private ZIP.
        with self.assertRaises(HTTPError) as caught:
            post("import/preview", internal)
        with caught.exception as response:
            self.assertEqual(json.load(response)["error"], "import_invalid")
        applied = post("import/apply", id=preview("keep")["id"])
        fort = next(e for e in applied["entries"] if e["metadata"]["name"] == "Fort")
        self.assertEqual(Path(fort["originals"][0]["path"]).read_bytes(), downloaded)
        self.assertEqual(next(e for e in applied["entries"] if e["id"] == self.ids["Castle"])["notes"], "PrivateNote")
        self.assertFalse(preview("repeat")["changes"])
        with ZipFile(BytesIO(self.data_zip(self.export(selection=[fort["id"]])))) as archive:
            self.assertEqual(archive.read("files/1.mvar"), plain)

    def test_direct_variants_require_a_game_only_for_real_ambiguity_and_recheck_it(self):
        from unittest.mock import patch
        from whfm import package
        server, _, post = self.sharing_server()
        data = fixtures.sample("Choose")

        def preview(session, game):
            rows = [dict(kind="map", size=len(data), game=game)]
            issued = post("import/check", session=session, size=len(data), variants=rows)
            return post("import/preview", data, session=session, **issued)

        matches = package.variant_games(data, "map")
        self.assertEqual(list(matches), ["Halo3"])
        with patch.object(package, "variant_games", return_value={**matches, "Halo4": {}}):
            for game in (None, "Halo2"):
                result = preview(str(game), game)
                self.assertEqual(result["variants"]["choices"], [{"index": 0, "games": ["Halo3", "Halo4"]}])
                self.assertNotIn("id", result)
            chosen = preview("chosen", "Halo3")
        self.assertEqual(chosen["items"][0]["game"], "Halo3")
        post("import/cancel", session="chosen")
        self.assertIsNone(server.pending_import)

    def test_direct_variants_reject_invalid_sizes_and_cancelled_tickets(self):
        from urllib.error import HTTPError
        from whfm import sharing
        server, _, post = self.sharing_server()
        data = fixtures.sample("Not committed")
        row = dict(kind="map", size=len(data), game=None)
        for rows in ([], [dict(row, size=True)], [dict(row, size=1)], [dict(row, kind="film")],
                     [dict(row, size=sharing.MAX_ORIGINAL + 1)], [dict(row, game="unknown")]):
            with self.assertRaises(HTTPError) as caught:
                post("import/check", session="rejected", size=len(data), variants=rows)
            caught.exception.close()
        issued = post("import/check", session="stale", size=len(data), variants=[row])
        post("import/cancel", session="stale")
        with self.assertRaises(HTTPError) as caught:
            post("import/preview", data, session="stale", **issued)
        with caught.exception as response:
            self.assertEqual(json.load(response)["error"], "import_expired")
        for bad in (b"unreadable", fixtures.sample_gametype(), fixtures.sample_film(), fixtures.sample("Changed") + b"bad"):
            issued = post("import/check", session="bad", size=len(bad), variants=[dict(row, size=len(bad))])
            preview = post("import/preview", bad, session="bad", **issued)
            self.assertNotIn("id", preview)
            self.assertEqual(preview["variants"]["skipped"], [{"index": 0, "reason": "export_unknown"}])
        self.assertIsNone(server.pending_import)

    def test_import_preflight_checks_library_and_space(self):
        from unittest.mock import patch
        from urllib.error import HTTPError
        server, url, post = self.sharing_server()
        for values, expected in (({"archive": "old"}, "import_expired"), ({}, "share_space")):
            with self.subTest(error=expected), patch("whfm.sharing.disk_usage") as usage:
                usage.return_value.free = 20 * 1024 ** 2
                with self.assertRaises(HTTPError) as caught:
                    post("import/check", size=18 * 1024 ** 2, **values)
                with caught.exception as response:
                    self.assertEqual(json.load(response)["error"], expected)

    def test_discard_requires_matching_library_on_both_routes(self):
        from urllib.error import HTTPError
        server, url, post = self.sharing_server()
        payload = self.data_zip(self.export())
        for route in ("import", "export"):
            with self.subTest(route=route):
                key = (post("import/preview", payload) if route == "import" else post("export/preview", types=[]))["id"]
                with self.assertRaises(HTTPError) as caught:
                    post(route + "/discard", id=key, archive="wrong")
                caught.exception.close()
                post(route + "/discard", id=key)

    def test_discard_after_lost_link_frees_the_right_download_slot(self):
        server, url, post = self.sharing_server()
        def link():
            key = post("export/preview", selection=[self.ids["Castle"]])["id"]
            return key, post("export/link", id=key)["url"]
        first, held = link()
        for _ in range(4):
            key, unused = link()
            package = server.downloads[unused.rsplit("/", 1)[1]][1]
            post("export/discard", id=key)
            self.assertTrue(package.file.closed)
        key, last = link()
        for path in (held, last):
            with urlopen(url + path, timeout=5) as response:
                self.assertTrue(response.read().startswith(b"PK"))

    def test_lost_reissued_pack_links_can_be_released_without_revoking_a_newer_link(self):
        from urllib.error import HTTPError
        from uuid import uuid4
        server, url, post = self.sharing_server()
        for i in range(4):
            op = str(uuid4())
            preview = post("export/preview", selection=[self.ids["Castle"]], pack={"name":f"P{i}"}, operation_id=op)
            key = preview["id"]
            post("export/link", id=key, operation_id=op)
            retry = str(uuid4())
            post("export/link", id=key, operation_id=op, link_request=retry)
            with self.assertRaises(HTTPError) as caught:
                post("export/discard", id=key)
            caught.exception.close()
            self.assertEqual(len(server.downloads), 1)
            post("export/discard", id=key, link_request=retry)
            self.assertFalse(server.downloads)
        key = post("export/preview", selection=[self.ids["Castle"]])["id"]
        link = post("export/link", id=key)["url"]
        with urlopen(url + link, timeout=5) as response:
            self.assertTrue(response.read().startswith(b"PK"))

    def test_download_releases_export_lock_before_sending(self):
        from unittest.mock import patch
        from whfm.server import Handler
        server, url, post = self.sharing_server()
        before = post("export/preview", types=[])
        link = post("export/link", id=before["id"])["url"]
        seen = []
        original = Handler.send_zip

        def send(handler, *args):
            acquired = server.export_lock.acquire(blocking=False)
            seen.append(acquired)
            if acquired:
                server.export_lock.release()
                post("export/preview", types=[])
            original(handler, *args)
        with patch.object(Handler, "send_zip", send):
            with urlopen(url + link, timeout=10) as response:
                self.assertEqual(len(response.read()), before["data_size"])
        self.assertEqual(seen, [True])

    def test_cancel_import_stops_checking_before_next_entry(self):
        from unittest.mock import patch
        from urllib.error import HTTPError
        from whfm import sharing
        server, url, post = self.sharing_server()
        payload = self.data_zip(self.export())
        entered, resume = threading.Event(), threading.Event()
        real, seen, outcome = sharing.inspect_original, [], []

        def check(*args):
            seen.append(True)
            entered.set()
            resume.wait(8)
            return real(*args)

        def preview():
            try:
                post("import/preview", payload, session="test")
                outcome.append("completed")
            except HTTPError as error:
                with error:
                    outcome.append(json.load(error)["error"])

        with patch.object(sharing, "inspect_original", check):
            worker = threading.Thread(target=preview)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                post("import/cancel", session="test")
            finally:
                resume.set()
                worker.join(10)
        self.assertEqual(outcome, ["import_expired"])
        self.assertEqual(len(seen), 1)
        self.assertIsNone(server.pending_import)

    def pack_download(self, selection, info, **extra):
        _, url, post = self.sharing_server_for_pack
        preview = post("export/preview", selection=selection, pack=info, **extra)
        link = post("export/link", id=preview["id"])
        with urlopen(url + link["url"], timeout=8) as response:
            self.assertIn(link["filename"], response.headers["Content-Disposition"])
            return preview, response.read()

    def pack_import(self, library, data):
        from whfm.importing import Import
        plan = Import(library, str(library.archive), data)
        self.addCleanup(plan.close)
        return plan

    def test_packs_round_trip_replaces_one_slot_and_keeps_old_files_and_missing_members(self):
        from whfm import sharing
        self.sharing_server_for_pack = self.sharing_server()
        _, _, post = self.sharing_server_for_pack
        a, b, mode, film, reach = (self.ids[n] for n in ("Castle", "Castle v2", "My mode", "PrivateFilm", "Reach map"))
        selection = [film, a, mode]
        fresh = {"name": "Friday maps"}
        preview = post("export/preview", selection=selection, pack=fresh)
        self.assertEqual(preview["format"], 6)
        preview = post("export/preview", selection=selection, pack=fresh, options={**sharing.OPTIONS, "large": False})
        self.assertEqual(preview["format"], 4)
        self.assertEqual(self.library.state()["packs"], [])
        post("export/discard", id=preview["id"])
        self.assertEqual(self.library.state()["packs"], [])
        first, one = self.pack_download(selection, fresh)
        own, = self.library.state()["packs"]
        self.assertTrue(own["owned"])
        self.assertEqual((own["name"], own["version"]), ("Friday maps", 1))
        slots = {m["entry_id"]: m["slot"] for m in own["versions"][0]["items"]}
        project = dict(fresh, id=own["id"], version=1)
        replay, other = self.pack_download(selection[::-1], project, options={key: False for key in sharing.OPTIONS})
        self.assertEqual((replay["pack"]["status"], replay["pack"]["version"]), ("same", 1))
        self.assertNotEqual(one, other)
        with ZipFile(BytesIO(one)) as z:
            raw = z.read("manifest.json")
            for key in [a, mode, film, own["id"], "PrivateAlias", "PrivateNote", "PrivateProfileID"]:
                self.assertNotIn(json.dumps(key).encode(), raw)  # a film ID can also be the prefix of its file checksum
            self.assertEqual(json.loads(raw)["pack"]["id"], own["source_id"])
        lib = self.recipient()
        plan = self.pack_import(lib, other)
        self.assertEqual((plan.preview["pack"]["status"], plan.preview["pack"]["new"]), ("new", 3))
        state = plan.apply()
        self.assertFalse(state["packs"][0]["owned"])
        self.assertNotEqual(state["packs"][0]["id"], own["id"])
        known = self.pack_import(lib, one)
        self.assertEqual(known.preview["pack"]["status"], "same")
        self.assertTrue(known.changes)
        self.assertEqual(known.preview["pictures"], 1)
        known.apply()
        self.assertFalse(self.pack_import(lib, one).changes)
        second, two = self.pack_download([mode, reach, b], dict(project, replacements={slots[a]: b}))
        self.assertEqual(second["pack"]["status"], "update")
        plan = self.pack_import(lib, two)
        result = plan.preview["pack"]
        self.assertEqual((result["status"], result["previous_version"], result["version"]), ("update", 1, 2))
        self.assertEqual([result[k] for k in ("unchanged", "changed", "new", "removed")], [1, 1, 1, 1])
        self.assertEqual(result["removed_items"][0]["name"], "PrivateFilm")
        details = {i["name"]: i for i in plan.preview["items"]}
        self.assertEqual(details["Castle v2"]["previous_name"], "Castle")
        self.assertEqual(details["My mode"]["pack_status"], "unchanged")
        self.assertEqual(details["Reach map"]["pack_status"], "new")
        with self.assertRaisesRegex(LibraryError, "pack_confirm"):
            plan.apply()
        self.assertEqual(lib.state()["packs"], state["packs"])
        updated = plan.apply(confirm_pack=True)
        self.assertEqual(len(updated["entries"]), 5)
        self.assertEqual([v["version"] for v in updated["packs"][0]["versions"]], [2, 1])
        self.assertEqual(updated["packs"][0]["versions"][1], state["packs"][0]["versions"][0])
        older = self.pack_import(lib, one)
        self.assertEqual(older.preview["pack"]["status"], "older")
        self.assertFalse(older.changes)
        self.assertEqual(older.apply()["packs"], updated["packs"])
        self.assertFalse(self.pack_import(lib, two).changes)
        removed = result["removed_items"][0]["entry_id"]
        gone = lib.delete_entries([removed])["state"]
        self.assertIsNone(next(i for i in gone["packs"][0]["versions"][1]["items"] if i["slot"] == slots[film])["entry_id"])

    def test_packs_jump_over_an_edition_and_recheck_the_local_predecessor_on_apply(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode = (self.ids[n] for n in ("Castle", "Castle v2", "My mode"))
        _, one = self.pack_download([a], {"name": "Set"})
        own, = self.library.state()["packs"]
        slot = own["versions"][0]["items"][0]["slot"]
        _, two = self.pack_download([a, mode], {"name": "Set", "id": own["id"], "version": 1})
        _, three = self.pack_download([b, mode], {"name": "Set 3", "id": own["id"], "version": 2, "replacements": {slot:b}})
        lib = self.recipient()
        self.pack_import(lib, one).apply()
        late = self.pack_import(lib, two)
        jump = self.pack_import(lib, three)
        self.assertEqual((jump.preview["pack"]["changed"], jump.preview["pack"]["new"]), (1, 1))
        updated = jump.apply(confirm_pack=True)
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            late.apply(confirm_pack=True)
        self.assertEqual(lib.state()["packs"], updated["packs"])
        self.assertEqual(self.pack_import(lib, two).preview["pack"]["status"], "older")
        fresh = Library(self.root / "other-state")
        fresh.save_settings({"archive_root": str(self.root / "other-library")})
        state = self.pack_import(fresh, three).apply()
        self.assertEqual(len(state["entries"]), 2)
        self.assertEqual([v["version"] for v in state["packs"][0]["versions"]], [3])
        self.assertEqual(self.pack_import(fresh, one).preview["pack"]["status"], "older")

    @staticmethod
    def changed_pack(data, edit, *, format_number=None):
        out = BytesIO()
        with ZipFile(BytesIO(data)) as original, ZipFile(out, "w") as updated:
            for path in original.namelist():
                raw = original.read(path)
                if path == "manifest.json":
                    manifest = json.loads(raw)
                    edit(manifest["pack"])
                    if format_number:
                        manifest["format"] = format_number
                    raw = json.dumps(manifest).encode()
                updated.writestr(path, raw)
        return out.getvalue()

    def test_packs_conflicting_import_requires_an_independent_copy_with_new_identifiers(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        _, one = self.pack_download([a], {"name": "Castle"})
        own, = self.library.state()["packs"]
        old_slot = own["versions"][0]["items"][0]["slot"]
        _, unrelated = self.pack_download([b], {"name": "Castle"})
        lib = self.recipient()
        imported = self.pack_import(lib, one).apply()["packs"][0]
        self.assertEqual(self.pack_import(lib, unrelated).preview["pack"]["status"], "new")

        def imitate(info):
            info["id"] = own["source_id"]
            info["items"][0]["slot"] = old_slot

        conflict = self.pack_import(lib, self.changed_pack(unrelated, imitate))
        self.assertFalse(conflict.changes)
        self.assertEqual(conflict.preview["pack"]["reason"], "version")
        self.assertTrue(conflict.preview["pack"]["can_copy"])
        before = self.snapshot(lib.archive)
        for choice in ({}, {"confirm_pack": True}, {"copy_pack": 1}):
            with self.assertRaisesRegex(LibraryError, "pack_conflict"):
                conflict.apply(**choice)
        self.assertEqual(before, self.snapshot(lib.archive))
        result = conflict.apply(copy_pack=True)
        copy, preserved = result["packs"]
        self.assertEqual(preserved, imported)
        self.assertTrue(copy["owned"])
        self.assertNotEqual(copy["source_id"], imported["source_id"])
        self.assertNotEqual(copy["versions"][0]["items"][0]["slot"], old_slot)
        self.assertEqual(copy["version"], 1)
        self.assertEqual(len(result["entries"]), 2)

    def test_packs_reject_inconsistent_history_and_protect_owned_projects(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode = self.ids["Castle"], self.ids["Castle v2"], self.ids["Other"]
        _, one = self.pack_download([a], {"name": "Mine"})
        own, = self.library.state()["packs"]
        slot = own["versions"][0]["items"][0]["slot"]
        next_version = {"name": "Mine", "id": own["id"], "version": 1}
        _, two = self.pack_download([b], dict(next_version, replacements={slot: b}))
        _, three = self.pack_download([b, mode], dict(next_version, version=2))
        lib = self.recipient()
        self.pack_import(lib, one).apply()
        different = self.changed_pack(two, lambda p: p["history"][0].update(digest="0" * 64))
        self.assertEqual(self.pack_import(lib, different).preview["pack"]["reason"], "history")
        with self.assertRaisesRegex(LibraryError, "pack_confirm"):
            self.pack_import(lib, two).apply(confirm_pack="yes")
        self.pack_import(lib, two).apply(confirm_pack=True)
        different = self.changed_pack(three, lambda p: p["history"][0].update(digest="0" * 64))
        self.assertEqual(self.pack_import(lib, different).preview["pack"]["reason"], "history")
        changed = self.changed_pack(two, lambda p: p.update(name="Other"))
        self.assertEqual(self.pack_import(lib, changed).preview["pack"]["reason"], "version")
        with self.library.db() as db:
            pack = self.library.state()["packs"][0]
            from whfm import packs
            history = packs.project(db, local=pack["id"])["history"]
        future = self.changed_pack(three, lambda p: p.update(version=4, history=history))
        refused = self.pack_import(self.library, future)
        self.assertEqual(refused.preview["pack"]["reason"], "owned")
        self.assertEqual(refused.preview["pack"]["previous_version"], 3)
        with self.assertRaisesRegex(LibraryError, "pack_conflict"):
            refused.apply(confirm_pack=True)
        self.assertEqual(self.library.state()["packs"][0], pack)

    def test_packs_preserve_local_folders_labels_group_membership_and_personal_data(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        lib = self.recipient()
        plain = self.data_zip(self.export(selection=[a]))
        original, = self.pack_import(lib, plain).apply()["entries"]
        lib.edit_entry(original["id"], {"notes": "Local", "display_name": "My name"})
        before = lib.state()
        self.library.move_to_folder([b], self.library.state()["folders"][0]["id"])
        _, data = self.pack_download([a, b], {"name": "Forts"})
        plan = self.pack_import(lib, data)
        self.assertEqual([c["field"] for c in plan.preview["conflicts"]], ["group"])
        state = plan.apply()
        details = lambda state: [{key: value for key, value in folder.items() if key != "revision"} for folder in state["folders"]]
        self.assertEqual(details(state), details(before))  # the revision names the members as well
        self.assertEqual(state["version_groups"], before["version_groups"])
        friday = next(l for l in state["labels"] if l["name"] == "Friday")
        self.assertEqual([friday[key] for key in ("id", "as_list", "count")], [before["labels"][0]["id"], True, 2])
        entry = next(e for e in state["entries"] if e["id"] == original["id"])
        self.assertEqual((entry["notes"], entry["display_name"]), ("Local", "My name"))
        # The first map came into this folder alone, so the second one joins it.
        self.assertEqual({e["folder_id"] for e in state["entries"]}, {before["folders"][0]["id"]})

    def test_a_single_map_and_its_pack_arrive_together_in_any_order(self):
        """Somebody tries one map of the gallery first and then takes the whole pack."""
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode, other = (self.ids[name] for name in ("Castle", "Castle v2", "My mode", "Other"))
        source = self.library
        source.move_to_folder([b], source.state()["folders"][0]["id"])
        source.label_entries([a, b, mode, other], name="OG", as_list=True)
        single, game_type = (self.data_zip(self.export(selection=[key])) for key in (a, other))
        _, pack = self.pack_download([a, b, mode], {"name": "OG"})

        def places(lib):
            state = lib.state()
            labels = {label["id"]: (label["name"], label["as_list"]) for label in state["labels"]}
            folders = {folder["id"]: folder["name"] for folder in state["folders"]}
            return {e["metadata"]["name"]: (folders.get(e["folder_id"]), {labels[key] for key in e["label_ids"]}) for e in state["entries"]}

        def fresh(name):
            lib = Library(self.root / name)
            self.addCleanup(lib.close)
            lib.save_settings({"archive_root": str(self.root / (name + "-library")), "never_lookup": True})
            return lib
        found = {}
        for name, order in (("pack", [pack]), ("later", [pack, single]), ("first", [single, pack])):
            lib = fresh(name)
            for data in order:
                plan = self.pack_import(lib, data)
                plan.apply()
            found[name] = places(lib)
            self.assertFalse(self.pack_import(lib, pack).changes)
        self.assertEqual(found["pack"]["Castle v2"], ("Forts", {("Friday", True), ("Other list", True), ("OG", True)}))
        self.assertEqual(found["pack"]["My mode"], (None, {("OG", True)}))
        self.assertEqual(found["later"], found["pack"])
        self.assertEqual(found["first"], found["pack"])
        # The last preview was the pack after the single map.
        self.assertEqual((plan.preview["folders"], plan.preview["labels"]), (1, 4))
        self.assertEqual(sorted((row["name"], row["count"]) for row in plan.preview["existing_labels"]), [("Friday", 1), ("OG", 2)])
        self.assertFalse({"folder", "label"} & {c["field"] for c in plan.preview["conflicts"]})
        # A game type of the same list brings the label without any map, and somebody can have made the folder beforehand.
        lib = fresh("type")
        lib.create_folder("map", "forts")
        self.pack_import(lib, game_type).apply()
        plan = self.pack_import(lib, pack)
        plan.apply()
        now = places(lib)
        self.assertEqual(now.pop("Other"), (None, {("OG", True)}))
        self.assertEqual({name: (folder and folder.title(), labels) for name, (folder, labels) in now.items()}, found["pack"])
        self.assertFalse(self.pack_import(lib, pack).changes)

        # What the user arranged stays: a map that left the folder and the label, and a folder that only has the same name.
        lib = fresh("arranged")
        self.pack_import(lib, single).apply()
        state = lib.state()
        key = state["entries"][0]["id"]
        lib.move_to_folder([key], lib.create_folder("map", "Mine")["folder_id"])
        lib.label_entries([key], remove=[next(label["id"] for label in state["labels"] if label["name"] == "OG")])
        plan = self.pack_import(lib, pack)
        plan.apply()
        now = places(lib)
        # Folder and label were empty by then, so the new ones fill them. The moved map stays where it is.
        self.assertEqual((now["Castle"], now["Castle v2"][0]), (("Mine", {("Friday", True)}), "Forts"))
        self.assertEqual([("OG", True) in now[name][1] for name in ("Castle v2", "My mode")], [True, True])
        self.assertLessEqual({("Castle", "folder"), ("OG", "label")}, {(c["name"], c["field"]) for c in plan.preview["conflicts"]})

        # A folder and a label with maps of somebody's own only have the same name.
        lib = fresh("own")
        (self.maps / "own.mvar").write_bytes(fixtures.sample("Own map"))
        source_id = next(s["id"] for s in self.library.scan()["sources"] if s["metadata"]["name"] == "Own map")
        key = self.library.archive_sources([source_id])["entry_ids"][0]
        self.pack_import(lib, self.data_zip(self.export(selection=[key]))).apply()
        key = lib.state()["entries"][0]["id"]
        lib.move_to_folder([key], lib.create_folder("map", "Forts")["folder_id"])
        lib.label_entries([key], name="OG", as_list=False)
        # A game type of the pack in this label says nothing about the maps in it.
        self.pack_import(lib, self.data_zip(self.export(selection=[mode]))).apply()
        self.assertEqual(places(lib)["My mode"][1], {("OG", False)})
        plan = self.pack_import(lib, pack)
        plan.apply()
        now = places(lib)
        self.assertEqual(now["Own map"], ("Forts", {("OG", False)}))
        self.assertEqual({now[name][0] for name in ("Castle", "Castle v2", "My mode")}, {None})
        self.assertFalse({label for name in ("Castle", "Castle v2") for label, _ in now[name][1]} & {"OG"})
        self.assertLessEqual({("Forts", "folder"), ("OG", "label")}, {(c["name"], c["field"]) for c in plan.preview["conflicts"]})

    def test_packs_reimport_can_restore_files_without_reapplying_metadata(self):
        self.sharing_server_for_pack = self.sharing_server()
        _, data = self.pack_download([self.ids["Castle"]], {"name": "Repair"})
        lib = self.recipient()
        state = self.pack_import(lib, data).apply()
        entry, = state["entries"]
        original = Path(entry["originals"][0]["path"])
        original.unlink()
        lib.move_to_folder([entry["id"]], None)
        lib.edit_entry(entry["id"], {"notes": "Keep"})
        repair = self.pack_import(lib, data)
        self.assertTrue(repair.changes)
        self.assertEqual(repair.preview["pack"]["status"], "same")
        self.assertEqual(repair.preview["repairs"], ["Castle"])
        result = repair.apply()
        self.assertEqual(result["packs"], state["packs"])
        self.assertIsNone(result["entries"][0]["folder_id"])
        self.assertEqual(result["entries"][0]["notes"], "Keep")
        self.assertEqual(original.read_bytes(), self.first)
        self.assertFalse(self.pack_import(lib, data).changes)

    def test_packs_bad_descriptors_do_not_create_a_project_or_files(self):
        self.sharing_server_for_pack = self.sharing_server()
        _, data = self.pack_download([self.ids["Castle"], self.ids["Other"]], {"name": "Set"})
        lib = self.recipient()
        before = self.snapshot(lib.archive)
        for change in (lambda p: p.update(name=" "), lambda p: p.update(name="Name\nName"),
                       lambda p: p.update(name="X" * 81), lambda p: p.update(owned=True), lambda p: p.update(official=True),
                       lambda p: p.update(version=True), lambda p: p.update(version=0), lambda p: p.update(version=3),
                       lambda p: p.update(id="../local"), lambda p: p.update(history=None),
                       lambda p: p.update(version=2, history=[{"version": True, "digest": "1" * 64}]),
                       lambda p: p.update(version=2, history=[{"version": 1, "digest": "not a digest"}]),
                       lambda p: p["items"].pop(), lambda p: p["items"][0].update(id=True),
                       lambda p: p["items"][1].update(slot=p["items"][0]["slot"]),
                       lambda p: p["items"][1].update(id=1), lambda p: p["items"][0].update(delete=True)):
            with self.assertRaisesRegex(LibraryError, "import_invalid"):
                self.pack_import(lib, self.changed_pack(data, change))
        self.assertEqual(self.snapshot(lib.archive), before)
        self.assertEqual(lib.state()["packs"], [])

    def test_packs_incomplete_selection_expired_preview_and_foreign_edits_are_refused(self):
        from whfm import sharing
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode = self.ids["Castle"], self.ids["Castle v2"], self.ids["Other"]
        _, data = self.pack_download([a], {"name": "Set"})
        own, = self.library.state()["packs"]
        old = own["versions"][0]["items"][0]["slot"]
        project = {"id": own["id"], "version": 1, "name": "Set"}
        for request, selection, reason in (({"name": ""}, [a], "pack_name"), (dict(project, version=True), [a], "pack_changed"),
                                           (dict(project, replacements={old: mode}), [mode], "pack_selection"),
                                           (dict(project, replacements={"missing": b}), [a, b], "pack_selection"),
                                           (dict(project, replacements={old: b}), [a], "pack_selection")):
            with self.assertRaisesRegex(LibraryError, reason):
                self.export(selection=selection, pack=request)
        lib = self.recipient()
        received, = self.pack_import(lib, data).apply()["packs"]
        with self.assertRaisesRegex(LibraryError, "pack_changed"):
            sharing.prepare(lib, pack=dict(project, id=received["id"]), selection=[received["versions"][0]["items"][0]["entry_id"]])
        stale = self.export(selection=[a, b], pack=project)
        self.pack_download([a, mode], project)
        with self.assertRaisesRegex(LibraryError, "pack_changed"):
            stale.project.commit(self.library, str(self.library.archive))
        with self.library.db() as db:
            (self.library.archive / self.library.original_for(db, b, "mcc")["relative_path"]).unlink()
        with self.assertRaisesRegex(LibraryError, "pack_incomplete"):
            self.export(selection=[a, b], pack=dict(project, version=2))
        self.assertEqual(len(self.library.state()["packs"][0]["versions"]), 2)

    def test_packs_reintroducing_a_variant_matches_its_old_slot_when_skipping_an_edition(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode = self.ids["Castle"], self.ids["Castle v2"], self.ids["Other"]
        _, one = self.pack_download([a, mode], {"name": "Again"})
        own, = self.library.state()["packs"]
        slot = next(i["slot"] for i in own["versions"][0]["items"] if i["entry_id"] == a)
        project = {"id": own["id"], "name": own["name"]}
        self.pack_download([mode], dict(project, version=1))
        restored, three = self.pack_download([a, mode], dict(project, version=2))
        lib = self.recipient()
        self.pack_import(lib, one).apply()
        plan = self.pack_import(lib, three)
        self.assertEqual((plan.preview["pack"]["status"], plan.preview["pack"]["unchanged"]), ("update", 2))
        self.assertEqual(next(row["slot"] for row in restored["items"] if row["name"] == "Castle"), slot)
        self.pack_download([b, mode], dict(project, version=3, replacements={slot:b}))
        added, five = self.pack_download([a, b, mode], dict(project, version=4))
        slots = {row["name"]:row["slot"] for row in added["items"]}
        self.assertEqual(slots["Castle v2"], slot)
        self.assertNotEqual(slots["Castle"], slot)
        later = self.pack_import(lib, five)
        self.assertEqual(later.preview["pack"]["status"], "update")
        self.assertEqual(later.preview["pack"]["changed"], 1)
        self.assertEqual(later.preview["pack"]["new"], 1)
        self.assertEqual(len(later.apply(confirm_pack=True)["entries"]), 3)

    def test_packs_remove_checks_version_and_leaves_library_files_and_organization_intact(self):
        from urllib.error import HTTPError
        self.sharing_server_for_pack = self.sharing_server()
        _, _, post = self.sharing_server_for_pack
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        _, one = self.pack_download([a], {"name": "Set"})
        pack, = self.library.state()["packs"]
        self.pack_download([a, b], {"name": "Set", "id": pack["id"], "version": 1})
        expected = self.library.state()
        saved = self.snapshot(self.library.archive / "files")
        images = self.snapshot(self.library.archive / "images")
        for value in (1, 2.0, False, None, "2"):
            with self.assertRaises(HTTPError) as error:
                post("pack/remove", id=pack["id"], version=value)
            with error.exception as response:
                self.assertEqual(json.load(response)["error"], "pack_changed")
        with self.assertRaises(HTTPError) as error:
            post("pack/remove", id=pack["id"], version=2, archive="wrong")
        with error.exception as response:
            self.assertEqual(json.load(response)["error"], "library_changed")
        self.assertEqual(self.library.state()["packs"], expected["packs"])
        result = post("pack/remove", id=pack["id"], version=2)
        self.assertEqual(result["packs"], [])
        self.assertEqual(self.snapshot(self.library.archive / "files"), saved)
        self.assertEqual(self.snapshot(self.library.archive / "images"), images)
        for key in ("entries", "folders", "labels", "version_groups"):
            self.assertEqual(result[key], expected[key])
        with self.library.db() as db:
            for table in ("packs", "pack_versions", "pack_history"):
                self.assertFalse(db.execute(f"SELECT * FROM {table}").fetchall())
        preview = post("import/preview", one)
        self.assertEqual(preview["pack"]["status"], "new")
        imported = post("import/apply", id=preview["id"])["packs"][0]
        self.assertFalse(imported["owned"])
        self.assertNotEqual(imported["id"], pack["id"])
        self.assertEqual(post("pack/remove", id=imported["id"], version=1)["packs"], [])

    def test_packs_skipped_picture_keeps_all_originals_and_still_needs_confirmation(self):
        from urllib.error import HTTPError
        _, url, post = self.sharing_server()
        a = self.ids["Castle"]
        entry = next(e for e in self.library.state()["entries"] if e["id"] == a)
        for key in ("thumbnail_path", "relative_path"):
            (self.library.archive / entry["screenshots"][0][key]).unlink(missing_ok=True)
        # A remaining 960 px image can now supply the export preview.
        self.library.screenshot_path(entry["screenshots"][0]["id"], "960").unlink(missing_ok=True)
        preview = post("export/preview", selection=[a], pack={"name": "Pictures"})
        self.assertEqual(preview["skipped"][0]["reason"], "picture")
        with self.assertRaises(HTTPError) as error:
            post("export/link", id=preview["id"])
        with error.exception as response:
            self.assertEqual(json.load(response)["error"], "export_expired")
        self.assertEqual(self.library.state()["packs"], [])
        link = post("export/link", id=preview["id"], without=len(preview["skipped"]))
        with urlopen(url + link["url"], timeout=8) as response:
            plan = self.pack_import(self.recipient(), response.read())
        self.assertEqual(plan.preview["pack"]["new"], 1)
        self.assertEqual(plan.preview["items"][0]["name"], "Castle")

    def test_packs_gallery_stream_reuses_upload_validation_and_confirmation(self):
        from whfm.server import Handler
        from unittest.mock import Mock
        self.sharing_server_for_pack = self.sharing_server()
        server, _, post = self.sharing_server_for_pack
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        _, one = self.pack_download([a], {"name": "Received"})
        first, = self.library.state()["packs"]
        _, two = self.pack_download([a, b], {"name": "Received", "version": 1, "id": first["id"]})
        post("pack/remove", id=first["id"], version=2)
        handler = object.__new__(Handler)
        handler.server, handler.respond = server, Mock()
        query = {"archive": [str(self.library.archive)], "session": ["gallery"]}
        for data, status in ((one, "new"), (two, "update")):
            with BytesIO(data) as stream:
                handler.preview_import(query, len(data), stream=stream)
                self.assertFalse(stream.closed)
            info = handler.respond.call_args.args[0]
            self.assertEqual(info["pack"]["status"], status)
            reply = post("import/apply", id=info["id"], confirm_pack=status == "update")
            self.assertFalse(reply["packs"][0]["owned"])
        self.assertEqual(reply["packs"][0]["version"], 2)
        with self.assertRaisesRegex(LibraryError, "import_invalid"):
            handler.preview_import(query, len(two), stream=BytesIO(two[:-1]))
        self.assertIsNone(server.pending_import)
        self.assertEqual(server.import_checks, {})

    def test_packs_publication_failure_rolls_back_pack_and_files(self):
        from whfm import importing
        from unittest.mock import patch
        self.sharing_server_for_pack = self.sharing_server()
        _, data = self.pack_download([self.ids["Castle"]], {"name": "Cancelled"})
        lib = self.recipient()
        plan = self.pack_import(lib, data)
        publish = importing.Staging.publish

        def interrupted(stage, rollback):
            publish(stage, rollback)
            raise OSError("interrupted")

        with patch.object(importing.Staging, "publish", interrupted), self.assertRaisesRegex(OSError, "interrupted"):
            plan.apply()
        state = lib.state()
        self.assertEqual((state["entries"], state["packs"]), ([], []))
        self.assertFalse(any(f.is_file() for f in (lib.archive / "files").rglob("*")))
        self.assertEqual(len(self.pack_import(lib, data).apply()["packs"]), 1)

    def test_patch_packs_name_history_rejects_another_branch_but_reads_old_format_four(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle v2"], self.ids["Other"]
        _, one = self.pack_download([a], {"name":"Origin"})
        own, = self.library.state()["packs"]
        info = {"id": own["id"], "name":"Name A", "version":1}
        _, two = self.pack_download([a], info)
        other = self.changed_pack(two, lambda p: p.update(name="Name B"))
        _, three = self.pack_download([a, b], dict(info, name="Latest", version=2))
        lib = self.recipient()
        self.pack_import(lib, other).apply()
        self.assertEqual(self.pack_import(lib, two).preview["pack"]["status"], "conflict")
        self.assertEqual(self.pack_import(lib, three).preview["pack"]["reason"], "history")
        old_three = self.changed_pack(three, lambda p: [row.pop("named", None) for row in p["history"]], format_number=4)
        old_two = self.changed_pack(two, lambda p: [row.pop("named", None) for row in p["history"]], format_number=4)
        lib.save_settings({"archive_root": str(self.root / "Old")})
        self.pack_import(lib, one).apply()
        self.pack_import(lib, old_two).apply(confirm_pack=True)
        self.assertEqual(self.pack_import(lib, old_three).preview["pack"]["status"], "update")
        self.assertEqual(self.pack_import(lib, three).preview["pack"]["status"], "update")
        lib.save_settings({"archive_root": str(self.root / "Skipped")})
        self.pack_import(lib, three).apply()
        self.assertEqual(self.pack_import(lib, two).preview["pack"]["status"], "older")
        self.assertEqual(self.pack_import(lib, other).preview["pack"]["status"], "conflict")

    def test_patch_packs_keep_original_alongside_explicit_replacement_immediately(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        _, first = self.pack_download([a], {"name": "Both"})
        own, = self.library.state()["packs"]
        slot = own["versions"][0]["items"][0]["slot"]
        info = {"name":"Both", "id":own["id"], "version":1, "replacements":{slot:b}}
        preview, second = self.pack_download([a, b], info)
        by_name = {item["name"]:item for item in preview["items"]}
        self.assertEqual(by_name["Castle v2"]["slot"], slot)
        self.assertNotEqual(by_name["Castle"]["slot"], slot)
        lib = self.recipient()
        self.pack_import(lib, first).apply()
        plan = self.pack_import(lib, second)
        self.assertEqual(plan.preview["pack"]["status"], "update")
        self.assertEqual(plan.preview["pack"]["source_id"], own["source_id"])
        self.assertEqual((plan.preview["pack"]["new"], plan.preview["pack"]["changed"]), (1, 1))
        self.assertEqual(len(plan.apply(confirm_pack=True)["entries"]), 2)

    def test_patch_packs_older_zip_restores_only_missing_content_on_confirmation(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b, mode = self.ids["Castle"], self.ids["Castle v2"], self.ids["Other"]
        _, one = self.pack_download([a, mode], {"name":"Restore"})
        own, = self.library.state()["packs"]
        _, two = self.pack_download([a, b], {"name":"Restore", "id":own["id"], "version":1})
        lib = self.recipient()
        before = self.pack_import(lib, two).apply()
        entry = next(e for e in before["entries"] if e["metadata"]["name"] == "Castle")
        path = Path(entry["originals"][0]["path"])
        lib.edit_entry(entry["id"], {"notes":"Private"})
        path.unlink()
        plan = self.pack_import(lib, one)
        self.assertEqual((plan.preview["pack"]["status"],plan.preview["new"]), ("older",1))
        self.assertEqual(plan.preview["repairs"], ["Castle"])
        self.assertTrue(plan.changes)
        with self.assertRaisesRegex(LibraryError, "pack_confirm"):
            plan.apply()
        self.assertFalse(path.exists())
        state = plan.apply(restore_pack=True)
        self.assertEqual(state["packs"], before["packs"])
        self.assertEqual(path.read_bytes(), self.first)
        self.assertEqual(next(e for e in state["entries"] if e["id"] == entry["id"])["notes"], "Private")
        self.assertEqual(len(state["entries"]), 3)
        self.assertEqual(state["version_groups"], before["version_groups"])
        self.assertFalse(self.pack_import(lib, one).changes)

    def test_patch_packs_repeated_import_supplements_images_without_changing_my_rating(self):
        from whfm import sharing
        self.sharing_server_for_pack = self.sharing_server()
        a = self.ids["Castle"]
        _, plain = self.pack_download([a], {"name":"Images"}, options=dict(sharing.OPTIONS, pictures=False))
        own, = self.library.state()["packs"]
        _, data = self.pack_download([a], {"name":"Images", "id":own["id"], "version":1},
                                     options=dict(sharing.OPTIONS, ratings=True))
        lib = self.recipient()
        entry, = self.pack_import(lib, plain).apply()["entries"]
        lib.rate_entry(entry["id"], 2)
        plan = self.pack_import(lib, data)
        self.assertEqual((plan.preview["pack"]["status"], plan.preview["pictures"]), ("same", 1))
        changed, = plan.apply()["entries"]
        self.assertEqual(changed["rating"], 2)
        self.assertFalse(self.pack_import(lib, data).changes)
        shot, = changed["screenshots"]
        (lib.archive / shot["relative_path"]).unlink()
        again = self.pack_import(lib, data)
        self.assertEqual(again.preview["pictures"], 1)
        again.apply()
        self.assertFalse(self.pack_import(lib, data).changes)

    def test_patch_packs_retry_link_after_response_loss_and_expiry_is_one_edition(self):
        from urllib.error import HTTPError
        from uuid import uuid4
        server, url, post = self.sharing_server()
        a, b = self.ids["Castle v2"], self.ids["Other"]
        op = str(uuid4())
        request = {"pack":{"name":"Retry"}, "selection":[a], "operation_id":op}
        preview = post("export/preview", **request)
        confirm = {"id":preview["id"], "operation_id":op}
        first = post("export/link", **confirm)
        recovered = post("export/link", **confirm)
        self.assertEqual(first["pack_id"], recovered["pack_id"])
        self.assertEqual(len(server.downloads), 1)
        key = recovered["url"].rsplit("/", 1)[1]
        with server.export_lock:
            server.downloads[key] = (*server.downloads[key][:2], 0)
            server.expire_downloads()
        self.assertFalse(server.downloads)
        new = post("export/link", **confirm)
        with urlopen(url + new["url"], timeout=8) as response:
            original = response.read()
        repeat = post("export/preview", **request)
        self.assertEqual(repeat["pack"]["source_id"], preview["pack"]["source_id"])
        link = post("export/link", id=repeat["id"], operation_id=op)
        with urlopen(url + link["url"], timeout=8) as response:
            self.assertEqual(self.pack_json(response.read()), self.pack_json(original))
        pack, = self.library.state()["packs"]
        self.assertEqual(pack["id"], first["pack_id"])
        for changed in ({"selection":[b]}, {"pack":{"name":"Changed"}}, {"operation_id":"bad-id"}):
            with self.assertRaises(HTTPError) as caught:
                post("export/preview", **dict(request, **changed))
            caught.exception.close()
        update = dict(request, pack={"name":"Updated", "id":pack["id"], "version":1},
                      operation_id=str(uuid4()), selection=[a, b])
        for _ in range(2):
            preview = post("export/preview", **update)
            link = post("export/link", id=preview["id"], operation_id=update["operation_id"])
            self.assertEqual((link["pack_id"], link["version"]), (pack["id"], 2))
        independent = post("export/preview", **dict(request, operation_id=str(uuid4())))
        extra = post("export/link", id=independent["id"], operation_id=independent["operation_id"])
        self.assertNotEqual(extra["pack_id"], pack["id"])
        self.assertEqual([p["version"] for p in self.library.state()["packs"]], [1, 2])

    @staticmethod
    def pack_json(data):
        with ZipFile(BytesIO(data)) as archive:
            return json.loads(archive.read("manifest.json"))

    def test_patch_packs_retry_copy_reuses_commit_and_rechecks_local_predecessor(self):
        from urllib.error import HTTPError
        from uuid import uuid4
        self.sharing_server_for_pack = self.sharing_server()
        server, _, post = self.sharing_server_for_pack
        _, one = self.pack_download([self.ids["Castle v2"]], {"name":"First"})
        own, = self.library.state()["packs"]
        conflict = self.changed_pack(one, lambda p:p.update(name="Different"))
        op = str(uuid4())
        preview = post("import/preview", conflict)
        self.assertEqual(preview["pack"]["previous_id"], own["id"])
        choice = {"copy_pack":True, "operation_id":op}
        first = post("import/apply", id=preview["id"], **choice)["packs"]
        self.assertEqual(len(first), 2)
        self.assertEqual(post("import/apply", id=preview["id"], **choice)["packs"], first)
        other = post("import/preview", conflict)
        self.assertEqual(other["pack"]["copy_key"], preview["pack"]["copy_key"])
        self.assertEqual(post("import/apply", id=other["id"], **choice)["packs"], first)
        another = post("import/preview", self.changed_pack(one, lambda p:p.update(name="Another")))
        with self.assertRaises(HTTPError) as caught:
            post("import/apply", id=another["id"], **choice)
        caught.exception.close()
        self.assertEqual(self.library.state()["packs"], first)
        stale = self.pack_import(self.library, conflict)
        post("pack/remove", id=own["id"], version=1)
        self.pack_import(self.library, one).apply()
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            stale.apply(copy_pack=True)
        self.assertEqual(len(self.library.state()["packs"]), 2)

    def test_patch_packs_retry_after_restart_stays_in_its_library_and_cannot_revive_a_removed_pack(self):
        from urllib.error import HTTPError
        from uuid import uuid4
        import shutil
        server, _, post = self.sharing_server()
        op = str(uuid4())
        selection = [self.ids["Castle"]]
        request = {"pack":{"name":"Restart"}, "selection":selection, "operation_id":op}
        preview = post("export/preview", **request)
        confirm = {"id":preview["id"], "operation_id":op}
        first = post("export/link", **confirm)
        server.shutdown()
        server.server_close()
        self.library.close()
        self.library = Library(self.root / "sender")
        self.addCleanup(self.library.close)
        _, url, post = self.sharing_server()
        answer = post("export/link", **confirm)
        self.assertEqual(answer["pack_id"], first["pack_id"])
        with urlopen(url + answer["url"], timeout=8) as response:
            self.assertEqual(self.pack_json(response.read())["pack"]["id"], preview["pack"]["source_id"])
        original, clone = self.library.archive, self.root / "copy"
        shutil.copytree(original, clone)
        self.library.save_settings({"archive_root":str(clone)})
        with self.assertRaises(HTTPError) as changed:
            post("export/link", **confirm)
        changed.exception.close()
        self.library.save_settings({"archive_root":str(original)})
        self.library.add_screenshot(selection[0], "later.png", fixtures.picture((451, 320)))
        with self.assertRaises(HTTPError) as stale:
            post("export/link", **confirm)
        stale.exception.close()
        self.assertEqual(post("pack/remove", id=first["pack_id"], version=1)["packs"], [])
        for route, body in (("export/preview", request), ("export/link", confirm)):
            with self.assertRaises(HTTPError) as forgotten:
                post(route, **body)
            forgotten.exception.close()
        self.assertFalse(self.library.state()["packs"])

    def test_patch302_reject_readable_files_instead_of_overwriting_them_during_import(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, mode, film = self.ids["Castle v2"], self.ids["Other"], self.ids["PrivateFilm"]
        _, one = self.pack_download([a, mode, film], {"name":"Keep"})
        own, = self.library.state()["packs"]
        _, two = self.pack_download([mode], {"name":"Keep", "id":own["id"], "version":1})
        lib = self.recipient()
        state = self.pack_import(lib, one).apply()
        paths = {e["metadata"]["kind"]: Path(e["originals"][0]["path"]) for e in state["entries"]}
        latest = self.pack_import(lib, two).apply(confirm_pack=True)
        for key, kind, other in ((a, "map", fixtures.sample("My local edit")),
                                 (a, "map", fixtures.sample_game("HaloReach")),
                                 (a, "map", fixtures.sample_halo2()),
                                 (mode, "gametype", fixtures.sample_gametype("Personal")),
                                 (film, "film", fixtures.sample_film("My local film")),
                                 (a, "map", fixtures.sample_film("Mixed up"))):
            path = paths[kind]
            before = path.read_bytes()
            path.write_bytes(other)
            for data in (one, self.data_zip(self.export(selection=[key]))):
                with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                    self.pack_import(lib, data)
                self.assertEqual(error.exception.values, {"path":str(path)})
                self.assertEqual(path.read_bytes(), other)
                self.assertEqual(lib.state()["packs"], latest["packs"])
            path.write_bytes(before)
        paths["map"].unlink()
        restored = self.pack_import(lib, one).apply(restore_pack=True)
        self.assertEqual(restored["packs"], latest["packs"])
        self.assertEqual(paths["map"].read_bytes(), self.second)

    def test_patch302_keep_unrecognized_original_before_repair_and_do_not_replace_a_backup(self):
        from unittest.mock import patch
        from whfm import importing
        lib = self.recipient()
        data = self.data_zip(self.export(selection=[self.ids["Castle v2"]]))
        entry, = self.pack_import(lib, data).apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        local = b"unrecognized, potentially valuable data"
        target.write_bytes(local)
        plan = self.pack_import(lib, data)
        backup, = map(Path, plan.preview["repair_backups"])
        self.assertFalse(backup.exists())
        self.assertEqual(backup.parent, lib.archive / "replaced-originals" / entry["id"])
        backup.parent.mkdir(parents=True)
        backup.write_bytes(b"untouched")
        with self.assertRaisesRegex(LibraryError, "import_occupied"):
            plan.apply()
        self.assertEqual((backup.read_bytes(), target.read_bytes()), (b"untouched", local))
        backup.unlink()
        with patch.object(importing, "copy_file", side_effect=OSError("cannot write")), self.assertRaisesRegex(LibraryError, "file_access"):
            self.pack_import(lib, data).apply()
        self.assertEqual(target.read_bytes(), local)
        self.pack_import(lib, data).apply()
        self.assertEqual((target.read_bytes(), backup.read_bytes()), (self.second, local))
        lib.open_archive()
        self.assertEqual(backup.read_bytes(), local)

    def test_patch302_rearchive_spares_readable_maps_modes_and_films_at_the_wrong_path(self):
        lib = self.library
        for name, other in (("Castle v2", fixtures.sample("Personal edit")),
                            ("Other", fixtures.sample_game("HaloReach")),
                            ("PrivateFilm", fixtures.sample_film("Local film"))):
            entry = next(e for e in lib.state()["entries"] if e["id"] == self.ids[name])
            path = Path(entry["originals"][0]["path"])
            original = path.read_bytes()
            path.write_bytes(other)
            source = next(s for s in lib.scan()["sources"] if s["metadata"]["name"] == name)
            if name == "PrivateFilm":
                lib.archive_sources([source["id"]])
                lib.transfer.thread.join(10)
                status = lib.transfer.snapshot()
                self.assertEqual((status["error"], status["error_values"]), ("import_occupied", {"path":str(path)}))
            else:
                with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                    lib.archive_sources([source["id"]])
                self.assertEqual(error.exception.values["path"], str(path))
            self.assertEqual(path.read_bytes(), other)
            path.unlink()
            lib.archive_sources([source["id"]])
            if name == "PrivateFilm":
                lib.transfer.thread.join(10)
                self.assertFalse(lib.transfer.snapshot()["error"])
            self.assertEqual(path.read_bytes(), original)

    def test_patch302_export_status_reports_only_the_actual_catalog_and_repeat_link_survives_late_failure(self):
        import shutil
        from uuid import uuid4
        from whfm.server import Handler
        server, url, post = self.sharing_server()
        op = str(uuid4())
        self.assertEqual(post("export/status", operation_id=op), {"pack_id":None})
        preview = post("export/preview", selection=[self.ids["Castle"]], pack={"name":"Receipt"}, operation_id=op)
        self.assertEqual(post("export/status", operation_id=op), {"pack_id":None})
        confirm = {"id":preview["id"], "operation_id":op}
        answer = {}
        handler = object.__new__(Handler)
        handler.server = server

        def delayed(result):
            answer.update(post("export/link", **confirm))
            raise ConnectionAbortedError("previous reply never reached the browser")

        handler.respond = delayed
        with self.assertRaises(ConnectionAbortedError):
            handler.share_export("/api/export/link", dict(confirm, archive=str(self.library.archive)))
        expected = {"pack_id":answer["pack_id"], "version":1, "source_id":preview["pack"]["source_id"]}
        self.assertEqual(post("export/status", operation_id=op), expected)
        with urlopen(url + answer["url"], timeout=8) as response:
            self.assertEqual(self.pack_json(response.read())["pack"]["id"], expected["source_id"])
        original, clone = self.library.archive, self.root / "copied"
        shutil.copytree(original, clone)
        self.library.save_settings({"archive_root":str(clone)})
        self.assertEqual(post("export/status", operation_id=op), {"pack_id":None})
        self.library.save_settings({"archive_root":str(original)})
        self.assertEqual(post("export/status", operation_id=op), expected)
        post("pack/remove", id=expected["pack_id"], version=1)
        self.assertEqual(post("export/status", operation_id=op), {"pack_id":None})

    def test_patch302_repeated_replacement_does_not_recycle_an_occupied_slot(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle"], self.ids["Castle v2"]
        name = "Last"
        (self.maps / "next.mvar").write_bytes(fixtures.sample(name))
        source = next(s for s in self.library.scan()["sources"] if s["metadata"]["name"] == name)
        c, = self.library.archive_sources([source["id"]])["entry_ids"]
        first, one = self.pack_download([a], {"name":"Chain"})
        own, = self.library.state()["packs"]
        current = {"name":"Chain", "id":own["id"]}
        slot = first["items"][0]["slot"]
        second, two = self.pack_download([a, b], dict(current, version=1, replacements={slot:b}))
        another = next(i["slot"] for i in second["items"] if i["name"] == "Castle")
        final, three = self.pack_download([a, c], dict(current, version=2, replacements={another:c}))
        self.assertNotIn(slot, {i["slot"] for i in final["items"]})
        self.assertEqual((final["pack"]["changed"], final["pack"]["new"], final["pack"]["removed"]), (1, 1, 1))
        lib = self.recipient()
        self.pack_import(lib, one).apply()
        self.pack_import(lib, two).apply(confirm_pack=True)
        self.assertEqual(self.pack_import(lib, three).preview["pack"]["status"], "update")
        lib.save_settings({"archive_root":str(self.root / "skipped")})
        self.pack_import(lib, one).apply()
        self.assertEqual(self.pack_import(lib, three).preview["pack"]["status"], "update")

    def test_patch302_same_and_restored_editions_fill_skipped_name_history(self):
        self.sharing_server_for_pack = self.sharing_server()
        a, b = self.ids["Castle v2"], self.ids["Other"]
        self.pack_download([a], {"name":"One"})
        own, = self.library.state()["packs"]
        _, two = self.pack_download([a, b], {"name":"North", "id":own["id"], "version":1})
        _, three = self.pack_download([a], {"name":"Three", "id":own["id"], "version":2})
        _, four = self.pack_download([a], {"name":"Four", "id":own["id"], "version":3})
        legacy = self.changed_pack(three, lambda p: [row.pop("named") for row in p["history"]], format_number=4)
        south = self.changed_pack(four, lambda p:p["history"][1].update(named="0" * 64))
        lib = self.recipient()
        for source in (two, three):
            lib.save_settings({"archive_root":str(self.root / ("same" if source == three else "older"))})
            self.pack_import(lib, legacy).apply()
            self.assertEqual(self.pack_import(lib, south).preview["pack"]["status"], "update")
            plan = self.pack_import(lib, source)
            self.assertTrue(plan.changes)
            self.assertEqual(plan.preview["pack"]["history_added"], 2)
            self.assertEqual(self.pack_import(lib, south).preview["pack"]["status"], "update")
            with self.assertRaisesRegex(LibraryError, "pack_confirm"):
                plan.apply()
            plan.apply(restore_pack=True)
            self.assertEqual(self.pack_import(lib, south).preview["pack"]["reason"], "history")
            self.assertEqual(self.pack_import(lib, four).preview["pack"]["status"], "update")
            again = self.pack_import(lib, source)
            self.assertFalse(again.changes)
            self.assertEqual(again.preview["pack"]["history_added"], 0)
            self.assertEqual(lib.state()["packs"][0]["version"], 3)

    def test_patch302_retry_repairs_missing_copy_contents_and_its_second_receipt_is_repeatable(self):
        from uuid import uuid4
        self.sharing_server_for_pack = self.sharing_server()
        _, _, post = self.sharing_server_for_pack
        a = self.ids["Castle"]
        _, one = self.pack_download([a], {"name":"One"})
        other = self.changed_pack(one, lambda p:p.update(name="Friendly copy"))
        choice = {"copy_pack":True, "operation_id":str(uuid4())}
        result = post("import/apply", id=post("import/preview", other)["id"], **choice)
        owned = result["packs"]
        entry = next(e for e in result["entries"] if e["id"] == a)
        original = next(Path(o["path"]) for o in entry["originals"] if Path(o["path"]).read_bytes() == self.first)
        original.unlink()
        self.library.remove_screenshot(a, entry["screenshots"][0]["id"])
        plan = post("import/preview", other)
        self.assertEqual(plan["repairs"], ["Castle"])
        self.assertEqual(plan["pictures"], 1)
        retry = post("import/apply", id=plan["id"], **choice)
        self.assertEqual(retry["packs"], owned)
        self.assertEqual(original.read_bytes(), self.first)
        self.assertEqual(len(next(e for e in retry["entries"] if e["id"] == a)["screenshots"]), 1)
        self.assertEqual(post("import/apply", id=plan["id"], **choice)["packs"], owned)

    def test_detail_rich_thumbnail_is_repaired_on_the_same_screenshot(self):
        key, lib = self.ids["Castle v2"], self.library
        image = Image.effect_noise((1920, 1080), 57)
        png = BytesIO()
        image.save(png, "PNG")
        lib.add_screenshot(key, "texture.png", png.getvalue())
        entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
        shot, = entry["screenshots"]
        data = self.data_zip(self.export(selection=[key]))
        small = lib.screenshot_path(shot["id"], "480")
        original = small.read_bytes()
        small.unlink()
        lib.screenshot_path(shot["id"], "gr").unlink()
        self.assertEqual(self.export(selection=[key]).preview["pictures"], 1)
        result = self.pack_import(lib, data).apply()
        updated, = next(entry for entry in result["entries"] if entry["id"] == key)["screenshots"]
        self.assertEqual(updated["id"], shot["id"])
        self.assertEqual((lib.archive / updated["thumbnail_path"]).read_bytes(), original)
        self.assertFalse(self.pack_import(lib, data).changes)

    def test_portrait_and_fallback_exports_restore_the_same_shot(self):
        key, lib = self.ids["Castle v2"], self.library
        image = Image.effect_noise((720, 1280), 55)
        png = BytesIO()
        image.save(png, "PNG")
        lib.add_screenshot(key, "portrait.png", png.getvalue())

        def current():
            entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
            shot, = entry["screenshots"]
            return shot

        original = current()
        first = self.data_zip(self.export(selection=[key]))
        lib.screenshot_path(original["id"], "480").unlink()
        # A portrait this size uses the same WebP file for the large and medium views.
        smaller = self.data_zip(self.export(selection=[key]))
        lib.screenshot_path(original["id"], "960").unlink()
        for repair, alternate in ((smaller, first), (first, smaller)):
            plan = self.pack_import(lib, repair)
            self.assertEqual(plan.preview["pictures"], 1)
            plan.apply()
            self.assertEqual(current()["id"], original["id"])
            self.assertFalse(self.pack_import(lib, alternate).changes)
            lib.screenshot_path(original["id"], "480").unlink()

    def test_indexed_legacy_picture_uses_the_exported_preview_after_thumbnail_loss(self):
        key, lib = self.ids["Castle v2"], self.library
        directory = lib.archive / "images" / key
        directory.mkdir(parents=True, exist_ok=True)
        original, thumbnail = directory / "old.png", directory / "old-thumb.webp"
        original.write_bytes(fixtures.picture((1600, 1000)))
        Image.effect_noise((640, 400), 40).save(thumbnail, "WEBP")
        with lib.db() as db:
            db.execute("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)",
                       ("old", key, original.relative_to(lib.archive).as_posix(),
                        thumbnail.relative_to(lib.archive).as_posix(), original.name, "2020-01-01"))
        lib.index_thumbnails()
        payload = self.data_zip(self.export(selection=[key]))
        thumbnail.unlink()
        restored = self.pack_import(lib, payload).apply()
        entry = next(entry for entry in restored["entries"] if entry["id"] == key)
        shot, = entry["screenshots"]
        self.assertEqual(shot["id"], "old")
        self.assertTrue((lib.archive / shot["thumbnail_path"]).is_file())
        self.assertEqual(lib.screenshot_path("old", "gr"), original)
        self.assertFalse(self.pack_import(lib, payload).changes)
        again = self.data_zip(self.export(selection=[key]))
        lib.screenshot_path("old", "480").unlink()
        second = self.pack_import(lib, again).apply()
        entry = next(entry for entry in second["entries"] if entry["id"] == key)
        self.assertEqual([shot["id"] for shot in entry["screenshots"]], ["old"])
        self.assertTrue(lib.screenshot_path("old", "480").is_file())

    def test_import_repairs_each_missing_or_damaged_thumbnail_and_retains_unknown_bytes(self):
        key, lib = self.ids["Castle v2"], self.library
        image = fixtures.picture((1300, 900))
        for i in range(2):
            lib.add_screenshot(key, f"same-{i}.png", image + bytes([i]))
        entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
        ids = [shot["id"] for shot in entry["screenshots"]]
        self.assertEqual(len(ids), 2)
        data = self.data_zip(self.export(selection=[key]))
        first = lib.screenshot_path(ids[0], "480")
        original = first.read_bytes()
        first.write_bytes(original[:18])
        for size in ("gr", "960"):
            lib.screenshot_path(ids[0], size).unlink()
        plan = self.pack_import(lib, data)
        self.assertEqual(plan.preview["pictures"], 1)
        self.assertIn(str(first), plan.preview["kept"])
        plan.apply()
        for shot in ids:
            lib.screenshot_path(shot, "480").unlink()
        plan = self.pack_import(lib, data)
        self.assertEqual(plan.preview["pictures"], 2)
        plan.apply()
        for shot in ids:
            self.assertEqual(lib.screenshot_path(shot, "480").read_bytes(), original)
        self.assertFalse(self.pack_import(lib, data).changes)
        lib.cleanup_image_files()
        self.assertEqual(first.read_bytes(), original[:18])

    def test_repair_uses_new_path_when_a_different_valid_picture_replaced_the_thumbnail(self):
        key, lib = self.ids["Castle v2"], self.library
        lib.add_screenshot(key, "small.png", fixtures.picture((230, 160)))
        entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
        shot, = entry["screenshots"]
        before = lib.screenshot_path(shot["id"], "480")
        expected = before.read_bytes()
        payload = self.data_zip(self.export(selection=[key]))
        other = fixtures.picture((244, 180), "WEBP")
        before.write_bytes(other)
        preview = self.export(selection=[key])
        self.assertEqual(preview.preview["pictures"], 0)
        self.assertEqual(preview.preview["skipped"][0]["reason"], "picture")
        preview.close()
        plan = self.pack_import(lib, payload)
        self.assertEqual(plan.preview["pictures"], 1)
        plan.apply()
        self.assertEqual(lib.screenshot_path(shot["id"], "480").read_bytes(), expected)
        lib.cleanup_image_files()
        self.assertEqual(before.read_bytes(), other)

    def test_foreign_preview_cannot_be_exported_or_learned_from_another_selected_screenshot(self):
        key, lib = self.ids["Castle v2"], self.library
        for color in ("red", "blue"):
            image = BytesIO()
            Image.new("RGB", (880, 660), color).save(image, "PNG")
            lib.add_screenshot(key, color + ".png", image.getvalue())
        entry = next(entry for entry in lib.state()["entries"] if entry["id"] == key)
        first, second = [lib.screenshot_path(shot["id"], "480") for shot in entry["screenshots"]]
        payload = self.data_zip(self.export(selection=[key]))
        initial = [p.read_bytes() for p in (first, second)]
        second.write_bytes(initial[0])
        preview = self.export(selection=[key])
        self.assertEqual(preview.preview["pictures"], 1)
        preview.close()
        self.assertEqual(self.pack_import(lib, payload).preview["pictures"], 1)
        first.unlink()
        second.unlink()
        result = self.pack_import(lib, payload).apply()
        restored = next(entry for entry in result["entries"] if entry["id"] == key)
        self.assertEqual([lib.screenshot_path(s["id"], "480").read_bytes() for s in restored["screenshots"]], initial)

    def test_thumbnail_from_an_unrelated_zip_cannot_claim_a_changed_screenshot(self):
        key, lib = self.ids["Castle v2"], self.library
        image = BytesIO()
        Image.new("RGB", (240, 160), "orange").save(image, "PNG")
        lib.add_screenshot(key, "orange.png", image.getvalue())
        payload = self.data_zip(self.export(selection=[key]))
        other = self.recipient()
        other_key = self.pack_import(other, self.data_zip(self.export(selection=[key], options={
            "folders":True, "labels":True, "groups":True, "ratings":False, "pictures":False}))).apply()["entries"][0]["id"]
        other.add_screenshot(other_key, "blue.png", fixtures.picture((240, 160)))
        shot, = other.state()["entries"][0]["screenshots"]
        path = other.screenshot_path(shot["id"], "480")
        before = path.read_bytes()
        source = next(e for e in lib.state()["entries"] if e["id"] == key)["screenshots"][0]
        path.write_bytes(lib.screenshot_path(source["id"], "480").read_bytes())
        result = self.pack_import(other, payload).apply()
        self.assertEqual(len(result["entries"][0]["screenshots"]), 2)
        self.assertEqual(other.screenshot_path(shot["id"], "480"), path)
        self.assertNotEqual(path.read_bytes(), before)

    def test_missing_shared_import_image_restores_all_sizes_in_place(self):
        from whfm import sharing
        data = self.data_zip(self.export(selection=[self.ids["Castle"]], options={**sharing.OPTIONS, "large": False}))
        lib = self.recipient()
        imported = self.pack_import(lib, data).apply()
        shot, = imported["entries"][0]["screenshots"]
        path = lib.archive / shot["thumbnail_path"]
        original = path.read_bytes()
        path.unlink()
        result = self.pack_import(lib, data).apply()
        restored, = result["entries"][0]["screenshots"]
        self.assertEqual(restored["id"], shot["id"])
        for size in ("gr", "960", "480"):
            self.assertEqual(lib.screenshot_path(shot["id"], size).read_bytes(), original)

    def test_patch302_repair_thumbnail_when_a_matching_large_image_survives(self):
        lib = self.library
        a = self.ids["Castle"]
        shot, = next(e for e in lib.state()["entries"] if e["id"] == a)["screenshots"]
        small, large = (lib.archive / shot[key] for key in ("thumbnail_path","relative_path"))
        self.assertNotEqual(small, large)
        original = large.read_bytes()
        small.unlink()
        self.sharing_server_for_pack = self.sharing_server()
        _, data = self.pack_download([a], {"name":"Thumbnails"})
        plan = self.pack_import(lib, data)
        self.assertEqual(plan.preview["pictures"], 1)
        state = plan.apply()
        repaired, = next(e for e in state["entries"] if e["id"] == a)["screenshots"]
        self.assertEqual(repaired["id"], shot["id"])
        self.assertTrue((lib.archive / repaired["thumbnail_path"]).is_file())
        self.assertEqual(large.read_bytes(), original)
        self.assertFalse(self.pack_import(lib, data).changes)

    def test_import_reports_sizes_caps_links_and_recognizes_newer_formats(self):
        from unittest.mock import patch
        from whfm import sharing, importing
        payload = self.data_zip(self.export())
        lib = self.recipient()
        with ZipFile(BytesIO(payload)) as archive:
            total = sum(member.file_size for member in archive.infolist())
            manifest = json.loads(archive.read("manifest.json"))
            # A folder takes one file for its picture, the large one.
            added = total - sum(archive.getinfo(name).file_size for name in ("manifest.json", manifest["folders"][0]["cover"]))
            newer = BytesIO()
            with ZipFile(newer, "w") as updated:
                for name in archive.namelist():
                    raw = archive.read(name)
                    if name == "manifest.json":
                        raw = json.dumps({**json.loads(raw), "format":7, "new_field":True}).encode()
                    updated.writestr(name, raw)
        with self.subTest("size"):
            plan = importing.Import(lib, str(lib.archive), payload)
            self.assertEqual((plan.preview["unpacked_size"], plan.preview["added_size"]), (total, added))
        with self.subTest("links"), patch.object(sharing, "MAX_LINKS", 2, create=True):
            with self.assertRaisesRegex(LibraryError, "share_size"):
                importing.Import(lib, str(lib.archive), payload)
            with self.assertRaisesRegex(LibraryError, "share_size"):
                self.export()
        with self.subTest("format"), self.assertRaisesRegex(LibraryError, "import_newer"):
            importing.Import(lib, str(lib.archive), newer.getvalue())

    def test_only_gametype_header_is_shifted(self):
        from unittest.mock import patch
        from whfm import parser, games
        for game, module, source in (("Halo3", parser, fixtures.sample_gametype()), ("Halo3ODST", games, fixtures.sample_odst())):
            with self.subTest(game=game):
                data = source[:128] + fixtures.chunk(b"gvar", source[140:-17] + bytes(8192), 10, 1) + source[-17:]
                with patch.object(module, "read_header", wraps=module.read_header) as read:
                    parsed = games.parse_game_variant(data, "gametype", game)
                self.assertEqual(parsed["metadata_status"], "read")
                self.assertLessEqual(len(read.call_args.args[0]), 300)

    def test_import_wins_race_with_film_archive_without_duplicate(self):
        from unittest.mock import patch
        from whfm import importing, library
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        plan = importing.Import(lib, str(lib.archive), payload)
        film = next(s["id"] for s in lib.scan()["sources"] if s["filename"] == "movie.mov")
        copied, resume = threading.Event(), threading.Event()
        real = library.copy_file

        def paused(*args):
            result = real(*args)
            copied.set()
            resume.wait(10)
            return result

        with patch.object(library, "copy_file", paused):
            try:
                lib.archive_sources([film])
                self.assertTrue(copied.wait(5))
                plan.apply()
            finally:
                resume.set()
                lib.transfer.thread.join(10)
        entry, = lib.state()["entries"]
        self.assertEqual(list((lib.archive / "files").rglob("*.mov")), [Path(entry["originals"][0]["path"])])
        self.assertFalse(lib.transfer.snapshot()["error"])
        self.assertEqual(lib.transfer.snapshot()["entry_ids"], [entry["id"]])

    def test_import_known_film_checks_content_outside_lock_and_identity_at_commit(self):
        from unittest.mock import patch
        from whfm import importing, library
        lib = self.recipient()
        film = self.ids["PrivateFilm"]
        payload = self.data_zip(self.export(selection=[film, self.ids["Castle"]]))
        entry, = importing.Import(lib, str(lib.archive), self.data_zip(self.export(selection=[film]))).apply()["entries"]
        path = Path(entry["originals"][0]["path"])
        observed = []
        real = library.digest_file

        def check(file, *args):
            if file == path:
                observed.append(lib.lock._is_owned())
            return real(file, *args)
        with patch.object(library, "digest_file", check), patch.object(importing, "digest_file", check):
            plan = importing.Import(lib, str(lib.archive), payload)
            plan.apply()
        self.assertTrue(observed)
        self.assertFalse(any(observed))
        plan = importing.Import(lib, str(lib.archive), payload)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()

    def test_share_exact_selection_streams_mcc_films_and_preserves_old_map_packages(self):
        from unittest.mock import patch
        from whfm import sharing, importing
        old = self.export(selection=[self.ids["Castle v2"]])
        self.assertEqual((old.preview["format"], old.preview["maps"]), (1, 1))
        self.assertFalse(old.preview["items"][0]["parent"])
        self.assertEqual(old.preview["items"][0]["designation"], "v2")
        self.assertEqual(old.preview["items"][0]["labels"], ["Friday", "Other list"])
        for bad in ([], ["missing"], [self.ids["Castle"]] * 2, [self.ids["PrivateMap"]], [self.ids["PrivateList"]]):
            with self.assertRaisesRegex(LibraryError, "share_selection"):
                self.export(selection=bad)
        # Exercise both sides of the format boundary without a half-gigabyte fixture.
        with patch.object(sharing, "MAX_PACKAGE", 1024):
            self.assertEqual(self.export(selection=[self.ids["Castle"]]).preview["format"], 6)
            large = self.export(selection=[self.ids["Castle"]], options={**sharing.OPTIONS, "large": False})
            self.assertEqual(large.preview["format"], 2)
            self.assertEqual(large.preview["items"][0]["color"], "green")
            self.assertTrue(large.image(large.preview["images"][0]["file"]).startswith(b"RIFF"))
            with ZipFile(large.file) as archive:
                self.assertEqual(json.loads(archive.read("manifest.json"))["format"], 2)
        source = self.library
        games = ["Halo3ODST", "HaloReach", "Halo4", "Halo2A"]
        for game in games:
            path = self.mcc / f"Temporary/UserContent/{game}/Movie/recording.mov"
            path.parent.mkdir(parents=True)
            path.write_bytes(fixtures.sample_game_film(game, title=game, data=b"x" * (sharing.CHUNK * 2 + 1)))
        reclaimer = self.reclaimer / "Films"
        reclaimer.mkdir(exist_ok=True)
        (reclaimer / "only.film").write_bytes(fixtures.sample_film("Reclaimer only"))
        source.archive_sources([s["id"] for s in source.scan()["sources"] if s["metadata"]["kind"] == "film"])
        source.transfer.thread.join(10)
        films = {e["metadata"]["name"]: e for e in source.state()["entries"] if e["metadata"]["kind"] == "film"}
        with self.assertRaisesRegex(LibraryError, "share_selection"):
            self.export(selection=[films.pop("Reclaimer only")["id"]])
        self.assertEqual(len(films), 5)
        selected = [e["id"] for e in films.values()] + [self.ids["My mode"]]
        expected = {e["metadata"]["game"]: e["digest"] for e in films.values()}
        data = self.export(selection=selected)
        self.assertEqual(tuple(data.preview[k] for k in ("format", "maps", "gametypes", "films")), (2, 0, 1, 5))
        with ZipFile(data.file) as archive:
            self.assertEqual(json.loads(archive.read("manifest.json"))["format"], 2)
        lib = self.recipient()
        before = self.snapshot(lib.archive)
        package = self.data_zip(data)
        original = ZipFile.read

        def no_film(archive, name, *args, **kwargs):
            self.assertFalse(str(name).endswith(".mov"), "read an entire film")
            return original(archive, name, *args, **kwargs)

        with patch.object(ZipFile, "read", no_film):
            pending = importing.Import(lib, str(lib.archive), BytesIO(package))
            self.addCleanup(pending.close)
            self.assertEqual(before, self.snapshot(lib.archive))
            self.assertEqual(pending.preview["new"], 6)
            state = pending.apply()
            again = importing.Import(lib, str(lib.archive), package)
            self.addCleanup(again.close)
            self.assertFalse(again.changes)
        saved = [e for e in state["entries"] if e["metadata"]["kind"] == "film"]
        self.assertEqual({e["metadata"]["game"]: e["digest"] for e in saved}, expected)
        for entry in saved:
            path = Path(entry["originals"][0]["path"])
            self.assertEqual(path.suffix, ".mov")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), entry["metadata"]["raw_digest"])
        self.assertFalse(list(lib.archive.rglob("*.whfm-part")))

    def test_share_film_interruption_space_and_damage_leave_library_alone(self):
        from unittest.mock import patch
        from whfm import sharing, importing
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        before = self.snapshot(lib.archive)
        broken = payload.replace(b"film data", b"film lost")
        self.assertNotEqual(broken, payload)
        with self.assertRaisesRegex(LibraryError, "import_invalid"):
            importing.Import(lib, str(lib.archive), broken)
        plan = importing.Import(lib, str(lib.archive), payload)
        self.addCleanup(plan.close)
        with patch.object(sharing, "disk_usage") as usage:
            usage.return_value.free = 1
            with self.assertRaisesRegex(LibraryError, "share_space"):
                plan.apply()
            with self.assertRaisesRegex(LibraryError, "share_space"):
                self.export(selection=[self.ids["PrivateFilm"]])
        with patch("whfm.importing.digest_file", return_value="wrong"), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        self.assertEqual(self.snapshot(lib.archive), before)
        original = next(e["originals"][0] for e in self.library.state()["entries"] if e["id"] == self.ids["PrivateFilm"])
        Path(original["path"]).write_bytes(broken[0:len(fixtures.sample_film("PrivateFilm"))])
        skipped = self.export(selection=[self.ids["PrivateFilm"]])
        self.assertEqual(skipped.preview["films"], 0)
        self.assertEqual(skipped.preview["format"], 1)

    def test_share_zip64_film_and_legacy_variant_limits(self):
        from unittest.mock import patch
        from whfm import importing, sharing
        lib = self.recipient()
        with patch("zipfile.ZIP64_LIMIT", 50000):
            package = self.export(selection=[self.ids["PrivateFilm"], self.ids["Castle"]])
            data = self.data_zip(package)
            self.assertIn(b"PK\x06\x06", data)
            plan = importing.Import(lib, str(lib.archive), data)
            self.addCleanup(plan.close)
            self.assertEqual(len(plan.apply()["entries"]), 2)
        with patch.object(sharing, "MAX_LARGE_PACKAGE", 100):
            with self.assertRaisesRegex(LibraryError, "share_size"):
                importing.Import(lib, str(lib.archive), data)
            with self.assertRaisesRegex(LibraryError, "share_size"):
                self.export(selection=[self.ids["PrivateFilm"]])

    def test_share_hard_exit_releases_temporary_packages_on_windows(self):
        import sys
        import time
        if os.name != "nt":
            self.skipTest("Windows delete-on-close")
        folder = self.root / "temp"
        folder.mkdir()
        foreign = folder / "whfm-import-other"
        foreign.write_bytes(b"keep")
        program = """
import os, tempfile, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from whfm import sharing
tempfile.tempdir = sys.argv[1]
package = sharing.Package()
raw = tempfile.TemporaryFile(prefix="whfm-import-")
for file in (package.file, raw):
    file.write(b"x" * 1024 * 1024)
    file.flush()
assert len(list(Path(tempfile.tempdir).iterdir())) == 3
os._exit(41)
"""
        result = subprocess.run([sys.executable, "-B", "-c", program, str(folder), str(Path(__file__).resolve().parents[1])], timeout=15,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 41)
        for _ in range(50):
            if list(folder.iterdir()) == [foreign]:
                break
            time.sleep(.05)
        self.assertEqual(list(folder.iterdir()), [foreign])
        self.assertEqual(foreign.read_bytes(), b"keep")

    def test_share_restart_removes_only_its_own_parts(self):
        from whfm import importing
        from contextlib import ExitStack
        archive = self.library.archive
        foreign = archive / (".whfm-import-" + "0" * 32)
        foreign.mkdir()
        (foreign / "0.whfm-part").write_bytes(b"keep")
        before = self.snapshot(foreign)
        staging = importing.Staging(archive, ExitStack())  # interrupted before the context manager could clean up
        first = staging.folder / "0.whfm-part"
        first.write_bytes(b"unfinished")
        self.library.open_archive()
        fixtures.assert_unverified_part(self, self.library, first)
        self.assertEqual(self.snapshot(foreign), before)
        staging = importing.Staging(archive, ExitStack())
        other = staging.folder / "other.whfm-part"
        other.write_bytes(b"not created by WHFM")
        (staging.folder / "1.whfm-part").write_bytes(b"unfinished")
        self.library.open_archive()
        self.assertEqual(other.read_bytes(), b"not created by WHFM")
        for part in (first, staging.folder / "1.whfm-part"):
            self.assertEqual(part.read_bytes(), b"unfinished")
            fixtures.assert_unverified_part(self, self.library, part)
        self.assertEqual(self.snapshot(foreign), before)

    def test_share_download_and_import_release_their_files(self):
        from urllib.error import HTTPError
        from urllib.parse import urlencode
        from whfm.server import Server
        from unittest.mock import patch
        lib = self.library
        server = Server(("127.0.0.1", 0), lib)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        root = str(lib.archive)

        def post(route, raw=None, **values):
            path = url + "/api/" + route
            if raw is None:
                raw = json.dumps({"archive": root, **values}).encode()
                kind = "application/json"
            else:
                path += "?" + urlencode({"archive": root})
                kind = "application/octet-stream"
            with urlopen(Request(path, raw, {"Content-Type": kind}), timeout=10) as response:
                return json.load(response)

        selection = [self.ids["PrivateFilm"]]
        key = post("export/preview", selection=selection)["id"]
        package = server.export[2]
        link = post("export/link", id=key)["url"]
        # Receiving the final byte can beat the handler's finally block. The link already owns the
        # package, so taking export_lock again cannot tell us whether the download has closed it.
        released = threading.Event()
        close = package.close

        def release():
            close()
            released.set()

        with patch.object(package, "close", release):
            with urlopen(url + link, timeout=10) as download:
                data = download.read()
            self.assertTrue(released.wait(5))
        self.assertTrue(package.file.closed)
        with self.assertRaises(HTTPError) as expired:
            urlopen(url + link, timeout=10)
        expired.exception.close()

        def accepted_preview():
            # The handler sends the response before replacing the previous plan. Like apply and
            # discard, wait for that handoff and check the exact preview the client received.
            key = post("import/preview", data)["id"]
            with server.import_lock:
                self.assertIsNotNone(server.pending_import)
                self.assertEqual(server.pending_import[0], key)
                return server.pending_import

        key, plan = accepted_preview()
        from whfm.server import Handler
        respond = Handler.respond
        closed = []

        def observe(handler, *args):
            closed.append(plan.data.closed)
            respond(handler, *args)

        with patch.object(Handler, "respond", observe):
            post("import/discard", id=key)
        self.assertEqual(closed, [True])
        self.assertTrue(plan.data.closed)
        key, plan = accepted_preview()
        raw = tempfile.TemporaryFile()
        self.addCleanup(raw.close)
        with patch("whfm.server.tempfile.TemporaryFile", return_value=raw) as create:
            with self.assertRaises(HTTPError) as bad:
                post("import/preview", data[:-12])
            bad.exception.close()
            self.assertEqual(create.call_count, 1)
        self.assertTrue(raw.closed)
        self.assertFalse(plan.data.closed)
        with server.import_lock:
            self.assertEqual(server.pending_import, (key, plan))
        _, replacement = accepted_preview()
        self.assertTrue(plan.data.closed)
        with server.import_lock:
            server.import_until = 0
        server.service_actions()
        with server.import_lock:
            self.assertTrue(replacement.data.closed)
        _, plan = accepted_preview()
        server.shutdown()
        server.server_close()
        self.assertTrue(plan.data.closed)

    def test_share_preview_names_recording_systems_without_adding_them_to_manifest(self):
        from unittest.mock import patch
        from whfm import sharing
        lib = self.library
        folder = self.mcc / "Temporary/UserContent/HaloReach/Movie"
        folder.mkdir(parents=True)
        for i, system in enumerate(("x64@Sender@DemoPC", "x64@Receiver@other@Desk", "x64@Sender@DemoPC", "unknown_system", "unusual")):
            data = bytearray(fixtures.sample_game_film("HaloReach", title=f"Game {i}"))
            field = f"Sun_12132026_012935@{system}".encode()
            data[984:984 + 128] = field.ljust(128, b"\0")
            (folder / f"game{i}.mov").write_bytes(data)
        lib.archive_sources([s["id"] for s in lib.scan()["sources"] if s["metadata"]["game"] == "HaloReach" and s["metadata"]["kind"] == "film"])
        lib.transfer.thread.join(10)
        films = [e for e in lib.state()["entries"] if e["metadata"]["game"] == "HaloReach" and e["metadata"]["kind"] == "film"]
        with patch.dict(os.environ, {"USERNAME":"sender", "COMPUTERNAME":"DEMOPC"}):
            package = self.export(selection=[e["id"] for e in films])
        self.assertCountEqual(package.preview["systems"], [
            {"user":"Sender", "machine":"DemoPC", "local":True, "count":2},
            {"user":"Receiver@other", "machine":"Desk", "local":False, "count":1},
            {"user":"Sun_12132026_012935@unusual", "machine":"", "local":False, "count":1}])
        with ZipFile(BytesIO(self.data_zip(package))) as data:
            self.assertNotIn(b"Sender", data.read("manifest.json"))
            self.assertNotIn(b"Desk", data.read("manifest.json"))
            self.assertCountEqual([data.read(name) for name in data.namelist() if name.endswith(".mov")],
                                  [path.read_bytes() for path in folder.glob("*.mov")])
        self.assertEqual(self.export().preview["systems"], [])
        original = Path(films[0]["originals"][0]["path"])
        changed = original.read_bytes()
        original.write_bytes(changed[:-1] + bytes([changed[-1] ^ 1]))
        with self.assertRaisesRegex(LibraryError, "share_film_changed") as caught:
            self.export(selection=[films[0]["id"]])
        self.assertEqual(caught.exception.values["name"], films[0]["metadata"]["name"])

    def test_guard_reimport_reports_original_stranded_before_commit_even_after_deletion(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["Castle"]]))
        plan = importing.Import(lib, str(lib.archive), payload)
        self.addCleanup(plan.close)
        stage = importing.Staging(lib.archive, ExitStack())
        for relative, name in plan.writes.items():
            importing.write(lib.archive, relative, plan.files[name], stage)
        stage.remember_destinations()
        stage.publish(ExitStack())
        for path in stage.folder.iterdir():
            path.unlink()
        stage.folder.rmdir()
        stranded, = [target for _, target, _ in stage.ready if target.suffix == ".mvar"]
        foreign = stranded.with_name("a" * 64 + ".mvar")
        foreign.write_bytes(b"not an original")
        lib.open_archive()
        second = importing.Import(lib, str(lib.archive), payload)
        self.addCleanup(second.close)
        state = second.apply()
        self.assertIn({"code": "unlisted_original", "path": str(stranded)}, state["warnings"])
        entry, = state["entries"]
        self.assertNotEqual(entry["id"], stranded.parent.name)
        result = lib.delete_entries([entry["id"]])
        self.assertCountEqual([w["path"] for w in result["state"]["warnings"] if w["code"] == "unlisted_original"],
                              [str(stranded), str(foreign)])
        self.assertEqual(stranded.read_bytes(), self.first)
        self.assertEqual(foreign.read_bytes(), b"not an original")

    def test_share_publish_interrupted_before_or_after_catalog_commit(self):
        from contextlib import ExitStack
        from whfm import importing
        lib = self.recipient()
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"], self.ids["Castle"]]))
        plan = importing.Import(lib, str(lib.archive), payload)
        self.addCleanup(plan.close)
        staging = importing.Staging(lib.archive, ExitStack())
        for target, name in plan.writes.items():
            importing.write(lib.archive, target, plan.files[name], staging)
        staging.remember_destinations()
        staging.publish(ExitStack())  # process ends before the catalog commit
        targets = [lib.archive / target for target in plan.writes]
        for target in targets:
            self.assertTrue(target.is_file())
        foreign = next(p for p in targets if p.suffix == ".webp")
        part = next(p for p, target, _ in staging.ready if target == foreign)
        originals = {p: p.read_bytes() for p in targets if p.parent.parent.name == "files"}
        self.assertEqual(len(originals), 2)
        foreign.write_bytes(b"belongs to someone else now")
        for _ in range(2):
            lib.open_archive()
            self.assertTrue((staging.folder / "destinations.jsonl").is_file())
            if os.name == "nt":
                self.assertFalse(part.exists())  # rename leaves no second name
            else:
                self.assertEqual(list(staging.folder.glob("*.whfm-part")), [part])
                fixtures.assert_unverified_part(self, lib, part)
                self.assertTrue(part.samefile(foreign))
            self.assertEqual({p for p in targets if p.exists()}, {*originals, foreign})
            self.assertEqual(foreign.read_bytes(), b"belongs to someone else now")
            warnings = lib.scan()["warnings"]
            self.assertIn({"code": "repair_unreadable", "path": str(foreign)}, warnings)
            for original, content in originals.items():
                self.assertEqual(original.read_bytes(), content)
                self.assertIn({"code": "unlisted_original", "path": str(original)}, warnings)
        foreign.unlink()
        for original in originals:  # reset the synthetic destinations for the committed case below
            original.unlink()
        staging = importing.Staging(lib.archive, ExitStack())
        for target, name in plan.writes.items():
            importing.write(lib.archive, target, plan.files[name], staging)
        staging.remember_destinations()
        staging.publish(ExitStack())
        with lib.db() as db:
            for query, values in plan.sql:
                db.execute(query, values)
        # Now the catalog commit went through but the process died before removing the journal.
        lib.open_archive()
        self.assertFalse(staging.folder.exists())
        self.assertEqual(len(lib.state()["entries"]), 2)
        self.assertNotIn({"code": "repair_unreadable", "path": str(foreign)}, lib.scan()["warnings"])
        for target in targets:
            self.assertTrue(target.is_file())

    def test_strict_unrelated_delete_during_a_real_import_keeps_the_staged_copy_private(self):
        from unittest.mock import patch
        from whfm import importing
        lib = self.recipient()
        root = str(lib.archive)
        other = self.data_zip(self.export(selection=[self.ids["My mode"]]))
        entry, = importing.Import(lib, root, other).apply()["entries"]
        plan = importing.Import(lib, root, self.data_zip(self.export(selection=[self.ids["PrivateFilm"]])))
        self.addCleanup(plan.close)
        written, resume = threading.Event(), threading.Event()
        write = importing.write
        result = []

        def paused(*args):
            write(*args)
            written.set()
            resume.wait(10)

        with patch.object(importing, "write", paused):
            worker = threading.Thread(target=lambda: result.append(plan.apply()))
            worker.start()
            try:
                self.assertTrue(written.wait(5))
                with lib.lock:
                    self.assertEqual(lib.delete_entries([entry["id"]])["kept"], [])
                    self.assertTrue(list(lib.archive.rglob("*.whfm-part")))
            finally:
                resume.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual([e["metadata"]["name"] for e in result[0]["entries"]], ["PrivateFilm"])
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))

    def test_share_import_releases_ui_while_copying_and_checks_again_afterwards(self):
        from whfm import importing
        from unittest.mock import patch
        lib = self.recipient()
        root = lib.archive
        payload = self.data_zip(self.export(selection=[self.ids["PrivateFilm"]]))
        plan = importing.Import(lib, str(root), payload)
        self.addCleanup(plan.close)
        written, resume = threading.Event(), threading.Event()
        real, errors = importing.write, []

        def paused(*args):
            real(*args)
            written.set()
            resume.wait(12)

        def apply():
            try:
                plan.apply()
            except LibraryError as error:
                errors.append(error.code)

        with patch.object(importing, "write", paused):
            worker = threading.Thread(target=apply)
            worker.start()
            try:
                self.assertTrue(written.wait(5))
                self.assertTrue(lib.lock.acquire(timeout=2))
                try:
                    self.assertEqual(lib.state()["entries"], [])
                    lib.save_settings({"theme": "light"})
                    self.assertTrue(list(root.rglob("*.whfm-part")))
                    lib.save_settings({"archive_root":str(self.root / "other")})
                    self.assertIn(root, lib.locks)
                finally:
                    lib.lock.release()
            finally:
                resume.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, ["import_expired"])
        self.assertNotIn(root, lib.locks)
        self.assertFalse(list(root.glob(".whfm-import-*")))
        self.assertEqual(lib.state()["entries"], [])

    def test_share_existing_label_counts_only_new_links(self):
        from whfm.importing import Import
        lib = self.recipient()
        first = self.data_zip(self.export(selection=[self.ids["Castle"]]))
        Import(lib, str(lib.archive), first).apply()
        both = self.data_zip(self.export())
        second = Import(lib, str(lib.archive), both)
        self.assertEqual(second.preview["existing_labels"], [{"name": "Friday", "count": 1}])
        second.apply()
        self.assertEqual(Import(lib, str(lib.archive), both).preview["existing_labels"], [])

    def test_share_export_only_expected_content_and_no_private_data(self):
        package = self.export([self.ids["My mode"]])
        self.assertEqual(package.preview["skipped"], [])
        self.assertEqual((package.preview["maps"], package.preview["gametypes"], package.preview["pictures"]), (3, 1, 2))
        markers = [b"privateprofileid", b"privategamertag", b"privatecreator", b"privatenote", b"privatealias", b"privatecache",
                   b"privatephot", b"privatemapfile", b"privatemodefile", b"privateserver", b"privatefilm", b"privatelist",
                   b"privatedescription", b"privateunused", b"whfm-private-share-", b"0009123400001234",
                   b"c:\\users\\", b"c:\\\\users\\\\", b"c:/users/"] + [key.encode() for key in self.ids.values()]

        self.assertNotIn("size", package.preview)
        with ZipFile(BytesIO(self.data_zip(package))) as data:
            manifest = json.loads(data.read("manifest.json"))
            self.assertEqual((manifest["format"], len(manifest["large"])), (6, 2))
            for name in data.namelist():
                if name.endswith((".mvar", ".bin")):
                    self.assertRegex(name, r"^files/[0-9]+\.(mvar|bin)$")
                else:
                    raw = data.read(name)
                    for marker in markers:
                        self.assertNotIn(marker, (name.encode() + raw).lower(), (name, marker))
            self.assertEqual(len(manifest["entries"]), 4)
            self.assertEqual({e["game"] for e in manifest["entries"]}, {"Halo3", "HaloReach"})
            self.assertEqual({f["name"] for f in manifest["folders"]}, {"Forts"})
            self.assertEqual({l["name"] for l in manifest["labels"]}, {"Friday", "Other list"})
            self.assertEqual(len(manifest["groups"]), 1)
            self.assertEqual(set(data.namelist()), set(manifest["files"]) | {"manifest.json"})
            originals = []
            for name, facts in manifest["files"].items():
                raw = data.read(name)
                self.assertEqual(facts, {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
                if name.endswith(".webp"):
                    with Image.open(BytesIO(raw)) as image:
                        self.assertEqual(image.format, "WEBP")
                        self.assertLessEqual(max(image.size), 1300 if name in manifest["large"].values() else 480)
                        self.assertFalse(image.getexif())
                else:
                    originals.append(raw)
            self.assertIn(self.first, originals)
            self.assertIn(self.second, originals)
            self.assertIn(fixtures.sample_gametype("My mode"), originals)
            self.assertNotIn(fixtures.sample_gametype("Other"), originals)

    def run_launcher_without_python(self, target):
        env = dict(os.environ, PATH=str(Path(os.environ["SystemRoot"]) / "System32"))
        result = subprocess.run([os.environ["COMSPEC"], "/d", "/c", r".\start.cmd"], cwd=target, env=env,
                                input=b"\n", capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 1)
        self.assertFalse((target / ".venv").exists())
        return result.stdout

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_source_start_cmd_without_python(self):
        target = self.root / "No Python"
        target.mkdir()
        (target / "whfm").mkdir()
        for name in ("start.cmd", "whfm/__main__.py"):
            (target / name).write_bytes((fixtures.whfm_texts.ROOT / name).read_bytes())
        output = self.run_launcher_without_python(target)
        for text in (b"WHFM braucht Python 3.12", b"WHFM needs Python 3.12", b"https://www.python.org/downloads/windows/"):
            self.assertIn(text, output)

    @unittest.skipUnless(os.name == "nt", "Windows launcher")
    def test_source_start_cmd_alone_asks_for_extraction(self):
        target = self.root / "Only the launcher"
        target.mkdir()
        (target / "start.cmd").write_bytes((fixtures.whfm_texts.ROOT / "start.cmd").read_bytes())
        output = self.run_launcher_without_python(target).decode("utf-8")
        for words in fixtures.whfm_texts.TEXTS.values():
            if words.get("start_failed"):
                self.assertIn(words["start_failed"].splitlines()[0], output)
        self.assertNotIn("python.org", output)
        self.assertNotIn("WHFM needs Python", output)

    def test_share_export_only_offers_the_previewed_data_even_for_older_clients(self):
        server, url, post = self.sharing_server()
        for options in ({}, {"data_only": False}, {"data_only": True}):
            with self.subTest(options=options):
                preview = post("export/preview", types=[self.ids["My mode"]])
                self.assertNotIn("size", preview)
                prepared = self.data_zip(server.export[2])
                link = post("export/link", id=preview["id"], **options)["url"]
                with urlopen(url + link, timeout=10) as response:
                    self.assertEqual(response.headers.get_filename(), "WHFM-Daten.zip")
                    self.assertEqual(response.headers.get_content_type(), "application/zip")
                    self.assertEqual(int(response.headers["Content-Length"]), preview["data_size"])
                    self.assertEqual(response.read(), prepared)
                with ZipFile(BytesIO(prepared)) as package:
                    manifest = json.loads(package.read("manifest.json"))
                    self.assertEqual(set(package.namelist()), set(manifest["files"]) | {"manifest.json"})
                    self.assertFalse(any(name.endswith((".cmd", ".py", ".zip")) for name in package.namelist()))

    def test_share_export_legacy_picture_and_fallback_original(self):
        lib, key = self.library, self.ids["Castle"]
        with lib.db() as db:
            row = lib.original_for(db, key, "mcc")
            self.assertEqual((lib.archive / row["relative_path"]).read_bytes(), self.first)
            download = fixtures.download(self.first, 2)
            sha = hashlib.sha256(download).hexdigest()
            relative = f"files/{key}/{sha}.mvar"
            (lib.archive / relative).write_bytes(download)
            db.execute("INSERT INTO originals VALUES (?, ?, ?, ?, NULL)", (key, sha, relative, "PrivateFile.mvar"))
            path = f"images/{key}/old.png"
            (lib.archive / path).write_bytes(fixtures.picture((520, 800)))
            db.execute("INSERT INTO screenshots VALUES (?, ?, ?, ?, ?, ?)",
                       ("old", key, path, f"images/{key}/missing.png", "PrivateImage.png", "2020-01-01"))
        for _ in range(2):
            with ZipFile(BytesIO(self.data_zip(self.export()))) as data:
                manifest = json.loads(data.read("manifest.json"))
                entry = next(e for e in manifest["entries"] if len(e["pictures"]) == 2)
                self.assertEqual(data.read(entry["file"]), self.first)
                for pic in entry["pictures"]:
                    with Image.open(BytesIO(data.read(pic))) as img:
                        self.assertEqual(max(img.size), 480)
            (lib.archive / row["relative_path"]).write_bytes(b"damaged")
        from whfm.importing import Import
        self.assertEqual((lib.archive / relative).read_bytes(), download)
        check = Import(lib, str(lib.archive), self.data_zip(self.export()))
        self.assertEqual(check.preview["known"], 3)
        self.assertEqual(check.preview["new"], 0)

    def test_share_export_optional_fields_progress_and_reuse(self):
        from unittest.mock import patch
        from whfm import sharing
        cache, progress = {}, []
        def export(**kwargs):
            plan = self.export(cache=cache, progress=lambda count, total: progress.append((count, total)), **kwargs)
            with ZipFile(BytesIO(self.data_zip(plan))) as data:
                return json.loads(data.read("manifest.json"))
        first = export()
        self.assertTrue(all(e["rating"] is None for e in first["entries"]))
        self.assertEqual(progress, [(0, 2), (1, 2), (2, 2)])
        self.assertEqual(len(cache), 2)
        with patch.object(sharing, "thumbnail", side_effect=AssertionError("image converted twice")):
            again = export(types=[self.ids["My mode"]], options={**sharing.OPTIONS, "ratings":True})
            self.assertIn(7, {e["rating"] for e in again["entries"]})
            stripped = export(options=dict.fromkeys(sharing.OPTIONS, False))
        self.assertEqual([stripped[key] for key in ("folders", "labels", "groups")], [[], [], []])
        self.assertTrue(all(not e["pictures"] and e["rating"] is None for e in stripped["entries"]))
        self.assertEqual(len(stripped["files"]), 3)
        photo = next(e["screenshots"][0] for e in self.library.state()["entries"] if e["screenshots"])
        raw = (self.library.archive / photo["thumbnail_path"]).read_bytes()
        self.assertIs(sharing.thumbnail(raw, generated=True), raw)
        self.assertNotIn(b"PrivateBytes", sharing.thumbnail(raw + b"PrivateBytes", generated=True))

    def test_share_export_exceptions_are_named_and_never_implicitly_included(self):
        lib = self.library
        with lib.db() as db:
            a = lib.archive / lib.original_for(db, self.ids["Castle"], "mcc")["relative_path"]
            b = lib.archive / lib.original_for(db, self.ids["Castle v2"], "mcc")["relative_path"]
        a.unlink()
        b.write_bytes(b"PrivateChanged")
        (self.maps / "unknown.mvar").write_bytes(b"PrivateUnknown")
        source = next(s for s in lib.scan()["sources"] if s["filename"] == "unknown.mvar")
        unknown = lib.archive_sources([source["id"]])["entry_ids"][0]
        lib.edit_entry(unknown, {"display_name": "Broken"})
        package = self.export()
        self.assertEqual(package.preview["maps"], 1)
        self.assertEqual(package.preview["gametypes"], 0)
        self.assertEqual({s["name"] for s in package.preview["skipped"]}, {"PrivateAlias", "Castle v2", "Broken"})
        self.assertEqual({s["reason"] for s in package.preview["skipped"]}, {"missing", "damaged", "unknown"})
        with ZipFile(BytesIO(self.data_zip(package))) as data:
            manifest = json.loads(data.read("manifest.json"))
            self.assertEqual([manifest[k] for k in ("folders", "labels", "groups")], [[], [], []])
            self.assertEqual(len(manifest["entries"]), 1)
        with self.assertRaises(LibraryError):
            self.export([self.ids["Castle"]])

    def recipient(self):
        library = Library(self.root / "recipient")
        library.save_settings({"archive_root": str(self.root / "recipient-library"), "never_lookup": True,
                               "mcc_root": str(self.mcc), "profile": "PrivateProfileID",
                               "reclaimer_root": str(self.reclaimer), "show_ratings": True, "half_stars": True})
        return library

    def snapshot(self, folder):
        return {p.relative_to(folder): p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}

    def test_share_import_twice_preserves_contents_versions_pictures_and_local_data(self):
        from whfm.importing import Import
        from whfm.sharing import OPTIONS
        data = self.data_zip(self.export([self.ids["My mode"]], options={**OPTIONS, "ratings": True}))
        lib = self.recipient()
        root = str(lib.archive)
        mcc_before = self.snapshot(self.mcc)
        initial = self.snapshot(lib.archive)
        pending = Import(lib, root, data)
        self.assertEqual(self.snapshot(lib.archive), initial)
        self.assertEqual((pending.preview["new"], pending.preview["known"], pending.preview["pictures"]), (4, 0, 2))
        keys = ("folders", "labels", "versions", "ratings")
        self.assertEqual(tuple(pending.preview[k] for k in keys), (1, 3, 2, 1))
        self.assertTrue(pending.changes)
        self.assertEqual(pending.preview["conflicts"], [])
        state = pending.apply()
        entries = {e["metadata"]["name"]: e for e in state["entries"]}
        self.assertEqual(set(entries), {"Castle", "Castle v2", "Reach map", "My mode"})
        creators = {e["metadata"]["xuid"] for e in entries.values() if e["metadata"]["xuid"]}
        self.assertTrue(creators)
        self.assertEqual(lib.creator_ids, creators)  # looked up by their names from now on, not only after a refresh
        self.assertFalse(set(self.ids.values()) & {e["id"] for e in entries.values()})
        a, b = entries["Castle"], entries["Castle v2"]
        for entry in entries.values():
            self.assertFalse(entry["sources"] or entry["installations"] or entry["creator"] or entry["notes"] or entry["display_name"])
            self.assertEqual(len(entry["originals"]), 1)
            self.assertEqual(hashlib.sha256(Path(entry["originals"][0]["path"]).read_bytes()).hexdigest(), entry["metadata"]["raw_digest"])
        self.assertEqual(Path(a["originals"][0]["path"]).read_bytes(), self.first)
        self.assertEqual(Path(b["originals"][0]["path"]).read_bytes(), self.second)
        self.assertEqual(a["rating"], 7)
        folder, = state["folders"]
        self.assertEqual((a["folder_id"], folder["name"], folder["description"], folder["color"]), (folder["id"], "Forts", "", "green"))
        labels = {l["name"]: l["id"] for l in state["labels"]}
        self.assertEqual(a["label_ids"], [labels["Friday"]])
        self.assertEqual(set(b["label_ids"]), set(labels.values()))
        group, = state["version_groups"]
        self.assertEqual(group["name"], "Castle versions")
        member = next(m for m in group["members"] if m["entry_id"] == b["id"])
        self.assertEqual((member["designation"], member["parent_id"]), ("v2", a["id"]))
        shot, = a["screenshots"]
        self.assertEqual(set(shot["variants"]), {"gr", "960", "480"})
        self.assertEqual(len(list((lib.archive / "images").rglob("*.webp"))), 2)
        for path, edge in ((lib.archive / shot["relative_path"], 1300), (lib.archive / shot["thumbnail_path"], 480),
                           (lib.folder_image_path(folder["cover_id"]), 960)):
            with Image.open(path) as image:
                self.assertEqual(max(image.size), edge)
        lib.rate_entry(a["id"], 10)
        lib.edit_entry(a["id"], {"display_name":"Local", "creator":"Local author", "notes":"Keep me"})
        before = self.snapshot(lib.archive)
        again = Import(lib, root, data)
        self.assertEqual((again.preview["new"], again.preview["known"], again.preview["pictures"]), (0, 4, 0))
        self.assertEqual(again.preview["conflicts"], [{"name": "Castle", "field": "rating"}])
        self.assertEqual(tuple(again.preview[k] for k in keys), (0, 0, 0, 0))
        self.assertFalse(again.changes)
        state = again.apply()
        self.assertEqual(self.snapshot(lib.archive), before)
        self.assertEqual(self.snapshot(self.mcc), mcc_before)
        self.assertEqual(len(state["entries"]), 4)
        kept = next(e for e in state["entries"] if e["id"] == a["id"])
        self.assertEqual((kept["rating"], kept["display_name"], kept["notes"], kept["creator"]), (10, "Local", "Keep me", "Local author"))
        self.assertEqual(len(state["version_groups"]), 1)
        self.assertEqual(len(kept["screenshots"]), 1)
        local = Import(self.library, str(self.library.archive), data)
        self.assertEqual((local.preview["new"], local.preview["pictures"], local.preview["conflicts"]), (0, 0, []))
        # Only the colour of a folder is new: none of the numbers shows it.
        with lib.db() as db:
            db.execute("UPDATE folder_details SET color = ''")
        colour = Import(lib, root, data)
        self.assertEqual(tuple(colour.preview[k] for k in ("new", "pictures", *keys)), (0, 0, 0, 0, 0, 0))
        self.assertTrue(colour.changes)

    def test_share_import_renamed_group_progress_and_new_links(self):
        from whfm.importing import Import
        lib = self.recipient()
        root = str(lib.archive)
        package = self.data_zip(self.export())
        steps = []
        first = Import(lib, root, package, lambda n, total: steps.append((n, total)))
        self.assertEqual(steps[-1], (8, 8))  # two pictures in two sizes, each read and then planned for
        state = first.apply()
        self.assertEqual(steps[-1], (7, 7))  # four planned for, three written: a folder has one file for its picture
        group, = state["version_groups"]
        lib.change_versions("update", group_id=group["id"], previous_name=group["name"], name="New local name", changes={})
        (self.maps / "next.mvar").write_bytes(fixtures.sample("Castle v3"))
        source = next(s for s in self.library.scan()["sources"] if s["filename"] == "next.mvar")
        third = self.library.archive_sources([source["id"]])["entry_ids"][0]
        sender_group, = self.library.state()["version_groups"]
        self.library.change_versions("assign", group_id=sender_group["id"], entry_ids=[third])
        self.library.change_versions("update", group_id=sender_group["id"], changes={
            third: {"parent_id": [None, self.ids["Castle v2"]], "designation":["", "v3"]}})
        data = self.data_zip(self.export())
        updated = Import(lib, root, data)
        self.assertEqual((updated.preview["new"], updated.preview["versions"]), (1, 1))
        self.assertEqual(updated.preview["conflicts"], [{"name": "Castle versions", "field": "group"}])
        state = updated.apply()
        current, = state["version_groups"]
        self.assertEqual((current["id"], current["name"]), (group["id"], "New local name"))
        self.assertEqual(len(current["members"]), 3)
        members = {m["designation"]: m for m in current["members"]}
        self.assertEqual(members["v3"]["parent_id"], members["v2"]["entry_id"])
        self.assertEqual(Import(lib, root, data).preview["versions"], 0)

    def test_share_import_six_games_and_xbox_360(self):
        from whfm.importing import Import
        lib = self.library
        profile = self.maps.parent.parent
        additions = {"Halo3/Map/older.mvar": fixtures.sample_old_map(),
                     "Halo2/GameType/classic.bin": fixtures.sample_halo2(),
                     "Halo3ODST/GameType/firefight.bin": fixtures.sample_odst()}
        for game in ("HaloReach", "Halo4", "Halo2A"):
            additions[f"{game}/GameType/mode.bin"] = fixtures.sample_game(game, "gametype", name=game + " type")
            if game != "HaloReach":
                additions[f"{game}/Map/map.mvar"] = fixtures.sample_game(game, name=game + " map")
        for path, raw in additions.items():
            (profile / path).parent.mkdir(exist_ok=True, parents=True)
            (profile / path).write_bytes(raw)
        sources = lib.scan()["sources"]
        lib.archive_sources([s["id"] for s in sources if s["path"] in {str(profile / p) for p in additions}])
        types = [e["id"] for e in lib.state()["entries"] if e["metadata"]["kind"] == "gametype"]
        export = self.export(types)
        self.assertEqual(export.preview["skipped"], [])
        self.assertEqual((export.preview["maps"], export.preview["gametypes"]), (6, 7))
        recipient = self.recipient()
        state = Import(recipient, str(recipient.archive), self.data_zip(export)).apply()
        self.assertEqual(len(state["entries"]), 13)
        originals = {Path(e["originals"][0]["path"]).read_bytes() for e in state["entries"]}
        self.assertTrue(set(additions.values()).issubset(originals))
        self.assertEqual({e["metadata"]["game"] for e in state["entries"]},
                         {"Halo3", "HaloReach", "Halo2A", "Halo4", "Halo2", "Halo3ODST"})

    def test_share_import_local_folder_and_branch_win(self):
        from whfm.importing import Import
        data = self.data_zip(self.export())
        lib = self.recipient()
        state = Import(lib, str(lib.archive), data).apply()
        entries = {e["metadata"]["name"]: e["id"] for e in state["entries"]}
        a, b = entries["Castle"], entries["Castle v2"]
        local = lib.create_folder("map", "Local")["folder_id"]
        lib.move_to_folder([a], local)
        group, = state["version_groups"]
        lib.change_versions("update", group_id=group["id"], changes={
            b: {"parent_id": [a, None], "designation": ["v2", "My version"]}, a: {"parent_id": [None, b]}})
        pending = Import(lib, str(lib.archive), data)
        self.assertEqual({c["field"] for c in pending.preview["conflicts"]}, {"folder", "designation", "parent"})
        result = pending.apply()
        self.assertEqual(len(result["version_groups"]), 1)
        self.assertEqual(len(result["folders"]), 2)
        self.assertEqual(next(e["folder_id"] for e in result["entries"] if e["id"] == a), local)
        members = {v["entry_id"]:v for v in result["version_groups"][0]["members"]}
        self.assertEqual(members[a]["parent_id"], b)
        self.assertIsNone(members[b]["parent_id"])
        self.assertEqual(members[b]["designation"], "My version")

    def test_share_import_rejects_bad_data_and_limits_without_writing(self):
        from whfm import sharing, importing
        from unittest.mock import patch
        data = self.data_zip(self.export())
        older = self.data_zip(self.export(options={**sharing.OPTIONS, "large": False}))
        lib = self.recipient()
        before = self.snapshot(lib.archive)

        def changed(edit, data):
            out = BytesIO()
            with ZipFile(BytesIO(data)) as original:
                files = {path: original.read(path) for path in original.namelist()}
            m = json.loads(files["manifest.json"])
            edit(m, files)
            files["manifest.json"] = json.dumps(m).encode()
            with ZipFile(out, "w") as archive:
                for path, raw in files.items():
                    archive.writestr(path, raw)
            return out.getvalue()

        def invalid_image(m, files):
            path = next(p for p in files if p.endswith(".webp"))
            files[path] = b"wrong"
            m["files"][path] = {"size": 5, "sha256": hashlib.sha256(files[path]).hexdigest()}

        def at_least_three(m):
            m.update(format=max(3, m["format"]))  # otherwise the newest format would be refused for its number alone

        with self.assertRaisesRegex(LibraryError, "import_invalid"):
            importing.Import(lib, str(lib.archive), changed(lambda m, f: m["folders"][0].update(games=["Halo3"]), older))
        for edit in (lambda m, f: m.update(format=0),
                     lambda m, f: (at_least_three(m), m["folders"][0].update(games=["Halo3", "Halo3"])),
                     lambda m, f: (at_least_three(m), m["folders"][0].update(games=["bad"])),
                     lambda m, f: (at_least_three(m), m["labels"][0].update(as_list=1)),
                     lambda m, f: (at_least_three(m), m["groups"][0].update(order=[1, 1])),
                     lambda m, f: (at_least_three(m), m["groups"][0].update(order=[True, 2])),
                     lambda m, f: (at_least_three(m), m["groups"][0].update(order=[9999])),
                     lambda m, f: (at_least_three(m), m["groups"][0].update(order=sorted(
                         [e["id"] for e in m["groups"][0]["entries"]], key=lambda n: not any(
                             e["id"] == n and e["parent"] for e in m["groups"][0]["entries"])))),
                     lambda m, f: m["entries"][0].update(rating=True),
                     lambda m, f: m["entries"][0].update(game="Halo4"),
                     lambda m, f: m["entries"][0].update(kind="gametype"),
                     lambda m, f: m["entries"][0].update(file="../outside.mvar"),
                     lambda m, f: m["entries"][0].update(notes="private"),
                     lambda m, f: m["entries"].pop(),
                     lambda m, f: m["groups"][0]["entries"][0].update(parent=m["groups"][0]["entries"][0]["id"]),
                     lambda m, f: m["labels"][0]["entries"].append(9999),
                     lambda m, f: m["folders"][0].update(cover=None),
                     lambda m, f: f.update({"../outside": b"data"}),
                     lambda m, f: f.pop(m["entries"][0]["file"]),
                     lambda m, f: m["files"][m["entries"][0]["file"]].update(sha256="0" * 64),
                     invalid_image):
            for package in (data, older):
                with self.assertRaisesRegex(LibraryError, "import_invalid"):
                    importing.Import(lib, str(lib.archive), changed(edit, package))
        for key in ("MAX_PACKAGE", "MAX_FILES", "MAX_PREVIEW", "MAX_LARGE_PICTURE", "MAX_ORIGINAL", "MAX_MANIFEST"):
            package = older if key == "MAX_PACKAGE" else data  # a limit of the first format only
            with patch.object(sharing, key, 1), self.assertRaisesRegex(LibraryError, "share_size"):
                importing.Import(lib, str(lib.archive), package)
        for broken in (data[:-1], data[:12], b"bad"):
            with self.assertRaisesRegex(LibraryError, "import_invalid"):
                importing.Import(lib, str(lib.archive), broken)
        self.assertEqual(self.snapshot(lib.archive), before)
        self.assertFalse((lib.archive.parent / "outside").exists())

    def test_share_import_stale_preview_and_failed_write_roll_back(self):
        from whfm import importing
        from unittest.mock import patch
        data = self.data_zip(self.export())
        lib = self.recipient()
        plan = importing.Import(lib, str(lib.archive), data)
        before = self.snapshot(lib.archive)
        write = importing.write
        count = 0

        def failed(*args):
            nonlocal count
            count += 1
            write(*args)
            if count == 3:
                raise OSError("test interrupted")

        with patch.object(importing, "write", failed), self.assertRaisesRegex(OSError, "test interrupted"):
            plan.apply()
        self.assertEqual(self.snapshot(lib.archive), before)
        lib.create_folder("map", "Forts", color="blue")
        before = self.snapshot(lib.archive)
        with self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()
        self.assertEqual(self.snapshot(lib.archive), before)
        pending = importing.Import(lib, str(lib.archive), data)
        self.assertEqual(pending.preview["conflicts"], [{"name":"Forts", "field":"color"}])
        self.assertEqual(pending.apply()["folders"][0]["color"], "blue")
