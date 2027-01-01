"""What an interrupted copy leaves behind goes only while the library has all of it. Artificial files in own folders."""

from contextlib import ExitStack
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import importing, sharing
from whfm.library import Library, LibraryError

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class LeftoverPartsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-left-"))).resolve()
        self.mcc = self.root / "MCC"
        self.maps = self.mcc / "LocalFiles" / "first" / "Halo3" / "Map"
        self.movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for folder in (self.maps, self.movies):
            folder.mkdir(parents=True)
        self.library = self.open()
        self.library.save_settings({"mcc_root": str(self.mcc), "reclaimer_root": str(self.root / "Reclaimer"),
                                    "archive_root": str(self.root / "Library"), "profile": "first", "never_lookup": True})
        self.castle, self.film = fixtures.sample("Castle", map_id=300), fixtures.sample_film("Film", data=b"recorded" * 20000)
        (self.maps / "castle.mvar").write_bytes(self.castle)
        (self.movies / "film.mov").write_bytes(self.film)
        self.library.archive_sources([source["id"] for source in self.library.scan()["sources"]])
        self.library.transfer.thread.join(30)
        self.entries = {entry["metadata"].get("name") or entry["metadata"]["title"]: entry for entry in self.library.scan()["entries"]}

    def open(self):
        library = Library(self.root / "state")
        self.addCleanup(library.close)
        return library

    def named(self, library=None):
        with fixtures.minutes_later(11):
            return {warning["path"] for warning in (library or self.library).scan()["warnings"] if warning["code"] == "unverified_part"}

    def part(self, folder, number, data):
        path = folder / f"{number:032x}.whfm-part"
        path.write_bytes(data)
        return path

    def test_what_the_library_has_goes_after_ten_minutes(self):
        parts = [self.part(self.maps, 1, self.castle), self.part(self.maps, 2, b""), self.part(self.maps, 3, self.castle[:100]),
                 self.part(self.movies, 4, self.film[:-7000])]
        self.library.scan()
        self.assertTrue(all(part.exists() for part in parts))  # another WHFM may be copying right now
        self.assertEqual(self.named(), set())
        self.assertFalse(any(part.exists() for part in parts))
        self.assertEqual(((self.maps / "castle.mvar").read_bytes(), (self.movies / "film.mov").read_bytes()), (self.castle, self.film))
        self.assertTrue(all(original["present"] for entry in self.library.scan()["entries"] for original in entry["originals"]))

    def test_what_could_be_the_only_copy_stays_and_is_named(self):
        other = self.part(self.maps, 1, fixtures.sample("Another map", map_id=300))
        longer = self.part(self.maps, 2, self.castle + b"more")
        self.assertEqual(self.named(), {str(other), str(longer)})
        same = self.part(self.maps, 3, self.castle)
        Path(self.entries["Castle"]["originals"][0]["path"]).write_bytes(b"changed by somebody")
        self.assertEqual(self.named(), {str(other), str(longer), str(same)})
        self.assertEqual(same.read_bytes(), self.castle)

    def test_only_names_of_whfm_count_and_no_preview_changes_a_file(self):
        foreign = []
        for name, data in (("notes.whfm-part", b""), ("castle.mvar.whfm-part", self.castle), ("0.whfm-part", self.castle[:24]), ("A" * 32 + ".whfm-part", self.castle),
                           # Up to 0.29.9 WHFM put the name of the destination before its own. Others can end like that as well.
                           (f"castle.mvar.{5:032x}.whfm-part", self.castle), ("family.txt." + "b" * 32 + ".film.whfm-part", self.castle[:2])):
            (self.maps / name).write_bytes(data)
            foreign.append(self.maps / name)
        own = [self.part(self.maps, 1, self.castle), self.maps / f"{6:032x}.mvar.whfm-part"]
        for path in own:
            path.write_bytes(self.castle)
        key = self.entries["Castle"]["id"]
        label = self.library.label_entries([key], name="List", as_list=True)["labels"][0]["id"]
        with fixtures.minutes_later(11):
            self.library.plan_list(label, "first")
            self.library.plan_list(None, "first", label)
            self.library.preview_install_batch([key], "first")
        self.assertTrue(all(path.exists() for path in foreign + own))
        self.assertEqual(self.named(), {str(path) for path in foreign})
        self.assertEqual([path.exists() for path in foreign + own], [True] * 6 + [False] * 2)

    def test_a_picture_counts_only_with_its_stored_checksum(self):
        """Two files broken in the same way prove nothing."""
        key = self.entries["Castle"]["id"]
        self.library.add_screenshot(key, "p.png", fixtures.picture((900, 600)))
        shot, = next(entry for entry in self.library.state()["entries"] if entry["id"] == key)["screenshots"]
        for number, size in enumerate(("480", "gr")):
            with self.subTest(size):
                picture = self.library.screenshot_path(shot["id"], size)
                data = picture.read_bytes()
                whole = self.part(self.maps, 10 + number, data)
                self.assertEqual((self.named(), whole.exists()), (set(), False))
                picture.write_bytes(data[:45])
                broken = self.part(self.maps, 20 + number, data[:45])
                self.assertEqual((self.named(), broken.read_bytes()), ({str(broken)}, data[:45]))
                picture.write_bytes(data)
                broken.unlink()
        with self.library.db() as db:
            db.execute("DELETE FROM screenshot_files")
            db.execute("DELETE FROM screenshot_thumbnails")
        unknown = self.part(self.maps, 30, self.library.screenshot_path(shot["id"], "gr").read_bytes())
        self.assertEqual((self.named(), unknown.exists()), ({str(unknown)}, True))

    def test_many_leftovers_read_the_library_once(self):
        """Every start compares what has to stay. Parts times originals once took minutes."""
        stage = importing.Staging(self.library.archive, ExitStack())
        for number in range(12):
            (stage.folder / f"{number}.whfm-part").write_bytes(fixtures.sample(f"Never imported {number}", map_id=300))
        originals = {Path(original["path"]) for entry in self.library.state()["entries"] for original in entry["originals"]}
        opened, reads = Path.open, []

        def count(path, *args, **kwargs):
            if path in originals:
                reads.append(path)
            return opened(path, *args, **kwargs)
        with self.library.db() as db, mock.patch.object(Path, "open", count):
            left = importing.remove_known_parts(self.library.archive, db, sorted(stage.folder.glob("*.whfm-part")), importing.STAGED_PART)
        self.assertEqual((len(left), sorted(reads)), (12, sorted(originals)))

    def test_the_copy_in_the_library_is_read_right_before(self):
        """The catalog alone does not count: neither with the same size and date, nor when it changes at the last moment."""
        part = self.part(self.maps, 1, self.castle)
        original = Path(self.entries["Castle"]["originals"][0]["path"])
        facts = original.stat()
        original.write_bytes(self.castle[:-1] + b"?")
        os.utime(original, ns=(facts.st_atime_ns, facts.st_mtime_ns))
        self.assertEqual(self.named(), {str(part)})
        original.write_bytes(self.castle)
        check, seen = importing.surviving_copy, []
        with mock.patch.object(importing, "surviving_copy", lambda path, digest, removing=None: seen.append(path)):
            self.assertEqual(self.named(), {str(part)})
        self.assertEqual((seen, part.read_bytes()), ([original], self.castle))
        with mock.patch.object(importing, "surviving_copy", wraps=check) as last:
            self.assertEqual(self.named(), set())
        last.assert_called_once()

    def test_a_locked_leftover_is_named_until_it_is_free(self):
        part = self.part(self.maps, 1, self.castle)
        with fixtures.blocked_removal(lambda path: path == part):
            self.assertEqual(self.named(), {str(part)})
        self.assertEqual(self.named(), set())

    def test_parts_of_an_import_stopped_early_go_once_a_second_one_succeeded(self):
        """Stopped before the journal: nothing says what the parts were for, only their content does."""
        self.library.add_screenshot(self.entries["Castle"]["id"], "p.png", fixtures.picture((900, 600)))
        package = sharing.prepare(self.library, selection=[self.entries["Castle"]["id"]])
        package.file.seek(0)
        data = package.file.read()
        package.close()
        state = self.library.scan()
        key = self.entries["Castle"]["id"]
        self.library.delete_entries([key], confirmed=self.library.check_shown([key], {entry["id"]: entry["revision"] for entry in state["entries"]}))

        class Stop(BaseException):
            pass

        def run(library):
            plan = importing.Import(library, str(library.archive), data)
            try:
                plan.apply()
            finally:
                plan.close()
        with self.assertRaises(Stop), mock.patch.object(importing.Staging, "remember_destinations", side_effect=Stop), \
                mock.patch.object(importing.Staging, "finish"):
            run(self.library)
        folder, = self.library.archive.glob(".whfm-import-*")
        self.assertEqual(len(list(folder.glob("*.whfm-part"))), 3)  # the map and both sizes of its picture
        library = self.open()
        self.assertEqual(len(self.named(library)), 3)  # not in the library yet, so they stay
        run(library)
        library = self.open()
        self.assertEqual(self.named(library), set())
        self.assertEqual(list(library.archive.glob(".whfm-import-*")), [])
        entry = next(entry for entry in library.scan()["entries"] if entry["metadata"].get("name") == "Castle")
        self.assertEqual((entry["originals"][0]["present"], len(entry["screenshots"])), (True, 1))

    def test_an_unknown_part_of_an_import_stays(self):
        stage = importing.Staging(self.library.archive, ExitStack())
        known, other = stage.folder / "0.whfm-part", stage.folder / "1.whfm-part"
        known.write_bytes(self.castle)
        other.write_bytes(fixtures.sample("Never imported", map_id=300))
        library = self.open()
        self.assertEqual((self.named(library), known.exists()), ({str(other)}, False))
        foreign = stage.folder / "castle.whfm-part"
        foreign.write_bytes(self.castle)
        library = self.open()
        self.assertEqual((self.named(library), foreign.read_bytes()), ({str(other), str(foreign)}, self.castle))


