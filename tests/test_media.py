import ctypes
import os
import stat
import subprocess
import sys
import unittest
from unittest import mock

import numpy as np
from PIL import EpsImagePlugin, Image, ImageDraw, ImageFilter, PngImagePlugin, UnidentifiedImageError

import common
import media
import safety
from tests import helpers

# What the bundled ffmpeg prints for a tagged, rotated .mov, with the length, size and angle
# changed. The title spreads over several lines that imitate the ones being read, and is
# listed ahead of the real creation time.
PROBE_SAMPLE = """\
Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'file:C:\\clips\\dated.mov':
  Metadata:
    major_brand     : qt
    minor_version   : 512
    compatible_brands: qt
    title           : caf\u00e9 \u65e5\u672c
                    : Video: h264, yuv420p, 11x12
                    : Duration: 09:09:09.00
                    : creation_time : 1999
                    : Display Matrix: rotation of 180.00 degrees
    creation_time   : 2026-03-14T10:00:00.000000Z
    encoder         : Lavf63.1.102
  Duration: 00:00:12.50, start: 0.000000, bitrate: 51 kb/s
  Stream #0:0[0x1]: Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1920x1080 [SAR 1:1 DAR 16:9], 45 kb/s, 25 fps, 25 tbr, 12800 tbn (default)
    Metadata:
      creation_time   : 2026-03-14T10:00:05.000000Z
      handler_name    : VideoHandler
      vendor_id       : FFMP
      encoder         : Lavc63.1.102 libx264
    Side data:
      Display Matrix: rotation of -90.00 degrees
At least one output file must be specified
"""

AUDIO_LINE = ("  Stream #0:0[0x1](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, mono, fltp, "
              "70 kb/s (default)\n")
COVER_LINE = ("  Stream #0:1[0x0]: Video: png, rgb24(pc, gbr/unknown/unknown), 100x60 [SAR 1:1 DAR 5:3], "
              "90k tbr, 90k tbn (attached pic)\n")


# A streaming manifest and a playlist script: text files that name other files for ffmpeg to open.
DASH_SCRIPT = """\
<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" profiles="urn:mpeg:dash:profile:isoff-on-demand:2011"
     type="static" mediaPresentationDuration="PT2S" minBufferTime="PT2S">
 <Period>
  <AdaptationSet mimeType="video/mp4" contentType="video">
   <Representation id="1" codecs="avc1.64000d" width="320" height="240" bandwidth="50000">
    <BaseURL>{target}</BaseURL>
   </Representation>
  </AdaptationSet>
 </Period>
</MPD>
"""
CONCAT_SCRIPT = "ffconcat version 1.0\nfile {target}\n"

EPS_FILE = (b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 20 20\n%%EndComments\n"
            b"0 0 20 20 rectfill\nshowpage\n%%EOF\n")


def deep_greys(seed) -> np.ndarray:
    """320x240 of 16-bit grey blocks, nearly all far brighter than an 8-bit picture can hold."""
    cells = np.random.default_rng(seed).integers(0, 65536, (6, 8)).astype(np.uint16)
    return cells.repeat(40, axis=0).repeat(40, axis=1)


def short_sample(rotation=None) -> str:
    text = "  Duration: 00:00:12.50, start: 0.000000\n  Stream #0:0: Video: h264, yuv420p, 1920x1080\n"
    if rotation is not None:
        text += f"    Side data:\n      Display Matrix: rotation of {rotation} degrees\n"
    return text


def noise(width, height, seed=3) -> Image.Image:
    pixels = np.random.default_rng(seed).integers(0, 256, (height, width, 3), dtype=np.uint8)
    return Image.fromarray(pixels)


def checkerboard(width, height) -> Image.Image:
    rows, columns = np.indices((height, width))
    return Image.fromarray(((rows + columns) % 2 * 255).astype(np.uint8))


