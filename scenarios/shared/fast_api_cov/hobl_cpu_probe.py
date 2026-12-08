# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Portable CPU-only work: ready-barrier timing excludes interpreter startup and warmup."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time


WORKER = r'''
import ast
import json
import sys
import time
import zlib

SRC = """
class Sample:
    def transform(self, values):
        return {str(value): [item * item for item in range(value % 9)] for value in values}
""" * 60
BLOB = (SRC * 20).encode()
PAYLOAD = {"items": [{"name": str(i), "values": list(range(24))} for i in range(60)]}

def interp():
    dispatch = {"add": lambda value: (value + 17) & 65535,
                "xor": lambda value: value ^ 12345}
    value = 0
    for index in range(40000):
        value = dispatch["add" if index & 1 else "xor"](value)
    return value

def ast_compile():
    return compile(ast.parse(SRC), "<m>", "exec")

def json_work():
    return json.loads(json.dumps(PAYLOAD))

def zlib_work():
    return zlib.compress(BLOB, 6)

OPERATIONS = (("interp", interp), ("ast_compile", ast_compile), ("json", json_work), ("zlib", zlib_work))

def run_units(units, breakdown):
    parts = dict.fromkeys((name for name, _ in OPERATIONS), 0.0)
    for _ in range(units):
        for name, operation in OPERATIONS:
            if breakdown:
                start = time.perf_counter()
                operation()
                parts[name] += time.perf_counter() - start
            else:
                operation()
    return parts

def main():
    units = int(sys.argv[1])
    breakdown = sys.argv[2] == "1"
    requested_jit = sys.argv[3] if len(sys.argv) > 3 else "off"
    jit = getattr(sys, "_jit", None)
    jit_enabled = bool(jit is not None and jit.is_enabled())
    if jit_enabled != (requested_jit == "on") or (jit_enabled and not jit.is_available()):
        raise RuntimeError("CPU worker JIT does not match requested selection")
    run_units(5, False)
    print("READY", flush=True)
    if sys.stdin.readline().strip() != "GO":
        raise RuntimeError("CPU probe worker did not receive GO")
    wall_start = time.perf_counter()
    cpu_start = time.process_time()
    parts = run_units(units, breakdown)
    cpu_seconds = time.process_time() - cpu_start
    wall_seconds = time.perf_counter() - wall_start
    print(json.dumps({"wall_s": wall_seconds, "cpu_s": cpu_seconds, "units": units,
                      "breakdown_s": parts if breakdown else None, "python_jit_enabled": jit_enabled}), flush=True)

if __name__ == "__main__":
    main()
'''


def worker_count(value):
    if value == "auto":
        return os.cpu_count() or 1
    if not value.isascii() or not value.isdecimal():
        raise ValueError("workers must be auto or a non-negative integer")
    return max(1, int(value))


def positive_int(value):
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("units must be positive")
    return result


