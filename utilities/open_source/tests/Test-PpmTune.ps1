# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

# Run with Windows PowerShell 5.1 and PowerShell 7. Real powercfg is never invoked.
$ErrorActionPreference = 'Stop'
$scriptFile = (Resolve-Path (Join-Path $PSScriptRoot '..\ppm_tune.ps1')).Path
$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($scriptFile, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw " ERROR - PPM script syntax: $errors" }
function Assert([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw " ERROR - $Message" }
}
$binding = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n@(`$CpMinCores, `$Epp, `$SchedPolicy)")
Assert ((& $binding -Action Apply) -join ',' -eq '100,0,2') 'Parameter defaults changed.'
foreach ($options in @(@{CpMinCores=-1}, @{CpMinCores=101}, @{Epp=-1}, @{Epp=101}, @{SchedPolicy=-1}, @{SchedPolicy=6})) {
    $rejected = $false
    try { & $binding -Action Apply @options | Out-Null } catch { $rejected = $true }
    Assert $rejected 'An out-of-range parameter was accepted.'
}

# Load only declarations and the read-only P/Invoke. Never run the script entrypoint.
foreach ($statement in $ast.EndBlock.Statements) {
    if ($statement -is [System.Management.Automation.Language.FunctionDefinitionAst] -or
        $statement.Extent.Text.StartsWith("if (-not ('HoblCpuSetProbe'")) {
        . ([scriptblock]::Create($statement.Extent.Text))
    }
}
$parked = [HoblCpuSetProbe]::DumpParked()
Assert ($parked -match 'SUMMARY: total=(\d+) parked=(\d+) awake=(\d+)') 'Live read-only CPU set probe returned no summary.'
Assert ([int]$Matches[1] -gt 0 -and ([int]$Matches[2] + [int]$Matches[3]) -eq [int]$Matches[1]) 'Live CPU set counts are inconsistent.'
Write-Host "PASS: PowerShell $($PSVersionTable.PSVersion), syntax/binding and live read-only $($parked.Split("`n")[0])"

$subProc = '54533251-82be-4824-96c1-47b60b740d00'
$bestPerfOverlay = 'ded574b5-45a0-4f42-8737-46345c09c238'
$schemeGuid = '381b4222-f694-41f0-9685-ff5bb260df2e'
$CpMinCores = 100
$Epp = 0
$SchedPolicy = 2
$Verify = '1'
$targetStatement = $ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith('$targets =') }
. ([scriptblock]::Create($targetStatement.Extent.Text))
$liveValues = Get-PpmValues (Invoke-PowerCfg @('/qh', 'SCHEME_CURRENT', $subProc))
Assert ($liveValues.Count -gt 0) 'Read-only localized powercfg output yielded no recognized AC settings.'
Write-Host "PASS: parsed $($liveValues.Count) AC settings from live read-only powercfg /qh."
$root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-ppm-test-' + [guid]::NewGuid()))).FullName
$model = @{ Schemes = @{}; Writes = [System.Collections.Generic.List[string]]::new()
            Fail = ''; IgnoreWrite = ''; Queries = [System.Collections.Generic.List[string]]::new(); Active = $schemeGuid }
