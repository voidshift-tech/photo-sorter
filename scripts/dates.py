"""When a photo or video was taken, as the time on this computer's clock.

Works on a scan record and reads no files. The file's modified time is never used: a wrong date
is worse than "Unknown date". A date before 1990 or later than tomorrow counts as no date.
"""
import re
from datetime import datetime, timedelta, timezone

_UNKNOWN = "Unknown date"
_OLDEST_YEAR = 1990

_EXIF = re.compile(r"([0-9]{4}):([0-9]{2}):([0-9]{2}) ([0-9]{2}):([0-9]{2}):([0-9]{2})(?![0-9])")
_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]")  # a day without a time is not enough

_DAY = r"([0-9]{4})([0-9]{2})([0-9]{2})"
_DASHED = r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
_HMS = r"([0-9]{2})([0-9]{2})([0-9]{2})"
_TIME = _HMS + r"(?![0-9])"
_MILLIS = r"(?:[0-9]{3})?(?![0-9])"  # milliseconds may follow the time; they are dropped
_WHATSAPP = rf"WhatsApp (?:Image|Video) {_DASHED} at "
# Pixel phones write these names in UTC.
_PIXEL = re.compile(rf"PXL_{_DAY}_{_HMS}{_MILLIS}", re.IGNORECASE)
_TWELVE_HOUR = re.compile(
    _WHATSAPP + r"([0-9]{1,2})\.([0-9]{2})\.([0-9]{2})\s([AP])M(?![A-Z])", re.IGNORECASE)
# The names in local time. Like the two above, each is matched from the start of a file name only,
# so a number inside another word is never a date. A pattern without a time gives midnight.
_NAMES = tuple(re.compile(pattern, re.IGNORECASE) for pattern in (
    rf"(?:IMG|VID)-{_DAY}-WA[0-9]",
    rf"(?:IMG|VID)_{_DAY}_{_HMS}{_MILLIS}",
    rf"Screenshot_{_DAY}-{_TIME}",
    rf"Screenshot {_DASHED} {_TIME}",
    _WHATSAPP + r"([0-9]{2})\.([0-9]{2})\.([0-9]{2})(?![0-9])",
    rf"signal-{_DASHED}(?![0-9])",
    rf"{_DAY}_{_TIME}",
))


def _valid(when: datetime) -> datetime | None:
    tomorrow = datetime.now().date() + timedelta(days=1)  # asked each time: the server runs on
    return when if when.year >= _OLDEST_YEAR and when.date() <= tomorrow else None


def _from_utc(when: datetime) -> datetime | None:
    """A UTC time, or one that names its own offset, as local time."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    try:
        return _valid(when.astimezone().replace(tzinfo=None))
    except (ValueError, OverflowError, OSError):  # OSError: Windows, before 1970
        return None


def _from_parts(parts, utc: bool = False) -> datetime | None:
    """Year, month, day and perhaps hour, minute, second, as numbers or digits."""
    try:
        when = datetime(*map(int, parts))
    except ValueError:
        return None
    return _from_utc(when) if utc else _valid(when)


def from_exif(text) -> datetime | None:
    """EXIF's "YYYY:MM:DD HH:MM:SS", which is already local time."""
    found = _EXIF.match(text) if isinstance(text, str) else None
    return _from_parts(found.groups()) if found else None


def from_timestamp(seconds) -> datetime | None:
    """Seconds since 1970 in UTC, as a Takeout sidecar gives them."""
    try:
        return _valid(datetime.fromtimestamp(seconds))
    except (TypeError, ValueError, OverflowError, OSError):  # OSError: Windows, out of its range
        return None


def from_creation_time(text) -> datetime | None:
    """A video's ISO date and time as ffmpeg prints it: UTC unless it names another offset."""
    if not isinstance(text, str) or not _ISO.match(text):
        return None
    try:
        when = datetime.fromisoformat(text)
    except (ValueError, OverflowError):
        return None
    return _from_utc(when)


def from_filename(name) -> datetime | None:
    """The date in a file name written by a phone camera, a screenshot tool or a chat app."""
    if not isinstance(name, str):
        return None
    found = _PIXEL.match(name)
    if found:
        return _from_parts(found.groups(), utc=True)
    found = _TWELVE_HOUR.match(name)
    if found:
        year, month, day, hour, minute, second, half = found.groups()
        if not 1 <= int(hour) <= 12:
            return None
        hour = int(hour) % 12 + (12 if half.upper() == "P" else 0)  # 12 AM is midnight
        return _from_parts((year, month, day, hour, minute, second))
    for pattern in _NAMES:
        found = pattern.match(name)
        if found:
            return _from_parts(found.groups())
    return None


def capture_date(record: dict) -> datetime | None:
    """The first valid date of a scan record, or None.

    Photos: EXIF, Takeout sidecar, file name. Videos: sidecar, creation time, file name.
    """
    sidecar = from_timestamp(record.get("sidecar_taken"))
    named = from_filename(record.get("name"))
    if record.get("kind") == "video":
        return sidecar or from_creation_time(record.get("creation_time")) or named
    exif = record.get("exif")
    taken = from_exif(exif.get("taken")) if isinstance(exif, dict) else None
    return taken or sidecar or named


def month_folder(record: dict) -> str:
    """The month folder a record belongs in: "YYYY-MM" or "Unknown date"."""
    when = capture_date(record)
    return f"{when:%Y-%m}" if when else _UNKNOWN
