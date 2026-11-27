import io
import os
import re
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import common
import label_local
import media
import pipeline
import plan
import safety
from tests import helpers

PROTOCOL = re.compile(r"PHASE (scan|library|label|compare|plan)|PROGRESS \d+ \d+")


class TravelClip(label_local.FakeClip):
    """FakeClip, except that every picture looks exactly like the "travel" prompts."""

    def image_embeds(self, images):
        travel = next(cat for cat in common.categories() if cat["key"] == "travel")
        row = label_local._unit(self.text_embeds(label_local.prompts_for(travel)).mean(axis=0))
        return np.stack([row] * len(images))


def shapes() -> Image.Image:
    """Many sharp-edged rectangles on grey: detailed enough to be judged for blur."""
    im = Image.new("L", (640, 480), 128)
    draw = ImageDraw.Draw(im)
    rng = np.random.default_rng(0)
    for number in range(40):
        x, y = int(rng.integers(0, 600)), int(rng.integers(0, 440))
        width, height = int(rng.integers(20, 90)), int(rng.integers(20, 90))
        draw.rectangle((x, y, x + width, y + height), fill=(0, 255)[number % 2])
    return im


def project_state() -> dict:
    """(size, mtime) of every file in the project outside .git."""
    found = {}
    for folder, names, files in os.walk(common.ROOT):
        names[:] = [n for n in names if not (folder == str(common.ROOT) and n == ".git")]
        for name in files:
            path = os.path.join(folder, name)
            st = os.stat(path)
            found[path] = (st.st_size, st.st_mtime_ns)
    return found


def make_video(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=duration=2:size=320x240:rate=5", "-pix_fmt", "yuv420p", str(path)],
                   check=True, capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)


class PipelineCase(helpers.TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "Pictures"
        self.lib = self.tmp / "Pictures (sorted)"
        s = self.src
        helpers.make_photo(s / "IMG_0001.jpg", (90, 120, 150), taken="2026:03:14 10:00:00", noise_seed=1)
        (s / "WhatsApp").mkdir()
        shutil.copyfile(s / "IMG_0001.jpg", s / "WhatsApp" / "IMG_0001.jpg")  # an exact copy
        helpers.make_photo(s / "burst" / "IMG_0002.jpg", (40, 160, 60), size=(1280, 960),
                           taken="2026:04:02 12:00:00", noise_seed=5)
        helpers.make_photo(s / "burst" / "IMG_0003.jpg", (40, 160, 60), size=(640, 480),
                           taken="2026:04:02 12:00:10", noise_seed=5)
        shapes().filter(ImageFilter.GaussianBlur(4)).save(s / "soft.jpg")
        make_video(s / "clip.mp4")
        (s / "broken.jpg").write_bytes(b"this is not a picture")
        helpers.make_photo(self.lib / "Pets and animals" / "2025-01" / "old.jpg", (200, 60, 60), noise_seed=3)
        shutil.copyfile(self.lib / "Pets and animals" / "2025-01" / "old.jpg", s / "old.jpg")


class PipelineTest(PipelineCase):
    def test_pipeline_with_fake_clip(self):
        before_src, before_lib = helpers.snapshot(self.src), helpers.snapshot(self.lib)
        before_project = project_state()
        lines, saved = [], []
        real_save = common.save

        def save(path, obj):
            if Path(path).name == "labels.json":
                saved.append(obj)
            real_save(path, obj)

        with mock.patch.object(common, "save", side_effect=save):
            result = pipeline.run(str(self.src), str(self.lib), clip=TravelClip(), progress=lines.append,
                                  roots=[])
        current = common.data_root() / "current"
        self.assertEqual(result, common.load(current / "plan.json"))
        self.assertRegex(result["run"], r"^\d{8}-\d{6}-[0-9a-f]{4}$")

        def item_of(name):
            return next(i for i in result["items"] if Path(i["files"][0]["src"]).relative_to(self.src).as_posix() == name)

        expect = {"IMG_0001.jpg": ("Travel and nature\\2026-03", "category"),
                  "WhatsApp/IMG_0001.jpg": (plan.REVIEW["_duplicates"], "exact"),
                  "burst/IMG_0002.jpg": ("Travel and nature\\2026-04", "category"),
                  "burst/IMG_0003.jpg": (plan.REVIEW["_duplicates"], "similar"),
                  "soft.jpg": (plan.REVIEW["_blurry"], "blurry"),
                  "old.jpg": (plan.REVIEW["_duplicates"], "exact")}
        for name, (folder, reason) in expect.items():
            self.assertEqual((item_of(name)["folder"], item_of(name)["reason"]), (folder, reason), name)
        self.assertEqual(item_of("WhatsApp/IMG_0001.jpg")["kept"], str(self.src / "IMG_0001.jpg"))
        self.assertEqual(item_of("old.jpg")["kept"], str(self.lib / "Pets and animals" / "2025-01" / "old.jpg"))
        self.assertIsNone(item_of("old.jpg")["kept_id"])
        self.assertEqual(item_of("burst/IMG_0003.jpg")["kept_id"], item_of("burst/IMG_0002.jpg")["id"])
        video = item_of("clip.mp4")
        self.assertTrue(video["folder"].endswith("\\Unknown date"))
        self.assertEqual(result["left"], [{"path": str(self.src / "broken.jpg"), "reason": "couldn't open"}])
        summary = plan.summary(result)
        self.assertEqual((summary["exact"], summary["similar"], summary["blurry"], summary["left"]), (2, 1, 1, 1))

        inventory = common.load(current / "inventory.json")
        self.assertEqual(set(inventory), {"files", "skipped", "online_only"})
        by_path = {r["path"]: r["id"] for r in inventory["files"]}
        for item in result["items"]:
            self.assertEqual(by_path[item["files"][0]["src"]], item["id"])
        groups = common.load(current / "groups.json")
        self.assertEqual(sorted(g["type"] for g in groups), ["exact", "exact", "similar"])

        labels = common.load(current / "labels.json")
        self.assertEqual(labels, plan.card_keys(result))
        copy_id = str(item_of("WhatsApp/IMG_0001.jpg")["id"])
        self.assertEqual(saved[0][copy_id], "_duplicates")
        self.assertGreaterEqual(len(saved), 2)
        self.assertEqual(labels[str(item_of("soft.jpg")["id"])], "_blurry")
        self.assertEqual(labels[str(item_of("burst/IMG_0003.jpg")["id"])], "_duplicates")

        phases = [line for line in lines if line.startswith("PHASE ")]
        self.assertEqual(phases, ["PHASE scan", "PHASE library", "PHASE label", "PHASE compare", "PHASE plan"])
        for line in lines:
            self.assertRegex(line, PROTOCOL)
        self.assertEqual(helpers.snapshot(self.src), before_src)
        self.assertEqual(helpers.snapshot(self.lib), before_lib)
        self.assertEqual(project_state(), before_project)

    def test_rerun_wipes_current(self):
        stale = common.data_root() / "current" / "thumbs" / "99.jpg"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"old")
        pipeline.run(str(self.src), str(self.lib), limit=2, clip=TravelClip(), progress=lambda line: None, roots=[])
        self.assertFalse(stale.exists())
        self.assertEqual(len(common.load(common.data_root() / "current" / "inventory.json")["files"]), 2)

    def test_refused_pair_writes_nothing(self):
        with self.assertRaises(safety.Refused):
            pipeline.run(str(self.src), str(self.src / "inside"), clip=TravelClip(), progress=lambda line: None,
                         roots=[])
        self.assertFalse((common.data_root() / "current").exists())


