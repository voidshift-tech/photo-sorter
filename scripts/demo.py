"""Make a folder of generated sample files, to try the app on without touching real photos.

    python scripts/demo.py <folder>

The folder must be new or empty, and outside the project. The pictures are drawn shapes and the
videos are ffmpeg's test patterns. Among them are the cases a sort treats specially: exact
copies, chat app copies, a burst, blurred shots, screenshots, a Takeout sidecar, a Live Photo,
a damaged file and names that are not English. Nothing is read, replaced or removed.
"""
import sys

sys.dont_write_bytecode = True  # a run writes nothing into the project

import argparse
import io
import json
import os
import random
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import common
import dupes
import media  # also lets Pillow write HEIC
import safety

_SIZE = (640, 480)
_CHAT_SIZE = (480, 360)  # a chat app sends a smaller picture
_SCREEN_SIZE = (480, 800)
_YEAR = 2026
_MONTHS = (5, 6, 7, 8)
# The folder each drawn subject goes to. Pets come first, so the pictures that are copied are theirs:
# a sort's model reads those drawings as photos every time, and so compares them with their copies.
_DRAWN = (("Camera", ("pets", "selfies", "people", "food", "home")),
          ("Trips", ("travel", "city")),
          ("Saved", ("docs", "memes")))
_NON_ENGLISH = (("Дача", "home"), ("海辺の散歩", "travel"), ("पहाड़", "travel"))
# Name, ffmpeg test source, size, seconds and the creation time written into the file.
_VIDEOS = (("VID_20260510_090000.mp4", "testsrc", "320x240", 3, None),
           ("VID_20260614_183000.mp4", "smptebars", "320x240", 5, None),
           ("Park.mp4", "testsrc", "480x270", 6, "2026-07-12T10:15:00Z"),
           ("Harbour.mov", "smptebars", "270x480", 4, "2026-08-03T17:40:00Z"),
           ("Screen recording.mp4", "testsrc", "360x640", 8, None),
           ("Праздник.mp4", "smptebars", "400x300", 7, None))


def _jitter(rnd: random.Random, colour, spread: int = 26) -> tuple:
    return tuple(max(0, min(255, value + rnd.randint(-spread, spread))) for value in colour)


