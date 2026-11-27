import unittest
from datetime import date, datetime, timedelta, timezone

import dates

MORNING = datetime(2026, 3, 14, 10, 15)
MIDNIGHT = datetime(2026, 3, 14)


def local(*parts) -> datetime:
    """A UTC time as this computer's clock shows it."""
    return datetime(*parts, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)


def epoch(*parts) -> int:
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())


def record(kind="photo", name="holiday.jpg", taken=None, creation_time=None, sidecar_taken=None) -> dict:
    return {"kind": kind, "name": name, "exif": {"taken": taken, "lens": None, "make": None, "model": None},
            "creation_time": creation_time, "sidecar_taken": sidecar_taken, "mtime_ns": 1_700_000_000_000_000_000}


class FilenameTest(unittest.TestCase):
    def test_whatsapp_image(self):
        self.assertEqual(dates.from_filename("IMG-20260314-WA0002.jpg"), MIDNIGHT)

    def test_whatsapp_video(self):
        self.assertEqual(dates.from_filename("VID-20260314-WA0002.mp4"), MIDNIGHT)

    def test_camera_image(self):
        self.assertEqual(dates.from_filename("IMG_20260314_101500.jpg"), MORNING)

    def test_camera_video(self):
        self.assertEqual(dates.from_filename("VID_20260314_101500.mp4"), MORNING)

    def test_camera_with_milliseconds(self):
        for name in ("IMG_20260314_101500123.jpg", "VID_20260314_101500123.mp4"):
            with self.subTest(name=name):
                self.assertEqual(dates.from_filename(name), MORNING)

    def test_pixel_utc_converted_to_local(self):
        self.assertEqual(dates.from_filename("PXL_20260314_101500123.jpg"), local(2026, 3, 14, 10, 15))
        self.assertEqual(dates.from_filename("PXL_20260131_200000123.jpg"), local(2026, 1, 31, 20))

    def test_pixel_values_that_are_not_dates(self):
        for name in ("PXL_19040101_000000000.jpg", "PXL_19891230_000000000.jpg", "PXL_20269999_000000000.jpg",
                     "PXL_99991231_235959999.jpg"):
            with self.subTest(name=name):
                self.assertIsNone(dates.from_filename(name))

    def test_android_screenshot(self):
        self.assertEqual(dates.from_filename("Screenshot_20260314-101500.png"), MORNING)

    def test_android_screenshot_with_app_name(self):
        self.assertEqual(dates.from_filename("Screenshot_20260314-101500_Chrome.jpg"), MORNING)

    def test_windows_screenshot(self):
        self.assertEqual(dates.from_filename("Screenshot 2026-03-14 101500.png"), MORNING)

    def test_whatsapp_desktop_image(self):
        self.assertEqual(dates.from_filename("WhatsApp Image 2026-03-14 at 10.15.00.jpeg"), MORNING)

    def test_whatsapp_desktop_video(self):
        self.assertEqual(dates.from_filename("WhatsApp Video 2026-03-14 at 10.15.00.mp4"), MORNING)

    def test_whatsapp_desktop_twelve_hour_clock(self):
        for name, hour, minute, second in (
                ("WhatsApp Image 2026-03-14 at 10.15.00 PM.jpeg", 22, 15, 0),
                ("WhatsApp Image 2026-03-14 at 10.15.00 AM.jpeg", 10, 15, 0),
                ("WhatsApp Image 2026-03-14 at 9.15.00 AM.jpeg", 9, 15, 0),
                ("WhatsApp Video 2026-03-14 at 1.05.09 PM.mp4", 13, 5, 9),
                ("WhatsApp Image 2026-03-14 at 12.15.00 AM.jpeg", 0, 15, 0),
                ("WhatsApp Image 2026-03-14 at 12.15.00 PM.jpeg", 12, 15, 0),
                ("whatsapp image 2026-03-14 at 1.15.00 pm (1).jpeg", 13, 15, 0),
                ("WhatsApp Image 2026-03-14 at 1.15.00 PM.jpeg", 13, 15, 0)):
            with self.subTest(name=name):
                self.assertEqual(dates.from_filename(name), datetime(2026, 3, 14, hour, minute, second))

    def test_whatsapp_desktop_impossible_times(self):
        for name in ("WhatsApp Image 2026-03-14 at 13.15.00 PM.jpeg", "WhatsApp Image 2026-03-14 at 0.15.00 AM.jpeg",
                     "WhatsApp Image 2026-03-14 at 9.15.00.jpeg", "WhatsApp Image 2026-13-14 at 9.15.00 AM.jpeg",
                     "WhatsApp Audio 2026-03-14 at 10.15.00.ogg"):
            with self.subTest(name=name):
                self.assertIsNone(dates.from_filename(name))

    def test_word_after_the_time_is_not_am_or_pm(self):
        name = "WhatsApp Image 2026-03-14 at 10.15.00 Pmem.jpeg"
        self.assertEqual(dates.from_filename(name), MORNING)

    def test_signal(self):
        self.assertEqual(dates.from_filename("signal-2026-03-14-101500.jpg"), MIDNIGHT)

    def test_date_and_time_only(self):
        self.assertEqual(dates.from_filename("20260314_101500.jpg"), MORNING)

    def test_case_is_ignored(self):
        self.assertEqual(dates.from_filename("img_20260314_101500.JPG"), MORNING)

    def test_numbers_that_are_not_dates(self):
        for name in ("order20260314999.jpg", "order20260314_101500.jpg", "20260314.jpg", "20260314999.jpg",
                     "120260314_101500.jpg", "20260314_1015001.jpg", "IMG_20260314_1015001.jpg",
                     "PXL_20260314_1015001.jpg", "IMG_20260314_10150012.jpg", "VID_20260314_1015001234.mp4",
                     "20260314_101500123.jpg", "IMG-20260314.jpg", "scan 2026-03-14.pdf", "holiday.jpg", ""):
            with self.subTest(name=name):
                self.assertIsNone(dates.from_filename(name))

    def test_impossible_time_is_not_a_date(self):
        self.assertIsNone(dates.from_filename("IMG_20260314_996000.jpg"))

    def test_junk_name(self):
        for name in (None, 20260314, b"IMG_20260314_101500.jpg"):
            with self.subTest(name=name):
                self.assertIsNone(dates.from_filename(name))