function Reset-Case([string]$Name) {
    $caseRoot = (New-Item -ItemType Directory -Path (Join-Path $root $Name)).FullName
    $script:dataDir = (New-Item -ItemType Directory -Path (Join-Path $caseRoot 'hobl_data')).FullName
    $script:stateDir = (New-Item -ItemType Directory -Path (Join-Path $caseRoot 'ppm_tune_state')).FullName
    $script:stateFile = Join-Path $stateDir 'saved_state.json'
    $script:diagnosticStateFile = Join-Path $dataDir 'saved_state.json'
    $model.Schemes = @{}
    $model.Writes.Clear()
    $model.Queries.Clear()
    $model.Fail = ''
    $model.IgnoreWrite = ''
    $model.Active = $schemeGuid
    $model.Schemes[$schemeGuid] = @{}
    $model.Schemes[$bestPerfOverlay] = @{}
    for ($i = 0; $i -lt $targets.Count; $i++) {
        $target = $targets[$i]
        $model.Schemes[$schemeGuid][$target.Guid] = if ($i -lt 4) { 10 + $i } else { 1 }
        $model.Schemes[$bestPerfOverlay][$target.Guid] = if ($i -lt 4) { 40 + $i } else { 4 }
    }
    # One scheme-only setting and one overlay-only setting.
    $model.Schemes[$bestPerfOverlay].Remove($targets[1].Guid)
    $model.Schemes[$schemeGuid].Remove($targets[3].Guid)
}
function Start-Sleep { param($Seconds) }
function powercfg.exe {
    $command = $args[0]
    $global:LASTEXITCODE = 0
    if ($model.Fail -eq $command -or $model.Fail -eq "$command/$($args[1])") {
        $global:LASTEXITCODE = 5
        return 'Injected powercfg failure'
    }
    switch ($command) {
        '/getactivescheme' { return "Scheme GUID: $($model.Active)" }
        '/qh' {
            $scheme = $args[1]
            Assert ($args[2] -eq $subProc -and $model.Schemes.ContainsKey($scheme)) 'Unexpected read target.'
            $model.Queries.Add($scheme)
            "Scheme GUID: $scheme"
            "Subgroup GUID: $subProc"
            foreach ($target in $targets) {
                if ($model.Schemes[$scheme].ContainsKey($target.Guid)) {
                    "    Setting GUID: $($target.Guid) ($($target.Name))"
                    '      Minimum: 0x00000000'
                    '      Maximum: 0x00000064'
                    # Non-English-label-independent parser: final two hex values are AC/DC.
                    '    Value A: 0x{0:x8}' -f $model.Schemes[$scheme][$target.Guid]
                    '    Value B: 0x00000063'
                }
            }
            return
        }
        '/setacvalueindex' {
            $scheme, $setting, $value = $args[1], $args[3], [int]$args[4]
            Assert (Test-Path -LiteralPath $stateFile -PathType Leaf) 'Mutation happened before durable original state.'
            $saved = Get-Content -Raw -LiteralPath $stateFile | ConvertFrom-Json
            Assert ($null -ne $saved.schemeOrig -or $null -ne $saved.effectiveOrig) 'State has no originals.'
            if ($null -ne $saved.schemeOrig) {
                Assert ($null -ne $saved.overlayOrig) 'Scheme mutation began before independent overlay backup.'
            }
            Assert ($model.Schemes[$scheme].ContainsKey($setting)) 'Unsupported setting was added instead of skipped.'
            $model.Writes.Add("$scheme/$setting/$value")
            if ($model.IgnoreWrite -ne $setting) { $model.Schemes[$scheme][$setting] = $value }
            return 'OK'
        }
        '/setactive' {
            Assert ($args[1] -eq $schemeGuid) 'Unexpected active scheme change.'
            $model.Writes.Add('setactive')
            return 'OK'
        }
        default { throw " ERROR - Unexpected command; refusing any real power operation: $args" }
    }
}
Assert ((Get-Command powercfg.exe).CommandType -eq 'Function') 'Mock powercfg did not shadow executable.'
try {
    Reset-Case 'independent'
    $schemeBefore = $model.Schemes[$schemeGuid].Clone()
    $overlayBefore = $model.Schemes[$bestPerfOverlay].Clone()
    $Action = 'Apply'
    Invoke-PpmTune
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    $saved = Read-PpmState
    foreach ($key in $schemeBefore.Keys) { Assert ($saved.schemeOrig[$key] -eq $schemeBefore[$key]) 'Wrong scheme backup.' }
    foreach ($key in $overlayBefore.Keys) { Assert ($saved.overlayOrig[$key] -eq $overlayBefore[$key]) 'Overlay inherited scheme values.' }
    Assert ($saved.schemeOrig.Count -eq 5 -and $saved.overlayOrig.Count -eq 5) 'Unsupported settings not preserved independently.'
    $beforeDump = Get-Content -Raw -LiteralPath (Join-Path $dataDir 'ppm_overlay_before.txt')
    foreach ($target in $targets) {
        foreach ($scheme in $schemeGuid, $bestPerfOverlay) {
            if ($model.Schemes[$scheme].ContainsKey($target.Guid)) {
                Assert ($model.Schemes[$scheme][$target.Guid] -eq $target.Value) 'Requested tuning was not applied.'
            }
        }
    }
    $targets[2].Value = $targets[3].Value = 22
    Invoke-PpmTune
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Re-Apply overwrote original saved_state.json.'
    Assert ((Get-Content -Raw -LiteralPath (Join-Path $dataDir 'ppm_overlay_before.txt')) -eq $beforeDump) 'Re-Apply overwrote original diagnostics.'
    $Action = 'Restore'
    Invoke-PpmTune
    Assert (-not (Test-Path -LiteralPath $stateFile)) 'Successful Restore retained state.'
    Assert (-not (Test-Path -LiteralPath $diagnosticStateFile)) 'Stale diagnostic backup could be reimported after Restore.'
    foreach ($key in $schemeBefore.Keys) { Assert ($model.Schemes[$schemeGuid][$key] -eq $schemeBefore[$key]) 'Scheme not restored.' }
    foreach ($key in $overlayBefore.Keys) { Assert ($model.Schemes[$bestPerfOverlay][$key] -eq $overlayBefore[$key]) 'Overlay not restored independently.' }
    foreach ($phase in 'before', 'after', 'restored') {
        foreach ($prefix in 'ppm', 'ppm_overlay', 'parked') {
            Assert (Test-Path -LiteralPath (Join-Path $dataDir "${prefix}_${phase}.txt")) 'Missing PPM diagnostics.'
        }
    }
    $writeCount = $model.Writes.Count
    Invoke-PpmTune
    Assert ($model.Writes.Count -eq $writeCount) 'Repeated Restore mutated settings.'

    Reset-Case 'snapshot-failure'
    $brokenDump = @"
    Setting GUID: $($targets[0].Guid)
      Minimum: 0x00000000
      Maximum: 0x00000064
      Increment: 0x00000001
"@
    $failed = $false
    try { Get-PpmValues $brokenDump | Out-Null } catch { $failed = $_.Exception.Message -like '*AC/DC pair*' }
    Assert $failed 'Missing current values were confused with possible range values.'
    $model.Fail = "/qh/$bestPerfOverlay"
    $Action = 'Apply'
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*powercfg*failed*' }
    Assert ($failed -and $model.Writes.Count -eq 0 -and -not (Test-Path $stateFile)) 'Incomplete snapshot allowed mutation.'

    Reset-Case 'partial-apply'
    $model.Fail = "/setacvalueindex/$bestPerfOverlay"
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*powercfg*failed*' }
    Assert ($failed -and (Test-Path $stateFile)) 'Failed Apply lost recovery state.'
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    $model.Fail = ''
    Invoke-PpmTune
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Partial-Apply recovery replaced originals.'
    $Action = 'Restore'
    $model.Fail = '/setactive'
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $true }
    Assert ($failed -and (Test-Path $stateFile)) 'Failed Restore deleted its backup.'
    $model.Fail = ''
    Invoke-PpmTune
    Assert (-not (Test-Path $stateFile)) 'Retry Restore did not finish.'

    Reset-Case 'verification-failure'
    $Action = 'Apply'
    $model.IgnoreWrite = $targets[0].Guid
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*verification failed*' }
    Assert ($failed -and (Test-Path $stateFile)) 'Ignored write was reported successful.'
    $model.IgnoreWrite = ''
    $Action = 'Restore'
    Invoke-PpmTune

    Reset-Case 'verify-off'
    $Action = 'Apply'
    $Verify = '0'
    $model.IgnoreWrite = $targets[0].Guid
    Invoke-PpmTune
    Assert ((Get-Content -Raw (Join-Path $dataDir 'ppm_verification.txt')) -match 'skipped') 'Verify=0 not documented in output.'
    $model.IgnoreWrite = ''
    $Action = 'Restore'
    Invoke-PpmTune
    Assert ((Get-Content -Raw (Join-Path $dataDir 'ppm_verification.txt')) -match 'Restore verified') 'Restore verification was disabled by Verify=0.'
    $Verify = '1'

    Reset-Case 'changed-scheme'
    $Action = 'Apply'
    Invoke-PpmTune
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    $writeCount = $model.Writes.Count
    $model.Active = '11111111-2222-3333-4444-555555555555'
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*Active scheme changed*' }
    Assert ($failed -and $model.Writes.Count -eq $writeCount) 'Changed active scheme was tuned with old backup.'
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Changed-scheme refusal lost state.'
    $Action = 'Restore'
    Invoke-PpmTune

    Reset-Case 'legacy'
    $legacy = @{ schemeGuid = $schemeGuid; overlayGuid = $bestPerfOverlay; overlayApplied = $true
                 effectiveOrig = @{ $targets[0].Guid = 17; $targets[1].Guid = 18 } }
    $legacy | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $stateFile -Encoding utf8
    $legacyWarning = @(Invoke-PpmTune 3>&1)
    Assert ($model.Schemes[$schemeGuid][$targets[0].Guid] -eq 17 -and $model.Schemes[$bestPerfOverlay][$targets[0].Guid] -eq 17) 'Legacy fallback not restored.'
    Assert ($model.Schemes[$schemeGuid][$targets[1].Guid] -eq 18 -and -not $model.Schemes[$bestPerfOverlay].ContainsKey($targets[1].Guid)) 'Legacy restore added an unsupported overlay setting.'
    Assert ([bool]($legacyWarning -match 'cannot be reconstructed')) 'Legacy limitation was hidden.'

    Reset-Case 'result-cleanup'
    $Action = 'Apply'
    Invoke-PpmTune
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    Remove-Item -LiteralPath $dataDir -Recurse -Force
    Invoke-PpmTune
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Result cleanup erased the recovery source.'
    Assert ((Test-Path (Join-Path $dataDir 'ppm_before.txt')) -and
            (Test-Path (Join-Path $dataDir 'ppm_overlay_before.txt'))) 'Re-Apply did not recapture before diagnostics after result cleanup.'
    $Action = 'Restore'
    Invoke-PpmTune
    Assert ($model.Schemes[$schemeGuid][$targets[0].Guid] -eq 10 -and
            $model.Schemes[$bestPerfOverlay][$targets[0].Guid] -eq 40) 'Result-cleanup recovery lost independent originals.'

    Reset-Case 'old-state-location'
    $legacy | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $diagnosticStateFile -Encoding utf8
    Invoke-PpmTune 3>$null
    Assert (-not (Test-Path $stateFile) -and -not (Test-Path $diagnosticStateFile)) 'Legacy-path migration did not restore/clean both state copies.'
    Assert ($model.Schemes[$schemeGuid][$targets[0].Guid] -eq 17) 'Legacy data-directory backup was ignored.'

    Reset-Case 'invalid'
    '{"schemeGuid":"not-a-guid","schemeOrig":{},"overlayOrig":{}}' | Set-Content -LiteralPath $stateFile
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $true }
    Assert ($failed -and (Test-Path $stateFile) -and $model.Writes.Count -eq 0) 'Invalid persisted state was mutated/deleted.'
    Reset-Case 'missing-overlay'
    @{ schemeGuid = $schemeGuid; schemeOrig = @{ $targets[0].Guid = 10 } } |
        ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $stateFile -Encoding utf8
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*missing overlayOrig*' }
    Assert ($failed -and $model.Writes.Count -eq 0 -and (Test-Path $stateFile)) 'Incomplete new state used scheme values for overlay.'
    Write-Host 'PASS: mocked powercfg independent scheme/overlay snapshots, localized parsing, idempotent restore, partial failure and interrupted re-Apply preservation.'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
}
