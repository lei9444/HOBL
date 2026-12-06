# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

param([string]$Case, [string]$Fixture)
$ErrorActionPreference = 'Stop'
$resources = (Resolve-Path (Join-Path $PSScriptRoot '..\fast_api_resources')).Path

if ($Case -like 'Pyenv*') {
    $prep = Get-Command (Join-Path $resources 'fast_api_prep.ps1')
    $statements = $prep.ScriptBlock.Ast.EndBlock.Statements
    $first = ($statements | Where-Object { $_.Extent.Text.StartsWith('$installedVersions =') }).Extent.StartOffset
    $install = ($statements | Where-Object { $_.Extent.Text.StartsWith('if ($installedVersions -notcontains') })
    $block = ($statements | Where-Object {
        $_.Extent.StartOffset -ge $first -and $_.Extent.EndOffset -le $install.Extent.EndOffset
    } | ForEach-Object { $_.Extent.Text }) -join "`n"
    $homeDir = Join-Path $Fixture 'custom pyenv'
    $bin = New-Item -ItemType Directory -Path (Join-Path $homeDir 'bin') -Force
    $library = New-Item -ItemType Directory -Path (Join-Path $homeDir 'libexec\libs') -Force
    $shared = New-Item -ItemType Directory -Path (Join-Path $homeDir 'versions\3.13.17-arm') -Force
    Set-Content -LiteralPath (Join-Path $bin.FullName 'pyenv.bat') -Value 'fixture'
    Set-Content -LiteralPath (Join-Path $library.FullName 'pyenv-lib.vbs') -Value 'fixture'
    Set-Content -LiteralPath (Join-Path $shared.FullName 'sentinel.txt') -Value 'preserve shared interpreter'
    $cache = Join-Path $homeDir '.versions_cache.xml'
    Set-Content -LiteralPath $cache -Value '<versions><version><code>3.13.17-arm</code></version></versions>'
    $events = Join-Path $Fixture 'events.log'
    $pyenvVersion = '3.12.10-arm'
    $env:PYTHON_BUILD_MIRROR_URL = 'fixture://original-mirror'
    if ($Case -eq 'PyenvAbsentMirror') { Remove-Item Env:\PYTHON_BUILD_MIRROR_URL }
    $script:refreshed = $false
    function log {
        param([Parameter(ValueFromPipeline)]$Message)
        process { Write-Host $Message }
    }
    function check($Code) {
        if ($Code -ne 0) { throw " ERROR - Fixture command failed: $Code" }
    }
    function Get-Command {
        param($Name, $ErrorAction)
        if ($Name -ne 'pyenv') { throw "Unexpected command discovery: $Name" }
        [pscustomobject]@{ Source = Join-Path $bin.FullName 'pyenv.bat' }
    }
    function Invoke-WebRequest {
        param([switch]$UseBasicParsing, $Uri, $OutFile, $ErrorAction)
        Add-Content -LiteralPath $events -Value 'download-cache'
        if ($Uri -ne 'https://raw.githubusercontent.com/pyenv-win/pyenv-win/master/pyenv-win/.versions_cache.xml') {
            throw 'Unexpected cache URL'
        }
        switch ($Case) {
            { $_ -in 'PyenvDownloadFailure', 'PyenvUpdateFailure', 'PyenvAbsentMirror' } { throw 'Fixture download unavailable' }
            'PyenvMalformedCache' { Set-Content -LiteralPath $OutFile -Value '<broken'; break }
            'PyenvMissingVersion' { Set-Content -LiteralPath $OutFile -Value '<versions><version><code>3.12.10</code></version></versions>'; break }
            default { Set-Content -LiteralPath $OutFile -Value "<versions><version><code>$pyenvVersion</code></version></versions>" }
        }
    }
    function pyenv {
        $command = $args -join ' '
        Add-Content -LiteralPath $events -Value $command
        $global:LASTEXITCODE = 0
        switch ($command) {
            'versions --bare' {
                if ($Case -eq 'PyenvInstalledListFailure') { $global:LASTEXITCODE = 1; return }
                '3.13.17-arm'
                if ($Case -eq 'PyenvInstalled') { $pyenvVersion }
            }
            'install --list' {
                '  3.13.17-arm'
                $hasVersion = (Get-Content -LiteralPath $cache -Raw).Contains("<code>$pyenvVersion</code>")
                if ($Case -ne 'PyenvStillStale' -and ($Case -eq 'PyenvListed' -or $hasVersion -or $script:refreshed)) {
                    "  $pyenvVersion"
                }
            }
            'update --ignore' {
                Add-Content -LiteralPath $events -Value "mirror=$env:PYTHON_BUILD_MIRROR_URL"
                if ($Case -eq 'PyenvUpdateFailure') { $global:LASTEXITCODE = 1; return }
                $script:refreshed = $true
            }
            'install 3.12.10-arm' {}
            default { throw "Unexpected pyenv operation: $command" }
        }
    }
    try {
        Invoke-Expression $block
    } finally {
        $mirror = [Environment]::GetEnvironmentVariable('PYTHON_BUILD_MIRROR_URL', 'Process')
        Set-Content -LiteralPath (Join-Path $Fixture 'mirror-after.txt') -Value $mirror
    }
    exit 0
}

