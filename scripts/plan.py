"""The preview: where each file of a sort would go. Nothing is moved here.

A plan is {"run", "source", "library", "items", "left"}. Each item moves together:
    {"id": the main record's id, "files": [{"src", "bytes", "mtime_ns", "role"}], "folder", "month",
     "category", "reason", "unsure", "kept", "kept_id", "lookalike"}
role is "main", "companion" (a Live Photo's video) or "sidecar" (a Takeout JSON). folder is relative
to the sorted folder: "<folder name>\\<month>" or a REVIEW folder. month is the capture month
("YYYY-MM" or "Unknown date") for every item, set-aside ones too, so one can be put back.
reason is "category", "exact", "similar", "blurry" or "moved by you". kept and kept_id name the copy
kept for a set-aside duplicate (kept_id None when it is in the sorted folder); lookalike is a
sorted-folder photo this one looks like.

"left" lists what stays where it is: the scan's skipped files, and files that could not be opened
(with the files that go with them) unless they are exact copies.
"""
import copy
import os

import common
import dates
import safety

REVIEW = {"_duplicates": r"_Review\duplicates", "_blurry": r"_Review\blurry"}

_COULD_NOT_OPEN = "couldn't open"
_CHANGED = "changed since the scan"


def _kind_of(path: str) -> str:
    return "video" if os.path.splitext(path)[1].casefold() in common.VID else "photo"


def _labels_of(categories) -> dict[str, dict]:
    return {cat["key"]: cat for cat in categories}


def _category_folder(cat: dict, month: str) -> str:
    return f"{safety.clean_name(cat['label'])}\\{month}"


def _catch_all(categories, kind: str) -> str:
    return [cat["key"] for cat in categories if cat["kind"] == kind][-1]


def _unit_files(main: dict, companions: list[dict]) -> list[dict]:
    """The files of one item, main first. Sidecars are stat'ed now; Skip or OSError if one is gone."""
    files = []
    for number, record in enumerate([main, *companions]):
        files.append({"src": record["path"], "bytes": record["bytes"], "mtime_ns": record["mtime_ns"],
                      "role": "main" if number == 0 else "companion"})
        for sidecar in record.get("sidecars") or []:
            st = safety.ensure_readable(sidecar)
            files.append({"src": sidecar, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "role": "sidecar"})
    return files


def _all_paths(main: dict, companions: list[dict]) -> list[str]:
    return [path for record in [main, *companions] for path in [record["path"], *(record.get("sidecars") or [])]]


def build(run_id, source, library, scan_result, labels, groups, blurry_ids, categories, lookalikes) -> dict:
    """The plan for one scan. Precedence: exact copy, similar shot, blurry, then the labelled folder."""
    records = scan_result["files"]
    companions = {}
    for record in records:
        if record["companion_of"] is not None:
            companions.setdefault(record["companion_of"], []).append(record)
    set_aside = {}  # id -> (reason, group)
    for kind in ("similar", "exact"):  # exact last, so that it wins
        for group in groups:
            if group["type"] == kind:
                for dupe in group["dupes"]:
                    set_aside[dupe] = (kind, group)
    # The copy kept for an exact duplicate is never set aside itself, as similar or blurry.
    exact_keepers = {group["keep"] for group in groups if group["type"] == "exact" and group["keep"] is not None}
    for keeper in exact_keepers:
        if set_aside.get(keeper, ("exact",))[0] != "exact":
            del set_aside[keeper]
    blurry_ids = set(blurry_ids) - exact_keepers
    by_key = _labels_of(categories)

    items, left = [], [{"path": entry["path"], "reason": entry["reason"]} for entry in scan_result["skipped"]]
    for record in records:
        if record["companion_of"] is not None:
            continue
        own = companions.get(record["id"], [])
        reason, group = set_aside.get(record["id"], (None, None))
        if record["error"] is not None and reason != "exact":
            left += [{"path": path, "reason": _COULD_NOT_OPEN} for path in _all_paths(record, own)]
            continue
        try:
            files = _unit_files(record, own)
        except (safety.Skip, OSError):
            left += [{"path": path, "reason": _CHANGED} for path in _all_paths(record, own)]
            continue
        label = labels.get(str(record["id"])) or {}
        category = label.get("key")
        if category not in by_key:
            category = _catch_all(categories, record["kind"])
        month = dates.month_folder(record)
        if reason is None and record["id"] in blurry_ids:
            reason = "blurry"
        if reason in ("exact", "similar"):
            folder = REVIEW["_duplicates"]
        elif reason == "blurry":
            folder = REVIEW["_blurry"]
        else:
            reason, folder = "category", _category_folder(by_key[category], month)
        items.append({"id": record["id"], "files": files, "folder": folder, "month": month,
                      "category": category, "reason": reason, "unsure": bool(label.get("unsure", True)),
                      "kept": group["keep_path"] if group else None, "kept_id": group["keep"] if group else None,
                      "lookalike": lookalikes.get(record["id"])})
    left.sort(key=lambda entry: entry["path"])
    return {"run": run_id, "source": source, "library": library, "items": items, "left": left}


