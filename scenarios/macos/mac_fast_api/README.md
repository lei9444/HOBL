# macOS FastAPI comparisons

`mac_fast_api:cpu_only=on` runs the same portable stdlib CPU probe as
`fast_api:cpu_only=on` on Windows. The default is `off`, independent of
`opt_profile`; Python selection and preparation markers are unchanged. CPU mode
verifies the chosen runtime but skips uv build, pytest, test-package imports and
coverage overlays. It measures one worker for 360 units, then `workers` processes
sharing 7,200 units (`auto` = `os.cpu_count()`, `0`/`1` = one); non-divisible totals
are rounded per worker and the actual total is reported.

Workers import and warm up five units before the READY/GO barrier. Timed worker
work is only dictionary dispatch, AST parse/compile, JSON and zlib in memory:
no file/network I/O and no process startup. Parent wall includes the small pipe
coordination overhead; worker CPU/wall and min/max spread are also reported.
The OS schedules the processes; this does not pin a performance core.
The JSON includes a 1-core component breakdown and full `sys.version`.

CPU results use the normal `mac_fast_api_results.csv` path with the same CPU
metric keys as Windows, `mac_fast_api_cpu_probe.json` for details, and a separate
`mac_fast_api_cpu_time.trace`. `scenario_runtime` is the rounded sum of 1-core
and all-core wall times. Selected-loop tracing still brackets the probe and
retains outputs; trace setup/warmup are not included in the measured CPU windows.
`cpu_only=off` preserves the original build/test CSV keys and timeline. No
re-prep is needed for an existing selected venv. See the Windows README's
CPU-only section for the exact shared metric list and standalone CLI.

`opt_profile` is a symmetric master dropdown: `custom` (default) preserves
individual settings; `all` enables `cov_variant=combined` and all fifteen shared
preset switches; `windows_only` and `stock` use `cov_variant=stock` and all fifteen switches
`off` on macOS. Non-`custom` presets override valid individual selections for the
run, without changing their saved values. `hobl.log` lists the profile and every
effective switch.
`python_mimalloc` is a separate default-off opt-in, independent of all presets;
even `opt_profile=all` leaves it off unless explicitly selected.

To isolate Windows-only gains, select `mac_fast_api:opt_profile=windows_only`
and `fast_api:opt_profile=windows_only`: Mac is stock, while Windows enables only
`cov_winabs`, `realpath_variant`, `proactor_wakeup`, `win_nt_finalpath` and
`protobuf_upb`, `pytest_parallel_rmrf`, `win_fast_platform`, `win_lazy_mimetypes`,
`win_timeout_watchdog`, `win_venv_symlink` and `win_direct_git`.
Keep Python, worker count and loops fixed. No re-prep is needed;
the host resolves existing runner arguments, with no workload/script changes.

The symmetric `python_version` dropdown selects **3.13.17 (default)**,
**3.12.10**, **3.14.10** or **3.15.2**, using `mac_fast_api:python_version=3.12.10` (Windows:
`fast_api:python_version=3.12.10`). Prep version stays 11: 3.12.10 preserves
the existing `.venv` and `mac_fast_api11` marker, while 3.13.17 uses
`.venv-3.13.17` and `mac_fast_api11_py3_13_17`. Version 3.14.10 uses
`.venv-3.14.10` and `mac_fast_api11_py3_14_10`; 3.15.2 uses
`.venv-3.15.2` and `mac_fast_api11_py3_15_2`. Existing
markers and environments remain untouched. Missing versions prepare
automatically; switching back reuses existing prep without manual cleanup or
rebuilding the other version's venv. Trace recovery uses the selected venv.
Both scripts accept `--python-version 3.12.10|3.13.17|3.14.10|3.15.2`; for the runner this
option follows `WORKERS LOOP_NUM` like the other named flags.

`mac_fast_api:python_jit=off|on` defaults to **off**, independently of
`opt_profile`, for both Build/Test and CPU-only runs. `on` requires 3.14.10 or
3.15.2 with a JIT-enabled build. For example:

```text
mac_fast_api:python_version=3.15.2 mac_fast_api:python_jit=on
```

The runner accepts `--python-jit off|on`, explicitly exports `PYTHON_JIT=0|1`
after loading the shell profile, and fails if the actual runtime cannot honor
the selection. Pytest controllers/workers and CPU workers also check their
actual enabled state. Receipts and CSVs record `python_jit` and
`python_jit_enabled`; enabled does not imply a performance gain under monitoring.
CPU workers clean other `PYTHON*` variables and use `-s -P -B` because `-I`
ignores `PYTHON_JIT`; untimed parent/overlay helpers stay isolated.

