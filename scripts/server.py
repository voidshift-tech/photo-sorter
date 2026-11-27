"""The local server: serves the dashboard and is the only way it touches anything.

    python scripts/server.py [--no-browser]        port PORT, else 8765

It listens on 127.0.0.1 only. Every request must name this server in its Host header; the API
and the pictures need the secret token made at each launch, which the page receives in a
<meta name="ps-token"> tag; changes also need this page's Origin and a JSON body. A sort runs
pipeline.py as a subprocess; move and undo run here through mover.py. One job at a time.
"""
import sys

sys.dont_write_bytecode = True  # nothing is written into the project

import argparse
import ctypes
import hmac
import html
import http.client
import http.server
import io
import json
import os
import random
import re
import secrets
import socket
import socketserver
import subprocess
import threading
import urllib.parse
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageOps

import common
import media
import mover
import plan as planner
import safety

DEFAULT_PORT = 8765
DASHBOARD = common.ROOT / "dashboard"
PIPELINE = common.ROOT / "scripts" / "pipeline.py"
LABELLER = common.ROOT / "scripts" / "label_local.py"
STATIC = {"/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8"),
          "/components.css": ("components.css", "text/css; charset=utf-8"),
          "/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
          # the 3D view: its own module and Three.js 0.187.0 (MIT), which it imports
          "/stage3d.js": ("stage3d.js", "text/javascript; charset=utf-8"),
          "/vendor/three.module.js": ("vendor/three.module.js", "text/javascript; charset=utf-8"),
          "/vendor/three.core.js": ("vendor/three.core.js", "text/javascript; charset=utf-8")}
SECURITY_HEADERS = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                    ("Referrer-Policy", "no-referrer"),
                    ("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'"),
                    ("X-Frame-Options", "DENY"))

BUSY = "Something is already running."
QUITTING = "The photo sorter is closing."
ALREADY_MOVED = "These files were already moved from this preview. Sort again for a new one."
NO_PLAN = "There is no preview yet. Sort a folder first."
SORT_FAILED = "The sort stopped unexpectedly. Nothing was moved."
EMBED_FAILED = "The folders were saved, but getting them ready failed. The next sort will try again."
UNEXPECTED = "Something went wrong and the job stopped."
ONLINE_ONLY_MESSAGE = ("This file is only in OneDrive online, so it is not opened. To include it, right-click it "
                       "and choose Always keep on this device.")
PEEK_BUSY = "A folder is already being looked at."

_MAX_BODY = 1 << 20
_MAX_TEXT = 2000
_MAX_LIMIT = 10_000_000
_MAX_FOLDERS = 40
_PREVIEWS = 24
_PREVIEW_SIDE = 96
_FULL_SIDE = 2400
_CHUNK = 1 << 20
_LOG_LINES = 40
_ID = r"([0-9]{1,9})"
_FILE_ROUTE = re.compile(rf"/api/file/{_ID}")
_MEDIA_ROUTE = re.compile(rf"/media/(thumbs|mini)/{_ID}\.jpg")
_PEEK_ROUTE = re.compile(rf"/media/peek/{_ID}\.jpg")
_RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")
_CATEGORY_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}")
_PREVIEWABLE = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp"}
_CONVERT = {".heic", ".heif", ".tif", ".tiff", ".bmp"}
_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp",
          ".gif": "image/gif", ".mp4": "video/mp4", ".m4v": "video/mp4",
          ".mov": "video/mp4",  # most phone .mov files play in a browser as mp4
          ".3gp": "video/3gpp", ".webm": "video/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"}
_PICK_TITLES = {"source": "Choose the folder with your photos", "library": "Choose where the sorted photos go"}
_PICKER = """\
import ctypes, json, sys, tkinter
from tkinter import filedialog
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)  # or Windows stretches the dialog and it looks blurry
except (AttributeError, OSError):
    pass
root = tkinter.Tk()
root.withdraw()
root.attributes("-topmost", True)
root.update()
path = filedialog.askdirectory(parent=root, title=sys.argv[1], mustexist=True)
root.destroy()
sys.stdout.write(json.dumps(path or None))
"""


