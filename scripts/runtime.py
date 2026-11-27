"""The only way onnxruntime is imported, so that it runs with its reporting switched off.

Only the copy in the project's .venv is accepted, and only as it was checked: its three native
files have known SHA-256 values and name no Windows networking library, its capi folder holds no
other library, and its code is what pip recorded when installing it. Anything else is refused
before the package is imported.

    python scripts/runtime.py --check    prints any problem and exits 1
"""
import base64
import csv
import hashlib
import importlib
import importlib.util
import io
import json
import os
import secrets
import sys
from pathlib import Path

import common

PACKAGE = common.ROOT / ".venv" / "Lib" / "site-packages" / "onnxruntime"

# onnxruntime 1.31.1, the files in its capi folder.
HASHES = {"onnxruntime.dll": "4954a566ecba81adf98668413102bf5ee9fe9f61b098f2412a90b407d1ba53e2",
          "onnxruntime_pybind11_state.pyd": "c1cb4e9102f31416d910f8f1664ff4b53cda29251ebcaf14a94e8d5b27d36e7b",
          "onnxruntime_providers_shared.dll": "905b1d65bc568cd786330213defcff3ed0736a81dbf4d5ae2e1bd9e2888a0258"}
NETWORK_NAMES = ("winhttp", "wininet", "ws2_32")  # searched case-insensitively, ASCII and UTF-16
_BINARY = "onnxruntime_pybind11_state"  # the compiled module, one of the files above

# pip's list of the files it installed, with their checksums. Pinned is record_digest() of it: the
# rows for the package's own files, which are the same wherever and whenever the same wheel is
# installed. The rest of the list is not, such as the script launcher's row: that file holds the
# .venv's path and the time of installation.
_RECORD = "onnxruntime-1.31.1.dist-info/RECORD"
RECORD_ROWS_SHA256 = "c711a6c2fdd9d1ebe6c10ebf51d771aded2e22710c193e83664b73ddeebe1a1f"
_CODE = (".py", ".pyw", ".pyc", ".pyd", ".dll")  # what Python or Windows would load as code

_loaded = None  # the module load_ort has checked and imported


def _same_file(found, expected: Path) -> bool:
    return found is not None and os.path.normcase(os.path.realpath(found)) == os.path.normcase(
        os.path.realpath(expected))


def capi_dir() -> Path:
    """The capi folder of the .venv's onnxruntime, found without importing it.

    RuntimeError when there is none, or when an import would take some other package.
    """
    try:
        spec = importlib.util.find_spec("onnxruntime")  # the top-level name only runs no package code
    except (ImportError, ValueError) as error:
        raise RuntimeError(f"onnxruntime cannot be looked up: {error}") from None
    if spec is None or spec.origin is None:
        raise RuntimeError("onnxruntime is not installed")
    if not _same_file(spec.origin, PACKAGE / "__init__.py"):
        raise RuntimeError(f"onnxruntime would be imported from {spec.origin}, not from {PACKAGE}")
    return PACKAGE / "capi"


def _files(folder: Path, problems: list[str]):
    """Every file under folder, going through links as an import would."""
    def unlisted(error):
        problems.append(f"{error.filename}: cannot be listed ({error.strerror})")

    for found, _, names in os.walk(folder, onerror=unlisted, followlinks=True):
        for name in names:
            yield Path(found, name)


def check_runtime(capi: Path) -> list[str]:
    """What is wrong with the runtime that has this capi folder; an empty list means nothing."""
    capi = Path(capi)
    problems = []
    for name, expected in HASHES.items():
        try:
            data = (capi / name).read_bytes()
        except OSError as error:
            problems.append(f"{name}: cannot be read ({error.strerror})")
            continue
        found = hashlib.sha256(data).hexdigest()
        if found != expected:
            problems.append(f"{name}: SHA-256 is {found}, expected {expected}")
        lowered = data.lower()  # changes ASCII letters only, which also covers UTF-16 names
        for network in NETWORK_NAMES:
            if network.encode("ascii") in lowered or network.encode("utf-16-le") in lowered:
                problems.append(f"{name}: contains the network library name {network}")
    # Windows looks beside a module first for the libraries it needs, ahead of the system's own.
    checked = {name.casefold() for name in HASHES}
    for path in _files(capi, problems):
        inside = path.relative_to(capi).as_posix()
        if path.suffix.casefold() in (".dll", ".pyd") and inside.casefold() not in checked:
            problems.append(f"{inside}: a library in capi that is not one of the checked files")
    return problems + _check_installed_files(capi.parent)


