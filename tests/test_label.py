import gc
import hashlib
import http.client
import io
import json
import math
import os
import subprocess
import sys
import unittest
import urllib.error
import warnings
from unittest import mock

import numpy as np
from PIL import Image

import common
import get_model
import label_local
import media
import runtime
import safety
from tests.helpers import TempCase

KEYS = ["selfies", "food", "docs", "memes", "screenshots", "vscreen", "vclips"]
CATS = [{"key": key, "kind": "video" if key.startswith("v") else "photo", "label": key.title(),
         "rule": f"all {key}"} for key in KEYS]
EYE = np.eye(len(KEYS), dtype=np.float32)
RED, GREEN, BLUE = (255, 0, 0), (0, 255, 0), (0, 0, 255)


def pinned(files: dict[str, bytes]) -> dict:
    return {name: ("sha256", hashlib.sha256(data).hexdigest()) for name, data in files.items()}


def fake_fetch(served: dict[str, bytes], asked: list):
    """Stands in for urlopen: answers by the end of the address and notes what was asked for."""
    def fetch(url):
        asked.append(url)
        name = next(name for name in served if url.endswith("/" + name))
        return io.BytesIO(served[name])

    return fetch


def record(number=0, name="IMG_0001.jpg", kind="photo", **changes) -> dict:
    """The parts of a scan record that labelling reads. The path leads nowhere."""
    made = {"id": number, "path": f"Q:\\nowhere\\{name}", "name": name,
            "ext": os.path.splitext(name)[1].casefold(), "kind": kind, "w": 4000, "h": 3000,
            "duration": 0.0, "error": None,
            "exif": {"taken": None, "lens": None, "make": "Maker", "model": None}}
    made["exif"].update(changes.pop("exif", {}))
    made.update(changes)
    return made


def vector(spare="vclips", **cosines) -> np.ndarray:
    """A unit vector with these cosines against the rows of EYE; `spare` takes up the rest."""
    made = np.array([cosines.get(key, 0.0) for key in KEYS], dtype=np.float64)
    made[KEYS.index(spare)] = math.sqrt(1 - np.sum(made ** 2))
    return made


def photo_vector(**probabilities) -> np.ndarray:
    """A unit vector for which the five photo folders come out with these probabilities."""
    return vector(**{key: 0.2 + math.log(p) / 100 for key, p in probabilities.items()})


class ColourClip:
    """Red points at the first folder, green at the second, blue at the third. Notes batch sizes."""

    def __init__(self):
        self.batches = []

    def image_embeds(self, images):
        self.batches.append(len(images))
        rows = np.zeros((len(images), len(KEYS)), dtype=np.float32)
        for row, image in zip(rows, images):
            row[:3] = np.asarray(image.convert("RGB"), dtype=np.float32).mean(axis=(0, 1))
            row /= np.linalg.norm(row)
        return rows


class CountingClip:
    """Text rows picked by the prompt's first letter, so a folder's mean can be worked out."""

    def text_embeds(self, texts):
        rows = np.zeros((len(texts), 4), dtype=np.float32)
        for row, text in zip(rows, texts):
            row["abcd".index(text[0])] = 1
        return rows