class Problem(Exception):
    """A request that is refused with this status and message."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class JobFailed(Exception):
    """A job that ended with a message for the user."""


def _message(error: BaseException) -> str:
    """What the user is told about an error: never a traceback or an error number."""
    if isinstance(error, (safety.Refused, mover.Busy, JobFailed)):
        return str(error) or UNEXPECTED
    if isinstance(error, OSError):
        return error.strerror or "The folder or file could not be reached."
    return UNEXPECTED


def _is_network(path: str) -> bool:
    return path.replace("/", "\\").startswith("\\\\")


def _child_env() -> dict:
    return {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1", "ORT_DISABLE_TELEMETRY": "1",
            "PYTHONIOENCODING": "utf-8"}


def run_picker(kind: str) -> str | None:
    """The folder chosen in a Windows folder dialog, or None. The dialog runs in its own process."""
    done = subprocess.run([sys.executable, "-I", "-B", "-c", _PICKER, _PICK_TITLES[kind]],
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=1800,
                          creationflags=subprocess.CREATE_NO_WINDOW, env=_child_env())
    try:
        path = json.loads(done.stdout.decode("utf-8", errors="replace") or "null")
    except ValueError:
        return None
    return path if isinstance(path, str) and path else None


def launch_explorer(command: str) -> None:
    """Start Explorer with this command line. It only shows folders; it is never given a file to open."""
    explorer = os.path.join(os.environ.get("SystemRoot", "C:\\Windows"), "explorer.exe")
    subprocess.Popen(command, executable=explorer, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)


def _jpeg(im: Image.Image, quality: int) -> bytes:
    buffer = io.BytesIO()
    im.save(buffer, "JPEG", quality=quality)
    return buffer.getvalue()


def _rgb(im: Image.Image) -> Image.Image:
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:  # damaged EXIF; the pixels are still good
        pass
    if im.mode.startswith("I;16"):
        import numpy as np
        return Image.fromarray((np.asarray(im) >> 8).astype(np.uint8)).convert("RGB")
    return im.convert("RGB")


def _small_preview(path: str) -> bytes | None:
    """A small square JPEG of a photo for the folder peek, or None if it cannot be made."""
    try:
        with media.open_file(path) as im:  # checks that the file may be opened
            im.draft("RGB", (_PREVIEW_SIDE * 2, _PREVIEW_SIDE * 2))
            im.load()
            return _jpeg(media.square(_rgb(im), _PREVIEW_SIDE), 75)
    except Exception:  # online only, locked, damaged: no preview for it
        return None


class App:
    """Everything one server knows: its token, the job slot and the latest report."""

    def __init__(self, port: int, token: str):
        self.port = port
        self.token = token
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.origins = {f"http://{host}" for host in self.hosts}
        self.lock = threading.RLock()  # the job slot, and the plan while it is changed
        self.data_lock = threading.RLock()  # saves of settings, categories, plan, labels and inventory
        self.peek_lock = threading.Lock()
        self.pick_lock = threading.Lock()
        self.job = {"running": False, "kind": None, "phase": None, "done": 0, "total": 0, "error": None, "log": []}
        self.report = None
        self.thread = None
        self.proc = None
        self.stopping = False
        self.quitting = False  # the Quit button was pressed: nothing new may start
        self.quit_done = threading.Event()
        self.shutdown = lambda: None  # stops serving; set by make_server
        self._cache = {}

    # --- data files --------------------------------------------------------------------------------

    @staticmethod
    def current(name: str) -> Path:
        return common.data_root() / "current" / name

    @staticmethod
    def _read(path, default=None):
        try:
            value = common.load(path, default)
        except (OSError, ValueError):
            return default
        return default if value is None else value

    def _cached(self, key, signature, make):
        hit = self._cache.get(key)
        if hit is not None and hit[0] == signature:
            return hit[1]
        value = make()
        self._cache[key] = (signature, value)
        return value

    def _cached_file(self, path, default):
        try:
            st = os.stat(path)
        except OSError:
            return default
        return self._cached(os.fspath(path), (st.st_mtime_ns, st.st_size), lambda: self._read(path, default))

    def inventory(self) -> dict:
        found = self._cached_file(self.current("inventory.json"), None)
        return found if isinstance(found, dict) else {"files": [], "skipped": [], "online_only": 0}

    def plan(self) -> dict | None:
        found = self._cached_file(self.current("plan.json"), None)
        return found if isinstance(found, dict) and isinstance(found.get("run"), str) else None

    def settings(self) -> dict:
        found = self._read(common.data_root() / "settings.json", {})
        return found if isinstance(found, dict) else {}

    def runs(self) -> list[dict]:
        try:
            return mover.runs()  # it remembers what it has read, so polling stays cheap
        except Exception:  # a journal that cannot be read must not stop the page
            return []

    def moved(self, plan) -> bool:
        return any(run["run"] == plan["run"] for run in self.runs())

    def roots(self) -> list[str]:
        """The folders whose files may be shown or opened: the preview's and the last sort's."""
        found = []
        for place in (self.plan() or {}, self.settings()):
            for name in ("source", "library"):
                value = place.get(name)
                if isinstance(value, str) and value and not _is_network(value):
                    found.append(value)
        return found

    def record(self, number: int) -> dict:
        for record in self.inventory().get("files", []):
            if isinstance(record, dict) and record.get("id") == number and isinstance(record.get("path"), str):
                return record
        raise Problem(404, "That file is not in the current sort.")

    def checked_path(self, path: str) -> str:
        """path, if its folder lies inside one of roots().

        Only the folder is resolved, so the file itself is never opened here, and a network path
        is refused before anything looks at it.
        """
        outside = Problem(403, "That file is outside the folders of this sort.")
        name = os.path.basename(path)
        if _is_network(path) or not os.path.isabs(path) or not name or re.search(r'[<>:"|?*\x00-\x1f]', name):
            raise outside
        folder = os.path.dirname(path)
        for root in self.roots():
            try:
                if safety.is_within(folder, root):
                    return path
            except (OSError, ValueError):
                continue
        raise outside

    # --- state ----------------------------------------------------------------------------------------

    def state(self) -> dict:
        with self.lock:
            job = {**self.job, "log": list(self.job["log"])}
        settings = self.settings()
        current = self.plan()
        return {"test": common.is_test_data(), "categories": common.categories(),
                "settings": {"source": settings.get("source"), "library": settings.get("library")},
                "job": job, "files": len(self.inventory().get("files", [])),
                "has_plan": current is not None and not self.moved(current),
                "runs": self.runs(), "report": self.report}

    # --- jobs -----------------------------------------------------------------------------------------

    def free(self):
        if self.quitting:
            raise Problem(409, QUITTING)
        if self.job["running"]:
            raise Problem(409, BUSY)

    def start(self, kind: str, work) -> None:
        """Run work in a thread as the one job. Problem(409) if a job is already running."""
        with self.lock:
            self.free()
            self.job.update(running=True, kind=kind, phase=None, done=0, total=0, error=None, log=[])
            self.thread = threading.Thread(target=self._run, args=(work,), daemon=True)
            self.thread.start()

    def _run(self, work):
        error = None
        try:
            work()
        except Exception as caught:
            error = _message(caught)
            if error == UNEXPECTED:
                print(f"A job stopped: {type(caught).__name__}", file=sys.stderr)
        finally:
            with self.lock:
                self.job.update(running=False, error=error)
                if error:
                    self.log(error)

    def log(self, line: str):
        with self.lock:
            self.job["log"] = (self.job["log"] + [line])[-_LOG_LINES:]

    def progress(self, phase, done, total):
        with self.lock:
            self.job.update(phase=phase, done=done, total=total)

    def _spawn(self, script, arguments, name, stdout):
        logs = common.data_root() / "logs"
        logs.mkdir(exist_ok=True)
        errors = open(logs / f"{name}.txt", "wb")  # the app's own file, for working out what went wrong
        try:
            with self.lock:
                if self.stopping:
                    raise JobFailed(UNEXPECTED)
                self.proc = subprocess.Popen([sys.executable, "-B", os.fspath(script), *arguments],
                                             stdin=subprocess.DEVNULL, stdout=stdout, stderr=errors,
                                             cwd=common.data_root(), env=_child_env(),
                                             creationflags=subprocess.CREATE_NO_WINDOW)
        except BaseException:
            errors.close()
            raise
        return self.proc, errors

    def sort_job(self, source, library, limit):
        proc, errors = self._spawn(PIPELINE, ["--source", source, "--library", library, "--limit", str(limit)],
                                   "sort", subprocess.PIPE)
        failure = None
        try:
            with proc.stdout:
                for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace").strip()[:_MAX_TEXT]
                    word, _, rest = line.partition(" ")
                    if word == "PHASE" and rest:
                        self.progress(rest, 0, 0)
                        self.log(line)
                    elif word == "PROGRESS":
                        numbers = rest.split()
                        if len(numbers) == 2 and all(n.isascii() and n.isdigit() for n in numbers):
                            self.progress(self.job["phase"], int(numbers[0]), int(numbers[1]))
                    elif word == "ERROR":
                        failure = rest or SORT_FAILED
            code = proc.wait()
        finally:
            errors.close()
        if code != 0:
            raise JobFailed(failure or SORT_FAILED)
        self.log("The preview is ready.")

    def embed_job(self):
        proc, errors = self._spawn(LABELLER, ["--embed"], "embed", subprocess.DEVNULL)
        try:
            code = proc.wait()
        finally:
            errors.close()
        if code != 0:
            raise JobFailed(EMBED_FAILED)
        self.log("The folders are ready.")

    def move_job(self, plan):
        result = mover.move(plan, progress=lambda done, total: self.progress("move", done, total))
        self._update_paths(plan["run"], result["paths"])
        self.report = {"kind": "move", **result}
        self.log(f"Moved {result['moved']} files; {len(result['stayed'])} stayed where they were.")

    def undo_job(self, run):
        result = mover.undo(run, progress=lambda done, total: self.progress("undo", done, total))
        self._update_paths(run, result["paths"])
        self.report = {"kind": "undo", **result}
        self.log(f"Put back {result['restored']} files; {len(result['pending'])} are still waiting.")

    def follow_journal(self):
        """Point the current inventory at where the journal says the preview's files are."""
        current = self.plan()
        if current is not None:
            self._update_paths(current["run"], mover.main_paths(current["run"]))

    def _update_paths(self, run, paths):
        """Point the current inventory at the files' new places, if it is the sort that was moved."""
        if not paths:
            return
        with self.data_lock:
            current = self._read(self.current("plan.json"))
            if not isinstance(current, dict) or current.get("run") != run:
                return  # ids start again at 0 in every sort: another sort's records must not change
            inventory = self._read(self.current("inventory.json"))
            if not isinstance(inventory, dict):
                return
            for record in inventory.get("files", []):
                new = paths.get(record.get("id")) if isinstance(record, dict) else None
                if isinstance(new, str):
                    record["path"], record["name"] = new, os.path.basename(new)
            common.save(self.current("inventory.json"), inventory)

    def stop(self):
        """Stop a running subprocess and wait a little for the job thread."""
        with self.lock:
            self.stopping = True
            proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
        if self.thread is not None:
            self.thread.join(30)


