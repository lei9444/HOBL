# FastAPI Build & Test Workload

Python developer inner-loop benchmark. It builds the [FastAPI](https://github.com/fastapi/fastapi)
library from source using a PEP 517 build (PDM backend), then runs the project's full test
suite under `coverage`. It measures **build time** and **test time** separately and reports
their sum as the scenario runtime — a proxy for Python package build + test performance.

## What HOBL sets up (from `fast_api_resources/fast_api_prep.ps1`)

- Python 3.13.17 by default, or 3.12.10 / 3.14.10 / 3.15.2 via `python_version` (per-version venv;
  pyenv uses the matching `-arm` tag on Windows ARM64)
- Visual Studio 2022 C++ build tools (for native extension builds)
- Git (winget)
- Clones `https://github.com/fastapi/fastapi.git` to `<drive>\fastapi` by default

## Master optimization preset

Both `fast_api:opt_profile` and `mac_fast_api:opt_profile` offer:

| Preset | Windows | macOS |
| --- | --- | --- |
| `custom` (default) | Preserve individual switch values | Preserve individual switch values |
| `all` | All 27 preset-controlled optimization selections enabled | All 16 preset-controlled cross-platform selections enabled |
| `windows_only` | Eleven Windows-only selections enabled; all cross-platform selections stock/off | All selections stock/off |
| `stock` | All selections stock/off | All selections stock/off |

For the Windows-only comparison select `opt_profile=windows_only` on **both**
machines, retaining identical Python version, workers, loops and workload.
The eleven Windows-only selections are `cov_winabs=on`, `realpath_variant=exact`,
`proactor_wakeup=iocp`, `win_nt_finalpath=on`, `protobuf_upb=on`,
`pytest_parallel_rmrf=on`, `win_fast_platform=on`, `win_lazy_mimetypes=on`,
`win_timeout_watchdog=on`, `win_venv_symlink=on`, `win_direct_git=on` (the existing x64
runner still disables the ARM64 protobuf overlay). The sixteen shared preset selections
are `cov_variant` plus the fifteen cross-platform on/off switches; their disabled
values are `stock` and `off`, respectively.

Non-`custom` presets override valid individual selections without changing their
saved values; switch back to `custom` to resume individual A/B controls.
`hobl.log` records the resolved profile and every effective switch. No re-prep,
runner/workload changes or prep-version bump is required.
Native Windows PPM and Defender exclusions are independent and default on:
`opt_profile=stock` does not disable them. Use `ppm_tune=off` and
`defender_exclude=off` explicitly for an untuned, unexcluded baseline.
`python_mimalloc` is a separate default-off opt-in: no preset changes it, including
`all` and `stock`. P1 (`win_fast_platform` and `win_lazy_mimetypes`) remains
default-on for native Windows and enabled by `windows_only`/`all`.

## Coverage combine and pytest cleanup

These independent switches default to **on** on Windows, WSL2 and macOS:

| Switch | Change |
| --- | --- |
| `cov_bulk_combine` | Reads each SQLite shard once, merges lines/arcs and contexts in memory, then writes one transaction. Line-bit rows are inserted in `(file_id, context_id)` index order to improve subsequent report-read locality. Collocated worker shards are ingested as workers finish; errored shards are retained and source files are deleted only after the merged transaction commits. |
| `pytest_no_double_gc` | Keeps pytest's final full collection at unconfigure, then uses generation 0 at cleanup instead of a second full collection. Early-abort cleanup retains full GC and unraisable-error handling. |
| `pytest_fast_ctrl_exit` | Runs controller exit handlers and flushes streams after pytest finishes, then uses native process exit. Debugger/profiler/worker runs retain normal exit. |

Native Windows additionally defaults `pytest_parallel_rmrf=on`: pytest removes
four or more direct non-link temp subdirectories with at most six threads,
retaining its read-only-file handling and serial fallback. It is off in WSL
and absent on macOS. CPU-only mode skips these pytest/coverage overlays.

Use the corresponding `fast_api:` / `mac_fast_api:` flags for A/B comparisons.
`opt_profile=all` enables them; `stock` disables them; `windows_only` enables
only parallel removal on native Windows. `custom` honors individual values.
`hobl.log` and coverage receipts record selections, staged module paths and
exact source hashes. Pytest 9.1.1, pytest-cov 7.1.0 and coverage 7.17.2 stay
pinned, with private, precompiled per-loop packages rather than venv edits.
The bulk combiner preserves existing/append data, aliases and context bitmaps,
with the original path retained for non-disk/unsupported data objects.
Fast controller exit skips interpreter module finalization, not test teardown,
coverage reporting or exit handlers; cleanup errors retain a failing status.
No workload, coverage, timed phase or prep-version changes are required.
Measure full FastAPI runs on each DUT; fixture parity does not establish a
Windows, WSL or macOS wall-clock speedup.

## Thread, collection and launcher controls

`anyio_thread_cache=on` and `collect_stat_cache=on` default on for Windows,
WSL2 and macOS. They are enabled by `all`, disabled by `stock`/`windows_only`,
and independently selectable under `custom`.

AnyIO 4.14.2 portal and asyncio worker jobs lease process-wide LIFO daemon
threads with a 10-second idle timeout. Each lease uses a fresh `Context`,
restores the thread name, drops job references, clears the thread's event-loop
policy state and signals completion before reuse. AnyIO's cancellation, worker
queues and worker-context management remain intact; forked children reset the
cache. OS thread identities are intentionally reused, so do not interpret
per-portal thread IDs as unique. Arbitrary user `threading.local` storage is
not a context variable; applications relying on fresh-thread TLS should use
`anyio_thread_cache=off`.

Collection caches are bounded and active only during pytest collection, and
cleared even when collection fails. Runtime tests creating `__init__.py` files
see fresh filesystem state. Coverage skips disabled debug formatting, reuses
static sysconfig paths and unchanged third-party matchers, but rechecks dynamic
user paths and source packages. No missing-path negative cache was added to
`cov_winabs`: a later-created file or `pyvenv.cfg` must still be visible.

Native Windows additionally defaults `win_timeout_watchdog=on` and
`win_venv_symlink=on`; `all`/`windows_only` enable them, `stock` disables them,
and WSL forces them off. macOS retains signal timeouts and its normal launcher.
The watchdog reuses one lazy daemon thread for thread-method timeouts; cancel
waits for an already-running callback, and the original timeout handler still
terminates hung tests. Signal-method behavior is unchanged.

The venv transaction locks `Scripts\.python.exe.symlink.lock`, atomically
backs up and hashes `Scripts\python.exe.launcher.bak`, then links `python.exe`
to the non-reparse base executable from `pyvenv.cfg`. It validates the selected
Python version, venv prefix and spawned PID before timing. The base DLL
directory is added only to this runner's environment (needed on Python 3.12).
The original launcher and environment are restored outside Build/Test/WPR,
including failures; `off` also recovers a surviving backup. Symlink permission
failure rolls back and fails explicitly; enable Developer Mode or use an
appropriately authorized elevated DUT. Do not delete a surviving backup.
Receipts attest requested symlink mode, active link and controller/worker
checks. No shared Python installation or prep marker is replaced.

These are source-attested per-loop overlays; CPU-only skips pytest optimizations
but retains the launcher transaction. Compare full cold/repeated FastAPI runs
with identical workers and coverage. No platform speedup is implied by unit tests.

## Fast xdist loadgroup and direct Windows Git

`xdist_fast_loadgroup=on` defaults on for Windows, WSL2 and macOS (`all` enables
it; `stock` and `windows_only` disable it). It patches `xdist/scheduler/loadscope.py`
in the per-loop overlay with O(1) `nodeid -> index` maps, O(1) per-worker pending
counts, and clean uncompleted-scope requeue in `remove_node()`. It preserves exact
stock 1-by-1 scheduling (`low_water = 2`), work-distribution order, `@xdist_group`
atomicity, `extra_nodes` shutdown, and crash recovery.

`xdist_file_dispatch=on` defaults on for Windows, WSL2 and macOS (`all` enables
it; `stock` and `windows_only` disable it). Instead of every worker importing and
collecting the entire suite upfront, the controller performs a single pure-filesystem
discovery pass (respecting `python_files`, `norecursedirs`, `--ignore`,
`--ignore-glob`, and virtualenvs), bundles files sharing direct or aliased
`@pytest.mark.xdist_group` markers into atomic units, prioritizes multi-file
bundles and slow-hinted files, and dispatches units to workers on demand. Workers
use a direct-file collector fast-path (avoiding `scandir` over sibling files),
preserve `Directory` collectors and `_pending_conftests` across batches, keep
session fixtures alive until shutdown, reset coverage context to `""` before
collection, dispatch slow-hinted/multi-file units at depth 1 (preventing
hoarding), pre-split small slow-hinted ungrouped files (`<= 12` items) before
item #0 runs, and adaptively split remaining slow ungrouped files (`>= 0.25s`
1-by-1, `0.08s..0.25s` chunks of 4) onto idle workers. Unsupported modes
(`--collect-only`, `--lf`/`--ff`/`--sw`, `--pyargs`, `::` selectors, `dist=each`)
fall back automatically to stock xdist.

