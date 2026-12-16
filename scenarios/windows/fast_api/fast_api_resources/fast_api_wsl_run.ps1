# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
#Requires -Version 7.0
param(
    [Parameter(Mandatory)][string]$startTime,
    [ValidatePattern('\A(?:auto|[0-9]+)\z')][string]$Workers = 'auto',
    [ValidateRange(1, 2147483647)][int]$LoopNum = 1,
    [ValidateSet('3.12.10', '3.13.17', '3.14.10', '3.15.2')][string]$PythonVersion = '3.13.17',
    [ValidatePattern('\A(?:[A-Za-z0-9][A-Za-z0-9._-]{0,63})?\z')][string]$Distro = '',
    [Parameter(Mandatory)][ValidatePattern('\Afast_api13_wsl[A-Za-z0-9._-]*\.ready\z')][string]$PrepReceipt,
    [ValidateSet('off', 'on')][string]$CpuOnly = 'off',
    [ValidateSet('stock', 'reuse', 'combined')][string]$CovVariant = 'combined',
    [ValidateSet('off', 'on')][string]$CovNumbits = 'on',
    [ValidateSet('off', 'on')][string]$CovSqliteKeepopen = 'on',
    [ValidateSet('off', 'on')][string]$XdistParallelStart = 'on',
    [ValidateSet('off', 'on')][string]$XdistEarlyExit = 'on',
    [ValidateSet('off', 'on')][string]$CovBufferedLines = 'on',
    [ValidateSet('off', 'on')][string]$XdistNoDupCov = 'on',
    [ValidateSet('off', 'on')][string]$CovSysmon = 'on',
    [ValidateSet('off', 'on')][string]$XdistFastWorkerExit = 'on',
    [ValidateSet('off', 'on')][string]$CovBulkCombine = 'on',
    [ValidateSet('off', 'on')][string]$PytestNoDoubleGc = 'on',
    [ValidateSet('off', 'on')][string]$PytestFastCtrlExit = 'on',
    [ValidateSet('off', 'on')][string]$PythonMimalloc = 'off',
    [ValidateSet('off', 'on')][string]$AnyioThreadCache = 'on',
    [ValidateSet('off', 'on')][string]$CollectStatCache = 'on',
    [ValidateSet('off', 'on')][string]$XdistFastLoadgroup = 'on',
    [ValidateSet('off', 'on')][string]$XdistFileDispatch = 'on',
    [ValidateSet('off', 'on')][string]$SocketserverWakeup = 'off',
    [ValidateSet('off', 'on')][string]$XdistSlowInterleave = 'off',
    [string]$TraceConfig = ''
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\fast_api_wsl.ps1"
$scriptDrive = Split-Path -Qualifier $PSScriptRoot
$logDir = "$scriptDrive\hobl_data"
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$selectedTrace = $null
if ($TraceConfig) {
    . "$PSScriptRoot\fast_api_trace.ps1"
    $selectedTrace = Read-HoblTraceConfig $TraceConfig
}
if (-not ('HoblWslPhases' -as [type])) {
    Add-Type @'
using System.Diagnostics.Tracing;
[EventSource(Name = "HOBL-Scenario-Phases", Guid = "9f0f6e2e-8d06-4d2f-b8f5-6f1f2d5a1c01")]
public sealed class HoblWslPhases : EventSource {
    public static readonly HoblWslPhases Log = new HoblWslPhases();
    [Event(1, Level = EventLevel.Informational)]
    public void Phase(string marker, string scenario) { WriteEvent(1, marker, scenario); }
}
'@
}
$context = Get-HoblWsl $Distro
$null = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '--exec', 'true')
Send-HoblWslTools $context $PSScriptRoot
$token = [guid]::NewGuid().ToString('N')
$results = "loop-$LoopNum-$token"
$runLog = Join-Path $logDir 'fast_api_run.log'
"WSL2 distro=$($context.Distro) user=$($context.User) root=$($context.Root)" | Set-Content -LiteralPath $runLog
$arguments = @('-d', $context.Distro, '-u', $context.User, '--exec', 'bash', "$($context.Root)/cov_tools/fast_api_wsl_run.sh",
    '--root', $context.Root, '--python-version', $PythonVersion, '--receipt', $PrepReceipt,
    '--results', $results, '--workers', $Workers, '--loop', "$LoopNum", '--cpu-only', $CpuOnly,
    '--cov-variant', $CovVariant, '--start-time', $startTime, '--distro', $context.Distro,
    '--cov-numbits', $CovNumbits, '--cov-sqlite-keepopen', $CovSqliteKeepopen,
    '--xdist-parallel-start', $XdistParallelStart, '--xdist-early-exit', $XdistEarlyExit,
    '--cov-buffered-lines', $CovBufferedLines, '--xdist-no-dup-cov', $XdistNoDupCov,
    '--cov-sysmon', $CovSysmon, '--xdist-fast-worker-exit', $XdistFastWorkerExit,
    '--cov-bulk-combine', $CovBulkCombine, '--pytest-no-double-gc', $PytestNoDoubleGc,
    '--pytest-fast-ctrl-exit', $PytestFastCtrlExit, '--python-mimalloc', $PythonMimalloc,
    '--anyio-thread-cache', $AnyioThreadCache, '--collect-stat-cache', $CollectStatCache,
    '--xdist-fast-loadgroup', $XdistFastLoadgroup, '--xdist-file-dispatch', $XdistFileDispatch,
    '--socketserver-wakeup', $SocketserverWakeup, '--xdist-slow-interleave', $XdistSlowInterleave)
