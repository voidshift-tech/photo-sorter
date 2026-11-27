import ctypes
import io
import os
import shutil
import string
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import common
import safety
from safety import Found, Refused, Skip, Skipped
from tests.helpers import TempCase

HIDDEN, SYSTEM = 0x2, 0x4


def junction(link, target):
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def touch(path, size=10) -> Path:
    """A stand-in media file. walk never reads contents, so any bytes will do."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    return path


def set_attributes(path, bits):
    kernel32 = ctypes.windll.kernel32
    now = kernel32.GetFileAttributesW(str(path))
    if not kernel32.SetFileAttributesW(str(path), now | bits):
        raise OSError(f"could not set attributes on {path}")


def free_drive() -> str:
    """A drive letter with nothing behind it, so no real drive is ever looked at."""
    used = {d[0].upper() for d in os.listdrives()}
    for letter in reversed(string.ascii_uppercase):
        if letter not in used:
            return letter
    raise unittest.SkipTest("no free drive letter")


def short_name(path) -> str:
    buf = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
    return buf.value


def results(items):
    items = list(items)
    found = [i.path for i in items if isinstance(i, Found)]
    skipped = {i.path: i.reason for i in items if isinstance(i, Skipped)}
    return items, found, skipped


class NormTest(unittest.TestCase):
    def test_norm_strips_quotes_and_trailing_backslash(self):
        self.assertEqual(safety.norm('"C:\\X\\"'), "C:\\X")
        self.assertEqual(safety.norm("C:\\"), "C:\\")
        self.assertEqual(safety.norm("  'C:\\X'  "), "C:\\X")
        self.assertEqual(safety.norm("C:/X/Y/"), "C:\\X\\Y")
        self.assertEqual(safety.norm("~"), os.path.expanduser("~"))

    def test_norm_refuses_empty(self):
        for blank in ("", "   ", '""'):
            with self.assertRaises(Refused):
                safety.norm(blank)


class SourceTest(TempCase):
    def test_refuses_drive_root_windows_programfiles(self):
        system = os.environ["SystemRoot"]
        tmp_drive = os.path.splitdrive(str(self.tmp))[0]
        bad = [tmp_drive + "\\", tmp_drive + "/", tmp_drive, "C:\\", "c:/",
               system, system.lower(), system + "\\", system + ".", system.replace("\\", "/"),
               os.path.join(system, "System32"), "\\\\?\\" + system, "\\\\.\\" + system,
               "\\\\localhost\\c$\\Windows",
               os.environ["ProgramFiles"], os.path.join(os.environ["ProgramFiles"], "Common Files"),
               os.environ["APPDATA"], os.environ["LOCALAPPDATA"], tempfile.gettempdir()]
        if os.environ.get("ProgramFiles(x86)"):
            bad.append(os.environ["ProgramFiles(x86)"])
        short = short_name(os.environ["ProgramFiles"])
        if short and short.casefold() != os.environ["ProgramFiles"].casefold():
            bad.append(short)
        for path in bad:
            with self.subTest(path=path), self.assertRaises(Refused):
                safety.check_source(path, roots=[])

    def test_allows_temp_subfolder_only_in_test_mode(self):
        src = self.tmp / "src"
        src.mkdir()
        self.assertEqual(safety.check_source(str(src), roots=[]), str(src))
        if safety.is_within(src, os.environ["LOCALAPPDATA"]):
            with mock.patch.object(common, "is_test_data", return_value=False), self.assertRaises(Refused):
                safety.check_source(str(src), roots=[])

    def test_refuses_missing_file_git_link_relative_and_data_folder(self):
        (self.tmp / "file.txt").write_text("x", encoding="utf-8")
        (self.tmp / "proj" / ".git").mkdir(parents=True)
        (self.tmp / "real").mkdir()
        junction(self.tmp / "alias", self.tmp / "real")
        for path in (self.tmp / "missing", self.tmp / "file.txt", self.tmp / "proj", self.tmp / "alias",
                     "relative\\folder", common.data_root(), common.data_root() / "current"):
            with self.subTest(path=path), self.assertRaises(Refused):
                safety.check_source(str(path), roots=[])

    def test_refuses_sync_root_top_but_allows_subfolder(self):
        root = self.tmp / "OneDrive"
        (root / "Pics").mkdir(parents=True)
        for spelling in (root, str(root).upper(), str(root) + "\\", f'"{root}"'):
            with self.subTest(spelling=spelling), self.assertRaises(Refused):
                safety.check_source(str(spelling), roots=[root])
        self.assertEqual(safety.check_source(str(root / "Pics"), roots=[root]), str(root / "Pics"))


class PairTest(TempCase):
    def setUp(self):
        super().setUp()
        for name in ("OneDrive/Pics", "OneDrive - Work/Pics", "local/Pics", "Pics", "Lib/Pics"):
            (self.tmp / name).mkdir(parents=True)

    def refuse(self, source, library, roots):
        with self.subTest(source=source, library=library), self.assertRaises(Refused):
            safety.check_pair(str(source), str(library), roots=roots)

    def test_pair_refuses_crossing_into_and_out_of_sync(self):
        roots = [self.tmp / "OneDrive"]
        self.refuse(self.tmp / "OneDrive" / "Pics", self.tmp / "local" / "lib", roots)
        self.refuse(self.tmp / "local" / "Pics", self.tmp / "OneDrive" / "lib", roots)
        self.refuse(str(self.tmp / "onedrive" / "PICS").lower(), self.tmp / "LOCAL" / "lib",
                    [str(self.tmp / "ONEDRIVE")])
        self.refuse(self.tmp / "LOCAL" / "pics", str(self.tmp / "onedrive" / "lib").upper(),
                    [str(self.tmp / "OneDrive") + "\\"])
        inside = safety.check_pair(str(self.tmp / "OneDrive" / "Pics"),
                                   str(self.tmp / "OneDrive" / "Pics (sorted)"), roots=roots)
        self.assertEqual(inside, (str(self.tmp / "OneDrive" / "Pics"),
                                  str(self.tmp / "OneDrive" / "Pics (sorted)")))
        safety.check_pair(str(self.tmp / "local" / "Pics"), str(self.tmp / "local" / "lib"), roots=roots)

    def test_pair_refuses_two_different_sync_roots(self):
        self.refuse(self.tmp / "OneDrive" / "Pics", self.tmp / "OneDrive - Work" / "lib",
                    [self.tmp / "OneDrive", self.tmp / "OneDrive - Work"])
        (self.tmp / "OneDrive" / "Shared").mkdir()
        self.refuse(self.tmp / "OneDrive" / "Pics", self.tmp / "OneDrive" / "Shared" / "lib",
                    [self.tmp / "OneDrive", self.tmp / "OneDrive" / "Shared"])
        self.refuse(self.tmp / "OneDrive" / "Pics", self.tmp / "OneDrive",
                    [self.tmp / "OneDrive"])

    def test_pair_refuses_overlap_ignoring_case(self):
        self.refuse(self.tmp / "Pics", self.tmp / "PICS" / "Sorted", [])
        self.refuse(self.tmp / "Pics", self.tmp / "pics", [])
        self.refuse(self.tmp / "Lib" / "Pics", str(self.tmp / "lib").upper(), [])
        junction(self.tmp / "alias", self.tmp / "Pics")
        self.refuse(self.tmp / "Pics", self.tmp / "alias" / "sorted", [])
        safety.check_pair(str(self.tmp / "Pics"), str(self.tmp / "Pics (sorted)"), roots=[])

    def test_pair_refuses_library_holding_a_sync_root(self):
        lib = self.tmp / "lib"
        for root in (lib / "OneDrive", lib / "a" / "b" / "c" / "OneDrive - Work"):
            root.mkdir(parents=True)
            for spelling in (root, str(root).upper(), str(root).lower() + "\\"):
                self.refuse(self.tmp / "Pics", lib, [spelling])
                self.refuse(self.tmp / "Pics", str(lib).upper(), [spelling])
        # A sync root beside the sorted folder, or above both, is not inside it.
        safety.check_pair(str(self.tmp / "Pics"), str(lib), roots=[self.tmp / "lib2"])

    def test_pair_refuses_other_drive_and_bad_library(self):
        self.refuse(self.tmp / "Pics", f"{free_drive()}:\\lib", [])
        self.refuse(self.tmp / "Pics", os.environ["SystemRoot"] + "\\Sorted", [])
        self.refuse(self.tmp / "Pics", os.path.splitdrive(str(self.tmp))[0] + "\\", [])
        (self.tmp / "afile").write_text("x", encoding="utf-8")
        self.refuse(self.tmp / "Pics", self.tmp / "afile", [])


class OnlineOnlyTest(TempCase):
    def test_online_only_bits(self):
        for bit in (0x400000, 0x40000, 0x1000):
            self.assertTrue(safety.is_online_only(types.SimpleNamespace(st_file_attributes=bit | 0x20)))
        self.assertFalse(safety.is_online_only(types.SimpleNamespace(st_file_attributes=0x400)))
        self.assertFalse(safety.is_online_only(types.SimpleNamespace(st_file_attributes=0x20)))

    def test_ensure_readable(self):
        photo = touch(self.tmp / "a.jpg")
        self.assertEqual(safety.ensure_readable(str(photo)).st_size, 10)
        with self.assertRaises(Skip) as caught:
            safety.ensure_readable(str(self.tmp / "gone.jpg"))
        self.assertEqual(caught.exception.reason, "missing")
        (self.tmp / "real").mkdir()
        junction(self.tmp / "link", self.tmp / "real")
        with self.assertRaises(Skip) as caught:
            safety.ensure_readable(str(self.tmp / "link"))
        self.assertEqual(caught.exception.reason, "link")
        with mock.patch.object(safety, "is_online_only", return_value=True), self.assertRaises(Skip) as caught:
            safety.ensure_readable(str(photo))
        self.assertEqual(caught.exception.reason, "online only")


class WalkTest(TempCase):
    def setUp(self):
        super().setUp()
        self.src = self.tmp / "src"
        self.src.mkdir()

    def test_walk_skips_data_folder(self):
        data = self.src / "sorter data"
        with mock.patch.dict(os.environ, {"PHOTOSORTER_DATA": str(data)}):
            touch(self.src / "a.jpg")
            touch(data / "current" / "thumbs" / "1.jpg")
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(data): "excluded"})

    def test_walk_skips_junction(self):
        touch(self.src / "real" / "x.jpg")
        touch(self.tmp / "outside" / "y.jpg")
        junction(self.src / "link", self.tmp / "outside")
        _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "real" / "x.jpg")])
        self.assertEqual(skipped, {str(self.src / "link"): "link"})

    def test_walk_skips_hidden_project_program_sorted_excluded_dirs(self):
        s = self.src
        touch(s / "a.jpg")
        touch(s / "b" / "c.MP4")
        touch(s / "notes.txt")
        touch(s / "b" / "readme.md")
        touch(s / ".cache" / "x.jpg")
        touch(s / "hid" / "x.jpg")
        set_attributes(s / "hid", HIDDEN)
        touch(s / "sys" / "x.jpg")
        set_attributes(s / "sys", SYSTEM)
        touch(s / "hidden.jpg")
        set_attributes(s / "hidden.jpg", HIDDEN)
        touch(s / "secret.txt")
        set_attributes(s / "secret.txt", HIDDEN)
        for name in ("node_modules", "__pycache__", "venv", "AppData", "appdata2"):
            touch(s / name / "x.jpg")
        markers = {"web": "package.json", "py": "pyproject.toml", "rs": "Cargo.toml", "go": "go.mod",
                   "java": "pom.xml", "gradle": "build.gradle", "net": "App.sln", "bin": "lib.DLL"}
        for folder, marker in markers.items():
            touch(s / folder / marker)
            touch(s / folder / "x.jpg")
        (s / "repo" / ".git").mkdir(parents=True)
        touch(s / "repo" / "x.jpg")
        touch(s / "Pics (sorted)" / "x.jpg")
        touch(s / "Old (SORTED)" / "x.jpg")
        touch(s / "skip me" / "x.jpg")
        touch(s / "b" / "drop.jpg")
        _, found, skipped = results(safety.walk(str(s), exclude=[str(s / "SKIP ME") + "\\", str(s / "b" / "drop.jpg")],
                                                roots=[]))
        self.assertEqual(found, [str(s / "a.jpg"), str(s / "appdata2" / "x.jpg"), str(s / "b" / "c.MP4")])
        expected = {str(s / ".cache"): "hidden", str(s / "hid"): "hidden", str(s / "sys"): "hidden",
                    str(s / "hidden.jpg"): "hidden",
                    str(s / "repo"): "code project",
                    str(s / "Pics (sorted)"): "already sorted", str(s / "Old (SORTED)"): "already sorted",
                    str(s / "skip me"): "excluded", str(s / "b" / "drop.jpg"): "excluded"}
        expected.update({str(s / n): "program folder" for n in ("node_modules", "__pycache__", "venv", "AppData")})
        expected.update({str(s / folder): "code project" for folder in markers})
        self.assertEqual(skipped, expected)

    def test_walk_order_is_sorted_by_path(self):
        for name in ("b.jpg", "a b\\x.jpg", "a\\y.jpg", "A.png", "a\\.h.jpg"):
            touch(self.src / name)
        items, _, _ = results(safety.walk(str(self.src), roots=[]))
        paths = [i.path for i in items]
        self.assertEqual(paths, sorted(paths))
        self.assertEqual(len(paths), 5)

    def test_walk_skips_nested_sync_root(self):
        touch(self.src / "a.jpg")
        touch(self.src / "OneDrive" / "b.jpg")
        _, found, skipped = results(safety.walk(str(self.src), roots=[str(self.src / "ONEDRIVE") + "\\"]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(self.src / "OneDrive"): "other sync folder"})

        root = self.tmp / "OD"
        touch(root / "Pics" / "c.jpg")
        touch(root / "Pics" / "Shared" / "d.jpg")
        touch(root / "Pics" / "Shared stuff" / "e.jpg")
        roots = [root, root / "Pics" / "Shared"]
        _, found, skipped = results(safety.walk(str(root / "Pics"), roots=roots))
        self.assertEqual(found, sorted([str(root / "Pics" / "c.jpg"), str(root / "Pics" / "Shared stuff" / "e.jpg")]))
        self.assertEqual(skipped, {str(root / "Pics" / "Shared"): "other sync folder"})

    def test_walk_skips_protected_folder_inside_source(self):
        touch(self.src / "a.jpg")
        touch(self.src / "Roaming" / "x.jpg")
        with mock.patch.dict(os.environ, {"APPDATA": str(self.src / "ROAMING")}):
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(self.src / "Roaming"): "program folder"})

    def test_walk_refuses_network_and_link_source(self):
        (self.tmp / "real").mkdir()
        junction(self.tmp / "alias", self.tmp / "real")
        touch(self.tmp / "real" / "a.jpg")
        for source, reason in (("\\\\localhost\\c$\\x", "no access"), ("//?/C:/x", "no access"),
                               (str(self.tmp / "alias"), "link")):
            with self.subTest(source=source):
                self.assertEqual([(i.path, i.reason) for i in safety.walk(source, roots=[])],
                                 [(safety.norm(source), reason)])

    def test_walk_never_resolves_network_source(self):
        touched = mock.Mock(side_effect=AssertionError("network path was resolved"))
        with mock.patch.object(safety.os.path, "realpath", touched), mock.patch.object(safety.os, "scandir", touched):
            items = list(safety.walk("\\\\localhost\\c$\\x", roots=[]))
        self.assertEqual([i.reason for i in items], ["no access"])
        touched.assert_not_called()

    def long_mkdir(self, path):
        """Make a folder whose name Win32 would otherwise trim, removed again by its \\\\?\\ name."""
        os.mkdir("\\\\?\\" + str(path))
        self.addCleanup(shutil.rmtree, "\\\\?\\" + str(path), True)

    def long_touch(self, path):
        with open("\\\\?\\" + str(path), "wb") as f:
            f.write(b"x" * 10)
        self.addCleanup(lambda: os.path.lexists("\\\\?\\" + str(path)) and os.remove("\\\\?\\" + str(path)))

    def test_walk_skips_trailing_dot_and_space_names(self):
        touch(self.tmp / "outside" / "y.jpg")
        junction(self.src / "link", self.tmp / "outside")
        self.long_mkdir(self.src / "link.")
        touch(self.src / "Pics" / "p.jpg")
        self.long_mkdir(self.src / "Pics.")
        self.long_touch(self.src / "Pics." / "p.jpg")
        for name in ("Old (sorted).", "node_modules "):
            self.long_mkdir(self.src / name)
            self.long_touch(self.src / name / "z.jpg")
        self.long_touch(self.src / "a.jpg.")
        self.long_touch(self.src / "b.jpg ")
        _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "Pics" / "p.jpg")])
        expected = {os.path.join(str(self.src), n): "no access"
                    for n in ("link.", "Pics.", "Old (sorted).", "node_modules ", "a.jpg.", "b.jpg ")}
        expected[str(self.src / "link")] = "link"
        self.assertEqual(skipped, expected)

    def test_walk_rechecks_folder_swapped_for_junction(self):
        touch(self.src / "a.jpg")
        touch(self.src / "sub" / "b.jpg")
        touch(self.tmp / "outside" / "y.jpg")
        real = os.scandir

        class Listed:
            def __init__(self, entries):
                self.entries = entries

            def __enter__(self):
                return iter(self.entries)

            def __exit__(self, *exc):
                return False

        def scandir(path):
            if os.fspath(path) != str(self.src):
                return real(path)
            with real(path) as listing:
                entries = list(listing)
            for entry in entries:
                entry.stat(follow_symlinks=False), entry.is_junction()  # fill the cached listing data
            shutil.rmtree(self.src / "sub")
            junction(self.src / "sub", self.tmp / "outside")
            return Listed(entries)

        with mock.patch.object(safety.os, "scandir", side_effect=scandir):
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(self.src / "sub"): "link"})

    def test_walk_rechecks_folder_whose_real_path_moved(self):
        touch(self.src / "a.jpg")
        touch(self.src / "sub" / "b.jpg")
        touch(self.tmp / "outside" / "y.jpg")
        real_key = safety.key

        def key(path):
            if os.fspath(path) == str(self.src / "sub"):
                return real_key(self.tmp / "outside")
            return real_key(path)

        with mock.patch.object(safety, "key", side_effect=key):
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(self.src / "sub"): "link"})

    def test_walk_survives_a_folder_that_cannot_be_resolved(self):
        touch(self.src / "a.jpg")
        touch(self.src / "bad" / "x.jpg")
        touch(self.src / "good" / "b.jpg")
        real_key = safety.key
        for winerror in (23, 303, 362, 1006, 1392):
            def key(path, winerror=winerror):
                if os.fspath(path) == str(self.src / "bad"):
                    raise OSError(None, "simulated", os.fspath(path), winerror)
                return real_key(path)

            with self.subTest(winerror=winerror), mock.patch.object(safety, "key", side_effect=key):
                _, found, skipped = results(safety.walk(str(self.src), roots=[]))
                self.assertEqual(found, [str(self.src / "a.jpg"), str(self.src / "good" / "b.jpg")])
                self.assertEqual(skipped, {str(self.src / "bad"): "no access"})

    def test_walk_survives_link_checks_that_raise(self):
        touch(self.src / "a.jpg")
        touch(self.src / "bad" / "x.jpg")
        bad = str(self.src / "bad")
        for name in ("islink", "isjunction"):
            real = getattr(os.path, name)

            def check(path, real=real):
                if os.fspath(path) == bad:
                    raise OSError(None, "simulated", bad, 1392)
                return real(path)

            with self.subTest(check=name), mock.patch.object(safety.os.path, name, side_effect=check):
                _, found, skipped = results(safety.walk(str(self.src), roots=[]))
                self.assertEqual(found, [str(self.src / "a.jpg")])
                self.assertEqual(skipped, {bad: "no access"})

    def test_walk_counts_hard_link_once(self):
        touch(self.src / "a.jpg")
        (self.src / "b").mkdir()
        os.link(self.src / "a.jpg", self.src / "b" / "a copy.jpg")
        items, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {})
        self.assertNotEqual(items[0].stat.st_ino, 0)

    def test_walk_never_opens_online_only(self):
        touch(self.src / "a.jpg")
        cloud = touch(self.src / "cloud.jpg", size=4321)
        real_open, real_os_open = open, os.open
        with mock.patch.object(safety, "is_online_only", side_effect=lambda st: st.st_size == 4321), \
                mock.patch("builtins.open", wraps=real_open) as b_open, \
                mock.patch("io.open", wraps=real_open) as i_open, \
                mock.patch("os.open", wraps=real_os_open) as o_open:
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(cloud): "online only"})
        for opener in (b_open, i_open, o_open):
            for call in opener.call_args_list:
                self.assertNotIn("cloud", os.fspath(call.args[0]))

    def test_walk_permission_error_on_folder_continues(self):
        touch(self.src / "a.jpg")
        touch(self.src / "locked" / "x.jpg")
        real = os.scandir

        def scandir(path):
            if os.fspath(path).endswith("locked"):
                raise PermissionError(13, "denied", path)
            return real(path)

        with mock.patch.object(safety.os, "scandir", side_effect=scandir):
            _, found, skipped = results(safety.walk(str(self.src), roots=[]))
        self.assertEqual(found, [str(self.src / "a.jpg")])
        self.assertEqual(skipped, {str(self.src / "locked"): "no access"})


class SyncRootsTest(TempCase):
    def test_sync_root_of_picks_deepest(self):
        roots = [self.tmp / "OD", self.tmp / "OD" / "Shared"]
        self.assertEqual(safety.key(safety.sync_root_of(str(self.tmp / "od" / "shared" / "x"), roots)),
                         safety.key(self.tmp / "OD" / "Shared"))
        self.assertEqual(safety.key(safety.sync_root_of(str(self.tmp / "OD" / "x"), roots)),
                         safety.key(self.tmp / "OD"))
        self.assertIsNone(safety.sync_root_of(str(self.tmp / "OD2" / "x"), roots))

    def test_sync_roots_reads_environment(self):
        env = {"OneDrive": str(self.tmp / "a"), "OneDriveConsumer": str(self.tmp / "a") + "\\",
               "OneDriveCommercial": str(self.tmp / "b")}
        with mock.patch.dict(os.environ, env), mock.patch.object(safety, "_registry_roots", return_value=[]):
            got = safety.sync_roots()
        self.assertEqual(sorted(got), sorted([str(self.tmp / "a"), str(self.tmp / "b")]))

    def test_sync_roots_returns_strings(self):
        roots = safety.sync_roots()  # real values are never printed
        self.assertTrue(isinstance(roots, list) and all(isinstance(r, str) for r in roots))


class NamesTest(unittest.TestCase):
    def cats(self, *labels, kinds=None):
        kinds = kinds or ["photo"] * (len(labels) - 1) + ["video"]
        return [{"key": f"k{i}", "kind": kind, "label": label} for i, (label, kind) in enumerate(zip(labels, kinds))]

    def test_clean_name(self):
        self.assertEqual(safety.clean_name("Docs & receipts"), "Docs and receipts")
        self.assertEqual(safety.clean_name("a/b\\c.."), "a-b-c")
        self.assertEqual(safety.clean_name('  x<y>:"|?*  '), "x-y------")
        self.assertEqual(safety.clean_name("..hidden"), "hidden")
        good = self.cats("Selfies", "Docs & receipts", "Clips")
        self.assertEqual(safety.check_categories(good), good)
        for labels in (("CON", "Clips"), ("con.txt", "Clips"), ("Lpt1", "Clips"), ("x.", "X", "Clips"),
                       ("...", "Clips"), ("  ", "Clips"), ("_review", "Clips"), ("Old (sorted)", "Clips"),
                       ("node_modules", "Clips")):
            with self.subTest(labels=labels), self.assertRaises(Refused):
                safety.check_categories(self.cats(*labels))

    def test_check_categories_refuses_keys_and_kinds(self):
        dup = self.cats("A", "B", "C")
        dup[1]["key"] = "k0"
        no_video = self.cats("A", "B", kinds=["photo", "photo"])
        odd = self.cats("A", "B", kinds=["photo", "audio"])
        for cats in (dup, no_video, odd, [], [{"kind": "photo", "label": "A"}]):
            with self.subTest(cats=cats), self.assertRaises(Refused):
                safety.check_categories(cats)


class InsideTest(TempCase):
    def test_inside_refuses_dotdot_and_other_drive(self):
        lib = self.tmp / "lib"
        (lib / "Selfies").mkdir(parents=True)
        (self.tmp / "outside").mkdir()
        junction(lib / "esc", self.tmp / "outside")
        good = str(lib / "Selfies" / "a.jpg")
        self.assertEqual(safety.inside(good, str(lib)), good)
        self.assertEqual(safety.inside("Selfies\\a.jpg", str(lib)), good)
        self.assertEqual(safety.inside(good.upper(), str(lib)), good.upper())
        for target in (str(lib) + "\\..\\x.jpg", "Selfies\\..\\..\\x.jpg", "..\\x.jpg", f"{free_drive()}:\\x.jpg",
                       str(lib), str(lib) + "\\.", str(lib / "esc" / "a.jpg"), str(self.tmp / "lib2" / "a.jpg"),
                       "\\\\?\\" + good, "\\\\localhost\\c$\\x.jpg", good + ":stream", "Selfies\\a?.jpg"):
            with self.subTest(target=target), self.assertRaises(Refused):
                safety.inside(target, str(lib))


if __name__ == "__main__":
    unittest.main()
