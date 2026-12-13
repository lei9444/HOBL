# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
param([Parameter(Mandatory)][string]$PythonExe)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\fast_api_resources\fast_api_venv_link.ps1')
function Assert([bool]$Condition, [string]$Message) { if (-not $Condition) { throw " ERROR - $Message" } }
function log { process { Write-Host $_ } }
$PythonExe = (Resolve-Path -LiteralPath $PythonExe).Path
$version = (& $PythonExe -I -c 'import sys;print(sys.version.split()[0])').Trim()
if ($LASTEXITCODE) { throw ' ERROR - Cannot inspect test Python.' }
$root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-venv-link-' + [guid]::NewGuid()))).FullName
$venv = Join-Path $root '.venv'
$state = @{ RestoreRequired = $false; Lock = $null }
$originalPath = $env:PATH
try {
    & $PythonExe -m venv --without-pip $venv
    if ($LASTEXITCODE) { throw ' ERROR - Cannot create isolated test venv.' }
    $workload = @{ Venv = $venv }
    $launcher = Join-Path $venv 'Scripts\python.exe'
    $backup = "$launcher.launcher.bak"
    $hash = (Get-FileHash -LiteralPath $launcher).Hash
    Initialize-HoblVenvLauncher $state $workload $version off
    Assert (-not $state.Lock -and -not (Test-Path $backup)) 'Off without backup mutated launcher.'
    Initialize-HoblVenvLauncher $state $workload $version on
    Assert ($state.VerifiedPid -gt 0 -and (Get-Item $launcher).LinkType -eq 'SymbolicLink') 'Single-process symlink was not active.'
    Assert ((Get-FileHash -LiteralPath $backup).Hash -eq $hash) 'Launcher backup differs from original.'
    $lab = (Resolve-Path (Join-Path $PSScriptRoot '..\..\..\shared\fast_api_cov\hobl_cov_lab.py')).Path
    & $launcher -I -B -c 'import importlib.util,sys; s=importlib.util.spec_from_file_location("lab",sys.argv[1]); m=importlib.util.module_from_spec(s);s.loader.exec_module(m);assert m.venv_symlink_identity("on",probe=True)' $lab
    Assert ($LASTEXITCODE -eq 0) 'Shared attestation failed to verify the real symlink.'
    Restore-HoblVenvLauncher $state
    Assert ($env:PATH -eq $originalPath) 'Base DLL search path leaked after restoration.'
    $state.Lock.Dispose()
    Assert ((Get-FileHash -LiteralPath $launcher).Hash -eq $hash -and -not (Test-Path $backup)) 'Normal restore did not preserve launcher bytes.'

    # A process termination releases its lock but leaves the verified backup/link.
    $state = @{ RestoreRequired = $false; Lock = $null }
    Initialize-HoblVenvLauncher $state $workload $version on
    $state.Lock.Dispose()
    $state = @{ RestoreRequired = $false; Lock = $null }
    Initialize-HoblVenvLauncher $state $workload $version off
    Assert (-not $state.RestoreRequired -and (Get-FileHash $launcher).Hash -eq $hash) 'Off did not recover interrupted Apply.'
    $state.Lock.Dispose()

    & {
        $state = @{ RestoreRequired = $false; Lock = $null }
        function New-Item {
            param($ItemType, $Path, $Target, $ErrorAction)
            if ($ItemType -eq 'SymbolicLink') { throw 'mock symlink privilege denied' }
            throw 'unexpected fixture operation'
        }
        $failed = $false
        try { Initialize-HoblVenvLauncher $state $workload $version on }
        catch { $failed = $_.Exception.Message.Contains('launcher restored') }
        finally { if ($state.Lock) { $state.Lock.Dispose() } }
        Assert $failed 'Symlink denial did not fail loudly.'
        Assert ((Get-FileHash $launcher).Hash -eq $hash -and -not (Test-Path $backup)) 'Symlink denial did not roll back.'
    }

    $lockPath = Join-Path $venv 'Scripts\.python.exe.symlink.lock'
    $held = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None')
    try {
        $failed = $false
        try { Initialize-HoblVenvLauncher @{ RestoreRequired=$false; Lock=$null } $workload $version on } catch { $failed=$true }
        Assert $failed 'Concurrent launcher transaction acquired the held lock.'
    } finally { $held.Dispose() }
    Assert ((Get-FileHash $launcher).Hash -eq $hash) 'Lock rejection changed the launcher.'

    $state = @{ RestoreRequired = $false; Lock = $null }
    Initialize-HoblVenvLauncher $state $workload $version on
    $state.Lock.Dispose()
    Remove-Item -LiteralPath $launcher -Force
    # Recover a crash between removal and publication of the link/launcher.
    $state = @{ RestoreRequired = $false; Lock = $null }
    Initialize-HoblVenvLauncher $state $workload $version off
    $state.Lock.Dispose()
    Assert ((Get-FileHash $launcher).Hash -eq $hash) 'Missing-leaf crash recovery failed.'

    Copy-Item -LiteralPath $launcher -Destination $backup
    Remove-Item -LiteralPath $launcher -Force
    $outside = Join-Path $root 'unrelated.exe'
    Copy-Item -LiteralPath $PythonExe -Destination $outside
    New-Item -ItemType SymbolicLink -Path $launcher -Target $outside | Out-Null
    $failed = $false
    $state = @{ RestoreRequired = $false; Lock = $null }
    try { Initialize-HoblVenvLauncher $state $workload $version off }
    catch { $failed = $_.Exception.Message.Contains('validated base') }
    finally { if ($state.Lock) { $state.Lock.Dispose() } }
    Assert ($failed -and (Test-Path $backup) -and (Test-Path $outside)) 'Arbitrary symlink was not refused safely.'
    Remove-Item -LiteralPath $launcher -Force
    Copy-Item -LiteralPath $backup -Destination $launcher
    Remove-Item -LiteralPath $backup
    $state = @{ RestoreRequired = $false; Lock = $null }
    Write-Host "PASS ${version}: real symlink PID/prefix, journaled launcher backup, restore, off crash recovery, permission failure and locking."
} finally {
    if ($state.Lock) { $state.Lock.Dispose() }
    $env:PATH = $originalPath
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
}