`win_direct_git=on` is native-Windows-only (default on, enabled by `all` and
`windows_only`, disabled by `stock` and forced off under WSL; absent on macOS).
Scoped only to the timed `pytest` process (and restored in `finally`), when the
first `git.exe` on `PATH` is a `<GitRoot>\cmd\git.exe` wrapper, the runner inserts
the verified non-reparse native `<GitRoot>\clangarm64\bin` (ARM64, falling back to
`mingw64\bin`) or `<GitRoot>\mingw64\bin` (x64) immediately before `<GitRoot>\cmd`
on process `PATH` — preserving higher precedence for `System32` and the venv
`Scripts` directory. Receipts attest controller/worker resolved Git paths and
direct-vs-wrapper status in `fast_api_cov_trials.jsonl`.

## Windows stdlib startup and pytest allocator

Native Windows defaults `win_fast_platform=on` and `win_lazy_mimetypes=on`.
They belong to `windows_only` and `all`, are disabled by `stock`, and are
forced off under WSL; macOS has neither switch. A small source-attested
import hook patches these modules only when imported, so unused modules are
not eagerly loaded by `sitecustomize`. Existing IOCP/final-path startup
overlays compose with the same startup file.

`win_fast_platform` obtains version/service-pack/product information from
Windows APIs and `CurrentVersion`, preferring processor environment information
over WMI. The registry build number corrects cases where `platform_version`
lags the actual OS build. Incomplete/unavailable fast-path data uses stock
fallback behavior. `win_lazy_mimetypes` defers the default HKCR scan to direct
extension lookups, including registry spelling (case-insensitive registry keys
must not change stock MIME results). Reverse MIME lookups materialize the full
registry in stock order, then replay known-file and user `add_type` overrides.
Explicit file initialization and explicit registry reads retain stock behavior.
Registry queries are read-only and synchronized per instance.

`python_mimalloc` defaults **off** for Windows, WSL and macOS and is independent
of every `opt_profile`, like `python_jit`/`cpu_only`. Explicitly set
`fast_api:python_mimalloc=on` (macOS: `mac_fast_api:python_mimalloc=on`) to opt in;
`all` does not enable it and `stock`/`windows_only` do not override an explicit
selection. A Windows Lab regression prompted this default change on all platforms.
It affects **only timed pytest**, not
Build, overlay prepare/finalize or CPU-only mode. Preparation probes the actual
selected interpreter without `-I`/`-E` (which ignore `PYTHONMALLOC`).
Python 3.12 or a build without mimalloc logs a fallback to effective `off`;
supported 3.13+ uses `PYTHONMALLOC=mimalloc`. An off/fallback pytest run explicitly
uses `PYTHONMALLOC=default`, preventing an ambient allocator override. Windows
restores the previous environment in `finally`; Mac/WSL use a subshell.

Controller/worker receipts attest both stdlib selections and requested/effective
mimalloc plus the observed allocator environment. Finalization verifies them;
CSV adds `python_mimalloc`, `python_mimalloc_effective`, `pythonmalloc_observed`.
Compare the same effective allocator across platforms, and measure full FastAPI
wall time separately for cold/repeated runs. These controls do not change the
test workload, coverage, pinned Python defaults or prep versions.

## Optional Python JIT

`fast_api:python_jit=off|on` (macOS: `mac_fast_api:python_jit`) defaults to
**off**, independently of `opt_profile`, and also applies to `cpu_only=on`.
`on` requires Python 3.14.10 or 3.15.2 with JIT support in the selected runtime.
For example:

```text
fast_api:python_version=3.15.2 fast_api:python_jit=on
```

Both runners explicitly set `PYTHON_JIT=1` for `on` or `0` for `off`, so an
ambient setting cannot change the comparison. Runtime validation fails if
requested JIT support is unavailable or inactive; the actual pytest controller
and workers also verify their enabled state. Receipts and results CSVs include
`python_jit` and `python_jit_enabled`. Build/Test commands and timing boundaries
are unchanged. JIT being enabled does not establish a FastAPI speedup or
guarantee that every path stays compiled under coverage monitoring.

Windows rejects JIT-on together with `python_dll_clang=on`; the custom DLL
comparison remains limited to 3.13.17 and 3.14.10. On macOS, prep builds a missing
3.15.2 with Homebrew `llvm@21` and `--enable-experimental-jit=yes-off`.
Existing pyenv installations are preserved, not rebuilt; a runtime without
JIT can still run with `python_jit=off`.

CPU workers use `-s -P -B`, a cleaned `PYTHON*` environment and explicit
`PYTHON_JIT`, verifying JIT before warmup. The untimed parent and overlay
prepare/finalize helpers retain `-I`: isolated mode ignores `PYTHON_JIT`, so
their own JIT state is not used as evidence for the measured workload.

## Optional WSL2 execution

Install a WSL2 distro on the Windows DUT first, for example:

```powershell
wsl --install Ubuntu-24.04 --web-download
```

Keep the existing Lab profile and add `fast_api:wsl=on`; optionally select
`fast_api:wsl_distro=Ubuntu-24.04` instead of the default distro. `wsl=off` is
the default and retains native Windows uploads, RPCs and preparation markers.
WSL ignores `workload_drive=devdrive` without probing it: source, interpreters,
venvs and overlays live on native Linux ext4 under
`/home/<runner>/hobl_fast_api`, never `/mnt/c` or another Windows-mounted drive.
The distro's non-root default user runs the workload; a root-default distro
gets a non-root `hobl` user. Root is used only for unattended bootstrap.

Prep installs missing Ubuntu/Debian build dependencies, builds the selected
official CPython as a static PGO+LTO binary (`--enable-optimizations --with-lto`,
without `--enable-shared`) to match official Windows CPython release builds, and
rebuilds any older non-PGO or shared WSL prefix automatically (recreating the
venv cleanly with `--clear`). On OpenSSL 4 systems, Python
3.12/3.13 gets a private cached OpenSSL 3.5.9. FastAPI stays at 0.162.5 with
its hash-locked test dependencies and the configured package-feed proxy.
The four Python selections remain available; default is 3.13.17. Separate
`fast_api13_wsl_pgo[_<distro>][_py<version>]` markers and per-version venv receipts
avoid invalidating native prep; `prep_version` stays 13. The WSL runner also logs
`pgo`/`lto`/`shared` and `CONFIG_ARGS` in `fast_api_run.log`.

WSL accepts the sixteen portable preset selections plus standalone mimalloc, with `opt_profile`
resolved like macOS (`windows_only` becomes portable stock/off). Windows-only
path, IOCP and protobuf overlays are disabled. `python_dll_clang=on` and
`python_jit=on` are rejected. `cpu_only=on` and Windows-host PPM tuning still
work. For example:

```text
fast_api:wsl=on fast_api:wsl_distro=Ubuntu-26.10 fast_api:python_version=3.13.17 fast_api:cpu_only=on
```

WSL wakeup, helper sync, overlay preparation, result transfer and shutdown are
outside measured work. Selected-loop Windows WPR starts after the Linux
runner's preparation handshake and stops before receipt generation, including
failure cleanup; ETL phase markers still identify Build/Test. Windows ETL shows
the VM/host activity, not native Linux userspace stacks. Logs, receipts,
canonical CSV metrics and timelines return to the DUT's drive-relative
`hobl_data` and selected trace folder. Linux user/sys/CPU times and
`architecture`, `wsl_distro`, `wsl_kernel` identify these results separately
from native Windows. High-resolution wall times determine `scenario_runtime`.

Teardown restores PPM, then issues **`wsl --shutdown` (all distros)** before
base teardown restores power mode. Use a dedicated DUT with no unrelated WSL
work running. Setup failures also attempt shutdown. This is a separate Linux
workload comparison, not a claim that native Windows or FastAPI became faster;
keep workers/loops fixed and distinguish cold preparation from repeated runs.

## Optional temporary Defender path/process exclusions

