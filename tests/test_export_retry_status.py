"""Rechecking a repaired archive path updates the status from the bytes read."""

from contextlib import closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_workflow as fixtures
from whfm import sharing
from whfm.library import Library

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class ExportRetryStatusTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-export-retry-")))
        mcc = root / "MCC"
        folder = mcc / "Temporary" / "UserContent" / "Halo3" / "Map"
        folder.mkdir(parents=True)
        self.data = fixtures.sample("Original")
        (folder / "test.mvar").write_bytes(self.data)
        self.library = Library(root / "state")
        self.addCleanup(self.library.close)
        self.library.save_settings({
            "mcc_root": str(mcc), "reclaimer_root": str(root / "Reclaimer"), "never_lookup": True,
        })
        source, = self.library.scan()["sources"]
        entry, = self.library.archive_sources([source["id"]])["state"]["entries"]
        self.entry_id = entry["id"]
        self.path = Path(entry["originals"][0]["path"])
        self.path.write_bytes(bytes(len(self.data)))
        entry, = self.library.scan()["entries"]
        self.assertFalse(entry["originals"][0]["present"])

    def export_after_replacement(self, replacement, *, at_open=False, first_reason="damaged"):
        original = sharing.original
        resolve_path = Path.resolve
        reasons = []
        replaced = False

        def replace(path, *args, **kwargs):
            nonlocal replaced
            if at_open and not replaced and path == self.path and len(reasons) == 1:
                replaced = True
                path.write_bytes(replacement)
            return resolve_path(path, *args, **kwargs)

        def replace_after_failed_read(*args):
            data, reason = original(*args)
            reasons.append(reason)
            if len(reasons) == 1:
                self.assertEqual(reason, first_reason)
                if not at_open:
                    self.path.write_bytes(replacement)
            return data, reason

        with patch.object(sharing, "original", side_effect=replace_after_failed_read), patch.object(Path, "resolve", replace):
            package = self.enterContext(closing(sharing.prepare(self.library, selection=[self.entry_id])))
        self.assertEqual(len(reasons), 2)
        if at_open:
            self.assertTrue(replaced)
        return package

    def test_repaired_original_is_exported_and_confirmed_without_a_scan(self):
        package = self.export_after_replacement(self.data)
        self.assertFalse(package.preview["skipped"])
        with ZipFile(package.file) as archive:
            self.assertEqual(archive.read("files/1.mvar"), self.data)
        entry, = self.library.state()["entries"]
        self.assertTrue(entry["originals"][0]["present"])

    def test_different_variant_at_same_path_is_skipped_and_stays_damaged(self):
        replacement = fixtures.sample("Wrong map")
        package = self.export_after_replacement(replacement)
        skipped, = package.preview["skipped"]
        self.assertEqual(skipped["reason"], "damaged")
        with ZipFile(package.file) as archive:
            self.assertNotIn("files/1.mvar", archive.namelist())
        entry, = self.library.state()["entries"]
        self.assertFalse(entry["originals"][0]["present"])
        self.assertEqual(self.path.read_bytes(), replacement)

    def test_repair_just_before_opening_is_confirmed(self):
        package = self.export_after_replacement(self.data, at_open=True)
        self.assertFalse(package.preview["skipped"])
        with ZipFile(package.file) as archive:
            self.assertEqual(archive.read("files/1.mvar"), self.data)
        entry, = self.library.state()["entries"]
        self.assertTrue(entry["originals"][0]["present"])

    def test_missing_original_restored_just_before_opening_is_confirmed(self):
        self.path.unlink()
        self.library.scan()
        package = self.export_after_replacement(self.data, at_open=True, first_reason="missing")
        self.assertFalse(package.preview["skipped"])
        with ZipFile(package.file) as archive:
            self.assertEqual(archive.read("files/1.mvar"), self.data)
        entry, = self.library.state()["entries"]
        self.assertTrue(entry["originals"][0]["present"])

    def test_missing_original_replaced_just_before_opening_is_rejected(self):
        self.path.unlink()
        replacement = fixtures.sample("Wrong map")
        package = self.export_after_replacement(replacement, at_open=True, first_reason="missing")
        skipped, = package.preview["skipped"]
        self.assertEqual(skipped["reason"], "damaged")
        with ZipFile(package.file) as archive:
            self.assertNotIn("files/1.mvar", archive.namelist())
        entry, = self.library.state()["entries"]
        self.assertFalse(entry["originals"][0]["present"])
        self.assertEqual(self.path.read_bytes(), replacement)

    def test_change_during_read_retries_before_exporting(self):
        self.path.write_bytes(self.data)
        inode = self.path.stat().st_ino
        read_facts = os.fstat
        calls = 0
        replacement = fixtures.sample("Wrong map")

        def change_during_read(fd):
            nonlocal calls
            facts = read_facts(fd)
            if facts.st_ino == inode:
                calls += 1
                if calls == 2:
                    self.path.write_bytes(replacement)
                    return read_facts(fd)
            return facts

        with patch.object(sharing.os, "fstat", side_effect=change_during_read):
            package = self.enterContext(closing(sharing.prepare(self.library, selection=[self.entry_id])))
        self.assertEqual(calls, 4)
        skipped, = package.preview["skipped"]
        self.assertEqual(skipped["reason"], "damaged")
        with ZipFile(package.file) as archive:
            self.assertNotIn("files/1.mvar", archive.namelist())
        entry, = self.library.state()["entries"]
        self.assertFalse(entry["originals"][0]["present"])
