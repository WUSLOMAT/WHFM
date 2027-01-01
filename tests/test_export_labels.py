"""Data ZIPs and packs must stay readable by WHFM's map-only label readers."""

import json
from pathlib import Path
import tempfile
import unittest

import test_workflow as fixtures
from whfm import package, sharing
from whfm.library import Library


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


class ExportLabelsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="whfm-export-labels-")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        state, mcc, reclaimer = root / "state", root / "MCC", root / "Reclaimer"
        for folder in (state, mcc, reclaimer):
            folder.mkdir()
        (state / "settings.json").write_text(json.dumps({
            "archive_root": str(root / "library"), "mcc_root": str(mcc), "reclaimer_root": str(reclaimer),
            "never_lookup": True, "check_updates": False, "check_pack_updates": False,
        }), encoding="utf-8")
        folder = mcc / "LocalFiles/test/Halo3"
        (folder / "Map").mkdir(parents=True)
        (folder / "GameType").mkdir()
        (folder / "Map/fort.mvar").write_bytes(fixtures.sample("Fort"))
        for name in ("One", "Two"):
            (folder / "GameType" / (name + ".bin")).write_bytes(fixtures.sample_gametype(name))
        lib = self.lib = Library(state)
        self.addCleanup(lib.close)
        lib.archive_sources([row["id"] for row in lib.scan()["sources"]])
        self.keys = {entry["metadata"]["name"]: entry["id"] for entry in lib.state()["entries"]}
        # Set up mixed and game-type-only associations independently of the editing UI.
        lib.label_entries([self.keys["Fort"]], name="OG", as_list=True)
        with lib.db() as db:
            og = db.execute("SELECT id FROM labels WHERE name='OG'").fetchone()[0]
            db.execute("INSERT INTO labels VALUES ('extra', 'Bonus', '2026-01-01')")
            db.execute("INSERT INTO plain_labels VALUES ('extra')")
            db.executemany("INSERT INTO entry_labels VALUES (?, ?)", [
                (og, self.keys["One"]), (og, self.keys["Two"]), ("extra", self.keys["Two"])])

    def export(self, *names, **kwargs):
        kwargs.setdefault("options", {**sharing.OPTIONS, "large": False})  # the large pictures come in a newer format
        result = sharing.prepare(self.lib, selection=[self.keys[name] for name in names], **kwargs)
        try:
            result.file.seek(0)
            manifest, _, _, archive = package.unpack(result.file.read(), lambda *args: None)
            archive.close()
            self.assertNotIn("omitted_gametype_labels", manifest)
            return result.preview, manifest
        finally:
            result.close()

    def test_single_game_type_is_readable_and_does_not_export_its_label_names(self):
        preview, manifest = self.export("Two")
        self.assertEqual(preview["omitted_gametype_labels"], ["Bonus", "OG"])
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(manifest["labels"], [])
        self.assertEqual(preview["names"]["labels"], [])
        self.assertEqual(preview["items"][0]["labels"], [])
        self.assertEqual(manifest["entries"][0]["kind"], "gametype")

    def test_mixed_selection_and_pack_keep_only_map_members(self):
        before = self.lib.state()["labels"]
        for pack, number in ((None, 1), ({"name": "Selection"}, 4)):
            with self.subTest(format=number):
                preview, manifest = self.export("One", "Fort", "Two", pack=pack)
                self.assertEqual(manifest["format"], number)
                self.assertEqual(len(manifest["entries"]), 3)
                card, = [e for e in manifest["entries"] if e["kind"] == "map"]
                self.assertEqual(manifest["labels"], [{"name": "OG", "entries": [card["id"]]}])
                self.assertEqual(preview["omitted_gametype_labels"], ["Bonus", "OG"])
                self.assertEqual(preview["names"]["labels"], ["OG"])
                for item in preview["items"]:
                    self.assertEqual(item["labels"], ["OG"] if item["kind"] == "map" else [])
        self.assertEqual(self.lib.state()["labels"], before)

    def test_plain_map_label_and_unselected_game_types(self):
        self.lib.label_entries([self.keys["Fort"]], name="Keep")
        preview, manifest = self.export("Fort")
        self.assertNotIn("omitted_gametype_labels", preview)
        self.assertEqual(manifest["format"], 3)
        self.assertEqual(preview["items"][0]["plain_labels"], ["Keep"])
        preview, manifest = self.export("Fort", "One")
        self.assertEqual(preview["omitted_gametype_labels"], ["OG"])
        self.assertEqual(manifest["format"], 3)
        self.assertEqual([label["name"] for label in manifest["labels"] if not label.get("as_list", True)], ["Keep"])

    def test_disabled_labels_do_not_report_omissions(self):
        preview, manifest = self.export("Fort", "Two", options={**sharing.OPTIONS, "labels": False})
        self.assertNotIn("omitted_gametype_labels", preview)
        self.assertEqual(manifest["labels"], [])

    def test_film_and_second_pack_edition(self):
        movies = Path(self.lib.config["mcc_root"]) / "Temporary/UserContent/Halo3/Movie"
        movies.mkdir(parents=True)
        (movies / "sample.mov").write_bytes(fixtures.sample_film("Sample"))
        source, = [s for s in self.lib.scan()["sources"] if s["metadata"]["kind"] == "film"]
        self.lib.archive_sources([source["id"]])
        self.lib.transfer.thread.join(10)
        self.keys["Sample"], = self.lib.transfer.snapshot()["entry_ids"]
        preview, manifest = self.export("Fort", "One", "Sample")
        self.assertEqual(manifest["format"], 2)
        self.assertEqual(preview["omitted_gametype_labels"], ["OG"])
        self.assertEqual({e["kind"] for e in manifest["entries"]}, {"map", "gametype", "film"})

        first = sharing.prepare(self.lib, selection=[self.keys["Fort"]], pack={"name": "First"})
        try:
            first.project.commit(self.lib, str(self.lib.archive))
        finally:
            first.close()
        pack, = self.lib.state()["packs"]
        preview, manifest = self.export("Fort", "One", pack={"id": pack["id"], "name": "Second", "version": 1})
        self.assertEqual(manifest["format"], 5)
        self.assertEqual(manifest["pack"]["version"], 2)
        self.assertEqual(preview["omitted_gametype_labels"], ["OG"])
        card, = [entry for entry in manifest["entries"] if entry["kind"] == "map"]
        self.assertEqual(manifest["labels"], [{"name": "OG", "entries": [card["id"]]}])

    def test_skipped_game_type_does_not_add_an_omission(self):
        row, = [e for e in self.lib.state()["entries"] if e["id"] == self.keys["Two"]]
        Path(row["originals"][0]["path"]).unlink()
        preview, manifest = self.export("Fort", "Two")
        self.assertEqual(preview["skipped"][0]["kind"], "gametype")
        self.assertNotIn("omitted_gametype_labels", preview)
        self.assertEqual(len(manifest["entries"]), 1)