class KeptCopyPipelineTest(helpers.TempCase):
    def test_kept_copies_and_live_videos_are_not_set_aside(self):
        src, lib = self.tmp / "Pictures", self.tmp / "Pictures (sorted)"
        (src / "WhatsApp").mkdir(parents=True)
        shapes().filter(ImageFilter.GaussianBlur(4)).save(src / "soft.jpg")
        shutil.copyfile(src / "soft.jpg", src / "WhatsApp" / "soft.jpg")  # the blurry shot's copy
        helpers.make_photo(src / "IMG_0002.jpg", (40, 160, 60), size=(1280, 960), taken="2026:04:02 12:00:00",
                           noise_seed=5)
        helpers.make_photo(src / "IMG_0003.jpg", (40, 160, 60), size=(640, 480), taken="2026:04:02 12:00:10",
                           noise_seed=5)
        shutil.copyfile(src / "IMG_0003.jpg", src / "WhatsApp" / "IMG_0003.jpg")  # the smaller shot's copy
        helpers.make_photo(src / "phone" / "IMG_0100.jpg", (90, 30, 200), noise_seed=8)
        make_video(src / "phone" / "IMG_0100.mov")  # 2 s: a Live Photo's video
        shutil.copyfile(src / "phone" / "IMG_0100.jpg", src / "IMG_0100.jpg")  # the still alone, better named
        result = pipeline.run(str(src), str(lib), clip=TravelClip(), progress=lambda line: None, roots=[])

        def item_of(name):
            return next((i for i in result["items"]
                         if Path(i["files"][0]["src"]).relative_to(src).as_posix() == name), None)

        expect = {"soft.jpg": "category", "WhatsApp/soft.jpg": "exact",
                  "IMG_0002.jpg": "category", "IMG_0003.jpg": "category", "WhatsApp/IMG_0003.jpg": "exact",
                  "phone/IMG_0100.jpg": "category", "IMG_0100.jpg": "exact"}
        self.assertEqual({name: item_of(name)["reason"] for name in expect}, expect)
        self.assertEqual([f["role"] for f in item_of("phone/IMG_0100.jpg")["files"]], ["main", "companion"])
        self.assertEqual(item_of("IMG_0100.jpg")["kept"], str(src / "phone" / "IMG_0100.jpg"))
        groups = common.load(common.data_root() / "current" / "groups.json")
        kept = {g["keep"] for g in groups if g["type"] == "exact"}
        set_aside = {d for g in groups for d in g["dupes"]}
        self.assertFalse(kept & set_aside, groups)


