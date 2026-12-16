# FastAPI Build & Test Workload (macOS)

macOS counterpart to `scenarios/windows/fast_api`. Builds FastAPI (`0.162.5`) via
`uv build` and runs the full pytest suite under `coverage --cov-context=test`,
reporting `build_time`, `test_time`, `scenario_runtime` (wall-clock sum), plus
`/usr/bin/time -p` `*_real`, `*_user`, `*_sys`, and `*_cputime` metrics.

## Setup & Prep (`prep_version = "11"`)

- Python **3.13.17** (default) or **3.12.10** via `mac_fast_api:python_version`.
- `3.12.10` uses `.venv` / marker `mac_fast_api11`; `3.13.17` uses `.venv-3.13.17` / marker `mac_fast_api11_py3_13_17`. Existing markers and venvs are preserved when switching versions.
- Per-loop overlays from `scenarios/shared/fast_api_cov/` are staged and source-attested outside timed Build/Test; toggling switches requires no re-prep.

## Master Optimization Preset (`opt_profile`)

| Preset | macOS behavior |
| --- | --- |
| `custom` (default) | Honors individual switch values below |
| `all` | Enables `cov_variant=combined` and all 15 cross-platform preset switches |
| `windows_only` | `cov_variant=stock` and all 15 preset switches `off` (symmetric baseline for Windows-only A/B) |
| `stock` | `cov_variant=stock` and all 15 preset switches `off` |

`socketserver_wakeup` and `cpu_only` are independent default-`off` switches unaffected by `opt_profile`.

## Active Switches

### Cross-platform preset switches (all default `on` / `combined`)

- `cov_variant` (`combined`\|`reuse`\|`stock`): report-state reuse (`reuse`) and direct SQLite bitmap reads (`combined`).
- `cov_numbits`, `cov_sqlite_keepopen`, `cov_buffered_lines`, `cov_bulk_combine`, `cov_sysmon`: integer bitmap union, persistent SQLite connections, buffered line contexts, single-transaction bulk combine, and context-aware `sys.monitoring`.
- `xdist_parallel_start`, `xdist_early_exit`, `xdist_no_dup_cov`, `xdist_fast_worker_exit`, `xdist_fast_loadgroup`, `xdist_file_dispatch`: parallel worker launch, overlapped shutdown, no duplicate worker coverage, fast acknowledged worker exit, O(1) loadgroup tracking, and dynamic file-unit dispatch with slow-unit pre-split and adaptive splitting.
- `pytest_no_double_gc`, `pytest_fast_ctrl_exit`, `anyio_thread_cache`, `collect_stat_cache`: skip redundant unconfigure GC, fast controller exit, AnyIO thread reuse, and collection-scoped stat/matcher caches.

### Independent switches (default `off`)

- `socketserver_wakeup=off|on`: stages a patched stdlib `socketserver.py` into the overlay so `BaseServer.shutdown()` wakes `serve_forever()` immediately via a non-blocking `os.pipe()` instead of waiting for `poll_interval`.
- `xdist_fast_discover=off|on`: eliminates per-file `Path.resolve()` in `hobl_xdist_file_dispatch` and overlaps discovery on a background thread with xdist worker startup.
- `cov_fast_parser=off|on`: uses Python 3.12+ `_tokenize.TokenizerIter` single-pass tokenization, direct AST-to-bytecode compilation, and cached regexes in `coverage/parser.py`.
- `cpu_only=off|on`: runs the zero-I/O portable stdlib CPU probe (`hobl_cpu_probe.py`) instead of FastAPI Build/Test (writes `mac_fast_api_results.csv`, `mac_fast_api_cpu_probe.json`, and `mac_fast_api_cpu_time.trace`).

## Diagnostics & Quick Lab Usage

- `trace_loop=0|N` (default `0`): captures macOS selected-loop diagnostics (`mac_fast_api_trace.py`) only during 1-based loop `N`'s Build/Test.
- Runner CLI accepts `WORKERS LOOP_NUM COV_VARIANT [TRACE_DIR TRACE_TOKEN]` (and legacy trace-first ordering) plus named flags (`--python-version 3.12.10|3.13.17`, `--cpu-only`, `--socketserver-wakeup`, and the 15 preset flags).

```text
# Default optimized macOS run
mac_fast_api:workers=auto mac_fast_api:loops=5

# Symmetric stock baseline vs Windows-only A/B
mac_fast_api:opt_profile=stock mac_fast_api:workers=auto mac_fast_api:loops=5

# Test socketserver immediate shutdown wakeup
mac_fast_api:socketserver_wakeup=on mac_fast_api:workers=auto mac_fast_api:loops=5

# Portable CPU-only probe
mac_fast_api:cpu_only=on mac_fast_api:workers=auto mac_fast_api:loops=5
```

Every trial writes source-attested receipts to `mac_fast_api_cov_trials.jsonl` and `mac_fast_api_cov_receipt.json`.
