"""Which files are set aside as copies, similar shots or blurry ones.

Most tests use hand-made records. The blur tests use generated pictures, because a file is only
called blurry after its picture has been looked at.
"""
import time
from datetime import datetime, timedelta
from unittest import mock

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import blur
import dupes
import media
import safety
from tests.helpers import TempCase

BASE = "5555555555555555"  # 32 bits set, as the hash of a picture with detail has
FLAT = "8000000000000000"  # what every flat picture hashes to, whatever its colour
NOON = datetime(2026, 3, 14, 12, 0, 0)
MIDNIGHT = datetime(2026, 3, 14)


def flip(phash: str, count: int, first: int = 0) -> str:
    """phash with `count` bits changed, starting at bit `first`."""
    return f"{int(phash, 16) ^ (((1 << count) - 1) << first):016x}"


def rec(number: int, path: str | None = None, phash: str | None = BASE, w: int = 4000, h: int = 3000,
        sharpness: float | None = 100.0, kind: str = "photo", sha: str | None = None,
        error: str | None = None) -> dict:
    path = path or rf"C:\batch\IMG_{number:04}.jpg"
    return {"id": number, "path": path, "ext": "." + path.rsplit(".", 1)[1].casefold(), "kind": kind,
            "sha256": sha or f"sha{number}", "w": w, "h": h, "phash": phash, "sharpness": sharpness,
            "error": error, "companion_of": None}


def entry(path: str, sha: str = "lib", phash: str | None = BASE, kind: str = "photo") -> dict:
    return {"path": path, "sha256": sha, "phash": phash, "kind": kind}


def labelled(records: list[dict], key: str = "home") -> dict:
    return {str(r["id"]): {"key": key, "unsure": False, "score": 0.9} for r in records}


def similar(records: list[dict], taken: dict | None = None, labels: dict | None = None,
            exclude: set = frozenset()) -> list[dict]:
    """similar_groups, with every record taken at noon unless told otherwise."""
    if taken is None:
        taken = {r["id"]: NOON for r in records}
    return dupes.similar_groups(records, labels or labelled(records), taken, set(exclude))


def pairs(groups: list[dict]) -> list[tuple]:
    return [(g["keep"], sorted(g["dupes"])) for g in groups]


class OriginalityTest(TempCase):
    def ordered(self, better: str, worse: str):
        self.assertLess(dupes.originality_key(better), dupes.originality_key(worse), (better, worse))

    def test_originality_prefers_camera_copy(self):
        original = r"C:\photos\trip\IMG_20260314_101500.jpg"
        for other in (r"C:\photos\WhatsApp Images\IMG_20260314_101500.jpg",
                      r"C:\Downloads\IMG_20260314_101500.jpg",
                      r"C:\photos\trip\IMG_20260314_101500 (1).jpg",
                      r"C:\photos\trip\IMG_20260314_101500 - Copy.jpg",
                      r"C:\photos\trip\IMG-20260314-WA0002.jpg",
                      r"C:\photos\trip\holiday.jpg",
                      r"C:\a\x.jpg"):
            self.ordered(original, other)

    def test_every_camera_style_name_beats_a_plain_one(self):
        for name in ("IMG_1234", "IMG1234", "img_1234", "DSC_0001", "DSC00123", "DSCN0001", "DSCF0001",
                     "PXL_20260314_101500123", "MVIMG_20260314_101500", "VID_20260314_101500"):
            self.ordered(rf"C:\a long folder name\{name}.jpg", r"C:\a\x.jpg")

    def test_names_that_are_not_camera_style(self):
        # Each is longer than x.jpg, so only a wrong "camera" verdict could put it first.
        for name in ("IMG-20260314-WA0002", "VID-20260314-wa0002", "IMG_holiday", "myIMG_1234", "DSCX_1"):
            self.ordered(r"C:\a\x.jpg", rf"C:\a\{name}.jpg")

    def test_rules_apply_in_order(self):
        # a chat or download folder weighs more than a copy mark, which weighs more than the name
        self.ordered(r"C:\a\holiday (1).jpg", r"C:\My WhatsApp\IMG_1.jpg")
        self.ordered(r"C:\a\holiday (1).jpg", r"C:\downloads\old\IMG_1.jpg")
        self.ordered(r"C:\a\a much longer holiday name.jpg", r"C:\a\IMG_1(2).jpg")
        self.ordered(r"C:\a\a much longer holiday name.jpg", r"C:\a\Copy of IMG_1.jpg")

    def test_the_file_name_is_not_a_folder(self):
        self.ordered(r"C:\a\download.jpg", r"C:\a\a longer name.jpg")

    def test_shorter_path_then_path(self):
        self.ordered(r"C:\a\zz.jpg", r"C:\a\aaa.jpg")
        self.ordered(r"C:\a\aa.jpg", r"C:\a\bb.jpg")


