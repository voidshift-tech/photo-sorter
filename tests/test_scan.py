import ctypes
import errno
import hashlib
import json
import msvcrt
import os
import random
import subprocess
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from PIL import Image

import common
import media
import safety
import scan
from tests import helpers

RECORD_KEYS = {"id", "path", "name", "ext", "kind", "bytes", "mtime_ns", "sha256", "w", "h", "duration",
               "phash", "sharpness", "exif", "creation_time", "sidecar_taken", "sidecars", "companion_of",
               "error"}
NO_EXIF = {"taken": None, "lens": None, "make": None, "model": None}
PLACEHOLDER = (230, 228, 222)
HIDDEN, OFFLINE = 0x2, 0x1000
PARTNER = "partner skipped"


def set_attributes(path, bits):
    kernel32 = ctypes.windll.kernel32
    now = kernel32.GetFileAttributesW(str(path))
    if not kernel32.SetFileAttributesW(str(path), now | bits):
        raise OSError(f"could not set attributes on {path}")


def set_offline(path):
    """Give a generated file one of the attributes that mark a cloud file as not on this computer."""
    set_attributes(path, OFFLINE)


def failing(real, failures):
    """real, except that it raises failures[name] when its first argument is a file of that name."""
    def call(path, *args, **kwargs):
        name = os.path.basename(str(path))
        if name in failures:
            raise failures[name]
        return real(path, *args, **kwargs)

    return call


def tree(folder) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in Path(folder).rglob("*")}


class ScanCase(helpers.TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "source"
        self.src.mkdir()
        self.out = self.tmp / "out"

    def photo(self, name, color=(90, 120, 150), **options) -> Path:
        return helpers.make_photo(self.src / name, color, **options)

    def video(self, name, seconds=2, size="320x240") -> Path:
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", f"testsrc=duration={seconds}:size={size}:rate=5", "-pix_fmt", "yuv420p", str(path)],
                       check=True, capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
        return path

    def write(self, name, data) -> Path:
        path = self.src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def sidecar(self, name, timestamp="1700000000") -> Path:
        return self.write(name, json.dumps({"photoTakenTime": {"timestamp": timestamp}}).encode("utf-8"))

    def lock(self, path):
        """Lock the file's bytes, as a program that has it open can."""
        handle = open(path, "r+b")
        self.addCleanup(handle.close)
        size = os.path.getsize(path)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, size)
        self.addCleanup(msvcrt.locking, handle.fileno(), msvcrt.LK_UNLCK, size)

    def assert_colors(self, result, strongest):
        """Each thumbnail, in id order, is mostly the colour channel expected of its record."""
        for record, channel in zip(result["files"], strongest, strict=True):
            with Image.open(self.out / "thumbs" / f"{record['id']}.jpg") as im:
                pixel = im.getpixel((128, 128))
            self.assertEqual(pixel.index(max(pixel)), channel)

    def run_scan(self, **options) -> dict:
        options.setdefault("roots", [])
        return scan.scan(str(self.src), self.out, **options)

    def by_name(self, result) -> dict[str, dict]:
        return {Path(r["path"]).relative_to(self.src).as_posix(): r for r in result["files"]}

    def skipped(self, result) -> dict[str, str]:
        return {Path(s["path"]).relative_to(self.src).as_posix(): s["reason"] for s in result["skipped"]}

    def assert_previews(self, result):
        """One 256 and one 72 pixel preview for each record, named by its id, and no others."""
        expected = {f"{r['id']}.jpg" for r in result["files"]}
        for folder, side in (("thumbs", 256), ("mini", 72)):
            self.assertEqual({p.name for p in (self.out / folder).iterdir()}, expected)
            for name in expected:
                with Image.open(self.out / folder / name) as im:
                    self.assertEqual((im.format, im.size), ("JPEG", (side, side)))

    def assert_placeholder(self, record):
        for folder in ("thumbs", "mini"):
            with Image.open(self.out / folder / f"{record['id']}.jpg") as im:
                low_high = im.convert("RGB").getextrema()
            for (low, high), wanted in zip(low_high, PLACEHOLDER):
                self.assertLessEqual(abs(low - wanted), 3)
                self.assertLessEqual(abs(high - wanted), 3)


