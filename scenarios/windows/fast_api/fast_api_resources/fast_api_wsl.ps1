# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

# Shared transport: argv and UTF-8 stdin never pass through cmd.exe or /mnt paths.
function Invoke-HoblWsl {
    param([string[]]$Arguments, [string]$InputText, [string]$OutputFile,
          [scriptblock]$OnLine, [switch]$AllowFailure, [int]$TimeoutSeconds = 7200)
    $wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
    if (-not $wsl) { throw " ERROR - WSL2 is required. Install with: wsl --install Ubuntu-24.04 --web-download" }
    $info = [Diagnostics.ProcessStartInfo]::new($wsl.Source)
    $info.UseShellExecute = $false
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardInputEncoding = [Text.UTF8Encoding]::new($false)
    $info.StandardOutputEncoding = [Text.UTF8Encoding]::new($false)
    $info.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    foreach ($arg in $Arguments) { $info.ArgumentList.Add($arg.Replace("`r`n", "`n")) }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    $stream = $null
    $started = $false
    try {
        if (-not $process.Start()) { throw " ERROR - Could not start WSL." }
        $started = $true
        $process.StandardInput.NewLine = "`n"
        $stderr = $process.StandardError.ReadToEndAsync()
        if ($OutputFile) {
            $stream = [IO.File]::Create($OutputFile)
            $copy = $process.StandardOutput.BaseStream.CopyToAsync($stream)
        } elseif (-not $OnLine) {
            $stdout = $process.StandardOutput.ReadToEndAsync()
        }
        $writeTask = if ($InputText) { $process.StandardInput.WriteAsync($InputText.Replace("`r`n", "`n")) } else { $null }
        if (-not $OnLine) {
            if ($writeTask) { $writeTask.GetAwaiter().GetResult() }
            $process.StandardInput.Close()
        }
        if ($OnLine) {
            $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
            while ($true) {
                $lineTask = $process.StandardOutput.ReadLineAsync()
                do {
                    if ($writeTask -and $writeTask.IsCompleted) {
                        $writeTask.GetAwaiter().GetResult()
                        $process.StandardInput.Close()
                        $writeTask = $null
                    }
                    if ([DateTime]::UtcNow -gt $deadline) { throw " ERROR - WSL output timed out." }
                } until ($lineTask.Wait(100))
                $line = $lineTask.GetAwaiter().GetResult()
                if ($null -eq $line) { break }
                & $OnLine $line $process
            }
        }
        if (-not $process.WaitForExit($TimeoutSeconds * 1000)) { throw " ERROR - WSL command timed out." }
        $errorText = $stderr.GetAwaiter().GetResult().Replace([string][char]0, '')
        $output = ''
        if ($OutputFile) { $copy.GetAwaiter().GetResult() }
        elseif (-not $OnLine) { $output = $stdout.GetAwaiter().GetResult().Replace([string][char]0, '').Trim([char]0xFEFF) }
        if ($process.ExitCode -ne 0 -and -not $AllowFailure) {
            throw " ERROR - WSL command failed ($($process.ExitCode)): $output $errorText"
        }
        if ($errorText) { Write-Warning $errorText }
        return [pscustomobject]@{ Output = $output; ErrorText = $errorText; ExitCode = $process.ExitCode }
    } finally {
        if ($started -and -not $process.HasExited) { $process.Kill($true); $process.WaitForExit() }
        if ($stream) { $stream.Dispose() }
        $process.Dispose()
    }
}

function Select-HoblWslDistro {
    param([string]$Listing, [string]$Distro)
    $rows = foreach ($line in $Listing.Replace([string][char]0, '').Trim([char]0xFEFF) -split "`n") {
        if ($line -match '^\s*(?<Default>\*)?\s*(?<Name>[A-Za-z0-9][A-Za-z0-9._-]{0,63})\s+.+?\s+(?<Version>[12])\s*$') {
            [pscustomobject]@{ Name = $Matches.Name; Version = [int]$Matches.Version; Default = $Matches.Default -eq '*' }
        }
    }
    $selected = @($rows | Where-Object { if ($Distro) { $_.Name -ceq $Distro } else { $_.Default } })
    if ($selected.Count -ne 1 -or $selected[0].Version -ne 2) {
        throw " ERROR - Selected/default distro must be installed as WSL2. Install with: wsl --install Ubuntu-24.04 --web-download ; convert WSL1 with: wsl --set-version <distro> 2"
    }
    return $selected[0].Name
}

function Get-HoblWsl {
    param([string]$Distro)
    $listing = Invoke-HoblWsl -Arguments @('--list', '--verbose') -TimeoutSeconds 60
    $name = Select-HoblWslDistro $listing.Output $Distro
    $defaultUser = (Invoke-HoblWsl -Arguments @('-d', $name, '--exec', 'id', '-un')).Output.Trim()
    if ($defaultUser -cnotmatch '\A[a-z_][a-z0-9_-]{0,63}\z') { throw " ERROR - Unsupported WSL default user: $defaultUser" }
    $runner = if ($defaultUser -eq 'root') { 'hobl' } else { $defaultUser }
    return [pscustomobject]@{ Distro = $name; User = $runner; Root = "/home/$runner/hobl_fast_api" }
}

function Send-HoblWslTools {
    param($Context, [string]$Source)
    $names = @('hobl_cov_lab.py', 'hobl_cpu_probe.py', 'report-reuse.patch', 'coverage-bitmap.patch',
        'coverage-numbits.patch', 'coverage-sqlite-keepopen.patch', 'coverage-buffered-lines.patch',
        'coverage-sysmon-ctx.patch', 'xdist-parallel-start.patch', 'xdist-early-exit.patch',
        'xdist-no-dup-cov.patch', 'xdist-fast-worker-exit.patch', 'pytest-cov-no-dup-worker.patch',
        'pytest-cov-early-exit.patch', 'coverage-bulk-combine.patch', 'pytest-cov-inc-combine.patch',
        'pytest-no-double-gc.patch', 'pytest-fast-ctrl-exit.patch', 'anyio-thread-cache.patch',
        'hobl_thread_cache.py', 'coverage-inorout-fast.patch', 'pytest-collect-stat-cache.patch', 'hobl_collect_cache.py',
        'xdist-fast-loadgroup.patch', 'hobl_xdist_file_dispatch.py', 'xdist-file-dispatch.patch', 'pytest-direct-file-collect.patch',
        'fast_api_wsl_run.sh')
    $script = @'
set -euo pipefail
[[ $(id -u) != 0 ]] || { echo " ERROR - Root workload refused"; exit 1; }
root=$(realpath -e -- "$1")
case "$root" in /mnt/*) echo " ERROR - Windows-mounted workload refused"; exit 1 ;; esac
[[ $(stat -f -c %T "$root") == ext2/ext3 ]] || { echo " ERROR - Native ext4 required"; exit 1; }
mkdir -p -- "$root/cov_tools"
'@ + "`n"
    foreach ($name in $names) {
        $text = [IO.File]::ReadAllText((Join-Path $Source $name)).Replace("`r`n", "`n")
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($text))
        $script += "printf '%s' '$encoded' | base64 -d > '$($Context.Root)/cov_tools/$name'`n"
    }
    $null = Invoke-HoblWsl -Arguments @('-d', $Context.Distro, '-u', $Context.User, '--exec', 'bash', '-s', '--', $Context.Root) -InputText $script
}