`fast_api:defender_exclude=on` temporarily adds native Windows FastAPI path and
exact executable-path exclusions. Default is **on**, independent of
`opt_profile`; set `fast_api:defender_exclude=off` for the unexcluded baseline.
WSL logs that this selection is ignored and disables it for Linux ext4,
but still recovers any pending native journal before prep. With a resolved
`workload_drive`, the sole directory target is
`<drive>\hobl_workloads\fast_api`. Without one, targets are `<dut_drive>\fastapi`
and `<dut_drive>\hobl_bin\fast_api_resources`. Broad directories and reparse-point
workload paths are refused. `ExclusionProcess` also includes the selected venv's
`Scripts\python.exe` and `Scripts\uv.exe`, plus its base `python.exe` discovered
from `pyvenv.cfg`'s `home` when present. On a workload drive, that base must match
`<drive>\hobl_workloads\fast_api\python-<selected-version>[-arm]\python.exe`.
Defender also discovers the exact application path for `git.exe`. If it is under
`<GitRoot>\cmd`, existing non-reparse companions in `clangarm64\bin`, `mingw64\bin`
and `usr\bin` are included. A missing Git command is omitted. All executables
must be regular files; a leftover venv Python link is allowed only with its
regular launcher backup and an exact validated base target. No bare process
names or wildcards are added. Global realtime protection stays enabled; no
Tamper Protection, policy or service settings are changed.

Use only on a trusted, dedicated benchmark DUT: these directories and files
accessed by the excluded executables can be outside Defender scanning.
Process exclusions apply even outside the workload directories, and a shared
base Python path can affect other workloads while active. Sufficient permissions
and policy approval are required. A denied change or failed readback fails the run and attempts rollback;
the helper does not bypass GPO or Tamper Protection. For comparison:

```text
fast_api:defender_exclude=on
```

Apply occurs after prep/base setup/PPM, before any Build/Test or selected-loop
WPR recording. Teardown and kill restore after selected-trace cleanup, before
PPM/base teardown; setup failures also roll back. Existing exclusions are
preserved using case-insensitive normalized path comparison. The durable
`<dut_exec_path>\defender_exclude_state\saved_state.json` journals `added_paths`
and `added_processes`: only entries absent before this helper's additions,
published before making changes. Both preference arrays are read back.
Repeated Apply preserves that journal. Restore removes only these owned entries, verifies their
absence, then deletes the journal; failed recovery keeps it for a retry.

Even an `off` run performs one read-only pending-file check before prep. With no
state it neither uploads the helper nor queries/changes Defender preferences.
The probe uses quoted `cmd.exe` output (`pending`/`absent`), avoiding redirected
PowerShell progress/CLIXML. Defender operations suppress progress and reject
non-admin `N/A: ...` exclusion lists rather than treating them as empty.
After an interrupted run, `off` restores surviving owned exclusions before
continuing (including when switching to WSL). Do not delete recovery state;
manual recovery is the uploaded `fast_api_defender.ps1 -Action Restore`.
Avoid concurrent manual edits to the same path/process exclusions while a run owns them.
Status is logged in `hobl.log`. All local tests mock Defender preference commands;
no live policy change or performance gain is claimed. No prep-version bump.

## Temporary AC PPM tuning

Windows FastAPI now defaults to `fast_api:ppm_tune=on`, independently of
`opt_profile`, with `ppm_cp_min_cores=100`, `ppm_epp=0`, `ppm_sched_policy=2`,
and `ppm_verify=1`. This applies AC core-parking, energy-performance preference
and scheduling settings to the active scheme and supported Best Performance
overlay entries after base setup. It restores **each scheme's own original
values** before base teardown, power-mode restoration and result collection.
Partial Apply and setup/run failures retain or restore the original state;
restoration is retried if it fails. No prep-version bump is required.

Set `fast_api:ppm_tune=off` for the previous untuned baseline: no extra DUT copy
or PPM RPC occurs. `opt_profile=stock` alone does not disable PPM. If
`global:tools=+ppm_tune` is active, FastAPI logs delegation and uses that tool's
`ppm_tune:*` parameters; it never applies a second configuration. Both entry
points share validation and the same PowerShell engine. `ppm_cp_min_cores` and
`ppm_epp` accept 0-100, `ppm_sched_policy` 0-5, and `ppm_verify` only 0/1.
Optional overrides default to empty (preserving prior behavior):
`ppm_cp_min_cores1` (0-100, overrides `CPMINCORES1`), `ppm_epp1` (0-100,
overrides `PERFEPP1`), `ppm_boost_policy` (0-100, sets `PERFBOOSTPOL`),
`ppm_hetero_containment` (0=Disabled, 1=Enabled, sets `HETEROCONTAINMENTPOLICY`),
`ppm_min_state` (0-100, sets `PROCTHROTTLEMIN` and `PROCTHROTTLEMIN1` unless
`ppm_min_state1` overrides), `ppm_min_state1` (0-100, independent `PROCTHROTTLEMIN1`
override), and `ppm_idle_disable` (0=Enable idle, 1=Disable idle, sets `IDLEDISABLE`).
`ppm_verify=0` skips post-Apply readback, not Restore verification.

For the existing N1X DUT profile, use these overrides (including for CPU-only):

```text
fast_api:ppm_tune=on fast_api:ppm_cp_min_cores=100 fast_api:ppm_epp=0 fast_api:ppm_sched_policy=2 fast_api:ppm_verify=1 fast_api:cpu_only=on fast_api:workers=auto
```

Keep the profile's power mode, Python and other settings constant for comparison.
The authoritative backup is `<dut_exec_path>\ppm_tune_state\saved_state.json`,
outside `hobl_data` which HOBL clears between runs. Repeated Apply preserves it.
Diagnostics are copied from `<dut_data_path>\ppm_tune`: scheme/overlay
before/after/restored dumps, parked CPU snapshots, and `ppm_verification.txt`.
Verified Restore removes the pending-state files. After interruption, restore
with the uploaded `ppm_tune.ps1 -Action Restore` or re-enable tuning; do not
delete the backup. Legacy backups have an explicit warning when independent
overlay originals are unavailable. See `utilities/open_source/README.md` for
global-tool usage and recovery details. Local validation mocks all power-setting
writes; only CPU-state and powercfg queries execute read-only.

## Optional Clang-CL Python DLL comparison

`fast_api:python_dll_clang=off|on` defaults to **off** and is independent of every
`opt_profile` preset. It requires Windows ARM64, `python_version=3.13.17` or
`3.14.10`, and an explicit `workload_drive` (a letter or `devdrive`). Place your compatible prebuilt
DLL once at:

```text
3.13.17: <WorkloadDrive>\hobl_workloads\fast_api\python313_clang23_full_lto_lse_pgo.dll
3.14.10: <WorkloadDrive>\hobl_workloads\fast_api\python314_clang23_tailcall_full_lto_lse_pgo.dll
```

For example, the fixed path on E: is
`E:\hobl_workloads\fast_api\python313_clang23_full_lto_lse_pgo.dll`; no rename or
binary commit/upload is needed. The experiment changes only that workload
drive's matching managed `python-3.13.17-arm\python313.dll` or
`python-3.14.10-arm\python314.dll`, never shared pyenv or `.venv`.
Use an ABI-compatible DLL from a trusted source; hash verification proves copy
integrity, not compiler provenance or CPU-feature compatibility.

Before any scenario Python invocation, `on` creates and verifies
`python313.dll.stock.bak` or `python314.dll.stock.bak` in that runtime, then
activates the override with SHA-256 verification. Lock files are independently
`.python313.dll.swap.lock` / `.python314.dll.swap.lock`; a run restores only its
selected version. Existing 3.13 filenames and recovery behavior are unchanged.
Copies are staged to unique temporary files and atomically published so a killed
copy cannot become a partial authoritative backup. Existing stock backups are
preserved, and an identical runtime/override without a backup is rejected.
Symlink/reparse DLLs or runtime ancestors are refused. A per-runtime file lock
prevents concurrent HOBL swaps/recovery while the workload runs.

An outer `finally` restores and verifies stock after runtime validation,
Build/Test, reporting and overlay cleanup, including failures. Transient file
locks are retried briefly; persistent restore errors fail loudly and retain the
backup. An existing nonzero pytest status is preserved even if restoration
fails. Hard process termination cannot run `finally`: the next eligible run,
including `python_dll_clang=off`, restores from the surviving stock backup before
starting Python. After a hard kill, let surviving Python processes exit so
recovery can replace the DLL; no manual deletion of the stock backup is needed.
Interrupted `.tmp` files are not treated as stock backups.

