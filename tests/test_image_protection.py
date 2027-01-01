"""An import warning must outlive the screenshot or cover record it originally referred to."""

from contextlib import ExitStack
import os
from pathlib import Path
import unittest
from unittest import mock

import test_archive_lists as copies
import test_import_recovery as recovery
import test_workflow as fixtures
from whfm import importing, transfer

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class ImageProtectionTest(copies.PrivateCopies):
    fixture = staticmethod(fixtures.WorkflowTest.setUp)
    import_source = fixtures.WorkflowTest.import_source

    def mark(self, path):
        # Model the persisted result of a failed post-commit image verification.
        path.write_bytes(b"replacement")
        with self.library.db() as db:
            db.execute("INSERT INTO unverified_images VALUES (?)", (path.relative_to(self.library.archive).as_posix(),))

    def assert_retained(self, path):
        for _ in range(2):
            state = self.reopen()
            self.assertEqual(path.read_bytes(), b"replacement")
            warning = {"code": "repair_unreadable", "path": str(path)}
            self.assertEqual(state["warnings"].count(warning), 1)

    def picture(self, key, name):
        state = self.library.add_screenshot(key, name, fixtures.PNG)
        shot = next(s for e in state["entries"] if e["id"] == key for s in e["screenshots"] if s["filename"] == name)
        return shot["id"], self.library.screenshot_path(shot["id"])

    def test_registered_screenshot_survives_entry_deletion_and_rebuild(self):
        key = self.import_source()
        _, picture = self.picture(key, "disputed.png")
        _, regular = self.picture(key, "regular.png")
        self.mark(picture)
        self.reopen()
        result = self.library.delete_entries([key])
        self.assertIn(str(picture), result["kept"])
        self.assertFalse(regular.exists())
        fixtures.rebuild(self.library)
        self.assert_retained(picture)

    def test_individual_removal_leaves_only_the_disputed_image(self):
        key = self.import_source()
        shot, picture = self.picture(key, "disputed.png")
        self.mark(picture)
        self.library.remove_screenshot(key, shot)
        orphan = picture.with_name("b" * 32 + "-gr.webp")
        orphan.write_bytes(b"obsolete")
        fixtures.rebuild(self.library)
        self.assertFalse(orphan.exists())
        self.assert_retained(picture)
        picture.unlink()
        self.assertFalse(any(w.get("path") == str(picture) for w in self.library.scan()["warnings"]))

    def test_existing_migration_protection_also_applies_to_a_listed_thumbnail(self):
        key = self.import_source()
        shot, picture = self.picture(key, "old.png")
        picture.write_bytes(b"other image")
        with self.library.db() as db:
            db.execute("INSERT INTO protected_images VALUES (?)", (picture.relative_to(self.library.archive).as_posix(),))
        self.library.remove_screenshot(key, shot)
        fixtures.rebuild(self.library)
        self.assertEqual(picture.read_bytes(), b"other image")

    def test_running_film_copy_hides_only_its_own_working_folder(self):
        lib = self.library
        active = importing.Staging(lib.archive, ExitStack())
        pending = importing.Staging(lib.archive, ExitStack())
        for stage in (active, pending):
            (stage.folder / "0.old").write_bytes(b"backup")
            (stage.folder / "0.whfm-part").write_bytes(b"part")
        lib.import_stages.add(active.folder)
        with mock.patch.object(lib, "copying", lib.archive):
            warnings = list(lib.unlisted_originals())
        self.assertCountEqual(warnings, [
            {"code": "repair_unreadable", "path": str(pending.folder / "0.old")},
            {"code": "unverified_part", "path": str(pending.folder / "0.whfm-part")},
        ])

    def test_rebuild_keeps_the_disputed_preview_when_it_creates_new_sizes(self):
        key = self.import_source()
        self.library.save_settings({"keep_originals": True, "large_size": 1920})
        state = self.library.add_screenshot(key, "large.png", fixtures.picture((1950, 1100)))
        shot = state["entries"][0]["screenshots"][0]["id"]
        picture = self.library.screenshot_path(shot)
        self.mark(picture)
        self.library.save_settings({"large_size": 1080})
        self.assertEqual(fixtures.rebuild(self.library)["rebuilt"], 1)
        new = self.library.screenshot_path(shot)
        self.assertNotEqual(picture, new)
        self.assertTrue(new.is_file())
        self.assert_retained(picture)
        self.library.remove_screenshot(key, shot)
        self.assertFalse(new.exists())
        self.assertEqual(picture.read_bytes(), b"replacement")

    def test_deleting_a_folder_preserves_its_disputed_cover_across_startup(self):
        lib = self.library
        folder = lib.create_folder("map", "Protected")["folder_id"]
        saved = lib.edit_folder(folder, "Protected", cover=lib.convert_folder_cover(fixtures.PNG))
        path = lib.folder_image_path(saved["folders"][0]["cover_id"])
        self.mark(path)
        lib.delete_folder(folder)
        self.assertEqual(path.read_bytes(), b"replacement")
        other = path.with_name("a" * 32 + ".webp")
        other.write_bytes(b"orphan")
        self.reopen()
        fixtures.rebuild(self.library)
        self.assertFalse(other.exists())
        self.assert_retained(path)

    def test_replacing_a_disputed_cover_only_retires_the_next_owned_file(self):
        lib = self.library
        folder = lib.create_folder("map", "Forts")["folder_id"]
        cover = lib.convert_folder_cover(fixtures.PNG)
        first = lib.edit_folder(folder, "Forts", cover=cover)
        path = lib.folder_image_path(first["folders"][0]["cover_id"])
        self.mark(path)
        second = lib.edit_folder(folder, "Forts", cover=cover)
        current = lib.folder_image_path(second["folders"][0]["cover_id"])
        self.assertEqual(current.read_bytes(), cover)
        lib.edit_folder(folder, "Forts", cover=None)
        self.assertFalse(current.exists())
        self.assert_retained(path)

    def test_only_the_journal_images_are_protected_during_cleanup(self):
        key = self.import_source()
        lib = self.library
        stage = importing.Staging(lib.archive, ExitStack())
        first = lib.archive / "images" / key / ("b" * 32 + "-gr.webp")
        second = lib.archive / "folder-images" / ("b" * 32 + ".webp")
        neighbours = []
        for index, path in enumerate((first, second)):
            path.parent.mkdir(parents=True, exist_ok=True)
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(lib.convert_folder_cover(fixtures.PNG))
            stage.ready.append((part, path, transfer.digest_file(part)))
            path.write_bytes(b"other image")
            neighbour = path.with_name(path.name.replace("b" * 32, "c" * 32))
            neighbour.write_bytes(b"orphan")
            neighbours.append(neighbour)
        stage.remember_destinations()
        fixtures.rebuild(lib)
        self.assertFalse(any(path.exists() for path in neighbours))
        self.assertEqual(first.read_bytes(), b"other image")
        self.assertEqual(second.read_bytes(), b"other image")
        result = lib.delete_entries([key])
        self.assertIn(str(first), result["kept"])
        self.assertIn(str(stage.folder), result["unchecked"])