class ParserTest(unittest.TestCase):
    def test_exif(self):
        self.assertEqual(dates.from_exif("2026:03:14 10:15:00"), MORNING)

    def test_exif_junk(self):
        for text in (None, "", "    :  :     :  :  ", "yesterday", "2026-03-14 10:15:00", "2026:03:14",
                     "2026:13:14 10:15:00", "2026:03:14 25:15:00", 20260314, b"2026:03:14 10:15:00"):
            with self.subTest(text=text):
                self.assertIsNone(dates.from_exif(text))

    def test_timestamp_is_converted_to_local(self):
        self.assertEqual(dates.from_timestamp(epoch(2026, 1, 31, 20)), local(2026, 1, 31, 20))

    def test_timestamp_junk(self):
        for seconds in (None, "1773483300", True, 0, -1, -10**12, 10**20, 10**400, float("nan"), float("inf")):
            with self.subTest(seconds=seconds):
                self.assertIsNone(dates.from_timestamp(seconds))

    def test_creation_time_is_converted_to_local(self):
        self.assertEqual(dates.from_creation_time("2026-01-31T20:00:00.000000Z"), local(2026, 1, 31, 20))

    def test_creation_time_without_zone_is_utc(self):
        self.assertEqual(dates.from_creation_time("2026-01-31T20:00:00"), local(2026, 1, 31, 20))

    def test_creation_time_with_offset_keeps_the_instant(self):
        self.assertEqual(dates.from_creation_time("2026-02-01T01:30:00+05:30"), local(2026, 1, 31, 20))

    def test_creation_time_junk(self):
        for text in (None, "", "now", "2026-03-14", "20260314", "2026-13-14T10:15:00Z", "0000-00-00T00:00:00Z",
                     "1970-01-01T00:00:00Z", "9999-12-31T23:59:59Z", "0001-01-01T00:00:00+14:00", 1773483300):
            with self.subTest(text=text):
                self.assertIsNone(dates.from_creation_time(text))

    def test_oldest_year_accepted_is_1990(self):
        self.assertEqual(dates.from_exif("1990:01:01 00:00:00"), datetime(1990, 1, 1))
        self.assertIsNone(dates.from_exif("1989:12:31 23:59:59"))

    def test_nothing_later_than_tomorrow(self):
        tomorrow, after = date.today() + timedelta(days=1), date.today() + timedelta(days=2)
        self.assertIsNotNone(dates.from_exif(f"{tomorrow:%Y:%m:%d} 23:59:59"))
        self.assertIsNone(dates.from_exif(f"{after:%Y:%m:%d} 00:00:00"))
        self.assertIsNone(dates.from_filename(f"IMG_{after:%Y%m%d}_000000.jpg"))
        later = datetime(after.year, after.month, after.day, 12).timestamp()
        self.assertIsNone(dates.from_timestamp(later))