# --- the API --------------------------------------------------------------------------------------------

def api_quit(app: App, body):
    """Close the app. Refused while a job runs, so a move or undo is never cut off."""
    with app.lock:
        app.free()
        app.quitting = True
    return {"ok": True}

def _text(body, name, required=True) -> str | None:
    value = body.get(name)
    if value is None and not required:
        return None
    if not isinstance(value, str) or len(value) > _MAX_TEXT:
        raise Problem(400, "That request is missing something. Reload the page and try again.")
    return value


def _number(value) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise Problem(400, "That request is missing something. Reload the page and try again.")
    return value


def api_peek(app: App, body):
    src = safety.check_source(_text(body, "source"))
    if not app.peek_lock.acquire(blocking=False):
        raise Problem(409, PEEK_BUSY)
    try:
        photos = videos = size = online = 0
        skipped, pictures = {}, []
        for entry in safety.walk(src):
            if isinstance(entry, safety.Found):
                ext = os.path.splitext(entry.path)[1].casefold()
                if ext in common.VID:
                    videos += 1
                else:
                    photos += 1
                    if ext in _PREVIEWABLE:
                        pictures.append(entry.path)
                size += entry.stat.st_size
            elif entry.reason == "online only":
                online += 1
            else:
                skipped[entry.reason] = skipped.get(entry.reason, 0) + 1
        folder = common.data_root() / "peek"
        common.wipe(folder)
        folder.mkdir(parents=True)
        chosen = random.Random(3).sample(pictures, min(_PREVIEWS, len(pictures)))
        with ThreadPoolExecutor(4) as pool:
            made = list(pool.map(_small_preview, chosen))
        previews = []
        for data in made:
            if data:
                (folder / f"{len(previews)}.jpg").write_bytes(data)
                previews.append(f"/media/peek/{len(previews)}.jpg")
    finally:
        app.peek_lock.release()
    return {"source": src, "photos": photos, "videos": videos, "bytes": size, "online_only": online,
            "skipped": skipped, "previews": previews, "suggested_library": _suggest(app, src)}


