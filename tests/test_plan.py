import copy
import ctypes
import os
import shutil
from pathlib import Path
from unittest import mock

import common
import library
import plan
import safety
from tests import helpers

CATS = common.load(common.ROOT / "categories.json")
NO_EXIF = {"taken": None, "lens": None, "make": None, "model": None}
OFFLINE = 0x1000


def set_offline(path):
    kernel32 = ctypes.windll.kernel32
    if not kernel32.SetFileAttributesW(str(path), kernel32.GetFileAttributesW(str(path)) | OFFLINE):
        raise OSError(f"could not set attributes on {path}")


class IndexTest(helpers.TempCase):
    def setUp(self):
        super().setUp()
        self.lib = self.tmp / "sorted"
        helpers.make_photo(self.lib / "Pets" / "2026-03" / "a.jpg", (10, 20, 30), noise_seed=1)
        helpers.make_photo(self.lib / "Food" / "Unknown date" / "b.jpg", (200, 20, 30), noise_seed=2)

    def index(self, **options):
        return library.index(str(self.lib), roots=[], **options)

    def test_index_reuses_cache_without_reading(self):
        first = self.index()
        self.assertEqual([Path(e["path"]).name for e in first], ["b.jpg", "a.jpg"])
        for entry in first:
            self.assertEqual(set(entry), {"path", "sha256", "bytes", "mtime_ns", "phash", "kind"})
            self.assertEqual(entry["kind"], "photo")
            self.assertEqual(len(entry["phash"]), 16)
        self.assertEqual(len(list((common.data_root() / "library").glob("*.json"))), 1)
        read = []
        with mock.patch.object(library, "_read_entry", side_effect=lambda p, st: read.append(p)):
            self.assertEqual(self.index(), first)
        self.assertEqual(read, [])

    def test_changed_file_is_read_again_and_gone_file_dropped(self):
        self.index()
        changed = self.lib / "Pets" / "2026-03" / "a.jpg"
        helpers.make_photo(changed, (90, 90, 90), noise_seed=9)
        os.remove(self.lib / "Food" / "Unknown date" / "b.jpg")  # a generated test file
        real, read = library._read_entry, []
        with mock.patch.object(library, "_read_entry", side_effect=lambda p, st: read.append(p) or real(p, st)):
            entries = self.index()
        self.assertEqual(read, [str(changed)])
        self.assertEqual([e["path"] for e in entries], [str(changed)])

    def test_unreadable_file_skipped_without_aborting(self):
        real = library._read_entry

        def reader(path, st):
            if path.endswith("b.jpg"):
                raise OSError(362, "cloud provider failed")
            return real(path, st)

        progress = []
        with mock.patch.object(library, "_read_entry", side_effect=reader):
            entries = self.index(progress=lambda done, total: progress.append((done, total)))
        self.assertEqual([Path(e["path"]).name for e in entries], ["a.jpg"])
        self.assertEqual(progress[-1], (2, 2))

    def test_online_only_never_opened_but_cached_entry_kept(self):
        first = self.index()
        set_offline(self.lib / "Pets" / "2026-03" / "a.jpg")
        fresh = helpers.make_photo(self.lib / "new.jpg", (1, 2, 3), noise_seed=4)
        set_offline(fresh)
        read = []
        with mock.patch.object(library, "_read_entry", side_effect=lambda p, st: read.append(p)):
            entries = self.index()
        self.assertEqual((entries, read), (first, []))

    def test_missing_library_is_empty(self):
        self.assertEqual(library.index(str(self.tmp / "not yet"), roots=[]), [])
        self.assertFalse((self.tmp / "not yet").exists())

    def test_video_has_no_phash_and_damaged_photo_keeps_sha(self):
        (self.lib / "clip.mp4").write_bytes(b"not really a video")
        (self.lib / "broken.jpg").write_bytes(b"not really a photo")
        entries = {Path(e["path"]).name: e for e in self.index()}
        self.assertEqual((entries["clip.mp4"]["kind"], entries["clip.mp4"]["phash"]), ("video", None))
        self.assertEqual(entries["broken.jpg"]["phash"], None)
        self.assertEqual(len(entries["broken.jpg"]["sha256"]), 64)


