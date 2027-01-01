"""Private ZIP, commit and restart probes. Never use a real library or game profile."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import test_sharing
import test_workflow as fixtures
from whfm import importing, library, transfer
from whfm.library import Library, LibraryError

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class RestartTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(lambda: self.library.close())

    def restart(self):
        state_dir = self.library.state_dir
        self.library.close()
        self.library = Library(state_dir)
        state = self.library.scan()
        self.assertFalse(state["scan_failed"])
        with self.library.db() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return state

    def incomplete(self, count=3):
        lib = self.library
        for index in range(count):
            (self.temporary / f"{index}.mvar").write_bytes(fixtures.sample(f"Map {index}"))
        keys = [s["id"] for s in lib.scan()["sources"] if s["filename"] in {f"{i}.mvar" for i in range(count)}]
        self.assertEqual(len(keys), count)
        lib.archive_sources(keys)
        stage = importing.Staging(lib.archive, ExitStack())
        for index, entry in enumerate(lib.state()["entries"]):
            original, = entry["originals"]
            target = Path(original["path"])
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(target.read_bytes())
            target.unlink()
            stage.ready.append((part, target, original["raw_digest"]))
        stage.remember_destinations()
        for path in self.temporary.glob("[0-9].mvar"):
            path.unlink()
        return stage, stage.folder / "destinations.jsonl"

    def test_independent_part_survives_a_multiply_linked_original(self):
        stage, journal = self.incomplete(1)
        part, target, digest = stage.ready[0]
        target.write_bytes(part.read_bytes())
        alias = self.temporary / "linked"
        os.link(target, alias)
        state = self.restart()
        self.assertTrue(journal.exists())
        self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])
        self.assertEqual(transfer.digest_file(part), digest)
        alias.write_bytes(b"damaged")
        alias.unlink()
        self.restart()
        self.assertEqual(transfer.digest_file(target), digest)

    @unittest.skipIf(os.name == "nt", "POSIX publication uses a temporary second name")
    def test_only_the_two_names_from_interrupted_publication_are_collapsed(self):
        stage, journal = self.incomplete(1)
        part, target, digest = stage.ready[0]
        os.link(part, target)
        self.restart()
        self.assertFalse(part.exists())
        self.assertFalse(journal.exists())
        self.assertEqual(target.stat().st_nlink, 1)
        self.assertEqual(transfer.digest_file(target), digest)

    def test_old_film_part_never_uses_changed_bytes_as_removal_permission(self):
        target = self.temporary / "movie.mov"
        part = target.with_suffix(".mov.part")
        target.write_bytes(fixtures.sample_film("Movie"))
        raw = transfer.digest_file(target)
        other = fixtures.sample_film("Other")
        verify = importing.verified_part

        def change(*args):
            proof = verify(*args)
            self.assertTrue(proof)
            part.write_bytes(other)
            return proof

        for data in (target.read_bytes(), target.read_bytes()[:8]):
            with self.subTest(size=len(data)), mock.patch.object(importing, "verified_part", change):
                part.write_bytes(data)
                self.assertEqual(importing.old_film_parts(target, raw), [str(part)])
                self.assertEqual(part.read_bytes(), other)

    def test_old_film_part_needs_a_single_link_survivor(self):
        target = self.temporary / "movie.mov"
        part = target.with_suffix(".mov.part")
        target.write_bytes(fixtures.sample_film("Movie"))
        raw = transfer.digest_file(target)
        part.write_bytes(target.read_bytes())
        alias = self.temporary / "second"
        os.link(target, alias)
        self.assertEqual(importing.old_film_parts(target, raw), [str(part)])
        self.assertEqual(transfer.digest_file(part), raw)
        alias.unlink()
        self.assertEqual(importing.old_film_parts(target, raw), [])
        self.assertFalse(part.exists())

    def test_blocked_old_does_not_hide_a_published_download(self):
        stage, journal = self.incomplete(2)
        _, target, _ = stage.ready[0]
        target.write_bytes(b"damaged")
        stage.repairs[target] = (target.relative_to(stage.root).as_posix(), transfer.file_identity(target),
                                 transfer.digest_file(target))
        part, missing, _ = stage.ready[1]
        part.write_bytes(fixtures.download(part.read_bytes(), 5))
        raw = transfer.digest_file(part)
        alternate = missing.with_name(raw + ".mvar")
        stage.ready[1] = (part, alternate, raw)
        journal.unlink()
        stage.remember_destinations()
        stage.publish(ExitStack())
        for part, _, _ in stage.ready:
            part.unlink(missing_ok=True)
        backup = stage.folder / "0.old"
        read = importing.digest_file

        def deny(path, *args):
            if path == backup:
                raise PermissionError("scanner")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", deny):
            for _ in range(2):
                state = self.restart()
                self.assertEqual(sum(any(o["present"] for o in e["originals"]) for e in state["entries"]), 2)
                self.assertEqual(read(alternate), raw)
                self.assertTrue(journal.exists())
                self.assertIn({"code": "repair_unreadable", "path": str(backup)}, importing.journal_warnings(stage.folder))
        self.restart()
        self.assertFalse(stage.folder.exists())

    def test_invalid_seal_reports_journal_and_preserves_every_part(self):
        stage, journal = self.incomplete(2)
        importing.write_marker(stage.folder, "publish", stage.seal)
        journal.write_bytes(journal.read_bytes().splitlines(keepends=True)[0])
        for _ in range(2):
            self.restart()
            self.assertIn({"code": "repair_unreadable", "path": str(journal)}, importing.journal_warnings(stage.folder))
            for part, target, digest in stage.ready:
                self.assertEqual(transfer.digest_file(part), digest)
                self.assertFalse(target.exists())

    def test_sealed_prefix_repairs_only_confirmed_parts_and_keeps_the_plan(self):
        stage, journal = self.incomplete(2)
        first, extra = journal.read_bytes().splitlines(keepends=True)
        journal.write_bytes(first)
        seal = importing.read_journal(journal)[3]
        importing.write_marker(stage.folder, "publish", seal)
        (_, confirmed, expected), (_, other, _) = stage.ready
        # Reject a changed count or a changed checksum, even for equivalent JSON.
        for invalid in (first + extra, first[:-1] + b" \n" + extra[:-1]):
            journal.write_bytes(invalid)
            self.restart()
            self.assertEqual(journal.read_bytes(), invalid)
            for part, target, digest in stage.ready:
                self.assertFalse(target.exists())
                self.assertEqual(transfer.digest_file(part), digest)
        # Even parseable JSON without a newline is outside the seal and must not be used.
        journal.write_bytes(first + extra[:-1])
        before = {path: path.read_bytes() for path in stage.folder.iterdir()}
        for _ in range(2):
            state = self.restart()
            self.assertIn({"code": "repair_unreadable", "path": str(journal)}, state["warnings"])
            self.assertEqual(transfer.digest_file(confirmed), expected)
            self.assertFalse(other.exists())
            self.assertEqual({path: path.read_bytes() for path in stage.folder.iterdir()}, before)

    def test_changed_images_survive_an_interrupted_import_and_remain_visible(self):
        stage = importing.Staging(self.library.archive, ExitStack())
        paths = [stage.root / "images" / ("a" * 32) / ("b" * 32 + "-gr.webp"),
                 stage.root / "folder-images" / ("c" * 32 + ".webp"),
                 stage.root / "folder-images" / ("d" * 32 + ".webp")]
        for index, path in enumerate(paths):
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(self.library.convert_folder_cover(fixtures.PNG))
            stage.ready.append((part, path, transfer.digest_file(part)))
        stage.remember_destinations()
        stage.publish(ExitStack())
        for part, _, _ in stage.ready:
            part.unlink(missing_ok=True)
        read = importing.digest_file
        replacements = {}

        def late(path, *args):
            digest = read(path, *args)
            if path in paths[:2] and path not in replacements:
                stamp = path.stat()
                replacements[path] = b"!" * stamp.st_size
                path.write_bytes(replacements[path])
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return digest

        with mock.patch.object(importing, "digest_file", late):
            first = self.restart()
        self.assertEqual(set(replacements), set(paths[:2]))
        for state in (first, self.restart()):
            self.assertTrue((stage.folder / "destinations.jsonl").exists())
            self.assertFalse(paths[2].exists())
            for path, data in replacements.items():
                self.assertEqual(path.read_bytes(), data)
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
        fixtures.rebuild(self.library)
        for path, data in replacements.items():
            self.assertEqual(path.read_bytes(), data)

    def test_foreign_image_in_known_folder_survives_rebuild_and_entry_deletion(self):
        source = self.temporary / "map.mvar"
        source.write_bytes(fixtures.sample("Image test"))
        key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(source))
        entry, = self.library.archive_sources([key])["entry_ids"]
        stage = importing.Staging(self.library.archive, ExitStack())
        image = stage.root / "images" / entry / ("a" * 32 + "-gr.webp")
        part = stage.folder / "0.whfm-part"
        part.write_bytes(self.library.convert_folder_cover(fixtures.PNG))
        stage.ready.append((part, image, transfer.digest_file(part)))
        stage.remember_destinations()
        stage.publish(ExitStack())
        part.unlink(missing_ok=True)
        other = self.temporary / "replacement"
        other.write_bytes(b"foreign")
        other.replace(image)
        for _ in range(2):
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, self.restart()["warnings"])
        fixtures.rebuild(self.library)
        self.assertEqual(image.read_bytes(), b"foreign")
        result = self.library.delete_entries([entry])
        self.assertIn(str(image), result["kept"])
        self.assertIn(str(stage.folder), result["unchecked"])
        self.assertEqual(image.read_bytes(), b"foreign")

    def test_torn_image_record_protects_both_image_names_before_retirement(self):
        stage = importing.Staging(self.library.archive, ExitStack())
        paths = [stage.root / "images" / ("a" * 32) / ("b" * 32 + "-gr.webp"),
                 stage.root / "folder-images" / ("c" * 32 + ".webp")]
        for index, path in enumerate(paths):
            part = stage.folder / f"{index}.whfm-part"
            part.write_bytes(self.library.convert_folder_cover(fixtures.PNG))
            stage.ready.append((part, path, transfer.digest_file(part)))
        stage.remember_destinations()
        journal = stage.folder / "destinations.jsonl"
        journal.write_bytes(journal.read_bytes()[:-13])
        for path in paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"foreign")
        for _ in range(2):
            state = self.restart()
            self.assertFalse(journal.exists())
            for path in paths:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
        fixtures.rebuild(self.library)
        for path in paths:
            self.assertEqual(path.read_bytes(), b"foreign")

    def test_unwritable_image_warning_does_not_defer_an_independent_map_in_the_same_journal(self):
        stage, journal = self.incomplete(1)
        part, target, _ = stage.ready[0]
        part.write_bytes(fixtures.download(part.read_bytes(), 5))
        digest = transfer.digest_file(part)
        alternate = target.with_name(digest + target.suffix)
        stage.ready[0] = (part, alternate, digest)
        image = stage.root / "folder-images" / ("c" * 32 + ".webp")
        temp = stage.folder / "1.whfm-part"
        temp.write_bytes(self.library.convert_folder_cover(fixtures.PNG))
        stage.ready.append((temp, image, transfer.digest_file(temp)))
        journal.unlink()
        stage.remember_destinations()
        stage.publish(ExitStack())
        for path, _, _ in stage.ready:
            path.unlink(missing_ok=True)
        image.write_bytes(b"foreign")
        with self.library.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        for _ in range(2):
            state = self.restart()
            self.assertTrue(journal.exists())
            self.assertTrue(any(o["present"] and Path(o["path"]) == alternate for o in state["entries"][0]["originals"]))
            self.assertEqual(transfer.digest_file(alternate), digest)
            self.assertEqual(image.read_bytes(), b"foreign")
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])

    def test_conflict_blocks_only_the_occupied_original(self):
        stage, journal = self.incomplete()
        part, target, digest = stage.ready[0]
        foreign = fixtures.sample("Another map")
        target.write_bytes(foreign)
        for _ in range(2):
            state = self.restart()
            self.assertTrue(journal.is_file())
            self.assertEqual(target.read_bytes(), foreign)
            self.assertEqual(transfer.digest_file(part), digest)
            self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])
            for other, restored, expected in stage.ready[1:]:
                self.assertEqual(transfer.digest_file(restored), expected)
                self.assertFalse(other.exists())
        target.unlink()
        self.restart()
        self.assertEqual(transfer.digest_file(target), digest)
        self.assertFalse(stage.folder.exists())

    def test_truncated_at_a_complete_line_preserves_and_uses_the_unlogged_copy(self):
        stage, journal = self.incomplete()
        journal.write_bytes(journal.read_bytes().splitlines(keepends=True)[0])
        for _ in range(2):
            state = self.restart()
            for index, (part, target, expected) in enumerate(stage.ready):
                self.assertEqual(transfer.digest_file(target), expected)
                if index:
                    self.assertEqual(transfer.digest_file(part), expected)
                    self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])

    def test_torn_journal_resumes_after_gap_and_read_error(self):
        stage, journal = self.incomplete()
        first, saved, _ = stage.ready[0]
        first.rename(saved)  # a previous opening finished this position
        blocked, target, raw = stage.ready[1]
        journal.write_bytes(journal.read_bytes()[:-9])
        read = importing.digest_file

        def denied(path, *args):
            if path == blocked:
                raise PermissionError("scanner")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", denied):
            self.restart()
        self.assertTrue(journal.exists())
        self.assertFalse(target.exists())
        self.assertEqual(read(blocked), raw)
        for _ in range(2):
            self.restart()
            for _, restored, expected in stage.ready:
                self.assertEqual(read(restored), expected)
            self.assertTrue(stage.ready[-1][0].exists())

    def test_last_unregistered_film_survives_failed_rollback_and_loss_of_source(self):
        movie = self.temporary.parent / "Movie" / "last.mov"
        movie.parent.mkdir()
        original = fixtures.sample_film("Last")
        movie.write_bytes(original)
        key = next(s["id"] for s in self.library.scan()["sources"] if s["path"] == str(movie))
        connect = library.connect
        failures = []

        @contextmanager
        def fail_commit(root):
            try:
                with connect(root) as db:
                    yield db
                    if db.in_transaction and db.execute("SELECT 1 FROM originals").fetchone():
                        db.execute("PRAGMA defer_foreign_keys=ON")
                        db.execute("UPDATE originals SET entry_id='missing'")
            except sqlite3.IntegrityError as error:
                failures.append(error.sqlite_errorcode)
                raise

        with mock.patch.object(library, "connect", fail_commit), mock.patch.object(importing, "take_back", return_value=False):
            self.library.archive_sources([key])
            self.library.transfer.thread.join(10)
        self.assertEqual(failures, [sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY])
        self.assertFalse(self.library.transfer.snapshot()["entry_ids"])
        target, = (self.library.archive / "files").glob("*/*.mov")
        movie.unlink()
        for _ in range(2):
            state = self.restart()
            self.assertEqual(state["entries"], [])
            self.assertEqual(target.read_bytes(), original)
            self.assertIn({"code": "unlisted_original", "path": str(target)}, state["warnings"])

    @unittest.skipIf(os.name == "nt", "Windows denies the write while the surviving copy is held")
    def test_change_during_final_part_read_preserves_the_last_copy(self):
        stage, journal = self.incomplete(1)
        part, target, expected = stage.ready[0]
        verify = transfer.verify_copy
        touched = []

        def change(path, *args, **kwargs):
            result = verify(path, *args, **kwargs)
            if path == part and target.exists() and not touched:
                stamp = target.stat().st_mtime_ns
                target.write_bytes(b"?" * target.stat().st_size)
                os.utime(target, ns=(stamp, stamp))
                touched.append(path)
            return result

        with mock.patch.object(transfer, "verify_copy", change):
            self.restart()
        self.assertEqual(touched, [part])
        self.assertTrue(journal.exists())
        self.assertEqual(transfer.digest_file(part), expected)
        self.restart()
        self.assertEqual(transfer.digest_file(target), expected)


class RemovalTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.recovery = importing.Recovery(self.root, None)
        self.source = self.root / "source.mov"
        self.source.write_bytes(fixtures.sample_film("Original"))
        self.raw = transfer.digest_file(self.source)
        self.identity = transfer.file_identity(self.source)

    def test_direct_archive_rollback_needs_an_independent_complete_source(self):
        data = self.source.read_bytes()
        for publish in (False, True):
            for change in ("missing", "different", "linked", "unchanged"):
                with self.subTest(publish=publish, change=change):
                    source = self.root / f"{publish}-{change}.mov"
                    source.write_bytes(data)
                    with self.assertRaises(LibraryError) as caught, ExitStack() as temporary, ExitStack() as rollback, ExitStack() as held:
                        stage = importing.Staging(self.root, temporary, archive_handles=held)
                        stage.archive_source = source
                        part = stage.folder / "0.whfm-part"
                        target = self.root / "files" / stage.folder.name[-32:] / (self.raw + ".mov")
                        transfer.copy_file(source, part, opened=lambda opened: stage.track(part, opened, self.raw))
                        stage.ready.append((part, target, self.raw))
                        if publish:
                            stage.remember_destinations()
                            stage.publish(rollback)
                        if change == "missing":
                            source.unlink()
                        elif change == "different":
                            source.write_bytes(fixtures.sample_film("Replaced"))
                        elif change == "linked":
                            os.link(source, source.with_suffix(".alias"))
                        raise LibraryError("source_changed")
                    copy = target if publish else part
                    if change == "unchanged":
                        self.assertFalse(copy.exists())
                        self.assertFalse(stage.folder.exists())
                    else:
                        self.assertEqual(copy.read_bytes(), data)
                        self.assertIn(str(copy), caught.exception.values["unchecked"])
                        self.assertTrue(stage.marker.exists())
                        if publish:
                            self.assertTrue((stage.folder / "destinations.jsonl").exists())

    def test_failure_inside_publication_checks_the_archive_source_before_removal(self):
        verify = transfer.verify_copy
        data = self.source.read_bytes()
        for lose_source in (True, False):
            with self.subTest(lose_source=lose_source):
                self.source.write_bytes(data)
                with self.assertRaisesRegex(LibraryError, "file_access") as caught, ExitStack() as temporary, ExitStack() as rollback:
                    stage = importing.Staging(self.root, temporary, archive_handles=ExitStack())
                    stage.archive_source = self.source
                    target = self.root / "files" / stage.folder.name[-32:] / (self.raw + ".mov")
                    part = stage.folder / "0.whfm-part"
                    transfer.copy_file(self.source, part, opened=lambda opened: stage.track(part, opened, self.raw))
                    stage.ready.append((part, target, self.raw))
                    stage.remember_destinations()
                    interrupted = []

                    def interrupt(path, *args, **kwargs):
                        result = verify(path, *args, **kwargs)
                        if path == target and not interrupted:
                            interrupted.append(path)
                            if lose_source:
                                self.source.unlink()
                            raise OSError("scanner")
                        return result

                    with mock.patch.object(transfer, "verify_copy", interrupt):
                        stage.publish(rollback)
                if lose_source:
                    self.assertEqual(target.read_bytes(), data)
                    self.assertIn(str(target), caught.exception.values["unchecked"])
                else:
                    self.assertFalse(target.exists())
                    self.assertEqual(self.source.read_bytes(), data)

    def test_journal_part_replaced_during_final_path_check_is_reported(self):
        target = self.root / "files" / ("a" * 32) / (self.raw + ".mov")
        self.recovery.originals[self.raw].append(target.relative_to(self.root).as_posix())
        pending = importing.Pending(self.recovery, {self.source: (target, self.identity[1], self.raw)}, set(), set())
        other = self.root / "different"
        other.write_bytes(self.source.read_bytes())
        replacement = other.stat().st_ino
        resolve = Path.resolve
        seen = []

        def swap(path, *args, **kwargs):
            result = resolve(path, *args, **kwargs)
            if path == self.source:
                seen.append(path)
                if len(seen) == 2:
                    other.replace(path)
            return result

        with mock.patch.object(Path, "resolve", swap):
            kept = importing.remove_repairs(pending, {target.parent.name})
        self.assertIn(self.source, kept)
        self.assertEqual(self.source.stat().st_ino, replacement)

    @unittest.skipIf(os.name == "nt", "Windows denies changes while the reference is held")
    def test_required_copy_changed_during_the_final_source_read_prevents_removal(self):
        survivor = self.root / "shared.mov"
        survivor.write_bytes(self.source.read_bytes())
        self.recovery.required[self.source].add("other")
        self.recovery.survivors["other"] = (survivor, self.raw)
        verify = transfer.verify_copy

        def change(path, *args, **kwargs):
            result = verify(path, *args, **kwargs)
            if path == self.source:
                survivor.write_bytes(b"damaged")
            return result

        with mock.patch.object(transfer, "verify_copy", change):
            self.assertFalse(self.recovery.remove_original(self.source, self.identity, self.raw))
        self.assertEqual(survivor.read_bytes(), b"damaged")
        self.assertEqual(transfer.digest_file(self.source), self.raw)

    def test_backup_rollback_requires_an_independent_original(self):
        saved = self.root / "saved"
        saved.write_bytes(self.source.read_bytes())
        alias = self.root / "alias"
        os.link(self.source, alias)
        importing.discard_duplicate(saved, transfer.file_identity(saved), self.source, transfer.file_identity(self.source), self.raw)
        self.assertEqual(transfer.digest_file(saved), self.raw)
        alias.unlink()
        importing.discard_duplicate(saved, transfer.file_identity(saved), self.source, transfer.file_identity(self.source), self.raw)
        self.assertFalse(saved.exists())

    def test_repair_keeps_old_when_the_permanent_backup_loses_independence(self):
        target = self.root / "files" / ("a" * 32) / (self.raw + ".mov")
        target.parent.mkdir(parents=True)
        preserve = importing.preserve_displaced
        alias = self.root / "alias"

        def link_backup(root, old, identity, digest, **kwargs):
            result = preserve(root, old, identity, digest, **kwargs)
            os.link(importing.backup_path(root, old, digest), alias)
            return result

        for case in ("same", "other", "orphan"):
            with self.subTest(case=case):
                old = target.with_suffix(".film") if case == "other" else target
                backup = old if case == "other" else self.root / "0.old"
                backup.write_bytes(b"damaged")
                damaged = transfer.digest_file(backup)
                repair = [old.relative_to(self.root).as_posix(), list(transfer.file_identity(backup)), damaged]
                if case != "orphan":
                    target.write_bytes(self.source.read_bytes())
                finish = importing.discard_orphan_backup if case == "orphan" else importing.finish_repair
                with mock.patch.object(importing, "preserve_displaced", link_backup):
                    try:
                        finish(target, backup, self.raw, repair)
                    except OSError:
                        pass  # The journal may be deferred until the permanent backup is safe.
                self.assertEqual(alias.read_bytes(), b"damaged")
                self.assertEqual(backup.read_bytes(), b"damaged")
                alias.unlink()
                finish(target, backup, self.raw, repair)
                self.assertFalse(backup.exists())
                target.unlink(missing_ok=True)


class SharedRemovalTest(unittest.TestCase):
    put = fixtures.OtherGamesTest.put
    shared_pairs = fixtures.OtherGamesTest.shared_pairs

    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.OtherGamesTest.setUp(self)
        self.addCleanup(self.library.close)

    def test_one_occupied_game_does_not_prevent_recovery_in_another(self):
        data = fixtures.sample_gametype("Shared")
        for game in ("Halo3", "Halo3ODST"):
            self.put(self.local, game, "GameType", "x.bin", data)
        lib = self.library
        lib.archive_sources([s["id"] for s in lib.scan()["sources"]])
        with lib.db() as db:
            targets = [lib.archive / row[0] for row in db.execute("SELECT relative_path FROM originals")]
        self.assertEqual(len(targets), 2)
        for path in targets:
            path.unlink()
        foreign = fixtures.sample_gametype("Other")
        targets[0].write_bytes(foreign)
        stage = importing.Staging(lib.archive, ExitStack())
        part = stage.folder / "0.whfm-part"
        part.write_bytes(data)
        stage.ready.append((part, targets[0], transfer.digest_file(part)))
        stage.remember_destinations()
        for _ in range(2):
            lib.open_archive()
            self.assertEqual(targets[0].read_bytes(), foreign)
            self.assertEqual(targets[1].read_bytes(), data)
            self.assertEqual(part.read_bytes(), data)
        targets[0].unlink()
        lib.open_archive()
        self.assertEqual(targets[0].read_bytes(), data)
        self.assertFalse(part.exists())

    def interrupted_deletion(self):
        deleting, targets = self.shared_pairs()
        finish = importing.Staging.finish
        stages = []

        def interrupt(stage):
            if stage.committed and stage.publication == "delete":
                stages.append(stage)
                stage.retry = True
                return
            finish(stage)

        with mock.patch.object(importing.Staging, "finish", interrupt):
            self.library.delete_entries(deleting)
        stage, = stages
        self.assertEqual({path for _, path, _ in stage.ready}, set(targets))
        return stage

    @unittest.skipIf(os.name == "nt", "POSIX publication uses a second name")
    def test_committed_delete_releases_only_the_two_logged_names_independently(self):
        stage = self.interrupted_deletion()
        first, second = stage.ready
        alias = self.root / "third"
        os.link(first[1], alias)
        self.library.open_archive()
        self.assertEqual(first[1].stat().st_nlink, 3)
        self.assertEqual(second[1].stat().st_nlink, 1)
        self.assertFalse(second[0].exists())
        self.assertFalse(second[0].with_suffix(".old").exists())
        self.assertTrue(first[0].with_suffix(".old").exists())
        alias.unlink()
        for _ in range(2):
            self.library.open_archive()
            self.assertFalse(stage.folder.exists())
            self.assertTrue(all(o["present"] for e in self.library.scan()["entries"] for o in e["originals"]))
            for _, target, raw in stage.ready:
                self.assertEqual(target.stat().st_nlink, 1)
                self.assertEqual(transfer.digest_file(target), raw)

    def test_committed_delete_defers_only_the_locked_backup(self):
        stage = self.interrupted_deletion()
        for part, _, _ in stage.ready:
            part.unlink(missing_ok=True)
        for saved in stage.backups:
            Path(saved).unlink()
        blocked = stage.folder / "0.old"
        read = importing.digest_file

        def denied(path, *args):
            if path == blocked:
                raise PermissionError("scanner")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", denied):
            for _ in range(2):
                self.library.open_archive()
                self.assertTrue(blocked.is_file())
                self.assertFalse((stage.folder / "1.old").exists())
                self.assertEqual(Path(stage.backups[1]).read_bytes(), b"damaged")
                self.assertIn({"code": "repair_unreadable", "path": str(blocked)}, self.library.scan()["warnings"])
        self.library.open_archive()
        self.assertFalse(stage.folder.exists())
        self.assertEqual(Path(stage.backups[0]).read_bytes(), b"damaged")

    def test_rollback_keeps_the_replacement_at_its_original_name(self):
        deleting, targets = self.shared_pairs()
        read = importing.digest_file
        undo = importing.Staging.undo
        changed = []

        def change(path, *args):
            result = read(path, *args)
            if path in targets and not changed:
                stamp = path.stat()
                path.write_bytes(b"!" * stamp.st_size)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                changed.append(path)
            return result

        def interfere(stage, *args):
            with mock.patch.object(importing, "digest_file", change):
                return undo(stage, *args)

        with self.library.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE DELETE ON entries BEGIN SELECT RAISE(FAIL, 'busy'); END")
        with mock.patch.object(importing.Staging, "undo", interfere), self.assertRaises((LibraryError, sqlite3.Error)) as error:
            self.library.delete_entries(deleting)
        target, = changed
        self.assertTrue(target.read_bytes().startswith(b"!"))
        self.assertIn(str(target), error.exception.values["unchecked"])
        for _ in range(2):
            self.library.open_archive()
            self.assertTrue(target.read_bytes().startswith(b"!"))

    def test_registered_original_replaced_during_final_path_check_is_reported(self):
        keys, _ = self.shared_pairs()
        key = keys[0]
        entry = next(e for e in self.library.state()["entries"] if e["id"] == key)
        source = Path(entry["originals"][0]["path"])
        other = self.root / "replacement"
        other.write_bytes(source.read_bytes())
        replacement = other.stat().st_ino
        resolve, remove = Path.resolve, importing.Recovery.remove_original

        def swap(path, *args, **kwargs):
            result = resolve(path, *args, **kwargs)
            if path == source and other.exists():
                other.replace(path)
            return result

        def intervene(*args, **kwargs):
            with mock.patch.object(Path, "resolve", swap):
                return remove(*args, **kwargs)

        with mock.patch.object(importing.Recovery, "remove_original", intervene):
            result = self.library.delete_entries([key])
        self.assertIn(str(source), result["kept"])
        self.assertEqual(source.stat().st_ino, replacement)

    def test_foreign_part_before_open_or_after_copy_survives_two_restarts(self):
        deleting, targets = self.shared_pairs()
        copy = importing.copy_file
        for occupied in (True, False):
            seen = []

            def interfere(source, part, *args, **kwargs):
                seen.append(part)
                if occupied:
                    part.write_bytes(source.read_bytes())
                copy(source, part, *args, **kwargs)
                other = part.parent / "other"
                other.write_bytes(b"foreign")
                other.replace(part)
                raise OSError("close failed")

            with self.subTest(occupied=occupied):
                with mock.patch.object(importing, "copy_file", interfere), self.assertRaisesRegex(LibraryError, "shared_original") as caught:
                    self.library.delete_entries(deleting)
                part, = seen
                self.assertTrue(part.exists())
                self.assertIn(str(part), caught.exception.values["unchecked"])
                data = part.read_bytes()
                for start in range(2):
                    self.library.open_archive()
                    if occupied and start:  # with the bytes of a whole original, which the library keeps
                        fixtures.assert_known_part_gone(self, self.library, part)
                        continue
                    self.assertEqual(part.read_bytes(), data)
                    fixtures.assert_unverified_part(self, self.library, part)
                if occupied:
                    self.assertIn(data, [path.read_bytes() for path in (self.library.archive / "files").rglob("*.bin")])
                self.assertEqual([p.read_bytes() for p in targets], [b"damaged"] * 2)


class ZipTest(unittest.TestCase):
    export = test_sharing.ShareTest.export
    data_zip = test_sharing.ShareTest.data_zip

    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        test_sharing.ShareTest.setUp(self)
        self.addCleanup(self.library.close)
        self.recipient = test_sharing.ShareTest.recipient(self)
        self.addCleanup(lambda: self.recipient.close())

    def plan(self, name="Castle v2", *others):
        data = self.data_zip(self.export(selection=[self.ids[key] for key in (name, *others)]))
        plan = importing.Import(self.recipient, str(self.recipient.archive), data)
        self.addCleanup(plan.close)
        return plan

    def restart(self):
        self.recipient.close()
        self.recipient = Library(self.root / "recipient")
        with self.recipient.db() as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
        return self.recipient.scan()

    def test_repair_moved_back_to_part_before_cleanup_is_preserved(self):
        entry, = self.plan().apply()["entries"]
        path = Path(entry["originals"][0]["path"])
        original = path.read_bytes()
        path.write_bytes(b"damaged")
        plan = self.plan()
        finish = importing.Staging.finish
        parts = []

        def move_back(stage):
            if stage.committed and not parts:
                stage.archive_handles.close()  # simulate a replacement after the Windows guard is released
                part = next(p for p, target, _ in stage.ready if target == path)
                path.rename(part)
                parts.append(part)
            finish(stage)

        with mock.patch.object(importing.Staging, "finish", move_back), self.assertRaisesRegex(LibraryError, "file_access") as error:
            plan.apply()
        part, = parts
        self.assertEqual(part.read_bytes(), original)
        self.assertTrue((part.parent / "destinations.jsonl").exists())
        self.assertIn(str(part), error.exception.values["unchecked"])
        self.assertFalse(self.recipient.state()["entries"][0]["originals"][0]["present"])
        for _ in range(2):
            self.restart()
            self.assertEqual(path.read_bytes(), original)

    def test_zip_rollback_never_restores_a_foreign_old_file(self):
        entry, = self.plan().apply()["entries"]
        path = Path(entry["originals"][0]["path"])
        path.write_bytes(b"damaged")
        plan = self.plan()
        publish = importing.Staging.publish
        replacement = fixtures.sample("Foreign")
        backups = []

        def fail(stage, rollback):
            publish(stage, rollback)
            backup = stage.folder / "0.old"
            other = self.root / "other"
            other.write_bytes(replacement)
            other.replace(backup)
            backups.append(backup)
            raise LibraryError("operation_failed")

        with mock.patch.object(importing.Staging, "publish", fail), self.assertRaises(LibraryError) as error:
            plan.apply()
        backup, = backups
        self.assertIn(str(backup), error.exception.values["unchecked"])
        for _ in range(2):
            state = self.restart()
            self.assertFalse(path.exists())
            self.assertEqual(backup.read_bytes(), replacement)
            self.assertIn({"code": "repair_unreadable", "path": str(backup)}, state["warnings"])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_disputed_committed_images_stay_protected_after_catalog_cleanup(self):
        plan = self.plan("Castle")
        verify = importing.Staging.verify_archive
        changed = []

        def replace(stage, **kwargs):
            if kwargs.get("committed_library"):
                for path in stage.published:
                    if path.suffix == ".webp":
                        path.write_bytes(b"foreign")
                        changed.append(path)
            return verify(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", replace), self.assertRaisesRegex(LibraryError, "file_access") as caught:
            plan.apply()
        self.assertTrue(any(path.parent.name == "folder-images" for path in changed))
        self.assertTrue(any(path.parent.parent.name == "images" for path in changed))
        for path in changed:
            self.assertIn(str(path), caught.exception.values["unchecked"])
        for _ in range(2):
            state = self.restart()
            for path in changed:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
        fixtures.rebuild(self.recipient)
        self.recipient.delete_entries([state["entries"][0]["id"]])
        for path in changed:
            self.assertEqual(path.read_bytes(), b"foreign")

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_failed_image_warning_write_keeps_the_path_protected_before_restart(self):
        plan = self.plan("Castle")
        verify = importing.Staging.verify_archive
        changed = []

        def replace(stage, **kwargs):
            if kwargs.get("committed_library"):
                image = next(p for p in stage.published if p.parent.parent.name == "images")
                image.write_bytes(b"foreign")
                changed.append(image)
            return verify(stage, **kwargs)

        with self.recipient.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        with mock.patch.object(importing.Staging, "verify_archive", replace), self.assertRaises(LibraryError) as caught:
            plan.apply()
        image, = changed
        self.assertIn(str(image), caught.exception.values["unchecked"])
        self.assertIn(image, self.recipient.unverified_import_images)
        with self.recipient.db() as db:
            db.execute("DROP TRIGGER blocked")
        entry, = self.recipient.state()["entries"]
        self.recipient.delete_entries([entry["id"]])
        self.assertEqual(image.read_bytes(), b"foreign")
        for _ in range(2):
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, self.restart()["warnings"])
            self.assertEqual(image.read_bytes(), b"foreign")

    def test_warning_write_still_blocked_on_reopen_keeps_the_journal_and_image(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        image = self.recipient.archive / next(name for name in plan.writes if name.startswith("images/"))
        journal, = self.recipient.archive.glob(".whfm-import-*/destinations.jsonl")
        image.write_bytes(b"foreign")
        with self.recipient.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        for _ in range(2):
            state = self.restart()
            self.assertTrue(journal.exists())
            self.assertIn(image, self.recipient.unverified_import_images)
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])
            fixtures.rebuild(self.recipient)
            self.assertEqual(image.read_bytes(), b"foreign")
        with self.recipient.db() as db:
            db.execute("DROP TRIGGER blocked")
        self.restart()
        self.assertFalse(journal.exists())
        with self.recipient.db() as db:
            self.assertIn(image.relative_to(self.recipient.archive).as_posix(),
                          {row[0] for row in db.execute("SELECT relative_path FROM unverified_images")})
        self.assertEqual(image.read_bytes(), b"foreign")

    def test_early_preview_read_error_rechecks_previous_files_and_later_confirms_recovery(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        data = {Path(e["originals"][0]["path"]): Path(e["originals"][0]["path"]).read_bytes() for e in entries}
        read = importing.digest_file
        seen = []

        def deny(path, *args):
            if path in data:
                seen.append(path)
                if len(seen) == 2:
                    seen[0].write_bytes(b"changed")
                    raise PermissionError("scanner")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", deny), self.assertRaisesRegex(LibraryError, "file_access") as error:
            self.plan(*names)
        self.assertEqual(set(seen), set(data))
        self.assertEqual(set(error.exception.values["unchecked"]), set(map(str, data)))
        self.assertEqual(error.exception.values["path"], str(seen[1]))
        self.assertFalse(any(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))
        for path, content in data.items():
            path.write_bytes(content)
        self.plan(*names)
        self.assertTrue(all(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))

    def test_space_error_during_preview_reports_all_changed_originals(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        payload = self.data_zip(self.export(selection=[self.ids[n] for n in (*names, "My mode")]))

        def fail(root, size):
            self.assertEqual(root, self.recipient.archive)
            for path in paths:
                stamp = path.stat()
                path.write_bytes(b"!" * stamp.st_size)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            raise LibraryError("share_space")

        with mock.patch.object(importing.sharing, "check_space", fail), self.assertRaisesRegex(LibraryError, "share_space") as caught:
            importing.Import(self.recipient, str(self.recipient.archive), payload)
        self.assertEqual(set(caught.exception.values["unchecked"]), set(map(str, paths)))
        self.assertFalse(any(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held files")
    def test_warning_write_error_cannot_hide_simultaneous_damage_to_an_original(self):
        plan = self.plan("Castle", "PrivateFilm")
        verify = importing.Staging.verify_archive
        failures = set()

        def change(stage, **kwargs):
            if kwargs.get("committed_library"):
                for path in stage.published:
                    if path.suffix in (".webp", ".mvar"):
                        path.write_bytes(b"changed")
                        failures.add(path)
            return verify(stage, **kwargs)

        with self.recipient.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        with mock.patch.object(importing.Staging, "verify_archive", change), self.assertRaises(LibraryError) as error:
            plan.apply()
        self.assertGreaterEqual(len(failures), 3)
        self.assertTrue(set(map(str, failures)).issubset(error.exception.values["unchecked"]))
        for entry in self.recipient.state()["entries"]:
            original, = entry["originals"]
            self.assertEqual(original["present"], Path(original["path"]) not in failures)

    def retired_images(self, locked_name="destinations.jsonl"):
        plan = self.plan("Castle")
        unlink = Path.unlink

        def lock(path, *args, **kwargs):
            if path.name == locked_name:
                raise PermissionError("scanner")
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", lock):
            self.assertTrue(plan.apply()["import_cleanup"])
        root = self.recipient.archive
        folder, = root.glob(".whfm-import-*")
        journal = folder / "destinations.jsonl"
        phase, seal = importing.read_marker(folder)
        self.assertEqual(phase, "retired")
        self.assertIsNotNone(seal)
        if journal.exists():
            self.assertEqual(seal, importing.read_journal(journal)[3])
        else:
            self.assertEqual(list(importing.journal_warnings(folder)), [])
        return journal, {root / name for name in plan.writes if name.endswith(".webp")}

    def check_lost_cover_record(self, *, legacy):
        journal, images = self.retired_images()
        cover = next(path for path in images if path.parent.name == "folder-images")
        if legacy:
            importing.write_marker(journal.parent, "retired")
        marker_time = (journal.parent / "import.whfm").stat().st_mtime_ns
        edited = marker_time + 2_000_000_000 if legacy else marker_time - 2_000_000_000
        lines = journal.read_bytes().splitlines(keepends=True)
        journal.write_bytes(b"".join(line for line in lines if b"folder-images/" not in line))
        os.utime(journal, ns=(edited, edited))
        foreign = fixtures.picture((109, 91), "WEBP")
        cover.write_bytes(foreign)
        with self.recipient.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")
        for attempt in range(3):
            state = self.restart() if attempt else self.recipient.scan()
            self.assertIn({"code": "repair_unreadable", "path": str(journal)}, state["warnings"])
            self.assertTrue(journal.exists())
            with self.recipient.db() as db:
                self.assertIsNone(self.recipient.protected_image_paths(db))
            entry, = state["entries"]
            package = importing.sharing.prepare(self.recipient, [], selection=[entry["id"]])
            self.addCleanup(package.close)
            self.assertEqual(package.preview["pictures"], 0)
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        self.recipient.delete_folder(folder)
        self.assertEqual(cover.read_bytes(), foreign)

    def test_retired_seal_detects_lost_cover_row_even_with_earlier_timestamp(self):
        self.check_lost_cover_record(legacy=False)

    def test_old_retired_journal_edited_after_marker_excludes_images(self):
        self.check_lost_cover_record(legacy=True)

    def test_merged_journal_lines_prevent_export_and_deletion_without_catalog_proofs(self):
        journal, images = self.retired_images()
        lib = self.recipient
        cover = next(path for path in images if path.parent.name == "folder-images")
        foreign = fixtures.picture((109, 91), "WEBP")
        cover.write_bytes(foreign)
        with lib.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")
        lines = journal.read_bytes().splitlines()
        lines.sort(key=lambda line: b"folder-images/" in line)
        for separator in (b"\0", b"", b" ", b"\r"):
            with self.subTest(separator=separator):
                journal.write_bytes(b"\n".join(lines[:-1]) + separator + lines[-1] + b"\n")
                with lib.db() as db:
                    before = db.total_changes
                    pending = importing.pending_repairs(lib.archive, db, (), set())
                    self.assertTrue(pending.recovery.image_paths_unknown)
                    self.assertTrue(images <= pending.recovery.image_paths)
                    self.assertIsNone(lib.protected_image_paths(db))
                    self.assertEqual(db.total_changes, before)
        state = lib.state()
        entry, = state["entries"]
        package = importing.sharing.prepare(lib, [], selection=[entry["id"]])
        self.addCleanup(package.close)
        self.assertEqual(package.preview["pictures"], 0)
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        lib.delete_folder(folder)
        self.assertEqual(cover.read_bytes(), foreign)
        for _ in range(2):
            self.assertIn({"code": "repair_unreadable", "path": str(cover)}, self.restart()["warnings"])
            self.assertEqual(cover.read_bytes(), foreign)

    def test_mismatched_seal_protects_the_cover_even_when_all_remaining_rows_are_valid(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        lib = self.recipient
        root = lib.archive
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        cover = next(name for name in plan.writes if name.startswith("folder-images/"))
        with lib.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")  # previous writer
        lines = journal.read_bytes().splitlines(keepends=True)
        line, = (row for row in lines if cover.encode() in row)
        renamed = line.replace(cover.encode(), b"folder-images/" + b"0" * 32 + b".webp")
        foreign = fixtures.picture((109, 91), "WEBP")
        (root / cover).write_bytes(foreign)
        for replacement in (b"", renamed):
            journal.write_bytes(b"".join(replacement if row == line else row for row in lines))
            for attempt in range(2):
                if attempt:
                    self.restart()
                lib = self.recipient
                with lib.db() as db:
                    self.assertIsNone(lib.protected_image_paths(db))
                entry, = lib.state()["entries"]
                package = importing.sharing.prepare(lib, [], selection=[entry["id"]])
                self.addCleanup(package.close)
                self.assertEqual(package.preview["pictures"], 0)
                self.assertTrue(journal.exists())
        folder, = (row["id"] for row in lib.state()["folders"] if row.get("cover_id"))
        lib.delete_folder(folder)
        self.assertEqual((root / cover).read_bytes(), foreign)

    def test_ambiguous_retired_tail_stays_protected_without_a_catalog_proof(self):
        journal, images = self.retired_images()
        cover = next(path for path in images if path.parent.name == "folder-images")
        cover.write_bytes(b"foreign")
        lines = journal.read_bytes().splitlines()
        lines.sort(key=lambda line: b"folder-images/" in line)
        journal.write_bytes(b"\n".join(lines[:-1]) + b"\n" + lines[-1][:12])
        with self.recipient.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")
        state = self.recipient.state()
        for attempt in range(3):
            if attempt:
                state = self.restart()
            with self.recipient.db() as db:
                self.assertIsNone(self.recipient.protected_image_paths(db))
            self.assertTrue(journal.exists())
            self.assertEqual(cover.read_bytes(), b"foreign")
            self.assertTrue(state["entries"])
        folder, = (row["id"] for row in state["folders"] if row.get("cover_id"))
        self.recipient.delete_folder(folder)
        self.assertEqual(cover.read_bytes(), b"foreign")

    def test_catalog_image_proofs_are_checked_before_restart_even_without_the_journal(self):
        journal, images = self.retired_images("import.whfm")
        self.assertFalse(journal.exists())
        cover = next(path for path in images if path.parent.name == "folder-images")
        other = self.root / "other"
        other.write_bytes(fixtures.picture((111, 173), "WEBP"))
        other.replace(cover)
        lib = self.recipient
        with lib.db() as db:
            before = db.total_changes
            self.assertEqual(lib.protected_image_paths(db), {cover})
            self.assertEqual(importing.pending_image_paths(lib.archive, db), {cover})
            self.assertEqual(db.total_changes, before)
        entry, = lib.state()["entries"]
        package = importing.sharing.prepare(lib, [], selection=[entry["id"]])
        self.addCleanup(package.close)
        self.assertEqual(package.preview["pictures"], 1)

    def test_retired_journal_protects_late_replacements_even_without_catalog_proofs(self):
        journal, images = self.retired_images()
        importing.write_marker(journal.parent, "retired")  # old unsealed journal, no later edit
        with self.recipient.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")  # previous writer
        for path in images:
            path.write_bytes(b"foreign")
        with self.recipient.db() as db:
            pending = importing.pending_repairs(self.recipient.archive, db, (), set())
        self.assertTrue(images <= pending.recovery.image_paths)
        self.assertTrue(all((image, journal.parent) in pending.recovery.image_journals for image in images))
        for _ in range(2):
            state = self.restart()
            for path in images:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
                self.assertEqual(path.read_bytes(), b"foreign")
        self.assertFalse(journal.exists())

    def test_truncated_retired_journal_waits_for_warning_storage(self):
        journal, images = self.retired_images()
        journal.write_bytes(journal.read_bytes()[:-12])
        importing.write_marker(journal.parent, "retired")  # old writer retired a recognizable partial row
        for path in images:
            path.write_bytes(b"foreign")
        with self.recipient.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        for _ in range(2):
            state = self.restart()
            self.assertTrue(journal.is_file())
            for path in images:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
        with self.recipient.db() as db:
            db.execute("DROP TRIGGER blocked")
        self.restart()
        self.assertFalse(journal.exists())
        self.assertTrue(all(path.read_bytes() == b"foreign" for path in images))

    def test_retired_journal_does_not_block_unchanged_images(self):
        journal, images = self.retired_images()
        with self.recipient.db() as db:
            pending = importing.pending_repairs(self.recipient.archive, db, (), set())
        self.assertFalse(images & pending.recovery.image_paths)
        state = self.restart()
        self.assertFalse(journal.exists())
        self.assertFalse(any(w["path"] in set(map(str, images)) for w in state["warnings"]))
        self.recipient.delete_entries([state["entries"][0]["id"]])
        for path in images:
            if path.parent.parent.name == "images":
                self.assertFalse(path.exists())

    def test_invalid_line_does_not_hide_later_image_paths_or_authorize_cleanup(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        root = self.recipient.archive
        images = {root / name for name in plan.writes if name.endswith(".webp")}
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        journal.write_bytes(b'bad record\n["images/../../outside.webp", 1]\n' + journal.read_bytes())
        with self.recipient.db() as db:
            pending = importing.pending_repairs(root, db, (), set())
        self.assertEqual(pending.recovery.image_paths, images)
        self.assertIn(journal.parent, pending.unresolved)
        for _ in range(2):
            state = self.restart()
            self.assertTrue(journal.exists())
            for path in images:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
                self.assertTrue(path.is_file())

    def test_damaged_publish_plan_protects_registered_images_before_opening_again(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        root = self.recipient.archive
        images = {root / name for name in plan.writes if name.endswith(".webp")}
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        journal.write_bytes(journal.read_bytes()[:-12])
        for image in images:
            image.write_bytes(b"foreign")
        with self.recipient.db() as db:
            pending = importing.pending_repairs(root, db, (), set())
        self.assertGreaterEqual(len(images), 2)
        self.assertTrue(images <= pending.recovery.image_paths)
        self.assertTrue(all((image, journal.parent) in pending.recovery.image_journals for image in images))
        for _ in range(2):
            state = self.restart()
            for image in images:
                self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])
                self.assertEqual(image.read_bytes(), b"foreign")
            self.assertTrue(journal.exists())

    def test_image_replaced_during_recovery_retirement_still_has_durable_evidence(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        root = self.recipient.archive
        image = root / next(name for name in plan.writes if name.startswith("images/"))
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        unlink = Path.unlink

        def late(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if path == journal:
                image.write_bytes(b"foreign")
            return result

        with mock.patch.object(Path, "unlink", late):
            state = self.restart()
        self.assertEqual(image.read_bytes(), b"foreign")
        for state in (state, self.restart()):
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held files")
    def test_image_check_survives_removal_of_the_last_journal_name(self):
        plan = self.plan("Castle")
        root = self.recipient.archive
        images = {root / name for name in plan.writes if name.endswith(".webp")}
        unlink = Path.unlink
        removed = []

        def change(path, *args, **kwargs):
            result = unlink(path, *args, **kwargs)
            if path.name == "destinations.jsonl" and not removed:
                removed.append(path)
                for image in images:
                    image.write_bytes(b"foreign")
            return result

        with self.recipient.db() as db:
            db.execute("CREATE TRIGGER blocked BEFORE INSERT ON unverified_images BEGIN SELECT RAISE(FAIL, 'busy'); END")
        with mock.patch.object(Path, "unlink", change), self.assertRaises(LibraryError) as caught:
            plan.apply()
        self.assertEqual(len(removed), 1)
        self.assertTrue(set(map(str, images)).issubset(caught.exception.values["unchecked"]))
        for _ in range(2):
            state = self.restart()
            for path in images:
                self.assertIn({"code": "repair_unreadable", "path": str(path)}, state["warnings"])
                self.assertEqual(path.read_bytes(), b"foreign")
        with self.recipient.db() as db:
            db.execute("DROP TRIGGER blocked")
        self.restart()
        with self.recipient.db() as db:
            self.assertFalse(db.execute("SELECT 1 FROM library_info WHERE key LIKE 'zip-image:%'").fetchone())
            self.assertTrue(images <= {root / name for name, in db.execute("SELECT relative_path FROM unverified_images")})

    def test_no_space_before_publication_rechecks_reused_files_even_with_restored_mtime(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        plan = self.plan(*names, "My mode")
        self.assertTrue(plan.writes)
        changed, other = sorted(paths)
        stamp = changed.stat()
        changed.write_bytes(b"!" * stamp.st_size)
        os.utime(changed, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with mock.patch.object(importing.sharing, "check_space", side_effect=LibraryError("share_space")), \
                self.assertRaisesRegex(LibraryError, "share_space") as error:
            plan.apply()
        current = {Path(e["originals"][0]["path"]):e["originals"][0]["present"]
                   for e in self.recipient.state()["entries"]}
        self.assertEqual(current, {changed: False, other: True})
        self.assertEqual(error.exception.values["unchecked"], [str(changed)])

    def test_preview_reports_both_changed_paths_when_the_second_read_expires(self):
        self.check_changed_paths(replace=True)

    def test_preview_invalidates_in_place_edits_with_restored_mtime(self):
        self.check_changed_paths(replace=False)

    def check_changed_paths(self, *, replace):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        read = importing.digest_file
        seen = []

        def change(path, *args):
            if path in paths:
                seen.append(path)
                if len(seen) == 2:
                    for target in paths:
                        stamp = target.stat()
                        if replace:
                            other = self.root / "replacement"
                            other.write_bytes(b"!" * stamp.st_size)
                            other.replace(target)
                        else:
                            target.write_bytes(b"!" * stamp.st_size)
                        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", change), self.assertRaises(LibraryError) as error:
            self.plan(*names)
        self.assertEqual(set(error.exception.values["unchecked"]), set(map(str, paths)))
        self.assertEqual(error.exception.values["path"], str(seen[1]))
        self.assertFalse(any(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_mixed_postcommit_error_lists_all_unconfirmed_paths(self):
        names = ("Castle v2", "My mode")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        plan = self.plan(*names, "PrivateFilm")
        verify = importing.Staging.verify_archive

        def change(stage, **kwargs):
            if kwargs.get("committed_library"):
                paths.update(path for path in stage.published if path.suffix == ".mov")
                for path in paths:
                    path.write_bytes(b"changed")
            return verify(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", change), self.assertRaisesRegex(LibraryError, "file_access") as caught:
            plan.apply()
        self.assertEqual(len(paths), 3)
        self.assertTrue(set(map(str, paths)).issubset(caught.exception.values["unchecked"]))
        self.assertFalse(any(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))

    @unittest.skipIf(os.name == "nt", "Windows denies changes during cleanup")
    def test_damage_during_repair_cleanup_invalidates_new_and_reused_paths(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        target = next(path for path in paths if path.suffix == ".mvar")
        target.write_bytes(b"damaged")
        plan = self.plan(*names)
        finish = importing.finish_repair

        def change(*args):
            for path in paths:
                path.write_bytes(b"changed")
            return finish(*args)

        with mock.patch.object(importing, "finish_repair", change), self.assertRaisesRegex(LibraryError, "file_access") as caught:
            plan.apply()
        self.assertTrue(set(map(str, paths)).issubset(caught.exception.values["unchecked"]))
        self.assertFalse(any(e["originals"][0]["present"] for e in self.recipient.state()["entries"]))

    def test_superseded_preview_does_not_change_the_current_original_or_revision(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        before = {e["id"]: e["revision"] for e in entries}
        read = importing.digest_file
        seen = []

        def cancel(path, *args):
            if path in paths:
                seen.append(path)
                if len(seen) == 2:
                    raise LibraryError("import_expired")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", cancel), self.assertRaisesRegex(LibraryError, "import_expired") as caught:
            self.plan(*names)
        self.assertEqual(set(seen), paths)
        self.assertNotIn("unchecked", caught.exception.values)
        for entry in self.recipient.state()["entries"]:
            self.assertTrue(entry["originals"][0]["present"])
            self.assertEqual(entry["revision"], before[entry["id"]])

    def test_superseded_preview_still_reports_an_actual_change_during_the_read(self):
        entry, = self.plan().apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        read = importing.digest_file

        def cancel(path, *args):
            if path == target:
                stamp = path.stat()
                path.write_bytes(b"!" * stamp.st_size)
                os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                raise LibraryError("import_expired")
            return read(path, *args)

        with mock.patch.object(importing, "digest_file", cancel), self.assertRaisesRegex(LibraryError, "import_expired") as caught:
            self.plan()
        self.assertEqual(caught.exception.values["unchecked"], [str(target)])
        self.assertFalse(self.recipient.state()["entries"][0]["originals"][0]["present"])

    def test_disappearing_backup_source_preserves_the_last_complete_draft(self):
        entry, = self.plan().apply()["entries"]
        path = Path(entry["originals"][0]["path"])
        path.write_bytes(b"unknown personal bytes")
        plan = self.plan()
        copy = importing.copy_file
        drafts = []

        def remove_source(source, target, *args, **kwargs):
            result = copy(source, target, *args, **kwargs)
            if source == path:
                drafts.append(target)
                source.unlink()
            return result

        with mock.patch.object(importing, "copy_file", remove_source), self.assertRaises(LibraryError) as caught:
            plan.apply()
        draft, = drafts
        self.assertEqual(draft.read_bytes(), b"unknown personal bytes")
        self.assertIn(str(draft), caught.exception.values["unchecked"])
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertIn({"code": "unlisted_original", "path": str(draft)}, state["warnings"])
            self.assertEqual(draft.read_bytes(), b"unknown personal bytes")

    def test_damaged_marker_and_incomplete_fallback_read_protect_unread_and_known_names(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        root = self.recipient.archive
        images = {root / name for name in plan.writes if name.endswith(".webp")}
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        marker = journal.parent / "import.whfm"
        marker.write_bytes(marker.read_bytes().replace(b"publish ", b"publis "))
        for path in images:
            path.write_bytes(b"foreign")
        opened = Path.open

        def partial(path, *args, **kwargs):
            stream = opened(path, *args, **kwargs)
            if path == journal:
                readline = stream.readline

                def stop_after_image(size):
                    if seen and mode == "short":
                        return b""
                    if mode == "locked" or seen:
                        raise PermissionError("scanner")
                    line = readline(size)
                    name = importing.image_tail(line)
                    if name:
                        seen.add(root / name)
                    return line

                stream.readline = stop_after_image
            return stream

        with self.recipient.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")
            for mode in ("locked", "error", "short"):
                seen = set()
                with mock.patch.object(Path, "open", partial):
                    pending = importing.pending_repairs(root, db, (), set())
                    self.assertTrue(pending.recovery.image_paths_unknown)
                    self.assertEqual(pending.recovery.image_paths, seen)
                    self.assertEqual(len(seen), int(mode != "locked"))
            pending = importing.pending_repairs(root, db, (), set())
            self.assertFalse(pending.recovery.image_paths_unknown)
            self.assertTrue(images <= pending.recovery.image_paths)
        warnings = self.recipient.scan()["warnings"]
        for path in images:
            self.assertIn({"code": "repair_unreadable", "path": str(path)}, warnings)

    def test_registered_images_are_checked_again_after_a_journal_read_lock(self):
        plan = self.plan("Castle")
        with mock.patch.object(importing.Staging, "finish", return_value=None):
            plan.apply()
        root = self.recipient.archive
        images = {root / name for name in plan.writes if name.endswith(".webp")}
        journal, = root.glob(".whfm-import-*/destinations.jsonl")
        with self.recipient.db() as db:
            db.execute("DELETE FROM library_info WHERE key GLOB 'zip-image:*'")  # previous writer
        for image in images:
            stamp = image.stat()
            image.write_bytes(b"!" * stamp.st_size)
            os.utime(image, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        opened = Path.open

        def deny(path, *args, **kwargs):
            if path == journal:
                raise PermissionError("scanner")
            return opened(path, *args, **kwargs)

        with mock.patch.object(Path, "open", deny):
            self.restart()
            with self.recipient.db() as db:
                self.assertTrue(importing.pending_repairs(root, db, (), set()).recovery.image_paths_unknown)
        listing = Path.iterdir

        def lock_folder(path):
            if path == journal.parent:
                raise PermissionError("scanner")
            return listing(path)

        with mock.patch.object(Path, "iterdir", lock_folder), self.recipient.db() as db:
            self.assertTrue(importing.pending_repairs(root, db, (), set()).recovery.image_paths_unknown)
        with self.recipient.db() as db:
            pending = importing.pending_repairs(root, db, (), set())
        self.assertFalse(pending.recovery.image_paths_unknown)
        self.assertTrue(images <= pending.recovery.image_paths)
        state = self.recipient.scan()
        for image in images:
            self.assertIn({"code": "repair_unreadable", "path": str(image)}, state["warnings"])
        self.assertTrue(journal.exists())

    def test_preview_invalidates_earlier_originals_and_identifies_the_changed_path(self):
        entries = self.plan("Castle v2", "PrivateFilm", "My mode").apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        read = importing.digest_file
        seen = []

        def change(path, *args):
            result = read(path, *args)
            if path in paths and path not in seen:
                seen.append(path)
                if len(seen) == 3:
                    for earlier in seen[:2]:
                        earlier.write_bytes(b"changed")
            return result

        with mock.patch.object(importing, "digest_file", change), self.assertRaisesRegex(LibraryError, "import_expired") as caught:
            self.plan("Castle v2", "PrivateFilm", "My mode")
        self.assertIn(caught.exception.values["path"], list(map(str, seen[:2])))
        for entry in self.recipient.state()["entries"]:
            original, = entry["originals"]
            self.assertEqual(original["present"], Path(original["path"]) == seen[-1])

    def test_preview_invalidates_occupied_and_repairable_originals_before_apply(self):
        names = ("Castle v2", "PrivateFilm")
        entries = self.plan(*names).apply()["entries"]
        for entry in entries:
            path = Path(entry["originals"][0]["path"])
            name, other = (("PrivateFilm", fixtures.sample_film("Other")) if path.suffix == ".mov"
                           else ("Castle v2", fixtures.sample("Other")))
            with self.subTest(name=name):
                original = path.read_bytes()
                for replacement in (other, b"damaged"):
                    self.recipient.scan()
                    path.write_bytes(replacement)
                    if replacement == other:
                        with self.assertRaisesRegex(LibraryError, "import_occupied") as error:
                            self.plan(name)
                        self.assertEqual(error.exception.values["path"], str(path))
                    else:
                        self.assertIn(name, self.plan(name).preview["repairs"])
                    current = next(e for e in self.recipient.state()["entries"] if e["id"] == entry["id"])
                    self.assertTrue(current["originals"][0]["there"])
                    self.assertFalse(current["originals"][0]["present"])
                    self.assertEqual(path.read_bytes(), replacement)
                    path.write_bytes(original)

    def test_preview_keeps_a_verified_download_with_different_raw_bytes_valid(self):
        entry, = self.plan().apply()["entries"]
        original = Path(entry["originals"][0]["path"])
        part = self.root / "download"
        part.write_bytes(fixtures.download(original.read_bytes(), 7))
        raw = transfer.digest_file(part)
        other = original.with_name(raw + original.suffix)
        part.rename(other)
        with self.recipient.db() as db:
            db.execute("INSERT INTO originals VALUES (?, ?, ?, ?, NULL)",
                       (entry["id"], raw, other.relative_to(self.recipient.archive).as_posix(), other.name))
        self.recipient.scan()
        original.write_bytes(b"damaged")
        self.assertIn("Castle v2", self.plan().preview["repairs"])
        originals = self.recipient.state()["entries"][0]["originals"]
        self.assertEqual({Path(o["path"]): o["present"] for o in originals}, {original: False, other: True})

    def test_preview_invalidates_only_the_damaged_film_suffix(self):
        entry, = self.plan("PrivateFilm").apply()["entries"]
        movie = Path(entry["originals"][0]["path"])
        old = movie.with_suffix(".film")
        old.write_bytes(b"damaged")
        relative = old.relative_to(self.recipient.archive).as_posix()
        with self.recipient.db() as db:
            db.execute("UPDATE originals SET relative_path=? WHERE entry_id=?", (relative, entry["id"]))
        plan = self.plan("PrivateFilm")
        self.assertIn(relative, self.recipient.damaged)
        self.assertNotIn(movie.relative_to(self.recipient.archive).as_posix(), self.recipient.damaged)
        self.assertFalse(self.recipient.state()["entries"][0]["originals"][0]["present"])
        repaired, = plan.apply()["entries"]
        self.assertEqual(Path(repaired["originals"][0]["path"]), movie)
        self.assertTrue(repaired["originals"][0]["present"])

    def test_change_during_preview_hash_invalidates_the_original_immediately(self):
        entry, = self.plan().apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        read = importing.digest_file

        def change(path, *args):
            result = read(path, *args)
            if path == target:
                path.write_bytes(b"changed")
            return result

        with mock.patch.object(importing, "digest_file", change), self.assertRaisesRegex(LibraryError, "import_expired") as caught:
            self.plan()
        self.assertEqual(caught.exception.values["path"], str(target))
        self.assertFalse(self.recipient.state()["entries"][0]["originals"][0]["present"])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_postcommit_failure_still_confirms_repaired_and_reused_originals(self):
        entries = self.plan("Castle v2", "My mode", "Castle").apply()["entries"]
        for entry in entries[:2]:
            Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
        self.recipient.scan()
        self.recipient.open_archive()
        plan = self.plan("Castle v2", "My mode", "Castle", "PrivateFilm")
        verify = importing.Staging.verify_archive

        def change(stage, **kwargs):
            if kwargs.get("committed_library"):
                movie = next(path for path in stage.published if path.suffix == ".mov")
                movie.write_bytes(b"changed")
            return verify(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", change), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        for state in (self.recipient.state(), self.restart()):
            self.assertEqual(len(state["entries"]), 4)
            for entry in state["entries"]:
                original, = entry["originals"]
                self.assertEqual(original["present"], Path(original["path"]).suffix != ".mov")

    def test_hardlinked_reused_original_is_refused(self):
        entries = self.plan("Castle v2", "PrivateFilm").apply()["entries"]
        for entry in entries:
            target = Path(entry["originals"][0]["path"])
            alias = self.root / target.name
            os.link(target, alias)
            with self.subTest(path=target):
                with self.assertRaises(LibraryError) as caught:
                    self.plan("Castle v2", "PrivateFilm").apply()
                self.assertEqual(caught.exception.values["path"], str(target))
                self.assertEqual(target.stat().st_nlink, 2)
            alias.unlink()

    def test_replaced_reused_map_between_preview_and_apply_is_invalidated(self):
        entry, = self.plan().apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        plan = self.plan()
        target.write_bytes(b"foreign")
        with self.assertRaisesRegex(LibraryError, "import_expired") as caught:
            plan.apply()
        self.assertEqual(caught.exception.values["path"], str(target))
        self.assertFalse(self.recipient.state()["entries"][0]["originals"][0]["present"])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_reused_original_changed_during_second_reuse(self):
        entries = self.plan("Castle v2", "PrivateFilm").apply()["entries"]
        paths = {Path(e["originals"][0]["path"]) for e in entries}
        plan = self.plan("Castle v2", "PrivateFilm")
        real = Path.open
        reads = []

        def change(path, mode="r", *args, **kwargs):
            if path in paths and mode == "rb" and path not in reads:
                if reads:
                    first = reads[0]
                    stamp = first.stat()
                    first.write_bytes(b"!" * stamp.st_size)
                    os.utime(first, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                reads.append(path)
            return real(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", change), self.assertRaises(LibraryError) as caught:
            plan.apply()
        self.assertEqual(set(reads), paths)
        self.assertEqual(caught.exception.values["path"], str(reads[0]))
        for entry in self.recipient.state()["entries"]:
            original, = entry["originals"]
            self.assertEqual(original["present"], Path(original["path"]) == reads[1])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_reused_film_changed_while_checking_new_map_aborts_the_batch(self):
        entry, = self.plan("PrivateFilm").apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        plan = self.plan("PrivateFilm", "Castle v2")
        read = importing.checked_copy
        touched = []

        def change(path, *args):
            if path.suffix == ".mvar" and not touched:
                stamp = target.stat()
                target.write_bytes(b"?" * stamp.st_size)
                os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                touched.append(path)
            return read(path, *args)

        with mock.patch.object(importing, "checked_copy", change), self.assertRaises(LibraryError) as caught:
            plan.apply()
        self.assertEqual(caught.exception.values["path"], str(target))
        self.assertFalse(touched[0].exists())
        entry, = self.recipient.state()["entries"]
        self.assertFalse(entry["originals"][0]["present"])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_earlier_commit_failure_does_not_skip_invalidation_during_cleanup(self):
        reused, = self.plan("Castle").apply()["entries"]
        plan = self.plan("Castle", "Castle v2", "My mode", "PrivateFilm")
        check, finish = importing.Staging.verify_archive, importing.Staging.finish
        affected = []

        def first(stage, **kwargs):
            if kwargs.get("committed_library"):
                target = next(path for path in stage.published if path.suffix == ".mvar")
                target.write_bytes(b"changed map")
                affected.append(target)
            return check(stage, **kwargs)

        def later(stage):
            if stage.committed:
                target = next(path for path in stage.published if path.suffix == ".mov")
                target.write_bytes(b"changed film")
                affected.append(target)
            return finish(stage)

        with mock.patch.object(importing.Staging, "verify_archive", first), mock.patch.object(importing.Staging, "finish", later):
            with self.assertRaisesRegex(LibraryError, "file_access") as error:
                plan.apply()
        self.assertEqual(len(affected), 2)
        self.assertEqual(error.exception.values["path"], str(affected[0]))
        self.assertTrue(set(map(str, affected)).issubset(error.exception.values["unchecked"]))
        for state in (self.recipient.state(), self.restart()):
            self.assertEqual(len(state["entries"]), 4)
            self.assertIn(reused["id"], {entry["id"] for entry in state["entries"]})
            for entry in state["entries"]:
                original, = entry["originals"]
                self.assertEqual(original["present"], Path(original["path"]) not in affected)

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_postcommit_failure_invalidates_both_reused_and_published_originals(self):
        entry, = self.plan("PrivateFilm").apply()["entries"]
        reused = Path(entry["originals"][0]["path"])
        plan = self.plan("PrivateFilm", "Castle v2")
        verify = importing.Staging.verify_archive

        def change(stage, **kwargs):
            if kwargs.get("committed_library"):
                new = next(path for path in stage.published if path.suffix == ".mvar")
                for path in (reused, new):
                    path.write_bytes(b"other")
            return verify(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", change), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        for state in (self.recipient.state(), self.restart()):
            self.assertEqual(len(state["entries"]), 2)
            for entry in state["entries"]:
                original, = entry["originals"]
                self.assertFalse(original["present"])
                self.assertEqual(Path(original["path"]).read_bytes(), b"other")

    def test_unconfirmed_publication_keeps_journal_and_reports_target(self):
        plan = self.plan()
        target = self.recipient.archive / next(p for p in plan.writes if p.endswith(".mvar"))
        verify = transfer.verify_copy

        def fail(path, *args, **kwargs):
            if path == target:
                raise PermissionError("scanner")
            return verify(path, *args, **kwargs)

        with mock.patch.object(transfer, "verify_copy", fail), mock.patch.object(transfer, "take_back", return_value=False):
            with self.assertRaisesRegex(LibraryError, "file_access") as caught:
                plan.apply()
        self.assertIn(str(target), caught.exception.values["unchecked"])
        self.assertTrue(list(self.recipient.archive.glob(".whfm-import-*/destinations.jsonl")))
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertIn({"code": "unlisted_original", "path": str(target)}, state["warnings"])
            self.assertEqual(target.read_bytes(), self.second)

    def test_repair_backup_copy_error_keeps_a_foreign_part(self):
        entry, = self.plan().apply()["entries"]
        target = Path(entry["originals"][0]["path"])
        target.write_bytes(b"damaged")
        plan = self.plan()
        copy = importing.copy_file

        def fail(source, part, *args, **kwargs):
            copy(source, part, *args, **kwargs)
            self.assertEqual(part.parent.parent.name, "replaced-originals")
            self.part = part
            other = self.root / "other"
            other.write_bytes(b"foreign")
            other.replace(part)
            raise OSError("copy failed")

        with mock.patch.object(importing, "copy_file", fail), self.assertRaisesRegex(LibraryError, "file_access") as caught:
            plan.apply()
        self.assertEqual(target.read_bytes(), b"damaged")
        self.assertEqual(self.part.read_bytes(), b"foreign")
        self.assertIn(str(self.part), caught.exception.values["unchecked"])
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertIn({"code": "unlisted_original", "path": str(self.part)}, state["warnings"])

    def test_aborted_import_keeps_a_replacement_and_reports_its_path(self):
        plan = self.plan()
        remember = importing.Staging.remember_destinations

        def swapped(stage):
            remember(stage)
            self.part = stage.ready[0][0]
            other = self.root / "other"
            other.write_bytes(b"foreign")
            other.replace(self.part)
            raise LibraryError("import_expired")

        with mock.patch.object(importing.Staging, "remember_destinations", swapped), self.assertRaises(LibraryError):
            plan.apply()
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertFalse(state["entries"])
            self.assertEqual(self.part.read_bytes(), b"foreign")
            self.assertTrue((self.part.parent / "destinations.jsonl").exists())
            self.assertIn({"code": "unverified_part", "path": str(self.part)}, state["warnings"])

    def test_tampered_film_before_journal_never_publishes(self):
        plan = self.plan("PrivateFilm")
        remember = importing.Staging.remember_destinations

        def change(stage):
            self.part = stage.ready[0][0]
            self.part.write_bytes(b"changed")
            remember(stage)

        with mock.patch.object(importing.Staging, "remember_destinations", change), self.assertRaises(LibraryError):
            plan.apply()
        self.assertFalse(self.restart()["entries"])
        self.assertEqual(self.part.read_bytes(), b"changed")

    def test_success_reports_only_remaining_parts(self):
        root = self.recipient.archive
        stage = importing.Staging(root, ExitStack())
        unknown = stage.folder / "0.whfm-part"
        unknown.write_bytes(b"foreign")
        stale = stage.folder / "missing.whfm-part"
        self.recipient.scan_result["warnings"].append({"code": "unverified_part", "path": str(stale)})
        result = self.plan("Castle").apply()
        for state in (result, self.recipient.state(), self.restart()):
            self.assertEqual([w["path"] for w in state["warnings"] if w["code"] == "unverified_part"], [str(unknown)])
            self.assertEqual(len(state["entries"]), 1)
        self.assertFalse(self.recipient.import_stages)

    @unittest.skipIf(os.name == "nt", "Windows holds new targets against replacement")
    def test_changed_during_commit_is_immediately_marked_damaged(self):
        plan = self.plan()
        target = self.recipient.archive / next(p for p in plan.writes if p.endswith(".mvar"))
        connect = self.recipient.db
        other = self.root / "other"
        other.write_bytes(b"!" * len(self.second))

        @contextmanager
        def late():
            with connect() as db:
                yield db
                if db.in_transaction and target.exists() and other.exists():
                    other.replace(target)

        with mock.patch.object(self.recipient, "db", late), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        for state in (self.recipient.state(), self.restart(), self.restart()):
            entry, = state["entries"]
            self.assertFalse(entry["originals"][0]["present"])
            self.assertEqual(target.read_bytes(), b"!" * len(self.second))

    def test_denied_read_preserves_the_part_and_warning_after_release(self):
        plan = self.plan()
        real = Path.open
        blocked = []

        def deny(path, mode="r", *args, **kwargs):
            if path.suffix == ".whfm-part" and mode == "rb":
                blocked.append(path)
                raise PermissionError("scanner")
            return real(path, mode, *args, **kwargs)

        with mock.patch.object(Path, "open", deny), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        self.assertTrue(blocked)
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertEqual(state["entries"], [])
            self.assertEqual(blocked[0].read_bytes(), self.second)
            self.assertIn({"code": "unverified_part", "path": str(blocked[0])}, state["warnings"])

    def test_new_part_name_after_publication_is_not_owned_on_rollback(self):
        plan = self.plan()
        publish = importing.Staging.publish

        def interrupted(stage, rollback):
            publish(stage, rollback)
            self.part = stage.ready[0][0]
            with self.part.open("xb") as stream:
                stream.write(b"other writer")
            raise LibraryError("import_expired")

        with mock.patch.object(importing.Staging, "publish", interrupted), self.assertRaisesRegex(LibraryError, "import_expired"):
            plan.apply()
        for state in (self.recipient.state(), self.restart(), self.restart()):
            self.assertEqual(state["entries"], [])
            self.assertEqual(self.part.read_bytes(), b"other writer")
            self.assertIn({"code": "unverified_part", "path": str(self.part)}, state["warnings"])

    @unittest.skipIf(os.name == "nt", "POSIX publication")
    def test_moved_link_during_zip_publication_never_reports_success(self):
        plan = self.plan("PrivateFilm")
        link = os.link

        def move(part, target):
            link(part, target)
            self.moved = part.rename(part.with_name("moved.whfm-part"))

        with mock.patch("os.link", move), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        self.assertEqual(self.moved.read_bytes(), fixtures.sample_film("PrivateFilm"))
        self.assertEqual(self.restart()["entries"], [])

    @unittest.skipIf(os.name == "nt", "Windows denies changes to held targets")
    def test_first_target_changed_during_second_postcommit_read(self):
        data = self.data_zip(self.export(selection=[self.ids["Castle v2"], self.ids["PrivateFilm"]]))
        plan = importing.Import(self.recipient, str(self.recipient.archive), data)
        self.addCleanup(plan.close)
        real, read = importing.Staging.verify_archive, importing.checked_copy
        seen = []

        def observe(stage, **kwargs):
            if not kwargs.get("committed_library"):
                return real(stage, **kwargs)
            first, second = [path for path in stage.published if path.parent.parent.name == "files"]

            def change(path, *args):
                if path == second and not seen:
                    stamp = first.stat()
                    first.write_bytes(b"!" * stamp.st_size)
                    os.utime(first, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                    seen.append(first)
                return read(path, *args)

            with mock.patch.object(importing, "checked_copy", change):
                return real(stage, **kwargs)

        with mock.patch.object(importing.Staging, "verify_archive", observe), self.assertRaisesRegex(LibraryError, "file_access"):
            plan.apply()
        first, = seen
        for state in (self.recipient.state(), self.restart()):
            self.assertEqual(len(state["entries"]), 2)
            for entry in state["entries"]:
                original, = entry["originals"]
                self.assertEqual(original["present"], Path(original["path"]) != first)