class TestFindSidecars(unittest.TestCase):
    def test_sidecar_variants(self):
        for json_name in ("IMG.jpg.json", "IMG.jpg.supplemental-metadata.json", "IMG.jpg.supplemental-me.json",
                          "IMG.jpg..json"):
            with self.subTest(json_name):
                self.assertEqual(scan.find_sidecars(["IMG.jpg"], [json_name]), {"IMG.jpg": [json_name]})
        # The copy number sits before the extension of the photo and at the end of the JSON name.
        self.assertEqual(
            scan.find_sidecars(["IMG.jpg", "IMG(1).jpg"], ["IMG.jpg(1).json", "IMG.jpg.json"]),
            {"IMG.jpg": ["IMG.jpg.json"], "IMG(1).jpg": ["IMG.jpg(1).json"]})
        self.assertEqual(
            scan.find_sidecars(["IMG.jpg", "IMG(12).jpg"], ["IMG.jpg.supplemental-metadata(12).json"]),
            {"IMG(12).jpg": ["IMG.jpg.supplemental-metadata(12).json"]})
        long_name = "a holiday by the sea ".ljust(56, "x") + ".jpg"
        self.assertEqual(len(long_name), 60)
        cut = long_name[:46] + ".json"
        self.assertEqual(scan.find_sidecars([long_name], [cut]), {long_name: [cut]})
        exactly = long_name[:40] + ".json"
        self.assertEqual(scan.find_sidecars([long_name], [exactly]), {long_name: [exactly]})
        copy = long_name[:56] + "(1).jpg"
        self.assertEqual(
            scan.find_sidecars([long_name, copy], [cut, long_name[:46] + "(1).json"]),
            {long_name: [cut], copy: [long_name[:46] + "(1).json"]})
        # A stem that fits two files is given to neither.
        twin = long_name[:50] + "yyyyyy.jpg"
        self.assertEqual(scan.find_sidecars([long_name, twin], [cut]), {})
        self.assertEqual(scan.find_sidecars(["a.jpg", "a.jpg.supplemental-metadata.jpg"],
                                            ["a.jpg.supplemental-metadata.jpg.json"]),
                         {"a.jpg.supplemental-metadata.jpg": ["a.jpg.supplemental-metadata.jpg.json"]})

    def test_sidecar_non_matches(self):
        long_name = "b" * 56 + ".jpg"
        for media_name, json_name in (
                ("IMG.jpg", "IMG.json"),
                ("IMG.jpg", "IMG.jpg.backup.json"),
                ("IMG.jpg", "IMG.jpg.supplemental-metadata-old.json"),
                ("IMG.jpg", "IMG.jpg(1).json"),
                ("IMG(1).jpg", "IMG.jpg.json"),
                ("IMG(1).jpg", "IMG.jpg(2).json"),
                (long_name, long_name[:39] + ".json"),
                ("IMG.jpg", "metadata.json"),
                ("IMG.jpg", "IMG.jpg.txt")):
            with self.subTest(media_name=media_name, json_name=json_name):
                self.assertEqual(scan.find_sidecars([media_name], [json_name]), {})

    def test_sidecar_case_and_several_per_file(self):
        self.assertEqual(
            scan.find_sidecars(["IMG.JPG"], ["img.jpg.supplemental-metadata.JSON", "IMG.JPG.json"]),
            {"IMG.JPG": ["IMG.JPG.json", "img.jpg.supplemental-metadata.JSON"]})


    def test_names_ending_in_a_copy_number_match_as_written(self):
        for media_name, json_name in (("holiday (1).jpg", "holiday (1).jpg.json"),
                                      ("D(1).jpg", "D(1).jpg.supplemental-metadata.json"),
                                      ("D(1).jpg", "d(1).JPG.supplemental-me.json")):
            with self.subTest(json_name):
                self.assertEqual(scan.find_sidecars([media_name], [json_name]), {media_name: [json_name]})
        self.assertEqual(
            scan.find_sidecars(["D.jpg", "D(1).jpg"], ["D(1).jpg.json", "D.jpg(1).json", "D.jpg.json"]),
            {"D.jpg": ["D.jpg.json"], "D(1).jpg": ["D(1).jpg.json", "D.jpg(1).json"]})
        # A long name ending in a number can be cut short too.
        long_name = "d" * 52 + "(1).jpg"
        cut = long_name[:46] + ".json"
        self.assertEqual(scan.find_sidecars([long_name], [cut]), {long_name: [cut]})
        # Two files that fit as written: neither.
        other = "d" * 52 + "(2).jpg"
        self.assertEqual(scan.find_sidecars([long_name, other], [cut]), {})
        # Beside the file it looks a copy of, a cut name without a number is that file's.
        original = "d" * 52 + ".jpg"
        self.assertEqual(scan.find_sidecars([original, long_name], [cut]), {original: [cut]})
        # A JSON that fits one file as written and another as cut short: neither.
        written = "g" * 40 + "(1).jpg"
        self.assertEqual(scan.find_sidecars([written, written + ".jpg"], [written + ".json"]), {})

    def test_cut_name_fitting_a_live_photo_goes_to_the_photo(self):
        stem = "e" * 50
        cut = stem[:46] + ".json"
        for still in (".HEIC", ".jpg", ".jpeg"):
            with self.subTest(still):
                self.assertEqual(scan.find_sidecars([stem + still, stem.upper() + ".MOV"], [cut]),
                                 {stem + still: [cut]})
        numbered = stem[:46] + "(2).json"
        self.assertEqual(scan.find_sidecars([stem + "(2).heic", stem + "(2).mov"], [numbered]),
                         {stem + "(2).heic": [numbered]})
        self.assertEqual(scan.find_sidecars([stem + "(2).heic", stem + "(2).mov"], [cut]),
                         {stem + "(2).heic": [cut]})
        for names in ([stem + ".heic", stem + ".jpg", stem + ".mov"],
                      [stem + ".heic", stem + ".jpg"],
                      [stem + ".jpg", stem + ".mp4"],
                      [stem + ".png", stem + ".mov"],
                      [stem + "x.jpg", stem + "y.mov"]):
            with self.subTest(names=names):
                self.assertEqual(scan.find_sidecars(names, [cut]), {})