def reassign(plan, item_id: int, target: str, categories) -> dict:
    """A copy of plan with one item sent to another folder of its kind, or set aside by hand.

    Refused for an unknown item or folder, a folder of the other kind, or a video sent to blurry.
    """
    found = next((item for item in plan["items"] if item["id"] == item_id), None)
    if found is None:
        raise safety.Refused("That file is not in this preview.")
    kind = _kind_of(found["files"][0]["src"])
    by_key = _labels_of(categories)
    if target in REVIEW:
        if target == "_blurry" and kind == "video":
            raise safety.Refused("Only photos can be set aside as blurry.")
    elif target not in by_key:
        raise safety.Refused("There is no such folder.")
    elif by_key[target]["kind"] != kind:
        raise safety.Refused(f"A {kind} can only go to a {kind} folder.")
    if target in REVIEW:
        copies = sum(1 for item in plan["items"]
                     if item["kept_id"] == item_id and item["id"] != item_id and _is_review(item["folder"]))
        if copies:
            them = "it" if copies == 1 else "them"
            raise safety.Refused(f"This is the copy kept for {copies} file{'s' if copies > 1 else ''} set aside "
                                 f"in _Review. Move {them} back to a folder first.")

    new = copy.deepcopy(plan)
    item = next(item for item in new["items"] if item["id"] == item_id)
    item["reason"] = "moved by you"
    item["unsure"] = False
    if target in REVIEW:
        item["folder"] = REVIEW[target]
        if target != "_duplicates":
            item["kept"] = item["kept_id"] = None
    else:
        item["category"] = target
        item["folder"] = _category_folder(by_key[target], item["month"] or "Unknown date")
        item["kept"] = item["kept_id"] = None
    return new


def _is_review(folder: str) -> bool:
    return folder in REVIEW.values()


def summary(plan) -> dict:
    """{"folders": {name: {month: n}}, "exact", "similar", "blurry", "unsure", "left"}.

    A folder name is the category's folder, or a REVIEW folder for set-aside items (counted by
    their capture month). exact, similar and blurry count the items the sort set aside for that
    reason; unsure counts the unsure items going into category folders.
    """
    folders, counts = {}, {"exact": 0, "similar": 0, "blurry": 0, "unsure": 0}
    for item in plan["items"]:
        if _is_review(item["folder"]):
            name = item["folder"]
        else:
            name = item["folder"].rsplit("\\", 1)[0]
            counts["unsure"] += bool(item["unsure"])
        month = item["month"] or "Unknown date"
        folders.setdefault(name, {})
        folders[name][month] = folders[name].get(month, 0) + 1
        if item["reason"] in ("exact", "similar", "blurry"):
            counts[item["reason"]] += 1
    return {"folders": folders, **counts, "left": len(plan["left"])}


def card_keys(plan) -> dict[str, str]:
    """For the dashboard, each item's card: its category key, "_duplicates" or "_blurry"."""
    keys = {}
    for item in plan["items"]:
        review = next((key for key, folder in REVIEW.items() if folder == item["folder"]), None)
        keys[str(item["id"])] = review or item["category"]
    return keys
