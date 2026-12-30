"""Private probes for archive retention, verification progress and late installation conflicts."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import library, transfer

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class RetentionTest(unittest.TestCase):
    def test_last_check_can_keep_the_verified_file(self):
        with tempfile.TemporaryDirectory() as home:
            candidate = Path(home) / "candidate"
            candidate.write_bytes(b"only whole copy")
            digest = transfer.digest_file(candidate)
            identity = transfer.file_identity(candidate)
            missing = Path(home) / "missing"
            for check in (lambda: False, missing.stat, mock.Mock(side_effect=PermissionError)):
                self.assertFalse(transfer.take_back(candidate, digest, identity, check=check))
                self.assertEqual(candidate.read_bytes(), b"only whole copy")
            guard = mock.Mock(return_value=True)
            self.assertTrue(transfer.take_back(candidate, digest, identity, check=guard))
            guard.assert_called_once_with()
            self.assertFalse(candidate.exists())

    def test_last_check_cannot_substitute_a_different_file(self):
        with tempfile.TemporaryDirectory() as home:
            candidate = Path(home) / "candidate"
            candidate.write_bytes(b"ours")
            other = candidate.with_name("other")
            other.write_bytes(b"theirs")
            self.assertFalse(transfer.take_back(candidate, transfer.digest_file(candidate),
                                               transfer.file_identity(candidate), check=lambda: other.replace(candidate)))
            self.assertEqual((other if os.name == "nt" else candidate).read_bytes(), b"theirs")


class ArchiveProgressTest(unittest.TestCase):
    film = fixtures.SecondLookTest.film
    import_source = fixtures.WorkflowTest.import_source

    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(lambda: self.library.close())

    def reopen(self):
        self.library.close()
        self.library = library.Library(self.root / "state")
        return self.library.scan()

    def original_row(self, key):
        entry = next(row for row in self.library.state()["entries"] if row["id"] == key)
        return entry["originals"][0]

    def test_only_inactive_journals_warn_for_failed_seals_and_retained_backups(self):
        from whfm import importing
        folder = self.library.archive / (".whfm-import-" + "7" * 32)
        folder.mkdir()
        journal = folder / "destinations.jsonl"
        backup = folder / "0.old"
        backup.write_bytes(b"retained")
        journal.write_bytes(b"")
        importing.write_marker(folder, "publish", (1, "0" * 64))
        self.library.import_stages.add(folder)
        self.assertEqual(list(self.library.unlisted_originals()), [])
        self.library.import_stages.discard(folder)
        for _ in range(2):
            warnings = self.reopen()["warnings"]
            for path in (journal, backup):
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, warnings)
            self.assertEqual(backup.read_bytes(), b"retained")
            self.assertTrue(journal.exists())

    def test_pre_scan_originals_are_unconfirmed_until_verified_including_legacy_cache(self):
        key = self.import_source()
        path = Path(self.original_row(key)["path"])
        for clear, damage in ((False, False), (True, False), (True, True)):
            with self.subTest(clear=clear, damage=damage):
                if clear:
                    with self.library.db() as db:
                        db.execute("DROP TABLE archive_identities")
                if damage:
                    path.write_bytes(b"!" * len(self.original))
                self.library.close()
                self.library = library.Library(self.root / "state")
                row = self.original_row(key)
                self.assertTrue(row["there"])
                self.assertFalse(row["present"])
                self.library.scan()
                self.assertEqual(self.original_row(key)["present"], not damage)
                with self.library.db() as db:
                    self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                    self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_additional_canonical_original_in_known_folder_is_reported_without_reading_it(self):
        key = self.import_source()
        path = Path(self.original_row(key)["path"])
        data = fixtures.download(self.original, 7)
        other = path.with_name(hashlib.sha256(data).hexdigest() + path.suffix)
        other.write_bytes(data)
        (path.parent / "notes.mvar").write_bytes(data)
        (path.parent / ("e" * 64 + ".mvar")).mkdir()
        for present in (True, False):
            if not present:
                path.unlink()
            self.library.close()
            self.library = library.Library(self.root / "state")
            with mock.patch.object(library, "digest_file", wraps=transfer.digest_file) as read:
                state = self.library.scan()
            self.assertNotIn(other, [call.args[0] for call in read.call_args_list])
            self.assertEqual([w for w in state["warnings"] if w["code"] == "unlisted_original"],
                             [{"code": "unlisted_original", "path": str(other)}])
            self.assertEqual(len(state["entries"][0]["originals"]), 1)
            self.assertEqual(other.read_bytes(), data)

    def test_change_during_second_hash_invalidates_the_first_even_if_cache_write_fails(self):
        paths = {Path(self.original_row(self.film(f"film{i}", bytes([i]))[0])["path"]) for i in range(2)}
        for cached in (False, True):
            with self.subTest(cached=cached):
                with self.library.db() as db:
                    ordered = [self.library.archive / row[0] for row in db.execute("SELECT relative_path FROM originals")]
                    first, second = ordered
                    self.assertEqual(paths, set(ordered))
                    db.execute("DELETE FROM archive_identities WHERE path=?", (str(second),))
                    if not cached:
                        db.execute("DELETE FROM archive_identities")
                    db.execute("CREATE TRIGGER blocked BEFORE INSERT ON archive_identities "
                               "WHEN NEW.path LIKE '%" + second.name + "' BEGIN SELECT RAISE(FAIL, 'busy'); END")
                original = first.read_bytes()

                def change(path, *args):
                    if path == second:
                        old = first.stat()
                        first.write_bytes(original[:-1] + b"!")
                        os.utime(first, ns=(old.st_atime_ns, old.st_mtime_ns))
                    return transfer.digest_file(path, *args)

                with mock.patch.object(library, "digest_file", change):
                    state = self.library.scan()
                self.assertEqual([p for p in paths if not next(
                    item["present"] for row in state["entries"] for item in row["originals"] if item["path"] == str(p))], [first])
                self.assertTrue(any("busy" in w.get("detail", "") for w in state["warnings"]))
                with self.library.db() as db:
                    self.assertIsNone(db.execute("SELECT path FROM file_hashes WHERE path=?", (str(first),)).fetchone())
                    db.execute("DROP TRIGGER blocked")
                first.write_bytes(original)
                self.library.scan()

    def test_interrupted_scan_reuses_each_already_verified_original(self):
        paths = {Path(self.original_row(self.film(f"film{i}", bytes([i]))[0])["path"]) for i in range(3)}
        with self.library.db() as db:
            db.execute("DELETE FROM archive_identities")
        checked = []

        def interrupt(path, *args):
            if path in paths:
                checked.append(path)
                if len(checked) == 3:
                    raise library.StartupCancelled()
            return transfer.digest_file(path, *args)

        with mock.patch.object(library, "digest_file", interrupt), self.assertRaises(library.StartupCancelled):
            self.library.read_folders()
        with self.library.db() as db:
            self.assertEqual({Path(row[0]) for row in db.execute("SELECT path FROM archive_identities")}, set(checked[:2]))
        with mock.patch.object(library, "digest_file", wraps=transfer.digest_file) as read:
            self.reopen()
            self.reopen()
        self.assertEqual([call.args[0] for call in read.call_args_list if call.args[0] in paths], [checked[2]])

    def test_cache_commit_exchange_immediately_invalidates_the_original(self):
        key = self.import_source()
        path = Path(self.original_row(key)["path"])
        with self.library.db() as db:
            db.execute("DELETE FROM archive_identities")
        connect = library.connect
        replaced = []

        @contextmanager
        def late(root):
            with connect(root) as db:
                yield db
                if not replaced and db.in_transaction and db.execute(
                        "SELECT 1 FROM archive_identities WHERE path=?", (str(path),)).fetchone():
                    other = self.root / "replacement"
                    other.write_bytes(b"!" * len(original_bytes))
                    other.replace(path)
                    replaced.append(path)

        original_bytes = path.read_bytes()
        with mock.patch.object(library, "connect", late):
            self.library.scan()
        self.assertEqual(replaced, [path])
        self.assertFalse(self.original_row(key)["present"])
        self.reopen()
        self.assertFalse(self.original_row(key)["present"])
        self.assertEqual(self.source.read_bytes(), original_bytes)

    def test_archive_link_count_stays_invalid_until_the_other_name_is_removed(self):
        key, _ = self.film("links", b"film")
        path = Path(self.original_row(key)["path"])
        other = self.root / "additional"
        os.link(path, other)
        self.assertTrue(self.original_row(key)["there"])
        self.assertFalse(self.original_row(key)["present"])
        for _ in range(2):
            self.library.close()
            self.library = library.Library(self.root / "state")
            self.assertTrue(self.original_row(key)["there"])
            self.assertFalse(self.original_row(key)["present"])
            self.library.scan()
            self.assertFalse(self.original_row(key)["present"])
        with self.library.db() as db:
            self.assertFalse(self.library.holds(db, key))
        other.unlink()
        self.reopen()
        self.assertTrue(self.original_row(key)["present"])

    def test_map_and_film_reuse_guard_survives_commit_error(self):
        key = self.import_source()
        movie_key, movie = self.film("reuse", b"film")
        sources = {item["path"]: item["id"] for item in self.library.scan()["sources"]}
        caller = threading.current_thread()
        connect = library.connect
        for current, source in ((key, self.source), (movie_key, movie)):
            target = Path(self.original_row(current)["path"])
            original = target.read_bytes()
            competitor = self.root / "other"
            competitor.write_bytes(b"!" * len(original))
            attempted = []

            @contextmanager
            def fail(root):
                with connect(root) as db:
                    yield db
                    # The parallel initial scan also records sources. Fail the
                    # protected film transaction in the worker, not that scan.
                    if current == movie_key and threading.current_thread() is caller:
                        return
                    if not db.in_transaction or attempted:
                        return
                    if os.name == "nt":
                        with self.assertRaises(PermissionError):
                            competitor.replace(target)
                        with self.assertRaises(PermissionError):
                            target.write_bytes(b"!" * len(original))
                    else:
                        competitor.replace(target)
                    attempted.append(True)
                    raise sqlite3.OperationalError("commit failed")

            with self.subTest(key=current), mock.patch.object(library, "connect", fail):
                if current == key:
                    with self.assertRaises(sqlite3.OperationalError):
                        self.library.archive_sources([sources[str(source)]])
                else:
                    self.library.archive_sources([sources[str(source)]])
                    self.library.transfer.thread.join(10)
                    status = self.library.transfer.snapshot()
                    self.assertEqual((status["files_done"], status["entry_ids"], status["error"]), (0, [], "operation_failed"))
            self.assertEqual(attempted, [True])
            self.assertEqual(self.original_row(current)["present"], os.name == "nt")
            self.assertEqual(target.read_bytes(), original if os.name == "nt" else b"!" * len(original))
            self.assertEqual(source.read_bytes(), original)

    def test_limit_is_checked_before_reading_the_published_movie_and_reports_actual_count(self):
        key, movie = self.film("limit", b"one")
        movie.unlink()
        for index in range(11):
            (movie.parent / f"prior{index}.mov").write_bytes(fixtures.sample_film(data=bytes([index])))
        late = movie.parent / "last.mov"
        other = fixtures.sample_film(data=b"other")
        verify = transfer.verify_copy
        listing = self.library.target_files

        def collide(folder, suffix):
            if movie.exists() and not late.exists():
                events.append("count")
                late.write_bytes(other)
            return listing(folder, suffix)

        def read(path, *args, **kwargs):
            if path == movie:
                events.append("read")
            return verify(path, *args, **kwargs)

        for batch in (False, True):
            events = []
            with self.subTest(batch=batch), mock.patch.object(transfer, "verify_copy", read), \
                    mock.patch.object(self.library, "target_files", collide):
                if batch:
                    self.library.install_batch([key], "temporary")
                else:
                    self.library.install(key)
                self.library.transfer.thread.join(10)
                status = self.library.transfer.snapshot()
                self.assertEqual(status["entry_ids"], [])
                self.assertEqual(events[0], "count")
                if os.name == "nt":
                    self.assertEqual(events, ["count"])
                self.assertEqual(status["results"][0]["reason"] if batch else status["error"], "target_full")
                values = status["results"][0]["values"] if batch else status["error_values"]
                self.assertEqual(values["count"], 12)
                self.assertEqual(len(list(movie.parent.glob("*.mov"))), 12)
                self.assertFalse(movie.exists())
                self.assertEqual(late.read_bytes(), other)
                late.unlink()

    def test_last_capacity_check_cannot_attach_a_second_name_and_report_success(self):
        key, movie = self.film("last", b"film")
        original = movie.read_bytes()
        movie.unlink()
        other = self.root / "other.mov"
        listing = self.library.target_files
        for batch in (False, True):
            def link(folder, suffix):
                files = listing(folder, suffix)
                if movie.exists() and not other.exists():
                    with self.library.db() as db:
                        if db.execute("SELECT 1 FROM installations WHERE path=?", (str(movie),)).fetchone():
                            os.link(movie, other)
                return files

            with self.subTest(batch=batch), mock.patch.object(self.library, "target_files", link):
                if batch:
                    self.library.install_batch([key], "temporary")
                else:
                    self.library.install(key)
                self.library.transfer.thread.join(10)
                status = self.library.transfer.snapshot()
                self.assertEqual(status["entry_ids"], [])
                self.assertEqual(status["results"][0]["reason"] if batch else status["error"], "file_access")
                self.assertFalse(movie.exists())
                self.assertEqual(other.read_bytes(), original)
                with self.library.db() as db:
                    self.assertIsNone(db.execute("SELECT 1 FROM installations WHERE path=?", (str(movie),)).fetchone())
                other.unlink()

    def test_swapping_mcc_and_reclaimer_roots_does_not_revive_a_stale_installation(self):
        key, movie = self.film("moved", b"original")
        movie.unlink()
        self.library.install(key)
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [key])
        other = self.root / "other"
        other.mkdir()
        self.library.save_settings({"mcc_root": str(other), "reclaimer_root": str(self.mcc)})
        self.reopen()
        entry, = self.library.state()["entries"]
        self.assertEqual(entry["installations"], [])
        self.assertTrue(movie.is_file())