def _draw(key: str, rnd: random.Random, size=_SIZE) -> Image.Image:
    """A flat drawing that stands for one kind of picture."""
    width, height = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    r = rnd.randint
    if key in ("screenshots", "memes", "docs"):
        dark = key != "docs" and rnd.random() < .5
        d.rectangle((0, 0, width, height), fill=(24, 24, 28) if dark else (246, 246, 248))
        ink = (70, 70, 80) if dark else (205, 205, 212)
        y, left = 40, 56
        if key == "memes":
            d.rectangle((34, 34, width - 34, height // 2), fill=_jitter(rnd, (200, 120, 90), 60))
            y = height // 2 + 30
        if key == "docs":
            d.rectangle((50, 24, width - 50, height - 18), fill=(252, 250, 244), outline=(220, 214, 200))
            ink, y, left = (180, 172, 160), 70, 84
        while y < height - 40:
            d.rounded_rectangle((left, y, left + r(width // 4, width * 2 // 3), y + 14), 7, fill=ink)
            y += r(30, 52)
        if key == "screenshots" and rnd.random() < .5:
            d.rounded_rectangle((56, height - 100, width - 56, height - 48), 20, fill=(52, 120, 246))
    elif key == "travel":
        sky = _jitter(rnd, rnd.choice([(150, 190, 230), (250, 170, 120), (200, 215, 235)]), 15)
        d.rectangle((0, 0, width, height), fill=sky)
        for layer in range(3):
            base = _jitter(rnd, (90 - layer * 20, 110 - layer * 20, 130 - layer * 15), 15)
            x = r(-150, 300)
            peak = (x + r(180, 320), r(130, 300))
            d.polygon([(x, height), peak, (x + r(480, 660), height)], fill=base)
            if rnd.random() < .6:
                d.polygon([peak, (peak[0] - 34, peak[1] + 48), (peak[0] + 34, peak[1] + 48)], fill=(248, 248, 250))
    elif key == "city":
        d.rectangle((0, 0, width, height), fill=_jitter(rnd, (22, 26, 48), 10))
        x = 0
        while x < width:
            across, tall = r(60, 130), r(150, 400)
            d.rectangle((x, height - tall, x + across, height), fill=_jitter(rnd, (40, 44, 70), 12))
            for window_y in range(height - tall + 18, height - 16, 32):
                for window_x in range(x + 12, x + across - 14, 26):
                    if rnd.random() < .45:
                        d.rectangle((window_x, window_y, window_x + 11, window_y + 15), fill=(250, 214, 120))
            x += across + 8
    elif key == "food":
        d.rectangle((0, 0, width, height), fill=_jitter(rnd, (180, 130, 90), 30))
        middle = r(260, 380)
        d.ellipse((middle - 200, 40, middle + 200, 440), fill=(245, 245, 240))
        for _ in range(7):
            x, y, radius = middle + r(-110, 110), r(130, 350), r(26, 58)
            colour = rnd.choice([(200, 80, 50), (90, 150, 70), (230, 180, 60)])
            d.ellipse((x - radius, y - radius, x + radius, y + radius), fill=_jitter(rnd, colour, 25))
    elif key == "pets":
        d.rectangle((0, 0, width, height), fill=_jitter(rnd, (150, 190, 140), 30))
        fur = _jitter(rnd, rnd.choice([(190, 140, 90), (60, 50, 45), (230, 220, 200)]), 20)
        x = r(220, 420)
        d.ellipse((x - 128, 170, x + 128, 430), fill=fur)
        d.polygon([(x - 108, 230), (x - 90, 90), (x - 18, 190)], fill=fur)
        d.polygon([(x + 108, 230), (x + 90, 90), (x + 18, 190)], fill=fur)
        for eye in (x - 48, x + 48):
            d.ellipse((eye - 15, 262, eye + 15, 292), fill=(25, 25, 25))
    elif key == "home":
        d.rectangle((0, 0, width, height), fill=_jitter(rnd, (215, 205, 190), 20))
        d.rectangle((0, 330, width, height), fill=_jitter(rnd, (150, 120, 95), 20))
        d.rectangle((r(40, 140), r(60, 130), r(260, 380), 280), fill=_jitter(rnd, (70, 90, 120), 30))
        d.rectangle((r(390, 460), r(200, 260), 600, 345), fill=_jitter(rnd, (200, 190, 170), 20))
    else:  # one person for a selfie, a few for a group
        background = rnd.choice([(225, 215, 200), (190, 205, 225), (160, 160, 175), (235, 200, 190)])
        d.rectangle((0, 0, width, height), fill=_jitter(rnd, background, 20))
        count = 1 if key == "selfies" else r(2, 4)
        for number in range(count):
            x = r(250, 390) if count == 1 else 110 + number * (420 // (count - 1))
            scale = 1.0 if count == 1 else 0.6

            def box(across, top, bottom):
                return (x - across * scale, height - top * scale, x + across * scale, height - bottom * scale)

            skin = _jitter(rnd, rnd.choice([(235, 200, 170), (200, 150, 110), (150, 105, 75)]), 12)
            d.ellipse(box(170, 130, -225), fill=(r(40, 220), r(40, 200), r(40, 220)))
            d.ellipse(box(85, 355, 150), fill=skin)
            d.pieslice(box(90, 375, 205), 180, 360, fill=_jitter(rnd, (40, 30, 25), 15))
    return im


def _lit(im: Image.Image, rnd: random.Random) -> Image.Image:
    """Soft, uneven light over a drawing, so that no two of them look nearly the same to a sort."""
    cells = Image.frombytes("L", (4, 3), bytes(rnd.randint(98, 158) for _ in range(12)))
    shade = np.asarray(cells.resize(im.size, Image.Resampling.BICUBIC), dtype=np.int16) - 128
    pixels = np.asarray(im, dtype=np.int16) + shade[..., None]
    return Image.fromarray(pixels.clip(0, 255).astype(np.uint8))


def _street(rnd: random.Random) -> Image.Image:
    """A street at sunset: dark buildings with many lit windows against the sky.

    It measures as sharp as drawn, and keeps enough contrast to be judged as blurry once softened.
    A sort's model takes it for a photo, not a screen or a page, so such shots are compared.
    """
    width, height = _SIZE
    top = np.array(_jitter(rnd, (60, 70, 140), 15))
    bottom = np.array(_jitter(rnd, (255, 150, 90), 15))
    down = np.linspace(0, 1, height)[:, None, None]
    sky = np.broadcast_to(top * (1 - down) + bottom * down, (height, width, 3))
    im = Image.fromarray(sky.astype(np.uint8))
    d = ImageDraw.Draw(im)
    x = -10
    while x < width:
        across, tall = rnd.randint(70, 130), rnd.randint(170, 400)
        d.rectangle((x, height - tall, x + across, height), fill=_jitter(rnd, (28, 30, 48), 14))
        for window_y in range(height - tall + 16, height - 50, 46):
            for window_x in range(x + 12, x + across - 30, 38):
                if rnd.random() < .65:
                    d.rectangle((window_x, window_y, window_x + 22, window_y + 28),
                                fill=_jitter(rnd, (252, 222, 130), 20))
        x += across + rnd.randint(6, 26)
    d.rectangle((0, height - 42, width, height), fill=(48, 48, 52))
    for line in range(rnd.randint(0, 60), width, 110):  # the dashes down the road
        d.rectangle((line, height - 25, line + 56, height - 16), fill=(236, 236, 226))
    return im


def _encoded(im: Image.Image, form: str = "JPEG", taken: datetime | None = None, quality: int = 88) -> bytes:
    """The picture as a file's bytes, with the capture time in its EXIF if one is given."""
    options = {} if form == "PNG" else {"quality": quality}
    if taken is not None:
        exif = Image.Exif()
        exif.get_ifd(0x8769)[36867] = f"{taken:%Y:%m:%d %H:%M:%S}"  # DateTimeOriginal in the Exif sub-IFD
        options["exif"] = exif.tobytes()
    buffer = io.BytesIO()
    im.save(buffer, form, **options)
    return buffer.getvalue()


def _chat_copy(im: Image.Image) -> bytes:
    """The file a chat app would pass on: smaller, compressed harder and without EXIF."""
    return _encoded(im.resize(_CHAT_SIZE, Image.Resampling.LANCZOS), quality=72)


def _hash(data: bytes) -> str:
    with Image.open(io.BytesIO(data)) as im:
        return media.phash(im.convert("RGB"))


def _spread_date(number: int) -> datetime:
    """A time for the numbered picture: the months in turn, days 1 to 28, hours apart within a month.

    The cases made one by one use days 29 and 30, so none of them is close in time to these.
    """
    minutes = number // len(_MONTHS) * 307 % (27 * 24 * 60)
    return datetime(_YEAR, _MONTHS[number % len(_MONTHS)], 1, 9) + timedelta(minutes=minutes)


def _new_path(folder: Path, name: str) -> Path:
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _write(folder: Path, name: str, data: bytes) -> None:
    with open(_new_path(folder, name), "xb") as f:  # never over a file that is there
        f.write(data)


def _video(folder: Path, name: str, source: str, size: str, seconds: int, created: str | None = None) -> None:
    path = _new_path(folder, name)
    metadata = ["-metadata", f"creation_time={created}"] if created else []
    subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-n", "-f", "lavfi",
                    "-i", f"{source}=duration={seconds}:size={size}:rate=10", "-pix_fmt", "yuv420p", *metadata,
                    "file:" + os.fspath(path)],
                   check=True, stdin=subprocess.DEVNULL, capture_output=True, timeout=120,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def _new_or_empty(folder) -> Path:
    """The folder as a full path, or safety.Refused. Nothing is created."""
    folder = Path(os.path.abspath(folder))
    if safety.is_within(folder, common.ROOT):
        raise safety.Refused(f"{folder} is inside the project folder. Choose a folder outside it.")
    if os.path.lexists(folder):
        if not folder.is_dir():
            raise safety.Refused(f"{folder} is a file. Choose a new or empty folder.")
        with os.scandir(folder) as listing:
            if next(listing, None) is not None:
                raise safety.Refused(f"{folder} is not empty. Choose a new or empty folder.")
    return folder


def make(folder: Path, per_folder: int = 12, seed: int = 7) -> dict:
    """Fill a new or empty folder with sample files and return how many of each kind were made.

    per_folder is the number of drawn pictures of each subject, and of screenshots; the special
    cases are the same in number whatever it is. "sidecars" counts a photo with its JSON file and
    "live_pairs" a still with its video; "files" counts every file written. Raises safety.Refused
    for a folder that is in use or inside the project, ValueError for per_folder under 1.
    """
    if per_folder < 1:
        raise ValueError("per_folder must be at least 1")
    folder = _new_or_empty(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(seed)
    noise = np.random.default_rng(seed)

    drawn = [(where, key) for where, keys in _DRAWN for key in keys for _ in range(per_folder)]
    originals = []  # name, picture, time and bytes of those that may be copied
    for number, (where, key) in enumerate(drawn):
        picture, taken = _lit(_draw(key, rnd), rnd), _spread_date(number)
        name = f"IMG_{4000 + number}.jpg"
        data = _encoded(picture, taken=taken)
        _write(folder, f"{where}/{name}", data)
        if where != "Saved":
            originals.append((name, picture, taken, data))

    # Three pictures are sent through a chat app, and three others are downloaded a second time.
    sent = [(original, _chat_copy(original[1])) for original in originals]
    # Shrinking changes some drawings too much to be matched again, so those that stay alike go first.
    # A copy has no capture time, so a sort matches it only within the closer of its two limits.
    sent.sort(key=lambda pair: media.hamming(_hash(pair[0][3]), _hash(pair[1])) > dupes._UNTIMED_BITS)
    shared, others = sent[:3], sent[3:]
    for number, ((_, _, taken, _), copy) in enumerate(shared, 1):
        _write(folder, f"WhatsApp Images/IMG-{taken:%Y%m%d}-WA{number:04d}.jpg", copy)
    downloaded = [original for original, _ in others[:3]]
    for name, _, _, data in downloaded:
        _write(folder, f"Downloads/{Path(name).stem} (1).jpg", data)

    burst = _street(rnd)
    for number in range(3):
        shot = burst.copy()
        x = 300 + 7 * number  # one small thing moves between the shots
        ImageDraw.Draw(shot).ellipse((x, 220, x + 26, 246), fill=(214, 60, 48))
        grain = noise.integers(-3, 4, (_SIZE[1], _SIZE[0], 1))
        shot = Image.fromarray((np.asarray(shot, dtype=np.int16) + grain).clip(0, 255).astype(np.uint8))
        taken = datetime(_YEAR, 6, 29, 18, 30, number)
        _write(folder, f"Camera/IMG_{2001 + number}.jpg", _encoded(shot, taken=taken, quality=92))

    for number, month in enumerate(_MONTHS[:3]):
        soft = _street(rnd).filter(ImageFilter.GaussianBlur(4))
        taken = datetime(_YEAR, month, 30, 12)
        _write(folder, f"Camera/IMG_{2101 + number}.jpg", _encoded(soft, taken=taken, quality=92))

    for number in range(per_folder):
        screen = _draw("screenshots", rnd, _SCREEN_SIZE)
        taken = _spread_date(number)
        _write(folder, f"Screenshots/Screenshot_{taken:%Y%m%d-%H%M%S}.png", _encoded(screen, "PNG"))

    for video in _VIDEOS:
        _video(folder, f"Videos/{video[0]}", *video[1:])

    for (name, key), month in zip(_NON_ENGLISH, _MONTHS):
        taken = datetime(_YEAR, month, 29, 10)
        _write(folder, f"Семья/{name}.jpg", _encoded(_lit(_draw(key, rnd), rnd), taken=taken))

    # A Google Takeout download: the date is in the JSON file beside the photo, not in the photo.
    beach = "Beach day.jpg"
    _write(folder, f"Google Photos/{beach}", _encoded(_lit(_draw("travel", rnd), rnd)))
    stamp = str(int(datetime(_YEAR, 7, 30, 16).timestamp()))
    sidecar = {"title": beach, "photoTakenTime": {"timestamp": stamp}}
    _write(folder, f"Google Photos/{beach}.json", json.dumps(sidecar).encode("utf-8"))

    still = _encoded(_lit(_draw("pets", rnd), rnd), "HEIF", taken=datetime(_YEAR, 8, 29, 11))
    _write(folder, "iPhone/IMG_3001.heic", still)
    _video(folder, "iPhone/IMG_3001.mov", "testsrc", "320x240", 2)

    whole = _encoded(_lit(_draw("food", rnd), rnd))
    _write(folder, "Downloads/damaged.jpg", whole[:len(whole) // 3])  # cut off, as by a broken download

    return {"drawn": len(drawn), "non_english": len(_NON_ENGLISH), "whatsapp": len(shared),
            "exact_duplicates": len(downloaded), "burst": 3, "blurred": 3, "screenshots": per_folder,
            "videos": len(_VIDEOS), "sidecars": 1, "live_pairs": 1, "corrupt": 1,
            "files": sum(len(names) for _, _, names in os.walk(folder))}


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="demo.py", description="Make a folder of generated sample files.")
    parser.add_argument("folder", help="a new or empty folder outside the project")
    options = parser.parse_args(arguments)
    try:
        counts = make(options.folder)
    except (safety.Refused, OSError, subprocess.SubprocessError) as error:
        print(error, file=sys.stderr)
        return 1
    print(f"Sample files written to {os.path.abspath(options.folder)}")
    for kind, count in counts.items():
        print(f"  {kind.replace('_', ' ')}: {count}")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main(sys.argv[1:]))
