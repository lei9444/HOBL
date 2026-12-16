# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Tests for Wave 2 Windows optimizations: sentry_fast_git, cov_parallel_parse, and win_pcore_serial."""
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
import hobl_cov_lab as lab


def _has_package(name: str, version: str) -> bool:
    try:
        from importlib.metadata import distribution
        return distribution(name).version == version
    except Exception:
        return False


def _load_patched_sentry_utils(tmp_dir: Path):
    import sentry_sdk.utils as stock_utils

    git = shutil.which("git")
    assert git, "git is required"
    dst = tmp_dir / "sentry_sdk"
    dst.mkdir(parents=True)
    target = dst / "utils.py"
    target.write_bytes(Path(stock_utils.__file__).read_bytes().replace(b"\r\n", b"\n"))
    res = subprocess.run(
        [git, "apply", "--unsafe-paths", "-p1", "--directory", str(tmp_dir),
         str((ROOT / "sentry-fast-git.patch").resolve())],
        capture_output=True, text=True,
    )
    assert res.returncode == 0, res.stderr
    spec = importlib.util.spec_from_file_location("_hobl_sentry_utils_patched", target)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


@unittest.skipUnless(_has_package("sentry-sdk", "2.70.0"), "Requires sentry-sdk 2.70.0")
class SentryFastGitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="hobl-sentry-git-")
        cls.mod = _load_patched_sentry_utils(Path(cls._tmp.name))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _run_in_dir(self, cwd: Path, env_extra=None):
        prev = os.getcwd()
        env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
        if env_extra:
            env.update(env_extra)
        try:
            os.chdir(cwd)
            with patch.dict(os.environ, env, clear=True):
                return self.mod.get_git_revision()
        finally:
            os.chdir(prev)

    def test_normal_git_repo_and_nested_subdir_skip_subprocess(self):
        sha = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"
        with tempfile.TemporaryDirectory(prefix="hobl-git-normal-") as td:
            root = Path(td)
            (root / ".git" / "refs" / "heads").mkdir(parents=True)
            (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
            (root / ".git" / "refs" / "heads" / "main").write_text(sha + "\n", encoding="utf-8")
            nested = root / "pkg" / "sub"
            nested.mkdir(parents=True)
            with patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("git subprocess invoked")):
                self.assertEqual(self._run_in_dir(root), sha)
                self.assertEqual(self._run_in_dir(nested), sha)

    def test_detached_head_skips_subprocess(self):
        sha = "0123456789abcdef0123456789abcdef01234567"
        with tempfile.TemporaryDirectory(prefix="hobl-git-detached-") as td:
            root = Path(td)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text(sha + "\n", encoding="utf-8")
            with patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("git subprocess invoked")):
                self.assertEqual(self._run_in_dir(root), sha)

    def test_packed_refs_skips_subprocess(self):
        sha = "fedcba9876543210fedcba9876543210fedcba98"
        with tempfile.TemporaryDirectory(prefix="hobl-git-packed-") as td:
            root = Path(td)
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text("ref: refs/heads/release/v1\n", encoding="utf-8")
            (root / ".git" / "packed-refs").write_text(
                "# pack-refs with: peeled fully-peeled sorted\n"
                "1111111111111111111111111111111111111111 refs/tags/v0.1\n"
                "^2222222222222222222222222222222222222222\n"
                f"{sha} refs/heads/release/v1\n",
                encoding="utf-8",
            )
            with patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("git subprocess invoked")):
                self.assertEqual(self._run_in_dir(root), sha)

    def test_worktree_gitfile_and_commondir_skip_subprocess(self):
        sha_common = "abcdef0123456789abcdef0123456789abcdef01"
        with tempfile.TemporaryDirectory(prefix="hobl-git-wt-") as td:
            base = Path(td)
            main_git = base / "main-repo" / ".git"
            wt_git = main_git / "worktrees" / "wt1"
            wt_dir = base / "wt1"
            (main_git / "refs" / "heads").mkdir(parents=True)
            wt_git.mkdir(parents=True)
            wt_dir.mkdir()
            (wt_dir / ".git").write_text(f"gitdir: {wt_git}\n", encoding="utf-8")
            (wt_git / "commondir").write_text("../..\n", encoding="utf-8")
            (wt_git / "HEAD").write_text("ref: refs/heads/feature\n", encoding="utf-8")
            (main_git / "refs" / "heads" / "feature").write_text(sha_common + "\n", encoding="utf-8")
            with patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("git subprocess invoked")):
                self.assertEqual(self._run_in_dir(wt_dir), sha_common)

    def test_nongit_dir_short_circuits_and_corrupt_or_env_falls_back(self):
        with tempfile.TemporaryDirectory(prefix="hobl-git-none-") as td:
            root = Path(td)
            # Non-git directory with GIT_DIR/GIT_WORK_TREE unset returns None WITHOUT spawning git.
            with patch.object(self.mod.subprocess, "Popen", side_effect=AssertionError("git subprocess invoked on non-git dir")):
                self.assertIsNone(self._run_in_dir(root))
            # Corrupt/unexpected .git HEAD falls back to stock git rev-parse HEAD.
            fake_proc = Mock()
            fake_proc.communicate.return_value = (b"9999999999999999999999999999999999999999\n", b"")
            (root / ".git").mkdir()
            (root / ".git" / "HEAD").write_text("ref: refs/heads/missing-branch\n", encoding="utf-8")
            with patch.object(self.mod.subprocess, "Popen", return_value=fake_proc) as popen:
                self.assertEqual(self._run_in_dir(root), "9999999999999999999999999999999999999999")
                self.assertEqual(popen.call_count, 1)
            # GIT_DIR env forces fallback even when .git/HEAD is valid.
            (root / ".git" / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
            with patch.object(self.mod.subprocess, "Popen", return_value=fake_proc) as popen:
                self.assertEqual(
                    self._run_in_dir(root, env_extra={"GIT_DIR": str(root / "other")}),
                    "9999999999999999999999999999999999999999",
                )
                self.assertEqual(popen.call_count, 1)


@unittest.skipUnless(
    _has_package("coverage", "7.17.2")
    and _has_package("pytest-cov", "7.1.0")
    and _has_package("pytest-xdist", "3.8.0")
    and _has_package("pytest", "9.1.1")
    and _has_package("fastapi", "0.162.5"),
    "Requires pinned FastAPI test stack",
)
class CovParallelParseAndPcoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="hobl-w2-cov-")
        self.root = Path(self._tmp.name).resolve()
        (self.root / "pytest.ini").write_text("[pytest]\naddopts = -q\n", encoding="utf-8")
        (self.root / ".coveragerc").write_text(
            "[run]\nsource = pkg\n[report]\nexclude_lines =\n    pragma: no cover\n",
            encoding="utf-8",
        )
        pkg = self.root / "pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        for idx in range(6):
            (pkg / f"mod_{idx}.py").write_text(
                f"def compute_{idx}(x):\n"
                f"    total = (\n"
                f"        x +\n"
                f"        {idx}\n"
                f"    )\n"
                f"    if x < 0:  # pragma: no cover\n"
                f"        return -1\n"
                f"    return total * 2\n",
                encoding="utf-8",
            )
            (self.root / f"test_mod_{idx}.py").write_text(
                f"from pkg.mod_{idx} import compute_{idx}\n"
                f"def test_mod_{idx}():\n"
                f"    assert compute_{idx}(5) == {(5 + idx) * 2}\n",
                encoding="utf-8",
            )

    def tearDown(self):
        self._tmp.cleanup()

    def _prepare_and_run(self, tag: str, **kwargs):
        overlay_root = self.root / f"cov-lab-{tag}"
        overlay_root.mkdir()
        overlay = overlay_root / "combined"
        previous = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(overlay, **kwargs)
        finally:
            os.chdir(previous)
        env = {k: v for k, v in os.environ.items()
               if k not in ("PYTHONPATH", "PYTEST_PLUGINS", "COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG",
                            "HOBL_COV_PARALLEL_PARSE", "HOBL_WIN_PCORE_SERIAL")}
        env["PYTHONPATH"] = str(overlay)
        env["PYTEST_PLUGINS"] = "hobl_cov_lab"
        env["HOBL_COV_PARALLEL_PARSE"] = kwargs.get("cov_parallel_parse", "off")
        env["HOBL_WIN_PCORE_SERIAL"] = kwargs.get("win_pcore_serial", "off")
        cmd = [
            sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
            "--cov", "--cov-context=test", "--cov-report=term",
            *[f"test_mod_{i}.py" for i in range(6)],
        ]
        proc = subprocess.run(cmd, cwd=self.root, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        metrics = self.root / f"metrics-{tag}.csv"
        metrics.write_text("scenario_runtime,3.0\nbuild_time,1.0\ntest_time,2.0\n", encoding="utf-8")
        trials = self.root / f"trials-{tag}.jsonl"
        receipt_path = self.root / f"receipt-{tag}.json"
        lab.finalize(overlay, metrics, trials, receipt_path, "2", 1, proc.returncode, **kwargs)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        # Extract coverage table lines for exact comparison
        cov_lines = [line.rstrip() for line in proc.stdout.splitlines() if "pkg" in line or line.startswith("TOTAL")]
        return receipt, cov_lines, overlay

    def test_parallel_parse_matches_stock_report_across_early_exit_modes(self):
        stock_receipt, stock_lines, _ = self._prepare_and_run(
            "stock", xdist_early_exit="on", xdist_fast_worker_exit="on",
        )
        self.assertEqual(stock_receipt["cov_parallel_parse"], "off")
        self.assertEqual(stock_receipt["cov_python_variant"], "stock")

        for tag, extra in (
            ("pp-fast", dict(xdist_early_exit="on", xdist_fast_worker_exit="on", cov_fast_parser="on", xdist_file_dispatch="on")),
            ("pp-no-early", dict(xdist_early_exit="off", xdist_fast_worker_exit="off")),
        ):
            with self.subTest(tag=tag):
                receipt, lines, _ = self._prepare_and_run(tag, cov_parallel_parse="on", **extra)
                self.assertEqual(receipt["cov_parallel_parse"], "on")
                self.assertEqual(receipt["cov_python_variant"], "parallel_parse")
                self.assertEqual(lines, stock_lines)
                stats = receipt.get("cov_parallel_parse_stats")
                self.assertIsNotNone(stats)
                self.assertEqual(stats["workers"], 2)
                self.assertGreaterEqual(stats["files"], 6)

    def test_preparsed_parser_stat_invalidation_and_lazy_arcs(self):
        overlay_root = self.root / "cov-lab-stat-unit"
        overlay_root.mkdir()
        overlay = overlay_root / "combined"
        prev = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(overlay, cov_parallel_parse="on")
        finally:
            os.chdir(prev)
        target = self.root / "pkg" / "mod_0.py"
        code = (
            "import os, pathlib\n"
            "import coverage\n"
            "import coverage.python as cp\n"
            f"fn = str(pathlib.Path({str(target)!r}).resolve())\n"
            "cov = coverage.Coverage()\n"
            "exc = cov._exclude_regex('exclude')\n"
            "st = os.stat(fn)\n"
            "# Hit when stat matches\n"
            "cp._HOBL_PREPARSED[(fn, exc)] = (st.st_mtime_ns, st.st_size, (1, 2, 8), (6, 7), {2: 2, 3: 2, 4: 2, 5: 2})\n"
            "fr = cp.PythonFileReporter(fn, cov)\n"
            "assert isinstance(fr.parser, cp._PreParsedParser)\n"
            "assert fr.lines() == {1, 2, 8}\n"
            "assert fr.excluded_lines() == {6, 7}\n"
            "assert fr.translate_lines([3, 4]) == {2}\n"
            "# Lazy materialization for arcs/exit_counts\n"
            "assert isinstance(fr.arcs(), set) and len(fr.arcs()) > 0\n"
            "assert isinstance(fr.exit_counts(), dict)\n"
            "# Stat mismatch falls back to full PythonParser\n"
            "cp._HOBL_PREPARSED[(fn, exc)] = (st.st_mtime_ns - 1, st.st_size, (999,), (), {})\n"
            "fr2 = cp.PythonFileReporter(fn, cov)\n"
            "assert not isinstance(fr2.parser, cp._PreParsedParser)\n"
            "assert 999 not in fr2.lines()\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", code],
                              env={**os.environ, "PYTHONPATH": str(overlay)},
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    @unittest.skipUnless(sys.platform == "win32", "Windows-only CPU Set pinning test")
    def test_win_pcore_serial_controller_pinned_and_workers_reset_to_all_cores(self):
        receipt, _, _ = self._prepare_and_run("pcore", win_pcore_serial="on", xdist_parallel_start="on")
        self.assertEqual(receipt["win_pcore_serial"], "on")
        self.assertIsInstance(receipt["controller_default_cpu_set_count"], int)
        self.assertGreater(receipt["controller_default_cpu_set_count"], 0)
        worker_counts = receipt.get("worker_default_cpu_set_counts") or {}
        self.assertEqual(len(worker_counts), 2, worker_counts)
        self.assertTrue(all(v == 0 for v in worker_counts.values()), worker_counts)

    @unittest.skipUnless(_has_package("sentry-sdk", "2.70.0"), "Requires sentry-sdk 2.70.0")
    def test_sentry_fast_git_overlay_staged_attested_and_guarded(self):
        off_root = self.root / "cov-lab-sentry-off"
        off_root.mkdir()
        off_overlay = off_root / "combined"
        prev = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(off_overlay, sentry_fast_git="off")
        finally:
            os.chdir(prev)
        (off_overlay / "sentry_sdk").mkdir()
        with self.assertRaisesRegex(ValueError, "Disabled sentry_fast_git"):
            lab.identity(off_overlay)

        receipt, _, overlay = self._prepare_and_run("sentry-on", sentry_fast_git="on")
        self.assertEqual(receipt["sentry_fast_git"], "on")
        self.assertEqual(receipt["sentry_utils_path"], str(overlay / "sentry_sdk" / "utils.py"))
        self.assertEqual(receipt["sentry_utils_sha256"], lab.SENTRY_UTILS_SHA256["fast_git"])

    @unittest.skipUnless(_has_package("inline-snapshot", "0.35.4"), "Requires inline-snapshot 0.35.4")
    def test_inline_snapshot_lazy_defers_heavy_imports_preserves_snapshots_and_attests(self):
        off_root = self.root / "cov-lab-isnap-off"
        off_root.mkdir()
        off_overlay = off_root / "combined"
        prev = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(lab.subprocess, "check_output", return_value="5add7a458d629b07311d48261f696b5ac2bb9a5f\n"):
                lab.prepare(off_overlay, inline_snapshot_lazy="off")
        finally:
            os.chdir(prev)
        (off_overlay / "inline_snapshot").mkdir()
        with self.assertRaisesRegex(ValueError, "Disabled inline_snapshot_lazy"):
            lab.identity(off_overlay)

        # Stage overlay and verify zero eager rich/executing/asttokens imports on plugin load.
        receipt, _, overlay = self._prepare_and_run("isnap-on", inline_snapshot_lazy="on")
        self.assertEqual(receipt["inline_snapshot_lazy"], "on")
        self.assertEqual(receipt["inline_snapshot_plugin_path"], str(overlay / "inline_snapshot" / "pytest_plugin.py"))
        self.assertEqual(len(receipt["inline_snapshot_hashes"]), len(lab.INLINE_SNAPSHOT_FILES))

        probe = (
            "import sys, pytest, inline_snapshot.pytest_plugin\n"
            "heavy = [m for m in sys.modules if m.split('.')[0] in ('rich', 'executing', 'asttokens')]\n"
            "assert not heavy, f'Unexpected eager heavy imports: {heavy}'\n"
        )
        env = {**os.environ, "PYTHONPATH": str(overlay)}
        proc = subprocess.run([sys.executable, "-B", "-c", probe], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Verify passing and failing/diffing snapshot() tests work identically.
        snap_dir = self.root / "snap_proj"
        snap_dir.mkdir()
        (snap_dir / "test_snap_ok.py").write_text(
            "from inline_snapshot import snapshot\n"
            "def test_ok():\n"
            "    assert {'k': [1, 2]} == snapshot({'k': [1, 2]})\n",
            encoding="utf-8",
        )
        (snap_dir / "test_snap_diff.py").write_text(
            "from inline_snapshot import snapshot\n"
            "def test_diff():\n"
            "    assert {'k': [1, 2, 3]} == snapshot({'k': [1, 2]})\n",
            encoding="utf-8",
        )
        r_ok = subprocess.run([sys.executable, "-m", "pytest", "test_snap_ok.py"], cwd=snap_dir, env=env,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        r_diff = subprocess.run([sys.executable, "-m", "pytest", "--inline-snapshot=report", "test_snap_diff.py"],
                                cwd=snap_dir, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r_diff.returncode, 1, r_diff.stdout + r_diff.stderr)
        self.assertIn("Fix snapshots", r_diff.stdout)
        self.assertIn("[1, 2, 3]", r_diff.stdout)


if __name__ == "__main__":
    unittest.main()
