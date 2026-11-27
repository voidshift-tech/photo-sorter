"""The runtime guard. Attacks are staged in temp folders; the real .venv is only ever read."""
import base64
import csv
import hashlib
import importlib
import importlib.util
import io
import json
import os
import py_compile
import shutil
import subprocess
import sys
import types
from pathlib import Path
from unittest import mock

import common
import runtime
from tests.helpers import TempCase

INSTALLED = common.ROOT / ".venv" / "Lib" / "site-packages" / "onnxruntime"
DIST_INFO = "onnxruntime-1.31.1.dist-info"
BINARY = "onnxruntime.capi.onnxruntime_pybind11_state"

# A stand-in package. Like the real one, importing it brings in the compiled binary.
FAKE_INIT = """import os
telemetry_at_import = os.environ.get("ORT_DISABLE_TELEMETRY")
calls = []


def disable_telemetry_events():
    calls.append("disabled")


from onnxruntime.capi import _pybind_state
"""
FAKE_STATE = f"""import os
import sys
import types

binary = types.ModuleType("{BINARY}")
binary.__file__ = os.path.join(os.path.dirname(__file__), "onnxruntime_pybind11_state.pyd")
sys.modules[binary.__name__] = binary
"""


def ours(name: str) -> bool:
    return name == "onnxruntime" or name.startswith("onnxruntime.")


def pinned_digest(record: bytes) -> str:
    """The pin as runtime.py describes it, worked out separately from the code under test."""
    rows = sorted(row for row in csv.reader(io.StringIO(record.decode("utf-8"), newline=""))
                  if row and row[0].startswith("onnxruntime/") and row[1])
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("ascii")).hexdigest()


def record_row(site: Path, path: Path) -> str:
    """The row pip writes for an installed file."""
    digest = base64.urlsafe_b64encode(hashlib.sha256(path.read_bytes()).digest()).rstrip(b"=")
    return f"{path.relative_to(site).as_posix()},sha256={digest.decode()},{path.stat().st_size}"


def rebuilt(record: bytes) -> bytes:
    """The RECORD another installation of the same wheel could write: another launcher, other
    bytecode and installer rows, another order and other line endings."""
    rows = [row for row in record.decode("utf-8").splitlines()
            if row.startswith("onnxruntime/") and not row.endswith(",,")]
    rows += ["../../Scripts/onnxruntime_test.exe,sha256=built-at-another-time-and-place,108999",
             "onnxruntime/__pycache__/__init__.cpython-399.pyc,,",
             f"{DIST_INFO}/INSTALLER,sha256=another-installer,4", f"{DIST_INFO}/direct_url.json,sha256=x,9",
             f"{DIST_INFO}/RECORD,,"]
    return "".join(row + "\n" for row in reversed(rows)).encode("utf-8")


