# Open-Source Utilities

This directory contains open-source tools distributed under the MIT license.
The `LICENSE.txt` file in this directory contains the full license text.

You may use and redistribute these tools in accordance with their license terms.

## Opt-in Windows PPM tuning

The `ppm_tune` tool ports the interface from
[microsoft/HOBL#255](https://github.com/microsoft/HOBL/pull/255). The global tool
is inactive unless added to `global:tools`; macOS/non-Windows callbacks are no-ops.
Windows FastAPI also exposes scenario-owned tuning, **enabled by default** via
`fast_api:ppm_tune=on`. Its `ppm_cp_min_cores=100`, `ppm_epp=0`,
`ppm_sched_policy=2` and `ppm_verify=1` use the same validation, command lifecycle
and PowerShell engine. `ppm_verify=0` skips only post-Apply readback; restoring
original values is always verified before removing recovery state.
`fast_api:ppm_tune=off` skips scenario tuning entirely. If the global tool is
present, FastAPI defers to the tool's `ppm_tune:*` settings rather than applying
twice; disabling scenario tuning does not disable an explicitly enabled tool.
On the existing Lab DUT profile, append:

```text
global:tools=+power_mode global:tools=+ppm_tune power_mode:mode="best performance" ppm_tune:cp_min_cores=100 ppm_tune:epp=0 ppm_tune:sched_policy=2
```

For the CPU probe, also use `fast_api:cpu_only=on fast_api:workers=auto`.
Keep the same DUT profile, Python, compiler/DLL, loops and power mode for the
baseline and tuned run; omit `+ppm_tune` and set `fast_api:ppm_tune=off` for the
untuned FastAPI baseline. This is AC-only tuning:
`cp_min_cores` accepts 0-100 (default 100), `epp` 0-100 (default 0), and
`sched_policy` 0-5 (default 2). Optional overrides default to empty:
`cp_min_cores1` (0-100, overrides `CPMINCORES1`), `epp1` (0-100, overrides
`PERFEPP1`), `boost_policy` (0-100, sets `PERFBOOSTPOL`),
`hetero_containment` (0=Disabled, 1=Enabled, sets `HETEROCONTAINMENTPOLICY`),
`min_state` (0-100, sets `PROCTHROTTLEMIN` and `PROCTHROTTLEMIN1`/`2` unless
`min_state1`/`min_state2` override), `min_state1` (0-100, independent `PROCTHROTTLEMIN1`
override), and `min_state2` (0-100, independent `PROCTHROTTLEMIN2`
override). Values are read at `initCallback`, after CLI
overrides, and applied at `testBeginCallback`, after power-mode initialization.
No default global tools, measured commands or prep versions change. FastAPI's
scenario-owned Apply runs after base scenario setup and power-mode initialization;
Restore runs before base teardown and result collection, including failure paths.

Before any writes, the script independently captures supported settings on the
active scheme and Best Performance overlay. Missing settings are skipped on
each scheme separately; query/parse/write/verification failures are explicit.
Restore uses each target's own original AC values, verifies them, then removes
the backup. Test-end and cleanup are idempotent; a partial/failed Apply or Restore
retains recovery state for retry.

Diagnostics live in `<scriptDrive>\hobl_data\ppm_tune`: `ppm_before.txt`,
`ppm_after.txt`, `ppm_restored.txt`, corresponding `ppm_overlay_*.txt`, and
`parked_*.txt` from read-only `GetSystemCpuSetInformation`. Because HOBL clears
`hobl_data` before tool initialization, authoritative `saved_state.json` is
stored beside the uploaded script in `<dut_exec_path>\ppm_tune_state`, with a
diagnostic copy under `hobl_data\ppm_tune` while tuning is pending. Re-Apply
preserves the original backup byte-for-byte; an interrupted run whose active
scheme changed must be restored before applying again. Operations are serialized
by a state-file lock, not a whole-benchmark power lock: do not run simultaneous
benchmarks or other power-setting writers on the same DUT.

Fresh cleanup can restore persisted state without a preceding Apply. For manual
recovery on the DUT, run the uploaded script with `-Action Restore`. Legacy
data-directory backups and `effectiveOrig` are accepted; **legacy backups do not
contain the overlay's independent originals**, so their old overlay fallback is
restored with an explicit warning. That lost history cannot be reconstructed.
Do not delete `ppm_tune_state` until recovery has succeeded.

Validation uses mocked power-setting writes under both Windows PowerShell 5.1
and PowerShell 7 (`tests\Test-PpmTune.ps1`), plus the live **read-only** CPU-set
probe and `/qh` parser. Python callback tests are in
`tools\tests\test_ppm_tune.py`. No actual local tuning or Lab performance benefit
is implied by those correctness checks.