class TestRecords(ScanCase):
    def test_scan_records_and_previews(self):
        photo = self.photo("a.JPG", noise_seed=1, taken="2026:03:14 10:15:00", lens="back camera")
        self.photo("sub/b.png", size=(300, 500), noise_seed=2)
        self.video("sub/c.mp4", seconds=3)
        self.write("notes.txt", b"not media")
        side = self.sidecar("a.JPG.json")
        calls = []
        result = self.run_scan(progress=lambda done, total: calls.append((done, total)))

        self.assertEqual(set(result), {"files", "skipped", "online_only"})
        self.assertEqual((result["skipped"], result["online_only"]), ([], 0))
        files = result["files"]
        self.assertEqual([r["id"] for r in files], [0, 1, 2])
        self.assertEqual([r["path"] for r in files], sorted(r["path"] for r in files))
        for record in files:
            self.assertEqual(set(record), RECORD_KEYS)
            data = Path(record["path"]).read_bytes()
            st = os.stat(record["path"])
            self.assertEqual((record["bytes"], record["mtime_ns"], record["sha256"]),
                             (len(data), st.st_mtime_ns, hashlib.sha256(data).hexdigest()))
            self.assertEqual((record["companion_of"], record["error"]), (None, None))
        a, b, c = (self.by_name(result)[n] for n in ("a.JPG", "sub/b.png", "sub/c.mp4"))
        self.assertEqual((a["name"], a["ext"], a["kind"], a["w"], a["h"], a["duration"]),
                         ("a.JPG", ".jpg", "photo", 640, 480, 0.0))
        picture = media.open_image(photo)
        self.assertEqual((a["phash"], a["sharpness"]), (media.phash(picture), media.sharpness(picture)))
        self.assertEqual(a["exif"], {**NO_EXIF, "taken": "2026:03:14 10:15:00", "lens": "back camera"})
        self.assertEqual((a["creation_time"], a["sidecar_taken"], a["sidecars"]),
                         (None, 1700000000, [str(side)]))
        self.assertEqual((b["kind"], b["w"], b["h"], b["exif"], b["sidecars"], b["sidecar_taken"]),
                         ("photo", 300, 500, NO_EXIF, [], None))
        self.assertEqual((c["kind"], c["ext"], c["w"], c["h"], c["exif"]), ("video", ".mp4", 320, 240, NO_EXIF))
        self.assertAlmostEqual(c["duration"], 3.0, delta=0.25)
        self.assertRegex(c["phash"], "^[0-9a-f]{16}$")
        self.assertGreater(c["sharpness"], 0)
        self.assert_previews(result)
        self.assertEqual(common.load(self.out / "inventory.json"), result)
        self.assertEqual(calls, [(1, 3), (2, 3), (3, 3)])

    def test_turned_photo_reports_size_as_shown(self):
        exif = Image.Exif()
        exif[274] = 6  # a quarter turn
        Image.new("RGB", (640, 480), (10, 200, 10)).save(self.src / "turned.jpg", exif=exif.tobytes())
        record = self.run_scan()["files"][0]
        self.assertEqual((record["w"], record["h"]), (480, 640))

    def test_ids_follow_path_order_whatever_finishes_first(self):
        colors = [(250, 20, 20), (20, 250, 20), (20, 20, 250)]
        for number in range(30):
            self.photo(f"p{number:02}.jpg", color=colors[number % 3], size=(240, 240))
        real = scan._sha256

        def first_is_slowest(path):
            if path.endswith("p00.jpg"):
                time.sleep(0.5)
            return real(path)

        with mock.patch.object(scan, "_sha256", first_is_slowest):
            result = self.run_scan()
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]],
                         [(n, f"p{n:02}.jpg") for n in range(30)])
        for record in result["files"]:
            with Image.open(self.out / "thumbs" / f"{record['id']}.jpg") as im:
                pixel = im.getpixel((128, 128))
            wanted = colors[record["id"] % 3]
            self.assertEqual(pixel.index(max(pixel)), wanted.index(max(wanted)))

    def test_at_most_four_worker_threads(self):
        for number in range(24):
            self.photo(f"p{number:02}.jpg", size=(240, 240))
        names = set()
        real = scan._sha256

        def note_thread(path):
            names.add(threading.get_ident())
            return real(path)

        with mock.patch.object(scan, "_sha256", note_thread):
            self.run_scan()
        self.assertLessEqual(len(names), 4)

    def test_empty_folder(self):
        result = self.run_scan()
        self.assertEqual(result, {"files": [], "skipped": [], "online_only": 0})
        self.assertEqual(common.load(self.out / "inventory.json"), result)

    def test_unusable_source_raises_and_writes_nothing(self):
        with self.assertRaises(safety.Refused):
            scan.scan("", self.out, roots=[])
        self.assertFalse(self.out.exists())


