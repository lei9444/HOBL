# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
#Requires -Version 5.1
param(
    [Parameter(Mandatory)][ValidateSet('Apply', 'Restore')][string]$Action,
    [ValidateSet('pyc', 'full')][string]$Mode = 'pyc',
    [ValidatePattern('\A(?:[A-Za-z]:)?\z')][string]$WorkloadDrive = '',
    [ValidateSet('3.12.10', '3.13.17')][string]$PythonVersion = '3.13.17',
    [string]$StateDir = ''
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$scriptDrive = Split-Path -Qualifier $PSScriptRoot
if (-not $StateDir) { $StateDir = Join-Path $PSScriptRoot 'defender_exclude_state' }
$stateFile = Join-Path $StateDir 'saved_state.json'
$venvLinkHelper = Join-Path $PSScriptRoot 'fast_api_venv_link.ps1'
$extensionKind = @{ Target = 'extensions'; Added = 'added_extensions'; Parameter = 'ExclusionExtension' }
$legacyKinds = @(
    @{ Target = 'paths'; Added = 'added_paths'; Parameter = 'ExclusionPath' },
    @{ Target = 'processes'; Added = 'added_processes'; Parameter = 'ExclusionProcess' }
)
$allKinds = @($extensionKind) + $legacyKinds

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

function Assert-DefenderFullPath([string]$Path) {
    $normalized = ConvertTo-DefenderPath $Path
    if ($normalized -match '\A[a-z]:\\(?:fastapi|hobl_bin\\fast_api_resources|hobl_workloads\\fast_api)\z' -or
        $normalized -match '\A[a-z]:\\[^:*?"<>|\r\n]+\\(?:pyenv-win\\versions\\[^\\]+|python[^\\]*)\z' -or
        $normalized -match '\A[a-z]:\\[^:*?"<>|\r\n]+\\git\z') {
        return $normalized
    }
    throw " ERROR - Refusing unscoped Defender full path exclusion: $Path"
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

function Get-DefenderGitInfo {
    $command = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $command) { return @{ root = $null; processes = @() } }
    $git = Assert-DefenderProcess $command.Source
    if ((Split-Path -Leaf $git) -ne 'git.exe') { throw " ERROR - Git discovery returned a non-git executable." }
    $candidates = @($git)
    $gitRoot = $null
    $bin = Split-Path -Parent $git
    if ((Split-Path -Leaf $bin) -eq 'cmd') {
        $root = Split-Path -Parent $bin
        $gitRoot = $root
        foreach ($suffix in 'clangarm64\bin\git.exe', 'mingw64\bin\git.exe', 'usr\bin\git.exe') {
            $candidates += Join-Path $root $suffix
        }
    } elseif ((Split-Path -Leaf $bin) -eq 'bin') {
        $parent = Split-Path -Parent $bin
        if ((Split-Path -Leaf $parent) -in 'clangarm64', 'mingw64', 'usr') {
            $gitRoot = Split-Path -Parent $parent
        }
    }
    $found = @()
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path -PathType Leaf) {
            Assert-DefenderNoReparse $path
            $norm = Assert-DefenderProcess $path
            if ($norm -notin $found) { $found += $norm }
        }
    }
    $validRoot = $null
    if ($gitRoot -and (Test-Path -LiteralPath $gitRoot -PathType Container)) {
        try {
            Assert-DefenderNoReparse $gitRoot
            $validRoot = Assert-DefenderFullPath $gitRoot
        } catch { $validRoot = $null }
    }
    return @{ root = $validRoot; processes = $found }
}