class ExactTest(TempCase):
    def test_copies_in_the_batch_keep_the_most_original(self):
        records = [rec(0, r"C:\batch\IMG_1 (1).jpg", sha="same"), rec(1, r"C:\batch\IMG_1.jpg", sha="same"),
                   rec(2, r"C:\batch\IMG_2.jpg"), rec(3, r"C:\batch\WhatsApp\IMG_1.jpg", sha="same")]
        groups = dupes.exact_groups(records, [])
        self.assertEqual(groups, [{"type": "exact", "keep": 1, "keep_path": r"C:\batch\IMG_1.jpg",
                                   "dupes": [0, 3]}])

    def test_exact_against_library_keeps_library(self):
        records = [rec(0, r"C:\batch\IMG_1.jpg", sha="same"), rec(1, r"C:\batch\x.jpg", sha="same"),
                   rec(2, r"C:\batch\IMG_2.jpg", sha="other")]
        library = [entry(r"C:\sorted\Pets\2026-03\a much worse name (1).jpg", sha="same"),
                   entry(r"C:\sorted\Pets\2026-03\IMG_9.jpg", sha="unrelated")]
        self.assertEqual(dupes.exact_groups(records, library),
                         [{"type": "exact", "keep": None, "keep_path": library[0]["path"], "dupes": [0, 1]}])

    def test_the_most_original_library_copy_is_named(self):
        library = [entry(r"C:\sorted\Pets\x (1).jpg", sha="same"), entry(r"C:\sorted\Pets\IMG_1.jpg", sha="same")]
        group, = dupes.exact_groups([rec(0, sha="same")], library)
        self.assertEqual(group["keep_path"], r"C:\sorted\Pets\IMG_1.jpg")

    def test_library_review_duplicates_not_counted(self):
        for folder in (r"C:\sorted\_Review\duplicates", r"C:\sorted\_review\Duplicates\more",
                       "C:/sorted/_Review/duplicates"):
            library = [entry(folder + r"\IMG_1.jpg", sha="same")]
            self.assertEqual(dupes.exact_groups([rec(0, sha="same")], library), [], folder)
            group, = dupes.exact_groups([rec(0, sha="same"), rec(1, sha="same")], library)
            self.assertEqual((group["keep"], group["dupes"]), (0, [1]), folder)

    def test_nothing_under_review_is_a_kept_copy(self):
        for folder in (r"C:\sorted\_Review\blurry", r"C:\sorted\_review\Blurry\more", "C:/sorted/_REVIEW/blurry",
                       r"C:\sorted\_Review", r"C:\sorted\_Review\mine"):
            library = [entry(folder + r"\IMG_1.jpg", sha="same")]
            self.assertEqual(dupes.exact_groups([rec(0, sha="same")], library), [], folder)
            group, = dupes.exact_groups([rec(0, sha="same"), rec(1, sha="same")], library)
            self.assertEqual((group["keep"], group["dupes"]), (0, [1]), folder)

    def test_lookalike_folder_names_count(self):
        for folder in (r"C:\sorted\duplicates", r"C:\sorted\_Review duplicates", r"C:\sorted\blurry"):
            group, = dupes.exact_groups([rec(0, sha="same")], [entry(folder + r"\IMG_1.jpg", sha="same")])
            self.assertIsNone(group["keep"], folder)

    def test_a_file_without_a_picture_can_still_be_an_exact_copy(self):
        records = [rec(n, phash=None, sharpness=None, error="cannot identify", sha="same") for n in (0, 1)]
        self.assertEqual(pairs(dupes.exact_groups(records, [])), [(0, [1])])

    def test_videos_only_exact(self):
        videos = [rec(n, rf"C:\batch\VID_{n}.mp4", kind="video") for n in (0, 1)]
        self.assertEqual(dupes.exact_groups(videos, []), [])
        self.assertEqual(similar(videos), [])
        self.assertEqual(blur.blurry(videos, labelled(videos), set()), set())
        videos[1]["sha256"] = videos[0]["sha256"]
        self.assertEqual(pairs(dupes.exact_groups(videos, [])), [(0, [1])])


