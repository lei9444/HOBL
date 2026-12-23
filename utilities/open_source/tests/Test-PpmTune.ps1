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
$binding = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n@(`$CpMinCores, `$Epp, `$SchedPolicy, `$CpMinCores1, `$Epp1, `$BoostPolicy, `$HeteroContainment, `$MinState, `$MinState1, `$MinState2)")
Assert ((& $binding -Action Apply) -join ',' -eq '100,0,2,,,,,,,') 'Parameter defaults changed.'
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
Assert ($null -eq (ConvertTo-OptionalPpmInt 'BoostPolicy' '' 100)) 'Empty optional int did not return null.'
Assert ((ConvertTo-OptionalPpmInt 'BoostPolicy' '100' 100) -eq 100) 'Valid optional int failed.'
Assert ((ConvertTo-OptionalPpmInt 'HeteroContainment' '0' 1) -eq 0) 'Valid zero optional int failed.'
Assert ((ConvertTo-OptionalPpmInt 'MinState' '5' 100) -eq 5) 'Valid MinState failed.'
foreach ($bad in @(@('CpMinCores1', '-1', 100), @('CpMinCores1', '101', 100), @('Epp1', 'bad', 100),
                   @('BoostPolicy', ' ', 100), @('HeteroContainment', '2', 1),
                   @('MinState', '101', 100), @('MinState1', '-1', 100), @('MinState2', '101', 100))) {
    $rejected = $false
    try { ConvertTo-OptionalPpmInt $bad[0] $bad[1] $bad[2] | Out-Null } catch { $rejected = $_.Exception.Message -like '*ERROR -*' }
    Assert $rejected "Invalid optional parameter $($bad[0])=$($bad[1]) was accepted."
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
$CpMinCores1 = ''
$Epp1 = ''
$BoostPolicy = ''
$HeteroContainment = ''
$MinState = ''
$MinState1 = ''
$MinState2 = ''
$targetStatement = $ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith('$targets =') }
. ([scriptblock]::Create($targetStatement.Extent.Text))
Assert ($targets[5].Name -eq 'SHORTSCHEDPOLICY' -and $targets[5].Guid -eq 'bae08b81-2d5e-4688-ad6a-13243356654b') 'SHORTSCHEDPOLICY GUID must end in 54b.'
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
        $model.Schemes[$schemeGuid][$target.Guid] = if ($target.Max -eq 1) { 1 } elseif ($i -lt 4) { 10 + $i } elseif ($target.Name -eq 'PERFBOOSTPOL') { 60 } elseif ($target.Name -like 'PROCTHROTTLEMIN*') { 5 } else { 1 }
        $model.Schemes[$bestPerfOverlay][$target.Guid] = if ($target.Max -eq 1) { 1 } elseif ($i -lt 4) { 40 + $i } elseif ($target.Name -eq 'PERFBOOSTPOL') { 60 } elseif ($target.Name -like 'PROCTHROTTLEMIN*') { 5 } else { 4 }
    }
    # Scheme-only CPMINCORES1, overlay-only PERFEPP1, scheme-only PERFBOOSTPOL and PROCTHROTTLEMIN2 (mirrors N1X).
    $model.Schemes[$bestPerfOverlay].Remove($targets[1].Guid)
    $model.Schemes[$schemeGuid].Remove($targets[3].Guid)
    $model.Schemes[$bestPerfOverlay].Remove($targets[6].Guid)
    $model.Schemes[$bestPerfOverlay].Remove($targets[10].Guid)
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
    foreach ($key in $schemeBefore.Keys) {
        if ($saved.schemeOrig.ContainsKey($key)) { Assert ($saved.schemeOrig[$key] -eq $schemeBefore[$key]) 'Wrong scheme backup.' }
    }
    foreach ($key in $overlayBefore.Keys) {
        if ($saved.overlayOrig.ContainsKey($key)) { Assert ($saved.overlayOrig[$key] -eq $overlayBefore[$key]) 'Overlay inherited scheme values.' }
    }
    Assert ($saved.schemeOrig.Count -eq 5 -and $saved.overlayOrig.Count -eq 5) 'Default Apply should back up only the 6 core targets (5+5 supported).'
    foreach ($optIdx in 6, 7, 8, 9, 10) {
        Assert (-not $saved.schemeOrig.ContainsKey($targets[$optIdx].Guid)) "Optional setting $($targets[$optIdx].Name) should not be backed up when omitted."
    }
    $beforeDump = Get-Content -Raw -LiteralPath (Join-Path $dataDir 'ppm_overlay_before.txt')
    foreach ($target in ($targets | Where-Object { $_.Active })) {
        foreach ($scheme in $schemeGuid, $bestPerfOverlay) {
            if ($model.Schemes[$scheme].ContainsKey($target.Guid)) {
                Assert ($model.Schemes[$scheme][$target.Guid] -eq $target.Value) 'Requested tuning was not applied.'
            }
        }
    }
    Assert ($model.Schemes[$schemeGuid][$targets[6].Guid] -eq 60 -and $model.Schemes[$schemeGuid][$targets[7].Guid] -eq 1 -and
            $model.Schemes[$schemeGuid][$targets[8].Guid] -eq 5 -and $model.Schemes[$schemeGuid][$targets[9].Guid] -eq 5 -and
            $model.Schemes[$schemeGuid][$targets[10].Guid] -eq 5) 'Inactive optional settings were unexpectedly modified.'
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

    Reset-Case 'fine-grained'
    $CpMinCores = 0; $CpMinCores1 = '100'; $Epp = 50; $Epp1 = '0'; $SchedPolicy = 2; $BoostPolicy = '100'; $HeteroContainment = '0'
    $MinState = '20'; $MinState1 = '100'; $MinState2 = '95'
    $targets = Get-PpmTargets
    $schemeBefore = $model.Schemes[$schemeGuid].Clone()
    $overlayBefore = $model.Schemes[$bestPerfOverlay].Clone()
    $Action = 'Apply'
    Invoke-PpmTune
    $saved = Read-PpmState
    Assert ($saved.schemeOrig.Count -eq 10 -and $saved.overlayOrig.Count -eq 8) 'Fine-grained Apply did not back up active optional targets independently.'
    Assert ($model.Schemes[$schemeGuid][$targets[0].Guid] -eq 0 -and $model.Schemes[$schemeGuid][$targets[1].Guid] -eq 100) 'Class 0 and Class 1 CPMINCORES were not set independently.'
    Assert ($model.Schemes[$bestPerfOverlay][$targets[2].Guid] -eq 50 -and $model.Schemes[$bestPerfOverlay][$targets[3].Guid] -eq 0) 'Class 0 and Class 1 PERFEPP were not set independently.'
    Assert ($model.Schemes[$schemeGuid][$targets[6].Guid] -eq 100 -and -not $model.Schemes[$bestPerfOverlay].ContainsKey($targets[6].Guid)) 'PERFBOOSTPOL was not applied to scheme and skipped on overlay.'
    Assert ($model.Schemes[$schemeGuid][$targets[7].Guid] -eq 0 -and $model.Schemes[$bestPerfOverlay][$targets[7].Guid] -eq 0) 'HETEROCONTAINMENTPOLICY was not applied to both scheme and overlay.'
    Assert ($model.Schemes[$schemeGuid][$targets[8].Guid] -eq 20 -and $model.Schemes[$schemeGuid][$targets[9].Guid] -eq 100 -and $model.Schemes[$schemeGuid][$targets[10].Guid] -eq 95) 'PROCTHROTTLEMIN, PROCTHROTTLEMIN1 and PROCTHROTTLEMIN2 were not set independently.'
    Assert ($model.Schemes[$bestPerfOverlay][$targets[8].Guid] -eq 20 -and $model.Schemes[$bestPerfOverlay][$targets[9].Guid] -eq 100 -and -not $model.Schemes[$bestPerfOverlay].ContainsKey($targets[10].Guid)) 'Overlay PROCTHROTTLEMIN/1/2 handling failed.'
    # Re-Apply with changed BoostPolicy preserves original saved_state.json byte-for-byte even though overlay lacks PERFBOOSTPOL.
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    $BoostPolicy = '80'; $targets = Get-PpmTargets
    Invoke-PpmTune
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Fine-grained re-Apply overwrote original backup.'
    Assert ($model.Schemes[$schemeGuid][$targets[6].Guid] -eq 80) 'Fine-grained re-Apply did not update PERFBOOSTPOL.'
    # Restore called WITHOUT optional parameters still restores every backed-up optional setting!
    $CpMinCores = 100; $Epp = 0; $CpMinCores1 = ''; $Epp1 = ''; $BoostPolicy = ''; $HeteroContainment = ''; $MinState = ''; $MinState1 = ''; $MinState2 = ''
    $targets = Get-PpmTargets
    $Action = 'Restore'
    Invoke-PpmTune
    Assert (-not (Test-Path -LiteralPath $stateFile)) 'Fine-grained Restore retained state.'
    foreach ($key in $schemeBefore.Keys) { Assert ($model.Schemes[$schemeGuid][$key] -eq $schemeBefore[$key]) "Scheme $key not restored after fine-grained tuning." }
    foreach ($key in $overlayBefore.Keys) { Assert ($model.Schemes[$bestPerfOverlay][$key] -eq $overlayBefore[$key]) "Overlay $key not restored after fine-grained tuning." }

    # Standalone MinState1 without MinState modifies only PROCTHROTTLEMIN1, leaving PROCTHROTTLEMIN and PROCTHROTTLEMIN2 untouched.
    Reset-Case 'minstate1-only'
    $CpMinCores = 100; $Epp = 0; $SchedPolicy = 2; $CpMinCores1 = ''; $Epp1 = ''; $BoostPolicy = ''; $HeteroContainment = ''; $MinState = ''; $MinState1 = '100'; $MinState2 = ''
    $targets = Get-PpmTargets
    $schemeBefore = $model.Schemes[$schemeGuid].Clone()
    $overlayBefore = $model.Schemes[$bestPerfOverlay].Clone()
    $Action = 'Apply'
    Invoke-PpmTune
    $saved = Read-PpmState
    Assert (-not $saved.schemeOrig.ContainsKey($targets[8].Guid) -and $saved.schemeOrig.ContainsKey($targets[9].Guid) -and -not $saved.schemeOrig.ContainsKey($targets[10].Guid)) 'Standalone MinState1 backed up PROCTHROTTLEMIN/2 unexpectedly.'
    Assert ($model.Schemes[$schemeGuid][$targets[8].Guid] -eq 5 -and $model.Schemes[$schemeGuid][$targets[9].Guid] -eq 100 -and $model.Schemes[$schemeGuid][$targets[10].Guid] -eq 5) 'Standalone MinState1 did not isolate PROCTHROTTLEMIN1.'
    $MinState1 = ''; $targets = Get-PpmTargets
    $Action = 'Restore'
    Invoke-PpmTune
    foreach ($key in $schemeBefore.Keys) { Assert ($model.Schemes[$schemeGuid][$key] -eq $schemeBefore[$key]) "Scheme $key not restored after MinState1-only." }
    foreach ($key in $overlayBefore.Keys) { Assert ($model.Schemes[$bestPerfOverlay][$key] -eq $overlayBefore[$key]) "Overlay $key not restored after MinState1-only." }

    # MinState alone applies to PROCTHROTTLEMIN, PROCTHROTTLEMIN1, and PROCTHROTTLEMIN2.
    Reset-Case 'minstate-shared'
    $MinState = '85'; $MinState1 = ''; $MinState2 = ''; $targets = Get-PpmTargets
    $Action = 'Apply'
    Invoke-PpmTune
    Assert ($model.Schemes[$schemeGuid][$targets[8].Guid] -eq 85 -and $model.Schemes[$schemeGuid][$targets[9].Guid] -eq 85 -and $model.Schemes[$schemeGuid][$targets[10].Guid] -eq 85) 'MinState alone did not apply to PROCTHROTTLEMIN, PROCTHROTTLEMIN1, and PROCTHROTTLEMIN2.'
    $MinState = ''; $targets = Get-PpmTargets
    $Action = 'Restore'
    Invoke-PpmTune

    Reset-Case 'overlay-none-indices'
    $noneDump = @"
