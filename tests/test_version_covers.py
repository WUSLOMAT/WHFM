"""Local screenshot choices for map version groups."""

from io import BytesIO
import json
from zipfile import ZipFile
import unittest

import test_workflow as fixtures
from whfm import sharing, versions
from whfm.library import Library, LibraryError


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class VersionCoverTest(unittest.TestCase):
    def setUp(self):
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(self.library.close)
        for name in ("Third", "Fourth"):
            (self.maps / f"{name}.mvar").write_bytes(fixtures.sample(name))
        self.library.scan()
        self.a, self.b, self.c, self.d = self.library.archive_sources(list(self.library.sources))["entry_ids"]
        self.group = self.library.change_versions("assign", name="One", entry_ids=[self.a, self.b])["version_groups"][0]["id"]
        self.library.change_versions("assign", name="Two", entry_ids=[self.c, self.d])
        self.first = self.add(self.a)
        self.second = self.add(self.a)
        self.other = self.add(self.c)

    def add(self, entry_id):
        state = self.library.add_screenshot(entry_id, "test.png", fixtures.PNG)
        return next(e for e in state["entries"] if e["id"] == entry_id)["screenshots"][-1]["id"]

    def current(self):
        return next(g for g in self.library.state()["version_groups"] if g["id"] == self.group)

    def choose(self, pair, changes=None, **values):
        self.library.change_versions("update", group_id=self.group, cover_id=pair, changes=changes or {}, **values)
        return self.current()

    def test_second_screenshot_is_local_persistent_and_protected_by_revisions(self):
        original = self.current()
        self.assertIsNone(original["cover_id"])
        chosen = self.choose([None, self.second])
        self.assertEqual(chosen["cover_id"], self.second)
        self.assertNotEqual(chosen["revision"], original["revision"])
        old = {m["entry_id"]: m["revision"] for m in original["members"]}
        new = {m["entry_id"]: m["revision"] for m in chosen["members"]}
        self.assertNotEqual(old[self.a], new[self.a])
        self.assertEqual(old[self.b], new[self.b])
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            self.library.check_same("version_groups", {self.group: original["revision"]}, "version_changed")
        with self.library.db() as db:
            self.assertIn(chosen, versions.groups(db, lambda path: (self.library.archive / path).is_file()))
            self.assertIn(original, versions.groups(db, lambda path: False))
        reopened = Library(self.root / "state")
        self.addCleanup(reopened.close)
        self.assertIn(chosen, reopened.state()["version_groups"])
        entry = next(e for e in reopened.state()["entries"] if e["id"] == self.a)
        self.assertEqual([s["id"] for s in entry["screenshots"]], [self.first, self.second])
        package = sharing.prepare(reopened, selection=[self.a, self.b])
        try:
            package.file.seek(0)
            with ZipFile(BytesIO(package.file.read())) as archive:
                group, = json.loads(archive.read("manifest.json"))["groups"]
                self.assertEqual(set(group), {"name", "entries"})
        finally:
            package.close()
        self.assertEqual(self.choose([self.second, None]), original)

    def test_foreign_missing_and_stale_covers_roll_back_the_whole_draft(self):
        chosen = self.choose([None, self.first])
        for pair in ([None, self.second], [self.first, self.other], [self.first, "gone"]):
            with self.assertRaisesRegex(LibraryError, "version_changed"):
                self.choose(pair, previous_name="One", name="New", order=[None, [self.a, self.b]])
            self.assertEqual(self.current(), chosen)
        for bad in (None, {}, [self.first], [self.first, 1], [False, None]):
            with self.assertRaisesRegex(LibraryError, "invalid_request"):
                self.choose(bad)
        with self.assertRaisesRegex(LibraryError, "version_parent"):
            self.choose([self.first, self.second], {self.a: {"parent_id": [None, self.a]}}, previous_name="One", name="New")
        self.assertEqual(self.current(), chosen)
        updated = self.choose([self.first, self.second], {self.a: {"designation": ["", "v1"]}},
                              previous_name="One", name="New", order=[None, [self.a, self.b]])
        self.assertEqual((updated["name"], updated["cover_id"]), ("New", self.second))
        self.assertEqual(next(m for m in updated["members"] if m["entry_id"] == self.a)["designation"], "v1")

    def test_lost_thumbnail_and_deleted_screenshot_restore_automatic(self):
        self.choose([None, self.second])
        self.library.screenshot_path(self.second, "480").unlink()
        self.assertIsNone(self.current()["cover_id"])
        with self.assertRaisesRegex(LibraryError, "version_changed"):
            self.choose([None, self.second])
        self.choose([None, self.first])
        self.library.remove_screenshot(self.a, self.first)
        self.assertIsNone(self.current()["cover_id"])
        self.assert_clean()

    def test_cover_does_not_follow_a_move_or_reappear_on_rejoining(self):
        self.choose([None, self.first])
        other = next(g["id"] for g in self.library.state()["version_groups"] if g["id"] != self.group)
        self.library.change_versions("assign", group_id=other, entry_ids=[self.a], previous={self.a: self.group})
        self.assertTrue(all(g["cover_id"] is None for g in self.library.state()["version_groups"]))
        self.library.change_versions("assign", group_id=self.group, entry_ids=[self.a], previous={self.a: other})
        self.assertIsNone(self.current()["cover_id"])
        self.choose([None, self.first])
        self.library.change_versions("remove", group_id=self.group, entry_id=self.a)
        self.assertIsNone(self.current()["cover_id"])
        self.assert_clean()

    def test_deleting_the_selected_entry_keeps_the_other_member(self):
        self.choose([None, self.first])
        self.library.delete_entries([self.a])
        group = self.current()
        self.assertIsNone(group["cover_id"])
        self.assertEqual([member["entry_id"] for member in group["members"]], [self.b])
        self.assert_clean()

    def test_older_database_and_dissolve_keep_group_schema_and_screenshot(self):
        with self.library.db() as db:
            db.execute("DROP TABLE version_covers")
        self.library.open_archive()
        self.assertIsNone(self.current()["cover_id"])
        self.choose([None, self.first])
        self.library.change_versions("dissolve", group_id=self.group)
        self.assertTrue(self.library.screenshot_path(self.first).is_file())
        self.assert_clean()

    def assert_clean(self):
        with self.library.db() as db:
            self.assertEqual(db.execute("SELECT * FROM version_covers").fetchall(), [])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual([row["name"] for row in db.execute("PRAGMA table_info(version_groups)")], ["id", "game", "name"])
