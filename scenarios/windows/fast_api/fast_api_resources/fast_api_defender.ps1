# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
#Requires -Version 5.1
param(
    [Parameter(Mandatory)][ValidateSet('Apply', 'Restore')][string]$Action,
    [ValidatePattern('\A(?:[A-Za-z]:)?\z')][string]$WorkloadDrive = '',
    [ValidateSet('3.12.10', '3.13.17')][string]$PythonVersion = '3.13.17',
    [string]$StateDir = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if (-not $StateDir) { $StateDir = Join-Path $PSScriptRoot 'defender_exclude_state' }
$stateFile = Join-Path $StateDir 'saved_state.json'
$extensionKind = @{ Target = 'extensions'; Added = 'added_extensions'; Parameter = 'ExclusionExtension' }
$legacyKinds = @(
    @{ Target = 'paths'; Added = 'added_paths'; Parameter = 'ExclusionPath' },
    @{ Target = 'processes'; Added = 'added_processes'; Parameter = 'ExclusionProcess' }
)

function ConvertTo-DefenderExtension([string]$Extension) {
    return $Extension.Trim().TrimStart('.').ToLowerInvariant()
}

function Assert-DefenderExtension([string]$Extension) {
    $normalized = ConvertTo-DefenderExtension $Extension
    if ($normalized -ne 'pyc') {
        throw " ERROR - Refusing non-.pyc Defender extension exclusion: $Extension"
    }
    return $normalized
}

function ConvertTo-DefenderPath([string]$Path) {
    $pathValue = [Environment]::ExpandEnvironmentVariables($Path).Replace('/', '\')
    if ($pathValue.StartsWith('\\?\')) { $pathValue = $pathValue.Substring(4) }
    if ($pathValue -match '\A[A-Za-z]:\\' -and $pathValue -notmatch '[*?]') {
        $pathValue = [IO.Path]::GetFullPath($pathValue)
    }
    return $pathValue.TrimEnd('\').ToLowerInvariant()
}

function Assert-DefenderTarget([string]$Path) {
    $normalized = ConvertTo-DefenderPath $Path
    if ($normalized -notmatch '\A[a-z]:\\(?:fastapi|hobl_bin\\fast_api_resources|hobl_workloads\\fast_api)\z') {
        throw " ERROR - Refusing non-FastAPI Defender exclusion: $Path"
    }
    return $normalized
}

function Assert-DefenderProcess([string]$Path) {
    $normalized = ConvertTo-DefenderPath $Path
    if ($normalized -notmatch '\A[a-z]:\\[^:*?"<>|\r\n]+\\(?:python|uv|git)\.exe\z') {
        throw " ERROR - Defender process exclusions require an exact full Python/uv/git executable path: $Path"
    }
    return $normalized
}

function Assert-DefenderNoReparse([string]$Path) {
    $current = [IO.Path]::GetFullPath($Path)
    while ($current) {
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
                throw " ERROR - Refusing reparse-point Defender state/workload path: $current"
            }
        }
        $current = Split-Path -Parent $current
    }
}

function Get-DefenderPreferences([array]$SelectedKinds = @($extensionKind)) {
    $preference = Get-MpPreference -ErrorAction Stop
    $result = @{}
    foreach ($kind in $SelectedKinds) {
        if ($null -eq $preference -or $kind.Parameter -notin $preference.PSObject.Properties.Name) {
            throw " ERROR - Defender $($kind.Parameter) readback is unavailable."
        }
        $entries = @{}
        $rawValues = $preference.($kind.Parameter)
        if ($null -ne $rawValues) {
            foreach ($entry in @($rawValues)) {
                if ($entry -isnot [string] -or -not $entry) { throw " ERROR - Invalid Defender $($kind.Parameter) readback." }
                if ($entry -match '^\s*N/A(?:\s*:|\s*$)') {
                    throw " ERROR - Defender $($kind.Parameter) is hidden (N/A); run with administrator privileges and policy permission to read exclusions."
                }
                $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $entry } else { ConvertTo-DefenderPath $entry }
                $entries[$key] = @($entries[$key]) + $entry | Where-Object { $null -ne $_ }
            }
        }
        $result[$kind.Target] = $entries
    }
    return $result
}

function Get-DefenderVenv([string[]]$Paths, [string]$Version) {
    $parent = if ($Paths.Count -eq 1) { $Paths[0] } else { $Paths[1] }
    $name = if ($Version -eq '3.12.10') { '.venv' } else { ".venv-$Version" }
    return "$parent\$name"
}

function Assert-DefenderProcessTargets([string[]]$Paths, [string[]]$Processes, [string]$Version) {
    $venv = Get-DefenderVenv $Paths $Version
    if ($Processes.Count -lt 2 -or $Processes.Count -gt 7 -or $Processes[0] -ne "$venv\scripts\python.exe" -or
        $Processes[1] -ne "$venv\scripts\uv.exe") {
        throw " ERROR - Defender process targets must match the selected FastAPI venv."
    }
    $gitStart = 2
    if ($Processes.Count -ge 3 -and (Split-Path -Leaf $Processes[2]) -eq 'python.exe') {
        $base = Assert-DefenderProcess $Processes[2]
        if ((Split-Path -Leaf $base) -ne 'python.exe' -or $base -in $Processes[0..1]) {
            throw " ERROR - Invalid Defender base Python executable."
        }
        if ($Paths.Count -eq 1 -and $base -notin "$($Paths[0])\python-$Version\python.exe", "$($Paths[0])\python-$Version-arm\python.exe") {
            throw " ERROR - Base Python must belong to the matching private workload runtime."
        }
        $gitStart = 3
    } elseif ($Paths.Count -eq 1) {
        throw " ERROR - Private workload base Python is missing."
    }
    $seen = @($Processes[0..($gitStart - 1)])
    for ($i = $gitStart; $i -lt $Processes.Count; $i++) {
        $git = Assert-DefenderProcess $Processes[$i]
        if ((Split-Path -Leaf $git) -ne 'git.exe' -or $git -in $seen) {
            throw " ERROR - Additional Defender process targets must be distinct exact Git executables."
        }
        $seen += $git
    }
}

function Read-DefenderState {
    Assert-DefenderNoReparse $stateFile
    $state = Get-Content -LiteralPath $stateFile -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    if ($state.version -eq 2) {
        if ($state.extensions -isnot [array] -or $state.added_extensions -isnot [array] -or $state.extensions.Count -ne 1) {
            throw " ERROR - Invalid Defender recovery state; preserving $stateFile"
        }
        $targetKeys = @()
        foreach ($ext in $state.extensions) {
            if ($ext -isnot [string]) { throw " ERROR - Invalid saved Defender extension target." }
            $targetKeys += Assert-DefenderExtension $ext
        }
        $added = @()
        $addedKeys = @()
        foreach ($entry in $state.added_extensions) {
            if ($entry -isnot [string]) { throw " ERROR - Invalid saved Defender ownership." }
            $normalized = Assert-DefenderExtension $entry
            if ($normalized -notin $targetKeys -or $normalized -in $addedKeys) {
                throw " ERROR - Invalid saved Defender ownership; preserving $stateFile"
            }
            $addedKeys += $normalized
            $added += ".$normalized"
        }
        return @{ version = 2; extensions = @('.pyc'); added_extensions = $added }
    }
    # Legacy version 1 recovery: restore interrupted path/process exclusions from earlier commits.
    if ($state.version -ne 1 -or $state.python_version -notin '3.12.10', '3.13.17' -or
        $state.paths -isnot [array] -or $state.processes -isnot [array] -or
        $state.added_paths -isnot [array] -or $state.added_processes -isnot [array] -or $state.paths.Count -notin 1, 2) {
        throw " ERROR - Invalid Defender recovery state; preserving $stateFile"
    }
    $targets = @()
    foreach ($path in $state.paths) {
        if ($path -isnot [string]) { throw " ERROR - Invalid saved Defender target." }
        $targets += Assert-DefenderTarget $path
    }
    $drive = Split-Path -Qualifier $targets[0]
    if (($targets.Count -eq 1 -and $targets[0] -ne "$drive\hobl_workloads\fast_api") -or
        ($targets.Count -eq 2 -and ($targets -join '|') -ne "$drive\fastapi|$drive\hobl_bin\fast_api_resources")) {
        throw " ERROR - Saved Defender targets are not one FastAPI workload layout."
    }
    $processes = @()
    foreach ($process in $state.processes) {
        if ($process -isnot [string]) { throw " ERROR - Invalid saved Defender process target." }
        $processes += Assert-DefenderProcess $process
    }
    Assert-DefenderProcessTargets $targets $processes $state.python_version
    $result = @{ version = 1; paths = $targets; processes = $processes }
    foreach ($kind in $legacyKinds) {
        $added = @()
        foreach ($entry in $state.($kind.Added)) {
            if ($entry -isnot [string]) { throw " ERROR - Invalid saved Defender ownership." }
            $normalized = ConvertTo-DefenderPath $entry
            if ($normalized -notin $result[$kind.Target] -or $normalized -in $added) {
                throw " ERROR - Invalid saved Defender ownership; preserving $stateFile"
            }
            $added += $normalized
        }
        $result[$kind.Added] = $added
    }
    return $result
}

function Save-DefenderState($State) {
    $temporary = Join-Path $StateDir ("saved_state.{0}.tmp" -f [guid]::NewGuid())
    try {
        $bytes = [Text.UTF8Encoding]::new($false).GetBytes(($State | ConvertTo-Json -Depth 3))
        $stream = [IO.File]::Open($temporary, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
        try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) }
        finally { $stream.Dispose() }
        # Publish ownership before Add, so a crash after any partial mutation can be recovered.
        [IO.File]::Move($temporary, $stateFile)
    } finally {
        if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force -ErrorAction Stop }
    }
}