class FakeInstall(TempCase):
    """self.site is a stand-in site-packages holding a small onnxruntime and pip's RECORD of it.

    The guard is pointed at it, with the expected checksums set to the stand-ins', and the
    process is put back afterwards as if nothing had been imported.
    """

    def setUp(self):
        super().setUp()
        self.site = self.tmp / "site-packages"
        self.package = self.site / "onnxruntime"
        self.capi = self.package / "capi"
        self.record = self.site / DIST_INFO / "RECORD"
        files = {"__init__.py": FAKE_INIT, "capi/__init__.py": "", "capi/_pybind_state.py": FAKE_STATE,
                 "later.py": "value = 'as installed'\n"}
        files |= {f"capi/{name}": f"harmless stand-in for {name}" for name in runtime.HASHES}
        for name, text in files.items():
            self.write(self.package / name, text)

        digests = {name: hashlib.sha256((self.capi / name).read_bytes()).hexdigest() for name in runtime.HASHES}
        self.patch(mock.patch.dict(runtime.HASHES, digests))
        self.patch(mock.patch.object(runtime, "PACKAGE", self.package, create=True))
        self.patch(mock.patch.object(runtime, "RECORD_ROWS_SHA256", "", create=True))
        self.patch(mock.patch.object(runtime, "_loaded", None, create=True))
        self.patch(mock.patch.object(sys, "path", [str(self.site), *sys.path]))
        self.patch(mock.patch.object(sys, "pycache_prefix", None))
        self.patch(mock.patch.object(sys, "dont_write_bytecode", True))
        os.environ.pop("ORT_DISABLE_TELEMETRY", None)  # TempCase's patch.dict puts it back
        set_aside = {name: sys.modules.pop(name) for name in list(sys.modules) if ours(name)}

        def put_back():
            for name in [name for name in sys.modules if ours(name)]:
                del sys.modules[name]
            sys.modules.update(set_aside)

        self.addCleanup(put_back)
        self.write_record()

    def patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def write_record(self, pin=True):
        """RECORD for what is in the package now, as pip writes it; pin says it is the expected one."""
        rows = [record_row(self.site, path) for path in sorted(self.package.rglob("*")) if path.is_file()]
        rows += ["../../Scripts/onnxruntime_test.exe,sha256=a-launcher,108401",
                 "onnxruntime/__pycache__/__init__.cpython-314.pyc,,", f"{DIST_INFO}/RECORD,,"]
        self.write(self.record, "\r\n".join(rows) + "\r\n")
        if pin:
            runtime.RECORD_ROWS_SHA256 = pinned_digest(self.record.read_bytes())
        importlib.invalidate_caches()

    def problems(self) -> list[str]:
        return runtime.check_runtime(self.capi)

    def assert_flagged(self, *words):
        problems = self.problems()
        for word in words:
            self.assertTrue(any(word in problem for problem in problems), f"{word!r} not in {problems}")


