"""Labels photos and videos with a CLIP model that runs on this laptop. Nothing is sent anywhere.

A picture goes to the folder whose text prompts it is closest to. Hints from the file name, the
screen shape and the camera narrow or tip that choice.

    python scripts/label_local.py --embed    prepares the folder prompts, at setup and after an edit
"""
import hashlib
import json
import os
import sys
from pathlib import Path

os.environ["HF_HUB_OFFLINE"] = "1"  # tokenizers brings huggingface-hub, which must stay off the network

import numpy as np
from PIL import Image

import common
import get_model
import media
import runtime

UNSURE_TOP = 0.45  # unsure when the best folder's share is below this,
UNSURE_MARGIN = 0.15  # or when it is ahead of the second by less than this

_SIDE = 224
_MEAN = np.array((0.48145466, 0.4578275, 0.40821073), dtype=np.float32)
_STD = np.array((0.26862954, 0.26130258, 0.27577711), dtype=np.float32)
_TOKENS = 77
_END = "<|endoftext|>"  # also what short texts are padded with
_END_ID = 49407
_BATCH = 8
_FRAMES = (0.1, 0.5, 0.9)  # how far into a video its frames are taken
_SCREENSHOT_NAMES = ("screenshot", "screen shot")
_RECORDING_NAMES = ("screen recording", "screenrecord", "screen_recording")
_SCREENSHOT_FOLDERS = {"docs", "memes", "screenshots"}
_SCREEN_SIZES = {(1920, 1080), (1366, 768), (1536, 864), (2560, 1440), (3840, 2160)}


def _unit(rows: np.ndarray) -> np.ndarray:
    return rows / np.linalg.norm(rows, axis=-1, keepdims=True)


def _crop(im: Image.Image) -> Image.Image:
    """The centre square in RGB at the model's size: shortest side to 224, bicubic.

    Only the square is resized, so a very long picture costs no extra memory. Cropping a
    picture that has been cropped already changes nothing.
    """
    im = im.convert("RGB")
    side = min(im.size)
    left, top = (im.width - side) / 2, (im.height - side) / 2
    return im.resize((_SIDE, _SIDE), Image.Resampling.BICUBIC, box=(left, top, left + side, top + side))


