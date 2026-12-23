# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

param(
    [Parameter(Mandatory)][ValidateSet('Apply', 'Restore')][string]$Action,
    [ValidateRange(0, 100)][int]$CpMinCores = 100,
    [ValidateRange(0, 100)][int]$Epp = 0,
    [ValidateRange(0, 5)][int]$SchedPolicy = 2,
    [ValidateSet('0', '1')][string]$Verify = '1',
    [string]$DataDir = '',
    [string]$CpMinCores1 = '',
    [string]$Epp1 = '',
    [string]$BoostPolicy = '',
    [string]$HeteroContainment = '',
    [string]$MinState = '',
    [string]$MinState1 = '',
    [string]$MinState2 = ''
)

$ErrorActionPreference = 'Stop'
$scriptDrive = Split-Path -Qualifier $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path "$scriptDrive\hobl_data" 'ppm_tune' }
# HOBL clears hobl_data before initializing tools, so recovery state cannot live only there.
$stateDir = Join-Path $PSScriptRoot 'ppm_tune_state'
$stateFile = Join-Path $stateDir 'saved_state.json'
$diagnosticStateFile = Join-Path $dataDir 'saved_state.json'
$subProc = '54533251-82be-4824-96c1-47b60b740d00'
$bestPerfOverlay = 'ded574b5-45a0-4f42-8737-46345c09c238'

function ConvertTo-OptionalPpmInt([string]$Name, [string]$Raw, [int]$Max) {
    if ($Raw -eq '') { return $null }
    if ($Raw -notmatch '\A[0-9]+\z') {
        throw " ERROR - $Name must be empty or an integer in [0, $Max], got '$Raw'."
    }
    $parsed = 0
    if (-not [int]::TryParse($Raw, [ref]$parsed) -or $parsed -lt 0 -or $parsed -gt $Max) {
        throw " ERROR - $Name must be empty or an integer in [0, $Max], got '$Raw'."
    }
    return $parsed
}

function Get-PpmTargets {
    $cp1 = ConvertTo-OptionalPpmInt 'CpMinCores1' $CpMinCores1 100
    $epp1Value = ConvertTo-OptionalPpmInt 'Epp1' $Epp1 100
    $boost = ConvertTo-OptionalPpmInt 'BoostPolicy' $BoostPolicy 100
    $hetero = ConvertTo-OptionalPpmInt 'HeteroContainment' $HeteroContainment 1
    $minStateVal = ConvertTo-OptionalPpmInt 'MinState' $MinState 100
    $minState1Val = ConvertTo-OptionalPpmInt 'MinState1' $MinState1 100
    $minState2Val = ConvertTo-OptionalPpmInt 'MinState2' $MinState2 100
    return @(
        @{ Name = 'CPMINCORES';              Guid = '0cc5b647-c1df-4637-891a-dec35c318583'; Value = $CpMinCores;  Max = 100; Core = $true;  Active = $true },
        @{ Name = 'CPMINCORES1';             Guid = '0cc5b647-c1df-4637-891a-dec35c318584'; Value = $(if ($null -ne $cp1) { $cp1 } else { $CpMinCores }); Max = 100; Core = $true; Active = $true },
        @{ Name = 'PERFEPP';                 Guid = '36687f9e-e3a5-4dbf-b1dc-15eb381c6863'; Value = $Epp;         Max = 100; Core = $true;  Active = $true },
        @{ Name = 'PERFEPP1';                Guid = '36687f9e-e3a5-4dbf-b1dc-15eb381c6864'; Value = $(if ($null -ne $epp1Value) { $epp1Value } else { $Epp }); Max = 100; Core = $true; Active = $true },
        @{ Name = 'SCHEDPOLICY';             Guid = '93b8b6dc-0698-4d1c-9ee4-0644e900c85d'; Value = $SchedPolicy; Max = 5;   Core = $true;  Active = $true },
        @{ Name = 'SHORTSCHEDPOLICY';        Guid = 'bae08b81-2d5e-4688-ad6a-13243356654b'; Value = $SchedPolicy; Max = 5;   Core = $true;  Active = $true },
        @{ Name = 'PERFBOOSTPOL';            Guid = '45bcc044-d885-43e2-8605-ee0ec6e96b59'; Value = $boost;       Max = 100; Core = $false; Active = ($null -ne $boost) },
        @{ Name = 'HETEROCONTAINMENTPOLICY'; Guid = '60fbe21b-efd9-49f2-b066-8674d8e9f423'; Value = $hetero;      Max = 1;   Core = $false; Active = ($null -ne $hetero) },
        @{ Name = 'PROCTHROTTLEMIN';         Guid = '893dee8e-2bef-41e0-89c6-b55d0929964c'; Value = $minStateVal; Max = 100; Core = $false; Active = ($null -ne $minStateVal) },
        @{ Name = 'PROCTHROTTLEMIN1';        Guid = '893dee8e-2bef-41e0-89c6-b55d0929964d'; Value = $(if ($null -ne $minState1Val) { $minState1Val } else { $minStateVal }); Max = 100; Core = $false; Active = ($null -ne $minState1Val -or $null -ne $minStateVal) },
        @{ Name = 'PROCTHROTTLEMIN2';        Guid = '893dee8e-2bef-41e0-89c6-b55d0929964e'; Value = $(if ($null -ne $minState2Val) { $minState2Val } else { $minStateVal }); Max = 100; Core = $false; Active = ($null -ne $minState2Val -or $null -ne $minStateVal) }
    )
}

