# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.
#Requires -Version 7.0
param(
    [ValidateSet('3.12.10', '3.13.17', '3.14.10', '3.15.2')][string]$PythonVersion = '3.13.17',
    [ValidatePattern('\A(?:[A-Za-z0-9][A-Za-z0-9._-]{0,63})?\z')][string]$Distro = '',
    [Parameter(Mandatory)][ValidatePattern('\Afast_api13_wsl[A-Za-z0-9._-]*\.ready\z')][string]$PrepReceipt,
    [switch]$CheckReady
)
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\fast_api_wsl.ps1"
$context = Get-HoblWsl $Distro
$receipt = "$($context.Root)/.venv-$PythonVersion/$PrepReceipt"
if ($CheckReady) {
    $check = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '-u', 'root', '--exec', 'test', '-f', $receipt) -AllowFailure
    if ($check.ExitCode -eq 0) { 'ready' }
    elseif ($check.ExitCode -eq 1) { 'missing' }
    else { throw " ERROR - Could not check WSL prep receipt (exit $($check.ExitCode))." }
    exit 0
}
$scriptDrive = Split-Path -Qualifier $PSScriptRoot
$logDir = "$scriptDrive\hobl_data"
New-Item -ItemType Directory -Path $logDir -Force | Out-Null
$log = Join-Path $logDir 'fast_api_wsl_prep.log'
"WSL2 distro=$($context.Distro) runner=$($context.User) root=$($context.Root)" | Tee-Object -FilePath $log
$info = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '--exec', 'bash', '-c', 'uname -a; uname -m; nproc')
$info.Output | Tee-Object -FilePath $log -Append
$script = [IO.File]::ReadAllText("$PSScriptRoot\fast_api_wsl_prep.sh")
$result = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '-u', 'root', '--exec', 'bash', '-s', '--',
    $context.User, $PythonVersion, $PrepReceipt, $context.Root) -InputText $script -AllowFailure `
    -OnLine { param($line, $process) $line | Tee-Object -FilePath $log -Append | Write-Host }
if ($result.ErrorText) { $result.ErrorText | Add-Content -LiteralPath $log }
if ($result.ExitCode -ne 0) { throw " ERROR - WSL prep failed ($($result.ExitCode)); see $log" }
$null = Invoke-HoblWsl -Arguments @('-d', $context.Distro, '-u', $context.User, '--exec', 'test', '-f', $receipt)