function Restore-DefenderState($State) {
    if ($State.version -eq 2) {
        if ($State.added_extensions.Count) {
            $current = Get-DefenderPreferences @($extensionKind)
            $failures = [Collections.Generic.List[string]]::new()
            foreach ($entry in $State.added_extensions) {
                $key = ConvertTo-DefenderExtension $entry
                foreach ($original in $current.extensions[$key]) {
                    try { Remove-MpPreference -ExclusionExtension $original -ErrorAction Stop }
                    catch { $failures.Add($_.Exception.Message) }
                }
            }
            $after = Get-DefenderPreferences @($extensionKind)
            foreach ($entry in $State.added_extensions) {
                $key = ConvertTo-DefenderExtension $entry
                if ($after.extensions.ContainsKey($key)) { $failures.Add("ExclusionExtension is still active: $entry") }
            }
            if ($failures.Count) {
                throw " ERROR - Defender Restore failed; keeping $stateFile for recovery: $($failures -join '; ')"
            }
        }
        Remove-Item -LiteralPath $stateFile -Force -ErrorAction Stop
        Write-Output "Defender Restore verified; helper-owned extensions: $($State.added_extensions -join ', ')"
        return
    }
    if ($State.added_paths.Count + $State.added_processes.Count) {
        $current = Get-DefenderPreferences $legacyKinds
        $failures = [Collections.Generic.List[string]]::new()
        foreach ($kind in $legacyKinds) {
            foreach ($entry in $State[$kind.Added]) {
                foreach ($original in $current[$kind.Target][$entry]) {
                    $parameters = @{ $kind.Parameter = $original }
                    try { Remove-MpPreference @parameters -ErrorAction Stop }
                    catch { $failures.Add($_.Exception.Message) }
                }
            }
        }
        $after = Get-DefenderPreferences $legacyKinds
        foreach ($kind in $legacyKinds) {
            foreach ($entry in $State[$kind.Added]) {
                if ($after[$kind.Target].ContainsKey($entry)) { $failures.Add("$($kind.Parameter) is still active: $entry") }
            }
        }
        if ($failures.Count) {
            throw " ERROR - Defender Restore failed; keeping $stateFile for recovery: $($failures -join '; ')"
        }
    }
    Remove-Item -LiteralPath $stateFile -Force -ErrorAction Stop
    Write-Output "Defender Restore verified; helper-owned paths: $($State.added_paths -join ', '); processes: $($State.added_processes -join ', ')"
}

