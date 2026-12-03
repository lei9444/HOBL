# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Run with a private venv containing the pinned coverage packages, pytest and xdist."""
import csv
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("hobl_cov_lab", ROOT / "hobl_cov_lab.py")
lab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lab)


class CoverageOverlayTests(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(ROOT))
        self.addCleanup(sys.path.remove, str(ROOT))
        temp = tempfile.TemporaryDirectory(prefix="hobl-cov-fixture-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.old_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.old_cwd)
        self.source_packages = [lab.venv_package("pytest-cov", "pytest_cov", "7.1.0"),
                                lab.venv_package("coverage", "coverage", "7.17.2")]
        self.before = {path: hashlib.sha256(path.read_bytes()).hexdigest()
                       for package in self.source_packages for path in package.rglob("*") if path.is_file()
                       and "__pycache__" not in path.parts}

    def make_overlay(self, variant, label="run", cov_winabs="off", realpath_variant="off", isolated_cli=False):
        parent = self.root / ("cov-lab-" + label)
        parent.mkdir()
        overlay = parent / variant
        # A tiny repository-shaped fixture stands in for the release's 4791 tests.
        if isolated_cli:
            argv = [str(ROOT / "hobl_cov_lab.py"), "prepare", str(overlay),
                    "--cov-winabs", cov_winabs, "--realpath-variant", realpath_variant]
            code = ("import sys, runpy\nfrom unittest.mock import patch\n"
                    f"sys.argv = {argv!r}\n"
                    "with patch('subprocess.check_output', return_value='5add7a458d629b07311d48261f696b5ac2bb9a5f'):\n"
                    "    runpy.run_path(sys.argv[0], run_name='__main__')\n")
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(overlay, cov_winabs, realpath_variant)
        return overlay

    def test_exact_patches_and_native_extension_copy_for_all_variants(self):
        for variant in lab.VARIANTS:
            overlay = self.make_overlay(variant, variant)
            report, reader = lab.VARIANTS[variant]
            lab.check_source(overlay / "pytest_cov" / "engine.py", lab.ENGINE_SHA256[report])
            lab.check_source(overlay / "coverage" / "sqldata.py", lab.SQLDATA_SHA256[reader])
            lab.check_source(overlay / "coverage" / "files.py", lab.FILES_SHA256["stock"])
            native = [p for p in (overlay / "coverage").iterdir() if p.suffix in (".pyd", ".so")]
            self.assertTrue(native, "CTracer native extension not copied")
            for path in native:
                self.assertEqual(path.read_bytes(), (self.source_packages[1] / path.name).read_bytes())
            self.assertFalse(list(overlay.rglob("*.pyc")))
            with self.assertRaises(FileExistsError):
                with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f"):
                    lab.prepare(overlay)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))

    def test_fail_closed_on_unexpected_source_or_checkout(self):
        source = self.root / "source.py"
        source.write_bytes(b"line\r\n")
        expected = hashlib.sha256(b"line\n").hexdigest()
        lab.check_source(source, expected)
        source.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            lab.check_source(source, expected)
        with patch.object(lab.subprocess, "check_output", return_value="unrelated-commit"):
            with self.assertRaisesRegex(ValueError, "FastAPI 0.162.5"):
                lab.prepare(self.root / "combined")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            lab.prepare(self.root / "unknown")

    def test_real_pytest_attestation_timings_and_coverage_equivalence(self):
        (self.root / "tests").mkdir()
        (self.root / "scripts" / "tests").mkdir(parents=True)
        (self.root / "subject.py").write_text(
            "def choose(value):\n    if value:\n        return 10\n    return 20\n", encoding="utf-8")
        (self.root / "tests" / "test_subject.py").write_text(
            "from subject import choose\n"
            "def test_yes(): assert choose(True) == 10\n"
            "def test_no(): assert choose(False) == 20\n", encoding="utf-8")
        (self.root / "scripts" / "tests" / "test_native.py").write_text(
            "from pathlib import Path\n"
            "import coverage.tracer\n"
            "def test_native():\n"
            "    assert coverage.tracer.CTracer\n"
            "    assert 'cov-lab-' in str(Path(coverage.tracer.__file__))\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text(
            "[pytest]\naddopts =\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text("[run]\nsource = subject\n", encoding="utf-8")
        baseline = None
        trials = self.root / "trials.jsonl"
        for workers in ("0", "2"):
            for variant in lab.VARIANTS:
                with self.subTest(workers=workers, variant=variant):
                    overlay = self.make_overlay(variant, f"{workers}-{variant}")
                    env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                           "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1"}
                    env.pop("PYTEST_CURRENT_TEST", None)
                    result = subprocess.run(
                        [sys.executable, "-m", "pytest", "-n", workers, "--dist", "no" if workers == "0" else "loadgroup",
                         "--cov", "--cov-context=test", "--cov-report=term", "tests", "scripts/tests"],
                        cwd=self.root, env=env, capture_output=True, text=True, timeout=90)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("3 passed", result.stdout)
                    receipt = json.loads((overlay / "loaded.json").read_text())
                    self.assertEqual(receipt["variant"], variant)
                    self.assertEqual(receipt["python"], sys.version.split()[0])
                    self.assertGreater(receipt[lab.TIMINGS[1]], 0)
                    self.assertGreaterEqual(receipt[lab.TIMINGS[0]], receipt[lab.TIMINGS[1]])
                    self.assertEqual(receipt["engine_path"], str(overlay / "pytest_cov" / "engine.py"))
                    self.assertEqual(receipt["files_variant"], "stock")
                    self.assertEqual(receipt["realpath_variant"], "off")
                    from coverage import CoverageData
                    data = CoverageData(basename=str(self.root / ".coverage"))
                    data.read()
                    snapshot = {Path(file).name: (sorted(data.lines(file)), data.contexts_by_lineno(file))
                                for file in data.measured_files()}
                    self.assertTrue(any("test_yes" in str(item) for item in snapshot.values()))
                    if baseline is None:
                        baseline = snapshot
                    self.assertEqual(snapshot, baseline)
                    metrics = self.root / "metrics.csv"
                    metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\nextra_key,kept", encoding="utf-8")
                    output = self.root / f"{workers}-{variant}.receipt.json"
                    lab.finalize(overlay, metrics, trials, output, workers, 2, result.returncode)
                    values = dict(csv.reader(metrics.read_text().splitlines()))
                    self.assertEqual(values["extra_key"], "kept")
                    self.assertEqual(values["scenario_runtime"], "3")
                    self.assertGreater(float(values["coverage_report_time_s"]), 0)
                    self.assertEqual(json.loads(output.read_text())["loop"], 2)
        self.assertEqual(len(trials.read_text().splitlines()), 6)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))

    def test_finalization_rejects_missing_or_mismatched_attestation_and_invalid_timings(self):
        overlay = self.make_overlay("combined")
        metrics = self.root / "metrics.csv"
        trials = self.root / "trials.jsonl"
        receipt_path = self.root / "receipt.json"
        metrics.write_text("scenario_runtime,2\nbuild_time,1\ntest_time,1\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "did not attest"):
            lab.finalize(overlay, metrics, trials, receipt_path, "auto", 1, 0)
        good = dict(lab.identity(overlay), coverage_report_time_s=0.1, coverage_bitmap_read_time_s=0.05)
        for bad in [dict(good, variant="stock"), dict(good, engine_sha256="changed"),
                    dict(good, coverage_report_time_s=float("nan")), dict(good, coverage_bitmap_read_time_s=0.2)]:
            (overlay / "loaded.json").write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(ValueError):
                lab.finalize(overlay, metrics, trials, receipt_path, "auto", 1, 0)
            self.assertFalse(trials.exists())
        (overlay / "loaded.json").write_text(json.dumps(lab.identity(overlay)), encoding="utf-8")
        lab.finalize(overlay, metrics, trials, receipt_path, "auto", 1, 7)
        failure = json.loads(receipt_path.read_text())
        self.assertEqual(failure["pytest_exit_code"], 7)
        self.assertIsNone(failure["coverage_report_time_s"])

    def test_report_exception_restores_reader_and_leaves_identity_receipt(self):
        class Data:
            def lines(self, filename):
                return [1]
        original = Data.lines
        receipt_path = self.root / "loaded.json"
        receipt_path.write_text('{"variant": "combined"}', encoding="utf-8")
        def fail(stream):
            Data().lines("file")
            raise RuntimeError("report failed")
        controller = SimpleNamespace(cov=SimpleNamespace(config=SimpleNamespace(branch=False)), summary=fail)
        with self.assertRaisesRegex(RuntimeError, "report failed"):
            lab.timed_report(controller, Data, {}, receipt_path)(io.StringIO())
        self.assertIs(Data.lines, original)
        self.assertEqual(json.loads(receipt_path.read_text()), {"variant": "combined"})

    def test_windows_options_reject_non_windows_without_changing_mac_defaults(self):
        git = shutil.which("git")
        with patch.object(lab.sys, "platform", "darwin"), patch.object(lab.shutil, "which", return_value=git):
            for winabs, realpath in (("on", "off"), ("off", "exact"), ("off", "stock")):
                with self.subTest(winabs=winabs, realpath=realpath), self.assertRaisesRegex(ValueError, "Windows"):
                    lab.prepare(self.root / "combined", winabs, realpath)
            overlay = self.make_overlay("stock")
        self.assertEqual(lab.identity(overlay)["files_variant"], "stock")
        self.assertFalse((overlay / "realpath").exists())

    @unittest.skipUnless(sys.platform == "win32" and sys.version_info[:3] == (3, 13, 17), "Requires Windows CPython 3.13.17")
    def test_staged_runtime_venv_launcher_identity_with_xdist_and_telemetry(self):
        helper = ROOT.parents[1] / "windows" / "fast_api" / "fast_api_resources" / "fast_api_runtime.py"
        import sysconfig
        version = "3.13.17-arm" if sysconfig.get_platform() == "win-arm64" else "3.13.17"
        runtime = self.root / "python-3.13.17"
        venv = self.root / ".venv"
        subprocess.run([sys._base_executable, "-I", "-B", helper, "stage", runtime, version],
                       check=True, capture_output=True, timeout=90)
        subprocess.run([runtime / "python.exe", "-I", "-m", "venv", "--without-pip", venv],
                       check=True, capture_output=True, timeout=30)
        shutil.copytree(Path(sys.prefix) / "Lib" / "site-packages", venv / "Lib" / "site-packages",
                        dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        python = venv / "Scripts" / "python.exe"
        code = (
            "import sys, unittest; "
            f"sys.path.insert(0, {str(Path(__file__).parent)!r}); "
            "import test_cov_lab; "
            "suite = unittest.TestSuite([test_cov_lab.CoverageOverlayTests("
            "'test_real_windows_path_combinations_attest_controller_workers_and_child')]); "
            "sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())"
        )
        result = subprocess.run([python, "-I", "-B", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 1 test", result.stderr)

    @unittest.skipUnless(sys.platform == "win32" and sys.version_info[:3] == (3, 13, 17), "Requires Windows CPython 3.13.17")
    def test_real_windows_path_combinations_attest_controller_workers_and_child(self):
        import hobl_realpath_lab as realpath
        (self.root / "tests" / "test_telemetry").mkdir(parents=True)
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "_subprocess.py").write_text(
            "import coverage, sys, json\n"
            "from subject import choose\n"
            "assert choose(False) == 20\n"
            "print(json.dumps({'executable': sys.executable, 'prefix': sys.prefix}))\n", encoding="utf-8")
        (self.root / "subject.py").write_text(
            "def choose(value):\n    if value:\n        return 10\n    return 20\n", encoding="utf-8")
        (self.root / "tests" / "test_subject.py").write_text(
            "import os, subprocess, sys, json\n"
            "from subject import choose\n"
            "def test_yes(): assert choose(True) == 10\n"
            "def test_no(): assert choose(False) == 20\n"
            "def test_child():\n"
            "    output = subprocess.check_output([sys.executable, '-m', 'tests.test_telemetry._subprocess'], text=True)\n"
            "    child = json.loads(output)\n"
            "    assert os.path.samefile(child['executable'], sys.executable)\n"
            "    assert os.path.samefile(child['prefix'], sys.prefix)\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text("[run]\nsource = subject\n", encoding="utf-8")
        baseline = None
        cases = (("off", "off"), ("on", "off"), ("off", "exact"), ("on", "exact"), ("off", "stock"))
        for workers in ("0", "2"):
            for winabs, variant in cases:
                with self.subTest(workers=workers, cov_winabs=winabs, realpath=variant):
                    overlay = self.make_overlay("combined", f"{workers}-{winabs}-{variant}", winabs, variant, isolated_cli=True)
                    env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                           "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1"}
                    env.pop("PYTEST_CURRENT_TEST", None)
                    result = subprocess.run([sys.executable, "-m", "pytest", "-n", workers, "--dist",
                                             "no" if workers == "0" else "loadgroup", "--cov", "--cov-context=test",
                                             "--cov-report=term", "tests"], cwd=self.root, env=env,
                                            capture_output=True, text=True, timeout=90)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("3 passed", result.stdout)
                    metrics = self.root / "metrics.csv"
                    metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
                    output = self.root / "receipt.json"
                    result = subprocess.run([
                        sys.executable, "-I", "-B", ROOT / "hobl_cov_lab.py", "finalize", overlay,
                        "--metrics", metrics, "--trials", self.root / "trials.jsonl", "--receipt", output,
                        "--workers", workers, "--loop", "2", "--exit-code", "0",
                        "--cov-winabs", winabs, "--realpath-variant", variant,
                    ], capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    receipt = json.loads(output.read_text())
                    file_kind = "winabs" if winabs == "on" else "stock"
                    self.assertEqual(receipt["files_variant"], file_kind)
                    self.assertEqual(receipt["files_path"], str(overlay / "coverage" / "files.py"))
                    self.assertEqual(receipt["files_sha256"],
                                     lab.check_source(overlay / "coverage" / "files.py", lab.FILES_SHA256[file_kind]))
                    from coverage import CoverageData
                    data = CoverageData(basename=str(self.root / ".coverage"))
                    data.read()
                    snapshot = {Path(file).name: (sorted(data.lines(file)), data.contexts_by_lineno(file))
                                for file in data.measured_files()}
                    if baseline is None:
                        baseline = snapshot
                    self.assertEqual(snapshot, baseline)
                    if variant == "off":
                        self.assertFalse((overlay / "realpath").exists())
                        continue
                    self.assertEqual(receipt["realpath_code_sha256"], realpath.CODE_SHA256[variant])
                    self.assertEqual(receipt["realpath_workers"], int(workers))
                    self.assertEqual(receipt["realpath_telemetry_children"], 1)
                    rows = [json.loads(p.read_text()) for p in (overlay / "realpath" / "receipts").glob("*.json")]
                    self.assertTrue(all(row["realpath_code_sha256"] == realpath.CODE_SHA256[variant] for row in rows))
                    self.assertTrue(all(row["files_sha256"] == receipt["files_sha256"] for row in rows))
                    self.assertTrue(all(os.path.samefile(row["python_executable"], sys.executable) for row in rows))
                    realpath.verify(overlay, variant, "auto", receipt["files_sha256"])
                    if workers == "2":
                        self.assertEqual({row["worker"] for row in rows if row["role"] == "worker"}, {"gw0", "gw1"})
                    if variant == "exact" and winabs == "on":
                        self.assert_receipt_tampering_rejected(overlay, workers, receipt["files_sha256"])
        self.assertEqual(len((self.root / "trials.jsonl").read_text().splitlines()), 10)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))

    def assert_receipt_tampering_rejected(self, overlay, workers, files_sha256):
        import hobl_realpath_lab as realpath
        entries = [(p, p.read_bytes(), json.loads(p.read_text())) for p in (overlay / "realpath" / "receipts").glob("*.json")]
        for path, content, row in entries:
            if row["role"] not in ("controller", "worker", "child", "activation"):
                continue
            with self.subTest(missing_role=row["role"]):
                path.unlink()
                try:
                    with self.assertRaises(ValueError):
                        realpath.verify(overlay, "exact", workers, files_sha256)
                finally:
                    path.write_bytes(content)
        path, content, row = entries[0]
        for field in ("realpath_code_sha256", "files_sha256"):
            path.write_text(json.dumps(dict(row, **{field: "tampered"})), encoding="utf-8")
            try:
                with self.assertRaisesRegex(ValueError, "identity"):
                    realpath.verify(overlay, "exact", workers, files_sha256)
            finally:
                path.write_bytes(content)
        with self.assertRaisesRegex(ValueError, "worker"):
            realpath.verify(overlay, "exact", str(int(workers) + 1), files_sha256)
        code = overlay / "realpath" / "code.bin"
        original = code.read_bytes()
        code.write_bytes(original + b"tampered")
        try:
            with self.assertRaisesRegex(ValueError, "payload"):
                realpath.verify(overlay, "exact", workers, files_sha256)
        finally:
            code.write_bytes(original)

    @unittest.skipUnless(sys.platform == "win32" and sys.version_info[:3] == (3, 13, 17), "Requires Windows CPython 3.13.17")
    def test_winabs_filesystem_edges_and_exact_realpath_call_count(self):
        overlay = self.make_overlay("combined", "edges", "on", "exact")
        script = r'''
import os, ntpath, json, _winapi
from pathlib import Path
from unittest.mock import patch
from ntpath import realpath as imported_before_activation
old_code = imported_before_activation.__code__
import coverage.files as files
assert imported_before_activation is ntpath.realpath
assert old_code != ntpath.realpath.__code__
root = Path.cwd()
folder = root / "MixedCase"
folder.mkdir()
first, second = folder / "First.py", folder / "Second.py"
first.touch()
second.touch()
files._clear_win_abs_caches()
with patch.object(files.os, "scandir", wraps=os.scandir) as scan:
    assert files.abs_file(str(first)) == files._abs_file_fallback(str(first))
    assert scan.call_count == 0
    assert files.abs_file(str(second).lower()) == files._abs_file_fallback(str(second).lower())
    assert scan.call_count == 1
future = folder / "CreatedLater.py"
assert files.abs_file(str(future)) == files._abs_file_fallback(str(future))
future.touch()
assert files.abs_file(str(future).lower()) == files._abs_file_fallback(str(future).lower())
os.chdir(folder)
assert files.abs_file("First.py") == str(first)
os.chdir(root)
other = root / "Other"
other.mkdir()
(other / "First.py").touch()
os.chdir(other)
assert files.abs_file("First.py") == str(other / "First.py")
files.set_relative_directory()
assert not files._WIN_ABS_CACHE and not files._WIN_LEAF_DIR_CACHE
os.chdir(root)
junction = root / "Junction"
_winapi.CreateJunction(str(folder), str(junction))
try:
    assert files.abs_file(str(junction / "First.py")) == str(first)
    assert files.abs_file(str(junction / "Second.py")) == str(second)
finally:
    junction.rmdir()
link = root / "LeafLink.py"
try:
    os.symlink(first, link)
except OSError as error:
    if getattr(error, "winerror", None) != 1314:
        raise
    print("SYMLINK_UNAVAILABLE: privilege not enabled")
else:
    try:
        assert files.abs_file(str(link)) == files._abs_file_fallback(str(link)) == str(first)
    finally:
        link.unlink()
with patch.object(ntpath, "_getfinalpathname", wraps=ntpath._getfinalpathname) as final:
    assert ntpath.realpath(str(first)) == str(first)
    assert final.call_count == 1
assert ntpath.realpath(os.fsencode(first)) == os.fsencode(first)
assert ntpath.realpath(str(folder / "missing")) == str(folder / "missing")
print("PATH_EDGES_PASS")
'''
        result = subprocess.run([sys.executable, "-B", "-c", script], cwd=self.root,
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PATH_EDGES_PASS", result.stdout)
        if "SYMLINK_UNAVAILABLE" in result.stdout:
            print("Native symlink creation unavailable; junction/reparse directory edge passed.")


if __name__ == "__main__":
    unittest.main()
