# FastAPI Build & Test Workload (Windows)

Python developer inner-loop benchmark. Builds [FastAPI](https://github.com/fastapi/fastapi)
(`0.162.5`, commit `5add7a458d629b07311d48261f696b5ac2bb9a5f`) via `uv build`, then runs
the full pytest suite under `coverage --cov-context=test`, reporting `build_time`,
`test_time`, and `scenario_runtime` (`build_time + test_time`).

## Setup & Prep (`prep_version = "13"`)

- Python **3.13.17** (default) or **3.12.10** via `fast_api:python_version` (isolated per-version venv; `-arm` pyenv tags on Windows ARM64).
- Visual Studio C++ ARM64/x64 Build Tools (discovered via `vswhere`), Git, and `uv`.
- Optional `fast_api:workload_drive=devdrive` or `<Drive>:` stages a private Python runtime, venv, and FastAPI checkout under `<Drive>:\hobl_workloads\fast_api`.
- Per-loop overlays under `scenarios/shared/fast_api_cov/` are staged and source-attested outside timed Build/Test; no venv mutations or re-prep are needed when toggling switches.

## Master Optimization Preset (`opt_profile`)

| Preset | Windows behavior |
| --- | --- |
| `custom` (default) | Honors every individual switch below |
| `all` | Enables all 16 cross-platform + 11 Windows-only preset switches |
| `windows_only` | Enables only the 11 Windows-only switches; cross-platform switches `stock`/`off` |
| `stock` | All preset switches `stock`/`off` |

Independent opt-in/environment switches (`socketserver_wakeup`, `argon2_neon`, `python_dll_build`, `exec_priority`, `cpu_only`, `ppm_tune`, `defender_exclude`, `wsl`) are **not** modified by `opt_profile`.

## Active Optimization Switches

### Cross-platform preset switches (all default `on` / `combined`)

| Switch | Summary |
| --- | --- |
| `cov_variant` (`combined`\|`reuse`\|`stock`) | Reuses coverage report state (`reuse`) and reads SQLite line bitmaps directly (`combined`) |
| `cov_numbits`, `cov_sqlite_keepopen`, `cov_buffered_lines`, `cov_bulk_combine`, `cov_sysmon` | Integer bitmap union, persistent SQLite connections, buffered line contexts, single-transaction bulk combine, and context-aware `sys.monitoring` |
| `xdist_parallel_start`, `xdist_early_exit`, `xdist_no_dup_cov`, `xdist_fast_worker_exit`, `xdist_fast_loadgroup`, `xdist_file_dispatch` | Parallel worker launch, overlapped worker teardown, no duplicate worker coverage, acknowledged fast worker exit, O(1) loadgroup tracking, and dynamic file-unit dispatch with pre-split/adaptive splitting |
| `pytest_no_double_gc`, `pytest_fast_ctrl_exit`, `anyio_thread_cache`, `collect_stat_cache` | Avoid redundant unconfigure GC, fast controller exit, AnyIO worker thread reuse, and collection-scoped stat/matcher caches |

### Windows-only preset switches (all default `on` / `exact` / `iocp`)

- `cov_winabs`, `realpath_variant` (`exact`\|`stock`\|`off`), `win_nt_finalpath`: faster Windows path normalization and NT-volume final path resolution.
- `proactor_wakeup` (`iocp`\|`off`): native IOCP event-loop wakeup instead of loopback socketpair.
- `protobuf_upb`: builds and caches native ARM64 protobuf `upb` extension from the approved proxy (disabled on x64).
- `pytest_parallel_rmrf`, `win_fast_platform`, `win_lazy_mimetypes`, `win_timeout_watchdog`, `win_venv_symlink`, `win_direct_git`: parallel temp cleanup, WMI-free `platform`, lazy HKCR MIME loading, shared timeout watchdog, single-process venv symlink launcher, and direct native `git.exe` on `PATH`.

### Independent opt-in switches (default `off`)

- `socketserver_wakeup=off|on`: stages a patched stdlib `socketserver.py` into the overlay so `BaseServer.shutdown()` wakes `serve_forever()` immediately via `socketpair`/`pipe` instead of waiting for `poll_interval`.
- `xdist_fast_discover=off|on`: eliminates per-file `Path.resolve()` in `hobl_xdist_file_dispatch` and overlaps discovery on a background thread with xdist worker startup.
- `cov_fast_parser=off|on`: uses Python 3.12+ `_tokenize.TokenizerIter` single-pass tokenization, direct AST-to-bytecode compilation, and cached regexes in `coverage/parser.py`.
- `cov_parallel_parse=off|on` (Windows): distributes `coverage.py` `PythonFileReporter` parsing across already-warm xdist workers right after tests finish (zero extra spawns, verified against `(st_mtime_ns, st_size)`).
- `win_direct_stdio=off|on` (Windows): launches `uv build` and `pytest` via Win32 `CreateFileW` + `CreateProcessW` direct inherited log handles instead of PowerShell `*>` redirection.
- `win_pcore_serial=off|on` (Windows): dynamically discovers highest-`EfficiencyClass` P-cores via `GetSystemCpuSetInformation` and pins `uv build` + `pytest` controller via `SetProcessDefaultCpuSets` while resetting xdist workers at boot to all cores.
- `sentry_fast_git=off|on` (Windows): patches `sentry_sdk.utils.get_git_revision()` to resolve `.git/HEAD` (loose, `packed-refs`, detached, worktrees) in pure Python, returning `None` immediately when no `.git` exists and falling back to stock `git rev-parse HEAD` only on unreadable/unexpected `.git` or `GIT_DIR`/`GIT_WORK_TREE`.
- `inline_snapshot_lazy=off|on` (Windows): patches `inline-snapshot==0.35.4` to defer eager `rich`, `executing`, `asttokens`, and default-plugin imports until snapshot evaluation/reporting is needed.
- `logfire_lazy=off|on` (Windows): patches `logfire==5.3.0` to defer eager `rich`, `opentelemetry`, `requests`, and exporter imports across package root, pytest plugins, and `config.py`, plus pure-Python `.git/HEAD` resolution in `get_git_revision_hash()`.
- `anyio_lazy=off|on` (Windows): patches `anyio==4.14.2` to lazily resolve package-root exports via PEP 562 `__getattr__` and defer backend imports in `anyio/pytest_plugin.py` (composes with `anyio_thread_cache`).
- `cov_lazy_reporters=off|on` (Windows): patches `coverage==7.17.2` `coverage/control.py` to defer importing `annotate`/`html`/`json`/`lcov`/`xml`/`report` reporters until the corresponding report method runs.
- `uv_link_mode=default|hardlink|clone|copy` (Windows): optionally sets `UV_LINK_MODE` in process environment around `uv build` (restored immediately afterward) and records the mode in `fast_api_cov_trials.jsonl`.
- `argon2_neon=off|on|pool` (Windows ARM64): builds and caches a NEON-accelerated `_argon2_cffi_bindings._ffi.pyd` from the approved proxy's pinned `25.1.0` sdist (`pool` adds a Win32 persistent thread pool + 1-slot zeroed memory cache in `core.c`), verified by SHA-256 + Argon2id KAT.
- `python_dll_build=off|clang_pgo|clang_hybrid_pgo|clang_hybrid_pgo_ng` (Windows ARM64, Python `3.13.17`, requires `workload_drive`): provisions private non-admin LLVM `23.1.7`, builds and caches a Clang-CL 23 Computed-Gotos + Full-LTO + 2-stage LLVM PGO `python313.dll` (`clang_hybrid_pgo` adds `cpython-313-win-hybrid-mimalloc-raw.patch`; `clang_hybrid_pgo_ng` adds `zlib-ng 2.3.3` ARM64 NEON/CRC32 static lib, probed `-mcpu=native` + `/clang:-O3` + `-fomit-frame-pointer`, and richer stdlib PGO training) under `<WorkloadRoot>\py313-dll-cache\3.13.17-<variant>-clang23-<patchhash8>\`, and swaps it transactionally with stock backup/restore.
- `exec_priority=off|background|high|foreground|foreground_high`: runs Build/Test with `HIGH_PRIORITY_CLASS` + HighQoS (`SetProcessInformation` `ProcessPowerThrottling`), an explicit minimized background console (`background`), and/or a foreground console window that restores on exit (`foreground` / `foreground_high`); attested in `fast_api_cov_trials.jsonl`.

## Diagnostics & Lab Controls

- `defender_exclude=on|off` (default `on`, disabled in WSL): transactionally excludes **only** the `.pyc` file extension (`ExclusionExtension = '.pyc'`, zero path or process exclusions), restoring helper-owned entries on exit/crash (with backward-compatible Restore of legacy v1 journals).
- `ppm_tune=on|off` (default `on`; defers to `global:tools=+ppm_tune` when active): AC-only PPM tuning (`ppm_cp_min_cores=100`, `ppm_epp=0`, `ppm_sched_policy=2`, `ppm_verify=1`, plus optional `ppm_cp_min_cores1`, `ppm_epp1`, `ppm_boost_policy`, `ppm_hetero_containment`, `ppm_min_state`, `ppm_min_state1`, `ppm_min_state2`), restored before result collection.
- `trace_loop=0|N` (default `0`): captures combined ETL profiles (`CPU DiskIO FileIO Network hobl_phases.wprp`) only during 1-based loop `N`'s Build/Test.
- `cpu_only=off|on`: runs the zero-I/O portable stdlib CPU probe (`hobl_cpu_probe.py`) instead of FastAPI Build/Test.
- `wsl=off|on` (`wsl_distro=""`): runs FastAPI inside WSL2 native ext4 with static PGO+LTO CPython and cross-platform switches only.

## Quick Lab Usage

```text
# Default optimized Windows ARM64 run on Dev Drive
fast_api:workload_drive=devdrive fast_api:workers=14 fast_api:loops=5

# Enable Clang-CL 23 Hybrid_MiRaw PGO DLL + Argon2 NEON + socketserver wakeup
fast_api:workload_drive=devdrive fast_api:workers=14 fast_api:loops=5 fast_api:python_dll_build=clang_hybrid_pgo fast_api:argon2_neon=on fast_api:socketserver_wakeup=on

# Selected-loop ETL trace (loop 2 only)
global:tools="+etl_trace" etl_trace:providers="CPU DiskIO FileIO Network hobl_phases.wprp" global:trace_filemode=1 fast_api:trace_loop=2

# Stock untuned baseline
fast_api:opt_profile=stock fast_api:ppm_tune=off fast_api:defender_exclude=off
```

Every trial writes source-attested receipts to `fast_api_cov_trials.jsonl` and `fast_api_cov_receipt.json`.
