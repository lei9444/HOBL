# macOS FastAPI comparisons

`opt_profile` is a symmetric master dropdown: `custom` (default) preserves
individual settings; `all` enables `cov_variant=combined` and all eight shared
switches; `windows_only` and `stock` use `cov_variant=stock` and all eight switches
`off` on macOS. Non-`custom` presets override valid individual selections for the
run, without changing their saved values. `hobl.log` lists the profile and every
effective switch.

To isolate Windows-only gains, select `mac_fast_api:opt_profile=windows_only`
and `fast_api:opt_profile=windows_only`: Mac is stock, while Windows enables only
`cov_winabs`, `realpath_variant`, `proactor_wakeup`, `win_nt_finalpath` and
`protobuf_upb`. Keep Python, worker count and loops fixed. No re-prep is needed;
the host resolves existing runner arguments, with no workload/script changes.

The symmetric `python_version` dropdown selects **3.13.17 (default)** or
**3.12.10**, using `mac_fast_api:python_version=3.12.10` (Windows:
`fast_api:python_version=3.12.10`). Prep version stays 11: 3.12.10 preserves
the existing `.venv` and `mac_fast_api11` marker, while 3.13.17 uses
`.venv-3.13.17` and `mac_fast_api11_py3_13_17`. Missing versions prepare
automatically; switching back reuses existing prep without manual cleanup or
rebuilding the other version's venv. Trace recovery uses the selected venv.
Both scripts accept `--python-version 3.12.10|3.13.17`; for the runner this
option follows `WORKERS LOOP_NUM` like the other named flags.

`mac_fast_api` defaults to `cov_variant=combined` and enables the same eight
cross-platform switches as Windows `fast_api`, each independently `on|off`:

- `cov_numbits`
- `cov_sqlite_keepopen`
- `xdist_parallel_start`
- `xdist_early_exit`
- `cov_buffered_lines`
- `xdist_no_dup_cov`
- `cov_sysmon`
- `xdist_fast_worker_exit`

For an A/B comparison, keep the build/test workload, coverage, worker count,
loops and tracing fixed and change only the selected switch, for example
`mac_fast_api:xdist_no_dup_cov=off` versus `mac_fast_api:xdist_no_dup_cov=on`.
Use the corresponding `fast_api:` parameters on Windows. Report the Windows-only
settings separately: `cov_winabs`, `realpath_variant`, `proactor_wakeup` and
`win_nt_finalpath` are not macOS options and their helpers are not uploaded.
For a stock coverage/xdist baseline, use `cov_variant=stock` and all eight switches
`off`; `cov_variant=stock` alone does not disable the independent switches.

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
