"""Shared paths and helpers. All app data lives in the data folder, outside the project."""
import contextlib
import json
import os
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

IMG = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
VID = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".webm"}


def _default_data_root() -> str:
    return os.path.join(os.environ["LOCALAPPDATA"], "PhotoSorter")


def _require_local_drive(path, own: str) -> None:
    """Refuse \\\\?\\, \\\\.\\ and network paths, which all start with two separators."""
    if os.fspath(path).replace("/", "\\").startswith("\\\\"):
        raise ValueError(f"PHOTOSORTER_DATA must be a folder on a local drive, not {own!r}")


def _own_data_root() -> Path | None:
    """PHOTOSORTER_DATA as an absolute path, or None when it is not set.

    Raises ValueError for a value that is blank or relative, not on a local drive, a drive
    root, or a folder that is, contains or lies inside the project folder.
    """
    own = os.environ.get("PHOTOSORTER_DATA")
    if own is None:
        return None
    _require_local_drive(own, own)  # first, because resolving a network path would open it
    if not os.path.isabs(own):  # a blank value is not absolute either
        raise ValueError(f"PHOTOSORTER_DATA must be a full path, not {own!r}")
    root = Path(os.path.abspath(own))
    for folder in (root, Path(os.path.realpath(root))):
        _require_local_drive(folder, own)  # a mapped drive or junction may lead elsewhere
        if folder.parent == folder or ROOT.is_relative_to(folder) or folder.is_relative_to(ROOT):
            raise ValueError(f"PHOTOSORTER_DATA cannot be a drive root or overlap the project: {own!r}")
    return root


def data_root() -> Path:
    """PHOTOSORTER_DATA if set, else %LOCALAPPDATA%\\PhotoSorter. Created if missing.

    Raises ValueError, creating nothing, if PHOTOSORTER_DATA names an unusable folder.
    """
    root = _own_data_root() or Path(os.path.abspath(_default_data_root()))
    root.mkdir(parents=True, exist_ok=True)
    return root


def is_test_data() -> bool:
    """True when PHOTOSORTER_DATA is usable and is neither the default data folder nor inside it."""
    try:
        own = _own_data_root()
    except ValueError:
        return False
    if own is None:
        return False
    # Only the parent of the default folder is resolved, so the real one is not opened here.
    defaults = (os.path.abspath(_default_data_root()),
                os.path.join(os.path.realpath(os.environ["LOCALAPPDATA"]), "PhotoSorter"))
    return not any(Path(resolve(own)).is_relative_to(default)
                   for resolve in (os.fspath, os.path.realpath) for default in defaults)


def _retry(action):
    """Run action, trying again for about 2 seconds while Windows says the file is in use."""
    for _ in range(40):
        try:
            return action()
        except PermissionError:
            time.sleep(0.05)
    return action()


def load(path, default=None):
    def read():
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    try:
        return _retry(read)
    except FileNotFoundError:
        return default


def save(path, obj) -> None:
    """Write JSON so that a failed or interrupted save leaves the old file as it was."""
    text = json.dumps(obj, ensure_ascii=False, indent=1)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = f"{os.fspath(path)}.tmp"
    # Only unpaired surrogates (possible in Windows file names) cannot be encoded;
    # backslashreplace writes them as JSON escapes, which load() reads back unchanged.
    with open(tmp, "w", encoding="utf-8", errors="backslashreplace") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    try:
        _retry(lambda: os.replace(tmp, path))  # fails while a reader has the old file open
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise


def categories() -> list[dict]:
    """The user's edited folder list if there is one, else the list shipped with the app."""
    own = data_root() / "categories.json"
    return load(own if own.exists() else ROOT / "categories.json")


def wipe(path) -> None:
    """Delete the folder data/current or data/peek, or a folder inside one of them.

    Anything else raises ValueError. Paths are compared with junctions resolved, ignoring
    case. `current` and `peek` are taken by name under the resolved data folder, so either
    one being a junction to somewhere else is refused. Nothing that is, lies inside or
    holds the journal is deleted.
    """
    root = Path(os.path.realpath(data_root()))
    journal = Path(os.path.realpath(root / "journal"))
    target = Path(os.path.realpath(path))
    scratch = any(target.is_relative_to(root / name) for name in ("current", "peek"))
    if not scratch or target.is_relative_to(journal) or journal.is_relative_to(target):
        raise ValueError(f"Refusing to delete {path}")
    if target.exists():
        shutil.rmtree(target)
