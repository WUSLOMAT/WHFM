"""An explicit MCC archive request can add a genuine trailer-free original."""

import hashlib
import os
from contextlib import closing
from pathlib import Path
import tempfile
from threading import Event
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import test_workflow as fixtures
from whfm import library, sharing
from whfm.library import Library, LibraryError

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class ArchiveUpgradeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-upgrade-")))
        self.mcc = self.root / "MCC"
        self.profile = self.mcc / "LocalFiles" / "test-profile"
        (self.profile / "Halo3" / "Map").mkdir(parents=True)
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        self.library.save_settings({"mcc_root": str(self.mcc), "reclaimer_root": str(self.root / "Reclaimer"),
                                    "profile": "test-profile", "never_lookup": True})

    def put(self, name, data, game="Halo3"):
        folder = self.mcc / "Temporary" / "UserContent" / game / ("Map" if name.endswith(".mvar") else "GameType")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_bytes(data)
        return path

    def sources(self, state=None):
        return {s["filename"]: s for s in (state or self.library.scan())["sources"]}

    def archive(self, *names):
        sources = self.sources()
        keys = [sources[name]["id"] for name in names]
        result = self.library.archive_sources(keys)
        self.assertEqual(result["archived_sources"], keys)
        return result

    def test_explicit_plain_archive_keeps_download_and_installs_plain_only(self):
        data = fixtures.sample("Castle")
        download = fixtures.download(data, 7) + bytes(8)
        path = self.put("download.mvar", download)
        saved, = self.archive(path.name)["state"]["entries"]
        clean = self.put("plain.mvar", data)
        state = self.library.scan()
        self.assertTrue(self.sources(state)[clean.name]["archive_upgrade"])
        self.assertFalse(self.sources(state)[path.name]["archive_upgrade"])
        self.assertEqual(len(state["entries"][0]["originals"]), 1)
        with patch.object(library, "digest_file", side_effect=AssertionError("unexpected hash")), \
                patch.object(Path, "read_bytes", side_effect=AssertionError("unexpected read")):
            self.assertTrue(self.sources(self.library.state())[clean.name]["archive_upgrade"])
        result = self.archive(clean.name)
        self.assertEqual(result["entry_ids"], [saved["id"]])
        self.assertFalse(self.sources(result["state"])[clean.name]["archive_upgrade"])
        current, = result["state"]["entries"]
        self.assertEqual(current["metadata"]["size"], len(data))
        self.assertFalse(current["metadata"]["unknown_trailer"])
        self.put("other.mvar", fixtures.download(data, 8))
        state = self.archive("other.mvar", clean.name)["state"]
        entry, = state["entries"]
        self.assertCountEqual([Path(o["path"]).read_bytes() for o in entry["originals"]], [data, download])
        self.assertEqual([clean.read_bytes(), path.read_bytes()], [data, download])
        self.library.install(entry["id"], "test-profile")
        self.assertEqual([p.read_bytes() for p in (self.profile / "Halo3" / "Map").glob("*.mvar")], [data])

    def test_initial_mixed_request_keeps_order_and_prefers_the_plain_original(self):
        first, second = fixtures.sample("Map"), fixtures.sample_gametype("Slayer")
        for name, data in (("download.mvar", fixtures.download(first, 9)), ("padded.bin", second + bytes(24)),
                           ("clean.bin", second), ("clean.mvar", first)):
            self.put(name, data)
        result = self.archive("download.mvar", "padded.bin", "clean.bin", "clean.mvar")
        a, b, c, d = result["entry_ids"]
        self.assertEqual((a, b), (d, c))
        self.assertNotEqual(a, b)
        entries = {e["id"]: e for e in result["state"]["entries"]}
        for key, data in ((a, first), (b, second)):
            original, = entries[key]["originals"]
            self.assertEqual(Path(original["path"]).read_bytes(), data)
        self.assertFalse(any(s["archive_upgrade"] for s in result["state"]["sources"]))

    def test_padding_upgrade_for_other_games_and_legacy_pairs(self):
        for game, data, suffix in (("Halo3", fixtures.sample_gametype(), "bin"),
                                   ("Halo2", fixtures.sample_halo2(), "bin"),
                                   ("HaloReach", fixtures.sample_game("HaloReach"), "mvar")):
            with self.subTest(game=game):
                padded = self.put(f"{game}-long.{suffix}", data + bytes(64), game)
                entry_id, = self.archive(padded.name)["entry_ids"]
                clean = self.put(f"{game}-plain.{suffix}", data, game)
                self.assertTrue(self.sources()[clean.name]["archive_upgrade"])
                result = self.archive(clean.name)
                self.assertFalse(self.sources(result["state"])[clean.name]["archive_upgrade"])
                with self.library.db() as db:
                    chosen = self.library.original_for(db, entry_id, "mcc")
                    self.assertEqual(chosen["raw_digest"], hashlib.sha256(data).hexdigest())
                self.assertEqual(padded.read_bytes(), data + bytes(64))
                entry = next(e for e in result["state"]["entries"] if e["id"] == entry_id)
                self.assertEqual(len(entry["originals"]), 1)
                self.assertEqual(entry["metadata"]["size"], len(data))
                self.assertEqual([p.read_bytes() for p in (self.library.archive / "files" / entry_id).iterdir()], [data])
                self.assertFalse(result["kept"])

    def test_padding_cleanup_does_not_remove_a_substituted_file(self):
        from whfm import importing
        data = fixtures.sample("Padding")
        padded = self.put("earlier.mvar", data + bytes(12))
        old, = self.archive(padded.name)["state"]["entries"][0]["originals"]
        previous = Path(old["path"])
        plain = self.put("original.mvar", data)
        remove = importing.remove_checked

        def replaced(source, *args, **kwargs):
            if source == previous:
                source.write_bytes(b"replacement")
            return remove(source, *args, **kwargs)

        with patch.object(importing, "remove_checked", replaced):
            result = self.archive(plain.name)
        self.assertIn(str(previous), result["kept"])
        self.assertEqual(previous.read_bytes(), b"replacement")
        new, = result["state"]["entries"][0]["originals"]
        self.assertTrue(new["present"])
        self.assertEqual(Path(new["path"]).read_bytes(), data)
        self.assertEqual(padded.read_bytes(), data + bytes(12))

    def test_only_the_plain_archive_copy_allows_padding_cleanup(self):
        data = fixtures.sample("Padding")
        padded = self.put("earlier.mvar", data + bytes(12))
        old, = self.archive(padded.name)["state"]["entries"][0]["originals"]
        plain = self.put("original.mvar", data)
        with patch("whfm.doubles.retire_padding", side_effect=OSError("cleanup refused")):
            another = self.put("second.mvar", fixtures.sample("Another"))
            result = self.archive(plain.name, another.name)
        self.assertEqual(len(result["entry_ids"]), 2)
        self.assertIn(str(Path(old["path"]).parent), result["kept"])
        self.assertTrue(self.sources()[plain.name]["archive_cleanup"])
        self.assertEqual(Path(old["path"]).read_bytes(), data + bytes(12))
        self.assertEqual(sum(len(e["originals"]) for e in self.library.scan()["entries"]), 3)
        self.assertEqual((plain.read_bytes(), padded.read_bytes()), (data, data + bytes(12)))
        retried = self.archive(plain.name)
        self.assertFalse(self.sources(retried["state"])[plain.name]["archive_cleanup"])
        self.assertEqual(sum(len(e["originals"]) for e in retried["state"]["entries"]), 2)
        self.assertFalse(Path(old["path"]).exists())

    def test_exact_plain_copy_is_required_before_cleanup_in_mcc(self):
        data = fixtures.sample("Keep")
        first = self.put("download.mvar", fixtures.download(data, 7))
        self.archive(first.name)
        clean = self.put("plain.mvar", data)
        sources = self.sources()
        stored, needed = (sources[p.name]["id"] for p in (first, clean))
        for order in ([stored, needed], [needed, stored]):
            self.assertEqual(self.library.unarchived(order)["unarchived"], [needed])
        with self.assertRaisesRegex(LibraryError, "confirm_changed"):
            self.library.check_confirmed([needed], [])
        with patch.object(library, "move_to_trash") as trash:
            result = self.library.delete_archived_files([needed])
            self.assertEqual((result["moved"], result["stayed"]), ([], 1))
            trash.assert_not_called()
        saved = self.archive(clean.name)["state"]["entries"][0]
        self.assertFalse(self.library.unarchived([needed])["unarchived"])
        copy = next(Path(o["path"]) for o in saved["originals"] if o["raw_digest"] == hashlib.sha256(data).hexdigest())
        with patch.object(library, "check_trash", side_effect=lambda paths: copy.unlink()), patch.object(library, "move_to_trash") as trash:
            self.assertEqual(self.library.delete_archived_files([needed])["stayed"], 1)
            trash.assert_not_called()
        self.assertEqual(clean.read_bytes(), data)

    def test_a_list_switch_cannot_remove_the_unarchived_plain_copy(self):
        data = fixtures.sample("Keep")
        self.put("download.mvar", fixtures.download(data, 7))
        self.put("other.mvar", fixtures.sample("New"))
        first, second = self.archive("download.mvar", "other.mvar")["entry_ids"]
        clean = self.profile / "Halo3/Map/clean.mvar"
        clean.write_bytes(data)
        self.library.label_entries([first], name="Old", as_list=True)
        state = self.library.label_entries([second], name="New", as_list=True)
        labels = {l["name"]: l["id"] for l in state["labels"]}
        args = labels["New"], "test-profile", labels["Old"]
        plan = self.library.plan_list(*args)
        self.assertTrue(plan["blocked"])
        self.assertIn("not_held", [p["reason"] for p in plan["problems"]])
        self.assertFalse(self.library.apply_list(*args, plan["token"])["done"])
        self.assertEqual(clean.read_bytes(), data)
        self.archive("clean.mvar")
        self.assertFalse(self.library.plan_list(*args)["blocked"])

    def test_install_batch_keeps_its_planned_path_until_the_worker_finishes(self):
        data = fixtures.sample("Second")
        first = self.put("first.mvar", fixtures.sample("First"))
        old = self.put("old.mvar", data + bytes(10))
        ids = self.archive(first.name, old.name)["entry_ids"]
        clean = self.put("plain.mvar", data)
        other = self.put("other.mvar", fixtures.sample("Other"))
        sources = self.sources()
        ready, resume = Event(), Event()
        begin = self.library.transfer.begin

        def wait(name):
            if name == "First":
                ready.set()
                self.assertTrue(resume.wait(10))
            begin(name)

        with patch.object(self.library.transfer, "begin", wait):
            self.library.install_batch(ids, "test-profile")
            try:
                self.assertTrue(ready.wait(5))
                with self.assertRaisesRegex(LibraryError, "transfer_running"):
                    self.library.archive_sources([sources[p.name]["id"] for p in (other, clean)])
                self.assertEqual(len(self.library.state()["entries"]), 2)
            finally:
                resume.set()
                self.library.transfer.thread.join(10)
        self.assertEqual([r["status"] for r in self.library.transfer.snapshot()["results"]], ["installed", "installed"])
        self.assertEqual(self.archive(clean.name)["entry_ids"], [ids[1]])

    def test_failed_unlink_is_retryable_after_restart_and_only_known_copies_go(self):
        data = fixtures.sample("Retry")
        old = self.put("old.mvar", data + bytes(25))
        path = Path(self.archive(old.name)["state"]["entries"][0]["originals"][0]["path"])
        plain = self.put("plain.mvar", data)
        with patch("whfm.importing.remove_checked", return_value=False):
            result = self.archive(plain.name)
        self.assertIn(str(path), result["kept"])
        extra = data + bytes(51)
        unknown = path.with_name(hashlib.sha256(extra).hexdigest() + ".mvar")
        unknown.write_bytes(extra)
        self.library.close()
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        self.assertTrue(self.sources()[plain.name]["archive_cleanup"])
        self.assertTrue(path.exists())
        result = self.archive(plain.name)
        self.assertFalse(path.exists())
        self.assertEqual(unknown.read_bytes(), extra)
        self.assertFalse(self.sources(result["state"])[plain.name]["archive_cleanup"])

    def test_export_rechecks_a_retired_snapshot_and_prefers_the_plain_original(self):
        data = fixtures.sample("Export")
        padded = self.put("old.mvar", data + bytes(26))
        key, = self.archive(padded.name)["entry_ids"]
        plain = self.put("plain.mvar", data)
        original = sharing.original
        called = []

        def change(*args):
            if not called:
                called.append(True)
                self.archive(plain.name)
            return original(*args)

        with patch.object(sharing, "original", change), closing(sharing.prepare(self.library, selection=[key])) as pack:
            self.assertFalse(pack.preview["skipped"])
            with ZipFile(pack.file) as z:
                self.assertEqual(z.read("files/1.mvar"), data)

    def test_selected_missing_and_damaged_padded_copies_are_repaired_before_upgrade(self):
        for i in range(2):
            data = fixtures.sample(f"Before {i}")
            old = self.put(f"earlier-{i}.mvar", data + bytes(8))
            entry, = self.archive(old.name)["entry_ids"]
            original = next(e for e in self.library.state()["entries"] if e["id"] == entry)["originals"][0]
            path = Path(original["path"])
            if i:
                path.write_bytes(b"damaged")
            else:
                path.unlink()
            clean = self.put(f"plain-{i}.mvar", data)
            result = self.archive(clean.name, old.name)
            self.assertEqual(result["entry_ids"], [entry, entry])
            if i:
                self.assertIn(b"damaged", [Path(p).read_bytes() for p in result["repair_backups"]])
            saved, = next(e for e in result["state"]["entries"] if e["id"] == entry)["originals"]
            self.assertEqual(Path(saved["path"]).read_bytes(), data)
            self.assertFalse(path.exists())

    def test_retry_uses_the_archive_even_after_removing_the_source(self):
        data = fixtures.sample("Retry without MCC")
        old = self.put("earlier.mvar", data + bytes(6))
        path = Path(self.archive(old.name)["state"]["entries"][0]["originals"][0]["path"])
        clean = self.put("clean.mvar", data)
        with patch("whfm.importing.remove_checked", return_value=False):
            self.archive(clean.name)
        old.unlink()
        clean.unlink()
        entry, = self.library.scan()["entries"]
        with self.assertRaisesRegex(LibraryError, "archive_missing"):
            self.library.retry_padding(entry["id"], "0" * 64)
        self.assertTrue(path.exists())
        result = self.library.retry_padding(entry["id"], entry["archive_cleanup"])
        self.assertFalse(result["kept"])
        self.assertFalse(path.exists())
        self.assertNotIn("archive_cleanup", result["state"]["entries"][0])
        repeated = self.library.retry_padding(entry["id"], entry["archive_cleanup"])
        self.assertEqual(repeated["kept"], [])
        self.assertEqual(Path(repeated["state"]["entries"][0]["originals"][0]["path"]).read_bytes(), data)

    def blocked_shared(self):
        data = fixtures.sample_gametype("Shared") + bytes(8)
        first = self.put("h3.bin", data)
        second = self.put("odst.bin", data, "Halo3ODST")
        h3, odst = self.archive(first.name, second.name)["entry_ids"]
        paths = {e["id"]: Path(e["originals"][0]["path"]) for e in self.library.state()["entries"]}
        clean = self.put("clean.bin", data[:-8])
        with patch("whfm.importing.remove_checked", return_value=False):
            entry = next(e for e in self.archive(clean.name)["state"]["entries"] if e["id"] == h3)
        self.assertIn("archive_cleanup", entry)
        Path(entry["originals"][0]["path"]).unlink()
        paths[odst].unlink()
        self.library.close()
        self.library = Library(self.root / "state")
        self.addCleanup(self.library.close)
        return h3, odst, paths, data

    @unittest.skipUnless(os.name == "nt", "Windows resolves a different extension case")
    def test_pending_uppercase_bin_repairs_the_other_game_on_delete(self):
        h3, odst, paths, data = self.blocked_shared()
        paths[h3].rename(paths[h3].with_suffix(".BIN"))
        entry = next(e for e in self.library.scan()["entries"] if e["id"] == h3)
        post = fixtures.WorkflowTest.served(self)
        status, result = post("entry/delete", {"archive":str(self.library.archive), "entry_ids":[h3],
                                               "revisions":{h3:entry["revision"]}})
        self.assertEqual(status, 200, result.get("error"))
        self.assertEqual(paths[odst].read_bytes(), data)
        self.assertTrue(result["state"]["entries"][0]["originals"][0]["present"])
        self.assertFalse(paths[h3].exists())

    def test_pending_copy_restored_after_question_needs_a_new_confirmation(self):
        h3, _, paths, data = self.blocked_shared()
        paths[h3].unlink()
        entry = next(e for e in self.library.scan()["entries"] if e["id"] == h3)
        post = fixtures.WorkflowTest.served(self)
        paths[h3].write_bytes(data)
        status, result = post("entry/delete", {"archive":str(self.library.archive), "entry_ids":[h3],
                                               "revisions":{h3:entry["revision"]}})
        self.assertNotEqual(status, 200)
        self.assertEqual(result["error"], "delete_changed")
        self.assertEqual(paths[h3].read_bytes(), data)
        self.assertEqual(len(self.library.state()["entries"]), 2)

    def test_export_retries_an_original_repaired_at_the_same_path(self):
        data = fixtures.sample("Repair")
        clean = self.put("plain.mvar", data)
        row, = self.archive(clean.name)["state"]["entries"]
        path = Path(row["originals"][0]["path"])
        path.unlink()
        self.library.scan()
        read = sharing.original
        calls = []

        def repair(*args):
            result = read(*args)
            calls.append(result[1])
            if len(calls) == 1:
                self.archive(clean.name)
            return result

        with patch.object(sharing, "original", repair), closing(sharing.prepare(self.library, selection=[row["id"]])) as pack:
            self.assertEqual(calls, ["missing", None])
            self.assertFalse(pack.preview["skipped"])
            with ZipFile(pack.file) as z:
                self.assertEqual(z.read("files/1.mvar"), data)

    def test_pending_candidate_is_still_checked_if_the_entry_is_deleted(self):
        data = fixtures.sample("Delete after retry")
        old = self.put("old.mvar", data + bytes(8))
        row, = self.archive(old.name)["state"]["entries"]
        earlier = Path(row["originals"][0]["path"])
        clean = self.put("plain.mvar", data)
        with patch("whfm.importing.remove_checked", return_value=False):
            self.archive(clean.name)
        self.assertTrue(earlier.exists())
        self.library.delete_entries([row["id"]])
        self.assertFalse(earlier.exists())
        self.assertEqual((clean.read_bytes(), old.read_bytes()), (data, data + bytes(8)))

    def test_archiving_reports_legacy_or_changed_files_and_preserves_them(self):
        data = fixtures.sample("Legacy")
        old = self.put("before.mvar", data + bytes(5))
        entry, = self.archive(old.name)["state"]["entries"]
        original = Path(entry["originals"][0]["path"])
        legacy = original.with_name("earlier.mvar")
        original.rename(legacy)
        with self.library.db() as db:
            db.execute("UPDATE originals SET relative_path=?", (legacy.relative_to(self.library.archive).as_posix(),))
        clean = self.put("clean.mvar", data)
        result = self.archive(clean.name)
        self.assertIn(str(legacy), result["kept"])
        self.assertEqual(legacy.read_bytes(), data + bytes(5))
        self.assertFalse(self.sources(result["state"])[clean.name]["archive_cleanup"])

    def test_unknown_trailers_and_reclaimer_sources_do_not_offer_an_upgrade(self):
        data = fixtures.sample("Castle")
        self.put("download.mvar", fixtures.download(data, 8))
        self.archive("download.mvar")
        self.put("unknown.mvar", data + b"other")
        self.put("zeros.mvar", data + bytes(32))
        other = self.root / "Reclaimer" / "Maps" / "another.mvar"
        other.parent.mkdir(parents=True)
        other.write_bytes(data)
        sources = self.sources()
        for name in ("unknown.mvar", "zeros.mvar", "another.mvar"):
            self.assertFalse(sources[name]["archive_upgrade"])
        state = self.archive("zeros.mvar", "another.mvar")["state"]
        self.assertEqual(len(state["entries"][0]["originals"]), 1)

    def test_changed_source_and_failed_publication_keep_previous_download(self):
        data = fixtures.sample("Castle")
        self.put("download.mvar", fixtures.download(data, 3))
        entry, = self.archive("download.mvar")["state"]["entries"]
        source = self.put("new.mvar", data)
        key = self.sources()[source.name]["id"]
        source.write_bytes(fixtures.sample("Changed"))
        with self.assertRaisesRegex(LibraryError, "source_changed"):
            self.library.archive_sources([key])
        source.write_bytes(data)
        key = self.sources()[source.name]["id"]
        with patch.object(self.library, "record_source", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.library.archive_sources([key])
        current, = self.library.scan()["entries"]
        self.assertEqual(current["originals"], entry["originals"])
        self.assertEqual(Path(current["originals"][0]["path"]).read_bytes(), fixtures.download(data, 3))
        self.assertTrue(self.sources(self.library.state())[source.name]["archive_upgrade"])
