# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Small portable CPU probe execution and barrier-contract tests."""
import csv
import importlib.util
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


PROBE = Path(__file__).resolve().parents[1] / "hobl_cpu_probe.py"
spec = importlib.util.spec_from_file_location("cpu_probe_fixture", PROBE)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class CpuProbeTests(unittest.TestCase):
    def test_native_small_runs_schema_breakdown_and_worker_rounding(self):
        keys = {"scenario_runtime", "cpu_1core_time_s", "cpu_allcore_time_s", "cpu_allcore_worker_min_s",
                "cpu_allcore_worker_max_s", "cpu_allcore_cpu_sum_s", "cpu_allcore_scaling", "cpu_count",
                "cpu_single_units", "cpu_allcore_units", "python_version", "python_jit", "python_jit_enabled"}
        with tempfile.TemporaryDirectory(prefix="hobl-cpu-test-") as temp:
            root = Path(temp)
            for workers, actual in ((2, 8), (3, 9)):
                metrics, report = root / "metrics.csv", root / "report.json"
                result = subprocess.run([sys.executable, "-I", "-B", str(PROBE), "--workers", str(workers),
                                         "--single-units", "4", "--total-units", "8",
                                         "--metrics", str(metrics), "--json", str(report)],
                                        capture_output=True, encoding="utf-8", errors="replace", timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(report.read_text())
                with metrics.open(encoding="utf-8", newline="") as stream:
                    rows = dict(csv.reader(stream))
                self.assertEqual(set(rows), keys)
                data = payload["metrics"]
                self.assertEqual(set(data), keys)
                for key in keys - {"python_version", "python_jit", "python_jit_enabled"}:
                    self.assertTrue(math.isfinite(data[key]) and data[key] >= 0, key)
                    if key != "cpu_allcore_cpu_sum_s":
                        self.assertGreater(data[key], 0, key)
                    self.assertEqual(float(rows[key]), data[key])
                self.assertEqual(data["python_version"], sys.version.split()[0])
                self.assertEqual(data["python_jit"], "off")
                self.assertIs(data["python_jit_enabled"], False)
                self.assertEqual(payload["python_build"], sys.version)
                self.assertEqual(data["cpu_count"], workers)
                self.assertEqual(data["cpu_single_units"], 4)
                self.assertEqual(data["cpu_allcore_units"], actual)
                self.assertEqual(payload["units_per_worker"] * workers, actual)
                self.assertEqual(data["scenario_runtime"], round(data["cpu_1core_time_s"] + data["cpu_allcore_time_s"], 3))
                self.assertAlmostEqual(data["cpu_allcore_scaling"],
                                       data["cpu_1core_time_s"] * actual / 4 / data["cpu_allcore_time_s"])
                self.assertEqual(len(payload["all_core"]["workers"]), workers)
                parts = payload["single_core_breakdown_s"]
                self.assertEqual(set(parts), {"interp", "ast_compile", "json", "zlib"})
                self.assertTrue(all(value > 0 for value in parts.values()))
                self.assertLessEqual(sum(parts.values()), payload["single_core"]["workers"][0]["wall_s"])
                self.assertIn("Worker wall:", result.stdout)
                self.assertIn(sys.version, result.stdout)

    def test_timed_worker_window_has_no_file_network_or_spawn_operations(self):
        audit = r'''
timed = False
def audit(event, args):
    if timed and (event == "open" or event.startswith(("socket.", "subprocess.", "os.spawn", "os.exec"))
                  or event in ("os.listdir", "os.scandir", "os.system")):
        raise AssertionError("I/O in CPU window: " + event)
sys.addaudithook(audit)
'''
        code = probe.WORKER.replace("def main():", audit + "\ndef main():\n    global timed")
        code = code.replace("    wall_start = time.perf_counter()", "    timed = True\n    wall_start = time.perf_counter()")
        code = code.replace("    print(json.dumps", "    timed = False\n    print(json.dumps")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", code, "4", "1"],
                                input="GO\n", capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], "READY")
        self.assertEqual(json.loads(lines[1])["units"], 4)

    def test_timer_starts_after_every_worker_ready_and_before_release(self):
        workers = []
        class FakeProcess:
            def __init__(self, *args, **kwargs):
                self.ready = False
                self.released = threading.Event()
                self.finished = False
                process = self
                class Input(io.StringIO):
                    def flush(self):
                        process.released.set()
                class Output(io.StringIO):
                    def readline(self):
                        if not process.ready:
                            process.ready = True
                            return "READY\n"
                        if not process.released.wait(timeout=5):
                            raise AssertionError("Missing worker release")
                        # Windows process CPU clocks can round very short work down to zero.
                        return json.dumps({"wall_s": 1.0, "cpu_s": 0.0, "units": 4, "python_jit_enabled": False})
                self.stdin, self.stdout, self.stderr = Input(), Output(), io.StringIO("")
                workers.append(self)
            def poll(self):
                return 0 if self.finished else None
            def wait(self, timeout=None):
                self.finished = True
                return 0
        clocks = []
        def clock():
            clocks.append(1)
            self.assertEqual(len(workers), 2)
            self.assertTrue(all(worker.ready for worker in workers))
            self.assertEqual(all(worker.released.is_set() for worker in workers), len(clocks) == 2)
            return float(len(clocks))
        with patch.object(probe.subprocess, "Popen", FakeProcess), patch.object(probe.time, "perf_counter", clock):
            result = probe.measure(2, 4)
        self.assertEqual(result["wall_s"], 1.0)
        self.assertTrue(all(worker.finished and worker.stdin.closed and worker.stdout.closed for worker in workers))

    def test_worker_resolution_and_invalid_inputs(self):
        for value in ("0", "1", "00"):
            self.assertEqual(probe.worker_count(value), 1)
        self.assertEqual(probe.worker_count("20"), 20)
        for detected, expected in ((None, 1), (18, 18), (20, 20)):
            with patch.object(probe.os, "cpu_count", return_value=detected):
                self.assertEqual(probe.worker_count("auto"), expected)
        for value in ("", "-1", "AUTO", "1.5", "2 --other"):
            with self.assertRaises(ValueError):
                probe.worker_count(value)
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / "not-written"
            for args in (["--workers", "-1"], ["--single-units", "0"], ["--total-units", "-1"]):
                result = subprocess.run([sys.executable, "-I", "-B", str(PROBE),
                                         "--metrics", str(target), "--json", str(target)] + args,
                                        capture_output=True, text=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(target.exists())

    def test_worker_failure_is_explicit_and_all_owned_processes_are_reaped(self):
        popen = subprocess.Popen
        for worker in ("import sys; sys.stderr.write('injected startup failure'); sys.exit(19)",
                       probe.WORKER.replace("parts = run_units(units, breakdown)", "raise RuntimeError('injected CPU failure')")):
            processes = []
            def start(*args, **kwargs):
                process = popen(*args, **kwargs)
                processes.append(process)
                return process
            with patch.object(probe, "WORKER", worker), patch.object(probe.subprocess, "Popen", side_effect=start):
                with self.assertRaisesRegex(RuntimeError, "injected"):
                    probe.measure(2, 4)
            self.assertEqual(len(processes), 2)
            self.assertTrue(all(process.poll() is not None for process in processes))
            self.assertTrue(all(process.stdin.closed and process.stdout.closed and process.stderr.closed for process in processes))

    @unittest.skipUnless(hasattr(sys, "_jit") and sys._jit.is_available(), "Requires a JIT-enabled runtime build")
    def test_explicit_worker_jit_on_and_off_override_ambient_environment(self):
        for selection, ambient in (("on", "0"), ("off", "1")):
            with patch.dict(probe.os.environ, {"PYTHON_JIT": ambient}):
                result = probe.measure(2, 4, python_jit=selection)
            self.assertTrue(all(row["python_jit_enabled"] is (selection == "on") for row in result["workers"]))


if __name__ == "__main__":
    unittest.main()