$targets = Get-PpmTargets

if (-not ('HoblCpuSetProbe' -as [type])) {
    Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Runtime.InteropServices;

public static class HoblCpuSetProbe {
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetSystemCpuSetInformation(IntPtr info, uint bufLen, out uint retLen, IntPtr proc, uint flags);

    public static string DumpParked() {
        uint len;
        GetSystemCpuSetInformation(IntPtr.Zero, 0, out len, IntPtr.Zero, 0);
        if (len == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
        IntPtr buf = Marshal.AllocHGlobal(checked((int)len));
        try {
            uint used;
            if (!GetSystemCpuSetInformation(buf, len, out used, IntPtr.Zero, 0))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            if (used > len) throw new InvalidOperationException("CPU set buffer length changed");
            var lines = new List<string>();
            int parkedCount = 0, total = 0;
            uint off = 0;
            while (off < used) {
                if (used - off < 8) throw new InvalidOperationException("Truncated CPU set header");
                uint size = (uint)Marshal.ReadInt32(buf, (int)off);
                uint type = (uint)Marshal.ReadInt32(buf, (int)off + 4);
                if (size < 8 || size > used - off) throw new InvalidOperationException("Invalid CPU set size");
                if (type == 0) {
                    if (size < 24) throw new InvalidOperationException("Truncated CPU set record");
                    ushort group = (ushort)Marshal.ReadInt16(buf, (int)off + 12);
                    byte cpu = Marshal.ReadByte(buf, (int)off + 14);
                    byte llc = Marshal.ReadByte(buf, (int)off + 16);
                    byte eff = Marshal.ReadByte(buf, (int)off + 18);
                    int parked = Marshal.ReadByte(buf, (int)off + 19) & 1;
                    byte sched = Marshal.ReadByte(buf, (int)off + 20);
                    parkedCount += parked;
                    total++;
                    lines.Add(string.Format("group={0} cpu={1:D2} eff={2} sched={3} llc={4:D2} parked={5}", group, cpu, eff, sched, llc, parked));
                }
                off += size;
            }
            lines.Insert(0, string.Format("SUMMARY: total={0} parked={1} awake={2}", total, parkedCount, total - parkedCount));
            return string.Join("\n", lines);
        } finally {
            Marshal.FreeHGlobal(buf);
        }
    }
}
"@
}

function Invoke-PowerCfg([string[]]$PowerCfgArgs) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & powercfg.exe @PowerCfgArgs 2>&1
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $previous }
    if ($code -ne 0) { throw " ERROR - powercfg $($PowerCfgArgs -join ' ') failed ($code): $output" }
    return ($output | Out-String)
}

