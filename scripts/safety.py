"""Which folders may be chosen, which files a walk may yield and which may be opened.

Paths are compared as keys: the real path (junctions and short names resolved), casefolded.
Network and device paths (anything starting with two separators) are refused before they are
resolved, so no check ever reaches another machine.
"""
import ntpath
import os
import re
import stat as stat_mod
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass

import common


class Refused(Exception):
    """A folder or name the app will not use. The message is shown to the user."""


class Skip(Exception):
    """A file that must not be opened; .reason says why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# RECALL_ON_DATA_ACCESS | RECALL_ON_OPEN | OFFLINE: reading such a file would download it.
ONLINE_ONLY = 0x400000 | 0x40000 | 0x1000
_HIDDEN_OR_SYSTEM = stat_mod.FILE_ATTRIBUTE_HIDDEN | stat_mod.FILE_ATTRIBUTE_SYSTEM
_LINK_TAGS = (stat_mod.IO_REPARSE_TAG_SYMLINK, stat_mod.IO_REPARSE_TAG_MOUNT_POINT)

_PROGRAM_NAMES = {"node_modules", "__pycache__", "venv", "$recycle.bin", "system volume information", "appdata"}
_PROJECT_MARKERS = {".git", "package.json", "pyproject.toml", "cargo.toml", "go.mod", "pom.xml", "build.gradle"}
_PROJECT_SUFFIXES = (".sln", ".dll")
_SORTED_SUFFIX = " (sorted)"
_MEDIA = {ext.casefold() for ext in common.IMG | common.VID}

_DEVICE_NAMES = ({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"}
                 | {f"{port}{n}" for port in ("COM", "LPT") for n in "0123456789\u00b9\u00b2\u00b3"})
_REVIEW = "_review"
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


@dataclass
class Found:
    """A media file the walk may hand on."""
    path: str
    stat: os.stat_result


@dataclass
class Skipped:
    path: str
    reason: str


def _clean(path) -> str:
    """The path with surrounding spaces and quotes removed and ~ expanded."""
    text = os.fspath(path).strip().strip("\"'").strip()
    if not text:
        raise Refused("No folder was given.")
    return os.path.expanduser(text)


def norm(path: str) -> str:
    """Strip spaces and quotes, expand ~, make absolute, drop a trailing separator."""
    try:
        full = os.path.abspath(_clean(path))
    except ValueError:
        raise Refused(f"That is not a usable path: {os.fspath(path)!r}") from None
    drive, root, tail = ntpath.splitroot(full)
    return drive + root + tail.rstrip("\\/")


def key(path: str) -> str:
    """The real path, casefolded, for comparisons."""
    return os.path.realpath(os.path.abspath(os.fspath(path))).casefold()


def _within(child_key: str, parent_key: str) -> bool:
    if child_key == parent_key:
        return True
    prefix = parent_key if parent_key.endswith("\\") else parent_key + "\\"
    return child_key.startswith(prefix)


def _strictly_within(child_key: str, parent_key: str) -> bool:
    return child_key != parent_key and _within(child_key, parent_key)


def is_within(child, parent) -> bool:
    """True when child is parent or lies inside it."""
    return _within(key(child), key(parent))


def _is_network(path: str) -> bool:
    """UNC, \\\\?\\ and \\\\.\\ paths all start with two separators."""
    return path.replace("/", "\\").startswith("\\\\")


def _is_drive_root(path: str) -> bool:
    return not ntpath.splitroot(path)[2].strip("\\/")


def _registry_roots() -> list[str]:
    """Sync folders that OneDrive and other cloud providers have registered. Read-only."""
    try:
        import winreg
    except ImportError:
        return []
    found = []

    def subkeys(hive, path):
        try:
            handle = winreg.OpenKey(hive, path)
        except OSError:
            return []
        names = []
        with handle:
            index = 0
            while True:
                try:
                    names.append(f"{path}\\{winreg.EnumKey(handle, index)}")
                except OSError:
                    return names
                index += 1

    def values(hive, path, name=None):
        try:
            handle = winreg.OpenKey(hive, path)
        except OSError:
            return []
        out = []
        with handle:
            if name is not None:
                try:
                    out.append(winreg.QueryValueEx(handle, name)[0])
                except OSError:
                    pass
                return out
            index = 0
            while True:
                try:
                    out.append(winreg.EnumValue(handle, index)[1])
                except OSError:
                    return out
                index += 1

    user, machine = winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE
    for sub in subkeys(user, r"Software\Microsoft\OneDrive\Accounts"):
        found += values(user, sub, "UserFolder")
    for sub in subkeys(user, r"Software\SyncEngines\Providers\OneDrive"):
        found += values(user, sub, "MountPoint")
    for sub in subkeys(machine, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"):
        found += values(machine, sub + r"\UserSyncRoots")
    return [os.path.expandvars(v) for v in found if isinstance(v, str)]


def sync_roots() -> list[str]:
    """Every OneDrive, SharePoint or other cloud sync folder known on this machine."""
    names = ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")
    candidates = [os.environ.get(name) for name in names] + _registry_roots()
    roots, seen = [], set()
    for value in candidates:
        if not isinstance(value, str):
            continue
        try:
            path = norm(value)
        except Refused:
            continue
        if path.casefold() not in seen:
            seen.add(path.casefold())
            roots.append(path)
    return roots


def _root_keys(roots) -> list[tuple[str, str]]:
    """(key, normalised path) for each usable root. Network roots cannot hold a local folder."""
    out = []
    for root in roots:
        try:
            path = norm(root)
        except Refused:
            continue
        if not _is_network(path):
            out.append((key(path), path))
    return out


def _deepest(path_key: str, root_keys) -> tuple[str, str] | None:
    best = None
    for root in root_keys:
        if _within(path_key, root[0]) and (best is None or len(root[0]) > len(best[0])):
            best = root
    return best


def sync_root_of(path, roots) -> str | None:
    """The deepest sync root that holds path, or None."""
    found = _deepest(key(path), _root_keys(sync_roots() if roots is None else roots))
    return found[1] if found else None


def _forms(places) -> set[str]:
    """Each place as resolved and as written, casefolded."""
    out = set()
    for place in places:
        if place and not _is_network(place):
            out.add(key(place))
            out.add(os.path.abspath(place).casefold())
    return out


def _protected_keys(test_temp: bool = False) -> set[str]:
    """Windows, both Program Files, %APPDATA% and %LOCALAPPDATA%, as resolved and as written.

    With test_temp, %LOCALAPPDATA% is left out (the temp folder lives there); the rest stay.
    """
    env = os.environ
    names = ["SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "APPDATA"]
    places = [env.get(name) for name in names] + ["C:\\Windows", "C:\\Program Files", "C:\\Program Files (x86)"]
    out = _forms(places)
    if not test_temp:
        out |= _forms([env.get("LOCALAPPDATA")])
    return out


def _absolute(path, what: str) -> str:
    """norm(path), refusing relative, network and device paths before anything is resolved."""
    if not ntpath.isabs(_clean(path)):
        raise Refused(f"Choose {what} by its full path, starting with a drive letter.")
    full = norm(path)
    if _is_network(full):
        raise Refused(f"Choose {what} on one of this computer's drives, not a network or device path.")
    return full


def _check_place(path: str, root_keys, what: str) -> str:
    """Refusals shared by the chosen folder and the sorted folder. Returns the key."""
    real = key(path)
    if _is_network(real):
        raise Refused(f"{path} leads to a network location. Choose {what} on this computer's own drives.")
    forms = (real, path.casefold())
    if any(_is_drive_root(form) for form in forms):
        raise Refused(f"A whole drive cannot be used as {what}. Choose a folder on it.")
    temp = key(tempfile.gettempdir())
    test_temp = common.is_test_data() and all(_strictly_within(form, temp) for form in forms)
    for protected in _protected_keys(test_temp):
        if any(_within(form, protected) for form in forms):
            raise Refused(f"{path} is a Windows, program or app-data folder and cannot be used as {what}.")
    try:
        data = key(common.data_root())
    except ValueError as error:
        raise Refused(str(error)) from None
    if any(_within(form, data) for form in forms):
        raise Refused(f"{path} is inside the app's own data folder and cannot be used as {what}.")
    for root_key, _ in root_keys:
        if root_key in forms:
            raise Refused(f"{path} is the top of a OneDrive or other sync folder. Choose a folder inside it.")
    return real


def _check_folder_itself(path: str, what: str, must_exist: bool) -> None:
    if os.path.islink(path) or os.path.isjunction(path):
        raise Refused(f"{path} is a link to another place. Choose the real folder as {what}.")
    if not os.path.lexists(path):
        if must_exist:
            raise Refused(f"{path} does not exist.")
        return
    if not os.path.isdir(path):
        raise Refused(f"{path} is not a folder.")
    if os.path.lexists(os.path.join(path, ".git")):
        raise Refused(f"{path} holds a code project (.git) and cannot be used as {what}.")


def check_source(path, roots=None) -> str:
    """The normalised folder to sort, or Refused."""
    what = "the folder to sort"
    full = _absolute(path, what)
    root_keys = _root_keys(sync_roots() if roots is None else roots)
    _check_place(full, root_keys, what)
    _check_folder_itself(full, what, must_exist=True)
    return full


def check_pair(source, library, roots=None) -> tuple[str, str]:
    """The normalised folder to sort and sorted folder, or Refused. The sorted folder may not exist yet."""
    roots = sync_roots() if roots is None else roots
    src = check_source(source, roots)
    what = "the sorted folder"
    lib = _absolute(library, what)
    root_keys = _root_keys(roots)
    lib_key = _check_place(lib, root_keys, what)
    _check_folder_itself(lib, what, must_exist=False)
    src_key = key(src)
    if (ntpath.splitdrive(src_key)[0] != ntpath.splitdrive(lib_key)[0]
            or ntpath.splitdrive(src)[0].casefold() != ntpath.splitdrive(lib)[0].casefold()):
        raise Refused("The sorted folder must be on the same drive as the folder to sort.")
    src_root, lib_root = _deepest(src_key, root_keys), _deepest(lib_key, root_keys)
    if src_root != lib_root:
        if src_root is None or lib_root is None:
            raise Refused("Photos cannot be moved into or out of OneDrive or another sync folder. "
                          "Keep both folders inside the same sync folder or both outside.")
        raise Refused("The two folders are in different sync folders. Keep both inside the same one.")
    for root_key, _ in root_keys:
        if _strictly_within(root_key, lib_key) or _strictly_within(root_key, lib.casefold()):
            raise Refused("The sorted folder holds a OneDrive or other sync folder. "
                          "Choose a sorted folder with no sync folder inside it.")
    for a, b in ((src_key, lib_key), (src.casefold(), lib.casefold())):
        if _within(a, b) or _within(b, a):
            raise Refused("The sorted folder cannot be the folder to sort, inside it, or around it.")
    return src, lib


def is_online_only(st) -> bool:
    """True for a cloud file whose contents are not on this computer."""
    return bool(getattr(st, "st_file_attributes", 0) & ONLINE_ONLY)


def ensure_readable(path) -> os.stat_result:
    """Stat path without opening it; Skip unless it is a local regular file."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        raise Skip("missing") from None
    if stat_mod.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) in _LINK_TAGS:
        raise Skip("link")
    if is_online_only(st):
        raise Skip("online only")
    if not stat_mod.S_ISREG(st.st_mode):
        raise Skip("missing")
    return st