Only when 3.15.2 is missing, prep installs Homebrew `llvm@21` and builds Python
with `--enable-experimental-jit=yes-off`. Existing pyenv versions are preserved;
3.12/3.13/3.14 installation behavior is unchanged. Existing non-JIT builds fail
clearly if JIT-on is requested, rather than silently running without it.
The 3.15 JIT build receives a verified Python >= 3.11 executable through
`PYTHON_FOR_REGEN`, never a pyenv shim for an inactive version. Prep prefers
installed 3.14.10/3.13.17/3.12.10, then other pyenv versions and system/Homebrew
Python; if none qualifies, it installs 3.13.17 without changing pyenv global.
It also passes the verified LLVM prefix through `LLVM_TOOLS_INSTALL_DIR` and
exports the existing `SDKROOT` or the SDK selected by `xcrun`, supporting full
Xcode installations as well as Command Line Tools. These settings are scoped
to the missing 3.15.2 build; resolved paths are logged. Prep versions stay unchanged.
Prep exports its selected `PIP_INDEX_URL` into PEP 517 build isolation, including
the locked PyYAML 6.0.3 source build on 3.15, retaining required dependency hashes.

`mac_fast_api` defaults to `cov_variant=combined` and enables the same fifteen
cross-platform switches as Windows `fast_api`, each independently `on|off`:

- `cov_numbits`
- `cov_sqlite_keepopen`
- `xdist_parallel_start`
- `xdist_early_exit`
- `cov_buffered_lines`
- `xdist_no_dup_cov`
- `cov_sysmon`
- `xdist_fast_worker_exit`
- `cov_bulk_combine`
- `pytest_no_double_gc`
- `pytest_fast_ctrl_exit`
- `anyio_thread_cache`
- `collect_stat_cache`
- `xdist_fast_loadgroup`
- `xdist_file_dispatch`

`xdist_fast_loadgroup` optimizes `xdist/scheduler/loadscope.py` with O(1)
`nodeid -> index` lookups, O(1) per-worker pending counts, and clean
uncompleted-scope requeue in `remove_node()`, while preserving exact stock
1-by-1 scheduling (`low_water = 2`), work-distribution order, `@xdist_group`
atomicity, and crash recovery. `xdist_file_dispatch` replaces N-way worker
upfront collection with controller filesystem discovery, `@xdist_group`/alias
bundling, direct-file worker collection with preserved `conftest.py` visibility,
and slow-unit depth-1 dispatch with pre-splitting (`<= 12` slow-hinted items)
and time-adaptive sub-file splitting (`>= 0.25s` 1-by-1, `0.08s..0.25s` chunks
of 4) onto idle workers, falling back to stock xdist for unsupported flags/modes.
`win_direct_git` is Windows-only and is not added to macOS.

`anyio_thread_cache` leases idle daemon OS threads to portal and asyncio-worker
jobs with fresh context variables, original AnyIO cancellation/queue semantics,
per-job names and cleared event-loop references. Idle threads exit after ten
seconds; forked children discard the inherited cache. Thread identity reuse is
intentional; applications relying on fresh-thread `threading.local` values
should leave this experiment off. `collect_stat_cache` limits bounded pytest
path caches to collection and clears them in `finally`; runtime-created
packages remain visible. Coverage avoids disabled debug filesystem walks and
reuses static interpreter paths/unchanged matchers, re-evaluating dynamic
source packages and user paths. Both switches default on under `custom`/`all`
and off under `stock`/`windows_only`. CPU-only mode skips these overlays.
Windows-only watchdog, launcher-symlink and Defender changes are not applied
on macOS: its signal timeout mechanism and native launcher are unchanged.

`python_mimalloc` defaults **off** across Windows, WSL and macOS. Explicitly set
`mac_fast_api:python_mimalloc=on` (Windows: `fast_api:python_mimalloc=on`) to
opt in, independently of `opt_profile`; `all` never enables it and
`stock`/`windows_only` preserve an explicit selection. Only timed pytest
receives `PYTHONMALLOC=mimalloc`, inherited by workers and test subprocesses.
Prep probes the chosen interpreter without `-I`/`-E`; Python 3.12 and unsupported
builds log effective `off` and pytest uses `PYTHONMALLOC=default`.
Build and overlay preparation/finalization keep their environment unchanged;
a shell subshell scopes the pytest override. Receipts and CSV report requested
and effective mode, plus controller/worker observed environment. CPU-only mode
does not use this pytest control. Compare effective selections, not just defaults.
The Windows no-WMI and lazy MIME-registry helpers are not uploaded or enabled
on macOS.

