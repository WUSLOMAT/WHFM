"""A library on FAT or exFAT: there a file gets another ID with every new name. Artificial files on NTFS, only the IDs are made up."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import importing, sharing, transfer
from whfm.library import Library, LibraryError

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


@contextmanager
def ids_from_names(root):
    """Below root a file's ID follows from its folder and its name, as on FAT; an open file has the one of its present name."""
    root = os.path.normcase(os.path.realpath(root))
    stat, lstat, fstat = os.stat, os.lstat, os.fstat

    def changed(facts, name):
        name = os.path.normcase(name).removeprefix("\\\\?\\")
        if not name.startswith(root + os.sep):
            return facts
        number = int.from_bytes(hashlib.sha256(name.encode("utf-8", "surrogatepass")).digest()[:7], "big") | 1
        # Python 3.15 refuses a field that the first ten values give already.
        given = ("st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size")
        fields = {key: getattr(facts, key) for key in dir(facts) if key.startswith("st_") and key not in given}
        return os.stat_result((facts.st_mode, number, *tuple(facts)[2:]), fields)

    def name_of(descriptor):
        import ctypes
        from ctypes import wintypes
        import msvcrt
        final = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
        final.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        buffer = ctypes.create_unicode_buffer(1024)
        return buffer.value if final(msvcrt.get_osfhandle(descriptor), buffer, len(buffer), 0) else ""

    def new_stat(path, *args, **kwargs):
        facts = stat(path, *args, **kwargs)
        return changed(facts, name_of(path) if isinstance(path, int) else os.path.abspath(os.fspath(path)))

    with mock.patch("os.stat", new_stat), mock.patch("os.lstat", lambda path, **kwargs: changed(lstat(path, **kwargs), os.path.abspath(os.fspath(path)))), \
            mock.patch("os.fstat", lambda descriptor: changed(fstat(descriptor), name_of(descriptor))), \
            mock.patch("whfm.transfer.keeps_file_ids", lambda path: not os.path.normcase(os.path.realpath(path)).startswith(root)):
        yield


