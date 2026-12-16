#!/bin/sh
# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

TARGET_PYTHON_VERSION="3.13.17"
PYTHON_JIT_SELECTION="off"

WORKERS="${1:-auto}"
LOOP_NUM="${2:-1}"
TRACE_DIR=""
TRACE_TOKEN=""
COV_VARIANT="combined"
CPU_ONLY="off"
COV_NUMBITS="on"
COV_SQLITE_KEEPOPEN="on"
XDIST_PARALLEL_START="on"
XDIST_EARLY_EXIT="on"
COV_BUFFERED_LINES="on"
XDIST_NO_DUP_COV="on"
COV_SYSMON="on"
XDIST_FAST_WORKER_EXIT="on"
COV_BULK_COMBINE="on"
PYTEST_NO_DOUBLE_GC="on"
PYTEST_FAST_CTRL_EXIT="on"
PYTHON_MIMALLOC="off"
ANYIO_THREAD_CACHE="on"
COLLECT_STAT_CACHE="on"
XDIST_FAST_LOADGROUP="on"
XDIST_FILE_DISPATCH="on"
SOCKETSERVER_WAKEUP="off"
XDIST_SLOW_INTERLEAVE="off"
if [ "$#" -gt 0 ]; then shift; fi
if [ "$#" -gt 0 ]; then shift; fi
POSITION=0
LEGACY_TRACE_FIRST=0
while [ "$#" -gt 0 ]; do
    case "$1" in
        --python-version)
            case "${2:-}" in
                3.12.10|3.13.17|3.14.10|3.15.2) TARGET_PYTHON_VERSION="$2" ;;
                *) echo " ERROR - --python-version requires 3.12.10, 3.13.17, 3.14.10 or 3.15.2."; exit 1 ;;
            esac
            shift 2
            ;;
        --python-jit|--cpu-only|--cov-numbits|--cov-sqlite-keepopen|--xdist-parallel-start|--xdist-early-exit|--cov-buffered-lines|--xdist-no-dup-cov|--cov-sysmon|--xdist-fast-worker-exit|--cov-bulk-combine|--pytest-no-double-gc|--pytest-fast-ctrl-exit|--python-mimalloc|--anyio-thread-cache|--collect-stat-cache|--xdist-fast-loadgroup|--xdist-file-dispatch|--socketserver-wakeup|--xdist-slow-interleave)
            case "${2:-}" in
                on|off) ;;
                *) echo " ERROR - $1 requires on or off."; exit 1 ;;
            esac
            case "$1" in
                --python-jit) PYTHON_JIT_SELECTION="$2" ;;
                --cpu-only) CPU_ONLY="$2" ;;
                --cov-numbits) COV_NUMBITS="$2" ;;
                --cov-sqlite-keepopen) COV_SQLITE_KEEPOPEN="$2" ;;
                --xdist-parallel-start) XDIST_PARALLEL_START="$2" ;;
                --xdist-early-exit) XDIST_EARLY_EXIT="$2" ;;
                --cov-buffered-lines) COV_BUFFERED_LINES="$2" ;;
                --xdist-no-dup-cov) XDIST_NO_DUP_COV="$2" ;;
                --cov-sysmon) COV_SYSMON="$2" ;;
                --xdist-fast-worker-exit) XDIST_FAST_WORKER_EXIT="$2" ;;
                --cov-bulk-combine) COV_BULK_COMBINE="$2" ;;
                --pytest-no-double-gc) PYTEST_NO_DOUBLE_GC="$2" ;;
                --pytest-fast-ctrl-exit) PYTEST_FAST_CTRL_EXIT="$2" ;;
                --python-mimalloc) PYTHON_MIMALLOC="$2" ;;
                --anyio-thread-cache) ANYIO_THREAD_CACHE="$2" ;;
                --collect-stat-cache) COLLECT_STAT_CACHE="$2" ;;
                --xdist-fast-loadgroup) XDIST_FAST_LOADGROUP="$2" ;;
                --xdist-file-dispatch) XDIST_FILE_DISPATCH="$2" ;;
                --socketserver-wakeup) SOCKETSERVER_WAKEUP="$2" ;;
                --xdist-slow-interleave) XDIST_SLOW_INTERLEAVE="$2" ;;
            esac
            shift 2
            ;;
        --*) echo " ERROR - Unknown option: $1"; exit 1 ;;
        *)
            case "$POSITION" in
                0)
                    case "$1" in
                        "") POSITION=1 ;;
                        stock|reuse|combined) COV_VARIANT="$1"; POSITION=1 ;;
                        /*)
                            # Legacy callers put the trace pair before the optional variant.
                            TRACE_DIR="$1"; POSITION=2; LEGACY_TRACE_FIRST=1
                            ;;
                        *) echo " ERROR - Invalid coverage variant or trace directory: $1"; exit 1 ;;
                    esac
                    ;;
                1) TRACE_DIR="$1"; POSITION=2 ;;
                2) TRACE_TOKEN="$1"; POSITION=3 ;;
                3)
                    if [ "$LEGACY_TRACE_FIRST" -ne 1 ]; then
                        echo " ERROR - Unexpected argument: $1"; exit 1
                    fi
                    COV_VARIANT="${1:-combined}"; POSITION=4
                    ;;
                *) echo " ERROR - Unexpected argument: $1"; exit 1 ;;
            esac
            shift
            ;;
    esac
done
if [ "$PYTHON_JIT_SELECTION" = on ]; then
    case "$TARGET_PYTHON_VERSION" in
        3.14.10|3.15.2) ;;
        *) echo " ERROR - python_jit=on requires Python 3.14.10 or 3.15.2."; exit 1 ;;
    esac
fi
if [ "$XDIST_SLOW_INTERLEAVE" = on ] && [ "$XDIST_FILE_DISPATCH" != on ]; then
    echo " ERROR - xdist_slow_interleave=on requires xdist_file_dispatch=on."
    exit 1
fi
VENV_NAME=".venv"
if [ "$TARGET_PYTHON_VERSION" != "3.12.10" ]; then VENV_NAME=".venv-$TARGET_PYTHON_VERSION"; fi
case "$COV_VARIANT" in
    stock|reuse|combined) ;;
    *) echo " ERROR - Invalid coverage variant: $COV_VARIANT"; exit 1 ;;
esac
if [ "$TRACE_DIR" = "''" ] || [ "$TRACE_TOKEN" = "''" ] ||
    { [ -n "$TRACE_DIR" ] && [ -z "$TRACE_TOKEN" ]; } ||
    { [ -z "$TRACE_DIR" ] && [ -n "$TRACE_TOKEN" ]; }; then
    echo " ERROR - Trace directory and token must both be provided without literal empty quotes."
    exit 1
fi
ROOT_LOG_DIR="/Users/Shared/hobl_data"
LOG_DIR="${TRACE_DIR:-$ROOT_LOG_DIR}"
METRICS_FILE="$LOG_DIR/mac_fast_api_results.csv"
LOG_FILE="$LOG_DIR/mac_fast_api_run.log"

# Create log directory if it doesn't exist
if [ ! -d "$LOG_DIR" ]; then
    mkdir -p "$LOG_DIR"
fi

log() {
    echo "$1"
    echo "$1" >> "$LOG_FILE"
}

# Helper function for error checking
check_status() {
    if [ $? -ne 0 ]; then
        log " ERROR - $1 failed"
        exit 1
    fi
    log "✓ $1 successful"
}

# Helper function to verify command exists
check_command() {
    if command -v "$1" >/dev/null 2>&1; then
        log "✓ $1 is available"
        return 0
    else
        log " ERROR - $1 is not available"
        return 1
    fi
}

# Helper function to parse time output and calculate cputime
# Args: $1 = time log file, $2 = phase name prefix (e.g., "build" or "test")
# Sets: <prefix>_real, <prefix>_user, <prefix>_sys, <prefix>_cputime
#
# Time metrics explained:
#   Real - Wall clock time from start to finish of the call. This is all elapsed time
#          including time slices used by other processes and time the process spends
#          blocked (for example if it is waiting for I/O to complete).
#
#   User - The amount of CPU time spent in user-mode code (outside the kernel) within
#          the process. This is only actual CPU time used in executing the process.
#          Other processes and time the process spends blocked do not count towards
#          this figure.
#
#   Sys  - The amount of CPU time spent in the kernel within the process. This means
#          executing CPU time spent in system calls within the kernel, as opposed to
#          library code, which is still running in user-space. Like 'user', this is
#          only CPU time used by the process.
#
#   User+Sys (cputime) - How much actual CPU time your process used. Note that this is
#          across all CPUs, so if the process has multiple threads on a multi-processor
#          system, it could potentially exceed the wall clock time reported by 'Real'.
#          These figures include the 'User' and 'Sys' time of all child processes when
#          they could have been collected (e.g., by wait(2) or waitpid(2)).
#
parse_time_output() {
    local time_file="$1"
    local prefix="$2"
    
    if [ ! -f "$time_file" ]; then
        log " ERROR - Time log file not found: $time_file"
        return 1
    fi
    
    # Parse the -p format output (real, user, sys on separate lines)
    local real_val=$(grep "^real" "$time_file" | awk '{print $2}')
    local user_val=$(grep "^user" "$time_file" | awk '{print $2}')
    local sys_val=$(grep "^sys" "$time_file" | awk '{print $2}')
    
    # Calculate cputime = user + sys
    local cputime=$(echo "$user_val + $sys_val" | bc)
    
    # Export values using eval for dynamic variable names
    eval "${prefix}_real=$real_val"
    eval "${prefix}_user=$user_val"
    eval "${prefix}_sys=$sys_val"
    eval "${prefix}_cputime=$cputime"
    
    log "✓ Parsed $prefix phase: real=${real_val}s, user=${user_val}s, sys=${sys_val}s, cputime=${cputime}s"
}

echo "-- mac_fast_api_run.sh started $(date)" > "$LOG_FILE"
log "-- fast_api run started"

# Source profile
if [ -f ~/.zprofile ]; then
    source ~/.zprofile
    check_status "Loading profile"
else
    echo " ERROR - ~/.zprofile not found"
    exit 1
fi

# Verify required commands are available
if [ "$PYTHON_JIT_SELECTION" = on ]; then export PYTHON_JIT=1; else export PYTHON_JIT=0; fi
log "-- Verifying required commands"
check_command "pyenv" || exit 1
check_command "python" || exit 1
check_command "bash" || exit 1

# Set BIN_DIR to /Users/Shared/hobl_bin
BIN_DIR="/Users/Shared/hobl_bin/fastapi"

# Set Python version
log "-- Setting Python version"
pyenv global "$TARGET_PYTHON_VERSION"
check_status "Setting Python global version"
export PYENV_VERSION="$TARGET_PYTHON_VERSION"

# Verify Python version
PYTHON_VERSION=$(python --version 2>&1 | awk '{print $2}')
if [ "$PYTHON_VERSION" != "$TARGET_PYTHON_VERSION" ]; then
    log " ERROR - Python version is $PYTHON_VERSION, expected $TARGET_PYTHON_VERSION"
    pyenv versions
    exit 1
fi
log "✓ Python version confirmed: $PYTHON_VERSION"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
check_status "Locating scenario resources"
VENV_PYTHON="$SCRIPT_DIR/$VENV_NAME/bin/python"
UV="$SCRIPT_DIR/$VENV_NAME/bin/uv"
if [ ! -x "$VENV_PYTHON" ] || { [ "$CPU_ONLY" = off ] && [ ! -x "$UV" ]; }; then
    log " ERROR - FastAPI scenario python or uv is missing in $SCRIPT_DIR/$VENV_NAME/bin. Re-prep required."
    exit 1
fi
if [ "$CPU_ONLY" = off ]; then log "-- Using uv: $UV"; fi
export VIRTUAL_ENV="$SCRIPT_DIR/$VENV_NAME"
export PATH="$VIRTUAL_ENV/bin:$PATH"

if [ "$CPU_ONLY" = off ]; then
log "-- Changing directory to: $BIN_DIR"

# Change to fastapi directory
if [ ! -d "$BIN_DIR" ]; then
    log " ERROR - Fast API directory not found: $BIN_DIR"
    log "Please run mac_fast_api_prep.sh first"
    exit 1
fi
log "✓ FastAPI directory exists"

cd $BIN_DIR || {
    log " ERROR - Failed to change to $BIN_DIR"
    exit 1
}
log "✓ Current directory: $(pwd)"
fi

# Verify test modules are available
VENV_PYTHON_VERSION=$("$VENV_PYTHON" -c "import sys; print(sys.version.split()[0])")
if [ $? -ne 0 ] || [ "$VENV_PYTHON_VERSION" != "$TARGET_PYTHON_VERSION" ]; then
    log " ERROR - Venv Python version is $VENV_PYTHON_VERSION, expected $TARGET_PYTHON_VERSION. Re-prep required."
    exit 1
fi
log "-- Venv Python version: $VENV_PYTHON_VERSION"
"$VENV_PYTHON" -B -c "
import sys
jit = getattr(sys, '_jit', None)
enabled = bool(jit is not None and jit.is_enabled())
requested = '$PYTHON_JIT_SELECTION' == 'on'
if requested and not (jit is not None and jit.is_available() and enabled):
    sys.exit(' ERROR - Requested Python JIT is unavailable or disabled.')
if not requested and enabled:
    sys.exit(' ERROR - Python JIT unexpectedly enabled in an off run.')
print('python_jit=$PYTHON_JIT_SELECTION python_jit_enabled=' + str(enabled).lower())
"
check_status "Verifying Python JIT selection"
if [ "$CPU_ONLY" = off ]; then
"$VENV_PYTHON" -c "import coverage, pytest, fastapi.cli; from fastapi.testclient import TestClient; from coverage.tracer import CTracer"
if [ $? -ne 0 ]; then
    log " ERROR - Required Python test modules are not installed"
    log "Please run mac_fast_api_prep.sh first"
    exit 1
fi
log "✓ Test modules are available"
fi

# uv does not read PIP_INDEX_URL; pass the approved index explicitly for build isolation.
export PIP_INDEX_URL="https://packagefeedproxy.microsoft.io/pypi/simple"
unset UV_INDEX UV_EXTRA_INDEX_URL UV_INDEX_URL UV_FIND_LINKS
log "-- Using package index: $PIP_INDEX_URL"

TRACE_RUNNING=0
LAB_ROOT=""
trace_mark() {
    if [ -n "$TRACE_DIR" ]; then
        "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --mark "$1" --dir "$TRACE_DIR"
    fi
}
cleanup_trace() {
    result=$?
    trap - EXIT
    if [ "$TRACE_RUNNING" -eq 1 ]; then
        "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --stop --dir "$TRACE_DIR"
        capture_result=$?
        if [ "$capture_result" -ne 0 ]; then
            log " ERROR - Diagnostic cleanup failed; preserving partial output in $TRACE_DIR"
            if [ "$result" -eq 0 ]; then result=$capture_result; fi
        fi
    fi
    if [ -n "$LAB_ROOT" ] && [ -e "$LAB_ROOT" ]; then
        rm -rf -- "$LAB_ROOT"
        cleanup_result=$?
        if [ "$cleanup_result" -ne 0 ]; then
            log " ERROR - Could not remove coverage overlay $LAB_ROOT"
            if [ "$result" -eq 0 ]; then result=$cleanup_result; fi
        fi
    fi
    exit "$result"
}
trap cleanup_trace EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
if [ "$CPU_ONLY" = on ]; then
    CPU_LOG="$LOG_DIR/mac_fast_api_cpu_probe.log"
    CPU_JSON="$LOG_DIR/mac_fast_api_cpu_probe.json"
    if [ -n "$TRACE_DIR" ]; then
        TRACE_RUNNING=1
        "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --start --dir "$TRACE_DIR" \
            --token "$TRACE_TOKEN" --runner-pid "$$" --checkout "$BIN_DIR" --uv "$UV"
        capture_result=$?
        if [ "$capture_result" -ne 0 ]; then exit "$capture_result"; fi
    fi
    trace_mark phase.run_test.start || exit $?
    "$VENV_PYTHON" -I -B "$SCRIPT_DIR/hobl_cpu_probe.py" --workers "$WORKERS" --metrics "$METRICS_FILE" --json "$CPU_JSON" --python-jit "$PYTHON_JIT_SELECTION" > "$CPU_LOG" 2>&1
    cpu_status=$?
    trace_mark phase.run_test.end
    mark_status=$?
    if [ -n "$TRACE_DIR" ]; then
        "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --stop --dir "$TRACE_DIR"
        capture_result=$?
        if [ "$capture_result" -eq 0 ]; then TRACE_RUNNING=0; fi
    else
        capture_result=0
    fi
    cat "$CPU_LOG"
    cat "$CPU_LOG" >> "$LOG_FILE"
    if [ "$cpu_status" -ne 0 ]; then exit "$cpu_status"; fi
    if [ "$mark_status" -ne 0 ]; then exit "$mark_status"; fi
    if [ "$capture_result" -ne 0 ]; then exit "$capture_result"; fi
    cpu_one=$(awk -F, '$1 == "cpu_1core_time_s" {print $2}' "$METRICS_FILE")
    cpu_all=$(awk -F, '$1 == "cpu_allcore_time_s" {print $2}' "$METRICS_FILE")
    cpu_total=$(awk -F, '$1 == "scenario_runtime" {print $2}' "$METRICS_FILE")
    if [ -z "$cpu_one" ] || [ -z "$cpu_all" ] || [ -z "$cpu_total" ]; then
        log " ERROR - CPU probe metrics are incomplete"
        exit 1
    fi
    CPU_TIMELINE="$ROOT_LOG_DIR/mac_fast_api_cpu_time.trace"
    if [ ! -f "$CPU_TIMELINE" ]; then
        printf '%s\n' 'Loop,cpu_1core_time_s,cpu_allcore_time_s,scenario_runtime' > "$CPU_TIMELINE" || exit 1
    fi
    printf '%s,%s,%s,%s\n' "$LOOP_NUM" "$cpu_one" "$cpu_all" "$cpu_total" >> "$CPU_TIMELINE" || exit 1
    if [ -n "$TRACE_DIR" ]; then
        for output in mac_fast_api_run.log mac_fast_api_results.csv mac_fast_api_cpu_probe.json mac_fast_api_cpu_probe.log; do
            cp "$TRACE_DIR/$output" "$ROOT_LOG_DIR/$output" || exit 1
        done
    fi
    exit 0
fi
LAB_ROOT=$(mktemp -d "$SCRIPT_DIR/cov-lab-XXXXXXXX") || exit 1
OVERLAY="$LAB_ROOT/$COV_VARIANT"
COVERAGE_HELPER="$SCRIPT_DIR/hobl_cov_lab.py"
"$VENV_PYTHON" -I -B "$COVERAGE_HELPER" prepare "$OVERLAY" \
    --cov-numbits "$COV_NUMBITS" --cov-sqlite-keepopen "$COV_SQLITE_KEEPOPEN" \
    --xdist-parallel-start "$XDIST_PARALLEL_START" --xdist-early-exit "$XDIST_EARLY_EXIT" \
    --cov-buffered-lines "$COV_BUFFERED_LINES" --xdist-no-dup-cov "$XDIST_NO_DUP_COV" \
    --cov-sysmon "$COV_SYSMON" --xdist-fast-worker-exit "$XDIST_FAST_WORKER_EXIT" --python-jit "$PYTHON_JIT_SELECTION" \
    --cov-bulk-combine "$COV_BULK_COMBINE" --pytest-no-double-gc "$PYTEST_NO_DOUBLE_GC" --pytest-fast-ctrl-exit "$PYTEST_FAST_CTRL_EXIT" --python-mimalloc "$PYTHON_MIMALLOC" \
    --anyio-thread-cache "$ANYIO_THREAD_CACHE" --collect-stat-cache "$COLLECT_STAT_CACHE" --xdist-fast-loadgroup "$XDIST_FAST_LOADGROUP" --xdist-file-dispatch "$XDIST_FILE_DISPATCH" \
    --socketserver-wakeup "$SOCKETSERVER_WAKEUP" --xdist-slow-interleave "$XDIST_SLOW_INTERLEAVE"
if [ $? -ne 0 ]; then
    log " ERROR - Could not prepare coverage variant $COV_VARIANT; refusing to run."
    exit 1
fi
EFFECTIVE_MIMALLOC=$("$VENV_PYTHON" -I -B -c 'import json,sys; print(json.load(open(sys.argv[1]))["python_mimalloc_effective"])' "$OVERLAY/settings.json")
check_status "Reading effective mimalloc selection"
case "$EFFECTIVE_MIMALLOC" in on) PYTEST_ALLOCATOR=mimalloc ;; off) PYTEST_ALLOCATOR=default ;; *) log " ERROR - Invalid effective mimalloc selection"; exit 1 ;; esac
log "-- python_mimalloc=$PYTHON_MIMALLOC effective=$EFFECTIVE_MIMALLOC (pytest only)"
if [ -n "$TRACE_DIR" ]; then
    TRACE_RUNNING=1
    "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --start --dir "$TRACE_DIR" \
        --token "$TRACE_TOKEN" --runner-pid "$$" --checkout "$BIN_DIR" --uv "$UV"
    capture_result=$?
    if [ "$capture_result" -ne 0 ]; then exit "$capture_result"; fi
fi

log "-- fast_api build started"

# Redirect output to a per-phase log so it is preserved in the results share.
# Without redirection, stdout goes only to the RPC buffer and is lost on timeout.
BUILD_LOG="$LOG_DIR/mac_fast_api_build.log"
log "-- Build output: $BUILD_LOG"
trace_mark phase.run_build.start || exit $?
/usr/bin/time -p -o "$LOG_DIR/mac_fast_api_build_time.log" "$UV" build --python "$VENV_PYTHON" --no-python-downloads --no-config --default-index "$PIP_INDEX_URL" --system-certs > "$BUILD_LOG" 2>&1
build_status=$?
trace_mark phase.run_build.end
mark_status=$?
if [ "$build_status" -ne 0 ]; then
    log " ERROR - Building Fast API failed"
    if [ -n "$TRACE_DIR" ]; then exit "$build_status"; fi
    exit 1
fi
if [ "$mark_status" -ne 0 ]; then exit "$mark_status"; fi
log "✓ Building Fast API successful"

# Parse build phase timing
parse_time_output "$LOG_DIR/mac_fast_api_build_time.log" "build"

log "-- fast_api build ended"

log "-- fast_api tests started"

TEST_LOG="$LOG_DIR/mac_fast_api_test.log"
log "-- Test output: $TEST_LOG"
export PYTHONPATH="$OVERLAY:./docs_src"
export PYTEST_PLUGINS="${PYTEST_PLUGINS:+$PYTEST_PLUGINS,}hobl_cov_lab"
# pytest-cov needs --dist no to record per-test contexts when there are no workers.
case "$WORKERS" in
    *[!0]*) DISTRIBUTION="loadgroup" ;;
    *) DISTRIBUTION="no" ;;
esac
trace_mark phase.run_test.start || exit $?
( export PYTHONMALLOC="$PYTEST_ALLOCATOR" HOBL_XDIST_SLOW_INTERLEAVE="$XDIST_SLOW_INTERLEAVE"
  /usr/bin/time -p -o "$LOG_DIR/mac_fast_api_test_time.log" "$VENV_PYTHON" -m pytest -n "$WORKERS" --dist "$DISTRIBUTION" --cov --cov-context=test --cov-report=term tests scripts/tests > "$TEST_LOG" 2>&1
)
test_status=$?
trace_mark phase.run_test.end
mark_status=$?
if [ -n "$TRACE_DIR" ]; then
    "$VENV_PYTHON" "$SCRIPT_DIR/mac_fast_api_trace.py" --stop --dir "$TRACE_DIR"
    capture_result=$?
    if [ "$capture_result" -eq 0 ]; then TRACE_RUNNING=0; fi
else
    capture_result=0
fi
if [ "$test_status" -ne 0 ]; then
    log " ERROR - Running Fast API tests failed (exit $test_status)"
else
    if [ "$mark_status" -ne 0 ]; then exit "$mark_status"; fi
    if [ "$capture_result" -ne 0 ]; then exit "$capture_result"; fi
    log "✓ Running Fast API tests successful"
fi

# Parse test phase timing
parse_time_output "$LOG_DIR/mac_fast_api_test_time.log" "test"

log "-- fast_api tests completed"

# ============================================================================
# Calculate scenario_runtime and save metrics
# ============================================================================
# Use real (wall clock) time for scenario_runtime as it represents actual elapsed time
scenario_runtime=$(echo "$build_real + $test_real" | bc)

log ""
log "========================================"
log "Fast API Metrics Summary"
log "========================================"
log "Build Phase: real=${build_real}s, user=${build_user}s, sys=${build_sys}s, cputime=${build_cputime}s"
log "Test Phase:  real=${test_real}s, user=${test_user}s, sys=${test_sys}s, cputime=${test_cputime}s"
log "scenario_runtime (total real time): ${scenario_runtime}s"
log "========================================"

# Write metrics CSV file (key,value format)
cat > "$METRICS_FILE" << EOF
scenario_runtime,$scenario_runtime
build_time,$build_real
test_time,$test_real
build_real,$build_real
build_user,$build_user
build_sys,$build_sys
build_cputime,$build_cputime
test_real,$test_real
test_user,$test_user
test_sys,$test_sys
test_cputime,$test_cputime
EOF

"$VENV_PYTHON" -I -B "$COVERAGE_HELPER" finalize "$OVERLAY" --metrics "$METRICS_FILE" \
    --cov-numbits "$COV_NUMBITS" --cov-sqlite-keepopen "$COV_SQLITE_KEEPOPEN" \
    --xdist-parallel-start "$XDIST_PARALLEL_START" --xdist-early-exit "$XDIST_EARLY_EXIT" \
    --cov-buffered-lines "$COV_BUFFERED_LINES" --xdist-no-dup-cov "$XDIST_NO_DUP_COV" \
    --cov-sysmon "$COV_SYSMON" --xdist-fast-worker-exit "$XDIST_FAST_WORKER_EXIT" \
    --cov-bulk-combine "$COV_BULK_COMBINE" --pytest-no-double-gc "$PYTEST_NO_DOUBLE_GC" --pytest-fast-ctrl-exit "$PYTEST_FAST_CTRL_EXIT" \
    --python-mimalloc "$PYTHON_MIMALLOC" \
    --anyio-thread-cache "$ANYIO_THREAD_CACHE" --collect-stat-cache "$COLLECT_STAT_CACHE" --xdist-fast-loadgroup "$XDIST_FAST_LOADGROUP" --xdist-file-dispatch "$XDIST_FILE_DISPATCH" \
    --socketserver-wakeup "$SOCKETSERVER_WAKEUP" --xdist-slow-interleave "$XDIST_SLOW_INTERLEAVE" \
    --python-jit "$PYTHON_JIT_SELECTION" \
    --trials "$ROOT_LOG_DIR/mac_fast_api_cov_trials.jsonl" --receipt "$LOG_DIR/mac_fast_api_cov_receipt.json" \
    --workers "$WORKERS" --loop "$LOOP_NUM" --exit-code "$test_status"
receipt_status=$?
if [ "$receipt_status" -ne 0 ]; then
    log " ERROR - Coverage variant attestation/timing verification failed; see $TEST_LOG"
    if [ "$test_status" -ne 0 ]; then exit "$test_status"; fi
    exit "$receipt_status"
fi
log "✓ Metrics saved to: $METRICS_FILE"

TIMELINE="$ROOT_LOG_DIR/mac_result_time.trace"
if [ ! -f "$TIMELINE" ]; then
    printf '%s\n' 'Loop,build_time,test_time,total_time' > "$TIMELINE" || exit 1
fi
printf '%s,%s,%s,%s\n' "$LOOP_NUM" "$build_real" "$test_real" "$scenario_runtime" >> "$TIMELINE" || exit 1

if [ -n "$TRACE_DIR" ]; then
    for output in mac_fast_api_run.log mac_fast_api_build.log mac_fast_api_test.log mac_fast_api_results.csv; do
        cp "$TRACE_DIR/$output" "$ROOT_LOG_DIR/$output" || exit 1
    done
fi

exit "$test_status"