def record(number, path, kind="photo", taken=None, error=None, companion_of=None, sidecars=(), **extra):
    return {"id": number, "path": str(path), "name": os.path.basename(str(path)),
            "ext": os.path.splitext(str(path))[1].casefold(), "kind": kind, "bytes": 100 + number,
            "mtime_ns": 1000 + number, "sha256": f"sha{number}", "w": 640, "h": 480, "duration": 0.0,
            "phash": "f0f0f0f0f0f0f0f0", "sharpness": 1.0, "exif": dict(NO_EXIF, taken=taken),
            "creation_time": None, "sidecar_taken": None, "sidecars": list(sidecars),
            "companion_of": companion_of, "error": error, **extra}


def lab(key, unsure=False):
    return {"key": key, "unsure": unsure, "score": 0.9}


class PlanCase(helpers.TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "src"
        self.lib = self.tmp / "sorted"
        self.src.mkdir()

    def build(self, records, labels, groups=(), blurry=(), lookalikes=None, skipped=()):
        scan_result = {"files": records, "skipped": list(skipped), "online_only": 0}
        return plan.build("20261127-120000-abcd", str(self.src), str(self.lib), scan_result, labels,
                          list(groups), set(blurry), CATS, lookalikes or {})

    def items(self, built):
        return {item["id"]: item for item in built["items"]}


class BuildTest(PlanCase):
    def test_plan_paths_category_month_unknown_review(self):
        s = self.src
        records = [record(0, s / "a.jpg", taken="2026:03:14 10:00:00"),
                   record(1, s / "b.jpg"),
                   record(2, s / "c.jpg", taken="2026:03:14 10:00:00"),
                   record(3, s / "d.jpg", taken="2026:04:01 09:00:00"),
                   record(4, s / "e.jpg", taken="2025:12:31 23:00:00"),
                   record(5, s / "f.mp4", kind="video")]
        labels = {"0": lab("people"), "1": lab("travel", unsure=True), "2": lab("people"),
                  "3": lab("travel"), "4": lab("food"), "5": lab("vclips")}
        groups = [{"type": "exact", "keep": 0, "keep_path": str(s / "a.jpg"), "dupes": [2]},
                  {"type": "similar", "keep": None, "keep_path": str(self.lib / "x.jpg"), "dupes": [3]}]
        built = self.build(records, labels, groups, blurry={4, 2}, lookalikes={1: str(self.lib / "y.jpg")})
        self.assertEqual((built["run"], built["source"], built["library"]),
                         ("20261127-120000-abcd", str(self.src), str(self.lib)))
        items = self.items(built)
        self.assertEqual(sorted(items), [0, 1, 2, 3, 4, 5])
        expect = {0: ("People and family\\2026-03", "2026-03", "category", None, None),
                  1: ("Travel and nature\\Unknown date", "Unknown date", "category", None, None),
                  2: (plan.REVIEW["_duplicates"], "2026-03", "exact", str(s / "a.jpg"), 0),
                  3: (plan.REVIEW["_duplicates"], "2026-04", "similar", str(self.lib / "x.jpg"), None),
                  4: (plan.REVIEW["_blurry"], "2025-12", "blurry", None, None),
                  5: ("Everyday clips\\Unknown date", "Unknown date", "category", None, None)}
        for number, (folder, month, reason, kept, kept_id) in expect.items():
            item = items[number]
            self.assertEqual((item["folder"], item["month"], item["reason"], item["kept"], item["kept_id"]),
                             (folder, month, reason, kept, kept_id), number)
            self.assertEqual(item["category"], labels[str(number)]["key"])
        self.assertEqual(plan.REVIEW, {"_duplicates": r"_Review\duplicates", "_blurry": r"_Review\blurry"})
        self.assertTrue(items[1]["unsure"])
        self.assertEqual(items[1]["lookalike"], str(self.lib / "y.jpg"))
        self.assertIsNone(items[0]["lookalike"])
        self.assertEqual(items[0]["files"], [{"src": str(s / "a.jpg"), "bytes": 100, "mtime_ns": 1000,
                                              "role": "main"}])
        self.assertEqual(set(items[0]), {"id", "files", "folder", "month", "category", "reason", "unsure",
                                         "kept", "kept_id", "lookalike"})
        self.assertEqual(plan.summary(built), {
            "folders": {"People and family": {"2026-03": 1}, "Travel and nature": {"Unknown date": 1},
                        "Everyday clips": {"Unknown date": 1},
                        plan.REVIEW["_duplicates"]: {"2026-03": 1, "2026-04": 1},
                        plan.REVIEW["_blurry"]: {"2025-12": 1}},
            "exact": 1, "similar": 1, "blurry": 1, "unsure": 1, "left": 0})

    def test_card_keys(self):
        s = self.src
        records = [record(0, s / "a.jpg"), record(1, s / "b.jpg"), record(2, s / "c.jpg"),
                   record(3, s / "d.jpg", error="damaged")]
        labels = {"0": lab("pets"), "1": lab("pets"), "2": lab("food"), "3": lab("screenshots")}
        groups = [{"type": "exact", "keep": 0, "keep_path": str(s / "a.jpg"), "dupes": [1]}]
        built = self.build(records, labels, groups, blurry={2})
        self.assertEqual(plan.card_keys(built), {"0": "pets", "1": "_duplicates", "2": "_blurry"})

    def test_companion_and_sidecar_follow_photo(self):
        s = self.src
        json_path = s / "IMG_1.HEIC.json"
        json_path.write_text("{}", encoding="utf-8")
        mov_json = s / "IMG_1.MOV.json"
        mov_json.write_text("{ }", encoding="utf-8")
        records = [record(0, s / "IMG_1.HEIC", sidecars=[str(json_path)]),
                   record(1, s / "IMG_1.MOV", kind="video", companion_of=0, sidecars=[str(mov_json)])]
        built = self.build(records, {"0": lab("pets")})
        items = self.items(built)
        self.assertEqual(list(items), [0])
        st, mov_st = os.stat(json_path), os.stat(mov_json)
        self.assertEqual(items[0]["files"], [
            {"src": str(s / "IMG_1.HEIC"), "bytes": 100, "mtime_ns": 1000, "role": "main"},
            {"src": str(json_path), "bytes": st.st_size, "mtime_ns": st.st_mtime_ns, "role": "sidecar"},
            {"src": str(s / "IMG_1.MOV"), "bytes": 101, "mtime_ns": 1001, "role": "companion"},
            {"src": str(mov_json), "bytes": mov_st.st_size, "mtime_ns": mov_st.st_mtime_ns, "role": "sidecar"}])
        self.assertEqual(items[0]["folder"], "Pets and animals\\Unknown date")

    def test_sidecar_gone_since_scan_leaves_the_whole_unit(self):
        s = self.src
        records = [record(0, s / "IMG_1.HEIC", sidecars=[str(s / "IMG_1.HEIC.json")]),
                   record(1, s / "IMG_1.MOV", kind="video", companion_of=0)]
        built = self.build(records, {"0": lab("pets")})
        self.assertEqual(built["items"], [])
        self.assertEqual(built["left"], [
            {"path": str(s / "IMG_1.HEIC"), "reason": "changed since the scan"},
            {"path": str(s / "IMG_1.HEIC.json"), "reason": "changed since the scan"},
            {"path": str(s / "IMG_1.MOV"), "reason": "changed since the scan"}])

    def test_error_file_left_in_place(self):
        s = self.src
        records = [record(0, s / "bad.jpg", error="damaged"),
                   record(1, s / "bad.mov", kind="video", companion_of=0),
                   record(2, s / "good.jpg"),
                   record(3, s / "bad copy.jpg", error="damaged", sha256="sha2"),
                   record(4, s / "fine.jpg")]
        labels = {"0": lab("screenshots"), "2": lab("pets"), "3": lab("screenshots"), "4": lab("pets")}
        groups = [{"type": "exact", "keep": 2, "keep_path": str(s / "good.jpg"), "dupes": [3]}]
        skipped = [{"path": str(s / "tiny.png"), "reason": "tiny image"}]
        built = self.build(records, labels, groups, blurry={0}, skipped=skipped)
        items = self.items(built)
        self.assertEqual(sorted(items), [2, 3, 4])
        self.assertEqual((items[3]["folder"], items[3]["reason"]), (plan.REVIEW["_duplicates"], "exact"))
        self.assertEqual(built["left"], [
            {"path": str(s / "bad.jpg"), "reason": "couldn't open"},
            {"path": str(s / "bad.mov"), "reason": "couldn't open"},
            {"path": str(s / "tiny.png"), "reason": "tiny image"}])
        self.assertEqual(plan.summary(built)["left"], 3)

    def test_precedence_exact_then_similar_then_blurry(self):
        s = self.src
        records = [record(n, s / f"{n}.jpg") for n in range(5)]
        labels = {str(n): lab("pets") for n in range(5)}
        groups = [{"type": "similar", "keep": 0, "keep_path": str(s / "0.jpg"), "dupes": [1, 2]},
                  {"type": "exact", "keep": 3, "keep_path": str(s / "3.jpg"), "dupes": [1]}]
        items = self.items(self.build(records, labels, groups, blurry={1, 2, 4}))
        self.assertEqual([items[n]["reason"] for n in range(5)],
                         ["category", "exact", "similar", "category", "blurry"])
        self.assertEqual(items[1]["kept_id"], 3)


class KeptCopyTest(PlanCase):
    def test_exact_keeper_is_never_similar_or_blurry(self):
        s = self.src
        records = [record(n, s / f"{n}.jpg") for n in range(5)]
        labels = {str(n): lab("pets") for n in range(5)}
        groups = [{"type": "exact", "keep": 0, "keep_path": str(s / "0.jpg"), "dupes": [1]},
                  {"type": "exact", "keep": 3, "keep_path": str(s / "3.jpg"), "dupes": [4]},
                  {"type": "similar", "keep": 2, "keep_path": str(s / "2.jpg"), "dupes": [0]}]
        items = self.items(self.build(records, labels, groups, blurry={3}))
        self.assertEqual([items[n]["reason"] for n in range(5)], ["category", "exact", "category", "category", "exact"])
        self.assertEqual((items[0]["kept"], items[0]["kept_id"]), (None, None))


class ReassignTest(PlanCase):
    def test_kept_copy_cannot_be_set_aside_while_its_copies_are(self):
        s = self.src
        records = [record(0, s / "a.jpg"), record(1, s / "b.jpg"), record(2, s / "c.jpg"), record(3, s / "d.jpg")]
        labels = {str(n): lab("pets") for n in range(4)}
        groups = [{"type": "exact", "keep": 0, "keep_path": str(s / "a.jpg"), "dupes": [1]},
                  {"type": "similar", "keep": 0, "keep_path": str(s / "a.jpg"), "dupes": [2]}]
        built = self.build(records, labels, groups)
        for target in plan.REVIEW:
            with self.assertRaisesRegex(safety.Refused, "2 files"):
                plan.reassign(built, 0, target, CATS)
        self.assertEqual(self.items(plan.reassign(built, 0, "food", CATS))[0]["folder"], "Food and drinks\\Unknown date")
        back = plan.reassign(plan.reassign(built, 1, "pets", CATS), 2, "pets", CATS)
        self.assertEqual(self.items(plan.reassign(back, 0, "_blurry", CATS))[0]["folder"], plan.REVIEW["_blurry"])
        one_back = plan.reassign(built, 1, "pets", CATS)
        with self.assertRaisesRegex(safety.Refused, "1 file "):
            plan.reassign(one_back, 0, "_duplicates", CATS)


    def setUp(self):
        super().setUp()
        s = self.src
        records = [record(0, s / "a.jpg", taken="2026:03:14 10:00:00"), record(1, s / "b.jpg", taken="2026:03:14 10:00:00"),
                   record(2, s / "c.mp4", kind="video")]
        labels = {"0": lab("pets"), "1": lab("pets", unsure=True), "2": lab("vclips")}
        groups = [{"type": "exact", "keep": 0, "keep_path": str(s / "a.jpg"), "dupes": [1]}]
        self.plan = self.build(records, labels, groups)

    def test_reassign_set_aside_back_to_folder_and_wrong_kind_refused(self):
        before = copy.deepcopy(self.plan)
        moved = plan.reassign(self.plan, 1, "food", CATS)
        self.assertEqual(self.plan, before)  # the plan given is left as it was
        item = self.items(moved)[1]
        self.assertEqual((item["folder"], item["category"], item["reason"], item["kept"], item["kept_id"],
                          item["unsure"]), ("Food and drinks\\2026-03", "food", "moved by you", None, None, False))
        aside = self.items(plan.reassign(moved, 0, "_blurry", CATS))[0]
        self.assertEqual((aside["folder"], aside["reason"], aside["category"]),
                         (plan.REVIEW["_blurry"], "moved by you", "pets"))
        video = self.items(plan.reassign(moved, 2, "_duplicates", CATS))[2]
        self.assertEqual(video["folder"], plan.REVIEW["_duplicates"])
        for item_id, target in ((0, "vclips"), (2, "pets"), (2, "_blurry"), (0, "nope"), (9, "food")):
            with self.assertRaises(safety.Refused, msg=(item_id, target)):
                plan.reassign(moved, item_id, target, CATS)
        self.assertEqual(plan.summary(moved)["unsure"], 0)