Swap/recovery/restoration are outside measured Build/Test and selected-loop
Start/Stop. Logs record the override path and activated/restored SHA-256 hashes.
Keep the profile, Python version, workers and loops fixed and compare
`fast_api:python_dll_clang=off` versus `on`. No prep-version bump or re-prep is
required, and macOS is unchanged.

## CPU-only comparison in HOBL

Set `fast_api:cpu_only=on` (macOS: `mac_fast_api:cpu_only=on`) to replace
FastAPI Build/Test with the same stdlib CPU probe on both platforms. It defaults
to `off`, is independent of `opt_profile`, and retains the selected Python
runtime. Normal prep/venv selection still applies; an already-prepared version
needs no re-prep. With `on`, the runner verifies Python but skips uv, test-package
imports and all coverage/xdist overlays. On Windows it can be combined with
`python_dll_clang=on`; backup/recovery and guaranteed normal-exit restoration
surround the probe too.

Each worker performs five warmup units, reports READY, and waits for GO.
Only after all workers are ready does parent timing begin. Each unit executes
40,000 Python dictionary-dispatch iterations plus in-memory AST parsing/compile,
JSON round-trip and zlib level-6 compression. There is no file/network I/O in
worker timed windows. Spawn, imports, warmup and interpreter exit are excluded;
parent wall time includes small pipe-release/result-collection overhead.
One process means one CPU thread, not affinity pinning; the OS chooses its core.

The 1-core run executes 360 units; the all-core run distributes 7,200 units over
`workers` (`auto` uses `os.cpu_count()`, `0`/`1` use one process). Non-divisible
totals round to the nearest per-worker count and report the actual total.
Console output and JSON include interpreter/AST/JSON/zlib 1-core breakdown,
worker wall `[min..max]`, process CPU sum, normalized scaling and full
`sys.version` including the compiler build. Scaling normalizes for different
unit totals; this is a CPU probe, not a FastAPI speedup or a silicon-only score.

The existing results CSV path contains the CPU keys `scenario_runtime`,
`cpu_1core_time_s`, `cpu_allcore_time_s`, `cpu_allcore_worker_min_s`,
`cpu_allcore_worker_max_s`, `cpu_allcore_cpu_sum_s`, `cpu_allcore_scaling`,
`cpu_count`, `cpu_single_units`, `cpu_allcore_units`, `python_version`,
`python_jit`, and `python_jit_enabled`.
`scenario_runtime` sums the two parent wall times. Detailed results are in
`fast_api_cpu_probe.json`; CPU rows use `fast_api_cpu_time.trace` rather than
mislabeling them as build/test times. Selected-loop tracing brackets the probe
(including its untimed preparation) and retains/copies its artifacts normally.
`cpu_only=off` keeps the original build/test commands, metrics and timeline.

Normal Windows Build/Test loops remove only leaked numeric
`__pycache__\*.pyc.<pid>` temporary files under the checkout before Build and
in cleanup after Test, outside both timing windows and selected-loop tracing.
Normal `.pyc`, source files, venvs and reparse points are preserved. CPU-only
runs skip this cleanup; preserving normal bytecode keeps cold and repeated
runs distinct.

For a quick standalone correctness check with the selected venv Python:

```text
python -I -B hobl_cpu_probe.py --workers 2 --single-units 4 --total-units 8 --metrics cpu.csv --json cpu.json
```

## Run it standalone (Windows)

```powershell
# 1. Prerequisites
winget install --id Git.Git --source winget
pyenv install 3.12.10; pyenv local 3.12.10

# 2. Clone the repo
git clone https://github.com/fastapi/fastapi.git
cd fastapi

# 3. Isolated venv + build/test tooling
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install uv==0.12.23
python -m uv sync --no-dev --group tests --extra all --inexact --python .\.venv\Scripts\python.exe

# 4. Timed workload
uv build --python .\.venv\Scripts\python.exe    # PEP 517 build -> dist/
$env:PYTHONPATH = ".\docs_src"
python -m pytest -n auto --dist loadgroup --cov --cov-context=test tests scripts\tests
```

## Capture Build/Test markers in ETL (Windows)