@unittest.skipUnless(os.name == "nt", "Windows file IDs")
class MovingFileIdsTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="whfm-fat-"))).resolve()
        self.mcc, self.archive = self.root / "MCC", self.root / "Stick" / "Library"
        self.maps = self.mcc / "LocalFiles" / "first" / "Halo3" / "Map"
        self.types = self.maps.parent / "GameType"
        self.movies = self.mcc / "Temporary/UserContent/Halo3/Movie"
        for folder in (self.maps, self.types, self.movies, self.archive.parent):
            folder.mkdir(parents=True)
        self.enterContext(ids_from_names(self.archive.parent))
        self.library = self.open()
        self.library.save_settings({"mcc_root": str(self.mcc), "reclaimer_root": str(self.root / "Reclaimer"), "archive_root": str(self.archive),
                                    "profile": "first", "never_lookup": True})

    def open(self):
        library = Library(self.root / "state")
        self.addCleanup(library.close)
        return library

    def archive_all(self):
        result = self.library.archive_sources([source["id"] for source in self.library.scan()["sources"]])
        if self.library.transfer.thread:
            self.library.transfer.thread.join(30)
        self.assertEqual(self.library.transfer.snapshot()["error"], "")
        return result

    def whole(self, library=None):
        """The names of the entries whose original is there, and no warning about any file."""
        state = (library or self.library).scan()
        self.assertEqual(state["warnings"], [])
        return sorted(entry["metadata"].get("name") or entry["metadata"]["title"] for entry in state["entries"] if all(original["present"] for original in entry["originals"]))

    def test_archiving_and_installing(self):
        (self.maps / "m.mvar").write_bytes(fixtures.sample("Castle", map_id=300))
        (self.types / "t.bin").write_bytes(fixtures.sample_gametype("Mode"))
        (self.movies / "f.mov").write_bytes(fixtures.sample_film("Film"))
        self.archive_all()
        self.assertEqual(self.whole(), ["Castle", "Film", "Mode"])
        (self.maps / "m.mvar").unlink()
        entry = next(entry for entry in self.library.scan()["entries"] if entry["metadata"].get("name") == "Castle")
        self.library.install(entry["id"], "first")
        self.assertEqual([path.read_bytes() for path in self.maps.iterdir()], [fixtures.sample("Castle", map_id=300)])
        self.assertEqual(self.whole(self.open()), ["Castle", "Film", "Mode"])

    def test_importing_with_a_damaged_original_and_pictures(self):
        for number in (1, 2):
            (self.maps / f"{number}.mvar").write_bytes(fixtures.sample(f"Map {number}", map_id=300))
        entries = {entry["metadata"]["name"]: entry for entry in self.archive_all()["state"]["entries"]}
        self.library.add_screenshot(entries["Map 2"]["id"], "p.png", fixtures.picture((900, 600)))
        package = sharing.prepare(self.library, selection=[entry["id"] for entry in entries.values()])
        package.file.seek(0)
        data = package.file.read()
        package.close()
        state = self.library.scan()
        self.library.delete_entries([entries["Map 2"]["id"]], confirmed=self.library.check_shown(
            [entries["Map 2"]["id"]], {entry["id"]: entry["revision"] for entry in state["entries"]}))
        first = Path(entries["Map 1"]["originals"][0]["path"])
        first.write_bytes(b"changed" * 99)
        self.library.scan()
        plan = importing.Import(self.library, str(self.library.archive), data)
        self.addCleanup(plan.close)
        plan.apply()
        self.assertEqual(first.read_bytes(), fixtures.sample("Map 1", map_id=300))
        state = self.library.scan()
        self.assertEqual({entry["metadata"]["name"]: (all(original["present"] for original in entry["originals"]), len(entry["screenshots"]))
                          for entry in state["entries"]}, {"Map 1": (True, 0), "Map 2": (True, 1)})
        self.assertEqual([path.read_bytes() for path in (self.archive / "replaced-originals").rglob("*.mvar")], [b"changed" * 99])
        self.assertEqual({warning["code"] for warning in state["warnings"]} - {"recovered_backup"}, set())

    def test_deleting_leaves_the_other_game_its_own_copy(self):
        other = self.maps.parent.parent / "Halo3ODST" / "GameType"
        other.mkdir(parents=True)
        for folder in (self.types, other):
            (folder / "t.bin").write_bytes(fixtures.sample_gametype("Shared"))
        entries = {entry["metadata"].get("game", "Halo3"): entry for entry in self.archive_all()["state"]["entries"]}
        Path(entries["Halo3ODST"]["originals"][0]["path"]).unlink()
        key, state = entries["Halo3"]["id"], self.library.scan()
        result = self.library.delete_entries([key], confirmed=self.library.check_shown([key], {entry["id"]: entry["revision"] for entry in state["entries"]}))
        self.assertEqual((result["kept"], result["unchecked"]), ([], []))
        self.assertEqual(self.whole(self.open()), ["Shared"])

    def test_the_backup_of_a_repair_whose_entry_is_gone_is_kept_once(self):
        """Renaming it to 0.old gave the damaged file another ID. Its folder stayed for good, with a warning at every start."""
        root = self.archive
        target = root / "files" / ("a" * 32) / ("b" * 64 + ".mvar")
        target.parent.mkdir(parents=True)
        target.write_bytes(b"damaged")
        before, damaged = transfer.file_identity(target), transfer.digest_file(target)
        backup = root / "0.old"
        target.rename(backup)
        self.assertNotEqual(transfer.file_identity(backup)[:4], before[:4])
        repair = [target.relative_to(root).as_posix(), list(before), damaged]
        importing.discard_orphan_backup(target, backup, "b" * 64, [repair[0], list(before), "c" * 64])
        self.assertTrue(backup.exists())  # not what the journal says
        importing.discard_orphan_backup(target, backup, "b" * 64, repair)
        self.assertFalse(backup.exists())
        self.assertEqual(importing.backup_path(root, target, damaged).read_bytes(), b"damaged")

    def test_a_stop_between_the_file_and_the_catalog_is_finished_at_the_next_start(self):
        """The journal knows the file under its temporary name, so its number is another one by now. Path and content decide."""
        (self.maps / "m.mvar").write_bytes(fixtures.sample("Castle", map_id=300))

        class Stop(BaseException):
            pass

        with self.assertRaises(Stop), mock.patch.object(importing.Staging, "verify_archive", side_effect=Stop), \
                mock.patch.object(importing.Staging, "undo"), mock.patch.object(importing.Staging, "finish"):
            self.archive_all()
        left = [path for path in self.archive.rglob("*.mvar")]
        self.assertEqual([path.read_bytes() for path in left], [fixtures.sample("Castle", map_id=300)])
        self.library = self.open()
        self.archive_all()
        self.assertEqual([entry["metadata"]["name"] for entry in self.library.state()["entries"]], ["Castle"])
        self.assertEqual(list(self.archive.glob(".whfm-import-*")), [])

    def test_another_file_at_the_target_is_kept(self):
        """Where a number says little, the content still does."""
        target, other = self.archive.parent / "a.mvar", b"another program wrote this"
        part = self.archive.parent / "part"
        part.write_bytes(b"ours")
        opened = part.stat()

        def exchange():
            target.unlink()
            target.write_bytes(other)
            return True
        read = transfer._win_file

        def after_rename(path, **options):
            if path == target:
                exchange()
            return read(path, **options)
        with mock.patch.object(transfer, "_win_file", after_rename), self.assertRaises(transfer.UnconfirmedCopy):
            transfer.publish_new(part, target, opened, hashlib.sha256(b"ours").hexdigest())
        self.assertEqual(target.read_bytes(), other)

    def test_a_name_that_cannot_be_read_after_the_rename_is_reported(self):
        target, part = self.archive.parent / "a.mvar", self.archive.parent / "part"
        part.write_bytes(b"ours")
        opened, lstat = part.stat(), Path.lstat
        with mock.patch.object(Path, "lstat", lambda path: (_ for _ in ()).throw(OSError("unplugged")) if path == target else lstat(path)), \
                self.assertRaises(transfer.UnconfirmedCopy) as failure:
            transfer.publish_new(part, target, opened, hashlib.sha256(b"ours").hexdigest())
        self.assertEqual(failure.exception.filename, str(target))


class VolumeTest(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows volumes")
    def test_windows_says_whether_a_volume_keeps_its_ids(self):
        import ctypes

        class Kernel:
            flags, name = 0, True

            def GetVolumePathNameW(self, path, volume, size):
                volume.value = "X:\\"
                return self.name

            def GetVolumeInformationW(self, volume, name, size, serial, longest, flags, system, length):
                ctypes.cast(flags, ctypes.POINTER(ctypes.c_ulong))[0] = self.flags
                return 1
        kernel = Kernel()
        with mock.patch("ctypes.WinDLL", return_value=kernel):
            for flags, name, expected in ((0x3E72EFF, True, True), (0x000206, True, False), (0x020006, True, False), (0, False, True)):  # NTFS, FAT32, exFAT, unknown
                kernel.flags, kernel.name = flags, name
                self.assertIs(transfer.keeps_file_ids(Path("X:/library")), expected)


if __name__ == "__main__":
    unittest.main()
