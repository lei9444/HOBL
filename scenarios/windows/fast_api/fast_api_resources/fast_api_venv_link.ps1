# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

function Assert-HoblVenvRegularPath {
    param([string]$Path, [switch]$AllowMissing)
    $full = [IO.Path]::GetFullPath($Path)
    $item = Get-Item -LiteralPath $full -Force -ErrorAction SilentlyContinue
    if (-not $item -and -not $AllowMissing) { throw " ERROR - Venv path missing: $full" }
    for ($current = $full; $current; $current = Split-Path -Parent $current) {
        $entry = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw " ERROR - Venv path must not traverse a reparse point: $current"
        }
    }
    if ($item -and $item.PSIsContainer) { throw " ERROR - Expected a regular venv file: $full" }
}

function Get-HoblVenvBasePython {
    param([string]$Venv, [string]$PythonVersion, [string]$PrivateRuntime)
    $config = Join-Path $Venv 'pyvenv.cfg'
    Assert-HoblVenvRegularPath $config
    $homes = @(Get-Content -LiteralPath $config -ErrorAction Stop | Where-Object { $_ -match '^\s*home\s*=' })
    if ($homes.Count -ne 1) { throw " ERROR - Expected one base Python home in $config" }
    $pythonHome = ($homes[0] -split '=', 2)[1].Trim()
    if ($pythonHome -notmatch '\A[A-Za-z]:[\\/]') { throw " ERROR - Base Python must have an absolute local path." }
    $base = [IO.Path]::GetFullPath((Join-Path $pythonHome 'python.exe'))
    Assert-HoblVenvRegularPath $base
    if ($PrivateRuntime -and $base -ne (Join-Path ([IO.Path]::GetFullPath($PrivateRuntime)) 'python.exe')) {
        throw " ERROR - Venv base does not match the selected private Python runtime: $base"
    }
    return $base
}

function Assert-HoblVenvRecoverableLink {
    param([string]$Launcher, [string]$BasePython)
    Assert-HoblVenvRegularPath $BasePython
    $backup = "$Launcher.launcher.bak"
    Assert-HoblVenvRegularPath $backup
    # Check all ancestors without rejecting the one explicitly validated leaf link.
    Assert-HoblVenvRegularPath (Join-Path (Split-Path -Parent $Launcher) '.hobl-ancestor-check') -AllowMissing
    $item = Get-Item -LiteralPath $Launcher -Force -ErrorAction Stop
    if ($item.PSIsContainer -or $item.LinkType -ne 'SymbolicLink' -or @($item.Target).Count -ne 1) {
        throw " ERROR - Expected a recoverable venv Python symbolic link: $Launcher"
    }
    $target = [string]$item.Target
    if (-not [IO.Path]::IsPathRooted($target)) { $target = Join-Path (Split-Path -Parent $Launcher) $target }
    if ([IO.Path]::GetFullPath($target) -ne [IO.Path]::GetFullPath($BasePython)) {
        throw " ERROR - Venv Python symlink does not target its validated base: $Launcher"
    }
}

function Copy-HoblVenvVerified {
    param([string]$Source, [string]$Destination, [string]$Hash)
    $temporary = "$Destination.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        Assert-HoblVenvRegularPath $Source
        [IO.File]::Copy($Source, $temporary)
        if ((Get-FileHash -LiteralPath $temporary -Algorithm SHA256 -ErrorAction Stop).Hash -ne $Hash) {
            throw " ERROR - Venv launcher backup copy hash mismatch."
        }
        $stream = [IO.File]::Open($temporary, 'Open', 'Write', 'None')
        try { $stream.Flush($true) } finally { $stream.Dispose() }
        [IO.File]::Move($temporary, $Destination)
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force -ErrorAction Stop }
    }
}