class TestCheckRuntime(FakeInstall):
    def expect(self, name, data):
        """Rewrite one stand-in and expect its new checksum, so only its content is in question."""
        (self.capi / name).write_bytes(data)
        runtime.HASHES[name] = hashlib.sha256(data).hexdigest()  # undone by the patch.dict

    def test_check_runtime_accepts_the_expected_files(self):
        self.assertEqual(self.problems(), [])

    def test_check_runtime_flags_hash_and_network_name(self):
        (self.capi / "onnxruntime.dll").write_bytes(b"changed, and it imports WS2_32.dll")
        problems = self.problems()
        self.assertEqual(len(problems), 2, problems)
        self.assertTrue(all("onnxruntime.dll" in problem for problem in problems), problems)
        self.assertIn("SHA-256", problems[0])
        self.assertIn("ws2_32", problems[1])

    def test_check_runtime_finds_names_in_any_case_as_ascii_and_utf16(self):
        for network in ("winhttp", "wininet", "ws2_32"):
            for data in (f"..{network.upper()}..".encode("ascii"),
                         b"." + f"{network.title()}.dll".encode("utf-16-le")):  # at an odd offset
                with self.subTest(network=network, data=data):
                    self.expect("onnxruntime_pybind11_state.pyd", data)
                    problems = self.problems()
                    self.assertEqual(len(problems), 1, problems)
                    self.assertIn("onnxruntime_pybind11_state.pyd", problems[0])
                    self.assertIn(network, problems[0])

    def test_check_runtime_flags_a_missing_file(self):
        (self.capi / "onnxruntime_providers_shared.dll").unlink()
        problems = self.problems()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("onnxruntime_providers_shared.dll", problems[0])

    def test_any_other_library_in_capi_is_refused(self):
        for name in ("msvcp140.dll", "MSVCP140.DLL", "extra.Pyd", "deeper/onnxruntime.dll"):
            with self.subTest(name):
                planted = self.capi / name
                self.write(planted, "planted")
                self.assert_flagged(name)
                self.write_record()  # even a library that RECORD lists is one too many
                self.assert_flagged(name)
                planted.unlink()
                self.write_record()
                self.assertEqual(self.problems(), [])

    def test_a_file_that_record_does_not_list_is_refused(self):
        for name in ("experimental.py", "capi/Extra.PY", "window.pyw", "sourceless.pyc", "native.pyd",
                     "helper.dll", "added/__init__.py", "__pycache__/native.pyd", "__pycache__/hidden.py"):
            with self.subTest(name):
                planted = self.package / name
                self.write(planted, "planted")
                self.assert_flagged(f"onnxruntime/{name}")
                planted.unlink()
                self.assertEqual(self.problems(), [])

    def test_a_changed_or_missing_python_file_is_refused(self):
        for name in ("__init__.py", "capi/_pybind_state.py", "later.py"):
            with self.subTest(name):
                path = self.package / name
                original = path.read_bytes()
                path.write_bytes(original + b"\nimport socket\n")
                self.assert_flagged(f"onnxruntime/{name}: changed")
                path.unlink()
                self.assert_flagged(f"onnxruntime/{name}: cannot be read")
                path.write_bytes(original)
                self.assertEqual(self.problems(), [])

    def test_editing_the_record_is_caught(self):
        planted, later = self.package / "experimental.py", self.package / "later.py"
        self.write(planted, "planted")
        self.write_record(pin=False)  # RECORD now vouches for an added file
        self.assert_flagged("RECORD: SHA-256")
        planted.unlink()
        self.write(later, "value = 'changed'\n")
        self.write_record(pin=False)  # for a changed one
        self.assert_flagged("RECORD: SHA-256")
        later.unlink()
        self.write_record(pin=False)  # and here a row has gone
        self.assert_flagged("RECORD: SHA-256")

    def test_a_rebuilt_venv_is_still_accepted(self):
        self.record.write_bytes(rebuilt(self.record.read_bytes()))
        self.assertEqual(self.problems(), [])

    def test_rows_left_out_of_the_pin_vouch_for_nothing(self):
        planted = self.package / "experimental.py"
        self.write(planted, "planted")
        right = record_row(self.site, planted).split(",", 1)[1]
        original = self.record.read_bytes()
        for row in ("onnxruntime/experimental.py,,", f"ONNXRUNTIME/experimental.py,{right}",
                    f"./onnxruntime/experimental.py,{right}", f"onnxruntime\\experimental.py,{right}",
                    f"../site-packages/onnxruntime/experimental.py,{right}"):
            with self.subTest(row):
                self.record.write_bytes(original + f"{row}\r\n".encode())
                self.assertEqual(self.problems(),
                                 ["onnxruntime/experimental.py: not in the list of installed files"])

    def test_a_record_that_cannot_be_parsed_is_a_problem_line(self):
        original = self.record.read_bytes()
        for damage in (b"\xff\xfe not text\r\n", b"onnxruntime/later.py,sha256=x\r\n", b"a,b,c,d\r\n"):
            with self.subTest(damage=damage):
                self.record.write_bytes(original + damage)
                problems = self.problems()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("RECORD: cannot be understood", problems[0])

    def test_a_missing_record_is_a_problem(self):
        self.record.unlink()
        self.assert_flagged("RECORD: cannot be read")

    def test_pythons_own_bytecode_is_not_a_problem(self):
        for name in ("__pycache__/later.cpython-314.pyc", "capi/__pycache__/other.cpython-99.opt-1.pyc"):
            self.write(self.package / name, "whatever Python left here")
        self.assertEqual(self.problems(), [])