def live(number: int, still: int, sha: str, path: str | None = None) -> dict:
    """A Live Photo's video, the companion of record `still`."""
    video = rec(number, path or rf"C:\batch\IMG_{still:04}.mov", kind="video", sha=sha)
    return dict(video, companion_of=still)


class LiveVideoExactTest(TempCase):
    def test_a_still_with_a_unique_video_is_not_set_aside(self):
        # The reviewer's case: the plain copy has the better name, the Live Photo's still has a video.
        records = [rec(0, r"C:\batch\IMG_1.jpg", sha="still"), rec(1, r"C:\batch\phone\IMG_1.jpg", sha="still"),
                   live(2, 1, "video", r"C:\batch\phone\IMG_1.mov")]
        stills = [r for r in records if r["companion_of"] is None]
        before = dupes.exact_groups(stills, [])
        self.assertEqual(pairs(before), [(0, [1])])  # what went wrong
        after = dupes.keep_live_videos(before, records, [])
        self.assertEqual(after, [{"type": "exact", "keep": 1, "keep_path": r"C:\batch\phone\IMG_1.jpg",
                                  "dupes": [0]}])

    def test_two_stills_with_different_videos_both_stay(self):
        records = [rec(0, r"C:\batch\IMG_1.jpg", sha="still"), live(1, 0, "video a"),
                   rec(2, r"C:\batch\phone\IMG_1.jpg", sha="still"), live(3, 2, "video b"),
                   rec(4, r"C:\batch\x\IMG_1 (1).jpg", sha="still")]
        stills = [r for r in records if r["companion_of"] is None]
        after = dupes.keep_live_videos(dupes.exact_groups(stills, []), records, [])
        self.assertEqual(pairs(after), [(0, [4])])

    def test_same_video_too_is_a_copy(self):
        records = [rec(0, r"C:\batch\IMG_1.jpg", sha="still"), live(1, 0, "video"),
                   rec(2, r"C:\batch\phone\IMG_1.jpg", sha="still"), live(3, 2, "video")]
        stills = [r for r in records if r["companion_of"] is None]
        self.assertEqual(pairs(dupes.keep_live_videos(dupes.exact_groups(stills, []), records, [])), [(0, [2])])

    def test_library_copy_needs_the_video_too(self):
        records = [rec(0, r"C:\batch\IMG_1.jpg", sha="still"), live(1, 0, "video"),
                   rec(2, r"C:\batch\IMG_2.jpg", sha="plain")]
        stills = [records[0], records[2]]
        only_still = [entry(r"C:\sorted\Pets\IMG_1.jpg", sha="still"), entry(r"C:\sorted\Pets\IMG_2.jpg", sha="plain")]
        self.assertEqual(pairs(dupes.keep_live_videos(dupes.exact_groups(stills, only_still), records, only_still)),
                         [(None, [2])])
        aside = only_still + [entry(r"C:\sorted\_Review\duplicates\IMG_1.mov", sha="video", kind="video")]
        self.assertEqual(pairs(dupes.keep_live_videos(dupes.exact_groups(stills, aside), records, aside)),
                         [(None, [2])])
        blurry = only_still + [entry(r"C:\sorted\_Review\blurry\IMG_1.mov", sha="video", kind="video")]
        self.assertEqual(pairs(dupes.keep_live_videos(dupes.exact_groups(stills, blurry), records, blurry)),
                         [(None, [2])])
        both = only_still + [entry(r"C:\sorted\Pets\IMG_1.mov", sha="video", kind="video")]
        self.assertEqual(pairs(dupes.keep_live_videos(dupes.exact_groups(stills, both), records, both)),
                         [(None, [0]), (None, [2])])

    def test_similar_groups_pass_unchanged(self):
        group = {"type": "similar", "keep": 0, "keep_path": r"C:\batch\IMG_0000.jpg", "dupes": [1]}
        self.assertEqual(dupes.keep_live_videos([group], [rec(0), rec(1)], []), [group])