Scheme GUID: $bestPerfOverlay  (Better Performance Overlay)
  Subgroup GUID: $subProc  (Processor power management)
    Power Setting GUID: $($targets[6].Guid)  (Processor performance boost policy)
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0x00000064
      Possible Settings increment: 0x00000001
    Current AC Power Setting Index: 0x0000003c
    Current DC Power Setting Index: None

    Power Setting GUID: $($targets[7].Guid)  (Heterogeneous thread scheduling policy containment)
      Minimum Possible Setting: 0x00000000
      Maximum Possible Setting: 0x00000001
    Current AC Power Setting Index: None
    Current DC Power Setting Index: 0x00000001
"@
    $noneValues = Get-PpmValues $noneDump @($targets[6], $targets[7])
    Assert ($noneValues.Count -eq 1 -and $noneValues[$targets[6].Guid] -eq 60 -and -not $noneValues.ContainsKey($targets[7].Guid)) 'Get-PpmValues did not parse AC-only overlay setting with DC=None or skip AC=None setting.'

    Reset-Case 'interrupted-new-optional'
    $CpMinCores = 100; $Epp = 0; $SchedPolicy = 2; $CpMinCores1 = ''; $Epp1 = ''; $BoostPolicy = ''; $HeteroContainment = ''; $MinState = ''; $MinState1 = ''; $MinState2 = ''
    $targets = Get-PpmTargets
    $Action = 'Apply'
    Invoke-PpmTune
    $originalBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile))
    $writeCount = $model.Writes.Count
    $BoostPolicy = '100'; $targets = Get-PpmTargets
    $failed = $false
    try { Invoke-PpmTune } catch { $failed = $_.Exception.Message -like '*does not cover requested optional setting*' }
    Assert ($failed -and $model.Writes.Count -eq $writeCount) 'Interrupted backup without PERFBOOSTPOL allowed mutating PERFBOOSTPOL.'
    Assert ([Convert]::ToBase64String([IO.File]::ReadAllBytes($stateFile)) -eq $originalBytes) 'Refused re-Apply altered interrupted backup.'
    $BoostPolicy = ''; $targets = Get-PpmTargets
    $Action = 'Restore'
    Invoke-PpmTune
    Assert (-not (Test-Path -LiteralPath $stateFile)) 'Cleanup Restore after refused re-Apply failed.'
    Write-Host 'PASS: mocked powercfg independent scheme/overlay snapshots, fine-grained optional Apply/Restore, localized parsing, idempotent restore, partial failure and interrupted re-Apply preservation.'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force
}
