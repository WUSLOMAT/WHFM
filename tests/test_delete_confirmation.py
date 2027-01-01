"""An unconfirmed original cannot authorize removing a later repair or the only remaining copy."""

from pathlib import Path
import os
import unittest
from unittest.mock import patch

import test_archive_upgrade as upgrade
import test_workflow as fixtures
from whfm import library

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class DeleteConfirmationTest(unittest.TestCase):
    setUp = upgrade.ArchiveUpgradeTest.setUp
    put = upgrade.ArchiveUpgradeTest.put
    archive = upgrade.ArchiveUpgradeTest.archive
    sources = upgrade.ArchiveUpgradeTest.sources
    blocked_shared = upgrade.ArchiveUpgradeTest.blocked_shared

    def request(self, *keys):
        state = self.library.scan()
        revisions = {e["id"]: e["revision"] for e in state["entries"] if e["id"] in keys}
        post = fixtures.WorkflowTest.served(self)
        return lambda: post("entry/delete", {"archive": str(self.library.archive), "entry_ids": keys, "revisions": revisions})

    def test_repair_during_another_damaged_original_check_blocks_batch(self):
        data = fixtures.sample_gametype("Shared")
        a, b = self.put("a.bin", data), self.put("b.bin", data, "Halo3ODST")
        keys = self.archive(a.name, b.name)["entry_ids"]
        paths = {e["id"]: Path(e["originals"][0]["path"]) for e in self.library.state()["entries"]}
        for path in (a, b):
            path.unlink()
        for path in paths.values():
            path.write_bytes(b"damaged")
        delete = self.request(*keys)
        read = library.digest_file
        repaired = []

        def repair(path, *args):
            if path == paths[keys[1]] and not repaired:
                paths[keys[0]].write_bytes(data)
                repaired.append(True)
            return read(path, *args)

        with patch.object(library, "digest_file", repair):
            status, result = delete()
        self.assertTrue(repaired)
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(paths[keys[0]].read_bytes(), data)
        state = {e["id"]: e for e in self.library.state()["entries"]}
        self.assertTrue(state[keys[0]]["originals"][0]["present"])
        self.assertFalse(state[keys[1]]["originals"][0]["present"])

    def test_repair_during_unrelated_pending_check_blocks_single_deletion(self):
        self.blocked_shared()
        data = fixtures.sample("Map")
        source = self.put("third.mvar", data)
        key, = self.archive(source.name)["entry_ids"]
        source.unlink()
        path = Path(next(e for e in self.library.state()["entries"] if e["id"] == key)["originals"][0]["path"])
        path.write_bytes(b"damaged")
        delete = self.request(key)
        read = library.padding_revisions
        restored = []

        def repair(*args):
            if not restored:
                path.write_bytes(data)
                restored.append(True)
            return read(*args)

        with patch.object(library, "padding_revisions", repair):
            status, result = delete()
        self.assertTrue(restored)
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(path.read_bytes(), data)
        entry = next(e for e in self.library.state()["entries"] if e["id"] == key)
        self.assertTrue(entry["originals"][0]["present"])

    def test_repair_during_the_first_read_cancels_even_without_other_entries(self):
        data = fixtures.sample("During the read")
        source = self.put("one.mvar", data)
        row, = self.archive(source.name)["state"]["entries"]
        source.unlink()
        path = Path(row["originals"][0]["path"])
        path.write_bytes(b"damaged")
        delete = self.request(row["id"])
        read = library.digest_file
        repaired = []

        def finish(path_read, *args):
            result = read(path_read, *args)
            if path_read == path and not repaired:
                path.write_bytes(data)
                repaired.append(True)
            return result

        with patch.object(library, "digest_file", finish):
            status, result = delete()
        self.assertTrue(repaired)
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(path.read_bytes(), data)
        self.assertTrue(self.library.state()["entries"][0]["originals"][0]["present"])

    def test_vanished_mcc_copy_requires_a_new_question_and_refreshes_sources(self):
        key, _, paths, data = self.blocked_shared()
        delete = self.request(key)
        for source in self.mcc.rglob("*.bin"):
            source.unlink()
        status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertFalse(self.library.state()["sources"])
        self.assertEqual(paths[key].read_bytes(), data)
        status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))

    def test_failed_rescan_drops_unverified_mcc_locations_and_keeps_original(self):
        key, _, paths, data = self.blocked_shared()
        delete = self.request(key)
        for source in self.mcc.rglob("*.bin"):
            if source.name != "odst.bin":
                source.unlink()
        with patch.object(self.library, "read_folders", side_effect=OSError("unavailable")):
            status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        state = self.library.state()
        self.assertTrue(state["scan_failed"])
        self.assertEqual([s["filename"] for s in state["sources"]], ["odst.bin"])
        self.assertEqual(paths[key].read_bytes(), data)

    def test_same_size_replacement_in_mcc_before_commit_cannot_authorize_deletion(self):
        key, _, paths, data = self.blocked_shared()
        delete = self.request(key)
        protect = self.library.protect_legacy_targets

        def replace(db):
            protect(db)
            for path in self.mcc.rglob("*.bin"):
                before = path.stat()
                path.write_bytes(b"x" * before.st_size)
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))

        with patch.object(self.library, "protect_legacy_targets", replace):
            status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(paths[key].read_bytes(), data)

    @unittest.skipUnless(os.name == "nt", "Windows filename comparison")
    def test_pending_paths_and_reveal_use_actual_case_and_check_the_bytes(self):
        key, _, paths, _ = self.blocked_shared()
        for source in self.mcc.rglob("*.bin"):
            source.unlink()
        upper = paths[key].with_suffix(".BIN")
        paths[key].rename(upper)
        part = upper.with_suffix(".BIN.part")
        part.write_bytes(b"other")
        state = self.library.scan()
        entry = next(e for e in state["entries"] if e["id"] == key)
        self.assertEqual(entry["pending_paths"], [str(upper)])
        self.assertEqual(entry["pending_copies"], 1)
        for path in (upper, part):
            self.assertIn({"code": "unlisted_original", "path": str(path)}, state["warnings"])
        self.library.close()
        self.library = library.Library(self.root / "state")
        self.addCleanup(self.library.close)
        state = self.library.scan()
        for path in (upper, part):
            self.assertIn({"code": "unlisted_original", "path": str(path)}, state["warnings"])
        with patch.object(library, "show_in_file_manager") as show:
            self.assertEqual(self.library.reveal_entry(key), {"shown": str(upper)})
            upper.write_bytes(b"substituted")
            with self.assertRaisesRegex(library.LibraryError, "reveal_denied"):
                self.library.reveal_entry(key)
            show.assert_called_once_with(upper)
        self.assertFalse(next(e for e in self.library.state()["entries"] if e["id"] == key)["pending_paths"])