class WithoutTest(TempCase):
    def test_ids_leave_the_dupes_and_empty_groups_go(self):
        groups = [{"type": "similar", "keep": 0, "keep_path": "a", "dupes": [1, 2]},
                  {"type": "similar", "keep": 3, "keep_path": "b", "dupes": [4]}]
        self.assertEqual(dupes.without(groups, {2, 4}),
                         [{"type": "similar", "keep": 0, "keep_path": "a", "dupes": [1]}])
        self.assertEqual(groups[0]["dupes"], [1, 2])  # the groups given are left as they were


class SimilarTest(TempCase):
    def test_close_shots_form_a_group(self):
        records = [rec(0, sharpness=200.0), rec(1, phash=flip(BASE, 4))]
        self.assertEqual(similar(records), [{"type": "similar", "keep": 0, "keep_path": records[0]["path"],
                                             "dupes": [1]}])

    def test_more_than_four_bits_apart_is_not_similar(self):
        self.assertEqual(similar([rec(0), rec(1, phash=flip(BASE, 5))]), [])

    def test_no_chaining(self):
        records = [rec(0, sharpness=300.0), rec(1, phash=flip(BASE, 4), sharpness=200.0),
                   rec(2, phash=flip(BASE, 8), sharpness=100.0)]
        self.assertEqual(media.hamming(records[1]["phash"], records[2]["phash"]), 4)
        self.assertEqual(pairs(similar(records)), [(0, [1])])

    def test_a_shot_left_over_keeps_its_own_group(self):
        records = [rec(0, sharpness=300.0), rec(1, phash=flip(BASE, 4), sharpness=200.0),
                   rec(2, phash=flip(BASE, 8), sharpness=100.0), rec(3, phash=flip(BASE, 10), sharpness=50.0)]
        self.assertEqual(pairs(similar(records)), [(0, [1]), (2, [3])])

    def test_higher_resolution_beats_sharper(self):
        records = [rec(0, w=2000, h=1500, sharpness=900.0), rec(1, w=4000, h=3000, sharpness=10.0)]
        self.assertEqual(pairs(similar(records)), [(1, [0])])

    def test_sharpness_decides_same_size(self):
        records = [rec(0, sharpness=10.0), rec(1, sharpness=900.0), rec(2, sharpness=90.0)]
        self.assertEqual(pairs(similar(records)), [(1, [0, 2])])

    def test_originality_decides_when_size_and_sharpness_tie(self):
        records = [rec(0, r"C:\batch\WhatsApp\IMG_1.jpg"), rec(1, r"C:\batch\IMG_1.jpg")]
        self.assertEqual(pairs(similar(records)), [(1, [0])])

    def test_aspect_ratio_within_two_percent(self):
        self.assertEqual(pairs(similar([rec(0), rec(1, w=3900, h=2880)])), [(0, [1])])  # 1.6 % wider
        self.assertEqual(similar([rec(0), rec(1, w=3900, h=2830)]), [])  # 3.4 % wider
        self.assertEqual(similar([rec(0), rec(1, w=3000, h=4000)]), [])  # turned

    def test_far_apart_in_time_not_similar(self):
        records = [rec(0), rec(1)]  # the very same hash
        self.assertEqual(similar(records, {0: NOON, 1: NOON + timedelta(seconds=121)}), [])
        self.assertEqual(similar(records, {0: NOON, 1: NOON - timedelta(seconds=121)}), [])
        self.assertEqual(pairs(similar(records, {0: NOON, 1: NOON + timedelta(seconds=120)})), [(0, [1])])
        self.assertEqual(pairs(similar(records, {0: NOON, 1: NOON - timedelta(seconds=120)})), [(0, [1])])

    def test_a_missing_time_allows_only_two_bits(self):
        for missing in ({0: None, 1: NOON}, {0: NOON, 1: None}, {0: NOON}, {},
                        {0: MIDNIGHT, 1: MIDNIGHT}, {0: MIDNIGHT, 1: MIDNIGHT + timedelta(seconds=30)},
                        {0: NOON, 1: MIDNIGHT}):
            self.assertEqual(similar([rec(0), rec(1, phash=flip(BASE, 3))], missing), [], missing)
            self.assertEqual(pairs(similar([rec(0), rec(1, phash=flip(BASE, 2))], missing)), [(0, [1])], missing)

    def test_a_moment_after_midnight_is_a_known_time(self):
        taken = {0: MIDNIGHT + timedelta(seconds=1), 1: MIDNIGHT + timedelta(seconds=2)}
        self.assertEqual(pairs(similar([rec(0), rec(1, phash=flip(BASE, 4))], taken)), [(0, [1])])

    def test_flat_pictures_are_never_similar(self):
        # A black frame, a clean sky and a plain wall share a hash that says nothing about them.
        for phash in (FLAT, "0000000000000000"):
            self.assertEqual(similar([rec(0, phash=phash), rec(1, phash=phash)], {}), [], phash)
            self.assertEqual(similar([rec(0, phash=phash), rec(1, phash=phash)]), [], phash)

    def test_generated_flat_pictures_of_different_colours_are_not_similar(self):
        records = []
        for number, color in enumerate(((200, 0, 0), (0, 0, 200))):
            picture = Image.new("RGB", (640, 480), color)
            records.append(rec(number, phash=media.phash(picture), sharpness=media.sharpness(picture)))
        self.assertEqual(records[0]["phash"], records[1]["phash"])
        self.assertEqual(similar(records, {}), [])

    def test_placeholder_without_hash_ignored(self):
        records = [rec(0, phash=None, sharpness=None, error="cannot identify"),
                   rec(1, phash=None, sharpness=None), rec(2, error="damaged"), rec(3, error="damaged")]
        self.assertEqual(similar(records), [])
        self.assertEqual(blur.blurry(records, labelled(records), set()), set())

    def test_excluded_files_are_neither_kept_nor_taken(self):
        records = [rec(0, sharpness=900.0), rec(1), rec(2, sharpness=50.0)]
        self.assertEqual(pairs(similar(records, exclude={0})), [(1, [2])])

    def test_a_file_without_a_label_is_left_alone(self):
        records = [rec(0), rec(1)]
        self.assertEqual(similar(records, labels=labelled(records[:1])), [])