class TestProblemFiles(ScanCase):
    def test_corrupt_file_kept_without_hash(self):
        self.write("bad.jpg", b"this is not a picture" * 50)
        whole = self.photo("whole.jpg", noise_seed=3, taken="2026:01:02 03:04:05")
        data = whole.read_bytes()
        self.write("cut.jpg", data[:len(data) // 2])
        heic = self.photo("whole.heic", noise_seed=4).read_bytes()
        self.write("cut.heic", heic[:len(heic) - 400])
        self.write("bad.mp4", b"this is not a video" * 100)
        self.write("empty.png", b"")
        result = self.run_scan()
        self.assertEqual(result["skipped"], [])
        records = self.by_name(result)
        self.assertEqual(len(records), 7)
        for name in ("bad.jpg", "cut.jpg", "cut.heic", "bad.mp4", "empty.png"):
            with self.subTest(name):
                record = records[name]
                self.assertTrue(record["error"])
                self.assertEqual((record["phash"], record["sharpness"], record["w"], record["h"]),
                                 (None, None, 0, 0))
                self.assertEqual(record["sha256"],
                                 hashlib.sha256((self.src / name).read_bytes()).hexdigest())
                self.assert_placeholder(record)
        # What could still be read from a damaged file is kept.
        self.assertEqual(records["cut.jpg"]["exif"]["taken"], "2026:01:02 03:04:05")
        self.assertIsNone(records["whole.jpg"]["error"])
        self.assert_previews(result)

    def test_decoder_raising_anything_keeps_the_file(self):
        self.photo("a.jpg")
        self.photo("b.jpg")
        real = media.open_image

        def explode(path):
            if str(path).endswith("a.jpg"):
                raise ValueError
            return real(path)

        with mock.patch.object(media, "open_image", explode):
            records = self.by_name(self.run_scan())
        self.assertEqual(records["a.jpg"]["error"], "ValueError")
        self.assertIsNone(records["b.jpg"]["error"])

    def test_video_without_a_frame_keeps_what_the_probe_said(self):
        self.video("a.mp4", seconds=3)
        with mock.patch.object(media, "video_frame", return_value=None):
            record = self.run_scan()["files"][0]
        self.assertTrue(record["error"])
        self.assertEqual((record["w"], record["h"], record["phash"], record["sharpness"]), (320, 240, None, None))
        self.assertAlmostEqual(record["duration"], 3.0, delta=0.25)
        self.assert_placeholder(record)

    def test_locked_file_does_not_stop_scan(self):
        for name in ("a.jpg", "b.jpg", "c.jpg", "d.jpg", "e.jpg"):
            self.photo(name)
        real = scan._sha256
        failures = {"b.jpg": PermissionError(13, "in use"), "c.jpg": OSError(22, "cloud provider is not running"),
                    "d.jpg": safety.Skip("online only")}

        def reader(path):
            if os.path.basename(path) in failures:
                raise failures[os.path.basename(path)]
            return real(path)

        with mock.patch.object(scan, "_sha256", reader):
            result = self.run_scan()
        self.assertEqual(self.skipped(result), {"b.jpg": "locked", "c.jpg": "unreadable", "d.jpg": "online only"})
        self.assertEqual(result["online_only"], 1)
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]], [(0, "a.jpg"), (1, "e.jpg")])
        self.assert_previews(result)

    def test_file_locked_while_decoding_is_skipped(self):
        self.photo("a.jpg")
        self.photo("b.jpg")
        real = media.open_image

        def opener(path):
            if str(path).endswith("a.jpg"):
                raise PermissionError(13, "in use")
            return real(path)

        with mock.patch.object(media, "open_image", opener):
            result = self.run_scan()
        self.assertEqual(self.skipped(result), {"a.jpg": "locked"})
        self.assertEqual([r["name"] for r in result["files"]], ["b.jpg"])

    def test_really_locked_files_are_skipped(self):
        locked = [self.video("a.mp4"), self.photo("b.jpg")]
        self.photo("c.jpg")
        for path in locked:
            self.lock(path)
        result = self.run_scan()
        self.assertEqual(self.skipped(result), {"a.mp4": "locked", "b.jpg": "locked"})
        self.assertEqual([r["name"] for r in result["files"]], ["c.jpg"])

    def test_online_only_file_is_counted_and_never_opened(self):
        held = self.photo("a.jpg")
        self.photo("b.jpg")
        away = self.photo("away.jpg")
        away_side = self.sidecar("a.jpg.json")
        set_offline(away)
        set_offline(away_side)
        real_open = open
        opened = []

        def watch(file, *args, **kwargs):
            opened.append(str(file))
            return real_open(file, *args, **kwargs)

        with mock.patch("builtins.open", watch):
            result = self.run_scan()
        self.assertEqual(self.skipped(result),
                         {"away.jpg": "online only", "a.jpg.json": "online only", "a.jpg": PARTNER})
        self.assertEqual(result["online_only"], 2)
        self.assertEqual([r["name"] for r in result["files"]], ["b.jpg"])
        for path in (held, away, away_side):
            self.assertNotIn(str(path), opened)

    def test_tiny_icon_skipped(self):
        self.photo("a.png", size=(64, 64))
        self.photo("b.png", size=(199, 199))
        self.photo("c.png", size=(199, 400))
        self.photo("d.png", size=(200, 200))
        self.photo("e.png", size=(400, 20))
        self.video("f.mp4", size="64x64")
        result = self.run_scan()
        self.assertEqual(self.skipped(result), {"a.png": "tiny image", "b.png": "tiny image"})
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]],
                         [(0, "c.png"), (1, "d.png"), (2, "e.png"), (3, "f.mp4")])
        self.assert_previews(result)