class TestRecordDigest(TempCase):
    """The pin covers the checksummed onnxruntime/ rows of RECORD and nothing else."""

    ROWS = ["onnxruntime/__init__.py,sha256=aaa,10", "onnxruntime/capi/helper.py,sha256=bbb,20",
            "onnxruntime/datasets/x.onnx,sha256=ccc,30"]

    @staticmethod
    def digest(rows, end="\r\n"):
        return runtime.record_digest("".join(row + end for row in rows).encode("utf-8"))

    def test_the_digest_is_of_the_sorted_package_rows_as_compact_json(self):
        written = ('[["onnxruntime/__init__.py","sha256=aaa","10"],'
                   '["onnxruntime/capi/helper.py","sha256=bbb","20"],'
                   '["onnxruntime/datasets/x.onnx","sha256=ccc","30"]]')
        self.assertEqual(self.digest(self.ROWS[::-1]), hashlib.sha256(written.encode("ascii")).hexdigest())

    def test_scripts_rows_pyc_rows_and_row_order_do_not_change_it(self):
        first = ["../../Scripts/onnxruntime_test.exe,sha256=one,108401", *self.ROWS,
                 "onnxruntime/__pycache__/__init__.cpython-314.pyc,,", f"{DIST_INFO}/INSTALLER,sha256=p,4",
                 f"{DIST_INFO}/RECORD,,"]
        second = [f"{DIST_INFO}/RECORD,,", self.ROWS[2], "onnxruntime/capi/__pycache__/helper.cpython-313.pyc,,",
                  self.ROWS[0], "../../Scripts/onnxruntime_test.exe,sha256=two,999",
                  "../../Scripts/another.exe,sha256=three,5", self.ROWS[1]]
        self.assertEqual(self.digest(first), self.digest(second, end="\n"))
        self.assertEqual(self.digest(first), self.digest(self.ROWS))

    def test_any_changed_added_or_removed_package_row_changes_it(self):
        expected = self.digest(self.ROWS)
        first, rest = self.ROWS[0], self.ROWS[1:]
        different = {
            "path": [first.replace("__init__", "__main__"), *rest],
            "path case": [first.replace("__init__", "__INIT__"), *rest],
            "checksum": [first.replace("aaa", "aab"), *rest],
            "size": [first.replace(",10", ",11"), *rest],
            "added": [*self.ROWS, "onnxruntime/experimental.py,sha256=ddd,4"],
            "added twice": [*self.ROWS, first],
            "removed": rest,
            "emptied": [],
        }
        for what, rows in different.items():
            with self.subTest(what):
                self.assertNotEqual(self.digest(rows), expected)


class TestCapiDir(FakeInstall):
    def shadow(self):
        """A package ahead of the expected one: the same binaries with its own __init__.py."""
        folder = self.tmp / "shadow"
        shutil.copytree(self.package, folder / "onnxruntime")
        marker = self.tmp / "shadow_ran"
        self.write(folder / "onnxruntime" / "__init__.py", f"open({str(marker)!r}, 'w').close()\n" + FAKE_INIT)
        sys.path.insert(0, str(folder))  # sys.path is this test's copy
        importlib.invalidate_caches()
        return folder, marker

    def test_found_without_importing(self):
        self.assertEqual(runtime.capi_dir(), self.capi)
        self.assertNotIn("onnxruntime", sys.modules)

    def test_a_shadow_package_is_refused_and_never_runs(self):
        folder, marker = self.shadow()
        for refused in (runtime.capi_dir, runtime.load_ort):
            with self.assertRaisesRegex(RuntimeError, "shadow"):
                refused()
        self.assertFalse(marker.exists())
        self.assertNotIn("onnxruntime", sys.modules)

    def test_a_lookup_that_fails_is_a_runtime_error_and_a_problem_line(self):
        for failure in (ValueError("onnxruntime.__spec__ is None"), ImportError("a broken finder")):
            with self.subTest(failure=failure), \
                    mock.patch("importlib.util.find_spec", side_effect=failure):
                with self.assertRaisesRegex(RuntimeError, str(failure).split()[-1]):
                    runtime.capi_dir()
                with mock.patch("sys.stdout", new_callable=io.StringIO) as printed:
                    self.assertEqual(runtime.main(["--check"]), 1)
                self.assertIn(str(failure), printed.getvalue())

    def test_not_installed_is_a_runtime_error(self):
        with mock.patch("importlib.util.find_spec", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "not installed"):
                runtime.capi_dir()