class LookalikeTest(TempCase):
    def test_marks_the_nearest_library_picture(self):
        library = [entry(r"C:\sorted\Pets\far.jpg", phash=flip(BASE, 2)),
                   entry(r"C:\sorted\Pets\near.jpg", phash=flip(BASE, 1))]
        self.assertEqual(dupes.library_lookalikes([rec(7)], library, set()), {7: r"C:\sorted\Pets\near.jpg"})

    def test_no_time_is_known_so_two_bits_at_most(self):
        record = rec(0)
        self.assertEqual(dupes.library_lookalikes([record], [entry(r"C:\s\a.jpg", phash=flip(BASE, 3))], set()), {})
        self.assertEqual(dupes.library_lookalikes([record], [entry(r"C:\s\a.jpg", phash=flip(BASE, 2))], set()),
                         {0: r"C:\s\a.jpg"})

    def test_only_comparable_records_are_marked(self):
        records = [rec(0, r"C:\b\a.png"), rec(1, kind="video"), rec(2, phash=None), rec(3, error="damaged"),
                   rec(4), rec(5, phash=FLAT), rec(6)]
        library = [entry(r"C:\s\a.jpg"), entry(r"C:\s\flat.jpg", phash=FLAT)]
        self.assertEqual(dupes.library_lookalikes(records, library, {4}), {6: r"C:\s\a.jpg"})

    def test_only_comparable_library_files_count(self):
        library = [entry(r"C:\s\a.png"), entry(r"C:\s\a.mp4", kind="video"), entry(r"C:\s\b.jpg", phash=None),
                   entry(r"C:\s\_Review\duplicates\c.jpg")]
        self.assertEqual(dupes.library_lookalikes([rec(0)], library, set()), {})
        self.assertEqual(dupes.library_lookalikes([rec(0)], [], set()), {})


