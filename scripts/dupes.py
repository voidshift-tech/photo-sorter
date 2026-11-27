"""Which files are copies or near-copies of another. Works on scan records and reads no files.

A copy or near-copy is set aside, so a photo that was wanted gets hidden when this is wrong.
Where there is doubt, nothing is grouped.

A group is {"type": "exact" or "similar", "keep": id, "keep_path": path, "dupes": [ids]}. "keep" is
None when the file kept is one already in the sorted folder.
"""
import os
import re
from datetime import datetime

import numpy as np

NO_SIMILAR = {"docs", "memes", "screenshots"}  # lookalikes here are often different things

_CHAT_FOLDERS = ("whatsapp", "download")
_COPY = re.compile(r"\([0-9]+\)|copy", re.IGNORECASE)
_CAMERA = re.compile(r"(?:IMG|DSC|DSCN|DSCF|PXL|MVIMG|VID)[_-]?[0-9]", re.IGNORECASE)

_TIMED_BITS = 4  # how many hash bits may differ between shots taken close together,
_UNTIMED_BITS = 2  # and between two of which a capture time is missing
_SECONDS = 120
_SHAPE_SHARE = 50  # width to height may differ by 1/50, which is 2%
_EPOCH = datetime(1970, 1, 1)
# A hash sets the bits of the values above their median: 32 of 64 for a picture with detail. Flat
# pictures tie instead. Solid red, solid blue and a plain wall hash to the same single bit, a
# clean sky to a few and a black frame to none, so such hashes would match unrelated pictures.
_MIN_BITS = 24


def originality_key(path: str) -> tuple:
    """A sort key for copies of one file: the smaller, the more likely it is the original."""
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0]
    folder = folder.casefold()
    return (any(part in folder for part in _CHAT_FOLDERS),
            bool(_COPY.search(stem)),
            not _CAMERA.match(stem) or "-wa" in stem.casefold(),
            len(path), path)


def _set_aside(path: str) -> bool:
    """Whether a file of the sorted folder is anywhere under _Review."""
    return "_review" in re.split(r"[\\/]+", path.casefold())[:-1]


def _usable(phash: str | None) -> bool:
    return phash is not None and int(phash, 16).bit_count() >= _MIN_BITS


def _is_png(path: str) -> bool:
    return path.casefold().endswith(".png")


def comparable(record: dict, exclude: set[int]) -> bool:
    """Whether a record is a photo that may be judged by how it looks."""
    return (record["kind"] == "photo" and record["error"] is None and not _is_png(record["path"])
            and _usable(record["phash"]) and record["sharpness"] is not None and record["id"] not in exclude)


def labelled_as_picture(record: dict, labels: dict) -> bool:
    """Whether the record's folder is known and is not one of NO_SIMILAR."""
    label = labels.get(str(record["id"]))
    return label is not None and label["key"] not in NO_SIMILAR


def exact_groups(records: list[dict], library: list[dict]) -> list[dict]:
    """One group for each set of files with the same bytes.

    A copy in the sorted folder is the one kept, and then the whole batch's copies are set aside.
    Copies under its _Review folder do not count.
    """
    filed = {}  # sha256 -> paths in the sorted folder
    for entry in library:
        if not _set_aside(entry["path"]):
            filed.setdefault(entry["sha256"], []).append(entry["path"])
    batch = {}  # sha256 -> records
    for record in records:
        batch.setdefault(record["sha256"], []).append(record)

    groups = []
    for sha256, same in batch.items():
        if sha256 in filed:
            keep, keep_path = None, min(filed[sha256], key=originality_key)
        else:
            best = min(same, key=lambda record: originality_key(record["path"]))
            keep, keep_path = best["id"], best["path"]
        others = [record["id"] for record in same if record["id"] != keep]
        if others:
            groups.append({"type": "exact", "keep": keep, "keep_path": keep_path, "dupes": others})
    return groups


