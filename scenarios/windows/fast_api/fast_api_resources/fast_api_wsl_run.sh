#!/bin/bash
# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
set -euo pipefail
root= version= receipt= results= workers=auto loop=1 cpu_only=off variant=combined
start_time= distro= xdist_slow_interleave=off
options=(--cov-bulk-combine on --pytest-no-double-gc on --pytest-fast-ctrl-exit on --python-mimalloc off --anyio-thread-cache on --collect-stat-cache on --xdist-fast-loadgroup on --xdist-file-dispatch on --socketserver-wakeup off --xdist-slow-interleave off)
while (($#)); do
    [[ $# -ge 2 ]] || { echo " ERROR - Missing option value"; exit 1; }
    case "$1" in
        --root) root=$2 ;;
        --python-version) version=$2 ;;
        --receipt) receipt=$2 ;;
        --results) results=$2 ;;
        --workers) workers=$2 ;;
        --loop) loop=$2 ;;
        --cpu-only) cpu_only=$2 ;;
        --cov-variant) variant=$2 ;;
        --start-time) start_time=$2 ;;
        --distro) distro=$2 ;;
        --cov-numbits|--cov-sqlite-keepopen|--xdist-parallel-start|--xdist-early-exit|--cov-buffered-lines|--xdist-no-dup-cov|--cov-sysmon|--xdist-fast-worker-exit|--cov-bulk-combine|--pytest-no-double-gc|--pytest-fast-ctrl-exit|--python-mimalloc|--anyio-thread-cache|--collect-stat-cache|--xdist-fast-loadgroup|--xdist-file-dispatch|--socketserver-wakeup|--xdist-slow-interleave)
            [[ $2 == on || $2 == off ]] || { echo " ERROR - Invalid optimization selection"; exit 1; }
            if [[ $1 == --xdist-slow-interleave ]]; then xdist_slow_interleave=$2; fi
            options+=("$1" "$2") ;;
        *) echo " ERROR - Unknown WSL option: $1"; exit 1 ;;
    esac
    shift 2
