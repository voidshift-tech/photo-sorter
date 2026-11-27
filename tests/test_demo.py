import os
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import blur
import common
import dates
import demo
import dupes
import media
import safety
import scan
from tests import helpers

BURST = [f"Camera/IMG_200{n}.jpg" for n in (1, 2, 3)]
BLURRED = [f"Camera/IMG_210{n}.jpg" for n in (1, 2, 3)]
SIDECAR_PHOTO = "Google Photos/Beach day.jpg"
LIVE_STILL, LIVE_VIDEO = "iPhone/IMG_3001.heic", "iPhone/IMG_3001.mov"
CORRUPT = "Downloads/damaged.jpg"
NON_ENGLISH = {"Семья/Дача.jpg", "Семья/海辺の散歩.jpg", "Семья/पहाड़.jpg"}


class RefusalTest(helpers.TempCase):
    def test_refuses_non_empty(self):
        folder = self.tmp / "full"
        folder.mkdir()
        (folder / "keep.txt").write_text("mine", encoding="utf-8")
        before = helpers.snapshot(folder)
        with self.assertRaises(safety.Refused):
            demo.make(folder)
        self.assertEqual(helpers.snapshot(folder), before)
        self.assertEqual([p.name for p in folder.iterdir()], ["keep.txt"])

    def test_refuses_a_folder_holding_only_an_empty_folder(self):
        folder = self.tmp / "full"
        (folder / "inner").mkdir(parents=True)
        with self.assertRaises(safety.Refused):
            demo.make(folder)
        self.assertEqual([p.name for p in folder.rglob("*")], ["inner"])

    def test_refuses_a_file(self):
        path = self.tmp / "notes.txt"
        path.write_text("mine", encoding="utf-8")
        with self.assertRaises(safety.Refused):
            demo.make(path)
        self.assertEqual(path.read_text(encoding="utf-8"), "mine")

    def test_refuses_inside_the_project(self):
        project = self.tmp / "project"  # stands in for the real one, so a failure writes nothing there
        project.mkdir()
        with mock.patch.object(common, "ROOT", project):
            for target in (project, project / "samples", project / "a" / "b", Path(str(project).upper()) / "c",
                           self.tmp / "elsewhere" / ".." / "project" / "d"):
                with self.subTest(target=str(target)), self.assertRaises(safety.Refused):
                    demo.make(target)
        self.assertEqual(list(project.iterdir()), [])

    def test_refuses_fewer_than_one_picture_per_folder(self):
        folder = self.tmp / "samples"
        with self.assertRaises(ValueError):
            demo.make(folder, per_folder=0)
        self.assertFalse(folder.exists())


class MakeTest(helpers.TempCase):
    def test_makes_each_kind(self):
        folder = self.tmp / "new" / "samples"
        counts = demo.make(folder, per_folder=2)
        names = set(helpers.snapshot(folder))
        self.assertEqual(counts, {"drawn": 18, "non_english": 3, "whatsapp": 3, "exact_duplicates": 3, "burst": 3,
                                  "blurred": 3, "screenshots": 2, "videos": 6, "sidecars": 1, "live_pairs": 1,
                                  "corrupt": 1, "files": len(names)})
        # Every file is one of the kinds counted; a sidecar and a Live Photo are two files each.
        self.assertEqual(len(names), sum(counts.values()) - counts["files"] + 2)
        for name in (*BURST, *BLURRED, SIDECAR_PHOTO, SIDECAR_PHOTO + ".json", LIVE_STILL, LIVE_VIDEO, CORRUPT,
                     *NON_ENGLISH):
            self.assertIn(name, names)
        by_folder = Counter(name.split("/")[0] for name in names)
        self.assertGreaterEqual(len(by_folder), 6)
        self.assertEqual(by_folder["WhatsApp Images"], 3)
        self.assertEqual(by_folder["Screenshots"], 2)
        self.assertEqual(by_folder["Videos"], 6)
        self.assertEqual(sum(name.endswith(".png") for name in names), 2)
        for name in names:
            if name.startswith("WhatsApp Images/"):
                self.assertRegex(name, r"/IMG-2026\d{4}-WA\d{4}\.jpg$")

    def test_an_empty_folder_is_used(self):
        folder = self.tmp / "empty"
        folder.mkdir()
        counts = demo.make(folder, per_folder=1)
        self.assertEqual(len(helpers.snapshot(folder)), counts["files"])

    def test_command_line(self):
        folder = self.tmp / "samples"
        command = [sys.executable, "-B", str(common.ROOT / "scripts" / "demo.py"), str(folder)]

        def run():
            return subprocess.run(command, capture_output=True, encoding="utf-8", timeout=300,
                                  creationflags=subprocess.CREATE_NO_WINDOW)

        first = run()
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("drawn: 108", first.stdout)  # 12 to a folder unless told otherwise
        self.assertIn("exact duplicates: 3", first.stdout)
        before = helpers.snapshot(folder)
        second = run()
        self.assertEqual(second.returncode, 1)
        self.assertIn("not empty", second.stderr)
        self.assertNotIn("Traceback", second.stderr)
        self.assertEqual(helpers.snapshot(folder), before)


