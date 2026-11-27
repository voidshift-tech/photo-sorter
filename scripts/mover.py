"""Moving a preview's files into the sorted folder, and putting them back.

Files move only by rename, one at a time, and nothing is ever overwritten or deleted. Every step
is written to a journal, flushed and synced to disk before the next one, so that a crash or power
loss at any point can be settled later by recover(). The only thing removed is an empty folder that
the same sort created, after that sort has been undone.

The journal is data_root()/journal/<run>.jsonl. It is only ever appended to. One JSON object a line:
    {"t":"start","op":"do","run","when","source","library","items":[{"item","files":[src, ...]}]}
    {"t":"mkdir","path"}                          a folder this sort created (written once it exists)
    {"t":"intent","n","op","item","src","dst","bytes","mtime_ns"}   written before each rename
    {"t":"done","n","op"}  {"t":"fail","n","op","reason"}           written after it
    {"t":"stay","item","path","reason"}           a file the sort left where it was
    {"t":"end","op"} or {"t":"end","op","recovered":true}
    {"t":"start","op":"undo","when"} ... {"t":"end","op":"undo"}    each undo attempt
    {"t":"tidy"}                                   the sort's empty folders have been removed
n numbers one move of src to dst. Putting it back (a rollback or an undo) is op "undo" with the same
n, src and dst; op says which way the rename goes. Where a file is follows from the last settled op
of its n. A fail with reason "gone" means the file was found in neither place at undo time.

move, undo and recover each take lock() themselves; callers must not hold it around them.
"""
import contextlib
import json
import msvcrt
import os
import re
import stat as stat_mod
import threading
from datetime import datetime
from pathlib import Path

import common
import safety

BUSY = "A move or undo is already running."
CHANGED = "changed since the preview"
MISSING = "no longer there"
OUTSIDE_SOURCE = "not inside the folder to sort"
OUTSIDE_LIBRARY = "not inside the sorted folder"
GONE = "gone"
_IN_USE = "in use by another program, or not allowed"
_SYNC = "would cross into or out of a sync folder"
_TAKEN = "name taken"

_RUN_ID = re.compile(r"[0-9A-Za-z][0-9A-Za-z_-]{0,63}")
_DEVICES = {"CON", "PRN", "AUX", "NUL"} | {f"{port}{n}" for port in ("COM", "LPT") for n in range(10)}
_MAX_SUFFIX = 9999
_LINK_TAGS = (stat_mod.IO_REPARSE_TAG_SYMLINK, stat_mod.IO_REPARSE_TAG_MOUNT_POINT)
_ROLES = ("main", "companion", "sidecar")
_CHECKED = 64  # how many already read bytes must be unchanged for a journal to count as appended to


class Busy(Exception):
    """Another move or undo holds the lock."""

    def __init__(self, message: str = BUSY):
        super().__init__(message)


@contextlib.contextmanager
def lock():
    """Hold data_root()/lock for one move, undo or recover. Busy at once if anyone else has it."""
    fd = os.open(common.data_root() / "lock", os.O_RDWR | os.O_CREAT, 0o666)
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            raise Busy() from None
        try:
            yield
        finally:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


# --- small helpers ------------------------------------------------------------------------------

def _run_id(value) -> str:
    """value if it can safely name a journal file, else Refused."""
    if (not isinstance(value, str) or not _RUN_ID.fullmatch(value)
            or value.split(".")[0].upper() in _DEVICES):
        raise safety.Refused("That is not a sort made by this app.")
    return value


def _now() -> str:
    return datetime.now().isoformat(timespec="microseconds")


def _journal_dir() -> Path:
    folder = common.data_root() / "journal"
    folder.mkdir(exist_ok=True)
    return folder


def _reason(error: OSError) -> str:
    if isinstance(error, PermissionError):
        return _IN_USE
    if isinstance(error, FileNotFoundError):
        return MISSING
    return f"could not be moved ({error.strerror or error})"


def _real_folder(path) -> bool:
    return os.path.isdir(path) and not os.path.islink(path) and not os.path.isjunction(path)


def _written_within(child, parent) -> bool:
    """child is parent or inside it, comparing the paths as written (nothing is resolved)."""
    a, b = os.path.abspath(child).casefold(), os.path.abspath(parent).casefold().rstrip("\\")
    return a == b or a.startswith(b + "\\")


def _matches(path, bytes_, mtime_ns) -> bool:
    """True when path is a plain file (not a link) of this size and modified time. Nothing is opened."""
    try:
        st = os.lstat(path)
    except (OSError, ValueError):
        return False
    if stat_mod.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in _LINK_TAGS:
        return False
    return stat_mod.S_ISREG(st.st_mode) and st.st_size == bytes_ and st.st_mtime_ns == mtime_ns


def _listing(path) -> set[str]:
    """The names in a folder, casefolded; empty when the folder does not exist."""
    try:
        return {name.casefold() for name in os.listdir(path)}
    except FileNotFoundError:
        return set()