class TestSidecarReading(ScanCase):
    def test_only_readable_json_with_a_taken_time_counts(self):
        for name in "abcdefgh":
            self.photo(f"{name}.jpg")
        self.write("a.jpg.json", b'{"title": "a.jpg"}')
        self.write("b.jpg.json", b"{not json")
        self.write("c.jpg.json", b'{"photoTakenTime": {"timestamp": "1"}, "pad": "' + b"x" * (1 << 20) + b'"}')
        self.write("d.jpg.json", b'{"photoTakenTime": {"timestamp": "5"}, "title": "\xff"}')
        self.write("e.jpg.json", b'["photoTakenTime"]')
        no_time = self.write("f.jpg.json", b'{"photoTakenTime": {"timestamp": "soon"}}')
        odd = self.write("g.jpg.json", b'{"photoTakenTime": null}')
        self.write("h.jpg.json", b"[" * 100000)  # nested too deeply to parse
        result = self.run_scan()
        self.assertEqual(self.skipped(result), {"c.jpg.json": "too large", "c.jpg": PARTNER})
        records = self.by_name(result)
        for name in "abdeh":
            with self.subTest(name):
                record = records[f"{name}.jpg"]
                self.assertEqual((record["sidecars"], record["sidecar_taken"]), ([], None))
        self.assertEqual((records["f.jpg"]["sidecars"], records["f.jpg"]["sidecar_taken"]), ([str(no_time)], None))
        self.assertEqual((records["g.jpg"]["sidecars"], records["g.jpg"]["sidecar_taken"]), ([str(odd)], None))

    def test_all_sidecars_listed_and_first_usable_time_kept(self):
        self.photo("sub/a.jpg")
        first = self.sidecar("sub/a.jpg.json", timestamp="0")
        second = self.sidecar("sub/a.jpg.supplemental-metadata.json", timestamp="1600000000")
        self.sidecar("a.jpg.json")  # another folder, so it belongs to nothing
        record = self.run_scan()["files"][0]
        self.assertEqual((record["sidecars"], record["sidecar_taken"]), ([str(first), str(second)], 1600000000))

    def test_limit_does_not_make_an_ambiguous_sidecar_certain(self):
        stem = "c" * 46
        for tail in ("one", "two", "three", "four"):
            self.photo(f"{stem}{tail}.jpg")
        self.sidecar(f"{stem}.json")
        for limit in (0, 1, 2, 3):
            with self.subTest(limit):
                self.assertEqual([r["sidecars"] for r in self.run_scan(limit=limit)["files"] if r["sidecars"]], [])


