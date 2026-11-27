"""Inventory one folder: every photo and video in it, with previews. The source is only read.

Everything written goes into the `out` folder: inventory.json, thumbs/<id>.jpg and mini/<id>.jpg.

Files that a later move must keep together are inventoried together or not at all: a Live Photo's
still and .mov, and a photo or video and its Takeout sidecar.
"""
import hashlib
import io
import json
import os
import random
import re
import stat
from bisect import bisect_left
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

import common
import media
import safety

_WORKERS = 4
_THUMB, _MINI = 256, 72
_PLACEHOLDER = (230, 228, 222)
_TINY_SIDE = 200
_STILLS = (".heic", ".jpg", ".jpeg")  # what a Live Photo's picture can be, the preferred one first
_PAIRABLE = (*_STILLS, ".mov")
_LIVE_SECONDS = 4
_SIDECAR_LIMIT = 1 << 20
_SUPPLEMENTAL = ".supplemental-metadata"
_CUT_STEM = 40  # a JSON name at least this long may be a media name that Takeout cut short
_MEDIA_COPY = re.compile(r"(.*)(\(\d+\))(\.[^.]*)")  # name(1).ext
_JSON_COPY = re.compile(r"\(\d+\)$")  # ...(1), before .json
_TINY = "tiny image"  # the one skip that does not hold other files back: an icon is nobody's half
_PARTNER = "partner skipped"  # not read, or set aside, because a file that goes with it was skipped


def _ext(name: str) -> str:
    return os.path.splitext(name)[1].casefold()


def _named(index: dict[str, list[str]], stem: str) -> set[str]:
    """Media names in index that stem names, alone or followed by some of ".supplemental-metadata"."""
    folded = stem.casefold()
    keys = {folded} | {folded[:-n] for n in range(1, len(_SUPPLEMENTAL) + 1)
                       if folded.endswith(_SUPPLEMENTAL[:n])}
    return {name for key in keys & index.keys() for name in index[key]}


def _cut_short(index: dict[str, list[str]], keys: list[str], stem: str) -> set[str]:
    """Media names in index that a long stem is the front of. keys are the index's, sorted."""
    found = set()
    if len(stem) >= _CUT_STEM:  # the names it begins sit together in the sorted list
        folded = stem.casefold()
        position = bisect_left(keys, folded)
        while position < len(keys) and keys[position].startswith(folded):
            found.update(index[keys[position]])
            position += 1
    return found


def _live_still(names: set[str]) -> str | None:
    """The still, when the names are exactly a still and a .mov of one name."""
    if len(names) != 2:
        return None
    first, second = sorted(names, key=lambda name: _ext(name) == ".mov")
    same = os.path.splitext(first)[0].casefold() == os.path.splitext(second)[0].casefold()
    return first if same and _ext(first) in _STILLS and _ext(second) == ".mov" else None


def find_sidecars(media_names: list[str], json_names: list[str]) -> dict[str, list[str]]:
    """The Takeout JSON names for each media name, ignoring case. Names with none are left out.

    The JSON name is the media name, or that followed by some or all of ".supplemental-metadata",
    or at least 40 characters cut from the front of the media name. A copy number moves:
    name(1).ext goes with a JSON ending (1).json. A name that has such a number is also matched as
    it is written, but a cut-off match of that kind counts only when nothing else fits. A JSON that
    fits two files goes to neither, unless they are a still and .mov of one name: then the still.
    """
    numbered = {}  # copy number or "" -> media name without it, casefolded -> media names
    written = {}  # media names that have a copy number, casefolded as they are -> media names
    for name in media_names:
        copy = _MEDIA_COPY.fullmatch(name)
        base, number = (copy[1] + copy[3], copy[2]) if copy else (name, "")
        numbered.setdefault(number, {}).setdefault(base.casefold(), []).append(name)
        if number:
            written.setdefault(name.casefold(), []).append(name)
    ordered = {number: sorted(bases) for number, bases in numbered.items()}
    written_order = sorted(written)

    found = {}
    for json_name in sorted(json_names):
        if _ext(json_name) != ".json":
            continue
        whole = json_name[:-len(".json")]
        copy = _JSON_COPY.search(whole)
        number = copy[0] if copy else ""
        stem = whole[:len(whole) - len(number)]
        bases = numbered.get(number, {})
        fits = _named(bases, stem) | _cut_short(bases, ordered.get(number, []), stem) | _named(written, whole)
        # Takeout cuts "x.jpg" and its copy "x(1).jpg" to the same front; the plain JSON is x.jpg's.
        fits = fits or _cut_short(written, written_order, whole)
        still = _live_still(fits)
        if still or len(fits) == 1:
            found.setdefault(still or fits.pop(), []).append(json_name)
    return found


