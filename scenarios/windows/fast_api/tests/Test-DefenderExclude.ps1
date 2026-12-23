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

$binding = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n`$Action")
Assert ((& $binding -Action Apply) -eq 'Apply') 'Action parameter binding failed.'
Assert ((& $binding -Action Restore) -eq 'Restore') 'Restore parameter binding failed.'
# Optional legacy parameters remain accepted for backward compatibility.
Assert ((& $binding -Action Apply -PythonVersion '3.13.17' -WorkloadDrive 'E:') -eq 'Apply') 'Optional legacy parameters rejected.'

foreach ($definition in $ast.EndBlock.Statements | Where-Object { $_ -is [Management.Automation.Language.FunctionDefinitionAst] }) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
foreach ($varAssign in '$extensionKind =', '$legacyKinds =', '$allKinds =') {
    . ([scriptblock]::Create(($ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith($varAssign) }).Extent.Text))
}

$root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-defender-test-' + [guid]::NewGuid()))).FullName
$model = @{
    Extensions = [Collections.Generic.List[string]]::new()
    ExtensionAdds = [Collections.Generic.List[string]]::new()
    ExtensionRemoves = [Collections.Generic.List[string]]::new()
    Paths = [Collections.Generic.List[string]]::new()
    PathAdds = [Collections.Generic.List[string]]::new()
    PathRemoves = [Collections.Generic.List[string]]::new()
    Processes = [Collections.Generic.List[string]]::new()
    ProcessAdds = [Collections.Generic.List[string]]::new()
    ProcessRemoves = [Collections.Generic.List[string]]::new()
    Reads = 0; FailRead = 0
    FailAdd = ''; PartialAdd = ''; IgnoreAdd = ''; IgnoreRemove = ''; FailRemove = ''
    HiddenKind = ''; HiddenRead = 0
    StoreWithoutDot = $false
}

function Get-MpPreference {
    [CmdletBinding()]param()
    $model.Reads++
    if ($model.Reads -eq $model.FailRead) { throw 'mock preference read denied' }
    $values = @{
        ExclusionExtension = $model.Extensions.ToArray()
        ExclusionPath = $model.Paths.ToArray()
        ExclusionProcess = $model.Processes.ToArray()
        DisableRealtimeMonitoring = $false
    }
    if ($model.HiddenKind -and $model.Reads -eq $model.HiddenRead) {
        $values[$model.HiddenKind] = @('N/A: Must be an administrator to view exclusions')
    }
    [pscustomobject]$values
}

function Assert-Journal([string]$Entry, [string]$Kind) {
    $saved = Read-DefenderState
    if ($Kind -eq 'added_extensions') {
        $keys = @($saved.added_extensions | ForEach-Object { ConvertTo-DefenderExtension $_ })
        Assert ((ConvertTo-DefenderExtension $Entry) -in $keys) 'Extension mutation occurred without prior durable ownership.'
    } else {
        Assert ((ConvertTo-DefenderPath $Entry) -in $saved[$Kind]) 'Legacy mutation occurred without prior durable ownership.'
    }
}

function Add-MpPreference {
    [CmdletBinding()]param([string]$ExclusionExtension, [string]$ExclusionPath, [string]$ExclusionProcess)
    $count = [int][bool]$ExclusionExtension + [int][bool]$ExclusionPath + [int][bool]$ExclusionProcess
    Assert ($count -eq 1) 'Exactly one scoped preference parameter is required.'
    if ($Mode -eq 'pyc') {
        Assert (-not $ExclusionPath -and -not $ExclusionProcess) 'Apply (pyc) must NEVER add ExclusionPath or ExclusionProcess.'
    }
    if ($ExclusionExtension) {
        Assert-Journal $ExclusionExtension 'added_extensions'
        $model.ExtensionAdds.Add($ExclusionExtension)
        if ($ExclusionExtension -eq $model.FailAdd) { throw 'mock Add denied by policy' }
        if ($ExclusionExtension -ne $model.IgnoreAdd) {
            $stored = if ($model.StoreWithoutDot) { $ExclusionExtension.TrimStart('.') } else { $ExclusionExtension }
            $model.Extensions.Add($stored)
        }
        if ($ExclusionExtension -eq $model.PartialAdd) { throw 'mock Add mutated then failed' }
    } elseif ($ExclusionPath) {
        Assert-Journal $ExclusionPath 'added_paths'
        $model.PathAdds.Add($ExclusionPath)
        if ($ExclusionPath -eq $model.FailAdd) { throw 'mock Add denied by policy' }
        if ($ExclusionPath -ne $model.IgnoreAdd) { $model.Paths.Add($ExclusionPath) }
        if ($ExclusionPath -eq $model.PartialAdd) { throw 'mock Add mutated then failed' }
    } else {
        Assert-Journal $ExclusionProcess 'added_processes'
        $model.ProcessAdds.Add($ExclusionProcess)
        if ($ExclusionProcess -eq $model.FailAdd) { throw 'mock Add denied by policy' }
        if ($ExclusionProcess -ne $model.IgnoreAdd) { $model.Processes.Add($ExclusionProcess) }
        if ($ExclusionProcess -eq $model.PartialAdd) { throw 'mock Add mutated then failed' }
    }
}

function Remove-MpPreference {
    [CmdletBinding()]param([string]$ExclusionExtension, [string]$ExclusionPath, [string]$ExclusionProcess)
    $count = [int][bool]$ExclusionExtension + [int][bool]$ExclusionPath + [int][bool]$ExclusionProcess
    Assert ($count -eq 1) 'Exactly one scoped preference parameter is required.'
    if ($ExclusionExtension) {
        Assert-Journal $ExclusionExtension 'added_extensions'
        $model.ExtensionRemoves.Add($ExclusionExtension)
        if ($ExclusionExtension -eq $model.FailRemove -or (ConvertTo-DefenderExtension $ExclusionExtension) -eq $model.FailRemove) { throw 'mock Remove denied' }
        if ($ExclusionExtension -ne $model.IgnoreRemove -and (ConvertTo-DefenderExtension $ExclusionExtension) -ne $model.IgnoreRemove) {
            $null = $model.Extensions.Remove($ExclusionExtension)
        }
    } elseif ($ExclusionProcess) {
        Assert-Journal $ExclusionProcess 'added_processes'
        $model.ProcessRemoves.Add($ExclusionProcess)
        if ($ExclusionProcess -eq $model.FailRemove) { throw 'mock Remove denied' }
        if ($ExclusionProcess -ne $model.IgnoreRemove) { $null = $model.Processes.Remove($ExclusionProcess) }
    } else {
        Assert-Journal $ExclusionPath 'added_paths'
        $model.PathRemoves.Add($ExclusionPath)
        if ($ExclusionPath -eq $model.FailRemove) { throw 'mock Remove denied' }
        if ($ExclusionPath -ne $model.IgnoreRemove) { $null = $model.Paths.Remove($ExclusionPath) }
    }
}

function Reset-Case([string]$Name, [string[]]$ExistingExtensions = @(), [string[]]$ExistingPaths = @(), [string[]]$ExistingProcesses = @()) {
    $script:StateDir = Join-Path $root $Name
    $script:stateFile = Join-Path $StateDir 'saved_state.json'
    $script:WorkloadDrive = ''
    $script:Action = 'Apply'
    $script:Mode = 'pyc'
    $script:PythonVersion = '3.13.17'
    foreach ($list in $model.Extensions, $model.ExtensionAdds, $model.ExtensionRemoves,
                      $model.Paths, $model.PathAdds, $model.PathRemoves,
                      $model.Processes, $model.ProcessAdds, $model.ProcessRemoves) {
        $list.Clear()
    }
    foreach ($entry in $ExistingExtensions) { $model.Extensions.Add($entry) }
    foreach ($entry in $ExistingPaths) { $model.Paths.Add($entry) }
    foreach ($entry in $ExistingProcesses) { $model.Processes.Add($entry) }
    $model.Reads = 0; $model.FailRead = 0
    $model.HiddenKind = ''; $model.HiddenRead = 0
    $model.StoreWithoutDot = $false
    foreach ($key in 'FailAdd', 'PartialAdd', 'IgnoreAdd', 'IgnoreRemove', 'FailRemove') { $model[$key] = '' }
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
    # 1. No-state Restore never touches Defender or creates state dir.
    Reset-Case 'off-no-state'
    $Action = 'Restore'
    Invoke-FastApiDefender
    Assert ($model.Reads -eq 0 -and $model.ExtensionAdds.Count -eq 0 -and $model.ExtensionRemoves.Count -eq 0) 'No-state Restore touched Defender.'
    Assert (-not (Test-Path -LiteralPath $StateDir)) 'No-state Restore created state files.'

    # 2. Clean Apply + Restore of ONLY .pyc (zero ExclusionPath / ExclusionProcess mutations), plus dot-vs-nodot readback!
    foreach ($storeNoDot in $false, $true) {
        Reset-Case "clean-pyc-nodot-$storeNoDot" @('.log', 'tmp') @('C:\keep') @('C:\keep\app.exe')
        $model.StoreWithoutDot = $storeNoDot
        $applyOut = @(Invoke-FastApiDefender) -join "`n"
        Assert ($applyOut -eq 'Defender Apply verified; extensions: .pyc; paths: none; processes: none; realtime protection unchanged.') "Unexpected Apply output: $applyOut"
        Assert ($model.ExtensionAdds.Count -eq 1 -and $model.ExtensionAdds[0] -eq '.pyc') 'Apply did not add exactly .pyc.'
        Assert ($model.PathAdds.Count -eq 0 -and $model.ProcessAdds.Count -eq 0) 'Apply touched path or process exclusions.'
        $saved = Read-DefenderState
        Assert ($saved.version -eq 2 -and ($saved.extensions -join ',') -eq '.pyc' -and ($saved.added_extensions -join ',') -eq '.pyc') 'Saved v2 state mismatch.'

        # Repeated Apply preserves original journal byte-for-byte and does not re-add.
        $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
        $model.Extensions.Add('.bak')
        $null = Invoke-FastApiDefender
        Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Repeated Apply overwrote journal.'
        Assert ($model.ExtensionAdds.Count -eq 1) 'Repeated Apply redundantly re-added .pyc.'

        # Restore removes the exact original string Defender returned ('.pyc' or 'pyc') and leaves unrelated entries intact.
        $Action = 'Restore'
        $restoreOut = @(Invoke-FastApiDefender) -join "`n"
        Assert ($restoreOut -eq 'Defender Restore verified; helper-owned extensions: .pyc') "Unexpected Restore output: $restoreOut"
        $expectedRemoved = if ($storeNoDot) { 'pyc' } else { '.pyc' }
        Assert ($model.ExtensionRemoves.Count -eq 1 -and $model.ExtensionRemoves[0] -eq $expectedRemoved) "Restore did not remove exact Defender string ($expectedRemoved)."
        Assert (($model.Extensions -join '|') -eq '.log|tmp|.bak') 'Restore modified unrelated extension exclusions.'
        Assert (($model.Paths -join '|') -eq 'C:\keep' -and ($model.Processes -join '|') -eq 'C:\keep\app.exe') 'Restore touched path/process exclusions.'
        Assert (-not (Test-Path -LiteralPath $stateFile)) 'Verified Restore did not remove saved_state.json.'
        # Idempotent second Restore.
        Invoke-FastApiDefender
        Assert ($model.ExtensionRemoves.Count -eq 1) 'Repeated Restore mutated Defender.'
    }

    # 3. Pre-existing .pyc / pyc / .PYC / PYC is preserved (neither added nor removed).
    foreach ($existing in '.pyc', 'pyc', '.PYC', 'PYC', ' .pyc ') {
        Reset-Case ("preexisting-" + [guid]::NewGuid().ToString('N')) @($existing, '.tmp')
        $null = Invoke-FastApiDefender
        $saved = Read-DefenderState
        Assert ($saved.version -eq 2 -and $saved.added_extensions.Count -eq 0) "Pre-existing '$existing' was wrongly adopted."
        Assert ($model.ExtensionAdds.Count -eq 0) "Pre-existing '$existing' was redundantly added."
        $Action = 'Restore'
        $restoreOut = @(Invoke-FastApiDefender) -join "`n"
        Assert ($restoreOut -eq 'Defender Restore verified; helper-owned extensions: ') "Unexpected pre-existing Restore output: $restoreOut"
        Assert ($model.ExtensionRemoves.Count -eq 0 -and ($model.Extensions -join '|') -eq "$existing|.tmp") "Pre-existing '$existing' was removed."
    }

    # 4. Hidden ExclusionExtension (N/A) at initial read, Apply readback, Restore read, and Restore verification read.
    Reset-Case 'hidden-initial'
    $model.HiddenKind = 'ExclusionExtension'; $model.HiddenRead = 1
    Expect-Failure { Invoke-FastApiDefender } 'Defender ExclusionExtension is hidden'
    Assert ($model.ExtensionAdds.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Hidden initial read mutated Defender or wrote state.'

    Reset-Case 'hidden-apply-readback'
    $model.HiddenKind = 'ExclusionExtension'; $model.HiddenRead = 2
    Expect-Failure { Invoke-FastApiDefender } 'administrator privileges'
    Assert ($model.Extensions.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Hidden Apply readback did not roll back.'

    Reset-Case 'hidden-restore-initial'
    $null = Invoke-FastApiDefender
    $model.HiddenKind = 'ExclusionExtension'; $model.HiddenRead = $model.Reads + 1
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'Defender ExclusionExtension is hidden'
    Assert ((Test-Path -LiteralPath $stateFile) -and $model.ExtensionRemoves.Count -eq 0) 'Hidden Restore read lost ownership.'
    $model.HiddenKind = ''
    $null = Invoke-FastApiDefender
    Assert ($model.Extensions.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Restore retry after hidden read failed.'

    Reset-Case 'hidden-restore-verify'
    $null = Invoke-FastApiDefender
    $model.HiddenKind = 'ExclusionExtension'; $model.HiddenRead = $model.Reads + 2
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'Defender ExclusionExtension is hidden'
    Assert ((Test-Path -LiteralPath $stateFile) -and $model.Extensions.Count -eq 0) 'Hidden Restore verification discarded journal.'
    $model.HiddenKind = ''
    $null = Invoke-FastApiDefender
    Assert (-not (Test-Path -LiteralPath $stateFile)) 'Readable Restore verification did not clear journal.'

    # 5. Apply rollback on FailAdd / PartialAdd / IgnoreAdd / FailRead, plus failed-rollback retry recovery.
    foreach ($failure in 'FailAdd', 'PartialAdd', 'IgnoreAdd', 'FailRead') {
        Reset-Case "apply-$failure"
        if ($failure -eq 'FailRead') { $model.FailRead = 2 } else { $model[$failure] = '.pyc' }
        Expect-Failure { Invoke-FastApiDefender } 'rolled back'
        Assert ($model.Extensions.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) "$failure left partial extension or journal."
    }

    Reset-Case 'query-failure'
    $model.FailRead = 1
    Expect-Failure { Invoke-FastApiDefender } 'read denied'
    Assert ($model.ExtensionAdds.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Initial query failure mutated Defender/state.'

    & {
        Reset-Case 'publish-failure'
        function Save-DefenderState { param($State) throw 'mock durable journal write denied' }
        Expect-Failure { Invoke-FastApiDefender } 'journal write denied'
        Assert ($model.ExtensionAdds.Count -eq 0 -and $model.ExtensionRemoves.Count -eq 0) 'Preferences changed before durable journal write.'
    }

    Reset-Case 'failed-rollback'
    $model.PartialAdd = '.pyc'
    $model.IgnoreRemove = 'pyc'
    Expect-Failure { Invoke-FastApiDefender } 'rollback also failed'
    Assert (Test-Path -LiteralPath $stateFile) 'Failed rollback lost its journal.'
    $model.IgnoreRemove = ''
    $Action = 'Restore'
    $null = Invoke-FastApiDefender
    Assert ($model.Extensions.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Retry after failed rollback did not recover.'

    foreach ($failure in 'IgnoreRemove', 'FailRemove', 'FailRead') {
        Reset-Case "restore-$failure"
        $null = Invoke-FastApiDefender
        if ($failure -eq 'FailRead') { $model.FailRead = $model.Reads + 2 } else { $model[$failure] = 'pyc' }
        $Action = 'Restore'
        Expect-Failure { Invoke-FastApiDefender } $(if ($failure -eq 'FailRead') { 'read denied' } else { 'Restore failed' })
        Assert (Test-Path -LiteralPath $stateFile) 'Failed Restore deleted recoverable ownership.'
        $model.FailRead = 0; $model.IgnoreRemove = ''; $model.FailRemove = ''
        $null = Invoke-FastApiDefender
        Assert ($model.Extensions.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Restore retry was not idempotent.'
    }

    # 6. Crash recovery: write-ahead-only crash & missing-preexisting refusal.
    Reset-Case 'crash-before-add'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    Save-DefenderState @{ version = 2; extensions = @('.pyc'); added_extensions = @('.pyc') }
    $Action = 'Restore'
    $null = Invoke-FastApiDefender
    Assert ($model.ExtensionRemoves.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'Write-ahead-only crash did not recover cleanly.'

    Reset-Case 'missing-preexisting' @('.pyc')
    $null = Invoke-FastApiDefender
    $null = $model.Extensions.Remove('.pyc')
    Expect-Failure { Invoke-FastApiDefender } 'refusing to adopt'
    Assert ($model.ExtensionAdds.Count -eq 0) 'Reapply adopted a formerly pre-existing .pyc exclusion.'

    # 7. Strict extension validation & corrupt state guards.
    foreach ($badExt in '.py', '.exe', 'exe', '*', '.pyc ', '') {
        if ($badExt -eq '.pyc ') { continue }
        $threw = $false
        try { $null = Assert-DefenderExtension $badExt } catch { $threw = $_.Exception.Message -like '*non-.pyc*' }
        Assert $threw "Assert-DefenderExtension accepted unsafe extension '$badExt'."
    }
    Reset-Case 'unsafe-v2-state'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    @{ version = 2; extensions = @('.exe'); added_extensions = @('.exe') } | ConvertTo-Json | Set-Content -LiteralPath $stateFile
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'non-.pyc'
    Assert ($model.Reads -eq 0 -and $model.ExtensionRemoves.Count -eq 0 -and (Test-Path -LiteralPath $stateFile)) 'Unsafe v2 state reached Defender or was deleted.'
    Set-Content -LiteralPath $stateFile -Value '{bad-json'
    Expect-Failure { Invoke-FastApiDefender } ''
    Assert ($model.ExtensionRemoves.Count -eq 0 -and (Test-Path -LiteralPath $stateFile)) 'Corrupt journal was silently discarded.'

    # 8. Backward-compatible Restore of legacy version 1 saved_state.json (and refusal to Apply v2 while v1 is pending).
    Reset-Case 'legacy-v1-restore' @('.keep') @('Q:\fastapi', 'Q:\hobl_bin\fast_api_resources', 'Q:\unrelated') @(
        'Q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe',
        'Q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe',
        'Q:\keep\other.exe'
    )
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    $legacyJournal = @{
        version = 1
        python_version = '3.13.17'
        paths = @('q:\fastapi', 'q:\hobl_bin\fast_api_resources')
        processes = @(
            'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe',
            'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe'
        )
        added_paths = @('q:\fastapi', 'q:\hobl_bin\fast_api_resources')
        added_processes = @(
            'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\python.exe',
            'q:\hobl_bin\fast_api_resources\.venv-3.13.17\scripts\uv.exe'
        )
    }
    Save-DefenderState $legacyJournal
    # Applying v2 while v1 is pending must fail fast until Restore runs.
    Expect-Failure { Invoke-FastApiDefender } 'Pending legacy Defender state'
    Assert ($model.ExtensionAdds.Count -eq 0) 'v2 Apply proceeded while v1 state was pending.'
    # Restore cleans up legacy v1 paths/processes without touching unrelated paths/processes or extensions.
    $Action = 'Restore'
    $legacyOut = @(Invoke-FastApiDefender) -join "`n"
    Assert ($legacyOut -like 'Defender Restore verified; helper-owned paths:*processes:*') "Unexpected legacy v1 Restore output: $legacyOut"
    Assert (($model.Paths -join '|') -eq 'Q:\unrelated') 'Legacy v1 Restore removed unrelated path.'
    Assert (($model.Processes -join '|') -eq 'Q:\keep\other.exe') 'Legacy v1 Restore removed unrelated process.'
    Assert (($model.Extensions -join '|') -eq '.keep' -and $model.ExtensionRemoves.Count -eq 0) 'Legacy v1 Restore touched extensions.'
    Assert (-not (Test-Path -LiteralPath $stateFile)) 'Legacy v1 Restore did not remove saved_state.json.'

    # 9. Reparse-point state directory & exclusive state.lock guards.
    Reset-Case 'state-reparse'
    $originalStateDir = (New-Item -ItemType Directory -Path (Join-Path $root 'real-state')).FullName
    @{ version = 2; extensions = @('.pyc'); added_extensions = @('.pyc') } | ConvertTo-Json |
        Set-Content -LiteralPath (Join-Path $originalStateDir 'saved_state.json')
    New-Item -ItemType Junction -Path $StateDir -Target $originalStateDir | Out-Null
    $Action = 'Restore'
    Expect-Failure { Invoke-FastApiDefender } 'reparse-point'
    Assert ($model.Reads -eq 0 -and $model.ExtensionRemoves.Count -eq 0) 'Reparse recovery state reached Defender.'
    [IO.Directory]::Delete($StateDir)

    Reset-Case 'lock'
    New-Item -ItemType Directory -Path $StateDir | Out-Null
    $held = [IO.File]::Open((Join-Path $StateDir 'state.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    try { Expect-Failure { Invoke-FastApiDefender } '' }
    finally { $held.Dispose() }
    Assert ($model.Reads -eq 0 -and $model.ExtensionAdds.Count -eq 0) 'Concurrent transaction touched Defender.'

    # 10. Mode=full v3 Apply + Restore + Rollback (mocked targets).
    & {
        $fullTargets = @{
            extensions = @('.pyc')
            paths = @('d:\hobl_workloads\fast_api', 'c:\users\pwrdut\.pyenv\pyenv-win\versions\3.13.17-arm', 'c:\program files\git')
            processes = @(
                'd:\hobl_workloads\fast_api\.venv-3.13.17\scripts\python.exe',
                'd:\hobl_workloads\fast_api\.venv-3.13.17\scripts\uv.exe',
                'c:\users\pwrdut\.pyenv\pyenv-win\versions\3.13.17-arm\python.exe',
                'd:\hobl_workloads\fast_api\python-3.13.17-arm\python.exe',
                'c:\program files\git\clangarm64\bin\git.exe'
            )
        }
        function Get-DefenderFullTargets { return $fullTargets }
        Reset-Case 'full-v3-clean' @('.keep') @('C:\keep', 'C:\Program Files\Git') @('C:\keep\app.exe')
        $script:Mode = 'full'
        $fullOut = @(Invoke-FastApiDefender) -join "`n"
        Assert ($fullOut -like 'Defender Apply verified (full);*') "Unexpected full Apply output: $fullOut"
        $saved = Read-DefenderState
        Assert ($saved.version -eq 3 -and $saved.added_extensions.Count -eq 1 -and $saved.added_paths.Count -eq 2 -and $saved.added_processes.Count -eq 5) 'v3 journal ownership mismatch.'
        Assert ($model.ExtensionAdds.Count -eq 1 -and $model.PathAdds.Count -eq 2 -and $model.ProcessAdds.Count -eq 5) 'v3 Apply did not skip pre-existing Git path or add remaining targets.'
        $script:Action = 'Restore'
        $restoreOut = @(Invoke-FastApiDefender) -join "`n"
        Assert ($restoreOut -like 'Defender Restore verified; helper-owned extensions:*paths:*processes:*') "Unexpected v3 Restore output: $restoreOut"
        Assert (($model.Extensions -join '|') -eq '.keep') 'v3 Restore altered pre-existing extensions.'
        Assert (($model.Paths -join '|') -eq 'C:\keep|C:\Program Files\Git') 'v3 Restore removed pre-existing paths.'
        Assert (($model.Processes -join '|') -eq 'C:\keep\app.exe') 'v3 Restore altered pre-existing processes.'
        Assert (-not (Test-Path -LiteralPath $stateFile)) 'v3 Restore left state file behind.'

        Reset-Case 'full-v3-rollback'
        $script:Mode = 'full'
        $model.FailAdd = 'd:\hobl_workloads\fast_api\python-3.13.17-arm\python.exe'
        Expect-Failure { Invoke-FastApiDefender } 'rolled back'
        Assert ($model.Extensions.Count -eq 0 -and $model.Paths.Count -eq 0 -and $model.Processes.Count -eq 0 -and -not (Test-Path -LiteralPath $stateFile)) 'v3 rollback leaked exclusions or journal.'
    }

    Write-Host "PASS PowerShell $($PSVersionTable.PSVersion): Defender ExclusionExtension (v2 .pyc) and full (v3) Apply/Restore, dot/nodot readback, ownership, rollback, legacy v1 recovery, and reparse/lock guards; all Defender cmdlets mocked."
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
}