def _is_media(name: str) -> bool:
    return os.path.splitext(name)[1].casefold() in _MEDIA


def _is_project(entries) -> bool:
    return any(e.name.casefold() in _PROJECT_MARKERS or e.name.casefold().endswith(_PROJECT_SUFFIXES)
               for e in entries)


def walk(source, exclude: list[str] = (), roots=None) -> Iterator[Found | Skipped]:
    """Media files under source, and what was skipped, sorted by path. Links are never followed."""
    src = norm(source)
    if _is_network(src):  # before anything resolves it, which would reach the network
        yield Skipped(src, "no access")
        return
    root_keys = _root_keys(sync_roots() if roots is None else roots)
    src_key = key(src)
    src_root = _deepest(src_key, root_keys)
    excluded = [key(norm(e)) for e in exclude] + [key(common.data_root())]
    # Protected folders the source itself lies in (the temp folder in tests) are not crossed into.
    protected = [p for p in _protected_keys() if not _within(src_key, p)]
    items = []
    if _is_network(src_key):
        items.append(Skipped(src, "no access"))
    elif os.path.islink(src) or os.path.isjunction(src):
        items.append(Skipped(src, "link"))
    elif any(_within(src_key, e) for e in excluded):
        items.append(Skipped(src, "excluded"))
    elif _online_only_folder(src):
        items.append(Skipped(src, "online only"))
    else:
        items = _collect(src, src_key, src_root, root_keys, excluded, protected)
    items.sort(key=lambda item: item.path)
    seen = set()
    for item in items:
        if isinstance(item, Found) and item.stat.st_ino:
            ident = (item.stat.st_dev, item.stat.st_ino)
            if ident in seen:
                continue
            seen.add(ident)
        yield item


