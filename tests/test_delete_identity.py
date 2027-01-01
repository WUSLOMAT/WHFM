"""An original absent from the confirmation cannot become a deletion target later."""

import os
from pathlib import Path
import unittest
from unittest.mock import patch

import test_archive_upgrade as upgrade
import test_workflow as fixtures
from whfm import importing, library

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class DeleteIdentityTest(unittest.TestCase):
    setUp = upgrade.ArchiveUpgradeTest.setUp
    put = upgrade.ArchiveUpgradeTest.put
    archive = upgrade.ArchiveUpgradeTest.archive
    sources = upgrade.ArchiveUpgradeTest.sources
    blocked_shared = upgrade.ArchiveUpgradeTest.blocked_shared

    def question(self, key):
        entry = next(e for e in self.library.scan()["entries"] if e["id"] == key)
        post = fixtures.WorkflowTest.served(self)
        body = {"archive": str(self.library.archive), "entry_ids": [key], "revisions": {key: entry["revision"]}}
        return lambda: post("entry/delete", body)

    def test_return_during_revision_read_requires_another_confirmation(self):
        key, other, paths, data = self.blocked_shared()
        paths[key].unlink()
        delete = self.question(key)
        read = library.padding_revisions

        def restore(root, db):
            result = read(root, db)
            if not paths[key].exists():
                paths[key].write_bytes(data)
            return result

        with patch.object(library, "padding_revisions", restore):
            status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(paths[key].read_bytes(), data)
        self.assertFalse(paths[other].exists())
        entries = {e["id"]: e for e in self.library.state()["entries"]}
        self.assertEqual((entries[key]["pending_copies"], entries[other]["pending_copies"]), (1, 0))

    def test_missing_folder_returning_after_commit_keeps_last_shared_copy(self):
        key, other, paths, data = self.blocked_shared()
        folder = paths[key].parent
        away = self.root / "away"
        folder.rename(away)
        delete = self.question(key)
        remove = importing.remove_repairs

        def restore(*args):
            away.rename(folder)
            return remove(*args)

        with patch.object(importing, "remove_repairs", restore):
            status, result = delete()
        self.assertEqual(status, 200)
        self.assertIn(str(paths[key]), result["kept"])
        self.assertEqual(paths[key].read_bytes(), data)
        self.assertFalse(paths[other].exists())
        self.assertEqual([entry["id"] for entry in result["state"]["entries"]], [other])

    def test_pending_copy_returns_during_transaction_rolls_back_deletion(self):
        key, _, paths, data = self.blocked_shared()
        paths[key].unlink()
        delete = self.question(key)
        protect = self.library.protect_legacy_targets

        def restore(db):
            protect(db)
            paths[key].write_bytes(data)

        with patch.object(self.library, "protect_legacy_targets", restore):
            status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(paths[key].read_bytes(), data)
        self.assertEqual(len(self.library.state()["entries"]), 2)

    def test_returned_registered_original_and_new_part_after_commit_are_preserved(self):
        data = fixtures.sample("Plain")
        source = self.put("plain.mvar", data)
        row, = self.archive(source.name)["state"]["entries"]
        path = Path(row["originals"][0]["path"])
        part = path.with_suffix(".mvar.part")
        path.unlink()
        delete = self.question(row["id"])
        remove = importing.remove_repairs

        def restore(*args):
            path.write_bytes(data)
            part.write_bytes(data)
            return remove(*args)

        with patch.object(importing, "remove_repairs", restore):
            status, result = delete()
        self.assertEqual(status, 200)
        self.assertCountEqual(result["kept"], [str(path), str(part)])
        self.assertEqual((path.read_bytes(), part.read_bytes()), (data, data))

    def test_replaced_copy_with_identical_bytes_invalidates_the_pending_question(self):
        key, other, paths, data = self.blocked_shared()
        delete = self.question(key)
        replacement = self.root / "replacement"
        replacement.write_bytes(data)
        original = self.library.protect_legacy_targets

        def replace(db):
            original(db)
            replacement.replace(paths[key])

        with patch.object(self.library, "protect_legacy_targets", replace):
            status, result = delete()
        self.assertEqual((status, result.get("error")), (400, "delete_changed"))
        self.assertEqual(paths[key].read_bytes(), data)
        self.assertFalse(paths[other].exists())
        self.assertEqual(len(self.library.state()["entries"]), 2)

    @unittest.skipUnless(os.name == "nt", "Windows filename comparison")
    def test_report_lists_renamed_extension_and_part_once_with_actual_case(self):
        key, _, paths, _ = self.blocked_shared()
        upper = paths[key].with_suffix(".BIN")
        paths[key].rename(upper)
        upper.write_bytes(b"other")
        part = upper.with_suffix(".BIN.part")
        part.write_bytes(b"also other")
        status, result = self.question(key)()
        self.assertEqual(status, 200)
        self.assertCountEqual(result["kept"] + result["other_files"], [str(upper), str(part)])
        self.assertEqual((upper.read_bytes(), part.read_bytes()), (b"other", b"also other"))
