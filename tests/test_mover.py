"""Tests for the mover: journalled moves into the sorted folder, recovery and undo.

Every test runs with a guard that makes the delete and replace functions raise for any path
inside the generated photo folders, so a test fails if the mover ever tries one.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from unittest import mock

import common
import mover
import safety
from tests import helpers

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
GUARDED = [(os, "remove"), (os, "unlink"), (os, "replace"), (shutil, "move"), (shutil, "rmtree")]


def _under(path, folder) -> bool:
    try:
        full = os.path.abspath(os.fspath(path)).casefold()
    except TypeError:
        return False
    base = os.path.abspath(folder).casefold()
    return full == base or full.startswith(base.rstrip("\\") + "\\")


def counting(limit, error=KeyboardInterrupt, real=os.rename):
    """A rename that does the first `limit` renames, then raises error."""
    calls = []

    def rename(a, b):
        calls.append((str(a), str(b)))
        if len(calls) > limit:
            raise error()
        real(a, b)

    rename.calls = calls
    return rename


def spy(real=os.rename):
    calls = []

    def rename(a, b):
        calls.append((str(a), str(b)))
        real(a, b)

    rename.calls = calls
    return rename


class MoverCase(helpers.TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "Photos"
        self.lib = self.tmp / "Sorted"
        self.src.mkdir()
        self.outside = self.tmp / "elsewhere"
        self.outside.mkdir()
        self.number = 0
        self._guard([self.src, self.lib])

    def _guard(self, folders):
        def guarded(real, name):
            def call(*args, **kwargs):
                for arg in list(args[:2]) + [kwargs.get("src"), kwargs.get("dst"), kwargs.get("path")]:
                    if arg is not None and any(_under(arg, folder) for folder in folders):
                        raise AssertionError(f"{name} called on a photo folder path: {arg}")
                return real(*args, **kwargs)
            return call

        for module, name in GUARDED:
            patch = mock.patch.object(module, name, guarded(getattr(module, name), name))
            patch.start()
            self.addCleanup(patch.stop)

    # --- making files and plans -------------------------------------------------------------
    def put(self, rel, data=None, root=None) -> str:
        path = Path(root or self.src) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if data is not None else (rel * 7).encode("utf-8", "surrogatepass"))
        return str(path)

    def plan(self, *items, run=None) -> dict:
        """items: (folder, [paths, main first]) or (id, folder, [paths])."""
        self.number += 1
        out = []
        for index, entry in enumerate(items):
            item_id, folder, paths = entry if len(entry) == 3 else (index, *entry)
            files = []
            for position, path in enumerate(paths):
                st = os.stat(path)
                role = ("main" if position == 0 else
                        "sidecar" if str(path).casefold().endswith(".json") else "companion")
                files.append({"src": str(path), "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "role": role})
            out.append({"id": item_id, "files": files, "folder": folder, "month": "2026-01",
                        "category": "travel", "reason": "category", "unsure": False, "kept": None,
                        "kept_id": None, "lookalike": None})
        run = run or f"20261127-1200{self.number:02d}-{secrets.token_hex(2)}"
        return {"run": run, "source": str(self.src), "library": str(self.lib), "items": out, "left": []}

    def move(self, plan, **kwargs):
        kwargs.setdefault("roots", [])
        return mover.move(plan, **kwargs)

    def undo(self, run, **kwargs):
        kwargs.setdefault("roots", [])
        return mover.undo(run, **kwargs)

    def journal(self, run) -> Path:
        return common.data_root() / "journal" / f"{run}.jsonl"

    def lines(self, run) -> list[dict]:
        out = []
        for raw in self.journal(run).read_bytes().split(b"\n"):
            try:
                out.append(json.loads(raw))
            except ValueError:
                pass
        return out

    def state(self, run) -> dict:
        return next(entry for entry in mover.runs() if entry["run"] == run)

    def snap(self):
        return (helpers.snapshot(self.src), helpers.snapshot(self.lib) if self.lib.exists() else None)

    def folders(self, root) -> set[str]:
        return {p.relative_to(root).as_posix() for p in Path(root).rglob("*") if p.is_dir()}


class RoundTripTest(MoverCase):
    def test_round_trip_identical(self):
        a = self.put("2026\\IMG_0001.jpg")
        heic = self.put("phone\\IMG_0002.HEIC")
        mov = self.put("phone\\IMG_0002.MOV")
        side = self.put("phone\\IMG_0002.HEIC.json")
        b = self.put("WhatsApp\\IMG-20260101-WA0001.jpg")
        source_folders = self.folders(self.src)
        before = helpers.snapshot(self.src)
        plan = self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-02", [heic, side, mov]),
                         (r"_Review\duplicates", [b]))
        result = self.move(plan)

        self.assertEqual(result["run"], plan["run"])
        self.assertEqual(result["moved"], 5)
        self.assertEqual(result["stayed"], [])
        self.assertEqual(result["paths"], {0: str(self.lib / "Travel\\2026-01\\IMG_0001.jpg"),
                                           1: str(self.lib / "Travel\\2026-02\\IMG_0002.HEIC"),
                                           2: str(self.lib / "_Review\\duplicates\\IMG-20260101-WA0001.jpg")})
        self.assertEqual(sorted(helpers.snapshot(self.lib)), [
            "Travel/2026-01/IMG_0001.jpg", "Travel/2026-02/IMG_0002.HEIC", "Travel/2026-02/IMG_0002.HEIC.json",
            "Travel/2026-02/IMG_0002.MOV", "_Review/duplicates/IMG-20260101-WA0001.jpg"])
        self.assertEqual(helpers.snapshot(self.src), {})
        self.assertEqual(self.state(plan["run"])["state"], "moved")

        undone = self.undo(plan["run"])
        self.assertEqual((undone["restored"], undone["pending"], undone["gone"]), (5, [], []))
        self.assertEqual(undone["paths"], {0: a, 1: heic, 2: b})
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertEqual(self.folders(self.src), source_folders)
        self.assertFalse(self.lib.exists(), "the app created the sorted folder, so undo removes it")
        self.assertEqual(self.state(plan["run"])["state"], "undone")

    def test_round_trip_keeps_a_sorted_folder_that_was_there(self):
        self.lib.mkdir()
        old = self.put("Travel\\2025-12\\old.jpg", root=self.lib)
        a = self.put("IMG_1.jpg")
        before = self.snap()
        plan = self.plan(("Travel\\2025-12", [a]), ("Pets\\2026-01", [self.put("cat.jpg")]))
        before = self.snap()
        self.move(plan)
        self.undo(plan["run"])
        self.assertEqual(self.snap(), before)
        self.assertTrue(os.path.exists(old))
        self.assertEqual(self.folders(self.lib), {"Travel", "Travel/2025-12"})

    def test_journal_format(self):
        a = self.put("IMG_1.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        lines = self.lines(plan["run"])
        start = lines[0]
        self.assertEqual((start["t"], start["op"], start["run"]), ("start", "do", plan["run"]))
        self.assertEqual((start["source"], start["library"]), (str(self.src), str(self.lib)))
        self.assertEqual(start["items"], [{"item": 0, "files": [a]}])
        self.assertEqual([line["path"] for line in lines if line["t"] == "mkdir"],
                         [str(self.lib), str(self.lib / "Travel"), str(self.lib / "Travel\\2026-01")])
        intent = next(line for line in lines if line["t"] == "intent")
        st = os.stat(self.lib / "Travel\\2026-01\\IMG_1.jpg")
        self.assertEqual(intent, {"t": "intent", "n": 1, "op": "do", "item": 0, "src": a,
                                  "dst": str(self.lib / "Travel\\2026-01\\IMG_1.jpg"),
                                  "bytes": st.st_size, "mtime_ns": st.st_mtime_ns})
        self.assertEqual(lines[-2], {"t": "done", "n": 1, "op": "do"})
        self.assertEqual(lines[-1], {"t": "end", "op": "do"})
        self.assertTrue(self.journal(plan["run"]).read_bytes().endswith(b"\n"))

    def test_runs_shape_newest_first(self):
        first = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        self.move(first)
        second = self.plan(("Travel\\2026-01", [self.put("b.jpg")]))
        self.move(second)
        listed = mover.runs()
        self.assertEqual([entry["run"] for entry in listed], [second["run"], first["run"]])
        self.assertEqual(set(listed[0]), {"run", "when", "source", "library", "moved", "items", "state", "pending", "stayed"})
        self.assertEqual((listed[0]["moved"], listed[0]["state"], listed[0]["pending"], listed[0]["stayed"]),
                         (1, "moved", [], []))
        self.assertEqual((listed[0]["source"], listed[0]["library"]), (str(self.src), str(self.lib)))


class NamesTest(MoverCase):
    def test_never_overwrites_existing_and_case_clash(self):
        existing = self.put("Travel\\2026-01\\IMG.jpg", b"already sorted", root=self.lib)
        incoming = self.put("img.JPG", b"new photo")
        rename = spy()
        result = self.move(self.plan(("Travel\\2026-01", [incoming])), rename=rename)
        target = self.lib / "Travel\\2026-01\\img__2.JPG"
        self.assertEqual(result["paths"], {0: str(target)})
        self.assertEqual(Path(existing).read_bytes(), b"already sorted")
        self.assertEqual(target.read_bytes(), b"new photo")
        self.assertEqual(rename.calls, [(incoming, str(target))], "a taken name is never even tried")

    def test_name_taken_by_a_folder_counts_as_taken(self):
        (self.lib / "Travel\\2026-01\\IMG.jpg").mkdir(parents=True)
        incoming = self.put("IMG.jpg")
        result = self.move(self.plan(("Travel\\2026-01", [incoming])))
        self.assertEqual(result["paths"], {0: str(self.lib / "Travel\\2026-01\\IMG__2.jpg")})

    def test_in_batch_clash(self):
        one = self.put("a\\IMG.jpg", b"one")
        two = self.put("b\\img.jpg", b"two")
        three = self.put("c\\IMG.JPG", b"three")
        rename = spy()
        result = self.move(self.plan(("Travel\\2026-01", [one]), ("Travel\\2026-01", [two]),
                                     ("Travel\\2026-01", [three])), rename=rename)
        folder = self.lib / "Travel\\2026-01"
        self.assertEqual(result["paths"], {0: str(folder / "IMG.jpg"), 1: str(folder / "img__2.jpg"),
                                           2: str(folder / "IMG__3.JPG")})
        self.assertEqual(len(rename.calls), 3)
        self.assertEqual(helpers.snapshot(folder)["img__2.jpg"], helpers.snapshot(folder)["img__2.jpg"])
        self.assertEqual((folder / "IMG.jpg").read_bytes(), b"one")
        self.assertEqual((folder / "IMG__3.JPG").read_bytes(), b"three")

    def test_target_appears_between_check_and_rename(self):
        incoming = self.put("IMG.jpg", b"mine")
        folder = self.lib / "Travel\\2026-01"
        sneaked = []

        def rename(a, b):
            if not sneaked:  # another program puts a file there just before the first rename
                sneaked.append(b)
                Path(b).write_bytes(b"someone else's")
            os.rename(a, b)

        result = self.move(self.plan(("Travel\\2026-01", [incoming])), rename=rename)
        self.assertEqual(result["paths"], {0: str(folder / "IMG__2.jpg")})
        self.assertEqual((folder / "IMG.jpg").read_bytes(), b"someone else's")
        self.assertEqual((folder / "IMG__2.jpg").read_bytes(), b"mine")
        fails = [line for line in self.lines(result["run"]) if line["t"] == "fail"]
        self.assertEqual(len(fails), 1)

    def test_live_pair_shares_suffix_and_rolls_back_together(self):
        self.put("Travel\\2026-01\\IMG_1.HEIC", b"older", root=self.lib)
        heic = self.put("IMG_1.HEIC")
        side = self.put("IMG_1.HEIC.supplemental-metadata.json")
        cut = self.put("IMG_1.HE.json")
        mov = self.put("IMG_1.MOV")
        mov_side = self.put("IMG_1.MOV.json")
        result = self.move(self.plan(("Travel\\2026-01", [heic, side, cut, mov, mov_side])))
        folder = self.lib / "Travel\\2026-01"
        self.assertEqual(sorted(os.listdir(folder)), sorted([
            "IMG_1.HEIC", "IMG_1__2.HEIC", "IMG_1__2.HEIC.supplemental-metadata.json", "IMG_1.HE__2.json",
            "IMG_1__2.MOV", "IMG_1__2.MOV.json"]))
        self.assertEqual(result["moved"], 5)

        # A second pair whose video cannot be moved: the still goes back, both stay.
        heic2 = self.put("IMG_2.HEIC")
        mov2 = self.put("IMG_2.MOV")
        other = self.put("IMG_3.jpg")

        def rename(a, b):
            if os.path.basename(a) == "IMG_2.MOV":
                raise PermissionError(32, "The process cannot access the file")
            os.rename(a, b)

        before = helpers.snapshot(folder)
        result = self.move(self.plan(("Travel\\2026-01", [heic2, mov2]), ("Travel\\2026-01", [other])),
                           rename=rename)
        self.assertTrue(os.path.exists(heic2) and os.path.exists(mov2))
        self.assertEqual(result["moved"], 1)
        self.assertEqual(sorted(entry["path"] for entry in result["stayed"]), sorted([heic2, mov2]))
        self.assertIn("in use", next(e["reason"] for e in result["stayed"] if e["path"] == mov2))
        after = helpers.snapshot(folder)
        self.assertEqual(set(after) - set(before), {"IMG_3.jpg"})
        self.assertEqual(self.state(result["run"])["stayed"], result["stayed"])


class StaysTest(MoverCase):
    def test_changed_file_stays(self):
        changed = self.put("a.jpg")
        side = self.put("b.jpg")
        side_json = self.put("b.jpg.json")
        gone = self.put("c.jpg")
        fine = self.put("d.jpg")
        plan = self.plan(("Travel\\2026-01", [changed]), ("Travel\\2026-01", [side, side_json]),
                         ("Travel\\2026-01", [gone]), ("Travel\\2026-01", [fine]))
        with open(changed, "ab") as f:
            f.write(b"edited")
        stamp = os.stat(side_json).st_mtime_ns
        os.utime(side_json, ns=(stamp + 10**9, stamp + 10**9))
        os.rename(gone, self.outside / "c.jpg")
        result = self.move(plan)
        self.assertEqual(result["moved"], 1)
        reasons = {entry["path"]: entry["reason"] for entry in result["stayed"]}
        self.assertEqual(reasons[changed], "changed since the preview")
        self.assertEqual(reasons[side_json], "changed since the preview")
        self.assertIn(side, reasons)
        self.assertEqual(reasons[gone], "no longer there")
        self.assertTrue(os.path.exists(changed) and os.path.exists(side) and os.path.exists(side_json))
        self.assertEqual(sorted(os.listdir(self.lib / "Travel\\2026-01")), ["d.jpg"])

    def test_locked_file_group_stays_others_move(self):
        heic = self.put("IMG_5.HEIC")
        mov = self.put("IMG_5.MOV")
        other = self.put("IMG_6.jpg")
        plan = self.plan(("Travel\\2026-01", [heic, mov]), ("Travel\\2026-01", [other]))
        with open(mov, "rb"):  # another program has the video open
            result = self.move(plan)
        self.assertTrue(os.path.exists(heic) and os.path.exists(mov))
        self.assertEqual(result["paths"], {1: str(self.lib / "Travel\\2026-01\\IMG_6.jpg")})
        reasons = {entry["path"]: entry["reason"] for entry in result["stayed"]}
        self.assertIn("in use", reasons[mov])
        self.assertIn("IMG_5.MOV", reasons[heic])
        # Once it is closed, undo still puts the other one back.
        self.undo(result["run"])
        self.assertFalse(self.lib.exists())

    def test_uncreatable_folder_nothing_half_moved(self):
        self.lib.mkdir()
        self.put("Travel", b"a file where a folder should be", root=self.lib)
        heic = self.put("IMG_7.HEIC")
        mov = self.put("IMG_7.MOV")
        other = self.put("IMG_8.jpg")
        result = self.move(self.plan(("Travel\\2026-01", [heic, mov]), ("Pets\\2026-01", [other])))
        self.assertTrue(os.path.exists(heic) and os.path.exists(mov))
        self.assertEqual(result["paths"], {1: str(self.lib / "Pets\\2026-01\\IMG_8.jpg")})
        reasons = {entry["path"]: entry["reason"] for entry in result["stayed"]}
        self.assertEqual(set(reasons), {heic, mov})
        self.assertIn("Travel", reasons[heic])
        self.assertEqual(self.folders(self.lib), {"Pets", "Pets/2026-01"})
        self.assertFalse(any(line["t"] == "intent" and line["item"] == 0 for line in self.lines(result["run"])))

    def test_permission_denied_folder_is_reported(self):
        a = self.put("a.jpg")
        b = self.put("b.jpg")
        real_mkdir = os.mkdir

        def mkdir(path, *args, **kwargs):
            if os.path.basename(path) == "Locked":
                raise PermissionError(5, "Access is denied")
            return real_mkdir(path, *args, **kwargs)

        with mock.patch("os.mkdir", mkdir):
            result = self.move(self.plan(("Locked\\2026-01", [a]), ("Open\\2026-01", [b])))
        self.assertTrue(os.path.exists(a))
        self.assertEqual(list(result["paths"]), [1])
        self.assertIn("folder", result["stayed"][0]["reason"])

    def test_junction_in_library_is_not_followed(self):
        self.lib.mkdir()
        target = self.tmp / "outside target"
        target.mkdir()
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.lib / "Travel"), str(target)],
                              capture_output=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        a = self.put("a.jpg")
        b = self.put("b.jpg")
        result = self.move(self.plan(("Travel\\2026-01", [a]), ("Travel", [b])))
        self.assertTrue(os.path.exists(a) and os.path.exists(b))
        self.assertEqual(result["moved"], 0)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(len(result["stayed"]), 2)

    def test_junction_appearing_after_the_folder_check_gets_no_folder(self):
        """A junction put in place after the item's folder was checked: nothing is created through it."""
        self.lib.mkdir()
        target = self.tmp / "outside target"
        target.mkdir()
        a = self.put("a.jpg")
        real_inside = safety.inside

        def inside(path, root):
            full = real_inside(path, root)
            if path == "Travel\\2026-01" and not (self.lib / "Travel").exists():
                made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.lib / "Travel"), str(target)],
                                      capture_output=True)
                self.assertEqual(made.returncode, 0, made.stderr)
            return full

        with mock.patch.object(safety, "inside", inside):
            result = self.move(self.plan(("Travel\\2026-01", [a])))
        self.assertTrue(os.path.exists(a))
        self.assertEqual(list(target.iterdir()), [])
        self.assertIn("in the way", result["stayed"][0]["reason"])

    def test_folder_outside_sorted_folder_refused(self):
        a = self.put("a.jpg")
        result = self.move(self.plan(("..\\escape", [a])))
        self.assertTrue(os.path.exists(a))
        self.assertEqual(result["stayed"][0]["reason"], "not inside the sorted folder")
        self.assertFalse((self.tmp / "escape").exists())

    def test_file_outside_source_stays(self):
        stray = self.put("x.jpg", root=self.outside)
        plan = self.plan(("Travel\\2026-01", [stray]))
        result = self.move(plan)
        self.assertTrue(os.path.exists(stray))
        self.assertEqual(result["stayed"], [{"path": stray, "reason": "not inside the folder to sort"}])

    def test_different_sync_root_for_a_target_stays(self):
        a = self.put("a.jpg")
        b = self.put("b.jpg")
        real = safety.sync_root_of

        def sync_root_of(path, roots):
            if "Other" in str(path):
                return str(self.tmp / "OneDrive")
            return real(path, roots)

        with mock.patch.object(safety, "sync_root_of", sync_root_of):
            result = self.move(self.plan(("Other\\2026-01", [a]), ("Travel\\2026-01", [b])))
        self.assertTrue(os.path.exists(a))
        self.assertEqual(list(result["paths"]), [1])
        self.assertIn("sync", result["stayed"][0]["reason"])


