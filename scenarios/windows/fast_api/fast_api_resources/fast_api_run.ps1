# Copyright (c) Microsoft. All rights reserved.
# Licensed under the MIT license. See LICENSE file in the project root for full license information.

param(
    [string]$logFile = "",
    [string]$startTime = (Get-Date).ToString("o"),
    [string]$Workers = "auto",
    [string]$WorkloadDrive = "",
    [string]$PrepMarker = "",
    [switch]$RequireDevDrive,
    [string]$TraceConfig = "",
    [ValidateSet('stock', 'bitmap', 'reuse', 'combined')][string]$CovVariant = "combined",
    [ValidateSet('off', 'on')][string]$CovWinabs = "on",
    [ValidateSet('off', 'stock', 'exact')][string]$RealpathVariant = "exact",
    [ValidateSet('off', 'iocp')][string]$ProactorWakeup = "iocp",
    [ValidateSet('off', 'on')][string]$CovNumbits = "on",
    [ValidateSet('off', 'on')][string]$CovSqliteKeepopen = "on",
    [ValidateSet('off', 'on')][string]$XdistParallelStart = "on",
    [ValidateSet('off', 'on')][string]$XdistEarlyExit = "on",
    [ValidateSet('off', 'on')][string]$CovBufferedLines = "on",
    [ValidateSet('off', 'on')][string]$XdistNoDupCov = "on",
    [ValidateSet('off', 'on')][string]$WinNtFinalpath = "on",
    [ValidateSet('off', 'on')][string]$ProtobufUpb = "on",
    [ValidateRange(1, 2147483647)][int]$LoopNum = 1,
    [ValidateSet('3.12.10', '3.13.17')][string]$PythonVersion = "3.13.17",
    [ValidateSet('off', 'on')][string]$CovSysmon = "on",
    [ValidateSet('off', 'on')][string]$XdistFastWorkerExit = "on",
    [ValidateSet('off', 'on')][string]$CpuOnly = "off",
    [ValidateSet('off', 'on')][string]$CovBulkCombine = "on",
    [ValidateSet('off', 'on')][string]$PytestNoDoubleGc = "on",
    [ValidateSet('off', 'on')][string]$PytestFastCtrlExit = "on",
    [ValidateSet('off', 'on')][string]$PytestParallelRmrf = "on",
    [ValidateSet('off', 'on')][string]$WinFastPlatform = "on",
    [ValidateSet('off', 'on')][string]$WinLazyMimetypes = "on",
    [ValidateSet('off', 'on')][string]$WinTimeoutWatchdog = "on",
    [ValidateSet('off', 'on')][string]$WinVenvSymlink = "on",
    [ValidateSet('off', 'on')][string]$AnyioThreadCache = "on",
    [ValidateSet('off', 'on')][string]$CollectStatCache = "on",
    [ValidateSet('off', 'on')][string]$XdistFastLoadgroup = "on",
    [ValidateSet('off', 'on')][string]$XdistFileDispatch = "on",
    [ValidateSet('off', 'on')][string]$WinDirectGit = "on",
    [ValidateSet('off', 'on', 'pool')][string]$Argon2Neon = "off",
    [ValidateSet('off', 'clang_pgo', 'clang_hybrid_pgo', 'clang_hybrid_pgo_ng')][string]$PythonDllBuild = "off",
    [ValidateSet('off', 'background', 'high', 'foreground', 'foreground_high')][string]$ExecPriority = "off",
    [ValidateSet('off', 'on')][string]$SocketserverWakeup = "off",
    [ValidateSet('off', 'on')][string]$XdistFastDiscover = "off",
    [ValidateSet('off', 'on')][string]$CovFastParser = "off",
    [ValidateSet('off', 'on')][string]$CovParallelParse = "off",
    [ValidateSet('off', 'on')][string]$WinDirectStdio = "off",
    [ValidateSet('off', 'on')][string]$WinPcoreSerial = "off",
    [ValidateSet('off', 'on')][string]$SentryFastGit = "off",
    [ValidateSet('off', 'on')][string]$InlineSnapshotLazy = "off",
    [ValidateSet('off', 'on')][string]$LogfireLazy = "off",
    [ValidateSet('off', 'on')][string]$AnyioLazy = "off",
    [ValidateSet('off', 'on')][string]$CovLazyReporters = "off",
    [ValidateSet('default', 'hardlink', 'clone', 'copy')][string]$UvLinkMode = "default"
)
if ($PythonDllBuild -ne 'off' -and ($PythonVersion -ne '3.13.17' -or -not $WorkloadDrive)) {
    throw " ERROR - python_dll_build=$PythonDllBuild requires Python 3.13.17 and a private workload drive."
}
# Require PowerShell > 7
$required = [version]"7.0"
if (-not $PSVersionTable.PSVersion) {
    Write-Host "Cannot determine PowerShell version; aborting." -ForegroundColor Red
    Exit 1
}
if ([version]$PSVersionTable.PSVersion -le $required) {
    Write-Host "This script requires PowerShell greater than $required. Current: $($PSVersionTable.PSVersion)" -ForegroundColor Yellow
    Write-Host "Please install PowerShell 7 or later from https://aka.ms/powershell" -ForegroundColor Yellow
    Exit 1
}

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# 9F0F6E2E-8D06-4D2F-B8F5-6F1F2D5A1C01 is a custom provider we use to emit phase markers from the scenario script (optional, may not be present)
if (-not ('HoblRunPhaseProvider' -as [type])) {
    Add-Type -TypeDefinition @"
using System.Diagnostics.Tracing;

[EventSource(Name = "HOBL-Scenario-Phases", Guid = "9f0f6e2e-8d06-4d2f-b8f5-6f1f2d5a1c01")]
public sealed class HoblRunPhaseProvider : EventSource
{
    public static readonly HoblRunPhaseProvider Log = new HoblRunPhaseProvider();

    [Event(1, Level = EventLevel.Informational)]
    public void Phase(string marker, string scenario)
    {
        WriteEvent(1, marker, scenario);
    }
}
"@
}

function Write-RunPhaseMarker {
    param([string]$Marker)

    try {
        [HoblRunPhaseProvider]::Log.Phase($Marker, "fast_api")
    } catch {
    }
}

$scriptDrive = Split-Path -Qualifier $PSScriptRoot

if (-not (Test-Path "$scriptDrive\hobl_data")) {
    Write-Host " ERROR - Required directory not found: $scriptDrive\hobl_data" -ForegroundColor Red
    Exit 1
}
if (-not (Test-Path "$scriptDrive\hobl_bin")) {
    Write-Host " ERROR - Required directory not found: $scriptDrive\hobl_bin" -ForegroundColor Red
    Exit 1
}

$timeTraceFile = "$scriptDrive\hobl_data\result_time.trace"

# Determine processor architecture and set appropriate Python version
$osInfo = Get-CimInstance Win32_OperatingSystem
$arch = $osInfo.OSArchitecture
$processorArch = $env:PROCESSOR_ARCHITECTURE

if ($arch -eq "64-bit" -and $processorArch -eq "AMD64") {
    $pyenvVersion = $PythonVersion
    $logSuffix = "x64"
} elseif ($arch -match "ARM" -or $processorArch -match "ARM") {
    $pyenvVersion = "$PythonVersion-arm"
    $logSuffix = "ARM64"
} else {
    Write-Host " ERROR - Unsupported architecture: $arch (Processor: $processorArch)" -ForegroundColor Red
    Exit 1
}

Write-Host "Detected architecture: $arch (Processor: $processorArch)" -ForegroundColor Green
Write-Host "Using Python version: $pyenvVersion for $logSuffix" -ForegroundColor Green

$LOG_DIR = "$scriptDrive\hobl_data"
$latestLogDir = $LOG_DIR
$selectedTrace = $null
if ($TraceConfig) {
    . "$PSScriptRoot\fast_api_trace.ps1" -TraceConfig $TraceConfig
    $selectedTrace = Read-HoblTraceConfig $TraceConfig
    $LOG_DIR = $selectedTrace.Directory
    New-Item -ItemType Directory -Path $LOG_DIR -Force -ErrorAction Stop | Out-Null
}
$METRICS_FILE = "$LOG_DIR\fast_api_results.csv"

Write-RunPhaseMarker "phase.run_prep.start"

# Create log directory if it doesn't exist
if (-not (Test-Path $LOG_DIR)) {
    New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null
}

if (-not $logFile) { $logFile = "$LOG_DIR\fast_api_run.log" }
function log {
    [CmdletBinding()] Param([Parameter(ValueFromPipeline)] $msg)
    process {
        if ($msg -Match " ERROR - ") {
            Write-Host $msg -ForegroundColor Red
        } else {
            Write-Host $msg
        }
        Add-Content -Path $logFile -encoding utf8 "$msg"
    }
}
Set-Content -Path $logFile -encoding utf8 "-- fast_api run started"
Set-Location -LiteralPath $PSScriptRoot -ErrorAction Stop

function Invoke-HoblPythonDllRetry {
    param([scriptblock]$Action)
    foreach ($delay in 100, 200, 400, 800, 1000, 0) {
        try { return (& $Action) } catch {
            $errorRecord = $_
            $exception = $_.Exception
            while ($exception.InnerException) { $exception = $exception.InnerException }
            $code = $exception.HResult -band 0xffff
            if ($delay -eq 0 -or $code -notin 5, 32, 33) { throw $errorRecord }
            "Python DLL file is temporarily locked (Win32 $code); retrying in ${delay}ms." | log
            Start-Sleep -Milliseconds $delay
        }
    }
}

function Remove-HoblPytestTemps {
    param([string]$Checkout)
    $root = Get-Item -LiteralPath $Checkout -Force -ErrorAction Stop
    if (-not $root.PSIsContainer) { throw " ERROR - Expected checkout directory: $Checkout" }
    if ($root.Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
    $pending = [System.Collections.Generic.Stack[string]]::new()
    $pending.Push($root.FullName)
    $removed = 0
    while ($pending.Count) {
        $directory = $pending.Pop()
        foreach ($item in Get-ChildItem -LiteralPath $directory -Force -ErrorAction Stop) {
            if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
            if ($item.PSIsContainer) {
                if ($item.Name -like '.venv*' -or (Test-Path -LiteralPath (Join-Path $item.FullName 'pyvenv.cfg'))) { continue }
                $pending.Push($item.FullName)
            } elseif ((Split-Path -Leaf $directory) -eq '__pycache__' -and $item.Name -cmatch '\.pyc\.[0-9]+$') {
                Remove-Item -LiteralPath $item.FullName -Force -ErrorAction Stop
                $removed++
            }
        }
    }
    if ($removed) { "Cleaned $removed leaked pytest temporary .pyc.<pid> file(s) from __pycache__" | log }
}

function Get-HoblPythonDllFile {
    param([string]$Path, [switch]$AllowMissing)
    try { $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop } catch [System.Management.Automation.ItemNotFoundException] {
        if ($AllowMissing) { return $null }
        throw " ERROR - Python DLL file is missing: $Path"
    }
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw " ERROR - Python DLL path must be a regular file, not a symlink/reparse point: $Path"
    }
    return $item
}