class CommittedImageTest(unittest.TestCase):
    setUp = recovery.ZipTest.setUp
    export = recovery.ZipTest.export
    data_zip = recovery.ZipTest.data_zip
    plan = recovery.ZipTest.plan
    restart = recovery.ZipTest.restart

    def test_scan_reports_an_exchanged_cover_with_only_catalog_evidence(self):
        plan = self.plan("Castle")
        lib = self.recipient
        images = [lib.archive / name for name in plan.writes if name.startswith("images/")]
        cover, = (lib.archive / name for name in plan.writes if name.startswith("folder-images/"))
        # Stop between journal retirement and the last catalog check, without reopening.
        with mock.patch.object(importing.Staging, "check_cleanup", side_effect=importing.LibraryError("operation_failed")):
            with self.assertRaises(importing.LibraryError):
                plan.apply()
        self.assertFalse(list(lib.archive.glob(".whfm-import-*")))
        with lib.db() as db:
            pending = dict(db.execute("SELECT key, value FROM library_info WHERE key GLOB 'zip-image:*'"))
        self.assertEqual((len(images), len(pending)), (2, 3))
        self.assertFalse(any(w.get("path") in map(str, (*images, cover)) for w in lib.scan()["warnings"]))
        foreign = fixtures.picture((130, 77), "WEBP")
        cover.write_bytes(foreign)
        for _ in range(2):
            state = lib.scan()
            self.assertEqual(state["warnings"].count({"code": "repair_unreadable", "path": str(cover)}), 1)
            self.assertFalse(any(w.get("path") in map(str, images) for w in state["warnings"]))
        with lib.db() as db:
            self.assertEqual(dict(db.execute("SELECT key, value FROM library_info WHERE key GLOB 'zip-image:*'")), pending)
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        lib.delete_folder(folder)
        self.assertEqual(cover.read_bytes(), foreign)
        self.assertIn({"code": "repair_unreadable", "path": str(cover)}, self.restart()["warnings"])

    def test_unwritable_warning_survives_another_opening_and_folder_removal(self):
        plan = self.plan("Castle")
        lib = self.recipient
        cover, = (lib.archive / name for name in plan.writes if name.startswith("folder-images/"))
        with mock.patch.object(importing.Staging, "finish"):
            plan.apply()
        journal, = lib.archive.glob(".whfm-import-*/destinations.jsonl")
        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        lib.close()
        cover.write_bytes(b"foreign")
        warning = {"code": "repair_unreadable", "path": str(cover)}
        state = self.restart()
        self.assertIn(warning, state["warnings"])
        self.assertTrue(journal.is_file())
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        self.recipient.delete_folder(folder)
        self.assertEqual(cover.read_bytes(), b"foreign")
        with self.recipient.db() as db:
            db.execute("DROP TRIGGER blocked")
        self.assertIn(warning, self.restart()["warnings"])
        fixtures.rebuild(self.recipient)
        self.assertEqual(cover.read_bytes(), b"foreign")

    @unittest.skipIf(os.name == "nt", "Windows keeps the published file open through verification")
    def test_failed_warning_write_protects_the_picture_before_the_next_opening(self):
        plan = self.plan("Castle")
        lib = self.recipient
        image = next(lib.archive / name for name in plan.writes if name.startswith("images/"))
        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        verify = importing.Staging.verify_archive
        foreign = fixtures.picture((130, 80), "WEBP")

        def change(stage, **kwargs):
            if kwargs.get("committed_library") is not None:
                image.write_bytes(foreign)
            return verify(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", change), self.assertRaises(importing.LibraryError):
            plan.apply()
        with lib.db() as db:
            db.execute("DROP TRIGGER blocked")
        entry, = lib.state()["entries"]
        lib.remove_screenshot(entry["id"], entry["screenshots"][0]["id"])
        fixtures.rebuild(lib)
        self.assertEqual(image.read_bytes(), foreign)
        state = self.restart()
        self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])
        self.assertEqual(image.read_bytes(), foreign)

    def interrupted_images(self, *, truncate=False, close=True):
        plan = self.plan("Castle")
        lib = self.recipient
        images = [lib.archive / name for name in plan.writes if name.startswith("images/")]
        self.assertEqual(len(images), 2)
        cover, = (lib.archive / name for name in plan.writes if name.startswith("folder-images/"))
        with mock.patch.object(importing.Staging, "finish"):
            plan.apply()  # The catalog committed, but the process never finished the import.
        journal, = lib.archive.glob(".whfm-import-*/destinations.jsonl")
        if close:
            lib.close()
        if truncate:
            journal.write_bytes(journal.read_bytes()[:-12])
        foreign = fixtures.picture((112, 90), "WEBP")
        for image in images:
            other = self.root / "replacement"
            other.write_bytes(foreign)
            other.replace(image)
        cover.write_bytes(foreign)
        return images, cover, foreign

    def assert_protected_after_restarts(self, images, cover, foreign):
        for _ in range(2):
            state = self.restart()
            for path in (*images, cover):
                self.assertEqual(state["warnings"].count({"code": "repair_unreadable", "path": str(path)}), 1)
        lib = self.recipient
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        lib.delete_folder(folder)
        result = lib.delete_entries([state["entries"][0]["id"]])
        self.assertLessEqual(set(map(str, images)), set(result["kept"]))
        fixtures.rebuild(lib)
        state = self.restart()
        for path in (*images, cover):
            self.assertEqual(path.read_bytes(), foreign)
            self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])

    def test_committed_import_rechecks_registered_images_before_retiring_the_journal(self):
        self.assert_protected_after_restarts(*self.interrupted_images())

    def test_torn_committed_journal_protects_both_the_complete_and_the_partial_image_record(self):
        self.assert_protected_after_restarts(*self.interrupted_images(truncate=True))

    def test_direct_deletion_checks_the_torn_journal_before_the_next_restart(self):
        images, cover, foreign = self.interrupted_images(truncate=True, close=False)
        lib = self.recipient
        state = lib.state()
        entry, = state["entries"]
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        lib.remove_screenshot(entry["id"], entry["screenshots"][0]["id"])
        lib.edit_folder(folder, "Forts", cover=None)
        for path in (*images, cover):
            self.assertEqual(path.read_bytes(), foreign)

    def test_locked_journal_prevents_image_removal_until_its_paths_can_be_rechecked(self):
        root = self.recipient.archive
        images, cover, foreign = self.interrupted_images()
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        original = Path.open

        def locked(path, *args, **kwargs):
            if path == journal:
                raise PermissionError("scanner")
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "open", locked):
            state = self.restart()
            self.assertIn({"code": "repair_unreadable", "path": str(journal)}, state["warnings"])
            lib = self.recipient
            with lib.db() as db:
                self.assertIsNone(lib.protected_image_paths(db))
            folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
            lib.delete_folder(folder)
            self.assertEqual(cover.read_bytes(), foreign)
            fixtures.rebuild(lib)
        state = lib.scan()
        with lib.db() as db:
            before = db.total_changes
            protected = lib.protected_image_paths(db)
            self.assertEqual(db.total_changes, before)
            self.assertTrue({*images, cover} <= protected)
        for path in (*images, cover):
            self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
        result = lib.delete_entries([state["entries"][0]["id"]])
        self.assertLessEqual(set(map(str, images)), set(result["kept"]))
        fixtures.rebuild(lib)
        for path in (*images, cover):
            self.assertEqual(path.read_bytes(), foreign)

    @unittest.skipIf(os.name == "nt", "Windows keeps the published files open during cleanup")
    def test_warning_write_failure_as_the_journal_is_removed_keeps_both_paths(self):
        plan = self.plan("Castle")
        lib = self.recipient
        images = [lib.archive / name for name in plan.writes if name.startswith("images/")]
        cover, = (lib.archive / name for name in plan.writes if name.startswith("folder-images/"))
        foreign = fixtures.picture((122, 92), "WEBP")
        unlink = Path.unlink
        changed = []

        def late(path, *args, **kwargs):
            if path.name == "destinations.jsonl" and not changed and all(image.exists() for image in (*images, cover)):
                for image in (*images, cover):
                    image.write_bytes(foreign)
                changed.append(path)
            return unlink(path, *args, **kwargs)

        with lib.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        with mock.patch.object(Path, "unlink", late), self.assertRaises(importing.LibraryError) as caught:
            plan.apply()
        self.assertTrue(changed)
        self.assertTrue(set(map(str, (*images, cover))).issubset(caught.exception.values["unchecked"]))
        self.assert_protected_after_restarts(images, cover, foreign)
