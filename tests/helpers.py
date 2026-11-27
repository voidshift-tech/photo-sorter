"""Shared test tools: a scratch folder per test, generated photos and folder snapshots."""
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pillow_heif
from PIL import Image

pillow_heif.register_heif_opener()

EXIF_IFD = 0x8769
DATE_TIME_ORIGINAL = 36867
LENS_MODEL = 42036


class TempCase(unittest.TestCase):
    """Gives self.tmp, a scratch folder, and keeps app data inside it."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tmp = Path(folder.name).resolve()
        env = mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(self.tmp / "data")})
        env.start()
        self.addCleanup(env.stop)


def make_photo(path, color, size=(640, 480), taken: str | None = None, lens: str | None = None,
               noise_seed: int | None = None) -> Path:
    """Write a generated picture; the file extension picks the format.

    taken is "YYYY:MM:DD HH:MM:SS". noise_seed adds a repeatable pattern of blocks
    that looks the same at every size, so one seed can be saved at two resolutions.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    im = Image.new("RGB", size, color)
    if noise_seed is not None:
        cells = np.random.default_rng(noise_seed).integers(-90, 91, (24, 32, 3), dtype=np.int16)
        rows = np.arange(size[1]) * 24 // size[1]
        columns = np.arange(size[0]) * 32 // size[0]
        pixels = np.asarray(im, dtype=np.int16) + cells[rows[:, None], columns]
        im = Image.fromarray(pixels.clip(0, 255).astype(np.uint8))
    options = {}
    if taken is not None or lens is not None:
        exif = Image.Exif()
        details = exif.get_ifd(EXIF_IFD)
        if taken is not None:
            details[DATE_TIME_ORIGINAL] = taken
        if lens is not None:
            details[LENS_MODEL] = lens
        options["exif"] = exif.tobytes()
    im.save(path, **options)
    return path


def snapshot(folder) -> dict[str, str]:
    """SHA-256 of every file under folder, keyed by its relative path with forward slashes."""
    folder = Path(folder)
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file()}
