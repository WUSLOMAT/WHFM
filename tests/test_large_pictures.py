"""Data ZIPs carry screenshots in full size (format 6). Everything here runs in isolated libraries with made-up pictures."""

from functools import cache
import hashlib
from io import BytesIO
import json
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

import test_workflow as fixtures
from whfm import sharing
from whfm.importing import Import
from whfm.library import Library, LibraryError


def setUpModule():
    fixtures.setUpModule()


def tearDownModule():
    fixtures.tearDownModule()


@cache
def scene(size, seed=1):
    """A picture with enough in it that every size and every seed has its own content."""
    small = Image.frombytes("RGB", (16, 9), random.Random(seed).randbytes(16 * 9 * 3))
    data = BytesIO()
    small.resize(size, Image.Resampling.BICUBIC).save(data, "PNG")
    return data.getvalue()


def webp(size, seed=1, **options):
    data = BytesIO()
    Image.open(BytesIO(scene(size, seed))).save(data, "WEBP", **options)
    return data.getvalue()


converted = cache(Library.convert_screenshot)  # the same few pictures in every test


def size_of(data):
    with Image.open(BytesIO(data)) as image:
        return image.size


class LargePicturesTest(unittest.TestCase):
    def setUp(self):
        quick = patch.object(Library, "convert_screenshot", staticmethod(converted))
        quick.start()
        self.addCleanup(quick.stop)
        temp = tempfile.TemporaryDirectory(prefix="whfm-large-pictures-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.mcc = self.root / "MCC"
        folder = self.mcc / "LocalFiles/test/Halo3"
        (folder / "Map").mkdir(parents=True)
        (folder / "GameType").mkdir()
        (self.root / "Reclaimer").mkdir()
        (folder / "Map/fort.mvar").write_bytes(fixtures.sample("Fort"))
        (folder / "Map/hill.mvar").write_bytes(fixtures.sample("Hill"))
        (folder / "GameType/mode.bin").write_bytes(fixtures.sample_gametype("Mode"))
        self.lib = self.library("sender")
        self.lib.archive_sources([row["id"] for row in self.lib.scan()["sources"]])
        self.keys = {entry["metadata"]["name"]: entry["id"] for entry in self.lib.state()["entries"]}
        self.lib.add_screenshot(self.keys["Fort"], "one.png", scene((1920, 1080), 1))
        self.lib.add_screenshot(self.keys["Fort"], "two.png", scene((1920, 1080), 2))

    def library(self, name, **settings):
        """Only the sender finds the files in MCC. The others start empty."""
        mcc = self.mcc if name == "sender" else self.root / ("MCC-" + name)
        mcc.mkdir(exist_ok=True)
        state = self.root / name
        state.mkdir()
        (state / "settings.json").write_text(json.dumps({
            "archive_root": str(self.root / (name + "-library")), "mcc_root": str(mcc), "reclaimer_root": str(self.root / "Reclaimer"),
            "never_lookup": True, "check_updates": False, "check_pack_updates": False, **settings}), encoding="utf-8")
        library = Library(state)
        self.addCleanup(library.close)
        return library

    def shots(self, library, name="Fort"):
        return next(entry for entry in library.state()["entries"] if entry["metadata"]["name"] == name)["screenshots"]

    def files(self, library, name="Fort"):
        return [tuple(library.screenshot_path(shot["id"], size).read_bytes() for size in ("gr", "480")) for shot in self.shots(library, name)]

    def export(self, *names, library=None, large=True, **options):
        library = library or self.lib
        keys = {entry["metadata"]["name"]: entry["id"] for entry in library.state()["entries"]}
        pack = options.pop("pack", None)
        package = sharing.prepare(library, selection=[keys[name] for name in names], pack=pack,
                                  options={**sharing.OPTIONS, "large": large, **options})
        self.addCleanup(package.close)
        package.file.seek(0)
        return package, package.file.read()

    def manifest(self, data):
        with ZipFile(BytesIO(data)) as archive:
            return json.loads(archive.read("manifest.json")), {name: archive.read(name) for name in archive.namelist()}

    def plan(self, library, data):
        plan = Import(library, str(library.archive), data)
        self.addCleanup(plan.close)
        return plan

    def receive(self, library, data):
        plan = self.plan(library, data)
        plan.apply()
        return plan

    def changed(self, data, edit):
        manifest, files = self.manifest(data)
        edit(manifest, files)
        files["manifest.json"] = json.dumps(manifest).encode()
        out = BytesIO()
        with ZipFile(out, "w") as archive:
            for name, raw in files.items():
                archive.writestr(name, raw)
        return out.getvalue()

    @staticmethod
    def without(state, shot):
        for entry in state["entries"]:
            entry["screenshots"] = [row for row in entry["screenshots"] if row["id"] != shot]
        return state

    @staticmethod
    def facts(raw):
        return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}

    def snapshot(self, folder):
        return {path.relative_to(folder).as_posix(): path.read_bytes() for path in folder.rglob("*") if path.is_file() and "catalog" not in path.name}

    # Writing

    def test_the_stored_large_views_go_along_byte_for_byte(self):
        package, data = self.export("Fort")
        manifest, files = self.manifest(data)
        self.assertEqual((manifest["format"], package.preview["format"]), (6, 6))
        entry, = manifest["entries"]
        pairs = [(files[manifest["large"][name]], files[name]) for name in entry["pictures"]]
        self.assertEqual(pairs, self.files(self.lib))
        self.assertEqual([size_of(large) for large, _ in pairs], [(1920, 1080)] * 2)
        self.assertEqual(package.preview["pictures"], 2)
        for name in files.keys() - {"manifest.json", entry["file"]}:
            self.assertRegex(name, r"^pictures/[1-9][0-9]*\.webp$")  # older versions refuse any other name as invalid
        for image in package.preview["images"]:
            self.assertEqual(image["large"], manifest["large"][image["file"]])
            self.assertEqual(package.image(image["large"]), files[image["large"]])

    def test_small_pictures_keep_the_format_of_older_versions(self):
        self.lib.label_entries([self.keys["Mode"]], name="Fun", as_list=True)
        package, data = self.export("Fort", "Mode", large=False)
        manifest, files = self.manifest(data)
        self.assertEqual(manifest["format"], 1)
        self.assertNotIn("large", manifest)
        self.assertEqual(manifest["labels"], [])
        self.assertEqual(package.preview["omitted_gametype_labels"], ["Fun"])
        self.assertTrue(all(max(size_of(raw)) == 480 for name, raw in files.items() if name.startswith("pictures/")))

    def test_without_anything_new_the_older_format_stays(self):
        self.lib.add_screenshot(self.keys["Hill"], "tiny.png", scene((400, 300)))
        package, data = self.export("Hill")
        manifest, files = self.manifest(data)
        self.assertEqual(manifest["format"], 1)
        self.assertEqual(len([name for name in files if name.startswith("pictures/")]), 1)
        self.assertNotIn("small_only", package.preview)
        _, data = self.export("Fort", pictures=False)
        self.assertEqual(self.manifest(data)[0]["format"], 1)

    def test_labels_of_game_types_go_along(self):
        self.lib.label_entries([self.keys["Mode"], self.keys["Hill"]], name="Fun", as_list=True)
        self.lib.label_entries([self.keys["Mode"]], name="Note", as_list=False)
        package, data = self.export("Hill", "Mode")
        manifest, _ = self.manifest(data)
        self.assertEqual(manifest["format"], 6)
        self.assertNotIn("omitted_gametype_labels", package.preview)
        other = self.library("other")
        self.receive(other, data)
        state = other.state()
        names = {label["id"]: (label["name"], label["as_list"]) for label in state["labels"]}
        labels = {entry["metadata"]["name"]: {names[key] for key in entry["label_ids"]} for entry in state["entries"]}
        self.assertEqual(labels, {"Hill": {("Fun", True)}, "Mode": {("Fun", True), ("Note", False)}})
        self.assertFalse(self.plan(other, data).changes)

    def test_an_order_of_versions_does_not_lower_the_format(self):
        group = self.lib.change_versions("assign", entry_ids=[self.keys["Fort"], self.keys["Hill"]], name="Both")["version_groups"][0]
        self.lib.change_versions("update", group_id=group["id"], changes={}, order=[None, [self.keys["Hill"], self.keys["Fort"]]])
        self.lib.label_entries([self.keys["Mode"]], name="Fun", as_list=True)
        for pictures in (True, False):
            _, data = self.export("Fort", "Hill", "Mode", pictures=pictures)
            self.assertEqual(self.manifest(data)[0]["format"], 6)
            self.plan(self.lib, data)

    def test_a_missing_or_changed_large_view_is_named_and_the_small_one_still_goes(self):
        self.export("Fort")  # remembers what the large views contain
        first, second = (self.lib.screenshot_path(shot["id"]) for shot in self.shots(self.lib))
        first.unlink()
        second.write_bytes(webp((1920, 1080), 9))
        package, data = self.export("Fort")
        manifest, files = self.manifest(data)
        self.assertEqual(package.preview["small_only"], ["Fort", "Fort"])
        self.assertEqual(package.preview["skipped"], [])
        self.assertEqual(manifest["format"], 1)
        self.assertNotIn(second.read_bytes(), files.values())

    def test_an_undecodable_large_view_never_gets_into_a_package(self):
        path = self.lib.screenshot_path(self.shots(self.lib)[0]["id"])
        data = path.read_bytes()
        path.write_bytes(data[:20] + bytes(len(data) - 20))  # the chunks still add up
        with self.lib.db() as db:
            db.execute("DELETE FROM screenshot_files")
        package, data = self.export("Fort")
        self.assertEqual(package.preview["small_only"], ["Fort"])
        self.assertEqual(len(self.manifest(data)[0]["large"]), 1)
        self.plan(self.library("other"), data)

    def test_a_disputed_large_view_stays_out(self):
        path = self.lib.screenshot_path(self.shots(self.lib)[0]["id"])
        self.lib.unverified_import_images.add(path)
        package, data = self.export("Fort")
        self.assertEqual(package.preview["small_only"], ["Fort"])
        self.assertNotIn(path.read_bytes(), self.manifest(data)[1].values())

    def test_a_large_view_disputed_after_the_preview_expires_it(self):
        package, _ = self.export("Fort")
        self.lib.unverified_import_images.add(self.lib.screenshot_path(self.shots(self.lib)[0]["id"]))
        with self.assertRaisesRegex(LibraryError, "export_expired"):
            package.check_pictures(self.lib, self.lib.archive)

    def test_an_original_from_an_old_library_is_converted_and_loses_its_metadata(self):
        key = self.keys["Hill"]
        folder = self.lib.archive / "images" / key
        folder.mkdir(parents=True)
        exif = Image.Exif()
        exif[0x010E] = "PrivateRemark"
        with Image.open(BytesIO(scene((3000, 1500), 5))) as image:
            image.save(folder / "old.webp", "WEBP", exif=exif)
            image.resize((400, 200)).save(folder / "old-thumb.webp", "WEBP")
        with self.lib.db() as db:
            db.execute("INSERT INTO screenshots VALUES ('old', ?, ?, ?, 'old.webp', '2020-01-01')",
                       (key, f"images/{key}/old.webp", f"images/{key}/old-thumb.webp"))
        _, data = self.export("Hill")
        manifest, files = self.manifest(data)
        large = files[next(iter(manifest["large"].values()))]
        self.assertEqual(size_of(large), (2560, 1280))
        self.assertNotIn(b"PrivateRemark", b"".join(files.values()))
        self.plan(self.library("other"), data)

    def test_a_large_view_above_two_megabytes_goes_along(self):
        noise = Image.frombytes("RGB", (1920, 1080), random.Random(3).randbytes(1920 * 1080 * 3))
        data = BytesIO()
        noise.save(data, "WEBP", quality=100)
        self.assertGreater(len(data.getvalue()), sharing.MAX_PREVIEW)
        shot = self.shots(self.lib)[0]
        self.lib.screenshot_path(shot["id"]).write_bytes(data.getvalue())
        with self.lib.db() as db:
            db.execute("DELETE FROM screenshot_files")
        _, package = self.export("Fort")
        other = self.library("other")
        self.receive(other, package)
        # Checksums: unittest works for hours on the difference of two pictures of this size.
        names = lambda library: [tuple(hashlib.sha256(data).hexdigest() for data in pair) for pair in self.files(library)]
        self.assertEqual(names(other), names(self.lib))

    def test_a_second_export_reads_the_large_views_without_decoding_them_again(self):
        _, first = self.export("Fort")
        with patch.object(Image.Image, "load", side_effect=AssertionError("decoded again")), \
                patch.object(sharing, "thumbnail", side_effect=lambda data, generated=False: data):
            _, second = self.export("Fort")
        self.assertEqual(self.manifest(first), self.manifest(second))

    def test_the_progress_counts_every_picture_once(self):
        progress = []
        sharing.prepare(self.lib, selection=[self.keys["Fort"]], options=dict(sharing.OPTIONS),
                        progress=lambda count, total: progress.append((count, total))).close()
        self.assertEqual(progress, [(0, 2), (1, 2), (2, 2)])

    def test_a_pack_saved_before_this_version_can_still_be_fetched_again(self):
        old = {key: value for key, value in sharing.OPTIONS.items() if key != "large"}
        package = sharing.prepare(self.lib, selection=[self.keys["Fort"]], options=old, pack={"name": "Set"})
        self.addCleanup(package.close)
        self.assertEqual(package.preview["format"], 4)
        small, _ = self.export("Fort", large=False, pack={"name": "Set"})
        self.assertEqual(small.preview["format"], 4)
        for wrong in ({"large": 1}, {"more": True}):
            with self.assertRaisesRegex(LibraryError, "share_selection"):
                sharing.prepare(self.lib, selection=[self.keys["Fort"]], options={**sharing.OPTIONS, **wrong})

    # Reading

    def test_a_new_library_gets_both_sizes_and_passes_them_on_unchanged(self):
        _, data = self.export("Fort")
        other = self.library("other")
        plan = self.receive(other, data)
        self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"]), (2, 0))
        self.assertEqual(self.files(other), self.files(self.lib))
        for shot in self.shots(other):
            self.assertEqual({name: (v["width"], v["height"]) for name, v in shot["variants"].items()},
                             {"gr": (1920, 1080), "960": (1920, 1080), "480": (480, 270)})
        self.assertFalse(self.plan(other, data).changes)
        _, again = self.export("Fort", library=other)
        manifest, files = self.manifest(again)
        self.assertEqual(len(manifest["large"]), 2)
        self.assertFalse(self.plan(self.lib, again).changes)
        _, small = self.export("Fort", library=other, large=False)
        self.assertFalse(self.plan(self.lib, small).changes)

    def test_the_own_library_knows_its_own_export(self):
        before = self.snapshot(self.lib.archive)
        for large in (True, False):
            _, data = self.export("Fort", "Hill", large=large)
            plan = self.plan(self.lib, data)
            self.assertFalse(plan.changes)
            self.assertEqual((plan.preview["pictures"], plan.preview["known"]), (0, 2))
        self.assertEqual(self.snapshot(self.lib.archive), before)

    def test_small_pictures_from_a_package_become_large_in_place(self):
        other = self.library("other")
        _, small = self.export("Fort", large=False)
        _, large = self.export("Fort")
        self.receive(other, small)
        before, shots = self.snapshot(other.archive), self.shots(other)
        other.order_screenshots(next(e["id"] for e in other.state()["entries"]), [shot["id"] for shot in reversed(shots)])
        self.assertEqual([size_of(gr) for gr, _ in self.files(other)], [(480, 270)] * 2)
        plan = self.receive(other, large)
        self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"]), (2, 2))
        self.assertEqual([shot["id"] for shot in self.shots(other)], [shot["id"] for shot in reversed(shots)])
        self.assertEqual(self.files(other), self.files(self.lib)[::-1])
        after = self.snapshot(other.archive)
        self.assertEqual({name: after.get(name) for name in before}, before)  # the small files serve the cards
        other.cleanup_image_files()
        self.assertEqual(self.snapshot(other.archive), after)
        for data in (large, small):
            self.assertFalse(self.plan(other, data).changes)

    def test_an_own_picture_is_never_replaced(self):
        other = self.library("other", large_size=1080)
        _, bare = self.export("Fort", pictures=False)
        self.receive(other, bare)
        key = other.state()["entries"][0]["id"]
        for name, seed in (("one.png", 1), ("two.png", 2)):
            other.add_screenshot(key, name, scene((1920, 1080), seed))
        before, files = self.files(other), self.snapshot(other.archive)
        self.assertEqual([size_of(gr) for gr, _ in before], [(1080, 608)] * 2)
        _, data = self.export("Fort")
        plan = self.plan(other, data)
        self.assertFalse(plan.changes)
        plan.apply()
        self.assertEqual(self.snapshot(other.archive), files)
        self.assertEqual(self.files(other), before)

    def test_two_pictures_that_look_the_same_when_small_stay_two(self):
        """Screenshots taken one after the other can differ in a few pixels only."""
        with Image.open(BytesIO(scene((1920, 1080), 5))) as image:
            red, green, blue = image.getpixel((960, 540))
            for number in (0, 1):
                changed = image.copy()
                changed.paste((red, green, blue + 4 * number), (960, 540, 968, 548))
                data = BytesIO()
                changed.save(data, "PNG")
                self.lib.add_screenshot(self.keys["Hill"], f"{number}.png", data.getvalue())
        (one, small), (two, same) = expected = self.files(self.lib, "Hill")
        self.assertEqual(small, same)
        self.assertNotEqual(one, two)
        _, data = self.export("Hill")
        _, less = self.export("Hill", large=False)
        for forgotten in (False, True):  # a library made before the checksums of large files
            if forgotten:
                with self.lib.db() as db:
                    db.execute("DELETE FROM screenshot_files")
            self.assertFalse(self.plan(self.lib, data).changes)
            for index in (0, 1):
                with self.subTest(lost=index, forgotten=forgotten):
                    self.lib.screenshot_path(self.shots(self.lib, "Hill")[index]["id"]).unlink()
                    self.assertEqual(self.receive(self.lib, data).preview["enlarged"], 1)
                    self.assertEqual(self.files(self.lib, "Hill"), expected)
        empty, older, later = self.library("empty"), self.library("older"), self.library("later")
        self.assertEqual(self.receive(empty, data).preview["pictures"], 2)
        # One at a time: the second has the small file of the first and is another screenshot all the same.
        shots = self.shots(self.lib, "Hill")
        single = []
        for index in (0, 1):
            with patch.object(Library, "state", lambda library, state=Library.state: self.without(state(library), shots[1 - index]["id"])):
                single.append(self.export("Hill")[1])
        for package in (*single, single[0]):
            plan = self.receive(later, package)
        self.assertFalse(plan.changes)
        self.assertEqual(self.receive(older, less).preview["pictures"], 1)  # the older formats know them by the small one only
        plan = self.receive(older, data)
        self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"]), (2, 1))
        for library in (empty, older, later):
            self.assertEqual(self.files(library, "Hill"), expected)
            for package in (data, less):
                self.assertFalse(self.plan(library, package).changes)

    def test_pictures_made_again_in_another_size_are_the_same_ones(self):
        """Somebody changes the size of the large view in the settings. No import may bring every picture twice after that."""
        self.lib.save_settings({"keep_originals": True})
        for seed in (3, 4):
            self.lib.add_screenshot(self.keys["Hill"], f"{seed}.png", scene((1920, 1080), seed))
        _, first = self.export("Hill")
        other = self.library("other")
        self.receive(other, first)
        received = self.files(other, "Hill")
        for size in (1080, 1600, 1920):
            with self.subTest(size=size):
                self.lib.save_settings({"large_size": size})
                fixtures.rebuild(self.lib)
                made = self.files(self.lib, "Hill")
                self.assertEqual([max(size_of(large)) for large, _ in made], [size] * 2)
                self.assertFalse(self.plan(self.lib, first).changes)
                _, again = self.export("Hill")
                self.assertFalse(self.plan(other, again).changes)
                self.assertEqual((self.files(self.lib, "Hill"), self.files(other, "Hill")), (made, received))

    def test_an_own_small_picture_is_not_taken_for_one_from_a_package(self):
        """It has the name that an import gives, and a package pairs its bytes with another motif."""
        self.lib.add_screenshot(self.keys["Hill"], "preview.webp", scene((320, 180), 6))
        before = self.snapshot(self.lib.archive)
        (own, small), = self.files(self.lib, "Hill")
        self.assertEqual(own, small)
        _, data = self.export("Hill")
        large = webp((1920, 1080), 8)

        def pair(manifest, files):
            files["pictures/2.webp"] = large
            manifest["files"]["pictures/2.webp"] = self.facts(large)
            manifest.update(format=6, large={"pictures/1.webp": "pictures/2.webp"})
        data = self.changed(data, pair)
        self.assertFalse(self.plan(self.lib, data).changes)
        self.assertEqual(self.snapshot(self.lib.archive), before)
        other = self.library("other")  # who has no such picture gets both
        self.receive(other, data)
        self.assertEqual(self.files(other, "Hill"), [(large, small)])

    def test_a_different_picture_is_added_beside_the_own_one(self):
        other = self.library("other")
        self.receive(other, self.export("Fort", pictures=False)[1])
        other.add_screenshot(other.state()["entries"][0]["id"], "mine.png", scene((800, 450), 7))
        mine, = self.files(other)
        self.receive(other, self.export("Fort")[1])
        self.assertEqual(self.files(other), [mine, *self.files(self.lib)])

    def test_a_lost_large_view_comes_back_from_the_package(self):
        _, data = self.export("Fort")
        expected = self.files(self.lib)
        lost = self.lib.screenshot_path(self.shots(self.lib)[0]["id"])
        medium = self.lib.screenshot_path(self.shots(self.lib)[0]["id"], "960")
        lost.unlink()
        plan = self.receive(self.lib, data)
        self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"]), (1, 1))
        self.assertEqual(self.files(self.lib), expected)
        self.assertEqual(self.lib.screenshot_path(self.shots(self.lib)[0]["id"], "960"), medium)  # it was whole
        self.assertFalse(self.plan(self.lib, data).changes)

    def test_a_damaged_large_view_is_replaced_and_its_file_kept(self):
        _, data = self.export("Fort")
        expected = self.files(self.lib)
        for known in (True, False):
            with self.subTest(digest_known=known):
                if not known:
                    with self.lib.db() as db:
                        db.execute("DELETE FROM screenshot_files")
                path = self.lib.screenshot_path(self.shots(self.lib)[1]["id"])
                broken = path.read_bytes()[:5000]
                path.write_bytes(broken)
                plan = self.receive(self.lib, data)
                self.assertIn(str(path), plan.preview["kept"])
                self.assertEqual(self.files(self.lib), expected)
                self.lib.cleanup_image_files()
                self.assertEqual(path.read_bytes(), broken)
                self.assertFalse(self.plan(self.lib, data).changes)

    def test_a_lost_picture_comes_back_in_both_sizes(self):
        other = self.library("other")
        _, small = self.export("Fort", large=False)
        _, large = self.export("Fort")
        self.receive(other, small)
        ids = [shot["id"] for shot in self.shots(other)]
        for shot in ids:
            other.screenshot_path(shot).unlink()
        plan = self.receive(other, large)
        self.assertEqual(plan.preview["pictures"], 2)
        self.assertEqual([shot["id"] for shot in self.shots(other)], ids)
        self.assertEqual(self.files(other), self.files(self.lib))
        self.assertFalse(self.plan(other, large).changes)

    def test_a_picture_received_large_comes_back_in_both_sizes(self):
        other = self.library("other")
        _, data = self.export("Fort")
        self.receive(other, data)
        ids, expected = [shot["id"] for shot in self.shots(other)], self.files(other)
        for sizes in (("gr",), ("480",), ("gr", "480")):
            with self.subTest(lost=sizes):
                for shot in ids:
                    for size in sizes:
                        other.screenshot_path(shot, size).unlink()
                self.assertEqual(self.receive(other, data).preview["pictures"], 2)
                self.assertEqual([shot["id"] for shot in self.shots(other)], ids)
                self.assertEqual(self.files(other), expected)
                self.assertFalse(self.plan(other, data).changes)

    def test_a_folder_picture_comes_large_and_a_small_one_grows(self):
        folder = self.lib.create_folder("map", "Forts")["folder_id"]
        self.lib.move_to_folder([self.keys["Fort"]], folder)
        self.lib.edit_folder(folder, "Forts", cover=self.lib.convert_folder_cover(scene((1920, 1080), 4)))
        own = self.lib.folder_image_path(self.lib.state()["folders"][0]["cover_id"]).read_bytes()
        _, small = self.export("Fort", large=False)
        _, large = self.export("Fort")
        self.assertIn(own, self.manifest(large)[1].values())
        self.assertFalse(self.plan(self.lib, large).changes)
        for first in (small, None):
            with self.subTest(small_before=bool(first)):
                other = self.library("other" if first else "fresh")
                if first:
                    self.receive(other, first)
                    self.assertEqual(max(size_of(other.folder_image_path(other.state()["folders"][0]["cover_id"]).read_bytes())), 480)
                plan = self.receive(other, large)
                self.assertEqual(plan.preview["conflicts"], [])
                self.assertEqual(other.folder_image_path(other.state()["folders"][0]["cover_id"]).read_bytes(), own)
                for data in (large, small):
                    self.assertFalse(self.plan(other, data).changes)
                    self.assertEqual(self.plan(other, data).preview["conflicts"], [])

    def test_two_packs_share_a_label_that_is_no_list(self):
        """Both mark their maps as "Modded". Whoever takes one after the other finds it on all of them."""
        for name, own in (("Fort", "Crazy"), ("Hill", "League")):
            self.lib.label_entries([self.keys[name]], name=own, as_list=True)
        self.lib.label_entries([self.keys["Fort"], self.keys["Hill"]], name="Modded", as_list=False)
        packs = {name: self.export(name, pack={"name": name})[1] for name in ("Fort", "Hill")}
        singles = {name: self.export(name)[1] for name in packs}

        def labels(library):
            state = library.state()
            names = {label["id"]: (label["name"], label["as_list"]) for label in state["labels"]}
            return {entry["metadata"]["name"]: {names[key] for key in entry["label_ids"]} for entry in state["entries"]}
        expected = {"Fort": {("Crazy", True), ("Modded", False)}, "Hill": {("League", True), ("Modded", False)}}
        for number, order in enumerate(((packs["Fort"], packs["Hill"]), (packs["Hill"], packs["Fort"]), (singles["Fort"], packs["Hill"]), (singles["Hill"], *packs.values()))):
            with self.subTest(order=number):
                other = self.library(f"order-{number}")
                for data in order:
                    plan = self.receive(other, data)
                self.assertEqual(labels(other), expected)
                self.assertNotIn("label", {conflict["field"] for conflict in plan.preview["conflicts"]})
                self.assertFalse(self.plan(other, order[-1]).changes)
        # A list of one's own with that name stays as it is, and so does a label that somebody took off a map.
        for as_list in (True, False):
            with self.subTest(own_list=as_list):
                other = self.library(f"own-{as_list}")
                self.receive(other, self.export("Fort", labels=False)[1])
                self.receive(other, self.export("Mode", labels=False)[1])
                fort = next(entry["id"] for entry in other.state()["entries"] if entry["metadata"]["name"] == "Fort")
                other.label_entries([fort], name="Modded", as_list=as_list)
                if not as_list:
                    other.label_entries([fort], remove=[other.state()["labels"][0]["id"]])
                plan = self.receive(other, packs["Hill"])
                self.assertEqual(labels(other)["Hill"], {("League", True)} if as_list else expected["Hill"])
                self.assertEqual(labels(other)["Fort"], {("Modded", True)} if as_list else set())
                self.assertEqual(("Modded", "label") in {(c["name"], c["field"]) for c in plan.preview["conflicts"]}, as_list)

    def test_the_same_edition_of_a_pack_brings_the_large_pictures(self):
        small, first = self.export("Fort", "Mode", large=False, pack={"name": "Set"})
        small.project.commit(self.lib, str(self.lib.archive))
        own, = self.lib.state()["packs"]
        again = {"name": "Set", "id": own["id"], "version": 1}
        package, second = self.export("Fort", "Mode", pack=again)
        self.assertEqual((package.preview["pack"]["status"], package.preview["pack"]["version"], package.preview["format"]), ("same", 1, 6))
        other = self.library("other")
        self.receive(other, first)
        plan = self.plan(other, second)
        self.assertEqual((plan.preview["pack"]["status"], plan.preview["enlarged"]), ("same", 2))
        plan.apply()
        self.assertEqual(self.files(other), self.files(self.lib))
        package, third = self.export("Fort", "Hill", pack=again)
        self.assertEqual(package.preview["pack"]["version"], 2)
        manifest, _ = self.manifest(third)
        self.assertEqual(manifest["format"], 6)
        self.assertIn("named", manifest["pack"]["history"][0])
        plan = self.plan(other, third)
        self.assertEqual(plan.preview["pack"]["status"], "update")
        plan.apply(confirm_pack=True)
        self.assertEqual([v["version"] for v in other.state()["packs"][0]["versions"]], [2, 1])

    def test_a_failed_import_leaves_the_small_pictures(self):
        from whfm.importing import Staging
        other = self.library("other")
        self.receive(other, self.export("Fort", large=False)[1])
        before, files = self.snapshot(other.archive), self.files(other)
        plan = self.plan(other, self.export("Fort")[1])
        with patch.object(Staging, "verify_archive", side_effect=OSError("stopped")), self.assertRaises(OSError):
            plan.apply()
        self.assertEqual(self.files(other), files)
        self.assertEqual(self.snapshot(other.archive), before)
        self.receive(other, self.export("Fort")[1])
        self.assertEqual(self.files(other), self.files(self.lib))

    def test_who_passes_a_received_small_picture_on_is_told(self):
        other = self.library("other")
        self.receive(other, self.export("Fort", "Hill", large=False)[1])
        hill = next(entry["id"] for entry in other.state()["entries"] if entry["metadata"]["name"] == "Hill")
        other.add_screenshot(hill, "preview.webp", scene((320, 180), 6))  # small, but all there is of one's own
        # Smaller than the small size from the start: whoever sent it had no larger one.
        self.lib.add_screenshot(self.keys["Mode"], "tiny.png", scene((400, 225), 5))
        self.receive(other, self.export("Mode")[1])
        self.assertNotIn("small_only", self.export("Mode", library=other)[0].preview)
        package, data = self.export("Fort", "Hill", library=other)
        self.assertEqual(package.preview["small_only"], ["Fort", "Fort"])
        self.assertEqual((package.preview["pictures"], self.manifest(data)[0]["format"]), (3, 1))
        self.assertNotIn("small_only", self.export("Fort", library=other, large=False)[0].preview)
        self.receive(other, self.export("Fort")[1])
        self.assertNotIn("small_only", self.export("Fort", library=other)[0].preview)

    def test_labels_from_the_gallery_join_those_in_the_package(self):
        self.lib.label_entries([self.keys["Mode"]], name="Fun", as_list=True)
        self.lib.label_entries([self.keys["Mode"]], name="Note", as_list=False)
        _, data = self.export("Mode")
        for extra, expected in (({"name": "OG", "as_list": True}, {("Fun", True), ("Note", False), ("OG", True)}),
                                ({"name": "fun", "as_list": False}, {("Fun", True), ("Note", False)})):
            with self.subTest(extra=extra["name"]):
                other = self.library("with-" + extra["name"])
                plan = Import(other, str(other.archive), data, gallery_label=extra)
                self.addCleanup(plan.close)
                self.assertEqual(plan.preview["gallery_label"]["name"].casefold(), extra["name"].casefold())
                state = plan.apply()
                self.assertEqual({(label["name"], label["as_list"]) for label in state["labels"]}, expected)
                self.assertEqual(len(state["entries"][0]["label_ids"]), len(expected))

    def test_a_large_view_that_is_none_is_left_out(self):
        """No larger than the small one, or of another shape: then the small picture is all there is."""
        folder = self.lib.create_folder("map", "Forts")["folder_id"]
        self.lib.move_to_folder([self.keys["Fort"]], folder)
        self.lib.edit_folder(folder, "Forts", cover=self.lib.convert_folder_cover(scene((1920, 1080), 4)))
        cover = self.lib.folder_image_path(self.lib.state()["folders"][0]["cover_id"])
        before = self.snapshot(self.lib.archive)
        _, data = self.export("Fort")
        manifest, _ = self.manifest(data)
        self.assertEqual(len(manifest["large"]), 3)
        for name, size in (("smaller", (64, 36)), ("as large", (480, 270)), ("square", (1000, 1000)), ("upright", (1080, 1920))):
            with self.subTest(name):
                def replace(manifest, files):
                    for target in manifest["large"].values():
                        files[target] = webp(size, 9)
                        manifest["files"][target] = self.facts(files[target])
                steps = []
                other = self.library(name)
                plan = Import(other, str(other.archive), self.changed(data, replace), lambda count, total: steps.append((count, total)))
                self.addCleanup(plan.close)
                self.assertEqual(steps[-1], (12, 12))
                plan.apply()
                self.assertEqual([size_of(large) for large, _ in self.files(other)], [(480, 270)] * 2)
                self.assertFalse(self.plan(self.lib, self.changed(data, replace)).changes)
        self.assertEqual(self.snapshot(self.lib.archive), before)
        self.assertTrue(cover.is_file())

    def test_a_narrow_picture_with_one_file_for_every_size_comes_back_whole(self):
        for seed in (6, 7):
            self.lib.add_screenshot(self.keys["Hill"], f"{seed}.png", scene((450, 1200), seed))
        own = [large for large, small in self.files(self.lib, "Hill") if large == small]
        self.assertEqual([size_of(data) for data in own], [(450, 1200)] * 2)
        _, data = self.export("Hill")
        self.assertFalse(self.plan(self.lib, data).changes)
        gone, broken = (self.lib.screenshot_path(shot["id"]) for shot in self.shots(self.lib, "Hill"))
        gone.unlink()
        broken.write_bytes(own[1][:900])
        plan = self.receive(self.lib, data)
        self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"], plan.preview["kept"]), (2, 2, [str(broken)]))
        self.assertEqual([(large, size_of(small)) for large, small in self.files(self.lib, "Hill")], [(own[0], (180, 480)), (own[1], (180, 480))])
        self.assertFalse(self.plan(self.lib, data).changes)

    def test_a_folder_picture_and_color_come_into_an_empty_folder_and_a_lost_one_comes_back(self):
        folder = self.lib.create_folder("map", "Forts", color="green")["folder_id"]
        self.lib.move_to_folder([self.keys["Fort"]], folder)
        self.lib.edit_folder(folder, "Forts", color="green", cover=self.lib.convert_folder_cover(scene((1920, 1080), 4)))
        own = self.lib.folder_image_path(self.lib.state()["folders"][0]["cover_id"]).read_bytes()
        _, plain = self.export("Fort")
        _, pack = self.export("Fort", "Hill", pack={"name": "Set"})
        picture = lambda lib: lib.folder_image_path(lib.state()["folders"][0]["cover_id"])
        for name, data in (("data", plain), ("pack", pack)):
            with self.subTest(name):
                other = self.library("empty-" + name)
                other.create_folder("map", "Forts")
                self.receive(other, data)
                self.assertEqual((other.state()["folders"][0]["color"], picture(other).read_bytes()), ("green", own))
                picture(other).unlink()
                plan = self.receive(other, plain)
                self.assertEqual((plan.preview["pictures"], plan.preview["enlarged"], plan.preview["conflicts"]), (1, 0, []))
                self.assertEqual(picture(other).read_bytes(), own)
                self.assertFalse(self.plan(other, plain).changes)
        # A folder with maps keeps what it has, also from a pack.
        other = self.library("filled")
        self.receive(other, self.export("Fort", pictures=False)[1])
        self.assertIsNone(other.state()["folders"][0]["cover_id"])
        folder = other.state()["folders"][0]["id"]
        other.edit_folder(folder, "Forts", color="blue", cover=other.convert_folder_cover(scene((800, 450), 7)))
        mine = picture(other).read_bytes()
        self.receive(other, pack)
        self.assertEqual((other.state()["folders"][0]["color"], picture(other).read_bytes()), ("blue", mine))

    def test_the_progress_of_an_edition_already_there_reaches_its_end(self):
        folder = self.lib.create_folder("map", "Forts")["folder_id"]
        self.lib.move_to_folder([self.keys["Fort"]], folder)
        self.lib.edit_folder(folder, "Forts", cover=self.lib.convert_folder_cover(scene((1920, 1080), 4)))
        _, data = self.export("Fort", pack={"name": "Set"})
        other = self.library("other")
        for status in ("new", "same"):
            steps = []
            plan = Import(other, str(other.archive), data, lambda count, total: steps.append((count, total)))
            self.addCleanup(plan.close)
            self.assertEqual((plan.preview["pack"]["status"], steps[-1]), (status, (12, 12)))
            self.assertEqual([count for count, _ in steps], sorted(count for count, _ in steps))
            plan.apply()
            self.assertEqual(steps[-1][0], steps[-1][1])

    def test_a_picture_that_contradicts_its_checksum_is_not_indexed(self):
        shot = self.shots(self.lib)[0]
        small = self.lib.screenshot_path(shot["id"], "480")
        with self.lib.db() as db:
            db.execute("DELETE FROM screenshot_thumbnails WHERE shot_id=?", (shot["id"],))
        good = small.read_bytes()
        for data, expected in ((webp((480, 270), 9), 0), (good, 1)):
            small.write_bytes(data)
            self.lib.index_thumbnails()
            with self.lib.db() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM screenshot_thumbnails WHERE shot_id=?", (shot["id"],)).fetchone()[0], expected)

    def test_wrong_packages_are_refused(self):
        _, data = self.export("Fort")
        tiny, huge = webp((300, 200), 8), webp((2561, 20), 8)
        exif = Image.Exif()
        exif[0x010E] = "remark"
        marked = webp((1920, 1080), 8, exif=exif)

        def add(raw, link=None):
            def edit(manifest, files):
                files["pictures/9.webp"] = raw
                manifest["files"]["pictures/9.webp"] = self.facts(raw)
                if link:
                    manifest["large"][link] = "pictures/9.webp"
                    for name in {"pictures/2.webp", "pictures/4.webp"} - set(manifest["large"].values()):
                        del files[name], manifest["files"][name]
            return edit

        def put(key, value):
            return lambda manifest, files: manifest["large"].update({key: value})

        wrong = {
            "no mapping": lambda m, f: m.pop("large"),
            "a list": lambda m, f: m.update(large=[]),
            "unknown target": put("pictures/1.webp", "pictures/7.webp"),
            "no text": put("pictures/1.webp", 2),
            "an original": put("pictures/1.webp", "files/1.mvar"),
            "unknown small one": put("pictures/8.webp", "pictures/2.webp"),
            "the same twice": put("pictures/1.webp", "pictures/4.webp"),
            "itself": put("pictures/1.webp", "pictures/1.webp"),
            "a small one": put("pictures/1.webp", "pictures/3.webp"),
            "unused picture": add(tiny),
            "too wide": add(huge, "pictures/1.webp"),
            "with metadata": add(marked, "pictures/1.webp"),
            "no picture": add(b"RIFF nothing", "pictures/1.webp"),
            "an older number": lambda m, f: m.update(format=3),
            "no history but named": lambda m, f: m.update(pack={}),
        }
        manifest, _ = self.manifest(data)
        self.assertEqual(manifest["large"], {"pictures/1.webp": "pictures/2.webp", "pictures/3.webp": "pictures/4.webp"})
        self.plan(self.library("whole"), self.changed(data, lambda m, f: None)).close()
        self.plan(self.library("replaced"), self.changed(data, add(webp((2560, 1440), 8), "pictures/1.webp"))).close()
        other = self.library("other")
        for name, edit in wrong.items():
            with self.subTest(name), self.assertRaisesRegex(LibraryError, "import_invalid"):
                self.plan(other, self.changed(data, edit))
        with self.assertRaisesRegex(LibraryError, "import_newer"):
            self.plan(other, self.changed(data, lambda m, f: m.update(format=7)))

    def test_older_formats_keep_their_limits(self):
        _, data = self.export("Fort", large=False)
        other = self.library("other")
        noise = BytesIO()
        Image.frombytes("RGB", (1920, 1400), random.Random(3).randbytes(1920 * 1400 * 3)).save(noise, "WEBP", quality=100)

        def replace(raw):
            def edit(manifest, files):
                files["pictures/1.webp"] = raw
                manifest["files"]["pictures/1.webp"] = self.facts(raw)
            return edit
        for raw, error in ((webp((481, 270), 3), "import_invalid"), (noise.getvalue(), "share_size")):
            with self.assertRaisesRegex(LibraryError, error):
                self.plan(other, self.changed(data, replace(raw)))
        # A small picture stays small in the new format as well.
        _, large = self.export("Fort")
        for raw, error in ((webp((481, 270), 3), "import_invalid"), (noise.getvalue(), "share_size")):
            with self.assertRaisesRegex(LibraryError, error):
                self.plan(other, self.changed(large, replace(raw)))

    def test_labels_of_game_types_need_the_new_format(self):
        _, data = self.export("Mode")
        edit = lambda number, **more: lambda m, f: m.update(format=number, labels=[{"name": "Fun", "entries": [1]}], **more)
        with self.assertRaisesRegex(LibraryError, "import_invalid"):
            self.plan(self.library("old"), self.changed(data, edit(3)))
        self.receive(self.library("new"), self.changed(data, edit(6, large={})))

    def test_folder_picture_estimate_uses_the_long_edge_and_does_not_count_missing_files(self):
        folder = self.lib.create_folder("map", "Forts")["folder_id"]
        for cover in (webp((300, 240), lossless=True), webp((270, 960)), webp((650, 400), exif=b"test")):
            saved = self.lib.edit_folder(folder, "Forts", cover=cover)["folders"][0]
            edge = max(size_of(cover))
            expected = {"480": len(cover)} if edge <= 480 else {"480": round(len(cover) * 480 / edge), "gr": len(cover)}
            self.assertEqual(saved["cover_bytes"], expected)
            self.lib.folder_image_path(saved["cover_id"]).unlink()
            refreshed = self.lib.state()["folders"][0]
            self.assertEqual(refreshed["cover_bytes"], {})
            self.assertEqual(refreshed["revision"], saved["revision"])

    def test_the_state_names_the_size_of_both_files(self):
        for shot, (large, small) in zip(self.shots(self.lib), self.files(self.lib), strict=True):
            self.assertEqual(shot["bytes"], {"gr": len(large), "480": len(small)})
        self.lib.screenshot_path(self.shots(self.lib)[0]["id"]).unlink()
        self.assertEqual(set(self.shots(self.lib)[0]["bytes"]), {"480"})


if __name__ == "__main__":
    unittest.main()