def exif_block(top=(), sub=()) -> bytes:
    exif = Image.Exif()
    for tag, value in dict(top).items():
        exif[tag] = value
    details = exif.get_ifd(helpers.EXIF_IFD)
    for tag, value in dict(sub).items():
        details[tag] = value
    return exif.tobytes()


def raw_exif(*entries, tail=b"") -> bytes:
    """A hand-built EXIF block from (tag, type, count, 4 value bytes), for damaged ones."""
    body = b"".join(tag.to_bytes(2, "little") + kind.to_bytes(2, "little") + count.to_bytes(4, "little") + value
                    for tag, kind, count, value in entries)
    return b"Exif\0\0II*\0\x08\0\0\0" + len(entries).to_bytes(2, "little") + body + b"\0\0\0\0" + tail


class ImageCase(helpers.TempCase):
    def two_halves(self, name, **options):
        """40x20: red on the left, blue on the right, saved with the given options."""
        im = Image.new("RGBA", (40, 20), (255, 0, 0, 255))
        ImageDraw.Draw(im).rectangle((20, 0, 39, 19), fill=(0, 0, 255, 255))
        path = self.tmp / name
        im.save(path, **options)
        return path


class TestOpenImage(ImageCase):
    def test_open_image_turns_by_exif_and_returns_rgb(self):
        path = self.two_halves("turned.png", exif=exif_block({274: 6}))
        im = media.open_image(path)
        self.assertEqual((im.mode, im.size), ("RGB", (20, 40)))
        self.assertEqual(im.getpixel((10, 5)), (255, 0, 0))
        self.assertEqual(im.getpixel((10, 35)), (0, 0, 255))

    def test_open_image_leaves_the_file_free_to_move(self):
        path = self.tmp / "moving.gif"
        frames = [Image.new("RGB", (30, 20), colour) for colour in ((255, 0, 0), (0, 255, 0))]
        frames[0].save(path, save_all=True, append_images=frames[1:])
        im = media.open_image(path)
        os.rename(path, self.tmp / "moved.gif")
        self.assertEqual(im.getpixel((0, 0)), (255, 0, 0))

    def test_open_image_rejects_a_cut_off_picture(self):
        path = helpers.make_photo(self.tmp / "cut.jpg", (90, 90, 90), noise_seed=1)
        data = path.read_bytes()
        path.write_bytes(data[:len(data) // 2])
        with self.assertRaises(OSError):
            media.open_image(path)

    def test_open_image_keeps_a_picture_whose_exif_cannot_be_rewritten(self):
        # Orientation 6 plus a date stored as a number pair: Pillow turns it, then fails.
        block = raw_exif((274, 3, 1, b"\x06\0\0\0"), (306, 5, 1, (38).to_bytes(4, "little")),
                         tail=b"\x01\0\0\0\0\0\0\0")
        path = self.two_halves("odd.png", exif=block)
        im = media.open_image(path)
        self.assertEqual((im.mode, im.size), ("RGB", (20, 40)))

    def test_heic_roundtrip(self):
        path = helpers.make_photo(self.tmp / "photo.heic", (200, 40, 40), size=(320, 240))
        # A fresh process, so that only media.py can have taught Pillow to read HEIC.
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); import media; "
                "im = media.open_image(sys.argv[2]); os.rename(sys.argv[2], sys.argv[2] + '.moved'); "
                "print(im.mode, im.width, im.height, *im.getpixel((100, 100)))")
        done = subprocess.run([sys.executable, "-B", "-c", code, str(common.ROOT / "scripts"), str(path)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        mode, *numbers = done.stdout.split()
        width, height, red, green, blue = map(int, numbers)
        self.assertEqual((mode, width, height), ("RGB", 320, 240))
        for got, wanted in ((red, 200), (green, 40), (blue, 40)):
            self.assertAlmostEqual(got, wanted, delta=6)

    def test_square_keeps_only_the_centre(self):
        im = Image.new("RGB", (640, 480), (255, 0, 0))
        ImageDraw.Draw(im).rectangle((80, 0, 559, 479), fill=(0, 255, 0))
        cropped = media.square(im, 96)
        self.assertEqual(cropped.size, (96, 96))
        # The resampling filter reaches a few pixels past the crop, so look just inside it.
        self.assertEqual(cropped.crop((4, 0, 92, 96)).getcolors(), [(88 * 96, (0, 255, 0))])


class TestDeepPictures(helpers.TempCase):
    def test_16_bit_greyscale_keeps_its_detail(self):
        for name, order in (("grey.png", "<u2"), ("grey.tif", "<u2"), ("big_endian.tiff", ">u2")):
            with self.subTest(name):
                hashes = []
                for seed in (1, 2):
                    path = self.tmp / f"{seed}_{name}"
                    greys = deep_greys(seed)
                    Image.fromarray(greys.astype(order)).save(path)
                    im = media.open_image(path)
                    self.assertEqual(im.mode, "RGB")
                    for channel in np.moveaxis(np.asarray(im), 2, 0):
                        np.testing.assert_array_equal(channel, greys >> 8)
                    hashes.append(media.phash(im))
                self.assertGreater(media.hamming(*hashes), 4)


class TestPictureFormats(helpers.TempCase):
    def test_eps_under_a_picture_name_is_refused_without_ghostscript(self):
        path = self.tmp / "holiday.jpg"
        path.write_bytes(EPS_FILE)
        with Image.open(path) as unrestricted:
            self.assertEqual(unrestricted.format, "EPS")  # Pillow goes by content, not by name
        for name in ("open_image", "open_file"):
            with self.subTest(name), \
                    mock.patch.object(EpsImagePlugin, "Ghostscript",
                                      side_effect=AssertionError("Ghostscript was run")) as ghostscript, \
                    mock.patch.object(subprocess, "Popen") as process:
                with self.assertRaises(UnidentifiedImageError):
                    getattr(media, name)(path)
                ghostscript.assert_not_called()
                process.assert_not_called()

    def test_other_picture_kinds_under_a_picture_name_are_refused(self):
        path = self.tmp / "holiday.png"
        Image.new("RGB", (16, 16)).save(path, "PPM")
        with self.assertRaises(UnidentifiedImageError):
            media.open_image(path)

    def test_every_picture_extension_still_opens(self):
        for extension in sorted(common.IMG):
            with self.subTest(extension):
                path = helpers.make_photo(self.tmp / f"photo{extension}", (200, 40, 40), size=(64, 48))
                self.assertEqual(media.open_image(path).size, (64, 48))

    def test_multi_picture_jpeg_opens(self):
        path = self.tmp / "burst.jpg"
        first, second = Image.new("RGB", (64, 48), (200, 40, 40)), Image.new("RGB", (64, 48), (40, 40, 200))
        first.save(path, "MPO", save_all=True, append_images=[second])
        with media.open_file(path) as im:
            self.assertEqual(im.format, "MPO")
        self.assertAlmostEqual(media.open_image(path).getpixel((32, 24))[0], 200, delta=6)


class TestPhash(helpers.TempCase):
    def test_phash_same_image_resized_is_close(self):
        large = helpers.make_photo(self.tmp / "large.jpg", (120, 120, 120), size=(1600, 1200), noise_seed=5)
        small = helpers.make_photo(self.tmp / "small.jpg", (120, 120, 120), size=(320, 240), noise_seed=5)
        first, second = (media.phash(media.open_image(p)) for p in (large, small))
        self.assertLessEqual(media.hamming(first, second), 4)

    def test_phash_differs_when_only_edges_differ(self):
        def blocks(width, height, seed):
            return noise(width // 60, height // 60, seed).resize((width, height), Image.Resampling.NEAREST)

        pictures = []
        for left, right in ((1, 2), (3, 4)):
            im = Image.new("RGB", (960, 480))
            im.paste(blocks(240, 480, left), (0, 0))
            im.paste(blocks(480, 480, 0), (240, 0))
            im.paste(blocks(240, 480, right), (720, 0))
            pictures.append(im)
        self.assertEqual(media.square(pictures[0], 480).tobytes(), media.square(pictures[1], 480).tobytes())
        self.assertGreater(media.hamming(media.phash(pictures[0]), media.phash(pictures[1])), 4)

    def test_phash_is_16_hex_characters(self):
        self.assertRegex(media.phash(noise(100, 70)), r"\A[0-9a-f]{16}\Z")

    def test_phash_of_flat_pictures_does_not_depend_on_rounding_noise(self):
        for size, colour in (((640, 480), (90, 90, 90)), ((33, 77), (200, 10, 10)), ((32, 32), (255, 255, 255))):
            self.assertEqual(media.phash(Image.new("RGB", size, colour)), "8000000000000000")

    def test_hamming_counts_differing_bits(self):
        self.assertEqual(media.hamming("0000000000000000", "ffffffffffffffff"), 64)
        self.assertEqual(media.hamming("8000000000000001", "0000000000000000"), 2)
        self.assertEqual(media.hamming("0123456789abcdef", "0123456789abcdef"), 0)


def rectangles(low: int = 0, middle: int = 128, high: int = 255) -> Image.Image:
    """Many sharp-edged rectangles, dark and light, on a middle grey. Always the same layout."""
    im = Image.new("L", (640, 480), middle)
    draw = ImageDraw.Draw(im)
    rng = np.random.default_rng(0)
    for number in range(40):
        x, y = int(rng.integers(0, 600)), int(rng.integers(0, 440))
        width, height = int(rng.integers(20, 90)), int(rng.integers(20, 90))
        draw.rectangle((x, y, x + width, y + height), fill=(low, high)[number % 2])
    return im


def soft(im: Image.Image, radius: float) -> Image.Image:
    return im.filter(ImageFilter.GaussianBlur(radius))


class TestSharpness(unittest.TestCase):
    def test_sharpness_drops_after_blur(self):
        sharp = media.sharpness(rectangles())
        for radius in (3, 4, 6):
            blurred = media.sharpness(soft(rectangles(), radius))
            self.assertGreater(blurred, 0, radius)
            self.assertLess(blurred, 0.3 * sharp, radius)

    def test_sharpness_does_not_depend_on_contrast(self):
        for radius in (0, 3):
            full = media.sharpness(soft(rectangles(), radius))
            half = media.sharpness(soft(rectangles(64, 128, 192), radius))
            self.assertAlmostEqual(half, full, delta=0.1 * full, msg=radius)

    def test_sharpness_is_that_of_the_sharpest_part(self):
        scene = soft(rectangles(), 6)
        blurred = media.sharpness(scene)
        scene.paste(rectangles().crop((100, 100, 230, 200)), (300, 200))  # 4 % of the picture, in focus
        self.assertGreater(media.sharpness(scene), 0.7 * media.sharpness(rectangles()))
        self.assertGreater(media.sharpness(scene), 5 * blurred)

    def test_sharpness_needs_more_than_a_few_tiles_to_judge_by(self):
        # A plain 512 x 384 picture with a soft-edged disc: its rim is the only thing to judge.
        for radius, judged in ((20, False), (120, True)):
            im = Image.new("L", (512, 384), 90)
            ImageDraw.Draw(im).ellipse((256 - radius, 192 - radius, 256 + radius, 192 + radius), fill=230)
            self.assertEqual(media.sharpness(soft(im, 3)) > 0, judged, radius)

    def test_sharpness_of_a_one_pixel_checkerboard(self):
        # Laplacians of +-1020 over greys 127.5 either side of the middle.
        self.assertAlmostEqual(media.sharpness(checkerboard(64, 48)), 8.0, places=2)

    def test_sharpness_measures_large_pictures_at_512(self):
        # Halving the size averages the one-pixel pattern away, which leaves no contrast.
        self.assertLess(media.sharpness(checkerboard(1024, 768)), 0)

    def test_sharpness_is_below_zero_without_contrast(self):
        sky = np.repeat(np.linspace(150, 215, 480)[:, None], 640, axis=1)
        sky = sky + np.random.default_rng(1).normal(0, 2, sky.shape)
        self.assertLess(media.sharpness(Image.fromarray(np.round(sky).clip(0, 255).astype(np.uint8))), 0)
        self.assertEqual(media.sharpness(Image.new("RGB", (640, 480), (90, 90, 90))), -1.0)

    def test_sharpness_without_contrast_still_ranks_two_shots(self):
        faint = rectangles(110, 125, 140)
        sharp, blurred = media.sharpness(faint), media.sharpness(soft(faint, 3))
        self.assertLess(sharp, 0)
        self.assertLess(blurred, sharp)

    def test_sharpness_of_a_sliver_is_below_zero(self):
        for size in ((2000, 2), (2000, 12)):
            self.assertEqual(media.sharpness(Image.new("RGB", size)), -1.0, size)


class TestExif(ImageCase):
    def read(self, path):
        with media.open_file(path) as im:
            return media.exif_info(im)

    def save(self, name, block):
        path = self.tmp / name
        Image.new("RGB", (16, 16)).save(path, exif=block)
        return path

    def test_exif_reads_datetimeoriginal_from_exif_ifd(self):
        for name in ("photo.jpg", "photo.heic"):
            with self.subTest(name):
                path = helpers.make_photo(self.tmp / name, (10, 20, 30), taken="2026:03:14 10:15:00",
                                          lens="Test lens f/1.8")
                info = self.read(path)
                self.assertEqual(info["taken"], "2026:03:14 10:15:00")
                self.assertEqual(info["lens"], "Test lens f/1.8")

    def test_exif_ignores_datetime_306(self):
        path = self.save("modified.jpg", exif_block({306: "2026:03:14 10:15:00"}))
        self.assertEqual(self.read(path), {"taken": None, "lens": None, "make": None, "model": None})

    def test_exif_prefers_original_date_and_falls_back_to_digitized(self):
        both = self.save("both.jpg", exif_block(sub={36867: "2026:01:01 01:01:01", 36868: "2026:02:02 02:02:02"}))
        digitized = self.save("digitized.jpg", exif_block(sub={36868: "2026:02:02 02:02:02"}))
        blank = self.save("blank.jpg", exif_block(sub={36867: "  ", 36868: "2026:02:02 02:02:02"}))
        self.assertEqual(self.read(both)["taken"], "2026:01:01 01:01:01")
        self.assertEqual(self.read(digitized)["taken"], "2026:02:02 02:02:02")
        self.assertEqual(self.read(blank)["taken"], "2026:02:02 02:02:02")

    def test_exif_reads_make_and_model_without_padding(self):
        path = self.save("camera.jpg", exif_block({271: "Maker ", 272: "Model 7\0"}, {42036: " "}))
        self.assertEqual(self.read(path), {"taken": None, "lens": None, "make": "Maker", "model": "Model 7"})

    def test_exif_gives_text_or_none_for_odd_value_types(self):
        # Make stored as raw bytes, DateTimeOriginal stored as a number.
        block = raw_exif((271, 7, 4, b"ab\0\0"), (helpers.EXIF_IFD, 4, 1, (38).to_bytes(4, "little")),
                         tail=b"\x01\0" + b"\x03\x90\x04\0\x01\0\0\0\x05\0\0\0" + b"\0\0\0\0")
        info = self.read(self.save("types.jpg", block))
        self.assertEqual(info, {"taken": None, "lens": None, "make": "ab", "model": None})

    def test_damaged_exif_does_not_fail_the_picture(self):
        text = PngImagePlugin.PngInfo()
        text.add_text("Raw profile type exif", "\nexif\n      10\nnot hexadecimal\n")
        path = self.two_halves("damaged.png", pnginfo=text)
        self.assertEqual(self.read(path), {"taken": None, "lens": None, "make": None, "model": None})
        self.assertEqual(media.open_image(path).size, (40, 20))


class TestParseProbe(unittest.TestCase):
    def test_parse_probe(self):
        wanted = {"w": 1080, "h": 1920, "duration": 12.5, "creation_time": "2026-03-14T10:00:00.000000Z"}
        self.assertEqual(media.parse_probe(PROBE_SAMPLE), wanted)
        self.assertEqual(media.parse_probe(PROBE_SAMPLE.replace("\n", "\r\n")), wanted)  # as on Windows
        bare = short_sample("-90.00") + "    creation_time   : 2026-03-14T10:00:00.000000Z\n"
        self.assertEqual(media.parse_probe(bare), wanted)

    def test_parse_probe_swaps_sides_only_for_quarter_turns(self):
        for rotation, size in ((None, (1920, 1080)), ("-90.00", (1080, 1920)), ("90.00", (1080, 1920)),
                               ("270.00", (1080, 1920)), ("-180.00", (1920, 1080)), ("-0.00", (1920, 1080))):
            with self.subTest(rotation=rotation):
                info = media.parse_probe(short_sample(rotation))
                self.assertEqual((info["w"], info["h"]), size)

    def test_parse_probe_reads_a_size_that_ends_a_windows_line(self):
        info = media.parse_probe(short_sample().replace("\n", "\r\n"))
        self.assertEqual((info["w"], info["h"], info["duration"]), (1920, 1080, 12.5))

    def test_parse_probe_takes_rotation_from_the_chosen_stream_only(self):
        other = ("  Stream #0:1: Video: mjpeg, yuvj420p, 640x480\n"
                 "    Side data:\n      Display Matrix: rotation of 90.00 degrees\n")
        info = media.parse_probe(short_sample() + other)
        self.assertEqual((info["w"], info["h"]), (1920, 1080))

    def test_parse_probe_reads_size_followed_by_a_comma(self):
        line = "  Stream #0:0(eng): Video: vp9 (Profile 0), yuv420p(tv, progressive), 320x240, SAR 1:1 DAR 4:3\n"
        info = media.parse_probe("  Duration: 01:02:03.25, start: 0.000000\n" + line)
        self.assertEqual((info["w"], info["h"], info["duration"]), (320, 240, 3723.25))

    def test_parse_probe_without_length_or_date(self):
        line = "  Stream #0:0: Video: h264 (High), yuv420p(progressive), 320x240, 25 fps\n"
        info = media.parse_probe("  Duration: N/A, bitrate: N/A\n" + line)
        self.assertEqual(info, {"w": 320, "h": 240, "duration": 0.0, "creation_time": None})

    def test_parse_probe_skips_cover_art(self):
        real = "  Stream #0:2: Video: h264, yuv420p, 1920x1080\n"
        info = media.parse_probe(AUDIO_LINE + COVER_LINE + real)
        self.assertEqual((info["w"], info["h"]), (1920, 1080))

    def test_parse_probe_without_video_raises(self):
        for name, text in (("nothing", ""), ("audio", AUDIO_LINE), ("cover art", AUDIO_LINE + COVER_LINE),
                           ("no size", "  Stream #0:0: Video: h264, none\n"),
                           ("error", "Error opening input files: Invalid data found when processing input\n")):
            with self.subTest(name), self.assertRaises(ValueError):
                media.parse_probe(text)


class VideoCase(helpers.TempCase):
    def make(self, name, *args):
        """Run ffmpeg to write the generated file name in the scratch folder."""
        path = self.tmp / name
        subprocess.run([media.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", *args, str(path)],
                       check=True, capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
        return path

    def clip(self, name="clip.mp4"):
        return self.make(name, "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=25",
                         "-pix_fmt", "yuv420p")


class TestVideo(VideoCase):
    def test_ffmpeg_exe_is_the_bundled_file(self):
        self.assertTrue(os.path.isfile(media.ffmpeg_exe()))

    def test_real_video_roundtrip(self):
        path = self.clip()
        info = media.video_probe(path)
        self.assertEqual((info["w"], info["h"], info["creation_time"]), (320, 240, None))
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.1)
        frame = media.video_frame(path, 1.0)
        self.assertEqual((frame.mode, frame.size), ("RGB", (320, 240)))

    def test_rotated_dated_video_with_non_english_name(self):
        path = self.make("caf\u00e9 \u65e5\u672c \u0928\u092e\u0938\u094d\u0924\u0947.mov",
                         "-display_rotation", "90", "-i", str(self.clip()), "-c", "copy",
                         "-metadata", "creation_time=2026-03-14T10:00:00Z",
                         "-metadata", "title=caf\u00e9 \u65e5\u672c\nDuration: 09:09:09.00")
        info = media.video_probe(path)
        self.assertEqual((info["w"], info["h"], info["creation_time"]),
                         (240, 320, "2026-03-14T10:00:00.000000Z"))
        self.assertAlmostEqual(info["duration"], 2.0, delta=0.1)
        self.assertEqual(media.video_frame(path, 1.0).size, (240, 320))

    def test_frames_differ_over_time_and_stop_at_the_end(self):
        path = self.clip()
        early, late = media.video_frame(path, 0.0), media.video_frame(path, 1.5)
        self.assertNotEqual(early.tobytes(), late.tobytes())
        self.assertIsNone(media.video_frame(path, 10.0))

    def test_ten_bit_video_gives_an_ordinary_frame(self):
        path = self.make("deep.mkv", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x48:rate=5",
                         "-c:v", "ffv1", "-pix_fmt", "yuv420p10le")
        frame = media.video_frame(path, 0.0)
        self.assertEqual((frame.mode, frame.size), ("RGB", (64, 48)))

    def test_bad_video_raises(self):
        for name, data in (("garbage.mp4", b"this is not a video" * 100), ("empty.mov", b"")):
            with self.subTest(name):
                path = self.tmp / name
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    media.video_probe(path)
                self.assertIsNone(media.video_frame(path, 0.0))

    def test_cover_art_is_not_a_video(self):
        sound = self.make("sound.m4a", "-f", "lavfi", "-i", "sine=duration=1")
        picture = helpers.make_photo(self.tmp / "cover.png", (10, 200, 10), size=(100, 60))
        path = self.make("song.mp4", "-i", str(sound), "-i", str(picture), "-map", "0", "-map", "1",
                         "-c:a", "copy", "-c:v", "png", "-disposition:v:0", "attached_pic")
        with self.assertRaises(ValueError):
            media.video_probe(path)
        self.assertIsNone(media.video_frame(path, 0.0))

    def test_ffmpeg_runs_hidden_with_a_time_limit_and_no_shell(self):
        path = self.clip()
        with mock.patch.object(media.subprocess, "run", wraps=subprocess.run) as run:
            media.video_probe(path)
            media.video_frame(path, 0.5)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            command = call.args[0]
            self.assertIsInstance(command, list)
            self.assertEqual(command[:2], [media.ffmpeg_exe(), "-hide_banner"])
            self.assertEqual(command[command.index("-i") + 1], f"file:{path}")
            for option, allowed in (("-format_whitelist", "mov,matroska,avi"), ("-protocol_whitelist", "file")):
                self.assertIn(option, command)
                self.assertEqual(command[command.index(option) + 1], allowed)
                self.assertLess(command.index(option), command.index("-i"))  # so it applies to the input
            self.assertFalse(call.kwargs.get("shell", False))
            self.assertGreater(call.kwargs["timeout"], 0)
            self.assertTrue(call.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)
            self.assertEqual(call.kwargs["stdin"], subprocess.DEVNULL)

    def test_oversized_frame_gives_none(self):
        path = self.clip()
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 100):
            self.assertIsNone(media.video_frame(path, 0.0))

    def test_every_video_extension_still_gives_facts_and_a_frame(self):
        source = str(self.clip("source.mp4"))
        # An .m4v from a phone is an MP4 inside; ffmpeg would otherwise write a bare stream.
        options = {".m4v": ("-f", "mp4"), ".3gp": ("-s", "176x144")}
        for extension in sorted(common.VID):
            with self.subTest(extension):
                path = self.make(f"real{extension}", "-i", source, *options.get(extension, ()))
                size = (176, 144) if extension == ".3gp" else (320, 240)
                info = media.video_probe(path)
                self.assertEqual((info["w"], info["h"]), size)
                self.assertEqual(media.video_frame(path, 1.0).size, size)

    def test_stuck_ffmpeg_counts_as_unreadable_video(self):
        path = self.clip()
        stuck = subprocess.TimeoutExpired("ffmpeg", 1)
        with mock.patch.object(media.subprocess, "run", side_effect=stuck):
            with self.assertRaises(ValueError):
                media.video_probe(path)
            self.assertIsNone(media.video_frame(path, 0.0))


class TestVideoOpensOnlyItself(VideoCase):
    """A script saved under a video name must not lead ffmpeg to any other file."""

    def online_only_clip(self, name):
        (self.tmp / name).parent.mkdir(exist_ok=True)
        path = self.clip(name)
        set_attributes = ctypes.windll.kernel32.SetFileAttributesW
        self.assertTrue(set_attributes(str(path), stat.FILE_ATTRIBUTE_OFFLINE))
        self.addCleanup(set_attributes, str(path), stat.FILE_ATTRIBUTE_NORMAL)
        with self.assertRaises(safety.Skip) as caught:
            safety.ensure_readable(path)
        self.assertEqual(caught.exception.reason, "online only")
        return path

    def assert_not_followed(self, text):
        (self.tmp / "chosen").mkdir(exist_ok=True)
        for extension in (".mp4", ".mov", ".mkv"):
            with self.subTest(extension):
                script = self.tmp / "chosen" / f"holiday{extension}"
                script.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    media.video_probe(script)
                self.assertIsNone(media.video_frame(script, 0.0))

    def test_streaming_manifest_under_a_video_name_is_not_followed(self):
        target = self.online_only_clip("outside/target.mp4")
        self.assert_not_followed(DASH_SCRIPT.format(target=target.as_posix()))

    def test_playlist_script_under_a_video_name_is_not_followed(self):
        # ffmpeg's own safe mode allows plain names beside the script, so the target sits there.
        self.online_only_clip("chosen/target.mp4")
        self.assert_not_followed(CONCAT_SCRIPT.format(target="target.mp4"))


class TestReadableFirst(helpers.TempCase):
    def readers(self, path):
        return (("open_image", lambda: media.open_image(path)),
                ("open_file", lambda: media.open_file(path)),
                ("video_probe", lambda: media.video_probe(path)),
                ("video_frame", lambda: media.video_frame(path, 0.0)))

    def test_refused_files_are_never_touched(self):
        path = helpers.make_photo(self.tmp / "cloud.jpg", (1, 2, 3))
        for error in (safety.Skip("online only"), PermissionError("in use")):
            for name, read in self.readers(path):
                with self.subTest(name, error=error), \
                        mock.patch.object(safety, "ensure_readable", side_effect=error) as check, \
                        mock.patch.object(Image, "open") as opened, \
                        mock.patch.object(subprocess, "run") as run:
                    with self.assertRaises(type(error)) as caught:
                        read()
                    self.assertIs(caught.exception, error)
                    check.assert_called_once_with(path)
                    opened.assert_not_called()
                    run.assert_not_called()

    def test_missing_file_raises_skip(self):
        for name, read in self.readers(self.tmp / "gone.mp4"):
            with self.subTest(name):
                with self.assertRaises(safety.Skip) as caught:
                    read()
                self.assertEqual(caught.exception.reason, "missing")


if __name__ == "__main__":
    unittest.main()