function Get-PpmValues([string]$Dump, [array]$TargetList = $targets) {
    $values = @{}
    $guidPattern = '[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
    foreach ($target in $TargetList) {
        $block = [regex]::Match($Dump, "(?is)$($target.Guid).*?(?=$guidPattern|\z)")
        if (-not $block.Success) {
            Write-Host "Skipping unsupported PPM setting $($target.Name) ($($target.Guid))"
            continue
        }
        # Current AC/DC lines align with the setting header; min/max/possible values are indented further.
        $header = [regex]::Match($Dump, "(?im)^([ `t]*)[^`r`n]*$($target.Guid)[^`r`n]*`r?$")
        $indent = [regex]::Escape($header.Groups[1].Value)
        $indices = [regex]::Matches($block.Value, "(?im)^${indent}\S[^`r`n]*:\s*(?:0x([0-9a-fA-F]{1,8})|None)\s*$")
        if ($indices.Count -ne 2) { throw " ERROR - Cannot read original AC/DC pair for $($target.Name); refusing unsafe values." }
        if (-not $indices[0].Groups[1].Success) {
            Write-Host "Skipping unsupported PPM setting $($target.Name) ($($target.Guid))"
            continue
        }
        $value = [Convert]::ToInt32($indices[0].Groups[1].Value, 16)
        if ($value -gt $target.Max) { throw " ERROR - Original $($target.Name) is outside the supported range." }
        $values[$target.Guid] = $value
    }
    return $values
}