class TestModelFiles(TempCase):
    def test_git_sha1_and_sha256(self):
        path = self.tmp / "hello.txt"
        path.write_bytes(b"hello\n")
        # what `git hash-object` and `sha256sum` give for these six bytes
        self.assertTrue(get_model.matches(path, "git-sha1", "ce013625030ba8dba906f756967f9e9ca394464a"))
        self.assertTrue(get_model.matches(
            path, "sha256", "5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03"))
        self.assertFalse(get_model.matches(path, "git-sha1", "0" * 40))
        self.assertFalse(get_model.matches(path, "sha256", "0" * 64))
        self.assertFalse(get_model.matches(self.tmp / "absent", "sha256", "0" * 64))
        with self.assertRaises(ValueError):
            get_model.matches(path, "md5", "0" * 32)

    def test_model_lives_in_the_ignored_models_folder(self):
        self.assertEqual(get_model.model_dir(), common.ROOT / "models" / "clip-vit-base-patch32")

    def test_download_rejects_bad_checksum_and_resumes(self):
        good = {"onnx/a.onnx": b"first file", "b.json": b"second file", "c.json": b"third file"}
        files = pinned(good)
        dest, asked = self.tmp / "model", []
        broken = {**good, "b.json": b"tampered"}
        with self.assertRaisesRegex(ValueError, "b.json"):
            get_model.download(dest, files, fake_fetch(broken, asked))
        self.assertEqual((dest / "onnx" / "a.onnx").read_bytes(), b"first file")
        self.assertEqual(sorted(p.name for p in dest.rglob("*") if p.is_file()), ["a.onnx"])
        self.assertEqual(len(asked), 2, "nothing is fetched after a bad file")

        asked.clear()
        get_model.download(dest, files, fake_fetch(good, asked))
        self.assertEqual([url.rsplit("/", 1)[1] for url in asked], ["b.json", "c.json"])
        for name, data in good.items():
            self.assertEqual((dest / name).read_bytes(), data)
        self.assertEqual(list(dest.rglob("*.part")), [])

    def test_download_uses_the_pinned_revision(self):
        asked = []
        good = {"onnx/a.onnx": b"x"}
        get_model.download(self.tmp, pinned(good), fake_fetch(good, asked))
        self.assertEqual(asked, ["https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/"
                                 "6b7c523703ae26e39be4b03774966f8571c7f523/onnx/a.onnx"])

    def test_command_reports_a_failed_download_in_plain_words(self):
        for failure in (urllib.error.URLError("certificate verify failed"),
                        http.client.IncompleteRead(b"half"), ValueError("b.json: wrong checksum")):
            with self.subTest(failure=failure), \
                    mock.patch.object(get_model, "download", side_effect=failure), \
                    mock.patch("sys.stdout", new_callable=io.StringIO) as printed:
                self.assertEqual(get_model.main(), 1)
                self.assertIn("could not be downloaded", printed.getvalue())

    def test_download_replaces_a_damaged_file_and_keeps_it_on_a_bad_download(self):
        good = {"b.json": b"right"}
        (self.tmp / "b.json").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            get_model.download(self.tmp, pinned(good), fake_fetch({"b.json": b"wrong"}, []))
        self.assertEqual((self.tmp / "b.json").read_bytes(), b"damaged")  # only the .part goes
        get_model.download(self.tmp, pinned(good), fake_fetch(good, []))
        self.assertEqual((self.tmp / "b.json").read_bytes(), b"right")


class FakeOrt:
    """Stands in for the onnxruntime module: notes the sessions made and what each is fed."""

    def __init__(self):
        self.sessions, self.feeds = [], []

    class SessionOptions:
        intra_op_num_threads = 0

    def InferenceSession(self, path, sess_options=None, providers=None):
        self.sessions.append((path, sess_options.intra_op_num_threads, providers))
        feeds = self.feeds

        class Session:
            def run(self, outputs, feed):
                feeds.append((outputs, feed))
                count = len(next(iter(feed.values())))
                return [np.tile(np.array([3.0, 4.0], dtype=np.float32), (count, 1))]

        return Session()