class Clip:
    """The CLIP model in a local folder. Each half is loaded the first time it is needed.

    Inputs go through the model one at a time. It is quantized, so its answer for one input
    shifts with whatever else is in the same run, and a photo's folder must not depend on that.
    """

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._sessions = {}
        self._tokenizer = None

    def _run(self, half: str, feed: str, output: str, inputs) -> np.ndarray:
        session = self._sessions.get(half)
        if session is None:
            ort = runtime.load_ort()
            options = ort.SessionOptions()
            options.intra_op_num_threads = max(1, os.cpu_count() // 2)
            session = self._sessions[half] = ort.InferenceSession(
                str(self.folder / "onnx" / f"{half}_model_quantized.onnx"),
                sess_options=options, providers=["CPUExecutionProvider"])
        return _unit(np.stack([session.run([output], {feed: one[None]})[0][0] for one in inputs]))

    def image_embeds(self, images: list[Image.Image]) -> np.ndarray:
        """One unit row per picture."""
        pixels = ((np.asarray(_crop(im), dtype=np.float32) / 255 - _MEAN) / _STD for im in images)
        return self._run("vision", "pixel_values", "image_embeds", (p.transpose(2, 0, 1) for p in pixels))

    def _tokens(self, texts: list[str]) -> list[list[int]]:
        if self._tokenizer is None:
            from tokenizers import Tokenizer  # only text needs it; read from the local file only

            tokenizer = Tokenizer.from_file(str(self.folder / "tokenizer.json"))
            tokenizer.enable_truncation(max_length=_TOKENS)
            tokenizer.enable_padding(length=_TOKENS, pad_id=_END_ID, pad_token=_END)
            self._tokenizer = tokenizer
        return [encoded.ids for encoded in self._tokenizer.encode_batch(list(texts))]

    def text_embeds(self, texts: list[str]) -> np.ndarray:
        """One unit row per text."""
        return self._run("text", "input_ids", "text_embeds", np.array(self._tokens(texts), dtype=np.int64))


class FakeClip:
    """A stand-in for test runs: no model, and the same input always gets the same unit row."""

    def image_embeds(self, images: list[Image.Image]) -> np.ndarray:
        return self._rows(im.tobytes() for im in images)

    def text_embeds(self, texts: list[str]) -> np.ndarray:
        return self._rows(text.encode("utf-8", errors="surrogatepass") for text in texts)

    @staticmethod
    def _rows(contents) -> np.ndarray:
        seeds = (int.from_bytes(hashlib.sha256(content).digest()) for content in contents)
        rows = [np.random.default_rng(seed).standard_normal(512) for seed in seeds]
        return _unit(np.array(rows, dtype=np.float32))


def clip_factory():
    """What to call to get a Clip: the model in models/, or FakeClip in a test run that asks.

    PHOTOSORTER_FAKE_CLIP=1 counts only with test data (common.is_test_data()).
    """
    if os.environ.get("PHOTOSORTER_FAKE_CLIP") == "1" and common.is_test_data():
        return FakeClip
    return lambda: Clip(get_model.model_dir())


def prompts_for(cat: dict) -> list[str]:
    """The texts that stand for a folder: its own prompts, else two made from its rule."""
    if cat.get("prompts"):
        return list(cat["prompts"])
    rule = cat.get("rule") or cat["label"]
    return [f"a photo of {rule}", f"{cat['label']}: {rule}"]


def category_matrix(cats: list[dict], clip_factory) -> tuple[list[str], np.ndarray]:
    """The folders' keys, and for each a unit row: the mean of its prompts' embeddings.

    Kept in data_root()/embeddings.npz until a key or a prompt changes. clip_factory is
    called only when the rows have to be made, so a normal sort never loads the text model.
    """
    keys = [cat["key"] for cat in cats]
    prompts = [prompts_for(cat) for cat in cats]
    fingerprint = hashlib.sha256(json.dumps([keys, prompts]).encode("utf-8")).hexdigest()
    cache = common.data_root() / "embeddings.npz"
    try:
        # Opened here because np.load leaves a damaged file open, and an open file cannot be replaced.
        with open(cache, "rb") as f, np.load(f, allow_pickle=False) as saved:
            if str(saved["fingerprint"]) == fingerprint:
                return keys, saved["matrix"]
    except Exception:  # absent, or damaged in any way: it only has to be made again
        pass
    embeds = clip_factory().text_embeds([prompt for own in prompts for prompt in own])
    ends = np.cumsum([len(own) for own in prompts])[:-1]
    matrix = _unit(np.stack([own.mean(axis=0) for own in np.split(embeds, ends)]))
    partial = cache.with_name("embeddings.tmp.npz")  # savez adds ".npz" to any other ending
    np.savez(partial, fingerprint=fingerprint, matrix=matrix)
    os.replace(partial, cache)  # the app's own cache file
    return keys, matrix


def hints(record: dict) -> dict:
    """What the file itself suggests: {"only": folder keys or None, "bonus": {key: cosine}}."""
    name = record["name"].casefold()
    width, height = record["w"], record["h"]
    screen_shaped = (record["ext"] == ".png" and not record["exif"]["make"] and width > 0
                     and (height / width >= 1.7 or (width, height) in _SCREEN_SIZES))
    only = set()
    if screen_shaped or any(part in name for part in _SCREENSHOT_NAMES):
        only |= _SCREENSHOT_FOLDERS
    if any(part in name for part in _RECORDING_NAMES):
        only.add("vscreen")
    front = "front" in (record["exif"]["lens"] or "").casefold()
    return {"only": only or None, "bonus": {"selfies": 0.02} if front else {}}


def decide(embed: np.ndarray, keys: list[str], matrix: np.ndarray, cats: list[dict], record: dict) -> dict:
    """The folder for a picture's embedding: {"key", "unsure", "score"}.

    Only folders of the record's kind count, narrowed by its hints when any of the hinted
    folders exist. The score is the chosen folder's share of a softmax over those.
    """
    kinds = {cat["key"]: cat["kind"] for cat in cats}
    found = hints(record)
    allowed = [row for row, key in enumerate(keys) if kinds.get(key) == record["kind"]]
    if found["only"]:
        allowed = [row for row in allowed if keys[row] in found["only"]] or allowed
    logits = np.array([100 * (np.dot(matrix[row], embed) + found["bonus"].get(keys[row], 0))
                       for row in allowed], dtype=np.float64)
    shares = np.exp(logits - logits.max())
    shares /= shares.sum()
    order = np.argsort(-shares, kind="stable")
    top = float(shares[order[0]])
    second = float(shares[order[1]]) if len(order) > 1 else 0.0
    return {"key": keys[allowed[order[0]]],
            "unsure": top < UNSURE_TOP or top - second < UNSURE_MARGIN, "score": top}


def _catch_all(cats: list[dict], kind: str) -> dict:
    """For what cannot be looked at: the last folder of its kind, unsure."""
    return {"key": [cat["key"] for cat in cats if cat["kind"] == kind][-1], "unsure": True, "score": 0.0}


def _pictures(record: dict, thumbs: Path) -> list[Image.Image]:
    """What the model is shown for a record, already cut to size; empty when nothing is usable."""
    if record["error"]:
        return []  # its preview is only a placeholder
    if record["kind"] == "video":
        frames = []
        for at in sorted({record["duration"] * part for part in _FRAMES}):  # one if the length is unknown
            try:
                frame = media.video_frame(record["path"], at)  # checks that the file may be read
            except Exception:  # gone, locked, online only or a cloud error since the scan
                continue
            if frame is not None:
                frames.append(_crop(frame))
        if frames:
            return frames
    try:  # the scan's preview: the centre square, in the app's own data folder
        with Image.open(thumbs / f"{record['id']}.jpg", formats=("JPEG",)) as preview:
            return [_crop(preview)]
    except Exception:  # missing or damaged
        return []


def label(records: list[dict], cats: list[dict], clip, keys: list[str], matrix: np.ndarray, thumbs: Path,
          progress=None, on_batch=None) -> dict[str, dict]:
    """decide() for every scan record, keyed by str(id).

    A photo is judged by the scan's preview thumbs/<id>.jpg, so the original is not opened again.
    A video is judged by the mean of three of its frames, or by its preview if none can be read.
    A record with an error, or with nothing to look at, goes to the last folder of its kind.

    Records are taken eight at a time. progress(done, total) follows each record, and
    on_batch(labels) is given everything labelled so far after each eight.
    """
    labels = {}
    for start in range(0, len(records), _BATCH):
        batch = records[start:start + _BATCH]
        pictures = [_pictures(record, Path(thumbs)) for record in batch]
        shown = [picture for own in pictures for picture in own]
        rows = [row for first in range(0, len(shown), _BATCH)
                for row in clip.image_embeds(shown[first:first + _BATCH])]
        for done, (record, own) in enumerate(zip(batch, pictures), start + 1):
            if own:
                mean, rows = _unit(np.mean(rows[:len(own)], axis=0)), rows[len(own):]
                labels[str(record["id"])] = decide(mean, keys, matrix, cats, record)
            else:
                labels[str(record["id"])] = _catch_all(cats, record["kind"])
            if progress:
                progress(done, len(records))
        if on_batch:
            on_batch(dict(labels))
    return labels


def main(arguments: list[str]) -> int:
    if arguments != ["--embed"]:
        print("usage: python scripts/label_local.py --embed", file=sys.stderr)
        return 2
    keys, _ = category_matrix(common.categories(), clip_factory())
    print(f"The prompts for {len(keys)} folders are ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