function Restore-HoblVenvLauncher {
    param([hashtable]$State)
    if (-not $State.RestoreRequired) { return }
    Assert-HoblVenvRegularPath $State.Backup
    $hash = (Get-FileHash -LiteralPath $State.Backup -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($hash -ne $State.Hash) { throw " ERROR - Venv launcher backup changed; retaining it for recovery." }
    $current = Get-Item -LiteralPath $State.Launcher -Force -ErrorAction SilentlyContinue
    if ($current) {
        if ($current.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            Assert-HoblVenvRecoverableLink $State.Launcher $State.Base
        } else {
            Assert-HoblVenvRegularPath $State.Launcher
            if ((Get-FileHash -LiteralPath $State.Launcher -Algorithm SHA256).Hash -ne $hash) {
                throw " ERROR - Venv launcher was externally modified; refusing to overwrite it."
            }
        }
        Remove-Item -LiteralPath $State.Launcher -Force -ErrorAction Stop
    }
    Copy-HoblVenvVerified $State.Backup $State.Launcher $hash
    if ((Get-FileHash -LiteralPath $State.Launcher -Algorithm SHA256 -ErrorAction Stop).Hash -ne $hash) {
        throw " ERROR - Restored venv launcher hash mismatch; keeping backup."
    }
    Remove-Item -LiteralPath $State.Backup -Force -ErrorAction Stop
    $State.RestoreRequired = $false
    if ($State.ContainsKey('SavedPath')) {
        $env:PATH = $State.SavedPath
        $State.Remove('SavedPath')
    }
    "Restored venv Python launcher (SHA-256: $hash)" | log
}

function Test-HoblVenvProcess {
    param([string]$Python, [string]$Version, [string]$Prefix, [switch]$SingleProcess)
    $info = [Diagnostics.ProcessStartInfo]::new($Python)
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $info.RedirectStandardError = $true
    foreach ($arg in @('-I', '-B', '-c', 'import json,os,sys; print(json.dumps([os.getpid(),sys.version.split()[0],sys.prefix]))')) {
        $info.ArgumentList.Add($arg)
    }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw " ERROR - Python identity probe failed to start." }
        $out = $process.StandardOutput.ReadToEndAsync()
        $err = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(30000)) { $process.Kill($true); throw " ERROR - Python identity probe timed out." }
        $output = $out.GetAwaiter().GetResult()
        $errors = $err.GetAwaiter().GetResult()
        if ($process.ExitCode -ne 0) { throw " ERROR - Python identity probe failed ($($process.ExitCode)): $errors" }
        $identity = $output | ConvertFrom-Json -ErrorAction Stop
        if ($identity.Count -ne 3 -or $identity[1] -ne $Version -or
            [IO.Path]::GetFullPath($identity[2]) -ne [IO.Path]::GetFullPath($Prefix) -or
            ($SingleProcess -and $identity[0] -ne $process.Id)) {
            throw " ERROR - Python version/prefix/single-process verification failed: $output"
        }
        return $identity[0]
    } finally { $process.Dispose() }
}

function Initialize-HoblVenvLauncher {
    param([hashtable]$State, [hashtable]$Workload, [string]$PythonVersion,
          [ValidateSet('off', 'on')][string]$Selection)
    $launcher = Join-Path $Workload.Venv 'Scripts\python.exe'
    $backup = "$launcher.launcher.bak"
    if ($Selection -eq 'off' -and -not (Test-Path -LiteralPath $backup)) { return }
    $State.Base = Get-HoblVenvBasePython $Workload.Venv $PythonVersion $Workload.Runtime
    $State.Launcher = $launcher
    $State.Backup = $backup
    $lock = Join-Path $Workload.Venv 'Scripts\.python.exe.symlink.lock'
    Assert-HoblVenvRegularPath $lock -AllowMissing
    $State.Lock = [IO.File]::Open($lock, 'OpenOrCreate', 'ReadWrite', 'None')
    if (Test-Path -LiteralPath $backup) {
        Assert-HoblVenvRegularPath $backup
        $State.Hash = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash
        $State.RestoreRequired = $true
        Restore-HoblVenvLauncher $State
    }
    if ($Selection -eq 'off') { return }
    $null = Test-HoblVenvProcess $State.Base $PythonVersion (Split-Path -Parent $State.Base)
    Assert-HoblVenvRegularPath $launcher
    $State.Hash = (Get-FileHash -LiteralPath $launcher -Algorithm SHA256).Hash
    Copy-HoblVenvVerified $launcher $backup $State.Hash
    $State.RestoreRequired = $true
    # Python 3.12's loader needs the base DLL directory when invoked through a link.
    $State.SavedPath = $env:PATH
    $env:PATH = (Split-Path -Parent $State.Base) + [IO.Path]::PathSeparator + $env:PATH
    $temporary = Join-Path $Workload.Venv ("Scripts\.python-link-{0}.tmp" -f [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType SymbolicLink -Path $temporary -Target $State.Base -ErrorAction Stop | Out-Null
        Remove-Item -LiteralPath $launcher -Force -ErrorAction Stop
        [IO.File]::Move($temporary, $launcher)
        Assert-HoblVenvRecoverableLink $launcher $State.Base
        $State.VerifiedPid = Test-HoblVenvProcess $launcher $PythonVersion $Workload.Venv -SingleProcess
        "Verified single-process venv symlink: $launcher -> $($State.Base) (PID $($State.VerifiedPid))" | log
    } catch {
        $failure = $_
        try { Restore-HoblVenvLauncher $State }
        catch { throw " ERROR - Venv symlink activation failed: $failure; rollback also failed: $_" }
        throw " ERROR - Venv symlink activation failed; launcher restored. Enable Developer Mode/elevated symlink permission: $failure"
    } finally {
        if (Get-Item -LiteralPath $temporary -Force -ErrorAction SilentlyContinue) {
            Remove-Item -LiteralPath $temporary -Force -ErrorAction Stop
        }
    }
}