def measure(workers, units, breakdown=False, python_jit="off"):
    processes = []
    pool = ThreadPoolExecutor(max_workers=workers)
    env = os.environ.copy()
    for name in list(env):
        if name.startswith("PYTHON") or name in ("COVERAGE_PROCESS_START", "COVERAGE_PROCESS_CONFIG", "PYTEST_PLUGINS"):
            env.pop(name, None)
    env["PYTHON_JIT"] = "1" if python_jit == "on" else "0"
    try:
        for _ in range(workers):
            processes.append(subprocess.Popen(
                # -I ignores PYTHON_JIT. Keep user site/CWD out and sanitize other Python environment settings.
                [sys.executable, "-s", "-P", "-B", "-c", WORKER, str(units), "1" if breakdown else "0", python_jit],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", env=env))
        ready = [pool.submit(process.stdout.readline) for process in processes]
        for process, future in zip(processes, ready):
            if future.result(timeout=120).strip() != "READY":
                status = process.wait(timeout=5)
                raise RuntimeError(f"CPU worker failed before READY (status {status}): {process.stderr.read()}")
        # Reader threads already exist; worker imports, allocations and five warmup units are finished.
        completed = [pool.submit(process.stdout.readline) for process in processes]
        start = time.perf_counter()
        for process in processes:
            process.stdin.write("GO\n")
            process.stdin.flush()
        rows = [future.result(timeout=3600) for future in completed]
        elapsed = time.perf_counter() - start
        results = []
        for process, row in zip(processes, rows):
            process.stdin.close()
            status = process.wait(timeout=30)
            error = process.stderr.read()
            if status or not row:
                raise RuntimeError(f"CPU worker failed (status {status}): {error}")
            result = json.loads(row)
            if (result.get("units") != units or any(not isinstance(result.get(key), (int, float))
                    or not math.isfinite(result[key]) or result[key] < 0 for key in ("wall_s", "cpu_s"))
                    or result["wall_s"] == 0 or result.get("python_jit_enabled") is not (python_jit == "on")):
                raise ValueError("CPU worker returned invalid timing or unit count")
            results.append(result)
        return {"wall_s": elapsed, "workers": results}
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        pool.shutdown(wait=True, cancel_futures=True)


def run(workers, metrics_path, json_path, single_units=360, total_units=7200, python_jit="off"):
    count = worker_count(workers)
    per_worker = max(1, round(total_units / count))
    single = measure(1, single_units, breakdown=True, python_jit=python_jit)
    allcore = measure(count, per_worker, python_jit=python_jit)
    actual = per_worker * count
    durations = [worker["wall_s"] for worker in allcore["workers"]]
    metrics = {
        "scenario_runtime": round(single["wall_s"] + allcore["wall_s"], 3),
        "cpu_1core_time_s": single["wall_s"],
        "cpu_allcore_time_s": allcore["wall_s"],
        "cpu_allcore_worker_min_s": min(durations),
        "cpu_allcore_worker_max_s": max(durations),
        "cpu_allcore_cpu_sum_s": sum(worker["cpu_s"] for worker in allcore["workers"]),
        "cpu_allcore_scaling": single["wall_s"] * (actual / single_units) / allcore["wall_s"],
        "cpu_count": count,
        "cpu_single_units": single_units,
        "cpu_allcore_units": actual,
        "python_version": platform.python_version(),
        "python_jit": python_jit,
        "python_jit_enabled": single["workers"][0]["python_jit_enabled"],
    }
    report = {
        "metrics": metrics, "python_build": sys.version, "python_executable": sys.executable,
        "platform": platform.platform(), "requested_total_units": total_units,
        "units_per_worker": per_worker, "warmup_units_per_worker": 5,
        "single_core": single, "all_core": allcore,
        "single_core_breakdown_s": single["workers"][0]["breakdown_s"],
        "timing": "Parent barrier-to-result wall includes pipe coordination; worker windows contain only in-memory CPU work. Spawn, warmup and finalization excluded.",
    }
    with metrics_path.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(metrics.items())
    json_path.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print("========================================")
    print("Python CPU-only metrics (startup/warmup excluded)")
    print(f"1-core: {single['wall_s']:.3f}s ({single_units} units)")
    print(f"{count}-core: {allcore['wall_s']:.3f}s ({actual} units, {per_worker} per worker)")
    print(f"Worker wall: [{min(durations):.3f}..{max(durations):.3f}]s; "
          f"CPU sum: {metrics['cpu_allcore_cpu_sum_s']:.3f}s; scaling: {metrics['cpu_allcore_scaling']:.3f}x")
    print("1-core breakdown: " + ", ".join(f"{name}={value:.3f}s" for name, value in report["single_core_breakdown_s"].items()))
    print(f"scenario_runtime: {metrics['scenario_runtime']:.3f}s")
    print(f"Python: {sys.version}")
    print(f"python_jit={python_jit} python_jit_enabled={str(metrics['python_jit_enabled']).lower()}")
    print("========================================")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", default="auto")
    parser.add_argument("--metrics", type=Path, required=True)
    parser.add_argument("--json", type=Path, required=True)
    parser.add_argument("--single-units", type=positive_int, default=360)
    parser.add_argument("--total-units", type=positive_int, default=7200)
    parser.add_argument("--python-jit", choices=("off", "on"), default="off")
    args = parser.parse_args()
    try:
        run(args.workers, args.metrics, args.json, args.single_units, args.total_units, args.python_jit)
    except (OSError, ValueError, RuntimeError, TimeoutError, subprocess.SubprocessError) as error:
        sys.exit(f" ERROR - CPU probe: {error}")