def _name_taken(path) -> bool:
    """Something is at path, or at a name that differs from it only in case. Never raises."""
    try:
        return os.path.lexists(path) or os.path.basename(path).casefold() in _listing(os.path.dirname(path))
    except OSError:
        return True


def _names(files, suffix: str) -> list[str]:
    """The new names of an item's files with one suffix.

    Main files and companions get it before their extension. A sidecar whose name begins with its
    file's name keeps that relation (IMG.HEIC.json -> IMG__2.HEIC.json); any other gets it before .json.
    """
    out, owner = [], None
    for f in files:
        name = os.path.basename(f["src"])
        if f["role"] != "sidecar" or owner is None:
            stem, ext = os.path.splitext(name)
            owner = (name, len(stem))
            out.append(stem + suffix + ext)
        elif name.casefold().startswith(owner[0].casefold()):
            out.append(name[:owner[1]] + suffix + name[owner[1]:])
        else:
            cut = len(name) - 5 if name.casefold().endswith(".json") else len(os.path.splitext(name)[0])
            out.append(name[:cut] + suffix + name[cut:])
    return out


def _items(plan) -> list[dict]:
    """The plan's items, or Refused when the plan is not one the mover can follow."""
    bad = safety.Refused("This preview cannot be used. Sort again for a new one.")
    if not isinstance(plan, dict) or not isinstance(plan.get("items"), list):
        raise bad
    if not isinstance(plan.get("source"), str) or not isinstance(plan.get("library"), str):
        raise bad
    seen_ids, seen_files = set(), set()
    for item in plan["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("folder"), str):
            raise bad
        item_id, files = item.get("id"), item.get("files")
        if not isinstance(item_id, int) or isinstance(item_id, bool) or item_id in seen_ids:
            raise bad
        seen_ids.add(item_id)
        if not isinstance(files, list) or not files:
            raise bad
        for position, f in enumerate(files):
            if (not isinstance(f, dict) or not isinstance(f.get("src"), str) or not f["src"]
                    or f.get("role") not in _ROLES or (position == 0 and f["role"] == "sidecar")):
                raise bad
            for field in ("bytes", "mtime_ns"):
                if not isinstance(f.get(field), int) or isinstance(f.get(field), bool):
                    raise bad
            if f["src"].casefold() in seen_files:
                raise bad
            seen_files.add(f["src"].casefold())
    return plan["items"]


# --- the journal ----------------------------------------------------------------------------------

class _Journal:
    """Appends lines to one journal, each flushed and synced. Opened for appending only on first write."""

    def __init__(self, path, create: bool = False):
        self._path, self._f = path, None
        if create:
            self._f = open(path, "xb")

    def _open(self):
        f = open(self._path, "ab")
        try:
            end = f.seek(0, os.SEEK_END)
            if end:
                with open(self._path, "rb") as r:
                    r.seek(end - 1)
                    torn = r.read(1) != b"\n"
                if torn:  # a line cut short by a crash: start on a fresh line
                    f.write(b"\n")
        except BaseException:
            f.close()
            raise
        self._f = f

    def write(self, **record):
        if self._f is None:
            self._open()
        self._f.write(json.dumps(record, separators=(",", ":")).encode("ascii") + b"\n")
        self._f.flush()
        os.fsync(self._f.fileno())

    def close(self):
        if self._f is not None:
            self._f.close()
            self._f = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _read_lines(path) -> list[dict]:
    """The journal's lines; a line that does not parse (a torn last line) is left out."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    return _parse(data)


def _parse(data: bytes) -> list[dict]:
    out = []
    for raw in data.split(b"\n"):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except (ValueError, RecursionError):
            continue
        if isinstance(line, dict) and isinstance(line.get("t"), str):
            out.append(line)
    return out


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


class _Run:
    """One sort, replayed from its journal."""

    def __init__(self, run_id: str, lines: list[dict]):
        self.run = run_id
        self.start = None
        self.entries = {}  # n -> {"n","item","src","dst","bytes","mtime_ns","pos","busy","reason"}
        self.by_src = {}  # casefolded src -> [n]
        self.items = {}  # item id -> [src], from the start line
        self.phases = []  # {"op", "ended", "undone": n put back in this phase}
        self.mkdirs, self.stays = [], []
        self._before_undo = None  # the counts as they stood when the first undo began
        self.tidy = False
        for line in lines:
            self._apply(line)

    def _apply(self, line):
        t = line["t"]
        if self.start is None:
            if (t == "start" and line.get("op") == "do" and isinstance(line.get("items"), list)
                    and isinstance(line.get("source"), str) and isinstance(line.get("library"), str)):
                self.start = line
                self.phases.append({"op": "do", "ended": False, "undone": set()})
                for item in line["items"]:
                    if isinstance(item, dict) and isinstance(item.get("files"), list):
                        self.items[item.get("item")] = [f for f in item["files"] if isinstance(f, str)]
            return  # nothing before a whole start line counts
        n, op = line.get("n"), line.get("op")
        if t == "start" and op == "undo":
            if not any(phase["op"] == "undo" for phase in self.phases):
                self._before_undo = self._count_at_dst()
            self.phases.append({"op": "undo", "ended": False, "undone": set()})
        elif t == "mkdir" and isinstance(line.get("path"), str):
            self.mkdirs.append(line["path"])
        elif t == "intent" and _is_int(n) and op in ("do", "undo"):
            entry = self.entries.get(n)
            if entry is None:
                fields = ("src", "dst", "bytes", "mtime_ns")
                if op != "do" or not all(line.get(k) is not None for k in fields):
                    return
                entry = {"n": n, "item": line.get("item"), **{k: line[k] for k in fields},
                         "pos": "src", "busy": None, "reason": None}
                self.entries[n] = entry
                self.by_src.setdefault(str(line["src"]).casefold(), []).append(n)
            entry["busy"] = op
        elif t in ("done", "fail") and n in self.entries:
            entry = self.entries[n]
            if t == "fail":
                entry["reason"] = line.get("reason")
                if line.get("reason") == GONE:
                    entry["pos"], entry["busy"] = "gone", None
                    return
            if entry["busy"] != op:
                return
            entry["busy"] = None
            if t == "done":
                entry["pos"] = "dst" if op == "do" else "src"
                entry["reason"] = None
                if op == "undo":
                    self.phases[-1]["undone"].add(n)
        elif t == "stay":
            self.stays.append({"path": line.get("path"), "reason": line.get("reason")})
        elif t == "end":
            self.phases[-1]["ended"] = True
        elif t == "tidy":
            self.tidy = True

    def _count_at_dst(self) -> tuple[int, int]:
        """(files, items with at least one file) now in the sorted folder."""
        there = [entry["item"] for entry in self.entries.values() if entry["pos"] == "dst"]
        return len(there), len(set(there))

    def counts(self) -> tuple[int, int]:
        """(files, items) the sort moved."""
        return self._count_at_dst() if self._before_undo is None else self._before_undo

    @property
    def when(self) -> str:
        return str(self.start.get("when", ""))

    def unsettled(self) -> list[dict]:
        return sorted((e for e in self.entries.values() if e["busy"]), key=lambda e: e["n"])

    def outstanding(self) -> list[dict]:
        """Files that are, or may be, in the sorted folder."""
        return sorted((e for e in self.entries.values() if e["pos"] == "dst" or e["busy"]), key=lambda e: e["n"])

    def interrupted(self) -> bool:
        return bool(self.unsettled()) or not self.phases[-1]["ended"]

    def state(self) -> str:
        if self.interrupted():
            return "interrupted"
        if not any(phase["op"] == "undo" for phase in self.phases):
            return "moved"
        return "partly undone" if self.outstanding() else "undone"

    def item_entries(self, item) -> list[dict]:
        return [self.entries[n] for src in self.items.get(item, []) for n in self.by_src.get(src.casefold(), [])]

    def where(self, src) -> str:
        entries = [self.entries[n] for n in self.by_src.get(src.casefold(), [])]
        if any(e["busy"] for e in entries):
            return "busy"
        if any(e["pos"] == "dst" for e in entries):
            return "dst"
        if any(e["pos"] == "gone" for e in entries):
            return "gone"
        return "src"


def _load(path: Path) -> _Run | None:
    if not _RUN_ID.fullmatch(path.stem):
        return None
    run = _Run(path.stem, _read_lines(path))
    return run if run.start is not None else None


def _all_runs() -> dict[str, tuple[_Run, Path]]:
    folder = common.data_root() / "journal"
    found = {}
    if folder.is_dir():
        for path in sorted(folder.glob("*.jsonl")):
            run = _load(path)
            if run is not None:
                found[run.run] = (run, path)
    return found


# --- move -------------------------------------------------------------------------------------------

class _Move:
    def __init__(self, journal, source, library, roots, rename):
        self.j, self.source, self.library, self.roots, self.rename = journal, source, library, roots, rename
        self.n = 0
        self.claimed = set()  # casefolded paths this run has used or found taken
        self.listings = {}  # casefolded folder -> casefolded names in it
        self.moved, self.stayed, self.paths = 0, [], {}

    def _names_in(self, folder) -> set[str]:
        k = folder.casefold()
        if k not in self.listings:
            self.listings[k] = _listing(folder)
        return self.listings[k]

    def _stay(self, item, culprit, reason, stuck=()):
        """Record every file of the item as staying. stuck: files left in the sorted folder anyway."""
        stuck = {f["src"]: dst for f, dst in stuck}
        for f in item["files"]:
            if f["src"] in stuck:
                why = f"left in the sorted folder at {stuck[f['src']]}, as it could not be put back"
            elif culprit is None or f["src"] == culprit:
                why = reason
            else:
                why = f"stays with {os.path.basename(culprit)}"
            self.j.write(t="stay", item=item["id"], path=f["src"], reason=why)
            self.stayed.append({"path": f["src"], "reason": why})

    def _check_source(self, f) -> str | None:
        try:
            safety.inside(f["src"], self.source)
        except safety.Refused:
            return OUTSIDE_SOURCE
        try:
            st = safety.ensure_readable(f["src"])
        except safety.Skip as skip:
            return {"missing": MISSING, "link": "a link, not a file"}.get(skip.reason, skip.reason)
        except OSError as error:
            return _reason(error)
        if st.st_size != f["bytes"] or st.st_mtime_ns != f["mtime_ns"]:
            return CHANGED
        return None

    def _folders(self, target) -> str | None:
        """Create the target folder one level at a time. None when it is ready, else why not."""
        chain, place = [], target
        try:
            while not os.path.lexists(place):
                chain.append(place)
                parent = os.path.dirname(place)
                if parent == place:
                    return f"couldn't create the folder {target}"
                place = parent
            # Judged by the path as written: a junction inside the sorted folder resolves elsewhere.
            if not os.path.isdir(place) or (_written_within(place, self.library) and not _real_folder(place)):
                return f"a file or link is in the way of the folder {place}"
        except (OSError, ValueError) as error:
            return f"couldn't create the folder {target} ({error})"
        for level in reversed(chain):
            try:
                os.mkdir(level)
            except FileExistsError:
                if _real_folder(level):
                    continue  # someone else made it just now: it is not this sort's to remove
                return f"a file or link is in the way of the folder {level}"
            except OSError as error:
                return f"couldn't create the folder {level} ({error.strerror or error})"
            self.j.write(t="mkdir", path=level)
            self.listings[level.casefold()] = set()
        try:
            safety.inside(target, self.library)
        except safety.Refused:
            return OUTSIDE_LIBRARY
        return None

    def _free(self, dsts) -> bool:
        seen = set()
        for dst in dsts:
            k = dst.casefold()
            if k in seen or k in self.claimed:
                return False
            seen.add(k)
            folder, name = os.path.split(dst)
            if name.casefold() in self._names_in(folder) or os.path.lexists(dst):
                return False
        return True

    def _target_problem(self, src, dst) -> str | None:
        try:
            safety.inside(dst, self.library)
        except safety.Refused:
            return OUTSIDE_LIBRARY
        if safety.sync_root_of(os.path.dirname(dst), self.roots) != safety.sync_root_of(src, self.roots):
            return _SYNC
        return None

    def _rollback(self, item, done) -> list:
        """Put this item's moved files back, newest first. Returns the (file, dst) that could not go back."""
        stuck = []
        for n, f, dst in reversed(done):
            self.j.write(t="intent", n=n, op="undo", item=item["id"], src=f["src"], dst=dst,
                         bytes=f["bytes"], mtime_ns=f["mtime_ns"])
            try:
                self.rename(dst, f["src"])
            except OSError as error:
                self.j.write(t="fail", n=n, op="undo", reason=_reason(error))
                stuck.append((f, dst))
                continue
            self.j.write(t="done", n=n, op="undo")
        self.moved += len(stuck)
        return stuck

    def _attempt(self, item, dsts) -> bool:
        """Move the item's files to dsts. False when a name turned out to be taken and nothing moved."""
        done = []
        for f, dst in zip(item["files"], dsts):
            problem = self._target_problem(f["src"], dst)
            if problem:
                self._stay(item, None, problem, self._rollback(item, done))
                return True
            self.n += 1
            n = self.n
            self.j.write(t="intent", n=n, op="do", item=item["id"], src=f["src"], dst=dst,
                         bytes=f["bytes"], mtime_ns=f["mtime_ns"])
            try:
                self.rename(f["src"], dst)
            except FileExistsError:
                self.j.write(t="fail", n=n, op="do", reason=_TAKEN)
                self.claimed.add(dst.casefold())
                stuck = self._rollback(item, done)
                if stuck:
                    self._stay(item, None, "a name was taken and the item could not be put back", stuck)
                    return True
                return False
            except OSError as error:
                self.j.write(t="fail", n=n, op="do", reason=_reason(error))
                self._stay(item, f["src"], _reason(error), self._rollback(item, done))
                return True
            self.j.write(t="done", n=n, op="do")
            done.append((n, f, dst))
            self.claimed.add(dst.casefold())
            folder, name = os.path.split(dst)
            self._names_in(folder).add(name.casefold())
        self.moved += len(done)
        self.paths[item["id"]] = dsts[0]
        return True

    def item(self, item):
        for f in item["files"]:
            reason = self._check_source(f)
            if reason:
                return self._stay(item, f["src"], reason)
        try:
            folder = safety.inside(item["folder"], self.library)
        except safety.Refused:
            return self._stay(item, None, OUTSIDE_LIBRARY)
        reason = self._folders(folder)
        if reason:
            return self._stay(item, None, reason)
        for number in range(1, _MAX_SUFFIX + 1):
            suffix = "" if number == 1 else f"__{number}"
            dsts = [os.path.join(folder, name) for name in _names(item["files"], suffix)]
            try:
                if not self._free(dsts):
                    continue
            except OSError as error:
                return self._stay(item, None, f"couldn't look in the folder {folder} ({error.strerror or error})")
            if self._attempt(item, dsts):
                return None
        return self._stay(item, None, "no free name was found")


def move(plan, progress=None, rename=os.rename, roots=None) -> dict:
    """Move a preview's items into the sorted folder.

    Returns {"run", "moved": files moved, "stayed": [{"path","reason"}], "paths": {item id: new main path}}.
    Refused (before anything is written) for a plan that cannot be used, folders that are no longer
    allowed, or a preview that was already moved. progress(done, total) is called after each item.
    """
    run_id = _run_id(plan.get("run") if isinstance(plan, dict) else None)
    items = _items(plan)
    with lock():
        _recover(rename)
        roots = safety.sync_roots() if roots is None else list(roots)
        source, library = safety.check_pair(plan["source"], plan["library"], roots)
        path = _journal_dir() / f"{run_id}.jsonl"
        try:
            journal = _Journal(path, create=True)
        except FileExistsError:
            raise safety.Refused("These files were already moved from this preview. Sort again for a new one.") from None
        with journal:
            journal.write(t="start", op="do", run=run_id, when=_now(), source=source, library=library,
                          items=[{"item": item["id"], "files": [f["src"] for f in item["files"]]} for item in items])
            work = _Move(journal, source, library, roots, rename)
            for number, item in enumerate(items, 1):
                work.item(item)
                if progress:
                    progress(number, len(items))
            journal.write(t="end", op="do")
    return {"run": run_id, "moved": work.moved, "stayed": work.stayed, "paths": work.paths}


# --- undo ---------------------------------------------------------------------------------------------

class _Undo:
    def __init__(self, journal, run, roots, rename):
        self.j, self.run, self.roots, self.rename = journal, run, roots, rename
        self.source, self.library = run.start["source"], run.start["library"]
        self.listings = {}
        self.restored, self.pending, self.gone, self.paths = 0, [], [], {}
        self.split = []  # files back at their original place while the rest of their item waits

    def groups(self) -> list[list[dict]]:
        """Files still in the sorted folder, by item, newest item first and each item's files in reverse."""
        by_item = {}
        for entry in self.run.outstanding():
            by_item.setdefault(entry["item"], []).append(entry)
        groups = [sorted(entries, key=lambda e: e["n"], reverse=True) for entries in by_item.values()]
        return sorted(groups, key=lambda entries: entries[0]["n"], reverse=True)

    def _src_taken(self, src) -> bool:
        folder, name = os.path.split(src)
        k = folder.casefold()
        try:
            if k not in self.listings:
                self.listings[k] = _listing(folder)
            return name.casefold() in self.listings[k] or os.path.lexists(src)
        except OSError:
            return True

    def _classify(self, e) -> tuple[str, str | None]:
        src, dst = e["src"], e["dst"]
        try:
            safety.inside(src, self.source)
            safety.inside(dst, self.library)
        except safety.Refused:
            return "wait", "outside the folders of this sort"
        if safety.sync_root_of(src, self.roots) != safety.sync_root_of(os.path.dirname(dst), self.roots):
            return "wait", _SYNC
        dst_ok = _matches(dst, e["bytes"], e["mtime_ns"])
        if dst_ok and not self._src_taken(src):
            return "restore", None
        if not os.path.lexists(dst):
            return ("back", None) if _matches(src, e["bytes"], e["mtime_ns"]) else ("gone", None)
        if not dst_ok:
            return "wait", ("changed in the sorted folder since the move: move it back to its original place by hand, "
                            "then run Undo again")
        return "wait", "something else now has its original name"

    def _parent(self, src) -> str | None:
        """Make sure src's folder exists, recreating removed folders inside the sorted-from folder."""
        parent, chain = os.path.dirname(src), []
        gone = f"the folder it came from is gone: create the folder {parent} again, then run Undo again"
        try:
            place = parent
            while not os.path.lexists(place):
                chain.append(place)
                if os.path.dirname(place) == place:
                    return gone
                place = os.path.dirname(place)
            if not _real_folder(place) or not safety.is_within(place, self.source):
                return gone
            for level in reversed(chain):
                safety.inside(level, self.source)
                try:
                    os.mkdir(level)
                except FileExistsError:
                    if not _real_folder(level):
                        raise
        except safety.Refused:
            return gone
        except OSError as error:
            return f"couldn't recreate its folder ({error.strerror or error})"
        return None

    def _wait(self, entries, culprit, reason):
        for e in entries:
            why = reason if e is culprit else f"waits for {os.path.basename(culprit['src'])}"
            self.j.write(t="fail", n=e["n"], op="undo", reason=why)
            self.pending.append({"path": e["src"], "now": e["dst"], "reason": why})

    def _forward(self, restored) -> list[dict]:
        """Return already restored files of an item to the sorted folder, so the item stays together.

        Returns those that could not go and so stay at their original place.
        """
        kept = []
        for e in reversed(restored):
            self.j.write(t="intent", n=e["n"], op="do", item=e["item"], src=e["src"], dst=e["dst"],
                         bytes=e["bytes"], mtime_ns=e["mtime_ns"])
            try:
                self.rename(e["src"], e["dst"])
            except OSError as error:
                self.j.write(t="fail", n=e["n"], op="do", reason=_reason(error))
                self.restored += 1  # it stays at its original place
                self.split.append({"path": e["src"], "now": e["src"],
                                   "reason": "put back, but files that go with it are still waiting"})
                kept.append(e)
                continue
            self.j.write(t="done", n=e["n"], op="do")
        return kept

    def _main_back(self, item, back):
        """Note the item's original main path when its main file is among those back there."""
        main = (self.run.items.get(item) or [None])[0]
        if main is not None and main.casefold() in {e["src"].casefold() for e in back}:
            self.paths[item] = main

    def item(self, entries):
        decided = [(e, *self._classify(e)) for e in entries]
        for e, action, _ in decided:
            if action == "gone":
                self.j.write(t="fail", n=e["n"], op="undo", reason=GONE)
                self.gone.append({"path": e["src"], "was": e["dst"]})
        for e, action, _ in decided:
            if action == "back":  # already at its original place
                self.j.write(t="intent", n=e["n"], op="undo", item=e["item"], src=e["src"], dst=e["dst"],
                             bytes=e["bytes"], mtime_ns=e["mtime_ns"])
                self.j.write(t="done", n=e["n"], op="undo")
                self.restored += 1
        live = [e for e, action, _ in decided if action in ("restore", "wait")]
        waiting = [(e, reason) for e, action, reason in decided if action == "wait"]
        back = [e for e, action, _ in decided if action == "back"]
        if waiting:
            self._main_back(entries[0]["item"], back)
            return self._wait(live, *waiting[0])
        restored = []
        for e in live:
            problem = self._parent(e["src"])
            if problem:
                kept = self._forward(restored)
                self._main_back(e["item"], back + kept)
                return self._wait([other for other in live if other not in kept], e, problem)
            self.j.write(t="intent", n=e["n"], op="undo", item=e["item"], src=e["src"], dst=e["dst"],
                         bytes=e["bytes"], mtime_ns=e["mtime_ns"])
            try:
                self.rename(e["dst"], e["src"])
            except OSError as error:
                reason = "something else now has its original name" if isinstance(error, FileExistsError) \
                    else _reason(error)
                self.j.write(t="fail", n=e["n"], op="undo", reason=reason)
                kept = self._forward(restored)
                self._main_back(e["item"], back + kept)
                return self._pending_after_failure([other for other in live if other not in kept], e, reason)
            self.j.write(t="done", n=e["n"], op="undo")
            restored.append(e)
            folder, name = os.path.split(e["src"])
            self.listings.setdefault(folder.casefold(), set()).add(name.casefold())
        self.restored += len(restored)
        self._main_back(entries[0]["item"], back + restored)

    def _pending_after_failure(self, live, culprit, reason):
        """The culprit's fail is already written; record the others as waiting for it."""
        self.pending.append({"path": culprit["src"], "now": culprit["dst"], "reason": reason})
        for e in live:
            if e is not culprit:
                why = f"waits for {os.path.basename(culprit['src'])}"
                self.j.write(t="fail", n=e["n"], op="undo", reason=why)
                self.pending.append({"path": e["src"], "now": e["dst"], "reason": why})


def _linked_folder(run: _Run) -> str | None:
    """The run's folder to sort or sorted folder, if either has since become a link or junction."""
    for folder in (run.start["source"], run.start["library"]):
        try:
            if os.path.islink(folder) or os.path.isjunction(folder):
                return folder
        except (OSError, ValueError):
            return folder
    return None


def _tidy(run: _Run, path: Path):
    """Remove the empty folders this sort created, deepest first, then note that it was done."""
    for folder in sorted(set(run.mkdirs), key=lambda p: (-len(Path(p).parts), p)):
        try:
            if _real_folder(folder):
                os.rmdir(folder)  # only ever removes an empty folder
        except OSError:
            pass
    with _Journal(path) as journal:
        journal.write(t="tidy")


def undo(run_id, progress=None, rename=os.rename, roots=None) -> dict:
    """Put back the files of one sort: the newest one that is not undone yet.

    Returns {"run", "restored": files put back, "pending": [{"path","now","reason"}],
    "gone": [{"path","was"}], "split": [{"path","now","reason"}], "paths": {item id: original main path}}.
    "split" files are back at their original place although the rest of their item is pending.
    A file is renamed back only when it is unchanged in the sorted folder and its original name is
    free; otherwise its whole item waits and undo can be run again. progress(done, total) is called after each item.
    """
    run_id = _run_id(run_id)
    with lock():
        _recover(rename)
        runs = _all_runs()
        if run_id not in runs:
            raise safety.Refused("There is no such sort to undo.")
        run, path = runs[run_id]
        if run.state() == "undone":
            raise safety.Refused("This sort has already been undone.")
        newer = [other for other, _ in runs.values()
                 if other is not run and (other.when, other.run) > (run.when, run.run) and other.state() != "undone"]
        if newer:
            raise safety.Refused("Undo the newer sorts first, newest first.")
        linked = _linked_folder(run)
        if linked:
            raise safety.Refused(f"{linked} is now a link to another place, so nothing was put back.")
        roots = safety.sync_roots() if roots is None else list(roots)
        with _Journal(path) as journal:
            journal.write(t="start", op="undo", when=_now())
            work = _Undo(journal, run, roots, rename)
            groups = work.groups()
            for number, entries in enumerate(groups, 1):
                work.item(entries)
                if progress:
                    progress(number, len(groups))
            journal.write(t="end", op="undo")
        after = _load(path)
        if after is not None and after.state() == "undone":
            _tidy(after, path)
    return {"run": run_id, "restored": work.restored, "pending": work.pending, "gone": work.gone,
            "split": work.split, "paths": work.paths}


# --- recover --------------------------------------------------------------------------------------------

def _settle(run: _Run, path: Path, rename) -> dict:
    """Settle one interrupted sort: each unfinished rename by where the file is, then half-moved items."""
    report = {"run": run.run, "settled": [], "rolled_back": [], "unsure": []}
    with _Journal(path) as journal:
        for e in run.unsettled():
            op = e["busy"]
            frm, to = (e["src"], e["dst"]) if op == "do" else (e["dst"], e["src"])
            at_to, at_from = os.path.lexists(to), os.path.lexists(frm)
            if at_to and not at_from and _matches(to, e["bytes"], e["mtime_ns"]):
                journal.write(t="done", n=e["n"], op=op)
                report["settled"].append(e["src"])
            elif at_from and not at_to:
                journal.write(t="fail", n=e["n"], op=op, reason="stopped before the rename")
                report["settled"].append(e["src"])
            else:
                why = ("found in both places" if at_to and at_from else
                       "found in neither place" if not at_to else "changed since it was moved")
                report["unsure"].append({"path": e["src"], "now": e["dst"], "reason": why})
        if report["unsure"]:
            return report  # a file whose place is unclear: touch nothing more until it is sorted out
        run = _load(path)
        phase = run.phases[-1]
        linked = _linked_folder(run)
        if linked and not phase["ended"]:
            report["unsure"].append({"path": linked, "now": linked,
                                     "reason": "this folder is now a link, so nothing was moved back"})
            return report
        if not phase["ended"]:
            for item in run.items:
                entries = run.item_entries(item)
                if phase["op"] == "do":
                    places = [run.where(src) for src in run.items[item]]
                    if "dst" in places and "src" in places:
                        back = sorted((e for e in entries if e["pos"] == "dst"), key=lambda e: e["n"], reverse=True)
                        _turn(journal, back, "undo", rename, report)
                else:
                    again = [e for e in entries if e["n"] in phase["undone"] and e["pos"] == "src"]
                    if again and any(e["pos"] == "dst" for e in entries):
                        _turn(journal, sorted(again, key=lambda e: e["n"]), "do", rename, report)
            if not report["unsure"]:
                journal.write(t="end", op=phase["op"], recovered=True)
    return report


def _turn(journal, entries, op, rename, report):
    """Rename entries the way op says (undo: back to src; do: to dst), never onto anything."""
    for e in entries:
        frm, to = (e["dst"], e["src"]) if op == "undo" else (e["src"], e["dst"])
        if _name_taken(to) or not _matches(frm, e["bytes"], e["mtime_ns"]):
            report["unsure"].append({"path": e["src"], "now": e["dst"] if op == "undo" else e["src"],
                                     "reason": "could not be put back with the files that go with it"})
            continue
        journal.write(t="intent", n=e["n"], op=op, item=e["item"], src=e["src"], dst=e["dst"],
                      bytes=e["bytes"], mtime_ns=e["mtime_ns"])
        try:
            rename(frm, to)
        except OSError as error:
            journal.write(t="fail", n=e["n"], op=op, reason=_reason(error))
            report["unsure"].append({"path": e["src"], "now": frm, "reason": _reason(error)})
            continue
        journal.write(t="done", n=e["n"], op=op)
        report["rolled_back"].append(e["src"])


def _recover(rename) -> list[dict]:
    reports = []
    for run, path in _all_runs().values():
        if run.state() == "undone":
            if not run.tidy:
                _tidy(run, path)
        elif run.interrupted():
            reports.append(_settle(run, path, rename))
    return reports


def recover(rename=os.rename) -> list[dict]:
    """Settle sorts that a crash or a closed window interrupted.

    An unfinished rename is marked done when the file is only at its new place and unchanged, or
    failed when it is only at its old place; when it is in both places or neither, it is reported
    and nothing is changed. An item left half-moved is then put back together. Returns one report
    per interrupted sort: {"run", "settled": [src], "rolled_back": [src], "unsure": [{"path","now","reason"}]}.
    """
    with lock():
        return _recover(rename)


# --- history ----------------------------------------------------------------------------------------------

class _Followed:
    """What runs() remembers of one journal, so that a poll reads only the lines added since."""

    def __init__(self, run_id: str):
        self.run = _Run(run_id, [])  # fed whole lines only
        self.read = 0  # bytes of the journal fed to it
        self.last = b""  # the end of those bytes
        self.key = None  # (file, size, modified time) when entry was made
        self.entry = None


_history = {}  # journal path -> _Followed
_history_lock = threading.Lock()  # guards _history and everything in it


def _summary(run: _Run) -> dict | None:
    """The run as runs() lists it, sharing no list with it; None without a whole start line."""
    if run.start is None:
        return None
    undo_tried = any(phase["op"] == "undo" for phase in run.phases)
    pending = [{"path": e["src"], "now": e["dst"],
                "reason": e["reason"] or ("not put back yet" if undo_tried else "unclear after an interruption")}
               for e in run.outstanding() if undo_tried or e["busy"]]
    moved, items = run.counts()
    return {"run": run.run, "when": run.when, "source": run.start["source"], "library": run.start["library"],
            "moved": moved, "items": items, "state": run.state(), "pending": pending, "stayed": list(run.stays)}


def _follow(path: Path) -> dict | None:
    """The summary of one journal. Journals only grow; one that did anything else is read afresh."""
    try:
        with open(path, "rb") as f:
            st = os.fstat(f.fileno())
            key = (st.st_ino, st.st_size, st.st_mtime_ns)
            seen = _history.get(path)
            if seen is not None and seen.key == key:
                return seen.entry
            if seen is not None and (key[0] != seen.key[0] or key[1] <= seen.key[1]):
                seen = None
            if seen is not None:
                f.seek(seen.read - len(seen.last))
                if f.read(len(seen.last)) != seen.last:
                    seen = None
            if seen is None:
                seen = _Followed(path.stem)
            f.seek(seen.read)
            data = f.read()
    except OSError:
        _history.pop(path, None)
        return None
    _history.pop(path, None)  # forgotten if a line cannot be applied
    cut = data.rfind(b"\n") + 1
    for line in _parse(data[:cut]):
        seen.run._apply(line)
    seen.read += cut
    seen.last = (seen.last + data[:cut])[-_CHECKED:]
    # A last line without its newline counts if it is whole, but is read again next time.
    whole = _parse(data[cut:])
    seen.entry = _summary(_Run(path.stem, _read_lines(path)) if whole else seen.run)
    seen.key = key
    _history[path] = seen
    return seen.entry


def runs() -> list[dict]:
    """Every sort, newest first: {"run","when","source","library","moved","items","state","pending","stayed"}.

    moved counts files and items counts the plan's items. Reads the journals only; never waits for
    the mover's lock. move, undo and recover read the journals themselves, afresh.
    """
    folder = common.data_root() / "journal"
    with _history_lock:
        paths = [path for path in folder.glob("*.jsonl") if _RUN_ID.fullmatch(path.stem)] if folder.is_dir() else []
        for old in set(_history) - set(paths):
            del _history[old]
        out = [dict(entry) for entry in map(_follow, sorted(paths)) if entry is not None]
    out.sort(key=lambda entry: (entry["when"], entry["run"]), reverse=True)
    return out


def main_paths(run_id) -> dict:
    """{item id: where the journal says the item's main file is now}.

    An item whose main file's place is unclear, or that is gone, is left out. Takes no lock.
    """
    run = _load(common.data_root() / "journal" / f"{_run_id(run_id)}.jsonl")
    out = {}
    for item, files in (run.items.items() if run else ()):
        if not files:
            continue
        entries = [run.entries[n] for n in run.by_src.get(files[0].casefold(), [])]
        if any(e["busy"] for e in entries):
            continue
        there = next((e["dst"] for e in entries if e["pos"] == "dst"), None)
        if there is not None:
            out[item] = there
        elif not any(e["pos"] == "gone" for e in entries):
            out[item] = files[0]
    return out
