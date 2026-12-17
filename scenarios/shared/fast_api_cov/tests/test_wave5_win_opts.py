# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Tests for Wave 5 Windows-only optimizations: logfire_lazy, anyio_lazy, cov_lazy_reporters, uv_link_mode."""

from importlib.metadata import PackageNotFoundError, distribution
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

COV_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(COV_DIR))
import hobl_cov_lab as lab  # noqa: E402


def _has_package(name, version):
    try:
        return distribution(name).version == version
    except PackageNotFoundError:
        return False


def _has_full_stack():
    return (
        _has_package("pytest", "9.1.1")
        and _has_package("pytest-cov", "7.1.0")
        and _has_package("pytest-xdist", "3.8.0")
        and _has_package("coverage", "7.17.2")
        and _has_package("fastapi", "0.162.5")
    )


@unittest.skipUnless(_has_full_stack(), "Requires FastAPI benchmark venv packages")
class Wave5WindowsOptsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "pyproject.toml").write_text(
            '[tool.coverage.run]\nsource = ["pkg"]\nparallel = true\n',
            encoding="utf-8",
        )
        pkg = self.root / "pkg"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "mod_a.py").write_text(
            "def add(a, b):\n"
            "    if a > 0:\n"
            "        return a + b\n"
            "    return b - a\n",
            encoding="utf-8",
        )
        (self.root / "test_mod_a.py").write_text(
            "from pkg.mod_a import add\n\n"
            "def test_add():\n"
            "    assert add(2, 3) == 5\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.temp.cleanup()

    def _prepare(self, tag, **kwargs):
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
        return overlay

    def _prepare_and_run(self, tag, uv_link_mode="default", **kwargs):
        overlay = self._prepare(tag, **kwargs)
        env = {
            k: v for k, v in os.environ.items()
            if k not in ("PYTHONPATH", "PYTEST_PLUGINS", "COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG")
        }
        env["PYTHONPATH"] = str(overlay)
        env["PYTEST_PLUGINS"] = "hobl_cov_lab"
        cmd = [
            sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup",
            "--cov", "--cov-context=test", "--cov-report=term",
            "test_mod_a.py",
        ]
        proc = subprocess.run(cmd, cwd=self.root, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        metrics = self.root / f"metrics-{tag}.csv"
        metrics.write_text("scenario_runtime,3.0\nbuild_time,1.0\ntest_time,2.0\n", encoding="utf-8")
        trials = self.root / f"trials-{tag}.jsonl"
        receipt_path = self.root / f"receipt-{tag}.json"
        lab.finalize(overlay, metrics, trials, receipt_path, "2", 1, proc.returncode,
                     uv_link_mode=uv_link_mode, **kwargs)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        trial_line = json.loads(trials.read_text(encoding="utf-8").strip().splitlines()[-1])
        return receipt, trial_line, overlay

    @unittest.skipUnless(_has_package("logfire", "5.3.0"), "Requires logfire 5.3.0")
    def test_logfire_lazy_defers_heavy_imports_preserves_capfire_and_fast_git(self):
        off_overlay = self._prepare("lf-off", logfire_lazy="off")
        (off_overlay / "logfire").mkdir()
        with self.assertRaisesRegex(ValueError, "Disabled logfire_lazy"):
            lab.identity(off_overlay)

        receipt, trial, overlay = self._prepare_and_run("lf-on", logfire_lazy="on")
        self.assertEqual(receipt["logfire_lazy"], "on")
        self.assertEqual(trial["logfire_lazy"], "on")
        self.assertEqual(receipt["logfire_testing_path"], str(overlay / "logfire" / "testing.py"))
        self.assertEqual(len(receipt["logfire_lazy_hashes"]), len(lab.LOGFIRE_LAZY_FILES))

        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(overlay)

        # 1. Importing pytest plugin entrypoints triggers zero heavy modules.
        probe_plugin = (
            "import sys, pytest, logfire.testing, logfire._internal.integrations.pytest\n"
            "heavy = [m for m in ('rich', 'opentelemetry', 'requests', 'urllib3', 'pydantic', 'executing', 'asttokens') if m in sys.modules]\n"
            "assert not heavy, f'Unexpected heavy modules: {heavy}'\n"
            "assert hasattr(logfire.testing, 'capfire')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe_plugin], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # 2. logfire.configure(send_to_logfire=False, console=False, metrics=False) avoids rich & OTLP exporters and works end-to-end.
        probe_cfg = (
            "import sys, logfire\n"
            "from fastapi import FastAPI\n"
            "logfire.configure(send_to_logfire=False, console=False, metrics=False)\n"
            "heavy = [m for m in ('rich', 'opentelemetry.exporter.otlp.proto.http.trace_exporter') if m in sys.modules]\n"
            "assert not heavy, f'Unexpected heavy modules after configure(off): {heavy}'\n"
            "assert logfire.DEFAULT_LOGFIRE_INSTANCE is not None\n"
            "assert logfire.AdvancedOptions is not None and logfire.MetricsOptions is not None\n"
            "assert callable(logfire.instrument_fastapi)\n"
            "with logfire.span('outer'):\n"
            "    logfire.info('hello {x}', x=1)\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe_cfg], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # 3. Real pytest run using capfire fixture captures spans cleanly.
        cap_dir = self.root / "capfire_proj"
        cap_dir.mkdir()
        (cap_dir / "test_capfire.py").write_text(
            "import logfire\n\n"
            "def test_capfire_captures(capfire):\n"
            "    with logfire.span('wave5-span'):\n"
            "        logfire.info('wave5-msg')\n"
            "    names = [s.name for s in capfire.exporter.exported_spans]\n"
            "    assert 'wave5-span' in names\n"
            "    assert 'wave5-msg' in names\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "test_capfire.py"],
            cwd=cap_dir, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # 4. get_git_revision_hash() reads .git without spawning git, and short-circuits in non-git dirs.
        git = shutil.which("git")
        git_repo = self.root / "git_repo"
        git_repo.mkdir()
        subprocess.run([git, "init", "-q"], cwd=git_repo, check=True)
        subprocess.run([git, "config", "user.email", "t@example.com"], cwd=git_repo, check=True)
        subprocess.run([git, "config", "user.name", "Test"], cwd=git_repo, check=True)
        (git_repo / "f.txt").write_text("hi\n", encoding="utf-8")
        subprocess.run([git, "add", "f.txt"], cwd=git_repo, check=True)
        subprocess.run([git, "commit", "-q", "-m", "init"], cwd=git_repo, check=True)
        expected_sha = subprocess.check_output([git, "rev-parse", "HEAD"], cwd=git_repo, text=True).strip()

        non_git = self.root / "not_a_git_repo"
        non_git.mkdir()

        probe_git = (
            "import os, subprocess\n"
            "from unittest.mock import patch\n"
            "from logfire._internal.config import get_git_revision_hash\n"
            f"os.chdir({str(git_repo)!r})\n"
            "with patch.object(subprocess, 'check_output', side_effect=AssertionError('should not spawn git')):\n"
            f"    assert get_git_revision_hash() == {expected_sha!r}\n"
            f"os.chdir({str(non_git)!r})\n"
            "with patch.object(subprocess, 'check_output', side_effect=AssertionError('should not spawn git in non-git dir')):\n"
            "    try:\n"
            "        get_git_revision_hash()\n"
            "    except subprocess.CalledProcessError:\n"
            "        pass\n"
            "    else:\n"
            "        raise AssertionError('Expected CalledProcessError in non-git dir')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe_git], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    @unittest.skipUnless(_has_package("anyio", "4.14.2"), "Requires anyio 4.14.2")
    def test_anyio_lazy_defers_backend_imports_composes_with_thread_cache_and_runs_async_tests(self):
        # Verify disabled guard alone and with anyio_thread_cache=on.
        off_overlay = self._prepare("anyio-off", anyio_lazy="off", anyio_thread_cache="off")
        (off_overlay / "anyio").mkdir()
        with self.assertRaisesRegex(ValueError, "Unexpected pytest package staging: anyio"):
            lab.identity(off_overlay)

        # Standalone anyio_lazy=on
        r1, _, ov1 = self._prepare_and_run("anyio-lazy-only", anyio_lazy="on", anyio_thread_cache="off")
        self.assertEqual(r1["anyio_lazy"], "on")
        self.assertEqual(r1["anyio_thread_cache"], "off")
        self.assertEqual(len(r1["anyio_lazy_hashes"]), len(lab.ANYIO_LAZY_FILES))

        # Composed anyio_thread_cache=on + anyio_lazy=on
        r2, _, ov2 = self._prepare_and_run("anyio-both", anyio_lazy="on", anyio_thread_cache="on")
        self.assertEqual(r2["anyio_lazy"], "on")
        self.assertEqual(r2["anyio_thread_cache"], "on")
        self.assertEqual(len(r2["anyio_lazy_hashes"]), len(lab.ANYIO_LAZY_FILES))

        for ov in (ov1, ov2):
            env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            env["PYTHONPATH"] = str(ov)
            probe = (
                "import sys, pytest, warnings, anyio.pytest_plugin\n"
                "heavy = [m for m in ('asyncio', 'anyio._core._eventloop', 'anyio._backends._asyncio') if m in sys.modules]\n"
                "assert not heavy, f'Unexpected heavy imports: {heavy}'\n"
                "import anyio\n"
                "for name in anyio._LAZY_EXPORTS:\n"
                "    val = getattr(anyio, name)\n"
                "    mod = getattr(val, '__module__', '')\n"
                "    assert not mod.startswith('anyio.'), f'{name}.__module__={mod!r}'\n"
                "with warnings.catch_warnings(record=True) as w:\n"
                "    warnings.simplefilter('always')\n"
                "    _ = anyio.BrokenWorkerIntepreter\n"
                "    assert any(issubclass(item.category, DeprecationWarning) for item in w)\n"
            )
            proc = subprocess.run([sys.executable, "-B", "-c", probe], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            # Verify cold-importing submodules directly never hits circular imports, and abc compat re-exports work.
            for mod in ("anyio.from_thread", "anyio.to_thread", "anyio.abc", "anyio._core._synchronization", "anyio._core._tasks"):
                check = (
                    f"import {mod}, anyio.abc\n"
                    "for sym in ('CapacityLimiter', 'Condition', 'Event', 'Lock', 'Semaphore', 'CancelScope', 'BlockingPortal'):\n"
                    "    assert getattr(anyio.abc, sym) is not None\n"
                )
                p = subprocess.run([sys.executable, "-B", "-c", check], env=env, capture_output=True, text=True, timeout=30)
                self.assertEqual(p.returncode, 0, f"{mod}: {p.stdout}{p.stderr}")

        # Real pytest async test under @pytest.mark.anyio
        async_dir = self.root / "anyio_proj"
        async_dir.mkdir()
        (async_dir / "test_async_anyio.py").write_text(
            "import anyio, pytest\n\n"
            "@pytest.fixture\n"
            "def anyio_backend():\n"
            "    return 'asyncio'\n\n"
            "@pytest.mark.anyio\n"
            "async def test_sleep():\n"
            "    await anyio.sleep(0)\n"
            "    assert True\n",
            encoding="utf-8",
        )
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ov2)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "test_async_anyio.py"],
            cwd=async_dir, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_cov_lazy_reporters_defers_imports_preserves_all_reporters_and_records_uv_link_mode(self):
        receipt, trial, overlay = self._prepare_and_run(
            "cov-lazy", cov_lazy_reporters="on", uv_link_mode="hardlink",
        )
        self.assertEqual(receipt["cov_lazy_reporters"], "on")
        self.assertEqual(receipt["cov_control_variant"], "lazy_reporters")
        self.assertEqual(receipt["cov_control_sha256"], lab.COV_CONTROL_SHA256["lazy_reporters"])
        self.assertEqual(receipt["uv_link_mode"], "hardlink")
        self.assertEqual(trial["uv_link_mode"], "hardlink")

        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(overlay)
        rep_dir = self.root / "cov_reports"
        rep_dir.mkdir()
        probe = (
            "import io, pathlib, sys, coverage\n"
            "eager = [m for m in ('coverage.html', 'coverage.xmlreport', 'coverage.jsonreport', "
            "'coverage.lcovreport', 'coverage.annotate', 'coverage.report') if m in sys.modules]\n"
            "assert not eager, f'Unexpected eager reporter imports: {eager}'\n"
            f"out = pathlib.Path({str(rep_dir)!r})\n"
            "target = out / 'sample.py'\n"
            "target.write_text('def f(x):\\n    return x + 1\\n\\nf(3)\\n', encoding='utf-8')\n"
            "cov = coverage.Coverage(data_file=str(out / '.coverage'))\n"
            "cov.start()\n"
            "exec(compile(target.read_text(encoding='utf-8'), str(target), 'exec'), {})\n"
            "cov.stop()\n"
            "buf = io.StringIO()\n"
            "assert cov.report(file=buf) == 100.0\n"
            "assert cov.html_report(directory=str(out / 'html')) == 100.0\n"
            "assert (out / 'html' / 'index.html').is_file()\n"
            "assert cov.xml_report(outfile=str(out / 'cov.xml')) == 100.0\n"
            "assert (out / 'cov.xml').is_file()\n"
            "assert cov.json_report(outfile=str(out / 'cov.json')) == 100.0\n"
            "assert (out / 'cov.json').is_file()\n"
            "assert cov.lcov_report(outfile=str(out / 'cov.lcov')) == 100.0\n"
            "assert (out / 'cov.lcov').is_file()\n"
            "cov.annotate(directory=str(out / 'ann'))\n"
            "assert any((out / 'ann').iterdir())\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    @unittest.skipUnless(
        _has_package("logfire", "5.3.0")
        and _has_package("anyio", "4.14.2")
        and _has_package("inline-snapshot", "0.35.4"),
        "Requires logfire 5.3.0, anyio 4.14.2, and inline-snapshot 0.35.4",
    )
    def test_controller_sessionstart_has_zero_eager_imports_and_zero_sha256_hashing(self):
        import sysconfig

        options = dict(
            anyio_thread_cache="on",
            anyio_lazy="on",
            logfire_lazy="on",
            inline_snapshot_lazy="on",
            cov_lazy_reporters="on",
            cov_sysmon="on",
            xdist_fast_worker_exit="on",
            xdist_file_dispatch="on",
            cov_fast_parser="on",
            cov_parallel_parse="on",
            socketserver_wakeup="on",
        )
        if _has_package("sentry-sdk", "2.70.0"):
            options["sentry_fast_git"] = "on"
        native_arm64 = sys.platform == "win32" and sysconfig.get_platform() == "win-arm64"
        if native_arm64 and _has_package("protobuf", "6.33.5") and _has_package("argon2-cffi-bindings", "25.1.0"):
            # Reuse existing local cache if present, or stage in temp cache if VS build tools are available.
            cache_dir = self.root / "native-cache"
            cache_dir.mkdir()
            options["protobuf_upb"] = "on"
            options["protobuf_cache"] = cache_dir / "protobuf"
            options["argon2_neon"] = "pool"
            options["argon2_cache"] = cache_dir / "argon2"

        overlay = self._prepare("zero-observer-tax", **options)
        self.assertTrue((overlay / "prepared_identity.json").is_file())

        env = {
            k: v for k, v in os.environ.items()
            if k not in ("PYTHONPATH", "PYTEST_PLUGINS", "PYTEST_CURRENT_TEST")
        }
        env["PYTHONPATH"] = str(overlay)
        probe = (
            "import hashlib, sys\n"
            "from pathlib import Path\n"
            "from types import SimpleNamespace\n"
            "import pytest\n"
            "import coverage\n"
            "import hobl_cov_lab\n"
            "# Verify pytest_sessionstart and pytest_sessionfinish are registered trylast=True under pytest\n"
            "assert getattr(hobl_cov_lab.pytest_sessionstart, 'pytest_impl', None) is not None\n"
            "assert hobl_cov_lab.pytest_sessionstart.pytest_impl['trylast'] is True\n"
            "assert getattr(hobl_cov_lab.pytest_sessionfinish, 'pytest_impl', None) is not None\n"
            "assert hobl_cov_lab.pytest_sessionfinish.pytest_impl['trylast'] is True\n"
            "# Start a real SysMonitor coverage collector just like pytest-cov does in pytest_configure\n"
            "cov = coverage.Coverage(config_file=False, source=['pkg'], data_file=str(Path.cwd() / '.cov_probe'))\n"
            "cov.config.core = 'sysmon'\n"
            "cov.start()\n"
            "plugin = SimpleNamespace(cov_controller=SimpleNamespace(cov=cov, summary=lambda s: 100.0))\n"
            "config = SimpleNamespace(rootpath=Path.cwd(), pluginmanager=SimpleNamespace(getplugin=lambda n: plugin if n == '_cov' else None))\n"
            "sha_calls = []\n"
            "orig_sha256 = hashlib.sha256\n"
            "def spy_sha256(*a, **kw):\n"
            "    sha_calls.append(True)\n"
            "    return orig_sha256(*a, **kw)\n"
            "hashlib.sha256 = spy_sha256\n"
            "try:\n"
            "    before_mods = set(sys.modules)\n"
            "    hobl_cov_lab.pytest_configure(config)\n"
            "    hobl_cov_lab.pytest_sessionstart(SimpleNamespace(config=config))\n"
            "    added_mods = set(sys.modules) - before_mods\n"
            "finally:\n"
            "    hashlib.sha256 = orig_sha256\n"
            "    cov.stop()\n"
            "assert not sha_calls, f'pytest_sessionstart unexpectedly called hashlib.sha256 {len(sha_calls)} times'\n"
            "forbidden_total = [\n"
            "    'anyio._backends._asyncio', 'anyio.from_thread', 'asyncio',\n"
            "    'google.protobuf', 'google._upb._message', '_argon2_cffi_bindings',\n"
            "    'rich', 'opentelemetry', 'requests', 'executing', 'asttokens',\n"
            "    'coverage.html', 'xdist.remote', 'xdist.scheduler.loadscope', 'socketserver', 'sentry_sdk.utils',\n"
            "]\n"
            "leaked = [m for m in forbidden_total if m in sys.modules]\n"
            "assert not leaked, f'pytest_sessionstart eagerly imported forbidden modules: {leaked}'\n"
            "forbidden_added = ['coverage.parser', 'coverage.python', *forbidden_total]\n"
            "newly_loaded = [m for m in forbidden_added if m in added_mods]\n"
            "assert not newly_loaded, f'pytest_sessionstart newly imported forbidden modules: {newly_loaded}'\n"
            "# Also verify pytest_sessionfinish catches a foreign leaked module outside overlay\n"
            "foreign = Path.cwd() / 'foreign_anyio.py'\n"
            "foreign.write_text('x = 1\\n', encoding='utf-8')\n"
            "sys.modules['anyio._leaked_test'] = SimpleNamespace(__file__=str(foreign))\n"
            "try:\n"
            "    hobl_cov_lab.pytest_sessionfinish(SimpleNamespace(config=config), 0)\n"
            "except RuntimeError as exc:\n"
            "    assert 'outside requested overlay' in str(exc), str(exc)\n"
            "else:\n"
            "    raise AssertionError('pytest_sessionfinish failed to reject leaked module outside overlay')\n"
        )
        proc = subprocess.run([sys.executable, "-B", "-c", probe], cwd=self.root, env=env,
                              capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # Verify importing hobl_cov_lab itself does not eagerly import hashlib/libcrypto or heavy CLI stdlib.
        import_probe = (
            "import sys, hobl_cov_lab\n"
            "for mod in ('hashlib', '_hashlib', 'argparse', 'compileall', 'csv', 'shutil', 'subprocess'):\n"
            "    assert mod not in sys.modules, f'hobl_cov_lab eagerly imported {mod}'\n"
        )
        proc2 = subprocess.run([sys.executable, "-B", "-c", import_probe], cwd=self.root, env=env,
                               capture_output=True, text=True, timeout=30)
        self.assertEqual(proc2.returncode, 0, proc2.stdout + proc2.stderr)


if __name__ == "__main__":
    unittest.main()