class RefusalTest(MoverCase):
    def test_same_plan_twice_is_refused(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        self.move(plan)
        lines = self.journal(plan["run"]).read_bytes()
        with self.assertRaises(safety.Refused):
            self.move(plan)
        self.assertEqual(self.journal(plan["run"]).read_bytes(), lines)
        self.assertEqual(len(mover.runs()), 1)
        self.undo(plan["run"])
        self.assertEqual(self.state(plan["run"])["state"], "undone")

    def test_bad_run_ids_refused(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]), run="..\\..\\evil")
        for run in ("..\\..\\evil", "a/b", "", "x" * 100, None, 5, "con:"):
            plan["run"] = run
            with self.assertRaises(safety.Refused):
                self.move(plan)
            with self.assertRaises(safety.Refused):
                self.undo(run)
        self.assertFalse((common.data_root() / "journal").exists() and
                         any((common.data_root() / "journal").iterdir()))

    def test_source_renamed_since_the_preview_refused(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        os.rename(self.src, self.tmp / "Photos renamed")
        with self.assertRaises(safety.Refused):
            self.move(plan)
        self.assertFalse(self.lib.exists())
        self.assertEqual(mover.runs(), [])

    def test_pair_check_runs_again(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        plan["library"] = str(self.src / "inside")
        with self.assertRaises(safety.Refused):
            self.move(plan)

    def test_malformed_plan_refused_before_anything(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        plan["items"].append(dict(plan["items"][0], id=1))  # the same file twice
        with self.assertRaises(safety.Refused):
            self.move(plan)
        broken = self.plan(("Travel\\2026-01", [self.put("b.jpg")]))
        broken["items"][0]["files"] = []
        with self.assertRaises(safety.Refused):
            self.move(broken)
        self.assertEqual(mover.runs(), [])


class CrashTest(MoverCase):
    def three_items(self):
        a = self.put("a.jpg")
        heic = self.put("IMG_9.HEIC")
        mov = self.put("IMG_9.MOV")
        side = self.put("IMG_9.HEIC.json")
        c = self.put("c.jpg")
        return self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-01", [heic, mov, side]),
                         ("Pets\\2026-01", [c])), (a, heic, mov, side, c)

    def test_crash_mid_move_then_recover_and_undo(self):
        plan, (a, heic, mov, side, c) = self.three_items()
        before = helpers.snapshot(self.src)
        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=counting(3))
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")
        self.assertFalse(os.path.exists(heic))  # halfway through the pair

        reports = mover.recover()
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["run"], plan["run"])
        self.assertEqual(reports[0]["unsure"], [])
        self.assertEqual(sorted(reports[0]["rolled_back"]), sorted([heic, mov]))
        self.assertTrue(all(os.path.exists(p) for p in (heic, mov, side, c)))
        self.assertFalse(os.path.exists(a))
        self.assertEqual(self.state(plan["run"])["state"], "moved")
        self.assertEqual(self.state(plan["run"])["moved"], 1)
        self.assertEqual(mover.recover(), [], "a settled run needs nothing more")

        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertFalse(self.lib.exists())

    def test_crash_after_rename_before_done_is_settled_as_done(self):
        plan, (a, *_) = self.three_items()

        def rename(x, y):
            os.rename(x, y)
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=rename)
        report = mover.recover()[0]
        self.assertEqual(report["settled"], [a])
        self.assertTrue((self.lib / "Travel\\2026-01\\a.jpg").exists())
        self.assertEqual(self.state(plan["run"])["moved"], 1)

    def test_crash_during_rollback_then_recover_and_undo(self):
        plan, (a, heic, mov, side, c) = self.three_items()
        before = helpers.snapshot(self.src)
        calls = []

        def rename(x, y):
            calls.append(x)
            if os.path.basename(x) == "IMG_9.HEIC.json":
                raise PermissionError(32, "in use")
            if len(calls) == 5:  # the first rollback rename (the video back)
                raise KeyboardInterrupt
            os.rename(x, y)

        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=rename)
        self.assertFalse(os.path.exists(mov))
        report = mover.recover()[0]
        self.assertEqual(report["unsure"], [])
        self.assertTrue(all(os.path.exists(p) for p in (heic, mov, side)))
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertFalse(self.lib.exists())

    def test_crash_during_recover_then_recover_again(self):
        plan, (a, heic, mov, side, c) = self.three_items()
        before = helpers.snapshot(self.src)
        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=counting(3))
        with self.assertRaises(KeyboardInterrupt):
            mover.recover(rename=counting(1))  # puts the video back, then stops
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")
        mover.recover()
        self.assertTrue(all(os.path.exists(p) for p in (heic, mov, side)))
        self.assertEqual(self.state(plan["run"])["state"], "moved")
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)

    def test_crash_during_undo_then_recover_and_undo(self):
        plan, (a, heic, mov, side, c) = self.three_items()
        before = helpers.snapshot(self.src)
        self.move(plan)
        with self.assertRaises(KeyboardInterrupt):
            self.undo(plan["run"], rename=counting(2))  # c back, then halfway through the pair
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")
        report = mover.recover()[0]
        self.assertEqual(report["unsure"], [])
        pair = self.lib / "Travel\\2026-01"
        self.assertTrue(all((pair / name).exists() for name in ("IMG_9.HEIC", "IMG_9.MOV", "IMG_9.HEIC.json")),
                        "the pair is put back together in the sorted folder")
        self.assertEqual(self.state(plan["run"])["state"], "partly undone")
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertFalse(self.lib.exists())

    def test_crash_after_undo_end_still_tidies_folders(self):
        plan, _ = self.three_items()
        self.move(plan)
        real_rmdir = os.rmdir
        with mock.patch("os.rmdir", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.undo(plan["run"])
        self.assertTrue(self.lib.exists())
        self.assertEqual(self.state(plan["run"])["state"], "undone")
        self.assertIs(os.rmdir, real_rmdir)
        mover.recover()
        self.assertFalse(self.lib.exists())

    def test_torn_last_line_is_tolerated(self):
        plan, (a, heic, mov, side, c) = self.three_items()
        before = helpers.snapshot(self.src)
        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=counting(3))
        with open(self.journal(plan["run"]), "ab") as f:
            f.write(b'{"t":"done","n":4,"o')  # power lost while writing a line
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")
        mover.recover()
        lines = self.journal(plan["run"]).read_bytes().split(b"\n")
        self.assertEqual(lines[-1], b"")
        for raw in lines[:-1]:
            if raw != b'{"t":"done","n":4,"o':
                json.loads(raw)  # every line written after the torn one stands on its own
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)

    def test_killed_process_then_recover_and_undo(self):
        a = self.put("a.jpg")
        heic = self.put("IMG_9.HEIC")
        mov = self.put("IMG_9.MOV")
        side = self.put("IMG_9.HEIC.json")
        plan = self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-01", [heic, mov, side]))
        before = helpers.snapshot(self.src)
        plan_file = self.tmp / "plan.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        marker = self.tmp / "renamed.txt"
        child = self.tmp / "child.py"
        child.write_text(textwrap.dedent(f"""
            import json, os, sys, time
            sys.path.insert(0, {str(SCRIPTS)!r})
            import mover
            marker = {str(marker)!r}
            def rename(a, b):
                os.rename(a, b)
                with open(marker, "a", encoding="utf-8") as f:
                    f.write(a + "\\n")
                if sum(1 for _ in open(marker, encoding="utf-8")) >= 3:
                    time.sleep(120)
            with open({str(plan_file)!r}, encoding="utf-8") as f:
                plan = json.load(f)
            mover.move(plan, rename=rename, roots=[])
        """), encoding="utf-8")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        process = subprocess.Popen([sys.executable, "-B", str(child)], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if marker.exists() and len(marker.read_text(encoding="utf-8").splitlines()) >= 3:
                break
            if process.poll() is not None:
                self.fail(f"child ended early: {process.communicate()}")
            time.sleep(0.05)
        else:
            self.fail("the child never renamed three files")
        process.kill()  # like closing the window or losing power mid-move
        process.communicate(timeout=30)
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")
        report = mover.recover()[0]
        self.assertEqual(report["settled"], [mov])
        self.assertEqual(sorted(report["rolled_back"]), sorted([heic, mov]))
        self.assertTrue(all(os.path.exists(p) for p in (heic, mov, side)))
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertFalse(self.lib.exists())

    def test_recover_both_paths_exist_touches_nothing(self):
        a = self.put("a.jpg", b"the photo")
        plan = self.plan(("Travel\\2026-01", [a]))

        def rename(x, y):
            os.rename(x, y)
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=rename)
        Path(a).write_bytes(b"a new file with the old name")
        journal = self.journal(plan["run"]).read_bytes()
        before = self.snap()
        report = mover.recover()[0]
        self.assertEqual(report["unsure"][0]["path"], a)
        self.assertIn("both", report["unsure"][0]["reason"])
        self.assertEqual(self.snap(), before)
        self.assertEqual(self.journal(plan["run"]).read_bytes(), journal)
        self.assertEqual(self.state(plan["run"])["state"], "interrupted")

        # Neither: the photo was taken out of the sorted folder and the new file moved away too.
        moved = self.lib / "Travel\\2026-01\\a.jpg"
        os.rename(moved, self.outside / "a.jpg")
        os.rename(a, self.outside / "new.jpg")
        report = mover.recover()[0]
        self.assertIn("neither", report["unsure"][0]["reason"])
        self.assertEqual(self.journal(plan["run"]).read_bytes(), journal)

        # Put back where the journal says: recover settles it, and undo restores it.
        os.rename(self.outside / "a.jpg", moved)
        self.assertEqual(mover.recover()[0]["unsure"], [])
        self.undo(plan["run"])
        self.assertEqual(Path(a).read_bytes(), b"the photo")