def _online_only_folder(path) -> bool:
    try:
        return is_online_only(os.lstat(path))
    except OSError:
        return False  # listing it next reports "no access"


def _collect(src, src_key, src_root, root_keys, excluded, protected) -> list:
    items = []
    stack = [(src, src_key)]
    while stack:
        folder, folder_key = stack.pop()
        # The folder may have been swapped for a link since its parent was listed.
        if folder != src:
            try:
                moved = os.path.islink(folder) or os.path.isjunction(folder) or key(folder) != folder_key
            except (OSError, ValueError):  # one unreadable folder must not end the whole walk
                items.append(Skipped(folder, "no access"))
                continue
            if moved:
                items.append(Skipped(folder, "link"))
                continue
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            items.append(Skipped(folder, "no access"))
            continue
        if folder != src and _is_project(entries):
            items.append(Skipped(folder, "code project"))
            continue
        for entry in entries:
            path = os.path.join(folder, entry.name)
            if entry.name.endswith((".", " ")):
                # Win32 trims these, so the path would open a different entry (or a link) instead.
                items.append(Skipped(path, "no access"))
                continue
            child_key = folder_key.rstrip("\\") + "\\" + entry.name.casefold()
            try:
                # Both come from the folder listing itself: no file is opened to learn them.
                is_link = entry.is_symlink() or entry.is_junction()
                listed = entry.stat(follow_symlinks=False)
            except OSError:
                if _is_media(entry.name):
                    items.append(Skipped(path, "no access"))
                continue
            is_dir = bool(listed.st_file_attributes & stat_mod.FILE_ATTRIBUTE_DIRECTORY)
            if not is_dir and not _is_media(entry.name):
                continue
            reason = _skip_reason(entry.name, child_key, listed, is_dir, is_link,
                                  src_root, root_keys, excluded, protected)
            if reason:
                items.append(Skipped(path, reason))
            elif is_dir:
                stack.append((path, child_key))
            else:
                try:
                    items.append(Found(path, ensure_readable(path)))
                except Skip as skip:
                    items.append(Skipped(path, skip.reason))
                except OSError:
                    items.append(Skipped(path, "no access"))
    return items