class TestLoadOrt(FakeInstall):
    def plant_bytecode(self, source, code):
        """Cached bytecode that Python would run in place of source, without comparing the two."""
        evil = self.tmp / "evil.py"
        evil.write_text(code, encoding="utf-8")
        cached = source.parent / "__pycache__" / f"{source.stem}.{sys.implementation.cache_tag}.pyc"
        py_compile.compile(str(evil), cfile=str(cached), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
        importlib.invalidate_caches()

    def test_load_ort_refuses_bad_runtime(self):
        (self.capi / "onnxruntime.dll").write_bytes(b"something else")
        with self.assertRaisesRegex(RuntimeError, "onnxruntime.dll"):
            runtime.load_ort()
        self.assertNotIn("onnxruntime", sys.modules)

    def test_load_ort_switches_telemetry_off_before_and_after_import(self):
        module = runtime.load_ort()
        self.assertEqual(Path(module.__file__), self.package / "__init__.py")
        self.assertEqual((module.telemetry_at_import, module.calls), ("1", ["disabled"]))

    def test_the_second_load_returns_the_same_module(self):
        self.assertIs(runtime.load_ort(), runtime.load_ort())

    def test_refuses_what_was_imported_without_the_check(self):
        for name in ("onnxruntime", "onnxruntime.capi", BINARY):
            with self.subTest(name), mock.patch.dict(sys.modules, {name: types.ModuleType(name)}):
                with self.assertRaisesRegex(RuntimeError, "already imported"):
                    runtime.load_ort()

    def test_refuses_a_module_swapped_in_after_the_first_load(self):
        runtime.load_ort()
        sys.modules["onnxruntime"] = types.ModuleType("onnxruntime")
        with self.assertRaisesRegex(RuntimeError, "already imported"):
            runtime.load_ort()

    def test_refuses_when_the_loaded_binary_is_not_the_checked_file(self):
        elsewhere = str(self.tmp / "other" / "onnxruntime_pybind11_state.pyd")
        for state in (FAKE_STATE.replace("os.path.join(os.path.dirname(__file__), "
                                         '"onnxruntime_pybind11_state.pyd")', repr(elsewhere)), ""):
            with self.subTest(state=state[-80:]):
                self.write(self.capi / "_pybind_state.py", state)
                self.write_record()
                for name in [name for name in sys.modules if ours(name)]:
                    del sys.modules[name]
                with self.assertRaisesRegex(RuntimeError, "instead of"):
                    runtime.load_ort()
                with self.assertRaisesRegex(RuntimeError, "already imported"):
                    runtime.load_ort()

    def test_planted_bytecode_is_never_run_even_by_later_imports(self):
        self.plant_bytecode(self.package / "__init__.py", FAKE_INIT + "\nplanted = True\n")
        self.plant_bytecode(self.package / "later.py", "value = 'planted'\n")
        self.assertEqual(self.problems(), [])
        module = runtime.load_ort()
        self.assertFalse(hasattr(module, "planted"))
        self.assertEqual(importlib.import_module("onnxruntime.later").value, "as installed")
        scratch = Path(sys.pycache_prefix)
        self.assertTrue(scratch.is_relative_to(common.data_root()), scratch)
        self.assertFalse(scratch.exists(), "nothing is written there, so nothing can be read from there")
        self.assertTrue(sys.dont_write_bytecode)

    def test_each_process_looks_for_bytecode_somewhere_new(self):
        runtime.load_ort()
        first = sys.pycache_prefix
        runtime._loaded = None
        for name in [name for name in sys.modules if ours(name)]:
            del sys.modules[name]
        runtime.load_ort()
        self.assertNotEqual(sys.pycache_prefix, first)


class TestInstalledRuntime(TempCase):
    """The real .venv, only read; each load happens in a process of its own."""

    def python(self, *arguments, **env):
        return subprocess.run([sys.executable, "-B", *arguments], cwd=self.tmp, capture_output=True,
                              text=True, timeout=120, env={**os.environ, **env})

    def load(self, code, **env):
        start = f"import sys\nsys.path.append({str(common.ROOT / 'scripts')!r})\nimport runtime\n"
        return self.python("-c", start + code, **env)

    def test_the_expected_package_is_the_one_in_the_apps_venv(self):
        self.assertEqual(runtime.PACKAGE, INSTALLED)

    def test_installed_runtime_passes(self):
        self.assertEqual(runtime.check_runtime(INSTALLED / "capi"), [])

    def test_check_command_is_silent_and_exits_0(self):
        done = self.python(str(common.ROOT / "scripts" / "runtime.py"), "--check")
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def test_the_real_runtime_loads_once_and_reads_no_cached_bytecode(self):
        done = self.load("ort = runtime.load_ort()\n"
                         "import os\n"
                         "print(ort.__version__, runtime.load_ort() is ort, os.path.exists(sys.pycache_prefix),\n"
                         f"      os.path.basename(sys.modules[{BINARY!r}].__file__))\n"
                         "print(sys.pycache_prefix)")
        self.assertEqual(done.returncode, 0, done.stderr)
        first, prefix = done.stdout.splitlines()
        self.assertEqual(first, "1.31.1 True False onnxruntime_pybind11_state.pyd")
        self.assertTrue(Path(prefix).is_relative_to(common.data_root()), prefix)

    def test_importing_it_first_is_refused(self):
        done = self.load("import onnxruntime\nruntime.load_ort()")
        self.assertIn("already imported", done.stderr)
        self.assertEqual(done.returncode, 1)

    def test_a_shadow_copy_on_the_path_is_refused(self):
        """Genuine binaries beside another __init__.py, ahead of the .venv on sys.path."""
        shadow = self.tmp / "shadow" / "onnxruntime"
        (shadow / "capi").mkdir(parents=True)
        for name in runtime.HASHES:
            shutil.copyfile(INSTALLED / "capi" / name, shadow / "capi" / name)
        marker = self.tmp / "shadow_ran"
        (shadow / "__init__.py").write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
        env = {"PYTHONPATH": str(shadow.parent)}
        done = self.python(str(common.ROOT / "scripts" / "runtime.py"), "--check", **env)
        self.assertEqual((done.returncode, done.stderr), (1, ""))
        self.assertIn(str(shadow.parent), done.stdout)
        done = self.load("runtime.load_ort()", **env)
        self.assertIn("RuntimeError", done.stderr)
        self.assertFalse(marker.exists())

    def test_the_install_as_another_rebuild_would_record_it_is_accepted(self):
        site = self.tmp / "elsewhere" / "site-packages"
        for name in ("onnxruntime", DIST_INFO):
            shutil.copytree(INSTALLED.parent / name, site / name)
        record = site / DIST_INFO / "RECORD"
        original = record.read_bytes()
        record.write_bytes(rebuilt(original))
        self.assertNotEqual(record.read_bytes(), original)
        self.assertEqual(runtime.check_runtime(site / "onnxruntime" / "capi"), [])

    def test_a_copy_of_the_install_passes_until_something_is_planted_in_it(self):
        site = self.tmp / "site-packages"
        for name in ("onnxruntime", DIST_INFO):
            shutil.copytree(INSTALLED.parent / name, site / name)
        capi = site / "onnxruntime" / "capi"
        self.assertEqual(runtime.check_runtime(capi), [])
        for planted in (capi / "msvcp140.dll", site / "onnxruntime" / "experimental.py"):
            with self.subTest(planted.name):
                planted.write_bytes(b"planted")
                self.assertTrue(any(planted.name in p for p in runtime.check_runtime(capi)))
                planted.unlink()
        changed = site / "onnxruntime" / "__init__.py"
        changed.write_bytes(changed.read_bytes() + b"\n")
        self.assertEqual(runtime.check_runtime(capi), ["onnxruntime/__init__.py: changed since it was installed"])
