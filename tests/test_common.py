import contextlib
import json
import msvcrt
import os
import subprocess
import threading
import time
from unittest import mock

import common
from tests.helpers import TempCase


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def device_spellings(path):
    """path written behind the \\\\?\\ and \\\\.\\ prefixes, with either slash or a mix."""
    back, forward = str(path), path.as_posix()
    return [f"\\\\?\\{back}", f"\\\\.\\{back}", f"//?/{forward}", f"//./{forward}",
            f"\\/?\\{back}", f"/\\.\\{back}"]


class DataFolderTest(TempCase):
    def default_environment(self):
        """No PHOTOSORTER_DATA, and a scratch LOCALAPPDATA so the real one is never used."""
        env = mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.tmp / "local")})
        env.start()
        self.addCleanup(env.stop)
        del os.environ["PHOTOSORTER_DATA"]
        return self.tmp / "local" / "PhotoSorter"

    def assert_not_test_data(self, *values):
        for value in values:
            with self.subTest(value=value), mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(value)}):
                self.assertFalse(common.is_test_data())

    def assert_refused(self, *values):
        """data_root() raises without creating anything, and the value is not test data."""
        self.default_environment()
        for value in values:
            with self.subTest(value=value), mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(value)}):
                with mock.patch("pathlib.Path.mkdir") as mkdir:
                    with self.assertRaises(ValueError):
                        common.data_root()
                    mkdir.assert_not_called()
                self.assertFalse(common.is_test_data())

    def fake_project(self):
        """Stand tmp/home/project in for the project folder."""
        project = self.tmp / "home" / "project"
        project.mkdir(parents=True)
        patch = mock.patch.object(common, "ROOT", project)
        patch.start()
        self.addCleanup(patch.stop)
        return project

    def test_data_root_uses_env(self):
        self.assertEqual(common.data_root(), self.tmp / "data")
        self.assertTrue((self.tmp / "data").is_dir())
        self.assertTrue(common.is_test_data())

    def test_data_root_defaults_to_local_appdata(self):
        default = self.default_environment()
        self.assertFalse(common.is_test_data())
        self.assertFalse(default.exists())
        self.assertEqual(common.data_root(), default)
        self.assertTrue(default.is_dir())

    def test_data_root_refuses_blank_or_relative(self):
        with contextlib.chdir(self.tmp):
            self.assert_refused("", "   ", "data", ".", "..\\data", "C:data", "\\data")

    def test_data_root_refuses_drive_root(self):
        # Q: stands for a drive that does not hold the project.
        self.assert_refused("Q:\\", self.tmp.anchor, self.tmp.anchor.lower())

    def test_data_root_refuses_project_folder_and_its_parents(self):
        project = common.ROOT
        self.assert_refused(project, str(project).upper() + "\\", project.parent, project / "scripts" / "..")

    def test_data_root_refuses_junction_to_folder_holding_project(self):
        self.fake_project()
        junction(self.tmp / "alias", self.tmp / "home")
        self.assert_refused(self.tmp / "alias", self.tmp / "alias" / "project")

    def test_data_root_refuses_folder_inside_project(self):
        project = common.ROOT
        self.assert_refused(project / "data", str(project / "scripts" / "new").upper())

    def test_data_root_refuses_junctions_into_and_out_of_project(self):
        project = self.fake_project()
        (project / "inner").mkdir()
        (self.tmp / "elsewhere").mkdir()
        junction(self.tmp / "alias", project / "inner")
        junction(project / "link", self.tmp / "elsewhere")
        self.assert_refused(self.tmp / "alias", self.tmp / "alias" / "new", project / "link")

    def test_data_root_refuses_device_spellings_of_project(self):
        project = common.ROOT
        self.assert_refused(*device_spellings(project), *device_spellings(project.parent),
                            *device_spellings(project / "data"))

    def test_data_root_refuses_device_spellings_of_default(self):
        default = self.tmp / "local" / "PhotoSorter"
        self.assert_refused(*device_spellings(default), *device_spellings(default / "sub"))

    def test_device_spellings_of_default_are_not_test_data(self):
        default = self.default_environment()
        self.assert_not_test_data(*device_spellings(default), *device_spellings(default / "sub"))

    def test_data_root_refuses_admin_share_without_opening_it(self):
        share = "\\\\localhost\\C$\\photosorter-data"
        with mock.patch("os.path.realpath", side_effect=AssertionError("the share would be opened")):
            self.assert_refused(share, share.replace("\\", "/"))

    def test_data_root_refuses_folder_that_resolves_off_the_local_drives(self):
        # As a mapped network drive, or a volume without a drive letter, would resolve.
        resolved = {str(self.tmp / "mapped"): "\\\\server\\share\\data",
                    str(self.tmp / "volume"): "\\\\?\\Volume{00000000-0000-0000-0000-000000000000}\\data"}
        with mock.patch("os.path.realpath", side_effect=lambda path: resolved[str(path)]):
            self.assert_refused(*resolved)

    def test_data_root_accepts_folder_beside_project(self):
        self.fake_project()
        beside = self.tmp / "home" / "project-data"
        with mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(beside)}):
            self.assertEqual(common.data_root(), beside)

    def test_default_spelled_differently_is_not_test_data(self):
        default = self.default_environment()
        self.assert_not_test_data(str(default).upper() + "\\", default / "sub" / "..")
        self.assertFalse(default.exists())

    def test_inside_default_is_not_test_data(self):
        default = self.default_environment()
        self.assert_not_test_data(default / "sub", str(default / "Sub" / "deeper").upper())
        self.assertFalse(default.exists())

    def test_junction_into_default_is_not_test_data(self):
        default = self.default_environment()
        default.mkdir(parents=True)
        junction(self.tmp / "alias", default)
        self.assert_not_test_data(self.tmp / "alias", self.tmp / "alias" / "sub")

    def test_default_behind_a_junction_is_not_test_data(self):
        default = self.default_environment()
        default.parent.mkdir()
        junction(self.tmp / "linked", default.parent)
        os.environ["LOCALAPPDATA"] = str(self.tmp / "linked")
        self.assert_not_test_data(default, default / "sub")

    def test_folder_beside_default_is_test_data(self):
        default = self.default_environment()
        os.environ["PHOTOSORTER_DATA"] = f"{default}-test"
        self.assertTrue(common.is_test_data())