The `lei9444-fastapi-uv-etl` branch in [lei9444/HOBL](https://github.com/lei9444/HOBL/tree/lei9444-fastapi-uv-etl)
includes the workload-drive changes and optional selected-loop ETL capture.
It retains `uv build`; the Python `build` package is not required.

On the HOBL **host**, check for local changes first (adjust the example checkout path):

```powershell
Set-Location -LiteralPath D:\Lab\hobl_leilzh -ErrorAction Stop
git status --short
```

If there are local changes, stop and preserve them before switching. For a clean
checkout, fetch the new fork branch and create a new local branch:

```powershell
git fetch https://github.com/lei9444/HOBL.git refs/heads/lei9444-fastapi-uv-etl
if ($LASTEXITCODE -ne 0) { throw " ERROR - Fork branch fetch failed." }
git switch -c lei9444-fastapi-uv-etl FETCH_HEAD
if ($LASTEXITCODE -ne 0) { throw " ERROR - Branch switch failed; inspect the local checkout before proceeding." }
```

If that local branch already exists and the checkout is clean, switch to it and
fast-forward to the fetched head instead:

```powershell
git switch lei9444-fastapi-uv-etl
if ($LASTEXITCODE -ne 0) { throw " ERROR - Branch switch failed." }
git merge --ff-only FETCH_HEAD
if ($LASTEXITCODE -ne 0) { throw " ERROR - Branch has diverged; preserve and inspect local commits." }
```

Do not reset local changes or switch back to the older
`lei9444-fastapi-build-timing` diagnostic branch.

Keep the existing DUT profile, worker count, loops, and other workload options.
Append these arguments to the existing HOBL command:

```text
global:tools="+etl_trace" etl_trace:providers="CPU DiskIO FileIO Network hobl_phases.wprp" global:trace_filemode=1
```

In the UI, enter `CPU DiskIO FileIO Network hobl_phases.wprp` in the
`etl_trace:providers` field **without quotes**. The included
`providers\hobl_phases.wprp` is uploaded automatically by HOBL; no manual DUT copy
is needed. It adds only the `HoblPhases.Verbose.File` event profile; the CPU,
DiskIO, FileIO, and Network profiles are WPR built-ins.

When the DUT has the current `fast_api13` prep state and intact dependencies,
the cached-prep path refreshes the runner and runtime helpers as individual files,
preserving the prepared `.venv`. Explicit workload drives use their own
volume-specific prep marker and venv receipt. If the matching prep state is
missing, HOBL runs the normal current prep. ETL capture itself does not change
dependencies or `prep_version`, or require manual deletion of prep markers.

Open the resulting ETL in WPA and use **Generic Events**, filtering for
`HOBL-Scenario-Phases` (GUID `9f0f6e2e-8d06-4d2f-b8f5-6f1f2d5a1c01`).
Use the `marker` payload pairs `phase.run_build.start` / `phase.run_build.end`
and `phase.run_test.start` / `phase.run_test.end` to select each loop's Build
and Test intervals and correlate CPU, disk, file, and network activity.
These are outer phase boundaries, not instrumentation of uv's internal build
steps; this branch does not produce the old `build_phases.csv` / `build_phases.json`.

### Capture only one loop

Keep the existing five loops, workers, DUT profile, and tools/providers settings;
add `fast_api:trace_loop=2` to capture loop 2. In a study profile:

```ini
[fast_api]
trace_loop = 2
```

The default `trace_loop=0` preserves whole-scenario ETL behavior. A positive
selection is 1-based, must not exceed `loops`, and requires collection enabled,
training mode off, and at least one configured ETL profile. All loops still run
their normal `uv build` and complete tests with coverage. No manual WPR commands
or additional prep are needed for this diagnostic setting.

The runner starts one uniquely named WPR session after that loop's preparation,
immediately before the Build marker, and stops/saves it immediately after the
Test end marker, before results reporting. WPR start, stop, merge, and output
copying are outside `build_time` and `test_time`. Their sum remains
`scenario_runtime`; overall HOBL elapsed time includes tracing overhead.

**All combined ETL profiles are scoped to this loop**, including profiles added
by tools such as `power_light`. This mode does not also collect whole-run energy
ETL. Existing ETL-based tool reports therefore describe the selected interval,
not all five loops. Omit `trace_loop` for whole-scenario capture.

Normal result collection returns a distinct directory
`fast_api_loop_2_<unique-id>` containing `fast_api.etl`, `fast_api_build.log`,
`fast_api_test.log`, `fast_api_run.log`, `fast_api_results.csv`, `wpr.log`, and
`trace_state.txt`. Later loops cannot overwrite these files. The selected ETL is
also copied to the usual `<testname>.etl` for tool compatibility; the top-level
FastAPI logs/CSV retain their usual latest-completed-loop behavior.
Selected-loop capture disables WPR's dynamic NGEN/embedded PDB generation and
removes any remaining `fast_api.etl.NGENPDB` sidecar before returning results.
This avoids deeply nested sidecar paths exceeding MAX_PATH on the results share;
the ETL itself is retained.

Build/Test failures still fail the run and save the partial trace when possible;
artifacts for phases that did not finish may be absent. Capture start/save
failures also fail the run. RPC failure/timeout recovery uses the same named
controller, saves an active partial capture or cancels only that owned instance
if saving fails, and fences a late start. It never cancels unrelated WPR
instances. If DUT communication is unavailable, recovery is logged and retried
at teardown/cleanup; a disconnected DUT cannot be guaranteed to have stopped.
The unique instance name and controller state are available in the logs for
recovery. Selected mode requires a DUT WPR with `-instancename` support and fails
explicitly rather than falling back to an unnamed recorder.

### macOS selected-loop diagnostics (no Xcode)

Keep the Mac DUT profile, five loops, `workers=auto` (or your existing selection),
and workload unchanged; add `mac_fast_api:trace_loop=2`, or set `trace_loop = 2`
under `[mac_fast_api]`. The default `0` disables detailed loop capture. Positive
selections must fit `loops`, with collection enabled and training mode off.
This uses built-in `ps`, `fs_usage`, and `sample`, not `xctrace` or full Xcode.
`fs_usage` needs sudo; an existing private `get_password.sh` is reused, or a
configured DUT password is transferred as a mode-700 askpass file outside results
(never a command-line password). Missing sudo permissions are reported explicitly.
No new dependency or prep-version bump is required; cached prep refreshes only
individual runner/helper files, preserving `.venv`.

Only the selected loop's Build/Test window is monitored. All normal loops still
run `uv build` and the complete tests/coverage. Capture startup, markers, shutdown
and report copying are outside the existing `/usr/bin/time -p` measurements.
The collectors themselves add overhead while the workload runs: compare the
selected loop against later untraced loops using `mac_result_time.trace`
(`Loop,build_time,test_time,total_time`), which retains every successful loop.

Results include `mac_fast_api_loop_2_<unique-id>` with the selected loop's
run/build/test logs, both time logs and metric CSV, plus:

- `phase_markers.json`: monotonic/UTC Build/Test boundaries and machine/tool versions.
- `process_timeline.csv` and `processes_seen.json`: 2 Hz process CPU deltas,
  active-worker/subprocess counts, coverage shard/main-file and test-log size/mtime.
- `fs_usage_summary.json` and `fs_usage_by_second.csv`: bounded FileIO aggregates,
  top paths, and first/last coverage/test-log read/write/unlink observations.
- `uv_build.sample.txt`, `pytest_ctrl.sample.txt`, `worker_1.sample.txt`,
  `worker_2.sample.txt`: native stacks for observed targets (up to 600 seconds
  at 10 ms intervals each; missing/failed samples are listed in the summary).
- `trace_summary.json`, `trace.log`, `monitor.pid`, `children.json`,
  `trace_state.txt`: capture status, ownership and recovery evidence.

Later loops cannot overwrite this folder; top-level logs/metrics remain compatible
with latest-loop consumers. Exceptions/timeouts stop only recorded diagnostic
PIDs whose start/command identity still matches; Build/Test errors keep their
original exit code. Partial collector failures and disconnected-DUT cleanup
limitations remain explicit in the summary/logs.

Use the process/file/log evidence to investigate build substeps and test startup,
worker spawn, collection/barriers, execution/subprocesses, coverage reporting,
and exit/cleanup (T1-T5). These are **inferences**, not instrumented pytest hooks:
short processes can escape 2 Hz snapshots, buffered logs can arrive late, and
`fs_usage` reports thread IDs, so ambiguous process names are not attributed to
specific Python workers. The summary describes these limits and any size/duration
caps; no unbounded raw FileIO dump is saved.

Validation uses portable mocked collectors/RPC and shell fixtures on Windows.
**Native macOS/zsh execution has not been performed here**; verify
`trace_summary.json` on the Mac DUT before relying on its native collector data.

## Coverage optimization comparisons

Both platforms default to **`cov_variant=combined`**. Keep the same workers,
loops, workload drive and tracing settings when comparing:

| Variant | pytest-cov terminal report | coverage.py context line reader |
| --- | --- | --- |
| `stock` | Unmodified | Unmodified |
| `reuse` | Reuses the terminal-report total | Unmodified |
| `combined` (default) | Reuses the terminal-report total | Bitmap union |

Use `fast_api:cov_variant=stock`, `reuse`, or `combined` on Windows;
use `mac_fast_api:cov_variant=stock`, `reuse`, or `combined` on macOS.
`stock` versus `reuse` isolates report reuse; `reuse` versus `combined` measures
the additional bitmap change. There is no bitmap-only variant. On Windows,
also hold the independent path and Proactor switches below constant when comparing reports.

Each loop copies the pinned `pytest-cov==7.1.0` and `coverage==7.17.2` into a
fresh private overlay, validates source SHA-256 before/after patching, and checks
the implementation actually loaded by the pytest controller. The base `.venv`
is not edited. Windows overlays live beside the workload venv (on the selected
Dev Drive when configured); macOS overlays live beside the scenario venv.
Overlay preparation precedes selected-loop capture and Build/Test timing, and
cleanup follows capture/report completion. All three variants use the same
overlay and attestation mechanism. No new prep or prep-version bump is needed
when the selected Python environment already contains the pinned packages.
Unexpected package sources, release revisions or missing attestations fail
explicitly rather than silently falling back to stock.

The existing results CSV keeps its keys and adds `coverage_report_time_s` and
`coverage_bitmap_read_time_s` (seconds spent reading line data inside the
controller report, a subset of report time). These are already included in
`test_time`, not extra scenario runtime. Completed controller reports append
per-loop identity/timing receipts to `fast_api_cov_trials.jsonl` on Windows or
`mac_fast_api_cov_trials.jsonl` on macOS in the root results directory. Each
receipt includes the variant, hashes, Python version, loop, requested workers,
and pytest exit code. The current loop also writes `fast_api_cov_receipt.json`
or `mac_fast_api_cov_receipt.json` beside its metrics, including inside the
selected trace directory so later loops cannot overwrite that evidence.

Measure gains from full FastAPI runs on the DUT; no speedup is assumed from
isolated report timings. Separate cold versus repeated loops and compare
traced loops only with equally traced loops. Portable fixtures and real
Python 3.12.10, 3.13.17, 3.14.10 and 3.15.2 pytest/xdist tests cover these overlays on Windows; native
macOS execution still needs verification in the lab.

### Windows-only path optimizations

Windows defaults additionally enable `fast_api:cov_winabs=on` (coverage.py
7.17.2 lazy two-hit leaf-directory lookup using `os.scandir`) and
`fast_api:realpath_variant=exact` (CPython single-call exact `realpath`).
The attested patches support 3.12.10, 3.13.17, 3.14.10 and 3.15.2 with separate version-keyed
source/code hashes; other interpreter versions fail explicitly.
They are independent of `cov_variant`. Mac parameters/scripts are unchanged;
the shared helper defaults both path optimizations to `off` for existing Mac calls.

Keep all other settings identical (including `proactor_wakeup`) and use these
Windows overrides:

```text
# Prior coverage-only baseline
fast_api:cov_variant=combined fast_api:cov_winabs=off fast_api:realpath_variant=off
# Add only coverage path lookup
fast_api:cov_variant=combined fast_api:cov_winabs=on fast_api:realpath_variant=off
# Add only CPython realpath
fast_api:cov_variant=combined fast_api:cov_winabs=off fast_api:realpath_variant=exact
# Both path optimizations (defaults)
fast_api:cov_variant=combined fast_api:cov_winabs=on fast_api:realpath_variant=exact
# Stock realpath code with the same activation/receipt overhead as exact
fast_api:cov_variant=combined fast_api:cov_winabs=off fast_api:realpath_variant=stock
```

For an entirely stock comparison also set `fast_api:cov_variant=stock`,
`fast_api:proactor_wakeup=off`, and both path switches to `off`.
Also disable `cov_numbits`, `cov_sqlite_keepopen`, `xdist_parallel_start`, and
`xdist_early_exit` using the comparison block below, and set `cov_buffered_lines=off`
and `xdist_no_dup_cov=off`, `win_nt_finalpath=off`, `protobuf_upb=off`,
`cov_sysmon=off`, `xdist_fast_worker_exit=off`.
Also set `cov_bulk_combine=off`, `pytest_no_double_gc=off`,
`pytest_fast_ctrl_exit=off`, and `pytest_parallel_rmrf=off`, or use
`opt_profile=stock` to resolve all optimization selections together.
For individual controls also disable `win_fast_platform`, `win_lazy_mimetypes`
and `python_mimalloc`, plus `win_timeout_watchdog`, `win_venv_symlink`,
`anyio_thread_cache`, `collect_stat_cache`, `xdist_fast_loadgroup`, `xdist_file_dispatch` and `win_direct_git`.
`realpath_variant=stock` loads verified original
code rather than disabling the activation mechanism; use stock versus exact
to isolate the code change from its receipt overhead.

Only the per-run overlay is patched; neither the venv nor the installed Python
standard library is modified. Preparation remains before trace/timing, on the
workload volume, and cleanup remains after tracing and finalization. Prep stays
Windows 13 / Mac 11. Unexpected source/code SHA-256 or interpreter versions fail
explicitly. Realpath activation preserves the function object and verifies the
venv executable identity in the controller, xdist workers and coverage-importing
subprocesses. Finalization requires one controller, the complete configured
worker set, and matching startup/completion receipts for observed telemetry
children; it does not assume a fixed telemetry call count.

Coverage receipts now include `files_variant`, `files_path`, `files_sha256` on
both platforms. With realpath enabled, Windows receipts also contain
`realpath_variant`, `realpath_code_sha256`, `realpath_source_sha256`,
`realpath_workers`, and `realpath_telemetry_children`. Missing required process
receipts or mismatched hashes fail the run rather than accepting a timing.
These are opt-out lab experiments; measure full FastAPI gains on the DUT rather
than assuming the research results apply to every system.

### Windows-only IOCP wakeup

Windows also defaults to `fast_api:proactor_wakeup=iocp`. This Python 3.12.10 / 3.13.17 / 3.14.10 / 3.15.2
experiment posts coalesced IOCP completion packets for cross-thread Proactor
wakeups instead of creating a loopback TCP self-pipe for every background loop.
Main-thread signal delivery retains a wakeup fd, using connected loopback UDP
(IPv4, then IPv6, then the stock socketpair fallback). Custom proactors without
the native wakeup method retain their stock behavior. If UDP is unavailable,
the main-thread fallback can still create TCP `TIME_WAIT` entries.

Hold all other settings constant to isolate the change:

```text
fast_api:cov_variant=combined fast_api:cov_winabs=on fast_api:realpath_variant=exact fast_api:proactor_wakeup=off
fast_api:cov_variant=combined fast_api:cov_winabs=on fast_api:realpath_variant=exact fast_api:proactor_wakeup=iocp
```

The overlay selects the patch and stock/patched SHA-256s by the actual Python
version for only
`asyncio/windows_events.py` and `asyncio/proactor_events.py`. Its private
`sitecustomize.py` activates a two-module import finder before pytest/anyio,
including workers and Python subprocesses; the rest of asyncio stays in the
standard library. Helper preparation/finalization run with `-I` and are not
activated. No installed Python/venv files are changed, no re-prep is needed,
and Mac scripts/parameters remain unchanged (shared helper default: `off`).
Preparation and cleanup stay outside the measured workload and selected capture.

Trial receipts add `proactor_wakeup`, `proactor_windows_events_sha256`,
`proactor_events_sha256`, `proactor_workers`, and `proactor_processes`. Successful
pytest runs require matching startup/completion and controller/worker receipts.
For a failed pytest run (for example a crashed/replaced xdist worker), incomplete
or mismatched process verification is retained as `realpath_verify_error` /
`proactor_verify_error` in the failed trial instead of hiding the pytest failure.
Missing report timings remain `timing_error`; failed verification never creates
success-shaped worker counts. Zero-exit runs still enforce all checks strictly.
Use `pytest_exit_code` and these diagnostic fields when comparing trials.

### Windows bitmap union

`fast_api:cov_numbits=on` (default) replaces coverage 7.17.2's byte-wise bitmap
union with integer OR while preserving byte length, including trailing zeros.
Compare `fast_api:cov_numbits=off` against `fast_api:cov_numbits=on` with all
other switches/workers/loops fixed. The private overlay checks source SHA-256
before and after patching and attests the loaded module in controller/workers.
Trials add `cov_numbits`, `numbits_variant`, `numbits_sha256`, and `numbits_path`.
Mac calls default this helper option to `off`; no Mac files or prep versions
change and no installed packages are edited.

### Windows SQLite connection reuse

`fast_api:cov_sqlite_keepopen=on` (default) retains coverage database connections
across successful context-manager exits while preserving transaction commit/
rollback. Errors close disk connections; save, combine inputs, reset and process
exit release handles so Windows can rename/delete coverage files. In-memory
databases retain their existing lifetime. Compare `fast_api:cov_sqlite_keepopen=off`
and `on` with other options fixed. Receipts add `cov_sqlite_keepopen`,
`sqlitedb_variant`, `sqlitedb_sha256`, `sqlitedb_path` and `sqldata_variant`.
Both stock/bitmap reader combinations have independently checked hashes.
Mac helper default remains `off`; no re-prep or installed-package changes.

### Windows parallel xdist startup

`fast_api:xdist_parallel_start=on` (default) overlaps direct local worker process
startup/bootstrap. Worker IDs, gateway registration, rsync and pytest hooks stay
deterministic on the main thread. Single-worker, remote, `via` and `chdir` specs
retain sequential setup; failed bootstrap cleans up its own and successful
peer processes before propagating the error. Compare `off` and `on` with the
same worker count and other settings. This copies pinned pytest-xdist 3.8.0
into the private overlay when either xdist experiment is enabled and attests the controller's actual
`workermanage.py`. Trials include `xdist_parallel_start`,
`xdist_workermanage_variant`, `xdist_workermanage_sha256`, and
`xdist_workermanage_path`. Mac helper default is `off`; no re-prep is needed.

### Windows overlapped xdist teardown

`fast_api:xdist_early_exit=on` (default) now signals direct gateways immediately
after pytest-cov finishes combining shards, before its coverage report. The
original sessionfinish-only signal happened after reporting and did not overlap
that work. The idempotent sessionfinish hook remains as a fallback and
joins/reaps all gateways in `finally`, including already-unregistered gateways
and failures in another sessionfinish hook.
`xdist_early_exit=off` keeps the original teardown. Both startup/teardown
switches work independently; all four `workermanage.py` combinations and
stock/patched `dsession.py` and the four pytest-cov plugin combinations have
verified source hashes. Trials add
`xdist_early_exit`, `xdist_dsession_variant`, `xdist_dsession_sha256`, and
`xdist_dsession_path`. With all four xdist switches off, the installed xdist is
used; enabling any switch copies xdist into the private overlay. Mac helper
CLI defaults remain off, while both scenario runners default them on.

For four-step Windows A/B comparisons, keep the earlier coverage/path/IOCP,
buffered-lines, drive, loops, worker count and tracing settings fixed, and change only these:

```text
fast_api:cov_numbits=off fast_api:cov_sqlite_keepopen=off fast_api:xdist_parallel_start=off fast_api:xdist_early_exit=off
fast_api:cov_numbits=on fast_api:cov_sqlite_keepopen=off fast_api:xdist_parallel_start=off fast_api:xdist_early_exit=off
fast_api:cov_numbits=on fast_api:cov_sqlite_keepopen=on fast_api:xdist_parallel_start=off fast_api:xdist_early_exit=off
fast_api:cov_numbits=on fast_api:cov_sqlite_keepopen=on fast_api:xdist_parallel_start=on fast_api:xdist_early_exit=off
fast_api:cov_numbits=on fast_api:cov_sqlite_keepopen=on fast_api:xdist_parallel_start=on fast_api:xdist_early_exit=on
```

All four default to `on` for Windows profiles. No re-prep is required; overlays,
hash checks and receipts preserve existing timing/coverage semantics and never
modify the installed venv. Compare full FastAPI wall time on the DUT and retain
cold/repeated run distinctions rather than inferring gains from fixture timings.

### Windows buffered coverage lines

`fast_api:cov_buffered_lines=on` (default) avoids copying/clearing empty collector
sets and batches non-empty `add_lines` data by context/file in memory.
An empty flush still initializes coverage's line-data mode, so an xdist
controller with no executed source lines can register unexecuted files before
combining workers (also required by WSL). Empty sets are still not copied/cleared.
Read/query, combine and save boundaries flush pending lines; save flushes before computing
the content-derived filename. Existing contexts are unioned, erase discards
pending data, and read-only/line-versus-arc conflicts still fail immediately.
Branch tracing keeps its original storage path and only skips empty snapshots.
Pending contexts use additional memory until a flush, and unsaved data in an
abruptly killed worker is not durable; inspect failed-trial diagnostics.

Keep the prior optimized settings identical and compare:

```text
fast_api:cov_buffered_lines=off
fast_api:cov_buffered_lines=on
```

The private overlay attests `collector.py` and all eight combinations of the
stock/bitmap reader, stock/keepopen database, and stock/buffered data writer.
Trials add `cov_buffered_lines`, `collector_variant`, `collector_sha256`,
`collector_path`; `sqldata_variant` includes `+buffered` when enabled.
All three `sqldata.py` patches compose in any order. The runner still performs
the complete tests and `--cov-context=test` coverage workload with unchanged
timing boundaries. No re-prep, installed venv edits or Mac scenario changes are
required; the shared helper defaults this option to `off` for Mac callers.
Measure full FastAPI wall time on the lab DUT; local fixture parity does not
establish a speedup on another machine.

### Windows duplicate worker coverage startup

`fast_api:xdist_no_dup_cov=on` (default) removes inherited
`COVERAGE_PROCESS_CONFIG` / `COVERAGE_PROCESS_START` only while an active
pytest-cov controller creates or replaces xdist workers, restoring the exact
environment in `finally`. This avoids the redundant `a1_coverage.pth` tracer
during worker bootstrap; pytest-cov still starts worker coverage before test
collection and re-enables coverage for telemetry subprocesses. External
`coverage run -m pytest` without an active pytest-cov controller is unchanged.
Import-time coverage before pytest-cov takes ownership is deliberately excluded;
the test workload, per-test contexts and telemetry child coverage are preserved.
This switch also fixes pytest-cov 7.1.0's premature Central/DistMaster startup in
workers: initialization is deferred until workerinput exists, then DistWorker
starts once. The native fixture has three worker collectors off and one on.
This removes the throwaway collector's concurrent coverage-file erase as well
as the `.pth` tracer; telemetry subprocess coverage remains enabled.

Keep every other setting fixed and compare:

```text
fast_api:xdist_no_dup_cov=off
fast_api:xdist_no_dup_cov=on
```

Trials include `xdist_no_dup_cov` and the verified `xdist_dsession_variant`,
`xdist_dsession_sha256`, and `xdist_dsession_path`. The early-exit and
no-duplicate-coverage patches compose independently in either order.
Preparation now precompiles the private copied `coverage`, `pytest_cov` and
`xdist` packages after patch/source verification, outside measured Build/Test,
avoiding simultaneous worker compilation. Source attestation remains enabled.
This needs no re-prep (Windows 13 / Mac 11 unchanged); the shared CLI defaults
the new switch off and Mac scenario files are unchanged.

### Windows NT-volume final paths

`fast_api:win_nt_finalpath=on` (default) replaces only
`ntpath._getfinalpathname`, not `realpath`'s code. It opens the current file or
directory and requests `GetFinalPathNameByHandleW(VOLUME_NAME_NT)`, translating
the device-volume prefix using a process-local `QueryDosDeviceW` drive map.
There is no path-result cache: junctions, renames and filename case still come
from a live filesystem handle. New unmapped volume prefixes trigger one map
refresh. Keep drive-letter assignments stable within a trial.

Non-string/empty/NUL-containing input, open/query failure, oversized paths,
UNC/network/unmapped volumes and ambiguous drive aliases delegate to CPython's
original DOS-volume function, preserving its errors. SUBST mappings are not
treated as volume roots. Every opened handle is closed, buffers are thread-local,
and initialization is locked. `ctypes` and native bindings initialize only on
first use; recursive path resolution while importing `ctypes` uses the original
function. No per-process source compilation or extra JSON receipts are added.

Keep coverage, IOCP, realpath, workers, loops, drive and tracing fixed; compare
the two new switches independently:

```text
fast_api:xdist_no_dup_cov=off fast_api:win_nt_finalpath=off
fast_api:xdist_no_dup_cov=on fast_api:win_nt_finalpath=off
fast_api:xdist_no_dup_cov=off fast_api:win_nt_finalpath=on
fast_api:xdist_no_dup_cov=on fast_api:win_nt_finalpath=on
```

One composed startup file handles all IOCP/finalpath combinations. The helper
supports Windows CPython 3.12.10, 3.13.17, 3.14.10 and 3.15.2 with `realpath_variant=off|stock|exact`.
Preparation verifies/precompiles its private copy; every pytest controller and
worker checks the loaded function, module location and source hash at session
start. Finalization verifies source again. Trial receipts include
`win_nt_finalpath`, `finalpath_path` and `finalpath_sha256`.
Windows prep 13 / Mac prep 11 and all workload commands remain unchanged; cached
prep still refreshes individual runner/helper files without replacing the venv.
The shared CLI defaults finalpath to `off`; Mac scenario files are unchanged.
Native fixture coverage parity is not a full FastAPI speedup result: measure
Build/Test and total wall time on the DUT, separating cold and repeated loops.

### Windows ARM64 native protobuf

`fast_api:protobuf_upb=on` (default on ARM64) builds the `protobuf==6.33.5`
upb extension from the approved proxy's source archive, pinned to SHA-256
`6ddcac2a081f8b7b9642c09406bc6a4290128fce5f471cddd165960bb9119e5c`.
It uses the already-installed VS ARM64 tools discovered with `vswhere` and
the selected interpreter's headers/import library, including a staged Dev Drive
runtime. No pip install, setuptools/wheel bootstrap, prep change or committed
binary is involved. Windows x64 disables this overlay and retains its installed
native `win_amd64` wheel; macOS is unchanged.

The first cache miss downloads and builds **outside timed Build/Test and selected
ETL capture**. The initial compiler smoke test took about 4 seconds; the helper
logs actual compile time, and DUT/toolchain/download overhead varies. Verified
cache hits perform no download or compilation. The persistent cache is beside
the workload venv, in `protobuf-upb-cache/6.33.5-cp312-win_arm64` (or `cp313` / `cp314`).
It survives loop cleanup and later runs. ABI/Python/source metadata and the
binary SHA-256 are checked before reuse; invalid entries are logged and rebuilt.
Builds are serialized per cache key and published by directory rename.

Each fresh overlay stages only `google/_upb/_message.pyd` in the implicit
`google` namespace: the installed `google.protobuf` Python files and `.venv`
are untouched. Controller and every worker check the loaded extension path,
binary hash and `api_implementation.Type() == "upb"` at session start.
Finalization rechecks source/binary identity; receipts include `protobuf_upb`,
`protobuf_upb_impl`, `protobuf_upb_sha256`, `protobuf_upb_path` and
`protobuf_sdist_sha256`. No per-process protobuf receipt files are created.
Incompatible protobuf versions, failed compilation, missing tools/development
files and activation mismatch fail explicitly rather than silently falling back.
The shared helper defaults `--protobuf-upb` to `off`.

Update the host fork branch, retain the same workers/loops/coverage and other
optimization settings, then compare:

```text
fast_api:protobuf_upb=off
fast_api:protobuf_upb=on
```

`off` uses the installed implementation (currently pure Python on the prepared
ARM64 venv), without deleting its reusable cache. Windows prep 13 / Mac prep 11
are unchanged; no re-prep is needed for this experiment. Compare full FastAPI
wall time on the DUT, separating cold setup from repeated measured loops.
Local native builds and worker/telemetry coverage parity are not a Lab speedup
measurement.

### Windows ARM64 native Argon2 NEON

`fast_api:argon2_neon=off|on` (default **off**, independent of `opt_profile`,
Windows ARM64 only; rejected with `wsl=on` and disabled on x64) builds a
private NEON-accelerated `_argon2_cffi_bindings._ffi` extension from the
approved proxy's `argon2-cffi-bindings==25.1.0` source archive (pinned SHA-256
`b957f3e6ea4d55d820e40ff76f450952807013d361a65d7f28acc0acbf29229d`) plus the
verbatim `argon2-blamka-round-neon.h` and `argon2-opt-neon.c` sources.