class InstallCheckTest(unittest.TestCase):
    """An original with a second name can change through it. The scan does not call it whole, so nothing installs it."""
    setUp, open = LeftoverPartsTest.setUp, LeftoverPartsTest.open

    def test_one_film_or_map_and_a_batch_refuse_an_unconfirmed_original(self):
        for name, folder, target in (("Film", self.movies, "temporary"), ("Castle", self.maps, "first")):
            for path in folder.iterdir():
                path.unlink()
            entry = self.entries[name]
            source = Path(entry["originals"][0]["path"])
            alias = self.root / (name + "-alias")
            for batch in (False, True):
                with self.subTest(name, batch=batch):
                    os.link(source, alias)
                    self.assertFalse(next(e for e in self.library.scan()["entries"] if e["id"] == entry["id"])["originals"][0]["present"])
                    self.assertEqual(self.install(entry["id"], target, batch), "archive_changed")
                    self.assertEqual(list(folder.iterdir()), [])
                    alias.unlink()
                    self.library.scan()
                    # A virus scanner can hold it for a moment. That is no change.
                    opened = Path.open
                    with mock.patch.object(Path, "open", lambda path, *args, **kwargs: self.held() if path == source else opened(path, *args, **kwargs)):
                        self.assertEqual(self.install(entry["id"], target, batch), "file_access")
                    self.assertEqual(list(folder.iterdir()), [])
                    self.assertIsNone(self.install(entry["id"], target, batch))
                    copy, = folder.iterdir()
                    self.assertEqual(copy.read_bytes(), source.read_bytes())
                    copy.unlink()
                    self.library.scan()

    def held(self):
        raise PermissionError(13, "in use")

    def install(self, key, target, batch):
        """None, or the code it was refused with."""
        try:
            if batch:
                self.library.install_batch([key], target)
            else:
                self.library.install(key, target)
        except LibraryError as error:
            return error.code
        thread = self.library.transfer.thread
        if thread:
            thread.join(30)
        done = self.library.transfer.snapshot()
        if batch:
            result, = done["results"]
            return None if result["status"] == "installed" else result["reason"]
        return (done["error"] or {}).get("code") if isinstance(done["error"], dict) else done["error"] or None


if __name__ == "__main__":
    unittest.main()
