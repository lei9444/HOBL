# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

# Both PowerShell 5.1 and 7. All Defender commands are mocks; no real preference reads or writes.
$ErrorActionPreference = 'Stop'
$path = (Resolve-Path (Join-Path $PSScriptRoot '..\fast_api_resources\fast_api_defender.ps1')).Path
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($path, [ref]$tokens, [ref]$errors)
if ($errors) { throw " ERROR - Defender helper syntax: $errors" }
function Assert([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw " ERROR - $Message" }
}
$commands = @($ast.FindAll({ param($node) $node -is [Management.Automation.Language.CommandAst] }, $true) |
    ForEach-Object { $_.GetCommandName() } | Where-Object { $_ -like '*-MpPreference' } | Sort-Object -Unique)
Assert (($commands -join ',') -eq 'Add-MpPreference,Get-MpPreference,Remove-MpPreference') 'Unexpected Defender command; never allow global preference replacement.'
$progressSetting = ($ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith('$ProgressPreference =') }).Extent.Text
Assert ([bool]$progressSetting) 'Defender helper must suppress progress before module autoload.'
$child = $progressSetting + "`nWrite-Progress -Activity 'Preparing modules for first use.' -Status 'Mock module autoload'; Write-Output 'ready'"
$encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($child))
$info = [Diagnostics.ProcessStartInfo]::new((Get-Process -Id $PID).Path)
$info.Arguments = "-NoProfile -NonInteractive -EncodedCommand $encoded"
$info.UseShellExecute = $false
$info.RedirectStandardOutput = $true
$info.RedirectStandardError = $true
$process = [Diagnostics.Process]::new()
$process.StartInfo = $info
try {
    Assert ($process.Start()) 'Could not launch progress-output regression fixture.'
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit(30000)) {
        $process.Kill()
        throw ' ERROR - Progress-output regression timed out.'
    }
    Assert ($process.ExitCode -eq 0) 'Progress-output regression failed.'
    Assert ($stdout.GetAwaiter().GetResult().Trim() -eq 'ready') 'Progress output polluted stdout.'
    Assert ($stderr.GetAwaiter().GetResult() -eq '') 'Redirected progress emitted CLIXML on stderr.'
} finally { $process.Dispose() }
$binding = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n`$PythonVersion")
Assert ((& $binding -Action Apply) -eq '3.13.17') 'Default Python version changed.'
foreach ($version in '3.12.10', '3.13.17', '3.14.10', '3.15.2') {
    Assert ((& $binding -Action Apply -PythonVersion $version) -eq $version) 'Supported Python version rejected.'
}
foreach ($definition in $ast.EndBlock.Statements | Where-Object { $_ -is [Management.Automation.Language.FunctionDefinitionAst] }) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
. ([scriptblock]::Create(($ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith('$kinds =') }).Extent.Text))
$root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-defender-test-' + [guid]::NewGuid()))).FullName
$scriptDrive = 'Q:'
$venvLinkHelper = (Resolve-Path (Join-Path $PSScriptRoot '..\fast_api_resources\fast_api_venv_link.ps1')).Path
$model = @{
    Paths = [Collections.Generic.List[string]]::new()
    Adds = [Collections.Generic.List[string]]::new()
    Removes = [Collections.Generic.List[string]]::new()
    Processes = [Collections.Generic.List[string]]::new()
    ProcessAdds = [Collections.Generic.List[string]]::new()
    ProcessRemoves = [Collections.Generic.List[string]]::new()
    Reads = 0; FailRead = 0; FailAdd = ''; PartialAdd = ''; IgnoreAdd = ''; IgnoreRemove = ''; FailRemove = ''
    MissingTarget = ''; ReparseTarget = ''; Home = ''; NoHome = $false; RuntimeSuffix = '-arm'
    HiddenKind = ''; HiddenRead = 0
    Git = ''; GitFiles = @(); Link = ''; LinkTarget = ''
}
function Get-Command {
    param($Name, $CommandType, $ErrorAction)
    if ($Name -eq 'git.exe') {
        Assert ($CommandType -eq 'Application') 'Git must be discovered as an application.'
        if ($model.Git) {
            foreach ($path in @($model.Git)) { [pscustomobject]@{ Source = $path } }
        }
        return
    }
    Microsoft.PowerShell.Core\Get-Command $Name -ErrorAction Stop
}
function Join-Path {
    param($Path, $ChildPath)
    if ($Path -like 'q:\*') { return [IO.Path]::Combine($Path, $ChildPath) }
    Microsoft.PowerShell.Management\Join-Path $Path $ChildPath
}
function Test-Path {
    param($LiteralPath, $PathType)
    if ($LiteralPath -like 'q:\*') {
        if ($LiteralPath -eq $model.MissingTarget) { return $false }
        if ($LiteralPath -like '*\git.exe') { return $LiteralPath -in $model.GitFiles }
        return $true
    }
    if ($PathType) { return Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType }
    return Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath
}
function Get-Item {
    param($LiteralPath, [switch]$Force, $ErrorAction)
    if ($LiteralPath -like 'q:\*') {
        if ($LiteralPath -eq $model.MissingTarget) { return $null }
        return [pscustomobject]@{
            Attributes = if ($LiteralPath -in $model.ReparseTarget, $model.Link) { [IO.FileAttributes]::ReparsePoint } else { [IO.FileAttributes]::Normal }
            PSIsContainer = $false
            LinkType = if ($LiteralPath -eq $model.Link) { 'SymbolicLink' } else { '' }
            Target = @($model.LinkTarget)
        }
    }
    return Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath -Force -ErrorAction Stop
}
function Get-Content {
    param($LiteralPath, [switch]$Raw, $ErrorAction)
    if ($LiteralPath -like 'q:\*\pyvenv.cfg') {
        if ($model.NoHome) { return }
        $pythonHome = if ($model.Home) { $model.Home } elseif ($WorkloadDrive) {
            "$WorkloadDrive\hobl_workloads\fast_api\python-$PythonVersion$($model.RuntimeSuffix)"
        } else { "Q:\custom python\Python-$PythonVersion" }
        return "home = $pythonHome"
    }
    Microsoft.PowerShell.Management\Get-Content -LiteralPath $LiteralPath -Raw:$Raw -ErrorAction Stop
}
function Get-MpPreference {
    [CmdletBinding()]param()
    $model.Reads++
    if ($model.Reads -eq $model.FailRead) { throw 'mock preference read denied' }
    $values = @{ ExclusionPath = $model.Paths.ToArray(); ExclusionProcess = $model.Processes.ToArray(); DisableRealtimeMonitoring = $false }
    if ($model.HiddenKind -and $model.Reads -eq $model.HiddenRead) {
        $values[$model.HiddenKind] = @('N/A: Must be and administrator to view exclusions')
    }
    [pscustomobject]$values
}
function Assert-Journal([string]$Path, [string]$Kind) {
    $saved = Read-DefenderState
    Assert ((ConvertTo-DefenderPath $Path) -in $saved[$Kind]) 'Mutation occurred without prior durable ownership.'
}
function Add-MpPreference {
    [CmdletBinding()]param([string]$ExclusionPath, [string]$ExclusionProcess)
    Assert ([bool]$ExclusionPath -xor [bool]$ExclusionProcess) 'Exactly one scoped preference parameter is required.'
    if ($ExclusionProcess) {
        $entry = $ExclusionProcess
        Assert-Journal $entry 'added_processes'
        $model.ProcessAdds.Add($entry)
        $collection = $model.Processes
    } else {
        $entry = $ExclusionPath
        Assert-Journal $entry 'added_paths'
        $model.Adds.Add($entry)
        $collection = $model.Paths
    }
    if ($entry -eq $model.FailAdd) { throw 'mock Add denied by policy' }
    if ($entry -ne $model.IgnoreAdd) { $collection.Add($entry) }
    if ($entry -eq $model.PartialAdd) { throw 'mock Add mutated then failed' }
}
function Remove-MpPreference {
    [CmdletBinding()]param([string]$ExclusionPath, [string]$ExclusionProcess)
    Assert ([bool]$ExclusionPath -xor [bool]$ExclusionProcess) 'Exactly one scoped preference parameter is required.'
    if ($ExclusionProcess) {
        $entry = $ExclusionProcess
        Assert-Journal $entry 'added_processes'
        $model.ProcessRemoves.Add($entry)
        $collection = $model.Processes
    } else {
        $entry = $ExclusionPath
        Assert-Journal $entry 'added_paths'
        $model.Removes.Add($entry)
        $collection = $model.Paths
    }
    if ($entry -eq $model.FailRemove) { throw 'mock Remove denied' }
    if ($entry -ne $model.IgnoreRemove) { $null = $collection.Remove($entry) }
}
function Reset-Case([string]$Name, [string[]]$Existing = @(), [string[]]$ExistingProcesses = @()) {
    $script:StateDir = Join-Path $root $Name
    $script:stateFile = Join-Path $StateDir 'saved_state.json'
    $script:WorkloadDrive = ''
    $script:Action = 'Apply'
    $script:PythonVersion = '3.13.17'
    $model.Paths.Clear(); $model.Adds.Clear(); $model.Removes.Clear()
    $model.Processes.Clear(); $model.ProcessAdds.Clear(); $model.ProcessRemoves.Clear()
    foreach ($entry in $Existing) { $model.Paths.Add($entry) }
    foreach ($entry in $ExistingProcesses) { $model.Processes.Add($entry) }
    $model.Reads = 0; $model.FailRead = 0
    $model.HiddenKind = ''; $model.HiddenRead = 0
    $model.Home = ''; $model.NoHome = $false; $model.RuntimeSuffix = '-arm'
    $model.Git = ''; $model.GitFiles = @(); $model.Link = ''; $model.LinkTarget = ''
    foreach ($key in 'FailAdd', 'PartialAdd', 'IgnoreAdd', 'IgnoreRemove', 'FailRemove', 'MissingTarget', 'ReparseTarget') { $model[$key] = '' }
}
function Expect-Failure([scriptblock]$Body, [string]$Message) {
    $caught = $false
    try { & $Body } catch {
        $caught = $true
        Assert ($_.Exception.Message -like "*$Message*") "Wrong failure: $($_.Exception.Message)"
    }
    Assert $caught "Expected failure: $Message"
}
try {
    Reset-Case 'off-no-state'
    $Action = 'Restore'
    Invoke-FastApiDefender
    Assert ($model.Reads -eq 0 -and $model.Adds.Count -eq 0 -and $model.Removes.Count -eq 0) 'No-state Restore touched Defender.'
    Assert (-not (Test-Path -LiteralPath $StateDir)) 'No-state Restore created state files.'

    foreach ($kind in 'ExclusionPath', 'ExclusionProcess') {
        Reset-Case "hidden-initial-$kind"
        $model.HiddenKind = $kind; $model.HiddenRead = 1
        Expect-Failure { Invoke-FastApiDefender } "Defender $kind is hidden"
        Assert ($model.Adds.Count + $model.ProcessAdds.Count + $model.Removes.Count + $model.ProcessRemoves.Count -eq 0) 'Hidden exclusions reached mutation.'
        Assert (-not (Test-Path -LiteralPath $stateFile)) 'Hidden exclusions were journaled as an empty original list.'

        Reset-Case "hidden-apply-readback-$kind"
        $model.HiddenKind = $kind; $model.HiddenRead = 2
        Expect-Failure { Invoke-FastApiDefender } 'administrator privileges'
        Assert ($model.Paths.Count + $model.Processes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Hidden Apply readback did not roll back.'

        Reset-Case "hidden-restore-$kind"
        Invoke-FastApiDefender
        $model.HiddenKind = $kind; $model.HiddenRead = $model.Reads + 1
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } "Defender $kind is hidden"
        Assert ((Test-Path -LiteralPath $stateFile) -and $model.Removes.Count + $model.ProcessRemoves.Count -eq 0) 'Hidden Restore readback lost ownership or removed unverified entries.'
        $model.HiddenKind = ''
        Invoke-FastApiDefender
        Assert ($model.Paths.Count + $model.Processes.Count -eq 0) 'Restore did not recover after readable preferences returned.'

        Reset-Case "hidden-restore-verification-$kind"
        Invoke-FastApiDefender
        $model.HiddenKind = $kind; $model.HiddenRead = $model.Reads + 2
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } "Defender $kind is hidden"
        Assert ((Test-Path -LiteralPath $stateFile) -and $model.Paths.Count + $model.Processes.Count -eq 0) 'Unverifiable removal discarded recovery state.'
        $model.HiddenKind = ''
        Invoke-FastApiDefender
        Assert (-not (Test-Path -LiteralPath $stateFile)) 'Readable removal verification did not clear recovered state.'
    }

    Reset-Case 'default-preexisting' @('Q:/FASTAPI/', 'Q:\unrelated') @('Q:/HOBL_BIN/fast_api_resources/.venv-3.13.17/Scripts/PYTHON.EXE', 'python.exe', 'Q:\external\git.exe')
    Invoke-FastApiDefender
    $state = Read-DefenderState
    Assert ($state.added_paths.Count -eq 1 -and $state.added_paths[0] -eq 'q:\hobl_bin\fast_api_resources') 'Pre-existing normalized exclusion was adopted.'
    Assert ($state.added_processes.Count -eq 2 -and $model.ProcessAdds.Count -eq 2) 'Pre-existing exact process was adopted or bare-name exclusion suppressed required full-path entries.'
    Assert ($model.Adds.Count -eq 1) 'Pre-existing exclusion redundantly added.'
    $original = [IO.File]::ReadAllBytes($stateFile)
    $model.Paths.Add('Q:\new-external-exclusion')
    $model.Processes.Add('Q:\external\other.exe')
    Invoke-FastApiDefender
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq [Convert]::ToBase64String($original)) 'Repeated Apply overwrote the original journal.'
    Assert ($model.Adds.Count -eq 1) 'Repeated Apply re-added active paths.'
    Assert ($model.ProcessAdds.Count -eq 2) 'Repeated Apply re-added active processes.'
    $Action = 'Restore'
    Invoke-FastApiDefender
    Invoke-FastApiDefender
    Assert (($model.Paths -join '|') -eq 'Q:/FASTAPI/|Q:\unrelated|Q:\new-external-exclusion') 'Restore changed exclusions not owned by this helper.'
    Assert (($model.Processes -join '|') -eq 'Q:/HOBL_BIN/fast_api_resources/.venv-3.13.17/Scripts/PYTHON.EXE|python.exe|Q:\external\git.exe|Q:\external\other.exe') 'Restore changed pre-existing/external process exclusions.'
    Assert (-not (Test-Path -LiteralPath $stateFile) -and $model.Removes.Count -eq 1) 'Verified Restore did not clear pending state/idempotency failed.'

    Reset-Case 'all-preexisting' @('q:\FASTAPI\', 'Q:\hobl_bin\FAST_API_RESOURCES') @(
        'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe',
        'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe', 'q:\custom python\Python-3.13.17\python.exe')
    Invoke-FastApiDefender
    Assert ((Read-DefenderState).added_paths.Count + (Read-DefenderState).added_processes.Count -eq 0) 'All-preexisting entries became helper-owned.'
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert ($model.Adds.Count + $model.Removes.Count + $model.ProcessAdds.Count + $model.ProcessRemoves.Count -eq 0) 'Pre-existing-only run mutated Defender.'

    Reset-Case 'drive'
    $WorkloadDrive = 'Q:'
    Invoke-FastApiDefender
    Assert (($model.Adds -join ',') -eq 'q:\hobl_workloads\fast_api') 'Drive-scoped exclusion was too broad.'
    Assert (($model.ProcessAdds -join '|') -eq 'q:\hobl_workloads\fast_api\.venv-3.13.17\scripts\python.exe|q:\hobl_workloads\fast_api\.venv-3.13.17\scripts\uv.exe|q:\hobl_workloads\fast_api\python-3.13.17-arm\python.exe') 'Private runtime process paths are not exact.'
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert ($model.Paths.Count + $model.Processes.Count -eq 0) 'Drive exclusions were not restored.'

    foreach ($version in '3.12.10', '3.13.17', '3.14.10', '3.15.2') {
        foreach ($suffix in '', '-arm') {
            Reset-Case "version-$version$suffix"
            $PythonVersion = $version
            $WorkloadDrive = 'Q:'
            $model.RuntimeSuffix = $suffix
            $targets = Get-DefenderTargets
            $venv = if ($version -eq '3.12.10') { '.venv' } else { ".venv-$version" }
            Assert ($targets.processes[0] -eq "q:\hobl_workloads\fast_api\$venv\scripts\python.exe") 'Wrong versioned venv process.'
            Assert ($targets.processes[2] -eq "q:\hobl_workloads\fast_api\python-$version$suffix\python.exe") 'Base executable did not follow prepared runtime home.'
        }
    }
    Reset-Case 'home-absent'
    $model.NoHome = $true
    Assert ((Get-DefenderTargets).processes.Count -eq 2) 'Absent home invented a base Python executable.'
    $WorkloadDrive = 'Q:'
    Expect-Failure { Get-DefenderTargets } 'base Python is missing'
    Reset-Case 'wrong-home'
    $WorkloadDrive = 'Q:'
    $model.Home = 'Q:\hobl_workloads\fast_api\python-3.14.10-arm'
    Expect-Failure { Invoke-FastApiDefender } 'matching private workload runtime'
    Assert ($model.Reads -eq 0) 'Wrong-runtime config reached Defender.'

    Reset-Case 'git-paths' @() @('Q:\Git Tools\cmd\git.exe', 'git.exe')
    $model.Git = 'Q:\Git Tools\cmd\git.exe'
    $model.GitFiles = @($model.Git, 'Q:\Git Tools\clangarm64\bin\git.exe', 'Q:\Git Tools\usr\bin\git.exe')
    $model.Git = @($model.Git, 'Q:\shadow\git.exe')
    $model.GitFiles += 'Q:\shadow\git.exe'
    Invoke-FastApiDefender
    Assert ($model.ProcessAdds -contains 'q:\git tools\clangarm64\bin\git.exe') 'Real Git companion was not excluded.'
    Assert ($model.ProcessAdds -notcontains 'q:\git tools\mingw64\bin\git.exe') 'Missing Git companion was invented.'
    Assert ($model.ProcessAdds -notcontains 'git.exe' -and $model.ProcessAdds -notcontains 'q:\git tools\cmd\git.exe') 'Bare/existing Git entry was added.'
    Assert ($model.ProcessAdds -notcontains 'q:\shadow\git.exe') 'Git discovery did not preserve PATH precedence.'
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert (($model.Processes -join '|') -eq 'Q:\Git Tools\cmd\git.exe|git.exe') 'Git restore removed pre-existing exclusions.'
    Reset-Case 'git-reparse'
    $model.Git = 'Q:\Git Tools\cmd\git.exe'; $model.GitFiles = @($model.Git); $model.ReparseTarget = $model.Git
    Expect-Failure { Invoke-FastApiDefender } 'reparse-point'
    Assert ($model.ProcessAdds.Count -eq 0) 'Reparse Git reached Defender.'
    Reset-Case 'git-partial'
    $model.Git = 'Q:\Git Tools\cmd\git.exe'; $model.GitFiles = @($model.Git); $model.PartialAdd = $model.Git
    Expect-Failure { Invoke-FastApiDefender } 'rolled back'
    Assert ($model.Paths.Count + $model.Processes.Count -eq 0) 'Partial Git Apply left exclusions.'

    Reset-Case 'recoverable-launcher-link'
    $model.Link = 'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe'
    $model.LinkTarget = 'q:\custom python\Python-3.13.17\python.exe'
    Invoke-FastApiDefender
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert ($model.Processes.Count -eq 0) 'Recoverable launcher link could not be excluded/restored.'
    Reset-Case 'arbitrary-launcher-link'
    $model.Link = 'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe'
    $model.LinkTarget = 'q:\wrong\python.exe'
    Expect-Failure { Invoke-FastApiDefender } 'validated base'
    Assert ($model.Reads -eq 0) 'Arbitrary launcher link reached Defender.'
    Reset-Case 'unowned-launcher-link'
    $model.Link = 'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe'
    $model.LinkTarget = 'q:\custom python\Python-3.13.17\python.exe'
    $model.MissingTarget = "$($model.Link).launcher.bak"
    Expect-Failure { Invoke-FastApiDefender } 'missing'
    Assert ($model.Reads -eq 0) 'Launcher link without backup reached Defender.'

    foreach ($failure in 'FailAdd', 'PartialAdd', 'IgnoreAdd', 'FailRead') {
        Reset-Case $failure
        if ($failure -eq 'FailRead') { $model.FailRead = 2 }
        else { $model[$failure] = 'q:\hobl_bin\fast_api_resources' }
        Expect-Failure { Invoke-FastApiDefender } 'rolled back'
        Assert ($model.Paths.Count + $model.Processes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) "$failure left partial exclusions after rollback."
    }

    foreach ($failure in 'FailAdd', 'PartialAdd', 'IgnoreAdd') {
        Reset-Case "process-$failure"
        $model[$failure] = 'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe'
        Expect-Failure { Invoke-FastApiDefender } 'rolled back'
        Assert ($model.Paths.Count + $model.Processes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Process failure left partial path/process exclusions.'
        Assert ($model.Adds.Count -eq 2 -and $model.ProcessAdds.Count -ge 2) 'Process failure did not exercise a partial path+process transaction.'
    }

    Reset-Case 'query-failure'
    $model.FailRead = 1
    Expect-Failure { Invoke-FastApiDefender } 'read denied'
    Assert ($model.Adds.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Failed initial query wrote preferences/state.'

    & {
        Reset-Case 'publish-failure'
        function Save-DefenderState { param($State) throw 'mock durable journal write denied' }
        Expect-Failure { Invoke-FastApiDefender } 'journal write denied'
        Assert ($model.Adds.Count -eq 0 -and $model.Removes.Count -eq 0) 'Preferences changed before durable ownership was published.'
    }

    Reset-Case 'failed-rollback'
    $model.PartialAdd = 'q:\hobl_bin\fast_api_resources'
    $model.IgnoreRemove = 'q:\fastapi'
    Expect-Failure { Invoke-FastApiDefender } 'rollback also failed'
    Assert (Test-Path -LiteralPath $stateFile) 'Unverified rollback lost its journal.'
    $model.IgnoreRemove = ''
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert ($model.Paths.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Retry failed to recover partial rollback.'

    foreach ($failure in 'IgnoreRemove', 'FailRemove', 'FailRead') {
        Reset-Case "restore-$failure"
        Invoke-FastApiDefender
        if ($failure -eq 'FailRead') { $model.FailRead = $model.Reads + 2 }
        else { $model[$failure] = 'q:\fastapi' }
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } $(if ($failure -eq 'FailRead') { 'read denied' } else { 'Restore failed' })
        Assert (Test-Path -LiteralPath $stateFile) 'Failed Restore deleted recoverable ownership.'
        $model.FailRead = 0; $model.IgnoreRemove = ''; $model.FailRemove = ''
        Invoke-FastApiDefender
        Assert ($model.Paths.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Restore retry was not idempotent.'
    }

    foreach ($failure in 'IgnoreRemove', 'FailRemove') {
        Reset-Case "process-restore-$failure"
        Invoke-FastApiDefender
        $model[$failure] = 'q:\custom python\python-3.13.17\python.exe'
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } 'Restore failed'
        Assert (Test-Path -LiteralPath $stateFile) 'Unverified process Restore discarded recovery state.'
        Assert ($model.Paths.Count -eq 0 -and $model.Processes.Count -eq 1) 'Restore did not continue removing independent owned entries.'
        $model.IgnoreRemove = ''; $model.FailRemove = ''
        Invoke-FastApiDefender
        Assert ($model.Processes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Process Restore retry failed.'
    }

    Reset-Case 'interrupted-apply'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    $targets = Get-DefenderTargets
    $journal = @{ version = 1; python_version = $PythonVersion; paths = $targets.paths; processes = $targets.processes
                  added_paths = $targets.paths; added_processes = $targets.processes }
    Save-DefenderState $journal
    $original = Get-Content -LiteralPath $stateFile -Raw
    $model.Paths.Add('q:\fastapi') # Simulate a crash between the two additions.
    $model.Processes.Add($targets.processes[0])
    Invoke-FastApiDefender
    Assert ((Get-Content -LiteralPath $stateFile -Raw) -eq $original) 'Interrupted Apply lost the original owner list.'
    Assert (($model.Adds -join ',') -eq 'q:\hobl_bin\fast_api_resources') 'Recovery did not add only the missing owned path.'
    Assert ($model.ProcessAdds.Count -eq 2 -and $model.ProcessAdds -notcontains $targets.processes[0]) 'Recovery re-adopted a process exclusion from the interrupted Apply.'
    $WorkloadDrive = 'Q:'
    Expect-Failure { Invoke-FastApiDefender } 'targets changed'
    $Action = 'Restore'; Invoke-FastApiDefender
    Assert ($model.Paths.Count + $model.Processes.Count -eq 0) 'Crash recovery failed.'

    Reset-Case 'crash-before-add'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    Save-DefenderState $journal
    $Action = 'Restore'
    Invoke-FastApiDefender
    Assert ($model.Removes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Write-ahead-only crash did not recover without mutations.'

    Reset-Case 'missing-preexisting' @('q:\fastapi')
    Invoke-FastApiDefender
    $null = $model.Paths.Remove('q:\fastapi')
    Expect-Failure { Invoke-FastApiDefender } 'refusing to adopt'
    Assert ($model.Adds -notcontains 'q:\fastapi') 'Reapply adopted a formerly pre-existing exclusion.'

    foreach ($property in 'MissingTarget', 'ReparseTarget') {
        Reset-Case $property
        $model[$property] = 'q:\fastapi'
        Expect-Failure { Invoke-FastApiDefender } $(if ($property -eq 'MissingTarget') { 'missing' } else { 'reparse-point' })
        Assert ($model.Reads -eq 0 -and $model.Adds.Count -eq 0) 'Unsafe target reached Defender.'
        Reset-Case "process-$property"
        $model[$property] = 'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe'
        Expect-Failure { Invoke-FastApiDefender } $(if ($property -eq 'MissingTarget') { 'missing' } else { 'reparse-point' })
        Assert ($model.Reads -eq 0) 'Missing/reparse executable reached Defender.'
    }
    Reset-Case 'unsafe-state'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    @{ version = 1; python_version = $PythonVersion; paths = @('q:\'); processes = $journal.processes
       added_paths = @('q:\'); added_processes = @() } | ConvertTo-Json | Set-Content -LiteralPath $stateFile
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'non-FastAPI'
    Assert ($model.Reads -eq 0 -and $model.Removes.Count -eq 0 -and (Test-Path -LiteralPath $stateFile)) 'Invalid journal reached Defender or was destroyed.'
    Set-Content -LiteralPath $stateFile -Value '{bad-json'
    Expect-Failure { Invoke-FastApiDefender } ''
    Assert ($model.Removes.Count -eq 0 -and (Test-Path -LiteralPath $stateFile)) 'Corrupt journal was silently discarded.'

    Reset-Case 'foreign-ownership'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    @{ version = 1; python_version = $PythonVersion; paths = $journal.paths; processes = $journal.processes
       added_paths = @('q:\hobl_workloads\fast_api'); added_processes = @() } | ConvertTo-Json | Set-Content -LiteralPath $stateFile
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'ownership'
    Assert ($model.Reads -eq 0 -and $model.Removes.Count -eq 0) 'Journal ownership escaped its recorded targets.'

    foreach ($unsafe in 'python.exe', 'uv.exe', 'git.exe', 'q:\*\python.exe') {
        Reset-Case ([guid]::NewGuid().ToString())
        New-Item -ItemType Directory -Path $StateDir | Out-Null
        $bad = @{ version = 1; python_version = $PythonVersion; paths = $journal.paths; processes = @($unsafe, $journal.processes[1])
                  added_paths = @(); added_processes = @($unsafe) }
        $bad | ConvertTo-Json | Set-Content -LiteralPath $stateFile
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } 'exact full'
        Assert ($model.Reads -eq 0 -and $model.ProcessRemoves.Count -eq 0) 'Bare-name or git/wildcard process reached Defender.'
    }

    Reset-Case 'state-reparse'
    $originalStateDir = (New-Item -ItemType Directory -Path (Join-Path $root 'real-state')).FullName
    $journal | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $originalStateDir 'saved_state.json')
    New-Item -ItemType Junction -Path $StateDir -Target $originalStateDir | Out-Null
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'reparse-point'
    Assert ($model.Reads -eq 0 -and $model.Removes.Count -eq 0) 'Reparse recovery state reached Defender.'
    [IO.Directory]::Delete($StateDir) # Remove only the junction, including on Windows PowerShell 5.1.

    Reset-Case 'lock'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    $held = [IO.File]::Open((Join-Path $StateDir 'state.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { Expect-Failure { Invoke-FastApiDefender } '' }
    finally { $held.Dispose() }
    Assert ($model.Reads -eq 0 -and $model.Adds.Count -eq 0) 'Concurrent transaction touched Defender.'
    Write-Host "PASS PowerShell $($PSVersionTable.PSVersion): scoped Defender Apply/Restore, ownership, write-ahead recovery, failure verification and path/lock guards; all Defender cmdlets mocked."
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
}