def _read_sidecar(path: str) -> dict | str | None:
    """A Takeout sidecar's contents, or why it cannot be read, or None when there is nothing to keep.

    None covers a file that is no longer there and one that reads but is not a Takeout sidecar.
    """
    try:
        if safety.ensure_readable(path).st_size > _SIDECAR_LIMIT:
            return "too large"
        with open(path, "rb") as f:
            raw = f.read(_SIDECAR_LIMIT + 1)
    except safety.Skip as skip:
        return None if skip.reason == "missing" else skip.reason
    except FileNotFoundError:
        return None
    except PermissionError:
        return "locked"
    except Exception:
        return "unreadable"
    if len(raw) > _SIDECAR_LIMIT:
        return "too large"
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception:  # not UTF-8, not JSON, nested too deeply
        return None
    return data if isinstance(data, dict) and "photoTakenTime" in data else None


def _taken(sidecar: dict) -> int | None:
    """Seconds since 1970 from a sidecar; None when absent, zero or not a number."""
    try:
        return int(sidecar["photoTakenTime"]["timestamp"]) or None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


def _file_names(folder: str) -> list[str]:
    with os.scandir(folder) as listing:
        return [entry.name for entry in listing if not entry.is_dir(follow_symlinks=False)]


def _match_sidecars(paths: list[str]) -> tuple[dict[str, list[str]], list[str]]:
    """The sidecar paths of those media paths that have any, and the paths whose folder cannot be listed."""
    folders = {}
    for path in paths:
        folders.setdefault(os.path.dirname(path), []).append(path)
    sidecars, unlisted = {}, []
    for folder, here in folders.items():
        try:
            names = _file_names(folder)
        except OSError:
            unlisted += here
            continue
        # Every media file in the folder counts, scanned or not, so a limit cannot settle a doubt.
        matches = find_sidecars([name for name in names if _ext(name) in common.IMG | common.VID], names)
        for path in here:
            json_names = matches.get(os.path.basename(path))
            if json_names:
                sidecars[path] = [os.path.join(folder, name) for name in json_names]
    return sidecars, unlisted


def _units(paths: list[str]) -> list[list[str]]:
    """The paths grouped into what belongs together, in path order.

    Still photos and a .mov with the same folder and name are one unit, so a Live Photo is never
    split. This goes by name only: telling the video's length would mean reading it. A limit counts
    these units.
    """
    named = {}
    for path in paths:
        folder, name = os.path.split(path)
        stem, ext = os.path.splitext(name)
        key = (folder, stem.casefold()) if ext.casefold() in _PAIRABLE else (path, None)
        named.setdefault(key, []).append(path)
    units = []
    for group in named.values():
        videos = sum(_ext(path) == ".mov" for path in group)
        if 0 < videos < len(group):
            units.append(group)
        else:
            units.extend([path] for path in group)
    return sorted(units)


def _is_folder(path: str) -> bool:
    try:
        return bool(os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY)
    except OSError:
        return False