class CaptureDateTest(unittest.TestCase):
    def test_invalid_values_ignored(self):
        self.assertIsNone(dates.from_exif("0000:00:00 00:00:00"))
        self.assertIsNone(dates.from_creation_time("1904-01-01T00:00:00Z"))
        self.assertIsNone(dates.from_filename("IMG_20269999_000000"))
        self.assertIsNone(dates.from_filename("order20260314999.jpg"))

    def test_priority_exif_over_filename(self):
        photo = record(name="IMG_20250101_000000.jpg", taken="2026:03:14 10:15:00")
        self.assertEqual(dates.capture_date(photo), MORNING)

    def test_photo_order_is_exif_sidecar_filename(self):
        photo = record(name="IMG_20250101_000000.jpg", taken="2026:03:14 10:15:00",
                       sidecar_taken=epoch(2024, 6, 15, 12))
        self.assertEqual(dates.capture_date(photo), MORNING)
        photo["exif"]["taken"] = "0000:00:00 00:00:00"
        self.assertEqual(dates.capture_date(photo), local(2024, 6, 15, 12))
        photo["sidecar_taken"] = None
        self.assertEqual(dates.capture_date(photo), datetime(2025, 1, 1))

    def test_photo_ignores_creation_time(self):
        self.assertIsNone(dates.capture_date(record(creation_time="2026-03-14T10:15:00Z")))

    def test_video_order_is_sidecar_creation_time_filename(self):
        video = record("video", "VID_20250101_000000.mp4", taken="2023:01:01 00:00:00",
                       creation_time="2026-03-14T10:15:00.000000Z", sidecar_taken=epoch(2024, 6, 15, 12))
        self.assertEqual(dates.capture_date(video), local(2024, 6, 15, 12))
        video["sidecar_taken"] = None
        self.assertEqual(dates.capture_date(video), local(2026, 3, 14, 10, 15))
        video["creation_time"] = "1904-01-01T00:00:00.000000Z"
        self.assertEqual(dates.capture_date(video), datetime(2025, 1, 1))

    def test_video_utc_converted_to_local(self):
        video = record("video", "clip.mp4", creation_time="2026-01-31T20:00:00.000000Z")
        expected = local(2026, 1, 31, 20)
        self.assertEqual(dates.capture_date(video), expected)
        self.assertEqual(dates.month_folder(video), f"{expected:%Y-%m}")


class PixelNameTest(unittest.TestCase):
    def test_month_is_the_local_one(self):
        expected = local(2026, 1, 31, 20)
        for kind in ("photo", "video"):
            with self.subTest(kind=kind):
                found = record(kind, "PXL_20260131_200000123.jpg")
                self.assertEqual(dates.month_folder(found), f"{expected:%Y-%m}")


class MonthFolderTest(unittest.TestCase):
    def test_year_and_month(self):
        self.assertEqual(dates.month_folder(record(taken="2026:03:14 10:15:00")), "2026-03")

    def test_no_date_is_unknown_even_with_mtime(self):
        self.assertEqual(dates.month_folder(record()), "Unknown date")
        self.assertEqual(dates.month_folder(record("video", "clip.mp4")), "Unknown date")

    def test_junk_values_are_unknown(self):
        junk = (None, "", "x", 0, -1, 10**20, float("nan"), True, [], ["x"], {}, {"taken": ["x"]}, b"x")
        for kind in ("photo", "video", None):
            for value in junk:
                with self.subTest(kind=kind, value=value):
                    broken = {"kind": kind, "name": value, "exif": value,
                              "creation_time": value, "sidecar_taken": value}
                    self.assertEqual(dates.month_folder(broken), "Unknown date")

    def test_missing_keys_are_unknown(self):
        self.assertEqual(dates.month_folder({}), "Unknown date")


if __name__ == "__main__":
    unittest.main()