def _suggest(app: App, src: str) -> str:
    """The latest sorted folder that pairs with this folder, else "<folder> (sorted)"."""
    for library in app.settings().get("libraries") or []:
        if isinstance(library, str):
            try:
                return safety.check_pair(src, library)[1]
            except (safety.Refused, OSError):
                continue
    return src + " (sorted)"


def api_pick(app: App, body):
    kind = body.get("kind")
    if kind not in _PICK_TITLES:
        raise Problem(400, "Say which folder to choose.")
    if not app.pick_lock.acquire(blocking=False):
        raise Problem(409, "A folder window is already open.")
    try:
        path = run_picker(kind)
    finally:
        app.pick_lock.release()
    return {"path": os.path.normpath(path) if path else None}


def api_sort(app: App, body):
    app.free()
    source, library = _text(body, "source"), _text(body, "library")
    limit = _number(body.get("limit", 0))
    if not 0 <= limit <= _MAX_LIMIT:
        raise Problem(400, "The number of files to try must be 0 (all) or more.")
    src, lib = safety.check_pair(source, library)
    with app.lock:
        app.free()
        with app.data_lock:
            settings = app.settings()
            earlier = [old for old in settings.get("libraries") or []
                       if isinstance(old, str) and old.casefold() != lib.casefold()]
            common.save(common.data_root() / "settings.json",
                        {"source": src, "library": lib, "libraries": [lib, *earlier][:10]})
        app.report = None
        app.start("sort", lambda: app.sort_job(src, lib, limit))
    return app.state()