class TestLivePhotos(ScanCase):
    def test_live_photo_pair(self):
        self.photo("IMG_1.HEIC")
        self.video("img_1.mov", seconds=2)
        self.photo("IMG_2.jpg")
        self.video("IMG_2.mov", seconds=6)
        self.photo("IMG_3.jpeg")
        self.write("IMG_3.mov", b"not a video" * 20)
        self.photo("IMG_4.jpg")
        self.video("other/IMG_4.mov")
        self.photo("IMG_5.png")
        self.video("IMG_5.mov")
        self.photo("IMG_6.jpg")
        self.video("IMG_6.mp4")
        self.photo("IMG_7.jpg")
        self.photo("IMG_7.heic")
        self.video("IMG_7.mov")
        self.photo("IMG_8.jpg", size=(100, 100))
        self.video("IMG_8.mov")
        result = self.run_scan()
        records = self.by_name(result)
        pairs = {name: r["companion_of"] for name, r in records.items() if r["companion_of"] is not None}
        self.assertEqual(pairs, {"img_1.mov": records["IMG_1.HEIC"]["id"],
                                 "IMG_7.mov": records["IMG_7.heic"]["id"]})
        self.assertEqual(self.skipped(result), {"IMG_8.jpg": "tiny image"})
        self.assertIsNone(records["IMG_8.mov"]["companion_of"])

    def test_a_readable_still_is_preferred(self):
        self.write("IMG_1.heic", b"broken" * 50)
        self.photo("IMG_1.jpg")
        self.video("IMG_1.mov")
        records = self.by_name(self.run_scan())
        self.assertEqual(records["IMG_1.mov"]["companion_of"], records["IMG_1.jpg"]["id"])

    def test_limit_is_stable(self):
        for number in range(6):
            self.photo(f"p{number}.jpg", size=(240, 240))
        for number in range(3):
            self.photo(f"q{number}.jpg", size=(240, 240))
            self.video(f"q{number}.mov", seconds=1, size="64x64")
        units = [[f"p{n}.jpg"] for n in range(6)] + [[f"q{n}.jpg", f"q{n}.mov"] for n in range(3)]
        # Units are listed in the order their first file sorts, which is .jpg before .mov.
        for limit in (1, 4, 8):
            with self.subTest(limit):
                wanted = sorted(name for unit in random.Random(0).sample(units, limit) for name in unit)
                first = self.run_scan(limit=limit)
                second = self.run_scan(limit=limit)
                self.assertEqual([r["name"] for r in first["files"]], wanted)
                self.assertEqual([r["name"] for r in second["files"]], wanted)
                self.assertEqual([r["id"] for r in first["files"]], list(range(len(wanted))))
                for record in first["files"]:
                    if record["ext"] == ".mov":
                        self.assertIsNotNone(record["companion_of"])
        for limit in (0, 9, 100):
            with self.subTest(limit):
                self.assertEqual(len(self.run_scan(limit=limit)["files"]), 12)

    def test_limit_reads_only_the_sample(self):
        for number in range(8):
            self.photo(f"p{number}.jpg", size=(240, 240))
        read = []
        real = scan._sha256

        def reader(path):
            read.append(path)
            return real(path)

        with mock.patch.object(scan, "_sha256", reader):
            result = self.run_scan(limit=2)
        self.assertEqual(sorted(read), [r["path"] for r in result["files"]])
        self.assertEqual(len(read), 2)