class UndoTest(MoverCase):
    def test_undo_occupied_original_pending_then_rerun(self):
        a = self.put("IMG_1.jpg")
        heic = self.put("IMG_2.HEIC")
        mov = self.put("IMG_2.MOV")
        before = helpers.snapshot(self.src)
        plan = self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-01", [heic, mov]))
        self.move(plan)
        blocker = self.put("img_2.mov", b"a different file now has the old name")
        result = self.undo(plan["run"])
        self.assertEqual(result["restored"], 1)
        self.assertEqual(result["paths"], {0: a})
        self.assertEqual(sorted(entry["path"] for entry in result["pending"]), sorted([heic, mov]))
        self.assertTrue((self.lib / "Travel\\2026-01\\IMG_2.HEIC").exists(), "the pair waits together")
        self.assertEqual(Path(blocker).read_bytes(), b"a different file now has the old name")
        listed = self.state(plan["run"])
        self.assertEqual(listed["state"], "partly undone")
        self.assertEqual(sorted(entry["path"] for entry in listed["pending"]), sorted([heic, mov]))

        with open(self.lib / "Travel\\2026-01\\IMG_2.HEIC", "rb"):  # now locked instead
            os.rename(blocker, self.outside / "blocker.mov")
            result = self.undo(plan["run"])
        self.assertEqual(result["restored"], 0)
        self.assertTrue((self.lib / "Travel\\2026-01\\IMG_2.HEIC").exists())
        self.assertTrue((self.lib / "Travel\\2026-01\\IMG_2.MOV").exists())

        result = self.undo(plan["run"])
        self.assertEqual((result["restored"], result["pending"]), (2, []))
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertEqual(self.state(plan["run"])["state"], "undone")
        self.assertFalse(self.lib.exists())
        with self.assertRaises(safety.Refused):
            self.undo(plan["run"])

    def test_undo_locked_in_the_middle_of_an_item_rolls_it_forward(self):
        heic = self.put("IMG_2.HEIC")
        mov = self.put("IMG_2.MOV")
        plan = self.plan(("Travel\\2026-01", [heic, mov]))
        self.move(plan)

        def rename(x, y):
            if os.path.basename(x) == "IMG_2.HEIC":  # reverse order: the video goes first
                raise PermissionError(32, "in use")
            os.rename(x, y)

        result = self.undo(plan["run"], rename=rename)
        self.assertEqual(result["restored"], 0)
        self.assertEqual(sorted(os.listdir(self.lib / "Travel\\2026-01")), ["IMG_2.HEIC", "IMG_2.MOV"])
        self.assertEqual(len(result["pending"]), 2)

    def test_undo_changed_file_in_sorted_folder_is_pending(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        with open(self.lib / "Travel\\2026-01\\a.jpg", "ab") as f:
            f.write(b"edited in the sorted folder")
        result = self.undo(plan["run"])
        self.assertEqual(result["restored"], 0)
        self.assertEqual(result["pending"][0]["path"], a)
        self.assertFalse(os.path.exists(a))

    def test_undo_newest_first(self):
        first = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        self.move(first)
        second = self.plan(("Travel\\2026-01", [self.put("b.jpg")]))
        self.move(second)
        with self.assertRaises(safety.Refused):
            self.undo(first["run"])
        self.assertTrue((self.lib / "Travel\\2026-01\\a.jpg").exists())
        self.undo(second["run"])
        self.undo(first["run"])
        self.assertEqual(sorted(os.listdir(self.src)), ["a.jpg", "b.jpg"])
        with self.assertRaises(safety.Refused):
            self.undo("20990101-000000-ffff")

    def test_undo_refuses_a_source_folder_now_a_junction(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        os.rename(self.src, self.tmp / "Photos moved")
        decoy = self.tmp / "decoy"
        decoy.mkdir()
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.src), str(decoy)], capture_output=True)
        self.assertEqual(made.returncode, 0, made.stderr)
        with self.assertRaises(safety.Refused):
            self.undo(plan["run"])
        self.assertEqual(list(decoy.iterdir()), [])
        self.assertTrue((self.lib / "Travel\\2026-01\\a.jpg").exists())

    def test_undo_reports_gone_files(self):
        a = self.put("a.jpg")
        b = self.put("b.jpg")
        plan = self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-01", [b]))
        self.move(plan)
        os.rename(self.lib / "Travel\\2026-01\\a.jpg", self.outside / "a.jpg")  # the user took it away
        result = self.undo(plan["run"])
        self.assertEqual(result["restored"], 1)
        self.assertEqual([entry["path"] for entry in result["gone"]], [a])
        self.assertEqual(self.state(plan["run"])["state"], "undone")

    def test_undo_puts_back_a_folder_that_was_removed(self):
        a = self.put("trip\\day 1\\a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        os.rmdir(self.src / "trip\\day 1")
        os.rmdir(self.src / "trip")
        result = self.undo(plan["run"])
        self.assertEqual(result["restored"], 1)
        self.assertTrue(os.path.exists(a))

    def test_undo_already_back_counts_as_restored(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        os.rename(self.lib / "Travel\\2026-01\\a.jpg", a)  # put back by hand
        result = self.undo(plan["run"])
        self.assertEqual((result["restored"], result["pending"], result["gone"]), (1, [], []))
        self.assertFalse(self.lib.exists())

    def test_undo_leaves_folders_holding_other_files(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        mine = self.put("Travel\\2026-01\\mine.jpg", b"user's own", root=self.lib)
        self.undo(plan["run"])
        self.assertEqual(Path(mine).read_bytes(), b"user's own")

    def test_second_batch_merges_and_undo_restores_only_it(self):
        first = self.plan(("Travel\\2026-01", [self.put("IMG_1.jpg", b"first")]))
        self.move(first)
        after_first = helpers.snapshot(self.lib)
        folders_first = self.folders(self.lib)
        same_name = self.put("later\\IMG_1.jpg", b"second batch, same name")
        new = self.put("later\\cat.jpg")
        second = self.plan(("Travel\\2026-01", [same_name]), ("Pets\\2026-03", [new]))
        before_second = helpers.snapshot(self.src)
        result = self.move(second)
        self.assertEqual(result["paths"][0], str(self.lib / "Travel\\2026-01\\IMG_1__2.jpg"))
        self.assertEqual((self.lib / "Travel\\2026-01\\IMG_1.jpg").read_bytes(), b"first")
        self.undo(second["run"])
        self.assertEqual(helpers.snapshot(self.lib), after_first)
        self.assertEqual(self.folders(self.lib), folders_first)
        self.assertEqual(helpers.snapshot(self.src), before_second)
        self.assertEqual([entry["state"] for entry in mover.runs()], ["undone", "moved"])

    def test_unicode_and_long_paths(self):
        names = ["Отпуск 2026 夏\\фото_日本_ü.jpg", "مرحبا\\صورة.HEIC", "emoji 🐈\\猫.jpg"]
        deep = "\\".join(["l" * 120, "o" * 120, "n" * 60])
        paths = [self.put(name) for name in names] + [self.put(deep + "\\long name.jpg")]
        self.assertGreater(len(paths[-1]), 300)
        before = helpers.snapshot(self.src)
        folder = "Ünïcödé 写真\\" + "f" * 150 + "\\" + "g" * 100
        plan = self.plan(*[(folder, [path]) for path in paths])
        result = self.move(plan)
        self.assertEqual(result["moved"], 4, result["stayed"])
        self.assertTrue(all(len(path) > 260 for path in result["paths"].values()))
        self.assertEqual(self.state(plan["run"])["state"], "moved")
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)
        self.assertFalse(self.lib.exists())

    def test_surrogate_name_round_trip(self):
        name = "odd\udc80name.jpg"
        try:
            path = self.put(name, b"lone surrogate in the name")
        except (OSError, UnicodeError):
            self.skipTest("this file system will not take the name")
        before = helpers.snapshot(self.src)
        plan = self.plan(("Travel\\2026-01", [path]))
        self.assertEqual(self.move(plan)["moved"], 1)
        self.undo(plan["run"])
        self.assertEqual(helpers.snapshot(self.src), before)


class FinalReviewUndoTest(MoverCase):
    def test_edited_file_message_says_what_to_do_and_that_works(self):
        older = self.plan(("Travel\\2026-01", [self.put("old.jpg")]))
        self.move(older)
        a = self.put("a.jpg")
        newer = self.plan(("Travel\\2026-01", [a]))
        self.move(newer)
        moved = self.lib / "Travel\\2026-01\\a.jpg"
        with open(moved, "ab") as f:
            f.write(b"edited")
        result = self.undo(newer["run"])
        for reason in (result["pending"][0]["reason"], self.state(newer["run"])["pending"][0]["reason"]):
            self.assertIn("changed in the sorted folder", reason)
            self.assertIn("by hand", reason)
            self.assertIn("run Undo again", reason)
        os.rename(moved, a)  # what the message asks for
        self.undo(newer["run"])
        self.assertEqual(self.state(newer["run"])["state"], "undone")
        self.assertEqual(self.undo(older["run"])["restored"], 1)

    def test_missing_source_folder_message_and_recreating_it_works(self):
        a = self.put("trip\\a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        self.move(plan)
        os.rmdir(self.src / "trip")
        os.rmdir(self.src)
        reason = self.undo(plan["run"])["pending"][0]["reason"]
        self.assertIn(f"create the folder {os.path.dirname(a)} again", reason)
        self.assertIn("run Undo again", reason)
        (self.src / "trip").mkdir(parents=True)
        self.assertEqual(self.undo(plan["run"])["restored"], 1)
        self.assertTrue(os.path.exists(a))

    def pair(self):
        """A still and its video, moved; undo returns the video first."""
        heic = self.put("IMG_2.HEIC")
        mov = self.put("IMG_2.MOV")
        plan = self.plan(("Travel\\2026-01", [heic, mov]))
        self.move(plan)
        return plan, heic, mov

    def test_restored_file_is_not_reported_in_the_sorted_folder_after_a_failed_rename(self):
        plan, heic, mov = self.pair()

        def rename(x, y):  # the video goes back; then the still fails, and so does returning the video
            if os.path.basename(x) == "IMG_2.HEIC" or x == mov:
                raise PermissionError(32, "in use")
            os.rename(x, y)

        result = self.undo(plan["run"], rename=rename)
        moved = str(self.lib / "Travel\\2026-01\\IMG_2.HEIC")
        self.assertEqual(result["restored"], 1)
        self.assertEqual([(e["path"], e["now"]) for e in result["pending"]], [(heic, moved)])
        self.assertEqual([(e["path"], e["now"]) for e in result["split"]], [(mov, mov)])
        self.assertTrue(os.path.exists(mov))
        self.assertEqual([e["path"] for e in self.state(plan["run"])["pending"]], [heic])
        self.assertEqual(self.undo(plan["run"])["restored"], 1)
        self.assertEqual(self.state(plan["run"])["state"], "undone")

    def test_restored_file_not_reported_when_a_folder_cannot_be_made(self):
        plan, heic, mov = self.pair()
        real = mover._Undo._parent

        def parent(work, src):
            return "no folder" if src == heic else real(work, src)

        def rename(x, y):
            if x == mov:
                raise PermissionError(32, "in use")
            os.rename(x, y)

        with mock.patch.object(mover._Undo, "_parent", parent):
            result = self.undo(plan["run"], rename=rename)
        self.assertEqual([e["path"] for e in result["pending"]], [heic])
        self.assertEqual([e["now"] for e in result["split"]], [mov])

    def test_main_path_follows_a_main_file_already_back_while_others_wait(self):
        plan, heic, mov = self.pair()
        os.rename(self.lib / "Travel\\2026-01\\IMG_2.HEIC", heic)  # the main file was put back by hand
        with open(self.lib / "Travel\\2026-01\\IMG_2.MOV", "ab") as f:
            f.write(b"edited")
        result = self.undo(plan["run"])
        self.assertEqual(result["paths"], {0: heic})
        self.assertEqual([e["path"] for e in result["pending"]], [mov])


class MainPathsTest(MoverCase):
    def test_main_paths_follow_the_journal(self):
        a, b = self.put("a.jpg"), self.put("b.jpg")
        self.put("Travel\\2026-01\\a.jpg", b"already there", root=self.lib)
        plan = self.plan(("Travel\\2026-01", [a]), ("Travel\\2026-01", [b]))
        with self.assertRaises(KeyboardInterrupt):
            self.move(plan, rename=counting(1))
        mover.recover()
        self.assertEqual(mover.main_paths(plan["run"]),
                         {0: str(self.lib / "Travel\\2026-01\\a__2.jpg"), 1: b})
        self.undo(plan["run"])
        self.assertEqual(mover.main_paths(plan["run"]), {0: a, 1: b})
        self.assertEqual(mover.main_paths("20990101-000000-ffff"), {})


class RunsCacheTest(MoverCase):
    def fresh(self):
        """runs() as it would be with nothing remembered."""
        with mock.patch.object(mover, "_history", {}):
            return mover.runs()

    def finished(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]), ("Travel\\2026-01", [self.put("b.jpg")]))
        self.move(plan)
        return plan

    def test_matches_a_full_read_after_every_append(self):
        plan = self.finished()
        self.undo(plan["run"])
        path = self.journal(plan["run"])
        data = path.read_bytes()
        path.write_bytes(b"")
        cuts = sorted({i + d for i, c in enumerate(data) if c == 10 for d in (-7, 0, 1)} | {len(data)})
        last = 0
        for cut in cuts:  # whole lines, lines still being written, and lines without their newline yet
            with open(path, "ab") as f:
                f.write(data[last:cut])
            last = cut
            self.assertEqual(mover.runs(), self.fresh(), cut)
        self.assertEqual(self.state(plan["run"])["state"], "undone")
        self.assertEqual(self.state(plan["run"])["moved"], 2)

    def test_only_new_lines_are_parsed(self):
        plan = self.finished()
        mover.runs()
        with mock.patch.object(mover.json, "loads", wraps=json.loads) as loads:
            mover.runs()
            self.assertEqual(loads.call_count, 0)
            with open(self.journal(plan["run"]), "ab") as f:
                f.write(b'{"t":"tidy"}\n')
            mover.runs()
            self.assertEqual(loads.call_count, 1)

    def test_a_replaced_shortened_or_removed_journal_is_read_afresh(self):
        plan = self.finished()
        mover.runs()
        path = self.journal(plan["run"])
        data = path.read_bytes()
        lines = data.split(b"\n")
        path.write_bytes(b"\n".join(lines[:3]) + b"\n")  # shorter
        self.assertEqual(mover.runs(), self.fresh())
        path.write_bytes(data.replace(b"Travel", b"Tr4vel") + b'{"t":"tidy"}\n')  # longer, other contents
        self.assertEqual(mover.runs(), self.fresh())
        os.rename(path, self.outside / "gone.jsonl")
        self.assertEqual(mover.runs(), [])

    def test_what_is_returned_does_not_change_later(self):
        plan = self.finished()
        first = mover.runs()
        with open(self.journal(plan["run"]), "ab") as f:
            f.write(b'{"t":"stay","item":0,"path":"x","reason":"y"}\n')
        self.assertEqual(mover.runs()[0]["stayed"], [{"path": "x", "reason": "y"}])
        self.assertEqual(first[0]["stayed"], [])

    def test_items_moved_are_counted_apart_from_files(self):
        heic, mov, a = self.put("IMG_2.HEIC"), self.put("IMG_2.MOV"), self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [heic, mov]), ("Travel\\2026-01", [a]))
        self.move(plan)
        self.assertEqual((self.state(plan["run"])["moved"], self.state(plan["run"])["items"]), (3, 2))
        self.undo(plan["run"])
        self.assertEqual((self.state(plan["run"])["moved"], self.state(plan["run"])["items"]), (3, 2))