def live_pair(folder: Path, size: str, blurred: bool = False):
    """A Live Photo: one still (always the same bytes) and a 2 s video whose bytes depend on size."""
    folder.mkdir(parents=True, exist_ok=True)
    if blurred:
        shapes().filter(ImageFilter.GaussianBlur(4)).save(folder / "IMG_0100.jpg")
    else:
        helpers.make_photo(folder / "IMG_0100.jpg", (90, 30, 200), noise_seed=8)
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", f"testsrc=duration=2:size={size}:rate=5", "-pix_fmt", "yuv420p", str(folder / "IMG_0100.mov")],
                   check=True, capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)


class LiveVideoPipelineTest(helpers.TempCase):
    def sort(self, src, lib):
        result = pipeline.run(str(src), str(lib), clip=TravelClip(), progress=lambda line: None, roots=[])
        return {Path(i["files"][0]["src"]).relative_to(src).as_posix(): i for i in result["items"]}

    def assert_filed_with_video(self, item, name):
        self.assertEqual(item["reason"], "category", name)
        self.assertNotIn(item["folder"], plan.REVIEW.values(), name)
        self.assertEqual([f["role"] for f in item["files"]], ["main", "companion"], name)

    def test_unique_live_videos_never_reach_review(self):
        for case in ("two live copies", "and a plain copy", "still already sorted", "blurred still"):
            with self.subTest(case):
                src, lib = self.tmp / case / "Pictures", self.tmp / case / "Pictures (sorted)"
                live_pair(src / "phone", "320x240", blurred=case == "blurred still")
                live_pair(src / "other", "160x120", blurred=case == "blurred still")
                if case == "and a plain copy":
                    shutil.copyfile(src / "phone" / "IMG_0100.jpg", src / "IMG_0100.jpg")
                if case == "still already sorted":
                    helpers.make_photo(lib / "Travel and nature" / "Unknown date" / "IMG_0100.jpg", (90, 30, 200),
                                       noise_seed=8)
                items = self.sort(src, lib)
                for name in ("phone/IMG_0100.jpg", "other/IMG_0100.jpg"):
                    self.assert_filed_with_video(items[name], name)
                if case == "and a plain copy":
                    self.assertEqual(items["IMG_0100.jpg"]["reason"], "exact")
                groups = common.load(common.data_root() / "current" / "groups.json")
                set_aside = {d for g in groups for d in g["dupes"]}
                self.assertFalse(set_aside & {items[n]["id"] for n in ("phone/IMG_0100.jpg", "other/IMG_0100.jpg")})

    def test_a_kept_shot_keeps_its_blur_exemption(self):
        # The larger shot keeps the smaller one as a similar shot; the smaller one is itself the kept
        # copy of an exact duplicate, so it leaves that group, which is then empty.
        src = self.tmp / "Pictures"
        (src / "WhatsApp").mkdir(parents=True)
        scene = shapes()
        scene.resize((1280, 960), Image.Resampling.NEAREST).filter(ImageFilter.GaussianBlur(8)).save(src / "big.jpg")
        scene.filter(ImageFilter.GaussianBlur(4)).save(src / "small.jpg")
        shutil.copyfile(src / "small.jpg", src / "WhatsApp" / "small.jpg")
        items = self.sort(src, self.tmp / "Pictures (sorted)")
        self.assertEqual({name: items[name]["reason"] for name in ("big.jpg", "small.jpg", "WhatsApp/small.jpg")},
                         {"big.jpg": "category", "small.jpg": "category", "WhatsApp/small.jpg": "exact"})


class CliTest(PipelineCase):
    def cli(self, *arguments, **env):
        script = str(common.ROOT / "scripts" / "pipeline.py")
        return subprocess.run([sys.executable, "-B", script, *arguments], cwd=self.tmp, capture_output=True,
                              text=True, encoding="utf-8", timeout=300,
                              env={**os.environ, "PHOTOSORTER_FAKE_CLIP": "1", **env})

    def test_cli_prints_only_protocol_lines(self):
        before_project = project_state()
        done = self.cli("--source", str(self.src), "--library", str(self.lib), "--limit", "3")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, PROTOCOL)
        self.assertEqual(lines[0], "PHASE scan")
        built = common.load(common.data_root() / "current" / "plan.json")
        self.assertEqual(len(built["items"]) + len(built["left"]), 3)
        self.assertEqual(project_state(), before_project)

    def test_cli_refusal_is_one_error_line(self):
        done = self.cli("--source", str(self.tmp / "missing"), "--library", str(self.lib))
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(len(done.stdout.splitlines()), 1, done.stdout)
        self.assertTrue(done.stdout.startswith("ERROR "), done.stdout)
        self.assertNotIn("Traceback", done.stdout + done.stderr)

    def test_main_turns_any_failure_into_one_line(self):
        for error in (OSError(362, "The cloud\nfile provider is not running"), RuntimeError("boom")):
            out = io.StringIO()
            with mock.patch.object(pipeline, "run", side_effect=error), redirect_stdout(out):
                code = pipeline.main(["--source", str(self.src), "--library", str(self.lib)])
            self.assertNotEqual(code, 0)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), 1, lines)
            self.assertTrue(lines[0].startswith("ERROR "))
