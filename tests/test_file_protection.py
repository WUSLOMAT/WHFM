"""Late collisions and catalog rollback with private MCC files."""

from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm.library import Library, LibraryError, connect
from whfm import transfer
from whfm.transfer import copy_file, publish_new, write_whole

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class WriteWholeTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows handle operations")
    def test_backup_rename_rejects_identical_replacement_before_open(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder).resolve() / "0.old"
            target, other = source.with_name("original"), source.with_name("other")
            source.write_bytes(b"damaged")
            other.write_bytes(source.read_bytes())
            identity, digest = transfer.file_identity(source), transfer.digest_file(source)
            open_file = transfer._win_file

            def replace(path, **options):
                other.replace(source)
                return open_file(path, **options)

            with mock.patch.object(transfer, "_win_file", replace), self.assertRaises(OSError):
                transfer.rename_verified(source, target, identity, digest)
            self.assertFalse(target.exists())
            self.assertEqual(source.read_bytes(), b"damaged")
            self.assertNotEqual(transfer.file_identity(source)[:2], identity[:2])

    @unittest.skipUnless(os.name == "nt", "Windows handle operations")
    def test_backup_rename_protects_the_verified_handle_and_never_replaces(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder).resolve() / "0.old"
            target, other = source.with_name("original"), source.with_name("other")
            source.write_bytes(b"damaged")
            other.write_bytes(b"foreign")
            identity, digest = transfer.file_identity(source), transfer.digest_file(source)
            change = transfer._win_change

            def replace(stream, destination):
                with self.assertRaises(PermissionError):
                    other.replace(source)
                with self.assertRaises(PermissionError):
                    source.write_bytes(b"foreign")
                return change(stream, destination)

            with self.assertRaises(OSError):
                transfer.rename_verified(source, target, identity, transfer.digest_file(other))
            target.write_bytes(b"occupied")
            with self.assertRaises(OSError):
                transfer.rename_verified(source, target, identity, digest)
            self.assertEqual(target.read_bytes(), b"occupied")
            target.unlink()
            with mock.patch.object(transfer, "_win_change", side_effect=replace) as rename:
                transfer.rename_verified(source, target, identity, digest)
            rename.assert_called_once()
            self.assertEqual(other.read_bytes(), b"foreign")
            self.assertFalse(source.exists())
            self.assertEqual(target.read_bytes(), b"damaged")
            self.assertEqual(transfer.file_identity(target)[:2], identity[:2])

    def test_publication_failure_checks_for_an_independent_source_before_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "movie.mov"
            part = Path(folder) / "movie.whfm-part"
            verify = transfer.verify_copy

            def fail(path, *args, **kwargs):
                result = verify(path, *args, **kwargs)
                if path == target and not checked.called:
                    checked()
                    raise OSError("failed final check")
                return result

            for available in (True, False):
                part.write_bytes(b"only recording")
                checked = mock.Mock()
                source = mock.Mock(return_value=available)
                with mock.patch.object(transfer, "verify_copy", fail):
                    with self.assertRaises(OSError if available else transfer.UnconfirmedCopy):
                        publish_new(part, target, part.lstat(), transfer.digest_file(part), rollback_check=source)
                source.assert_called_once_with()
                self.assertEqual(target.exists(), not available)
            self.assertEqual(target.read_bytes(), b"only recording")

    def test_missing_file_id_is_not_permission_to_publish_or_delete(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "copy.bin"
            part = Path(folder) / "copy.whfm-part"
            part.write_bytes(b"other")
            facts = part.lstat()
            missing = mock.Mock(st_ino=0, st_dev=facts.st_dev, st_mode=facts.st_mode)
            expected = transfer.digest_file(part)
            with mock.patch.object(Path, "lstat", return_value=missing):
                with self.assertRaises(OSError):
                    publish_new(part, target, missing, expected)
                self.assertFalse(transfer.discard_part(part, missing, expected=expected))
                self.assertFalse(transfer.take_back(part, expected, (facts.st_dev, 0)))
            self.assertEqual(part.read_bytes(), b"other")
            self.assertFalse(target.exists())

    def test_prepublication_callback_runs_exactly_once(self):
        with tempfile.TemporaryDirectory() as folder:
            check = mock.Mock()
            write_whole(Path(folder) / "map.mvar", b"map", check=check)
            check.assert_called_once_with()

    def test_explicit_replacement_and_foreign_part(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "copy.bin"
            part = Path(folder) / "copy.whfm-part"
            part.write_bytes(b"other writer")
            with self.assertRaises(FileExistsError):
                write_whole(target, b"ours", part)
            self.assertEqual(part.read_bytes(), b"other writer")
            self.assertFalse(target.exists())
            with self.assertRaises(FileExistsError):
                write_whole(target, b"ours", check=lambda: target.write_bytes(b"theirs"))
            self.assertEqual(target.read_bytes(), b"theirs")
            write_whole(target, b"ours", replace=True)
            self.assertEqual(target.read_bytes(), b"ours")
            self.assertEqual(set(target.parent.iterdir()), {target, part})

    def test_check_rewrites_the_same_part_without_changing_its_size(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "copy.bin"
            part = Path(folder) / "copy.whfm-part"
            for replace in (False, True):
                if replace:
                    target.write_bytes(b"old")
                with self.assertRaises(OSError):
                    write_whole(target, b"ours", part, replace=replace, check=lambda: part.write_bytes(b"edit"))
                self.assertEqual(target.read_bytes() if target.exists() else None, b"old" if replace else None)

    def test_check_swaps_part_before_publication_or_refusal(self):
        for replace, refuse in ((False, False), (True, False), (False, True)):
            with self.subTest(replace=replace, refuse=refuse), tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / "copy.bin"
                part = Path(folder) / "copy.whfm-part"
                if replace:
                    target.write_bytes(b"old")

                def swap():
                    other = Path(folder) / "other"
                    other.write_bytes(b"foreign")
                    other.replace(part)
                    if refuse:
                        raise PermissionError("refused")

                with self.assertRaises(PermissionError if refuse else OSError):
                    write_whole(target, b"ours", part, replace=replace, check=swap)
                if os.name == "nt" and not replace:
                    self.assertFalse(part.exists())  # the swap was blocked, only our own part was removed
                    self.assertEqual((Path(folder) / "other").read_bytes(), b"foreign")
                else:
                    self.assertEqual(part.read_bytes(), b"foreign")
                self.assertEqual(target.read_bytes() if target.exists() else None, b"old" if replace else None)

    @unittest.skipIf(os.name == "nt", "creating symlinks may require privileges")
    def test_symlink_back_to_the_original_part_is_not_our_directory_entry(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "copy.bin"
            part = Path(folder) / "copy.whfm-part"
            saved = Path(folder) / "saved"

            def redirect():
                part.rename(saved)
                part.symlink_to(saved)

            with self.assertRaises(OSError):
                write_whole(target, b"ours", part, check=redirect)
            self.assertTrue(part.is_symlink())
            self.assertEqual(saved.read_bytes(), b"ours")
            self.assertFalse(target.exists())

    @unittest.skipIf(os.name == "nt", "Windows uses exclusive rename")
    def test_no_overwriting_fallback_without_hard_links(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "copy.bin"
            with mock.patch("whfm.transfer.os.link", side_effect=PermissionError), self.assertRaises(PermissionError):
                write_whole(target, b"ours")
            self.assertEqual(list(target.parent.iterdir()), [])


class InstallationTest(unittest.TestCase):
    film = fixtures.SecondLookTest.film

    def setUp(self):
        # The fixture compares paths with resolved scan results (on macOS /var is a symlink).
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.WorkflowTest.setUp(self)

    def reopen(self, key, original):
        self.library.close()
        self.library = Library(self.root / "state")
        with fixtures.minutes_later(11):
            state = self.library.scan()
        self.assertFalse(state["scan_failed"])
        entry = next(row for row in state["entries"] if row["id"] == key)
        self.assertEqual(Path(entry["originals"][0]["path"]).read_bytes(), original)
        with self.library.db() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return entry, state["warnings"]

    def transfer(self, key, batch):
        if batch:
            self.library.install_batch([key], "temporary")
        else:
            self.library.install(key)
        self.library.transfer.thread.join(10)
        status = self.library.transfer.snapshot()
        self.assertFalse(status["running"])
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT path FROM installations WHERE entry_id = ?", (key,)).fetchone())
        if batch:
            result, = status["results"]
            if result["reason"] in ("batch_check", "batch_rollback"):
                self.assertEqual((result["status"], status["entry_ids"]), ("unconfirmed", []))
            else:
                self.assertEqual(result["status"], "rejected")
            return result["reason"]
        return status["error"]

    def test_failed_catalog_cleanup_does_not_prevent_over_limit_film_rollback(self):
        key, movie = self.film("late", b"film")
        original = movie.read_bytes()
        movie.unlink()
        for i in range(11):
            (movie.parent / f"prior{i}.mov").write_bytes(fixtures.sample_film(data=bytes([i])))
        arrival = movie.parent / "late-other.mov"
        other = fixtures.sample_film(data=b"other")

        @contextmanager
        def after_insert(archive):
            with connect(archive) as db:
                yield db
                inserted = db.in_transaction and db.execute("SELECT 1 FROM installations WHERE path=?",
                                                           (str(movie),)).fetchone()
            if inserted:
                arrival.write_bytes(other)

        for batch in (False, True):
            for blocked in (False, True):
                with self.subTest(batch=batch, blocked=blocked):
                    with self.library.db() as db:
                        db.execute("CREATE TRIGGER refused BEFORE DELETE ON installations BEGIN SELECT RAISE(FAIL, 'busy'); END")
                    rollback = mock.Mock(return_value=False) if blocked else transfer.take_back
                    with mock.patch("whfm.library.connect", after_insert), mock.patch("whfm.library.take_back", rollback):
                        if batch:
                            self.library.install_batch([key], "temporary")
                        else:
                            self.library.install(key)
                        self.library.transfer.thread.join(10)
                    job = self.library.transfer.snapshot()
                    self.assertFalse(job["running"])
                    self.assertEqual(job["entry_ids"], [])
                    reason, values = job["error"], job["error_values"]
                    if batch:
                        result, = job["results"]
                        self.assertEqual(result["status"], "unconfirmed" if blocked else "rejected")
                        reason, values = result["reason"], result["values"]
                    self.assertEqual(reason, "batch_rollback" if blocked else "target_full")
                    self.assertTrue(values["catalog_error"])
                    self.assertEqual(values["path"], str(movie))
                    self.assertEqual((values["count"], values["limit"]), (12 + blocked, 12))
                    self.assertEqual(len(list(movie.parent.glob("*.mov"))), 12 + blocked)
                    self.assertEqual(arrival.read_bytes(), other)
                    if blocked:
                        self.assertEqual(movie.read_bytes(), original)
                        movie.unlink()
                    self.assertFalse(movie.exists())
                    arrival.unlink()
                    with self.library.db() as db:
                        db.execute("DROP TRIGGER refused")
                        self.assertEqual(db.execute("DELETE FROM installations WHERE path=?", (str(movie),)).rowcount, 1)

    def test_last_film_survives_early_and_postcommit_capacity_rollback(self):
        key, movie = self.film("late", b"film")
        raw = movie.read_bytes()
        movie.unlink()
        source = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        for i in range(11):
            (movie.parent / f"prior{i}.mov").write_bytes(fixtures.sample_film(data=bytes([i])))
        arrival = movie.parent / "other.mov"
        other = fixtures.sample_film("Other", data=b"new")

        def intervene():
            if replace:
                source.write_bytes(other)
            else:
                source.unlink()
            arrival.write_bytes(other)

        def intercept(part, target, opened, expected, *, after_publish, **kwargs):
            def early():
                if not committed:
                    intervene()
                after_publish()
            return publish_new(part, target, opened, expected, after_publish=early, **kwargs)

        @contextmanager
        def after_insert(archive):
            with connect(archive) as db:
                yield db
                inserted = db.in_transaction and db.execute("SELECT 1 FROM installations WHERE path=?",
                                                           (str(movie),)).fetchone()
            if committed and inserted and not arrival.exists():
                intervene()

        for batch in (False, True):
            for committed, replace in ((False, False), (True, False), (True, True)):
                with self.subTest(batch=batch, committed=committed, replace=replace):
                    with self.library.db() as db:
                        db.execute("CREATE TRIGGER refused BEFORE DELETE ON installations BEGIN SELECT RAISE(FAIL, 'busy'); END")
                    with mock.patch("whfm.library.publish_new", intercept), mock.patch("whfm.library.connect", after_insert):
                        if batch:
                            self.library.install_batch([key], "temporary")
                        else:
                            self.library.install(key)
                        self.library.transfer.thread.join(10)
                    job = self.library.transfer.snapshot()
                    self.assertFalse(job["running"])
                    self.assertEqual(job["entry_ids"], [])
                    reason, values = job["error"], job["error_values"]
                    if batch:
                        result, = job["results"]
                        self.assertEqual(result["status"], "unconfirmed")
                        reason, values = result["reason"], result["values"]
                    self.assertIn(reason, ("batch_rollback", "batch_check"))
                    self.assertEqual(values["path"], str(movie))
                    self.assertEqual(bool(values.get("catalog_error")), committed)
                    self.assertEqual((values["count"], values["limit"]), (13, 12))
                    if os.name != "nt" and not committed:
                        part, = movie.parent.glob("*.whfm-part")
                        self.assertTrue(part.samefile(movie))
                        self.assertEqual(values["unchecked"], [str(part)])
                    self.assertEqual(movie.read_bytes(), raw)
                    self.assertEqual(arrival.read_bytes(), other)
                    self.assertEqual(len(list(movie.parent.glob("*.mov"))), 13)
                    if replace:
                        self.assertEqual(source.read_bytes(), other)
                    else:
                        self.assertFalse(source.exists())
                    with self.library.db() as db:
                        db.execute("DROP TRIGGER refused")
                        db.execute("DELETE FROM installations WHERE path=?", (str(movie),))
                    source.write_bytes(raw)
                    for part in movie.parent.glob("*.whfm-part"):
                        self.assertEqual(part.read_bytes(), raw)
                        part.unlink()
                    arrival.unlink()
                    movie.unlink()
                    self.library.scan()

    def test_limit_rechecked_after_verifying_part_and_after_publication(self):
        key, movie = self.film("limit", b"film")
        movie.unlink()
        for index in range(11):
            (movie.parent / f"prior{index}.mov").write_bytes(fixtures.sample_film(data=bytes([index])))
        last = movie.parent / "last.mov"
        other = fixtures.sample_film(data=b"other")
        verify = transfer.verify_copy

        def compete(path, *args, **kwargs):
            result = verify(path, *args, **kwargs)
            if path.suffix == phase and not last.exists():
                last.write_bytes(other)
            return result

        for batch in (False, True):
            for phase in (".whfm-part", ".mov"):
                with self.subTest(batch=batch, phase=phase), mock.patch.object(transfer, "verify_copy", compete):
                    self.assertEqual(self.transfer(key, batch), "target_full")
                    self.assertEqual(last.read_bytes(), other)
                    self.assertFalse(movie.exists())
                    self.assertEqual(len(list(movie.parent.iterdir())), 12)
                    self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [])
                    last.unlink()

    @unittest.skipUnless(os.name == "nt", "Windows handle operations")
    def test_windows_rename_and_delete_use_the_exact_verified_handle(self):
        key, movie = self.film("guard", b"film")
        movie.unlink()
        fixtures.SecondLookTest.fail_on(self, "installations")
        change = transfer._win_change
        events = []
        replacement = self.root / "other.mov"
        replacement.write_bytes(b"other")

        def compete(stream, target=None, **options):
            path = movie if target is None else next(movie.parent.glob("*.whfm-part"))
            with self.assertRaises(PermissionError):
                replacement.replace(path)
            with self.assertRaises(PermissionError):
                path.write_bytes(b"changed")
            events.append("delete" if target is None else "rename")
            return change(stream, target, **options)

        with mock.patch.object(transfer, "_win_change", compete):
            self.assertEqual(self.transfer(key, False), "operation_failed")
            self.assertEqual(self.transfer(key, True), "file_access")
        self.assertEqual(events, ["rename", "delete"] * 2)
        self.assertEqual(replacement.read_bytes(), b"other")
        self.assertEqual(list(movie.parent.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows read sharing")
    def test_read_lock_during_failed_commit_reports_remaining_file(self):
        key, movie = self.film("readlock", b"film")
        original = movie.read_bytes()
        movie.unlink()
        readers = []

        @contextmanager
        def fail(archive):
            with connect(archive) as db:
                yield db
                if db.in_transaction and db.execute("SELECT 1 FROM installations WHERE path=?", (str(movie),)).fetchone():
                    readers.append(movie.open("rb"))
                    with self.assertRaises(PermissionError):
                        movie.write_bytes(b"x" * len(original))
                    raise sqlite3.OperationalError("locked")

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.connect", fail):
                try:
                    self.assertEqual(self.transfer(key, batch), "batch_rollback")
                    status = self.library.transfer.snapshot()
                    details = status["results"][0]["values"] if batch else status["error_values"]
                    self.assertEqual(details, {"path": str(movie), "count": 1, "limit": 12})
                    self.assertEqual(status["entry_ids"], [])
                    self.assertEqual(readers[0].read(), original)
                finally:
                    while readers:
                        readers.pop().close()
                movie.unlink()

    def test_state_does_not_read_installations_outside_the_selected_roots(self):
        key, movie = self.film("former", b"film")
        movie.unlink()
        self.library.install(key)
        self.library.transfer.thread.join(10)
        self.assertTrue(self.library.state()["entries"][0]["installations"])
        other = self.root / "other"
        other.mkdir()
        original = Path.lstat

        def current(path, *args, **kwargs):
            self.assertNotEqual(path, movie)
            return original(path, *args, **kwargs)

        with mock.patch.object(Path, "lstat", current):
            self.library.save_settings({"mcc_root": str(other)})
            self.assertEqual(self.library.state()["entries"][0]["installations"], [])

    def test_batch_finish_preserves_old_part_warning_and_ignores_directories(self):
        key, movie = self.film("warning", b"film")
        movie.unlink()
        other = movie.parent / "other.whfm-part"
        other.write_bytes(b"foreign")
        (movie.parent / "folder.whfm-part").mkdir()
        with fixtures.minutes_later(11):
            self.library.install_batch([key], "temporary")
            self.library.transfer.thread.join(10)
            self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [key])
            warnings = self.library.state()["warnings"]
        self.assertEqual([w["path"] for w in warnings if w["code"] == "unverified_part"], [str(other)])
        self.assertEqual(other.read_bytes(), b"foreign")

    def test_late_target_verification_failure_never_confirms_or_removes_foreign_bytes(self):
        key, movie = self.film("changed", b"film")
        movie.unlink()
        verify = transfer.verify_copy

        def refuse(path, *args, **kwargs):
            if path == movie:
                raise PermissionError("locked")
            return verify(path, *args, **kwargs)

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch.object(transfer, "verify_copy", refuse):
                self.assertEqual(self.transfer(key, batch), "batch_check")
                status = self.library.transfer.snapshot()
                values = status["results"][0]["values"] if batch else status["error_values"]
                self.assertEqual(values["path"], str(movie))
                self.assertTrue(movie.exists())
                movie.unlink()

    def test_batch_copy_verification_does_not_hold_a_database_writer(self):
        key, movie = self.film("parallel", b"film")
        movie.unlink()
        verify = transfer.verify_copy
        checked = []

        def check_writer(path, *args, **kwargs):
            with sqlite3.connect(self.library.archive / "catalog.sqlite3", timeout=0) as db:
                db.execute("BEGIN IMMEDIATE")
                checked.append(path.suffix)
            db.close()
            return verify(path, *args, **kwargs)

        with mock.patch.object(transfer, "verify_copy", check_writer):
            self.library.install_batch([key], "temporary")
            self.library.transfer.thread.join(10)
        # POSIX verifies the temporary name again before unlinking the second hard link.
        self.assertEqual(checked, [".whfm-part"] * (1 if os.name == "nt" else 2) + [".mov"])
        self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [key])

    def test_change_during_commit_retracts_only_our_row_and_preserves_the_replacement(self):
        key, movie = self.film("late", b"film")
        original = movie.read_bytes()
        movie.unlink()
        replacement = original[:-1] + bytes([original[-1] ^ 1])

        def without_lock(part, target, opened, expected, **options):
            # Also exercise the post-commit check on Windows, where the normal handle denies this swap.
            return publish_new(part, target, opened, expected, check=options["check"])

        @contextmanager
        def replace_on_commit(archive):
            with connect(archive) as db:
                yield db
                if db.in_transaction and db.execute("SELECT 1 FROM installations WHERE path=?", (str(movie),)).fetchone():
                    other = self.root / "other"
                    other.write_bytes(replacement)
                    other.replace(movie)

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.publish_new", without_lock), \
                    mock.patch("whfm.library.connect", replace_on_commit):
                self.assertEqual(self.transfer(key, batch), "batch_check")
                self.assertEqual(movie.read_bytes(), replacement)
                self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [])
            entry, _ = self.reopen(key, original)
            self.assertEqual(entry["installations"], [])
            self.assertEqual(movie.read_bytes(), replacement)
            movie.unlink()

    def test_short_temporary_name_does_not_depend_on_the_final_name_length(self):
        key, movie = self.film("short", b"film")
        original = movie.read_bytes()
        movie.unlink()
        with self.library.db() as db:
            row = db.execute("SELECT * FROM originals WHERE entry_id=?", (key,)).fetchone()
        target = movie.with_name("x" * 230 + ".mov")
        with self.library.installation_copy(self.library.archive, row, target, None) as (part, opened):
            self.assertEqual(part.parent, movie.parent)
            self.assertEqual(part.read_bytes(), original)
            self.assertRegex(part.name, r"^[a-f0-9]{32}\.whfm-part$")
        self.assertFalse(part.exists())

    def test_old_installation_is_hidden_after_another_film_takes_its_path(self):
        key, movie = self.film("named", b"first")
        original = movie.read_bytes()
        movie.unlink()
        self.library.install(key)
        self.library.transfer.thread.join(10)
        entry, = self.library.state()["entries"]  # no scan since the copy
        self.assertEqual([row["path"] for row in entry["installations"]], [str(movie)])
        other = fixtures.sample_film("named", data=b"other")
        movie.write_bytes(other)
        entry, _ = self.reopen(key, original)
        self.assertEqual(entry["installations"], [])
        self.assertEqual(movie.read_bytes(), other)

    def test_content_changed_in_place_after_copy_is_not_installed(self):
        key, movie = self.film("edit", b"film")
        original = movie.read_bytes()
        movie.unlink()

        def rewrite(source, part, progress, opened):
            digest = copy_file(source, part, progress, opened)
            part.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
            return digest

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.copy_file", rewrite):
                self.assertEqual(self.transfer(key, batch), "file_access")
                entry, warnings = self.reopen(key, original)
                self.assertEqual(entry["installations"], [])
                self.assertFalse(movie.exists())
                part, = movie.parent.glob("*.whfm-part")
                self.assertEqual(part.read_bytes(), original[:-1] + bytes([original[-1] ^ 1]))
                self.assertIn({"code": "unverified_part", "path": str(part)}, warnings)
                part.unlink()

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_replacement_at_link_is_not_cataloged_or_cleaned_on_scan(self):
        key, movie = self.film("race", b"movie")
        original = movie.read_bytes()
        movie.unlink()
        link = os.link

        def swap(part, target):
            other = self.root / "foreign"
            other.write_bytes(b"foreign")
            other.replace(part)
            link(part, target)

        with mock.patch("whfm.transfer.os.link", swap):
            self.assertEqual(self.transfer(key, True), "batch_check")
        self.assertEqual(movie.read_bytes(), b"foreign")
        entry, warnings = self.reopen(key, original)
        self.assertEqual(entry["installations"], [])
        part, = movie.parent.glob("*.whfm-part")
        self.assertEqual(part.read_bytes(), b"foreign")
        self.assertIn({"code": "unverified_part", "path": str(part)}, warnings)

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_changed_target_during_link_is_never_confirmed(self):
        key, movie = self.film("link", b"film")
        original = movie.read_bytes()
        movie.unlink()
        link = os.link

        def change(part, target):
            link(part, target)
            if swap:
                other = self.root / "other"
                other.write_bytes(b"edited")
                other.replace(target)
            else:
                part.write_bytes(b"edited")

        for swap in (False, True):
            with self.subTest(swap=swap), mock.patch("whfm.transfer.os.link", change):
                self.assertEqual(self.transfer(key, True), "batch_check")
                entry, _ = self.reopen(key, original)
                self.assertEqual(entry["installations"], [])
                self.assertEqual(movie.read_bytes(), b"edited")
                movie.unlink()

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_last_film_part_survives_loss_of_source_and_published_name(self):
        key, movie = self.film("remaining", b"film")
        original = movie.read_bytes()
        movie.unlink()
        source = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        other = fixtures.sample_film("Other", data=b"new")
        for index in range(11):
            (movie.parent / f"prior{index}.mov").write_bytes(fixtures.sample_film(data=bytes([index])))

        def intervene(part, target, opened, expected, *, after_publish, **kwargs):
            def at_capacity():
                self.assertTrue(part.samefile(target))
                source.unlink()
                if replace:
                    replacement = self.root / "replacement"
                    replacement.write_bytes(other)
                    replacement.replace(target)
                else:
                    target.unlink()
                after_publish()

            return publish_new(part, target, opened, expected, after_publish=at_capacity, **kwargs)

        @contextmanager
        def reset_profile():
            try:
                yield
            finally:
                source.write_bytes(original)
                for remaining in movie.parent.glob("*.whfm-part"):
                    remaining.unlink()
                movie.unlink(missing_ok=True)
                self.library.scan()

        for batch in (False, True):
            for replace in (False, True):
                with self.subTest(batch=batch, replace=replace), reset_profile():
                    with mock.patch("whfm.library.publish_new", intervene):
                        self.assertEqual(self.transfer(key, batch), "batch_check")
                    job = self.library.transfer.snapshot()
                    values = job["results"][0]["values"] if batch else job["error_values"]
                    part, = movie.parent.glob("*.whfm-part")
                    self.assertEqual(values["path"], str(part))
                    self.assertEqual(bool(values.get("part_only")), not replace)
                    self.assertEqual((values["count"], values["limit"]), (12 if replace else 11, 12))
                    for _ in range(2):
                        self.library.close()
                        self.library = Library(self.root / "state")
                        with fixtures.minutes_later(11):
                            state = self.library.scan()
                        self.assertFalse(source.exists())
                        self.assertEqual(part.read_bytes(), original)
                        self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])
                        self.assertEqual(movie.exists(), replace)
                        if replace:
                            self.assertEqual(movie.read_bytes(), other)
                        self.assertEqual(self.library.state()["entries"][0]["installations"], [])

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_recheck_published_name_after_reading_the_complete_part(self):
        key, movie = self.film("late", b"film")
        raw = movie.read_bytes()
        movie.unlink()
        source = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        verify = transfer.verify_copy
        touched = []

        def exchange(path, *args, **kwargs):
            result = verify(path, *args, **kwargs)
            if not touched and path.suffix == ".whfm-part" and movie.exists():
                touched.append(path)
                source.write_bytes(b"changed")
                other = self.root / "other"
                other.write_bytes(b"foreign")
                other.replace(movie)
            return result

        with mock.patch.object(transfer, "verify_copy", exchange):
            self.assertEqual(self.transfer(key, False), "batch_check")
        part, = touched
        self.assertEqual(part.read_bytes(), raw)
        self.assertEqual(self.library.transfer.snapshot()["error_values"]["path"], str(part))
        self.assertEqual(movie.read_bytes(), b"foreign")
        self.assertEqual(source.read_bytes(), b"changed")

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_failure_to_remove_second_name_prevents_installation(self):
        key, movie = self.film("blocked", b"film")
        original = movie.read_bytes()
        movie.unlink()
        unlink = Path.unlink

        def refuse(path, *args, **kwargs):
            if path.suffix == ".whfm-part":
                raise PermissionError("locked")
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", refuse):
            self.assertEqual(self.transfer(key, False), "batch_check")
        status = self.library.transfer.snapshot()
        entry, warnings = self.reopen(key, original)
        self.assertFalse(movie.exists())
        self.assertEqual(entry["installations"], [])
        part, = movie.parent.glob("*.whfm-part")
        self.assertEqual(status["error_values"]["path"], str(part))
        self.assertTrue(status["error_values"]["part_only"])
        self.assertEqual(part.read_bytes(), original)
        self.assertIn({"code": "unverified_part", "path": str(part)}, warnings)

    def test_complete_part_without_target_reports_part_only_after_source_loss(self):
        key, movie = self.film("part", b"film")
        raw = movie.read_bytes()
        movie.unlink()
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])

        def lose_source(part, target, opened, expected, **kwargs):
            original.unlink()
            raise PermissionError("publication blocked")

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.publish_new", lose_source):
                self.assertEqual(self.transfer(key, batch), "batch_check")
                status = self.library.transfer.snapshot()
                values = status["results"][0]["values"] if batch else status["error_values"]
                part, = movie.parent.glob("*.whfm-part")
                self.assertEqual(values["path"], str(part))
                self.assertTrue(values["part_only"])
                self.assertEqual((values["count"], values["limit"]), (0, 12))
                self.assertFalse(movie.exists())
                self.assertEqual(part.read_bytes(), raw)
                original.write_bytes(raw)
                part.unlink()
                self.library.scan()

    def test_real_commit_failure_with_byte_identical_foreign_replacement(self):
        key, movie = self.film("commit", b"film")
        original = movie.read_bytes()
        movie.unlink()
        failures = []

        @contextmanager
        def fail_commit(archive):
            try:
                with connect(archive) as db:
                    yield db
                    if db.in_transaction and db.execute("SELECT 1 FROM installations WHERE entry_id = ?", (key,)).fetchone():
                        self.assertEqual(list(movie.parent.glob("*.whfm-part")), [])
                        self.assertEqual(movie.stat().st_nlink, 1)
                        other = self.root / "other"
                        other.write_bytes(original)
                        if os.name == "nt":
                            with self.assertRaises(PermissionError):
                                other.replace(movie)
                        else:
                            other.replace(movie)
                        db.execute("PRAGMA defer_foreign_keys = ON")
                        db.execute("UPDATE installations SET entry_id = 'missing' WHERE entry_id = ?", (key,))
            except sqlite3.IntegrityError as error:
                failures.append(error.sqlite_errorcode)
                raise

        with mock.patch("whfm.library.connect", fail_commit):
            self.library.install_batch([key], "temporary")
            self.library.transfer.thread.join(10)
        self.assertEqual(failures, [sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY])
        status = self.library.transfer.snapshot()
        result, = status["results"]
        if os.name == "nt":
            self.assertEqual((result["status"], result["reason"], status["entry_ids"]), ("rejected", "file_access", []))
            self.assertFalse(movie.exists())
            self.assertEqual((self.root / "other").read_bytes(), original)
        else:
            self.assertEqual((result["status"], result["reason"], status["entry_ids"]), ("unconfirmed", "batch_check", []))
            self.assertEqual(movie.read_bytes(), original)
        entry, _ = self.reopen(key, original)
        self.assertEqual(entry["installations"], [])
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT path FROM installations").fetchone())

    def test_occupied_map_part_is_not_a_final_target_collision(self):
        key = fixtures.WorkflowTest.import_source(self)
        original_open = Path.open

        def occupy(path, mode="r", *args, **kwargs):
            if mode == "xb" and path.suffix == ".whfm-part":
                path.write_bytes(b"foreign")
            return original_open(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", occupy), self.assertRaisesRegex(LibraryError, "file_access"):
            self.library.install(key, "test-profile")
        entry, warnings = self.reopen(key, self.original)
        part, = self.maps.glob("*.whfm-part")
        self.assertEqual(part.read_bytes(), b"foreign")
        self.assertEqual(entry["installations"], [])
        self.assertIn({"code": "unverified_part", "path": str(part)}, warnings)

    def test_other_film_arrives_at_publication(self):
        key, movie = self.film("race", b"our film")
        other = fixtures.sample_film("race", data=b"other film")

        def compete(part, target, opened, expected, **options):
            target.write_bytes(other)
            return publish_new(part, target, opened, expected, **options)

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.publish_new", compete):
                movie.unlink()
                self.assertEqual(self.transfer(key, batch), "target_exists")
                self.assertEqual(movie.read_bytes(), other)
                self.assertEqual(list(movie.parent.iterdir()), [movie])

    def test_occupied_film_part_belongs_to_another_writer(self):
        key, movie = self.film("busy", b"film")
        movie.unlink()

        def occupied(source, part, progress, opened):
            part.write_bytes(b"other writer")
            return copy_file(source, part, progress, opened)

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.copy_file", occupied):
                self.assertEqual(self.transfer(key, batch), "file_access")
                part, = movie.parent.iterdir()
                self.assertEqual(part.suffix, ".whfm-part")
                self.assertEqual(part.read_bytes(), b"other writer")
                part.unlink()

    def test_film_part_replaced_after_copy_is_never_installed(self):
        key, movie = self.film("changed", b"film")
        movie.unlink()

        def swap(source, part, progress, opened):
            digest = copy_file(source, part, progress, opened)
            other = self.root / "other"
            other.write_bytes(b"foreign")
            other.replace(part)
            return digest

        for batch in (False, True):
            with self.subTest(batch=batch), mock.patch("whfm.library.copy_file", swap):
                self.assertEqual(self.transfer(key, batch), "file_access")
                self.assertFalse(movie.exists())
                part, = movie.parent.iterdir()
                self.assertEqual(part.read_bytes(), b"foreign")
                part.unlink()

    def test_film_part_replaced_after_publication_is_not_removed(self):
        for batch in (False, True):
            with self.subTest(batch=batch):
                key, movie = self.film(f"late{batch}", b"film")
                original = movie.read_bytes()
                movie.unlink()

                def swap(part, target, opened, expected, **options):
                    published = publish_new(part, target, opened, expected, **options)
                    other = self.root / "other"
                    other.write_bytes(b"foreign")
                    other.replace(part)
                    return published

                with mock.patch("whfm.library.publish_new", swap):
                    if batch:
                        self.library.install_batch([key], "temporary")
                    else:
                        self.library.install(key)
                    self.library.transfer.thread.join(10)
                self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [key])
                self.assertEqual(movie.read_bytes(), original)
                part, = movie.parent.glob("*.whfm-part")
                self.assertEqual(part.read_bytes(), b"foreign")
                part.unlink()

    def test_late_map_collision_keeps_foreign_file_out_of_catalog(self):
        key = fixtures.WorkflowTest.import_source(self)
        other = fixtures.sample("Other map")

        def compete(part, target, opened, expected, **options):
            target.write_bytes(other)
            return publish_new(part, target, opened, expected, **options)

        with mock.patch("whfm.transfer.publish_new", compete), self.assertRaisesRegex(LibraryError, "target_exists"):
            self.library.install(key, "test-profile")
        target, = set(self.maps.iterdir()) - {self.unrelated}
        self.assertEqual(target.read_bytes(), other)
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT path FROM installations").fetchone())

    def test_failed_film_install_keeps_an_identical_replacement(self):
        key, movie = self.film("original", b"film")
        other = self.root / "other.mov"
        other.write_bytes(movie.read_bytes())
        movie.unlink()
        fixtures.SecondLookTest.fail_on(self, "installations")

        def replace(target, digest, published, *, check):
            other.replace(target)  # after the failed commit, before rollback acquires its handle
            return transfer.take_back(target, digest, published, check=check)

        with mock.patch("whfm.library.take_back", replace):
            self.assertEqual(self.transfer(key, False), "batch_check")
            self.assertEqual(self.library.transfer.snapshot()["error_values"]["path"], str(movie))
        self.assertEqual(movie.read_bytes(), fixtures.sample_film("original", data=b"film"))
        self.assertEqual(list(movie.parent.iterdir()), [movie])

    def test_failed_catalog_commit_removes_only_our_map(self):
        key = fixtures.WorkflowTest.import_source(self)
        published = []

        @contextmanager
        def failing(archive):
            with connect(archive) as db:
                yield db
                if db.in_transaction:
                    row = db.execute("SELECT path FROM installations WHERE entry_id = ?", (key,)).fetchone()
                    if row:
                        target = Path(row[0])
                        published.append(target)
                        if replace:
                            other = self.root / "other"
                            other.write_bytes(target.read_bytes())
                            if os.name == "nt":
                                with self.assertRaises(PermissionError):
                                    other.replace(target)
                            else:
                                other.replace(target)
                        raise sqlite3.OperationalError("disk full")

        for replace in (False, True):
            with self.subTest(replace=replace), mock.patch("whfm.library.connect", failing):
                swapped = replace and os.name != "nt"
                with self.assertRaises(LibraryError if swapped else sqlite3.OperationalError):
                    self.library.install(key, "test-profile")
                target = published.pop()
                self.assertEqual(target.exists(), swapped)
                if replace:
                    self.assertEqual((target if swapped else self.root / "other").read_bytes(), self.original)
                with self.library.db() as db:
                    self.assertIsNone(db.execute("SELECT path FROM installations").fetchone())
                self.assertFalse(list(self.maps.glob("*.whfm-part")))
