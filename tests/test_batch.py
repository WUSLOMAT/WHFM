"""Batch installation contracts, using only the synthetic MCC tree and blocked network from test_workflow."""
import json
from pathlib import Path
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import test_workflow as fixtures
from whfm.library import LibraryError
from whfm.transfer import copy_file, publish_new
from whfm.server import Server

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class BatchTest(unittest.TestCase):
    setUp = fixtures.WorkflowTest.setUp

    def archived(self, kind, name):
        subfolder, suffix, data = {
            "map": ("Map", ".mvar", fixtures.sample(name)),
            "gametype": ("GameType", ".bin", fixtures.sample_gametype(name)),
            "film": ("Movie", ".mov", fixtures.sample_film(title=name)),
        }[kind]
        path = self.mcc / "Temporary/UserContent/Halo3" / subfolder / (name + suffix)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        self.library.scan()
        source = next(source for source in self.library.sources.values() if source["path"] == str(path))
        result = self.library.archive_sources([source["id"]])
        if kind == "film":
            self.library.transfer.thread.join(5)
            entry_id = self.library.transfer.snapshot()["entry_ids"][0]
        else:
            entry_id = result["entry_ids"][0]
        path.unlink()
        return entry_id, data

    def run_batch(self, ids, target="test-profile", over_limit=()):
        self.library.install_batch(ids, target, list(over_limit))
        self.library.transfer.thread.join(5)
        status = self.library.transfer.snapshot()
        self.assertFalse(status["running"])
        self.assertFalse(status["error"])
        for result in status["results"]:
            self.assertEqual(result["destination"], "mcc")
        return {item["entry_id"]: item for item in status["results"]}

    def test_patch_changed_batch_source_invalidates_a_same_timestamp_archive_hash(self):
        import os
        lib = self.library
        key, data = self.archived("map", "Changed")
        original = next(e for e in lib.scan()["entries"] if e["id"] == key)["originals"][0]
        path = Path(original["path"])
        stamp = path.stat().st_mtime_ns
        path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
        os.utime(path, ns=(stamp, stamp))
        with mock.patch("whfm.library.copy_file", side_effect=AssertionError("nothing to copy")):
            self.assertEqual(self.run_batch([key])[key]["reason"], "archive_changed")
        self.assertFalse(next(e for e in lib.state()["entries"] if e["id"] == key)["originals"][0]["present"])

    def test_changed_batch_source_only_allows_cleanup_of_an_independent_duplicate(self):
        key, expected = self.archived("map", "Changed")
        entry = next(e for e in self.library.state()["entries"] if e["id"] == key)
        path = Path(entry["originals"][0]["path"])
        different = fixtures.sample("Other")

        def intervene(source, part, *args):
            source.write_bytes(different)  # after the check that comes before the copy
            copied = copy_file(source, part, *args)
            if change == "missing":
                source.unlink()
            elif change == "restored":
                source.write_bytes(expected)
            elif change == "part":
                part.write_bytes(expected)
            return copied

        for change in ("same", "missing", "restored", "part"):
            with self.subTest(change=change):
                path.write_bytes(expected)
                with mock.patch("whfm.library.copy_file", intervene):
                    result = self.run_batch([key])[key]
                self.assertEqual((result["status"], result["reason"]), ("rejected", "archive_changed"))
                self.assertEqual(set(self.maps.glob("*.mvar")), {self.unrelated})
                parts = list(self.maps.glob("*.whfm-part"))
                if change == "same":
                    self.assertFalse(parts)
                    self.assertEqual(path.read_bytes(), different)
                    continue
                part, = parts
                self.assertEqual(result["values"]["unchecked"], [str(part)])
                self.assertEqual(part.read_bytes(), expected if change == "part" else different)
                if change == "missing":
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_bytes(), expected if change == "restored" else different)
                part.unlink()

    def test_patch_start_never_needs_a_catalog_read_after_launch(self):
        import sqlite3
        lib = self.library
        key, _ = self.archived("map", "Accepted")
        state = lib.state
        caller = threading.current_thread()

        def guarded():
            if threading.current_thread() == caller and lib.transfer.snapshot()["action"] == "install_batch":
                raise sqlite3.OperationalError("exclusive")
            return state()

        try:
            with mock.patch.object(lib, "state", guarded):
                response = lib.install_batch([key], "test-profile")
        finally:
            if lib.transfer.thread:
                lib.transfer.thread.join(10)
        self.assertTrue(response["transfer"]["id"])
        self.assertEqual(response["transfer"]["id"], lib.transfer.snapshot()["id"])
        self.assertEqual(lib.transfer.snapshot()["results"][0]["status"], "installed")

    def test_patch_completed_batch_can_still_be_polled_after_the_next_one(self):
        lib = self.library
        key, _ = self.archived("map", "Fast")
        server = Server(("127.0.0.1", 0), lib)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.run_batch([key])
        first = lib.transfer.snapshot()
        self.run_batch([key])
        second = lib.transfer.snapshot()
        self.assertNotEqual(first["id"], second["id"])
        for job, result in ((first, "installed"), (second, "present")):
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/transfer/status?id={job['id']}") as response:
                actual = json.load(response)
            self.assertEqual(actual["id"], job["id"])
            self.assertEqual(actual["results"][0]["status"], result)

    def test_patch_rollback_failure_reports_the_copy_left_in_the_folder(self):
        from contextlib import contextmanager
        import sqlite3
        from whfm.library import connect
        key, data = self.archived("map", "Kept")
        published = []

        def observe(path, target, opened, expected, **options):
            result = publish_new(path, target, opened, expected, **options)
            if target.parent == self.maps:
                published.append(target)
            return result

        @contextmanager
        def failing(root):
            with connect(root) as db:
                yield db
                if published and db.in_transaction:
                    raise sqlite3.OperationalError("busy")

        with mock.patch("whfm.library.connect", failing), mock.patch("whfm.library.publish_new", observe), \
                mock.patch("whfm.library.take_back", return_value=False):
            result = self.run_batch([key])[key]
        path, = published
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual((result["status"], result["reason"], result["values"].get("path")),
                         ("unconfirmed", "batch_rollback", str(path)))
        self.assertEqual(self.library.transfer.snapshot()["entry_ids"], [])

    def test_patch_batch_counts_survive_a_late_catalog_write_failure(self):
        import sqlite3
        lib = self.library
        key, _ = self.archived("map", "Count me")
        record = lib.record_source

        def busy(db, entry_id, source):
            if source["profile"] == "test-profile" and entry_id == key:
                raise sqlite3.OperationalError("locked")
            record(db, entry_id, source)

        with mock.patch.object(lib, "record_source", busy):
            result = self.run_batch([key])[key]
        self.assertEqual(result["status"], "installed")
        state = lib.state()
        self.assertEqual(state["warnings"][0]["path"], str(lib.archive / "catalog.sqlite3"))
        self.assertTrue(any(s["profile"] == "test-profile" and s["metadata"]["name"] == "Count me" for s in state["sources"]))
        self.assertEqual(state["folder_counts"]["test-profile"]["map"], 2)
        self.assertEqual(state["game_counts"]["test-profile"]["Halo3"]["map"], 2)
        self.assertEqual(state["installed_counts"]["map"], 2)

    def test_patch_partial_batch_counts_only_pending_copies_and_current_base_maps(self):
        ids = [self.archived("map", f"Another {index}")[0] for index in range(2)]
        for index in range(47):
            (self.maps / f"map-{index}.mvar").write_bytes(fixtures.sample(f"Already {index}"))

        def arrive(part, target, opened, expected, **options):
            result = publish_new(part, target, opened, expected, **options)
            (self.maps / "base.mvar").write_bytes(fixtures.sample_base_map())
            return result

        with mock.patch("whfm.library.publish_new", arrive):
            results = self.run_batch(ids)
        self.assertEqual(results[ids[0]]["status"], "installed")
        self.assertEqual(results[ids[1]]["reason"], "target_full")
        values = results[ids[1]]["values"]
        self.assertEqual((values["needed"], values["count"], values["empty"]), (1, 50, 1))

    def test_service_rejected_batch_refreshes_the_changed_destination(self):
        key, _ = self.archived("film", "Another")
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for n in range(11):
            (movies / f"existing{n}.mov").write_bytes(fixtures.sample_film(f"Film{n}"))

        def fill(*args):
            result = copy_file(*args)
            (movies / "last.mov").write_bytes(fixtures.sample_film("Last"))
            return result

        with mock.patch("whfm.library.copy_file", fill):
            self.assertEqual(self.run_batch([key])[key]["reason"], "target_full")
        self.assertEqual(self.library.state()["installed_counts"]["film"], 12)

    def test_service_late_refresh_error_preserves_the_installation_result(self):
        import sqlite3
        key, _ = self.archived("map", "Another")
        with mock.patch.object(self.library, "scan", side_effect=sqlite3.OperationalError("locked")):
            result = self.run_batch([key])
        self.assertEqual(result[key]["status"], "installed")

    def test_recovery_batch_completion_includes_new_files_in_the_state(self):
        first, _ = self.archived("map", "New map")
        before = self.library.scan()["folder_counts"]["test-profile"]["map"]
        self.assertEqual(self.run_batch([first])[first]["status"], "installed")
        state = self.library.state()
        self.assertEqual(state["folder_counts"]["test-profile"]["map"], before + 1)
        self.assertEqual(state["game_counts"]["test-profile"]["Halo3"]["map"], before + 1)
        self.assertTrue(any(s["metadata"]["name"] == "New map" and s["profile"] == "test-profile"
                            for s in state["sources"]))

    def test_mixed_batch_copies_exact_bytes_and_reports_already_present_once(self):
        first, first_data = self.archived("map", "New map")
        game, game_data = self.archived("gametype", "New game")
        film, film_data = self.archived("film", "New film")
        self.library.install(first, "test-profile")
        result = self.run_batch([first, game, film, first])
        self.assertEqual({key: item["status"] for key, item in result.items()},
                         {first: "present", game: "installed", film: "installed"})
        self.assertIn(first_data, [path.read_bytes() for path in self.maps.glob("*.mvar")])
        self.assertEqual([path.read_bytes() for path in (self.maps.parent / "GameType").glob("*.bin")], [game_data])
        self.assertEqual((self.mcc / "Temporary/UserContent/Halo3/Movie/New film.mov").read_bytes(), film_data)
        self.assertFalse((self.maps.parent / "Movie").exists())

    def test_whole_full_group_is_refused_but_other_kinds_continue(self):
        first, _ = self.archived("map", "First")
        second, _ = self.archived("map", "Second")
        game, _ = self.archived("gametype", "Game")
        # 49 map files including the unrelated fixture; two requested additions cannot fit as a group.
        for index in range(48):
            (self.maps / f"existing-{index}.mvar").write_bytes(fixtures.sample(f"Existing {index}"))
        preview = self.library.preview_install_batch([first, second, game], "test-profile")
        self.assertEqual([(group["kind"], group["count"], group["needed"], group["limit"]) for group in preview["full"]],
                         [("map", 49, 2, 50)])
        result = self.run_batch([first, second, game])
        self.assertEqual([(result[entry]["status"], result[entry]["reason"]) for entry in (first, second)],
                         [("rejected", "target_full"), ("rejected", "target_full")])
        self.assertEqual(result[game]["status"], "installed")
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 49)
        # A request alone cannot override the setting; enabling the setting alone also cannot override confirmation.
        self.assertEqual(self.run_batch([first, second], over_limit=preview["full"])[first]["status"], "rejected")
        self.library.save_settings({"allow_over_limit": True})
        self.assertEqual(self.run_batch([first, second])[first]["status"], "rejected")
        self.assertTrue(all(item["status"] == "installed" for item in self.run_batch([first, second], over_limit=preview["full"]).values()))
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 51)

    def test_film_limit_and_bad_original_are_reported_without_stopping_other_entries(self):
        film1, _ = self.archived("film", "Film one")
        film2, _ = self.archived("film", "Film two")
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for index in range(11):
            (movies / f"existing-{index}.mov").write_bytes(fixtures.sample_film(title=f"Existing {index}"))
        bad, _ = self.archived("map", "Bad original")
        good, good_data = self.archived("gametype", "Good game")
        entry = next(entry for entry in self.library.state()["entries"] if entry["id"] == bad)
        Path(entry["originals"][0]["path"]).write_bytes(b"damaged")
        result = self.run_batch([film1, film2, bad, good])
        self.assertEqual([result[entry]["reason"] for entry in (film1, film2)], ["target_full", "target_full"])
        self.assertEqual(result[bad]["reason"], "archive_changed")
        self.assertEqual(result[good]["status"], "installed")
        self.assertEqual(len(list(movies.glob("*.mov"))), 11)
        self.assertEqual([path.read_bytes() for path in (self.maps.parent / "GameType").glob("*.bin")], [good_data])
        self.assertEqual(list(self.mcc.rglob("*.whfm-part")), [])

    def test_retained_film_does_not_count_towards_space_for_the_next_request(self):
        from contextlib import contextmanager
        from whfm.library import connect
        first, data = self.archived("film", "First")
        second, _ = self.archived("film", "Second")
        movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for i in range(10):
            (movies / f"prior-{i}.mov").write_bytes(fixtures.sample_film(title=f"Prior {i}"))
        original = Path(next(e for e in self.library.state()["entries"] if e["id"] == first)["originals"][0]["path"])

        @contextmanager
        def arrive(archive):
            with connect(archive) as db:
                yield db
                inserted = db.in_transaction and db.execute("SELECT 1 FROM installations WHERE entry_id=?", (first,)).fetchone()
            if inserted and original.exists():
                original.unlink()
                for i in (10, 11):
                    (movies / f"prior-{i}.mov").write_bytes(fixtures.sample_film(title=f"Prior {i}"))

        with mock.patch("whfm.library.connect", arrive):
            result = self.run_batch([first, second])
        self.assertEqual(result[first]["status"], "unconfirmed")
        self.assertEqual(Path(result[first]["values"]["path"]).read_bytes(), data)
        self.assertEqual(result[second]["reason"], "target_full")
        details = result[second]["values"]
        self.assertEqual((details["count"], details["limit"], details["needed"]), (13, 12, 1))
        self.assertEqual(len(list(movies.glob("*.mov"))), 13)
        self.assertFalse((movies / "Second.mov").exists())

    def test_full_group_keeps_the_original_requested_count_for_every_rejection(self):
        ids = [self.archived("map", f"New {index}")[0] for index in range(6)]
        for index in range(47):
            (self.maps / f"existing-{index}.mvar").write_bytes(fixtures.sample(f"Existing {index}"))
        result = self.run_batch(ids)
        self.assertEqual([item["reason"] for item in result.values()], ["target_full"] * 6)
        self.assertEqual([item["values"]["needed"] for item in result.values()], [6] * 6)
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 48)

    def test_batch_preview_and_rejections_report_empty_shells_in_the_target(self):
        ids = [self.archived("map", f"New {index}")[0] for index in range(3)]
        shell = fixtures.sample_base_map()
        for index in range(48):
            data = shell if index < 10 else fixtures.sample(f"Existing {index}")
            (self.maps / f"existing-{index}.mvar").write_bytes(data)
        preview = self.library.preview_install_batch(ids, "test-profile")
        self.assertEqual((preview["full"][0]["count"], preview["full"][0]["empty"]), (49, 10))
        result = self.run_batch(ids)
        self.assertEqual([item["values"]["empty"] for item in result.values()], [10] * 3)
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 49)

    def test_running_batch_stays_bound_to_its_original_library_and_mcc_root(self):
        entry_id, data = self.archived("map", "Bound map")
        started, release = threading.Event(), threading.Event()
        archive = self.library.archive
        def delayed(source, target, progress=None, opened=None):
            started.set()
            if not release.wait(5):
                raise OSError("test release missing")
            return copy_file(source, target, progress, opened)
        with mock.patch("whfm.library.copy_file", delayed):
            self.library.install_batch([entry_id], "test-profile")
            try:
                self.assertTrue(started.wait(3))
                with self.assertRaisesRegex(LibraryError, "transfer_running"):
                    self.library.install(entry_id, "test-profile")
                self.library.save_settings({"archive_root": str(self.root / "OtherLibrary"), "mcc_root": str(self.root / "OtherMCC")})
            finally:
                release.set()
                self.library.transfer.thread.join(5)
        self.assertEqual(self.library.transfer.snapshot()["results"][0]["status"], "installed")
        self.assertIn(data, [path.read_bytes() for path in self.maps.glob("*.mvar")])
        self.assertFalse((self.root / "OtherMCC").exists())
        self.assertEqual(self.library.state()["entries"], [])
        self.assertNotEqual(self.library.archive, archive)

    def test_gametype_capacity_counts_empty_files_in_profiles_and_temporary(self):
        first, _ = self.archived("gametype", "Type one")
        second, _ = self.archived("gametype", "Type two")
        for destination, folder in (("test-profile", self.maps.parent / "GameType"),
                                    ("temporary", self.mcc / "Temporary/UserContent/Halo3/GameType")):
            folder.mkdir(parents=True, exist_ok=True)
            for index in range(49):
                (folder / f"empty-{index}.bin").write_bytes(b"")
            result = self.run_batch([first, second], destination)
            self.assertEqual([item["reason"] for item in result.values()], ["target_full", "target_full"])
            self.assertEqual(len(list(folder.glob("*.bin"))), 49)

    def test_partial_write_failure_leaves_no_mcc_copy_and_other_entries_continue(self):
        failed, _ = self.archived("map", "Failed map")
        good, data = self.archived("map", "Good map")
        def failing(source, target, progress=None, opened=None):
            if failed in source.parts:
                with fixtures.full_disk(".whfm-part"):
                    return copy_file(source, target, progress, opened)
            return copy_file(source, target, progress, opened)
        with mock.patch("whfm.library.copy_file", failing):
            result = self.run_batch([failed, good], "temporary")
        self.assertEqual(result[failed]["reason"], "file_access")
        self.assertEqual(result[good]["status"], "installed")
        installed = [path for path in self.temporary.glob("asq*.mvar")]
        self.assertEqual([path.read_bytes() for path in installed], [data])
        self.assertEqual(list(self.mcc.rglob("*.whfm-part")), [])

    def test_http_batch_refuses_a_library_or_mcc_change_since_selection(self):
        entry_id, _ = self.archived("map", "Bound selection")
        request = {"entry_ids": [entry_id], "target": "test-profile", "archive": str(self.library.archive),
                   "mcc_root": self.library.config["mcc_root"], "places": {entry_id: ["mcc"]}}
        server = Server(("127.0.0.1", 0), self.library)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for changed in ("archive", "mcc_root"):
            wrong = {**request, changed: str(self.root / "different")}
            for route in ("install/batch/check", "install/batch"):
                with self.assertRaises(HTTPError) as caught:
                    with urlopen(Request(f"http://127.0.0.1:{server.server_port}/api/{route}", json.dumps(wrong).encode(),
                                         {"Content-Type": "application/json"})) as response:
                        response.read()
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(json.loads(caught.exception.read())["error"], "batch_location_changed")
        self.assertEqual(len(list(self.maps.glob("*.mvar"))), 1)
