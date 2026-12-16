# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Run with a private venv containing the pinned coverage packages, pytest and xdist."""
import csv
import hashlib
import importlib.util
import io
import itertools
import json
import marshal
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
WINDOWS_RUNTIME_SUPPORTED = sys.platform == "win32" and sys.version_info[:3] in ((3, 12, 10), (3, 13, 17), (3, 14, 10), (3, 15, 2))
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

    def make_overlay(self, variant, label="run", cov_winabs="off", realpath_variant="off", isolated_cli=False,
                     proactor_wakeup="off", protobuf_cache=None, **options):
        parent = self.root / ("cov-lab-" + label)
        parent.mkdir()
        overlay = parent / variant
        # A tiny repository-shaped fixture stands in for the release's 4791 tests.
        if isolated_cli:
            argv = [str(ROOT / "hobl_cov_lab.py"), "prepare", str(overlay),
                    "--cov-winabs", cov_winabs, "--realpath-variant", realpath_variant,
                    "--proactor-wakeup", proactor_wakeup]
            for name, value in options.items():
                argv.extend(["--" + name.replace("_", "-"), value])
            if protobuf_cache is not None:
                argv.extend(["--protobuf-cache", str(protobuf_cache)])
            code = ("import sys, runpy\nfrom unittest.mock import patch\n"
                    f"sys.argv = {argv!r}\n"
                    "with patch('subprocess.check_output', return_value='5add7a458d629b07311d48261f696b5ac2bb9a5f'):\n"
                    "    runpy.run_path(sys.argv[0], run_name='__main__')\n")
            result = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True,
                                    timeout=180 if options.get("protobuf_upb") == "on" else 30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(overlay, cov_winabs, realpath_variant, proactor_wakeup, protobuf_cache=protobuf_cache, **options)
        return overlay

    def small_trial(self, overlay, workers="2", append=False, threaded=False, **options):
        source = "def answer(value):\n    return 40 + value\n"
        tests = ("from subject import answer\n"
                 "def test_one(): assert answer(1) == 41\n"
                 "def test_two(): assert answer(2) == 42\n")
        if threaded:
            source = ("from anyio.from_thread import start_blocking_portal\nfrom anyio import to_thread\n"
                      "def sync_answer(value):\n    return 40 + value\n"
                      "async def async_answer(value):\n    return await to_thread.run_sync(sync_answer, value)\n"
                      "def answer(value):\n"
                      "    with start_blocking_portal() as portal:\n"
                      "        return portal.call(async_answer, value)\n")
        (self.root / "subject.py").write_text(source, encoding="utf-8")
        (self.root / "test_subject.py").write_text(tests, encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        # Match FastAPI's explicit baseline: upstream defaults to sysmon on Python 3.14.
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
               "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1"}
        settings = json.loads((overlay / "settings.json").read_text(encoding="utf-8"))
        env["PYTHONMALLOC"] = "mimalloc" if settings["python_mimalloc_effective"] == "on" else "default"
        env.pop("PYTEST_CURRENT_TEST", None)
        result = subprocess.run([sys.executable, "-m", "pytest", "-n", workers, "--dist",
                                 "no" if workers == "0" else "loadgroup", "--cov", "--cov-context=test",
                                 "--cov-report=term", "test_subject.py", *(["--cov-append"] if append else [])], cwd=self.root, env=env,
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2 passed", result.stdout)
        metrics = self.root / "metrics.csv"
        metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
        output = self.root / "trial.json"
        lab.finalize(overlay, metrics, self.root / "trials.jsonl", output, workers, 1, 0, **options)
        from coverage import CoverageData
        data = CoverageData(basename=str(self.root / ".coverage"))
        data.read()
        snapshot = {Path(file).name: (sorted(data.lines(file)), {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
                    for file in data.measured_files()}
        data.close(force=True)
        return json.loads(output.read_text()), snapshot

    @unittest.skipUnless(sys.platform == "win32", "Native Windows only")
    def test_windows_stdlib_real_parity_and_lazy_semantics(self):
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "win_stdlib_fixture.py", "-v"],
                                env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 5 tests", result.stderr)

    def test_mimalloc_capability_probe_does_not_ignore_environment_or_change_parent(self):
        with patch.dict(os.environ, PYTHONMALLOC="malloc"):
            before = dict(os.environ)
            with patch.object(lab.subprocess, "run") as probe:
                self.assertEqual(lab.select_mimalloc("off"), "off")
                with patch.object(lab.sys, "version_info", (3, 12, 10)):
                    self.assertEqual(lab.select_mimalloc("on"), "off")
                probe.assert_not_called()
            expected = "on" if sys.version_info >= (3, 13) else "off"
            self.assertEqual(lab.select_mimalloc("on"), expected)
            with patch.object(lab.sys, "version_info", (3, 13, 17)), \
                    patch.object(lab.subprocess, "run", return_value=SimpleNamespace(returncode=1, stderr="unsupported allocator")) as probe:
                self.assertEqual(lab.select_mimalloc("on"), "off")
                self.assertNotIn("-I", probe.call_args.args[0])
                self.assertNotIn("-E", probe.call_args.args[0])
                self.assertEqual(probe.call_args.kwargs["env"]["PYTHONMALLOC"], "mimalloc")
            self.assertEqual(dict(os.environ), before)

    def test_thread_cache_watchdog_collection_semantics_in_real_overlay(self):
        options = dict(anyio_thread_cache="on", collect_stat_cache="on",
                       win_timeout_watchdog="on" if sys.platform == "win32" else "off",
                       pytest_parallel_rmrf="on" if sys.platform == "win32" else "off")
        overlay = self.make_overlay("combined", "threads-fixture", isolated_cli=True, **options)
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "thread_fixture.py", "-v"],
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 9 tests", result.stderr)

    @unittest.skipUnless(sys.platform == "win32", "Windows thread timeout")
    def test_watchdog_real_hung_test_exits_and_fast_items_use_one_thread(self):
        overlay = self.make_overlay("stock", "watchdog-live", win_timeout_watchdog="on")
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        env.pop("PYTEST_CURRENT_TEST", None)
        (self.root / "pytest.ini").write_text("[pytest]\n")
        file = self.root / "test_timeout.py"
        file.write_text("import time\ndef test_hung(): time.sleep(30)\n")
        result = subprocess.run([sys.executable, "-B", "-m", "pytest", "--timeout=0.2",
                                 "--timeout-method=thread", "-q", str(file)], env=env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Timeout", result.stdout + result.stderr)
        file.write_text(
            "import threading,pytest\n"
            "@pytest.mark.parametrize('value',range(50))\n"
            "def test_fast(value):\n"
            "    assert len([t for t in threading.enumerate() if t.name=='pytest-timeout-watchdog'])==1\n")
        result = subprocess.run([sys.executable, "-B", "-m", "pytest", "--timeout=5", "--timeout-method=thread",
                                 "-q", str(file)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("50 passed", result.stdout)

    def test_thread_optimization_context_parity_and_source_attestation(self):
        baseline = None
        for enabled in ("off", "on"):
            options = dict(anyio_thread_cache=enabled, collect_stat_cache=enabled,
                           win_timeout_watchdog=enabled if sys.platform == "win32" else "off",
                           cov_bulk_combine="on", cov_sysmon="on", pytest_no_double_gc="on",
                           pytest_fast_ctrl_exit="on", xdist_fast_worker_exit="on")
            overlay = self.make_overlay("combined", "thread-parity-" + enabled, **options)
            receipt, snapshot = self.small_trial(overlay, "2", **options)
            self.assertEqual(receipt["anyio_thread_cache"], enabled)
            self.assertEqual(receipt["collect_stat_cache"], enabled)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)
            if enabled == "on":
                self.assertIn("anyio/_hobl_thread_cache.py", receipt["thread_sources"])
                (overlay / "anyio" / "_hobl_thread_cache.py").write_text("tampered")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    lab.identity(overlay, **options)

    def test_anyio_reused_threads_keep_per_test_line_contexts(self):
        baseline = None
        for mode in ("off", "on"):
            for workers in ("0", "2"):
                with self.subTest(mode=mode, workers=workers):
                    options = dict(anyio_thread_cache=mode, collect_stat_cache=mode, cov_sysmon="on",
                                   cov_buffered_lines="on", xdist_no_dup_cov="on")
                    overlay = self.make_overlay("combined", f"thread-contexts-{mode}-{workers}", **options)
                    _, snapshot = self.small_trial(overlay, workers, threaded=True, **options)
                    baseline = snapshot if baseline is None else baseline
                    self.assertEqual(snapshot, baseline)

    def test_fast_loadgroup_scheduler_and_direct_git_attestation(self):
        overlay = self.make_overlay("combined", "xdist-fast-lg", xdist_fast_loadgroup="on")
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "xdist_fixture.py", "FastLoadGroupTests", "-v"],
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 3 tests", result.stderr)

        baseline = None
        for enabled in ("off", "on"):
            options = dict(xdist_fast_loadgroup=enabled,
                           win_direct_git=enabled if sys.platform == "win32" else "off",
                           cov_bulk_combine="on", cov_sysmon="on")
            trial_overlay = self.make_overlay("combined", "lg-parity-" + enabled, **options)
            receipt, snapshot = self.small_trial(trial_overlay, "2", **options)
            self.assertEqual(receipt["xdist_fast_loadgroup"], enabled)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)
            if enabled == "on":
                self.assertEqual(receipt["xdist_loadscope_variant"], "fast_loadgroup")
                self.assertEqual(receipt["xdist_loadscope_sha256"],
                                 lab.check_source(trial_overlay / "xdist" / "scheduler" / "loadscope.py",
                                                  lab.LOADSCOPE_SHA256["fast_loadgroup"]))
                self.assertIn("win_direct_git_status", receipt)
                self.assertIn("win_direct_git_effective", receipt)
                self.assertIn("win_direct_git_path", receipt)
                (trial_overlay / "xdist" / "scheduler" / "loadscope.py").write_text("tampered")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    lab.identity(trial_overlay, **options)

    def test_file_dispatch_unit_conftest_direct_collect_group_parity_and_attestation(self):
        overlay = self.make_overlay("combined", "xdist-file-dispatch",
                                    xdist_file_dispatch="on", xdist_parallel_start="on",
                                    xdist_early_exit="on", xdist_no_dup_cov="on",
                                    xdist_fast_worker_exit="on", xdist_fast_loadgroup="on",
                                    collect_stat_cache="on")
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "file_dispatch_fixture.py", "-v"],
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 7 tests", result.stderr)

        # End-to-end real xdist -n 2 --dist loadgroup parity across conftest autouse, ancestor xdist_group alias,
        # direct-file collection skipping sibling uncollectable file, and coverage context parity.
        pkg = self.root / "pkg"
        sub = pkg / "sub"
        sub.mkdir(parents=True)
        (self.root / "subject.py").write_text(
            "IMPORT_MARKER = 1\n"
            "def compute(x):\n"
            "    if x > 0:\n"
            "        return x + 1\n"
            "    return x - 1\n",
            encoding="utf-8",
        )
        (pkg / "utils.py").write_text(
            'import pytest\nshared_lock = pytest.mark.xdist_group("shared_lock")\n',
            encoding="utf-8",
        )
        (sub / "conftest.py").write_text(
            "import pytest\n"
            "@pytest.fixture(autouse=True)\n"
            "def inject_flag(request):\n"
            "    request.node._hobl_autouse_seen = True\n"
            "@pytest.fixture\n"
            "def shared_value():\n"
            "    return 41\n",
            encoding="utf-8",
        )
        (sub / "test_group_one.py").write_text(
            "import os\nfrom pathlib import Path\nfrom pkg.utils import shared_lock\nfrom subject import compute\n"
            "@shared_lock\n"
            "def test_g1(request, shared_value):\n"
            "    assert request.node._hobl_autouse_seen\n"
            "    assert compute(shared_value) == 42\n"
            "    Path('group_workers.log').open('a').write(os.environ['PYTEST_XDIST_WORKER'] + '\\n')\n",
            encoding="utf-8",
        )
        (sub / "test_group_two.py").write_text(
            "import os\nfrom pathlib import Path\nfrom pkg.utils import shared_lock\nfrom subject import compute\n"
            "@shared_lock\n"
            "def test_g2(request, shared_value):\n"
            "    assert request.node._hobl_autouse_seen\n"
            "    assert compute(-1) == -2\n"
            "    Path('group_workers.log').open('a').write(os.environ['PYTEST_XDIST_WORKER'] + '\\n')\n",
            encoding="utf-8",
        )
        (sub / "test_other.py").write_text(
            "from subject import compute\n"
            "def test_o1(request, shared_value):\n"
            "    assert request.node._hobl_autouse_seen\n"
            "    assert compute(1) == 2\n",
            encoding="utf-8",
        )
        # Sibling non-test file that must not be collected by direct-file fast-path.
        (sub / "transient_helper.py").write_text("raise RuntimeError('must not be imported')\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")

        snapshots = {}
        for mode in ("off", "on"):
            group_log = self.root / "group_workers.log"
            if group_log.exists():
                group_log.unlink()
            options = dict(
                xdist_file_dispatch=mode, xdist_parallel_start="on", xdist_early_exit="on",
                xdist_no_dup_cov="on", xdist_fast_worker_exit="on", xdist_fast_loadgroup="on",
                collect_stat_cache="on", cov_bulk_combine="on", cov_sysmon="on",
            )
            ov = self.make_overlay("combined", f"fd-e2e-{mode}", **options)
            env = {**os.environ, "PYTHONPATH": str(ov) + os.pathsep + str(self.root),
                   "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1"}
            env.pop("PYTEST_CURRENT_TEST", None)
            run = subprocess.run([sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
                                  "--cov", "--cov-context=test", "--cov-report=term", "pkg/sub"],
                                 cwd=self.root, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("3 passed", run.stdout)
            # Both aliased xdist_group files ran on the exact same worker!
            owners = group_log.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(owners), 2)
            self.assertEqual(len(set(owners)), 1, f"mode={mode} split xdist_group across {owners}")

            metrics = self.root / f"metrics-{mode}.csv"
            metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
            receipt_file = self.root / f"receipt-{mode}.json"
            lab.finalize(ov, metrics, self.root / f"trials-{mode}.jsonl", receipt_file, "2", 1, 0, **options)
            receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
            self.assertEqual(receipt["xdist_file_dispatch"], mode)
            from coverage import CoverageData
            data = CoverageData(basename=str(self.root / ".coverage"))
            data.read()
            snapshots[mode] = {
                Path(file).name: (sorted(data.lines(file)), {line: sorted(ctxs) for line, ctxs in data.contexts_by_lineno(file).items()})
                for file in data.measured_files()
            }
            data.close(force=True)
            if mode == "on":
                self.assertEqual(receipt["xdist_file_dispatch_sha256"],
                                 lab.check_source(ov / "xdist" / "_hobl_file_dispatch.py", lab.FILE_DISPATCH_HELPER_SHA256))
                self.assertEqual(receipt["pytest_main_variant"], "collect_cache+direct_collect")
                self.assertEqual(receipt["pytest_python_variant"], "direct_collect")
                self.assertIn("file_dispatch", receipt["xdist_dsession_variant"])
                self.assertIn("file_dispatch", receipt["xdist_workermanage_variant"])
                self.assertIn("file_dispatch", receipt["xdist_remote_variant"])
                # Fallback paths (--collect-only and :: selector) succeed cleanly with xdist_file_dispatch=on.
                for extra in (["--collect-only"], ["pkg/sub/test_other.py::test_o1"]):
                    fb = subprocess.run([sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
                                         *extra, *([] if "::" in extra[0] else ["pkg/sub"])],
                                        cwd=self.root, env={**env, "PYTEST_PLUGINS": ""},
                                        capture_output=True, text=True, timeout=60)
                    self.assertEqual(fb.returncode, 0, fb.stdout + fb.stderr)
                # Tamper detection catches modified helper or _pytest/python.py.
                (ov / "xdist" / "_hobl_file_dispatch.py").write_text("tampered", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    lab.identity(ov, **options)

        self.assertEqual(snapshots["on"], snapshots["off"])

    def test_stdlib_allocator_receipts_and_stock_context_parity(self):
        baseline = None
        modes = [(False, "off"), (True, "on")]
        for enabled, selection in modes:
            options = dict(python_mimalloc=selection)
            if sys.platform == "win32" and enabled:
                options.update(win_fast_platform="on", win_lazy_mimetypes="on",
                               win_nt_finalpath="on", proactor_wakeup="iocp")
            before = os.environ.get("PYTHONMALLOC")
            for workers in ("0", "2"):
                overlay = self.make_overlay("combined", f"stdlib-malloc-{selection}-{workers}", isolated_cli=True, **options)
                receipt, snapshot = self.small_trial(overlay, workers, **options)
                baseline = snapshot if baseline is None else baseline
                self.assertEqual(snapshot, baseline)
                self.assertEqual(receipt["python_mimalloc"], selection)
                effective = "on" if enabled and sys.version_info >= (3, 13) else "off"
                self.assertEqual(receipt["python_mimalloc_effective"], effective)
                self.assertEqual(receipt["pythonmalloc_observed"], "mimalloc" if effective == "on" else "default")
                if enabled:
                    self.assertGreaterEqual(receipt["runtime_workers"], int(workers))
                    self.assertEqual(len(receipt["pythonmalloc_processes"]), int(workers) + 1)
                    self.assertEqual(set(receipt["pythonmalloc_processes"].values()),
                                     {"mimalloc" if effective == "on" else "default"})
                self.assertEqual(os.environ.get("PYTHONMALLOC"), before)
            if enabled:
                env = {**os.environ, "PYTHONPATH": str(overlay), "PYTHONMALLOC": "malloc"}
                env.pop("PYTEST_CURRENT_TEST", None)
                code = ("from pathlib import Path; from types import SimpleNamespace; import hobl_cov_lab;"
                        "hobl_cov_lab.pytest_sessionstart(SimpleNamespace(config=SimpleNamespace(rootpath=Path.cwd())))")
                result = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("allocator environment does not match", result.stderr)
                record = overlay / "runtime_receipts" / "gw0.json"
                state = json.loads(record.read_text())
                state["pythonmalloc_observed"] = "wrong"
                record.write_text(json.dumps(state))
                with self.assertRaisesRegex(ValueError, "receipt mismatch"):
                    lab.finalize(overlay, self.root / "metrics.csv", self.root / "trials.jsonl",
                                 self.root / "bad-receipt.json", "2", 1, 0, **options)

    def test_bulk_and_pytest_cleanup_semantics_in_real_overlay(self):
        options = dict(cov_bulk_combine="on", pytest_no_double_gc="on", pytest_fast_ctrl_exit="on",
                       pytest_parallel_rmrf="on" if sys.platform == "win32" else "off")
        for keepopen in ("off", "on"):
            overlay = self.make_overlay("combined", "item2-fixture-" + keepopen,
                                        cov_sqlite_keepopen=keepopen, **options)
            result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "item2_fixture.py", "-v"],
                                    env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True,
                                    text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Ran 10 tests", result.stderr)

    def test_new_optimizations_keep_coverage_contexts_across_variants_serial_and_parallel(self):
        baseline = None
        for variant, workers in itertools.product(("stock", "reuse", "combined"), ("0", "2")):
            options = dict(cov_bulk_combine="on", pytest_no_double_gc="on", pytest_fast_ctrl_exit="on",
                           pytest_parallel_rmrf="on" if sys.platform == "win32" else "off",
                           cov_sqlite_keepopen="on", cov_buffered_lines="on", xdist_no_dup_cov="on",
                           xdist_early_exit="on", cov_sysmon="on", xdist_fast_worker_exit="on")
            with self.subTest(variant=variant, workers=workers):
                overlay = self.make_overlay(variant, f"item2-{variant}-{workers}", isolated_cli=True, **options)
                receipt, snapshot = self.small_trial(overlay, workers, **options)
                for name in ("cov_bulk_combine", "pytest_no_double_gc", "pytest_fast_ctrl_exit", "pytest_parallel_rmrf"):
                    self.assertEqual(receipt[name], options[name])
                self.assertIn("data_sha256", receipt)
                self.assertIn("pytest_fast_ctrl_exit_sha256", receipt)
                baseline = snapshot if baseline is None else baseline
                self.assertEqual(snapshot, baseline)

                self.assertFalse(list(self.root.glob(".coverage.*")))
        stock = self.make_overlay("stock", "item2-stock")
        _, snapshot = self.small_trial(stock)
        self.assertEqual(snapshot, baseline)

    def test_new_patch_composition_attestation_and_fast_exit_atexit_receipt(self):
        options = dict(cov_bulk_combine="on", pytest_no_double_gc="on", pytest_fast_ctrl_exit="on",
                       pytest_parallel_rmrf="on" if sys.platform == "win32" else "off")
        overlay = self.make_overlay("combined", "item2-exit", isolated_cli=True, **options)
        (self.root / "conftest.py").write_text(
            "import atexit, os\nfrom pathlib import Path\n"
            "atexit.register(lambda: Path('exit-' + os.environ.get('PYTEST_XDIST_WORKER', 'controller')).write_text('flushed'))\n",
            encoding="utf-8")
        receipt, _ = self.small_trial(overlay, **options)
        self.assertEqual((self.root / "exit-controller").read_text(), "flushed")
        self.assertGreater(receipt["coverage_report_time_s"], 0)
        # Report reuse and incremental combine must work in either patch order.
        engine = overlay / "pytest_cov" / "engine.py"
        engine.write_bytes((self.source_packages[0] / "engine.py").read_bytes().replace(b"\r\n", b"\n"))
        for patch_name, strip in (("pytest-cov-inc-combine.patch", 1), ("report-reuse.patch", 2)):
            lab.apply_delta(shutil.which("git"), overlay, engine, patch_name, strip)
        lab.check_source(engine, lab.ENGINE_SHA256["reuse+bulk"])
        for name in ("cov_bulk_combine", "pytest_no_double_gc", "pytest_fast_ctrl_exit"):
            wrong = dict(options, **{name: "off"})
            with self.assertRaisesRegex(ValueError, "settings"):
                lab.identity(overlay, **wrong)
        target = overlay / "pytest" / "__main__.py"
        target.write_bytes(target.read_bytes() + b"\n# tampered\n")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            lab.identity(overlay, **options)

    def test_incremental_bulk_append_preserves_existing_file_contexts(self):
        from coverage import CoverageData
        previous_source = self.root / "previous.py"
        previous_source.write_text("value = 1\n", encoding="utf-8")
        previous = CoverageData(basename=str(self.root / ".coverage"))
        previous.set_context("previous-test")
        previous.add_lines({str(previous_source): {1}})
        previous.write()
        previous.close(force=True)
        options = dict(cov_bulk_combine="on", pytest_fast_ctrl_exit="on", cov_sqlite_keepopen="off",
                       cov_buffered_lines="on", xdist_no_dup_cov="on", xdist_early_exit="on")
        overlay = self.make_overlay("combined", "item2-append", **options)
        _, snapshot = self.small_trial(overlay, append=True, **options)
        self.assertEqual(snapshot["previous.py"], ([1], {1: ["previous-test"]}))
        self.assertIn("subject.py", snapshot)

    def test_numbits_union_preserves_bytes_and_parallel_context_coverage(self):
        baseline = None
        for enabled in ("off", "on"):
            overlay = self.make_overlay("combined", enabled, isolated_cli=True, cov_numbits=enabled)
            code = r'''
from itertools import zip_longest
from coverage.numbits import numbits_union
values = [b"", b"\x00", b"\x00\x00", b"\x01", b"\xff", b"\x00\x80", bytes(range(256))]
for a in values:
    for b in values:
        assert numbits_union(a, b) == bytes(x | y for x, y in zip_longest(a, b, fillvalue=0))
'''
            result = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": str(overlay)},
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            receipt, snapshot = self.small_trial(overlay, cov_numbits=enabled)
            variant = "int_or" if enabled == "on" else "stock"
            self.assertEqual(receipt["numbits_variant"], variant)
            self.assertEqual(receipt["numbits_path"], str(overlay / "coverage" / "numbits.py"))
            self.assertEqual(receipt["numbits_sha256"], lab.check_source(overlay / "coverage" / "numbits.py",
                                                                       lab.NUMBITS_SHA256[variant]))
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)

    def test_sqlite_reuse_transactions_memory_save_combine_and_atexit(self):
        overlay = self.make_overlay("combined", "sqlite-handles", cov_sqlite_keepopen="on")
        code = r'''
import atexit, os, sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from coverage.sqlitedb import SqliteDb, _OPEN_DBS
from coverage import CoverageData
from coverage.data import combine_parallel_data
from coverage.exceptions import DataError
debug = SimpleNamespace(should=lambda _: False, write=lambda _: None)
db = SqliteDb("raw.db", debug)
with db:
    db.execute_void("CREATE TABLE t (value)")
    db.execute_void("pragma journal_mode=delete")
    db.execute_void("INSERT INTO t VALUES (1)")
connection = db.con
with patch.object(db, "_connect", wraps=db._connect) as connect:
    with db:
        assert db.con is connection
        with db:
            assert db.con is connection
        with db.execute("SELECT value FROM t") as cur:
            assert cur.fetchall() == [(1,)]
    assert connect.call_count == 1
with sqlite3.connect("raw.db") as external:
    assert external.execute("SELECT value FROM t").fetchall() == [(1,)]
try:
    with db:
        db.execute_void("INSERT INTO t VALUES (2)")
        raise ValueError("rollback")
except ValueError:
    pass
assert db.con is None and db not in _OPEN_DBS
with sqlite3.connect("raw.db") as external:
    assert external.execute("SELECT value FROM t").fetchall() == [(1,)]
memory = SqliteDb(":memory:", debug, no_disk=True)
with memory:
    memory.execute_void("CREATE TABLE t (value)")
memory.close()
assert memory.con is not None
memory.close(force=True)
assert memory.con is None
data = CoverageData(basename="saved")
data.set_context("one")
data.add_lines({"subject.py": {1, 2}})
data.write()
assert not data._dbs
os.rename("saved", "saved-moved")
source = CoverageData(basename="saved-moved")
source.read()
target = CoverageData(basename="merged")
target.update(source)
assert not source._dbs
Path("saved-moved").unlink()
target.write()
os.rename("merged", "merged-moved")
# A merge error still releases the input handle.
source = CoverageData(basename="source")
source.add_lines({"subject.py": {1}})
source.write()
target = CoverageData(basename="target")
with patch.object(source, "_connect", side_effect=DataError("read failure")):
    try:
        target.update(source)
    except DataError:
        pass
assert not source._dbs
Path("source").unlink()
for i in range(2):
    worker = CoverageData(basename=".coverage", suffix=f"worker{i}")
    worker.set_context(f"worker{i}")
    worker.add_lines({"subject.py": {i + 1}})
    worker.write()
merged = CoverageData(basename=".coverage")
combine_parallel_data(merged)
assert not list(Path(".").glob(".coverage.*"))
assert set(merged.lines("subject.py")) == {1, 2}
merged.write()
os.rename(".coverage", "combined-moved")
with db:
    pass
assert db.con is not None and db in _OPEN_DBS
atexit._run_exitfuncs()
assert db.con is None and not _OPEN_DBS
print("SQLITE_HANDLES_PASS")
'''
        result = subprocess.run([sys.executable, "-B", "-c", code], cwd=self.root,
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SQLITE_HANDLES_PASS", result.stdout)

    def test_sqlite_four_source_combinations_and_parallel_coverage_parity(self):
        baseline = None
        for variant in ("stock", "combined"):
            for enabled in ("off", "on"):
                with self.subTest(variant=variant, keepopen=enabled):
                    options = dict(cov_sqlite_keepopen=enabled, cov_numbits="on")
                    overlay = self.make_overlay(variant, variant + enabled, isolated_cli=True, **options)
                    receipt, snapshot = self.small_trial(overlay, **options)
                    kind = "keepopen" if enabled == "on" else "stock"
                    self.assertEqual(receipt["sqlitedb_variant"], kind)
                    self.assertEqual(receipt["sqlitedb_path"], str(overlay / "coverage" / "sqlitedb.py"))
                    self.assertEqual(receipt["sqlitedb_sha256"], lab.check_source(
                        overlay / "coverage" / "sqlitedb.py", lab.SQLITEDB_SHA256[kind]))
                    key = lab.VARIANTS[variant][1] + ("+keepopen" if enabled == "on" else "")
                    lab.check_source(overlay / "coverage" / "sqldata.py", lab.SQLDATA_SHA256[key])
                    self.assertFalse(list(self.root.glob(".coverage.*")), "Worker data files not deleted after combine")
                    baseline = snapshot if baseline is None else baseline
                    self.assertEqual(snapshot, baseline)

    def test_buffered_collector_and_data_lifecycle_with_each_sqlite_mode(self):
        for keepopen in ("off", "on"):
            with self.subTest(keepopen=keepopen):
                overlay = self.make_overlay("combined", "buffered-unit-" + keepopen, cov_sqlite_keepopen=keepopen,
                                            cov_buffered_lines="on")
                result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "buffered_fixture.py", "-v"],
                                        cwd=self.root, env={**os.environ, "PYTHONPATH": str(overlay)},
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Ran 11 tests", result.stderr)

    def test_buffered_patch_all_eight_combinations_apply_in_any_order(self):
        source = self.source_packages[1]
        for bitmap, keepopen, buffered in itertools.product((False, True), repeat=3):
            names = (["coverage-bitmap.patch"] if bitmap else []) + (
                ["coverage-sqlite-keepopen.patch"] if keepopen else []) + (
                ["coverage-buffered-lines.patch"] if buffered else [])
            kind = ("bitmap" if bitmap else "stock") + ("+keepopen" if keepopen else "") + ("+buffered" if buffered else "")
            for index, order in enumerate(itertools.permutations(names)):
                with self.subTest(variant=kind, order=order):
                    folder = self.root / f"composition-{kind}-{index}"
                    (folder / "coverage").mkdir(parents=True)
                    for name in ("sqldata.py", "sqlitedb.py", "collector.py"):
                        (folder / "coverage" / name).write_bytes((source / name).read_bytes().replace(b"\r\n", b"\n"))
                    for name in order:
                        subprocess.run([shutil.which("git"), "-c", "core.autocrlf=false", "apply", "--no-index", "-p1", "-"],
                                       cwd=folder, input=(ROOT / name).read_text(encoding="utf-8").encode(), check=True,
                                       capture_output=True)
                    lab.check_source(folder / "coverage" / "sqldata.py", lab.SQLDATA_SHA256[kind])
                    lab.check_source(folder / "coverage" / "collector.py", lab.COLLECTOR_SHA256["buffered" if buffered else "stock"])

    def test_buffered_lines_eight_variants_and_all_optimizations_keep_context_coverage(self):
        baseline = None
        for variant, keepopen, buffered in itertools.product(("stock", "combined"), ("off", "on"), ("off", "on")):
            with self.subTest(variant=variant, keepopen=keepopen, buffered=buffered):
                options = dict(cov_sqlite_keepopen=keepopen, cov_buffered_lines=buffered)
                overlay = self.make_overlay(variant, f"buffered-{variant}-{keepopen}-{buffered}", isolated_cli=True, **options)
                receipt, snapshot = self.small_trial(overlay, "2", **options)
                kind = "buffered" if buffered == "on" else "stock"
                self.assertEqual(receipt["cov_buffered_lines"], buffered)
                self.assertEqual(receipt["collector_variant"], kind)
                self.assertEqual(receipt["collector_path"], str(overlay / "coverage" / "collector.py"))
                self.assertEqual(receipt["collector_sha256"], lab.check_source(
                    overlay / "coverage" / "collector.py", lab.COLLECTOR_SHA256[kind]))
                baseline = snapshot if baseline is None else baseline
                self.assertEqual(snapshot, baseline)
        if WINDOWS_RUNTIME_SUPPORTED:
            options.update(cov_winabs="on", realpath_variant="exact", proactor_wakeup="iocp", cov_numbits="on",
                           xdist_parallel_start="on", xdist_early_exit="on")
            overlay = self.make_overlay("combined", "all-with-buffered", isolated_cli=True, **options)
            receipt, snapshot = self.small_trial(overlay, "2", **options)
            self.assertEqual(snapshot, baseline)
            self.assertEqual(receipt["realpath_workers"], 2)
            self.assertEqual(receipt["proactor_workers"], 2)
            self.assertEqual(receipt["sqldata_variant"], "bitmap+keepopen+buffered")

    def test_buffered_attestation_rejects_wrong_loaded_receipts_and_changed_sources(self):
        overlay = self.make_overlay("combined", "buffered-attestation", cov_buffered_lines="on")
        metrics = self.root / "metrics.csv"
        metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
        receipt = dict(lab.identity(overlay, cov_buffered_lines="on"),
                       coverage_report_time_s=0.2, coverage_bitmap_read_time_s=0.1)
        trials = self.root / "trials.jsonl"
        output = self.root / "receipt.json"
        for key, value in (("collector_variant", "stock"), ("collector_sha256", "bad"), ("collector_path", "elsewhere")):
            with self.subTest(key=key):
                (overlay / "loaded.json").write_text(json.dumps(dict(receipt, **{key: value})), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "identity"):
                    lab.finalize(overlay, metrics, trials, output, "2", 1, 0, cov_buffered_lines="on")
        (overlay / "loaded.json").write_text(json.dumps(receipt), encoding="utf-8")
        for name in ("collector.py", "sqldata.py"):
            with self.subTest(source=name):
                path = overlay / "coverage" / name
                before = path.read_bytes()
                path.write_bytes(before + b"\n# changed after preparation\n")
                try:
                    with self.assertRaisesRegex(ValueError, "SHA-256"):
                        lab.finalize(overlay, metrics, trials, output, "2", 1, 0, cov_buffered_lines="on")
                finally:
                    path.write_bytes(before)
        self.assertFalse(trials.exists())
        self.assertFalse(output.exists())

    def test_xdist_parallel_start_fallback_order_and_error_cleanup(self):
        overlay = self.make_overlay("combined", "startup-unit", xdist_parallel_start="on")
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "xdist_fixture.py", "ParallelStartupTests", "-v"],
                                cwd=self.root, env={**os.environ, "PYTHONPATH": str(overlay)},
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 3 tests", result.stderr)

    def test_xdist_parallel_start_real_workers_and_coverage_parity(self):
        baseline = None
        for enabled in ("off", "on"):
            for workers in ("2", "4"):
                with self.subTest(parallel=enabled, workers=workers):
                    options = dict(xdist_parallel_start=enabled, cov_numbits="on", cov_sqlite_keepopen="on")
                    overlay = self.make_overlay("combined", f"startup-{enabled}-{workers}", isolated_cli=True, **options)
                    receipt, snapshot = self.small_trial(overlay, workers, **options)
                    self.assertEqual(receipt["xdist_parallel_start"], enabled)
                    if enabled == "on":
                        self.assertEqual(receipt["xdist_workermanage_variant"], "parallel")
                        self.assertEqual(receipt["xdist_workermanage_path"], str(overlay / "xdist" / "workermanage.py"))
                        self.assertEqual(receipt["xdist_workermanage_sha256"], lab.WORKERMANAGE_SHA256["parallel"])
                    else:
                        self.assertFalse((overlay / "xdist").exists())
                    baseline = snapshot if baseline is None else baseline
                    self.assertEqual(snapshot, baseline)

    def test_early_exit_reaps_and_wraps_sessionfinish_independent_of_parallel_start(self):
        for parallel in ("off", "on"):
            with self.subTest(parallel=parallel):
                overlay = self.make_overlay("combined", "teardown-unit-" + parallel,
                                            xdist_parallel_start=parallel, xdist_early_exit="on")
                result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "xdist_fixture.py",
                                         "EarlyExitTests", "ParallelStartupTests", "-v"],
                                        cwd=self.root, env={**os.environ, "PYTHONPATH": str(overlay)},
                                        capture_output=True, text=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn("Ran 6 tests", result.stderr)

    def test_xdist_four_combinations_and_all_optimizations_keep_coverage(self):
        baseline = None
        for parallel in ("off", "on"):
            for early in ("off", "on"):
                with self.subTest(parallel=parallel, early=early):
                    options = dict(xdist_parallel_start=parallel, xdist_early_exit=early,
                                   cov_numbits="on", cov_sqlite_keepopen="on")
                    overlay = self.make_overlay("combined", f"both-{parallel}-{early}", isolated_cli=True, **options)
                    receipt, snapshot = self.small_trial(overlay, "4", **options)
                    self.assertEqual(receipt["xdist_early_exit"], early)
                    if parallel == "on" or early == "on":
                        kind = lab.xdist_manager_variant(parallel, early)
                        self.assertEqual(receipt["xdist_workermanage_variant"], kind)
                        self.assertEqual(receipt["xdist_workermanage_sha256"], lab.WORKERMANAGE_SHA256[kind])
                        dkind = "early_exit" if early == "on" else "stock"
                        self.assertEqual(receipt["xdist_dsession_variant"], dkind)
                        self.assertEqual(receipt["xdist_dsession_sha256"], lab.DSESSION_SHA256[dkind])
                    baseline = snapshot if baseline is None else baseline
                    self.assertEqual(snapshot, baseline)
        if WINDOWS_RUNTIME_SUPPORTED:
            options.update(cov_winabs="on", realpath_variant="exact", proactor_wakeup="iocp")
            overlay = self.make_overlay("combined", "all-optimizations", isolated_cli=True, **options)
            receipt, snapshot = self.small_trial(overlay, "4", **options)
            self.assertEqual(snapshot, baseline)
            self.assertEqual(receipt["realpath_workers"], 4)
            self.assertEqual(receipt["proactor_workers"], 4)
            self.assertEqual(receipt["xdist_workermanage_variant"], "parallel+early_exit")

    def test_no_duplicate_coverage_patches_compose_in_both_orders_and_restore_spawn_environment(self):
        xdist = lab.venv_package("pytest-xdist", "xdist", "3.8.0")
        for early, no_dup in itertools.product(("off", "on"), repeat=2):
            for reverse in (False, True):
                root = self.root / f"patch-{early}-{no_dup}-{reverse}"
                shutil.copytree(xdist, root / "xdist", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                manager, session = root / "xdist" / "workermanage.py", root / "xdist" / "dsession.py"
                manager.write_bytes(manager.read_bytes().replace(b"\r\n", b"\n"))
                patches = (["xdist-early-exit.patch"] if early == "on" else []) + (["xdist-no-dup-cov.patch"] if no_dup == "on" else [])
                for name in reversed(patches) if reverse else patches:
                    lab.apply_delta(shutil.which("git"), root, session, name, 1)
                lab.check_source(session, lab.DSESSION_SHA256[lab.xdist_session_variant(early, no_dup)])
        overlay = self.make_overlay("combined", "no-dup", isolated_cli=True, xdist_no_dup_cov="on")
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "xdist_fixture.py",
                                 "WorkerCoverageStartupTests", "-v"],
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("skipped", result.stderr)
        receipt, _ = self.small_trial(overlay, xdist_no_dup_cov="on")
        self.assertEqual(receipt["xdist_dsession_variant"], "no_dup_cov")
        self.assertEqual(receipt["xdist_dsession_sha256"], lab.DSESSION_SHA256["no_dup_cov"])
        self.assertEqual(receipt["xdist_dsession_path"], str(overlay / "xdist" / "dsession.py"))
        self.assertEqual(receipt["xdist_workermanage_variant"], "stock")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            lab.prepare(self.root / "combined", xdist_no_dup_cov="invalid")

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
            for package in ("coverage", "pytest_cov"):
                for source in (overlay / package).rglob("*.py"):
                    bytecode = Path(importlib.util.cache_from_source(str(source))).read_bytes()
                    self.assertEqual(marshal.loads(bytecode[16:]),
                                     compile(source.read_bytes(), str(source), "exec", dont_inherit=True))
            with self.assertRaises(FileExistsError):
                with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f"):
                    lab.prepare(overlay)
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))

    def test_sysmon_lifecycle_fallbacks_and_worker_exit_order(self):
        options = dict(cov_sysmon="on", xdist_fast_worker_exit="on", xdist_no_dup_cov="on", xdist_early_exit="on")
        overlay = self.make_overlay("combined", "lifecycle", isolated_cli=True, **options)
        shutil.copyfile(ROOT / "tests" / "sysmon_subject.py", self.root / "subject.py")
        for fixture in ("sysmon_fixture.py", "worker_exit_fixture.py"):
            result = subprocess.run([sys.executable, "-B", ROOT / "tests" / fixture, "-v"],
                                    cwd=self.root, env={**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root)},
                                    capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("skipped", result.stderr)

    def test_sysmon_resumed_frames_and_generator_contexts_match_ctracer(self):
        shutil.copyfile(ROOT / "tests" / "sysmon_subject.py", self.root / "subject.py")
        script = r'''
import coverage, json, subject
cov = coverage.Coverage(config_file=False, source=["subject"], data_file=None)
cov.set_option("run:core", "ctrace")
cov.start()
try:
    cov.switch_context("paused-frame")
    subject.pause_inside(cov._collector.pause, cov._collector.resume)
    for name in ("generate", "single_generate"):
        generator = getattr(subject, name)()
        cov.switch_context(name + "-first")
        next(generator)
        cov.switch_context(name + "-second")
        next(generator)
        cov.switch_context(name + "-last")
        list(generator)
    generator = subject.generate()
    cov.switch_context("suspended-first")
    next(generator)
    cov._collector.pause()
    cov._collector.resume()
    cov.switch_context("suspended-second")
    next(generator)
finally:
    cov.stop()
data = cov.get_data()
print(json.dumps(sorted((context, line) for file in data.measured_files()
                        for line, contexts in data.contexts_by_lineno(file).items() for context in contexts)))
'''
        baseline = None
        for enabled in ("off", "on"):
            overlay = self.make_overlay("combined", "resumed-" + enabled, cov_sysmon=enabled)
            result = subprocess.run([sys.executable, "-B", "-c", script],
                                    env={**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root)},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            snapshot = json.loads(result.stdout)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)

    def test_pytest_cov_lifecycle_patch_combinations_compose_in_both_orders(self):
        for early, no_dup, reverse in itertools.product(("off", "on"), ("off", "on"), (False, True)):
            root = self.root / f"cov-plugin-{early}-{no_dup}-{reverse}"
            root.mkdir()
            shutil.copytree(self.source_packages[0], root / "pytest_cov", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            target = root / "pytest_cov" / "plugin.py"
            patches = (["pytest-cov-no-dup-worker.patch"] if no_dup == "on" else []) + (["pytest-cov-early-exit.patch"] if early == "on" else [])
            for name in reversed(patches) if reverse else patches:
                lab.apply_delta(shutil.which("git"), root, target, name, 1)
            lab.check_source(target, lab.PLUGIN_SHA256[lab.xdist_session_variant(early, no_dup)])

    def test_sysmon_attestation_rejects_stopped_tracer_and_modified_sources(self):
        options = dict(cov_sysmon="on", xdist_fast_worker_exit="on", xdist_no_dup_cov="on", xdist_early_exit="on")
        overlay = self.make_overlay("combined", "sysmon-identity", **options)
        (self.root / "subject.py").write_text("value = 42\n")
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        env.pop("PYTEST_CURRENT_TEST", None)
        for worker in (False, True):
            script = ("import coverage, hobl_cov_lab\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
                      "cov = coverage.Coverage(config_file=False, source=['subject']); cov.start(); cov.stop()\n"
                      "plugin = SimpleNamespace(cov_controller=SimpleNamespace(cov=cov))\n"
                      "config = SimpleNamespace(rootpath=Path.cwd(), pluginmanager=SimpleNamespace(getplugin=lambda name: plugin))\n"
                      + ("config.workerinput = {'workerid':'gw0'}\n" if worker else "")
                      + "hobl_cov_lab.pytest_sessionstart(SimpleNamespace(config=config))\n")
            result = subprocess.run([sys.executable, "-B", "-c", script], env=env, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Expected active SysMonitor", result.stderr)
        for name in ("coverage/core.py", "coverage/sysmon.py", "pytest_cov/plugin.py", "xdist/remote.py"):
            path = overlay / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n# modified\n")
            try:
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    lab.identity(overlay, **options)
            finally:
                path.write_bytes(original)
        for name in ("cov_sysmon", "xdist_fast_worker_exit"):
            with self.assertRaisesRegex(ValueError, "Invalid"):
                lab.prepare(self.root / "combined", **{name: "invalid"})

    def test_sysmon_exact_context_parity_and_worker_shutdown_matrix(self):
        shutil.copyfile(ROOT / "tests" / "sysmon_subject.py", self.root / "subject.py")
        (self.root / "tests" / "test_telemetry").mkdir(parents=True)
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "_subprocess.py").write_text(
            "import os, coverage\nfrom subject import exercise, child_only\n"
            "assert coverage.Coverage.current()._collector.tracer_name() == os.environ['EXPECTED_TRACER']\n"
            "exercise()\nassert child_only() == 'telemetry'\nos._exit(0)\n", encoding="utf-8")
        (self.root / "conftest.py").write_text(
            "import atexit, os\nfrom pathlib import Path\n"
            "def pytest_configure(config):\n"
            "    if hasattr(config, 'workerinput'):\n"
            "        path = Path('exit-' + config.workerinput['workerid'])\n"
            "        atexit.register(path.write_text, 'handlers-ran')\n"
            "        native = __import__(os.name)\n"
            "        original_exit = native._exit\n"
            "        def record_exit(code):\n"
            "            assert path.read_text() == 'handlers-ran'\n"
            "            Path('raw-' + config.workerinput['workerid']).write_text(str(code))\n"
            "            original_exit(code)\n"
            "        native._exit = record_exit\n", encoding="utf-8")
        (self.root / "test_subject.py").write_text(
            "import asyncio, os, subprocess, sys, coverage, pytest\n"
            "import subject\n"
            "from coverage.collector import Collector\n"
            "@pytest.mark.parametrize('repeat', range(4))\n"
            "def test_context(repeat):\n"
            "    expected = os.environ['EXPECTED_TRACER']\n"
            "    assert coverage.Coverage.current()._collector.tracer_name() == expected\n"
            "    if os.environ.get('PYTEST_XDIST_WORKER'):\n"
            "        assert len(Collector._collectors) == (1 if os.environ['NO_DUP'] == 'on' else 3)\n"
            "    subject.exercise()\n"
            "    assert asyncio.run(subject.coroutine()) == 4\n"
            "def test_telemetry():\n"
            "    subprocess.run([sys.executable, '-m', 'tests.test_telemetry._subprocess'], check=True)\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text(
            "[run]\ncore = ctrace\nsource = subject\npatch =\n    subprocess\n    _exit\n", encoding="utf-8")
        baseline = None
        cases = [("0", "off", "on", "on", "on"), ("0", "on", "on", "on", "on"),
                 ("2", "on", "on", "on", "on"), ("2", "off", "on", "on", "on"),
                 ("2", "on", "off", "on", "on"), ("2", "on", "on", "off", "on"),
                 ("2", "on", "on", "on", "off"), ("2", "on", "on", "off", "off")]
        for workers, sysmon, fast_exit, early, no_dup in cases:
            options = dict(cov_sysmon=sysmon, xdist_fast_worker_exit=fast_exit, xdist_early_exit=early,
                           xdist_no_dup_cov=no_dup, xdist_parallel_start="on", cov_numbits="on",
                           cov_sqlite_keepopen="on", cov_buffered_lines="on")
            label = "-".join((workers, sysmon, fast_exit, early, no_dup))
            overlay = self.make_overlay("combined", "ctx-" + label, isolated_cli=True, **options)
            tracer = "SysMonitor" if sysmon == "on" else "CTracer"
            env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                   "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1",
                   "EXPECTED_TRACER": tracer, "NO_DUP": no_dup}
            env.pop("PYTEST_CURRENT_TEST", None)
            for path in self.root.glob("exit-gw*"):
                path.unlink()
            for path in self.root.glob("raw-gw*"):
                path.unlink()
            result = subprocess.run([sys.executable, "-m", "pytest", "-n", workers, "--dist",
                                     "no" if workers == "0" else "loadgroup", "--cov", "--cov-context=test",
                                     "--cov-report=term", "test_subject.py"],
                                    cwd=self.root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, label + "\n" + result.stdout + result.stderr)
            self.assertIn("5 passed", result.stdout)
            self.assertNotRegex(result.stdout + result.stderr, "SQLITE_CANTOPEN|DataError|INTERNALERROR")
            from coverage import CoverageData
            data = CoverageData(basename=str(self.root / ".coverage"))
            data.read()
            snapshot = sorted((Path(file).name, context, line)
                              for file in data.measured_files() for line, contexts in data.contexts_by_lineno(file).items()
                              for context in contexts)
            data.close(force=True)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline, label)
            self.assertEqual(sorted(p.name for p in self.root.glob("exit-gw*")), [f"exit-gw{i}" for i in range(int(workers))])
            self.assertEqual(sorted(p.name for p in self.root.glob("raw-gw*")),
                             [f"raw-gw{i}" for i in range(int(workers))] if fast_exit == "on" else [])
            metrics = self.root / "metrics.csv"
            metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
            receipt = self.root / "receipt.json"
            lab.finalize(overlay, metrics, self.root / "trials.jsonl", receipt, workers, 1, 0, **options)
            saved = json.loads(receipt.read_text())
            self.assertEqual(saved["tracer_class"], tracer)
            self.assertEqual(saved["xdist_fast_worker_exit"], fast_exit)
            self.assertEqual(saved["pytest_cov_plugin_variant"], lab.xdist_session_variant(early, no_dup))
            for relative, key in (("coverage/core.py", "core_sha256"), ("coverage/sysmon.py", "sysmon_sha256"),
                                  ("xdist/remote.py", "xdist_remote_sha256")):
                self.assertEqual(saved[key], hashlib.sha256((overlay / relative).read_bytes()).hexdigest())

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
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")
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
                    snapshot = {Path(file).name: (sorted(data.lines(file)), {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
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
            with self.assertRaisesRegex(ValueError, "Windows"):
                lab.prepare(self.root / "combined", proactor_wakeup="iocp")
            with self.assertRaisesRegex(ValueError, "Windows"):
                lab.prepare(self.root / "combined", win_nt_finalpath="on")
            with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                lab.prepare(self.root / "combined", protobuf_upb="on")
            overlay = self.make_overlay("stock")
        self.assertEqual(lab.identity(overlay)["files_variant"], "stock")
        self.assertFalse((overlay / "realpath").exists())
        self.assertFalse((overlay / "sitecustomize.py").exists())

    def test_disabled_protobuf_rejects_unexpected_overlay_namespace(self):
        overlay = self.make_overlay("stock", "protobuf-off")
        (overlay / "google").mkdir()
        with self.assertRaisesRegex(ValueError, "Disabled protobuf"):
            lab.identity(overlay)
        config = SimpleNamespace(rootpath=self.root)
        for worker in (False, True):
            if worker:
                config.workerinput = {"workerid": "gw0"}
            with patch.object(lab, "__file__", str(overlay / "hobl_cov_lab.py")), \
                    patch.dict(os.environ, {"PYTEST_CURRENT_TEST": ""}):
                with self.assertRaisesRegex(RuntimeError, "Disabled protobuf"):
                    lab.pytest_sessionstart(SimpleNamespace(config=config))
        with self.assertRaisesRegex(ValueError, "Invalid"):
            lab.prepare(self.root / "combined", protobuf_upb="invalid")
        with patch.object(sysconfig, "get_platform", return_value="win-amd64"):
            with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                lab.prepare(self.root / "combined", protobuf_upb="on")

    def test_argon2_neon_guard_and_real_pytest_receipt_attestation(self):
        overlay = self.make_overlay("stock", "argon2-off")
        (overlay / "_argon2_cffi_bindings").mkdir()
        with self.assertRaisesRegex(ValueError, "Disabled Argon2 NEON"):
            lab.identity(overlay)
        with self.assertRaisesRegex(ValueError, "Invalid"):
            lab.prepare(self.root / "combined", argon2_neon="invalid")
        with patch.object(sysconfig, "get_platform", return_value="win-amd64"):
            with self.assertRaisesRegex(ValueError, "Windows ARM64"):
                lab.prepare(self.root / "combined", argon2_neon="on")
        if not (sys.platform == "win32" and sysconfig.get_platform() == "win-arm64"):
            return
        try:
            from importlib.metadata import distribution
            if distribution("argon2-cffi-bindings").version != "25.1.0":
                return
        except Exception:
            return
        cache = self.root / "argon2-cache"
        active = self.make_overlay("stock", "argon2-on", argon2_neon="on", argon2_cache=cache)
        receipt, _ = self.small_trial(active, workers="2", argon2_neon="on")
        self.assertEqual(receipt["argon2_neon"], "on")
        self.assertEqual(receipt["argon2_sdist_sha256"], "b957f3e6ea4d55d820e40ff76f450952807013d361a65d7f28acc0acbf29229d")
        self.assertEqual(receipt["argon2_neon_path"], str(active / "_argon2_cffi_bindings" / "_ffi.pyd"))
        self.assertEqual(receipt["argon2_neon_sha256"], hashlib.sha256((active / "_argon2_cffi_bindings" / "_ffi.pyd").read_bytes()).hexdigest())

    def test_socketserver_wakeup_and_xdist_slow_interleave_guards_and_receipts(self):
        with self.assertRaisesRegex(ValueError, "xdist_slow_interleave=on requires xdist_file_dispatch=on"):
            self.make_overlay("stock", "bad-interleave", xdist_file_dispatch="off", xdist_slow_interleave="on")
        off_overlay = self.make_overlay("stock", "ss-off")
        (off_overlay / "socketserver.py").write_text("# stray\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Disabled socketserver_wakeup"):
            lab.identity(off_overlay)

        overlay = self.make_overlay("combined", "ss-interleave-on",
                                    xdist_file_dispatch="on", socketserver_wakeup="on", xdist_slow_interleave="on")
        with patch.dict(os.environ, {"HOBL_XDIST_SLOW_INTERLEAVE": "on"}):
            receipt, _ = self.small_trial(overlay, workers="2",
                                          xdist_file_dispatch="on", socketserver_wakeup="on", xdist_slow_interleave="on")
        self.assertEqual(receipt["socketserver_wakeup"], "on")
        self.assertEqual(receipt["socketserver_path"], str(overlay / "socketserver.py"))
        self.assertEqual(receipt["socketserver_sha256"],
                         hashlib.sha256((overlay / "socketserver.py").read_bytes()).hexdigest())
        self.assertEqual(receipt["xdist_slow_interleave"], "on")

    def test_native_overlay_runtime_guards_reject_unverified_versions(self):
        import hobl_realpath_lab as realpath
        import hobl_proactor_lab as proactor
        import hobl_finalpath_lab as finalpath
        for helper in (realpath, proactor, finalpath):
            for version in ((3, 12, 9), (3, 12, 11), (3, 13, 16), (3, 14, 0), (3, 14, 9), (3, 14, 11), (3, 15, 1), (3, 15, 3)):
                with self.subTest(helper=helper.__name__, version=version), \
                        patch.object(helper.sys, "version_info", version):
                    with self.assertRaisesRegex(ValueError, "3.12.10, 3.13.17, 3.14.10 or 3.15.2"):
                        helper.check_runtime()
            with patch.object(helper.sys, "platform", "darwin"):
                with self.assertRaisesRegex(ValueError, "Windows"):
                    helper.check_runtime()

    def test_cross_platform_flags_with_darwin_prepare_finalize_and_real_subprocess_coverage(self):
        (self.root / "subject.py").write_text(
            "def answer(value):\n    if value == 3:\n        return 43\n    return 40 + value\n", encoding="utf-8")
        (self.root / "telemetry.py").write_text(
            "import os, coverage\nfrom coverage.collector import Collector\n"
            "assert os.environ.get('COVERAGE_PROCESS_CONFIG')\n"
            "assert len(Collector._collectors) == 1\n"
            "from subject import answer\nassert answer(3) == 43\nos._exit(0)\n", encoding="utf-8")
        (self.root / "test_subject.py").write_text(
            "import os, sys, subprocess, coverage\nfrom subject import answer\n"
            "def test_one():\n"
            "    assert hasattr(coverage.process_startup, 'coverage') == (os.environ['NO_DUP'] == 'off')\n"
            "    assert answer(1) == 41\n"
            "def test_two(): assert answer(2) == 42\n"
            "def test_child(): subprocess.run([sys.executable, '-m', 'telemetry'], check=True)\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text(
            "[run]\ncore = ctrace\nsource = subject\npatch =\n    subprocess\n    _exit\n", encoding="utf-8")
        resources = self.root / "resources"
        resources.mkdir()
        for name in ("hobl_cov_lab.py", "report-reuse.patch", "coverage-bitmap.patch",
                     "coverage-numbits.patch", "coverage-sqlite-keepopen.patch", "coverage-buffered-lines.patch",
                     "xdist-parallel-start.patch", "xdist-early-exit.patch", "xdist-no-dup-cov.patch",
                     "pytest-cov-no-dup-worker.patch", "pytest-cov-early-exit.patch",
                     "coverage-sysmon-ctx.patch", "xdist-fast-worker-exit.patch"):
            shutil.copyfile(ROOT / name, resources / name)
        baseline = None
        git = shutil.which("git")
        for enabled in ("off", "on"):
            cross_platform = dict.fromkeys(("cov_numbits", "cov_sqlite_keepopen", "xdist_parallel_start",
                                           "xdist_early_exit", "cov_buffered_lines", "xdist_no_dup_cov"), enabled)
            windows_only = dict.fromkeys(("cov_winabs", "realpath_variant", "proactor_wakeup", "win_nt_finalpath"), "off")
            options = dict(cross_platform, **windows_only)
            with patch.object(lab.sys, "platform", "darwin"), patch.object(lab.shutil, "which", return_value=git), \
                    patch.object(lab, "__file__", str(resources / "hobl_cov_lab.py")), \
                    patch.object(lab, "load_helper", side_effect=AssertionError("Windows helper loaded on macOS")):
                overlay = self.make_overlay("combined" if enabled == "on" else "stock",
                                            "darwin-" + enabled, **options)
            self.assertFalse((overlay / "sitecustomize.py").exists())
            self.assertFalse((overlay / "realpath").exists())
            self.assertFalse((overlay / "proactor").exists())
            self.assertEqual(list(overlay.rglob("*_lab.py")), [overlay / "hobl_cov_lab.py"])
            env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                   "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1", "NO_DUP": enabled}
            env.pop("PYTEST_CURRENT_TEST", None)
            result = subprocess.run([sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
                                     "--cov", "--cov-context=test", "--cov-report=term", "test_subject.py"],
                                    cwd=self.root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("3 passed", result.stdout)
            from coverage import CoverageData
            data = CoverageData(basename=str(self.root / ".coverage"))
            data.read()
            snapshot = {Path(file).name: (sorted(data.lines(file)),
                        {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
                        for file in data.measured_files()}
            data.close(force=True)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)
            self.assertEqual(snapshot["subject.py"][0], [1, 2, 3, 4], "Telemetry _exit lost its branch coverage")
            metrics, receipt = self.root / "metrics.csv", self.root / "receipt.json"
            metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
            with patch.object(lab.sys, "platform", "darwin"), \
                    patch.object(lab, "load_helper", side_effect=AssertionError("Windows helper verified on macOS")):
                lab.finalize(overlay, metrics, self.root / "trials.jsonl", receipt, "2", 1, 0, **options)
            saved = json.loads(receipt.read_text())
            self.assertTrue(all(saved[key] == value for key, value in options.items()))
            if enabled == "on":
                self.assertEqual(saved["sqldata_variant"], "bitmap+keepopen+buffered")
                self.assertEqual(saved["numbits_variant"], "int_or")
                self.assertEqual(saved["collector_variant"], "buffered")
                self.assertEqual(saved["xdist_workermanage_variant"], "parallel+early_exit")
                self.assertEqual(saved["xdist_dsession_variant"], "early_exit+no_dup_cov")
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_windows_only_profile_matches_mock_darwin_stock_with_real_workers(self):
        if sysconfig.get_platform() != "win-arm64":
            self.skipTest("Windows-only preset includes native ARM64 protobuf")
        cross_platform = dict.fromkeys(
            ("cov_numbits", "cov_sqlite_keepopen", "xdist_parallel_start", "xdist_early_exit",
             "cov_buffered_lines", "xdist_no_dup_cov", "cov_sysmon", "xdist_fast_worker_exit"), "off")
        windows_only = dict(cov_winabs="on", realpath_variant="exact", proactor_wakeup="iocp",
                            win_nt_finalpath="on", protobuf_upb="on")
        stock = {**cross_platform, **dict.fromkeys(windows_only, "off")}
        # Mock only the helper's platform; child interpreters still execute natively.
        darwin = SimpleNamespace(**{**vars(sys), "platform": "darwin"})
        with patch.object(lab, "sys", darwin), \
                patch.object(lab, "load_helper", side_effect=AssertionError("Stock Mac loaded a Windows helper")):
            mac = self.make_overlay("stock", "profile-mac-stock", **stock)
            mac_receipt, baseline = self.small_trial(mac, workers="2", **stock)
        self.assertEqual(mac_receipt["variant"], "stock")
        self.assertEqual(mac_receipt["tracer_class"], "CTracer")
        self.assertTrue(all(mac_receipt[name] == value for name, value in stock.items()))
        self.assertFalse((mac / "xdist").exists() or (mac / "google").exists() or (mac / "sitecustomize.py").exists())
        options = {**cross_platform, **windows_only}
        windows = self.make_overlay("stock", "profile-windows-only", isolated_cli=True,
                                    protobuf_cache=self.root / "upb-cache", **options)
        receipt, snapshot = self.small_trial(windows, workers="2", **options)
        self.assertEqual(snapshot, baseline)
        self.assertEqual(receipt["variant"], "stock")
        self.assertTrue(all(receipt[name] == value for name, value in options.items()))
        self.assertEqual(receipt["tracer_class"], "CTracer")
        self.assertEqual(receipt["report_variant"], "stock")
        self.assertEqual(receipt["reader_variant"], "stock")
        self.assertEqual(receipt["pytest_cov_plugin_variant"], "stock")
        self.assertEqual(receipt["collector_variant"], "stock")
        self.assertEqual(receipt["realpath_workers"], 2)
        self.assertEqual(receipt["proactor_workers"], 2)
        self.assertEqual(receipt["protobuf_upb_impl"], "upb")
        self.assertFalse((windows / "xdist").exists())

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_version_keyed_realpath_and_iocp_fingerprints_and_settings(self):
        import ntpath
        import sysconfig
        import hobl_realpath_lab as realpath
        import hobl_proactor_lab as proactor
        version = sys.version_info[:3]
        stdlib = Path(sysconfig.get_path("stdlib"))
        lab.check_source(stdlib / "ntpath.py", realpath.SOURCE_SHA256[version]["stock"])
        self.assertEqual(hashlib.sha256(marshal.dumps(ntpath.realpath.__code__, 2)).hexdigest(),
                         realpath.CODE_SHA256[version]["stock"])
        for name, digest in proactor.STOCK_SHA256[version].items():
            lab.check_source(stdlib / "asyncio" / name, digest)
        overlay = self.make_overlay("combined", "runtime-fingerprints", isolated_cli=True,
                                    realpath_variant="exact", proactor_wakeup="iocp")
        lab.check_source(overlay / "realpath" / "ntpath.py", realpath.SOURCE_SHA256[version]["exact"])
        self.assertEqual(hashlib.sha256((overlay / "realpath" / "code.bin").read_bytes()).hexdigest(),
                         realpath.CODE_SHA256[version]["exact"])
        for name, digest in proactor.IOCP_SHA256[version].items():
            lab.check_source(overlay / "proactor" / name, digest)
        other = (3, 13, 17) if version == (3, 12, 10) else (3, 12, 10)
        for component in ("realpath", "proactor"):
            path = overlay / component / "settings.json"
            original = path.read_bytes()
            settings = json.loads(original)
            self.assertEqual(settings["python_version"], list(version))
            settings["python_version"] = list(other)
            path.write_text(json.dumps(settings), encoding="utf-8")
            try:
                # Importing coverage triggers realpath; IOCP is activated by sitecustomize.
                result = subprocess.run([sys.executable, "-B", "-c", "import coverage; print('MUST_NOT_PASS')"],
                                        env={**os.environ, "PYTHONPATH": str(overlay)},
                                        capture_output=True, text=True, timeout=30)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertNotIn("MUST_NOT_PASS", result.stdout)
            finally:
                path.write_bytes(original)

    @unittest.skipUnless(sys.platform == "win32" and sys.version_info[:3] == (3, 15, 2), "Requires Windows CPython 3.15.2")
    def test_realpath315_preserves_positional_only_and_all_but_last(self):
        baseline = None
        code = r'''
import inspect, json, ntpath, os
from pathlib import Path
import coverage
assert inspect.signature(ntpath.realpath).parameters["path"].kind is inspect.Parameter.POSITIONAL_ONLY
try:
    ntpath.realpath(path=".")
except TypeError:
    pass
else:
    raise AssertionError("realpath unexpectedly accepts path keyword")
root = Path.cwd()
results = []
for relative in ("present.txt", "missing.txt", "missing_parent/leaf.txt"):
    for strict in (False, True, ntpath.ALLOW_MISSING, ntpath.ALL_BUT_LAST):
        try:
            results.append(ntpath.realpath(root / relative, strict=strict))
        except OSError as error:
            results.append([type(error).__name__, error.winerror])
print(json.dumps(results))
'''
        (self.root / "present.txt").touch()
        for variant in ("stock", "exact"):
            overlay = self.make_overlay("stock", "315-semantics-" + variant, realpath_variant=variant, isolated_cli=True)
            result = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": str(overlay)},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            snapshot = json.loads(result.stdout)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)

    def test_jit_receipt_matches_actual_pytest_and_rejects_mismatches(self):
        requested = lab.JIT_SELECTION
        options = dict(python_jit=requested, cov_sysmon="on")
        overlay = self.make_overlay("combined", "jit-receipt", isolated_cli=True, **options)
        receipt, _ = self.small_trial(overlay, **options)
        self.assertEqual(receipt["python_jit"], requested)
        self.assertIs(receipt["python_jit_enabled"], requested == "on")
        with (self.root / "metrics.csv").open(newline="") as stream:
            metrics = dict(csv.reader(stream))
        self.assertEqual(metrics["python_jit_enabled"], str(requested == "on").lower())
        settings = json.loads((overlay / "settings.json").read_text())
        settings["python_jit"] = "off" if requested == "on" else "on"
        (overlay / "settings.json").write_text(json.dumps(settings))
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        env.pop("PYTEST_CURRENT_TEST", None)
        result = subprocess.run([sys.executable, "-B", "-c",
                                 "from pathlib import Path; from types import SimpleNamespace; import hobl_cov_lab; "
                                 "hobl_cov_lab.pytest_sessionstart(SimpleNamespace(config=SimpleNamespace(rootpath=Path.cwd())))"],
                                env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Python JIT runtime does not match", result.stderr)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_nt_finalpath_native_parity_and_lazy_startup(self):
        overlay = self.make_overlay("combined", "finalpath-native", isolated_cli=True, win_nt_finalpath="on")
        self.assertTrue(Path(importlib.util.cache_from_source(str(overlay / "_hobl_finalpath_lab.py"))).is_file())
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "finalpath_fixture.py", "-v"],
                                env={**os.environ, "PYTHONPATH": str(overlay)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 5 tests", result.stderr)
        self.assertNotIn("skipped", result.stderr)
        code = ("import sys, ntpath, _hobl_finalpath_lab as helper\n"
                "assert helper._api is None and 'ctypes' not in sys.modules\n"
                "assert ntpath._getfinalpathname(sys.executable) == helper._original(sys.executable)\n"
                "assert helper._api is not None\n"
                "import ctypes, sysconfig\n")
        result = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "PYTHONPATH": str(overlay)},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_nt_finalpath_composes_with_iocp_and_realpath_and_rejects_tampering(self):
        baseline = None
        for wakeup, finalpath, realpath in itertools.product(("off", "iocp"), ("off", "on"), ("off", "stock", "exact")):
            options = dict(proactor_wakeup=wakeup, win_nt_finalpath=finalpath, realpath_variant=realpath)
            overlay = self.make_overlay("combined", f"finalpath-{wakeup}-{finalpath}-{realpath}",
                                        isolated_cli=True, **options)
            receipt, snapshot = self.small_trial(overlay, **options)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)
            self.assertEqual(receipt["win_nt_finalpath"], finalpath)
            if finalpath == "on":
                self.assertEqual(receipt["finalpath_path"], str(overlay / "_hobl_finalpath_lab.py"))
                self.assertEqual(receipt["finalpath_sha256"], lab.check_source(overlay / "_hobl_finalpath_lab.py", lab.FINALPATH_SHA256))
                self.assertEqual(sorted(p.name for p in overlay.glob("*.json")), ["loaded.json", "settings.json"])
        overlay = self.make_overlay("combined", "finalpath-tampered", win_nt_finalpath="on")
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        env.pop("PYTEST_CURRENT_TEST", None)
        source = overlay / "_hobl_finalpath_lab.py"
        original = source.read_bytes()
        for worker in (False, True):
            for corruption in ("source", "inactive", "wrong_path", "replaced_code"):
                source.write_bytes(original + (b"\n# modified\n" if corruption == "source" else b""))
                code = ("import ntpath, _hobl_finalpath_lab as helper, hobl_cov_lab as lab\n"
                        "from pathlib import Path\nfrom types import SimpleNamespace\n")
                code += {
                    "source": "",
                    "inactive": "ntpath._getfinalpathname = helper._original\n",
                    "wrong_path": "helper.__file__ = str(Path.cwd() / 'unexpected.py')\n",
                    "replaced_code": "ntpath._getfinalpathname = helper._nt_getfinalpathname = lambda path: path\n",
                }[corruption]
                code += ("config = SimpleNamespace(rootpath=Path.cwd())\n"
                         + ("config.workerinput = {'workerid': 'gw0'}\n" if worker else "")
                         + "lab.pytest_sessionstart(SimpleNamespace(config=config))\n")
                result = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=30)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertRegex(result.stderr, "SHA-256|did not activate|FileNotFoundError")
        source.write_bytes(original + b"\n# modified\n")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            lab.identity(overlay, win_nt_finalpath="on")
        with self.assertRaisesRegex(ValueError, "Invalid"):
            lab.prepare(self.root / "combined", win_nt_finalpath="invalid")

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_all_optimizations_with_real_coverage_subprocess_patch_and_telemetry(self):
        native_upb = sysconfig.get_platform() == "win-arm64"
        protobuf_check = (
            "from google.protobuf.internal.api_implementation import Type\n"
            "from google.protobuf.struct_pb2 import Struct\n"
            "assert Type() == os.environ['PROTOBUF_IMPL']\n"
            "message = Struct(); message.update({'answer': 42})\n"
            "assert Struct.FromString(message.SerializeToString()) == message\n"
        ) if native_upb else ""
        (self.root / "tests" / "test_telemetry").mkdir(parents=True)
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "_subprocess.py").write_text(
            "import coverage, sys, os, asyncio\n"
            "assert os.environ.get('COVERAGE_PROCESS_CONFIG')\n"
            "from coverage.collector import Collector\n"
            "assert len(Collector._collectors) == 1\n"
            "if os.environ['ALL_OPTIMIZED'] == '1':\n"
            "    assert hasattr(asyncio.windows_events.IocpProactor, 'wakeup')\n"
            "    import ntpath, _hobl_finalpath_lab as finalpath\n"
            "    assert ntpath._getfinalpathname is finalpath._nt_getfinalpathname\n"
            "from subject import answer\nassert answer(3) == 43\n" + protobuf_check, encoding="utf-8")
        (self.root / "subject.py").write_text(
            "def answer(value):\n    if value == 3:\n        return 43\n    return 40 + value\n", encoding="utf-8")
        (self.root / "conftest.py").write_text(
            "import pytest\nfrom coverage.collector import Collector\n"
            "@pytest.hookimpl(trylast=True)\n"
            "def pytest_sessionstart(session):\n"
            "    if not hasattr(session.config, 'workerinput'): assert len(Collector._collectors) == 1\n",
            encoding="utf-8")
        (self.root / "tests" / "test_subject.py").write_text(
            "import os, sys, subprocess, asyncio, threading\nfrom subject import answer\n"
            "import coverage, pytest\nfrom coverage.collector import Collector\n" + protobuf_check +
            "@pytest.fixture(autouse=True)\n"
            "def check_collectors():\n"
            "    nodup = os.environ['NO_DUP'] == 'on'\n"
            "    assert hasattr(coverage.process_startup, 'coverage') is not nodup\n"
            "    assert len(Collector._collectors) == (1 if nodup else 3)\n"
            "def test_main():\n"
            "    async def work(): return answer(1)\n"
            "    assert asyncio.run(work()) == 41\n"
            "def test_background():\n"
            "    results = []\n"
            "    def work():\n"
            "        loop = asyncio.ProactorEventLoop()\n"
            "        try:\n"
            "            if os.environ['ALL_OPTIMIZED'] == '1': assert loop._ssock is None\n"
            "            async def value(): return answer(2)\n"
            "            results.append(loop.run_until_complete(value()))\n"
            "        finally: loop.close()\n"
            "    thread = threading.Thread(target=work); thread.start(); thread.join(10)\n"
            "    assert not thread.is_alive() and results == [42]\n"
            "def test_child():\n"
            "    subprocess.run([sys.executable, '-m', 'tests.test_telemetry._subprocess'], check=True)\n",
            encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text(
            "[run]\ncore = ctrace\nsource = subject\npatch =\n    subprocess\n    _exit\n", encoding="utf-8")
        baseline = None
        trials = [(False, "off", "off"), (True, "off", "off"), (True, "on", "off")]
        if native_upb:
            trials.append((True, "on", "on"))
        for optimized, no_dup, protobuf in trials:
            options = {}
            if optimized:
                options = dict(cov_winabs="on", realpath_variant="exact", proactor_wakeup="iocp",
                               cov_numbits="on", cov_sqlite_keepopen="on", xdist_parallel_start="on",
                               xdist_early_exit="on", cov_buffered_lines="on", xdist_no_dup_cov=no_dup, win_nt_finalpath="on",
                               protobuf_upb=protobuf, cov_sysmon="on", xdist_fast_worker_exit="on")
            overlay = self.make_overlay("combined" if optimized else "stock", f"full-stack-{optimized}-{no_dup}-{protobuf}",
                                        isolated_cli=True, protobuf_cache=self.root / "upb-cache", **options)
            env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                   "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1",
                   "ALL_OPTIMIZED": "1" if optimized else "0", "NO_DUP": no_dup,
                   "PROTOBUF_IMPL": "upb" if protobuf == "on" else "python"}
            env.pop("PYTEST_CURRENT_TEST", None)
            result = subprocess.run([sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
                                     "--cov", "--cov-context=test", "--cov-report=term", "tests"],
                                    cwd=self.root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("3 passed", result.stdout)
            from coverage import CoverageData
            data = CoverageData(basename=str(self.root / ".coverage"))
            data.read()
            snapshot = {Path(file).name: (sorted(data.lines(file)), {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
                        for file in data.measured_files()}
            data.close(force=True)
            baseline = snapshot if baseline is None else baseline
            self.assertEqual(snapshot, baseline)
            self.assertIn(3, snapshot["subject.py"][0], "Telemetry-only branch was not covered")
            metrics = self.root / "metrics.csv"
            metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
            args = [sys.executable, "-I", "-B", ROOT / "hobl_cov_lab.py", "finalize", overlay,
                    "--metrics", metrics, "--trials", self.root / "trials.jsonl", "--receipt", self.root / "receipt.json",
                    "--workers", "2", "--loop", "1", "--exit-code", "0"]
            for key, value in options.items():
                args.extend(["--" + key.replace("_", "-"), value])
            finalized = subprocess.run(args, capture_output=True, text=True, timeout=30)
            self.assertEqual(finalized.returncode, 0, finalized.stdout + finalized.stderr)
            receipt = json.loads((self.root / "receipt.json").read_text())
            self.assertEqual(receipt["python"], sys.version.split()[0])
            if optimized:
                self.assertEqual(receipt["realpath_workers"], 2)
                self.assertEqual(receipt["proactor_workers"], 2)
                self.assertEqual(receipt["realpath_telemetry_children"], 1)
                self.assertEqual(receipt["collector_variant"], "buffered")
                self.assertEqual(receipt["sqldata_variant"], "bitmap+keepopen+buffered")
                self.assertEqual(receipt["xdist_workermanage_variant"], "parallel+early_exit")
                self.assertTrue(all(receipt[key] == value for key, value in options.items()))
            if protobuf == "on":
                extension = overlay / "google" / "_upb" / "_message.pyd"
                self.assertEqual(receipt["protobuf_upb_impl"], "upb")
                self.assertEqual(receipt["protobuf_upb_path"], str(extension))
                self.assertEqual(receipt["protobuf_upb_sha256"], hashlib.sha256(extension.read_bytes()).hexdigest())
                self.assertEqual(len(list((overlay / "_protobuf_upb").glob("*.json"))), 1)
                extension.write_bytes(b"tampered")
                for worker in (False, True):
                    code = ("from pathlib import Path\nfrom types import SimpleNamespace\nimport hobl_cov_lab\n"
                            "config = SimpleNamespace(rootpath=Path.cwd())\n"
                            + ("config.workerinput = {'workerid': 'gw0'}\n" if worker else "")
                            + "hobl_cov_lab.pytest_sessionstart(SimpleNamespace(config=config))\n")
                    rejected = subprocess.run([sys.executable, "-B", "-c", code], env=env,
                                              capture_output=True, text=True, timeout=30)
                    self.assertNotEqual(rejected.returncode, 0)
                    self.assertIn("SHA-256 mismatch", rejected.stderr)
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    lab.finalize(overlay, metrics, self.root / "trials.jsonl", self.root / "receipt.json",
                                 "2", 1, 0, **options)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_native_iocp_wakeup_concurrency_signals_fallback_and_time_wait(self):
        overlay = self.make_overlay("combined", "iocp-native", isolated_cli=True, proactor_wakeup="iocp")
        result = subprocess.run([sys.executable, "-B", ROOT / "tests" / "proactor_fixture.py", "-v"],
                                cwd=self.root, env={**os.environ, "PYTHONPATH": str(overlay)},
                                capture_output=True, text=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 8 tests", result.stderr)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_iocp_startup_uses_only_two_modules_and_fails_closed(self):
        overlay = self.make_overlay("combined", "iocp-imports", isolated_cli=True, proactor_wakeup="iocp")
        code = r'''
import sys, pathlib
assert "_hobl_proactor_lab" in sys.modules
assert "asyncio" not in sys.modules
import anyio
import asyncio, asyncio.windows_events, asyncio.proactor_events, asyncio.base_events
import _hobl_proactor_lab as experiment
root = pathlib.Path(experiment.__file__).parent
assert pathlib.Path(asyncio.windows_events.__file__).parent == root / "proactor"
assert pathlib.Path(asyncio.proactor_events.__file__).parent == root / "proactor"
assert not pathlib.Path(asyncio.base_events.__file__).is_relative_to(root)
assert experiment.loaded_identity(required=True)["asyncio_loaded"]
assert experiment.ProactorFinder().find_spec("asyncio.base_events") is None
print("EARLY_TWO_MODULES_PASS")
'''
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        result = subprocess.run([sys.executable, "-B", "-c", code], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("EARLY_TWO_MODULES_PASS", result.stdout)
        # Isolated helper execution must not activate the overlay at all.
        result = subprocess.run([sys.executable, "-I", "-B", "-c",
                                 "import sys; assert '_hobl_proactor_lab' not in sys.modules"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        late = (
            "import asyncio, importlib.util; "
            f"spec = importlib.util.spec_from_file_location('late', {str(overlay / '_hobl_proactor_lab.py')!r}); "
            "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); module.activate()"
        )
        result = subprocess.run([sys.executable, "-I", "-B", "-c", late], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("before importing asyncio", result.stderr)
        target = overlay / "proactor" / "windows_events.py"
        target.write_bytes(target.read_bytes() + b"\n# tampered\n")
        result = subprocess.run([sys.executable, "-B", "-c", "print('MUST_NOT_RUN')"], env=env,
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("MUST_NOT_RUN", result.stdout)
        self.assertIn("IOCP startup activation", result.stderr)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_real_pytest_iocp_matrix_and_failed_finalize_diagnostics(self):
        import hobl_proactor_lab as proactor
        import sysconfig
        original_stdlib = {name: hashlib.sha256((Path(sysconfig.get_path("stdlib")) / "asyncio" / name).read_bytes()).hexdigest()
                           for name in proactor.STOCK_SHA256[sys.version_info[:3]]}
        (self.root / "tests" / "test_telemetry").mkdir(parents=True)
        (self.root / "tests" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "__init__.py").touch()
        (self.root / "tests" / "test_telemetry" / "_subprocess.py").write_text(
            "import os, sys\n"
            "if os.environ['EXPECT_IOCP'] == 'iocp':\n"
            "    assert '_hobl_proactor_lab' in sys.modules\n"
            "    assert 'asyncio' not in sys.modules\n"
            "import anyio, asyncio, coverage\n"
            "assert hasattr(asyncio.windows_events.IocpProactor, 'wakeup') == (os.environ['EXPECT_IOCP'] == 'iocp')\n",
            encoding="utf-8")
        (self.root / "subject.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        (self.root / "tests" / "test_subject.py").write_text(
            "import os, subprocess, sys, asyncio, anyio\nfrom subject import answer\n"
            "def test_loop():\n"
            "    assert hasattr(asyncio.windows_events.IocpProactor, 'wakeup') == (os.environ['EXPECT_IOCP'] == 'iocp')\n"
            "    assert anyio.run(run_answer) == 42\n"
            "async def run_answer(): return answer()\n"
            "def test_child():\n"
            "    subprocess.run([sys.executable, '-m', 'tests.test_telemetry._subprocess'], check=True)\n",
            encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")
        baseline = None
        for workers in ("0", "2"):
            for winabs, realpath, wakeup in (("off", "off", "off"), ("off", "off", "iocp"),
                                            ("on", "exact", "off"), ("on", "exact", "iocp")):
                with self.subTest(workers=workers, winabs=winabs, realpath=realpath, wakeup=wakeup):
                    overlay = self.make_overlay("combined", f"iocp-{workers}-{winabs}-{wakeup}", winabs, realpath,
                                                isolated_cli=True, proactor_wakeup=wakeup)
                    env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
                           "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1", "EXPECT_IOCP": wakeup}
                    env.pop("PYTEST_CURRENT_TEST", None)
                    result = subprocess.run([sys.executable, "-m", "pytest", "-n", workers, "--dist",
                                             "no" if workers == "0" else "loadgroup", "--cov", "--cov-context=test",
                                             "--cov-report=term", "tests"], cwd=self.root, env=env,
                                            capture_output=True, text=True, timeout=60)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn("2 passed", result.stdout)
                    from coverage import CoverageData
                    data = CoverageData(basename=str(self.root / ".coverage"))
                    data.read()
                    snapshot = {Path(file).name: (sorted(data.lines(file)), {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
                                for file in data.measured_files()}
                    baseline = snapshot if baseline is None else baseline
                    self.assertEqual(snapshot, baseline)
                    metrics, receipt, trials = (self.root / name for name in ("metrics.csv", "receipt.json", "trials.jsonl"))
                    metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
                    args = [sys.executable, "-I", "-B", ROOT / "hobl_cov_lab.py", "finalize", overlay,
                            "--metrics", metrics, "--trials", trials, "--receipt", receipt,
                            "--workers", workers, "--loop", "2", "--exit-code", "0",
                            "--cov-winabs", winabs, "--realpath-variant", realpath, "--proactor-wakeup", wakeup]
                    result = subprocess.run(args, capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    saved = json.loads(receipt.read_text())
                    self.assertEqual(saved["proactor_wakeup"], wakeup)
                    if wakeup == "iocp":
                        self.assertEqual(saved["proactor_windows_events_sha256"], proactor.IOCP_SHA256[sys.version_info[:3]]["windows_events.py"])
                        self.assertEqual(saved["proactor_events_sha256"], proactor.IOCP_SHA256[sys.version_info[:3]]["proactor_events.py"])
                        self.assertEqual(saved["proactor_workers"], int(workers))
                        self.assertGreaterEqual(saved["proactor_processes"], int(workers) + 2)
                        self.assertEqual(proactor.verify(overlay, "auto")["proactor_workers"], int(workers))
                        rows = [(path, json.loads(path.read_text())) for path in (overlay / "proactor" / "receipts").glob("*.json")]
                        self.assertTrue(all(not row["asyncio_loaded"] for _, row in rows if row["role"] == "activation"))
                        self.assertTrue(all(row["asyncio_loaded"] for _, row in rows if row["role"] in ("worker", "controller")))
                        for path, row in rows:
                            content = path.read_bytes()
                            path.unlink()
                            try:
                                with self.assertRaises(ValueError):
                                    proactor.verify(overlay, workers)
                            finally:
                                path.write_bytes(content)
                        controller_path, controller = next((path, row) for path, row in rows if row["role"] == "controller")
                        content = controller_path.read_bytes()
                        for field in ("proactor_windows_events_sha256", "proactor_events_sha256"):
                            controller_path.write_text(json.dumps(dict(controller, **{field: "tampered"})), encoding="utf-8")
                            try:
                                with self.assertRaisesRegex(ValueError, "identity"):
                                    proactor.verify(overlay, workers)
                            finally:
                                controller_path.write_bytes(content)
                    if wakeup == "iocp" and realpath == "exact":
                        # Simulate both worker replacement/incomplete shutdown, without losing the pytest failure.
                        (overlay / "proactor" / "receipts" / "broken.json").write_text("{}", encoding="utf-8")
                        children = [path for path in (overlay / "realpath" / "receipts").glob("*.json")
                                    if json.loads(path.read_text())["role"] == "child"]
                        self.assertTrue(children)
                        children[0].unlink()
                        with self.assertRaises(ValueError):
                            lab.finalize(overlay, metrics, trials, receipt, workers, 2, 0, winabs, realpath, wakeup)
                        lab.finalize(overlay, metrics, trials, receipt, workers, 2, 7, winabs, realpath, wakeup)
                        failed = json.loads(receipt.read_text())
                        self.assertEqual(failed["pytest_exit_code"], 7)
                        self.assertIn("realpath_verify_error", failed)
                        self.assertIn("proactor_verify_error", failed)
                        self.assertNotIn("proactor_workers", failed)  # No success-shaped fallback.
        self.assertTrue(all(hashlib.sha256(path.read_bytes()).hexdigest() == digest for path, digest in self.before.items()))
        for name, digest in original_stdlib.items():
            self.assertEqual(hashlib.sha256((Path(sysconfig.get_path("stdlib")) / "asyncio" / name).read_bytes()).hexdigest(), digest)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_worker_crash_writes_diagnostic_trial_without_masking_pytest_failure(self):
        overlay = self.make_overlay("combined", "iocp-crash", "on", "exact", isolated_cli=True, proactor_wakeup="iocp")
        (self.root / "subject.py").write_text("def answer():\n    return 42\n", encoding="utf-8")
        (self.root / "test_subject.py").write_text(
            "import os\nfrom subject import answer\n"
            "def test_crash():\n    assert answer() == 42\n    os._exit(1)\n"
            "def test_works(): assert answer() == 42\n", encoding="utf-8")
        (self.root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(overlay) + os.pathsep + str(self.root),
               "PYTEST_PLUGINS": "hobl_cov_lab", "PYTHONDONTWRITEBYTECODE": "1"}
        env.pop("PYTEST_CURRENT_TEST", None)
        result = subprocess.run([sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
                                 "--cov", "--cov-context=test", "--cov-report=term", "test_subject.py"],
                                cwd=self.root, env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("crashed", result.stdout + result.stderr)
        self.assertTrue((overlay / "loaded.json").is_file(), result.stdout + result.stderr)
        metrics = self.root / "metrics.csv"
        metrics.write_text("scenario_runtime,3\nbuild_time,1\ntest_time,2\n", encoding="utf-8")
        args = (overlay, metrics, self.root / "trials.jsonl", self.root / "receipt.json", "2", 1)
        with self.assertRaises(ValueError):
            lab.finalize(*args, 0, "on", "exact", "iocp")
        lab.finalize(*args, result.returncode, "on", "exact", "iocp")
        failed = json.loads((self.root / "receipt.json").read_text())
        self.assertEqual(failed["pytest_exit_code"], result.returncode)
        self.assertIn("realpath_verify_error", failed)
        self.assertIn("proactor_verify_error", failed)
        self.assertNotIn("realpath_workers", failed)
        self.assertNotIn("proactor_workers", failed)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
    def test_staged_runtime_venv_launcher_identity_with_xdist_and_telemetry(self):
        helper = ROOT.parents[1] / "windows" / "fast_api" / "fast_api_resources" / "fast_api_runtime.py"
        import sysconfig
        version = sys.version.split()[0] + ("-arm" if sysconfig.get_platform() == "win-arm64" else "")
        runtime = self.root / ("python-" + version)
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
            "suite = unittest.TestSuite(test_cov_lab.CoverageOverlayTests(name) for name in ("
            "'test_real_windows_path_combinations_attest_controller_workers_and_child',"
            "'test_all_optimizations_with_real_coverage_subprocess_patch_and_telemetry')); "
            "sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())"
        )
        result = subprocess.run([python, "-I", "-X", "utf8", "-B", "-c", code],
                                env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
                                text=True, encoding="utf-8", timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Ran 2 tests", result.stderr)

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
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
        (self.root / ".coveragerc").write_text("[run]\ncore = ctrace\nsource = subject\n", encoding="utf-8")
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
                    snapshot = {Path(file).name: (sorted(data.lines(file)), {line: sorted(contexts) for line, contexts in data.contexts_by_lineno(file).items()})
                                for file in data.measured_files()}
                    if baseline is None:
                        baseline = snapshot
                    self.assertEqual(snapshot, baseline)
                    if variant == "off":
                        self.assertFalse((overlay / "realpath").exists())
                        continue
                    self.assertEqual(receipt["realpath_code_sha256"], realpath.CODE_SHA256[sys.version_info[:3]][variant])
                    self.assertEqual(receipt["realpath_workers"], int(workers))
                    self.assertEqual(receipt["realpath_telemetry_children"], 1)
                    rows = [json.loads(p.read_text()) for p in (overlay / "realpath" / "receipts").glob("*.json")]
                    self.assertTrue(all(row["realpath_code_sha256"] == realpath.CODE_SHA256[sys.version_info[:3]][variant] for row in rows))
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

    @unittest.skipUnless(WINDOWS_RUNTIME_SUPPORTED, "Requires a supported Windows CPython runtime")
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