def _movable(app: App) -> dict:
    current = app.plan()
    if current is None:
        raise Problem(409, NO_PLAN)
    if app.moved(current):
        raise Problem(409, ALREADY_MOVED)
    return current


def _probe_mover():
    """Problem(409) when another process is moving or undoing."""
    try:
        with mover.lock():
            pass
    except mover.Busy as busy:
        raise Problem(409, str(busy)) from None


def api_move(app: App, body):
    app.free()
    with app.lock:
        app.free()
        current = _movable(app)
        _probe_mover()
        app.start("move", lambda: app.move_job(current))
    return app.state()


def api_undo(app: App, body):
    app.free()
    run = _text(body, "run")
    runs = app.runs()
    found = next((entry for entry in runs if entry["run"] == run), None)
    if found is None:
        raise Problem(400, "There is no such sort to undo.")
    if found["state"] == "undone":
        raise Problem(400, "This sort has already been undone.")
    newest = next(entry for entry in runs if entry["state"] != "undone")
    if newest["run"] != run:
        raise Problem(400, "Undo the newer sorts first, newest first.")
    with app.lock:
        app.free()
        _probe_mover()
        app.start("undo", lambda: app.undo_job(run))
    return app.state()


def api_reassign(app: App, body):
    app.free()
    with app.lock:
        app.free()
        current = _movable(app)  # once moved, a preview can no longer be changed
        number, target = _number(body.get("id")), _text(body, "target")
        changed = planner.reassign(current, number, target, common.categories())
        with app.data_lock:
            common.save(app.current("plan.json"), changed)
            common.save(app.current("labels.json"), planner.card_keys(changed))
    item = next(item for item in changed["items"] if item["id"] == number)
    return {"item": item, "summary": planner.summary(changed)}


def _clean_categories(cats) -> list[dict]:
    """The folder list with only the fields the app uses, each a short text; Refused otherwise."""
    if not isinstance(cats, list) or not cats:
        raise safety.Refused("The folder list is empty.")
    if len(cats) > _MAX_FOLDERS:
        raise safety.Refused(f"There can be at most {_MAX_FOLDERS} folders.")
    out = []
    for cat in cats:
        if not isinstance(cat, dict):
            raise safety.Refused("Each folder must have a key, a kind and a name.")
        key = cat.get("key")
        if not isinstance(key, str) or not _CATEGORY_KEY.fullmatch(key):
            raise safety.Refused("Each folder needs a short key of letters and numbers.")
        clean = {"key": key, "kind": cat.get("kind"), "label": cat.get("label")}
        for name, longest in (("label", 60), ("emoji", 16), ("rule", 400)):
            value = cat.get(name)
            if value is None and name != "label":
                continue
            if not isinstance(value, str) or len(value) > longest:
                raise safety.Refused(f"The {'name' if name == 'label' else name} of folder {key!r} "
                                     f"must be text of at most {longest} characters.")
            clean[name] = value
        out.append(clean)
    return safety.check_categories(out)


def api_categories(app: App, body):
    app.free()
    cats = _clean_categories(body.get("categories"))
    with app.lock:
        app.free()
        old = {cat.get("key"): cat for cat in common.categories() if isinstance(cat, dict)}
        for cat in cats:
            before = old.get(cat["key"])
            if (before and before.get("prompts") and before.get("label") == cat["label"]
                    and before.get("rule") == cat.get("rule")):
                cat["prompts"] = before["prompts"]
        with app.data_lock:
            common.save(common.data_root() / "categories.json", cats)
        app.start("embed", app.embed_job)
    return app.state()