$state = @{ Started = $false; Stopped = $false; ExitCode = 1 }
$callback = {
    param($line, $process)
    if ($line -eq 'HOBL_TRACE_START') {
        if ($state.Started) { throw " ERROR - Duplicate WSL trace start." }
        if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Start }
        $state.Started = $true
    } elseif ($line -eq 'HOBL_TRACE_STOP') {
        if (-not $state.Started -or $state.Stopped) { throw " ERROR - Unexpected WSL trace stop." }
        if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Stop }
        $state.Stopped = $true
    } elseif ($line -match '^HOBL_(phase\.run_(?:build|test)\.(?:start|end))$') {
        [HoblWslPhases]::Log.Phase($Matches[1], 'fast_api')
    } else {
        $line | Tee-Object -FilePath $runLog -Append | Write-Host
        return
    }
    $process.StandardInput.WriteLine('GO')
    $process.StandardInput.Flush()
}
$archive = Join-Path $logDir "$results.tar"
$extract = Join-Path $logDir $results
$workloadError = $null
try {
    $result = Invoke-HoblWsl -Arguments $arguments -OnLine $callback -AllowFailure -TimeoutSeconds 3600
    $state.ExitCode = $result.ExitCode
    if ($result.ErrorText) { $result.ErrorText | Add-Content -LiteralPath $runLog }
} catch {
    $workloadError = $_
    throw
} finally {
    try {
        if ($state.Started -and -not $state.Stopped -and $selectedTrace) {
            Invoke-HoblTrace -Config $selectedTrace -Action Stop
        }
    } catch {
        if ($workloadError -or $state.ExitCode -ne 0) {
            Write-Warning " ERROR - WSL result collection also failed; preserving workload failure: $_"
        } else { throw }
    } finally {
        try {
            # Only known result basenames are exported; missing outputs on a failed run are retained as missing.
            $export = @'
set -euo pipefail
cd "$1"
files=()
for f in fast_api_build.log fast_api_test.log fast_api_results.csv fast_api_cpu_probe.log fast_api_cpu_probe.json fast_api_cov_receipt.json fast_api_cov_trials.jsonl result_time.trace fast_api_cpu_time.trace fast_api_build_time.log fast_api_test_time.log; do
    if [[ -f $f && ! -L $f ]]; then files+=("$f"); fi
done
tar -cf - "${files[@]}" --files-from /dev/null
'@
            $null = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '-u', $context.User, '--exec',
                'bash', '-c', $export, 'hobl-export', "$($context.Root)/results/$results") -OutputFile $archive
            New-Item -ItemType Directory -Path $extract -ErrorAction Stop | Out-Null
            & (Get-Command tar.exe -ErrorAction Stop).Source -xf $archive -C $extract
            if ($LASTEXITCODE -ne 0) { throw " ERROR - Could not extract WSL results." }
            foreach ($file in Get-ChildItem -LiteralPath $extract -File) {
                $destination = Join-Path $logDir $file.Name
                if ($file.Extension -eq '.trace' -and (Test-Path -LiteralPath $destination)) {
                    Get-Content -LiteralPath $file.FullName | Select-Object -Skip 1 | Add-Content -LiteralPath $destination
                } elseif ($file.Extension -eq '.jsonl') {
                    Get-Content -LiteralPath $file.FullName | Add-Content -LiteralPath $destination
                } else { Copy-Item -LiteralPath $file.FullName -Destination $destination -Force }
                if ($selectedTrace) { Copy-Item -LiteralPath $destination -Destination $selectedTrace.Directory -Force }
            }
            if ($selectedTrace) { Copy-Item -LiteralPath $runLog -Destination $selectedTrace.Directory -Force }
        } finally {
            if (Test-Path -LiteralPath $archive) { Remove-Item -LiteralPath $archive -Force }
            if (Test-Path -LiteralPath $extract) { Remove-Item -LiteralPath $extract -Recurse -Force }
        }
    }
}
if ($state.ExitCode -ne 0) {
    Write-Host " ERROR - WSL workload failed ($($state.ExitCode)); see $logDir"
    exit $state.ExitCode
}