done
[[ $(id -u) != 0 ]] || { echo " ERROR - FastAPI tests must not run as root"; exit 1; }
case "$version" in 3.12.10|3.13.17|3.14.10|3.15.2) ;; *) echo " ERROR - Invalid Python version"; exit 1 ;; esac
[[ $workers =~ ^(auto|[0-9]+)$ && $loop =~ ^[1-9][0-9]*$ ]] || { echo " ERROR - Invalid workers/loop"; exit 1; }
[[ $cpu_only == on || $cpu_only == off ]] || { echo " ERROR - Invalid CPU mode"; exit 1; }
[[ $variant == stock || $variant == reuse || $variant == combined ]] || { echo " ERROR - Invalid coverage variant"; exit 1; }
[[ $receipt =~ ^fast_api13_wsl[A-Za-z0-9._-]*\.ready$ ]] || { echo " ERROR - Invalid receipt"; exit 1; }
root=$(realpath -e -- "$root")
case "$root" in /mnt/*) echo " ERROR - Windows-mounted workload refused"; exit 1 ;; esac
[[ $(stat -f -c %T "$root") == ext2/ext3 ]] || { echo " ERROR - Native ext4 required"; exit 1; }
[[ $results =~ ^loop-[0-9]+-[a-f0-9]{32}$ ]] || { echo " ERROR - Invalid results directory"; exit 1; }
log_dir="$root/results/$results"
mkdir -p "$log_dir"
venv="$root/.venv-$version"
python="$venv/bin/python"
tools="$root/cov_tools"
[[ -f $venv/$receipt && -x $python ]] || { echo " ERROR - WSL prep receipt/runtime missing; re-prep required"; exit 1; }
unset PYTHONHOME PYTHONPATH PYTEST_PLUGINS COVERAGE_PROCESS_START COVERAGE_PROCESS_CONFIG
unset PIP_EXTRA_INDEX_URL PIP_FIND_LINKS
export PYTHON_JIT=0 PYTHONIOENCODING=utf-8 PIP_CONFIG_FILE=/dev/null
export PIP_INDEX_URL=https://packagefeedproxy.microsoft.io/pypi/simple
export PIP_CACHE_DIR="$root/cache/pip" UV_CACHE_DIR="$root/cache/uv"
"$python" -c "import sys,sysconfig; cfg=sysconfig.get_config_var('CONFIG_ARGS') or ''; assert sys.version.split()[0]=='$version'; assert not (hasattr(sys,'_jit') and sys._jit.is_enabled()); pgo='on' if '--enable-optimizations' in cfg else 'off'; lto='on' if '--with-lto' in cfg else 'off'; shared='on' if '--enable-shared' in cfg else 'off'; print(f'{sys.version} | pgo={pgo} lto={lto} shared={shared} | CONFIG_ARGS={cfg}')"
lab=
cleanup() {
    code=$?
    trap - EXIT
    if [[ -n $lab && -d $lab ]]; then
        case "$lab" in "$root"/cov-lab-*) rm -rf -- "$lab" || code=1 ;; *) echo " ERROR - Unexpected overlay path" >&2; code=1 ;; esac
    fi
    if ((code)); then echo " ERROR - WSL run failed ($code); logs: $log_dir" >&2; fi
    exit "$code"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
control() {
    printf 'HOBL_%s\n' "$1"
    IFS= read -r ack
    [[ $ack == GO ]] || { echo " ERROR - Host trace/phase acknowledgement missing"; exit 1; }
}
metrics="$log_dir/fast_api_results.csv"
test_status=0
if [[ $cpu_only == on ]]; then
    control TRACE_START
    control phase.run_test.start
    "$python" -I -B "$tools/hobl_cpu_probe.py" --workers "$workers" --metrics "$metrics" \
        --json "$log_dir/fast_api_cpu_probe.json" --python-jit off > "$log_dir/fast_api_cpu_probe.log" 2>&1 || test_status=$?
    control phase.run_test.end
    control TRACE_STOP
    ((test_status == 0)) || exit "$test_status"
else
    cd "$root/fastapi"
    "$python" -c 'import fastapi,pytest,coverage; from coverage.tracer import CTracer'
    lab=$(mktemp -d "$root/cov-lab-XXXXXXXX")
    overlay="$lab/$variant"
    "$python" -I -B "$tools/hobl_cov_lab.py" prepare "$overlay" "${options[@]}" --python-jit off
    effective_mimalloc=$("$python" -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["python_mimalloc_effective"])' "$overlay/settings.json")
    case "$effective_mimalloc" in on) pytest_allocator=mimalloc ;; off) pytest_allocator=default ;; *) echo " ERROR - Invalid effective mimalloc selection"; exit 1 ;; esac
    measure() {
        "$python" -I -B - "$@" <<'TIME'
import pathlib, subprocess, sys, time
log, timing, *command = sys.argv[1:]
with open(log, "w") as stream:
    start = time.perf_counter()
    result = subprocess.run(["/usr/bin/time", "-p", "-o", timing, *command], stdout=stream, stderr=subprocess.STDOUT)
    elapsed = time.perf_counter() - start
pathlib.Path(timing + ".wall").write_text(str(elapsed))
raise SystemExit(result.returncode)
TIME
    }
    control TRACE_START
    control phase.run_build.start
    measure "$log_dir/fast_api_build.log" "$log_dir/fast_api_build_time.log" \
        "$venv/bin/uv" build --python "$python" --no-python-downloads --no-config \
        --default-index "$PIP_INDEX_URL" --system-certs
    control phase.run_build.end
    export PYTHONPATH="$overlay:./docs_src" PYTEST_PLUGINS=hobl_cov_lab
    dist=loadgroup
    [[ $workers =~ ^0+$ ]] && dist=no
    control phase.run_test.start
    ( export PYTHONMALLOC="$pytest_allocator" HOBL_XDIST_SLOW_INTERLEAVE="$xdist_slow_interleave"; measure "$log_dir/fast_api_test.log" "$log_dir/fast_api_test_time.log" \
        "$python" -m pytest -n "$workers" --dist "$dist" --cov --cov-context=test --cov-report=term tests scripts/tests ) || test_status=$?
    control phase.run_test.end
    control TRACE_STOP
    "$python" -I -B - "$log_dir" <<'METRICS'
import csv, pathlib, sys
root = pathlib.Path(sys.argv[1])
values = {}
for phase in ("build", "test"):
    path = root / f"fast_api_{phase}_time.log"
    timing = dict(line.split() for line in path.read_text().splitlines() if line.startswith(("real ", "user ", "sys ")))
    values[phase + "_time"] = float(path.with_suffix(".log.wall").read_text())
    values[phase + "_real"] = float(timing["real"])
    values[phase + "_user"] = float(timing["user"])
    values[phase + "_sys"] = float(timing["sys"])
    values[phase + "_cputime"] = float(timing["user"]) + float(timing["sys"])
values["scenario_runtime"] = values["build_time"] + values["test_time"]
with (root / "fast_api_results.csv").open("w", newline="") as stream:
    csv.writer(stream).writerows(values.items())
METRICS
    "$python" -I -B "$tools/hobl_cov_lab.py" finalize "$overlay" "${options[@]}" --python-jit off \
        --metrics "$metrics" --trials "$log_dir/fast_api_cov_trials.jsonl" --receipt "$log_dir/fast_api_cov_receipt.json" \
        --workers "$workers" --loop "$loop" --exit-code "$test_status" || {
            code=$?
            echo " ERROR - WSL coverage attestation failed" >&2
            ((test_status)) && exit "$test_status"
            exit "$code"
        }
fi
"$python" -I -B - "$log_dir" "$distro" "$start_time" "$cpu_only" <<'RESULTS'
import csv, datetime, pathlib, platform, sys
root, distro, start, cpu = sys.argv[1:]
root = pathlib.Path(root)
metrics = root / "fast_api_results.csv"
with metrics.open(newline="") as stream:
    values = dict(csv.reader(stream))
values.update(architecture=platform.machine(), wsl_distro=distro, wsl_kernel=platform.release())
with metrics.open("w", newline="") as stream:
    csv.writer(stream).writerows(values.items())
elapsed = (datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(start)).total_seconds()
keys = ("cpu_1core_time_s", "cpu_allcore_time_s") if cpu == "on" else ("build_time", "test_time")
name = "fast_api_cpu_time.trace" if cpu == "on" else "result_time.trace"
with (root / name).open("w", newline="") as stream:
    csv.writer(stream).writerows([["Timestamp", *keys, "total_time"], [elapsed, *(values[k] for k in keys), values["scenario_runtime"]]])
print("FastAPI WSL metrics: " + ", ".join(f"{key}={value}" for key, value in values.items()))
RESULTS
exit "$test_status"