class JsonTest(TempCase):
    def release_soon(self, release):
        timer = threading.Timer(0.3, release)
        timer.start()
        self.addCleanup(timer.join)

    def lock(self, path):
        """Lock the file's bytes, so that reading it raises PermissionError. Returns the unlock."""
        holder = open(path, "r+b")
        size = os.path.getsize(path)
        msvcrt.locking(holder.fileno(), msvcrt.LK_NBLCK, size)

        def unlock():
            if not holder.closed:
                holder.seek(0)
                msvcrt.locking(holder.fileno(), msvcrt.LK_UNLCK, size)
                holder.close()

        self.addCleanup(unlock)
        return unlock

    @contextlib.contextmanager
    def assert_gives_up(self):
        """The block raises PermissionError, but only after waiting about 2 seconds."""
        started = time.monotonic()
        with self.assertRaises(PermissionError):
            yield
        waited = time.monotonic() - started
        self.assertTrue(1.5 < waited < 10, f"waited {waited:.2f}s")

    def test_load_returns_default_when_missing(self):
        self.assertIsNone(common.load(self.tmp / "missing.json"))
        self.assertEqual(common.load(self.tmp / "missing.json", []), [])

    def test_load_waits_for_a_locked_file(self):
        path = self.tmp / "x.json"
        common.save(path, [1])
        self.release_soon(self.lock(path))
        self.assertEqual(common.load(path), [1])

    def test_load_gives_up_on_a_locked_file(self):
        path = self.tmp / "x.json"
        common.save(path, [1])
        self.lock(path)
        with self.assert_gives_up():
            common.load(path, default=[])

    def test_save_is_atomic_and_utf8(self):
        path = self.tmp / "new folder" / "x.json"
        common.save(path, {"emoji": "🐶"})
        self.assertEqual(common.load(path), {"emoji": "🐶"})
        self.assertIn("🐶".encode("utf-8"), path.read_bytes())
        self.assertEqual(os.listdir(path.parent), ["x.json"])

    def test_save_waits_for_a_reader_to_close_the_target(self):
        path = self.tmp / "x.json"
        common.save(path, {"old": 1})
        reader = open(path, "rb")
        self.addCleanup(reader.close)
        self.release_soon(reader.close)
        common.save(path, {"new": 2})
        self.assertEqual(common.load(path), {"new": 2})
        self.assertEqual(os.listdir(self.tmp), ["x.json"])

    def test_save_gives_up_on_a_held_target(self):
        path = self.tmp / "x.json"
        common.save(path, {"old": 1})
        with open(path, "rb"), self.assert_gives_up():
            common.save(path, {"new": 2})
        self.assertEqual(common.load(path), {"old": 1})
        self.assertEqual(os.listdir(self.tmp), ["x.json"])

    def test_save_replaces_only_after_syncing_a_tmp_file(self):
        path = self.tmp / "x.json"
        steps = []
        real_fsync, real_replace = os.fsync, os.replace

        def fsync(fd):
            steps.append("fsync")
            real_fsync(fd)

        def replace(src, dst):
            steps.append(("replace", os.fspath(src), os.fspath(dst), common.load(src)))
            real_replace(src, dst)

        with mock.patch("os.fsync", fsync), mock.patch("os.replace", replace):
            common.save(path, [1])
        self.assertEqual(steps, ["fsync", ("replace", f"{path}.tmp", str(path), [1])])

    def test_save_keeps_unpaired_surrogates(self):
        # Windows file names may hold half of a surrogate pair; one such name must not stop a save.
        path = self.tmp / "x.json"
        common.save(path, {"name": "a\\\udc80.jpg"})
        self.assertEqual(common.load(path), {"name": "a\\\udc80.jpg"})

    def test_failed_save_keeps_old_file(self):
        path = self.tmp / "x.json"
        common.save(path, {"old": 1})
        with self.assertRaises(TypeError):
            common.save(path, {"new": 2, "bad": object()})
        self.assertEqual(common.load(path), {"old": 1})
        self.assertEqual(os.listdir(self.tmp), ["x.json"])


