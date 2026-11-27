"""Download the labelling model, once, from one pinned revision, and check every file.

Apart from pip this is the only part of the app that uses the internet, and it sends nothing.

    python scripts/get_model.py
"""
import hashlib
import http.client
import os
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import common

REPO = "Xenova/clip-vit-base-patch32"
REVISION = "6b7c523703ae26e39be4b03774966f8571c7f523"
# path in the repository -> how it is checked, and the value it must have
FILES = {"onnx/vision_model_quantized.onnx": ("sha256", "583fd1110a514667812fee7d684952aaf82a99b959760c8d7dca7e0ab9839299"),
         "onnx/text_model_quantized.onnx": ("sha256", "73baab855d406190da9faa498cfedf65f15cf309f4cc7385b7b032e6d08e5c3a"),
         "tokenizer.json": ("git-sha1", "bc1f77d20440541dd073ebae6f6c401087c7d34e"),
         "preprocessor_config.json": ("git-sha1", "e0675735fd0052745f2f7b7291e4aa7859389998")}


def model_dir() -> Path:
    return common.ROOT / "models" / "clip-vit-base-patch32"


def matches(path, kind: str, digest: str) -> bool:
    """True when the file is there and has this checksum.

    kind is "sha256", or "git-sha1": the id git gives the file's contents.
    """
    if kind not in ("sha256", "git-sha1"):
        raise ValueError(f"unknown checksum kind {kind!r}")
    try:
        with open(path, "rb") as f:
            if kind == "sha256":
                found = hashlib.file_digest(f, "sha256")
            else:
                found = hashlib.sha1(b"blob %d\0" % os.fstat(f.fileno()).st_size)
                while block := f.read(1 << 20):
                    found.update(block)
    except FileNotFoundError:
        return False
    return found.hexdigest() == digest


def download(dest, files=FILES, fetch=urllib.request.urlopen) -> None:
    """Fetch into dest each file that is not already there with the right checksum.

    A file arrives as "<file>.part" and gets its own name only once it checks out. A wrong one
    is removed and ValueError raised; running again carries on from there.
    """
    for name, (kind, digest) in files.items():
        target = Path(dest) / name
        if matches(target, kind, digest):
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        with fetch(f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}") as response:
            with open(part, "wb") as f:
                shutil.copyfileobj(response, f, 1 << 20)
        if not matches(part, kind, digest):
            os.remove(part)  # our own half of a download, never a user's file
            raise ValueError(f"{name}: wrong checksum, so the download was thrown away")
        os.replace(part, target)


def _fetch(url: str):
    """urlopen, saying which file is coming and from which server (certificates are checked)."""
    response = urllib.request.urlopen(url, timeout=60)
    server = urllib.parse.urlsplit(response.geturl()).hostname
    print(f"Downloading {url.rsplit('/', 1)[1]} from {server}", flush=True)
    return response


def main() -> int:
    try:
        download(model_dir(), fetch=_fetch)
    # URLError and certificate failures are OSErrors; a bad checksum is a ValueError.
    except (OSError, ValueError, http.client.HTTPException) as error:
        print(f"The model could not be downloaded: {error}")
        return 1
    print(f"The model is ready in {model_dir()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