Compilation runs **outside timed Build/Test and selected ETL capture** using
VS ARM64 tools discovered via `vswhere`, caching into `<WorkloadRoot>\argon2-neon-cache\25.1.0-<abi>-win_arm64`
with lock serialization and SHA-256 metadata attestation. Controller and workers
verify `_argon2_cffi_bindings._ffi.__file__`, binary SHA-256, and an Argon2id
KAT at session start. Receipts include `argon2_neon`, `argon2_neon_sha256`,
`argon2_neon_path`, and `argon2_sdist_sha256`. No re-prep, venv edits, or
committed binaries are required.

### Windows ARM64 MSVC / Clang-CL `python313.dll` A/B (`stock_pgo|hybrid_pgo|stock_ltcg|hybrid_ltcg|clang_pgo|clang_hybrid_pgo`)

`fast_api:python_dll_build=off|stock_pgo|hybrid_pgo|stock_ltcg|hybrid_ltcg|clang_pgo|clang_hybrid_pgo`
(default **off**, independent of `opt_profile`, Windows ARM64 Python `3.13.17`
with a private `workload_drive` only; mutually exclusive with
`python_dll_clang=on`, `python_jit=on`, and `wsl=on`) builds and caches a
compiler-matched `python313.dll` outside timed Build/Test and activates it via
the transactional `Initialize-HoblPythonDll` / `Restore-HoblPythonDll`
backup-and-restore path:

