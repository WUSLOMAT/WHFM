"""Sidebar display preference and edits from a second label dialog."""

import unittest
from unittest.mock import patch

import test_workflow as fixtures
from whfm.library import Library


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class SidebarLabelTest(unittest.TestCase):
    def setUp(self):
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(self.library.close)
        self.ask = fixtures.WorkflowTest.served(self)

    def post(self, route, **values):
        return self.ask(route, {"archive": str(self.library.archive), **values})

    def test_sidebar_choice_persists_without_rescanning_or_hiding_reclaimer_sources(self):
        folder = self.root / "Reclaimer" / "Maps"
        folder.mkdir(parents=True)
        (folder / "test.json").write_bytes(fixtures.reclaimer_map("Test"))
        state = self.library.save_settings({"reclaimer_root": str(folder.parent)})
        self.assertIs(state["settings"]["show_reclaimer"], True)
        self.assertTrue(any(row["source_kind"] == "reclaimer" for row in state["sources"]))
        with patch.object(self.library, "scan", side_effect=AssertionError("unexpected scan")):
            code, hidden = self.post("settings", show_reclaimer=False)
            self.assertEqual(code, 200)
            self.assertIs(hidden["settings"]["show_reclaimer"], False)
            for value in (1, "false", None):
                self.assertEqual(self.post("settings", show_reclaimer=value)[0], 400)
        for key in ("reclaimer", "sources"):
            self.assertEqual(hidden[key], state[key])
        reopened = Library(self.root / "state")
        self.addCleanup(reopened.close)
        self.assertIs(reopened.config["show_reclaimer"], False)
        self.assertEqual(reopened.config["reclaimer_root"], str(folder.parent))
        self.assertEqual(reopened.scan()["reclaimer"], state["reclaimer"])
        self.assertIs(self.post("settings", show_reclaimer=True)[1]["settings"]["show_reclaimer"], True)

    def test_label_revision_guards_both_fields_and_remains_optional(self):
        entry = fixtures.WorkflowTest.import_source(self)
        label, = self.library.label_entries([entry], name="Friday")["labels"]
        edit = {"label_id": label["id"], "revision": label["revision"]}
        code, changed = self.post("label/edit", **edit, as_list=True)
        self.assertEqual(code, 200)
        for fields in ({"as_list": False}, {"name": "Saturday", "previous": "Friday", "as_list": False}):
            self.assertEqual(self.post("label/edit", **edit, **fields)[1]["error"], "edit_changed")
        self.assertEqual(self.library.state()["labels"], changed["labels"])
        edit["revision"] = changed["labels"][0]["revision"]
        code, state = self.post("label/edit", **edit, previous="Friday", name="Saturday", as_list=False)
        self.assertEqual(code, 200)
        self.assertEqual((state["labels"][0]["name"], state["labels"][0]["as_list"]), ("Saturday", False))
        self.assertEqual(self.post("label/edit", label_id=label["id"], as_list=True)[0], 200)
