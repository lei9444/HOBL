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

    def make_overlay(self, variant, label="run"):
        parent = self.root / ("cov-lab-" + label)
        parent.mkdir()
        overlay = parent / variant
        # A tiny repository-shaped fixture stands in for the release's 4791 tests.
        with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
            lab.prepare(overlay)
        return overlay

    def test_exact_patches_and_native_extension_copy_for_all_variants(self):
        for variant in lab.VARIANTS:
            overlay = self.make_overlay(variant, variant)
            report, reader = lab.VARIANTS[variant]
            lab.check_source(overlay / "pytest_cov" / "engine.py", lab.ENGINE_SHA256[report])
            lab.check_source(overlay / "coverage" / "sqldata.py", lab.SQLDATA_SHA256[reader])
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


if __name__ == "__main__":
    unittest.main()
