"""Decoding photos and videos: pictures, perceptual hash, sharpness, video facts and frames.

The only module that decodes what is inside a photo or video. Videos go through the ffmpeg
that comes with imageio-ffmpeg; it has no ffprobe, so ffmpeg's own printout is read.
"""
import io
import os
import re
import subprocess

import imageio_ffmpeg
import numpy as np
import pillow_heif
from PIL import Image, ImageOps

import safety

pillow_heif.register_heif_opener()

# The picture formats behind common.IMG. Pillow goes by content, not by name, and some of its
# other readers start outside programs (EPS runs Ghostscript). An MPO is read by the JPEG
# reader; listing "MPO" here would make Pillow raise KeyError.
_PICTURE_FORMATS = ("JPEG", "PNG", "HEIF", "WEBP", "GIF", "BMP", "TIFF")
# The video containers behind common.VID. Other formats, such as streaming manifests and
# playlist scripts saved under a video name, make ffmpeg open whatever files they list.
_VIDEO_FORMATS = "mov,matroska,avi"

_EXIF_IFD = 0x8769
_MAKE, _MODEL = 271, 272  # top level
_DATE_ORIGINAL, _DATE_DIGITIZED, _LENS = 36867, 36868, 42036  # in the Exif sub-IFD

_SHARPNESS_SIDE = 512
_TILE = 16
_TILE_CONTRAST = 32  # how far a tile's greys must spread (standard deviation) for it to be judged
_TILE_PERCENTILE = 95  # near the top, so that a part in focus counts for more than soft ones
_MIN_JUDGED_SHARE = 0.04  # with fewer of the tiles judged, a few soft patches would speak for them all
_PROBE_SECONDS = 30
_FRAME_SECONDS = 60

# The first 8 of the 32 DCT-II basis rows: all that the top-left 8x8 of the transform needs.
_DCT = np.cos(np.pi * np.arange(8)[:, None] * (2 * np.arange(32) + 1) / 64)

# Each pattern is tied to the start of a line. Further lines of a metadata value start with
# ":", so text stored in a video cannot pass for one of these lines.
_STREAM = re.compile(r"\s*Stream #")
_VIDEO = re.compile(r"\s*Stream #\d+:\d+[^:]*: Video: ")
_SIZE = re.compile(r", ([1-9]\d*)x([1-9]\d*)(?=[ ,]|$)")
_ROTATION = re.compile(r"^\s*display ?matrix: rotation of (-?\d+(?:\.\d+)?) degrees", re.M | re.I)
_DURATION = re.compile(r"^\s*Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", re.M)
_CREATED = re.compile(r"^\s*creation_time\s*: *(\S+)", re.M)


def open_file(path) -> Image.Image:
    """The picture file as stored, for reading its EXIF. Use it in a `with` block.

    Not turned or converted. Only the formats behind common.IMG are recognised; anything else
    raises PIL.UnidentifiedImageError.
    """
    safety.ensure_readable(path)
    return Image.open(path, formats=_PICTURE_FORMATS)


def open_image(path) -> Image.Image:
    """The picture in RGB, turned as its EXIF says. HEIC included. The file is closed again."""
    with open_file(path) as im:
        im.load()  # a damaged picture fails here, outside the guard below
        try:
            ImageOps.exif_transpose(im, in_place=True)
        except Exception:  # damaged EXIF can raise almost anything; the pixels are still good
            pass
        if im.mode.startswith("I;16"):  # convert() alone would turn everything above 255 white
            return Image.fromarray((np.asarray(im) >> 8).astype(np.uint8)).convert("RGB")
        return im.convert("RGB")


def square(im: Image.Image, size: int) -> Image.Image:
    """The centre square, resized to size x size. For previews only."""
    return ImageOps.fit(im, (size, size), Image.Resampling.LANCZOS)


def phash(im: Image.Image) -> str:
    """A 64-bit perceptual hash of the whole picture, as 16 hex characters."""
    small = im.convert("L").resize((32, 32), Image.Resampling.LANCZOS)
    low = _DCT @ np.asarray(small, dtype=np.float64) @ _DCT.T
    low = np.round(low, 6)  # otherwise rounding noise decides the bits of a flat picture
    return np.packbits(low > np.median(low)).tobytes().hex()


def hamming(a: str, b: str) -> int:
    """How many bits differ between two hashes."""
    return (int(a, 16) ^ int(b, 16)).bit_count()


def _tile_spread(a: np.ndarray) -> np.ndarray:
    """The standard deviation of each whole _TILE x _TILE tile; an edge strip too narrow is left out."""
    down, across = a.shape[0] // _TILE, a.shape[1] // _TILE
    tiles = a[:down * _TILE, :across * _TILE].reshape(down, _TILE, across, _TILE)
    return tiles.std(axis=(1, 3)).ravel()