class TestHeldBack(ScanCase):
    """Files that travel together are either all inventoried or all left where they are."""

    def test_half_skipped_by_the_walk_holds_the_other_back(self):
        set_offline(self.photo("A.jpg"))
        self.video("A.mov")
        self.photo("B.jpg")
        set_offline(self.video("B.mov"))
        self.photo("C.jpg")
        set_attributes(self.video("C.mov"), HIDDEN)
        self.photo("D.heic")
        set_offline(self.photo("D.jpg"))
        self.video("D.mov", seconds=6)
        set_offline(self.photo("E.jpg"))
        self.photo("E.heic")  # no .mov, so not a unit
        self.photo("F.jpg")
        (self.src / "F.mov").mkdir()  # a folder is nobody's other half
        set_attributes(self.src / "F.mov", HIDDEN)
        self.photo("G.jpg")
        excluded = self.video("G.mov")
        set_offline(self.photo("H.jpg"))
        self.video("H.mp4")
        result = self.run_scan(exclude=[str(excluded)])
        self.assertEqual(self.skipped(result), {
            "A.jpg": "online only", "A.mov": PARTNER,
            "B.mov": "online only", "B.jpg": PARTNER,
            "C.mov": "hidden", "C.jpg": PARTNER,
            "D.jpg": "online only", "D.heic": PARTNER, "D.mov": PARTNER,
            "E.jpg": "online only",
            "F.mov": "hidden",
            "G.mov": "excluded", "G.jpg": PARTNER,
            "H.jpg": "online only"})
        self.assertEqual(len(result["skipped"]), 14)
        self.assertEqual([r["name"] for r in result["files"]], ["E.heic", "F.jpg", "H.mp4"])
        self.assertEqual(result["online_only"], 5)
        self.assert_previews(result)

    def test_half_skipped_while_reading_holds_the_other_back(self):
        # Other names sort between the halves: capitals come first.
        self.photo("C.HEIC")
        self.photo("D.jpg", color=(250, 20, 20))
        self.lock(self.video("c.mov"))
        self.lock(self.photo("M.jpg"))
        self.video("M.mov", seconds=6)  # too long for a Live Photo, but its name is shared
        self.photo("N.jpg")
        self.video("N.mov")
        self.lock(self.photo("O.heic"))
        self.lock(self.video("O.mov"))
        self.photo("P.jpg", color=(20, 250, 20))
        calls = []
        failures = {"N.mov": OSError(errno.EIO, "device error")}
        with mock.patch.object(scan, "_sha256", failing(scan._sha256, failures)):
            result = self.run_scan(progress=lambda done, total: calls.append((done, total)))
        self.assertEqual(self.skipped(result), {
            "c.mov": "locked", "C.HEIC": PARTNER,
            "M.jpg": "locked", "M.mov": PARTNER,
            "N.mov": "unreadable", "N.jpg": PARTNER,
            "O.heic": "locked", "O.mov": "locked"})
        self.assertEqual(len(result["skipped"]), 8)
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]], [(0, "D.jpg"), (1, "P.jpg")])
        self.assertEqual(calls, [(n, 10) for n in range(1, 11)])
        self.assert_previews(result)
        self.assert_colors(result, (0, 1))

    def test_halves_far_apart_keep_path_order(self):
        self.photo("A.HEIC", color=(20, 20, 250))
        self.photo("B.jpg", color=(250, 20, 20))
        self.photo("C.jpg", color=(20, 250, 20))
        self.video("a.mov")
        result = self.run_scan()
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]],
                         [(0, "A.HEIC"), (1, "B.jpg"), (2, "C.jpg"), (3, "a.mov")])
        self.assertEqual(result["files"][3]["companion_of"], 0)
        self.assert_previews(result)
        self.assert_colors({"files": result["files"][:3]}, (2, 0, 1))

    def test_held_back_files_are_listed_and_not_sampled(self):
        set_offline(self.photo("A.jpg"))
        self.video("A.mov")
        for number in range(4):
            self.photo(f"p{number}.jpg", size=(240, 240))
        for limit in (1, 4):
            with self.subTest(limit):
                result = self.run_scan(limit=limit)
                self.assertEqual(self.skipped(result), {"A.jpg": "online only", "A.mov": PARTNER})
                self.assertEqual(len(result["files"]), limit)

    def test_unreadable_sidecar_holds_its_media_back(self):
        for name in "abcdeghij":
            self.photo(f"{name}.jpg")
        self.photo("f.heic")
        self.video("f.mov")
        self.lock(self.sidecar("a.jpg.json"))
        set_offline(self.sidecar("b.jpg.json"))
        self.sidecar("c.jpg.json")
        self.sidecar("d.jpg.json")
        self.write("e.jpg.json", b" " * ((1 << 20) + 1))
        self.lock(self.sidecar("f.heic.json"))
        self.write("g.jpg.json", b'{"title": "g.jpg"}')
        self.sidecar("h.jpg.json")  # gone by the time it is read
        self.sidecar("i.jpg.json")
        self.write("i.jpg.supplemental-metadata.json", b" " * ((1 << 20) + 1))
        self.write("j.jpg.json", b" " * ((1 << 20) + 1))  # grows after its size is looked at
        real_check = safety.ensure_readable

        def check(path):
            name = os.path.basename(str(path))
            if name == "j.jpg.json":
                return SimpleNamespace(st_size=10)
            gone = {"c.jpg.json": "link", "h.jpg.json": "missing"}
            if name in gone:
                raise safety.Skip(gone[name])
            return real_check(path)

        broken = failing(open, {"d.jpg.json": OSError(errno.EIO, "device error")})
        with mock.patch.object(safety, "ensure_readable", check), mock.patch("builtins.open", broken):
            result = self.run_scan()
        self.assertEqual(self.skipped(result), {
            "a.jpg.json": "locked", "a.jpg": PARTNER,
            "b.jpg.json": "online only", "b.jpg": PARTNER,
            "c.jpg.json": "link", "c.jpg": PARTNER,
            "d.jpg.json": "unreadable", "d.jpg": PARTNER,
            "e.jpg.json": "too large", "e.jpg": PARTNER,
            "f.heic.json": "locked", "f.heic": PARTNER, "f.mov": PARTNER,
            "i.jpg.supplemental-metadata.json": "too large", "i.jpg": PARTNER,
            "j.jpg.json": "too large", "j.jpg": PARTNER})
        self.assertEqual(len(result["skipped"]), 17)
        self.assertEqual(result["online_only"], 1)
        self.assertEqual([(r["id"], r["name"], r["sidecars"]) for r in result["files"]],
                         [(0, "g.jpg", []), (1, "h.jpg", [])])
        self.assert_previews(result)

    def test_folder_that_cannot_be_listed_holds_its_media_back(self):
        self.photo("sub/a.jpg")
        self.video("sub/a.mov")
        self.photo("sub/b.png")
        self.photo("top.jpg")
        calls = []
        failures = {"sub": PermissionError(13, "access denied")}
        with mock.patch.object(scan, "_file_names", failing(scan._file_names, failures)):
            result = self.run_scan(progress=lambda done, total: calls.append((done, total)))
        self.assertEqual(self.skipped(result), dict.fromkeys(("sub/a.jpg", "sub/a.mov", "sub/b.png"), "unreadable"))
        self.assertEqual([(r["id"], r["name"]) for r in result["files"]], [(0, "top.jpg")])
        self.assertEqual(calls, [(n, 4) for n in range(1, 5)])
        self.assert_previews(result)

    def test_listing_error_from_the_system_is_not_swallowed(self):
        with self.assertRaises(OSError):
            scan._file_names(str(self.src / "not there"))

    def test_only_sidecars_of_sampled_files_are_read(self):
        for number in range(6):
            self.photo(f"p{number}.jpg", size=(240, 240))
            self.sidecar(f"p{number}.jpg.json")
        with mock.patch.object(scan, "_read_sidecar", wraps=scan._read_sidecar) as read:
            result = self.run_scan(limit=2)
        self.assertEqual(sorted(call.args[0] for call in read.call_args_list),
                         [r["sidecars"][0] for r in result["files"]])

    def test_sidecars_of_numbered_names_and_cut_live_photos_are_attached(self):
        literal = self.photo("holiday (1).jpg")
        literal_side = self.sidecar("holiday (1).jpg.json", timestamp="1500000000")
        stem = "f" * 50
        self.photo(f"{stem}.heic")
        self.video(f"{stem}.mov")
        cut = self.sidecar(f"{stem[:46]}.json", timestamp="1600000000")
        records = self.by_name(self.run_scan())
        self.assertEqual((records[literal.name]["sidecars"], records[literal.name]["sidecar_taken"]),
                         ([str(literal_side)], 1500000000))
        still, video = records[f"{stem}.heic"], records[f"{stem}.mov"]
        self.assertEqual((still["sidecars"], still["sidecar_taken"]), ([str(cut)], 1600000000))
        self.assertEqual((video["sidecars"], video["companion_of"]), ([], still["id"]))

    def test_device_error_while_decoding_skips_the_file(self):
        for name in ("a.jpg", "b.jpg", "e.jpg", "f.jpg"):
            self.photo(name)
        for name in ("c.mp4", "d.mp4", "e.mov"):
            self.video(name)
        cloud = OSError("the cloud operation failed")
        cloud.winerror = 362
        failures = {
            "open_file": {"b.jpg": cloud},
            "open_image": {"a.jpg": OSError(errno.EIO, "device error"), "e.jpg": OSError(errno.EIO, "device error"),
                           "f.jpg": OSError("image file is truncated")},
            "video_probe": {"c.mp4": OSError(errno.EIO, "device error")},
            "video_frame": {"d.mp4": PermissionError(errno.EACCES, "in use")}}
        patches = {name: failing(getattr(media, name), errors) for name, errors in failures.items()}
        with mock.patch.multiple(media, **patches):
            result = self.run_scan()
        self.assertEqual(self.skipped(result), {
            "a.jpg": "unreadable", "b.jpg": "unreadable", "c.mp4": "unreadable", "d.mp4": "locked",
            "e.jpg": "unreadable", "e.mov": PARTNER})
        # An error from the decoder itself carries no number: the file is damaged and is kept.
        self.assertEqual([(r["name"], r["error"]) for r in result["files"]], [("f.jpg", "image file is truncated")])
        self.assert_previews(result)