if ($Case) {
    # Execute the real log initialization and Build/Test/results statements, never DUT preparation.
    $scriptDrive = $Fixture
    $data = Join-Path $Fixture 'hobl_data'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    $events = Join-Path $Fixture 'events.log'
    $config = @{
        Instance = 'HoblFastApi_' + [guid]::NewGuid().ToString('N')
        Directory = Join-Path $data 'fast_api_loop_2_fixture'
        Output = Join-Path $data 'fast_api_001.etl'
        Profiles = @('CPU', 'DiskIO', 'FileIO', (Join-Path $resources 'profile with spaces.wprp'))
        FileMode = $true
    }
    $TraceConfig = if ($Case -eq 'Default') { '' } else {
        [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($config | ConvertTo-Json -Compress)))
    }
    $runner = Get-Command (Join-Path $resources 'fast_api_run.ps1')
    $statements = $runner.ScriptBlock.Ast.EndBlock.Statements
    $first = ($statements | Where-Object { $_.Extent.Text.StartsWith('$LOG_DIR =') }).Extent.StartOffset
    $last = ($statements | Where-Object { $_.Extent.Text.StartsWith('$METRICS_FILE =') }).Extent.EndOffset
    $initialization = ($statements | Where-Object {
        $_.Extent.StartOffset -ge $first -and $_.Extent.EndOffset -le $last
    } | ForEach-Object { $_.Extent.Text }) -join "`n"
    Invoke-Expression ($initialization.Replace('$PSScriptRoot', '$resources'))
    $logSetup = ($statements | Where-Object {
        $_.Extent.Text.StartsWith('if (-not $logFile)') -or
        ($_.GetType().Name -eq 'FunctionDefinitionAst' -and $_.Name -eq 'log') -or
        $_.Extent.Text.StartsWith('Set-Content -Path $logFile')
    } | ForEach-Object { $_.Extent.Text }) -join "`n"
    Invoke-Expression $logSetup

    function Record([string]$Event) { Add-Content -LiteralPath $events -Value $Event }
    function Write-RunPhaseMarker([string]$Marker) { Record $Marker }
    function Measure-Command([scriptblock]$Expression) {
        Record 'measure.begin'
        try { & $Expression | Out-Null } finally { Record 'measure.end' }
        [pscustomobject]@{ TotalSeconds = 1 }
    }
    function Invoke-FakeUv {
        if ($env:PYTEST_PLUGINS -ne 'fixture_plugin' -or $env:PYTHONPATH -ne 'fixture_path') {
            throw 'Coverage overlay polluted the build environment.'
        }
        Record ('uv ' + ($args -join ' '))
        "$Case build output"
        if ($Case -eq 'BuildException') { throw 'injected build exception' }
        $global:LASTEXITCODE = if ($Case -eq 'BuildFailure') { 1 } else { 0 }
    }
    function Invoke-FakePython {
        if ($args[0] -eq '-I') {
            if ($args[[array]::IndexOf($args, '--cov-winabs') + 1] -ne $CovWinabs -or
                $args[[array]::IndexOf($args, '--realpath-variant') + 1] -ne $RealpathVariant -or
                $args[[array]::IndexOf($args, '--proactor-wakeup') + 1] -ne $ProactorWakeup -or
                $args[[array]::IndexOf($args, '--cov-numbits') + 1] -ne $CovNumbits -or
                $args[[array]::IndexOf($args, '--cov-sqlite-keepopen') + 1] -ne $CovSqliteKeepopen -or
                $args[[array]::IndexOf($args, '--xdist-parallel-start') + 1] -ne $XdistParallelStart -or
                $args[[array]::IndexOf($args, '--xdist-early-exit') + 1] -ne $XdistEarlyExit -or
                $args[[array]::IndexOf($args, '--cov-buffered-lines') + 1] -ne $CovBufferedLines -or
                $args[[array]::IndexOf($args, '--xdist-no-dup-cov') + 1] -ne $XdistNoDupCov -or
                $args[[array]::IndexOf($args, '--win-nt-finalpath') + 1] -ne $WinNtFinalpath -or
                $args[[array]::IndexOf($args, '--protobuf-upb') + 1] -ne $(if ($logSuffix -eq 'ARM64') { $ProtobufUpb } else { 'off' }) -or
                $args[[array]::IndexOf($args, '--cov-sysmon') + 1] -ne $CovSysmon -or
                $args[[array]::IndexOf($args, '--xdist-fast-worker-exit') + 1] -ne $XdistFastWorkerExit) {
                throw 'Path variant options not passed to overlay preparation/finalization.'
            }
            if ($args[3] -eq 'prepare') {
                Record 'cov.prepare'
                if (-not ([IO.Path]::GetFullPath($args[4]).StartsWith($workloadRoot + [IO.Path]::DirectorySeparatorChar))) {
                    throw 'Coverage overlay left the workload volume.'
                }
                $cache = $args[[array]::IndexOf($args, '--protobuf-cache') + 1]
                if ($cache -ne (Join-Path $workloadRoot 'protobuf-upb-cache') -or
                    $args[[array]::IndexOf($args, '--protobuf-index-url') + 1] -ne $env:PIP_INDEX_URL) {
                    throw 'Protobuf cache/index were not passed outside the per-run overlay.'
                }
                New-Item -ItemType Directory -Path $cache -Force | Out-Null
                Set-Content -LiteralPath (Join-Path $cache 'sentinel.txt') -Value 'preserve cache'
                New-Item -ItemType Directory -Path $args[4] -ErrorAction Stop | Out-Null
                $global:LASTEXITCODE = if ($Case -eq 'OverlayFailure') { 1 } else { 0 }
                return
            }
            if ($args[3] -eq 'finalize') {
                Record 'cov.finalize'
                if ($Case -eq 'ReceiptFailure') { $global:LASTEXITCODE = 1; return }
                $metrics = $args[[array]::IndexOf($args, '--metrics') + 1]
                $trials = $args[[array]::IndexOf($args, '--trials') + 1]
                $receipt = $args[[array]::IndexOf($args, '--receipt') + 1]
                Add-Content -LiteralPath $metrics -Value "`ncoverage_report_time_s,0.2`ncoverage_bitmap_read_time_s,0.1"
                $json = '{"variant":"combined","coverage_report_time_s":0.2,"coverage_bitmap_read_time_s":0.1}'
                Add-Content -LiteralPath $trials -Value $json
                Set-Content -LiteralPath $receipt -Value $json
                $global:LASTEXITCODE = 0
                return
            }
            throw "Unexpected helper command: $args"
        }
        if ($env:PYTEST_PLUGINS -ne 'fixture_plugin,hobl_cov_lab' -or
            $env:PYTHONPATH -ne "$overlay$([IO.Path]::PathSeparator)./docs_src") {
            throw 'Coverage overlay did not activate for pytest.'
        }
        Record ('pytest ' + ($args -join ' '))
        "$Case test output"
        $global:LASTEXITCODE = if ($Case -eq 'TestFailure') { 7 } else { 0 }
    }
    function Invoke-HoblWpr {
        param([string[]]$Arguments, [string]$LogPath)
        if ($Arguments[-2] -ne '-instancename' -or $Arguments[-1] -ne $config.Instance) {
            throw 'Test attempted an unnamed or unrelated recorder operation.'
        }
        Record "wpr.$($Arguments[0])"
        Add-Content -LiteralPath $LogPath -Value ($Arguments -join '|')
        if ($Arguments[0] -eq '-start') {
            if ($Arguments -notcontains $config.Profiles[-1]) { throw 'Custom profile path was split.' }
            if ($Case -eq 'StartFailure') { throw 'injected start failure' }
            $pdbDir = Join-Path $config.Directory 'fast_api.etl.NGENPDB'
            New-Item -ItemType Directory -Path $pdbDir -Force | Out-Null
            Set-Content -LiteralPath (Join-Path $pdbDir 'pre-existing.pdb') -Value 'old sidecar'
            Set-Content -LiteralPath (Join-Path $config.Directory 'unrelated.pdb') -Value 'preserve'
        }
        if ($Arguments[0] -eq '-stop') {
            if ($Arguments -notcontains '-skipPdbGen') { throw 'WPR stop can generate long NGENPDB sidecars.' }
            if ($Case -in @('StopFailure', 'StopCancelFailure')) { throw 'injected stop failure' }
            Set-Content -LiteralPath $Arguments[1] -Value 'selected ETL fixture'
            $longDir = Join-Path "$($Arguments[1]).NGENPDB" (('n' * 120) + '\' + ('p' * 120))
            New-Item -ItemType Directory -Path $longDir -Force | Out-Null
            Set-Content -LiteralPath (Join-Path $longDir 'spurious.pdb') -Value 'new sidecar'
        }
        if ($Arguments[0] -eq '-cancel' -and $Case -eq 'StopCancelFailure') { throw 'injected cancel failure' }
    }
    if ($Case -eq 'AbortBeforeStart') {
        Invoke-HoblTrace -Config $selectedTrace -Action Abort
        Invoke-HoblTrace -Config $selectedTrace -Action Start
        throw 'Pre-start abort did not fence the runner.'
    }
    if ($Case -eq 'AbortRecording') {
        Invoke-HoblTrace -Config $selectedTrace -Action Start
        Invoke-HoblTrace -Config $selectedTrace -Action Abort
        Invoke-HoblTrace -Config $selectedTrace -Action Abort
        exit 0
    }
    if ($Case -eq 'RepeatStop') {
        Invoke-HoblTrace -Config $selectedTrace -Action Start
        Invoke-HoblTrace -Config $selectedTrace -Action Stop
        Invoke-HoblTrace -Config $selectedTrace -Action Stop
        Invoke-HoblTrace -Config $selectedTrace -Action Abort
        exit 0
    }
    $venvUv = 'Invoke-FakeUv'
    $venvPython = 'Invoke-FakePython'
    $env:PYTEST_PLUGINS = 'fixture_plugin'
    $env:PYTHONPATH = 'fixture_path'
    $workloadRoot = (New-Item -ItemType Directory -Path (Join-Path $Fixture 'workload volume') -Force).FullName
    $workload = @{ Venv = Join-Path $workloadRoot '.venv' }
    $CovVariant = 'combined'
    $CovWinabs = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $RealpathVariant = if ($Case -eq 'Default') { 'off' } elseif ($Case -eq 'SelectedSerial') { 'stock' } else { 'exact' }
    $ProactorWakeup = if ($Case -eq 'Default') { 'off' } else { 'iocp' }
    $CovNumbits = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $CovSqliteKeepopen = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistParallelStart = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistEarlyExit = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $CovBufferedLines = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistNoDupCov = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $WinNtFinalpath = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $CovSysmon = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistFastWorkerExit = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $ProtobufUpb = if ($Case -eq 'SelectedSerial') { 'off' } else { 'on' }
    $logSuffix = if ($Case -eq 'Default') { 'x64' } else { 'ARM64' }
    $env:PIP_INDEX_URL = 'https://packagefeedproxy.microsoft.io/pypi/simple'
    $LoopNum = 2
    $Workers = if ($Case -eq 'SelectedSerial') { '0' } else { 'auto' }
    $timeTraceFile = Join-Path $data 'result_time.trace'
    $startTime = (Get-Date).ToString('o')
    $begin = ($statements | Where-Object { $_.Extent.Text.StartsWith('$labRoot =') }).Extent.StartOffset
    $body = ($statements | Where-Object { $_.Extent.StartOffset -ge $begin } |
        ForEach-Object { $_.Extent.Text }) -join "`n"
    Invoke-Expression ($body.Replace('$PSScriptRoot', '$resources'))
    throw 'Runner did not exit with its workload status.'
}

