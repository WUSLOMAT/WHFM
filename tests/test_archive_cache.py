"""Refresh cached archive originals using only private, synthetic data."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import library
from whfm.transfer import digest_file

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class ArchiveCacheTest(unittest.TestCase):
    film = fixtures.SecondLookTest.film
    import_source = fixtures.WorkflowTest.import_source

    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(lambda: self.library.close())

    def scanned_original(self):
        entry, = self.library.scan()["entries"]
        return entry["originals"][0]

    def reopen(self):
        self.library.close()
        self.library = library.Library(self.root / "state")

    def replace(self, path, data):
        before = path.stat()
        other = self.root / "replacement"
        other.write_bytes(data)
        os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
        other.replace(path)
        after = path.stat()
        self.assertFalse(os.path.samestat(before, after))
        self.assertEqual((before.st_size, before.st_mtime_ns), (after.st_size, after.st_mtime_ns))

    def test_replaced_movie_is_damaged_even_with_same_header_size_and_time(self):
        _, movie = self.film("original", b"x" * 8192)
        expected = movie.read_bytes()
        path = Path(self.scanned_original()["path"])
        changed = expected[:-1] + b"Y"
        self.assertEqual(expected[:fixtures.HEADER_SIZE], changed[:fixtures.HEADER_SIZE])
        self.replace(path, changed)
        self.reopen()
        self.assertFalse(self.scanned_original()["present"])
        self.assertFalse(self.scanned_original()["present"])
        self.assertEqual(path.read_bytes(), changed)
        self.assertEqual(movie.read_bytes(), expected)
        self.replace(path, expected)
        self.assertTrue(self.scanned_original()["present"])
        self.reopen()
        with mock.patch.object(library, "digest_file", wraps=digest_file) as read:
            self.assertTrue(self.scanned_original()["present"])
        self.assertNotIn(mock.call(path), read.call_args_list)

    def test_byte_identical_replacement_is_verified_once(self):
        self.import_source()
        path = Path(self.scanned_original()["path"])
        self.replace(path, self.original)
        with mock.patch.object(library, "digest_file", wraps=digest_file) as read:
            self.assertTrue(self.scanned_original()["present"])
            self.reopen()
            self.assertTrue(self.scanned_original()["present"])
        self.assertEqual(read.call_args_list.count(mock.call(path)), 1)

    @unittest.skipUnless(os.name == "nt", "Windows ChangeTime")
    def test_in_place_film_edit_with_restored_last_write_time_rechecks_source_and_archive(self):
        _, movie = self.film("original", b"x" * 8192)
        path = Path(self.scanned_original()["path"])
        expected = movie.read_bytes()
        changed = expected[:-1] + b"Y"
        for file in (movie, path):
            before = file.stat()
            file.write_bytes(changed)
            os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertTrue(os.path.samestat(before, file.stat()))
        self.reopen()
        self.assertFalse(self.scanned_original()["present"])
        source = next(s for s in self.library.sources.values() if s["path"] == str(movie))
        self.assertEqual(source["metadata"]["raw_digest"], digest_file(movie))
        with mock.patch.object(library, "digest_file", wraps=digest_file) as read:
            self.assertFalse(self.scanned_original()["present"])
        self.assertNotIn(mock.call(movie), read.call_args_list)

    def test_old_library_checks_existing_hash_once_and_preserves_four_column_writes(self):
        self.import_source()
        path = Path(self.scanned_original()["path"])
        with self.library.db() as db:
            db.execute("DROP TABLE archive_identities")
            self.assertTrue(db.execute("SELECT 1 FROM file_hashes WHERE path=?", (str(path),)).fetchone())
        self.reopen()
        with mock.patch.object(library, "digest_file", wraps=digest_file) as read:
            self.assertTrue(self.scanned_original()["present"])
            self.reopen()
            self.assertTrue(self.scanned_original()["present"])
        self.assertEqual(read.call_args_list.count(mock.call(path)), 1)
        with self.library.db() as db:
            record = db.execute("SELECT * FROM file_hashes WHERE path=?", (str(path),)).fetchone()
            db.execute("INSERT OR REPLACE INTO file_hashes VALUES (?, ?, ?, ?)", tuple(record))
            self.assertIsNone(db.execute("SELECT 1 FROM archive_identities WHERE path=?", (str(path),)).fetchone())
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_missing_identity_requires_full_read(self):
        self.import_source()
        path = Path(self.scanned_original()["path"])
        stat = Path.stat

        def no_id(candidate, *args, **kwargs):
            facts = stat(candidate, *args, **kwargs)
            return mock.Mock(wraps=facts, st_dev=facts.st_dev, st_ino=0, st_size=facts.st_size,
                             st_mode=facts.st_mode, st_mtime_ns=facts.st_mtime_ns, st_ctime_ns=facts.st_ctime_ns,
                             st_birthtime_ns=1) if candidate == path else facts

        for unavailable in (mock.patch.object(library, "archive_change_time", return_value=None),
                            mock.patch.object(Path, "stat", no_id)):
            with unavailable, mock.patch.object(library, "digest_file", wraps=digest_file) as read:
                self.assertTrue(self.scanned_original()["present"])
                self.assertTrue(self.scanned_original()["present"])
            self.assertEqual(read.call_args_list.count(mock.call(path)), 2)

    def test_changed_during_verification_is_never_cached_as_whole(self):
        self.import_source()
        path = Path(self.scanned_original()["path"])
        with self.library.db() as db:
            db.execute("DELETE FROM file_hashes WHERE path=?", (str(path),))
        damaged = self.original[:-1] + bytes([self.original[-1] ^ 1])

        def verify_then_replace(candidate):
            digest = digest_file(candidate)
            if candidate == path:
                self.replace(path, damaged)
            return digest

        with mock.patch.object(library, "digest_file", verify_then_replace):
            self.assertFalse(self.scanned_original()["present"])
        self.reopen()
        self.assertFalse(self.scanned_original()["present"])
        self.assertEqual(path.read_bytes(), damaged)
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM file_hashes WHERE path=?", (str(path),)).fetchone())