def api_open(app: App, body):
    if ("id" in body) == ("folder" in body):
        raise Problem(400, "Say which file or folder to show.")
    if "id" in body:
        try:
            record = app.record(_number(body["id"]))
            path = app.checked_path(record["path"])
        except Problem as problem:
            raise Problem(400, str(problem)) from None
        if not os.path.lexists(path):
            raise Problem(400, "That file is no longer there.")
        launch_explorer(f'explorer.exe /select,"{path}"')
        return {"ok": True}
    folder = _text(body, "folder")
    library = app.settings().get("library") or (app.plan() or {}).get("library")
    if not isinstance(library, str):
        raise Problem(400, "Sort a folder first, then its folders can be opened.")
    refused = Problem(400, "That folder is not there, or is outside the folders of this sort.")
    try:
        full = os.path.normpath(os.path.join(library, folder)) if folder else safety.norm(library)
    except (safety.Refused, ValueError):
        raise refused from None
    # Before anything resolves it: resolving a network path would reach another computer.
    if _is_network(folder) or _is_network(full) or '"' in full:
        raise refused
    try:
        inside = any(safety.is_within(full, root) for root in app.roots())
    except (OSError, ValueError):
        inside = False
    if not inside or not os.path.isdir(full) or os.path.islink(full) or os.path.isjunction(full):
        raise refused
    launch_explorer(f'explorer.exe "{full}"')
    return {"ok": True}


def api_state(app: App):
    return app.state()


def api_labels(app: App):
    found = app._read(app.current("labels.json"), {})
    return found if isinstance(found, dict) else {}


def api_inventory(app: App):
    return app.inventory()


def api_plan(app: App):
    current = app.plan()
    if current is None:
        return {"plan": None, "summary": None, "moved": False}
    return {"plan": current, "summary": planner.summary(current), "moved": app.moved(current)}


POSTS = {"/api/peek": api_peek, "/api/pick": api_pick, "/api/sort": api_sort, "/api/reassign": api_reassign,
         "/api/move": api_move, "/api/undo": api_undo, "/api/categories": api_categories, "/api/open": api_open,
         "/api/quit": api_quit}
GETS = {"/api/state": api_state, "/api/labels": api_labels, "/api/inventory": api_inventory, "/api/plan": api_plan}