class BlurTest(TempCase):
    def picture(self, number: int, name: str, im: Image.Image) -> dict:
        """A record for a generated picture, measured as the scan measures it."""
        path = self.tmp / name
        im.save(path)
        shown = media.open_image(path)
        return rec(number, str(path), phash=media.phash(shown), sharpness=media.sharpness(shown),
                   w=shown.width, h=shown.height)

    def shapes(self, low: int = 0, middle: int = 128, high: int = 255) -> Image.Image:
        """Many sharp-edged rectangles, dark and light, on a middle grey. Always the same layout."""
        im = Image.new("L", (640, 480), middle)
        draw = ImageDraw.Draw(im)
        rng = np.random.default_rng(0)
        for number in range(40):
            x, y = int(rng.integers(0, 600)), int(rng.integers(0, 440))
            width, height = int(rng.integers(20, 90)), int(rng.integers(20, 90))
            draw.rectangle((x, y, x + width, y + height), fill=(low, high)[number % 2])
        return im

    def scene(self, number: int, name: str, radius: float = 0) -> dict:
        return self.picture(number, name, self.shapes().filter(ImageFilter.GaussianBlur(radius)))

    def spotted(self, base: int, spot: int, shading: int) -> Image.Image:
        """A faintly shaded ground with three soft spots that cover under 1 % of it."""
        cells = np.random.default_rng(3).integers(-shading, shading + 1, (6, 8)).astype(np.float32)
        ground = base + np.asarray(Image.fromarray(cells).resize((640, 480), Image.Resampling.BICUBIC))
        mask = Image.new("L", (640, 480), 0)
        draw = ImageDraw.Draw(mask)
        for x, y in ((100, 90), (420, 200), (260, 380)):
            draw.ellipse((x - 14, y - 14, x + 14, y + 14), fill=255)
        part = np.asarray(mask, dtype=np.float32) / 255
        mixed = np.round(ground * (1 - part) + spot * part).clip(0, 255).astype(np.uint8)
        return Image.fromarray(mixed).filter(ImageFilter.GaussianBlur(3))

    def fur(self, seed: int) -> Image.Image:
        """Fine crisp detail of modest contrast over 37 % of a plain picture."""
        cells = np.random.default_rng(seed).integers(-38, 39, (240, 119))
        picture = np.full((480, 640), 120)
        picture[:, :237] += np.repeat(np.repeat(cells, 2, axis=0), 2, axis=1)[:, :237]
        return Image.fromarray(picture.clip(0, 255).astype(np.uint8))

    def snow(self) -> Image.Image:
        """Bright snow with crisp, faint grain over its lower half."""
        cells = np.random.default_rng(1).integers(-30, 31, (240, 320))
        picture = np.full((480, 640), 215)
        picture[240:] += np.repeat(np.repeat(cells, 2, axis=0), 2, axis=1)[240:]
        return Image.fromarray(picture.clip(0, 255).astype(np.uint8))

    def with_soft_patches(self, scene: Image.Image, value: int, softness: float, *boxes) -> Image.Image:
        mask = Image.new("L", scene.size, 0)
        for box in boxes:
            ImageDraw.Draw(mask).ellipse(box, fill=255)
        return Image.composite(Image.new("L", scene.size, value), scene,
                               mask.filter(ImageFilter.GaussianBlur(softness)))

    def assert_would_be_flagged_if_judged(self, record: dict):
        """The record gets past the sharpness and hash tests, so only a look at it can save it."""
        self.assertGreater(record["sharpness"], 0)
        self.assertLess(record["sharpness"], blur.BLUR_THRESHOLD)
        self.assertGreaterEqual(int(record["phash"], 16).bit_count(), 24)

    def test_blur_flags_blurred_not_keeper(self):
        records = [self.scene(0, "sharp.jpg"), self.scene(1, "blurred.jpg", radius=4),
                   self.scene(2, "keeper.jpg", radius=4)]
        self.assertGreater(records[0]["sharpness"], blur.BLUR_THRESHOLD)
        self.assert_would_be_flagged_if_judged(records[1])
        self.assertEqual(blur.blurry(records, labelled(records), {2}), {1})
        self.assertEqual(blur.blurry(records, labelled(records), set()), {1, 2})

    def test_only_a_value_between_zero_and_the_threshold_is_blurry(self):
        record = self.scene(0, "blurred.jpg", radius=4)
        for value, flagged in ((blur.BLUR_THRESHOLD, set()), (blur.BLUR_THRESHOLD - 0.001, {0}), (0.001, {0}),
                               (0.0, set()), (-0.001, set()), (-1.0, set()), (None, set())):
            record["sharpness"] = value
            self.assertEqual(blur.blurry([record], labelled([record]), set()), flagged, value)

    def test_documents_screens_png_never_similar_or_blurry(self):
        photo = self.scene(0, "blurred.jpg", radius=4)
        copy = dict(photo, id=1, sha256="sha1")
        both = [photo, copy]
        self.assertEqual(pairs(similar(both)), [(0, [1])])  # without an exemption: both caught
        self.assertEqual(blur.blurry(both, labelled(both), set()), {0, 1})
        for key in ("docs", "memes", "screenshots"):
            self.assertEqual(similar(both, labels=labelled(both, key)), [], key)
            self.assertEqual(blur.blurry(both, labelled(both, key), set()), set(), key)
        self.assertEqual(dupes.NO_SIMILAR, {"docs", "memes", "screenshots"})
        pngs = [self.scene(0, "blurred.png", radius=4)]
        pngs.append(dict(pngs[0], id=1))
        self.assert_would_be_flagged_if_judged(pngs[0])
        self.assertEqual(similar(pngs), [])
        self.assertEqual(blur.blurry(pngs, labelled(pngs), set()), set())

    def test_a_file_without_a_label_is_not_blurry(self):
        record = self.scene(0, "blurred.jpg", radius=4)
        self.assertEqual(blur.blurry([record], {}, set()), set())

    def test_a_sharp_subject_on_a_soft_background_is_not_blurry(self):
        scene = self.shapes().filter(ImageFilter.GaussianBlur(6))
        blurred = self.picture(0, "all soft.jpg", scene)
        scene.paste(self.shapes().crop((100, 100, 230, 200)), (300, 200))
        subject = self.picture(1, "subject.jpg", scene)
        self.assertEqual(blur.blurry([blurred, subject], labelled([blurred, subject]), set()), {0})

    def test_sharp_fur_beside_a_soft_window_is_not_blurry(self):
        scene = self.with_soft_patches(self.fur(1), 255, 4, (470, 150, 570, 270))  # judged: 2 % of the tiles
        record = self.picture(0, "fur.jpg", scene)
        self.assertLess(record["sharpness"], 0)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())

    def test_sharp_snow_with_a_soft_dark_object_is_not_blurry(self):
        scene = self.with_soft_patches(self.snow(), 40, 5, (420, 50, 510, 160))  # judged: 1.8 % of the tiles
        record = self.picture(0, "snow.jpg", scene)
        self.assertLess(record["sharpness"], 0)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())

    def test_in_a_burst_beside_a_soft_window_the_sharp_shot_is_kept(self):
        window = (470, 150, 540, 230)
        # The window is soft in both shots; in the blurred one it is as soft, or the focus is on it.
        for seed, window_in_blurred in ((1, 6), (2, 4), (3, 4)):
            sharp = self.picture(0, f"holiday {seed} (1).jpg",
                                 self.with_soft_patches(self.fur(seed), 245, 6, window))
            soft_fur = self.fur(seed).filter(ImageFilter.GaussianBlur(3))
            blurred = self.picture(1, f"IMG_{seed}.jpg",  # the more original name: only sharpness can lose it
                                   self.with_soft_patches(soft_fur, 245, window_in_blurred, window))
            burst = [dict(sharp, phash=BASE), dict(blurred, phash=BASE)]
            self.assertGreaterEqual(sharp["sharpness"], blurred["sharpness"], seed)
            self.assertEqual(pairs(similar(burst)), [(0, [1])], seed)

    def test_known_limit_a_large_soft_area_hides_a_faint_sharp_subject(self):
        # The fur is crisp but too faint to judge, and the soft patches cover enough to speak for the picture.
        lamps = [(x, y, x + 70, y + 70) for x in (260, 383, 506) for y in range(10, 480, 94)]
        record = self.picture(0, "fur and lamps.jpg", self.with_soft_patches(self.fur(1), 245, 5, *lamps))
        self.assertGreater(record["sharpness"], 0)
        self.assertLess(record["sharpness"], blur.BLUR_THRESHOLD)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), {0})

    def test_a_noisy_clear_sky_is_not_blurry(self):
        sky = np.repeat(np.linspace(150, 215, 480)[:, None], 640, axis=1)
        sky = sky + np.random.default_rng(1).normal(0, 2, sky.shape)
        record = self.picture(0, "sky.jpg", Image.fromarray(np.round(sky).clip(0, 255).astype(np.uint8)))
        self.assertGreaterEqual(int(record["phash"], 16).bit_count(), 24)  # no exemption applies
        grey = np.asarray(media.open_image(record["path"]).convert("L"))
        self.assertGreater(np.percentile(grey, 99) - np.percentile(grey, 1), 24)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())

    def test_a_flat_picture_is_not_blurry(self):
        sky = np.repeat(np.linspace(150, 215, 480)[:, None], 640, axis=1).astype(np.uint8)
        for number, im in enumerate((Image.fromarray(sky), Image.new("L", (640, 480), 180),
                                     Image.new("L", (640, 480), 0))):
            record = self.picture(number, f"flat{number}.jpg", im)
            self.assertEqual(blur.blurry([record], labelled([record]), set()), set(), number)

    def test_a_picture_of_nearly_one_tone_is_not_blurry(self):
        # The same soft spots on a wall of one tone and on a wall with more shading. So few spots are
        # not enough to judge sharpness by, so a value that would count is put in.
        records = [self.picture(0, "one tone.jpg", self.spotted(180, 10, 3)),
                   self.picture(1, "shaded.jpg", self.spotted(150, 10, 30))]
        for record in records:
            record["sharpness"] = 0.1
            self.assert_would_be_flagged_if_judged(record)
        self.assertEqual(blur.blurry(records, labelled(records), set()), {1})

    def test_a_nearly_black_picture_is_not_blurry(self):
        # The same soft lamps in the dark and on a lit wall, with a sharpness that would count put in.
        records = [self.picture(0, "night.jpg", self.spotted(6, 235, 4)),
                   self.picture(1, "day.jpg", self.spotted(106, 235, 30))]
        for record in records:
            record["sharpness"] = 0.1
            self.assert_would_be_flagged_if_judged(record)
        self.assertEqual(blur.blurry(records, labelled(records), set()), {1})

    def test_a_twelve_bit_tiff_that_decodes_nearly_black_is_not_blurry(self):
        # 12 bits stored in 16: read as 16-bit, everything lands between 0 and 15.
        soft = self.shapes(0, 6, 15).filter(ImageFilter.GaussianBlur(4))
        record = self.picture(0, "scan.tif", Image.fromarray(np.asarray(soft, dtype=np.uint16) * 273))
        self.assertLessEqual(np.asarray(media.open_image(record["path"])).max(), 15)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())

    def test_a_file_that_cannot_be_looked_at_is_not_blurry(self):
        record = self.scene(0, "blurred.jpg", radius=4)
        self.assertEqual(blur.blurry([record], labelled([record]), set()), {0})
        with mock.patch.object(safety, "ensure_readable", side_effect=safety.Skip("online only")), \
                mock.patch.object(Image, "open") as opened:
            self.assertEqual(blur.blurry([record], labelled([record]), set()), set())
            opened.assert_not_called()
        (self.tmp / "blurred.jpg").write_bytes(b"no longer a picture")
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())
        record["path"] = str(self.tmp / "gone.jpg")
        self.assertEqual(blur.blurry([record], labelled([record]), set()), set())

    def test_sharp_files_are_not_opened_again(self):
        records = [rec(number, str(self.tmp / "absent.jpg"), sharpness=value)
                   for number, value in enumerate((50.0, blur.BLUR_THRESHOLD, 0.0, -0.5))]
        with mock.patch.object(media, "open_image") as opened:
            self.assertEqual(blur.blurry(records, labelled(records), set()), set())
        opened.assert_not_called()


class SpeedTest(TempCase):
    def test_20000_hashes_under_20s(self):
        # Unrelated hashes are the worst case: nearly every file has to be compared as a keeper.
        values = np.random.default_rng(1).integers(0, 2 ** 64, 20000, dtype=np.uint64)
        records = [rec(n, phash=f"{int(v):016x}") for n, v in enumerate(values)]
        records[19998]["phash"] = records[19999]["phash"] = BASE
        taken = {n: NOON for n in range(len(records))}
        labels = labelled(records)
        start = time.perf_counter()
        groups = dupes.similar_groups(records, labels, taken, set())
        seconds = time.perf_counter() - start
        self.assertIn((19998, [19999]), pairs(groups))
        self.assertLess(seconds, 20)