function Get-HoblPythonDllHash {
    param([string]$Path)
    Invoke-HoblPythonDllRetry {
        $null = Get-HoblPythonDllFile $Path
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash
    }
}

function Copy-HoblPythonDllVerified {
    param([string]$Source, [string]$Destination, [string]$ExpectedHash, [switch]$Overwrite)
    # Publish only a fully copied and verified file: a killed copy must not leave a partial stock backup.
    $pending = "$Destination.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        Invoke-HoblPythonDllRetry {
            $null = Get-HoblPythonDllFile $Source
            $null = Get-HoblPythonDllFile $Destination -AllowMissing
            [IO.File]::Copy($Source, $pending, $true)
        }
        if ((Get-HoblPythonDllHash $pending) -ne $ExpectedHash) {
            throw " ERROR - Python DLL copy SHA-256 mismatch: $Source -> $pending"
        }
        Invoke-HoblPythonDllRetry {
            $null = Get-HoblPythonDllFile $Destination -AllowMissing
            [IO.File]::Move($pending, $Destination, [bool]$Overwrite)
        }
        if ((Get-HoblPythonDllHash $Destination) -ne $ExpectedHash) {
            throw " ERROR - Published Python DLL SHA-256 mismatch at $Destination"
        }
    } finally {
        if (Test-Path -LiteralPath $pending) {
            Invoke-HoblPythonDllRetry { Remove-Item -LiteralPath $pending -Force -ErrorAction Stop }
        }
    }
}

function Restore-HoblPythonDll {
    param([hashtable]$State)
    if (-not $State.RestoreRequired) { return }
    $stockHash = Get-HoblPythonDllHash $State.Backup
    if ($stockHash -ne $State.StockHash) {
        throw " ERROR - Stock Python DLL backup changed; refusing restoration from $($State.Backup)"
    }
    Copy-HoblPythonDllVerified -Source $State.Backup -Destination $State.Runtime -ExpectedHash $stockHash -Overwrite
    Invoke-HoblPythonDllRetry { Remove-Item -LiteralPath $State.Backup -Force -ErrorAction Stop }
    $State.RestoreRequired = $false
    "Restored stock $(Split-Path -Leaf $State.Runtime) (SHA-256: $stockHash)" | log
}

