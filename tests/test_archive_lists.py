"""Private archive and list publication probes. No real profiles or system trash."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import importing, library, lists

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class PrivateCopies(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        self.fixture(self)
        self.addCleanup(lambda: self.library.close())

    def reopen(self):
        self.library.close()
        self.library = library.Library(self.root / "state")
        with fixtures.minutes_later(11):
            state = self.library.scan()
        self.assertFalse(state["scan_failed"])
        with self.library.db() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return state


class ArchiveCopies(PrivateCopies):
    fixture = staticmethod(fixtures.WorkflowTest.setUp)

    def rejected(self, film):
        source = self.source
        if film:
            source = self.temporary.parent / "Movie" / "recording.mov"
            source.parent.mkdir()
            source.write_bytes(fixtures.sample_film())
        original = source.read_bytes()
        key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(source))
        if film:
            self.library.archive_sources([key])
            self.library.transfer.thread.join(10)
            status = self.library.transfer.snapshot()
            self.assertFalse(status["running"])
            self.assertTrue(status["error"])
            self.assertEqual((status["files_done"], status["entry_ids"], status["archived_sources"]), (0, [], []))
        else:
            with self.assertRaises((OSError, library.LibraryError)):
                self.library.archive_sources([key])
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(self.library.state()["entries"], [])

    def assert_retained(self, part):
        for _ in range(2):
            state = self.reopen()
            self.assertEqual(part.read_bytes(), b"foreign")
            self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])
            self.assertEqual(state["entries"], [])

    def test_archive_uses_the_timestamp_of_the_read_map_even_if_the_source_disappears(self):
        source = next(s for s in self.library.scan()["sources"] if s["path"] == str(self.source))
        os.utime(self.source, (1_714_000_000,) * 2)
        expected = library.file_date(self.source)
        self.assertNotEqual(source["file_date"], expected)
        remember = importing.Staging.remember_destinations

        def remove(stage):
            self.source.unlink()
            remember(stage)

        with mock.patch.object(importing.Staging, "remember_destinations", remove):
            self.library.archive_sources([source["id"]])
        entry, = self.reopen()["entries"]
        saved, = entry["originals"]
        self.assertEqual(saved["file_date"], expected)
        self.assertEqual(Path(saved["path"]).read_bytes(), self.original)

    def test_occupied_archive_names_survive_cleanup_and_restart(self):
        create = importing.Staging.__init__
        for film, name in ((True, "0.whfm-part"), (False, "0.whfm-part"), (False, "0.mvar.whfm-part")):
            def occupy(stage, *args, **kwargs):
                create(stage, *args, **kwargs)
                self.foreign = stage.folder / name
                self.foreign.write_bytes(b"foreign")

            with self.subTest(film=film, name=name), mock.patch.object(importing.Staging, "__init__", occupy):
                self.rejected(film)
                self.assert_retained(self.foreign)

    def test_changed_part_after_journal(self):
        remember = importing.Staging.remember_destinations

        def change(stage):
            remember(stage)
            self.foreign = stage.ready[0][0]
            self.foreign.write_bytes(b"foreign")

        with mock.patch.object(importing.Staging, "remember_destinations", change):
            self.rejected(True)
        self.assert_retained(self.foreign)

    def test_crash_with_replaced_part_before_or_after_journal(self):
        for logged in (False, True):
            with self.subTest(logged=logged):
                # Leave the stack unclosed, like a process interrupted during archive creation.
                stage = importing.Staging(self.library.archive, ExitStack(), archive_handles=ExitStack())
                part = stage.folder / "0.whfm-part"
                digest = importing.digest_file(self.source)
                with part.open("xb") as stream:
                    stage.track(part, os.fstat(stream.fileno()), digest)
                    stream.write(self.original)
                target = self.library.archive / "files" / ("a" * 32) / (digest + ".mvar")
                stage.ready.append((part, target, digest))
                if logged:
                    stage.remember_destinations()
                other = self.root / "replacement"
                other.write_bytes(b"foreign")
                other.replace(part)
                self.assert_retained(part)
                self.assertFalse(target.exists())

    def test_unlogged_parts_from_an_older_writer_survive_two_restarts(self):
        for name in ("0.whfm-part", "0.mvar.whfm-part"):
            stage = importing.Staging(self.library.archive, ExitStack())
            part = stage.folder / name
            part.write_bytes(b"foreign")
            self.assert_retained(part)

    @unittest.skipIf(os.name == "nt", "Windows holds the destination against replacement")
    def test_exchange_at_commit_immediately_invalidates_the_original(self):
        connect = library.connect
        replaced = []

        @contextmanager
        def late(root):
            with connect(root) as db:
                def before_commit(statement):
                    if statement == "COMMIT":
                        for path in (root / "files").glob("*/*"):
                            if path in replaced or path.suffix not in (".mvar", ".mov"):
                                continue
                            other = self.root / "replacement"
                            other.write_bytes(b"!" * path.stat().st_size)
                            other.replace(path)
                            replaced.append(path)
                db.set_trace_callback(before_commit)
                yield db

        for film in (False, True):
            with self.subTest(film=film):
                source = self.source
                if film:
                    source = self.temporary.parent / "Movie" / "new.mov"
                    source.parent.mkdir()
                    source.write_bytes(fixtures.sample_film())
                original = source.read_bytes()
                key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(source))
                with mock.patch.object(library, "connect", late):
                    if film:
                        self.library.archive_sources([key])
                        self.library.transfer.thread.join(10)
                        status = self.library.transfer.snapshot()
                        self.assertEqual((status["error"], status["entry_ids"], status["archived_sources"]), ("file_access", [], []))
                    else:
                        with self.assertRaisesRegex(library.LibraryError, "file_access"):
                            self.library.archive_sources([key])
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(replaced[-1].read_bytes(), b"!" * len(original))
                for state in (self.library.state(), self.reopen()):
                    saved = next(e["originals"][0] for e in state["entries"] if e["originals"][0]["path"] == str(replaced[-1]))
                    self.assertTrue(saved["there"])
                    self.assertFalse(saved["present"])

    @unittest.skipUnless(os.name == "nt", "Windows read handles")
    def test_archive_target_stays_protected_during_cleanup(self):
        movie = self.temporary.parent / "Movie" / "new.mov"
        movie.parent.mkdir()
        movie.write_bytes(fixtures.sample_film())
        ids = [s["id"] for s in self.library.scan()["sources"] if s["path"] in (str(movie), str(self.source))]
        finish = importing.Staging.finish
        checked = []

        def intervene(stage):
            part, target, digest = stage.ready[0]
            with self.assertRaises(PermissionError):
                target.rename(part)
            self.assertEqual(importing.digest_file(target), digest)
            if target.suffix == ".mov":
                self.assertIn(stage.folder, self.library.import_stages)
            checked.append(target.suffix)
            finish(stage)

        with mock.patch.object(importing.Staging, "finish", intervene):
            self.library.archive_sources(ids)
            self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        self.assertEqual(checked, [".mvar", ".mov"])
        self.assertFalse(self.library.import_stages)
        self.assertEqual(len(self.reopen()["entries"]), 2)

    def test_warning_scan_waits_for_film_stage_registration(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading

        lib = self.library
        entered = threading.Event()
        lock = lib.lock

        class ObservedLock:
            def __enter__(self):
                entered.set()
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()

        with ExitStack() as cleanup, ThreadPoolExecutor(max_workers=1) as pool:
            with lock:
                stage = importing.Staging(lib.archive, cleanup)
                (stage.folder / "0.whfm-part").write_bytes(b"unfinished")
                with mock.patch.object(lib, "lock", ObservedLock()):
                    reader = pool.submit(list, lib.unlisted_originals())
                    waiting = entered.wait(5)
                    lib.import_stages.add(stage.folder)
            self.assertTrue(waiting)
            self.assertEqual(reader.result(timeout=10), [])
            lib.import_stages.remove(stage.folder)
            self.assertIn({"code": "unverified_part", "path": str(stage.folder / "0.whfm-part")},
                          list(lib.unlisted_originals()))

    def test_short_archive_write_checks_both_part_and_complete_source(self):
        movie = self.temporary.parent / "Movie" / "partial.mov"
        movie.parent.mkdir()
        movie.write_bytes(fixtures.sample_film("Original"))
        keys = {s["path"]: s["id"] for s in self.library.scan()["sources"]}
        finish = importing.Staging.finish
        for source in (self.source, movie):
            original = source.read_bytes()
            for change in ("none", "source", "part"):
                with self.subTest(source=source.name, change=change):
                    observed = []

                    def interrupt(stage):
                        part = stage.folder / "0.whfm-part"
                        observed.append((part, part.read_bytes()))
                        if change == "source":
                            source.write_bytes(original[:12] + b"changed")
                        if change == "part":
                            with part.open("r+b") as replace:
                                replace.write(b"!" * 12)
                        finish(stage)

                    with fixtures.full_disk("0.whfm-part"), mock.patch.object(importing.Staging, "finish", interrupt):
                        if source == movie:
                            self.library.archive_sources([keys[str(source)]])
                            self.library.transfer.thread.join(10)
                            result = self.library.transfer.snapshot()
                            self.assertEqual((result["error"], result["files_done"]), ("share_space", 0))
                            details = result["error_values"]
                        else:
                            with self.assertRaisesRegex(library.LibraryError, "share_space") as caught:
                                self.library.archive_sources([keys[str(source)]])
                            details = caught.exception.values
                            self.assertEqual(Path(details["path"]).suffix, ".mvar")
                    (part, prefix), = observed
                    self.assertEqual(prefix, original[:12])
                    self.assertEqual(source.read_bytes(), original[:12] + b"changed" if change == "source" else original)
                    if change == "none":
                        self.assertFalse(part.parent.exists())
                        self.assertFalse(details.get("unchecked"))
                    else:
                        self.assertIn(str(part), details["unchecked"])
                        self.assertEqual(part.read_bytes(), b"!" * 12 if change == "part" else prefix)
                    self.assertEqual(self.library.state()["entries"], [])
                    if change == "source":
                        source.write_bytes(original)
                        # The final scan can observe the worker's temporary source change.
                        keys = {s["path"]: s["id"] for s in self.library.scan()["sources"]}

    def test_failed_film_copy_unregisters_its_temporary_folder(self):
        def fail(source, target, *args):
            self.assertIn(target.parent, self.library.import_stages)
            raise OSError("no space")

        with mock.patch.object(library, "copy_file", fail):
            self.rejected(True)
        self.assertFalse(self.library.import_stages)

    def test_film_completion_waits_for_current_inventory_and_keeps_earlier_warnings(self):
        import threading

        lib = self.library
        movie = self.temporary.parent / "Movie" / "temporary.mov"
        movie.parent.mkdir()
        raw = fixtures.sample_film("Rotating")
        movie.write_bytes(raw)
        pending = importing.Staging(lib.archive, ExitStack())
        part = pending.folder / "0.whfm-part"
        part.write_bytes(b"earlier")
        warning = {"code": "unverified_part", "path": str(part)}
        key = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(movie))
        copied, start_scan, scanning, finish = (threading.Event() for _ in range(4))
        copy, read = library.copy_file, lib.read_folders

        def rotate(*args):
            digest = copy(*args)
            copied.set()
            self.assertTrue(start_scan.wait(10))
            movie.unlink()
            return digest

        def slow():
            if not movie.exists():
                scanning.set()
                self.assertTrue(finish.wait(10))
            read()

        with mock.patch.object(library, "copy_file", rotate), mock.patch.object(lib, "read_folders", slow):
            try:
                report = lib.archive_sources([key])
                self.assertTrue(copied.wait(5))
                self.assertIn(warning, report["state"]["warnings"])
                self.assertEqual(report["state"]["installed_counts"]["film"], 1)
                start_scan.set()
                self.assertTrue(scanning.wait(5))
                self.assertTrue(lib.transfer.snapshot()["running"])
            finally:
                start_scan.set()
                finish.set()
                lib.transfer.thread.join(10)
        state = lib.state()
        self.assertFalse(state["transfer"]["running"])
        self.assertEqual(state["transfer"]["files_done"], 1)
        self.assertNotIn(key, lib.sources)
        self.assertNotIn(str(movie), [s["path"] for s in state["sources"]])
        self.assertEqual(state["installed_counts"]["film"], 0)
        self.assertEqual(state["game_counts"]["temporary"]["Halo3"]["film"], 0)
        self.assertEqual(state["folder_counts"]["temporary"]["film"], 0)
        self.assertEqual(state["warnings"].count(warning), 1)
        self.assertEqual(Path(state["entries"][0]["originals"][0]["path"]).read_bytes(), raw)

    def test_final_scan_failure_keeps_the_successful_film_transfer(self):
        import threading

        movie = self.temporary.parent / "Movie" / "temporary.mov"
        movie.parent.mkdir()
        movie.write_bytes(fixtures.sample_film("Last scan"))
        lib = self.library
        key = next(s["id"] for s in lib.scan()["sources"] if s["path"] == str(movie))
        read = lib.read_folders
        main = threading.current_thread()

        def fail_final():
            if threading.current_thread() is not main:
                raise sqlite3.OperationalError("final scan")
            return read()

        with mock.patch.object(lib, "read_folders", fail_final):
            lib.archive_sources([key])
            lib.transfer.thread.join(10)
        state = lib.state()
        self.assertTrue(state["scan_failed"])
        self.assertEqual((state["transfer"]["error"], state["transfer"]["files_done"]), ("", 1))
        self.assertEqual(state["transfer"]["archived_sources"], [key])
        self.assertEqual(Path(state["entries"][0]["originals"][0]["path"]).read_bytes(), movie.read_bytes())

    def test_rotated_film_uses_the_confirmed_date_and_retains_the_archive(self):
        movie = self.temporary.parent / "Movie" / "new.mov"
        movie.parent.mkdir()
        raw = fixtures.sample_film()
        movie.write_bytes(raw)
        source = next(s for s in self.library.scan()["sources"] if s["path"] == str(movie))
        copy = library.copy_file

        def rotate(path, *args):
            result = copy(path, *args)
            path.unlink()
            return result

        with mock.patch.object(library, "copy_file", rotate):
            self.library.archive_sources([source["id"]])
            self.library.transfer.thread.join(10)
        job = self.library.transfer.snapshot()
        self.assertEqual((job["error"], job["files_done"]), ("", 1))
        self.assertFalse(movie.exists())
        with self.library.db() as db:
            row, = db.execute("SELECT relative_path, file_date FROM originals").fetchall()
            self.assertEqual(row["file_date"], source["file_date"])
        for _ in range(2):
            entry, = self.reopen()["entries"]
            self.assertTrue(entry["originals"][0]["present"])
            self.assertEqual((self.library.archive / row["relative_path"]).read_bytes(), raw)

    def test_occupied_film_is_immediately_marked_unavailable(self):
        movie = self.temporary.parent / "Movie" / "new.mov"
        movie.parent.mkdir()
        movie.write_bytes(fixtures.sample_film("First"))
        key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(movie))
        self.library.archive_sources([key])
        self.library.transfer.thread.join(10)
        saved = self.library.state()["entries"][0]["originals"][0]
        self.assertTrue(saved["present"])
        path, other = Path(saved["path"]), fixtures.sample_film("Other")
        path.write_bytes(other)
        self.library.archive_sources([key])
        self.library.transfer.thread.join(10)
        self.assertEqual(self.library.transfer.snapshot()["error"], "import_occupied")
        self.assertEqual(path.read_bytes(), other)
        current = self.library.state()["entries"][0]["originals"][0]
        self.assertTrue(current["there"])
        self.assertFalse(current["present"])

    def test_repeated_film_archive_rejects_a_second_link_with_or_without_a_catalog_row(self):
        movie = self.temporary.parent / "Movie" / "two.mov"
        movie.parent.mkdir()
        movie.write_bytes(fixtures.sample_film())
        key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(movie))
        raw = importing.digest_file(movie)
        target = self.library.archive / "files" / raw[:32] / (raw + ".mov")
        target.parent.mkdir(parents=True)
        target.write_bytes(movie.read_bytes())
        other = self.root / "another"
        for registered in (False, True):
            with self.subTest(registered=registered):
                if registered:
                    self.library.archive_sources([key])
                    self.library.transfer.thread.join(10)
                    self.assertEqual(self.library.transfer.snapshot()["files_done"], 1)
                os.link(target, other)
                self.library.archive_sources([key])
                self.library.transfer.thread.join(10)
                status = self.library.transfer.snapshot()
                self.assertEqual((status["error"], status["files_done"], status["archived_sources"]), ("file_access", 0, []))
                self.assertTrue(other.samefile(target))
                self.assertEqual(target.read_bytes(), movie.read_bytes())
                other.unlink()

    @unittest.skipIf(os.name == "nt", "POSIX publication retains the part until import cleanup")
    def test_unreadable_part_defers_only_its_own_journal_record(self):
        stage = importing.Staging(self.library.archive, ExitStack())
        for index in range(3):
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(fixtures.sample(f"Interrupted {index}"))
            digest = importing.digest_file(part)
            target = self.library.archive / "files" / ("a" * 32) / (digest + ".mvar")
            stage.ready.append((part, target, digest))
        stage.remember_destinations()
        stage.publish(ExitStack())
        journal = stage.folder / "destinations.jsonl"
        before = journal.read_bytes()
        blocked, target, raw = stage.ready[1]
        read = importing.digest_file

        def denied(path, *args):
            if path == blocked:
                raise PermissionError("locked")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", denied):
            for _ in range(2):
                state = self.reopen()
                self.assertEqual(state["entries"], [])
                self.assertEqual(journal.read_bytes(), before)
                self.assertIn({"code": "unverified_part", "path": str(blocked)}, state["warnings"])
                self.assertEqual([p for p, _, _ in stage.ready if p.exists()], [blocked])
                for _, path, expected in stage.ready:
                    self.assertEqual(read(path), expected)
                    self.assertIn({"code": "unlisted_original", "path": str(path)}, state["warnings"])
                self.assertTrue(blocked.samefile(target))
                self.assertEqual(read(target), raw)
        state = self.reopen()
        self.assertFalse(stage.folder.exists())
        for _, path, expected in stage.ready:
            self.assertEqual(read(path), expected)
            self.assertEqual(path.stat().st_nlink, 1)
            self.assertIn({"code": "unlisted_original", "path": str(path)}, state["warnings"])

    def test_interrupted_publication_recovers_the_registered_original(self):
        key = fixtures.WorkflowTest.import_source(self)
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        original.unlink()
        with ExitStack() as held:
            stage = importing.Staging(self.library.archive, ExitStack(), archive_handles=held)
            part = stage.folder / "0.whfm-part"
            raw = importing.digest_file(self.source)
            with part.open("xb") as stream:
                stage.track(part, os.fstat(stream.fileno()), raw)
                stream.write(self.original)
            stage.ready.append((part, original, raw))
            stage.remember_destinations()
            stage.publish(ExitStack())  # the process stops here, before retiring the journal
        self.source.unlink()
        for _ in range(2):
            entry, = self.reopen()["entries"]
            self.assertEqual(entry["id"], key)
            self.assertTrue(entry["originals"][0]["present"])
            self.assertEqual(original.read_bytes(), self.original)
            self.assertEqual(original.stat().st_nlink, 1)
            self.assertFalse(stage.folder.exists())

    def test_uncommitted_archive_copy_rolls_back(self):
        with self.library.db() as db:
            db.execute("CREATE TRIGGER refused BEFORE INSERT ON sources BEGIN SELECT RAISE(FAIL, 'busy'); END")
        source = next(s for s in self.library.scan()["sources"] if s["path"] == str(self.source))
        with self.assertRaises(sqlite3.IntegrityError):
            self.library.archive_sources([source["id"]])
        self.assertEqual(self.source.read_bytes(), self.original)
        self.assertEqual(self.reopen()["entries"], [])
        self.assertEqual(list(self.library.archive.rglob("*.mvar")), [])
        self.assertEqual(list(self.library.archive.rglob("*.whfm-part")), [])

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_target_change_or_second_name_after_link_never_confirms_archive(self):
        link = os.link

        def interfere(part, target, **kwargs):
            link(part, target, **kwargs)
            if target.parent.parent.name != "files":
                return
            self.target = target
            if move:
                part.rename(part.with_name("moved.whfm-part"))
            else:
                other = self.root / "replacement"
                other.write_bytes(b"foreign")
                other.replace(target)

        for move, film in ((False, False), (True, True)):
            with self.subTest(move=move), mock.patch("os.link", interfere):
                self.rejected(film)
            self.assertEqual(self.reopen()["entries"], [])
            if not move:
                self.assertEqual(self.target.read_bytes(), b"foreign")


class ListCopies(PrivateCopies):
    fixture = staticmethod(fixtures.ListsTest.setUp)
    start = fixtures.ListsTest.start
    map = staticmethod(fixtures.ListsTest.map)
    new_label = fixtures.ListsTest.new_label
    put = fixtures.ListsTest.put
    run_list = fixtures.ListsTest.run_list

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(library, "check_trash"))  # move_to_trash already uses the fixture

    def test_occupied_temporary_name_survives(self):
        real = Path.open

        def occupy(path, mode="r", *args, **kwargs):
            if mode == "xb" and path.suffix == ".whfm-part":
                self.foreign = path
                path.write_bytes(b"foreign")
            return real(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", occupy):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], [])
        self.assertEqual(self.reopen()["installed_lists"], {})
        self.assertEqual(self.foreign.read_bytes(), b"foreign")

    def test_changed_prepared_copy_stops_before_first_removal(self):
        self.put("first", 3)
        real = lists.lay_ready

        def change(*args):
            ready = real(*args)
            self.foreign = ready[-1][1]
            self.foreign.write_bytes(b"foreign")
            return ready

        with mock.patch.object(lists, "lay_ready", change):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(fixtures.TRASHED, [])
        self.assertEqual((self.folders["first"] / "own-3.mvar").read_bytes(), self.map(3))
        self.assertEqual(self.foreign.read_bytes(), b"foreign")
        self.assertEqual(self.reopen()["installed_lists"], {})

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_competing_target_on_second_map(self):
        self.put("first", 1, 2)
        link = os.link
        destinations = []

        def collide(part, target, **kwargs):
            destinations.append(target)
            if len(destinations) == 2:
                target.write_bytes(self.map(10))
            link(part, target, **kwargs)

        with mock.patch("os.link", collide):
            _, result = self.run_list(self.b)
        self.assertEqual((result["done"], result["installed"]), (False, ["Map 07"]))
        self.assertEqual(result["failed"]["reason"], "changed")
        self.assertEqual(self.reopen()["installed_lists"], {})
        self.assertEqual(destinations[1].read_bytes(), self.map(10))

    def test_put_back_refuses_a_competing_copy(self):
        self.put("first", 3)
        first = self.folders["first"] / "again.mvar"
        first.write_bytes(self.map(3))

        def locked(path):
            if fixtures.TRASHED:
                first.write_bytes(self.map(10))
                raise PermissionError("locked")
            fixtures.fake_trash(path)

        with mock.patch.object(library, "move_to_trash", locked):
            _, result = self.run_list(self.b, start=self.a)
        self.assertEqual(result["partly"], {"name": "Map 03", "gone": 1, "copies": 2})
        self.assertEqual(result["unconfirmed_restores"], [
            {"name": "Map 03", "path": str(first), "reason": "target_exists"}])
        self.assertEqual(self.reopen()["installed_lists"], {})
        self.assertEqual(first.read_bytes(), self.map(10))

    @unittest.skipIf(os.name == "nt", "Windows holds the destination against replacement")
    def test_commit_failure_does_not_count_an_exchanged_map(self):
        self.put("first", 1, 2)
        connect = self.library.db
        failures = []

        @contextmanager
        def fail_second():
            try:
                with connect() as db:
                    yield db
                    if db.in_transaction:
                        row = db.execute("SELECT path FROM installations WHERE entry_id = ?", (self.ids[8],)).fetchone()
                        if row and not failures:
                            self.target = Path(row[0])
                            other = self.root / "replacement"
                            other.write_bytes(self.map(10))
                            other.replace(self.target)
                            db.execute("PRAGMA defer_foreign_keys = ON")
                            db.execute("UPDATE installations SET entry_id = 'missing' WHERE path = ?", (str(self.target),))
            except sqlite3.IntegrityError as error:
                failures.append(error.sqlite_errorcode)
                raise

        with mock.patch.object(self.library, "db", fail_second):
            _, result = self.run_list(self.b)
        self.assertEqual(failures, [sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY])
        self.assertEqual((result["done"], result["installed"], result["failed"]["reason"]), (False, ["Map 07"], "database"))
        self.assertEqual(self.reopen()["installed_lists"], {})
        self.assertEqual(self.target.read_bytes(), self.map(10))

    def test_profile_changed_during_verification_preserves_leaving_map(self):
        self.put("first", 3)
        real, ready = lists.verify_copy, lists.lay_ready
        staged = []

        def observe(*args):
            copies = ready(*args)
            staged.extend(copies)
            return copies

        def late(*args):
            identity = real(*args)
            if staged and args[0] == staged[-1][1]:
                self.put("first", 10)
            return identity

        with mock.patch.object(lists, "lay_ready", observe), mock.patch.object(lists, "verify_copy", late):
            _, result = self.run_list(self.b, start=self.a)
        self.assertTrue(result["changed"])
        self.assertFalse(result["done"])
        self.assertEqual(fixtures.TRASHED, [])
        for number in (3, 10):
            self.assertEqual((self.folders["first"] / f"own-{number}.mvar").read_bytes(), self.map(number))

    @unittest.skipIf(os.name == "nt", "Windows holds the destination against replacement")
    def test_last_commit_restores_only_the_failed_list_suggestion(self):
        self.put("first", 1, 2)
        for previous, concurrent in ((None, None), (self.a, None), (self.a, self.best)):
            with self.subTest(previous=previous, concurrent=concurrent):
                connect = self.library.db
                with connect() as db:
                    db.execute("DELETE FROM installed_lists")
                    if previous:
                        db.execute("INSERT INTO installed_lists VALUES (?, 'first', ?, 'before')", (str(self.mcc), previous))
                injected = []

                @contextmanager
                def swap_on_commit():
                    with connect() as db:
                        yield db
                        if (not injected and db.in_transaction and
                                db.execute("SELECT 1 FROM installed_lists WHERE label_id=?", (self.b,)).fetchone()):
                            row = db.execute("SELECT path FROM installations WHERE entry_id=? ORDER BY rowid DESC LIMIT 1", (self.ids[8],)).fetchone()
                            target = Path(row[0])
                            other = self.root / "replacement"
                            other.write_bytes(self.map(10))
                            other.replace(target)
                            injected.append(target)
                    if concurrent and len(injected) == 1:
                        with connect() as db:
                            db.execute("UPDATE installed_lists SET label_id=?, installed_at='later'", (concurrent,))
                        injected.append(None)

                with mock.patch.object(self.library, "db", swap_on_commit):
                    _, result = self.run_list(self.b)
                self.assertFalse(result["done"])
                self.assertEqual(result["installed"], ["Map 07"])
                self.assertEqual(injected[0].read_bytes(), self.map(10))
                expected = {"first": concurrent or previous} if previous or concurrent else {}
                self.assertEqual(result["state"]["installed_lists"], expected)
                self.assertEqual(self.reopen()["installed_lists"], expected)
                for path in self.folders["first"].glob("*.mvar"):
                    if path.read_bytes() in (self.map(7), self.map(10)):
                        path.unlink()