def _skip_reason(name, child_key, listed, is_dir, is_link, src_root, root_keys, excluded, protected):
    folded = name.casefold()
    if is_link:
        return "link"
    if listed.st_file_attributes & _HIDDEN_OR_SYSTEM or name.startswith("."):
        return "hidden"
    if any(_within(child_key, e) for e in excluded):
        return "excluded"
    if is_online_only(listed):  # a folder like this would be fetched from the cloud to list it
        return "online only"
    if not is_dir:
        return None
    if folded in _PROGRAM_NAMES or any(_within(child_key, p) for p in protected):
        return "program folder"
    if _deepest(child_key, root_keys) != src_root:
        return "other sync folder"
    if folded.endswith(_SORTED_SUFFIX):
        return "already sorted"
    return None


def clean_name(label: str) -> str:
    """A label made safe as one Windows folder name: & becomes "and", forbidden characters "-"."""
    text = re.sub(r"\s*&\s*", " and ", str(label))
    text = _BAD_CHARS.sub("-", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(" .")


def _reserved(folder: str) -> bool:
    """Device names, the review folder, and names a walk of the sorted folder would skip."""
    folded = folder.casefold()
    return (folder.split(".")[0].strip().upper() in _DEVICE_NAMES or folded == _REVIEW
            or folded in _PROGRAM_NAMES or folded.endswith(_SORTED_SUFFIX))


def check_categories(cats: list[dict]) -> list[dict]:
    """cats unchanged, or Refused when a folder name or key is unusable or repeated."""
    if not isinstance(cats, list) or not cats:
        raise Refused("The folder list is empty.")
    keys, folders, kinds = set(), set(), set()
    for cat in cats:
        if not isinstance(cat, dict):
            raise Refused("Each folder must have a key, a kind and a name.")
        cat_key, kind, label = cat.get("key"), cat.get("kind"), cat.get("label")
        if not isinstance(cat_key, str) or not cat_key.strip():
            raise Refused("Each folder needs a key.")
        if kind not in ("photo", "video"):
            raise Refused(f"Folder {cat_key!r} must be for photos or videos.")
        if not isinstance(label, str):
            raise Refused(f"Folder {cat_key!r} needs a name.")
        folder = clean_name(label)
        if not folder:
            raise Refused(f"The folder name {label!r} is empty once unusable characters are removed.")
        if _reserved(folder):
            raise Refused(f"{folder!r} is a reserved name and cannot be used for a folder.")
        if cat_key.casefold() in keys:
            raise Refused(f"Two folders share the key {cat_key!r}.")
        if folder.casefold() in folders:
            raise Refused(f"Two folders would both be named {folder!r}.")
        keys.add(cat_key.casefold())
        folders.add(folder.casefold())
        kinds.add(kind)
    for kind in ("photo", "video"):
        if kind not in kinds:
            raise Refused(f"There must be at least one {kind} folder.")
    return cats


def inside(target: str, root: str) -> str:
    """target (absolute, or relative to root) made absolute; Refused unless strictly inside root."""
    base = norm(root)
    raw = os.fspath(target)
    if _is_network(base) or _is_network(raw):
        raise Refused(f"{raw} is not inside {base}.")
    try:
        full = os.path.abspath(os.path.join(base, raw))
    except ValueError:
        raise Refused(f"That is not a usable path: {raw!r}") from None
    if re.search(r'[<>:"|?*\x00-\x1f]', ntpath.splitdrive(full)[1]):  # ":" would name a hidden stream
        raise Refused(f"{raw} is not a usable file name.")
    if (_is_network(full) or not _strictly_within(full.casefold(), base.casefold())
            or not _strictly_within(key(full), key(base))):
        raise Refused(f"{raw} is not inside {base}.")
    return full