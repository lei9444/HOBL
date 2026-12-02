# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

"""Prepare private coverage packages and attest the implementations loaded by pytest."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
from importlib.metadata import distribution
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import perf_counter_ns


ENGINE_SHA256 = {
    "stock": "2c72f745ed5c9e3acb0de5a7ee8e2b93fc0d898d4a462cf699690a33929920a2",
    "reuse": "86e8cad549a42309482601ddd49821732b9d52fba45efd008ac6aef28ff9aea4",
}
SQLDATA_SHA256 = {
    "stock": "fd84fbd228966e363a0b0771c71c9630d8a8d47acebfa7dee781c3218882306e",
    "bitmap": "44f80a3a3bf8db35881f17dd71582a0a27a7050263d5f56586961988b070c768",
}
VARIANTS = {"stock": ("stock", "stock"), "reuse": ("reuse", "stock"), "combined": ("reuse", "bitmap")}
TIMINGS = ("coverage_report_time_s", "coverage_bitmap_read_time_s")


def check_source(path, expected):
    data = path.read_bytes()
    # Windows wheels can ship CRLF. Attest normalized source and record the actual file digest.
    normalized = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    if normalized != expected:
        raise ValueError(f"Unexpected source at {path}: LF SHA-256 {normalized}, expected {expected}")
    return hashlib.sha256(data).hexdigest()


def venv_package(project, module, version):
    dist = distribution(project)
    package = Path(dist.locate_file(module)).resolve(strict=True)
    if dist.version != version or sys.prefix == sys.base_prefix or not package.is_relative_to(Path(sys.prefix).resolve()):
        raise ValueError(f"Expected the scenario venv's {project} {version}, got {dist.version} at {package}")
    return package


def apply_delta(git, overlay, target, patch_name, strip):
    target.write_bytes(target.read_bytes().replace(b"\r\n", b"\n"))
    delta = Path(__file__).with_name(patch_name).read_text(encoding="utf-8")
    subprocess.run([git, "-c", "core.autocrlf=false", "apply", "--no-index", f"-p{strip}", "-"],
                   cwd=overlay, input=delta.encode("utf-8"), check=True)


def prepare(overlay):
    if overlay.name not in VARIANTS:
        raise ValueError(f"Unknown coverage lab variant: {overlay.name}")
    report, reader = VARIANTS[overlay.name]
    pytest_cov = venv_package("pytest-cov", "pytest_cov", "7.1.0")
    coverage = venv_package("coverage", "coverage", "7.17.2")
    check_source(pytest_cov / "engine.py", ENGINE_SHA256["stock"])
    check_source(coverage / "sqldata.py", SQLDATA_SHA256["stock"])
    git = shutil.which("git")
    if not git:
        raise FileNotFoundError("Git is required for the FastAPI coverage experiment")
    revision = subprocess.check_output([git, "rev-parse", "HEAD"], text=True).strip()
    if revision != "5add7a458d629b07311d48261f696b5ac2bb9a5f" or distribution("fastapi").version != "0.162.5":
        raise ValueError(f"Expected FastAPI 0.162.5 checkout and venv; found HEAD {revision}. Re-run FastAPI prep.")

    overlay.mkdir()  # Never reuse compiled bytecode or an earlier run's receipt.
    for package in (pytest_cov, coverage):
        shutil.copytree(package, overlay / package.name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    engine = overlay / "pytest_cov" / "engine.py"
    sqldata = overlay / "coverage" / "sqldata.py"
    if report == "reuse":
        apply_delta(git, overlay, engine, "report-reuse.patch", 2)
    if reader == "bitmap":
        apply_delta(git, overlay, sqldata, "coverage-bitmap.patch", 1)
    check_source(engine, ENGINE_SHA256[report])
    check_source(sqldata, SQLDATA_SHA256[reader])
    shutil.copyfile(__file__, overlay / Path(__file__).name)
    (overlay / "source.txt").write_text(str(Path.cwd().resolve()), encoding="utf-8")
    print(f"Prepared {overlay.name} in {overlay} from {pytest_cov} and {coverage}")


def identity(overlay):
    report, reader = VARIANTS[overlay.name]
    engine = overlay / "pytest_cov" / "engine.py"
    sqldata = overlay / "coverage" / "sqldata.py"
    return dict(variant=overlay.name, pytest_cov="7.1.0", report_variant=report,
                engine_sha256=check_source(engine, ENGINE_SHA256[report]), engine_path=str(engine),
                coverage_py="7.17.2", reader_variant=reader,
                sqldata_sha256=check_source(sqldata, SQLDATA_SHA256[reader]), sqldata_path=str(sqldata),
                python=sys.version.split()[0], python_executable=sys.executable)


def timed_report(controller, data_class, receipt, path):
    summary = controller.summary

    def measure(stream):
        if controller.cov.config.branch:
            raise RuntimeError("FastAPI bitmap timing requires line coverage, not branch coverage")
        lines = data_class.lines
        bitmap_ns = 0

        def timed_lines(data, filename):
            nonlocal bitmap_ns
            start = perf_counter_ns()
            try:
                return lines(data, filename)
            finally:
                bitmap_ns += perf_counter_ns() - start

        # Bracket reads only during the controller's report, never collection or worker execution.
        data_class.lines = timed_lines
        try:
            start = perf_counter_ns()
            total = summary(stream)
            report_ns = perf_counter_ns() - start
        finally:
            data_class.lines = lines
        measured = dict(receipt, coverage_report_time_s=report_ns / 1e9,
                        coverage_bitmap_read_time_s=bitmap_ns / 1e9)
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(measured), encoding="utf-8")
        pending.replace(path)
        return total

    return measure


def pytest_sessionstart(session):
    """Receipt from the actual controller, not an independent preflight import."""
    if hasattr(session.config, "workerinput") or os.environ.get("PYTEST_CURRENT_TEST"):
        return
    overlay = Path(__file__).resolve().parent
    if session.config.rootpath.resolve() != Path((overlay / "source.txt").read_text(encoding="utf-8")):
        return
    plugin = session.config.pluginmanager.getplugin("_cov")
    if plugin is None or plugin.cov_controller is None:
        raise RuntimeError("The coverage variant requires an active pytest-cov controller")
    module = sys.modules[plugin.cov_controller.summary.__module__]
    engine = Path(module.__file__).resolve(strict=True)
    if engine != overlay / "pytest_cov" / "engine.py":
        raise RuntimeError(f"pytest loaded {engine}, not the requested overlay in {overlay}")
    data_module = sys.modules["coverage.sqldata"]
    sqldata = Path(data_module.__file__).resolve(strict=True)
    if sqldata != overlay / "coverage" / "sqldata.py":
        raise RuntimeError(f"pytest loaded {sqldata}, not the requested overlay in {overlay}")
    receipt = identity(overlay)
    path = overlay / "loaded.json"
    with path.open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream)
    controller = plugin.cov_controller
    controller.summary = timed_report(controller, data_module.CoverageData, receipt, path)


def finalize(overlay, metrics, trials, receipt_path, workers, loop, exit_code):
    expected = identity(overlay)
    path = overlay / "loaded.json"
    if not path.is_file():
        raise ValueError("The pytest controller did not attest the requested coverage variant; see the test log")
    receipt = json.loads(path.read_text(encoding="utf-8"))
    if any(receipt.get(key) != value for key, value in expected.items()):
        raise ValueError("Controller coverage identity does not match the requested overlay")
    report, bitmap = (receipt.get(key) for key in TIMINGS)
    valid = (all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
                 for value in (report, bitmap)) and 0 < bitmap <= report)
    if not valid:
        if exit_code == 0:
            raise ValueError("Missing or invalid coverage report timings; refusing a successful trial")
        for key in TIMINGS:
            receipt[key] = None
        receipt["timing_error"] = "Coverage report did not complete"
    with metrics.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream))
    values = dict(rows)
    times = {key: float(values[key]) for key in ("build_time", "test_time", "scenario_runtime")}
    if not all(math.isfinite(value) and value >= 0 for value in times.values()):
        raise ValueError("Invalid benchmark timings")
    receipt.update(times, workers_requested=workers, loop=loop, pytest_exit_code=exit_code,
                   run_id=overlay.parent.name, utc=datetime.now(timezone.utc).isoformat())
    encoded = json.dumps(receipt, allow_nan=False)
    receipt_path.write_text(encoded + "\n", encoding="utf-8")
    with trials.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(encoded + "\n")
    rows = [row for row in rows if row[0] not in TIMINGS]
    rows.extend([key, "" if receipt[key] is None else format(receipt[key], ".9f")] for key in TIMINGS)
    with metrics.open("w", encoding="utf-8", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerows(rows)
    print(f"Coverage trial: {encoded}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare").add_argument("overlay", type=Path)
    result = commands.add_parser("finalize")
    result.add_argument("overlay", type=Path)
    result.add_argument("--metrics", type=Path, required=True)
    result.add_argument("--trials", type=Path, required=True)
    result.add_argument("--receipt", type=Path, required=True)
    result.add_argument("--workers", required=True)
    result.add_argument("--loop", type=int, required=True)
    result.add_argument("--exit-code", type=int, required=True)
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.overlay.resolve())
        else:
            finalize(args.overlay.resolve(), args.metrics, args.trials, args.receipt,
                     args.workers, args.loop, args.exit_code)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(f" ERROR - Coverage variant: {error}")