class LockTest(MoverCase):
    def test_second_move_while_locked_is_busy(self):
        a = self.put("a.jpg")
        plan = self.plan(("Travel\\2026-01", [a]))
        with mover.lock():
            with self.assertRaises(mover.Busy) as caught:
                self.move(plan)
            self.assertEqual(str(caught.exception), "A move or undo is already running.")
            with self.assertRaises(mover.Busy):
                self.undo(plan["run"])
            with self.assertRaises(mover.Busy):
                mover.recover()
            mover.runs()  # reading the history never waits
        self.assertTrue(os.path.exists(a))
        self.assertFalse(self.journal(plan["run"]).exists())

        # A second thread while a move is running.
        started, release, errors = threading.Event(), threading.Event(), []

        def slow(x, y):
            started.set()
            release.wait(30)
            os.rename(x, y)

        worker = threading.Thread(target=lambda: self.move(plan, rename=slow))
        worker.start()
        try:
            self.assertTrue(started.wait(30))
            try:
                self.move(self.plan(("Travel\\2026-01", [self.put("b.jpg")])))
            except mover.Busy as busy:
                errors.append(busy)
        finally:
            release.set()
            worker.join(30)
        self.assertEqual(len(errors), 1)

    def test_lock_held_by_another_process(self):
        child = self.tmp / "hold.py"
        child.write_text(textwrap.dedent(f"""
            import sys, time
            sys.path.insert(0, {str(SCRIPTS)!r})
            import mover
            with mover.lock():
                print("locked", flush=True)
                time.sleep(120)
        """), encoding="utf-8")
        process = subprocess.Popen([sys.executable, "-B", str(child)], stdout=subprocess.PIPE,
                                   env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.assertEqual(process.stdout.readline().strip(), b"locked")
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]))
        with self.assertRaises(mover.Busy):
            self.move(plan)
        process.kill()
        process.wait(30)
        process.stdout.close()
        # Windows frees a dead process's file locks soon, but not always at once.
        deadline = time.monotonic() + 10
        while True:
            try:
                result = self.move(plan)
                break
            except mover.Busy:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        self.assertEqual(result["moved"], 1)


class ProgressTest(MoverCase):
    def test_progress_counts_items(self):
        plan = self.plan(("Travel\\2026-01", [self.put("a.jpg")]), ("Travel\\2026-01", [self.put("b.jpg")]))
        seen = []
        self.move(plan, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen[-1], (2, 2))
        seen.clear()
        self.undo(plan["run"], progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen[-1], (2, 2))
