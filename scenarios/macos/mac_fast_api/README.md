# macOS FastAPI comparisons

`mac_fast_api` defaults to `cov_variant=combined` and enables the same six
cross-platform switches as Windows `fast_api`, each independently `on|off`:

- `cov_numbits`
- `cov_sqlite_keepopen`
- `xdist_parallel_start`
- `xdist_early_exit`
- `cov_buffered_lines`
- `xdist_no_dup_cov`

For an A/B comparison, keep the build/test workload, coverage, worker count,
loops and tracing fixed and change only the selected switch, for example
`mac_fast_api:xdist_no_dup_cov=off` versus `mac_fast_api:xdist_no_dup_cov=on`.
Use the corresponding `fast_api:` parameters on Windows. Report the Windows-only
settings separately: `cov_winabs`, `realpath_variant`, `proactor_wakeup` and
`win_nt_finalpath` are not macOS options and their helpers are not uploaded.
For a stock coverage/xdist baseline, use `cov_variant=stock` and all six switches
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

No native macOS execution was performed for this change. Host/RPC and POSIX
shell fixtures plus real coverage/xdist subprocess tests on Windows ARM64
validate the wiring and shared logic, including mocked macOS preparation and
finalization. Confirm full FastAPI wall-clock results on the Mac DUT, separating
cold runs from repeated loops; fixture results do not establish a speedup.
