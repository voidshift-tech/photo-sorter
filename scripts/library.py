"""An index of the sorted folder, so a new batch can be checked against what is already sorted.

Each entry is {"path", "sha256", "bytes", "mtime_ns", "phash", "kind"}. The index is kept in
data_root()/library/<sha1 of the folder's key>.json. A file whose size and modified time are
unchanged keeps its entry without being read again, even if it has become online only since.
Online-only files are never opened, and a file that cannot be read is left out; neither stops
the index. Only photos get a perceptual hash: videos are matched by their bytes alone.
"""
import hashlib
import os
from concurrent.futures import ThreadPoolExecutor

import common
import media
import safety

_WORKERS = 4


def _cache_path(library: str):
    name = hashlib.sha1(safety.key(library).encode("utf-8", errors="surrogatepass")).hexdigest()
    return common.data_root() / "library" / f"{name}.json"


def _kind(path: str) -> str:
    return "video" if os.path.splitext(path)[1].casefold() in common.VID else "photo"


def _read_entry(path: str, st: os.stat_result) -> dict:
    """The entry for one file, read from disk. Raises when the file cannot be read."""
    safety.ensure_readable(path)
    with open(path, "rb") as f:
        sha256 = hashlib.file_digest(f, "sha256").hexdigest()
    kind = _kind(path)
    phash = None
    if kind == "photo":
        try:
            phash = media.phash(media.open_image(path))
        except (safety.Skip, PermissionError):
            raise
        except Exception as error:  # a damaged picture can still be matched by its bytes
            if isinstance(error, OSError) and (error.errno is not None or getattr(error, "winerror", None)):
                raise  # the drive or a cloud provider failed
    return {"path": path, "sha256": sha256, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns,
            "phash": phash, "kind": kind}


def _try_read(path: str, st: os.stat_result) -> dict | None:
    try:
        return _read_entry(path, st)
    except Exception:  # locked, gone, online only or a cloud error since the walk: leave it out
        return None


def _unchanged(entry: dict | None, st) -> bool:
    return entry is not None and entry["bytes"] == st.st_size and entry["mtime_ns"] == st.st_mtime_ns


def index(library: str, progress=None, roots=None) -> list[dict]:
    """Every photo and video in the sorted folder, sorted by path. [] when the folder does not exist.

    progress(done, total) follows each file.
    """
    lib = safety.norm(library)
    if not os.path.isdir(lib):
        return []
    cache_path = _cache_path(lib)
    saved = common.load(cache_path, {}) or {}
    cached = {entry["path"]: entry for entry in saved.get("entries", []) if isinstance(entry, dict)}

    kept, to_read = {}, []
    for item in safety.walk(lib, roots=roots):
        if isinstance(item, safety.Found):
            if _unchanged(cached.get(item.path), item.stat):
                kept[item.path] = cached[item.path]
            else:
                to_read.append(item)
        elif item.reason == "online only" and item.path in cached:
            try:
                st = os.lstat(item.path)  # attributes only: nothing is downloaded
            except OSError:
                continue
            if _unchanged(cached[item.path], st):
                kept[item.path] = cached[item.path]

    total = len(kept) + len(to_read)
    done = len(kept)
    if progress and done:
        progress(done, total)
    with ThreadPoolExecutor(_WORKERS) as pool:
        for entry in pool.map(lambda found: _try_read(found.path, found.stat), to_read):
            done += 1
            if entry is not None:
                kept[entry["path"]] = entry
            if progress:
                progress(done, total)

    entries = [kept[path] for path in sorted(kept)]
    common.save(cache_path, {"library": lib, "entries": entries})
    return entries