# --- HTTP -------------------------------------------------------------------------------------------------

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"  # one request per connection
    timeout = 15  # seconds a slow client may take for each read or write
    server_version = "PhotoSorter"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app

    def log_message(self, format, *args):
        pass  # the request line carries the token in picture addresses

    def end_headers(self):
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        super().end_headers()

    # --- responses ---

    def _send(self, status, data: bytes, content_type, extra=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for name, value in extra:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, ensure_ascii=True).encode("ascii"), "application/json; charset=utf-8")

    def _refuse(self, status, message, extra=()):
        self.close_connection = True
        data = json.dumps({"error": message}).encode("ascii")
        self._send(status, data, "application/json; charset=utf-8", extra)

    # --- the gate ---

    def finish(self):
        super().finish()
        if getattr(self, "_unread", False):
            # A refused request's body was not read. Closing with it unread would reset the
            # connection before the browser reads the answer, so let it arrive first, briefly.
            try:
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(0.5)
                taken = 0
                while taken < 2 * _MAX_BODY:
                    chunk = self.connection.recv(65536)
                    if not chunk:
                        break
                    taken += len(chunk)
            except OSError:
                pass

    def parse_request(self):
        self._unread = False
        if not super().parse_request():
            return False
        self._unread = self.command == "POST"
        hosts = self.headers.get_all("Host") or []
        if len(hosts) != 1 or hosts[0] not in self.app.hosts:
            self._refuse(403, "This page is only for this computer's own browser.")
            return False
        words = self.requestline.split()
        raw = words[1] if len(words) >= 2 else ""
        if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
            self._refuse(400, "That address is not understood.")
            return False
        self.route, _, self.query = raw.partition("?")
        return True

    def _token_ok(self, allow_query: bool) -> bool:
        given = list(self.headers.get_all("X-PS-Token") or [])
        if allow_query:
            try:
                given += urllib.parse.parse_qs(self.query, keep_blank_values=True, max_num_fields=20).get("t", [])
            except ValueError:
                return False
        expected = self.app.token.encode("ascii")
        return bool(given) and all(hmac.compare_digest(value.encode("utf-8", errors="replace"), expected)
                                   for value in given)

    def _guarded(self, work):
        try:
            work()
        except Problem as problem:
            self._refuse(problem.status, str(problem))
        except (safety.Refused, OSError) as error:
            self._refuse(400, _message(error))
        except Exception as error:
            print(f"A request failed: {type(error).__name__}", file=sys.stderr)
            self._refuse(500, "Something went wrong.")

    # --- methods ---

    def do_GET(self):
        self._guarded(self._get)

    def do_HEAD(self):
        self._guarded(self._get)

    def do_POST(self):
        self._guarded(self._post)

    def _not_allowed(self):
        self._refuse(405, "That is not allowed here.", [("Allow", "GET, HEAD, POST")])

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _not_allowed

    def _get(self):
        route = self.route
        if route in ("/", "/index.html"):
            page = (DASHBOARD / "index.html").read_text(encoding="utf-8")
            meta = f'<meta name="ps-token" content="{html.escape(self.app.token)}">'
            page = page.replace("<head>", "<head>\n" + meta, 1) if "<head>" in page else meta + page
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if route in STATIC:
            name, kind = STATIC[route]
            return self._send(200, (DASHBOARD / name).read_bytes(), kind)
        file_match = _FILE_ROUTE.fullmatch(route)
        if route.startswith("/api/"):
            if not self._token_ok(allow_query=file_match is not None):
                raise Problem(403, "This request is missing the page's key. Reload the page.")
            if file_match:
                return self._file(int(file_match[1]))
            if route in GETS:
                return self._json(200, GETS[route](self.app))
            raise Problem(404, "Not found.")
        if route.startswith("/media/"):
            if not self._token_ok(allow_query=True):
                raise Problem(403, "This request is missing the page's key. Reload the page.")
            found = _MEDIA_ROUTE.fullmatch(route)
            peek = _PEEK_ROUTE.fullmatch(route)
            if found:
                path = common.data_root() / "current" / found[1] / f"{int(found[2])}.jpg"
            elif peek:
                path = common.data_root() / "peek" / f"{int(peek[1])}.jpg"
            else:
                raise Problem(404, "Not found.")
            try:
                data = path.read_bytes()  # the app's own preview, in its data folder
            except OSError:
                raise Problem(404, "Not found.") from None
            return self._send(200, data, "image/jpeg")
        raise Problem(404, "Not found.")

    def _post(self):
        origins = self.headers.get_all("Origin") or []
        if len(origins) != 1 or origins[0] not in self.app.origins:
            raise Problem(403, "Changes can only come from this app's own page.")
        if not self._token_ok(allow_query=False):
            raise Problem(403, "This request is missing the page's key. Reload the page.")
        if self.headers.get_all("Transfer-Encoding"):
            raise Problem(400, "That request could not be read.")
        types = self.headers.get_all("Content-Type") or []
        media_type, _, parameters = (types[0] if len(types) == 1 else "").partition(";")
        if (media_type.strip().casefold() != "application/json"
                or parameters.strip().casefold().replace(" ", "") not in ("", "charset=utf-8")):
            raise Problem(415, "Changes must be sent as JSON.")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1 or not re.fullmatch(r"[0-9]+", lengths[0]):
            raise Problem(400, "That request could not be read.")
        if len(lengths[0]) > 9 or int(lengths[0]) > _MAX_BODY:
            raise Problem(413, "That request is too large.")
        length = int(lengths[0])
        data = self.rfile.read(length) if length else b""
        self._unread = False
        if len(data) != length:
            raise Problem(400, "That request could not be read.")

        def no_constants(name):
            raise ValueError(name)

        try:
            body = json.loads(data.decode("utf-8"), parse_constant=no_constants)
        except (ValueError, RecursionError):
            raise Problem(400, "That request could not be read.") from None
        if not isinstance(body, dict):
            raise Problem(400, "That request could not be read.")
        action = POSTS.get(self.route)
        if action is None:
            raise Problem(404, "Not found.")
        self._json(200, action(self.app, body))
        if action is api_quit:  # after the answer has been sent
            self.app.shutdown()

    # --- photos and videos ---

    def _file(self, number: int):
        record = self.app.record(number)
        path = record["path"]
        ext = os.path.splitext(path)[1].casefold()
        if ext not in _TYPES and ext not in _CONVERT:
            raise Problem(404, "That file cannot be shown.")
        self.app.checked_path(path)  # resolves the folder only
        try:
            safety.ensure_readable(path)  # a plain local file, not a link and not online only
        except safety.Skip as skip:
            if skip.reason == "online only":
                raise Problem(409, ONLINE_ONLY_MESSAGE) from None
            raise Problem(404, "That file is no longer there.") from None
        if ext in _CONVERT:
            try:
                im = media.open_image(path)  # checks again that it may be opened
            except safety.Skip:
                raise Problem(409, ONLINE_ONLY_MESSAGE) from None
            except PermissionError:
                raise Problem(409, "That file is open in another program.") from None
            except Exception:
                raise Problem(415, "That picture could not be shown.") from None
            im.thumbnail((_FULL_SIDE, _FULL_SIDE))
            return self._send(200, _jpeg(im, 88), "image/jpeg")
        try:
            f = open(path, "rb")
        except PermissionError:
            raise Problem(409, "That file is open in another program.") from None
        except OSError:
            raise Problem(404, "That file is no longer there.") from None
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, status = 0, size - 1, 200
            ranges = self.headers.get_all("Range") or []
            found = _RANGE.fullmatch(ranges[0].strip()) if len(ranges) == 1 else None
            if found and (found[1] or found[2]):
                if found[1]:
                    first = int(found[1])
                    last = int(found[2]) if found[2] else None
                    if last is None or last >= first:  # a backwards range is ignored
                        if first >= size:
                            return self._unsatisfiable(size)
                        start, end, status = first, size - 1 if last is None else min(last, size - 1), 206
                else:
                    tail = int(found[2])
                    if tail == 0 or size == 0:
                        return self._unsatisfiable(size)
                    start, end, status = max(0, size - tail), size - 1, 206
            self.send_response(status)
            self.send_header("Content-Type", _TYPES[ext])
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(max(0, end - start + 1)))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return None
            f.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = f.read(min(_CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except OSError:  # the browser went away, or stopped reading
                self.close_connection = True
        return None

    def _unsatisfiable(self, size):
        self._refuse(416, "That part of the file does not exist.", [("Content-Range", f"bytes */{size}")])


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = False
    allow_reuse_port = False
    daemon_threads = True
    block_on_close = False
    app: App

    def server_bind(self):
        # No other program may listen on this port, not even one that asks to share it.
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)  # HTTPServer's own would look the name up
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request, client_address):
        error = sys.exc_info()[1]
        if not isinstance(error, OSError):  # a closed or slow connection is normal
            print(f"A connection failed: {type(error).__name__}", file=sys.stderr)

    def server_close(self):
        app = getattr(self, "app", None)
        if app is not None:
            app.stop()
        super().server_close()