def _pair_live_photos(units: list[list[str]], records: dict[str, dict]) -> None:
    """Point each Live Photo's video at its still. A video of unknown length is not one."""
    for unit in units:
        members = [records[path] for path in unit if path in records]
        stills = [record for record in members if record["ext"] in _STILLS]
        if not stills:
            continue
        still = min(stills, key=lambda r: (r["error"] is not None, _STILLS.index(r["ext"]), r["path"]))
        for record in members:
            if record["ext"] == ".mov" and 0 < record["duration"] <= _LIVE_SECONDS:
                record["companion_of"] = still["id"]


def _sha256(path: str) -> str:
    safety.ensure_readable(path)
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _photo(path: str, record: dict) -> Image.Image:
    """The picture, filling in what the record says about a photo. Skip for a tiny one."""
    with media.open_file(path) as im:
        record["exif"] = media.exif_info(im)
        size = im.size
    if max(size) < _TINY_SIDE:
        raise safety.Skip(_TINY)
    picture = media.open_image(path)
    record["w"], record["h"] = picture.size
    return picture


def _video(path: str, record: dict) -> Image.Image:
    """A frame to stand for the video, filling in what the record says about a video."""
    record.update(media.video_probe(path))  # w, h, duration, creation_time
    at = 1.0 if record["duration"] > 2 else 0.0
    frame = media.video_frame(path, at)
    if frame is None and at:
        frame = media.video_frame(path, 0.0)
    if frame is None:
        raise ValueError("no picture could be read from this video")
    return frame