def sharpness(im: Image.Image) -> float:
    """How crisp the picture's crispest parts are, measured on a greyscale copy at most 512 long.

    Each 16 pixel tile with enough contrast is scored by the spread of its 3x3 Laplacian over the
    spread of its greys, so that contrast cancels out. The result is the 95th percentile of those
    scores: above 0, and mostly about 1 or more where a good part of those tiles is in focus.
    Detail too faint to be judged does not count, however crisp.

    Below 0 means that under 4 % of the picture's tiles have enough contrast to judge, as in a clear
    sky, a dim or faint picture, or one with only a few contrasty patches. Such a value says nothing
    about blur. It is -1 / (1 + variance of the Laplacian), so that of two shots of one scene the
    crisper still ranks higher.
    """
    grey = im.convert("L")
    longest = max(grey.size)
    if longest > _SHARPNESS_SIDE:
        size = tuple(max(1, round(side * _SHARPNESS_SIDE / longest)) for side in grey.size)
        grey = grey.resize(size, Image.Resampling.LANCZOS)
    if min(grey.size) < 3:
        return -1.0
    a = np.asarray(grey, dtype=np.float64)
    inner = a[1:-1, 1:-1]
    edges = a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:] - 4 * inner
    contrast = _tile_spread(inner)
    judged = contrast >= _TILE_CONTRAST
    if not judged.any() or judged.mean() < _MIN_JUDGED_SHARE:  # a thin sliver has no tiles at all
        return float(-1 / (1 + edges.var()))
    return float(np.percentile(_tile_spread(edges)[judged] / contrast[judged], _TILE_PERCENTILE))


def _text(value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    if not isinstance(value, str):
        return None
    return value.replace("\0", "").strip() or None


def exif_info(im: Image.Image) -> dict:
    """Capture date, lens, make and model; each is None when absent or unreadable.

    Call it on the result of open_file: a converted copy may have lost the Exif sub-IFD.
    """
    try:
        exif = im.getexif()
        details = exif.get_ifd(_EXIF_IFD)
        taken = _text(details.get(_DATE_ORIGINAL)) or _text(details.get(_DATE_DIGITIZED))
        return {"taken": taken, "lens": _text(details.get(_LENS)),
                "make": _text(exif.get(_MAKE)), "model": _text(exif.get(_MODEL))}
    except Exception:  # damaged EXIF can raise almost anything; the picture is still good
        return {"taken": None, "lens": None, "make": None, "model": None}


def ffmpeg_exe() -> str:
    return imageio_ffmpeg.get_ffmpeg_exe()


def parse_probe(stderr: str) -> dict:
    """Size, length in seconds and creation time from what ffmpeg prints about a file.

    The size is as shown on screen, so swapped for a quarter turn. An unknown length is 0.0.
    ValueError when there is no video stream; cover art does not count.
    """
    text = stderr.replace("\r", "")
    lines = text.split("\n")
    for number, line in enumerate(lines):
        video = _VIDEO.match(line)
        if video and "(attached pic)" not in line:
            size = _SIZE.search(line, video.end())
            if size:
                break
    else:
        raise ValueError("no video stream")
    width, height = int(size[1]), int(size[2])
    end = next((i for i in range(number + 1, len(lines)) if _STREAM.match(lines[i])), len(lines))
    rotation = _ROTATION.search("\n".join(lines[number + 1:end]))  # this stream's own lines
    if rotation and round(float(rotation[1])) % 180 == 90:
        width, height = height, width
    length, created = _DURATION.search(text), _CREATED.search(text)  # the file's own come first
    duration = int(length[1]) * 3600 + int(length[2]) * 60 + float(length[3]) if length else 0.0
    return {"w": width, "h": height, "duration": duration, "creation_time": created[1] if created else None}


def _input(path) -> list[str]:
    """ffmpeg's input arguments: video containers only, and nothing but local files."""
    return ["-format_whitelist", _VIDEO_FORMATS, "-protocol_whitelist", "file",
            "-i", "file:" + os.fspath(path)]  # "file:" so a name is never read as a protocol


def _ffmpeg(args: list[str], seconds: int) -> subprocess.CompletedProcess:
    """Run ffmpeg without a shell or a console window, giving up after the time limit."""
    return subprocess.run([ffmpeg_exe(), "-hide_banner", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=seconds, creationflags=subprocess.CREATE_NO_WINDOW)


def video_probe(path) -> dict:
    """parse_probe for a video file. ValueError when it cannot be read as a video."""
    safety.ensure_readable(path)
    try:
        done = _ffmpeg(_input(path), _PROBE_SECONDS)
    except subprocess.TimeoutExpired:
        raise ValueError("ffmpeg took too long to read the video") from None
    # The exit code says nothing here: with no output asked for, it is an error even for a good file.
    return parse_probe(done.stderr.decode("utf-8", errors="replace"))


def video_frame(path, at: float) -> Image.Image | None:
    """The frame at `at` seconds, turned as the video says, or None when there is none."""
    safety.ensure_readable(path)
    args = ["-loglevel", "error", "-ss", f"{max(at, 0.0):.3f}", *_input(path),
            "-map", "0:V:0",  # the first video stream that is not cover art
            "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "image2pipe", "-c:v", "png", "pipe:1"]
    try:
        done = _ffmpeg(args, _FRAME_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    if done.returncode != 0 or not done.stdout:
        return None
    try:
        with Image.open(io.BytesIO(done.stdout), formats=("PNG",)) as im:
            return im.convert("RGB")
    except Image.DecompressionBombError:  # a frame too large to hold safely
        return None