- `stock_pgo` / `hybrid_pgo`: unpatched vs `cpython-313-win-hybrid-mimalloc-raw.patch`
  (`pymalloc <=512B` plus vendored `mimalloc` for `PYMEM_DOMAIN_RAW` / `>512B`)
  built with full MSVC `PGInstrument` -> `python -I -m test --pgo` -> `PGUpdate`
  using the auto-detected VS ARM64 `PlatformToolset` (`v143` preferred, else
  highest installed `v14x`). Strict `PGU` verification is enforced; VS editions
  that emit `LNK4256` (ARM64 PGO unavailable) fail fast rather than silently
  mislabelling LTCG as PGO.
- `stock_ltcg` / `hybrid_ltcg`: unpatched vs `cpython-313-win-hybrid-mimalloc-raw.patch`
  built with MSVC Release `/GL + /LTCG` (verified via `dumpbin /headers` `LTCG`
  marker), enabling a compiler-fair `Hybrid_MiRaw` A/B on DUTs whose VS edition
  disables ARM64 PGO (`LNK4256`).
- `clang_pgo` / `clang_hybrid_pgo`: unpatched vs `cpython-313-win-hybrid-mimalloc-raw.patch`
  built with a private non-admin LLVM `23.1.7` ARM64 toolchain (`msiexec /a`,
  pinned SHA-256) using Clang-CL + `lld-link` with Computed Gotos, ARMv8.2 LSE,
  Full-LTO, and two-stage LLVM PGO (`python -I -m test --pgo` -> `llvm-profdata merge`).
  Verifies zero `clang_rt`/`llvm`/`pgort` DLL dependents plus `smoke_test_dll`
  and `test_tracemalloc`.