`cov_bulk_combine` reads coverage shards once and merges contexts/line bitmaps
or arcs in memory, ingesting collocated worker data incrementally and publishing
one SQLite transaction. Source shards survive until the transaction commits;
bad shards warn and remain available. Append data, aliases and source tracers
are preserved. Line-bit writes are sorted by `(file_id, context_id)` to improve
the index's locality for report reads. The combiner is released at session finish, including failures.
`pytest_no_double_gc` keeps the full unconfigure collection and uses generation
0 at final cleanup; early abort still uses full GC and reports unraisable errors.
`pytest_fast_ctrl_exit` runs exit handlers and flushes streams after coverage
reporting, then skips interpreter finalization through native exit. Debugging,
profiling and workers retain normal exit. Errors still fail the process.
These packages are staged only when selected and source-attested in receipts;
CPU-only mode skips them. `pytest_parallel_rmrf` is native-Windows-only.

For an A/B comparison, keep the build/test workload, coverage, worker count,
loops and tracing fixed and change only the selected switch, for example
`mac_fast_api:xdist_no_dup_cov=off` versus `mac_fast_api:xdist_no_dup_cov=on`.
Use the corresponding `fast_api:` parameters on Windows. Report the Windows-only
settings separately: `cov_winabs`, `realpath_variant`, `proactor_wakeup` and
`win_nt_finalpath` are not macOS options and their helpers are not uploaded.
For a stock coverage/xdist baseline, use `cov_variant=stock` and all fifteen preset
switches `off`; `cov_variant=stock` alone does not disable the independent switches.
Also keep the standalone allocator selection `python_mimalloc=off`.

The runner accepts `WORKERS LOOP_NUM COV_VARIANT [TRACE_DIR TRACE_TOKEN]` and
legacy `WORKERS LOOP_NUM /trace/dir TOKEN [COV_VARIANT]`. Named options such as
`--cov-numbits off` can appear after `WORKERS LOOP_NUM`, before or after the
optional trace pair. Omitted switches default to `on`; each value must be
exactly `on` or `off`. No empty-quote placeholders are needed.

Prep versions remain macOS 11 / Windows 13. Updating the host refreshes individual
runner/patch files without replacing an existing prepared venv; no re-prep is
required for these switches. The shared helper's CLI defaults remain `off`;
the macOS runner explicitly forwards its selections to preparation and
finalization. Overlays are private, source-attested and precompiled outside
measured Build/Test. Timed `uv build`, pytest coverage/context arguments, output
paths and metric keys are unchanged.

`cov_sysmon` uses source-attested coverage SysMonitor with per-test contexts,
dirty-code-only re-arming, Python 3.13 single-line lambda handling and
pause/resume preservation. Unsupported branch/automatic dynamic-context/plugin/
greenlet configurations retain CTracer; timid retains PyTracer. The scenario
attests active SysMonitor on / CTracer off in the actual controller and workers.

`xdist_fast_worker_exit` waits for controller channel closure, runs atexit
callbacks and flushes streams, then uses native `posix._exit` (Windows:
`nt._exit`) without coverage's patched `os._exit`. It skips worker interpreter
finalization/module destructors, not pytest teardown. Failed acknowledgments
warn and use normal finalization; callback/flush errors remain errors.
`xdist_early_exit` now signals after coverage combine and before report, with
idempotent final joining; `xdist_no_dup_cov` also defers pytest-cov's premature
worker constructor start so DistWorker is the sole collector. All are independent.
Compare `mac_fast_api:cov_sysmon=off/on` and
`mac_fast_api:xdist_fast_worker_exit=off/on` with the same Windows selections.

No native macOS execution was performed for this change. Host/RPC and POSIX
shell fixtures plus real coverage/xdist subprocess tests on Windows ARM64
validate the wiring and shared logic, including mocked macOS preparation and
finalization. Confirm full FastAPI wall-clock results on the Mac DUT, separating
cold runs from repeated loops; fixture results do not establish a speedup.