class TestBoundaries(ScanCase):
    def test_scan_skips_library_inside_source(self):
        self.photo("keep.jpg")
        self.photo("library/Pets/2026-03/old.jpg")
        self.photo("earlier (sorted)/old.jpg")
        self.photo("app data/current/thumbs/0.jpg")
        self.photo("OneDrive/cloud.jpg")
        with mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(self.src / "app data")}):
            result = self.run_scan(exclude=[str(self.src / "library")], roots=[str(self.src / "OneDrive")])
        self.assertEqual([r["name"] for r in result["files"]], ["keep.jpg"])
        self.assertEqual(self.skipped(result), {"library": "excluded", "earlier (sorted)": "already sorted",
                                                "app data": "excluded", "OneDrive": "other sync folder"})
        self.assertEqual(result["online_only"], 0)

    def test_scan_leaves_source_unchanged(self):
        self.photo("a.jpg")
        self.sidecar("a.jpg.json")
        self.photo("sub/tiny.png", size=(20, 20))
        self.write("sub/bad.jpg", b"broken" * 20)
        self.photo("live.jpg")
        self.video("live.mov")
        before = helpers.snapshot(self.src), tree(self.src)
        times = {p: os.stat(p).st_mtime_ns for p in self.src.rglob("*") if p.is_file()}
        self.run_scan()
        self.assertEqual((helpers.snapshot(self.src), tree(self.src)), before)
        self.assertEqual({p: os.stat(p).st_mtime_ns for p in times}, times)


if __name__ == "__main__":
    unittest.main()