function Invoke-FastApiDefender {
    # No pending state means Restore does not even query Defender preferences.
    if ($Action -eq 'Restore' -and -not (Test-Path -LiteralPath $stateFile)) { return }
    Assert-DefenderNoReparse $StateDir
    New-Item -ItemType Directory -Path $StateDir -Force -ErrorAction Stop | Out-Null
    $lockPath = Join-Path $StateDir 'state.lock'
    Assert-DefenderNoReparse $lockPath
    $lock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
        if ($Action -eq 'Restore') {
            if (Test-Path -LiteralPath $stateFile) { Restore-DefenderState (Read-DefenderState) }
            return
        }
        $targetExtensions = @('.pyc')
        foreach ($ext in $targetExtensions) { $null = Assert-DefenderExtension $ext }
        if (Test-Path -LiteralPath $stateFile) {
            $saved = Read-DefenderState
            if ($saved.version -ne 2) {
                throw " ERROR - Pending legacy Defender state (version $($saved.version)); Restore $stateFile before applying .pyc exclusion."
            }
            $current = Get-DefenderPreferences @($extensionKind)
            Write-Output "Preserving pending Defender ownership: $stateFile"
        } else {
            $current = Get-DefenderPreferences @($extensionKind)
            $added = @($targetExtensions | Where-Object { -not $current.extensions.ContainsKey((ConvertTo-DefenderExtension $_)) })
            $saved = @{ version = 2; extensions = $targetExtensions; added_extensions = $added }
            Save-DefenderState $saved
        }
        try {
            $ownedKeys = @($saved.added_extensions | ForEach-Object { ConvertTo-DefenderExtension $_ })
            foreach ($entry in $targetExtensions) {
                $key = ConvertTo-DefenderExtension $entry
                if (-not $current.extensions.ContainsKey($key)) {
                    if ($key -notin $ownedKeys) {
                        throw " ERROR - A pre-existing exclusion disappeared; refusing to adopt it: $entry"
                    }
                    Add-MpPreference -ExclusionExtension $entry -ErrorAction Stop
                }
            }
            $after = Get-DefenderPreferences @($extensionKind)
            foreach ($entry in $targetExtensions) {
                $key = ConvertTo-DefenderExtension $entry
                if (-not $after.extensions.ContainsKey($key)) {
                    throw " ERROR - Defender ExclusionExtension not active after Apply: $entry (check permissions/GPO/Tamper Protection)."
                }
            }
            Write-Output "Defender Apply verified; extensions: $($targetExtensions -join ', '); paths: none; processes: none; realtime protection unchanged."
        } catch {
            $applyError = $_
            try { Restore-DefenderState $saved }
            catch { throw " ERROR - Defender Apply failed: $applyError; rollback also failed: $_" }
            throw " ERROR - Defender Apply failed and was rolled back: $applyError"
        }
    } finally { $lock.Dispose() }
}

try { Invoke-FastApiDefender }
catch { throw " ERROR - FastAPI Defender $Action failed: $($_.Exception.Message)" }
