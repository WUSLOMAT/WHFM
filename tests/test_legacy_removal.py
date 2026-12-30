"""Deleting a catalog entry must preserve a legacy movie part that changed after verification."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import test_workflow as fixtures
from whfm import importing

setUpModule = fixtures.setUpModule
tearDownModule = fixtures.tearDownModule


class LegacyRemovalTest(unittest.TestCase):
    film = fixtures.SecondLookTest.film

    def setUp(self):
        self.enterContext(mock.patch.object(tempfile, "tempdir", str(Path(tempfile.gettempdir()).resolve())))
        fixtures.WorkflowTest.setUp(self)
        self.addCleanup(self.library.close)

    def test_in_place_change_after_matching_the_film_or_prefix_is_preserved(self):
        verify = importing.verified_part
        for suffix, prefix in ((".mov.part", False), (".film.part", True)):
            with self.subTest(suffix=suffix):
                key, source = self.film("first", b"film")
                original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
                part = original.with_suffix(suffix)
                data = original.read_bytes()
                part.write_bytes(data[:32] if prefix else data)
                foreign = (b"!" * 32 if prefix else fixtures.sample_film("other", data=b"film"))
                self.assertEqual(len(foreign), part.stat().st_size)
                changed = []

                def change(candidate, *args):
                    proof = verify(candidate, *args)
                    if candidate == part:
                        self.assertTrue(proof)
                        old = candidate.stat()
                        candidate.write_bytes(foreign)
                        os.utime(candidate, ns=(old.st_atime_ns, old.st_mtime_ns))
                        self.assertEqual(candidate.stat().st_ino, old.st_ino)
                        changed.append(candidate)
                    return proof

                with mock.patch.object(importing, "verified_part", change):
                    result = self.library.delete_entries([key])
                self.assertEqual(changed, [part])
                self.assertIn(str(part), result["kept"])
                self.assertEqual(part.read_bytes(), foreign)
                self.assertEqual(source.read_bytes(), data)
                self.library.open_archive()
                self.assertEqual(part.read_bytes(), foreign)
                part.unlink()

    def test_unmodified_prefix_and_movie_part_are_removed_with_their_reference(self):
        key, movie = self.film("demo", b"film")
        original = Path(self.library.state()["entries"][0]["originals"][0]["path"])
        data = movie.read_bytes()
        first, second = original.with_suffix(".mov.part"), original.with_suffix(".film.part")
        first.write_bytes(data)
        second.write_bytes(data[:12])
        result = self.library.delete_entries([key])
        self.assertEqual(result["kept"], [])
        self.assertFalse(any(path.exists() for path in (original, first, second)))
        self.assertEqual(movie.read_bytes(), data)