def _package_rows(record: bytes) -> list[list[str]]:
    """From a RECORD file, the [path, checksum, size] rows whose path starts "onnxruntime/" and
    whose checksum is not empty, sorted. ValueError or csv.Error when it is not a list of such
    three-part rows.

    Rows without a checksum are pip's own bytecode in __pycache__, which load_ort never reads.
    """
    rows = []
    for row in csv.reader(io.StringIO(record.decode("utf-8"), newline="")):
        if row:
            path, checksum, size = row
            if path.startswith("onnxruntime/") and checksum:
                rows.append([path, checksum, size])
    return sorted(rows)


def _digest(rows: list[list[str]]) -> str:
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("ascii")).hexdigest()


def record_digest(record: bytes) -> str:
    """The value RECORD_ROWS_SHA256 pins, for the contents of a RECORD file.

    It is the SHA-256 of the package's rows (see _package_rows), sorted by path, then checksum,
    then size, all compared as text, and written as JSON with no spaces and anything outside
    ASCII escaped: [["onnxruntime/__init__.py","sha256=...","123"],...]
    """
    return _digest(_package_rows(record))


def _check_installed_files(package: Path) -> list[str]:
    """What differs between the package's code and pip's record of it, whose rows are pinned."""
    site = package.parent
    try:
        rows = _package_rows((site / _RECORD).read_bytes())
    except OSError as error:
        return [f"RECORD: cannot be read ({error.strerror})"]
    except (ValueError, csv.Error) as error:
        return [f"RECORD: cannot be understood ({error})"]
    found = _digest(rows)
    if found != RECORD_ROWS_SHA256:
        return [f"RECORD: SHA-256 of its onnxruntime/ rows is {found}, expected {RECORD_ROWS_SHA256}"]
    # Only the pinned rows vouch for a file.
    listed = {name.casefold(): (name, digest) for name, digest, _ in rows}
    problems = []
    pinned = {f"onnxruntime/capi/{name}".casefold() for name in HASHES}  # held to HASHES instead
    for key, (name, digest) in listed.items():
        if key in pinned:
            continue
        try:
            data = (site / name).read_bytes()
        except OSError as error:
            problems.append(f"{name}: cannot be read ({error.strerror})")
            continue
        encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode("ascii")
        if digest != f"sha256={encoded}":
            problems.append(f"{name}: changed since it was installed")
    for path in _files(package, problems):
        suffix = path.suffix.casefold()
        if suffix not in _CODE or (suffix == ".pyc" and path.parent.name == "__pycache__"):
            continue
        name = path.relative_to(site).as_posix()
        if name.casefold() not in listed:
            problems.append(f"{name}: not in the list of installed files")
    return problems


def load_ort():
    """The checked onnxruntime module, telemetry off.

    RuntimeError, without importing it, when something is wrong with it or it was imported
    already by other means. From the first call on, this process ignores every __pycache__
    folder and writes no bytecode.
    """
    global _loaded
    if _loaded is not None and sys.modules.get("onnxruntime") is _loaded:
        return _loaded
    if any(name == "onnxruntime" or name.startswith("onnxruntime.") for name in sys.modules):
        raise RuntimeError("onnxruntime is already imported, so it cannot be checked first")
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # has to be set before the import
    capi = capi_dir()
    problems = check_runtime(capi)
    if problems:
        raise RuntimeError("onnxruntime differs from the checked copy and was not loaded:\n"
                           + "\n".join(problems))
    # Cached bytecode cannot be checked (pip records none for it), so none is read: Python is sent
    # to look for it in a new folder that never gets made. This stays for later imports too.
    sys.dont_write_bytecode = True
    sys.pycache_prefix = str(common.data_root() / f"no-bytecode-{secrets.token_hex(16)}")
    onnxruntime = importlib.import_module("onnxruntime")
    onnxruntime.disable_telemetry_events()
    binary = getattr(sys.modules.get(f"onnxruntime.capi.{_BINARY}"), "__file__", None)
    if not _same_file(binary, capi / f"{_BINARY}.pyd"):
        raise RuntimeError(f"onnxruntime loaded {binary} instead of the checked {_BINARY}.pyd")
    _loaded = onnxruntime
    return onnxruntime


def main(arguments: list[str]) -> int:
    if arguments != ["--check"]:
        print("usage: python scripts/runtime.py --check", file=sys.stderr)
        return 2
    try:
        problems = check_runtime(capi_dir())
    except RuntimeError as error:
        problems = [str(error)]
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