def _jpeg(im: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    im.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def _read(path: str) -> tuple[dict, bytes, bytes]:
    """One file's record, still without an id or links to other files, and its two previews as JPEG."""
    ext = _ext(path)
    kind = "video" if ext in common.VID else "photo"
    # Taken before the bytes are read, so that a change made from here on shows against them.
    st = safety.ensure_readable(path)
    record = {"path": path, "name": os.path.basename(path), "ext": ext, "kind": kind,
              "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": _sha256(path),
              "w": 0, "h": 0, "duration": 0.0, "phash": None, "sharpness": None,
              "exif": {"taken": None, "lens": None, "make": None, "model": None},
              "creation_time": None, "error": None}
    try:
        picture = (_video if kind == "video" else _photo)(path, record)
        thumb = media.square(picture, _THUMB)
        phash, sharpness = media.phash(picture), media.sharpness(picture)
        record.update(phash=phash, sharpness=sharpness)
    except (safety.Skip, PermissionError):
        raise
    except Exception as error:  # damaged files raise all sorts; the file stays in the inventory
        if isinstance(error, OSError) and (error.errno is not None or getattr(error, "winerror", None) is not None):
            raise  # the drive or a cloud provider failed, which says nothing about the file
        record["error"] = str(error)[:200] or type(error).__name__
        thumb = Image.new("RGB", (_THUMB, _THUMB), _PLACEHOLDER)
    return record, _jpeg(thumb, 80), _jpeg(media.square(thumb, _MINI), 72)


def _process(path: str) -> tuple[dict, bytes, bytes] | str:
    """_read, or the reason the file is skipped. Nothing about one file may end the scan."""
    try:
        return _read(path)
    except safety.Skip as skip:
        return skip.reason
    except PermissionError:
        return "locked"
    except Exception:  # other OSErrors, such as a cloud provider's, and anything unforeseen
        return "unreadable"


def _read_unit(unit: list[str], sidecars: dict[str, list[str]]) -> tuple[dict, list[dict]]:
    """For each path of a unit, what _read gave or why it is skipped; and the sidecars that failed.

    The unit travels together with its sidecars. If a sidecar cannot be read, nothing of the unit
    is read; if a member is skipped for anything but being tiny, the others are set aside too.
    """
    attached, failed = {}, []
    for path in unit:
        listed, taken = [], None
        for sidecar_path in sidecars.get(path, []):
            sidecar = _read_sidecar(sidecar_path)
            if isinstance(sidecar, str):
                failed.append({"path": sidecar_path, "reason": sidecar})
            elif sidecar is not None:
                listed.append(sidecar_path)
                taken = taken or _taken(sidecar)
        attached[path] = {"sidecar_taken": taken, "sidecars": listed}
    if failed:
        return dict.fromkeys(unit, _PARTNER), failed
    results = {path: _process(path) for path in unit}
    if any(isinstance(result, str) and result != _TINY for result in results.values()):
        return {path: result if isinstance(result, str) else _PARTNER for path, result in results.items()}, []
    for path, result in results.items():
        if not isinstance(result, str):
            result[0].update(attached[path])
    return results, []


def _in_order(pool: ThreadPoolExecutor, work, items):
    """work(item) for each item on the pool, in order, holding only a few results at a time."""
    waiting = deque()
    for item in items:
        waiting.append(pool.submit(work, item))
        if len(waiting) >= _WORKERS * 4:
            yield waiting.popleft().result()
    while waiting:
        yield waiting.popleft().result()


def scan(source: str, out: Path, exclude: list[str] = (), limit: int = 0, progress=None, roots=None) -> dict:
    """Every photo and video under source, as {"files", "skipped", "online_only"}.

    The same is saved as out/inventory.json, with previews named by record id beside it.
    exclude and roots go to safety.walk, whose errors about the source itself are not caught.
    A limit above 0 scans a repeatable random sample of that many files, a Live Photo counting
    as one. progress(done, total) is called after each file.

    "skipped" holds media files, folders and sidecars. Besides the reasons of safety.walk:
    "locked", "unreadable", "missing", "tiny image", "too large" (a sidecar over 1 MB) and
    "partner skipped" (the other half of a Live Photo, or the sidecar, was skipped).
    "online_only" counts the entries with that reason, sidecars among them.
    """
    found, skipped, passed_over = [], [], set()
    for item in safety.walk(source, exclude, roots):
        if isinstance(item, safety.Found):
            found.append(item.path)
        else:
            skipped.append({"path": item.path, "reason": item.reason})
            if _ext(item.path) in _PAIRABLE and not _is_folder(item.path):
                passed_over.add(item.path)
    units = []
    for unit in _units(sorted([*found, *passed_over])):
        here = [path for path in unit if path not in passed_over]
        if len(here) == len(unit):
            units.append(unit)
        else:
            skipped += [{"path": path, "reason": _PARTNER} for path in here]
    if 0 < limit < len(units):
        units = sorted(random.Random(0).sample(units, limit))
    paths = sorted(path for unit in units for path in unit)

    out = Path(out)
    thumbs, minis = out / "thumbs", out / "mini"
    for folder in (thumbs, minis):
        folder.mkdir(parents=True, exist_ok=True)
    sidecars, unlisted = _match_sidecars(paths)
    ready = dict.fromkeys(unlisted, "unreadable")  # a unit shares a folder, so it is all here or none of it
    records = {}  # path -> record, in id order
    with ThreadPoolExecutor(_WORKERS) as pool:
        outcomes = _in_order(pool, lambda unit: _read_unit(unit, sidecars),
                             [unit for unit in units if unit[0] not in ready])
        for done, path in enumerate(paths, 1):
            # Units come in the order of their first path, so this one's is the next not yet taken.
            while path not in ready:
                results, failed = next(outcomes)
                ready.update(results)
                skipped += failed
            result = ready.pop(path)
            if isinstance(result, str):
                skipped.append({"path": path, "reason": result})
            else:
                record, thumb, mini = result
                number = len(records)
                (thumbs / f"{number}.jpg").write_bytes(thumb)
                (minis / f"{number}.jpg").write_bytes(mini)
                records[path] = {"id": number, **record, "companion_of": None}
            if progress:
                progress(done, len(paths))
    _pair_live_photos(units, records)

    skipped.sort(key=lambda entry: entry["path"])
    result = {"files": list(records.values()), "skipped": skipped,
              "online_only": sum(entry["reason"] == "online only" for entry in skipped)}
    common.save(out / "inventory.json", result)
    return result
