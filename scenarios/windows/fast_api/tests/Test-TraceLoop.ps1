# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

param([string]$Case, [string]$Fixture)
$ErrorActionPreference = 'Stop'
$resources = (Resolve-Path (Join-Path $PSScriptRoot '..\fast_api_resources')).Path
. (Join-Path $resources 'fast_api_venv_link.ps1')
$runnerAst = (Get-Command (Join-Path $resources 'fast_api_run.ps1')).ScriptBlock.Ast
foreach ($definition in $runnerAst.EndBlock.Statements | Where-Object {
    $_ -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    ($_.Name -like '*HoblPythonDll*' -or $_.Name -like '*HoblDirectGit*' -or $_.Name -eq 'Remove-HoblPytestTemps')
}) {
    . ([scriptblock]::Create($definition.Extent.Text))
}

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
    $TraceConfig = if ($Case -in 'Default', 'CpuDefault') { '' } else {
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
    $originalLog = (Get-Command log).ScriptBlock
    function log {
        param([Parameter(ValueFromPipeline)]$Message)
        process {
            if ($Message -like 'Activated Clang-CL*') { Record 'dll.activate' }
            if ($Message -like 'Restored stock python313.dll*') { Record 'dll.restore' }
            if ($Message -like 'Cleaned * leaked pytest temporary*') { Record 'pyc.cleanup' }
            & $originalLog $Message
        }
    }
    function Write-RunPhaseMarker([string]$Marker) { Record $Marker }
    function Measure-Command([scriptblock]$Expression) {
        Record 'measure.begin'
        try { & $Expression | Out-Null } finally { Record 'measure.end' }
        [pscustomobject]@{ TotalSeconds = 1 }
    }
    function Invoke-FakeUv {
        Assert-ActiveDll
        if (Test-Path -LiteralPath (Join-Path $cacheDirectory 'before.pyc.123')) {
            throw 'Previous-loop pytest temporary file entered Build.'
        }
        if ($env:PYTEST_PLUGINS -ne 'fixture_plugin' -or $env:PYTHONPATH -ne 'fixture_path') {
            throw 'Coverage overlay polluted the build environment.'
        }
        $expectedLinkMode = if ($UvLinkMode -ne 'default') { $UvLinkMode } else { $null }
        $actualLinkMode = if (Test-Path Env:UV_LINK_MODE) { $env:UV_LINK_MODE } else { $null }
        if ($actualLinkMode -ne $expectedLinkMode) {
            throw "Unexpected UV_LINK_MODE during uv build: $actualLinkMode"
        }
        Record ('uv ' + ($args -join ' '))
        "$Case build output"
        if ($Case -eq 'BuildException') { throw 'injected build exception' }
        $global:LASTEXITCODE = if ($Case -eq 'BuildFailure') { 1 } else { 0 }
    }
    function Invoke-FakePython {
        Assert-ActiveDll
        if ($args[0] -eq 'runtime-verify') {
            Record 'runtime.verify'
            if ($Case -eq 'DllValidationFailure') { throw 'injected runtime verification failure' }
            return
        }
        if ($args[2] -like '*hobl_cpu_probe.py') {
            Record 'cpu.probe'
            if ($CpuOnly -ne 'on' -or $args[[array]::IndexOf($args, '--workers') + 1] -ne $Workers) {
                throw 'CPU probe selection or worker forwarding failed.'
            }
            if ($Case -eq 'CpuFailure') { $global:LASTEXITCODE = 7; return }
            Set-Content -LiteralPath $METRICS_FILE -Value "scenario_runtime,5`ncpu_1core_time_s,2`ncpu_allcore_time_s,3"
            Set-Content -LiteralPath $args[[array]::IndexOf($args, '--json') + 1] -Value '{"cpu":"fixture"}'
            $global:LASTEXITCODE = 0
            return
        }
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
                $args[[array]::IndexOf($args, '--argon2-neon') + 1] -ne $(if ($logSuffix -eq 'ARM64') { $Argon2Neon } else { 'off' }) -or
                $args[[array]::IndexOf($args, '--cov-sysmon') + 1] -ne $CovSysmon -or
                $args[[array]::IndexOf($args, '--xdist-fast-worker-exit') + 1] -ne $XdistFastWorkerExit -or
                $args[[array]::IndexOf($args, '--cov-bulk-combine') + 1] -ne $CovBulkCombine -or
                $args[[array]::IndexOf($args, '--pytest-no-double-gc') + 1] -ne $PytestNoDoubleGc -or
                $args[[array]::IndexOf($args, '--pytest-fast-ctrl-exit') + 1] -ne $PytestFastCtrlExit -or
                $args[[array]::IndexOf($args, '--pytest-parallel-rmrf') + 1] -ne $PytestParallelRmrf -or
                $args[[array]::IndexOf($args, '--win-fast-platform') + 1] -ne $WinFastPlatform -or
                $args[[array]::IndexOf($args, '--win-lazy-mimetypes') + 1] -ne $WinLazyMimetypes -or
                $args[[array]::IndexOf($args, '--win-timeout-watchdog') + 1] -ne $WinTimeoutWatchdog -or
                $args[[array]::IndexOf($args, '--win-venv-symlink') + 1] -ne $WinVenvSymlink -or
                $args[[array]::IndexOf($args, '--anyio-thread-cache') + 1] -ne $AnyioThreadCache -or
                $args[[array]::IndexOf($args, '--collect-stat-cache') + 1] -ne $CollectStatCache -or
                $args[[array]::IndexOf($args, '--xdist-fast-loadgroup') + 1] -ne $XdistFastLoadgroup -or
                $args[[array]::IndexOf($args, '--xdist-file-dispatch') + 1] -ne $XdistFileDispatch -or
                $args[[array]::IndexOf($args, '--socketserver-wakeup') + 1] -ne $SocketserverWakeup -or
                $args[[array]::IndexOf($args, '--logfire-lazy') + 1] -ne $LogfireLazy -or
                $args[[array]::IndexOf($args, '--anyio-lazy') + 1] -ne $AnyioLazy -or
                $args[[array]::IndexOf($args, '--cov-lazy-reporters') + 1] -ne $CovLazyReporters -or
                $args[[array]::IndexOf($args, '--win-direct-git') + 1] -ne $WinDirectGit) {
                throw 'Path variant options not passed to overlay preparation/finalization.'
            }
            if ($args[3] -eq 'finalize') {
                if ($args[[array]::IndexOf($args, '--uv-link-mode') + 1] -ne $UvLinkMode) {
                    throw 'UvLinkMode not passed to overlay finalization.'
                }
                if (Test-Path Env:UV_LINK_MODE) {
                    throw 'UV_LINK_MODE leaked past uv build.'
                }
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
                $argon2CacheArg = $args[[array]::IndexOf($args, '--argon2-cache') + 1]
                if ($argon2CacheArg -ne (Join-Path $workloadRoot 'argon2-neon-cache') -or
                    $args[[array]::IndexOf($args, '--argon2-index-url') + 1] -ne $env:PIP_INDEX_URL) {
                    throw 'Argon2 cache/index were not passed outside the per-run overlay.'
                }
                New-Item -ItemType Directory -Path $cache -Force | Out-Null
                Set-Content -LiteralPath (Join-Path $cache 'sentinel.txt') -Value 'preserve cache'
                New-Item -ItemType Directory -Path $args[4] -ErrorAction Stop | Out-Null
                $global:LASTEXITCODE = if ($Case -eq 'OverlayFailure') { 1 } else { 0 }
                return
            }
            if ($args[3] -eq 'finalize') {
                Record 'cov.finalize'
                if ($Case -in 'DllRestoreFailure', 'DllRestoreTestFailure') {
                    $script:restoreLock = [IO.File]::Open($runtimeDll, 'Open', 'Read', 'None')
                }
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
        Set-Content -LiteralPath (Join-Path $cacheDirectory 'after.pyc.456') -Value 'pytest temporary fixture'
        "$Case test output"
        $global:LASTEXITCODE = if ($Case -in 'TestFailure', 'DllRestoreTestFailure') { 7 } else { 0 }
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
    $runtime = (New-Item -ItemType Directory -Path (Join-Path $workloadRoot 'python-3.13.17-arm') -Force).FullName
    Set-Content -LiteralPath (Join-Path $runtime '.hobl-runtime') -Value 'private'
    $runtimeDll = Join-Path $runtime 'python313.dll'
    $overrideDir = (New-Item -ItemType Directory -Path (Join-Path $workloadRoot 'py313-dll-cache\3.13.17-clang_hybrid_pgo-clang23-3d5cd8df') -Force).FullName
    $overrideDll = Join-Path $overrideDir 'python313.dll'
    Set-Content -LiteralPath $runtimeDll -Value 'stock DLL fixture'
    Set-Content -LiteralPath $overrideDll -Value 'clang DLL fixture'
    $checkout = (New-Item -ItemType Directory -Path (Join-Path $workloadRoot 'checkout') -Force).FullName
    $cacheDirectory = (New-Item -ItemType Directory -Path (Join-Path $checkout '__pycache__') -Force).FullName
    Set-Content -LiteralPath (Join-Path $cacheDirectory 'before.pyc.123') -Value 'previous-loop temporary fixture'
    Set-Content -LiteralPath (Join-Path $cacheDirectory 'keep.pyc') -Value 'normal bytecode fixture'
    $workload = @{ Venv = Join-Path $workloadRoot '.venv-3.13.17'; Runtime = $runtime; Checkout = $checkout }
    $PythonVersion = '3.13.17'
    $WorkloadDrive = if ($Case -in 'Default', 'CpuDefault') { '' } else { Split-Path -Qualifier $runtime }
    $PythonDllBuild = if ($Case -in 'Default', 'CpuDefault') { 'off' } else { 'clang_hybrid_pgo' }
    $pythonDllBuildSha256 = ''
    $pythonDllBuildToolset = if ($PythonDllBuild -ne 'off') { 'clang23' } else { '' }
    $overrideDllPath = if ($PythonDllBuild -ne 'off') { $overrideDll } else { '' }
    $overrideDllLabel = if ($PythonDllBuild -ne 'off') { 'Clang-CL PGO (clang_hybrid_pgo/clang23)' } else { 'Clang-CL PGO' }
    $CpuOnly = if ($Case -like 'Cpu*') { 'on' } else { 'off' }
    function Assert-ActiveDll {
        if ($PythonDllBuild -ne 'off' -and (Get-Content -LiteralPath $runtimeDll -Raw).Trim() -ne 'clang DLL fixture') {
            throw 'Clang DLL was not active before a Python/build invocation.'
        }
    }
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
    $CovBulkCombine = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $PytestNoDoubleGc = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $PytestFastCtrlExit = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $PytestParallelRmrf = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $WinFastPlatform = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $WinLazyMimetypes = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $WinTimeoutWatchdog = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $WinVenvSymlink = 'off' # Real transactional symlink behavior is exercised in Test-VenvLink.
    $AnyioThreadCache = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $CollectStatCache = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistFastLoadgroup = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $XdistFileDispatch = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $SocketserverWakeup = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $XdistFastDiscover = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $CovFastParser = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $CovParallelParse = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $WinDirectStdio = 'off'
    $WinPcoreSerial = 'off'
    $SentryFastGit = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $InlineSnapshotLazy = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $LogfireLazy = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $AnyioLazy = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $CovLazyReporters = if ($Case -eq 'Selected') { 'on' } else { 'off' }
    $UvLinkMode = if ($Case -eq 'Selected') { 'hardlink' } else { 'default' }
    Remove-Item Env:UV_LINK_MODE -ErrorAction SilentlyContinue
    $WinDirectGit = if ($Case -eq 'Default') { 'off' } else { 'on' }
    $ProtobufUpb = if ($Case -eq 'SelectedSerial') { 'off' } else { 'on' }
    $Argon2Neon = if ($Case -eq 'Selected') { 'pool' } else { 'off' }
    $logSuffix = if ($Case -in 'Default', 'CpuDefault') { 'x64' } else { 'ARM64' }
    $env:PIP_INDEX_URL = 'https://packagefeedproxy.microsoft.io/pypi/simple'
    $LoopNum = 2
    $Workers = if ($Case -eq 'SelectedSerial') { '0' } else { 'auto' }
    $timeTraceFile = Join-Path $data 'result_time.trace'
    $startTime = (Get-Date).ToString('o')
    $transaction = $statements | Where-Object {
        $_ -is [System.Management.Automation.Language.TryStatementAst] -and $_.Body.Extent.Text.Contains('Initialize-HoblPythonDll -State')
    }
    $runStatements = $transaction.Body.Statements
    $begin = ($runStatements | Where-Object { $_.Extent.Text.StartsWith('$labRoot =') }).Extent.StartOffset
    $body = ($runStatements | Where-Object { $_.Extent.StartOffset -ge $begin } |
        ForEach-Object { $_.Extent.Text }) -join "`n"
    $initialize = ($runStatements | Where-Object { $_.Extent.Text.StartsWith('Initialize-HoblPythonDll -State') }).Extent.Text
    $cpuBranch = ($runStatements | Where-Object { $_.Extent.Text.StartsWith("if (`$CpuOnly -eq 'on')") -and
        $_.Extent.Text.Contains('hobl_cpu_probe.py') }).Extent.Text
    $dllState = @{ RestoreRequired = $false; Lock = $null }
    $venvLinkState = @{ RestoreRequired = $false; Lock = $null }
    $testExitCode = $null
    $savedExecPriority = [Environment]::GetEnvironmentVariable('HOBL_EXEC_PRIORITY', 'Process')
    $wrapped = "try {`n$initialize`nInvoke-FakePython runtime-verify`n$cpuBranch`n$body`n} finally " + $transaction.Finally.Extent.Text
    Invoke-Expression ($wrapped.Replace('$PSScriptRoot', '$resources'))
    throw 'Runner did not exit with its workload status.'
}

function Assert([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw " ERROR - $Message" }
}
$pwsh = (Get-Process -Id $PID).Path
& {
    $transaction = $runnerAst.EndBlock.Statements | Where-Object {
        $_ -is [Management.Automation.Language.TryStatementAst] -and $_.Body.Extent.Text.Contains('Initialize-HoblVenvLauncher')
    }
    $body = $transaction.Body.Statements
    $initialize = $body | Where-Object { $_.Extent.Text.StartsWith('Initialize-HoblVenvLauncher') }
    $dll = $body | Where-Object { $_.Extent.Text.StartsWith('Initialize-HoblPythonDll') }
    $probe = $body | Where-Object { $_.Extent.Text.StartsWith('& $venvPython -c $validationCode') }
    Assert ($dll.Extent.StartOffset -lt $initialize.Extent.StartOffset -and
        $initialize.Extent.StartOffset -lt $probe.Extent.StartOffset) 'Launcher setup must follow DLL selection and precede Python validation/work.'
    Assert ($transaction.Finally.Extent.Text.Contains('Restore-HoblVenvLauncher')) 'Outer finally does not restore the launcher.'
    foreach ($measure in $runnerAst.FindAll({ param($node)
        $node -is [Management.Automation.Language.CommandAst] -and $node.GetCommandName() -eq 'Measure-Command'
    }, $true)) {
        Assert (-not $measure.Extent.Text.Contains('HoblVenv')) 'Launcher management entered measured work.'
    }
}
& {
    . (Join-Path $resources 'fast_api_wsl.ps1')
    & {
        function Get-Command {
            param($Name, $ErrorAction)
            Assert ($Name -eq 'wsl.exe') 'Transport fixture tried to launch an unexpected executable.'
            [pscustomobject]@{ Source = $pwsh }
        }
        $child = "[Console]::WriteLine('READY'); [Console]::Out.Flush(); `$a=[Console]::In.Read(); `$b=[Console]::In.Read(); `$c=[Console]::In.Read(); [Console]::WriteLine(`"`$a,`$b,`$c`")"
        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($child))
        $lines = [Collections.Generic.List[string]]::new()
        $result = Invoke-HoblWsl -Arguments @('-NoProfile', '-EncodedCommand', $encoded) -OnLine {
            param($line, $process)
            if ($line -eq 'READY') { $process.StandardInput.WriteLine('GO'); $process.StandardInput.Flush() }
            else { $lines.Add($line) }
        } -TimeoutSeconds 10
        Assert ($result.ExitCode -eq 0 -and $lines[0] -eq '71,79,10') 'Host acknowledgement must end in LF, not CRLF.'
        $result = Invoke-HoblWsl -Arguments @('-NoProfile', '-Command', "if ('a`r`nb'.Contains([char]13)) { exit 3 }")
        Assert ($result.ExitCode -eq 0) 'Multiline command arguments retained CRLF.'
    }
    $listing = "  NAME STATE VERSION`n* Ubuntu-26.10 Running 2`n  Old-Distro Stopped 1`n  Ubuntu-24.04 Stopped 2"
    $utf16 = [Text.Encoding]::UTF8.GetString([Text.Encoding]::Unicode.GetBytes($listing))
    Assert ((Select-HoblWslDistro $utf16 '') -eq 'Ubuntu-26.10') 'UTF-16 WSL default parsing failed.'
    Assert ((Select-HoblWslDistro $listing 'Ubuntu-24.04') -eq 'Ubuntu-24.04') 'Explicit WSL distro ignored.'
    foreach ($name in 'Old-Distro', 'Missing') {
        $rejected = $false
        try { Select-HoblWslDistro $listing $name | Out-Null } catch {
            $rejected = $_.Exception.Message.Contains('wsl --install Ubuntu-24.04 --web-download')
        }
        Assert $rejected 'Missing/WSL1 distro did not fail with installation guidance.'
    }
    $model = @{ User = 'root'; Calls = [Collections.Generic.List[string]]::new() }
    function Invoke-HoblWsl {
        param($Arguments)
        $model.Calls.Add($Arguments -join ' ')
        [pscustomobject]@{ Output = if ($Arguments[0] -eq '--list') { $listing } else { $model.User }; ExitCode = 0 }
    }
    Assert ((Get-HoblWsl '').User -eq 'hobl') 'Root default user did not select non-root hobl.'
    $model.User = 'runner'
    Assert ((Get-HoblWsl '').Root -eq '/home/runner/hobl_fast_api') 'Default user workload root is not isolated.'
    Assert ($model.Calls -contains '-d Ubuntu-26.10 --exec id -un') 'Default user was not discovered before root bootstrap.'
    foreach ($file in 'fast_api_wsl_prep.ps1', 'fast_api_wsl_run.ps1') {
        $tokens = $null; $errors = $null
        $ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $resources $file), [ref]$tokens, [ref]$errors)
        Assert (-not $errors) "$file has syntax errors."
        $bind = [scriptblock]::Create($ast.ParamBlock.Extent.Text + "`n`$Distro")
        $options = @{ PrepReceipt = 'fast_api13_wsl_py3_13_17.ready' }
        if ($file -like '*run*') { $options.startTime = '2026-12-09T00:00:00+00:00' }
        Assert ((& $bind @options) -eq '') 'WSL default distro changed.'
        foreach ($bad in '-evil', 'Ubuntu;echo', 'two names') {
            $rejected = $false
            try { & $bind @options -Distro $bad | Out-Null } catch { $rejected = $true }
            Assert $rejected 'WSL wrapper accepted unsafe distro input.'
        }
    }
    $ast = (Get-Command (Join-Path $resources 'fast_api_wsl_run.ps1')).ScriptBlock.Ast
    $statements = $ast.EndBlock.Statements
    $definition = ($statements | Where-Object { $_.Extent.Text.StartsWith("if (-not ('HoblWslPhases'") }).Extent.Text
    Invoke-Expression $definition
    $transaction = ($statements | Where-Object { $_ -is [Management.Automation.Language.TryStatementAst] }).Extent.Text
    $callbackText = ($statements | Where-Object { $_.Extent.Text.StartsWith('$callback =') }).Extent.Text
    $root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-wsl-test-' + [guid]::NewGuid()))).FullName
    try {
        foreach ($mode in 'success', 'failure', 'exception') {
            $logDir = (New-Item -ItemType Directory -Path (Join-Path $root $mode)).FullName
            $results = 'loop-1-' + [guid]::NewGuid().ToString('N')
            $archive = Join-Path $logDir "$results.tar"
            $extract = Join-Path $logDir $results
            $runLog = Join-Path $logDir 'fast_api_run.log'
            $context = [pscustomobject]@{ Distro = 'Ubuntu-26.10'; User = 'runner'; Root = '/home/runner/hobl_fast_api' }
            $selectedTrace = @{ Directory = (New-Item -ItemType Directory -Path (Join-Path $logDir 'selected')).FullName }
            $state = @{ Started = $false; Stopped = $false; ExitCode = 1 }
            $workloadError = $null
            $events = [Collections.Generic.List[string]]::new()
            $fixture = (New-Item -ItemType Directory -Path (Join-Path $logDir 'fixture')).FullName
            Set-Content -LiteralPath (Join-Path $fixture 'fast_api_results.csv') -Value "scenario_runtime,3`nbuild_time,1`ntest_time,2"
            Set-Content -LiteralPath (Join-Path $fixture 'result_time.trace') -Value "Timestamp,build_time,test_time,total_time`n5,1,2,3"
            Set-Content -LiteralPath (Join-Path $fixture 'fast_api_cov_trials.jsonl') -Value '{"trial":1}'
            function Invoke-HoblTrace { param($Config, $Action) $events.Add($Action) }
            function Invoke-HoblWsl {
                param($Arguments, $OnLine, [switch]$AllowFailure, $TimeoutSeconds, $OutputFile)
                if ($OutputFile) {
                    $events.Add('collect')
                    & (Get-Command tar.exe).Source -cf $OutputFile -C $fixture fast_api_results.csv result_time.trace fast_api_cov_trials.jsonl
                    if ($LASTEXITCODE) { throw 'Fixture archive failed' }
                    return
                }
                $writer = [IO.StringWriter]::new()
                $process = [pscustomobject]@{ StandardInput = $writer }
                & $OnLine 'fixture run output' $process
                & $OnLine 'HOBL_TRACE_START' $process
                Assert ($writer.ToString().Trim() -eq 'GO') 'Linux was not acknowledged after WPR start.'
                if ($mode -eq 'exception') { throw 'injected workload error' }
                if ($mode -eq 'success') { & $OnLine 'HOBL_TRACE_STOP' $process }
                return [pscustomobject]@{ ExitCode = if ($mode -eq 'success') { 0 } else { 7 } }
            }
            Invoke-Expression $callbackText
            $caught = $false
            try { Invoke-Expression $transaction } catch {
                if ($_.Exception.Message -notmatch 'injected workload error') { throw }
                $caught = $true
            }
            Assert ($caught -eq ($mode -eq 'exception')) 'WSL exception was lost.'
            Assert (($events -join ',') -eq 'Start,Stop,collect') 'WPR stop/collection ordering changed on WSL failure.'
            Assert (Test-Path -LiteralPath (Join-Path $selectedTrace.Directory 'fast_api_results.csv')) 'Selected WSL results not collected.'
            Assert (Test-Path -LiteralPath (Join-Path $logDir 'result_time.trace')) 'WSL timeline missing.'
            Assert (-not (Test-Path $archive) -and -not (Test-Path $extract)) 'WSL transfer temporary files leaked.'
        }
    } finally { Remove-Item -LiteralPath $root -Recurse -Force }
    Write-Host 'PASS: WSL2 selection, non-root discovery, strict parameters, selected WPR and failure result collection (mock WSL/WPR only).'
}
& {
    $root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-pyc-tests-' + [guid]::NewGuid()))).FullName
    $outside = (New-Item -ItemType Directory -Path (Join-Path $root 'outside')).FullName
    $checkout = (New-Item -ItemType Directory -Path (Join-Path $root 'checkout')).FullName
    $cache = (New-Item -ItemType Directory -Path (Join-Path $checkout 'tests\__pycache__') -Force).FullName
    $venv = (New-Item -ItemType Directory -Path (Join-Path $checkout '.venv-3.13.17\__pycache__') -Force).FullName
    function log { process { Write-Host $_ } }
    try {
        foreach ($name in 'a.pyc.12', 'b.pyc.999', 'a.pyc', 'a.py', 'a.pyc.keep') {
            [IO.File]::WriteAllText((Join-Path $cache $name), 'preserve unless numeric temp')
        }
        [IO.File]::WriteAllText((Join-Path $checkout 'outside-cache.pyc.42'), 'preserve')
        [IO.File]::WriteAllText((Join-Path $venv 'package.pyc.42'), 'preserve venv')
        $target = Join-Path $outside 'external.pyc.42'
        [IO.File]::WriteAllText($target, 'preserve target')
        New-Item -ItemType SymbolicLink -Path (Join-Path $cache 'link.pyc.42') -Target $target | Out-Null
        $junction = Join-Path $checkout '__pycache__'
        New-Item -ItemType Junction -Path $junction -Target $outside | Out-Null
        Remove-HoblPytestTemps $checkout
        Assert (-not (Test-Path (Join-Path $cache 'a.pyc.12')) -and -not (Test-Path (Join-Path $cache 'b.pyc.999'))) 'Numeric pytest temps retained.'
        foreach ($name in 'a.pyc', 'a.py', 'a.pyc.keep', 'link.pyc.42') {
            Assert (Test-Path (Join-Path $cache $name)) 'Normal/source/link file removed.'
        }
        Assert (Test-Path $target) 'Reparse target removed.'
        Assert (Test-Path (Join-Path $checkout 'outside-cache.pyc.42')) 'Non-cache temp removed.'
        Assert (Test-Path (Join-Path $venv 'package.pyc.42')) 'Venv prep content removed.'
        Remove-HoblPytestTemps $checkout
    } finally { Remove-Item -LiteralPath $root -Recurse -Force }
}
function Test-DllVersion {
    param([string]$RuntimeVersion, [string]$DllName)
    $root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-dll-tests-' + [guid]::NewGuid()))).FullName
    $runtime = (New-Item -ItemType Directory -Path (Join-Path $root "python-$RuntimeVersion-arm")).FullName
    Set-Content -LiteralPath (Join-Path $runtime '.hobl-runtime') -Value 'managed'
    $runtimeDll = Join-Path $runtime $DllName
    $backupDll = Join-Path $runtime "$DllName.stock.bak"
    $cacheDir = (New-Item -ItemType Directory -Path (Join-Path $root 'py313-dll-cache\3.13.17-clang_hybrid_pgo-clang23-3d5cd8df') -Force).FullName
    $overrideDll = Join-Path $cacheDir $DllName
    $workload = @{ Runtime = $runtime; Venv = Join-Path $root ".venv-$RuntimeVersion" }
    $drive = Split-Path -Qualifier $root
    $messages = [System.Collections.Generic.List[string]]::new()
    function log { param([Parameter(ValueFromPipeline)]$Message) process { $messages.Add([string]$Message) } }
    function Reset-DllFiles {
        foreach ($path in $runtimeDll, $backupDll, $overrideDll) {
            if (Get-Item -LiteralPath $path -Force -ErrorAction SilentlyContinue) { Remove-Item -LiteralPath $path -Force }
        }
        [IO.File]::WriteAllText($runtimeDll, 'stock')
        [IO.File]::WriteAllText($overrideDll, 'clang')
    }
    function Invoke-DllFixture([string]$Selection, [scriptblock]$Body, [string]$Version = $RuntimeVersion,
                               [string]$Architecture = 'ARM64', [string]$Drive = $drive,
                               [string]$Override = $overrideDll) {
        $state = @{ RestoreRequired = $false; Lock = $null }
        try {
            Initialize-HoblPythonDll -State $state -Workload $workload -WorkloadDrive $Drive `
                -PythonVersion $Version -Architecture $Architecture -Selection $Selection `
                -OverrideDllPath $(if ($Selection -eq 'on') { $Override } else { '' }) `
                -OverrideLabel 'Clang-CL PGO (clang_hybrid_pgo/clang23)'
            & $Body
        } finally {
            try { Restore-HoblPythonDll $state } finally { if ($state.Lock) { $state.Lock.Dispose() } }
        }
    }
    try {
        Reset-DllFiles
        $stockHash = Get-HoblPythonDllHash $runtimeDll
        Invoke-DllFixture on {
            Assert ((Get-HoblPythonDllHash $runtimeDll) -eq (Get-HoblPythonDllHash $overrideDll)) 'Clang activation hash mismatch.'
            Assert ((Get-HoblPythonDllHash $backupDll) -eq $stockHash) 'Stock backup does not match the original.'
            Assert (Test-Path -LiteralPath (Join-Path $runtime ".$DllName.swap.lock")) 'Version-specific DLL lock was not used.'
        }
        Assert ((Get-HoblPythonDllHash $runtimeDll) -eq $stockHash -and -not (Test-Path $backupDll)) 'Successful run did not restore and remove backup.'
        $failed = $false
        try { Invoke-DllFixture on { throw 'injected workload failure' } } catch { $failed = $_.Exception.Message -like '*injected workload failure*' }
        Assert ($failed -and (Get-HoblPythonDllHash $runtimeDll) -eq $stockHash -and -not (Test-Path $backupDll)) 'Body failure did not restore stock.'

        foreach ($selection in 'on', 'off') {
            Reset-DllFiles
            [IO.File]::Copy($runtimeDll, $backupDll)
            [IO.File]::Copy($overrideDll, $runtimeDll, $true)
            Invoke-DllFixture $selection {
                if ($selection -eq 'on') {
                    Assert ((Get-HoblPythonDllHash $backupDll) -eq $stockHash) 'Interrupted-run backup was overwritten.'
                } else {
                    Assert ((Get-HoblPythonDllHash $runtimeDll) -eq $stockHash -and -not (Test-Path $backupDll)) 'Off did not recover before workload.'
                }
            }
            Assert ((Get-HoblPythonDllHash $runtimeDll) -eq $stockHash -and -not (Test-Path $backupDll)) 'Interrupted-run recovery failed.'
        }
        Reset-DllFiles
        [IO.File]::Move($runtimeDll, $backupDll)
        Invoke-DllFixture off { Assert ((Get-HoblPythonDllHash $runtimeDll) -eq $stockHash) 'Off did not recover a missing target.' }
        Reset-DllFiles
        Remove-Item -LiteralPath $overrideDll
        Invoke-DllFixture off {}
        foreach ($missing in 'override', 'runtime') {
            Reset-DllFiles
            Remove-Item -LiteralPath $(if ($missing -eq 'override') { $overrideDll } else { $runtimeDll })
            $failed = $false
            try { Invoke-DllFixture on { throw 'body must not execute' } } catch { $failed = $_.Exception.Message -like '*file is missing*' }
            Assert ($failed -and -not (Test-Path $backupDll)) "Missing $missing DLL was not rejected."
        }
        Reset-DllFiles
        [IO.File]::Copy($overrideDll, $runtimeDll, $true)
        $failed = $false
        try { Invoke-DllFixture on {} } catch { $failed = $_.Exception.Message -like '*without a stock backup*' }
        Assert ($failed -and -not (Test-Path $backupDll)) 'Identical runtime/override created a bogus stock backup.'
        foreach ($input in @(@{Version='3.12.10'}, @{Architecture='x64'}, @{Drive=''})) {
            Reset-DllFiles
            $failed = $false
            try { Invoke-DllFixture on {} @input } catch { $failed = $_.Exception.Message -like '*requires Windows ARM64*' }
            Assert ($failed -and (Get-HoblPythonDllHash $runtimeDll) -eq $stockHash) 'Unsupported runtime was modified.'
        }

        foreach ($path in $runtimeDll, $overrideDll, $backupDll) {
            Reset-DllFiles
            $external = Join-Path $root 'outside.dll'
            [IO.File]::WriteAllText($external, 'outside must survive')
            if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path }
            New-Item -ItemType SymbolicLink -Path $path -Target $external -ErrorAction Stop | Out-Null
            $failed = $false
            try { Invoke-DllFixture on {} } catch { $failed = $_.Exception.Message -like '*symlink/reparse point*' }
            Assert $failed 'Reparse-point DLL path was accepted.'
            Assert ([IO.File]::ReadAllText($external) -eq 'outside must survive') 'Reparse target was modified.'
            Remove-Item -LiteralPath $path -Force
        }
        Reset-DllFiles
        $relocated = Join-Path $root 'runtime-target'
        [IO.Directory]::Move($runtime, $relocated)
        New-Item -ItemType Junction -Path $runtime -Target $relocated -ErrorAction Stop | Out-Null
        try {
            $failed = $false
            try { Invoke-DllFixture on {} } catch { $failed = $_.Exception.Message -like '*reparse point in the private Python runtime path*' }
            Assert $failed 'A junction could redirect DLL writes outside the private runtime.'
            Assert ((Get-HoblPythonDllHash (Join-Path $relocated $DllName)) -eq $stockHash) 'Junction target DLL changed.'
        } finally {
            [IO.Directory]::Delete($runtime)
            [IO.Directory]::Move($relocated, $runtime)
        }
        Reset-DllFiles
        $failed = $false
        try { Copy-HoblPythonDllVerified $overrideDll $backupDll ('0' * 64) } catch { $failed = $_.Exception.Message -like '*SHA-256 mismatch*' }
        Assert ($failed -and -not (Test-Path $backupDll)) 'Unverified partial backup was published.'
        $partial = Join-Path $runtime "$DllName.stock.bak.interrupted.tmp"
        [IO.File]::WriteAllText($partial, 'partial copy')
        Invoke-DllFixture on { Assert ((Get-HoblPythonDllHash $backupDll) -eq $stockHash) 'Partial temp file became authoritative stock.' }
        Remove-Item -LiteralPath $partial

        # A real sharing violation is released at the first backoff, without a long test sleep.
        & {
            $held = [IO.File]::Open($runtimeDll, 'Open', 'Read', 'None')
            $retry = @{ Count = 0 }
            function Start-Sleep { param($Milliseconds) $retry.Count++; $held.Dispose() }
            try { Invoke-DllFixture on {} } finally { $held.Dispose() }
            Assert ($retry.Count -ge 1 -and (Get-HoblPythonDllHash $runtimeDll) -eq $stockHash) 'Transient file lock was not retried.'
        }
        & {
            function Start-Sleep { param($Milliseconds) }
            $state = @{ RestoreRequired = $false; Lock = $null }
            $held = $null
            try {
                Initialize-HoblPythonDll $state $workload $drive $RuntimeVersion 'ARM64' on $overrideDll 'Clang-CL PGO (clang_hybrid_pgo/clang23)'
                $competing = $false
                try { Invoke-DllFixture off {} } catch { $competing = $true }
                Assert ($competing -and [IO.File]::ReadAllText($runtimeDll) -eq 'clang') 'Concurrent off run restored a running transaction.'
                $held = [IO.File]::Open($runtimeDll, 'Open', 'Read', 'None')
                $failed = $false
                try { Restore-HoblPythonDll $state } catch { $failed = $true }
                Assert ($failed -and (Get-HoblPythonDllHash $backupDll) -eq $stockHash -and $state.RestoreRequired) 'Failed restore lost its stock backup.'
            } finally {
                if ($held) { $held.Dispose() }
                try { Restore-HoblPythonDll $state } finally { if ($state.Lock) { $state.Lock.Dispose() } }
            }
        }
        Assert (-not @(Get-ChildItem -LiteralPath $runtime -Filter '*.tmp').Count) 'DLL transaction leaked a partial copy.'
        $outside = Join-Path ([IO.Path]::GetTempPath()) "outside-$DllName"
        [IO.File]::WriteAllText($outside, 'outside')
        $outsideRejected = $false
        $oState = @{ RestoreRequired = $false; Lock = $null }
        try {
            Initialize-HoblPythonDll -State $oState -Workload $workload -WorkloadDrive $drive `
                -PythonVersion $RuntimeVersion -Architecture 'ARM64' -Selection on `
                -OverrideDllPath $outside -OverrideLabel 'Clang-CL PGO'
        } catch { $outsideRejected = $true }
        finally {
            if ($oState.Lock) { $oState.Lock.Dispose() }
            Remove-Item -LiteralPath $outside -Force -ErrorAction SilentlyContinue
        }
        Assert $outsideRejected 'OverrideDllPath outside the private workload root was not refused.'
        Assert (($messages -join "`n").Contains("Recovering stock $DllName")) 'Recovery was not logged.'
        Assert (($messages -join "`n").Contains("Activated Clang-CL PGO (clang_hybrid_pgo/clang23) $DllName")) 'Activation was not logged.'
        Assert (($messages -join "`n").Contains("Restored stock $DllName")) 'Restoration was not logged.'
        Write-Host "PASS: $RuntimeVersion $DllName activation, restore, interrupted recovery and lock/reparse refusal."
    } finally {
        Remove-Item -LiteralPath $root -Recurse -Force
    }
}
Test-DllVersion '3.13.17' 'python313.dll'
Write-Host 'PASS: private DLL activation, verified atomic backup, failure restore, interrupted recovery, reparse refusal and lock retries (temporary files only).'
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
    foreach ($version in '', '3.13', '3.13.17-arm', '3.12.11', '3.13.17 -Other', '3.14.10', '3.15.2') {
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
        $venv = if ($version -like '3.12.10*') { '.venv' } else { '.venv-' + ($version -replace '-arm$', '') }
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
        $venv = if ($version -like '3.12.10*') { '.venv' } else { '.venv-' + ($version -replace '-arm$', '') }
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
    foreach ($version in '', '3.12.11', '3.13.17-ARM', '3.13.17-arm-other', '3.14.9', '3.14.10-ARM') {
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
foreach ($name in 'CovBulkCombine', 'PytestNoDoubleGc', 'PytestFastCtrlExit', 'PytestParallelRmrf', 'WinFastPlatform', 'WinLazyMimetypes', 'WinTimeoutWatchdog', 'WinVenvSymlink', 'AnyioThreadCache', 'CollectStatCache', 'XdistFastLoadgroup', 'XdistFileDispatch', 'WinDirectGit', 'Argon2Neon', 'SocketserverWakeup', 'XdistFastDiscover', 'CovFastParser', 'CovParallelParse', 'WinDirectStdio', 'WinPcoreSerial', 'SentryFastGit', 'InlineSnapshotLazy', 'LogfireLazy', 'AnyioLazy', 'CovLazyReporters') {
    $binding = [scriptblock]::Create($runnerParameters + "`n`$$name")
    $default = if ($name -in 'Argon2Neon', 'SocketserverWakeup', 'XdistFastDiscover', 'CovFastParser', 'CovParallelParse', 'WinDirectStdio', 'WinPcoreSerial', 'SentryFastGit', 'InlineSnapshotLazy', 'LogfireLazy', 'AnyioLazy', 'CovLazyReporters') { 'off' } else { 'on' }
    $override = if ($default -eq 'off') { 'on' } else { 'off' }
    $arguments = @{}; $arguments[$name] = $override
    Assert ((& $binding) -eq $default -and (& $binding @arguments) -eq $override) "$name runner binding/default incorrect."
    $rejected = $false
    $arguments[$name] = 'invalid'
    try { & $binding @arguments | Out-Null } catch { $rejected = $true }
    Assert $rejected "$name accepted invalid input."
}
$bindUvLinkMode = [scriptblock]::Create($runnerParameters + "`n`$UvLinkMode")
Assert ((& $bindUvLinkMode) -eq 'default' -and (& $bindUvLinkMode -UvLinkMode hardlink) -eq 'hardlink' -and (& $bindUvLinkMode -UvLinkMode clone) -eq 'clone' -and (& $bindUvLinkMode -UvLinkMode copy) -eq 'copy') 'UvLinkMode runner binding/default incorrect.'
$uvRejected = $false
try { & $bindUvLinkMode -UvLinkMode invalid | Out-Null } catch { $uvRejected = $true }
Assert $uvRejected 'UvLinkMode accepted invalid input.'

# Live unit test for HoblDirectExec (CreateFileW + CreateProcessW + CommandLineToArgvW quoting + GetSystemCpuSetInformation + SetProcessDefaultCpuSets).
& {
    foreach ($fnName in 'Initialize-HoblDirectExecNative', 'Invoke-HoblDirectExec') {
        $fnAst = $runnerAst.EndBlock.Statements | Where-Object {
            $_ -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $_.Name -eq $fnName
        } | Select-Object -First 1
        Assert ($null -ne $fnAst) "Missing $fnName in fast_api_run.ps1."
        . ([scriptblock]::Create($fnAst.Extent.Text))
    }
    Initialize-HoblDirectExecNative
    Assert ([HoblDirectExec]::QuoteArg('plain') -eq 'plain') 'QuoteArg mutated plain arg.'
    Assert ([HoblDirectExec]::QuoteArg('a b') -eq '"a b"') 'QuoteArg failed space quoting.'
    Assert ([HoblDirectExec]::QuoteArg('a"b') -eq '"a\"b"') 'QuoteArg failed quote escaping.'
    Assert ([HoblDirectExec]::QuoteArg('C:\dir with space\') -eq '"C:\dir with space\\"') 'QuoteArg failed trailing backslash.'
    $summary = ''
    $pcores = [HoblDirectExec]::DiscoverPCoreCpuSets([ref]$summary)
    Assert ($pcores.Length -gt 0 -and $summary.Contains('maxEff=')) "DiscoverPCoreCpuSets failed: $summary"
    for ($k = 1; $k -lt $pcores.Length; $k++) {
        Assert ($pcores[$k - 1] -gt $pcores[$k]) 'DiscoverPCoreCpuSets must be ordered highest-ID first.'
    }
    $tmpLog = Join-Path ([IO.Path]::GetTempPath()) ('hobl-direct-exec-' + [guid]::NewGuid() + '.log')
    try {
        $cmdExe = $env:COMSPEC
        $res = Invoke-HoblDirectExec -FilePath $cmdExe -ArgumentList @('/d', '/c', 'echo out_line & echo err_line 1>&2 & exit /b 7') -LogPath $tmpLog -CpuSetIds $pcores
        Assert ($res.ExitCode -eq 7 -and $res.CpuSetApplied -and $res.Seconds -ge 0) 'Invoke-HoblDirectExec exit code / CpuSetApplied check failed.'
        $content = Get-Content -Raw -LiteralPath $tmpLog
        Assert ($content.Contains('out_line') -and $content.Contains('err_line')) "Direct exec log missing stdout/stderr: $content"
    } finally {
        Remove-Item -LiteralPath $tmpLog -Force -ErrorAction SilentlyContinue
    }
    Write-Host "PASS: HoblDirectExec CreateFileW+CreateProcessW direct stdio, quoting, and dynamic P-core CPU sets ($summary)."
}
$wslParameters = (Get-Command (Join-Path $resources 'fast_api_wsl_run.ps1')).ScriptBlock.Ast.ParamBlock.Extent.Text
$wslOptions = @{ startTime = '2026-12-13T00:00:00+00:00'; PrepReceipt = 'fast_api13_wsl_pgo_py3_13_17.ready' }
$bindWslLoadgroup = [scriptblock]::Create($wslParameters + "`n`$XdistFastLoadgroup")
Assert ((& $bindWslLoadgroup @wslOptions) -eq 'on' -and
    (& $bindWslLoadgroup @wslOptions -XdistFastLoadgroup off) -eq 'off') 'WSL xdist_fast_loadgroup default/override incorrect.'
$bindWslFileDispatch = [scriptblock]::Create($wslParameters + "`n`$XdistFileDispatch")
Assert ((& $bindWslFileDispatch @wslOptions) -eq 'on' -and
    (& $bindWslFileDispatch @wslOptions -XdistFileDispatch off) -eq 'off') 'WSL xdist_file_dispatch default/override incorrect.'

# Unit tests for Initialize-HoblDirectGit / Restore-HoblDirectGit (isolated temporary tree, no permanent PATH edits).
& {
    $root = (New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ('hobl-direct-git-' + [guid]::NewGuid()))).FullName
    $savedPath = $env:PATH
    $messages = [System.Collections.Generic.List[string]]::new()
    function log { param([Parameter(ValueFromPipeline)]$Message) process { $messages.Add([string]$Message) } }
    try {
        $sysDir = (New-Item -ItemType Directory -Path (Join-Path $root 'System32') -Force).FullName
        $venvScripts = (New-Item -ItemType Directory -Path (Join-Path $root 'venv\Scripts') -Force).FullName
        $gitRoot = (New-Item -ItemType Directory -Path (Join-Path $root 'Git') -Force).FullName
        $gitCmd = (New-Item -ItemType Directory -Path (Join-Path $gitRoot 'cmd') -Force).FullName
        $gitArm = (New-Item -ItemType Directory -Path (Join-Path $gitRoot 'clangarm64\bin') -Force).FullName
        $gitMingw = (New-Item -ItemType Directory -Path (Join-Path $gitRoot 'mingw64\bin') -Force).FullName
        $tailDir = (New-Item -ItemType Directory -Path (Join-Path $root 'Tail') -Force).FullName
        foreach ($dir in $gitCmd, $gitArm, $gitMingw) {
            [IO.File]::WriteAllText((Join-Path $dir 'git.exe'), 'fixture')
        }
        $basePath = "$venvScripts;$sysDir;$gitCmd\;$tailDir"

        # 1. ARM64 prefers clangarm64\bin, inserts strictly BEFORE Git\cmd, preserves System32 & venv precedence, restores in finally.
        $env:PATH = $basePath
        $state = @{}
        try {
            Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'ARM64'
            Assert ($state.Effective -eq 'on' -and $state.Mode -eq 'direct') 'ARM64 direct Git did not activate.'
            Assert ($state.ResolvedGit -ieq (Join-Path $gitArm 'git.exe')) 'ARM64 did not prefer clangarm64\bin\git.exe.'
            $parts = $env:PATH -split ';'
            Assert ($parts[0] -eq $venvScripts -and $parts[1] -eq $sysDir) 'System32 or venv Scripts precedence was violated.'
            Assert ($parts[2] -ieq $gitArm -and $parts[3] -eq "$gitCmd\" -and $parts[4] -eq $tailDir) 'Direct Git was not inserted immediately before Git\cmd.'
            throw 'simulated pytest failure'
        } catch {
            if ($_.Exception.Message -ne 'simulated pytest failure') { throw }
        } finally {
            Restore-HoblDirectGit -State $state
        }
        Assert ($env:PATH -eq $basePath -and -not $state.RestoreRequired) 'PATH was not restored after failure.'

        # 2. x64 prefers mingw64\bin (ignores clangarm64\bin).
        $env:PATH = $basePath
        $state = @{}
        try {
            Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'x64'
            Assert ($state.Effective -eq 'on' -and $state.ResolvedGit -ieq (Join-Path $gitMingw 'git.exe')) 'x64 did not select mingw64\bin\git.exe.'
            $parts = $env:PATH -split ';'
            Assert ($parts[2] -ieq $gitMingw -and $parts[3] -eq "$gitCmd\") 'x64 direct Git position incorrect.'
        } finally { Restore-HoblDirectGit -State $state }
        Assert ($env:PATH -eq $basePath) 'x64 PATH restore failed.'

        # 3. Selection='off' leaves PATH untouched.
        $env:PATH = $basePath
        $state = @{}
        Initialize-HoblDirectGit -State $state -Selection 'off' -Architecture 'ARM64'
        Assert ($env:PATH -eq $basePath -and $state.Effective -eq 'off' -and $state.Mode -eq 'disabled') 'Off selection modified PATH.'

        # 4. Reparse point on clangarm64\bin\git.exe is rejected (falls back to mingw64\bin on ARM64, or no-ops if no clean candidate).
        $outsideExe = Join-Path $root 'outside-git.exe'
        [IO.File]::WriteAllText($outsideExe, 'outside')
        Remove-Item -LiteralPath (Join-Path $gitArm 'git.exe') -Force
        New-Item -ItemType SymbolicLink -Path (Join-Path $gitArm 'git.exe') -Target $outsideExe -ErrorAction Stop | Out-Null
        $env:PATH = $basePath
        $state = @{}
        try {
            Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'ARM64'
            Assert ($state.Effective -eq 'on' -and $state.ResolvedGit -ieq (Join-Path $gitMingw 'git.exe')) 'Reparse clangarm64 did not fall back to clean mingw64.'
        } finally { Restore-HoblDirectGit -State $state }
        Remove-Item -LiteralPath (Join-Path $gitMingw 'git.exe') -Force
        $env:PATH = $basePath
        $state = @{}
        Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'ARM64'
        Assert ($env:PATH -eq $basePath -and $state.Effective -eq 'off' -and $state.Mode -eq 'reparse_rejected') 'Reparse-only candidate was not rejected.'

        # 5. Already-direct git.exe is a graceful no-op.
        $directOnly = (New-Item -ItemType Directory -Path (Join-Path $root 'DirectGit\bin') -Force).FullName
        [IO.File]::WriteAllText((Join-Path $directOnly 'git.exe'), 'direct')
        $env:PATH = "$venvScripts;$directOnly"
        $state = @{}
        Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'ARM64'
        Assert ($env:PATH -eq "$venvScripts;$directOnly" -and $state.Effective -eq 'off' -and $state.Mode -eq 'already_direct') 'Already-direct git modified PATH.'

        # 6. Missing git.exe is a graceful no-op.
        $env:PATH = "$venvScripts;$sysDir"
        $state = @{}
        Initialize-HoblDirectGit -State $state -Selection 'on' -Architecture 'ARM64'
        Assert ($env:PATH -eq "$venvScripts;$sysDir" -and $state.Effective -eq 'off' -and $state.Mode -eq 'missing') 'Missing git did not gracefully no-op.'

        Write-Host 'PASS: Direct Git PATH placement, System32/venv precedence, failure restore, reparse rejection and no-op cases.'
    } finally {
        $env:PATH = $savedPath
        Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
    }
}
$bindDllBuild = [scriptblock]::Create($runnerParameters + "`n`$PythonDllBuild")
Assert ((& $bindDllBuild) -eq 'off' -and (& $bindDllBuild -PythonDllBuild clang_pgo) -eq 'clang_pgo' -and (& $bindDllBuild -PythonDllBuild clang_hybrid_pgo) -eq 'clang_hybrid_pgo' -and (& $bindDllBuild -PythonDllBuild clang_hybrid_pgo_ng) -eq 'clang_hybrid_pgo_ng') 'PythonDllBuild defaults/override changed.'
$invalidDllBuild = $false
try { & $bindDllBuild -PythonDllBuild invalid | Out-Null } catch { $invalidDllBuild = $true }
Assert $invalidDllBuild 'Runner accepted an invalid PythonDllBuild selection.'
$bindExecPrio = [scriptblock]::Create($runnerParameters + "`n`$ExecPriority")
Assert ((& $bindExecPrio) -eq 'off' -and (& $bindExecPrio -ExecPriority background) -eq 'background' -and (& $bindExecPrio -ExecPriority high) -eq 'high' -and (& $bindExecPrio -ExecPriority foreground) -eq 'foreground' -and (& $bindExecPrio -ExecPriority foreground_high) -eq 'foreground_high') 'ExecPriority defaults/override changed.'
$invalidExecPrio = $false
try { & $bindExecPrio -ExecPriority invalid | Out-Null } catch { $invalidExecPrio = $true }
Assert $invalidExecPrio 'Runner accepted an invalid ExecPriority selection.'
$bindCpu = [scriptblock]::Create($runnerParameters + "`n`$CpuOnly")
Assert ((& $bindCpu) -eq 'off' -and (& $bindCpu -CpuOnly on) -eq 'on') 'CPU-only defaults/override changed.'
$invalidCpu = $false
try { & $bindCpu -CpuOnly invalid | Out-Null } catch { $invalidCpu = $true }
Assert $invalidCpu 'Runner accepted invalid CPU-only selection.'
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
                            'AbortRecording', 'RepeatStop', 'OverlayFailure', 'ReceiptFailure',
                            'DllValidationFailure', 'DllRestoreFailure', 'DllRestoreTestFailure', 'CpuOnly', 'CpuDefault', 'CpuFailure')) {
        $fixturePath = (New-Item -ItemType Directory -Path (Join-Path $root.FullName $caseName)).FullName
        & $pwsh -NoProfile -File $PSCommandPath -Case $caseName -Fixture $fixturePath *> (Join-Path $fixturePath 'console.log')
        $exitCode = $LASTEXITCODE
        $expectedExit = if ($caseName -in 'TestFailure', 'DllRestoreTestFailure', 'CpuFailure') { 7 } elseif (
            $caseName -in @('BuildFailure', 'BuildException', 'StartFailure', 'StopFailure', 'StopCancelFailure', 'AbortBeforeStart',
                           'OverlayFailure', 'ReceiptFailure', 'DllValidationFailure', 'DllRestoreFailure')
        ) { 1 } else { 0 }
        if ($exitCode -ne $expectedExit) { Get-Content (Join-Path $fixturePath 'console.log') | Write-Host }
        Assert ($exitCode -eq $expectedExit) "$caseName returned $exitCode instead of $expectedExit."
        $eventsFile = Join-Path $fixturePath 'events.log'
        $events = if (Test-Path $eventsFile) { @(Get-Content $eventsFile) } else { @() }
        $data = Join-Path $fixturePath 'hobl_data'
        $selected = Join-Path $data 'fast_api_loop_2_fixture'
        $workloadRoot = Join-Path $fixturePath 'workload volume'
        if (Test-Path -LiteralPath $workloadRoot) {
            $cacheDirectory = Join-Path $workloadRoot 'checkout\__pycache__'
            Assert (Test-Path -LiteralPath (Join-Path $cacheDirectory 'keep.pyc')) 'Runner removed normal bytecode.'
            Assert (-not (Test-Path -LiteralPath (Join-Path $cacheDirectory 'after.pyc.456'))) 'Final-loop pytest temporary file leaked.'
            Assert ((Test-Path -LiteralPath (Join-Path $cacheDirectory 'before.pyc.123')) -eq
                ($caseName -like 'Cpu*' -or $caseName -eq 'DllValidationFailure')) 'Runner cleanup did not respect workload mode.'
            $runtime = Join-Path $workloadRoot 'python-3.13.17-arm'
            $backup = Join-Path $runtime 'python313.dll.stock.bak'
            $dll = Join-Path $runtime 'python313.dll'
            if ($caseName -in 'DllRestoreFailure', 'DllRestoreTestFailure') {
                Assert ((Get-Content -LiteralPath $backup -Raw).Trim() -eq 'stock DLL fixture') 'Restore failure lost the backup.'
                Assert ((Get-Content -LiteralPath $dll -Raw).Trim() -eq 'clang DLL fixture') 'Locked restore falsely reported success.'
                Assert ((Get-Content (Join-Path $fixturePath 'console.log') -Raw).Contains(' ERROR - Stock Python DLL restoration failed')) 'Restore error was not loud.'
                continue
            }
            Assert ((Get-Content -LiteralPath $dll -Raw).Trim() -eq 'stock DLL fixture' -and -not (Test-Path $backup)) 'Runner did not restore stock after exit/failure.'
            Assert (-not @(Get-ChildItem -LiteralPath $workloadRoot -Directory -Filter 'cov-lab-*').Count) 'Per-run coverage overlay leaked.'
            if ($caseName -like 'Cpu*') {
                Assert ($events -contains 'runtime.verify' -and $events -contains 'cpu.probe') 'CPU mode skipped runtime verification or probe.'
                Assert (-not @($events | Where-Object { $_ -like 'cov.*' -or $_ -like 'uv *' -or $_ -like 'pytest *' -or $_ -like 'measure.*' }).Count) 'CPU mode ran the normal workload.'
                Assert (-not (Test-Path (Join-Path $data 'result_time.trace'))) 'CPU rows polluted the Build/Test timeline.'
                if ($caseName -eq 'CpuDefault') {
                    Assert (-not @($events | Where-Object { $_ -like 'wpr.*' }).Count) 'Default CPU mode started selected tracing.'
                } else {
                    Assert ($events.IndexOf('dll.activate') -lt $events.IndexOf('runtime.verify')) 'CPU mode invoked Python before DLL activation.'
                    Assert ($events.IndexOf('wpr.-start') -lt $events.IndexOf('cpu.probe') -and
                        $events.IndexOf('wpr.-stop') -gt $events.IndexOf('cpu.probe')) 'CPU probe was not bracketed by selected trace.'
                    Assert ($events.IndexOf('dll.restore') -gt $events.IndexOf('wpr.-stop')) 'Clang DLL restored before CPU trace stopped.'
                }
                if ($caseName -eq 'CpuFailure') {
                    Assert (-not (Test-Path (Join-Path $data 'fast_api_cpu_time.trace'))) 'Failed CPU probe emitted success timeline.'
                } else {
                    Assert ((Get-Content (Join-Path $data 'fast_api_cpu_time.trace') -Raw) -match ',2,3,5') 'CPU timeline has wrong values.'
                    Assert (Test-Path (Join-Path $data 'fast_api_cpu_probe.json')) 'CPU JSON was not retained/copied.'
                }
                continue
            }
            if ($caseName -eq 'DllValidationFailure') {
                Assert (($events -join ',') -eq 'dll.activate,runtime.verify,dll.restore') 'Runtime failure continued into timed work or skipped restore.'
                continue
            }
            Assert ((Get-Content -LiteralPath (Join-Path $workloadRoot 'protobuf-upb-cache\sentinel.txt') -Raw).Trim() -eq
                'preserve cache') 'Persistent protobuf cache was removed by loop cleanup.'
        }
        if ($caseName -eq 'OverlayFailure') {
            Assert (($events -join ',') -eq 'dll.activate,runtime.verify,cov.prepare,pyc.cleanup,dll.restore') 'Workload/tracing ran after overlay preparation failed.'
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
            if ($event -like 'dll.*') { Assert (-not $measuring) 'DLL management entered build/test timing.' }
            if ($event -eq 'pyc.cleanup') { Assert (-not $measuring) 'Pytest temporary cleanup entered build/test timing.' }
        }
        if ($events -contains 'dll.activate') {
            Assert ($events.IndexOf('dll.activate') -lt $events.IndexOf('runtime.verify')) 'Python ran before DLL activation.'
            Assert ($events.IndexOf('dll.activate') -lt $events.IndexOf('wpr.-start')) 'DLL activation entered selected tracing.'
            Assert ($events.IndexOf('dll.restore') -gt $events.IndexOf('wpr.-stop')) 'DLL restoration entered selected tracing.'
            if ($events -contains 'cov.finalize') {
                Assert ($events.IndexOf('dll.restore') -gt $events.IndexOf('cov.finalize')) 'DLL restored before final Python invocation.'
            }
        }
        if ($events -contains 'cov.prepare') {
            Assert ($events.IndexOf('cov.prepare') -lt $events.IndexOf('wpr.-start')) 'Coverage copy/patch happened during tracing.'
        }
        if ($events -contains 'cov.finalize') {
            Assert ($events.IndexOf('cov.finalize') -gt $events.IndexOf('wpr.-stop')) 'Coverage receipt happened during tracing.'
        }
        if ($events -contains 'phase.run_test.end') {
            Assert ($events.IndexOf('pyc.cleanup') -lt $events.IndexOf('wpr.-start')) 'Initial pytest cleanup entered tracing.'
            Assert ([array]::LastIndexOf($events, 'pyc.cleanup') -gt $events.IndexOf('wpr.-stop')) 'Final pytest cleanup entered tracing.'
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