function Assert([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw " ERROR - $Message" }
}
$pwsh = (Get-Process -Id $PID).Path
foreach ($name in 'fast_api_prep.ps1', 'fast_api_run.ps1') {
    $ast = (Get-Command (Join-Path $resources $name)).ScriptBlock.Ast
    $binding = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n`$PythonVersion")
    Assert ((& $binding) -eq '3.13.17') "$name Python default changed."
    $architecture = ($ast.EndBlock.Statements | Where-Object { $_.Extent.Text.StartsWith('if ($arch -eq "64-bit"') }).Extent.Text
    $selection = [scriptblock]::Create(
        'param($Version, $Processor)' + "`n" +
        '$PythonVersion = $Version; $arch = "64-bit"; $processorArch = $Processor' + "`n" +
        $architecture + "`n" + '[pscustomobject]@{ Requested = $PythonVersion; Pyenv = $pyenvVersion }')
    foreach ($version in '3.12.10', '3.13.17') {
        Assert ((& $binding -PythonVersion $version) -eq $version) "$name rejected a supported Python."
        foreach ($processor in 'AMD64', 'ARM64') {
            $chosen = & $selection $version $processor
            $expected = if ($processor -eq 'ARM64') { "$version-arm" } else { $version }
            Assert ($chosen.Requested -eq $version -and $chosen.Pyenv -eq $expected) "$name overwrote the version parameter."
        }
    }
    foreach ($version in '', '3.13', '3.13.17-arm', '3.12.11', '3.13.17 -Other') {
        $rejected = $false
        try { & $binding -PythonVersion $version | Out-Null } catch { $rejected = $true }
        Assert $rejected "$name accepted invalid Python version."
    }
    if ($name -eq 'fast_api_prep.ps1') {
        & $binding -PrepReceipt 'fast_api13_py3_13_17_drive_v2_R_11111111-2222-3333-4444-555555555555.ready' | Out-Null
    }
}
& {
    $layout = Join-Path $resources 'fast_api_workload.ps1'
    $volumeId = '11111111-2222-3333-4444-555555555555'
    $scriptDrive = Split-Path -Qualifier $resources
    foreach ($version in '3.12.10', '3.12.10-arm', '3.13.17', '3.13.17-arm') {
        $venv = if ($version -like '3.12.10*') { '.venv' } else { '.venv-3.13.17' }
        $paths = & $layout -PythonVersion $version -ValidateOnly
        Assert ($paths.Venv -eq "$scriptDrive\hobl_bin\fast_api_resources\$venv") 'Default-drive venv isolation failed.'
    }
    $layoutFixture = @{ Checked = [System.Collections.Generic.List[string]]::new(); ForeignPath = '' }
    function log { process {} }
    function Test-Path { param($LiteralPath, $PathType, $ErrorAction) return $true }
    function Get-Item { param($LiteralPath, [switch]$Force, $ErrorAction) [pscustomobject]@{ PSIsContainer = $true; FullName = $LiteralPath } }
    function Get-Volume {
        param($DriveLetter, $FilePath, $ErrorAction)
        if ($FilePath) { $layoutFixture.Checked.Add($FilePath) }
        [pscustomobject]@{
            DriveType = 'Fixed'; FileSystem = 'NTFS'; Path = "\\?\Volume{$volumeId}\"
            UniqueId = if ($FilePath -and $FilePath -eq $layoutFixture.ForeignPath) { 'wrong-volume' } else { $volumeId }
        }
    }
    foreach ($version in '3.12.10', '3.12.10-arm', '3.13.17', '3.13.17-arm') {
        $venv = if ($version -like '3.12.10*') { '.venv' } else { '.venv-3.13.17' }
        $layoutFixture.Checked.Clear()
        $paths = & $layout -WorkloadDrive 'R:' -ExpectedVolumeId $volumeId -PythonVersion $version -ValidateOnly
        Assert ($paths.Venv -eq "R:\hobl_workloads\fast_api\$venv") 'Selected-drive venv isolation failed.'
        Assert ($paths.Runtime -eq "R:\hobl_workloads\fast_api\python-$version") 'Selected runtime does not match pyenv.'
        Assert ($layoutFixture.Checked.Contains($paths.Venv) -and $layoutFixture.Checked.Contains($paths.Runtime)) 'Resolved venv/runtime missed volume validation.'
        foreach ($foreign in $paths.Venv, $paths.Runtime) {
            $layoutFixture.ForeignPath = $foreign
            $rejected = $false
            try { & $layout -WorkloadDrive 'R:' -ExpectedVolumeId $volumeId -PythonVersion $version -ValidateOnly | Out-Null }
            catch { $rejected = $_.Exception.Message -like '*different volume*' }
            Assert $rejected 'Venv/runtime on another volume was accepted.'
        }
        $layoutFixture.ForeignPath = ''
    }
    foreach ($version in '', '3.12.11', '3.13.17-ARM', '3.13.17-arm-other') {
        $rejected = $false
        try { & $layout -PythonVersion $version -ValidateOnly | Out-Null } catch { $rejected = $true }
        Assert $rejected 'Layout accepted an unsupported pyenv tag.'
    }
}
Write-Host 'PASS: Python dropdown binding, architecture tags, legacy/new venv paths and volume validation (no DUT changes).'
$runnerParameters = (Get-Command (Join-Path $resources 'fast_api_run.ps1')).ScriptBlock.Ast.ParamBlock.Extent.Text
$bindRunner = [scriptblock]::Create($runnerParameters + "`n[pscustomobject]@{ CovWinabs = `$CovWinabs; RealpathVariant = `$RealpathVariant; ProactorWakeup = `$ProactorWakeup }")
$defaults = & $bindRunner
Assert ($defaults.CovWinabs -eq 'on' -and $defaults.RealpathVariant -eq 'exact') 'Windows path defaults changed.'
Assert ($defaults.ProactorWakeup -eq 'iocp') 'Windows IOCP default changed.'
Assert ((& $bindRunner -ProactorWakeup off).ProactorWakeup -eq 'off') 'IOCP override not bound.'
$bindNumbits = [scriptblock]::Create($runnerParameters + "`n`$CovNumbits")
Assert ((& $bindNumbits) -eq 'on' -and (& $bindNumbits -CovNumbits off) -eq 'off') 'Numbits defaults/override changed.'
$bindSqlite = [scriptblock]::Create($runnerParameters + "`n`$CovSqliteKeepopen")
Assert ((& $bindSqlite) -eq 'on' -and (& $bindSqlite -CovSqliteKeepopen off) -eq 'off') 'SQLite defaults/override changed.'
$bindStartup = [scriptblock]::Create($runnerParameters + "`n`$XdistParallelStart")
Assert ((& $bindStartup) -eq 'on' -and (& $bindStartup -XdistParallelStart off) -eq 'off') 'Startup defaults/override changed.'
$bindEarly = [scriptblock]::Create($runnerParameters + "`n`$XdistEarlyExit")
Assert ((& $bindEarly) -eq 'on' -and (& $bindEarly -XdistEarlyExit off) -eq 'off') 'Early exit defaults/override changed.'
$bindBuffered = [scriptblock]::Create($runnerParameters + "`n`$CovBufferedLines")
Assert ((& $bindBuffered) -eq 'on' -and (& $bindBuffered -CovBufferedLines off) -eq 'off') 'Buffered lines defaults/override changed.'
$bindNoDup = [scriptblock]::Create($runnerParameters + "`n`$XdistNoDupCov")
Assert ((& $bindNoDup) -eq 'on' -and (& $bindNoDup -XdistNoDupCov off) -eq 'off') 'No-duplicate coverage defaults/override changed.'
$bindFinalpath = [scriptblock]::Create($runnerParameters + "`n`$WinNtFinalpath")
Assert ((& $bindFinalpath) -eq 'on' -and (& $bindFinalpath -WinNtFinalpath off) -eq 'off') 'NT final-path defaults/override changed.'
$bindProtobuf = [scriptblock]::Create($runnerParameters + "`n`$ProtobufUpb")
Assert ((& $bindProtobuf) -eq 'on' -and (& $bindProtobuf -ProtobufUpb off) -eq 'off') 'Protobuf upb defaults/override changed.'
$bindSysmon = [scriptblock]::Create($runnerParameters + "`n`$CovSysmon")
Assert ((& $bindSysmon) -eq 'on' -and (& $bindSysmon -CovSysmon off) -eq 'off') 'Sysmon defaults/override changed.'
$bindFastExit = [scriptblock]::Create($runnerParameters + "`n`$XdistFastWorkerExit")
Assert ((& $bindFastExit) -eq 'on' -and (& $bindFastExit -XdistFastWorkerExit off) -eq 'off') 'Fast worker exit defaults/override changed.'
foreach ($options in @(@{CovWinabs='off'; RealpathVariant='stock'}, @{CovWinabs='on'; RealpathVariant='off'})) {
    $bound = & $bindRunner @options
    Assert ($bound.CovWinabs -eq $options.CovWinabs -and $bound.RealpathVariant -eq $options.RealpathVariant) 'Path overrides not bound.'
}
foreach ($options in @(@{CovWinabs='invalid'}, @{RealpathVariant='invalid'}, @{ProactorWakeup='invalid'}, @{CovNumbits='invalid'}, @{CovSqliteKeepopen='invalid'}, @{XdistParallelStart='invalid'}, @{XdistEarlyExit='invalid'}, @{CovBufferedLines='invalid'}, @{XdistNoDupCov='invalid'}, @{WinNtFinalpath='invalid'}, @{ProtobufUpb='invalid'}, @{CovSysmon='invalid'}, @{XdistFastWorkerExit='invalid'})) {
    $rejected = $false
    try { & $bindRunner @options | Out-Null } catch { $rejected = $true }
    Assert $rejected 'Invalid path variant accepted by runner.'
}
$root = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-trace-tests-' + [guid]::NewGuid()))
try {
    foreach ($caseName in @('PyenvInstalled', 'PyenvListed', 'PyenvCache', 'PyenvMalformedCache',
                            'PyenvMissingVersion', 'PyenvDownloadFailure', 'PyenvStillStale',
                            'PyenvUpdateFailure', 'PyenvInstalledListFailure', 'PyenvAbsentMirror')) {
        $fixturePath = (New-Item -ItemType Directory -Path (Join-Path $root.FullName $caseName)).FullName
        & $pwsh -NoProfile -File $PSCommandPath -Case $caseName -Fixture $fixturePath *> (Join-Path $fixturePath 'console.log')
        $exitCode = $LASTEXITCODE
        $failed = $caseName -in @('PyenvStillStale', 'PyenvUpdateFailure', 'PyenvInstalledListFailure')
        Assert (($exitCode -eq 0) -ne $failed) "$caseName returned unexpected exit code $exitCode."
        $events = @(Get-Content -LiteralPath (Join-Path $fixturePath 'events.log'))
        $homeDir = Join-Path $fixturePath 'custom pyenv'
        Assert ((Get-Content -LiteralPath (Join-Path $homeDir 'versions\3.13.17-arm\sentinel.txt') -Raw).Trim() -eq
            'preserve shared interpreter') "$caseName modified shared Python."
        Assert (-not @(Get-ChildItem -LiteralPath $homeDir -Filter '.versions_cache.*.tmp' -Force).Count) 'Cache temp file leaked.'
        $mirror = (Get-Content -LiteralPath (Join-Path $fixturePath 'mirror-after.txt') -Raw).Trim()
        $expectedMirror = if ($caseName -eq 'PyenvAbsentMirror') { '' } else { 'fixture://original-mirror' }
        Assert ($mirror -eq $expectedMirror) "$caseName leaked the fallback mirror setting."
        if ($caseName -in @('PyenvInstalled', 'PyenvInstalledListFailure')) {
            Assert (($events -join ',') -eq 'versions --bare') "$caseName unexpectedly refreshed or installed."
            continue
        }
        if ($caseName -eq 'PyenvListed') {
            Assert (($events -join ',') -eq 'versions --bare,install --list,install 3.12.10-arm') 'Available version needlessly refreshed.'
            continue
        }
        Assert ($events -contains 'download-cache') "$caseName skipped cache refresh."
        if ($caseName -eq 'PyenvCache') {
            Assert ($events -notcontains 'update --ignore') 'Valid cache needlessly invoked update.'
        } else {
            Assert ($events -contains 'update --ignore') "$caseName skipped fallback."
            Assert ($events -contains 'mirror=https://www.python.org/ftp/python') 'Fallback used wrong mirror.'
        }
        Assert (($events -contains 'install 3.12.10-arm') -ne $failed) "$caseName installed an unavailable version."
        if ($caseName -in @('PyenvMalformedCache', 'PyenvMissingVersion', 'PyenvDownloadFailure', 'PyenvUpdateFailure')) {
            Assert ((Get-Content -LiteralPath (Join-Path $homeDir '.versions_cache.xml') -Raw) -notmatch '3.12.10') 'Invalid cache replaced original.'
        }
        if ($failed) {
            Assert ((Get-Content -LiteralPath (Join-Path $fixturePath 'console.log') -Raw).Contains(
                ' ERROR - Python 3.12.10-arm is not available in pyenv-win after refreshing the version cache.')) 'Missing availability failure.'
        }
    }
    Write-Host 'PASS: conditional Python install, validated active cache refresh, fallback, mirror restoration and shared-version preservation (mock tools only).'
    foreach ($caseName in @('Selected', 'SelectedSerial', 'Default', 'BuildFailure', 'TestFailure', 'BuildException',
                            'StartFailure', 'StopFailure', 'StopCancelFailure', 'AbortBeforeStart',
                            'AbortRecording', 'RepeatStop', 'OverlayFailure', 'ReceiptFailure')) {
        $fixturePath = (New-Item -ItemType Directory -Path (Join-Path $root.FullName $caseName)).FullName
        & $pwsh -NoProfile -File $PSCommandPath -Case $caseName -Fixture $fixturePath *> (Join-Path $fixturePath 'console.log')
        $exitCode = $LASTEXITCODE
        $expectedExit = if ($caseName -eq 'TestFailure') { 7 } elseif (
            $caseName -in @('BuildFailure', 'BuildException', 'StartFailure', 'StopFailure', 'StopCancelFailure', 'AbortBeforeStart',
                           'OverlayFailure', 'ReceiptFailure')
        ) { 1 } else { 0 }
        if ($exitCode -ne $expectedExit) { Get-Content (Join-Path $fixturePath 'console.log') | Write-Host }
        Assert ($exitCode -eq $expectedExit) "$caseName returned $exitCode instead of $expectedExit."
        $eventsFile = Join-Path $fixturePath 'events.log'
        $events = if (Test-Path $eventsFile) { @(Get-Content $eventsFile) } else { @() }
        $data = Join-Path $fixturePath 'hobl_data'
        $selected = Join-Path $data 'fast_api_loop_2_fixture'
        $workloadRoot = Join-Path $fixturePath 'workload volume'
        if (Test-Path -LiteralPath $workloadRoot) {
            Assert (-not @(Get-ChildItem -LiteralPath $workloadRoot -Directory -Filter 'cov-lab-*').Count) 'Per-run coverage overlay leaked.'
            Assert ((Get-Content -LiteralPath (Join-Path $workloadRoot 'protobuf-upb-cache\sentinel.txt') -Raw).Trim() -eq
                'preserve cache') 'Persistent protobuf cache was removed by loop cleanup.'
        }
        if ($caseName -eq 'OverlayFailure') {
            Assert (($events -join ',') -eq 'cov.prepare') 'Workload/tracing ran after overlay preparation failed.'
            continue
        }
        if ($caseName -eq 'Default') {
            Assert ((Get-Content (Join-Path $fixturePath 'console.log') -Raw).Contains(
                'Protobuf ARM64 overlay disabled on x64')) 'x64 did not explain its native-wheel fallback.'
            Assert (-not @($events | Where-Object { $_ -like 'wpr.*' }).Count) 'Default runner controlled WPR.'
            Assert (Test-Path (Join-Path $data 'fast_api_results.csv')) 'Default metrics missing.'
            continue
        }
        $state = (Get-Content (Join-Path $selected 'trace_state.txt') -Raw).Trim()
        $expectedState = switch ($caseName) {
            'StartFailure' { 'Failed' }
            'StopFailure' { 'Failed' }
            'StopCancelFailure' { 'CleanupFailed' }
            'AbortBeforeStart' { 'Aborted' }
            'AbortRecording' { 'Aborted' }
            default { 'Stopped' }
        }
        Assert ($state -eq $expectedState) "$caseName left state $state instead of $expectedState."
        if ($state -in @('Stopped', 'Aborted') -and $caseName -ne 'AbortBeforeStart') {
            Assert (-not (Test-Path -LiteralPath (Join-Path $selected 'fast_api.etl.NGENPDB'))) 'Long NGENPDB sidecar was retained.'
            Assert ((Get-Content -LiteralPath (Join-Path $selected 'unrelated.pdb') -Raw).Trim() -eq 'preserve') 'Unrelated PDB was removed.'
            Assert (Test-Path -LiteralPath (Join-Path $selected 'fast_api.etl')) 'ETL was removed with its sidecar.'
        }
        if ($caseName -eq 'AbortBeforeStart') {
            Assert ($events.Count -eq 0) 'Timed-out runner started a late recorder.'
            continue
        }
        $wprEvents = @($events | Where-Object { $_ -like 'wpr.*' })
        if ($caseName -eq 'StartFailure') {
            Assert (($wprEvents -join ',') -eq 'wpr.-start,wpr.-cancel') 'Start failure was not cleaned up.'
            Assert (-not @($events | Where-Object { $_ -like 'uv *' }).Count) 'Workload ran after capture start failed.'
            continue
        }
        $expectedWpr = if ($caseName -in @('StopFailure', 'StopCancelFailure')) {
            'wpr.-start,wpr.-stop,wpr.-cancel'
        } else { 'wpr.-start,wpr.-stop' }
        Assert (($wprEvents -join ',') -eq $expectedWpr) "$caseName leaked or double-stopped a recorder."
        $measuring = $false
        foreach ($event in $events) {
            if ($event -eq 'measure.begin') { $measuring = $true }
            if ($event -eq 'measure.end') { $measuring = $false }
            if ($event -like 'wpr.*') { Assert (-not $measuring) 'WPR overhead entered build/test timing.' }
            if ($event -like 'cov.*') { Assert (-not $measuring) 'Coverage preparation/receipt overhead entered build/test timing.' }
        }
        if ($events -contains 'cov.prepare') {
            Assert ($events.IndexOf('cov.prepare') -lt $events.IndexOf('wpr.-start')) 'Coverage copy/patch happened during tracing.'
        }
        if ($events -contains 'cov.finalize') {
            Assert ($events.IndexOf('cov.finalize') -gt $events.IndexOf('wpr.-stop')) 'Coverage receipt happened during tracing.'
        }
        if ($caseName -in @('Selected', 'SelectedSerial', 'TestFailure')) {
            Assert ($events.IndexOf('wpr.-start') -eq $events.IndexOf('phase.run_build.start') - 1) 'Capture did not start at Build boundary.'
            Assert ($events.IndexOf('wpr.-stop') -eq $events.IndexOf('phase.run_test.end') + 1) 'Capture did not stop at Test boundary.'
            Assert ($events.IndexOf('wpr.-stop') -lt $events.IndexOf('phase.run_results.start')) 'Capture included results reporting.'
            $pytest = $events | Where-Object { $_ -like 'pytest *' }
            $workers = if ($caseName -eq 'SelectedSerial') { '0 --dist no' } else { 'auto --dist loadgroup' }
            Assert ($pytest -like "*-n $workers --cov --cov-context=test --cov-report=term tests scripts\tests") 'Test workload or coverage changed.'
            foreach ($name in @('fast_api.etl', 'fast_api_build.log', 'fast_api_test.log', 'fast_api_run.log', 'fast_api_results.csv',
                                'fast_api_cov_receipt.json')) {
                Assert (Test-Path (Join-Path $selected $name)) "Selected artifact missing: $name"
            }
            Assert (Test-Path (Join-Path $data 'fast_api_001.etl')) 'Existing tool ETL alias missing.'
            $metrics = Get-Content (Join-Path $selected 'fast_api_results.csv') -Raw
            Assert ($metrics -match 'scenario_runtime,2' -and $metrics -match 'build_time,1' -and $metrics -match 'test_time,1') 'Measured metrics changed.'
            Assert ($metrics -match 'coverage_report_time_s,0.2' -and $metrics -match 'coverage_bitmap_read_time_s,0.1') 'Coverage timings missing.'
            Assert (Test-Path (Join-Path $data 'fast_api_cov_trials.jsonl')) 'Root per-loop receipt missing.'
        }
        if ($caseName -eq 'Selected') {
            $original = Get-Content (Join-Path $selected 'fast_api_build.log') -Raw
            & $pwsh -NoProfile -File $PSCommandPath -Case Default -Fixture $fixturePath *> (Join-Path $fixturePath 'next-loop.log')
            Assert ($LASTEXITCODE -eq 0) 'Later loop failed.'
            Assert ((Get-Content (Join-Path $selected 'fast_api_build.log') -Raw) -eq $original) 'Later loop overwrote selected artifacts.'
            Assert ((Get-Content (Join-Path $data 'fast_api_build.log') -Raw) -match 'Default build output') 'Latest-loop log compatibility lost.'
        }
    }
    Write-Host 'PASS: selected boundaries, timing, workloads, retained artifacts, named ownership, failures and abort recovery (mock WPR only).'
} finally {
    Remove-Item -LiteralPath $root.FullName -Recurse -Force
}