def keep_live_videos(groups: list[dict], records: list[dict], library: list[dict]) -> list[dict]:
    """exact groups changed so that no Live Photo's video is set aside unless a copy of it is kept.

    records are all the scan records, companions included. In a batch group a still that has a video
    is kept first. A still with a video stays a duplicate only when the copy kept comes with the same
    video bytes: the batch keeper's video, or a file of the sorted folder (not under _Review).
    Otherwise it is filed as usual. Sidecars do not count. Other groups pass unchanged.
    """
    by_id = {record["id"]: record for record in records}
    videos = {}  # still id -> its videos' sha256
    for record in records:
        if record["companion_of"] is not None:
            videos.setdefault(record["companion_of"], set()).add(record["sha256"])
    filed = {entry["sha256"] for entry in library if not _set_aside(entry["path"])}
    out = []
    for group in groups:
        if group["type"] != "exact":
            out.append(group)
            continue
        if group["keep"] is None:
            keep, keep_path = None, group["keep_path"]
            others = [dupe for dupe in group["dupes"] if videos.get(dupe, set()) <= filed]
        else:
            members = [by_id[number] for number in (group["keep"], *group["dupes"])]
            best = min(members, key=lambda record: (record["id"] not in videos, originality_key(record["path"])))
            keep, keep_path = best["id"], best["path"]
            kept_videos = videos.get(keep, set())
            others = sorted(record["id"] for record in members
                            if record is not best and videos.get(record["id"], set()) <= kept_videos)
        if others:
            out.append({"type": "exact", "keep": keep, "keep_path": keep_path, "dupes": others})
    return out


def without(groups: list[dict], ids: set[int]) -> list[dict]:
    """New groups with those ids taken out of the dupes; groups left with none are dropped."""
    out = []
    for group in groups:
        others = [dupe for dupe in group["dupes"] if dupe not in ids]
        if others:
            out.append({**group, "dupes": others})
    return out


def _hashes(items: list[dict]) -> np.ndarray:
    return np.array([int(item["phash"], 16) for item in items], dtype=np.uint64)


def _seconds(when: datetime | None) -> float:
    """A capture time as a number, or NaN when it is missing.

    Exactly midnight counts as missing: that is what a name that only gives a day turns into.
    """
    if when is None or (when.hour, when.minute, when.second, when.microsecond) == (0, 0, 0, 0):
        return np.nan
    return (when - _EPOCH).total_seconds()


def similar_groups(records: list[dict], labels: dict, taken: dict[int, datetime | None],
                   exclude: set[int]) -> list[dict]:
    """Groups of shots that look nearly the same, each with the best one kept.

    The largest, then sharpest, then most original shot is kept first, and takes those that look
    like it. A shot is only ever compared with the one kept, so likeness does not chain.
    """
    found = sorted((r for r in records if comparable(r, exclude) and labelled_as_picture(r, labels)),
                   key=lambda r: (-r["w"] * r["h"], -r["sharpness"], originality_key(r["path"])))
    hashes = _hashes(found)
    widths = np.array([r["w"] for r in found], dtype=np.int64)
    heights = np.array([r["h"] for r in found], dtype=np.int64)
    seconds = np.array([_seconds(taken.get(r["id"])) for r in found], dtype=np.float64)
    free = np.ones(len(found), dtype=bool)

    groups = []
    for row, keeper in enumerate(found):
        if not free[row]:
            continue
        # Everything before this row is spoken for. One keeper at a time: a table of every
        # pair would take gigabytes for a large folder.
        distance = np.bitwise_count(hashes[row + 1:] ^ hashes[row])
        near = np.flatnonzero(free[row + 1:] & (distance <= _TIMED_BITS))
        distance, near = distance[near], near + row + 1
        across, down = widths[near] * heights[row], heights[near] * widths[row]
        same_shape = np.abs(across - down) * _SHAPE_SHARE <= np.minimum(across, down)
        apart = np.abs(seconds[near] - seconds[row])  # NaN when either time is missing
        close = np.where(np.isnan(apart), distance <= _UNTIMED_BITS, apart <= _SECONDS)
        matched = near[same_shape & close]
        if matched.size:
            free[matched] = False
            groups.append({"type": "similar", "keep": keeper["id"], "keep_path": keeper["path"],
                           "dupes": [found[other]["id"] for other in matched]})
    return groups


def library_lookalikes(records: list[dict], library: list[dict], exclude: set[int]) -> dict[int, str]:
    """For the records that look like a photo of the sorted folder: id -> that photo's path.

    This only marks them; nothing is set aside for it. The sorted folder's index has no capture
    times, so the stricter distance for a missing time applies. Folders play no part here: to
    leave out documents and screenshots, put their ids in exclude.
    """
    filed = sorted((entry for entry in library
                    if entry["kind"] == "photo" and not _is_png(entry["path"]) and _usable(entry["phash"])
                    and not _set_aside(entry["path"])),
                   key=lambda entry: originality_key(entry["path"]))  # so a tie names the most original
    if not filed:
        return {}
    hashes = _hashes(filed)
    found = {}
    for record in records:
        if comparable(record, exclude):
            distance = np.bitwise_count(hashes ^ np.uint64(int(record["phash"], 16)))
            nearest = int(distance.argmin())
            if distance[nearest] <= _UNTIMED_BITS:
                found[record["id"]] = filed[nearest]["path"]
    return found
