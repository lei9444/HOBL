# FastAPI Build & Test Workload

Python developer inner-loop benchmark. It builds the [FastAPI](https://github.com/fastapi/fastapi)
library from source using a PEP 517 build (PDM backend), then runs the project's full test
suite under `coverage`. It measures **build time** and **test time** separately and reports
their sum as the scenario runtime — a proxy for Python package build + test performance.

## What HOBL sets up (from `fast_api_resources/fast_api_prep.ps1`)

- Python 3.12.10 via pyenv (isolated venv)
- Visual Studio 2022 C++ build tools (for native extension builds)
- Git (winget)
- Clones `https://github.com/fastapi/fastapi.git` to `<drive>\fastapi` by default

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
starts from current upstream `main` and adds this profile and documentation only.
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

If that local branch already exists, inspect it rather than resetting it. Do not
switch back to the older `lei9444-fastapi-build-timing` diagnostic branch.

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

When the DUT has the current `fast_api11` prep state and intact dependencies,
`main`'s cached-prep path uploads only `fast_api_run.ps1`, replacing an old
diagnostic runner while preserving the prepared `.venv`. If that prep state is
missing, HOBL runs the normal current prep. This ETL profile does not change
`prep_version` or require manual deletion of prep markers.

Open the resulting ETL in WPA and use **Generic Events**, filtering for
`HOBL-Scenario-Phases` (GUID `9f0f6e2e-8d06-4d2f-b8f5-6f1f2d5a1c01`).
Use the `marker` payload pairs `phase.run_build.start` / `phase.run_build.end`
and `phase.run_test.start` / `phase.run_test.end` to select each loop's Build
and Test intervals and correlate CPU, disk, file, and network activity.
These are outer phase boundaries, not instrumentation of uv's internal build
steps; this branch does not produce the old `build_phases.csv` / `build_phases.json`.

## Notes

- For HOBL runs on Windows, set `workload_drive = E:` in the study profile's `[fast_api]` section to place the checkout, base Python, venv, uv cache and temporary files on that trusted local DUT volume; omit it to keep the default paths.
- The PEP 517 build spins up its own isolated environment. On a proxied corporate network,
  set `$env:UV_DEFAULT_INDEX` (uv) and `$env:PIP_INDEX_URL` (pip) to your approved PyPI mirror.
- HOBL default: 5 loops (each loop = build + test). Works on x64 and ARM64.
- On both Windows and macOS, `workers` defaults to `auto`: pytest-xdist chooses the worker count.
  To override it, set `fast_api:workers` (Windows) or `mac_fast_api:workers` (macOS)
  to a positive integer for a fixed count or `0` to run serially.
- For serial runs, use `pytest -n 0 --dist no` with the same coverage options and test paths.