function Save-PpmDiagnostics([string]$Phase, [string]$Scheme, [string]$Overlay) {
    Invoke-PowerCfg @('/qh', $Scheme, $subProc) |
        Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir "ppm_$Phase.txt")
    Invoke-PowerCfg @('/qh', $Overlay, $subProc) |
        Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir "ppm_overlay_$Phase.txt")
    $parked = [HoblCpuSetProbe]::DumpParked()
    $parked | Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir "parked_$Phase.txt")
    Write-Host "PPM $Phase ($Scheme): $($parked.Split("`n")[0])"
}

function Read-PpmState([string]$Path = $stateFile) {
    $state = Get-Content -Raw -LiteralPath $Path -ErrorAction Stop | ConvertFrom-Json
    $scheme = [guid]::Empty
    if (-not [guid]::TryParse([string]$state.schemeGuid, [ref]$scheme) -or $scheme -eq [guid]::Empty) {
        throw " ERROR - Saved PPM state has no valid scheme GUID; preserving $stateFile"
    }
    $overlay = if ($state.overlayGuid) { [string]$state.overlayGuid } else { $bestPerfOverlay }
    if ($overlay -ne $bestPerfOverlay) { throw " ERROR - Saved PPM state has an unexpected overlay GUID." }
    $schemeValues = $state.schemeOrig
    $overlayValues = $state.overlayOrig
    $legacyOverlay = $false
    if ($null -eq $schemeValues -and $null -ne $state.effectiveOrig) {
        $schemeValues = $state.effectiveOrig
        if ($state.overlayApplied -and $null -eq $overlayValues) {
            Write-Warning 'Legacy PPM backup lacks independent overlay originals; restoring its effectiveOrig fallback. Original overlay values cannot be reconstructed.'
            $overlayValues = $state.effectiveOrig
            $legacyOverlay = $true
        }
    } elseif ($null -eq $overlayValues) {
        throw " ERROR - Saved PPM state is missing overlayOrig; preserving $stateFile"
    }
    if ($null -eq $schemeValues) { throw " ERROR - Saved PPM state is missing original AC values." }
    $result = @{ schemeGuid = $scheme.ToString(); overlayGuid = $overlay; schemeOrig = @{}; overlayOrig = @{} }
    foreach ($entry in @(@{ Name = 'schemeOrig'; Values = $schemeValues }, @{ Name = 'overlayOrig'; Values = $overlayValues })) {
        if ($null -eq $entry.Values) { continue }
        foreach ($property in $entry.Values.PSObject.Properties) {
            $target = $targets | Where-Object { $_.Guid -eq $property.Name }
            $number = 0
            if (-not $target -or -not [int]::TryParse([string]$property.Value, [ref]$number) -or
                $number -lt 0 -or $number -gt $target.Max) {
                throw " ERROR - Invalid saved PPM setting $($property.Name); preserving $stateFile"
            }
            $result[$entry.Name][$property.Name] = $number
        }
    }
    if ($legacyOverlay) {
        $supported = Get-PpmValues (Invoke-PowerCfg @('/qh', $overlay, $subProc))
        foreach ($key in @($result.overlayOrig.Keys)) {
            if (-not $supported.ContainsKey($key)) { $result.overlayOrig.Remove($key) }
        }
    }
    return $result
}

function Set-PpmValues([string]$Scheme, [hashtable]$Values) {
    foreach ($key in $Values.Keys) {
        $null = Invoke-PowerCfg @('/setacvalueindex', $Scheme, $subProc, $key, [string]$Values[$key])
    }
}

function Assert-PpmValues([string]$Scheme, [hashtable]$Expected) {
    if ($Verify -eq '0' -and $Action -eq 'Apply') {
        "PPM $Action readback verification skipped for $Scheme (Verify=0)." |
            Add-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir 'ppm_verification.txt')
        return
    }
    $expectedTargets = @($targets | Where-Object { $Expected.ContainsKey($_.Guid) })
    $actual = Get-PpmValues (Invoke-PowerCfg @('/qh', $Scheme, $subProc)) $expectedTargets
    foreach ($key in $Expected.Keys) {
        if (-not $actual.ContainsKey($key) -or $actual[$key] -ne $Expected[$key]) {
            throw " ERROR - PPM verification failed for $key on $Scheme; original backup retained."
        }
    }
    "PPM $Action verified $($Expected.Count) AC values on $Scheme." |
        Add-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir 'ppm_verification.txt')
}

function Invoke-PpmTune {
    if ($Action -eq 'Restore' -and -not (Test-Path -LiteralPath $stateFile -PathType Leaf) -and
        -not (Test-Path -LiteralPath $diagnosticStateFile -PathType Leaf)) {
        Write-Host 'No saved PPM state to restore.'
        return
    }
    New-Item -ItemType Directory -Force -Path $dataDir, $stateDir | Out-Null
    # Serialize state creation and mutation; an interrupted process releases this handle.
    $lock = [IO.File]::Open((Join-Path $stateDir 'state.lock'), [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    try {
        if (-not (Test-Path -LiteralPath $stateFile) -and (Test-Path -LiteralPath $diagnosticStateFile -PathType Leaf)) {
            $null = Read-PpmState $diagnosticStateFile
            $pending = Join-Path $stateDir ("saved_state.{0}.tmp" -f [guid]::NewGuid())
            try {
                [IO.File]::Copy($diagnosticStateFile, $pending)
                [IO.File]::Move($pending, $stateFile)
            } finally {
                if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction Stop }
            }
            Write-Host "Preserved legacy PPM backup outside the result-cleanup directory: $stateFile"
        }
        if ($Action -eq 'Apply') {
            $activeTargets = @($targets | Where-Object { $_.Active })
            $active = Invoke-PowerCfg @('/getactivescheme')
            if ($active -notmatch '[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}') {
                throw " ERROR - Cannot determine active power scheme GUID."
            }
            $schemeGuid = $Matches[0]
            if (Test-Path -LiteralPath $stateFile) {
                $saved = Read-PpmState
                if ($saved.schemeGuid -ne $schemeGuid) {
                    throw " ERROR - Active scheme changed since interrupted Apply; Restore the saved state before tuning again."
                }
                # Refuse to mutate an optional setting that is supported on the DUT if the interrupted backup never captured it.
                $missingSchemeOptional = @($activeTargets | Where-Object { -not $_.Core -and -not $saved.schemeOrig.ContainsKey($_.Guid) })
                $missingOverlayOptional = @($activeTargets | Where-Object { -not $_.Core -and -not $saved.overlayOrig.ContainsKey($_.Guid) })
                if ($missingSchemeOptional.Count -gt 0) {
                    $supported = Get-PpmValues (Invoke-PowerCfg @('/qh', $saved.schemeGuid, $subProc)) $missingSchemeOptional
                    if ($supported.Count -gt 0) {
                        throw " ERROR - Existing interrupted PPM backup does not cover requested optional setting(s) on active scheme; Restore before tuning with new settings."
                    }
                }
                if ($missingOverlayOptional.Count -gt 0) {
                    $supported = Get-PpmValues (Invoke-PowerCfg @('/qh', $saved.overlayGuid, $subProc)) $missingOverlayOptional
                    if ($supported.Count -gt 0) {
                        throw " ERROR - Existing interrupted PPM backup does not cover requested optional setting(s) on overlay; Restore before tuning with new settings."
                    }
                }
                Write-Host "Preserving original PPM backup from interrupted run: $stateFile"
                if (-not (Test-Path -LiteralPath (Join-Path $dataDir 'ppm_before.txt')) -or
                    -not (Test-Path -LiteralPath (Join-Path $dataDir 'ppm_overlay_before.txt'))) {
                    Save-PpmDiagnostics 'before' $saved.schemeGuid $saved.overlayGuid
                }
            } else {
                $schemeDump = Invoke-PowerCfg @('/qh', $schemeGuid, $subProc)
                $overlayDump = Invoke-PowerCfg @('/qh', $bestPerfOverlay, $subProc)
                $saved = @{ version = 2; schemeGuid = $schemeGuid; overlayGuid = $bestPerfOverlay
                            schemeOrig = (Get-PpmValues $schemeDump $activeTargets); overlayOrig = (Get-PpmValues $overlayDump $activeTargets) }
                if ($saved.schemeOrig.Count + $saved.overlayOrig.Count -eq 0) {
                    throw " ERROR - No supported PPM settings were found."
                }
                $schemeDump | Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir 'ppm_before.txt')
                $overlayDump | Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir 'ppm_overlay_before.txt')
                $parked = [HoblCpuSetProbe]::DumpParked()
                $parked | Set-Content -Encoding utf8 -LiteralPath (Join-Path $dataDir 'parked_before.txt')
                Write-Host "PPM before ($schemeGuid): $($parked.Split("`n")[0])"
                $pending = Join-Path $stateDir ("saved_state.{0}.tmp" -f [guid]::NewGuid())
                try {
                    $saved | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 -LiteralPath $pending
                    [IO.File]::Move($pending, $stateFile)
                } finally {
                    if (Test-Path -LiteralPath $pending) { Remove-Item -LiteralPath $pending -Force -ErrorAction Stop }
                }
            }
            Copy-Item -LiteralPath $stateFile -Destination $diagnosticStateFile -Force -ErrorAction Stop
            $schemeValues = @{}
            $overlayValues = @{}
            foreach ($target in $activeTargets) {
                if ($saved.schemeOrig.ContainsKey($target.Guid)) { $schemeValues[$target.Guid] = $target.Value }
                if ($saved.overlayOrig.ContainsKey($target.Guid)) { $overlayValues[$target.Guid] = $target.Value }
            }
            Set-PpmValues $saved.schemeGuid $schemeValues
            Set-PpmValues $saved.overlayGuid $overlayValues
            $null = Invoke-PowerCfg @('/setactive', $saved.schemeGuid)
            Start-Sleep -Seconds 2
            Assert-PpmValues $saved.schemeGuid $schemeValues
            Assert-PpmValues $saved.overlayGuid $overlayValues
            Save-PpmDiagnostics 'after' $saved.schemeGuid $saved.overlayGuid
        } else {
            # Recheck after acquiring the state lock.
            if (-not (Test-Path -LiteralPath $stateFile)) { return }
            $saved = Read-PpmState
            Set-PpmValues $saved.schemeGuid $saved.schemeOrig
            Set-PpmValues $saved.overlayGuid $saved.overlayOrig
            $null = Invoke-PowerCfg @('/setactive', $saved.schemeGuid)
            Start-Sleep -Seconds 1
            Assert-PpmValues $saved.schemeGuid $saved.schemeOrig
            Assert-PpmValues $saved.overlayGuid $saved.overlayOrig
            Save-PpmDiagnostics 'restored' $saved.schemeGuid $saved.overlayGuid
            if (Test-Path -LiteralPath $diagnosticStateFile) {
                Remove-Item -LiteralPath $diagnosticStateFile -Force -ErrorAction Stop
            }
            Remove-Item -LiteralPath $stateFile -Force -ErrorAction Stop
        }
    } finally { $lock.Dispose() }
}

try { Invoke-PpmTune } catch {
    Write-Host " ERROR - PPM $Action failed: $($_.Exception.Message)"
    exit 1
}
