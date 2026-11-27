"""One analysis run: scan, index the sorted folder, label, compare, plan. Nothing is moved.

    python scripts/pipeline.py --source S --library L [--limit N]

Writes data_root()/current/inventory.json, labels.json, groups.json and plan.json (with the scan's
previews). stdout carries only "PHASE <scan|library|label|compare|plan>", "PROGRESS <done> <total>"
and, on failure, one line "ERROR <message>" with a non-zero exit code.
"""
import sys

sys.dont_write_bytecode = True  # a sort writes nothing into the project

import argparse
import secrets
from datetime import datetime

import blur
import common
import dates
import dupes
import label_local
import library as sorted_folder
import plan
import safety
import scan


def _run_id() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def run(source, library, limit=0, clip=None, progress=print, roots=None) -> dict:
    """The plan for sorting source into the sorted folder library; see the module notes.

    clip is the model to label with; None means label_local.clip_factory(). progress receives each
    protocol line. Raises safety.Refused, or OSError, before anything is written for an unusable pair.
    """
    def counter(done, total):
        progress(f"PROGRESS {done} {total}")

    src, lib = safety.check_pair(source, library, roots)
    cats = safety.check_categories(common.categories())
    current = common.data_root() / "current"
    common.wipe(current)
    current.mkdir(parents=True)

    progress("PHASE scan")
    scanned = scan.scan(src, current, exclude=[lib], limit=limit, progress=counter, roots=roots)
    records = [record for record in scanned["files"] if record["companion_of"] is None]

    progress("PHASE library")
    entries = sorted_folder.index(lib, progress=counter, roots=roots)
    # A Live Photo's video is set aside only with a kept copy of it.
    raw_exact = dupes.exact_groups(records, entries)
    exact = dupes.keep_live_videos(raw_exact, scanned["files"], entries)
    exact_ids = {dupe for group in exact for dupe in group["dupes"]}
    exact_keepers = {group["keep"] for group in exact if group["keep"] is not None}
    # Copies held back because their Live video has no twin: filed with it, never in _Review.
    held = ({number for group in raw_exact for number in (group["keep"], *group["dupes"])}
            - exact_ids - exact_keepers - {None})
    broken = {record["id"] for record in records if record["error"] is not None} - exact_ids

    def cards(labels):
        return {key: "_duplicates" if int(key) in exact_ids else value["key"]
                for key, value in labels.items() if int(key) not in broken}

    progress("PHASE label")
    factory = (lambda: clip) if clip is not None else label_local.clip_factory()
    keys, matrix = label_local.category_matrix(cats, factory)
    labels = label_local.label(records, cats, clip if clip is not None else factory(), keys, matrix,
                               current / "thumbs", progress=counter,
                               on_batch=lambda so_far: common.save(current / "labels.json", cards(so_far)))
    common.save(current / "labels.json", cards(labels))

    progress("PHASE compare")
    counter(0, 3)
    taken = {record["id"]: dates.capture_date(record) for record in records}
    # A kept copy is never set aside: it stays a similar keeper but leaves the dupes of another.
    found = dupes.similar_groups(records, labels, taken, exclude=exact_ids | held)
    keepers = {group["keep"] for group in found}  # before filtering, so a kept shot keeps its exemption
    similar = dupes.without(found, exact_keepers)
    similar_ids = {dupe for group in similar for dupe in group["dupes"]}
    counter(1, 3)
    no_similar = {record["id"] for record in records if labels[str(record["id"])]["key"] in dupes.NO_SIMILAR}
    lookalikes = dupes.library_lookalikes(records, entries, exclude=exact_ids | no_similar)
    counter(2, 3)
    blurry_ids = blur.blurry(records, labels, exclude=exact_ids | similar_ids | keepers | exact_keepers | held)
    counter(3, 3)
    groups = exact + similar
    common.save(current / "groups.json", groups)

    progress("PHASE plan")
    built = plan.build(_run_id(), src, lib, scanned, labels, groups, blurry_ids, cats, lookalikes)
    common.save(current / "labels.json", plan.card_keys(built))
    common.save(current / "plan.json", built)
    return built


def _say(line: str) -> None:
    print(line, flush=True)


def main(arguments: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="pipeline.py")
    parser.add_argument("--source", required=True)
    parser.add_argument("--library", required=True)
    parser.add_argument("--limit", type=int, default=0)
    options = parser.parse_args(arguments)
    try:
        run(options.source, options.library, limit=options.limit, progress=_say)
    except Exception as error:  # the server shows this line; a traceback would mean nothing to the user
        message = " ".join(str(error).split()) or type(error).__name__
        if not isinstance(error, (safety.Refused, OSError, ValueError)):
            message = f"The sort stopped unexpectedly ({type(error).__name__}: {message})"
        _say(f"ERROR {message}")
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    sys.exit(main(sys.argv[1:]))