function Initialize-HoblPythonDll {
    param([hashtable]$State, [hashtable]$Workload, [string]$WorkloadDrive,
          [string]$PythonVersion, [string]$Architecture, [ValidateSet('off', 'on')][string]$Selection,
          [string]$OverrideDllPath = '', [string]$OverrideLabel = 'Clang-CL PGO')
    if (-not $OverrideLabel) { $OverrideLabel = 'Clang-CL PGO' }
    $dllNames = @{
        '3.13.17' = 'python313.dll'
    }
    if ($Selection -eq 'on' -and ($Architecture -ne 'ARM64' -or -not $dllNames.ContainsKey($PythonVersion) -or -not $WorkloadDrive -or -not $OverrideDllPath)) {
        throw " ERROR - python_dll_build requires Windows ARM64, Python 3.13.17, a private workload drive and an override DLL path."
    }
    if (-not $WorkloadDrive -or -not $dllNames.ContainsKey($PythonVersion) -or -not $Workload.Runtime) { return }
    $root = [IO.Path]::GetFullPath((Split-Path -Parent $Workload.Venv))
    $runtime = [IO.Path]::GetFullPath($Workload.Runtime)
    $tag = if ($Architecture -eq 'ARM64') { "$PythonVersion-arm" } else { $PythonVersion }
    if ($runtime -ne (Join-Path $root "python-$tag") -or (Split-Path -Qualifier $root) -ne $WorkloadDrive) {
        throw " ERROR - Refusing DLL management outside the selected private workload runtime: $runtime"
    }
    for ($directory = Get-Item -LiteralPath $runtime -Force -ErrorAction Stop; $null -ne $directory; $directory = $directory.Parent) {
        if ($directory -isnot [IO.DirectoryInfo] -or ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw " ERROR - Refusing a reparse point in the private Python runtime path: $($directory.FullName)"
        }
    }
    $null = Get-HoblPythonDllFile (Join-Path $runtime '.hobl-runtime')
    $dllName = $dllNames[$PythonVersion]
    $overrideDll = ''
    if ($Selection -eq 'on') {
        $overrideDll = [IO.Path]::GetFullPath($OverrideDllPath)
        $rootPrefix = $root.TrimEnd('\') + '\'
        if (-not $overrideDll.StartsWith($rootPrefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw " ERROR - Refusing override Python DLL outside the private workload root: $overrideDll"
        }
        for ($dirPath = Split-Path -Parent $overrideDll; $dirPath; $dirPath = Split-Path -Parent $dirPath) {
            $dirInfo = Get-Item -LiteralPath $dirPath -Force -ErrorAction Stop
            if ($dirInfo -isnot [IO.DirectoryInfo] -or ($dirInfo.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                throw " ERROR - Refusing a reparse point in the override Python DLL path: $($dirInfo.FullName)"
            }
        }
    }
    $runtimeDll = Join-Path $runtime $dllName
    $backupDll = Join-Path $runtime "$dllName.stock.bak"
    $State.Runtime = $runtimeDll
    $State.Backup = $backupDll
    $lockPath = Join-Path $runtime ".$dllName.swap.lock"
    $null = Get-HoblPythonDllFile $lockPath -AllowMissing
    $State.Lock = Invoke-HoblPythonDllRetry {
        [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    }
    $backup = Get-HoblPythonDllFile $backupDll -AllowMissing
    if ($Selection -eq 'off' -and -not $backup) { return }
    $null = Get-HoblPythonDllFile $runtimeDll -AllowMissing:($Selection -eq 'off')
    if ($Selection -eq 'on') {
        $null = Get-HoblPythonDllFile $overrideDll
        $overrideHash = Get-HoblPythonDllHash $overrideDll
        $runtimeHash = Get-HoblPythonDllHash $runtimeDll
    }
    if ($backup) {
        $State.StockHash = Get-HoblPythonDllHash $backupDll
        $State.RestoreRequired = $true
        "Preserving existing stock Python DLL backup: $backupDll (SHA-256: $($State.StockHash))" | log
    } else {
        if ($runtimeHash -eq $overrideHash) {
            throw " ERROR - Runtime DLL already matches the $OverrideLabel DLL without a stock backup; refusing to back it up."
        }
        Copy-HoblPythonDllVerified -Source $runtimeDll -Destination $backupDll -ExpectedHash $runtimeHash
        $State.StockHash = $runtimeHash
        $State.RestoreRequired = $true
    }
    if ($Selection -eq 'off') {
        "Recovering stock $dllName from a previously interrupted override run: $backupDll" | log
        Restore-HoblPythonDll $State
    } else {
        Copy-HoblPythonDllVerified -Source $overrideDll -Destination $runtimeDll -ExpectedHash $overrideHash -Overwrite
        "Activated $OverrideLabel $dllName from $overrideDll (SHA-256: $overrideHash); stock backup: $backupDll" | log
    }
}

function Initialize-HoblExecPriority {
    param([ValidateSet('off', 'background', 'high', 'foreground', 'foreground_high')][string]$Selection = 'off')
    $mode = $Selection.ToLowerInvariant()
    $env:HOBL_EXEC_PRIORITY = $mode
    $state = @{
        Mode               = $mode
        ConsoleHwnd        = [IntPtr]::Zero
        PrevForegroundHwnd = [IntPtr]::Zero
        PrevIsForeground   = $false
        PrevIsIconic       = $false
        RestoreRequired    = $false
    }
    try {
        if (-not ('HoblExecPriorityNative' -as [type])) {
            Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class HoblExecPriorityNative {
    public const uint HIGH_PRIORITY_CLASS = 0x80;
    public const int ProcessPowerThrottling = 4;
    public const int SW_MINIMIZE = 6;
    public const int SW_RESTORE = 9;
    public const int STD_INPUT_HANDLE = -10;
    public const int STD_OUTPUT_HANDLE = -11;
    public const int STD_ERROR_HANDLE = -12;

    [StructLayout(LayoutKind.Sequential)]
    public struct PROCESS_POWER_THROTTLING_STATE {
        public uint Version;
        public uint ControlMask;
        public uint StateMask;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern uint GetPriorityClass(IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetPriorityClass(IntPtr hProcess, uint dwPriorityClass);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetProcessInformation(
        IntPtr hProcess, int ProcessInformationClass,
        ref PROCESS_POWER_THROTTLING_STATE ProcessInformation, uint ProcessInformationSize);

    [DllImport("kernel32.dll")]
    public static extern IntPtr GetConsoleWindow();

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool AllocConsole();

    [DllImport("kernel32.dll")]
    public static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetStdHandle(int nStdHandle, IntPtr hHandle);

    [DllImport("kernel32.dll")]
    public static extern uint GetFileType(IntPtr hFile);

    public const uint FILE_TYPE_DISK = 1;
    public const uint FILE_TYPE_PIPE = 3;

    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();

    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();

    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool BringWindowToTop(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);

    public static bool TrySetHighQoS(out uint priorityClass, out bool powerThrottlingOk) {
        IntPtr hProc = GetCurrentProcess();
        bool prioOk = SetPriorityClass(hProc, HIGH_PRIORITY_CLASS);
        var state = new PROCESS_POWER_THROTTLING_STATE { Version = 1, ControlMask = 1, StateMask = 0 };
        powerThrottlingOk = SetProcessInformation(
            hProc, ProcessPowerThrottling, ref state,
            (uint)Marshal.SizeOf(typeof(PROCESS_POWER_THROTTLING_STATE)));
        priorityClass = GetPriorityClass(hProc);
        return prioOk;
    }

    public static bool TryBringConsoleToForeground(out IntPtr consoleHwnd, out IntPtr fgHwnd) {
        consoleHwnd = GetConsoleWindow();
        if (consoleHwnd == IntPtr.Zero) {
            IntPtr hIn = GetStdHandle(STD_INPUT_HANDLE);
            IntPtr hOut = GetStdHandle(STD_OUTPUT_HANDLE);
            IntPtr hErr = GetStdHandle(STD_ERROR_HANDLE);
            // Allocate a console only if the process has none; never FreeConsole() inside pwsh
            // because detaching an existing console invalidates pwsh ConsoleHost handles (error 0x6).
            if (AllocConsole()) {
                uint tIn = GetFileType(hIn);
                uint tOut = GetFileType(hOut);
                uint tErr = GetFileType(hErr);
                if (tIn == FILE_TYPE_DISK || tIn == FILE_TYPE_PIPE) SetStdHandle(STD_INPUT_HANDLE, hIn);
                if (tOut == FILE_TYPE_DISK || tOut == FILE_TYPE_PIPE) SetStdHandle(STD_OUTPUT_HANDLE, hOut);
                if (tErr == FILE_TYPE_DISK || tErr == FILE_TYPE_PIPE) SetStdHandle(STD_ERROR_HANDLE, hErr);
                consoleHwnd = GetConsoleWindow();
            }
        }
        if (consoleHwnd != IntPtr.Zero) {
            ShowWindow(consoleHwnd, SW_RESTORE);
            BringWindowToTop(consoleHwnd);
            SetForegroundWindow(consoleHwnd);
            fgHwnd = GetForegroundWindow();
            if (fgHwnd != consoleHwnd && fgHwnd != IntPtr.Zero) {
                uint fgPid;
                uint fgTid = GetWindowThreadProcessId(fgHwnd, out fgPid);
                uint curTid = GetCurrentThreadId();
                if (fgTid != 0 && fgTid != curTid) {
                    bool attached = AttachThreadInput(curTid, fgTid, true);
                    try {
                        ShowWindow(consoleHwnd, SW_RESTORE);
                        BringWindowToTop(consoleHwnd);
                        SetForegroundWindow(consoleHwnd);
                    } finally {
                        if (attached) AttachThreadInput(curTid, fgTid, false);
                    }
                }
            }
        }
        fgHwnd = GetForegroundWindow();
        return consoleHwnd != IntPtr.Zero && fgHwnd == consoleHwnd;
    }

    public static bool TrySendConsoleToBackground(IntPtr consoleHwnd, out IntPtr fgHwnd, out bool isIconic) {
        if (consoleHwnd != IntPtr.Zero) {
            ShowWindow(consoleHwnd, SW_MINIMIZE);
        }
        fgHwnd = GetForegroundWindow();
        isIconic = consoleHwnd != IntPtr.Zero && IsIconic(consoleHwnd);
        return consoleHwnd == IntPtr.Zero || (fgHwnd != consoleHwnd && isIconic);
    }
}
'@
        }
        $hProc = [HoblExecPriorityNative]::GetCurrentProcess()
        $prioClass = [HoblExecPriorityNative]::GetPriorityClass($hProc)
        $powerOk = $null
        if ($mode -in 'high', 'foreground_high') {
            $prioRef = [uint32]0
            $pwrRef = $false
            $null = [HoblExecPriorityNative]::TrySetHighQoS([ref]$prioRef, [ref]$pwrRef)
            $prioClass = $prioRef
            $powerOk = $pwrRef
        }
        $consoleHwnd = [HoblExecPriorityNative]::GetConsoleWindow()
        $fgHwnd = [HoblExecPriorityNative]::GetForegroundWindow()
        $isIconic = ($consoleHwnd -ne [IntPtr]::Zero -and [HoblExecPriorityNative]::IsIconic($consoleHwnd))
        $isFg = ($consoleHwnd -ne [IntPtr]::Zero -and $consoleHwnd -eq $fgHwnd)
        $state.ConsoleHwnd = $consoleHwnd
        $state.PrevForegroundHwnd = $fgHwnd
        $state.PrevIsForeground = $isFg
        $state.PrevIsIconic = $isIconic
        if ($mode -eq 'background' -and $consoleHwnd -ne [IntPtr]::Zero) {
            $fRef = [IntPtr]::Zero
            $iRef = $false
            $null = [HoblExecPriorityNative]::TrySendConsoleToBackground($consoleHwnd, [ref]$fRef, [ref]$iRef)
            $fgHwnd = $fRef
            $isIconic = $iRef
            $isFg = ($consoleHwnd -eq $fgHwnd)
        } elseif ($mode -in 'foreground', 'foreground_high') {
            $cRef = [IntPtr]::Zero
            $fRef = [IntPtr]::Zero
            $isFg = [HoblExecPriorityNative]::TryBringConsoleToForeground([ref]$cRef, [ref]$fRef)
            $consoleHwnd = $cRef
            $fgHwnd = $fRef
            $isIconic = ($consoleHwnd -ne [IntPtr]::Zero -and [HoblExecPriorityNative]::IsIconic($consoleHwnd))
            $state.ConsoleHwnd = $consoleHwnd
            $state.RestoreRequired = ($consoleHwnd -ne [IntPtr]::Zero -and (-not $state.PrevIsForeground -or $state.PrevIsIconic))
            if (-not $isFg) {
                "WARNING: exec_priority=$mode could not move console window to foreground (ConsoleHwnd=0x$($consoleHwnd.ToInt64().ToString('X')), ForegroundHwnd=0x$($fgHwnd.ToInt64().ToString('X'))); continuing." | log
            }
        }
        "exec_priority=$mode PriorityClass=0x$($prioClass.ToString('X')) PowerThrottlingDisabled=$powerOk ConsoleHwnd=0x$($consoleHwnd.ToInt64().ToString('X')) ForegroundHwnd=0x$($fgHwnd.ToInt64().ToString('X')) IsForegroundConsole=$isFg IsIconic=$isIconic RestoreRequired=$($state.RestoreRequired)" | log
    } catch {
        "WARNING: exec_priority=$mode setup failed ($($_.Exception.Message)); continuing." | log
    }
    return $state
}

function Restore-HoblExecPriority {
    param([hashtable]$State)
    if ($null -eq $State -or -not $State.RestoreRequired -or $State.ConsoleHwnd -eq [IntPtr]::Zero) { return }
    try {
        $fRef = [IntPtr]::Zero
        $iRef = $false
        $prevFg = $State.PrevForegroundHwnd
        if (-not $State.PrevIsIconic -and $prevFg -ne [IntPtr]::Zero -and $prevFg -ne $State.ConsoleHwnd) {
            $null = [HoblExecPriorityNative]::SetForegroundWindow($prevFg)
            $fRef = [HoblExecPriorityNative]::GetForegroundWindow()
            $iRef = [HoblExecPriorityNative]::IsIconic($State.ConsoleHwnd)
        }
        if ($State.PrevIsIconic -or $fRef -eq $State.ConsoleHwnd -or $fRef -eq [IntPtr]::Zero) {
            $null = [HoblExecPriorityNative]::TrySendConsoleToBackground($State.ConsoleHwnd, [ref]$fRef, [ref]$iRef)
        }
        $isFg = ($State.ConsoleHwnd -eq $fRef)
        "exec_priority=$($State.Mode) restored console window: ConsoleHwnd=0x$($State.ConsoleHwnd.ToInt64().ToString('X')) ForegroundHwnd=0x$($fRef.ToInt64().ToString('X')) IsForegroundConsole=$isFg IsIconic=$iRef" | log
    } catch {
        "WARNING: exec_priority=$($State.Mode) window restore failed ($($_.Exception.Message)); continuing." | log
    } finally {
        $State.RestoreRequired = $false
    }
}

function Initialize-HoblDirectExecNative {
    if (-not ('HoblDirectExec' -as [type])) {
        Add-Type -Language CSharp -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Runtime.InteropServices;
using System.Text;

public static class HoblDirectExec {
    private const uint GENERIC_READ = 0x80000000;
    private const uint GENERIC_WRITE = 0x40000000;
    private const uint FILE_SHARE_READ = 0x00000001;
    private const uint FILE_SHARE_WRITE = 0x00000002;
    private const uint OPEN_EXISTING = 3;
    private const uint CREATE_ALWAYS = 2;
    private const uint FILE_ATTRIBUTE_NORMAL = 0x00000080;
    private const uint STARTF_USESTDHANDLES = 0x00000100;
    private const uint CREATE_SUSPENDED = 0x00000004;
    private const uint INFINITE = 0xFFFFFFFF;
    private static readonly IntPtr INVALID_HANDLE_VALUE = new IntPtr(-1);

    [StructLayout(LayoutKind.Sequential)]
    private struct SECURITY_ATTRIBUTES {
        public int nLength;
        public IntPtr lpSecurityDescriptor;
        [MarshalAs(UnmanagedType.Bool)]
        public bool bInheritHandle;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public uint dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION {
        public IntPtr hProcess;
        public IntPtr hThread;
        public uint dwProcessId;
        public uint dwThreadId;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateFileW(
        string lpFileName, uint dwDesiredAccess, uint dwShareMode,
        ref SECURITY_ATTRIBUTES lpSecurityAttributes, uint dwCreationDisposition,
        uint dwFlagsAndAttributes, IntPtr hTemplateFile);

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CreateProcessW(
        string lpApplicationName, StringBuilder lpCommandLine,
        IntPtr lpProcessAttributes, IntPtr lpThreadAttributes,
        [MarshalAs(UnmanagedType.Bool)] bool bInheritHandles,
        uint dwCreationFlags, IntPtr lpEnvironment, string lpCurrentDirectory,
        ref STARTUPINFO lpStartupInfo, out PROCESS_INFORMATION lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint ResumeThread(IntPtr hThread);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool CloseHandle(IntPtr hObject);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetCurrentProcess();

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool GetSystemCpuSetInformation(
        IntPtr Information, uint BufferLength, out uint ReturnedLength, IntPtr Process, uint Flags);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetProcessDefaultCpuSets(IntPtr Process, uint[] CpuSetIds, uint CpuSetIdCount);

    public static string QuoteArg(string arg) {
        if (arg == null) return "\"\"";
        if (arg.Length > 0 && arg.IndexOfAny(new char[] { ' ', '\t', '\n', '\v', '"' }) < 0) {
            return arg;
        }
        var sb = new StringBuilder();
        sb.Append('"');
        int backslashes = 0;
        foreach (char c in arg) {
            if (c == '\\') {
                backslashes++;
            } else if (c == '"') {
                sb.Append('\\', backslashes * 2 + 1);
                sb.Append('"');
                backslashes = 0;
            } else {
                if (backslashes > 0) {
                    sb.Append('\\', backslashes);
                    backslashes = 0;
                }
                sb.Append(c);
            }
        }
        if (backslashes > 0) {
            sb.Append('\\', backslashes * 2);
        }
        sb.Append('"');
        return sb.ToString();
    }

    public static string BuildCommandLine(string executable, string[] args) {
        var sb = new StringBuilder();
        sb.Append(QuoteArg(executable));
        if (args != null) {
            foreach (string a in args) {
                sb.Append(' ');
                sb.Append(QuoteArg(a));
            }
        }
        return sb.ToString();
    }

    public static uint[] DiscoverPCoreCpuSets(out string summary) {
        uint needed = 0;
        GetSystemCpuSetInformation(IntPtr.Zero, 0, out needed, IntPtr.Zero, 0);
        if (needed == 0) {
            summary = "GetSystemCpuSetInformation returned 0 bytes";
            return new uint[0];
        }
        IntPtr buf = Marshal.AllocHGlobal(checked((int)needed));
        try {
            uint used = 0;
            if (!GetSystemCpuSetInformation(buf, needed, out used, IntPtr.Zero, 0)) {
                throw new Win32Exception(Marshal.GetLastWin32Error());
            }
            var byEff = new SortedDictionary<byte, List<uint>>();
            byte maxEff = 0;
            int total = 0;
            uint off = 0;
            while (off < used) {
                if (used - off < 8) break;
                uint size = (uint)Marshal.ReadInt32(buf, (int)off);
                int type = Marshal.ReadInt32(buf, (int)off + 4);
                if (size < 8 || size > used - off) break;
                if (type == 0 && size >= 24) {
                    uint id = (uint)Marshal.ReadInt32(buf, (int)off + 8);
                    byte eff = Marshal.ReadByte(buf, (int)off + 18);
                    if (eff > maxEff) maxEff = eff;
                    List<uint> bucket;
                    if (!byEff.TryGetValue(eff, out bucket)) {
                        bucket = new List<uint>();
                        byEff[eff] = bucket;
                    }
                    bucket.Add(id);
                    total++;
                }
                off += size;
            }
            if (total == 0 || !byEff.ContainsKey(maxEff)) {
                summary = "No CPU sets discovered";
                return new uint[0];
            }
            var pcores = new List<uint>(byEff[maxEff]);
            pcores.Sort();
            pcores.Reverse();
            var classParts = new List<string>();
            foreach (var kv in byEff) {
                classParts.Add("eff=" + kv.Key + ":" + kv.Value.Count);
            }
            summary = "total=" + total + " (" + string.Join(", ", classParts.ToArray()) + ") maxEff=" + maxEff + " pcores=[" + string.Join(",", pcores.ToArray()) + "]";
            return pcores.ToArray();
        } finally {
            Marshal.FreeHGlobal(buf);
        }
    }

    public static bool SetCurrentProcessCpuSets(uint[] cpuSetIds) {
        if (cpuSetIds == null || cpuSetIds.Length == 0) {
            return SetProcessDefaultCpuSets(GetCurrentProcess(), null, 0);
        }
        return SetProcessDefaultCpuSets(GetCurrentProcess(), cpuSetIds, (uint)cpuSetIds.Length);
    }

    public static int Run(string executable, string[] args, string logPath, string workingDirectory, uint[] cpuSetIds, out bool cpuSetApplied) {
        cpuSetApplied = false;
        var sa = new SECURITY_ATTRIBUTES {
            nLength = Marshal.SizeOf(typeof(SECURITY_ATTRIBUTES)),
            lpSecurityDescriptor = IntPtr.Zero,
            bInheritHandle = true
        };
        IntPtr logHandle = CreateFileW(logPath, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, ref sa, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, IntPtr.Zero);
        if (logHandle == INVALID_HANDLE_VALUE) {
            throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateFileW failed for logPath: " + logPath);
        }
        IntPtr nulHandle = CreateFileW("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, ref sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, IntPtr.Zero);
        var pi = new PROCESS_INFORMATION();
        try {
            var si = new STARTUPINFO {
                cb = Marshal.SizeOf(typeof(STARTUPINFO)),
                dwFlags = STARTF_USESTDHANDLES,
                hStdInput = (nulHandle != INVALID_HANDLE_VALUE) ? nulHandle : IntPtr.Zero,
                hStdOutput = logHandle,
                hStdError = logHandle
            };
            var cmdLine = new StringBuilder(BuildCommandLine(executable, args));
            bool pinCpuSets = (cpuSetIds != null && cpuSetIds.Length > 0);
            uint flags = pinCpuSets ? CREATE_SUSPENDED : 0u;
            if (!CreateProcessW(executable, cmdLine, IntPtr.Zero, IntPtr.Zero, true, flags, IntPtr.Zero, workingDirectory, ref si, out pi)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "CreateProcessW failed for: " + executable);
            }
            if (pinCpuSets) {
                cpuSetApplied = SetProcessDefaultCpuSets(pi.hProcess, cpuSetIds, (uint)cpuSetIds.Length);
                if (ResumeThread(pi.hThread) == 0xFFFFFFFFu) {
                    throw new Win32Exception(Marshal.GetLastWin32Error(), "ResumeThread failed");
                }
            }
            uint waitRc = WaitForSingleObject(pi.hProcess, INFINITE);
            if (waitRc != 0) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "WaitForSingleObject failed: " + waitRc);
            }
            uint exitCode = 0;
            if (!GetExitCodeProcess(pi.hProcess, out exitCode)) {
                throw new Win32Exception(Marshal.GetLastWin32Error(), "GetExitCodeProcess failed");
            }
            return unchecked((int)exitCode);
        } finally {
            if (pi.hThread != IntPtr.Zero) CloseHandle(pi.hThread);
            if (pi.hProcess != IntPtr.Zero) CloseHandle(pi.hProcess);
            if (nulHandle != INVALID_HANDLE_VALUE && nulHandle != IntPtr.Zero) CloseHandle(nulHandle);
            CloseHandle(logHandle);
        }
    }
}
'@
    }
}

function Invoke-HoblDirectExec {
    param(
        [Parameter(Mandatory)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [Parameter(Mandatory)][string]$LogPath,
        [string]$WorkingDirectory = (Get-Location).Path,
        [uint32[]]$CpuSetIds = $null
    )
    Initialize-HoblDirectExecNative
    $applied = $false
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $exitCode = [HoblDirectExec]::Run($FilePath, $ArgumentList, $LogPath, $WorkingDirectory, $CpuSetIds, [ref]$applied)
    $sw.Stop()
    return @{
        ExitCode = $exitCode
        Seconds = $sw.Elapsed.TotalSeconds
        CpuSetApplied = $applied
    }
}

function Test-HoblDirectGitNoReparse {
    param([string]$Path)
    $full = [IO.Path]::GetFullPath($Path)
    for ($current = $full; $current; $current = Split-Path -Parent $current) {
        $entry = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($entry -and ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            return $false
        }
    }
    return $true
}

function Initialize-HoblDirectGit {
    param([hashtable]$State, [ValidateSet('off', 'on')][string]$Selection, [string]$Architecture)
    $State.RestoreRequired = $false
    $State.SavedPath = $null
    $State.Effective = 'off'
    $State.ResolvedGit = ''
    $State.Mode = 'disabled'
    if ($Selection -ne 'on') { return }
    $command = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $command -or -not $command.Source) {
        $State.Mode = 'missing'
        "win_direct_git=on: git.exe not found on PATH; leaving PATH unchanged." | log
        return
    }
    $gitPath = [IO.Path]::GetFullPath($command.Source)
    $gitDir = Split-Path -Parent $gitPath
    if ((Split-Path -Leaf $gitDir) -ine 'cmd') {
        $State.Mode = 'already_direct'
        $State.ResolvedGit = $gitPath
        "win_direct_git=on: git.exe already resolves outside cmd wrapper ($gitPath); leaving PATH unchanged." | log
        return
    }
    $gitRoot = Split-Path -Parent $gitDir
    $subdirs = if ($Architecture -eq 'ARM64') { @('clangarm64\bin', 'mingw64\bin') }
               elseif ($Architecture -eq 'x64') { @('mingw64\bin') }
               else { @() }
    $selectedDir = $null
    $selectedExe = $null
    $sawReparse = $false
    foreach ($subdir in $subdirs) {
        $candidateDir = [IO.Path]::GetFullPath((Join-Path $gitRoot $subdir))
        $candidateExe = [IO.Path]::GetFullPath((Join-Path $candidateDir 'git.exe'))
        if ((Test-Path -LiteralPath $candidateDir -PathType Container) -and (Test-Path -LiteralPath $candidateExe -PathType Leaf)) {
            if (-not (Test-HoblDirectGitNoReparse $candidateExe)) {
                $sawReparse = $true
                "win_direct_git=on: rejecting reparse-point Git candidate: $candidateExe" | log
                continue
            }
            $selectedDir = $candidateDir
            $selectedExe = $candidateExe
            break
        }
    }
    if (-not $selectedDir) {
        $State.Mode = if ($sawReparse) { 'reparse_rejected' } else { 'no_direct_binary' }
        "win_direct_git=on: no verified non-reparse native Git binary under $gitRoot; leaving PATH unchanged." | log
        return
    }
    $normalizedCmd = $gitDir.TrimEnd('\')
    $normalizedDirect = $selectedDir.TrimEnd('\')
    $entries = @($env:PATH -split [IO.Path]::PathSeparator)
    $cmdIndex = -1
    $directIndex = -1
    for ($i = 0; $i -lt $entries.Count; $i++) {
        $raw = $entries[$i].Trim().Trim('"')
        if (-not $raw) { continue }
        try { $norm = [IO.Path]::GetFullPath($raw).TrimEnd('\') } catch { continue }
        if ($directIndex -lt 0 -and $norm -ieq $normalizedDirect) { $directIndex = $i }
        if ($cmdIndex -lt 0 -and $norm -ieq $normalizedCmd) { $cmdIndex = $i }
    }
    if ($cmdIndex -lt 0) {
        $State.Mode = 'cmd_not_in_path'
        "win_direct_git=on: $gitDir not matched cleanly in PATH; leaving PATH unchanged." | log
        return
    }
    if ($directIndex -ge 0 -and $directIndex -lt $cmdIndex) {
        $State.Mode = 'already_before_cmd'
        "win_direct_git=on: $selectedDir already precedes $gitDir on PATH; leaving PATH unchanged." | log
        return
    }
    $newEntries = [System.Collections.Generic.List[string]]::new()
    for ($i = 0; $i -lt $entries.Count; $i++) {
        if ($i -eq $cmdIndex) { $newEntries.Add($selectedDir) }
        $newEntries.Add($entries[$i])
    }
    $State.SavedPath = $env:PATH
    $env:PATH = $newEntries -join [IO.Path]::PathSeparator
    $State.RestoreRequired = $true
    $verify = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $verify -or [IO.Path]::GetFullPath($verify.Source) -ine $selectedExe) {
        $env:PATH = $State.SavedPath
        $State.RestoreRequired = $false
        $State.Mode = 'verify_failed'
        "win_direct_git=on: PATH verification did not resolve $selectedExe; restored original PATH." | log
        return
    }
    $State.Effective = 'on'
    $State.ResolvedGit = $selectedExe
    $State.Mode = 'direct'
    "Activated direct Git for pytest: $selectedExe (inserted before $gitDir)" | log
}

function Restore-HoblDirectGit {
    param([hashtable]$State)
    if ($State -and $State.RestoreRequired) {
        $env:PATH = $State.SavedPath
        $State.RestoreRequired = $false
        "Restored process PATH after direct Git pytest scope." | log
    }
}

$pyenvPaths = @(
    "$env:USERPROFILE\.pyenv\pyenv-win\shims",
    "$env:USERPROFILE\.pyenv\pyenv-win\bin"
)

# Function to optimize PATH order permanently
function Set-OptimizedPathOrder {
    Write-Host "`n=== Optimizing PATH Permanently ===" -ForegroundColor Magenta

    function ConvertTo-NormalizedPathEntry {
        param([string]$Entry)

        if (-not $Entry) { return $null }
        $value = $Entry.Trim().Trim('"')
        if (-not $value) { return $null }

        if ($value.Length -gt 3 -and $value.EndsWith("\")) {
            $value = $value.TrimEnd("\\")
        }

        return $value
    }

    function Get-PathEntries {
        param([string]$PathValue)

        $entries = New-Object System.Collections.Generic.List[string]
        if (-not $PathValue) { return $entries }

        foreach ($segment in ($PathValue -split ';')) {
            $normalized = ConvertTo-NormalizedPathEntry -Entry $segment
            if ($normalized) {
                $entries.Add($normalized)
            }
        }

        return $entries
    }

    function Add-UniquePathEntry {
        param(
            [System.Collections.Generic.List[string]]$List,
            [hashtable]$Seen,
            [string]$Entry
        )

        $normalized = ConvertTo-NormalizedPathEntry -Entry $Entry
        if (-not $normalized) { return }

        $key = $normalized.ToLowerInvariant()
        if (-not $Seen.ContainsKey($key)) {
            $List.Add($normalized)
            $Seen[$key] = $true
        }
    }
    
    # Check if running as administrator
    $isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole] "Administrator")
    
    # Get current User PATH
    $currentUserPath = [System.Environment]::GetEnvironmentVariable('PATH', 'User')
    Write-Host "Original User PATH length: $($currentUserPath.Length) characters" -ForegroundColor Gray

    $windowsAppsCanonical = ConvertTo-NormalizedPathEntry -Entry "$env:LOCALAPPDATA\Microsoft\WindowsApps"
    $windowsAppsCanonicalKey = $windowsAppsCanonical.ToLowerInvariant()
    $windowsAppsEnvKey = "%localappdata%\microsoft\windowsapps"

    $pyenvPathKeys = @{}
    foreach ($pyenvPath in $pyenvPaths) {
        $normalizedPyenv = ConvertTo-NormalizedPathEntry -Entry $pyenvPath
        if ($normalizedPyenv) {
            $pyenvPathKeys[$normalizedPyenv.ToLowerInvariant()] = $true
        }
    }

    $userEntries = Get-PathEntries -PathValue $currentUserPath
    $cleanUserEntries = New-Object System.Collections.Generic.List[string]
    $cleanUserSeen = @{}
    $hadWindowsAppsInUserPath = $false

    foreach ($entry in $userEntries) {
        $entryKey = $entry.ToLowerInvariant()

        if ($entryKey -eq $windowsAppsCanonicalKey -or $entryKey -eq $windowsAppsEnvKey) {
            $hadWindowsAppsInUserPath = $true
            continue
        }

        if ($pyenvPathKeys.ContainsKey($entryKey)) {
            Write-Host "Removing existing pyenv path: $entry" -ForegroundColor Gray
            continue
        }

        Add-UniquePathEntry -List $cleanUserEntries -Seen $cleanUserSeen -Entry $entry
    }

    $newUserEntries = New-Object System.Collections.Generic.List[string]
    $newUserSeen = @{}

    foreach ($pyenvPath in $pyenvPaths) {
        Add-UniquePathEntry -List $newUserEntries -Seen $newUserSeen -Entry $pyenvPath
    }

    foreach ($entry in $cleanUserEntries) {
        Add-UniquePathEntry -List $newUserEntries -Seen $newUserSeen -Entry $entry
    }

    if ($hadWindowsAppsInUserPath -or (Test-Path $windowsAppsCanonical)) {
        Add-UniquePathEntry -List $newUserEntries -Seen $newUserSeen -Entry $windowsAppsCanonical
    }

    $newUserPath = ($newUserEntries -join ';')
    
    try {
        # Update User PATH permanently
        Write-Host "Updating User PATH permanently..." -ForegroundColor Yellow
        [System.Environment]::SetEnvironmentVariable('PATH', $newUserPath, 'User')
        Write-Host "New User PATH length: $($newUserPath.Length) characters" -ForegroundColor Gray
        
        if ($isAdmin) {
            Write-Host "Running as Administrator - also updating Machine PATH" -ForegroundColor Green
            
            # Get and clean Machine PATH
            $machinePath = [System.Environment]::GetEnvironmentVariable('PATH', 'Machine')
            $machineEntries = Get-PathEntries -PathValue $machinePath
            $cleanMachineEntries = New-Object System.Collections.Generic.List[string]
            $cleanMachineSeen = @{}

            foreach ($entry in $machineEntries) {
                if ($pyenvPathKeys.ContainsKey($entry.ToLowerInvariant())) {
                    continue
                }
                Add-UniquePathEntry -List $cleanMachineEntries -Seen $cleanMachineSeen -Entry $entry
            }

            $newMachineEntries = New-Object System.Collections.Generic.List[string]
            $newMachineSeen = @{}
            foreach ($pyenvPath in $pyenvPaths) {
                Add-UniquePathEntry -List $newMachineEntries -Seen $newMachineSeen -Entry $pyenvPath
            }
            foreach ($entry in $cleanMachineEntries) {
                Add-UniquePathEntry -List $newMachineEntries -Seen $newMachineSeen -Entry $entry
            }

            $newMachinePath = ($newMachineEntries -join ';')
            
            Write-Host "Updating Machine PATH permanently..." -ForegroundColor Yellow
            [System.Environment]::SetEnvironmentVariable('PATH', $newMachinePath, 'Machine')
        }
        
        # Update current session PATH to match Windows standard: Machine + User
        $machinePath = [System.Environment]::GetEnvironmentVariable('PATH', 'Machine')
        $env:PATH = $machinePath + ";" + $newUserPath
        
        Write-Host "PATH optimization complete!" -ForegroundColor Green
        Write-Host "pyenv paths have FIRST priority" -ForegroundColor Green
        if ($hadWindowsAppsInUserPath -or (Test-Path $windowsAppsCanonical)) {
            Write-Host "Windows Store Python moved to LAST priority" -ForegroundColor Green
        }
        if ($isAdmin) {
            Write-Host "Changes applied system-wide for all users" -ForegroundColor Green
        }
        
    } catch {
        Write-Host "Failed to update PATH: $($_.Exception.Message)" -ForegroundColor Red
        Exit 1
    }
}

if (-not $WorkloadDrive) {
    "Optimizing Python PATH priority permanently..." | log
    Set-OptimizedPathOrder
    foreach ($cmd in @('pyenv', 'python')) {
        $resolved = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $resolved) {
            " ERROR - Required command '$cmd' not found on PATH after PATH optimization." | log
            " ERROR - Prep may not have completed, or the RPC service has a stale PATH." | log
            " ERROR - PATH: $env:Path" | log
            Exit 1
        }
        "Found ${cmd}: $($resolved.Source)" | log
    }
    "Setting Python global version to $pyenvVersion..." | log
    pyenv global $pyenvVersion
    if ($LASTEXITCODE -ne 0) {
        " ERROR - Failed to set Python version $pyenvVersion. Make sure it's installed via pyenv." | log
        "Run the FastAPI prep script first to install the correct Python version." | log
        Exit 1
    }
} else {
    # Refresh process-only PATH so prep-installed tools (e.g. git) are visible even when the RPC service has a stale PATH.
    $machinePath = [System.Environment]::GetEnvironmentVariable('PATH', 'Machine')
    $userPath = [System.Environment]::GetEnvironmentVariable('PATH', 'User')
    $env:PATH = (@($machinePath, $userPath) | Where-Object { $_ }) -join ';'
}

. "$PSScriptRoot\workload_drive.ps1"
try {
    $workload = Resolve-WorkloadDrive -WorkloadDrive $WorkloadDrive -Scenario fast_api -MinFreeBytes 512MB -RequireDevDrive:$RequireDevDrive
    $workload.LogLines | log
    Set-WorkloadTemp -Workload $workload
} catch {
    $_.Exception.Message | log
    Exit 1
}
$venvName = if ($PythonVersion -eq '3.12.10') { '.venv' } else { ".venv-$PythonVersion" }
$repoDir = Join-Path $(if ($workload.IsExplicit) { $workload.Root } else { "$scriptDrive\" }) "fastapi"
$venvDir = if ($workload.IsExplicit) { Join-Path $workload.Root $venvName } else { "$scriptDrive\hobl_bin\fast_api_resources\$venvName" }
$uvCacheDir = if ($workload.IsExplicit) { Join-Path $workload.Root "uv-cache" } else { "" }
if ($workload.IsExplicit) {
    try {
        New-Item -ItemType Directory -Path $uvCacheDir -Force -ErrorAction Stop | Out-Null
    } catch {
        " ERROR - Failed to create uv cache directory '$uvCacheDir': $($_.Exception.Message)" | log
        Exit 1
    }
    [Environment]::SetEnvironmentVariable('PYTHONHOME', $null, 'Process')
    [Environment]::SetEnvironmentVariable('PYTHONPATH', $null, 'Process')
}
$workload.Checkout = $repoDir
$workload.Venv = $venvDir
$workload.Runtime = $null
$uvCacheLog = if ($uvCacheDir) { $uvCacheDir } elseif ($env:UV_CACHE_DIR) { $env:UV_CACHE_DIR } else { '<default>' }
"FastAPI workload paths: checkout=$repoDir; venv=$venvDir; uv_cache=$uvCacheLog; temp=$env:TEMP" | log

$dllState = @{ RestoreRequired = $false; Lock = $null }
$venvLinkState = @{ RestoreRequired = $false; Lock = $null }
$pyvenvCfgPath = Join-Path $venvDir 'pyvenv.cfg'
$savedPyvenvCfg = $null
$pyvenvCfgRestore = $false
. "$PSScriptRoot\fast_api_venv_link.ps1"
$testExitCode = $null
$savedExecPriority = [Environment]::GetEnvironmentVariable('HOBL_EXEC_PRIORITY', 'Process')
try {
$pythonDllBuildSha256 = ''
$pythonDllBuildToolset = ''
$overrideDllPath = ''
$overrideDllLabel = 'Clang-CL PGO'
if ($PythonDllBuild -ne 'off') {
    if ($logSuffix -ne 'ARM64' -or $PythonVersion -ne '3.13.17' -or -not $WorkloadDrive) {
        throw " ERROR - python_dll_build=$PythonDllBuild requires Windows ARM64, Python 3.13.17 and a private workload drive."
    }
    $origBasePython = Get-HoblVenvBasePython $workload.Venv $PythonVersion ''
    $privateRuntime = Join-Path $workload.Root "python-$pyenvVersion"
    & $origBasePython -I -S -B "$PSScriptRoot\fast_api_runtime.py" stage $privateRuntime $pyenvVersion 2>&1 | log
    if ($LASTEXITCODE -ne 0) { throw " ERROR - Failed to stage on-demand private Python runtime at $privateRuntime." }
    $workload.Runtime = $privateRuntime
    $savedPyvenvCfg = Get-Content -LiteralPath $pyvenvCfgPath -Raw -ErrorAction Stop
    $patchedCfg = [regex]::Replace($savedPyvenvCfg, '(?m)^(\s*home\s*=\s*).*$', "`$1$privateRuntime")
    $patchedCfg = [regex]::Replace($patchedCfg, '(?m)^(\s*(?:base-)?executable\s*=\s*).*$', "`$1$(Join-Path $privateRuntime 'python.exe')")
    Set-Content -LiteralPath $pyvenvCfgPath -Value $patchedCfg -NoNewline -Encoding utf8 -ErrorAction Stop
    $pyvenvCfgRestore = $true
    $py313DllCache = Join-Path (Split-Path -Parent $workload.Venv) "py313-dll-cache"
    $dllBuildJson = Join-Path $LOG_DIR "py313_dll_build.json"
    $runtimePython = Join-Path $workload.Runtime "python.exe"
    & $runtimePython -I -B "$PSScriptRoot\hobl_py313_dll_lab.py" prepare `
        --variant $PythonDllBuild --cache $py313DllCache --runtime $workload.Runtime --json-out $dllBuildJson 2>&1 | log
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $dllBuildJson -PathType Leaf)) {
        throw " ERROR - Failed to prepare python_dll_build=$PythonDllBuild."
    }
    $dllBuildInfo = Get-Content -LiteralPath $dllBuildJson -Raw -ErrorAction Stop | ConvertFrom-Json
    $overrideDllPath = [string]$dllBuildInfo.dll_path
    $pythonDllBuildSha256 = [string]$dllBuildInfo.dll_sha256
    $pythonDllBuildToolset = [string]$dllBuildInfo.toolset
    $overrideDllLabel = "Clang-CL PGO ($PythonDllBuild/$pythonDllBuildToolset)"
    "python_dll_build=$PythonDllBuild python_dll_build_toolset=$pythonDllBuildToolset python_dll_build_sha256=$pythonDllBuildSha256 path=$overrideDllPath" | log
}
Initialize-HoblPythonDll -State $dllState -Workload $workload -WorkloadDrive $WorkloadDrive `
    -PythonVersion $PythonVersion -Architecture $logSuffix `
    -Selection $(if ($PythonDllBuild -and $PythonDllBuild -ne 'off') { 'on' } else { 'off' }) `
    -OverrideDllPath $overrideDllPath -OverrideLabel $overrideDllLabel
Initialize-HoblVenvLauncher -State $venvLinkState -Workload $workload -PythonVersion $PythonVersion -Selection $WinVenvSymlink
$effectiveMarker = if ($PrepMarker) { $PrepMarker } else { "fast_api13" }
$reprep = "delete $scriptDrive\hobl_bin\prep_status\$effectiveMarker on the DUT and re-run."
if ($CpuOnly -eq 'off' -and -not (Test-Path -LiteralPath $workload.Checkout -PathType Container)) {
    " ERROR - FastAPI checkout missing at $($workload.Checkout). $reprep" | log
    Exit 1
}
if ($CpuOnly -eq 'off') { Set-Location -LiteralPath $workload.Checkout -ErrorAction Stop }

# --- Validate per-scenario venv and required packages ---
# Use the prepared venv directly, even if another scenario changed pyenv or PATH.
$venvPython = Join-Path $workload.Venv "Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    " ERROR - fast_api venv missing at $venvPython" | log
    " ERROR - Prep state is corrupt. Re-prep required:" | log
    " ERROR - $reprep" | log
    Exit 1
}
"Using venv python: $venvPython" | log

$venvUv = Join-Path (Split-Path -Parent $venvPython) "uv.exe"
if ($CpuOnly -eq 'off' -and -not (Test-Path -LiteralPath $venvUv -PathType Leaf)) {
    " ERROR - uv missing at $venvUv. Re-prep required: $reprep" | log
    Exit 1
}
if ($CpuOnly -eq 'off') { "Using uv: $venvUv" | log }

if ($workload.Runtime) {
    $env:VIRTUAL_ENV = $workload.Venv
    $env:PATH = "$($workload.Venv)\Scripts;$($workload.Runtime);$env:PATH"
    & $venvPython -I -B "$PSScriptRoot\fast_api_runtime.py" verify $workload.Runtime $pyenvVersion --venv $workload.Venv 2>&1 | log
    if ($LASTEXITCODE -ne 0) {
        " ERROR - Python is not using the prepared workload runtime. $reprep" | log
        Exit 1
    }
}

if ($CpuOnly -eq 'on') { "Validating CPU probe Python runtime..." | log }
else { "Validating venv has required packages..." | log }
$expectedPythonVersion = $PythonVersion
$validationCode = @"
import sys
actual = sys.version.split()[0]
print('base_prefix:', sys.base_prefix, '| Python', actual, flush=True)
if actual != '$expectedPythonVersion':
    sys.exit(' ERROR - Wrong venv Python version: ' + actual + ' (expected $expectedPythonVersion). Re-prep required.')
import coverage, pytest
print('coverage', coverage.__version__, '| pytest', pytest.__version__)
"@
if ($CpuOnly -eq 'on') {
    $validationCode = @"
import sys
actual = sys.version.split()[0]
print('Python', actual, flush=True)
if actual != '$expectedPythonVersion':
    sys.exit(' ERROR - Wrong venv Python version: ' + actual + ' (expected $expectedPythonVersion). Re-prep required.')
"@
}
& $venvPython -c $validationCode 2>&1 | log
if ($LASTEXITCODE -ne 0) {
    if ($CpuOnly -eq 'on') { " ERROR - CPU probe venv has the wrong Python version or cannot start." | log }
    else { " ERROR - venv has the wrong Python version or missing/broken Python packages (coverage, pytest expected)." | log }
    " ERROR - Possible causes: Defender quarantine, disk cleanup, or external tampering." | log
    " ERROR - $reprep" | log
    Exit 1
}

$execPriorityState = Initialize-HoblExecPriority -Selection $ExecPriority

if ($CpuOnly -eq 'on') {
    Write-RunPhaseMarker "phase.run_prep.end"
    $cpuJson = Join-Path $LOG_DIR "fast_api_cpu_probe.json"
    if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Start }
    try {
        Write-RunPhaseMarker "phase.run_test.start"
        & $venvPython -I -B "$PSScriptRoot\hobl_cpu_probe.py" --workers $Workers --metrics $METRICS_FILE --json $cpuJson 2>&1 | log
        $testExitCode = $LASTEXITCODE
        Write-RunPhaseMarker "phase.run_test.end"
    } finally {
        if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Stop }
    }
    if ($testExitCode -ne 0) { Exit $testExitCode }
    $cpuMetrics = Get-Content -LiteralPath $METRICS_FILE -ErrorAction Stop | ConvertFrom-Csv -Header Name, Value
    $cpuValues = @{}
    foreach ($row in $cpuMetrics) { $cpuValues[$row.Name] = $row.Value }
    foreach ($key in 'cpu_1core_time_s', 'cpu_allcore_time_s', 'scenario_runtime') {
        if (-not $cpuValues.ContainsKey($key)) { throw " ERROR - CPU probe metrics missing $key" }
    }
    $cpuTimeline = Join-Path $latestLogDir "fast_api_cpu_time.trace"
    if (-not (Test-Path -LiteralPath $cpuTimeline)) {
        Set-Content -LiteralPath $cpuTimeline -Value 'Timestamp,cpu_1core_time_s,cpu_allcore_time_s,scenario_runtime' -Encoding UTF8
    }
    $elapsedTime = ((Get-Date) - [DateTime]$startTime).TotalSeconds
    Add-Content -LiteralPath $cpuTimeline -Value "$elapsedTime,$($cpuValues.cpu_1core_time_s),$($cpuValues.cpu_allcore_time_s),$($cpuValues.scenario_runtime)" -Encoding UTF8
    if ($selectedTrace) {
        foreach ($file in $logFile, $METRICS_FILE, $cpuJson) {
            Copy-Item -LiteralPath $file -Destination $latestLogDir -Force -ErrorAction Stop
        }
    }
    Exit 0
}

# uv does not read PIP_INDEX_URL; pass the approved index explicitly for build isolation.
$env:PIP_INDEX_URL = "https://packagefeedproxy.microsoft.io/pypi/simple"
foreach ($name in 'UV_INDEX', 'UV_EXTRA_INDEX_URL', 'UV_INDEX_URL', 'UV_FIND_LINKS') {
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
"Using package index: $env:PIP_INDEX_URL" | log

$labRoot = Join-Path (Split-Path -Parent $workload.Venv) ("cov-lab-" + [guid]::NewGuid().ToString("N"))
$protobufCache = Join-Path (Split-Path -Parent $workload.Venv) "protobuf-upb-cache"
$argon2Cache = Join-Path (Split-Path -Parent $workload.Venv) "argon2-neon-cache"
$effectiveProtobufUpb = $ProtobufUpb.ToLowerInvariant()
$effectiveArgon2Neon = $Argon2Neon.ToLowerInvariant()
if ($logSuffix -ne "ARM64") {
    $effectiveProtobufUpb = "off"
    "Protobuf ARM64 overlay disabled on $logSuffix; retaining the installed win_amd64 protobuf wheel." | log
    if ($effectiveArgon2Neon -ne "off") {
        $effectiveArgon2Neon = "off"
        "Argon2 NEON ARM64 overlay disabled on $logSuffix; retaining the installed win_amd64 argon2 wheel." | log
    }
}
$overlay = Join-Path $labRoot $CovVariant.ToLowerInvariant()
$coverageHelper = Join-Path $PSScriptRoot "hobl_cov_lab.py"
$savedPlugins = $env:PYTEST_PLUGINS
$savedPythonPath = $env:PYTHONPATH
New-Item -ItemType Directory -Path $labRoot -ErrorAction Stop | Out-Null
try {
    & $venvPython -I -B $coverageHelper prepare $overlay --cov-winabs $CovWinabs.ToLowerInvariant() `
        --realpath-variant $RealpathVariant.ToLowerInvariant() --proactor-wakeup $ProactorWakeup.ToLowerInvariant() `
        --cov-numbits $CovNumbits.ToLowerInvariant() --cov-sqlite-keepopen $CovSqliteKeepopen.ToLowerInvariant() `
        --xdist-parallel-start $XdistParallelStart.ToLowerInvariant() --xdist-early-exit $XdistEarlyExit.ToLowerInvariant() `
        --cov-buffered-lines $CovBufferedLines.ToLowerInvariant() `
        --xdist-no-dup-cov $XdistNoDupCov.ToLowerInvariant() `
        --win-nt-finalpath $WinNtFinalpath.ToLowerInvariant() `
        --cov-sysmon $CovSysmon.ToLowerInvariant() --xdist-fast-worker-exit $XdistFastWorkerExit.ToLowerInvariant() `
        --cov-bulk-combine $CovBulkCombine.ToLowerInvariant() --pytest-no-double-gc $PytestNoDoubleGc.ToLowerInvariant() `
        --pytest-fast-ctrl-exit $PytestFastCtrlExit.ToLowerInvariant() --pytest-parallel-rmrf $PytestParallelRmrf.ToLowerInvariant() `
        --win-fast-platform $WinFastPlatform.ToLowerInvariant() --win-lazy-mimetypes $WinLazyMimetypes.ToLowerInvariant() `
        --win-timeout-watchdog $WinTimeoutWatchdog.ToLowerInvariant() --win-venv-symlink $WinVenvSymlink.ToLowerInvariant() `
        --anyio-thread-cache $AnyioThreadCache.ToLowerInvariant() --collect-stat-cache $CollectStatCache.ToLowerInvariant() `
        --xdist-fast-loadgroup $XdistFastLoadgroup.ToLowerInvariant() --xdist-file-dispatch $XdistFileDispatch.ToLowerInvariant() --win-direct-git $WinDirectGit.ToLowerInvariant() `
        --protobuf-upb $effectiveProtobufUpb --protobuf-cache $protobufCache --protobuf-index-url $env:PIP_INDEX_URL `
        --argon2-neon $effectiveArgon2Neon --argon2-cache $argon2Cache --argon2-index-url $env:PIP_INDEX_URL `
        --socketserver-wakeup $SocketserverWakeup.ToLowerInvariant() `
        --xdist-fast-discover $XdistFastDiscover.ToLowerInvariant() --cov-fast-parser $CovFastParser.ToLowerInvariant() `
        --cov-parallel-parse $CovParallelParse.ToLowerInvariant() --win-pcore-serial $WinPcoreSerial.ToLowerInvariant() `
        --sentry-fast-git $SentryFastGit.ToLowerInvariant() --inline-snapshot-lazy $InlineSnapshotLazy.ToLowerInvariant() `
        --logfire-lazy $LogfireLazy.ToLowerInvariant() --anyio-lazy $AnyioLazy.ToLowerInvariant() `
        --cov-lazy-reporters $CovLazyReporters.ToLowerInvariant() 2>&1 | log
    if ($LASTEXITCODE -ne 0) { throw " ERROR - Could not prepare coverage variant '$CovVariant'; refusing to run." }
    Remove-HoblPytestTemps $workload.Checkout
    $pcoreCpuSets = $null
    if ($WinDirectStdio -eq 'on' -or $WinPcoreSerial -eq 'on') {
        Initialize-HoblDirectExecNative
    }
    if ($WinPcoreSerial -eq 'on') {
        $topoSummary = ''
        $pcoreCpuSets = [HoblDirectExec]::DiscoverPCoreCpuSets([ref]$topoSummary)
        "WinPcoreSerial=on | CPU topology: $topoSummary" | log
    }
    "Building FastAPI..." | log
    Write-RunPhaseMarker "phase.run_prep.end"
    if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Start }
    try {
        Write-RunPhaseMarker "phase.run_build.start"
        # Redirect output to a per-phase log so it is preserved in the results share.
        # Measure-Command discards pipeline output, and the RPC buffer is lost on timeout,
        # so file redirection is the only way to capture build/test output.
        $buildLog = "$LOG_DIR\fast_api_build.log"
        "Build output: $buildLog" | log
        $uvCacheArgs = if ($uvCacheDir) { @('--cache-dir', $uvCacheDir) } else { @() }
        $buildArgs = @('build') + $uvCacheArgs + @('--python', $venvPython, '--no-python-downloads', '--no-config', '--default-index', $env:PIP_INDEX_URL, '--system-certs')
        $hadUvLinkMode = Test-Path Env:UV_LINK_MODE
        $savedUvLinkMode = if ($hadUvLinkMode) { $env:UV_LINK_MODE } else { $null }
        $effectiveUvLinkMode = $UvLinkMode.ToLowerInvariant()
        if ($effectiveUvLinkMode -ne 'default') {
            $env:UV_LINK_MODE = $effectiveUvLinkMode
            "Using UV_LINK_MODE=$effectiveUvLinkMode for uv build" | log
        }
        try {
            if ($WinDirectStdio -eq 'on') {
                $buildRun = Invoke-HoblDirectExec -FilePath $venvUv -ArgumentList $buildArgs -LogPath $buildLog -WorkingDirectory (Get-Location).Path -CpuSetIds $pcoreCpuSets
                $buildTime = $buildRun.Seconds
                $buildExitCode = $buildRun.ExitCode
            } elseif ($WinPcoreSerial -eq 'on' -and $pcoreCpuSets -and $pcoreCpuSets.Length -gt 0) {
                $null = [HoblDirectExec]::SetCurrentProcessCpuSets($pcoreCpuSets)
                try {
                    $buildTime = (Measure-Command {
                        & $venvUv build @uvCacheArgs --python $venvPython --no-python-downloads --no-config --default-index $env:PIP_INDEX_URL --system-certs *> $buildLog
                    }).TotalSeconds
                    $buildExitCode = $LASTEXITCODE
                } finally {
                    $null = [HoblDirectExec]::SetCurrentProcessCpuSets($null)
                }
            } else {
                $buildTime = (Measure-Command {
                    & $venvUv build @uvCacheArgs --python $venvPython --no-python-downloads --no-config --default-index $env:PIP_INDEX_URL --system-certs *> $buildLog
                }).TotalSeconds
                $buildExitCode = $LASTEXITCODE
            }
        } finally {
            if ($hadUvLinkMode) { $env:UV_LINK_MODE = $savedUvLinkMode }
            else { Remove-Item Env:UV_LINK_MODE -ErrorAction SilentlyContinue }
        }
        Write-RunPhaseMarker "phase.run_build.end"
        if ($buildExitCode -ne 0) {
            " ERROR - Build failed. See $buildLog for details." | log
            Exit 1
        }
        $buildTime = [math]::Round($buildTime, 2)
        "Build completed in ${buildTime}s" | log

        "Setting environment variables..." | log
        $env:PYTHONPATH = "$overlay$([IO.Path]::PathSeparator)./docs_src"
        $env:PYTEST_PLUGINS = if ($savedPlugins) { "$savedPlugins,hobl_cov_lab" } else { "hobl_cov_lab" }
        $env:PYTHONIOENCODING = "utf-8"

        "Running tests with coverage..." | log
        $testLog = "$LOG_DIR\fast_api_test.log"
        "Test output: $testLog" | log
        # pytest-cov needs --dist no to record per-test contexts when there are no workers.
        $distribution = if ($Workers -match '^0+$') { "no" } else { "loadgroup" }
        $directGitState = @{ RestoreRequired = $false; SavedPath = $null; Effective = 'off'; ResolvedGit = ''; Mode = 'disabled' }
        $testPhaseStarted = $false
        $savedPcoreEnv = [Environment]::GetEnvironmentVariable('HOBL_WIN_PCORE_SERIAL', 'Process')
        $savedPcoreIdsEnv = [Environment]::GetEnvironmentVariable('HOBL_WIN_PCORE_IDS', 'Process')
        $savedParallelParseEnv = [Environment]::GetEnvironmentVariable('HOBL_COV_PARALLEL_PARSE', 'Process')
        try {
            $env:HOBL_WIN_PCORE_SERIAL = $WinPcoreSerial.ToLowerInvariant()
            if ($WinPcoreSerial -eq 'on' -and $pcoreCpuSets -and $pcoreCpuSets.Length -gt 0) {
                $env:HOBL_WIN_PCORE_IDS = ($pcoreCpuSets -join ',')
            } else {
                [Environment]::SetEnvironmentVariable('HOBL_WIN_PCORE_IDS', $null, 'Process')
            }
            $env:HOBL_COV_PARALLEL_PARSE = $CovParallelParse.ToLowerInvariant()
            Initialize-HoblDirectGit -State $directGitState -Selection $WinDirectGit -Architecture $logSuffix
            Write-RunPhaseMarker "phase.run_test.start"
            $testPhaseStarted = $true
            $pytestArgs = @('-m', 'pytest', '-n', "$Workers", '--dist', $distribution, '--cov', '--cov-context=test', '--cov-report=term', 'tests', 'scripts\tests')
            if ($WinDirectStdio -eq 'on') {
                $testRun = Invoke-HoblDirectExec -FilePath $venvPython -ArgumentList $pytestArgs -LogPath $testLog -WorkingDirectory (Get-Location).Path -CpuSetIds $pcoreCpuSets
                $testTime = $testRun.Seconds
                $testExitCode = $testRun.ExitCode
            } elseif ($WinPcoreSerial -eq 'on' -and $pcoreCpuSets -and $pcoreCpuSets.Length -gt 0) {
                $null = [HoblDirectExec]::SetCurrentProcessCpuSets($pcoreCpuSets)
                try {
                    $testTime = (Measure-Command {
                        & $venvPython -m pytest -n $Workers --dist $distribution --cov --cov-context=test --cov-report=term tests "scripts\tests" *> $testLog
                    }).TotalSeconds
                    $testExitCode = $LASTEXITCODE
                } finally {
                    $null = [HoblDirectExec]::SetCurrentProcessCpuSets($null)
                }
            } else {
                $testTime = (Measure-Command {
                    & $venvPython -m pytest -n $Workers --dist $distribution --cov --cov-context=test --cov-report=term tests "scripts\tests" *> $testLog
                }).TotalSeconds
                $testExitCode = $LASTEXITCODE
            }
        } finally {
            try { if ($testPhaseStarted) { Write-RunPhaseMarker "phase.run_test.end" } }
            finally {
                [Environment]::SetEnvironmentVariable('HOBL_WIN_PCORE_SERIAL', $savedPcoreEnv, 'Process')
                [Environment]::SetEnvironmentVariable('HOBL_WIN_PCORE_IDS', $savedPcoreIdsEnv, 'Process')
                [Environment]::SetEnvironmentVariable('HOBL_COV_PARALLEL_PARSE', $savedParallelParseEnv, 'Process')
                Restore-HoblDirectGit -State $directGitState
            }
        }
    } finally {
        if ($selectedTrace) { Invoke-HoblTrace -Config $selectedTrace -Action Stop }
    }
    Write-RunPhaseMarker "phase.run_results.start"
    $testTime = [math]::Round($testTime, 2)

    if ($testExitCode -eq 0) {
        "FastAPI tests completed successfully!" | log
    } else {
        " ERROR - Tests failed with exit code: $testExitCode" | log
    }
    "Tests completed in ${testTime}s" | log

    # ============================================================================
    # Calculate scenario_runtime and save metrics
    # ============================================================================
    $scenarioRuntime = [math]::Round($buildTime + $testTime, 2)

    "" | log
    "========================================" | log
    "Fast API Metrics Summary" | log
    "========================================" | log
    "Build Time:  ${buildTime}s" | log
    "Test Time:   ${testTime}s" | log
    "scenario_runtime (total): ${scenarioRuntime}s" | log
    "Workload Drive: $($workload.Drive) ($($workload.FileSystem), devdrive=$($workload.DevDrive))" | log
    "========================================" | log

    # Write metrics CSV file (key,value format)
    $metricsContent = @"
scenario_runtime,$scenarioRuntime
build_time,$buildTime
test_time,$testTime
workload_drive,$($workload.Drive)
workload_filesystem,$($workload.FileSystem)
workload_devdrive,$($workload.DevDrive)
"@

    Set-Content -Path $METRICS_FILE -Value $metricsContent -NoNewline -ErrorAction Stop
    & $venvPython -I -B $coverageHelper finalize $overlay --metrics $METRICS_FILE `
        --cov-winabs $CovWinabs.ToLowerInvariant() --realpath-variant $RealpathVariant.ToLowerInvariant() `
        --proactor-wakeup $ProactorWakeup.ToLowerInvariant() `
        --cov-numbits $CovNumbits.ToLowerInvariant() `
        --cov-sqlite-keepopen $CovSqliteKeepopen.ToLowerInvariant() `
        --xdist-parallel-start $XdistParallelStart.ToLowerInvariant() `
        --xdist-early-exit $XdistEarlyExit.ToLowerInvariant() `
        --cov-buffered-lines $CovBufferedLines.ToLowerInvariant() `
        --xdist-no-dup-cov $XdistNoDupCov.ToLowerInvariant() `
        --win-nt-finalpath $WinNtFinalpath.ToLowerInvariant() `
        --cov-sysmon $CovSysmon.ToLowerInvariant() --xdist-fast-worker-exit $XdistFastWorkerExit.ToLowerInvariant() `
        --cov-bulk-combine $CovBulkCombine.ToLowerInvariant() --pytest-no-double-gc $PytestNoDoubleGc.ToLowerInvariant() `
        --pytest-fast-ctrl-exit $PytestFastCtrlExit.ToLowerInvariant() --pytest-parallel-rmrf $PytestParallelRmrf.ToLowerInvariant() `
        --win-fast-platform $WinFastPlatform.ToLowerInvariant() --win-lazy-mimetypes $WinLazyMimetypes.ToLowerInvariant() `
        --win-timeout-watchdog $WinTimeoutWatchdog.ToLowerInvariant() --win-venv-symlink $WinVenvSymlink.ToLowerInvariant() `
        --anyio-thread-cache $AnyioThreadCache.ToLowerInvariant() --collect-stat-cache $CollectStatCache.ToLowerInvariant() `
        --xdist-fast-loadgroup $XdistFastLoadgroup.ToLowerInvariant() --xdist-file-dispatch $XdistFileDispatch.ToLowerInvariant() --win-direct-git $WinDirectGit.ToLowerInvariant() `
        --protobuf-upb $effectiveProtobufUpb --argon2-neon $effectiveArgon2Neon `
        --socketserver-wakeup $SocketserverWakeup.ToLowerInvariant() `
        --xdist-fast-discover $XdistFastDiscover.ToLowerInvariant() --cov-fast-parser $CovFastParser.ToLowerInvariant() `
        --cov-parallel-parse $CovParallelParse.ToLowerInvariant() --win-pcore-serial $WinPcoreSerial.ToLowerInvariant() `
        --sentry-fast-git $SentryFastGit.ToLowerInvariant() --win-direct-stdio $WinDirectStdio.ToLowerInvariant() `
        --inline-snapshot-lazy $InlineSnapshotLazy.ToLowerInvariant() `
        --logfire-lazy $LogfireLazy.ToLowerInvariant() --anyio-lazy $AnyioLazy.ToLowerInvariant() `
        --cov-lazy-reporters $CovLazyReporters.ToLowerInvariant() --uv-link-mode $UvLinkMode.ToLowerInvariant() `
        --python-dll-build $PythonDllBuild --python-dll-build-sha256 $pythonDllBuildSha256 --python-dll-build-toolset $pythonDllBuildToolset `
        --trials (Join-Path $latestLogDir "fast_api_cov_trials.jsonl") `
        --receipt (Join-Path $LOG_DIR "fast_api_cov_receipt.json") --workers $Workers --loop $LoopNum --exit-code $testExitCode 2>&1 | log
    if ($LASTEXITCODE -ne 0) {
        " ERROR - Coverage variant attestation/timing verification failed; see $testLog." | log
        if ($testExitCode -ne 0) { Exit $testExitCode }
        Exit 1
    }
    "Metrics saved to: $METRICS_FILE" | log

    $elapsedTime = ((Get-Date) - [DateTime]$startTime).TotalSeconds
    # Append to .trace files for timeline correlation (key,value format)
    if (-not (Test-Path $timeTraceFile)) {
        "Creating trace file with header: $timeTraceFile" | log
        Set-Content -Path $timeTraceFile -Value "Timestamp,build_time, test_time, total_time" -Encoding UTF8
    }

    $traceContent = @"
$elapsedTime,$buildTime,$testTime,$scenarioRuntime
"@
    "Appending time info to trace file: $timeTraceFile" | log
    Add-Content -Path $timeTraceFile -Value $traceContent -Encoding UTF8

    Write-RunPhaseMarker "phase.run_results.end"

    if ($selectedTrace) {
        foreach ($file in $logFile, $buildLog, $testLog, $METRICS_FILE) {
            Copy-Item -LiteralPath $file -Destination $latestLogDir -Force -ErrorAction Stop
        }
    }
    Exit $testExitCode
} finally {
    $env:PYTEST_PLUGINS = $savedPlugins
    $env:PYTHONPATH = $savedPythonPath
    try { Remove-HoblPytestTemps $workload.Checkout }
    finally { Remove-Item -LiteralPath $labRoot -Recurse -Force -ErrorAction Stop }
}
} finally {
    try {
        try { Restore-HoblVenvLauncher $venvLinkState }
        catch {
            " ERROR - Venv launcher restoration failed; backup retained at $($venvLinkState.Backup): $($_.Exception.Message)" | log
            throw
        } finally {
            try {
                if ($pyvenvCfgRestore -and $null -ne $savedPyvenvCfg) {
                    Set-Content -LiteralPath $pyvenvCfgPath -Value $savedPyvenvCfg -NoNewline -Encoding utf8 -ErrorAction Stop
                    $pyvenvCfgRestore = $false
                }
            } finally {
                try { Restore-HoblPythonDll $dllState }
                catch {
                    " ERROR - Stock Python DLL restoration failed; backup retained at $($dllState.Backup): $($_.Exception.Message)" | log
                    throw
                }
            }
        }
    } catch {
        if ($null -ne $testExitCode -and $testExitCode -ne 0) { Exit $testExitCode }
        throw
    } finally {
        try {
            if ($venvLinkState.Lock) { $venvLinkState.Lock.Dispose() }
            if ($dllState.Lock) { $dllState.Lock.Dispose() }
            if ($venvLinkState.ContainsKey('SavedPath')) { $env:PATH = $venvLinkState.SavedPath }
        }
        finally {
            if (Get-Variable -Name execPriorityState -ErrorAction SilentlyContinue) {
                Restore-HoblExecPriority -State $execPriorityState
            }
            [Environment]::SetEnvironmentVariable('HOBL_EXEC_PRIORITY', $savedExecPriority, 'Process')
        }
    }
}