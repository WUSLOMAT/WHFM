"""List changes near removal, publication and commit, with synthetic MCC files."""

from contextlib import contextmanager
import errno
import os
from pathlib import Path
import sqlite3
import unittest
from unittest import mock

import test_archive_lists as copies
import test_workflow as fixtures
from whfm import lists
from whfm.transfer import UnconfirmedCopy

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class ListCompletionTest(copies.PrivateCopies):
    fixture = staticmethod(fixtures.ListsTest.setUp)
    start = fixtures.ListsTest.start
    map = staticmethod(fixtures.ListsTest.map)
    new_label = fixtures.ListsTest.new_label
    put = fixtures.ListsTest.put
    there = fixtures.ListsTest.there
    run_list = fixtures.ListsTest.run_list

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch("whfm.library.check_trash"))
        self.folder = self.folders["first"]
        self.put("first", 1, 2)

    def at_commit(self, action):
        connect = self.library.db
        fired = False

        @contextmanager
        def intervene():
            nonlocal fired
            with connect() as db:
                yield db
                if (not fired and db.in_transaction and
                        db.execute("SELECT 1 FROM installed_lists WHERE label_id=?", (self.b,)).fetchone()):
                    fired = True
                    action(db)

        return mock.patch.object(self.library, "db", intervene)

    def take_out(self, label, profile="first"):
        plan = self.library.plan_list(None, profile, label)
        return plan, self.library.apply_list(None, profile, label, plan["token"])

    def test_taking_a_list_out_moves_only_its_own_maps(self):
        self.put("first", 3, 9, 10)
        self.put("second", 1)
        self.run_list(self.a)
        plan, result = self.take_out(self.a)
        self.assertEqual(([item["name"] for item in plan["leaving"]], plan["coming"], plan["staying"], plan["blocked"]),
                         (["Map 01", "Map 02", "Map 03", "Map 04", "Map 05"], [], [], False))
        self.assertEqual((result["done"], sorted(result["removed"]), result["installed"]), (True, [f"Map {number:02d}" for number in range(1, 6)], []))
        self.assertEqual((self.there(), self.there("second")), ([9, 10], [1]))
        self.assertEqual(len(fixtures.TRASHED), 5)
        state = self.reopen()
        self.assertEqual(state["installed_lists"], {})
        self.assertTrue(all(original["present"] for entry in state["entries"] for original in entry["originals"]))
        again, result = self.take_out(self.a)
        self.assertEqual((again["leaving"], result["done"], result["removed"]), ([], True, []))

    def test_removal_preview_counts_profile_copies_and_rechecks_shared_lists(self):
        self.put("first", 4)
        self.put("second", 1)
        (self.folder / "duplicate.mvar").write_bytes(self.map(1))
        self.library.label_entries([self.ids[4]], name="Not a list", as_list=False)
        plan = self.library.plan_list(None, "first", self.a)
        self.assertEqual(plan["leaving"], [
            {"name": "Map 01", "game": "Halo3", "copies": 2, "shared": True},
            {"name": "Map 02", "game": "Halo3", "copies": 1, "shared": True},
            {"name": "Map 04", "game": "Halo3", "copies": 1, "shared": False},
        ])
        self.new_label("Also here", 4)
        stale = self.library.apply_list(None, "first", self.a, plan["token"])
        self.assertTrue(stale["changed"])
        self.assertTrue(stale["plan"]["leaving"][-1]["shared"])
        self.assertEqual(fixtures.TRASHED, [])
        _, result = self.take_out(self.a)
        self.assertEqual((result["removed_files"], len(result["removed"]), len(fixtures.TRASHED)), (4, 3, 4))
        self.assertEqual(self.there("second"), [1])

    def test_taking_a_list_out_keeps_another_one_in_mind(self):
        self.run_list(self.b)
        self.put("first", 3)
        _, result = self.take_out(self.a)
        self.assertTrue(result["done"])
        self.assertEqual(self.there(), [7, 8])  # 1 and 2 belong to both, the window named them
        self.assertEqual(self.reopen()["installed_lists"], {"first": self.b})

    def test_taking_a_list_out_needs_every_original(self):
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == self.ids[2])
        Path(entry["originals"][0]["path"]).write_bytes(b"changed by somebody")
        plan, result = self.take_out(self.a)
        self.assertTrue(plan["blocked"])
        self.assertEqual([(problem["name"], problem["reason"]) for problem in plan["problems"]], [("Map 02", "not_held")])
        self.assertFalse(result["done"])
        self.assertEqual((self.there(), fixtures.TRASHED), ([1, 2], []))

    def test_taking_a_list_out_stops_when_something_changed_since_the_preview(self):
        plan = self.library.plan_list(None, "first", self.a)
        self.put("first", 4)
        result = self.library.apply_list(None, "first", self.a, plan["token"])
        self.assertEqual((result["done"], result["changed"], [item["name"] for item in result["plan"]["leaving"]]), (False, True, ["Map 01", "Map 02", "Map 04"]))
        self.assertEqual((self.there(), fixtures.TRASHED), ([1, 2, 4], []))

    def test_taking_nothing_out_is_no_request(self):
        with self.assertRaises(fixtures.LibraryError):
            self.library.plan_list(None, "first", None)

    def test_staying_map_replaced_before_removal(self):
        self.put("first", 3)
        prepare = lists.lay_ready
        path = self.folder / "own-1.mvar"

        def exchange(*args):
            ready = prepare(*args)
            before = path.stat()
            other = self.root / "replacement"
            other.write_bytes(self.map(10))
            os.utime(other, ns=(before.st_atime_ns, before.st_mtime_ns))
            other.replace(path)
            self.assertEqual((before.st_size, before.st_mtime_ns), (path.stat().st_size, path.stat().st_mtime_ns))
            return ready

        with mock.patch.object(lists, "lay_ready", exchange):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertTrue(result["changed"])
        self.assertEqual(fixtures.TRASHED, [])
        self.assertEqual(path.read_bytes(), self.map(10))
        self.assertEqual((self.folder / "own-3.mvar").read_bytes(), self.map(3))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_additional_name_for_a_prepared_copy_stops_before_removal(self):
        self.put("first", 3)
        prepare = lists.lay_ready
        extra = self.root / "extra"

        def link(*args):
            ready = prepare(*args)
            os.link(ready[0][1], extra)
            return ready

        with mock.patch.object(lists, "lay_ready", link):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(fixtures.TRASHED, [])
        self.assertEqual(extra.read_bytes(), self.map(7))
        self.assertEqual((self.folder / "own-3.mvar").read_bytes(), self.map(3))

    def test_map_swapped_at_the_last_preparation_check_stays_in_the_profile(self):
        self.put("first", 3)
        remove = lists.remove

        def intervene(library, item, root, check_ready, protect):
            def change(outgoing, facts):
                replacement = self.root / "replacement"
                replacement.write_bytes(self.map(10))
                replacement.replace(self.folder / "own-3.mvar")
                check_ready(outgoing, facts)

            remove(library, item, root, change, protect)

        with mock.patch.object(lists, "remove", intervene):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["removed"], [])
        self.assertEqual(fixtures.TRASHED, [])
        self.assertEqual((self.folder / "own-3.mvar").read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_staying_lock_reports_the_exact_map_and_path(self):
        path = self.folder / "own-2.mvar"
        from whfm import importing
        hold = importing.hold_read_only

        def lock(candidate, held):
            if candidate == path:
                raise OSError(32, "locked")
            return hold(candidate, held)

        with mock.patch.object(importing, "hold_read_only", lock):
            _, result = self.run_list(self.b)
        self.assertEqual(result["failed"], {"name": "Map 02", "path": str(path), "reason": "in_use"})
        self.assertEqual(result["installed"], [])
        self.assertFalse(list(self.folder.glob("*.whfm-part")))

    def test_last_archive_check_cannot_hide_a_replacement_of_the_outgoing_map(self):
        self.put("first", 3)
        outgoing = self.folder / "own-3.mvar"
        check = self.library.check_archive_copy
        replaced = []

        def replace(root, path, expected):
            check(root, path, expected)
            if path.parent.name == self.ids[3] and not replaced:
                replaced.append(path)
                other = self.root / "replacement"
                other.write_bytes(self.map(10))
                other.replace(outgoing)

        with mock.patch.object(self.library, "check_archive_copy", replace):
            _, result = self.run_list(self.b, start=self.a)
        self.assertEqual(len(replaced), 1)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"], {"name": "Map 03", "reason": "file_changed"})
        self.assertEqual(result["removed"], [])
        self.assertEqual(fixtures.TRASHED, [])
        self.assertEqual(outgoing.read_bytes(), self.map(10))

    def test_prepared_map_without_an_archive_copy_survives_cleanup(self):
        self.put("first", 3)
        original, = (self.library.archive / "files" / self.ids[7]).glob("*.mvar")

        def loss(path):
            fixtures.fake_trash(path)
            original.unlink()

        with mock.patch("whfm.library.move_to_trash", loss):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], [])
        part, = self.folder.glob("*.whfm-part")
        self.assertEqual(result["unconfirmed"], [{"name": "Map 07", "path": str(part), "reason": "batch_check"}])
        for _ in range(2):
            state = self.reopen()
            self.assertEqual(part.read_bytes(), self.map(7))
            self.assertIn({"code": "unverified_part", "path": str(part)}, state["warnings"])
            self.assertEqual(state["installed_lists"], {})

    def test_failed_catalog_correction_names_only_the_retracted_map(self):
        for i in range(46):
            (self.folder / f"extra-{i}.mvar").write_bytes(self.map(9))

        def arrive(db):
            self.last = Path(db.execute("SELECT path FROM installations WHERE entry_id=?", (self.ids[8],)).fetchone()[0])
            self.put("first", 10)
            db.execute("CREATE TRIGGER refused BEFORE DELETE ON installations BEGIN SELECT RAISE(FAIL, 'busy'); END")

        with self.at_commit(arrive):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"]["reason"], "database")
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(result["catalog_errors"], [{"name": "Map 08", "path": str(self.last)}])
        self.assertEqual(result["unconfirmed"], [])
        self.assertFalse(self.last.exists())
        self.assertEqual(len(list(self.folder.glob("*.mvar"))), 50)

    def test_arrival_during_second_publication_rolls_back_only_the_excess_copy(self):
        for i in range(46):
            (self.folder / f"extra-{i}.mvar").write_bytes(self.map(9))
        publish = lists.publish_new
        targets = []

        def intercept(part, target, *args, check, **kwargs):
            def arrive():
                check()
                if len(targets) == 2:
                    self.put("first", 10)

            targets.append(target)
            return publish(part, target, *args, check=arrive, **kwargs)

        with mock.patch.object(lists, "publish_new", intercept):
            plan, result = self.run_list(self.b)
        self.assertEqual(plan["places"][0]["after"], 50)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(len(list(self.folder.glob("*.mvar"))), 50)
        self.assertEqual(targets[0].read_bytes(), self.map(7))
        self.assertFalse(targets[1].exists())
        self.assertEqual((self.folder / "own-10.mvar").read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {})

    @unittest.skipIf(os.name == "nt", "Windows rolls back using the open handle")
    def test_failed_rollback_after_arrival_reports_the_excess_copy(self):
        self.put("first", 7)
        for i in range(46):
            (self.folder / f"extra-{i}.mvar").write_bytes(self.map(9))
        link = os.link

        def arrive(part, target, **kwargs):
            if target.parent == self.folder and target.suffix == ".mvar":
                self.put("first", 10)
                self.target = target
            return link(part, target, **kwargs)

        with mock.patch("os.link", arrive), mock.patch("whfm.transfer.take_back", return_value=False):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], [])
        self.assertEqual(result["unconfirmed"], [{"name": "Map 08", "path": str(self.target), "reason": "batch_check",
                                                  "count": 51, "limit": 50}])
        self.assertEqual(self.target.read_bytes(), self.map(8))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_returned_copy_is_not_reported_as_missing_after_a_blocked_restoration(self):
        self.put("first", 3)
        first = self.folder / "again.mvar"
        first.write_bytes(self.map(3))
        original = first.stat()

        def intervene(path):
            if path == first:
                fixtures.fake_trash(path)
                fixtures.TRASHED[-1][1].rename(first)
            else:
                raise PermissionError("second copy blocked")

        with mock.patch("whfm.library.move_to_trash", intervene):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertTrue(os.path.samestat(original, first.stat()))
        self.assertEqual(first.read_bytes(), self.map(3))
        self.assertEqual((self.folder / "own-3.mvar").read_bytes(), self.map(3))
        self.assertEqual(result["removed"], [])
        self.assertEqual(result["moved"], [])
        self.assertIsNone(result["partly"])
        self.assertFalse(result["unconfirmed_restores"])

    def test_replaced_duplicate_is_not_adopted_between_removals(self):
        self.put("first", 3)
        first, second = self.folder / "again.mvar", self.folder / "own-3.mvar"
        first.write_bytes(self.map(3))
        other = self.root / "replacement"
        other.write_bytes(self.map(3))
        stamp = other.stat()

        def move(path):
            fixtures.fake_trash(path)
            if path == first:
                other.replace(second)

        with mock.patch("whfm.library.move_to_trash", move):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"], {"name": "Map 03", "reason": "file_changed"})
        self.assertEqual(len(fixtures.TRASHED), 1)
        self.assertTrue(os.path.samestat(stamp, second.stat()))
        self.assertEqual(first.read_bytes(), self.map(3))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_byte_identical_replacement_invalidates_the_preview(self):
        self.put("first", 3)
        plan = self.library.plan_list(self.b, "first", self.a)
        other = self.root / "replacement"
        other.write_bytes(self.map(3))
        other.replace(self.folder / "own-3.mvar")
        result = self.library.apply_list(self.b, "first", self.a, plan["token"])
        self.assertTrue(result["changed"])
        self.assertFalse(result["done"])
        self.assertEqual(fixtures.TRASHED, [])

    def test_unverified_archive_map_blocks_the_preview(self):
        path, = (self.library.archive / "files" / self.ids[7]).glob("*.mvar")
        os.link(path, self.root / "extra")
        plan, result = self.run_list(self.b)
        self.assertTrue(plan["blocked"])
        self.assertIn({"name": "Map 07", "reason": "archive_changed"}, plan["problems"])
        self.assertFalse(result["done"])
        self.assertEqual(len(list(self.folder.glob("*.mvar"))), 2)
        self.assertEqual(self.reopen()["installed_lists"], {})

    @unittest.skipIf(os.name == "nt", "The staying map is held on Windows")
    def test_changed_staying_map_is_named_during_removal(self):
        self.put("first", 3)
        remove = lists.remove

        def change(*args):
            (self.folder / "own-1.mvar").write_bytes(self.map(10))
            remove(*args)

        with mock.patch.object(lists, "remove", change):
            _, result = self.run_list(self.b, start=self.a)
        self.assertEqual(result["failed"], {"name": "Map 01", "reason": "file_changed"})
        self.assertEqual(fixtures.TRASHED, [])

    def test_uncertain_restore_is_not_counted_as_a_removal(self):
        self.put("first", 3)
        first = self.folder / "again.mvar"
        first.write_bytes(self.map(3))
        publish = lists.publish_new

        def deny_second(path):
            if fixtures.TRASHED:
                raise PermissionError("locked")
            fixtures.fake_trash(path)

        def uncertain(part, target, *args, **kwargs):
            publish(part, target, *args, **kwargs)
            raise UnconfirmedCopy(errno.EIO, "check destination", str(target))

        with mock.patch("whfm.library.move_to_trash", deny_second), mock.patch.object(lists, "publish_new", uncertain):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(first.read_bytes(), self.map(3))
        self.assertEqual(result["moved"], [])
        self.assertIsNone(result["partly"])
        self.assertEqual(result["unconfirmed"], [])
        self.assertEqual(result["unconfirmed_restores"], [{"name": "Map 03", "path": str(first), "reason": "batch_check"}])
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_failed_commit_rechecks_the_first_copy_after_reading_the_second(self):
        read = Path.read_bytes
        targets = []

        def fail(db):
            for number in (7, 8):
                row = db.execute("SELECT path FROM installations WHERE entry_id=?", (self.ids[number],)).fetchone()
                targets.append(Path(row[0]))
            raise sqlite3.OperationalError("locked")

        def exchange(path):
            if targets and path == targets[1]:
                other = self.root / "replacement"
                other.write_bytes(self.map(10))
                other.replace(targets[0])
            return read(path)

        with self.at_commit(fail), mock.patch.object(Path, "read_bytes", exchange):
            _, result = self.run_list(self.b)
        self.assertEqual(result["failed"]["reason"], "database")
        self.assertEqual(targets[0].read_bytes(), self.map(10))
        self.assertEqual(result["installed"], ["Map 08"])
        self.assertEqual(result["unconfirmed"], [{"name": "Map 07", "path": str(targets[0]), "reason": "batch_check"}])
        self.assertEqual(self.reopen()["installed_lists"], {})
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM installations WHERE path=?", (str(targets[0]),)).fetchone())

    def test_extra_map_at_commit_does_not_confirm_51_maps(self):
        for i in range(46):
            (self.folder / f"extra-{i}.mvar").write_bytes(self.map(9))
        with self.at_commit(lambda db: self.put("first", 10)):
            plan, result = self.run_list(self.b)
        self.assertEqual(plan["places"][0]["after"], 50)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"]["reason"], "changed")
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(result["unconfirmed"], [])
        self.assertEqual(len(list(self.folder.glob("*.mvar"))), 50)
        with self.library.db() as db:
            rows = db.execute("SELECT entry_id FROM installations WHERE entry_id IN (?, ?)", (self.ids[7], self.ids[8]))
            self.assertEqual([row[0] for row in rows], [self.ids[7]])
        self.assertEqual((self.folder / "own-10.mvar").read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_blocked_excess_at_commit_reports_the_actual_count_and_the_last_path(self):
        for i in range(46):
            (self.folder / f"extra-{i}.mvar").write_bytes(self.map(9))

        def arrive(db):
            self.last = Path(db.execute("SELECT path FROM installations WHERE entry_id=?", (self.ids[8],)).fetchone()[0])
            self.put("first", 10)

        with self.at_commit(arrive), mock.patch.object(lists, "take_back", return_value=False) as rollback:
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(rollback.call_count, 1)
        self.assertEqual(rollback.call_args.args[0], self.last)
        self.assertEqual(result["unconfirmed"], [{"name": "Map 08", "path": str(self.last), "reason": "batch_check",
                                                  "count": 51, "limit": 50}])
        self.assertEqual(self.last.read_bytes(), self.map(8))
        self.assertEqual(len(list(self.folder.glob("*.mvar"))), 51)
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_no_removals_still_checks_staying_content_before_first_publication(self):
        prepare = lists.lay_ready
        existing = self.folder / "own-1.mvar"

        def change(*args):
            ready = prepare(*args)
            before = existing.stat()
            existing.write_bytes(self.map(10))
            os.utime(existing, ns=(before.st_atime_ns, before.st_mtime_ns))
            return ready

        with mock.patch.object(lists, "lay_ready", change), mock.patch.object(lists, "publish_new") as publish:
            _, result = self.run_list(self.b)
        publish.assert_not_called()
        self.assertFalse(result["done"])
        self.assertTrue(result["changed"])
        self.assertEqual(existing.read_bytes(), self.map(10))
        self.assertEqual(len(list(self.folder.iterdir())), 2)
        self.assertEqual(self.reopen()["installed_lists"], {})

    @unittest.skipUnless(os.name == "nt", "Windows read handles")
    def test_windows_protects_the_leaving_original_through_trash_and_the_staying_map_through_commit(self):
        self.put("first", 3)
        original, = (self.library.archive / "files" / self.ids[3]).glob("*.mvar")
        first, second = self.folder / "own-1.mvar", self.folder / "own-2.mvar"
        checks = []
        verify = lists.verify_copy

        def locked(path, phase):
            with self.assertRaises(PermissionError):
                path.write_bytes(self.map(10))
            checks.append(phase)

        def check(path, *args, **kwargs):
            if path == second and "commit" in checks:
                locked(first, "final")
                locked(original, "outgoing-final")
            return verify(path, *args, **kwargs)

        def trash(path):
            locked(original, "trash")
            fixtures.fake_trash(path)

        with self.at_commit(lambda db: locked(first, "commit")), mock.patch.object(lists, "verify_copy", check), \
                mock.patch("whfm.library.move_to_trash", trash):
            _, result = self.run_list(self.b, start=self.a)
        self.assertEqual(checks, ["trash", "commit", "final", "outgoing-final"])
        self.assertTrue(result["done"])
        self.assertEqual(original.read_bytes(), self.map(3))
        self.assertEqual(first.read_bytes(), self.map(1))
        self.assertEqual(self.reopen()["installed_lists"], {"first": self.b})

    def test_changed_leaving_original_stops_publication_and_keeps_previous_suggestion(self):
        self.put("first", 3)
        original, = (self.library.archive / "files" / self.ids[3]).glob("*.mvar")
        with self.library.db() as db:
            db.execute("INSERT INTO installed_lists VALUES (?, 'first', ?, 'before')", (str(self.mcc), self.a))
        publish = lists.publish_new

        def intervene(*args, **kwargs):
            before = original.stat()
            original.write_bytes(self.map(10))
            os.utime(original, ns=(before.st_atime_ns, before.st_mtime_ns))
            return publish(*args, **kwargs)

        with mock.patch("whfm.importing.hold_read_only"), mock.patch.object(lists, "publish_new", intervene):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["removed"], ["Map 03"])
        self.assertEqual(result["failed"], {"name": "Map 03", "reason": "not_held"})
        self.assertEqual(original.read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {"first": self.a})

    def test_changed_leaving_original_at_commit_restores_the_suggestion(self):
        self.put("first", 3)
        original, = (self.library.archive / "files" / self.ids[3]).glob("*.mvar")
        with self.library.db() as db:
            db.execute("INSERT INTO installed_lists VALUES (?, 'first', ?, 'before')", (str(self.mcc), self.a))

        def change(db):
            before = original.stat()
            original.write_bytes(self.map(10))
            os.utime(original, ns=(before.st_atime_ns, before.st_mtime_ns))

        with mock.patch("whfm.importing.hold_read_only"), self.at_commit(change):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["removed"], ["Map 03"])
        self.assertEqual(result["installed"], ["Map 07", "Map 08"])
        self.assertEqual(result["failed"], {"name": "Map 03", "reason": "not_held"})
        self.assertEqual(original.read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {"first": self.a})

    def test_recheck_every_restored_path_after_last_publication(self):
        self.put("first", 3)
        first = self.folder / "a.mvar"
        second = self.folder / "b.mvar"
        for path in (first, second):
            path.write_bytes(self.map(3))
        restore = lists.put_back

        def stop(path):
            if len(fixtures.TRASHED) == 2:
                raise PermissionError("locked")
            fixtures.fake_trash(path)

        def change(path, data, facts):
            published = restore(path, data, facts)
            if path == second:
                before = first.stat()
                first.write_bytes(self.map(10))
                os.utime(first, ns=(before.st_atime_ns, before.st_mtime_ns))
            return published

        with mock.patch("whfm.library.move_to_trash", stop), mock.patch.object(lists, "put_back", change):
            _, result = self.run_list(self.b, start=self.a)
        self.assertFalse(result["done"])
        self.assertEqual(result["unconfirmed_restores"], [
            {"name": "Map 03", "path": str(first), "reason": "batch_check"}])
        self.assertEqual(first.read_bytes(), self.map(10))
        self.assertEqual(second.read_bytes(), self.map(3))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_unconfirmed_publication_names_its_path(self):
        def uncertain(part, target, opened, expected, **kwargs):
            self.target = target
            target.write_bytes(part.read_bytes())
            raise UnconfirmedCopy(errno.EIO, "check destination", str(target))

        with mock.patch.object(lists, "publish_new", uncertain):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], [])
        self.assertEqual(result["unconfirmed"], [{"name": "Map 07", "path": str(self.target), "reason": "batch_check"}])
        self.assertEqual(self.target.read_bytes(), self.map(7))
        self.assertEqual(self.reopen()["installed_lists"], {})

    def test_changed_staying_map_in_last_transaction_keeps_previous_suggestion(self):
        with self.library.db() as db:
            db.execute("INSERT INTO installed_lists VALUES (?, 'first', ?, 'before')", (str(self.mcc), self.a))
        existing = self.folder / "own-1.mvar"

        def change(db):
            before = existing.stat()
            existing.write_bytes(self.map(10))
            os.utime(existing, ns=(before.st_atime_ns, before.st_mtime_ns))
            self.assertTrue(os.path.samestat(before, existing.stat()))

        # Exercise the fallback for a filesystem without Windows sharing restrictions.
        with self.at_commit(change), mock.patch("whfm.importing.hold_read_only"):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"]["reason"], "changed")
        self.assertEqual(existing.read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {"first": self.a})

    def test_additional_map_during_final_read_changes_the_plan(self):
        confirmed = lists.confirmed

        def arrive(copies):
            names = confirmed(copies)
            self.put("first", 10)
            return names

        with mock.patch.object(lists, "confirmed", arrive):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["failed"]["reason"], "changed")
        self.assertEqual((self.folder / "own-10.mvar").read_bytes(), self.map(10))
        self.assertEqual(self.reopen()["installed_lists"], {})

    @unittest.skipIf(os.name == "nt", "Windows holds the new files against changes")
    def test_last_check_retracts_only_our_invalid_installation(self):
        def link(db):
            self.target = Path(db.execute("SELECT path FROM installations WHERE entry_id=?", (self.ids[8],)).fetchone()[0])
            os.link(self.target, self.root / "extra")

        with self.at_commit(link):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(result["unconfirmed"][0]["path"], str(self.target))
        self.assertEqual(self.target.read_bytes(), self.map(8))
        self.assertEqual(self.reopen()["installed_lists"], {})
        with self.library.db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM installations WHERE path=?", (str(self.target),)).fetchone())
            self.assertIsNotNone(db.execute("SELECT 1 FROM installations WHERE entry_id=?", (self.ids[7],)).fetchone())

    @unittest.skipIf(os.name == "nt", "Windows holds the new files against changes")
    def test_correcting_invalid_copy_keeps_later_database_assignment(self):
        def reassign(db):
            row = db.execute("SELECT path FROM installations WHERE entry_id=?", (self.ids[8],)).fetchone()
            self.target = Path(row[0])
            self.target.unlink()
            db.execute("UPDATE installations SET entry_id=? WHERE path=?", (self.ids[9], str(self.target)))

        with self.at_commit(reassign):
            _, result = self.run_list(self.b)
        self.assertFalse(result["done"])
        self.assertEqual(result["installed"], ["Map 07"])
        self.assertEqual(self.reopen()["installed_lists"], {})
        with self.library.db() as db:
            row = db.execute("SELECT entry_id FROM installations WHERE path=?", (str(self.target),)).fetchone()
            self.assertEqual(row[0], self.ids[9])