class TestClip(TempCase):
    def setUp(self):
        super().setUp()
        self.ort = FakeOrt()
        loading = mock.patch.object(runtime, "load_ort", return_value=self.ort)
        loading.start()
        self.addCleanup(loading.stop)

    def test_pictures_are_prepared_as_the_model_expects(self):
        wide = Image.new("RGB", (896, 448), RED)
        wide.paste(GREEN, (224, 0, 672, 448))  # exactly what the centre crop keeps
        tall = Image.new("L", (100, 300), 255)
        clip = label_local.Clip(self.tmp)
        rows = clip.image_embeds([wide, tall])
        np.testing.assert_allclose(rows, [[0.6, 0.8], [0.6, 0.8]], rtol=1e-6)  # unit rows
        # one picture per run, so that its neighbours cannot change a picture's answer
        self.assertEqual([(outputs, list(feed)) for outputs, feed in self.ort.feeds],
                         [(["image_embeds"], ["pixel_values"])] * 2)
        first, second = (feed["pixel_values"] for _, feed in self.ort.feeds)
        for pixels in (first, second):
            self.assertEqual((pixels.shape, pixels.dtype), ((1, 3, 224, 224), np.float32))
        mean, std = (0.48145466, 0.4578275, 0.40821073), (0.26862954, 0.26130258, 0.27577711)
        for channel, green, white in zip(range(3), (0, 1, 0), (1, 1, 1)):
            inner = first[0, channel, :, 2:-2]  # bicubic blends a pixel or two at the crop's edge
            np.testing.assert_allclose(inner, (green - mean[channel]) / std[channel], rtol=1e-5)
            np.testing.assert_allclose(second[0, channel], (white - mean[channel]) / std[channel], rtol=1e-5)

    def test_text_is_padded_to_77_tokens_and_run_one_prompt_at_a_time(self):
        clip = label_local.Clip(self.tmp)
        with mock.patch.object(clip, "_tokens", return_value=[[1] * 77, [2] * 77]):
            rows = clip.text_embeds(["one", "two"])
        self.assertEqual(rows.shape, (2, 2))
        self.assertEqual([list(feed) for _, feed in self.ort.feeds], [["input_ids"]] * 2)
        self.assertEqual([outputs for outputs, _ in self.ort.feeds], [["text_embeds"]] * 2)
        for number, (_, feed) in enumerate(self.ort.feeds, 1):
            self.assertEqual((feed["input_ids"].shape, feed["input_ids"].dtype), ((1, 77), np.int64))
            self.assertTrue((feed["input_ids"] == number).all())

    def test_each_session_is_made_once_and_only_when_needed(self):
        clip = label_local.Clip(self.tmp)
        self.assertEqual(self.ort.sessions, [])
        picture = Image.new("RGB", (224, 224))
        clip.image_embeds([picture])
        clip.image_embeds([picture])
        threads = max(1, os.cpu_count() // 2)
        self.assertEqual(self.ort.sessions, [
            (str(self.tmp / "onnx" / "vision_model_quantized.onnx"), threads, ["CPUExecutionProvider"])])
        with mock.patch.object(clip, "_tokens", return_value=[[1] * 77]):
            clip.text_embeds(["one"])
            clip.text_embeds(["one"])
        self.assertEqual([os.path.basename(path) for path, _, _ in self.ort.sessions],
                         ["vision_model_quantized.onnx", "text_model_quantized.onnx"])


class TestPrompts(unittest.TestCase):
    def test_prompts_for_uses_the_folders_own_prompts(self):
        cat = {"key": "food", "label": "Food", "rule": "meals", "prompts": ["a meal", "a drink"]}
        self.assertEqual(label_local.prompts_for(cat), ["a meal", "a drink"])

    def test_prompts_for_falls_back_to_rule_and_name(self):
        cat = {"key": "food", "label": "Food", "rule": "meals"}
        for variant in (cat, {**cat, "prompts": []}):
            self.assertEqual(label_local.prompts_for(variant), ["a photo of meals", "Food: meals"])

    def test_prompts_for_a_folder_without_a_rule_uses_its_name(self):
        self.assertEqual(label_local.prompts_for({"key": "x", "label": "Boats"}),
                         ["a photo of Boats", "Boats: Boats"])

    def test_every_shipped_folder_has_three_to_five_prompts_and_its_rule(self):
        cats = json.loads((common.ROOT / "categories.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cats), 14)
        for cat in cats:
            with self.subTest(cat["key"]):
                self.assertIn(len(cat.get("prompts", [])), (3, 4, 5))
                self.assertTrue(all(isinstance(p, str) and p.strip() for p in cat["prompts"]))
                self.assertTrue(cat["rule"] and cat["emoji"])
        safety.check_categories(cats)


class TestHints(unittest.TestCase):
    SHOTS = {"docs", "memes", "screenshots"}

    def only(self, **changes):
        return label_local.hints(record(**changes))["only"]

    def test_hints_screenshot_front_camera_recording(self):
        for name in ("Screenshot_2024.jpg", "Screen Shot 2020-01-01.png", "my SCREENSHOT.heic"):
            with self.subTest(name):
                self.assertEqual(self.only(name=name), self.SHOTS)
        for name in ("Screen Recording 2024.mp4", "ScreenRecording_1.mov", "screenrecord-1.mp4",
                     "screen_recording_2.mp4"):
            with self.subTest(name):
                self.assertEqual(self.only(name=name, kind="video"), {"vscreen"})
        front = label_local.hints(record(exif={"lens": "Phone 13 FRONT camera 2.71mm f/2.2"}))
        self.assertEqual(front, {"only": None, "bonus": {"selfies": 0.02}})
        back = label_local.hints(record(exif={"lens": "Phone 13 back camera 5.1mm f/1.6"}))
        self.assertEqual(back, {"only": None, "bonus": {}})
        self.assertEqual(label_local.hints(record()), {"only": None, "bonus": {}})

    def test_hints_png_without_a_camera_by_shape_or_screen_size(self):
        no_make = {"make": None}
        for w, h in ((1000, 1700), (1080, 2400), (1920, 1080), (1366, 768), (1536, 864),
                     (2560, 1440), (3840, 2160)):
            with self.subTest(size=(w, h)):
                self.assertEqual(self.only(name="a.png", w=w, h=h, exif=no_make), self.SHOTS)
        for w, h in ((1000, 1699), (1000, 1000), (1920, 1081), (2400, 1080), (0, 0)):
            with self.subTest(size=(w, h)):
                self.assertIsNone(self.only(name="a.png", w=w, h=h, exif=no_make))
        self.assertIsNone(self.only(name="a.png", w=1920, h=1080, exif={"make": "Maker"}))
        self.assertIsNone(self.only(name="a.jpg", w=1920, h=1080, exif=no_make))

    def test_hints_a_name_that_says_both_keeps_both(self):
        self.assertEqual(self.only(name="screenshot of screen recording.png"),
                         self.SHOTS | {"vscreen"})


class TestDecide(unittest.TestCase):
    def decide(self, embed, rec=None, cats=CATS):
        return label_local.decide(embed, KEYS, EYE, cats, rec or record())

    def test_thresholds(self):
        self.assertEqual((label_local.UNSURE_TOP, label_local.UNSURE_MARGIN), (0.45, 0.15))

    def test_decide_picks_nearest_and_marks_unsure(self):
        clear = self.decide(vector(food=1.0))
        self.assertEqual((clear["key"], clear["unsure"]), ("food", False))
        self.assertAlmostEqual(clear["score"], 1.0, places=6)

        sure = self.decide(photo_vector(selfies=0.1, food=0.6, docs=0.1, memes=0.1, screenshots=0.1))
        self.assertEqual((sure["key"], sure["unsure"]), ("food", False))
        self.assertAlmostEqual(sure["score"], 0.6, places=6)

        low = self.decide(photo_vector(selfies=0.15, food=0.4, docs=0.15, memes=0.15, screenshots=0.15))
        self.assertEqual((low["key"], low["unsure"]), ("food", True))  # top under 0.45 only

        close = self.decide(photo_vector(selfies=0.4, food=0.5, docs=0.04, memes=0.03, screenshots=0.03))
        self.assertEqual((close["key"], close["unsure"]), ("food", True))  # margin under 0.15 only
        self.assertIs(type(close["unsure"]), bool)
        self.assertIs(type(close["score"]), float)

    def test_decide_respects_kind_and_only(self):
        looks_like_a_recording = vector(vscreen=0.9, food=0.3, spare="selfies")
        self.assertEqual(self.decide(looks_like_a_recording)["key"], "selfies")
        self.assertEqual(self.decide(looks_like_a_recording, record(name="a.mp4", kind="video"))["key"],
                         "vscreen")
        looks_like_food = vector(food=0.9, memes=0.2)
        shot = record(name="Screenshot_1.jpg")
        self.assertEqual(self.decide(looks_like_food, shot)["key"], "memes")
        recording = record(name="Screen Recording.mp4", kind="video")
        only_one = self.decide(vector(vclips=0.9, spare="food"), recording)
        self.assertEqual(only_one, {"key": "vscreen", "unsure": False, "score": 1.0})

    def test_decide_ignores_a_hint_when_none_of_its_folders_exist(self):
        cats = [c for c in CATS if c["key"] in ("selfies", "food", "vclips")]
        shot = record(name="Screenshot_1.jpg")
        self.assertEqual(self.decide(vector(food=0.9), shot, cats)["key"], "food")
        recording = record(name="Screen Recording.mp4", kind="video")
        self.assertEqual(self.decide(vector(food=0.9), recording, cats)["key"], "vclips")

    def test_decide_front_camera_tips_the_balance_to_selfies(self):
        nearly = vector(food=0.50, selfies=0.49)
        self.assertEqual(self.decide(nearly)["key"], "food")
        front = record(exif={"lens": "front camera"})
        self.assertEqual(self.decide(nearly, front)["key"], "selfies")


class TestCategoryMatrix(TempCase):
    def setUp(self):
        super().setUp()
        self.calls = 0
        self.cats = [{"key": "one", "label": "One", "rule": "r", "prompts": ["a x", "b x"]},
                     {"key": "two", "label": "Two", "rule": "r", "prompts": ["c x"]}]

    def factory(self):
        self.calls += 1
        return CountingClip()

    def test_rows_are_the_unit_mean_of_each_folders_prompts(self):
        keys, matrix = label_local.category_matrix(self.cats, self.factory)
        self.assertEqual(keys, ["one", "two"])
        half = math.sqrt(0.5)
        np.testing.assert_allclose(matrix, [[half, half, 0, 0], [0, 0, 1, 0]], rtol=1e-6)

    def test_matrix_cached_until_prompts_change(self):
        first = label_local.category_matrix(self.cats, self.factory)
        again = label_local.category_matrix(self.cats, self.factory)
        self.assertEqual(self.calls, 1)
        self.assertEqual(again[0], first[0])
        np.testing.assert_array_equal(again[1], first[1])
        self.assertEqual(sorted(p.name for p in common.data_root().iterdir()), ["embeddings.npz"])

        self.cats[0]["label"] = "Renamed"  # its prompts are its own, so nothing to redo
        label_local.category_matrix(self.cats, self.factory)
        self.assertEqual(self.calls, 1)
        self.cats[1]["prompts"] = ["d x"]
        changed = label_local.category_matrix(self.cats, self.factory)
        self.assertEqual(self.calls, 2)
        np.testing.assert_allclose(changed[1][1], [0, 0, 0, 1])
        self.cats[1]["key"] = "other"
        self.assertEqual(label_local.category_matrix(self.cats, self.factory)[0], ["one", "other"])
        self.assertEqual(self.calls, 3)
        label_local.category_matrix(self.cats[::-1], self.factory)
        self.assertEqual(self.calls, 4)

    def test_a_damaged_cache_is_made_again(self):
        label_local.category_matrix(self.cats, self.factory)
        for damage in (b"", b"not an archive", b"PK\x03\x04 cut off"):
            with self.subTest(damage=damage):
                (common.data_root() / "embeddings.npz").write_bytes(damage)
                before = self.calls
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always", ResourceWarning)
                    label_local.category_matrix(self.cats, self.factory)
                    gc.collect()
                self.assertEqual(self.calls, before + 1)
                self.assertEqual([str(w.message) for w in caught], [], "the cache file was left open")


class LabelCase(TempCase):
    def setUp(self):
        super().setUp()
        self.thumbs = self.tmp / "thumbs"
        self.thumbs.mkdir()
        self.clip = ColourClip()

    def thumb(self, number, colour):
        Image.new("RGB", (256, 256), colour).save(self.thumbs / f"{number}.jpg")

    def label(self, records, cats=CATS, **options):
        return label_local.label(records, cats, self.clip, KEYS, EYE, self.thumbs, **options)


class TestLabelPhotos(LabelCase):
    def test_photos_are_read_from_the_scan_previews_and_keyed_by_text_id(self):
        for number, colour in ((3, RED), (7, GREEN), (11, BLUE)):
            self.thumb(number, colour)
        with mock.patch.object(media, "open_image", side_effect=AssertionError("original opened")):
            labels = self.label([record(3), record(7), record(11)])
        self.assertEqual({k: v["key"] for k, v in labels.items()},
                         {"3": "selfies", "7": "food", "11": "docs"})
        self.assertEqual(sorted(labels["3"]), ["key", "score", "unsure"])

    def test_batches_of_eight_with_progress_and_labels_so_far(self):
        records = [record(number) for number in range(19)]
        for number in range(19):
            self.thumb(number, RED)
        progress, batches = [], []
        labels = self.label(records, progress=lambda done, total: progress.append((done, total)),
                            on_batch=lambda so_far: batches.append(list(so_far)))
        self.assertEqual(self.clip.batches, [8, 8, 3])
        self.assertEqual(progress, [(done, 19) for done in range(1, 20)])
        self.assertEqual([len(batch) for batch in batches], [8, 16, 19])
        self.assertEqual(batches[-1], [str(number) for number in range(19)])
        self.assertEqual(len(labels), 19)

    def test_no_records(self):
        self.assertEqual(self.label([]), {})
        self.assertEqual(self.clip.batches, [])

    def test_failed_decode_goes_to_catch_all_unsure(self):
        self.thumb(0, RED)  # a record with an error has a placeholder preview; it is not read
        self.thumb(1, RED)
        (self.thumbs / "3.jpg").write_bytes(b"not a picture")
        self.thumb(4, GREEN)
        records = [record(0, error="damaged"), record(1, "a.mp4", "video", error="damaged"),
                   record(2), record(3), record(4)]
        with mock.patch.object(media, "video_frame", side_effect=AssertionError("video read")):
            labels = self.label(records)
        photo = {"key": "screenshots", "unsure": True, "score": 0.0}
        self.assertEqual(labels["0"], photo)
        self.assertEqual(labels["1"], {"key": "vclips", "unsure": True, "score": 0.0})
        self.assertEqual(labels["2"], photo)  # no preview
        self.assertEqual(labels["3"], photo)  # unreadable preview
        self.assertEqual(labels["4"]["key"], "food")
        self.assertEqual(self.clip.batches, [1])

    def test_catch_all_is_the_last_folder_of_the_kind_in_the_users_order(self):
        cats = [CATS[1], CATS[0], CATS[6], CATS[5]]
        labels = self.label([record(0, error="x"), record(1, "a.mp4", "video", error="x")], cats)
        self.assertEqual([labels["0"]["key"], labels["1"]["key"]], ["selfies", "vscreen"])


class TestLabelVideos(LabelCase):
    CLIPS = [{**CATS[0], "kind": "video"}, {**CATS[1], "kind": "video"}, CATS[6]]

    def video(self, frames, duration=10.0):
        asked = []

        def frame(path, at):
            asked.append(at)
            result = frames[len(asked) - 1]
            if isinstance(result, Exception):
                raise result
            return None if result is None else Image.new("RGB", (640, 360), result)

        with mock.patch.object(media, "video_frame", side_effect=frame):
            labels = self.label([record(5, "a.mp4", "video", duration=duration)], self.CLIPS)
        return labels["5"], asked

    def test_video_is_judged_by_the_mean_of_three_frames(self):
        result, asked = self.video([RED, GREEN, GREEN])
        np.testing.assert_allclose(asked, [1.0, 5.0, 9.0])
        self.assertEqual(self.clip.batches, [3])
        self.assertEqual(result["key"], "food")
        self.assertEqual(self.video([RED, RED, GREEN])[0]["key"], "selfies")

    def test_missing_frames_are_left_out(self):
        result, _ = self.video([None, GREEN, None])
        self.assertEqual(result["key"], "food")
        self.assertEqual(self.clip.batches, [1])

    def test_unknown_length_asks_for_the_first_frame_once(self):
        result, asked = self.video([GREEN], duration=0.0)
        self.assertEqual((asked, result["key"]), ([0.0], "food"))

    def test_no_frames_falls_back_to_the_preview(self):
        self.thumb(5, RED)
        result, _ = self.video([None, None, None])
        self.assertEqual((result["key"], result["unsure"]), ("selfies", False))

    def test_a_video_that_may_no_longer_be_read_falls_back_to_the_preview(self):
        self.thumb(5, GREEN)
        gone = [safety.Skip("online only"), PermissionError("locked"), OSError("cloud")]
        self.assertEqual(self.video(gone)[0]["key"], "food")

    def test_nothing_usable_goes_to_catch_all_unsure(self):
        result, _ = self.video([None, None, None])
        self.assertEqual(result, {"key": "vclips", "unsure": True, "score": 0.0})
        self.assertEqual(self.clip.batches, [])

    def test_a_batch_of_videos_reaches_the_model_eight_pictures_at_a_time(self):
        records = [record(number, "a.mp4", "video", duration=10.0) for number in range(5)]
        with mock.patch.object(media, "video_frame", return_value=Image.new("RGB", (64, 36), GREEN)):
            labels = self.label(records, self.CLIPS)
        self.assertEqual(self.clip.batches, [8, 7])
        self.assertEqual({v["key"] for v in labels.values()}, {"food"})


class TestClipFactory(TempCase):
    def made(self, value):
        with mock.patch.dict(os.environ, {"PHOTOSORTER_FAKE_CLIP": value}):
            return label_local.clip_factory()()

    def test_fake_only_when_asked_for_in_a_test_run(self):
        self.assertIsInstance(self.made("1"), label_local.FakeClip)
        for value in ("", "0", "true"):
            self.assertIsInstance(self.made(value), label_local.Clip)
        with mock.patch.object(common, "is_test_data", return_value=False):
            real = self.made("1")
        self.assertIsInstance(real, label_local.Clip)
        self.assertEqual(real.folder, get_model.model_dir())

    def test_fake_is_deterministic_with_unit_rows(self):
        red, blue = Image.new("RGB", (8, 8), RED), Image.new("RGB", (8, 8), BLUE)
        pictures = label_local.FakeClip().image_embeds([red, blue, red])
        words = label_local.FakeClip().text_embeds(["a", "b"])
        for rows, count in ((pictures, 3), (words, 2)):
            self.assertEqual(rows.shape, (count, 512))
            self.assertEqual(rows.dtype, np.float32)
            np.testing.assert_allclose(np.linalg.norm(rows, axis=1), 1, rtol=1e-6)
        np.testing.assert_array_equal(pictures[0], pictures[2])
        self.assertFalse(np.allclose(pictures[0], pictures[1]))
        np.testing.assert_array_equal(words, label_local.FakeClip().text_embeds(["a", "b"]))

    def run_python(self, arguments, **env):
        return subprocess.run([sys.executable, "-B", *arguments], cwd=self.tmp, capture_output=True,
                              text=True, timeout=120, env={**os.environ, **env})

    def test_embed_command_writes_the_cache(self):
        script = str(common.ROOT / "scripts" / "label_local.py")
        done = self.run_python([script, "--embed"], PHOTOSORTER_FAKE_CLIP="1")
        self.assertEqual(done.returncode, 0, done.stderr)
        with np.load(common.data_root() / "embeddings.npz", allow_pickle=False) as saved:
            self.assertEqual(saved["matrix"].shape, (14, 512))
        self.assertEqual(self.run_python([script]).returncode, 2)

    def test_importing_the_labeller_loads_neither_model_library(self):
        code = ("import os, sys\n"
                f"sys.path.insert(0, {str(common.ROOT / 'scripts')!r})\n"
                "import label_local\n"
                "label_local.Clip(label_local.get_model.model_dir())\n"
                "print([m for m in ('onnxruntime', 'tokenizers') if m in sys.modules],"
                " os.environ['HF_HUB_OFFLINE'])")
        done = self.run_python(["-c", code], HF_HUB_OFFLINE="0")
        self.assertEqual(done.stdout.strip(), "[] 1", done.stderr)


def _model_complete() -> bool:
    return all(get_model.matches(get_model.model_dir() / name, kind, digest)
               for name, (kind, digest) in get_model.FILES.items())


@unittest.skipUnless(_model_complete(), "the model is not downloaded")
class TestRealModel(TempCase):
    def test_tokens_are_77_long_marked_and_padded(self):
        clip = label_local.Clip(get_model.model_dir())
        short, long = clip._tokens(["a photo of a dog", "a very long prompt " * 60])
        self.assertEqual((len(short), len(long)), (77, 77))
        self.assertEqual((short[0], short[6], set(short[6:])), (49406, 49407, {49407}))
        self.assertEqual((long[0], long[-1]), (49406, 49407))

    def test_a_picture_gets_the_same_answer_alone_or_in_company(self):
        clip = label_local.Clip(get_model.model_dir())
        red, blue = Image.new("RGB", (256, 256), RED), Image.new("RGB", (256, 256), BLUE)
        alone = clip.image_embeds([red])[0]
        np.testing.assert_allclose(clip.image_embeds([blue, red, blue])[1], alone, atol=1e-6)

    def test_clip_ranks_colours(self):
        clip = label_local.Clip(get_model.model_dir())
        picture = clip.image_embeds([Image.new("RGB", (256, 256), RED)])
        words = clip.text_embeds(["a plain red image", "a plain blue image"])
        self.assertEqual(picture.shape, (1, 512))
        self.assertEqual(words.shape, (2, 512))
        np.testing.assert_allclose(np.linalg.norm(picture, axis=1), 1, rtol=1e-5)
        np.testing.assert_allclose(np.linalg.norm(words, axis=1), 1, rtol=1e-5)
        red, blue = words @ picture[0]
        self.assertGreater(red, blue)