def make_server(port: int, token: str | None = None) -> http.server.ThreadingHTTPServer:
    """A server on 127.0.0.1:port (0 picks a free one), not yet serving. Settles interrupted moves."""
    httpd = Server(("127.0.0.1", port), Handler)
    try:
        httpd.app = App(httpd.server_address[1], token or secrets.token_urlsafe(32))

        def shutdown(app=httpd.app):
            def work():
                httpd.shutdown()
                app.quit_done.set()
            threading.Thread(target=work, daemon=True).start()

        httpd.app.shutdown = shutdown
        try:
            reports = mover.recover()
            if reports:
                httpd.app.report = {"kind": "recover", "reports": reports}
        except mover.Busy as busy:
            httpd.app.report = {"kind": "recover", "error": str(busy)}
        except Exception as error:
            httpd.app.report = {"kind": "recover", "error": _message(error)}
        else:
            try:
                httpd.app.follow_journal()  # a move that was cut off never updated the inventory
            except Exception as error:  # old paths only mean some pictures cannot be shown
                print(f"The preview's file list was not updated: {type(error).__name__}", file=sys.stderr)
    except BaseException:
        httpd.socket.close()
        raise
    return httpd


def _message_box(text: str):
    ctypes.windll.user32.MessageBoxW(None, text, "Photo sorter", 0x10 | 0x10000)  # error, in front


def say(text: str):
    """Tell the person something went wrong: in the window if there is one, else in a message box."""
    if sys.stderr is None:  # started without a window (pythonw)
        _message_box(text)
    else:
        print(text, file=sys.stderr)


def already_running(port: int) -> bool:
    """Whether the photo sorter itself answers on this port. Asks this computer only."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request("GET", "/")
        return (conn.getresponse().getheader("Server") or "").startswith(Handler.server_version)
    except (OSError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="server.py")
    parser.add_argument("--no-browser", action="store_true", help="do not open the page")
    options = parser.parse_args(arguments)
    try:
        port = int(os.environ.get("PORT", DEFAULT_PORT))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        say("PORT must be a number from 1 to 65535.")
        return 2
    try:
        data = common.data_root()
    except ValueError as error:
        say(str(error))
        return 2
    try:
        httpd = make_server(port)
    except OSError:
        if already_running(port):  # started again: just show the page that is there
            if not options.no_browser:
                webbrowser.open(f"http://127.0.0.1:{port}/")
            return 0
        say(f"Port {port} is in use by another program, so the photo sorter cannot start.")
        return 1
    url = f"http://127.0.0.1:{port}/"
    print(f"Photo sorter running at {url}  (press Ctrl+C to stop)", flush=True)
    if common.is_test_data():
        print(f"Test data folder: {data}", flush=True)
    if not options.no_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:  # there are none without a window
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    try:
        code = main(sys.argv[1:])
    except Exception as error:
        say(f"The photo sorter stopped unexpectedly ({type(error).__name__}).")
        code = 1
    sys.exit(code)