Artifacts cache under `<WorkloadRoot>\py313-dll-cache\3.13.17-<variant>-<toolset>-<patchhash8>\`
(with `toolset="clang23"` for Clang variants) with lock serialization and
smoke-test verification. Run logs and trial receipts record `python_dll_build`,
`python_dll_build_sha256`, and `python_dll_build_toolset`. No re-prep or
committed `.dll` binaries are required.

### Context-aware monitoring and acknowledged worker exit

Both platforms default `cov_sysmon=on` and `xdist_fast_worker_exit=on`; change
only one switch at a time for A/B, using `fast_api:` or `mac_fast_api:`:

```text
fast_api:cov_sysmon=off
fast_api:cov_sysmon=on
fast_api:xdist_fast_worker_exit=off
fast_api:xdist_fast_worker_exit=on
```

The private coverage 7.17.2 patch selects SysMonitor for line coverage, including
the release's explicit `core=ctrace`, and supports pytest-cov's external
`switch_context()` calls. Each context re-arms only dirty code objects, never a
global `restart_events()`. Single-line functions/lambdas use PY_START to avoid
Python 3.13's RESUME/LINE re-arming quirk. Stop flushes preserve activity; resume
restores only interrupted frames/resumable code while clearing other code caches.
Branch coverage, automatic `dynamic_context=test_function`, plugins and
greenlet/eventlet/gevent retain CTracer; timid mode retains PyTracer. FastAPI's
line-mode controller and workers attest an active SysMonitor on / CTracer off.
Receipts include `cov_sysmon`, `core_sha256`, `sysmon_sha256`, `tracer_class`.

Fast worker exit waits for the controller's closed channel, runs Python atexit
callbacks and flushes stdout/stderr, then calls native `nt._exit` / `posix._exit`.
It never invokes coverage's wrapped `os._exit`, which could save shards after
combine. An acknowledgment failure warns and uses normal finalization;
callback/flush failures propagate without reporting raw success. Missing native
exit also warns and keeps normal finalization. Only worker interpreter
finalization (including remaining module destructors) is skipped, not pytest
teardown or exit callbacks; `off` restores ordinary Py_FinalizeEx behavior.
Receipts attest `xdist_fast_worker_exit`, `xdist_remote_path`,
`xdist_remote_sha256`, and `pytest_cov_plugin_variant/path/sha256`.

Prep versions stay Windows 13 / Mac 11; cached prep uploads the new patch files
individually. Python selection, complete test workload, coverage contexts,
timing boundaries and CSV keys are unchanged. Deterministic context/line parity
and shutdown regressions run on all three supported Windows ARM64 interpreters;
native Mac and full Lab performance remain for the DUT run, not inferred from
these correctness fixtures.

## Notes

- Both platforms expose a `python_version` dropdown: **3.13.17 (default)**,
  **3.12.10**, **3.14.10** or **3.15.2**. Use `fast_api:python_version=3.12.10` or
  `mac_fast_api:python_version=3.12.10` to retain the previous runtime.
  Prep versions remain Windows 13 / macOS 11. Version 3.12.10 retains `.venv`
  and `fast_api13` / `mac_fast_api11`; version 3.13.17 uses `.venv-3.13.17`
  and `fast_api13_py3_13_17` / `mac_fast_api11_py3_13_17`.
  Version 3.14.10 uses `.venv-3.14.10` and
  `fast_api13_py3_14_10` / `mac_fast_api11_py3_14_10`. Version 3.15.2 uses
  `.venv-3.15.2` and `fast_api13_py3_15_2` / `mac_fast_api11_py3_15_2`.
  Existing environments do not re-prep just because another version is supported;
  a missing environment prepares once automatically without manual cleanup.
  Windows volume-specific markers append `_drive_v2_<DRIVE>_<VOL>` after the
  version suffix, with the matching `.ready` receipt inside the selected venv.
  Selecting a missing version prepares only that version; switching back reuses
  its existing marker/venv without manual cleanup or overwriting the other venv.
  Dev Drive runtimes remain `python-<version>-arm` on ARM64 (without `-arm`
  on x64), and the sibling protobuf cache separates `cp312` / `cp313` / `cp314` / `cp315`.
  Stale pyenv version catalogs are refreshed only when the target is missing;
  existing shared Python installations are preserved.
- All existing optimization defaults remain unchanged for each Python version.
  In particular, keep `proactor_wakeup=iocp` for repeated fast runs to avoid the
  stock loopback-TCP wakeup's ephemeral-port pressure. `realpath_variant=exact`
  and IOCP support all four versions. The 3.14 realpath
  patch reuses byte-identical 3.13 ntpath source with its own code hash; IOCP
  uses a separate 3.14 patch preserving its policy/shield changes. Separate
  3.15 patches preserve positional-only realpath and `ALL_BUT_LAST` semantics,
  plus upstream asyncio context and socket-error changes.
  The experimental `platform_nowmi` switch has been removed.
- For HOBL on Windows, set `workload_drive = devdrive` in `[fast_api]` to require one existing fixed Dev Drive with a drive letter, use a letter such as `E:` for a specific workload volume, or omit it to keep the default paths.
- The PEP 517 build spins up its own isolated environment. On a proxied corporate network,
  set `$env:UV_DEFAULT_INDEX` (uv) and `$env:PIP_INDEX_URL` (pip) to your approved PyPI mirror.
  Prep exports its selected pip index to isolated build subprocesses too, including
  the locked PyYAML 6.0.3 source build on 3.15; dependency hashes remain required.
- HOBL default: 5 loops (each loop = build + test). Works on x64 and ARM64.
- On both Windows and macOS, `workers` defaults to `auto`: pytest-xdist chooses the worker count.
  To override it, set `fast_api:workers` (Windows) or `mac_fast_api:workers` (macOS)
  to a positive integer for a fixed count or `0` to run serially.
- For serial runs, use `pytest -n 0 --dist no` with the same coverage options and test paths.