class ScannedSamplesTest(unittest.TestCase):
    """The default sample folder, scanned once, then judged as a sort would with a made-up labelling."""

    seed = 7  # what make uses unless told otherwise

    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        tmp = Path(scratch.name).resolve()
        env = mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(tmp / "data")})
        env.start()
        cls.addClassCleanup(env.stop)
        source = tmp / "samples"
        cls.counts = demo.make(source, seed=cls.seed)
        cls.scanned = scan.scan(str(source), tmp / "out", roots=[])
        cls.by_name = {Path(r["path"]).relative_to(source).as_posix(): r for r in cls.scanned["files"]}
        cls.names = {r["id"]: name for name, r in cls.by_name.items()}
        cls.records = [r for r in cls.scanned["files"] if r["companion_of"] is None]
        cls.labels = {str(r["id"]): {"key": "travel"} for r in cls.records}  # nothing is exempt
        cls.taken = {r["id"]: dates.capture_date(r) for r in cls.records}
        cls.exact = dupes.keep_live_videos(dupes.exact_groups(cls.records, []), cls.scanned["files"], [])
        cls.exact_ids = {d for g in cls.exact for d in g["dupes"]}
        found = dupes.similar_groups(cls.records, cls.labels, cls.taken, exclude=cls.exact_ids)
        cls.similar = dupes.without(found, {g["keep"] for g in cls.exact})

    def named(self, groups) -> dict[str, list[str]]:
        """Kept name -> the names set aside for it."""
        return {self.names[g["keep"]]: sorted(self.names[d] for d in g["dupes"]) for g in groups}

    def under(self, folder) -> list[str]:
        return sorted(name for name in self.by_name if name.startswith(folder + "/"))

    def test_every_file_is_read_and_only_the_corrupt_one_fails(self):
        self.assertEqual(self.scanned["skipped"], [])
        self.assertEqual(len(self.by_name), self.counts["files"] - self.counts["sidecars"])
        self.assertEqual([name for name, r in self.by_name.items() if r["error"] is not None], [CORRUPT])
        videos = [r for r in self.by_name.values() if r["kind"] == "video"]
        self.assertEqual(len(videos), 7)
        self.assertTrue(all(r["duration"] > 0 for r in videos))
        self.assertEqual(len({r["sha256"] for r in videos}), 7)

    def test_three_exact_duplicates_keep_the_camera_file(self):
        groups = self.named(self.exact)
        self.assertEqual(len(groups), 3)
        for kept, aside in groups.items():
            self.assertNotIn("Downloads", kept)
            stem = Path(kept).stem
            self.assertEqual(aside, [f"Downloads/{stem} (1).jpg"])

    def test_similar_groups_are_the_burst_and_the_whatsapp_copies(self):
        groups = self.named(self.similar)
        burst = [(kept, aside) for kept, aside in groups.items() if kept in BURST]
        self.assertEqual(len(burst), 1)
        self.assertEqual(sorted([burst[0][0], *burst[0][1]]), BURST)
        copies = {kept: aside for kept, aside in groups.items() if kept not in BURST}
        self.assertEqual(sorted(name for aside in copies.values() for name in aside), self.under("WhatsApp Images"))
        self.assertEqual(len(copies), 3)
        for kept, aside in copies.items():
            original, copy = self.by_name[kept], self.by_name[aside[0]]
            self.assertTrue(kept.startswith(("Camera/", "Trips/")), kept)
            self.assertGreater(original["w"], copy["w"])
            self.assertEqual(original["w"] * copy["h"], original["h"] * copy["w"])  # the same picture, smaller

    def test_burst_shots_are_alike_and_seconds_apart(self):
        shots = [self.by_name[name] for name in BURST]
        self.assertEqual(len({(r["w"], r["h"]) for r in shots}), 1)
        self.assertEqual(len({r["sha256"] for r in shots}), 3)
        for first in shots:
            for second in shots:
                self.assertLessEqual(media.hamming(first["phash"], second["phash"]), 4)
        times = sorted(self.taken[r["id"]] for r in shots)
        for earlier, later in zip(times, times[1:]):
            self.assertTrue(0 < (later - earlier).total_seconds() <= 5)

    def test_only_the_three_blurred_shots_are_blurry(self):
        flagged = blur.blurry(self.records, self.labels, set())
        self.assertEqual(sorted(self.names[i] for i in flagged), BLURRED)
        # A sort leaves out copies, similar shots and the shots kept of them; all three must remain.
        aside = self.exact_ids | {g["keep"] for g in self.exact} | {i for g in self.similar
                                                                  for i in (g["keep"], *g["dupes"])}
        self.assertEqual(blur.blurry(self.records, self.labels, aside), flagged)

    def test_the_live_photo_is_paired_and_no_other_video(self):
        companions = {name: r["companion_of"] for name, r in self.by_name.items() if r["companion_of"] is not None}
        self.assertEqual(companions, {LIVE_VIDEO: self.by_name[LIVE_STILL]["id"]})

    def test_the_sidecar_dates_its_photo(self):
        with_sidecar = [name for name, r in self.by_name.items() if r["sidecars"]]
        self.assertEqual(with_sidecar, [SIDECAR_PHOTO])
        record = self.by_name[SIDECAR_PHOTO]
        self.assertIsNone(record["exif"]["taken"])
        self.assertIsNotNone(record["sidecar_taken"])
        self.assertEqual(dates.month_folder(record), "2026-07")

    def test_whatsapp_copies_are_dated_by_name(self):
        months = []
        for name in self.under("WhatsApp Images"):
            record = self.by_name[name]
            self.assertIsNone(record["exif"]["taken"])
            digits = Path(name).name.split("-")[1]
            self.assertEqual(dates.month_folder(record), f"{digits[:4]}-{digits[4:6]}")
            months.append(dates.month_folder(record))
        self.assertGreater(len(set(months)), 1)

    def test_drawn_photos_have_exif_dates_across_four_months(self):
        drawn = [r for name, r in self.by_name.items()
                 if name.startswith(("Camera/", "Trips/", "Saved/")) and name not in (*BURST, *BLURRED)]
        self.assertEqual(len(drawn), 108)
        self.assertTrue(all(r["exif"]["taken"] for r in drawn))
        self.assertEqual({dates.month_folder(r) for r in drawn},
                         {"2026-05", "2026-06", "2026-07", "2026-08"})

    def test_every_dated_file_falls_in_those_months(self):
        undated = {name for name, r in self.by_name.items() if dates.capture_date(r) is None}
        self.assertEqual({name for name in undated if not name.startswith("Videos/")}, {CORRUPT, LIVE_VIDEO})
        self.assertLessEqual({dates.month_folder(r) for name, r in self.by_name.items() if name not in undated},
                             {"2026-05", "2026-06", "2026-07", "2026-08"})


class OtherSeedSamplesTest(ScannedSamplesTest):
    """Another seed draws other pictures; every case must still come out the same way.

    With this one, a drawing among the first three changes too much when shrunk to be matched again.
    """

    seed = 6


class LookalikeSeedSamplesTest(ScannedSamplesTest):
    """With this seed, drawings under the same flat light look near enough to be grouped by mistake."""

    seed = 10


if __name__ == "__main__":
    unittest.main()
