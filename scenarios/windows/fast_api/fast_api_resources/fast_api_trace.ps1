# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

param(
    [ValidateSet('Start', 'Stop', 'Abort')][string]$Action,
    [string]$TraceConfig
)

function Read-HoblTraceConfig {
    param([string]$Encoded)
    $config = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($Encoded)) | ConvertFrom-Json -ErrorAction Stop
    if ($config.Instance -notmatch '^HoblFastApi_[0-9a-f]{32}$' -or
        -not [IO.Path]::IsPathFullyQualified($config.Directory) -or
        -not [IO.Path]::IsPathFullyQualified($config.Output) -or
        -not $config.Profiles.Count -or $config.FileMode -isnot [bool]) {
        throw " ERROR - Invalid selected-loop trace configuration."
    }
    return $config
}

function Invoke-HoblWpr {
    param([string[]]$Arguments, [string]$LogPath)
    $wpr = (Get-Command wpr.exe -ErrorAction Stop).Source
    $info = [Diagnostics.ProcessStartInfo]::new($wpr)
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($argument in $Arguments) { $info.ArgumentList.Add($argument) }
    Add-Content -LiteralPath $LogPath -Value ("$wpr " + ($Arguments -join ' ')) -ErrorAction Stop
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw " ERROR - WPR process did not start." }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $timeout = if ($Arguments[0] -eq '-stop') { 600000 } else { 120000 }
        if (-not $process.WaitForExit($timeout)) {
            $process.Kill()
            $process.WaitForExit()
            throw " ERROR - WPR $($Arguments[0]) timed out; terminating only its command process."
        }
        $output = $stdout.GetAwaiter().GetResult() + $stderr.GetAwaiter().GetResult()
        Add-Content -LiteralPath $LogPath -Value $output -ErrorAction Stop
        if ($process.ExitCode -ne 0) {
            throw " ERROR - WPR $($Arguments[0]) failed ($($process.ExitCode)): $output"
        }
    } finally {
        $process.Dispose()
    }
}

function Invoke-HoblTrace {
    param($Config, [ValidateSet('Start', 'Stop', 'Abort')][string]$Action)
    New-Item -ItemType Directory -Path $Config.Directory -Force -ErrorAction Stop | Out-Null
    $statePath = Join-Path $Config.Directory 'trace_state.txt'
    $wprLog = Join-Path $Config.Directory 'wpr.log'
    $etlPath = Join-Path $Config.Directory 'fast_api.etl'
    $instanceArgs = @('-instancename', $Config.Instance)
    # RPC timeout recovery and the runner share one controller, including a pre-start abort fence.
    $mutex = [Threading.Mutex]::new($false, "Global\$($Config.Instance)")
    $locked = $false
    try {
        try {
            $locked = $mutex.WaitOne([TimeSpan]::FromSeconds(180))
        } catch [Threading.AbandonedMutexException] {
            $locked = $true
            Write-Warning "Recovering abandoned FastAPI trace controller: $($Config.Instance)"
        }
        if (-not $locked) { throw " ERROR - Timed out waiting for trace controller $($Config.Instance); inspect $wprLog." }
        $state = if (Test-Path -LiteralPath $statePath) { Get-Content -LiteralPath $statePath -Raw -ErrorAction Stop } else { '' }
        $state = $state.Trim()
        if ($Action -eq 'Start') {
            if ($state) { throw " ERROR - Refusing to start a closed or previously used trace ($state): $($Config.Instance)" }
            Set-Content -LiteralPath $statePath -Value 'Starting' -ErrorAction Stop
            $arguments = @()
            foreach ($profile in $Config.Profiles) { $arguments += @('-start', $profile) }
            if ($Config.FileMode) { $arguments += '-filemode' }
            try {
                Invoke-HoblWpr -Arguments ($arguments + $instanceArgs) -LogPath $wprLog
                Set-Content -LiteralPath $statePath -Value 'Recording' -ErrorAction Stop
            } catch {
                $startError = $_
                try {
                    Invoke-HoblWpr -Arguments (@('-cancel') + $instanceArgs) -LogPath $wprLog
                    Set-Content -LiteralPath $statePath -Value 'Failed' -ErrorAction Stop
                } catch {
                    Set-Content -LiteralPath $statePath -Value 'CleanupFailed' -ErrorAction Stop
                    throw " ERROR - Trace start failed: $startError; named-instance cleanup also failed: $_"
                }
                throw $startError
            }
            return
        }
        if ($state -eq 'Stopped' -or ($Action -eq 'Abort' -and $state -in @('Aborted', 'Failed'))) { return }
        if (-not $state -and $Action -eq 'Abort') {
            Set-Content -LiteralPath $statePath -Value 'Aborted' -ErrorAction Stop
            return
        }
        if ($state -notin @('Starting', 'Recording', 'CleanupFailed')) {
            throw " ERROR - Trace is not recording ($state): $($Config.Instance)"
        }
        try {
            Invoke-HoblWpr -Arguments (@('-stop', $etlPath, '-compress', '-skipPdbGen') + $instanceArgs) -LogPath $wprLog
            if (-not (Test-Path -LiteralPath $etlPath -PathType Leaf)) {
                throw " ERROR - WPR did not save the selected-loop ETL at $etlPath."
            }
            # NGEN PDB sidecars can exceed MAX_PATH after copying to the results share.
            $pdbSidecar = "$etlPath.NGENPDB"
            if (Test-Path -LiteralPath $pdbSidecar) {
                Remove-Item -LiteralPath $pdbSidecar -Recurse -Force -ErrorAction Stop
            }
            $nextState = if ($Action -eq 'Abort') { 'Aborted' } else { 'Stopped' }
            Set-Content -LiteralPath $statePath -Value $nextState -ErrorAction Stop
        } catch {
            $stopError = $_
            try {
                Invoke-HoblWpr -Arguments (@('-cancel') + $instanceArgs) -LogPath $wprLog
                Set-Content -LiteralPath $statePath -Value 'Failed' -ErrorAction Stop
            } catch {
                Set-Content -LiteralPath $statePath -Value 'CleanupFailed' -ErrorAction Stop
                throw " ERROR - Trace save failed: $stopError; named-instance cleanup also failed: $_"
            }
            throw $stopError
        }
        # Existing tool reports consume this alias; it contains the selected interval, not all loops.
        Copy-Item -LiteralPath $etlPath -Destination $Config.Output -Force -ErrorAction Stop
    } finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

if ($Action) {
    Invoke-HoblTrace -Config (Read-HoblTraceConfig $TraceConfig) -Action $Action
}
