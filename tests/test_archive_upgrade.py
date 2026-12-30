"""An explicit MCC archive request can add a genuine trailer-free original."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_workflow as fixtures
from whfm import library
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
            with self.assertRaises(LibraryError):
                self.archive(plain.name)
        self.assertEqual(Path(old["path"]).read_bytes(), data + bytes(12))
        self.assertEqual(len(self.library.scan()["entries"][0]["originals"]), 2)
        self.assertEqual((plain.read_bytes(), padded.read_bytes()), (data, data + bytes(12)))
        retried = self.archive(plain.name)
        self.assertEqual(len(retried["state"]["entries"][0]["originals"]), 1)
        self.assertFalse(Path(old["path"]).exists())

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