function Get-DefenderFullTargets {
    $workloadPaths = if ($WorkloadDrive) { @("$WorkloadDrive\hobl_workloads\fast_api") }
                     else { @("$scriptDrive\fastapi", "$scriptDrive\hobl_bin\fast_api_resources") }
    $workloadPaths = @($workloadPaths | ForEach-Object { Assert-DefenderTarget $_ })
    foreach ($path in $workloadPaths) {
        Assert-DefenderNoReparse $path
        if (-not (Test-Path -LiteralPath $path -PathType Container)) {
            throw " ERROR - FastAPI workload directory is missing: $path"
        }
    }
    $paths = @($workloadPaths)
    $venv = Get-DefenderVenv $workloadPaths $PythonVersion
    $config = "$venv\pyvenv.cfg"
    Assert-DefenderNoReparse $config
    $homeLines = @(Get-Content -LiteralPath $config -ErrorAction Stop | Where-Object { $_ -match '^\s*home\s*=' })
    if ($homeLines.Count -gt 1) { throw " ERROR - Ambiguous Python home in $config" }
    $processes = @(
        (Assert-DefenderProcess "$venv\scripts\python.exe"),
        (Assert-DefenderProcess "$venv\scripts\uv.exe")
    )
    $basePython = $null
    if ($homeLines.Count) {
        $pythonHome = ($homeLines[0] -split '=', 2)[1].Trim()
        if ($pythonHome -notmatch '\A[A-Za-z]:[\\/]') { throw " ERROR - Python home is not an absolute local path: $pythonHome" }
        $basePython = Assert-DefenderProcess "$pythonHome\python.exe"
        if ($basePython -notin $processes) { $processes += $basePython }
        $normHome = Assert-DefenderFullPath $pythonHome
        Assert-DefenderNoReparse $normHome
        $covered = $false
        foreach ($p in $paths) {
            if ($normHome -eq $p -or $normHome.StartsWith("$p\")) { $covered = $true; break }
        }
        if (-not $covered -and (Test-Path -LiteralPath $normHome -PathType Container)) {
            $paths += $normHome
        }
    }
    if ($WorkloadDrive) {
        foreach ($sub in "python-$PythonVersion-arm\python.exe", "python-$PythonVersion\python.exe") {
            $candidate = "$($workloadPaths[0])\$sub"
            if (Test-Path -LiteralPath $candidate -PathType Leaf) {
                Assert-DefenderNoReparse $candidate
                $norm = Assert-DefenderProcess $candidate
                if ($norm -notin $processes) { $processes += $norm }
            }
        }
    }
    foreach ($path in $processes) {
        $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
        if ($path -eq $processes[0] -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            if (-not $basePython) { throw " ERROR - Recoverable venv symlink requires its base Python." }
            . $venvLinkHelper
            Assert-HoblVenvRecoverableLink $path $basePython
        } else { Assert-DefenderNoReparse $path }
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
            throw " ERROR - FastAPI executable is missing: $path"
        }
    }
    $gitInfo = Get-DefenderGitInfo
    if ($gitInfo.root -and $gitInfo.root -notin $paths) { $paths += $gitInfo.root }
    foreach ($gitExe in $gitInfo.processes) {
        if ($gitExe -notin $processes) { $processes += $gitExe }
    }
    return @{ extensions = @('.pyc'); paths = $paths; processes = $processes }
}

function Read-DefenderState {
    Assert-DefenderNoReparse $stateFile
    $state = Get-Content -LiteralPath $stateFile -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
    if ($state.version -eq 3) {
        if ($state.python_version -notin '3.12.10', '3.13.17' -or
            $state.extensions -isnot [array] -or $state.added_extensions -isnot [array] -or
            $state.paths -isnot [array] -or $state.added_paths -isnot [array] -or
            $state.processes -isnot [array] -or $state.added_processes -isnot [array] -or
            $state.extensions.Count -ne 1 -or $state.paths.Count -lt 1 -or $state.processes.Count -lt 2) {
            throw " ERROR - Invalid Defender recovery state; preserving $stateFile"
        }
        $targetExtKeys = @($state.extensions | ForEach-Object {
            if ($_ -isnot [string]) { throw " ERROR - Invalid saved Defender extension target." }
            Assert-DefenderExtension $_
        })
        $addedExts = @(); $addedExtKeys = @()
        foreach ($entry in $state.added_extensions) {
            if ($entry -isnot [string]) { throw " ERROR - Invalid saved Defender ownership." }
            $norm = Assert-DefenderExtension $entry
            if ($norm -notin $targetExtKeys -or $norm -in $addedExtKeys) {
                throw " ERROR - Invalid saved Defender ownership; preserving $stateFile"
            }
            $addedExtKeys += $norm
            $addedExts += ".$norm"
        }
        $targetPaths = @($state.paths | ForEach-Object {
            if ($_ -isnot [string]) { throw " ERROR - Invalid saved Defender target." }
            Assert-DefenderFullPath $_
        })
        $targetProcs = @($state.processes | ForEach-Object {
            if ($_ -isnot [string]) { throw " ERROR - Invalid saved Defender process target." }
            Assert-DefenderProcess $_
        })
        $result = @{
            version = 3; python_version = $state.python_version
            extensions = @('.pyc'); added_extensions = $addedExts
            paths = $targetPaths; processes = $targetProcs
        }
        foreach ($kind in $legacyKinds) {
            $added = @()
            foreach ($entry in $state.($kind.Added)) {
                if ($entry -isnot [string]) { throw " ERROR - Invalid saved Defender ownership." }
                $norm = ConvertTo-DefenderPath $entry
                if ($norm -notin $result[$kind.Target] -or $norm -in $added) {
                    throw " ERROR - Invalid saved Defender ownership; preserving $stateFile"
                }
                $added += $norm
            }
            $result[$kind.Added] = $added
        }
        return $result
    }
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
    if ($State.version -eq 3) {
        if ($State.added_extensions.Count + $State.added_paths.Count + $State.added_processes.Count) {
            $current = Get-DefenderPreferences $allKinds
            $failures = [Collections.Generic.List[string]]::new()
            foreach ($kind in $allKinds) {
                foreach ($entry in $State[$kind.Added]) {
                    $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $entry } else { $entry }
                    foreach ($original in $current[$kind.Target][$key]) {
                        $parameters = @{ $kind.Parameter = $original }
                        try { Remove-MpPreference @parameters -ErrorAction Stop }
                        catch { $failures.Add($_.Exception.Message) }
                    }
                }
            }
            $after = Get-DefenderPreferences $allKinds
            foreach ($kind in $allKinds) {
                foreach ($entry in $State[$kind.Added]) {
                    $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $entry } else { $entry }
                    if ($after[$kind.Target].ContainsKey($key)) { $failures.Add("$($kind.Parameter) is still active: $entry") }
                }
            }
            if ($failures.Count) {
                throw " ERROR - Defender Restore failed; keeping $stateFile for recovery: $($failures -join '; ')"
            }
        }
        Remove-Item -LiteralPath $stateFile -Force -ErrorAction Stop
        Write-Output "Defender Restore verified; helper-owned extensions: $($State.added_extensions -join ', '); paths: $($State.added_paths -join ', '); processes: $($State.added_processes -join ', ')"
        return
    }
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
        if ($Mode -eq 'full') {
            $targets = Get-DefenderFullTargets
            if (Test-Path -LiteralPath $stateFile) {
                $saved = Read-DefenderState
                if ($saved.version -ne 3) {
                    throw " ERROR - Pending Defender state (version $($saved.version)); Restore $stateFile before applying full exclusions."
                }
                foreach ($kind in $allKinds) {
                    if (($saved[$kind.Target] -join '|') -ne ($targets[$kind.Target] -join '|')) {
                        throw " ERROR - Defender full targets changed; Restore $stateFile before applying another layout."
                    }
                }
                $current = Get-DefenderPreferences $allKinds
                Write-Output "Preserving pending Defender ownership: $stateFile"
            } else {
                $current = Get-DefenderPreferences $allKinds
                $saved = @{
                    version = 3; python_version = $PythonVersion
                    extensions = $targets.extensions; paths = $targets.paths; processes = $targets.processes
                }
                foreach ($kind in $allKinds) {
                    $saved[$kind.Added] = @($targets[$kind.Target] | Where-Object {
                        $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $_ } else { $_ }
                        -not $current[$kind.Target].ContainsKey($key)
                    })
                }
                Save-DefenderState $saved
            }
            try {
                foreach ($kind in $allKinds) {
                    $ownedKeys = @($saved[$kind.Added] | ForEach-Object {
                        if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $_ } else { $_ }
                    })
                    foreach ($entry in $targets[$kind.Target]) {
                        $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $entry } else { $entry }
                        if (-not $current[$kind.Target].ContainsKey($key)) {
                            if ($key -notin $ownedKeys) {
                                throw " ERROR - A pre-existing exclusion disappeared; refusing to adopt it: $entry"
                            }
                            $parameters = @{ $kind.Parameter = $entry }
                            Add-MpPreference @parameters -ErrorAction Stop
                        }
                    }
                }
                $after = Get-DefenderPreferences $allKinds
                foreach ($kind in $allKinds) {
                    foreach ($entry in $targets[$kind.Target]) {
                        $key = if ($kind.Target -eq 'extensions') { ConvertTo-DefenderExtension $entry } else { $entry }
                        if (-not $after[$kind.Target].ContainsKey($key)) {
                            throw " ERROR - Defender $($kind.Parameter) not active after Apply: $entry (check permissions/GPO/Tamper Protection)."
                        }
                    }
                }
                Write-Output "Defender Apply verified (full); extensions: $($targets.extensions -join ', '); paths: $($targets.paths -join ', '); processes: $($targets.processes -join ', '); realtime protection unchanged."
            } catch {
                $applyError = $_
                try { Restore-DefenderState $saved }
                catch { throw " ERROR - Defender Apply failed: $applyError; rollback also failed: $_" }
                throw " ERROR - Defender Apply failed and was rolled back: $applyError"
            }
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