class CategoriesTest(TempCase):
    def test_categories_prefers_data_copy(self):
        shipped = json.loads((common.ROOT / "categories.json").read_text(encoding="utf-8"))
        self.assertEqual(common.categories(), shipped)
        own = [{"key": "only", "kind": "photo", "label": "Only", "emoji": "🐶"}]
        common.save(common.data_root() / "categories.json", own)
        self.assertEqual(common.categories(), own)


class WipeTest(TempCase):
    def make_file(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "keep.txt").write_text("keep", encoding="utf-8")
        return folder / "keep.txt"

    def assert_refused(self, *paths):
        for path in paths:
            with self.subTest(path=path), self.assertRaises(ValueError):
                common.wipe(path)

    def test_wipe_removes_scratch_folders(self):
        for name in ("current", "peek"):
            with self.subTest(name=name):
                folder = common.data_root() / name
                self.make_file(folder / "thumbs")
                self.make_file(folder / "mini")
                common.wipe(folder / "thumbs")
                self.assertEqual(os.listdir(folder), ["mini"])
                common.wipe(folder)
                self.assertFalse(folder.exists())
                common.wipe(folder)  # already gone: nothing to do
        self.assertTrue(common.data_root().is_dir())

    def test_wipe_ignores_case(self):
        root = common.data_root()
        self.make_file(root / "Current")
        self.make_file(root / "peek")
        common.wipe(root / "current")
        common.wipe(root / "PEEK")
        self.assertEqual(os.listdir(root), [])

    def test_wipe_refuses_other_folders_in_data_root(self):
        root = common.data_root()
        kept = [self.make_file(root / name) for name in ("thumbs", "library", "current-old", "peeking")]
        common.save(root / "categories.json", [])
        (root / "current").mkdir()
        self.assert_refused(*(file.parent for file in kept), root / "categories.json",
                            root / "current" / "..", root / "current" / ".." / "library", root / "new")
        for file in [*kept, root / "categories.json"]:
            self.assertTrue(file.exists(), file)

    def test_wipe_refuses_outside_data_root(self):
        root = common.data_root()
        outside = self.make_file(self.tmp / "photos")
        lookalike = self.make_file(self.tmp / "data-other" / "current")
        self.assert_refused(outside.parent, lookalike.parent, root / ".." / "photos", self.tmp)
        self.assertTrue(outside.exists())
        self.assertTrue(lookalike.exists())

    def test_wipe_refuses_journal_and_root(self):
        root = common.data_root()
        entry = self.make_file(root / "journal" / "run")
        (root / "current").mkdir()
        self.assert_refused(root, root / "current" / "..", root / "journal", root / "JOURNAL",
                            root / "journal.", entry.parent, root / "current" / ".." / "journal")
        self.assertTrue(entry.exists())

    def test_wipe_refuses_scratch_junction_to_photos(self):
        root = common.data_root()
        photo = self.make_file(self.tmp / "photos" / "holiday")
        for name in ("current", "peek"):
            junction(root / name, self.tmp / "photos")
            self.assert_refused(root / name, root / name / "holiday")
        self.assertTrue(photo.exists())

    def test_wipe_refuses_scratch_junction_to_journal(self):
        root = common.data_root()
        entry = self.make_file(root / "journal" / "run")
        junction(root / "current", root / "journal")
        self.assert_refused(root / "current", root / "current" / "run")
        self.assertTrue(entry.exists())

    def test_wipe_refuses_scratch_junction_to_another_data_folder(self):
        root = common.data_root()
        entry = self.make_file(root / "library")
        junction(root / "peek", root / "library")
        self.assert_refused(root / "peek")
        self.assertTrue(entry.exists())

    def test_wipe_refuses_journal_junction_into_scratch_folder(self):
        root = common.data_root()
        entry = self.make_file(root / "current" / "store" / "run")
        other = self.make_file(root / "current" / "other")
        junction(root / "journal", root / "current" / "store")
        self.assert_refused(root / "current", root / "current" / "store", entry.parent,
                            root / "journal", root / "journal" / "run")
        self.assertTrue(entry.exists())
        self.assertTrue(other.exists())
        common.wipe(other.parent)  # a neighbour that does not touch the journal
        self.assertFalse(other.exists())
        self.assertTrue(entry.exists())

    def test_wipe_does_not_follow_junctions(self):
        root = common.data_root()
        outside = self.make_file(self.tmp / "photos")
        entry = self.make_file(root / "journal")
        (root / "current").mkdir()
        junction(root / "current" / "photos", outside.parent)
        junction(root / "current" / "journal", entry.parent)
        common.wipe(root / "current")
        self.assertFalse((root / "current").exists())
        self.assertTrue(outside.exists())
        self.assertTrue(entry.exists())
