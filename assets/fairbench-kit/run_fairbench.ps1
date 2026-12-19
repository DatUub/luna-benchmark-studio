<#
.SYNOPSIS
  FairBench-Kit unified runner: 4-pass parity benchmark with fail-fast abort,
  crash-safe unbuffered logging, TDR forensics, 4-Gate + Item 5 audit, and
  guaranteed atomic zip delivery for Luna Benchmark Studio.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ExePath,
    [string]$GameExe = 'F:\GTA VI\game_scarlett_master.exe',
    [ValidateSet('series-s', 'series-x')][string]$Profile = 'series-s',
    [string]$BuildName = '',
    [string]$CommitId = '',
    [string]$RepoPath = '',
    [ValidateSet('auto', 'larp', 'victory')][string]$Family = 'auto',
    [string]$Prefix = '',
    [string[]]$Prefixes = @(),
    [string]$PlayScript = '',
    [int]$PassDurationSec = 90,
    [ValidateRange(1, 3600)][int]$ProbeDurationSec = 120,
    [int]$WorldTimeoutSec = 2400,
    [int]$StallThresholdSec = 15,
    [int[]]$Passes = @(0, 1, 2, 3),
    [string[]]$TitleArgs = @(),
    [string[]]$LaunchArgs = @(),
    [object]$SettingsIni = $true,
    [string[]]$MenuDismiss = @(),
    [string]$RuntimeDir = '',
    [string]$CacheDir = '',
    [string]$StudioZipDir = '',
    [ValidateSet('sprint_pan', 'sprint', 'throttle_pan', 'throttle')]
    [string]$CityTraversal = 'sprint_pan',
    [switch]$AllowNoEtw,
    [switch]$SkipColdCacheWipe,
    [switch]$NoInput,
    [switch]$NoLegacyFamilyDefaults,
    [string]$DirectorDll = '',
    [string]$TimelineDir = '',
    [switch]$NoDirector,
    [switch]$NoScrub
)

$ErrorActionPreference = 'Continue'
$KitRoot = $PSScriptRoot
$Inv = [Globalization.CultureInfo]::InvariantCulture
# Explicit import: with stdout redirected (piped or file launch), Windows
# PowerShell 5.1 does not autoload the Utility functions this runner relies
# on (Get-FileHash). Importing up front keeps piped launches working.
try { Import-Module Microsoft.PowerShell.Utility -ErrorAction Stop } catch { }

# ==============================================================================
# C# Helpers: Unbuffered Process Log Pump, Window/Input, NVAPI Read-Only Query
# ==============================================================================
if (-not ('FairBenchLogPump' -as [type])) {
    Add-Type @'
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Threading;

public sealed class FairBenchLogPump : IDisposable {
    private readonly Process _proc;
    private readonly StreamWriter _passWriter;
    private readonly StreamWriter _fullWriter;
    private readonly object _lock = new object();
    private Thread _outThread;
    private Thread _errThread;
    private long _lastOutputTicks;
    private long _lineCount;
    private int _stallThresholdMs;
    private bool _disposed;

    public int ProcessId { get { return _proc.Id; } }
    public bool HasExited { get { return _proc.HasExited; } }
    public int ExitCode { get { return _proc.ExitCode; } }
    public long LastOutputUtcTicks { get { return Interlocked.Read(ref _lastOutputTicks); } }
    public long LineCount { get { return Interlocked.Read(ref _lineCount); } }
    public volatile bool FenceStallHit = false;
    public volatile string FenceStallLine = "";
    public volatile int LatestFps = -1;
    public volatile int LatestDraws = -1;
    public volatile int LatestVramMb = -1;

    public FairBenchLogPump(ProcessStartInfo psi, string passLogPath, string fullLogPath, int stallThresholdSec) {
        _lastOutputTicks = DateTime.UtcNow.Ticks;
        _stallThresholdMs = Math.Max(1000, stallThresholdSec * 1000);
        _passWriter = new StreamWriter(passLogPath, false, new UTF8Encoding(false)) { AutoFlush = true };
        _fullWriter = new StreamWriter(fullLogPath, true, new UTF8Encoding(false)) { AutoFlush = true };
        _proc = new Process { StartInfo = psi };
        if (!_proc.Start()) {
            throw new InvalidOperationException("Failed to start process: " + psi.FileName);
        }
        _outThread = new Thread(() => PumpStream(_proc.StandardOutput, "OUT")) { IsBackground = true };
        _errThread = new Thread(() => PumpStream(_proc.StandardError, "ERR")) { IsBackground = true };
        _outThread.Start();
        _errThread.Start();
    }

    private void PumpStream(StreamReader reader, string tag) {
        try {
            string line;
            while ((line = reader.ReadLine()) != null) {
                long nowTicks = DateTime.UtcNow.Ticks;
                Interlocked.Exchange(ref _lastOutputTicks, nowTicks);
                Interlocked.Increment(ref _lineCount);
                if (line.IndexOf("[advisor]", StringComparison.OrdinalIgnoreCase) < 0 &&
                    (line.IndexOf("DXGI_ERROR_DEVICE_REMOVED", StringComparison.OrdinalIgnoreCase) >= 0 ||
                    line.IndexOf("0x887A0005", StringComparison.OrdinalIgnoreCase) >= 0)) {
                    FenceStallHit = true;
                    FenceStallLine = line;
                } else if (line.IndexOf("waiting at present", StringComparison.OrdinalIgnoreCase) >= 0 ||
                           line.IndexOf("at a fence", StringComparison.OrdinalIgnoreCase) >= 0 ||
                           line.IndexOf("present_waits_over_2s", StringComparison.OrdinalIgnoreCase) >= 0) {
                    var m = System.Text.RegularExpressions.Regex.Match(line, @"(\d+(?:\.\d+)?)\s*ms\s+waiting\s+at\s+present", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                    double wMs;
                    if (m.Success && double.TryParse(m.Groups[1].Value, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out wMs) && wMs > _stallThresholdMs) {
                        FenceStallHit = true;
                        FenceStallLine = line;
                    }
                }
                var fm = System.Text.RegularExpressions.Regex.Match(line, @"(\d+(?:\.\d+)?)\s*fps\b", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                double fv;
                if (fm.Success && double.TryParse(fm.Groups[1].Value, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out fv) && fv > 0) {
                    LatestFps = (int)Math.Round(fv);
                }
                var dm = System.Text.RegularExpressions.Regex.Match(line, @"(\d+)\s+draws(?:/frame)?\b", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                int dv;
                if (dm.Success && int.TryParse(dm.Groups[1].Value, out dv) && dv >= 0) {
                    LatestDraws = dv;
                }
                var vm = System.Text.RegularExpressions.Regex.Match(line, @"in use\s+(\d+(?:\.\d+)?)\s*MB\b", System.Text.RegularExpressions.RegexOptions.IgnoreCase);
                double vv;
                if (vm.Success && double.TryParse(vm.Groups[1].Value, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out vv) && vv > 0) {
                    LatestVramMb = (int)Math.Round(vv);
                }
                lock (_lock) {
                    if (!_disposed) {
                        _passWriter.WriteLine(line);
                        _fullWriter.WriteLine(string.Format("[{0:HH:mm:ss.fff}][{1}] {2}", DateTime.UtcNow, tag, line));
                    }
                }
            }
        } catch {
            // Stream closed on process exit/kill
        }
    }

    public bool WaitForExit(int ms) {
        return _proc.WaitForExit(ms);
    }

    public void KillTree() {
        try {
            if (!_proc.HasExited) _proc.Kill();
        } catch { }
    }

    public void FlushAndClose() {
        try { if (_outThread != null) _outThread.Join(1500); } catch { }
        try { if (_errThread != null) _errThread.Join(1500); } catch { }
        lock (_lock) {
            if (!_disposed) {
                try { _passWriter.Flush(); } catch { }
                try { _fullWriter.Flush(); } catch { }
                try { _passWriter.Dispose(); } catch { }
                try { _fullWriter.Dispose(); } catch { }
                _disposed = true;
            }
        }
    }

    public void Dispose() {
        FlushAndClose();
        try { _proc.Dispose(); } catch { }
    }
}
'@
}

if (-not ('FairBenchWin' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class FairBenchWin {
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint code, uint type);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, int dx, int dy, uint data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, System.Text.StringBuilder sb, int max);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr h, System.Text.StringBuilder sb, int max);
}
'@
}

if (-not ('FairBenchNvApi' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class FairBenchNvApi {
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern IntPtr LoadLibraryExW(string lpFileName, IntPtr hFile, uint dwFlags);
    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)]
    static extern IntPtr GetProcAddress(IntPtr hModule, string procName);

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate IntPtr QueryInterfaceFn(uint id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int InitFn();
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int CreateSessionFn(out IntPtr session);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int DestroySessionFn(IntPtr session);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int LoadSettingsFn(IntPtr session);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int FindAppFn(IntPtr session, [MarshalAs(UnmanagedType.LPWStr)] string appName, out IntPtr profile, byte[] appBuf);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] delegate int GetSettingFn(IntPtr session, IntPtr profile, uint settingId, byte[] settingBuf);

    public static string QueryPolicy(string exePath) {
        try {
            IntPtr mod = LoadLibraryExW("nvapi64.dll", IntPtr.Zero, 0x00000800); // LOAD_LIBRARY_SEARCH_SYSTEM32
            if (mod == IntPtr.Zero) return "nvapi64_unavailable";
            IntPtr qPtr = GetProcAddress(mod, "nvapi_QueryInterface");
            if (qPtr == IntPtr.Zero) return "nvapi_query_missing";
            var query = (QueryInterfaceFn)Marshal.GetDelegateForFunctionPointer(qPtr, typeof(QueryInterfaceFn));
            IntPtr initPtr = query(0x0150E828);
            if (initPtr == IntPtr.Zero) return "nvapi_init_missing";
            var init = (InitFn)Marshal.GetDelegateForFunctionPointer(initPtr, typeof(InitFn));
            if (init() != 0) return "nvapi_init_failed";

            var createSess = (CreateSessionFn)Marshal.GetDelegateForFunctionPointer(query(0x0694D52E), typeof(CreateSessionFn));
            var destroySess = (DestroySessionFn)Marshal.GetDelegateForFunctionPointer(query(0xDAD9CFF8), typeof(DestroySessionFn));
            var loadSett = (LoadSettingsFn)Marshal.GetDelegateForFunctionPointer(query(0x375DBD6B), typeof(LoadSettingsFn));
            var findApp = (FindAppFn)Marshal.GetDelegateForFunctionPointer(query(0xEEE566B2), typeof(FindAppFn));
            var getSett = (GetSettingFn)Marshal.GetDelegateForFunctionPointer(query(0x73BF8338), typeof(GetSettingFn));

            IntPtr sess;
            if (createSess(out sess) != 0) return "drs_session_failed";
            try {
                loadSett(sess);
                byte[] appBuf = new byte[12296];
                BitConverter.GetBytes((uint)(12296 | (1 << 16))).CopyTo(appBuf, 0);
                IntPtr prof = IntPtr.Zero;
                int rcApp = findApp(sess, exePath, out prof, appBuf);
                if (rcApp != 0 || prof == IntPtr.Zero) {
                    rcApp = findApp(sess, System.IO.Path.GetFileName(exePath), out prof, appBuf);
                }

                uint heapBytes = 0; bool hasHeap = false;
                uint memPolicy = 0; bool hasPolicy = false;
                if (prof != IntPtr.Zero) {
                    byte[] sBuf = new byte[12320];
                    BitConverter.GetBytes((uint)(12320 | (1 << 16))).CopyTo(sBuf, 0);
                    if (getSett(sess, prof, 0x001ABC0F, sBuf) == 0) {
                        hasHeap = true;
                        heapBytes = BitConverter.ToUInt32(sBuf, 4100 + 4100); // current dword after predefined[4100]
                        // Exact offset: version(4)+name(4096)+id(4)+kind(4)+location(4)+is_predef(4)+is_predef_valid(4)+predef(4100)=8220
                        heapBytes = BitConverter.ToUInt32(sBuf, 8220);
                    }
                    byte[] pBuf = new byte[12320];
                    BitConverter.GetBytes((uint)(12320 | (1 << 16))).CopyTo(pBuf, 0);
                    if (getSett(sess, prof, 0x20842080, pBuf) == 0) {
                        hasPolicy = true;
                        memPolicy = BitConverter.ToUInt32(pBuf, 8220);
                    }
                }
                return string.Format("profileMatched={0};shaderHeapMiB={1};memAllocPolicy=0x{2:X2}",
                    prof != IntPtr.Zero,
                    hasHeap ? (heapBytes / (1024 * 1024)).ToString() : "default_512",
                    hasPolicy ? memPolicy : 0);
            } finally {
                destroySess(sess);
            }
        } catch (Exception ex) {
            return "nvapi_error:" + ex.Message;
        }
    }
}
'@
}

if (-not ('FairBenchDirectorInjector' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class FairBenchDirectorInjector {
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr VirtualAllocEx(IntPtr proc, IntPtr addr, UIntPtr size, uint type, uint protect);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool WriteProcessMemory(IntPtr proc, IntPtr addr, byte[] buffer, UIntPtr size, out UIntPtr written);
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateRemoteThread(IntPtr proc, IntPtr attrs, UIntPtr stack, IntPtr start, IntPtr param, uint flags, IntPtr tid);
    [DllImport("kernel32.dll", SetLastError = true)] static extern uint WaitForSingleObject(IntPtr handle, uint ms);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool GetExitCodeThread(IntPtr thread, out uint code);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool CloseHandle(IntPtr handle);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool VirtualFreeEx(IntPtr proc, IntPtr addr, UIntPtr size, uint type);
    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)] static extern IntPtr GetModuleHandle(string name);
    [DllImport("kernel32.dll", CharSet = CharSet.Ansi, SetLastError = true)] static extern IntPtr GetProcAddress(IntPtr module, string name);

    public static string Inject(int pid, string dllPath) {
        IntPtr proc = OpenProcess(0x1F0FFF, false, pid);
        if (proc == IntPtr.Zero) return "OpenProcess failed: " + Marshal.GetLastWin32Error();
        IntPtr mem = IntPtr.Zero;
        try {
            byte[] bytes = Encoding.Unicode.GetBytes(dllPath + "\0");
            mem = VirtualAllocEx(proc, IntPtr.Zero, (UIntPtr)bytes.Length, 0x3000, 0x04);
            if (mem == IntPtr.Zero) return "VirtualAllocEx failed: " + Marshal.GetLastWin32Error();
            UIntPtr written;
            if (!WriteProcessMemory(proc, mem, bytes, (UIntPtr)bytes.Length, out written))
                return "WriteProcessMemory failed: " + Marshal.GetLastWin32Error();
            IntPtr kernel = GetModuleHandle("kernel32.dll");
            IntPtr loadLib = GetProcAddress(kernel, "LoadLibraryW");
            if (loadLib == IntPtr.Zero) return "LoadLibraryW address not found";
            IntPtr thread = CreateRemoteThread(proc, IntPtr.Zero, UIntPtr.Zero, loadLib, mem, 0, IntPtr.Zero);
            if (thread == IntPtr.Zero) return "CreateRemoteThread failed: " + Marshal.GetLastWin32Error();
            uint wait = WaitForSingleObject(thread, 5000);
            uint code = 0;
            GetExitCodeThread(thread, out code);
            CloseHandle(thread);
            if (wait != 0) return "LoadLibrary thread timed out";
            if (code == 0) return "LoadLibrary returned null in target process";
            return "";
        } finally {
            if (mem != IntPtr.Zero) VirtualFreeEx(proc, mem, UIntPtr.Zero, 0x8000);
            CloseHandle(proc);
        }
    }
}
'@
}

# ==============================================================================
# Helpers
# ==============================================================================
$script:HeldVks = New-Object 'System.Collections.Generic.HashSet[byte]'
$script:HeldMouseButtons = New-Object 'System.Collections.Generic.HashSet[uint32]'

function Send-Key([byte]$vk, [bool]$down) {
    $sc = [byte][FairBenchWin]::MapVirtualKey($vk, 0)
    [FairBenchWin]::keybd_event($vk, $sc, $(if ($down) { 0 } else { 2 }), [UIntPtr]::Zero)
}

function Send-KeyDown([byte]$vk) {
    try {
        if (-not $script:HeldVks.Contains($vk)) {
            Send-Key $vk $true
            [void]$script:HeldVks.Add($vk)
        }
    } catch { }
}

function Send-KeyUp([byte]$vk) {
    try {
        if ($script:HeldVks.Contains($vk)) {
            Send-Key $vk $false
            [void]$script:HeldVks.Remove($vk)
        }
    } catch { }
}

function Send-KeyTap([byte]$vk, [int]$holdMs = 120) {
    Send-KeyDown $vk
    try { Start-Sleep -Milliseconds ([math]::Max(80, $holdMs)) } finally { Send-KeyUp $vk }
}

function ConvertTo-SettingBool([object]$Value, [bool]$Default = $true) {
    if ($null -eq $Value) { return $Default }
    if ($Value -is [bool]) { return [bool]$Value }
    $text = "$Value".Trim().ToLowerInvariant()
    if ($text -in @('1', 'true', 'yes', 'on')) { return $true }
    if ($text -in @('0', 'false', 'no', 'off')) { return $false }
    return $Default
}

function ConvertTo-StringList([object]$Value) {
    $items = New-Object System.Collections.Generic.List[string]
    if ($null -eq $Value) { return ,@() }
    if ($Value -is [string]) {
        $text = $Value.Trim()
        if ($text.StartsWith('[')) {
            try {
                $parsed = $text | ConvertFrom-Json
                foreach ($entry in @($parsed)) { if ($null -ne $entry) { $items.Add([string]$entry) } }
                return ,@($items.ToArray())
            } catch { }
        }
        if ($text) { $items.Add($text) }
    } elseif ($Value -is [System.Collections.IEnumerable]) {
        foreach ($entry in $Value) { if ($null -ne $entry) { $items.Add([string]$entry) } }
    } else {
        $items.Add([string]$Value)
    }
    return ,@($items.ToArray())
}

function Normalize-PrefixList([object]$Value) {
    $out = New-Object System.Collections.Generic.List[string]
    foreach ($item in @(ConvertTo-StringList $Value)) {
        foreach ($part in ("$item" -split ',')) {
            $norm = ($part.Trim() -replace '[^A-Za-z0-9_]', '_').ToUpperInvariant()
            if ($norm -and -not $out.Contains($norm)) { $out.Add($norm) }
        }
    }
    return ,@($out.ToArray())
}

function Get-OptionalProperty($Obj, [string[]]$Names) {
    if ($null -eq $Obj) { return $null }
    foreach ($name in $Names) {
        $prop = $Obj.PSObject.Properties[$name]
        if ($prop) { return $prop.Value }
    }
    return $null
}

function Test-GateReceiptShape($ReceiptObj, $SchemaPath) {
    # Warn-only minimum v1 contract check for gate_receipt.json. Returns a
    # list of violation strings (empty when valid, or when the schema file
    # is absent so the check is skipped silently). Callers must wrap the
    # call in try/catch so a validator bug can never fail a run.
    $violations = New-Object System.Collections.Generic.List[string]
    if (-not $SchemaPath -or -not (Test-Path -LiteralPath $SchemaPath)) { return $violations }
    $expectedSchema = 'activity/gate-receipt'
    $expectedVersion = 1
    try {
        $schemaJson = Get-Content -LiteralPath $SchemaPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        if ($schemaJson -and $schemaJson.properties -and $schemaJson.properties.schema -and $null -ne $schemaJson.properties.schema.const) {
            $expectedSchema = [string]$schemaJson.properties.schema.const
        }
        if ($schemaJson -and $schemaJson.properties -and $schemaJson.properties.schemaVersion -and $null -ne $schemaJson.properties.schemaVersion.const) {
            $expectedVersion = $schemaJson.properties.schemaVersion.const
        }
    } catch { }
    if ($null -eq $ReceiptObj) {
        $violations.Add('receipt is null')
        return $violations
    }
    $schemaProp = $ReceiptObj.PSObject.Properties['schema']
    $versionProp = $ReceiptObj.PSObject.Properties['schemaVersion']
    if (-not $schemaProp -and -not $versionProp) {
        $violations.Add('legacy unversioned receipt (no schema fields)')
        return $violations
    }
    if (-not $schemaProp) {
        $violations.Add('schema missing')
    } elseif ([string]$schemaProp.Value -ne $expectedSchema) {
        $violations.Add("schema is '$($schemaProp.Value)', expected '$expectedSchema'")
    }
    if (-not $versionProp) {
        $violations.Add('schemaVersion missing')
    } else {
        $versionOk = $false
        try { $versionOk = (-not ($versionProp.Value -is [string])) -and ([double]$versionProp.Value -eq [double]$expectedVersion) } catch { $versionOk = $false }
        if (-not $versionOk) { $violations.Add("schemaVersion is '$($versionProp.Value)', expected $expectedVersion") }
    }
    $gatesProp = $ReceiptObj.PSObject.Properties['gates']
    if (-not $gatesProp -or $null -eq $gatesProp.Value) {
        $violations.Add('gates missing')
    } else {
        foreach ($gateName in @('G1', 'G2', 'G3', 'G4', 'Item5')) {
            $gateProp = $gatesProp.Value.PSObject.Properties[$gateName]
            if (-not $gateProp -or $null -eq $gateProp.Value) {
                $violations.Add("gates.$gateName missing")
            } else {
                $statusProp = $gateProp.Value.PSObject.Properties['status']
                if (-not $statusProp) {
                    $violations.Add("gates.$gateName.status missing")
                } elseif (-not ($statusProp.Value -is [string]) -or [string]::IsNullOrEmpty([string]$statusProp.Value)) {
                    $violations.Add("gates.$gateName.status is not a non-empty string")
                }
            }
        }
    }
    $parityProp = $ReceiptObj.PSObject.Properties['parity']
    if (-not $parityProp -or $null -eq $parityProp.Value) {
        $violations.Add('parity missing')
    } else {
        $parityStatusProp = $parityProp.Value.PSObject.Properties['status']
        if (-not $parityStatusProp) {
            $violations.Add('parity.status missing')
        } elseif ([string]$parityStatusProp.Value -notin @('PASS', 'HOLD', 'FAIL')) {
            $violations.Add("parity.status is '$($parityStatusProp.Value)', expected PASS/HOLD/FAIL")
        }
        $parityDetailProp = $parityProp.Value.PSObject.Properties['detail']
        if (-not $parityDetailProp) {
            $violations.Add('parity.detail missing')
        } elseif (-not ($parityDetailProp.Value -is [string])) {
            $violations.Add('parity.detail is not a string')
        }
    }
    $overallProp = $ReceiptObj.PSObject.Properties['overall']
    if (-not $overallProp) {
        $violations.Add('overall missing')
    } elseif ([string]$overallProp.Value -notin @('PASS', 'HOLD', 'REJECT')) {
        $violations.Add("overall is '$($overallProp.Value)', expected PASS/HOLD/REJECT")
    }
    return $violations
}

function Get-DetectedPrefixes([string]$exeFull, [string]$fam, $buildInfoHint = $null) {
    $out = New-Object System.Collections.Generic.List[string]
    if ($buildInfoHint) {
        $envPrefix = Get-OptionalProperty $buildInfoHint @('envPrefix')
        if ("$envPrefix") {
            $norm = ("$envPrefix" -replace '[^A-Za-z0-9_]', '_').ToUpperInvariant()
            if ($norm -and -not $out.Contains($norm)) { $out.Add($norm) }
        }
        $prefixes = Get-OptionalProperty $buildInfoHint @('prefixes')
        if ($null -ne $prefixes) {
            foreach ($p in @(Normalize-PrefixList $prefixes)) {
                if ($p -and -not $out.Contains($p)) { $out.Add($p) }
            }
        }
    }
    if ($out.Count -gt 0) { return ,@($out.ToArray()) }
    $single = Get-DetectedPrefix $exeFull $fam $buildInfoHint
    if ($single) { return ,@($single) }
    return ,@()
}

function ConvertTo-VirtualKey([string]$Name) {
    $k = "$Name".Trim().ToLowerInvariant()
    if ($k -in @('esc', 'escape')) { return 0x1B }
    if ($k -in @('enter', 'return')) { return 0x0D }
    if ($k -eq 'tab') { return 0x09 }
    if ($k -eq 'space') { return 0x20 }
    if ($k -eq 'up') { return 0x26 }
    if ($k -eq 'down') { return 0x28 }
    if ($k -eq 'left') { return 0x25 }
    if ($k -eq 'right') { return 0x27 }
    if ($k.Length -eq 1) {
        $ch = [int][char]::ToUpperInvariant($k[0])
        if (($ch -ge 48 -and $ch -le 57) -or ($ch -ge 65 -and $ch -le 90)) { return $ch }
    }
    return -1
}

function Send-MouseMoveRel([int]$dx, [int]$dy = 0) {
    if ($dx -eq 0 -and $dy -eq 0) { return }
    try { [FairBenchWin]::mouse_event(0x0001, $dx, $dy, 0, [UIntPtr]::Zero) } catch { }
}

function Release-AllHeldInput {
    $released = New-Object System.Collections.Generic.List[string]
    foreach ($vk in @($script:HeldVks)) {
        try {
            Send-Key ([byte]$vk) $false
            $released.Add(('vk=0x{0:X2}' -f [int]$vk))
        } catch { }
    }
    $script:HeldVks.Clear()
    foreach ($btn in @($script:HeldMouseButtons)) {
        $upFlag = 0
        if ($btn -eq 0x0002) { $upFlag = 0x0004 }
        elseif ($btn -eq 0x0008) { $upFlag = 0x0010 }
        elseif ($btn -eq 0x0020) { $upFlag = 0x0040 }
        if ($upFlag -ne 0) {
            try {
                [FairBenchWin]::mouse_event([uint32]$upFlag, 0, 0, 0, [UIntPtr]::Zero)
                $released.Add(('mouse=0x{0:X2}' -f [int]$btn))
            } catch { }
        }
    }
    $script:HeldMouseButtons.Clear()
    return ,@($released.ToArray())
}

function Get-WorkbenchCli {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($env:ACTIVITY_WORKBENCH_CLI) { $candidates.Add($env:ACTIVITY_WORKBENCH_CLI) }
    try {
        $repoRoot = Split-Path -Parent (Split-Path -Parent $KitRoot)
        if ($repoRoot) {
            $candidates.Add((Join-Path $repoRoot 'target\release\activity-workbench-cli.exe'))
            $candidates.Add((Join-Path $repoRoot 'target\debug\activity-workbench-cli.exe'))
        }
    } catch { }
    $candidates.Add((Join-Path $KitRoot 'activity-workbench-cli.exe'))
    $candidates.Add((Join-Path $KitRoot 'activity-workbench-cli'))
    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path -LiteralPath $cand)) { return $cand }
    }
    foreach ($name in @('activity-workbench-cli.exe', 'activity-workbench-cli')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd) {
            if ($cmd.Source) { return $cmd.Source }
            if ($cmd.Path) { return $cmd.Path }
        }
    }
    return $null
}

function Invoke-WorkbenchScrub([string]$PathToScrub) {
    # Returns $true only when scrubbing completed (or -NoScrub opted out).
    # Without -NoScrub a missing CLI or a failing scrub returns $false so
    # callers FAIL CLOSED: no unscrubbed ZIP is mirrored and no .ready
    # marker is written.
    if ($NoScrub) {
        Write-Host "  Workbench scrub skipped (-NoScrub): $PathToScrub"
        return $true
    }
    if (-not $PathToScrub -or -not (Test-Path -LiteralPath $PathToScrub)) {
        Write-Warning "FAILED CLOSED: Workbench scrub artifact missing: $PathToScrub"
        return $false
    }
    $cli = Get-WorkbenchCli
    if (-not $cli) {
        Write-Warning "FAILED CLOSED: activity-workbench-cli not found (target/release, target/debug, PATH, or kit folder); refusing to deliver UNSCRUBBED artifact: $PathToScrub. Build it with: cargo build --release --workspace"
        return $false
    }
    try {
        if ((Get-Item -LiteralPath $PathToScrub).PSIsContainer) {
            $scrubbedPath = "$PathToScrub-scrubbed.zip"
            Remove-Item -LiteralPath $scrubbedPath -Force -ErrorAction SilentlyContinue
            $null = & $cli scrub $PathToScrub -o $scrubbedPath
            $scrubExit = $LASTEXITCODE
            if ($scrubExit -eq 0 -and (Test-Path -LiteralPath $scrubbedPath)) {
                Write-Host "  Workbench scrub complete: $scrubbedPath" -ForegroundColor Green
                return $true
            }
            Remove-Item -LiteralPath $scrubbedPath -Force -ErrorAction SilentlyContinue
            Write-Warning "FAILED CLOSED: Workbench scrub failed (exit $scrubExit) for $PathToScrub; no scrubbed artifact produced (original failed_runs folder kept for local audit only)."
            return $false
        } else {
            $zipDir = [IO.Path]::GetDirectoryName($PathToScrub)
            $zipStem = [IO.Path]::GetFileNameWithoutExtension($PathToScrub)
            $scrubbedPath = Join-Path $zipDir "$zipStem-scrubbed.zip"
            Remove-Item -LiteralPath $scrubbedPath -Force -ErrorAction SilentlyContinue
            $null = & $cli scrub $PathToScrub -o $scrubbedPath
            $scrubExit = $LASTEXITCODE
            if ($scrubExit -eq 0 -and (Test-Path -LiteralPath $scrubbedPath)) {
                Move-Item -LiteralPath $scrubbedPath -Destination $PathToScrub -Force
                Write-Host "  Workbench scrub complete: $PathToScrub" -ForegroundColor Green
                return $true
            }
            Remove-Item -LiteralPath $scrubbedPath -Force -ErrorAction SilentlyContinue
            Write-Warning "FAILED CLOSED: Workbench scrub failed (exit $scrubExit) for $PathToScrub; original archive is NOT deliverable."
            return $false
        }
    } catch {
        Write-Warning "FAILED CLOSED: Workbench scrub error: $($_.Exception.Message); artifact is NOT deliverable."
        return $false
    }
}

function Disconnect-Director {
    try { $script:DirectorWriter.Dispose() } catch { }
    try { $script:DirectorReader.Dispose() } catch { }
    try { $script:DirectorPipe.Dispose() } catch { }
    $script:DirectorWriter = $null
    $script:DirectorReader = $null
    $script:DirectorPipe = $null
}

function Send-DirectorCommand([hashtable]$Payload) {
    if ($null -eq $script:DirectorWriter -or $null -eq $script:DirectorReader) { return $null }
    try {
        $json = $Payload | ConvertTo-Json -Compress -Depth 6
        $script:DirectorWriter.WriteLine($json)
        $script:DirectorWriter.Flush()
        $line = $script:DirectorReader.ReadLine()
        if (-not $line) { return $null }
        return ($line | ConvertFrom-Json)
    } catch {
        $script:DirectorReason = "director IPC error: $($_.Exception.Message)"
        return $null
    }
}

function Connect-Director([int]$targetPid) {
    $script:DirectorMode = 'input_fallback'
    if ($NoDirector) { $script:DirectorReason = 'disabled by -NoDirector'; return $false }
    if ($script:DirectorUnsupported) { $script:DirectorReason = 'build already reported unsupported director exports'; return $false }
    if (-not (Test-Path -LiteralPath $script:DirectorDllPath)) {
        $script:DirectorReason = "director DLL missing: $($script:DirectorDllPath)"
        return $false
    }
    try {
        $err = [FairBenchDirectorInjector]::Inject($targetPid, $script:DirectorDllPath)
        if ($err) { $script:DirectorReason = "inject failed: $err"; return $false }
        $pipe = New-Object System.IO.Pipes.NamedPipeClientStream('.', 'fairbench_director', [System.IO.Pipes.PipeDirection]::InOut, [System.IO.Pipes.PipeOptions]::None)
        $pipe.Connect(4000)
        $script:DirectorPipe = $pipe
        $script:DirectorReader = New-Object System.IO.StreamReader($pipe, [System.Text.Encoding]::ASCII, $false, 8192, $true)
        $script:DirectorWriter = New-Object System.IO.StreamWriter($pipe, [System.Text.Encoding]::ASCII, 8192, $true)
        $script:DirectorWriter.AutoFlush = $true
        $hello = Send-DirectorCommand @{ cmd = 'hello' }
        if ($hello -and $hello.supported) {
            $script:DirectorMode = 'director'
            $script:DirectorReason = if ($hello.reason) { [string]$hello.reason } else { 'host director exports available' }
            Write-Host "  Director connected: $($script:DirectorReason)" -ForegroundColor Green
            return $true
        }
        $script:DirectorUnsupported = $true
        $script:DirectorReason = if ($hello -and $hello.reason) { [string]$hello.reason } else { 'director hello failed' }
        Disconnect-Director
        return $false
    } catch {
        $script:DirectorReason = "director connect failed: $($_.Exception.Message)"
        Disconnect-Director
        return $false
    }
}

function Write-ResultsScreenArtifacts {
    $runDir = $script:ResultsRunDir
    $manifest = $script:ResultsManifest
    $fairObj = $script:ResultsFair
    $cfg = $script:ResultsCfg
    $profile = $script:ResultsProfile
    $passResults = $script:ResultsPasses
    $metrics = @()
    foreach ($sm in $saveMap) {
        $mp = Join-Path $runDir "metrics_pass$($sm.index).json"
        $data = $null
        if (Test-Path -LiteralPath $mp) { try { $data = Get-Content -LiteralPath $mp -Raw | ConvertFrom-Json } catch { } }
        $st = $passResults[$sm.name]
        $pm = if ($data -and $data.presentmon) { $data.presentmon } else { $null }
        $frames = 0
        $avg = $null; $minF = $null; $maxF = $null; $low1 = $null; $low01 = $null
        $metricTimeSec = [double]$st.elapsedSec
        if ($pm) {
            $win = $pm.measurementWindow
            if ($win -and $null -ne $win.windowRows) {
                # Ranking uses only the in-world measurement window.
                $frames = [int]$win.windowRows
                $metricTimeSec = if ($null -ne $win.windowSeconds) { [double]$win.windowSeconds } else { 0.0 }
            } else {
                $frames = if ($null -ne $pm.totalRows) { [int]$pm.totalRows } elseif ($null -ne $pm.validFrames) { [int]$pm.validFrames } else { 0 }
            }
            $avg = $pm.avgFps
            if ($pm.maxMs -and [double]$pm.maxMs -gt 0) { $minF = [math]::Round(1000.0 / [double]$pm.maxMs, 2) }
            if ($pm.minMs -and [double]$pm.minMs -gt 0) { $maxF = [math]::Round(1000.0 / [double]$pm.minMs, 2) }
            $low1 = $pm.low1Fps; $low01 = $pm.low01Fps
        }
        $metrics += [pscustomobject]@{
            pass = $sm.name; index = $sm.index; status = $st.status; timeSec = $metricTimeSec
            frames = $frames; avgFps = $avg; minFps = $minF; maxFps = $maxF; low1Fps = $low1; low01Fps = $low01
        }
    }
    $totalFrames = 0; $totalTime = 0.0; $weighted = 0.0
    foreach ($m in $metrics) {
        $totalFrames += [int]$m.frames
        if ($null -ne $m.avgFps -and [double]$m.timeSec -gt 0) {
            $totalTime += [double]$m.timeSec
            $weighted += [double]$m.avgFps * [double]$m.timeSec
        }
    }
    $avgFps = if ($totalTime -gt 0 -and $weighted -gt 0) { [math]::Round($weighted / $totalTime, 2) } elseif ($totalFrames -gt 0 -and $totalTime -gt 0) { [math]::Round($totalFrames / $totalTime, 2) } else { $null }
    $mins = @($metrics | Where-Object { $_.minFps } | ForEach-Object { [double]$_.minFps })
    $maxs = @($metrics | Where-Object { $_.maxFps } | ForEach-Object { [double]$_.maxFps })
    $l1 = @($metrics | Where-Object { $_.low1Fps } | ForEach-Object { [double]$_.low1Fps })
    $l01 = @($metrics | Where-Object { $_.low01Fps } | ForEach-Object { [double]$_.low01Fps })
    $minFps = if ($mins.Count) { [math]::Round(($mins | Measure-Object -Minimum).Minimum, 2) } else { $null }
    $maxFps = if ($maxs.Count) { [math]::Round(($maxs | Measure-Object -Maximum).Maximum, 2) } else { $null }
    $low1Fps = if ($l1.Count) { [math]::Round(($l1 | Measure-Object -Minimum).Minimum, 2) } else { $null }
    $low01Fps = if ($l01.Count) { [math]::Round(($l01 | Measure-Object -Minimum).Minimum, 2) } else { $null }

    $cpuModel = ''; $sysMemMb = 0; $gpuMemMb = 0
    try { $cpu = Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1; if ($cpu) { $cpuModel = "$($cpu.Name)".Trim() } } catch { }
    try { $cs = Get-CimInstance Win32_ComputerSystem -ErrorAction SilentlyContinue | Select-Object -First 1; if ($cs -and $cs.TotalPhysicalMemory) { $sysMemMb = [math]::Round([double]$cs.TotalPhysicalMemory / 1MB) } } catch { }
    # Prefer real API total VRAM (nvidia-smi / amd-smi / registry qwMemorySize) over the 32-bit WMI AdapterRAM cap.
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try {
            $nvTotal = (& nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
            if ("$nvTotal" -match '^\s*(\d+)') { $gpuMemMb = [int]$Matches[1] }
        } catch { }
    }
    if (-not $gpuMemMb -and (Get-Command amd-smi -ErrorAction SilentlyContinue)) {
        $amdOut = [IO.Path]::GetTempFileName(); $amdErr = [IO.Path]::GetTempFileName(); $amdProc = $null
        try {
            $amdProc = Start-Process -FilePath (Get-Command amd-smi).Path -ArgumentList @('metric', '--gpu', '0', '--mem-usage', '--json') -NoNewWindow -PassThru -RedirectStandardOutput $amdOut -RedirectStandardError $amdErr -ErrorAction Stop
            if ($amdProc.WaitForExit(2000)) {
                if ($amdProc.ExitCode -eq 0) {
                    $amdJson = Get-Content -LiteralPath $amdOut -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
                    $flat = $amdJson | ConvertTo-Json -Depth 8 -Compress
                    if ($flat -match '"total[^"]*":\s*([\d.]+)') { $gpuMemMb = [int]$Matches[1]; if ($gpuMemMb -gt 1048576) { $gpuMemMb = [math]::Round($gpuMemMb / 1MB) } }
                }
            } else { try { $amdProc.Kill() } catch { } }
        } catch { } finally { Remove-Item -LiteralPath $amdOut, $amdErr -Force -ErrorAction SilentlyContinue }
    }
    if (-not $gpuMemMb) {
        try { $gpu = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'NVIDIA|AMD|Radeon|GeForce|Intel' } | Select-Object -First 1; if ($gpu -and $gpu.AdapterRAM) { $gpuMemMb = [math]::Round([double]$gpu.AdapterRAM / 1MB) } } catch { }
    }
    if (-not $gpuMemMb -or $gpuMemMb -eq 4095 -or $gpuMemMb -eq 4096) {
        try {
            $qKeys = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' -Name HardwareInformation.qwMemorySize -ErrorAction SilentlyContinue
            foreach ($qk in @($qKeys)) { $qMem = $qk.'HardwareInformation.qwMemorySize'; if ($qMem -and [double]$qMem -gt 0) { $qMb = [math]::Round([double]$qMem / 1MB); if ($qMb -gt $gpuMemMb) { $gpuMemMb = [int]$qMb } } }
        } catch { }
    }
    if (-not $gpuMemMb -and $manifest.gpuMemoryMb) { $gpuMemMb = [int]$manifest.gpuMemoryMb }
    $os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue | Select-Object -First 1
    $gate = $null
    $gp = Join-Path $runDir 'gate_receipt.json'
    if (Test-Path -LiteralPath $gp) { try { $gate = Get-Content -LiteralPath $gp -Raw | ConvertFrom-Json } catch { } }
    $gates = if ($gate -and $gate.gates) { $gate.gates } else { $null }
    $gateVal = { param($name) if ($gates -and $gates.$name) { "$($gates.$name.status)" } else { '—' } }
    $heldVal = if ($fairObj.consoleValuesHeld -is [bool]) { if ($fairObj.consoleValuesHeld) { 'true' } else { 'false' } } else { '—' }
    $presetName = if ($profile -eq 'series-x') { 'Series X' } elseif ($profile -eq 'series-s') { 'Series S' } else { 'Custom' }
    $upscaler = "$($cfg.upscaler)"
    $fgReport = if ($env:FAIRBENCH_FRAME_GENERATION -match '^(1|true|yes|on)$' -or $fairObj.frameGeneration -eq $true) { 'Yes' } else { 'No' }
    $resScaling = if ($upscaler -and $upscaler -notin @('off', 'none', 'false', '0', '')) { "Yes ($upscaler)" } else { 'No' }
    $rtEnabled = ($cfg.rtTier -and $cfg.rtTier.rt_dynamic_shadows -ne 'off') -or ($cfg.rtTier -and $cfg.rtTier.bvh_quality -notin @('off', '', $null))
    $sync = "$($cfg.settingsIni.sync_interval)"
    $vSync = if ($sync -match '^1\b') { 'On' } else { 'Off' }
    $texQ = if ($cfg.settingsIni.texture_quality) { "$($cfg.settingsIni.texture_quality)" } else { "$($cfg.switches | Where-Object { $_.name -eq 'TEXTURE_DETAIL' } | ForEach-Object { $_.value })" }
    $maxFpsSetting = if ($cfg.frameRate) { [string]$cfg.frameRate } else { "$($cfg.settingsIni.frame_rate)" }
    $totalTimeOut = [math]::Round($totalTime, 2)
    $gameVersion = [string]$manifest.commitId
    if ($gameVersion -match '^[vV]+') { $gameVersion = 'v' + ($gameVersion -replace '^[vV]+', '') } elseif ($gameVersion -match '^\d') { $gameVersion = "v$gameVersion" }
    $perPass = @($metrics | ForEach-Object {
        [ordered]@{ pass = $_.pass; avgFps = $_.avgFps; minFps = $_.minFps; maxFps = $_.maxFps; low1Fps = $_.low1Fps; low01Fps = $_.low01Fps; frames = $_.frames; timeSec = [math]::Round($_.timeSec, 2); status = $_.status }
    })
    $screen = [ordered]@{
        schema = 'fairbench_results_screen_v1'
        generatedUtc = ([DateTime]::UtcNow.ToString('o'))
        runId = $manifest.runId
        results = [ordered]@{
            'Average FPS' = $avgFps
            'Min FPS' = $minFps
            'Max FPS' = $maxFps
            '1% Low FPS' = $low1Fps
            '0.1% Low FPS' = $low01Fps
            'Time' = $totalTimeOut
            'Number of Frames' = $totalFrames
            'Per-Pass Breakdown' = $perPass
        }
        systemSpecification = [ordered]@{
            'Game Version' = $gameVersion
            'Build Commit & Tag' = "$($manifest.buildName) @ $($manifest.commitId)"
            'GPU Model' = [string]$manifest.gpuName
            'GPU Memory (MB)' = $gpuMemMb
            'GPU Driver Version' = [string]$manifest.gpuDriver
            'CPU Model' = $cpuModel
            'System Memory (MB)' = $sysMemMb
            'OS Name' = if ($os) { [string]$os.Caption } else { '' }
            'OS Version' = if ($os) { "$($os.Version) build $($os.BuildNumber)" } else { [string]$manifest.osBuild }
        }
        settings = [ordered]@{
            'Preset Name' = $presetName
            'Texture Quality' = $texQ
            'Resolution' = [string]$cfg.resolution
            'Windowed Mode' = 'No (fullscreen)'
            'Vertical Sync' = $vSync
            'Maximum FPS' = $maxFpsSetting
        }
        frameGeneration = [ordered]@{ 'Frame Generation' = $fgReport }
        resolutionScaling = [ordered]@{ 'Resolution Scaling' = $resScaling }
        rayTracing = [ordered]@{
            'Ray Tracing Enabled' = if ($rtEnabled) { 'Yes' } else { 'No' }
            'Ray-Traced Reflections' = if ($cfg.settingsIni.reflection_quality) { "$($cfg.settingsIni.reflection_quality)" } else { if ($rtEnabled) { 'On' } else { 'Off' } }
            'Ray-Traced Sun Shadows' = if ($cfg.rtTier.rt_directional_shadows) { "$($cfg.rtTier.rt_directional_shadows)" } else { 'off' }
            'Ray-Traced Local Shadows' = if ($cfg.rtTier.rt_local_shadows) { "$($cfg.rtTier.rt_local_shadows)" } else { 'off' }
            'Ray-Traced Lighting' = if ($cfg.rtTier.bvh_quality) { "$($cfg.rtTier.bvh_quality)" } else { 'off' }
            'Path Tracing' = 'Off'
        }
        integrityGateStrip = [ordered]@{
            G1 = (& $gateVal 'G1'); G2 = (& $gateVal 'G2'); G3 = (& $gateVal 'G3'); G4 = (& $gateVal 'G4'); 'Item 5' = (& $gateVal 'Item5')
            consoleValuesHeld = $heldVal
            'directorMode' = $script:DirectorMode
            'fairbench_director.dll SHA-256' = [string]$script:DirectorDllSha
            'Active Timeline SHA-256' = [string]$script:DirectorTimelineSha
            'Active Timeline JSON' = [string]$script:DirectorTimelinePath
            'Timelines' = $script:DirectorTimelineByPass
        }
    }
    Write-AtomicJson $screen (Join-Path $runDir 'results_screen.json') 8
    # Cyberpunk-style PNG snapshot (standalone-safe, no Python needed)
    try {
        Add-Type -AssemblyName System.Drawing
        $bmp = New-Object System.Drawing.Bitmap(1440, 1080)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $g.Clear([System.Drawing.Color]::FromArgb(8, 10, 22))
        $cyan = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(0, 240, 255), 2)
        $magenta = New-Object System.Drawing.Pen([System.Drawing.Color]::FromArgb(255, 40, 180), 2)
        $textBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(235, 242, 255))
        $mutedBrush = New-Object System.Drawing.SolidBrush([System.Drawing.Color]::FromArgb(140, 160, 190))
        $titleFont = [System.Drawing.Font]::new('Consolas', 30, [System.Drawing.FontStyle]::Bold)
        $headFont = [System.Drawing.Font]::new('Consolas', 15, [System.Drawing.FontStyle]::Bold)
        $bodyFont = New-Object System.Drawing.Font('Consolas', 12)
        $bigFont = [System.Drawing.Font]::new('Consolas', 22, [System.Drawing.FontStyle]::Bold)
        $g.DrawString('LUNA BENCHMARK // FAIRBENCH RESULTS', $titleFont, $textBrush, 42, 30)
        $g.DrawLine($magenta, 42, 86, 1398, 86)
        $g.DrawString("RUN $($screen.runId)   PROFILE $presetName   DIRECTOR $($script:DirectorMode)", $headFont, [System.Drawing.Brushes]::Magenta, 44, 98)
        $y = 146
        $g.DrawString('RESULTS', $headFont, [System.Drawing.Brushes]::Cyan, 44, $y); $y += 28
        $lines = @(
            "Average FPS: $($screen.results['Average FPS'])    Min FPS: $($screen.results['Min FPS'])    Max FPS: $($screen.results['Max FPS'])",
            "1% Low FPS: $($screen.results['1% Low FPS'])    0.1% Low FPS: $($screen.results['0.1% Low FPS'])",
            "Time: $($screen.results['Time']) s    Frames: $($screen.results['Number of Frames'])"
        )
        foreach ($ln in $lines) { $g.DrawString($ln, $bodyFont, $textBrush, 56, $y); $y += 24 }
        foreach ($pp in $perPass) {
            $g.DrawString(("  {0,-16} {1,8:N2} avg FPS  {2,9} frames  {3,7:N1}s  [{4}]" -f $pp.pass, [double]$pp.avgFps, $pp.frames, [double]$pp.timeSec, $pp.status), $bodyFont, $mutedBrush, 56, $y); $y += 21
        }
        $y += 16; $g.DrawLine($cyan, 42, $y, 1398, $y); $y += 14
        $left = @('SYSTEM SPECIFICATION') + @($screen.systemSpecification.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" })
        $right = @('SETTINGS (PARITY LOCKED)') + @($screen.settings.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" }) + @('', 'FRAME GENERATION') + @($screen.frameGeneration.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" }) + @('', 'RESOLUTION SCALING') + @($screen.resolutionScaling.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" })
        $yy = $y
        foreach ($ln in $left) { $g.DrawString($ln, $bodyFont, $(if ($ln -match '^[A-Z ]+$') { [System.Drawing.Brushes]::Cyan } else { $textBrush }), 44, $yy); $yy += 21 }
        $yy = $y
        foreach ($ln in $right) { $g.DrawString($ln, $bodyFont, $(if ($ln -match '^[A-Z ()]+$') { [System.Drawing.Brushes]::Cyan } else { $textBrush }), 760, $yy); $yy += 21 }
        $y = [math]::Max($yy, 620) + 18; $g.DrawLine($cyan, 42, $y, 1398, $y); $y += 14
        $g.DrawString('RAY TRACING', $headFont, [System.Drawing.Brushes]::Cyan, 44, $y); $y += 26
        $rtLine = ($screen.rayTracing.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" }) -join '    '
        $g.DrawString($rtLine, $bodyFont, $textBrush, 56, $y); $y += 34
        $g.DrawString('INTEGRITY GATES', $headFont, [System.Drawing.Brushes]::Cyan, 44, $y); $y += 26
        $strip = "G1 $($screen.integrityGateStrip.G1)   G2 $($screen.integrityGateStrip.G2)   G3 $($screen.integrityGateStrip.G3)   G4 $($screen.integrityGateStrip.G4)   Item 5 $($screen.integrityGateStrip.'Item 5')   consoleValuesHeld $($screen.integrityGateStrip.consoleValuesHeld)"
        $g.DrawString($strip, $bigFont, $textBrush, 56, $y); $y += 33
        $g.DrawString("director DLL SHA-256: $($screen.integrityGateStrip.'fairbench_director.dll SHA-256')", $bodyFont, $mutedBrush, 56, $y); $y += 21
        $g.DrawString("timeline SHA-256:     $($screen.integrityGateStrip.'Active Timeline SHA-256')", $bodyFont, $mutedBrush, 56, $y)
        $g.DrawRectangle($cyan, 20, 20, 1400, 1040)
        $bmp.Save($script:ResultsPngPath, [System.Drawing.Imaging.ImageFormat]::Png)
        $g.Dispose(); $bmp.Dispose()
    } catch {
        Write-Host "WARNING: results PNG render skipped: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

function Focus-Window($procObj) {
    if (-not $procObj) { return $false }
    try {
        $procObj.Refresh()
        $h = $procObj.MainWindowHandle
        if ($h -eq [IntPtr]::Zero -or [FairBenchWin]::IsIconic($h)) { return $false }
        for ($attempt = 0; $attempt -lt 3; $attempt++) {
            $fgNow = [FairBenchWin]::GetForegroundWindow()
            if ($fgNow -eq $h) { return $true }
            $fgNowPid = [uint32]0
            [void][FairBenchWin]::GetWindowThreadProcessId($fgNow, [ref]$fgNowPid)
            if ($fgNow -ne [IntPtr]::Zero -and $fgNowPid -eq [uint32]$procObj.Id) { return $true }
            # Attach to the foreground thread first: a background runner has no foreground
            # allowance, so SetForegroundWindow alone is refused and keys never reach the
            # game. Attaching shares the foreground thread's input queue for the call.
            $curTid = [FairBenchWin]::GetCurrentThreadId()
            $fgHwnd = [FairBenchWin]::GetForegroundWindow()
            $fgPid = [uint32]0
            $fgTid = [FairBenchWin]::GetWindowThreadProcessId($fgHwnd, [ref]$fgPid)
            $attached = $false
            try {
                if ($fgTid -ne 0 -and $fgTid -ne $curTid) {
                    $attached = [FairBenchWin]::AttachThreadInput($curTid, $fgTid, $true)
                }
                [void][FairBenchWin]::BringWindowToTop($h)
                [void][FairBenchWin]::SetForegroundWindow($h)
            } catch { } finally {
                if ($attached) { [void][FairBenchWin]::AttachThreadInput($curTid, $fgTid, $false) }
            }
            Start-Sleep -Milliseconds 150
            if ([FairBenchWin]::GetForegroundWindow() -eq $h) { return $true }
            # Realistic Alt hold (>=60 ms) so Windows allows foreground handoff, then verify target hwnd.
            [FairBenchWin]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero)
            Start-Sleep -Milliseconds 60
            [FairBenchWin]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)
            [void][FairBenchWin]::SetForegroundWindow($h)
            Start-Sleep -Milliseconds 150
        }
        return ([FairBenchWin]::GetForegroundWindow() -eq $h)
    } catch { return $false }
}

function Get-WindowTitleMetrics($procObj) {
    $fps = -1.0; $draws = -1; $title = ''
    if (-not $procObj) { return @($fps, $draws, $title) }
    try {
        $procObj.Refresh()
        $title = "$($procObj.MainWindowTitle)"
        if ($title -match '(\d+(?:\.\d+)?)\s+(?:fps|native)\b') { $fps = [double]$Matches[1] }
        if ($title -match '(\d+(?:\.\d+)?)(k?)\s+(?:draws|dessins)\b') {
            $draws = [int]([double]$Matches[1] * $(if ($Matches[2]) { 1000 } else { 1 }))
        }
    } catch { }
    return @($fps, $draws, $title)
}

function Resolve-GameWindowProc([int]$rootPid) {
    $gp = Get-Process -Id $rootPid -ErrorAction SilentlyContinue
    if ($gp -and $gp.MainWindowHandle -ne [IntPtr]::Zero) { return $gp }
    try {
        $all = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)
        $seen = @{}; $q = New-Object System.Collections.Queue
        $q.Enqueue(@($rootPid, 0))
        while ($q.Count -gt 0) {
            $item = $q.Dequeue(); $id = [int]$item[0]; $d = [int]$item[1]
            if ($seen.ContainsKey($id)) { continue }; $seen[$id] = $true
            if ($d -ge 1) {
                $cp = Get-Process -Id $id -ErrorAction SilentlyContinue
                if ($cp -and $cp.MainWindowHandle -ne [IntPtr]::Zero) { return $cp }
            }
            if ($d -lt 4) {
                foreach ($row in $all) { if ($row.ParentProcessId -eq $id) { $q.Enqueue(@([int]$row.ProcessId, ($d + 1))) } }
            }
        }
    } catch { }
    return $gp
}

function Clear-OrphanEtw {
    # Stale frame-time recordings from an interrupted FairBench run: an ETW
    # session we started (FairBench_Pass<N>, the --session_name this kit
    # passes to PresentMon) that was never stopped makes later PresentMon
    # captures lose events. Stop only those sessions. Sessions from other
    # tools, and the Bench_* sessions of other kits, are left alone.
    # Returns the session names stopped (empty when logman is unavailable).
    $stopped = New-Object System.Collections.Generic.List[string]
    if (-not (Get-Command logman -ErrorAction SilentlyContinue)) { return @() }
    try {
        $lines = @(& logman query -ets 2>$null)
        foreach ($l in $lines) {
            if ($l -match '^\s*(FairBench_Pass\d+)\s') {
                & logman stop $Matches[1] -ets 2>$null | Out-Null
                $stopped.Add($Matches[1])
            }
        }
    } catch { }
    return @($stopped.ToArray())
}

function Get-BlackPassRetryReason {
    param(
        [bool]$CompletedMeasurement,
        [bool]$Aborted,
        [bool]$ReachedWorld,
        [object]$AvgFps,
        [int]$CompileRetries
    )
    # 19 Dec shader-compile retry, adapted to this kit. Kit 4's bench fails a
    # pass whose picture is black; FairBench takes no game screenshots, so it
    # uses the in-world window itself: a completed pass that reached the
    # world with an in-world average under 5 fps is still waiting on its
    # first shaders (seconds a frame) and runs again with the cache kept.
    # The budget is kit 4's: one shared counter for the whole run, at most 3
    # retries in total, and a retried pass blames no switch. Crashed, hung or
    # aborted passes never enter this path.
    if (-not $CompletedMeasurement) { return $null }
    if ($Aborted) { return $null }
    if (-not $ReachedWorld) { return $null }
    if ($null -eq $AvgFps) { return $null }
    if ([double]$AvgFps -ge 5) { return $null }
    if ($CompileRetries -ge 3) { return $null }
    return "reached the world but in-world avgFps $AvgFps < 5 while its first shaders are made"
}


function Test-SwitchRestored {
    param([string]$EnvName, [string[]]$RestoreList = @())
    # A switch is restored when the restore list holds its full env name
    # (PREFIX_NAME) or its bare switch name (NAME). Restoring a bare name
    # therefore removes that switch under every detected prefix.
    if (-not $EnvName) { return $false }
    foreach ($entryRaw in @($RestoreList)) {
        $entry = ("$entryRaw").Trim()
        if (-not $entry) { continue }
        if ($entry.Equals($EnvName, [StringComparison]::OrdinalIgnoreCase)) { return $true }
        if ($EnvName.EndsWith("_" + $entry, [StringComparison]::OrdinalIgnoreCase)) { return $true }
        if ($entry.EndsWith("_" + $EnvName, [StringComparison]::OrdinalIgnoreCase)) { return $true }
    }
    return $false
}

function Get-FairForcedSwitches {
    param([object[]]$Switches, [string[]]$AlreadyRestored = @())
    # Bare names of the fair switches a crash search may restore: those with
    # a non-empty value, minus switches already restored. Empty values
    # already mean the build's own default, so they are never forced.
    $forced = New-Object System.Collections.Generic.List[string]
    foreach ($sw in @($Switches)) {
        if ($null -eq $sw) { continue }
        $name = $null; $value = $null
        if ($sw -is [System.Collections.IDictionary]) { $name = [string]$sw['name']; $value = [string]$sw['value'] }
        else { $name = [string]$sw.name; $value = [string]$sw.value }
        if (-not $name -or [string]::IsNullOrWhiteSpace($value)) { continue }
        if (Test-SwitchRestored $name $AlreadyRestored) { continue }
        if (-not $forced.Contains($name)) { $forced.Add($name) }
    }
    return $forced.ToArray()
}

function Find-CrashCulprit {
    param(
        [string[]]$Candidates = @(),
        [string[]]$AlreadyRestored = @(),
        [scriptblock]$Probe
    )
    # Pure bisect decision logic for the crash-switch search, separated from
    # running probes so it can be unit-tested with stub probe outcomes. The
    # probe scriptblock is called with the full restore list to try
    # (already-restored plus the candidate subset) and returns an object
    # with Passed and OutOfMemory flags (a plain bool also works: Passed).
    # Rules (kit 4): the first probe restores the whole remaining candidate
    # list; if it fails there is no culprit from switches. If it passes,
    # bisect halves: restore half; a pass means the culprit is in that half,
    # a fail means it is in the other half; repeat until one switch remains.
    # An out-of-memory probe aborts the search at once. Probes are bounded
    # by ceil(log2(count)) + 1.
    $list = New-Object System.Collections.Generic.List[string]
    foreach ($c in @($Candidates)) { if ($c -and -not $list.Contains([string]$c)) { $list.Add([string]$c) } }
    $probeRecords = New-Object System.Collections.Generic.List[object]
    if ($list.Count -eq 0 -or $null -eq $Probe) {
        return [pscustomobject]@{ Culprit = $null; OutOfMemory = $false; ProbeCount = 0; Probes = @() }
    }
    $maxProbes = if ($list.Count -le 1) { 1 } else { [int][math]::Ceiling([math]::Log([double]$list.Count, 2)) + 1 }
    $runProbe = {
        param([string[]]$RestoreList)
        $raw = & $Probe $RestoreList
        $passed = $false; $oom = $false
        if ($raw -is [bool]) {
            $passed = [bool]$raw
        } elseif ($null -ne $raw) {
            if ($raw -is [System.Collections.IDictionary]) {
                if ($raw.Contains('Passed')) { $passed = [bool]$raw['Passed'] }
                elseif ($raw.Contains('passed')) { $passed = [bool]$raw['passed'] }
                foreach ($k in @('OutOfMemory', 'oom', 'OOM', 'IsOom')) { if ($raw.Contains($k)) { $oom = [bool]$raw[$k]; break } }
                if ($raw.Contains('Status') -and [string]$raw['Status'] -eq 'OUT_OF_MEMORY') { $oom = $true }
            } else {
                $pp = $raw.PSObject.Properties['Passed']
                if (-not $pp) { $pp = $raw.PSObject.Properties['passed'] }
                if ($pp) { $passed = [bool]$pp.Value }
                foreach ($k in @('OutOfMemory', 'oom', 'OOM', 'IsOom')) { $op = $raw.PSObject.Properties[$k]; if ($op) { $oom = [bool]$op.Value; break } }
                $sp = $raw.PSObject.Properties['Status']
                if ($sp -and [string]$sp.Value -eq 'OUT_OF_MEMORY') { $oom = $true }
            }
        }
        return [pscustomobject]@{ Passed = $passed; OutOfMemory = $oom }
    }
    $firstRestore = @(@($AlreadyRestored) + @($list.ToArray()))
    $r = & $runProbe ([string[]]$firstRestore)
    [void]$probeRecords.Add([ordered]@{ restore = @($firstRestore); passed = [bool]$r.Passed; outOfMemory = [bool]$r.OutOfMemory })
    if ($r.OutOfMemory) {
        return [pscustomobject]@{ Culprit = $null; OutOfMemory = $true; ProbeCount = $probeRecords.Count; Probes = @($probeRecords.ToArray()) }
    }
    if (-not $r.Passed) {
        return [pscustomobject]@{ Culprit = $null; OutOfMemory = $false; ProbeCount = $probeRecords.Count; Probes = @($probeRecords.ToArray()) }
    }
    while ($list.Count -gt 1) {
        if ($probeRecords.Count -ge $maxProbes) { break }
        $halfCount = [int][math]::Floor($list.Count / 2)
        if ($halfCount -lt 1) { $halfCount = 1 }
        $half = @($list.GetRange(0, $halfCount).ToArray())
        $restoreHalf = @(@($AlreadyRestored) + $half)
        $r = & $runProbe ([string[]]$restoreHalf)
        [void]$probeRecords.Add([ordered]@{ restore = @($restoreHalf); passed = [bool]$r.Passed; outOfMemory = [bool]$r.OutOfMemory })
        if ($r.OutOfMemory) {
            return [pscustomobject]@{ Culprit = $null; OutOfMemory = $true; ProbeCount = $probeRecords.Count; Probes = @($probeRecords.ToArray()) }
        }
        $next = New-Object System.Collections.Generic.List[string]
        if ($r.Passed) {
            foreach ($h in $half) { $next.Add([string]$h) }
        } else {
            foreach ($item in @($list.ToArray())) { if ($item -notin $half) { $next.Add([string]$item) } }
        }
        $list = $next
    }
    $culprit = if ($list.Count -ge 1) { $list[0] } else { $null }
    return [pscustomobject]@{ Culprit = $culprit; OutOfMemory = $false; ProbeCount = $probeRecords.Count; Probes = @($probeRecords.ToArray()) }
}

function Invoke-PassAttempt {
    # Runs one attempt of one pass: fresh save copy into $StageDataDir, env
    # build (fair switches under every detected prefix, with every switch in
    # $RestoreSwitches removed so the build keeps its own default), launch,
    # director/telemetry/PresentMon, the fail-fast monitor loop, cleanup,
    # metrics and the parity verdict. This is the single launch path shared
    # by normal passes and crash-search probes (probes pass their own stage
    # dir, log/metrics paths, $DurationSec and restore list, and record into
    # a throwaway result dict and applied-env dict so a probe never clobbers
    # the real pass result). $AttemptResult is mutated in place; the return
    # value mirrors its outcome for the caller's decision logic. Setup and
    # launch failures return with SetupFailed set instead of throwing.
    param(
        [System.Collections.IDictionary]$AttemptResult,
        [int]$passIdx,
        [string]$passName,
        [object]$sm,
        [int]$DurationSec,
        [string[]]$RestoreSwitches = @(),
        [bool]$UseSettingsIni = $true,
        [bool]$IsProbe = $false,
        [bool]$ColdWipeEligible = $false,
        [int]$AttemptNumber = 1,
        [int]$CompileRetryCount = 0,
        [string]$CompileRetryReason = '',
        [string]$StageDataDir,
        [string]$passStatusPath,
        [string]$passLogPath,
        [string]$pmCsvPath,
        [string]$pmErrPath,
        [string]$hwCsvPath,
        [string]$metricsPath,
        [string]$activeStopFile,
        [System.Collections.IDictionary]$AppliedEnvVarsTarget = $null
    )
    $attemptFailureKind = ''
    $attemptStopReason = ''
    $attemptSetupFailed = $false
    $passCompletedMeasurement = $false
    $completedElapsedSec = 0.0
    $worldReachedAt = $null
    $pmStartUtc = $null
    $measureStartMs = -1.0
    $appliedEnvTarget = if ($null -ne $AppliedEnvVarsTarget) { $AppliedEnvVarsTarget } else { $appliedEnvVars }
    $makeOutcome = {
        param([bool]$Aborted = $false, [bool]$SetupFailed = $false)
        $st = $null; try { $st = $AttemptResult['status'] } catch { }
        $rsn = $attemptStopReason; if (-not $rsn) { try { $rsn = $AttemptResult['reason'] } catch { } }
        $ec = $null; try { $ec = $AttemptResult['exitCode'] } catch { }
        $ecHex = $null; try { $ecHex = $AttemptResult['exitCodeHex'] } catch { }
        $el = $null; try { $el = $AttemptResult['elapsedSec'] } catch { }
        $oomText = $null; try { $oomText = $AttemptResult['oom'] } catch { }
        $lf = $null; try { $lf = $AttemptResult['logCutFindings'] } catch { }
        $rw = $false; try { $rw = [bool]$AttemptResult['reachedWorld'] } catch { }
        return [pscustomobject]@{
            Status               = $st
            Aborted              = [bool]$Aborted
            SetupFailed          = [bool]$SetupFailed
            CompletedMeasurement = [bool]$passCompletedMeasurement
            ReachedWorld         = [bool]($worldReachedAt -or $rw)
            ExitCode             = $ec
            ExitCodeHex          = $ecHex
            ElapsedSec           = $el
            Reason               = $(if ($rsn) { [string]$rsn } else { '' })
            StopReason           = $(if ($rsn) { [string]$rsn } else { '' })
            FailureKind          = $attemptFailureKind
            OutOfMemory          = [bool]($st -eq 'OUT_OF_MEMORY')
            OomText              = $oomText
            LogCutFindings       = @($lf)
            CacheCleanReport     = $script:CacheCleanReport
        }
    }
    $passStartUtc = [DateTime]::UtcNow
    $passAborted = $false
    $AttemptResult.status = 'PENDING'
    $AttemptResult.exitCode = $null
    $AttemptResult.exitCodeHex = $null
    $AttemptResult.reachedWorld = $false
    $AttemptResult.consoleValuesHeld = $null
    $AttemptResult.elapsedSec = 0.0
    $AttemptResult.reason = ''
    $AttemptResult.compileRetries = $CompileRetryCount
    $AttemptResult.compileRetryReason = $CompileRetryReason
    $AttemptResult.attempts = $AttemptNumber
    $AttemptResult.logCutFindings = @()
    foreach ($staleKey in @('parityWarned', 'parityMismatch', 'parityUnverified', 'directorMode', 'directorReason', 'oom')) {
        try { $AttemptResult.Remove($staleKey) } catch { }
    }
    Remove-Item -LiteralPath (Join-Path $runDir 'memguard_oom.txt') -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath (Join-Path $runDir 'memguard.pid') -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $pmCsvPath, $pmErrPath -Force -ErrorAction SilentlyContinue
    Start-MemGuard

    # 1. Setup / Cache Hygiene / Save Injection / Preset Lock
    $stageDataDir = $StageDataDir
    try {
        if ($ColdWipeEligible) {
            if ($SkipColdCacheWipe) {
                Write-Host "  [Pass 0] Skipping cold cache wipe (-SkipColdCacheWipe dry-run validation only)." -ForegroundColor Yellow
                if ($null -eq $script:CacheCleanReport) {
                    $script:CacheCleanReport = New-Object System.Collections.Specialized.OrderedDictionary
                    $script:CacheCleanReport['clearedPaths'] = @()
                    $script:CacheCleanReport['skippedLockedCount'] = 0
                    $script:CacheCleanReport['skipped'] = $true
                }
            } else {
                Write-Host "  [Pass 0] Clearing this build's working cache dir for cold G1 check (no system or other-game caches)..."
                $script:CacheCleanReport = Clear-ColdCaches $exeStem $workCacheDir
            }
        } else {
            Write-Host "  [Pass $passIdx] Preserving warmed shader cache."
        }
        New-Item -ItemType Directory -Force -Path $workCacheDir | Out-Null

        # Verify save snapshot integrity before restoring
        $curHash = Hash-DirectoryTree $sm.dir
        if ($curHash.treeSha256 -ne $saveHashes[$passName].treeSha256) {
            throw "Save snapshot integrity mismatch for $passName ($($curHash.treeSha256) != $($saveHashes[$passName].treeSha256))"
        }

        if (Test-Path -LiteralPath $stageDataDir) {
            Get-ChildItem -LiteralPath $stageDataDir -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $_.IsReadOnly = $false }
            Remove-Item -LiteralPath $stageDataDir -Recurse -Force
        }
        $stage7952 = Join-Path $stageDataDir '7952987A'
        New-Item -ItemType Directory -Force -Path $stage7952 | Out-Null
        Copy-Item -Path "$($sm.dir)\7952987A\*" -Destination $stage7952 -Recurse -Force

        # Make save slot blobs read-only in staging too, while writing locked settings.ini when enabled
        Get-ChildItem -LiteralPath (Join-Path $stage7952 'saves') -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object { $_.IsReadOnly = $true }
        if ($UseSettingsIni) {
            $iniPath = Join-Path $stage7952 'settings.ini'
            if (Test-Path -LiteralPath $iniPath) { (Get-Item -LiteralPath $iniPath).IsReadOnly = $false }
            $iniLines = foreach ($prop in $cfg.settingsIni.PSObject.Properties) { "$($prop.Name)=$($prop.Value)" }
            $iniLines | Set-Content -LiteralPath $iniPath -Encoding ascii
            (Get-Item -LiteralPath $iniPath).IsReadOnly = $true
        } else {
            if ($script:RanOnOwnSettings) {
                Write-Host "  running on the build's own settings (no console settings.ini injected)" -ForegroundColor DarkGray
            } else {
                Write-Host "  settings.ini override disabled for this run" -ForegroundColor DarkGray
            }
        }
        Enable-PassSettingsStorageWrite $stageDataDir
    } catch {
        $errMsg = "Setup/save-restore failed: $($_.Exception.Message)"
        Write-Host "  SETUP_FAILED: $errMsg" -ForegroundColor Red
        $AttemptResult.status = 'SETUP_FAILED'
        $AttemptResult.reason = $errMsg
        Write-AtomicJson $AttemptResult $passStatusPath 4
        $attemptFailureKind = 'SETUP_FAILED'
        $attemptStopReason = $errMsg
        $attemptSetupFailed = $true
        return (& $makeOutcome $true $true)
    }

    # 2. Build sanitized ProcessStartInfo environment
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $ExePath
    $psi.WorkingDirectory = $exeDir
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true

    $argTokens = @('run', "`"$GameExe`"", '--execute', '--console', $Profile)
    if ($effectiveLaunchArgs.Count -gt 0) { $argTokens += @($effectiveLaunchArgs) }
    if ($effectiveTitleArgs.Count -gt 0) { $argTokens += @('--') + @($effectiveTitleArgs) }
    $psi.Arguments = ($argTokens -join ' ')

    # Wipe all fork-specific env prefixes unless in published play.ps1 allowlist
    $keysToRemove = @()
    foreach ($k in $psi.EnvironmentVariables.Keys) {
        foreach ($pfx in $cfg.wipeEnvPrefixes) {
            if ($k -like "${pfx}_*" -and -not ($playAllowlist -and $playAllowlist.Contains($k))) {
                $keysToRemove += $k
                break
            }
        }
    }
    foreach ($k in $keysToRemove) {
        $psi.EnvironmentVariables.Remove($k)
        if ($k -notin $wipedEnvVars) { $wipedEnvVars.Add($k) }
    }

    # Apply console parity switches under detected prefix
    $setEnv = {
        param([string]$k, [string]$v)
        if ([string]::IsNullOrEmpty($v)) {
            $psi.EnvironmentVariables.Remove($k)
        } else {
            $psi.EnvironmentVariables[$k] = $v
            $appliedEnvTarget[$k] = $v
        }
    }
    $bindFile = Join-Path (Split-Path -Parent $KitRoot) 'activity-bench-test-kit-3\builds\bindings.ini'
    foreach ($pfx in $detectedPrefixes) {
        foreach ($sw in $cfg.switches) {
            $switchEnvName = "${pfx}_$($sw.name)"
            if (Test-SwitchRestored $switchEnvName $RestoreSwitches) {
                & $setEnv $switchEnvName ''
            } else {
                & $setEnv $switchEnvName ([string]$sw.value)
            }
        }
        & $setEnv "${pfx}_RESOLUTION" ([string]$cfg.resolution)
        & $setEnv "${pfx}_DEVICE_TYPE" ([string]$cfg.deviceType)
        & $setEnv "${pfx}_DATA_DIR" $stageDataDir
        & $setEnv "${pfx}_CACHE_DIR" $workCacheDir
        & $setEnv "${pfx}_CONTROLS" 'mnk'
        & $setEnv "${pfx}_NO_MODS" '1'
        & $setEnv "${pfx}_MFG_UNLOCKER" '0'
        & $setEnv "${pfx}_NO_MFG_UNLOCKER" '1'
        & $setEnv "${pfx}_NVPROFILE" '0'
        & $setEnv "${pfx}_NZPROFILE" '0'
        & $setEnv "${pfx}_SUBRENDER_WORKERS" '8'
        if (Test-Path -LiteralPath $bindFile) { & $setEnv "${pfx}_MNK_BINDINGS" $bindFile }

        if ($RuntimeDir -and (Test-Path -LiteralPath $RuntimeDir)) {
            if (Test-Path -LiteralPath (Join-Path $RuntimeDir 'dlss')) { & $setEnv "${pfx}_DLSS_PATH" (Join-Path $RuntimeDir 'dlss') }
            if (Test-Path -LiteralPath (Join-Path $RuntimeDir 'fsr')) { & $setEnv "${pfx}_FSR_PATH" (Join-Path $RuntimeDir 'fsr') }
            if (Test-Path -LiteralPath (Join-Path $RuntimeDir 'streamline')) { & $setEnv "${pfx}_STREAMLINE_DIR" (Join-Path $RuntimeDir 'streamline') }
            if (Test-Path -LiteralPath (Join-Path $RuntimeDir 'SDL3.dll')) { & $setEnv "${pfx}_SDL_PATH" $RuntimeDir }
        }
    }

    # 3. Launch target process with unbuffered log pump
    try {
        $script:ActiveLogPump = New-Object FairBenchLogPump($psi, $passLogPath, $fullLogPath, $StallThresholdSec)
    } catch {
        $errMsg = "Process launch failed: $($_.Exception.Message)"
        $AttemptResult.status = 'SETUP_FAILED'
        $AttemptResult.reason = $errMsg
        Write-AtomicJson $AttemptResult $passStatusPath 4
        $attemptFailureKind = 'SETUP_FAILED'
        $attemptStopReason = $errMsg
        $attemptSetupFailed = $true
        return (& $makeOutcome $true $true)
    }

    $rootPid = $script:ActiveLogPump.ProcessId
    Write-Host "  Launched PID=$rootPid ($exeStem)"
    # Publish the benched root pid for the memory watchdog. This file is
    # the only way the watchdog finds its victim tree: it never kills by
    # process name alone, and the file is removed when the pass ends.
    try { Set-Content -LiteralPath (Join-Path $runDir 'memguard.pid') -Value $rootPid -Encoding ascii } catch { }

    # Connect/inject FairBench Director companion (per pass process); writes mode even if fallback.
    Disconnect-Director
    $script:DirectorPassTimeline = ''
    $script:DirectorReplayStarted = $false
    if (-not $NoDirector -and -not $script:DirectorUnsupported) {
        if (Connect-Director $rootPid) {
            $candTimeline = Join-Path $timelineRoot ("${passName}_spline.json")
            if (Test-Path -LiteralPath $candTimeline) {
                $script:DirectorPassTimeline = $candTimeline
                $script:DirectorTimelinePath = $candTimeline
                $script:DirectorTimelineSha = (Get-FileHash -LiteralPath $candTimeline -Algorithm SHA256).Hash
                $script:DirectorTimelineByPass[$passName] = [ordered]@{ path = $candTimeline; sha256 = $script:DirectorTimelineSha }
            } else {
                $script:DirectorMode = 'input_fallback'
                $script:DirectorReason = "timeline missing: $candTimeline"
                Disconnect-Director
            }
        }
    }
    $AttemptResult.directorMode = $script:DirectorMode
    $AttemptResult.directorReason = $script:DirectorReason
    Write-Host "  Director mode: $($script:DirectorMode) ($($script:DirectorReason))" -ForegroundColor Cyan

    # Start 1 Hz hardware telemetry collector
    $telScript = Join-Path $KitRoot 'collect_telemetry.ps1'
    $script:ActiveTelProc = Start-Process powershell -ArgumentList @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$telScript`"",
        '-Mode', 'Sample', '-TargetPid', $rootPid, '-ProcessName', $exeStem,
        '-OutCsv', "`"$hwCsvPath`"", '-StopFile', "`"$activeStopFile`""
    ) -WindowStyle Hidden -PassThru

    # Start PresentMon ETW capture on process. Close any FairBench ETW
    # session an interrupted earlier run left behind first (ours only:
    # FairBench_Pass<N>, plus --stop_existing_session below), and drop
    # this pass's own stale output files in the run directory.
    if ($pmAvailable -and ($hasEtwRights -or -not $AllowNoEtw)) {
        foreach ($stoppedSession in @(Clear-OrphanEtw)) { $script:StaleEtwStopped.Add($stoppedSession) }
        $pmMaxTime = $WorldTimeoutSec + $DurationSec + 30
        try {
            $pmStartUtc = [DateTime]::UtcNow
            $script:ActivePmProc = Start-Process -FilePath $pmPath -ArgumentList @(
                '--process_id', $rootPid,
                '--timed', $pmMaxTime,
                '--terminate_after_timed',
                '--terminate_on_proc_exit',
                '--no_console_stats',
                '--output_file', "`"$pmCsvPath`"",
                '--session_name', "FairBench_Pass${passIdx}",
                '--stop_existing_session'
            ) -WindowStyle Hidden -PassThru -RedirectStandardError $pmErrPath
        } catch {
            if (-not $AllowNoEtw) {
                $errMsg = "PresentMon attachment failed: $($_.Exception.Message)"
                $AttemptResult.status = 'SETUP_FAILED'
                $AttemptResult.reason = $errMsg
                Write-AtomicJson $AttemptResult $passStatusPath 4
                $attemptFailureKind = 'SETUP_FAILED'
                $attemptStopReason = $errMsg
                $attemptSetupFailed = $true
                return (& $makeOutcome $true $true)
            }
        }
    }

    # 4. Monitor pass: fail-fast on crash or >15s hang/present stall
    $worldReachedAt = $null
    $lastPresentBytes = 0L
    $lastActivityUtc = [DateTime]::UtcNow
    $lastTitleFps = -1.0
    $lastTelemetryFps = -1
    $lastTelemetryVram = -1
    $winProc = $null
    $nextEnterUtc = ([DateTime]::UtcNow).AddSeconds(12)
    $nextFocusLogUtc = [DateTime]::MinValue
    $menuFallbackKeys = @([byte]0x0D, [byte]0x20)
    $menuFallbackIndex = 0
    $nextMenuDismissSec = 10.0
    $menuDismissIndex = 0
    $wDown = $false
    $nextMoveNudge = 0.0
    $passAborted = $false
    $passCompletedMeasurement = $false
    $completedElapsedSec = 0.0
    $nextParityCheckUtc = [DateTime]::UtcNow.AddSeconds(2)
    $cityPanState = 0
    $nextFocusRetryUtc = [DateTime]::UtcNow
    $nextMemGuardCheckUtc = [DateTime]::UtcNow.AddSeconds(5)

    while ($true) {
        Start-Sleep -Milliseconds 500
        $nowUtc = [DateTime]::UtcNow
        $elapsedSec = ($nowUtc - $passStartUtc).TotalSeconds

        # A0. Memory watchdog stopped the benched build? Checked first,
        # before the crash path: the watchdog writes its marker before
        # killing, so an OOM exit is never misread as a plain crash.
        # This is the pass result; no retry and no switch search follows.
        $oomMarkerNow = Read-OomMarker
        if ($oomMarkerNow) {
            $script:OomMarkerText = $oomMarkerNow
            $oomSingleLine = ($oomMarkerNow -replace '\r?\n', ' | ')
            $oomWhy = "Memory watchdog stopped the benched build in $passName (out of memory): $oomSingleLine"
            Write-Host "  OUT_OF_MEMORY: $oomWhy" -ForegroundColor Red
            $AttemptResult.status = 'OUT_OF_MEMORY'
            $AttemptResult.elapsedSec = [math]::Round($elapsedSec, 2)
            $AttemptResult.reason = $oomWhy
            $AttemptResult.reachedWorld = [bool]$worldReachedAt
            $AttemptResult.oom = $oomSingleLine
            Write-AtomicJson $AttemptResult $passStatusPath 4
            $attemptFailureKind = 'out_of_memory'
            $attemptStopReason = $oomWhy
            $passAborted = $true
            break
        }

        # A. Process crashed / exited early?
        if ($script:ActiveLogPump.HasExited) {
            $ec = $script:ActiveLogPump.ExitCode
            $ecHex = ('0x{0:X8}' -f ($ec -band 0xFFFFFFFF))
            if ($ec -eq 0 -and $worldReachedAt -and (($nowUtc - $worldReachedAt).TotalSeconds -ge $DurationSec)) {
                # Clean title exit at/after the measurement boundary: the
                # measurement window is complete, so this is not a crash.
                # (Observed pass3: title logs window-closed/suspends and
                # exits 0 right as the in-world duration elapses.)
                $inWorldDoneSec = ($nowUtc - $worldReachedAt).TotalSeconds
                Write-Host ("  Pass $passIdx ($passName) measurement completed ({0:N1}s in world; title exited cleanly at boundary)" -f $inWorldDoneSec) -ForegroundColor Green
                $passCompletedMeasurement = $true
                $completedElapsedSec = $elapsedSec
                $AttemptResult.exitCode = $ec
                $AttemptResult.exitCodeHex = $ecHex
                break
            }
            $msg = "Process exited unexpectedly during $passName with code $ec ($ecHex) after $([math]::Round($elapsedSec,1))s"
            Write-Host "  CRASHED: $msg" -ForegroundColor Red
            $AttemptResult.status = 'CRASHED'
            $AttemptResult.exitCode = $ec
            $AttemptResult.exitCodeHex = $ecHex
            $AttemptResult.elapsedSec = [math]::Round($elapsedSec, 2)
            $AttemptResult.reason = $msg
            $AttemptResult.reachedWorld = [bool]$worldReachedAt
            Write-AtomicJson $AttemptResult $passStatusPath 4
            $attemptFailureKind = 'CRASHED'
            $attemptStopReason = $msg
            $passAborted = $true
            break
        }

        # B. Activity heartbeat checks (log output, PresentMon CSV growth, window title fps)
        $logActUtc = [DateTime]::FromFileTimeUtc(0)
        try { $logActUtc = New-Object DateTime($script:ActiveLogPump.LastOutputUtcTicks, [DateTimeKind]::Utc) } catch { }
        if ($logActUtc -gt $lastActivityUtc) { $lastActivityUtc = $logActUtc }

        if (Test-Path -LiteralPath $pmCsvPath) {
            try {
                $len = (Get-Item -LiteralPath $pmCsvPath).Length
                if ($len -gt $lastPresentBytes) {
                    $lastPresentBytes = $len
                    $lastActivityUtc = $nowUtc
                }
            } catch { }
        }

        $winProc = Resolve-GameWindowProc $rootPid
        $fps, $draws, $title = Get-WindowTitleMetrics $winProc
        $logFps = $script:ActiveLogPump.LatestFps
        $logDraws = $script:ActiveLogPump.LatestDraws
        $logVram = $script:ActiveLogPump.LatestVramMb
        if ($logFps -gt 0) { $fps = $logFps }
        if ($logDraws -gt $draws) { $draws = $logDraws }
        if ($fps -gt 0 -and $fps -ne $lastTitleFps) {
            $lastTitleFps = $fps
            $lastActivityUtc = $nowUtc
        }
        if ($logFps -gt 0 -and ($logFps -ne $lastTelemetryFps -or $logVram -ne $lastTelemetryVram)) {
            $lastTelemetryFps = $logFps
            $lastTelemetryVram = $logVram
            if ($logVram -gt 0) { Write-Host ("  Telemetry fps={0} vram={1} MB" -f $logFps, $logVram) }
            else { Write-Host ("  Telemetry fps={0}" -f $logFps) }
        }

        # Check fatal DXGI device removal or >15s hang/stall
        $silentSec = ($nowUtc - $lastActivityUtc).TotalSeconds
        if ($script:ActiveLogPump.FenceStallHit -or $silentSec -gt $StallThresholdSec) {
            $why = if ($script:ActiveLogPump.FenceStallHit) {
                "Fatal GPU/fence stall detected: $($script:ActiveLogPump.FenceStallLine)"
            } else {
                "Hang / Present stall watchdog triggered: no frames/presents or log heartbeats for $([math]::Round($silentSec,1))s (> ${StallThresholdSec}s)"
            }
            Write-Host "  HUNG_TIMEOUT: $why" -ForegroundColor Red
            $AttemptResult.status = 'HUNG_TIMEOUT'
            $AttemptResult.elapsedSec = [math]::Round($elapsedSec, 2)
            $AttemptResult.reason = $why
            $AttemptResult.reachedWorld = [bool]$worldReachedAt
            Write-AtomicJson $AttemptResult $passStatusPath 4
            $attemptFailureKind = 'HUNG_TIMEOUT'
            $attemptStopReason = $why
            $passAborted = $true
            break
        }

        # C. World entry & measurement window
        if (-not $worldReachedAt) {
            if ($draws -ge 200) {
                $worldReachedAt = $nowUtc
                # Ranking FPS excludes pre-world (menu/loading) frames: the
                # PresentMon window starts at world entry (TimeInMs base is
                # the capture start recorded just before PresentMon began).
                $measureStartMs = if ($pmStartUtc) { [math]::Max(0.0, ($worldReachedAt - $pmStartUtc).TotalMilliseconds) } else { 0.0 }
                $AttemptResult.reachedWorld = $true
                Write-Host ("  In world after {0:N1}s (draws={1}, fps={2})" -f $elapsedSec, $draws, $fps) -ForegroundColor Green
                if ($script:DirectorMode -eq 'director' -and $script:DirectorPassTimeline) {
                    $replayResp = Send-DirectorCommand @{ cmd = 'replay'; timeline = $script:DirectorPassTimeline; duration = [double]$DurationSec }
                    if ($replayResp -and $replayResp.ok) {
                        $script:DirectorReplayStarted = $true
                        $AttemptResult.directorMode = 'director'
                        Write-Host "  Director replay started (Catmull-Rom, seeded 1337): $($script:DirectorPassTimeline)" -ForegroundColor Green
                    } else {
                        $script:DirectorMode = 'input_fallback'
                        $script:DirectorReason = if ($replayResp -and $replayResp.reason) { [string]$replayResp.reason } else { 'director replay rejected' }
                        $AttemptResult.directorMode = 'input_fallback'
                        $AttemptResult.directorReason = $script:DirectorReason
                        Disconnect-Director
                        Write-Host "  Director replay unavailable ($($script:DirectorReason)); falling back to input path" -ForegroundColor Yellow
                    }
                }
            } elseif ($elapsedSec -ge $WorldTimeoutSec) {
                $why = "World load timeout exceeded (${WorldTimeoutSec}s)"
                Write-Host "  HUNG_TIMEOUT: $why" -ForegroundColor Red
                $AttemptResult.status = 'HUNG_TIMEOUT'
                $AttemptResult.elapsedSec = [math]::Round($elapsedSec, 2)
                $AttemptResult.reason = $why
                Write-AtomicJson $AttemptResult $passStatusPath 4
                $attemptFailureKind = 'HUNG_TIMEOUT'
                $attemptStopReason = $why
                $passAborted = $true
                break
            } elseif (-not $NoInput -and $effectiveMenuDismiss.Count -gt 0 -and $menuDismissIndex -lt $effectiveMenuDismiss.Count -and $elapsedSec -ge $nextMenuDismissSec -and $draws -ge 0 -and $draws -lt 50) {
                $dismissKey = [string]$effectiveMenuDismiss[$menuDismissIndex]
                $dismissVk = ConvertTo-VirtualKey $dismissKey
                if ($dismissVk -lt 0) {
                    Write-Host "  Menu dismiss: ignoring unknown key '$dismissKey'" -ForegroundColor Yellow
                    $menuDismissIndex++
                    $nextMenuDismissSec = $elapsedSec + 1
                } elseif (Focus-Window $winProc) {
                    Send-KeyTap ([byte]$dismissVk) 120
                    Write-Host ("  Menu dismiss: sent {0} (vk=0x{1:X2}) [{2}/{3}]" -f $dismissKey, [int]$dismissVk, ($menuDismissIndex + 1), $effectiveMenuDismiss.Count) -ForegroundColor DarkGray
                    $menuDismissIndex++
                    $nextMenuDismissSec = $elapsedSec + 3
                } else {
                    $nextMenuDismissSec = $elapsedSec + 2
                }
            } elseif (-not $NoInput -and $nowUtc -ge $nextEnterUtc -and $draws -ge 0 -and $draws -lt 50) {
                # Built-in menu entry rotates Enter and Space: builds run with the bench
                # bindings file confirm on Enter (A=Enter), while builds on their own
                # default keybinds confirm on Space (keycaps menu state A=Space).
                $entryVk = $menuFallbackKeys[$menuFallbackIndex % $menuFallbackKeys.Count]
                if (Focus-Window $winProc) {
                    Send-KeyTap $entryVk 120
                    Write-Host ("  Menu entry: sent vk=0x{0:X2}" -f [int]$entryVk) -ForegroundColor DarkGray
                } elseif ($nowUtc -ge $nextFocusLogUtc) {
                    $nextFocusLogUtc = $nowUtc.AddSeconds(10)
                    $fgH = [FairBenchWin]::GetForegroundWindow()
                    $fgP = [uint32]0
                    [void][FairBenchWin]::GetWindowThreadProcessId($fgH, [ref]$fgP)
                    $fgTitle = New-Object System.Text.StringBuilder 256
                    [void][FairBenchWin]::GetWindowText($fgH, $fgTitle, 256)
                    $fgClass = New-Object System.Text.StringBuilder 256
                    [void][FairBenchWin]::GetClassName($fgH, $fgClass, 256)
                    $gameH = [IntPtr]::Zero
                    try { if ($winProc) { $winProc.Refresh(); $gameH = $winProc.MainWindowHandle } } catch { }
                    Write-Host ("  Menu entry: focus wait (game hwnd=0x{0:X} pid={1}; fg hwnd=0x{2:X} pid={3} class='{4}' title='{5}'; draws={6})" -f [int64]$gameH, [int]$winProc.Id, [int64]$fgH, [int]$fgP, $fgClass.ToString(), $fgTitle.ToString(), $draws) -ForegroundColor DarkYellow
                }
                $menuFallbackIndex++
                $nextEnterUtc = $nowUtc.AddSeconds(8)
            }
        } else {
            $inWorldSec = ($nowUtc - $worldReachedAt).TotalSeconds
            if ($inWorldSec -ge $DurationSec) {
                Write-Host ("  Pass $passIdx ($passName) measurement completed ({0:N1}s in world)" -f $inWorldSec) -ForegroundColor Green
                $passCompletedMeasurement = $true
                $completedElapsedSec = $elapsedSec
                break
            }
            if (-not $NoInput -and $script:DirectorMode -ne 'director') {
                # Focus lease during measurement (owner decision 2026-12-18):
                # hold foreground for the whole in-world window so the
                # PresentMon display/present ratio stays valid (unfocused
                # display timing skews it: observed pass2 ratio 1.1621
                # unfocused vs ~1.000 focused). Focus-Window early-returns
                # when already foreground; menu/load phases outside this
                # branch only tap every 8s. Retry-throttled on failure.
                $inputDue = ($nowUtc -ge $nextFocusRetryUtc)
                if ($inputDue -and $nowUtc -ge $nextFocusRetryUtc) {
                if (Focus-Window $winProc) {
                    if ($passIdx -eq 3) {
                        # Deterministic pass3_city traversal: forward sidewalk sprint/throttle + fixed camera pan pulses.
                        Send-KeyDown 0x57
                        if ($CityTraversal -in @('sprint_pan', 'sprint')) { Send-KeyDown 0x10 } else { Send-KeyUp 0x10 }
                        if ($CityTraversal -in @('sprint_pan', 'throttle_pan')) {
                            $panPhase = $inWorldSec % 10.0
                            if ($panPhase -ge 3.0 -and $panPhase -lt 5.0) {
                                if ($cityPanState -eq 0) { Send-MouseMoveRel 180 0; $cityPanState = 1 }
                            } elseif ($cityPanState -eq 1) {
                                Send-MouseMoveRel -180 0; $cityPanState = 0
                            }
                        }
                    } elseif ($passIdx -eq 0 -and $inWorldSec -lt 45) {
                        if ($inWorldSec -ge $nextMoveNudge) {
                            Send-KeyTap 0x53 1500
                            $nextMoveNudge = $inWorldSec + 15
                        }
                    } else {
                        $cyc = $inWorldSec % 30
                        if ($cyc -lt 20 -and -not $wDown) { Send-KeyDown 0x57; $wDown = $true }
                        elseif ($cyc -ge 20 -and $wDown) { Send-KeyUp 0x57; $wDown = $false }
                        if ($inWorldSec -ge $nextMoveNudge) {
                            Send-KeyTap 0x4C 180
                            $nextMoveNudge = $inWorldSec + 5
                        }
                    }
                } else {
                    $nextFocusRetryUtc = $nowUtc.AddSeconds(2)
                    if ($passIdx -eq 3) { Send-KeyUp 0x57; Send-KeyUp 0x10 }
                    elseif ($wDown) { Send-KeyUp 0x57; $wDown = $false }
                }
                }
            }
        }

        # D. Early console parity probe: report-only warning on readback mismatch/downscale
        if (-not $passAborted -and $nowUtc -ge $nextParityCheckUtc) {
            $nextParityCheckUtc = $nowUtc.AddSeconds(2)
            try {
                if (Test-Path -LiteralPath $passLogPath) {
                    $probeText = [IO.File]::ReadAllText($passLogPath)
                    if ($probeText.EndsWith("`n") -and [regex]::IsMatch($probeText, '(?m)readback #\d+:')) {
                        $probeParity = Test-ConsoleParity $probeText
                        if (-not $probeParity.held -and -not $AttemptResult.parityWarned) {
                            Write-Host ("  PARITY_WARN: console parity mismatch during {0}; continuing (report-only) [{1}]" -f $passName, (Format-ParityMismatch $probeParity)) -ForegroundColor Yellow
                            $AttemptResult.consoleValuesHeld = $false
                            $AttemptResult.parityWarned = $true
                            $AttemptResult.parityMismatch = $true
                        }
                    }
                }
            } catch { }
        }

        # E. Memory watchdog heartbeat: restart once if it died, else fail
        # closed. A bench without its watchdog must not keep measuring.
        if (-not $passAborted -and $nowUtc -ge $nextMemGuardCheckUtc) {
            $nextMemGuardCheckUtc = $nowUtc.AddSeconds(5)
            $guardDead = ($script:MemGuardProc -and $script:MemGuardProc.HasExited) -or (-not (Test-MemGuardAlive))
            if ($guardDead) {
                Write-Host "  MEMGUARD_WARN: watchdog heartbeat lost during $passName; restarting it" -ForegroundColor Yellow
                try {
                    Start-MemGuard
                } catch {
                    $guardWhy = "Memory watchdog failed during ${passName}: $($_.Exception.Message)"
                    Write-Host "  SETUP_FAILED: $guardWhy" -ForegroundColor Red
                    $AttemptResult.status = 'SETUP_FAILED'
                    $AttemptResult.elapsedSec = [math]::Round($elapsedSec, 2)
                    $AttemptResult.reason = $guardWhy
                    $AttemptResult.reachedWorld = [bool]$worldReachedAt
                    Write-AtomicJson $AttemptResult $passStatusPath 4
                    $attemptFailureKind = 'SETUP_FAILED'
                    $attemptStopReason = $guardWhy
                    $passAborted = $true
                    break
                }
            }
        }
    }

    # The benched build is stopped now; unpublish its pid so the watchdog
    # has no victim tree between passes.
    Remove-Item -LiteralPath (Join-Path $runDir 'memguard.pid') -Force -ErrorAction SilentlyContinue

    # Release all injected keys/buttons immediately when leaving the monitor loop
    try { [void](Release-AllHeldInput) } catch { }
    $wDown = $false

    # Clean per-pass stop of game, PresentMon, telemetry sampler, and log pump
    try { if ($activeStopFile) { New-Item -ItemType File -Force -Path $activeStopFile | Out-Null } } catch { }
    if ($script:ActiveLogPump) {
        $script:ActiveLogPump.KillTree()
        $null = $script:ActiveLogPump.WaitForExit(5000)
        $script:ActiveLogPump.FlushAndClose()
        $script:ActiveLogPump.Dispose()
        $script:ActiveLogPump = $null
    }
    Get-Process -Name $exeStem -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    if ($script:ActivePmProc) {
        if (-not $script:ActivePmProc.HasExited) { [void]$script:ActivePmProc.WaitForExit(5000) }
        if (-not $script:ActivePmProc.HasExited) { Stop-Process -Id $script:ActivePmProc.Id -Force -ErrorAction SilentlyContinue }
        $script:ActivePmProc = $null
    }
    if ($script:ActiveTelProc) {
        if (-not $script:ActiveTelProc.HasExited) { [void]$script:ActiveTelProc.WaitForExit(4000) }
        if (-not $script:ActiveTelProc.HasExited) { Stop-Process -Id $script:ActiveTelProc.Id -Force -ErrorAction SilentlyContinue }
        $script:ActiveTelProc = $null
    }
    foreach ($stoppedSession in @(Clear-OrphanEtw)) { $script:StaleEtwStopped.Add($stoppedSession) }

    # Compute PresentMon + HW metrics for this pass.
    # Ranking FPS only counts the in-world measurement window. When the world
    # was never reached (crash/hang before world entry), exclude all frame
    # times from ranking (sentinel) while keeping raw PresentMon row counts
    # for the gates; raw tokens/loads stay recorded as excludedWindowRows.
    $metricsStartMs = if ($worldReachedAt) { $measureStartMs } else { 1e15 }
    try {
        # Named arguments, not an array splat: an array splat binds
        # positionally, so '-Mode' landed on the Mode parameter itself
        # and this call always threw (caught and swallowed), leaving
        # the in-world window to the full-pass regeneration in finally.
        & $telScript -Mode Metrics -PresentMonCsv $pmCsvPath -HwCsv $hwCsvPath -OutJson $metricsPath -PassName $passName -MeasureStartMs $metricsStartMs
    } catch { }

    # Parity gate: a pass only counts as COMPLETED when consoleValuesHeld=true; otherwise cancel run.
    if ($passCompletedMeasurement -and -not $passAborted) {
        $finalPassParity = $null
        try {
            $pLogTxt = if (Test-Path -LiteralPath $passLogPath) { [IO.File]::ReadAllText($passLogPath) } else { '' }
            $finalPassParity = Test-ConsoleParity $pLogTxt
        } catch { $finalPassParity = $null }
        if ($finalPassParity) {
            $AttemptResult.logCutFindings = @($finalPassParity.findings | Where-Object { $_.kind -eq 'shortcut_or_override' })
        }
        if ($finalPassParity -and $finalPassParity.held) {
            $AttemptResult.status = 'COMPLETED'
            $AttemptResult.consoleValuesHeld = $true
            $AttemptResult.elapsedSec = [math]::Round($completedElapsedSec, 2)
            $AttemptResult.reason = 'completed'
            Write-AtomicJson $AttemptResult $passStatusPath 4
        } elseif ($finalPassParity -and $finalPassParity.noReadback) {
            Write-Host "  PARITY_UNVERIFIED: no_readback; continuing pass" -ForegroundColor Yellow
            $AttemptResult.status = 'COMPLETED'
            $AttemptResult.consoleValuesHeld = $false
            $AttemptResult.parityUnverified = $true
            $AttemptResult.elapsedSec = [math]::Round($completedElapsedSec, 2)
            $AttemptResult.reason = 'completed (parity unverified: no_readback)'
            Write-AtomicJson $AttemptResult $passStatusPath 4
        } else {
            $why = "Console parity check mismatch at $passName; continuing (report-only)"
            Write-Host ("  PARITY_WARN: {0} [{1}]" -f $why, (Format-ParityMismatch $finalPassParity)) -ForegroundColor Yellow
            $AttemptResult.status = 'COMPLETED'
            $AttemptResult.consoleValuesHeld = $false
            $AttemptResult.parityMismatch = $true
            $AttemptResult.elapsedSec = [math]::Round($completedElapsedSec, 2)
            $AttemptResult.reason = 'completed (parity mismatch: consoleValuesHeld=false)'
            Write-AtomicJson $AttemptResult $passStatusPath 4
        }
    }
    return (& $makeOutcome $passAborted $attemptSetupFailed)
}

function Resolve-BuildInfoFile([string]$exeFull, [string]$buildName) {
    # Locate the build-info manifest for this build. A re-run name such as
    # vodka-ss-2 (or vodka-sx-055) strips back to the base build name, so its
    # results zip still carries build-info.json. Returns the path or $null.
    $dirs = New-Object System.Collections.Generic.List[string]
    $exeDir = Split-Path -Parent $exeFull
    $dirs.Add($exeDir)
    $dirs.Add((Split-Path -Parent $exeDir))
    $candidateNames = New-Object System.Collections.Generic.List[string]
    foreach ($name in @($buildName, (($buildName -replace '-(ss|sx)(-[^-]+)?$', '') -replace '-series-[sx]$', ''))) {
        if ($name -and $name -notin $candidateNames) { $candidateNames.Add($name) }
    }
    foreach ($d in $dirs) {
        if (-not $d) { continue }
        foreach ($name in $candidateNames) {
            $p = Join-Path $d "build-info\$name.json"
            if (Test-Path -LiteralPath $p) { return $p }
        }
    }
    foreach ($d in $dirs) {
        if (-not $d) { continue }
        $biDir = Join-Path $d 'build-info'
        if (Test-Path -LiteralPath $biDir) {
            foreach ($f in Get-ChildItem -LiteralPath $biDir -Filter '*.json' -ErrorAction SilentlyContinue) {
                try {
                    $j = Get-Content -LiteralPath $f.FullName -Raw | ConvertFrom-Json
                    if ($j.runExe -and (Split-Path -Leaf $exeFull) -ieq (Split-Path -Leaf "$($j.runExe)")) { return $f.FullName }
                } catch { }
            }
        }
    }
    return $null
}

function Copy-BuildInfoToStage([string]$StageDir, [string]$BuildInfoPath, $BuildInfoHint) {
    # Puts the source build-info manifest into a result stage directory as
    # build-info.json. A re-run name resolves through Resolve-BuildInfoFile,
    # so the copy lands for vodka-ss-2 style runs too.
    if (-not $StageDir) { return $false }
    New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
    if ($BuildInfoPath -and (Test-Path -LiteralPath $BuildInfoPath)) {
        Copy-Item -LiteralPath $BuildInfoPath -Destination (Join-Path $StageDir 'build-info.json') -Force
        return $true
    }
    if ($BuildInfoHint) {
        ($BuildInfoHint | ConvertTo-Json -Depth 6) | Set-Content -LiteralPath (Join-Path $StageDir 'build-info.json') -Encoding utf8
        return $true
    }
    return $false
}

# Memory watchdog state (scripts\memguard.ps1, thresholds in fair\memory.json).
$script:MemGuardProc = $null
$script:MemGuardStateDir = ''
$script:OomMarkerText = $null
function Test-MemGuardAlive {
    if (-not $script:MemGuardStateDir) { return $false }
    $aliveFile = Join-Path $script:MemGuardStateDir 'memguard.alive'
    if (-not (Test-Path -LiteralPath $aliveFile)) { return $false }
    try { return (((Get-Date) - (Get-Item -LiteralPath $aliveFile).LastWriteTime).TotalSeconds -lt 10) } catch { return $false }
}
function Start-MemGuard {
    if (Test-MemGuardAlive) { return }
    if ($script:MemGuardProc -and -not $script:MemGuardProc.HasExited) {
        try { Stop-Process -Id $script:MemGuardProc.Id -Force -ErrorAction SilentlyContinue } catch { }
        $script:MemGuardProc = $null
    }
    $guardScript = Join-Path $KitRoot 'scripts\memguard.ps1'
    if (-not (Test-Path -LiteralPath $guardScript)) {
        throw "The memory watchdog did not start, so the bench stops here: $guardScript is missing, and without it a build can freeze the PC."
    }
    $guardArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', "`"$guardScript`"",
        '-ParentPid', $PID, '-StateDir', "`"$script:MemGuardStateDir`"",
        '-PidFile', "`"$(Join-Path $script:MemGuardStateDir 'memguard.pid')`"",
        '-TargetName', $exeStem,
        '-LogFile', "`"$(Join-Path $script:MemGuardStateDir 'memguard.log')`"")
    $script:MemGuardProc = Start-Process powershell -ArgumentList $guardArgs -WindowStyle Hidden -PassThru
    for ($i = 0; $i -lt 40 -and -not (Test-MemGuardAlive); $i++) { Start-Sleep -Milliseconds 500 }
    if (-not (Test-MemGuardAlive)) {
        throw "The memory watchdog did not start, so the bench stops here: without it a build can freeze the PC. No heartbeat appeared in $($script:MemGuardStateDir) within 20 s."
    }
    Write-Host "  memory watchdog running (pid $($script:MemGuardProc.Id))"
}
function Stop-MemGuard {
    if (-not $script:MemGuardStateDir) { return }
    try { New-Item -ItemType File -Force -Path (Join-Path $script:MemGuardStateDir 'memguard.quit') | Out-Null } catch { }
    if ($script:MemGuardProc) {
        try {
            if (-not $script:MemGuardProc.HasExited) { [void]$script:MemGuardProc.WaitForExit(3000) }
            if (-not $script:MemGuardProc.HasExited) { Stop-Process -Id $script:MemGuardProc.Id -Force -ErrorAction SilentlyContinue }
        } catch { }
        $script:MemGuardProc = $null
    }
    foreach ($transient in @('memguard.alive', 'memguard.quit', 'memguard.pid')) {
        Remove-Item -LiteralPath (Join-Path $script:MemGuardStateDir $transient) -Force -ErrorAction SilentlyContinue
    }
}
function Read-OomMarker {
    if (-not $script:MemGuardStateDir) { return $null }
    $markerFile = Join-Path $script:MemGuardStateDir 'memguard_oom.txt'
    if (-not (Test-Path -LiteralPath $markerFile)) { return $null }
    try {
        $text = [IO.File]::ReadAllText($markerFile).Trim()
        if ($text) { return $text }
    } catch { }
    return $null
}

function Get-SiblingBuildInfo([string]$exeFull, [string]$buildName) {
    $path = Resolve-BuildInfoFile $exeFull $buildName
    if ($path) {
        try { return (Get-Content -LiteralPath $path -Raw | ConvertFrom-Json) } catch { }
    }
    return $null
}

function Get-DetectedFamily([string]$exeFull, $buildInfoHint = $null) {
    if ($buildInfoHint -and $buildInfoHint.family -in @('larp', 'victory')) { return [string]$buildInfoHint.family }
    $leaf = (Split-Path -Leaf $exeFull).ToLowerInvariant()
    if ($leaf -match 'victory|vertex|qfv') { return 'victory' }
    if ($leaf -match 'larp|mothercore|kaixabank|bogdy|dagorhir|clancy|oreo|aura|xcl|darner|funk') { return 'larp' }
    try {
        $bytes = [IO.File]::ReadAllBytes($exeFull)
        $len = [math]::Min($bytes.Length, 8MB)
        $txt = [Text.Encoding]::ASCII.GetString($bytes, 0, $len)
        $vHits = [regex]::Matches($txt, 'VICTORY_[A-Z]').Count
        $lHits = [regex]::Matches($txt, '(LARP|MOTHERCORE|OREO|AURA|XCL|DAGORHIR)_[A-Z]').Count
        if ($vHits -gt $lHits -and $vHits -gt 0) { return 'victory' }
    } catch { }
    return 'larp'
}

function Get-DetectedPrefix([string]$exeFull, [string]$fam, $buildInfoHint = $null) {
    if ($buildInfoHint) {
        if ("$($buildInfoHint.envPrefix)") { return (("$($buildInfoHint.envPrefix)") -replace '[^A-Za-z0-9_]', '_').ToUpperInvariant() }
        foreach ($pfx in @($buildInfoHint.prefixes)) {
            if ("$pfx") { return (("$pfx") -replace '[^A-Za-z0-9_]', '_').ToUpperInvariant() }
        }
    }
    $leaf = [IO.Path]::GetFileNameWithoutExtension($exeFull).ToUpperInvariant()
    if ($leaf -match 'MOTHERCORE') { return 'MOTHERCORE' }
    if ($leaf -match 'VICTYX') { return 'VICTYX' }
    if ($leaf -match 'VICTORY|QFV') { return 'VICTORY' }
    if ($leaf -match 'OREO') { return 'OREO' }
    if ($leaf -match 'AURA') { return 'AURA' }
    if ($leaf -match 'XCL') { return 'XCL' }
    if ($leaf -match 'KAIXA') { return 'KAIXABANK' }
    if ($leaf -match 'CLANCY') { return 'CLANCY' }
    if ($leaf -match 'FUNK') { return 'FUNK_LARP' }
    if ($leaf -match 'LARP') { return 'LARP' }
    if ($fam -eq 'victory') { return 'VICTORY' }
    return 'LARP'
}

function Get-PlayScriptAllowlist([string]$playPath) {
    $allow = New-Object System.Collections.Generic.HashSet[string]([StringComparer]::OrdinalIgnoreCase)
    if (-not $playPath -or -not (Test-Path -LiteralPath $playPath)) { return $allow }
    $txt = Get-Content -LiteralPath $playPath -Raw
    foreach ($m in [regex]::Matches($txt, 'env:([A-Za-z0-9_]+)\s*=')) { [void]$allow.Add($m.Groups[1].Value) }
    foreach ($m in [regex]::Matches($txt, 'Set-BuildEnv\s+([A-Za-z0-9_]+)')) { [void]$allow.Add($m.Groups[1].Value) }
    return ,$allow
}

function Hash-DirectoryTree([string]$dirPath) {
    $entries = [ordered]@{}
    $aggSb = New-Object System.Text.StringBuilder
    $files = Get-ChildItem -LiteralPath $dirPath -Recurse -File | Sort-Object FullName
    foreach ($f in $files) {
        $rel = $f.FullName.Substring($dirPath.Length).TrimStart('\')
        $h = (Get-FileHash -LiteralPath $f.FullName -Algorithm SHA256).Hash
        $entries[$rel] = [ordered]@{ sha256 = $h; size = $f.Length; readOnly = $f.IsReadOnly }
        [void]$aggSb.AppendLine("$rel=$h")
    }
    $shaObj = [Security.Cryptography.SHA256]::Create()
    $treeHash = [BitConverter]::ToString($shaObj.ComputeHash([Text.Encoding]::UTF8.GetBytes($aggSb.ToString()))).Replace('-', '')
    $shaObj.Dispose()
    return [ordered]@{ treeSha256 = $treeHash; fileCount = $files.Count; files = $entries }
}

function Clear-ColdCaches([string]$exeStem, [string]$workCacheDir) {
    # Owner ruling 2026-12-19: clear ONLY the bench's own working cache directory
    # (cache\<build>_<profile> or -CacheDir). Never touch the system or vendor
    # shader caches (%LOCALAPPDATA%\D3DSCache, NVIDIA\DXCache, AMD\DxCache) or
    # other games' and other forks' cache folders; testers run this on their
    # own machines. -exeStem is kept for call-site/signature compatibility.
    $cleared = @()
    $skipped = 0
    $removed = 0
    if ($workCacheDir -and (Test-Path -LiteralPath $workCacheDir)) {
        foreach ($item in @(Get-ChildItem -LiteralPath $workCacheDir -Force -ErrorAction SilentlyContinue)) {
            try {
                if ($item.Attributes -band [IO.FileAttributes]::ReadOnly) { $item.IsReadOnly = $false }
                Remove-Item -LiteralPath $item.FullName -Recurse -Force -ErrorAction Stop
                $removed++
            } catch {
                $skipped++
            }
        }
        $cleared += $workCacheDir
    }
    return [ordered]@{
        clearedPaths       = @($cleared)
        skippedLockedCount = $skipped
        removedEntries     = $removed
        scope              = 'build working cache only'
    }
}

function Enable-PassSettingsStorageWrite([string]$stageDataDir) {
    $storage = Join-Path $stageDataDir '7952987A\storage\settings'
    try {
        New-Item -ItemType Directory -Force -Path $storage | Out-Null
        $items = @(Get-Item -LiteralPath $storage -Force -ErrorAction SilentlyContinue) + @(Get-ChildItem -LiteralPath $storage -Recurse -Force -ErrorAction SilentlyContinue)
        foreach ($it in $items) {
            if (-not $it) { continue }
            try { if ($it.Attributes -band [IO.FileAttributes]::ReadOnly) { $it.Attributes = $it.Attributes -band (-bnot [IO.FileAttributes]::ReadOnly) } } catch { }
            try { if ($it.PSObject.Properties['IsReadOnly'] -and $it.IsReadOnly) { $it.IsReadOnly = $false } } catch { }
        }
        $xmlPath = Join-Path $storage 'settings.xml'
        if (Test-Path -LiteralPath $xmlPath) {
            try { $fi = Get-Item -LiteralPath $xmlPath -Force; if ($fi.IsReadOnly) { $fi.IsReadOnly = $false } } catch { }
        }
        try { & icacls $storage /grant '*S-1-5-32-545:(OI)(CI)M' /T /C /Q 2>$null | Out-Null } catch { }
        try { & icacls $storage /grant "$($env:USERNAME):(OI)(CI)M" /T /C /Q 2>$null | Out-Null } catch { }
        Write-Host "  permissions: cleared read-only and granted modify on $storage" -ForegroundColor DarkGray
    } catch {
        Write-Host "  permissions warning: could not prepare $storage ($($_.Exception.Message))" -ForegroundColor Yellow
    }
}

function Get-KeyValuePairs($obj) {
    $pairs = @()
    if ($null -eq $obj) { return $pairs }
    if ($obj -is [System.Collections.IDictionary]) {
        foreach ($k in $obj.Keys) { $pairs += [pscustomobject]@{ Name = [string]$k; Value = $obj[$k] } }
    } else {
        foreach ($pr in $obj.PSObject.Properties) { $pairs += [pscustomobject]@{ Name = $pr.Name; Value = $pr.Value } }
    }
    return $pairs
}

function Format-ParityMismatch($parity) {
    $parts = @()
    if ($parity) {
        if ($parity.PSObject.Properties['wrong']) {
            foreach ($pr in @(Get-KeyValuePairs $parity.wrong)) {
                $text = "wrong {0} ({1})" -f $pr.Name, $pr.Value
                if ($parts -notcontains $text) { $parts += $text }
            }
        }
        foreach ($f in @($parity.findings)) {
            if ($f -and $f.PSObject.Properties['wrong']) {
                foreach ($pr in @(Get-KeyValuePairs $f.wrong)) {
                    $text = "wrong {0} ({1})" -f $pr.Name, $pr.Value
                    if ($parts -notcontains $text) { $parts += $text }
                }
            }
            if ($f -and $f.PSObject.Properties['missing']) {
                foreach ($pr in @(Get-KeyValuePairs $f.missing)) {
                    $text = "missing {0} ({1})" -f $pr.Name, $pr.Value
                    if ($parts -notcontains $text) { $parts += $text }
                }
            }
            if ($f -and $f.kind -eq 'shortcut_or_override') {
                $text = "override {0} ({1})" -f $f.what, $f.match
                if ($f.PSObject.Properties['averagePerFrame']) { $text += (" (average_per_frame={0}, readings={1})" -f $f.averagePerFrame, $f.readings) }
                if ($parts -notcontains $text) { $parts += $text }
            }
        }
        if ($parity.downscaleDetected) { $parts += 'downscaleDetected=true' }
        if ($parity.shaderReplacementDetected) { $parts += 'shaderReplacementDetected=true' }
        if ($parts.Count -eq 0) {
            foreach ($f in @($parity.findings)) {
                if ($f -and $f.detail) { $parts += [string]$f.detail } elseif ($f -and $f.kind) { $parts += [string]$f.kind }
            }
        }
    }
    if ($parts.Count -eq 0) { return 'consoleValuesHeld=false' }
    return ($parts -join '; ')
}

function Test-ConsoleParity([string]$logText) {
    $held = $true
    $findingsList = New-Object System.Collections.Generic.List[object]
    $wrong = New-Object System.Collections.Specialized.OrderedDictionary
    $rbCount = 0
    $noReadback = $false
    if (-not $logText) {
        $held = $false
        $noReadback = $true
        $findingsList.Add([pscustomobject]@{ kind = 'no_readback'; detail = 'No runtime log text; console parity unverified' })
    } else {
        $readbackMatches = [regex]::Matches($logText, '(?m)readback #(\d+):(.*)$')
        $rbCount = $readbackMatches.Count
        if ($rbCount -eq 0) {
            $held = $false
            $noReadback = $true
            $findingsList.Add([pscustomobject]@{ kind = 'no_readback'; detail = 'No readback lines emitted in logs; console parity unverified from runtime' })
        } else {
            $lastRb = $readbackMatches[$readbackMatches.Count - 1]
            $got = @{}
            foreach ($kv in ($lastRb.Groups[2].Value.Trim() -split ' ')) {
                $k, $v = $kv -split '=', 2
                if ($k) { $got[$k] = $v }
            }
            $missing = New-Object System.Collections.Specialized.OrderedDictionary
            foreach ($prop in $cfg.expect.PSObject.Properties) {
                if (-not $got.ContainsKey($prop.Name)) {
                    $missing[$prop.Name] = "expected $($prop.Value), missing from readback"
                } elseif ($got[$prop.Name] -ne [string]$prop.Value) {
                    $wrong[$prop.Name] = "want $($prop.Value), got $($got[$prop.Name])"
                }
            }
            if ($wrong.Count -gt 0 -or $missing.Count -gt 0) {
                $held = $false
                $findingsList.Add([pscustomobject]@{ kind = 'console_values_not_held'; wrong = $wrong; missing = $missing })
            }
        }
    }

    $downscaleDetected = $false
    $shaderReplacementDetected = $false
    if ($logText) {
        # Shortcut scan. The merged list is the profile config cuts plus
        # fair\cuts.json (loaded once in preflight, de-duplicated there).
        # A match is recorded as a shortcut_or_override finding in fair.json
        # and the pass result. As before, a generic cut alone does not flip
        # consoleValuesHeld: only the downscale and shader-replacement cuts
        # do, and G1 keeps its own counter rules in audit_gates.ps1.
        $allCuts = if ($script:AllCuts -and $script:AllCuts.Count) { $script:AllCuts } else { $cfg.cuts }
        foreach ($cut in $allCuts) {
            $m = [regex]::Match($logText, $cut.pattern, [Text.RegularExpressions.RegexOptions]::IgnoreCase)
            if (-not $m.Success) { continue }
            $snippet = $m.Value.Substring(0, [math]::Min(180, $m.Value.Length))
            if ($cut.what -eq 'draws dropped while their pipeline is missing') {
                # Averaged over every reading of the run, not one reading:
                # recorded only when the mean reaches 0.05 dropped per frame.
                $dropVals = @()
                foreach ($dm in [regex]::Matches($logText, 'dropped per frame:\s*([0-9.]+)\s+without a host pipeline', [Text.RegularExpressions.RegexOptions]::IgnoreCase)) {
                    $parsed = 0.0
                    if ([double]::TryParse($dm.Groups[1].Value, [Globalization.NumberStyles]::Float, $Inv, [ref]$parsed)) { $dropVals += $parsed }
                }
                $dropAvg = if ($dropVals.Count) { ($dropVals | Measure-Object -Average).Average } else { 0.0 }
                if ($dropAvg -ge 0.05) {
                    $findingsList.Add([pscustomobject]@{
                        kind = 'shortcut_or_override'; what = $cut.what; match = $snippet
                        averagePerFrame = [math]::Round($dropAvg, 2)
                        readingsDropping = @($dropVals | Where-Object { $_ -gt 0 }).Count
                        readings = $dropVals.Count
                    })
                }
                continue
            }
            $findingsList.Add([pscustomobject]@{ kind = 'shortcut_or_override'; what = $cut.what; match = $snippet })
            if ($cut.what -match 'downscale') { $downscaleDetected = $true; $held = $false }
            if ($cut.what -match 'shader replacement') { $shaderReplacementDetected = $true; $held = $false }
        }
    }
    $noReadback = [bool]($noReadback -and -not $downscaleDetected -and -not $shaderReplacementDetected)
    return [pscustomobject]@{
        held = [bool]$held
        noReadback = $noReadback
        wrong = $wrong
        readbackCount = $rbCount
        downscaleDetected = [bool]$downscaleDetected
        shaderReplacementDetected = [bool]$shaderReplacementDetected
        findings = @($findingsList.ToArray())
    }
}

function Write-AtomicJson([object]$obj, [string]$destPath, [int]$depth = 7) {
    $parent = Split-Path -Parent $destPath
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    if ($null -eq $obj) { $obj = New-Object System.Collections.Specialized.OrderedDictionary }
    $tmp = "$destPath.tmp"
    $json = $obj | ConvertTo-Json -Depth $depth
    if ($null -eq $json) { $json = '{}' }
    Set-Content -LiteralPath $tmp -Value $json -Encoding utf8 -ErrorAction Stop
    if (-not (Test-Path -LiteralPath $tmp)) { throw "Write-AtomicJson failed to create $tmp" }
    Move-Item -LiteralPath $tmp -Destination $destPath -Force -ErrorAction Stop
}

function Copy-AtomicFile([string]$src, [string]$dst) {
    $parent = Split-Path -Parent $dst
    if ($parent) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    $tmp = "$dst.tmp"
    Copy-Item -LiteralPath $src -Destination $tmp -Force
    Move-Item -LiteralPath $tmp -Destination $dst -Force
}

# ==============================================================================
# Pre-flight Validation & Manifest Setup
# ==============================================================================
if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { throw "Target exe not found: $ExePath" }
$ExePath = (Resolve-Path -LiteralPath $ExePath).Path
$exeDir = Split-Path -Parent $ExePath
$exeStem = [IO.Path]::GetFileNameWithoutExtension($ExePath)

if (-not (Test-Path -LiteralPath $GameExe -PathType Leaf)) { throw "Game exe not found: $GameExe" }
$GameExe = (Resolve-Path -LiteralPath $GameExe).Path

$cfgFile = Join-Path $KitRoot ("config\" + $(if ($Profile -eq 'series-s') { 'series_s.json' } else { 'series_x.json' }))
if (-not (Test-Path -LiteralPath $cfgFile)) { throw "Profile config missing: $cfgFile" }
$cfg = Get-Content -LiteralPath $cfgFile -Raw | ConvertFrom-Json

# Merged shortcut list: profile config cuts plus fair\cuts.json, de-duplicated
# by pattern and description. A missing or unreadable fair\cuts.json leaves
# the profile list untouched (standalone kit copies keep working).
$allCutsList = New-Object System.Collections.Generic.List[object]
$seenCuts = New-Object System.Collections.Generic.HashSet[string]
foreach ($cut in @($cfg.cuts)) {
    $cutKey = "$($cut.pattern)`n$($cut.what)"
    if ($seenCuts.Add($cutKey)) { $allCutsList.Add([pscustomobject]@{ pattern = [string]$cut.pattern; what = [string]$cut.what }) }
}
$fairCutsPath = Join-Path $KitRoot 'fair\cuts.json'
if (Test-Path -LiteralPath $fairCutsPath) {
    try {
        foreach ($cut in @((Get-Content -LiteralPath $fairCutsPath -Raw | ConvertFrom-Json).cuts)) {
            $cutKey = "$($cut.pattern)`n$($cut.what)"
            if ($seenCuts.Add($cutKey)) { $allCutsList.Add([pscustomobject]@{ pattern = [string]$cut.pattern; what = [string]$cut.what }) }
        }
    } catch { }
}
$script:AllCuts = $allCutsList.ToArray()

$buildInfoHint = $null
$buildInfoPath = $null
if (-not $BuildName) { $BuildName = $exeStem }
$buildInfoPath = Resolve-BuildInfoFile $ExePath $BuildName
$buildInfoHint = Get-SiblingBuildInfo $ExePath $BuildName
# Per-family build-info manifest: parity expectation overrides (owner 2026-12-19,
# e.g. clancy reports gamma on a different scale than series-s expects) and
# recorded manifest facts (pipeline hold mode, cold-load budget). Missing manifest
# leaves the profile config untouched.
$manifestHint = $null
if ($buildInfoHint) {
    $parityOverrides = Get-OptionalProperty $buildInfoHint @('parityExpectOverrides', 'parity_expect_overrides')
    if ($parityOverrides) {
        foreach ($pr in $parityOverrides.PSObject.Properties) {
            $cfg.expect | Add-Member -NotePropertyName $pr.Name -NotePropertyValue ([string]$pr.Value) -Force
        }
    }
    $manifestHint = [ordered]@{
        source                = 'build-info sibling manifest'
        pipelineHold          = [string](Get-OptionalProperty $buildInfoHint @('pipelineHold', 'pipeline_hold'))
        coldLoadBudgetSec     = Get-OptionalProperty $buildInfoHint @('coldLoadBudgetSec', 'cold_load_budget_sec')
        parityExpectOverrides = $parityOverrides
    }
}
$detectedFamily = if ($Family -ne 'auto') { $Family } else { Get-DetectedFamily $ExePath $buildInfoHint }
$detectedPrefixes = @()
if ($Prefixes -and @($Prefixes).Count -gt 0) { $detectedPrefixes = @(Normalize-PrefixList $Prefixes) }
if ($detectedPrefixes.Count -eq 0 -and $Prefix -and "$Prefix".Trim()) { $detectedPrefixes = @(Normalize-PrefixList @($Prefix)) }
if ($detectedPrefixes.Count -eq 0) { $detectedPrefixes = @(Get-DetectedPrefixes $ExePath $detectedFamily $buildInfoHint) }
if ($detectedPrefixes.Count -eq 0) {
    $fallbackPrefix = Get-DetectedPrefix $ExePath $detectedFamily $buildInfoHint
    if ($fallbackPrefix) { $detectedPrefixes = @($fallbackPrefix) }
}
$detectedPrefix = if ($detectedPrefixes.Count -gt 0) { $detectedPrefixes[0] } else { Get-DetectedPrefix $ExePath $detectedFamily $buildInfoHint }
$effectiveSettingsIni = if ($PSBoundParameters.ContainsKey('SettingsIni')) {
    ConvertTo-SettingBool $SettingsIni $true
} else {
    $biSettingsIni = Get-OptionalProperty $buildInfoHint @('settings_ini', 'settingsIni')
    if ($null -ne $biSettingsIni) { ConvertTo-SettingBool $biSettingsIni $true } else { $true }
}
$effectiveTitleArgs = @()
if ($PSBoundParameters.ContainsKey('TitleArgs')) {
    $effectiveTitleArgs = @(ConvertTo-StringList $TitleArgs)
} elseif ($buildInfoHint) {
    $biTitleArgs = Get-OptionalProperty $buildInfoHint @('title_args', 'titleArgs')
    if ($null -ne $biTitleArgs) {
        $effectiveTitleArgs = @(ConvertTo-StringList $biTitleArgs)
    } elseif (-not $NoLegacyFamilyDefaults -and "$($buildInfoHint.family)" -eq 'larp') {
        $effectiveTitleArgs = @('-skipToIIS')
    }
}
$effectiveLaunchArgs = @()
if ($PSBoundParameters.ContainsKey('LaunchArgs')) {
    $effectiveLaunchArgs = @(ConvertTo-StringList $LaunchArgs)
} elseif ($buildInfoHint) {
    $biLaunchArgs = Get-OptionalProperty $buildInfoHint @('launch_args', 'launchArgs')
    if ($null -ne $biLaunchArgs) { $effectiveLaunchArgs = @(ConvertTo-StringList $biLaunchArgs) }
}
$effectiveMenuDismiss = @()
if ($PSBoundParameters.ContainsKey('MenuDismiss')) {
    $effectiveMenuDismiss = @(ConvertTo-StringList $MenuDismiss)
} elseif ($buildInfoHint) {
    $biMenuDismiss = Get-OptionalProperty $buildInfoHint @('menu_dismiss', 'menuDismiss')
    if ($null -ne $biMenuDismiss) { $effectiveMenuDismiss = @(ConvertTo-StringList $biMenuDismiss) }
}
$safeBuild = ($BuildName -replace '[^A-Za-z0-9._-]', '_')

if (-not $CommitId -and $RepoPath -and (Test-Path -LiteralPath $RepoPath)) {
    try { $CommitId = ((& git -C $RepoPath rev-parse --short HEAD 2>$null) -join '').Trim() } catch { }
}
if (-not $CommitId) {
    # Check adjacent build-info if available (re-run names resolve to the
    # base build manifest through Resolve-BuildInfoFile).
    if ($buildInfoHint -and $buildInfoHint.commit) {
        $CommitId = "$($buildInfoHint.commit)".Substring(0, [math]::Min(8, "$($buildInfoHint.commit)".Length))
    } else {
        $bi = $buildInfoPath
        if (-not $bi) { $bi = Join-Path (Split-Path -Parent $KitRoot) "build-info\$BuildName.json" }
        if ($bi -and (Test-Path -LiteralPath $bi)) {
            try {
                $bj = Get-Content -LiteralPath $bi -Raw | ConvertFrom-Json
                if ($bj.commit) { $CommitId = "$($bj.commit)".Substring(0, [math]::Min(8, "$($bj.commit)".Length)) }
            } catch { }
        }
    }
}
if (-not $CommitId) { $CommitId = 'unknown' }
$safeCommit = ($CommitId -replace '[^A-Za-z0-9._-]', '_')

$runStamp = (Get-Date).ToString('yyyyMMdd_HHmmss')
$runId = "fairbench_${safeBuild}_${safeCommit}_${Profile}_$runStamp"
$zipFileName = "fairbench_${safeBuild}_${safeCommit}_${Profile}.zip"

$runDir = Join-Path $KitRoot "logs\$runId"
$runLogsDir = Join-Path $runDir 'logs'
$outDir = Join-Path $KitRoot 'out'
$zipsDir = Join-Path $KitRoot 'zips'
$failedRunsDir = Join-Path $KitRoot 'failed_runs'
$tempLatestDir = Join-Path $env:TEMP 'fairbench-latest'
New-Item -ItemType Directory -Force -Path $runDir, $runLogsDir | Out-Null

$fullLogPath = Join-Path $runLogsDir 'runtime_full.log'
$pmPath = Join-Path $KitRoot 'tools\PresentMon.exe'
$pmAvailable = Test-Path -LiteralPath $pmPath -PathType Leaf

$id = [Security.Principal.WindowsIdentity]::GetCurrent()
$isAdmin = ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$isPlu = [bool]($id.Groups | Where-Object { $_.Value -eq 'S-1-5-32-559' })
$hasEtwRights = ($isAdmin -or $isPlu)

if (-not $pmAvailable -and -not $AllowNoEtw) {
    throw "PresentMon not found at $pmPath (pass -AllowNoEtw only for unprivileged test dry-runs)."
}
if (-not $hasEtwRights -and -not $AllowNoEtw) {
    Write-Host "WARNING: Not running as Administrator or Performance Log Users; PresentMon ETW may produce 0 rows (use -AllowNoEtw for non-elevated dry-run)." -ForegroundColor Yellow
}

$exeItem = Get-Item -LiteralPath $ExePath
$exeSha = (Get-FileHash -LiteralPath $ExePath -Algorithm SHA256).Hash
$gpuCim = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue | Where-Object { $_.Name -match 'NVIDIA|AMD|Radeon|GeForce|Intel Arc' } | Select-Object -First 1
$osCim = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
$nvHeapState = [FairBenchNvApi]::QueryPolicy($ExePath)

$saveMap = @(
    @{ index = 0; name = 'pass0_prologue'; dir = (Join-Path $KitRoot 'saves\pass0_prologue') },
    @{ index = 1; name = 'pass1_save1';    dir = (Join-Path $KitRoot 'saves\pass1_save1') },
    @{ index = 2; name = 'pass2_save2';    dir = (Join-Path $KitRoot 'saves\pass2_save2') },
    @{ index = 3; name = 'pass3_city';     dir = (Join-Path $KitRoot 'saves\pass3_city') }
)

$saveHashes = [ordered]@{}
foreach ($sm in $saveMap) {
    if (-not (Test-Path -LiteralPath $sm.dir)) { throw "Save slot folder missing: $($sm.dir)" }
    $saveHashes[$sm.name] = Hash-DirectoryTree $sm.dir
}

$manifest = [ordered]@{
    runId           = $runId
    startedUtc      = ([DateTime]::UtcNow.ToString('o'))
    profile         = $Profile
    buildName       = $BuildName
    commitId        = $CommitId
    family          = $detectedFamily
    envPrefix       = $detectedPrefix
    envPrefixes     = @($detectedPrefixes)
    settingsIni     = [bool]$effectiveSettingsIni
    titleArgs       = @($effectiveTitleArgs)
    launchArgs      = @($effectiveLaunchArgs)
    menuDismiss     = @($effectiveMenuDismiss)
    exePath         = $ExePath
    exeSizeBytes    = $exeItem.Length
    exeSha256       = $exeSha
    gameExe         = $GameExe
    gpuName         = if ($gpuCim) { "$($gpuCim.Name)" } else { '' }
    gpuDriver       = if ($gpuCim) { "$($gpuCim.DriverVersion)" } else { '' }
    osBuild         = if ($osCim) { "$($osCim.Caption) build $($osCim.BuildNumber)" } else { '' }
    adminOrPlu      = $hasEtwRights
    nvidiaHeapState = $nvHeapState
    saves           = $saveHashes
    familyManifest  = $manifestHint
    buildInfoPath   = $buildInfoPath
    restored        = @()
    ranOnOwnSettings = $false
}
Write-AtomicJson $manifest (Join-Path $runDir 'manifest.json') 6

# Auto-detect runtime dir (dlss/fsr/streamline/SDL3.dll) if not supplied
if (-not $RuntimeDir) {
    foreach ($cand in @($exeDir, (Join-Path (Split-Path -Parent $KitRoot) "$BuildName-run"), (Join-Path (Split-Path -Parent $KitRoot) 'mothercore-run'))) {
        if ($cand -and (Test-Path -LiteralPath (Join-Path $cand 'SDL3.dll'))) { $RuntimeDir = $cand; break }
    }
}

$playAllowlist = Get-PlayScriptAllowlist $PlayScript
if ($null -eq $playAllowlist) { $playAllowlist = New-Object System.Collections.Generic.HashSet[string]([StringComparer]::OrdinalIgnoreCase) }
$workCacheDir = if ($CacheDir) { $CacheDir } else { Join-Path $KitRoot "cache\${safeBuild}_${Profile}" }
$runStartedUtc = [DateTime]::UtcNow

$passResults = [ordered]@{}
foreach ($sm in $saveMap) {
    $passResults[$sm.name] = [ordered]@{
        pass          = $sm.index
        name          = $sm.name
        status        = if ($sm.index -in $Passes) { 'PENDING' } else { 'SKIPPED' }
        exitCode      = $null
        exitCodeHex   = $null
        reachedWorld  = $false
        consoleValuesHeld = $null
        elapsedSec    = 0.0
        reason        = ''
        compileRetries = 0
        compileRetryReason = ''
        attempts      = 0
        probeCount    = 0
        culprit       = $null
        logCutFindings = @()
    }
}

$overallStatus = 'COMPLETED'
$failureKind = ''
$stoppedAtPass = $null
$stopReason = ''
$inputFinalReleaseReport = @()
$cacheCleanReport = $null
$wipedEnvVars = New-Object System.Collections.Generic.List[string]
$appliedEnvVars = [ordered]@{}

$activeLogPump = $null
$activePmProc = $null
$activeTelProc = $null
$activeStopFile = ''

# Director companion state (injected named-pipe controller; falls back to 80ms input path)
$script:DirectorMode = 'input_fallback'
$script:DirectorReason = if ($NoDirector) { 'disabled by -NoDirector' } else { 'not attempted' }
$script:DirectorDllPath = if ($DirectorDll) { $DirectorDll } else { Join-Path $KitRoot 'tools\fairbench_director.dll' }
$script:DirectorDllSha = if (Test-Path -LiteralPath $script:DirectorDllPath) { (Get-FileHash -LiteralPath $script:DirectorDllPath -Algorithm SHA256).Hash } else { '' }
$script:DirectorTimelinePath = ''
$script:DirectorTimelineSha = ''
$script:DirectorTimelineByPass = [ordered]@{}
$script:DirectorPassTimeline = ''
$script:DirectorReplayStarted = $false
$script:DirectorUnsupported = $false
$script:DirectorPipe = $null
$script:DirectorReader = $null
$script:DirectorWriter = $null
$timelineRoot = if ($TimelineDir) { $TimelineDir } else { Join-Path $KitRoot 'timelines' }

$script:MemGuardStateDir = $runDir
$script:CompileRetries = 0
# Crash-switch search state (kit 4 port): bare switch names restored to the
# build default after a probe bisect found them, the recorded restores for
# fair.json, and the own-settings fallback. Restores and own-settings mode
# persist for the rest of the run once triggered, as in kit 4.
$script:RestoredSwitches = New-Object System.Collections.Generic.List[string]
$script:Restores = New-Object System.Collections.Generic.List[object]
$script:RanOnOwnSettings = $false
$script:UseSettingsIniNow = [bool]$effectiveSettingsIni
$script:ProbeSeqForPass = 0
$script:StaleEtwStopped = New-Object System.Collections.Generic.List[string]
foreach ($stoppedSession in @(Clear-OrphanEtw)) { $script:StaleEtwStopped.Add($stoppedSession) }

Write-Host "=== FairBench-Kit Run: $runId ===" -ForegroundColor Cyan
Write-Host "Exe: $ExePath ($exeSha)"
Write-Host "Profile: $Profile ($($cfg.resolution)) | Prefix: $detectedPrefix | Prefixes: $($detectedPrefixes -join ',') | Passes: $($Passes -join ',')"

# ==============================================================================
# Execution Loop inside try / catch / finally (Fail-Fast + Guaranteed Packaging)
# ==============================================================================
$currentPassIdx = -1
$currentPassName = ''
try {
    # Memory watchdog first: fail closed if it cannot start. It runs for the
    # whole bench and only ever stops the benched build tree (see
    # scripts\memguard.ps1); the runner records its marker as an
    # out-of-memory result and skips every other recovery path for that pass.
    Start-MemGuard
    foreach ($passIdx in $Passes) {
        $sm = $saveMap | Where-Object { $_.index -eq $passIdx } | Select-Object -First 1
        if (-not $sm) { continue }
        $passName = $sm.name
        $currentPassIdx = $passIdx
        $currentPassName = $passName
        $passStatusPath = Join-Path $runDir "pass${passIdx}_status.json"
        $passLogPath = Join-Path $runLogsDir "runtime_pass${passIdx}.log"
        $pmCsvPath = Join-Path $runDir "presentmon_pass${passIdx}.csv"
        $pmErrPath = Join-Path $runLogsDir "presentmon_pass${passIdx}.err.log"
        $hwCsvPath = Join-Path $runDir "hw_telemetry_pass${passIdx}.csv"
        $metricsPath = Join-Path $runDir "metrics_pass${passIdx}.json"
        $activeStopFile = Join-Path $runDir "telemetry_stop_pass${passIdx}.flag"
        Remove-Item -LiteralPath $activeStopFile -Force -ErrorAction SilentlyContinue
        $pmStartUtc = $null
        $measureStartMs = -1.0

        $passStartUtc = [DateTime]::UtcNow
        Write-Host "`n--- Starting Pass $passIdx ($passName) ---" -ForegroundColor Yellow

        # Attempt/decision loop for this pass. Invoke-PassAttempt runs one
        # attempt through the shared launch path; this loop then decides in
        # order: an out of memory stop ends the pass, a completed slow pass
        # takes the bounded shader-compile retry (cache kept, no crash round
        # consumed), and a crashed or hung pass goes to the crash-switch
        # search below. Setup and launch failures return from the attempt
        # and end the pass here.
        $passAttempt = 0
        $passCompileRetryCount = 0
        $passCompileRetryReason = ''
        $passProbeCount = 0
        $passCulprit = $null
        $crashRound = 1
        $maxCrashRounds = 4
        $passAborted = $false
        $script:ProbeSeqForPass = 0
        while ($true) {
            $passAttempt++
            $attemptOutcome = Invoke-PassAttempt -AttemptResult $passResults[$passName] -passIdx $passIdx -passName $passName -sm $sm -DurationSec $PassDurationSec -RestoreSwitches @($script:RestoredSwitches.ToArray()) -UseSettingsIni ([bool]$script:UseSettingsIniNow) -IsProbe $false -ColdWipeEligible ([bool]($passIdx -eq 0 -and $passAttempt -eq 1)) -AttemptNumber $passAttempt -CompileRetryCount $passCompileRetryCount -CompileRetryReason $passCompileRetryReason -StageDataDir (Join-Path $runDir "data_pass${passIdx}") -passStatusPath $passStatusPath -passLogPath $passLogPath -pmCsvPath $pmCsvPath -pmErrPath $pmErrPath -hwCsvPath $hwCsvPath -metricsPath $metricsPath -activeStopFile $activeStopFile -AppliedEnvVarsTarget $appliedEnvVars
            $passResults[$passName].compileRetries = $passCompileRetryCount
            $passResults[$passName].compileRetryReason = $passCompileRetryReason
            $passResults[$passName].attempts = $passAttempt
            $passResults[$passName].probeCount = $passProbeCount
            $passResults[$passName].culprit = $passCulprit
            try { Write-AtomicJson $passResults[$passName] $passStatusPath 4 } catch { }

            # 1. Out of memory is the result: never a retry, never a probe.
            if ($attemptOutcome.OutOfMemory) {
                $passAborted = $true
                $overallStatus = 'CANCELLED'
                if (-not $failureKind) { $failureKind = 'out_of_memory' }
                $stoppedAtPass = $passName
                $stopReason = $attemptOutcome.StopReason
                break
            }
            if ($attemptOutcome.SetupFailed) {
                $passAborted = $true
                $overallStatus = 'CANCELLED'
                if (-not $failureKind) { $failureKind = 'SETUP_FAILED' }
                $stoppedAtPass = $passName
                $stopReason = $attemptOutcome.StopReason
                break
            }

            $passAborted = [bool]$attemptOutcome.Aborted
            if (-not $passAborted) {
                # 2. Shader-compile retry (existing semantics, shared budget
                # of 3, cache kept; runs BEFORE any crash search and does not
                # consume a crash-search round).
                $avgFpsRetry = $null
                if (Test-Path -LiteralPath $metricsPath) {
                    try {
                        $metricsRetry = Get-Content -LiteralPath $metricsPath -Raw | ConvertFrom-Json
                        $avgFpsRetry = $metricsRetry.presentmon.avgFps
                    } catch { }
                }
                $retryReason = Get-BlackPassRetryReason -CompletedMeasurement $attemptOutcome.CompletedMeasurement -Aborted $attemptOutcome.Aborted -ReachedWorld ([bool]$attemptOutcome.ReachedWorld) -AvgFps $avgFpsRetry -CompileRetries $script:CompileRetries
                if ($retryReason) {
                    $script:CompileRetries++
                    $passCompileRetryCount++
                    $passCompileRetryReason = "$retryReason (retry $passCompileRetryCount for this pass, run budget $script:CompileRetries of 3; cache kept, no switch blamed)"
                    $passResults[$passName].compileRetries = $passCompileRetryCount
                    $passResults[$passName].compileRetryReason = $passCompileRetryReason
                    Write-Host "  COMPILE_RETRY: $passName $passCompileRetryReason" -ForegroundColor Yellow
                    try { Write-AtomicJson $passResults[$passName] $passStatusPath 4 } catch { }
                    continue
                }
                break
            }

            # Aborted below here. Only a crash, a hang or a pass that never
            # reached the world triggers the crash-switch search. Setup
            # failures returned above. This kit takes no screenshots yet, so
            # there is no black-picture trigger (that arrives with Gap 3);
            # a completed slow pass is handled by the compile retry above.
            if ($attemptOutcome.Status -notin @('CRASHED', 'HUNG_TIMEOUT')) {
                $overallStatus = 'CANCELLED'
                if (-not $failureKind) { $failureKind = $attemptOutcome.FailureKind }
                $stoppedAtPass = $passName
                $stopReason = $attemptOutcome.StopReason
                break
            }
            if ($script:RanOnOwnSettings) {
                Write-Host "  $passName crashed on its own defaults too: that crash is the result" -ForegroundColor Red
                $overallStatus = 'CANCELLED'
                if (-not $failureKind) { $failureKind = $attemptOutcome.FailureKind }
                $stoppedAtPass = $passName
                $stopReason = $attemptOutcome.StopReason
                break
            }

            # 3. Crash-switch search. Each probe is a fresh-save 120 s
            # attempt of this same pass whose env restores the candidate
            # switches (empty value = variable removed = build default).
            # Find-CrashCulprit holds the pure bisect rules; probing stops
            # at once if a probe runs out of memory.
            Write-Host "  CRASH_SEARCH: $passName failed ($($attemptOutcome.Status)): looking for the fair switch it cannot take" -ForegroundColor Yellow
            $forcedSwitches = @(Get-FairForcedSwitches @($cfg.switches) @($script:RestoredSwitches.ToArray()))
            $probeFunc = {
                param([string[]]$RestoreList)
                $script:ProbeSeqForPass++
                $seq = $script:ProbeSeqForPass
                $probeResult = [ordered]@{}
                $probeOutcome = Invoke-PassAttempt -AttemptResult $probeResult -passIdx $passIdx -passName $passName -sm $sm -DurationSec $ProbeDurationSec -RestoreSwitches $RestoreList -UseSettingsIni ([bool]$script:UseSettingsIniNow) -IsProbe $true -ColdWipeEligible $false -AttemptNumber 0 -CompileRetryCount 0 -CompileRetryReason '' -StageDataDir (Join-Path $runDir "data_pass${passIdx}_probe${seq}") -passStatusPath (Join-Path $runDir "pass${passIdx}_probe${seq}_status.json") -passLogPath (Join-Path $runLogsDir "runtime_pass${passIdx}_probe${seq}.log") -pmCsvPath (Join-Path $runDir "presentmon_pass${passIdx}_probe${seq}.csv") -pmErrPath (Join-Path $runLogsDir "presentmon_pass${passIdx}_probe${seq}.err.log") -hwCsvPath (Join-Path $runDir "hw_telemetry_pass${passIdx}_probe${seq}.csv") -metricsPath (Join-Path $runDir "metrics_pass${passIdx}_probe${seq}.json") -activeStopFile (Join-Path $runDir "telemetry_stop_pass${passIdx}_probe${seq}.flag") -AppliedEnvVarsTarget ([ordered]@{})
                return [pscustomobject]@{
                    Passed      = [bool]($probeOutcome.CompletedMeasurement -and -not $probeOutcome.Aborted -and $probeOutcome.Status -eq 'COMPLETED')
                    OutOfMemory = [bool]$probeOutcome.OutOfMemory
                    Status      = $probeOutcome.Status
                    Reason      = $probeOutcome.Reason
                }
            }
            $search = Find-CrashCulprit -Candidates $forcedSwitches -AlreadyRestored @($script:RestoredSwitches.ToArray()) -Probe $probeFunc
            $passProbeCount += [int]$search.ProbeCount
            $passResults[$passName].probeCount = $passProbeCount

            if ($search.OutOfMemory) {
                # A probe ran out of memory: abort probes at once, that is
                # this run's result, delivered like any out-of-memory stop.
                $oomProbeWhy = "Memory watchdog stopped a crash-search probe in $passName (out of memory)"
                if ($script:OomMarkerText) { $oomProbeWhy += ": $(($script:OomMarkerText -replace '\r?\n', ' | '))" }
                Write-Host "  OUT_OF_MEMORY: $oomProbeWhy; probes aborted" -ForegroundColor Red
                $passResults[$passName].status = 'OUT_OF_MEMORY'
                $passResults[$passName].reason = $oomProbeWhy
                if ($script:OomMarkerText) { $passResults[$passName].oom = ($script:OomMarkerText -replace '\r?\n', ' | ') }
                try { Write-AtomicJson $passResults[$passName] $passStatusPath 4 } catch { }
                $passAborted = $true
                $overallStatus = 'CANCELLED'
                if (-not $failureKind) { $failureKind = 'out_of_memory' }
                $stoppedAtPass = $passName
                $stopReason = $oomProbeWhy
                break
            }

            if ($search.Culprit) {
                $passCulprit = [string]$search.Culprit
                $passResults[$passName].culprit = $passCulprit
                $script:RestoredSwitches.Add($passCulprit)
                $script:Restores.Add([ordered]@{ switch = $passCulprit; pass = $passName; why = 'crash-switch search probe bisect found this switch; restored to the build default' })
                foreach ($pfx in $detectedPrefixes) { try { $null = $appliedEnvVars.Remove("${pfx}_$passCulprit") } catch { } }
                Write-Host "  CRASH_SWITCH: $passName cannot take the fair value of $passCulprit; restored to the build default, pass runs again (round $crashRound of $maxCrashRounds, probes so far $passProbeCount)" -ForegroundColor Yellow
                try { Write-AtomicJson $passResults[$passName] $passStatusPath 4 } catch { }
                if ($crashRound -ge $maxCrashRounds) {
                    # Kit 4 parity: the culprit is recorded for later passes
                    # but this pass has no rerun round left; its crash stands.
                    $passAborted = $true
                    $overallStatus = 'CANCELLED'
                    if (-not $failureKind) { $failureKind = $attemptOutcome.FailureKind }
                    $stoppedAtPass = $passName
                    $stopReason = $attemptOutcome.StopReason
                    break
                }
                $crashRound++
                continue
            }

            # 4. No culprit switch, even with every fair switch restored:
            # run on the build's own settings once (stop injecting the
            # console settings.ini) and rerun. If that also fails, the
            # RanOnOwnSettings guard above makes that crash the result.
            $wasInjectingSettings = [bool]$script:UseSettingsIniNow
            $script:RanOnOwnSettings = $true
            $script:UseSettingsIniNow = $false
            if ($wasInjectingSettings) {
                $script:Restores.Add([ordered]@{ switch = 'console settings (settings.ini)'; pass = $passName; why = "crash-switch search found no culprit switch (probes $passProbeCount); running on the build's own settings" })
                Write-Host "  OWN_SETTINGS: $passName crashed with every fair switch restored too; running on the build's own settings instead of the console settings (round $crashRound of $maxCrashRounds)" -ForegroundColor Yellow
                try { Write-AtomicJson $passResults[$passName] $passStatusPath 4 } catch { }
                if ($crashRound -ge $maxCrashRounds) {
                    $passAborted = $true
                    $overallStatus = 'CANCELLED'
                    if (-not $failureKind) { $failureKind = $attemptOutcome.FailureKind }
                    $stoppedAtPass = $passName
                    $stopReason = $attemptOutcome.StopReason
                    break
                }
                $crashRound++
                continue
            }
            Write-Host "  $passName crashed with every fair switch restored and no console settings.ini being injected anyway: that crash is the result" -ForegroundColor Red
            $passAborted = $true
            $overallStatus = 'CANCELLED'
            if (-not $failureKind) { $failureKind = $attemptOutcome.FailureKind }
            $stoppedAtPass = $passName
            $stopReason = $attemptOutcome.StopReason
            break
        } # end pass attempt/decision loop

        if ($passAborted) {
            # Fail-fast: mark remaining scheduled passes as SKIPPED and exit loop immediately
            foreach ($remIdx in $Passes) {
                $rSm = $saveMap | Where-Object { $_.index -eq $remIdx } | Select-Object -First 1
                if ($rSm -and $passResults[$rSm.name].status -eq 'PENDING') {
                    $passResults[$rSm.name].status = 'SKIPPED'
                    $passResults[$rSm.name].reason = "Skipped due to cancelled run at $passName ($failureKind)"
                    Write-AtomicJson $passResults[$rSm.name] (Join-Path $runDir "pass${remIdx}_status.json") 4
                }
            }
            break
        }
        if ($overallStatus -eq 'CANCELLED') { break }
    }
} catch {
    $errMsg = "Orchestrator/setup error: $($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
    Write-Host "  SETUP_FAILED: $errMsg" -ForegroundColor Red
    if ($currentPassName -and $passResults[$currentPassName].status -in @('PENDING', 'COMPLETED')) {
        if ($passResults[$currentPassName].status -eq 'PENDING') {
            $passResults[$currentPassName].status = 'SETUP_FAILED'
            $passResults[$currentPassName].reason = $errMsg
            try { Write-AtomicJson $passResults[$currentPassName] (Join-Path $runDir "pass${currentPassIdx}_status.json") 4 } catch { }
        }
    }
    foreach ($remIdx in $Passes) {
        $rSm = $saveMap | Where-Object { $_.index -eq $remIdx } | Select-Object -First 1
        if ($rSm -and $passResults[$rSm.name].status -eq 'PENDING') {
            $passResults[$rSm.name].status = 'SKIPPED'
            $passResults[$rSm.name].reason = "Skipped due to cancelled run (orchestrator/setup error)"
            try { Write-AtomicJson $passResults[$rSm.name] (Join-Path $runDir "pass${remIdx}_status.json") 4 } catch { }
        }
    }
    $overallStatus = 'CANCELLED'
    if (-not $failureKind) { $failureKind = 'SETUP_FAILED' }
    if (-not $stoppedAtPass -and $currentPassName) { $stoppedAtPass = $currentPassName }
    if (-not $stopReason) { $stopReason = $errMsg }
    try {
        try { [void](Release-AllHeldInput) } catch { }
        if ($activeLogPump) { $activeLogPump.KillTree(); $activeLogPump = $null }
        Get-Process -Name $exeStem -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        if ($activePmProc -and -not $activePmProc.HasExited) { Stop-Process -Id $activePmProc.Id -Force -ErrorAction SilentlyContinue }
        if ($activeTelProc -and -not $activeTelProc.HasExited) { Stop-Process -Id $activeTelProc.Id -Force -ErrorAction SilentlyContinue }
    } catch { }
}
finally {
    Write-Host "`n=== Finalizing Logs, Forensics, Audit & Delivery Decision ===" -ForegroundColor Cyan

    # 0. Always release every injected key/mouse button inside finally (even after an unexpected error)
    $inputReleaseUtc = ([DateTime]::UtcNow.ToString('o'))
    try { $inputFinalReleaseReport = Release-AllHeldInput } catch { $inputFinalReleaseReport = @() }
    if ($null -eq $inputFinalReleaseReport) { $inputFinalReleaseReport = @() }
    try { if ($script:DirectorMode -eq 'director') { [void](Send-DirectorCommand @{ cmd = 'replay_stop' }) } } catch { }
    Disconnect-Director

    # Ensure every pass has a final status file; anything still PENDING is skipped by the cancelled run.
    foreach ($sm in $saveMap) {
        if ($passResults[$sm.name].status -eq 'PENDING') {
            $passResults[$sm.name].status = 'SKIPPED'
            $passResults[$sm.name].reason = if ($failureKind) { "Skipped due to cancelled run ($failureKind)" } else { 'Skipped: run did not complete all scheduled passes' }
            try { Write-AtomicJson $passResults[$sm.name] (Join-Path $runDir "pass$($sm.index)_status.json") 4 } catch { }
        }
    }

    # 1. Stop any lingering processes and release all StreamWriter handles
    # Capture any watchdog marker first, then stop the watchdog itself (only
    # the process this runner started). Its heartbeat/quit/pid transient
    # files are removed by Stop-MemGuard; memguard.log and the OOM marker
    # stay in the run directory as evidence.
    try { $markerAtEnd = Read-OomMarker; if ($markerAtEnd) { $script:OomMarkerText = $markerAtEnd } } catch { }
    try { Stop-MemGuard } catch { }
    try { if ($activeStopFile) { New-Item -ItemType File -Force -Path $activeStopFile | Out-Null } } catch { }
    if ($activeLogPump) {
        $activeLogPump.KillTree()
        $null = $activeLogPump.WaitForExit(4000)
        $activeLogPump.FlushAndClose()
        $activeLogPump.Dispose()
        $activeLogPump = $null
    }
    Get-Process -Name $exeStem -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    if ($activePmProc -and -not $activePmProc.HasExited) {
        [void]$activePmProc.WaitForExit(4000)
        if (-not $activePmProc.HasExited) { Stop-Process -Id $activePmProc.Id -Force -ErrorAction SilentlyContinue }
    }
    if ($activeTelProc -and -not $activeTelProc.HasExited) {
        [void]$activeTelProc.WaitForExit(4000)
        if (-not $activeTelProc.HasExited) { Stop-Process -Id $activeTelProc.Id -Force -ErrorAction SilentlyContinue }
    }
    if ($script:StaleEtwStopped) {
        foreach ($stoppedSession in @(Clear-OrphanEtw)) { $script:StaleEtwStopped.Add($stoppedSession) }
    }

    # Ensure metrics exist for any pass that had files created
    $telScript = Join-Path $KitRoot 'collect_telemetry.ps1'
    foreach ($sm in $saveMap) {
        $mOut = Join-Path $runDir "metrics_pass$($sm.index).json"
        if (-not (Test-Path -LiteralPath $mOut)) {
            $pmC = Join-Path $runDir "presentmon_pass$($sm.index).csv"
            $hwC = Join-Path $runDir "hw_telemetry_pass$($sm.index).csv"
            if ((Test-Path -LiteralPath $pmC) -or (Test-Path -LiteralPath $hwC)) {
                try { & $telScript -Mode Metrics -PresentMonCsv $pmC -HwCsv $hwC -OutJson $mOut -PassName $sm.name } catch { }
            }
        }
    }

    # 1b. Final console parity (consoleValuesHeld) + fair.json + final run status gate
    $allLogText = if (Test-Path -LiteralPath $fullLogPath) { [IO.File]::ReadAllText($fullLogPath) } else { '' }
    $parityFinal = Test-ConsoleParity $allLogText
    $held = [bool]$parityFinal.held
    $parityUnverifiedOnly = [bool]$parityFinal.noReadback
    $parityMismatch = (-not $held -and -not $parityUnverifiedOnly)
    $downscaleDetected = [bool]$parityFinal.downscaleDetected
    $shaderReplacementDetected = [bool]$parityFinal.shaderReplacementDetected
    $findingsList = New-Object System.Collections.Generic.List[object]
    foreach ($f in @($parityFinal.findings)) { $findingsList.Add($f) }

    $fairObj = New-Object System.Collections.Specialized.OrderedDictionary
    $fairObj['standard'] = [string]$cfg.standard
    $fairObj['profile'] = [string]$Profile
    $fairObj['resolution'] = [string]$cfg.resolution
    $fairObj['frameRate'] = [int]$cfg.frameRate
    $fairObj['frameGeneration'] = $false
    $fairObj['consoleValuesHeld'] = [bool]$held
    $fairObj['parityUnverified'] = [bool]$parityUnverifiedOnly
    $fairObj['parityMismatch'] = [bool]$parityMismatch
    $fairObj['parityStatus'] = if ($held) { 'PASS' } elseif ($parityUnverifiedOnly) { 'HOLD' } else { 'FAIL' }
    $fairObj['downscaleDetected'] = [bool]$downscaleDetected
    $fairObj['shaderReplacementDetected'] = [bool]$shaderReplacementDetected
    $fairObj['wipedEnvVars'] = @($wipedEnvVars.ToArray())
    $fairObj['playScriptAllowlist'] = @($playAllowlist)
    $fairObj['cacheClean'] = $cacheCleanReport
    $fairObj['findings'] = @($findingsList.ToArray())
    $fairObj['appliedEnvVars'] = $appliedEnvVars
    $fairObj['memoryWatchdog'] = [ordered]@{
        enabled       = $true
        thresholdsFile = 'fair\memory.json'
        script        = 'scripts\memguard.ps1'
        markerFile    = 'memguard_oom.txt'
        logFile       = 'memguard.log'
        tripped       = [bool]($failureKind -eq 'out_of_memory')
        report        = $script:OomMarkerText
    }
    $fairObj['compileRetries'] = [int]$script:CompileRetries
    $fairObj['restored'] = @($script:Restores.ToArray())
    $fairObj['ranOnOwnSettings'] = [bool]$script:RanOnOwnSettings
    $fairObj['staleEtwCleanup'] = [ordered]@{
        scope           = 'FairBench_Pass<N> ETW sessions and this run directory only'
        stoppedSessions = @(if ($script:StaleEtwStopped) { @($script:StaleEtwStopped | Select-Object -Unique) })
    }
    $fairObj['mode'] = $script:DirectorMode
    $fairObj['director'] = [ordered]@{
        dll = $script:DirectorDllPath
        dllSha256 = $script:DirectorDllSha
        pipe = '\\.\pipe\fairbench_director'
        mode = $script:DirectorMode
        reason = $script:DirectorReason
        seed = 1337
        timelines = $script:DirectorTimelineByPass
        activeTimeline = $script:DirectorTimelinePath
        activeTimelineSha256 = $script:DirectorTimelineSha
        fallback = ($script:DirectorMode -eq 'input_fallback')
    }
    $fairObj['cityTraversal'] = [pscustomobject]@{
        pass = 'pass3_city'
        mode = $CityTraversal
        deterministic = $true
        enabled = [bool](-not $NoInput)
        forwardKey = '0x57 (W)'
        sprintKey = '0x10 (Shift, sprint modes)'
        panCycleSec = 10
        panRightAtSec = 3
        panReturnAtSec = 5
        panDxCounts = 180
        cleanupInFinally = $true
    }
    Write-AtomicJson $fairObj (Join-Path $runDir 'fair.json') 6

    # Out-of-memory result record. Written whenever the watchdog tripped and
    # the loop classified the run out_of_memory; the delivery decision below
    # sends it out as a normal result ZIP.
    if ($failureKind -eq 'out_of_memory') {
        $oomWatchdogText = ''
        if ($script:OomMarkerText) { $oomWatchdogText = ($script:OomMarkerText -replace '\r?\n', ' | ') }
        $oomObj = [ordered]@{
            console     = $Profile
            watchdog    = $oomWatchdogText
            failureKind = 'out_of_memory'
            stoppedAtPass = $stoppedAtPass
            reason      = $stopReason
        }
        Write-AtomicJson $oomObj (Join-Path $runDir 'OUT-OF-MEMORY.json') 5
    }

    $inputInjectorObj = [ordered]@{
        pass = 'pass3_city'
        mode = $CityTraversal
        deterministic = $true
        enabled = [bool](-not $NoInput)
        schedule = [ordered]@{
            forwardKey = 'W(0x57)'
            sprintKey = 'Shift(0x10)'
            panCycleSec = 10
            panRightAtSec = 3
            panBackAtSec = 5
            panDxCounts = 180
        }
        cleanupInFinally = $true
        finalReleaseUtc = $inputReleaseUtc
        keysStillHeldAtFinally = @($inputFinalReleaseReport)
        heldKeysAfterCleanup = @($script:HeldVks | ForEach-Object { ('0x{0:X2}' -f [int]$_) })
    }
    Write-AtomicJson $inputInjectorObj (Join-Path $runDir 'input_injector.json') 5

    $requiredPasses = @('pass0_prologue', 'pass1_save1', 'pass2_save2', 'pass3_city')
    $allFourCompleted = $true
    foreach ($rn in $requiredPasses) {
        if (-not $passResults.Contains($rn) -or $passResults[$rn].status -ne 'COMPLETED') { $allFourCompleted = $false }
    }
    if (-not $held -and $overallStatus -eq 'COMPLETED') {
        if ($parityUnverifiedOnly) {
            Write-Host "  PARITY_UNVERIFIED: no_readback; continuing pass" -ForegroundColor Yellow
        } else {
            Write-Host ("  PARITY_WARN: final console parity mismatch; continuing (report-only) [{0}]" -f (Format-ParityMismatch $parityFinal)) -ForegroundColor Yellow
        }
    }
    if (-not $allFourCompleted -and $overallStatus -eq 'COMPLETED') {
        $overallStatus = 'CANCELLED'
        if (-not $failureKind) { $failureKind = 'INCOMPLETE' }
        $firstNotDone = $requiredPasses | Where-Object { $passResults[$_].status -ne 'COMPLETED' } | Select-Object -First 1
        if ($firstNotDone) { $stoppedAtPass = $firstNotDone }
        if (-not $stopReason) { $stopReason = "Run cancelled: not all 4 passes completed cleanly (pass set: $($Passes -join ','))" }
    }
    if ($overallStatus -ne 'COMPLETED' -and -not $failureKind) { $failureKind = 'CANCELLED' }
    $isPublishable = ($overallStatus -eq 'COMPLETED' -and $allFourCompleted)
    # Owner ruling 2026-12-19: a crash is a result. A CRASHED run (one of the
    # reasons a pass aborts) still becomes a normal result ZIP through the same
    # atomic delivery path (out, zips, temp latest, optional StudioZipDir, .ready).
    # An out-of-memory run (memory watchdog stopped the build) is delivered the
    # same way: OUT-OF-MEMORY.json is its result, with no probe or retry after it.
    $isCrashResult = ($failureKind -eq 'CRASHED')
    $isOomResult = ($failureKind -eq 'out_of_memory')
    $deliverResultZip = ($isPublishable -or $isCrashResult -or $isOomResult)

    # 2. Windows Event Log TDR & Crash Forensics
    $querySince = $runStartedUtc.AddSeconds(-10).ToLocalTime()
    $tdrEvents = @()
    $appCrashEvents = @()
    try {
        $tdrEvents = @(Get-WinEvent -FilterHashtable @{ LogName = 'System'; StartTime = $querySince } -ErrorAction SilentlyContinue |
            Where-Object { ($_.Id -in 4101, 153) -or ($_.ProviderName -match 'Display|nvlddmkm|amdkmdag') } |
            Select-Object -First 20 | ForEach-Object {
                [ordered]@{ time = $_.TimeCreated.ToUniversalTime().ToString('o'); id = $_.Id; provider = $_.ProviderName; message = "$($_.Message)".Trim() }
            })
    } catch { }
    try {
        $appCrashEvents = @(Get-WinEvent -FilterHashtable @{ LogName = 'Application'; StartTime = $querySince } -ErrorAction SilentlyContinue |
            Where-Object { ($_.Id -in 1000, 1001) -and ("$($_.Message)" -match '0x887A0005|0xc0000005|' + [regex]::Escape($exeStem)) } |
            Select-Object -First 20 | ForEach-Object {
                [ordered]@{ time = $_.TimeCreated.ToUniversalTime().ToString('o'); id = $_.Id; provider = $_.ProviderName; message = "$($_.Message)".Trim() }
            })
    } catch { }

    $crashReport = [ordered]@{
        generatedUtc       = ([DateTime]::UtcNow.ToString('o'))
        overallStatus      = $overallStatus
        failureKind        = $failureKind
        outOfMemory        = [bool]$isOomResult
        compileRetries     = [int]$script:CompileRetries
        restored           = @($script:Restores.ToArray())
        ranOnOwnSettings   = [bool]$script:RanOnOwnSettings
        cancelled          = ($overallStatus -eq 'CANCELLED')
        stoppedAtPass      = $stoppedAtPass
        stopReason         = $stopReason
        consoleValuesHeld  = [bool]$held
        nvidiaHeapPolicy   = $nvHeapState
        displayTdrEvents   = $tdrEvents
        appCrashEvents     = $appCrashEvents
        inputCleanup       = [ordered]@{
            cleanupInFinally = $true
            finalReleaseUtc = $inputReleaseUtc
            keysStillHeldAtFinally = @($inputFinalReleaseReport)
        }
    }
    Write-AtomicJson $crashReport (Join-Path $runDir 'crash_report.json') 6

    # 3. Write run_summary.json (final status is COMPLETED only when all 4 passes + parity are clean)
    $completedList = @($passResults.Values | Where-Object { $_.status -eq 'COMPLETED' } | ForEach-Object { $_.name })
    $skippedList   = @($passResults.Values | Where-Object { $_.status -eq 'SKIPPED' } | ForEach-Object { $_.name })
    $runSummary = [ordered]@{
        runId          = $runId
        startedUtc     = $runStartedUtc.ToString('o')
        finishedUtc    = ([DateTime]::UtcNow.ToString('o'))
        overallStatus  = $overallStatus
        failureKind    = $failureKind
        outOfMemory    = [bool]$isOomResult
        compileRetries = [int]$script:CompileRetries
        restored       = @($script:Restores.ToArray())
        ranOnOwnSettings = [bool]$script:RanOnOwnSettings
        cancelled      = ($overallStatus -eq 'CANCELLED')
        stoppedAtPass  = $stoppedAtPass
        stopReason     = $stopReason
        consoleValuesHeld = [bool]$held
        completedPasses = $completedList
        skippedPasses  = $skippedList
        passes         = $passResults
    }
    Write-AtomicJson $runSummary (Join-Path $runDir 'run_summary.json') 6

    # 4. fair.json / input_injector.json already written above before final status gate.

    # 5. Run automated 4-Gate + Item 5 parser -> gate_receipt.json
    $auditScript = Join-Path $KitRoot 'audit_gates.ps1'
    try {
        & $auditScript -RunDir $runDir -OutPath (Join-Path $runDir 'gate_receipt.json')
    } catch {
        Write-Host "WARNING: audit_gates.ps1 failed: $($_.Exception.Message)" -ForegroundColor Yellow
    }
    $gateOverall = ''
    $gateStatuses = [ordered]@{}
    $gateReceiptPath = Join-Path $runDir 'gate_receipt.json'
    if (Test-Path -LiteralPath $gateReceiptPath) {
        try {
            $gr = Get-Content -LiteralPath $gateReceiptPath -Raw | ConvertFrom-Json
            # Schema v1 additive: always emit parity (PASS/HOLD/FAIL) and keep
            # the schema markers present even for receipts written by an older parser.
            $parityStatus = if ($held) { 'PASS' } elseif ($parityUnverifiedOnly) { 'HOLD' } else { 'FAIL' }
            $parityDetail = if ($held) { 'console values held' } elseif ($parityUnverifiedOnly) { 'no_readback; console parity unverified from runtime' } else { "console parity mismatch; $(Format-ParityMismatch $parityFinal)" }
            $gr | Add-Member -NotePropertyName schema -NotePropertyValue 'activity/gate-receipt' -Force
            $gr | Add-Member -NotePropertyName schemaVersion -NotePropertyValue 1 -Force
            $gr | Add-Member -NotePropertyName parity -NotePropertyValue ([ordered]@{ status = $parityStatus; detail = $parityDetail }) -Force
            if (-not $held -and $gr.overall -eq 'PASS') { $gr.overall = 'HOLD' }
            $gr | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $gateReceiptPath -Encoding utf8
            $gateOverall = [string]$gr.overall
            if ($gr.gates) {
                foreach ($gp in $gr.gates.PSObject.Properties) { $gateStatuses[$gp.Name] = [string]$gp.Value.status }
            }
            if ($gateOverall -in @('HOLD', 'REJECT') -or -not $held) {
                $gateLine = (@($gateStatuses.Keys | ForEach-Object { "$_=$($gateStatuses[$_])" }) -join ', ')
                Write-Host ("  GATE_WARN: Overall {0} RunStatus {1}; {2}; consoleValuesHeld={3}" -f $gateOverall, [string]$gr.runStatus, $gateLine, ([string]$held).ToLower()) -ForegroundColor Yellow
            }
        } catch {
            Write-Host "WARNING: could not finalize gate_receipt parity details: $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    # 5a. Warn-only gate_receipt.json schema v1 shape validation. This never
    # alters the receipt, overall, gates, or exit code; a validator error
    # prints a warning only. Skipped silently when the schema file is absent
    # (for example a standalone kit copy outside the workbench repo).
    if (Test-Path -LiteralPath $gateReceiptPath) {
        try {
            $gateReceiptSchemaPath = Join-Path (Split-Path -Parent (Split-Path -Parent $KitRoot)) 'schemas\gate_receipt.schema.json'
            if (Test-Path -LiteralPath $gateReceiptSchemaPath) {
                $receiptForSchema = Get-Content -LiteralPath $gateReceiptPath -Raw | ConvertFrom-Json
                $schemaViolations = @(Test-GateReceiptShape $receiptForSchema $gateReceiptSchemaPath)
                if ($schemaViolations.Count -gt 0) {
                    Write-Host ("SCHEMA_WARN: gate_receipt.json v1 validation: {0}" -f ($schemaViolations -join '; ')) -ForegroundColor Yellow
                } else {
                    Write-Host 'SCHEMA_OK: gate_receipt.json v1 shape valid' -ForegroundColor DarkGray
                }
            }
        } catch {
            Write-Host "SCHEMA_WARN: gate_receipt.json v1 validation skipped (validator error): $($_.Exception.Message)" -ForegroundColor Yellow
        }
    }
    $runSummary['gateOverall'] = $gateOverall
    $runSummary['gateStatuses'] = $gateStatuses
    $runSummary['parityStatus'] = if ($held) { 'PASS' } elseif ($parityUnverifiedOnly) { 'HOLD' } else { 'FAIL' }
    $runSummary['parityUnverified'] = [bool]$parityUnverifiedOnly
    $runSummary['parityMismatch'] = [bool]$parityMismatch
    Write-AtomicJson $runSummary (Join-Path $runDir 'run_summary.json') 6

    # 5b. Emit Luna Benchmark Studio compatible pass summaries (run.json / prologue.json / openworld.json)
    function Write-StudioCompatSummary([int]$pIdx, [string]$pName, [string]$outJsonName) {
        $mFile = Join-Path $runDir "metrics_pass$pIdx.json"
        if (-not (Test-Path -LiteralPath $mFile)) { return }
        try {
            $mj = Get-Content -LiteralPath $mFile -Raw | ConvertFrom-Json
            $st = $passResults[$pName]
            $compat = [ordered]@{
                tag             = $outJsonName.Replace('.json', '')
                reached_world   = [bool]$st.reachedWorld
                crashed         = ($st.status -in @('CRASHED', 'HUNG_TIMEOUT', 'SETUP_FAILED', 'PARITY_FAILED', 'OUT_OF_MEMORY'))
                exit_code       = $(if ($null -ne $st.exitCode) { $st.exitCode } else { 0 })
                avg_fps         = $mj.presentmon.avgFps
                frametime_avg_fps = $mj.presentmon.avgFps
                p99_ms          = $mj.presentmon.p99Ms
                ram_ws_peak_mb  = $mj.hardware.peakWorkingSetMb
                frame_times     = [ordered]@{
                    avg_fps = $mj.presentmon.avgFps
                    p99_ms  = $mj.presentmon.p99Ms
                }
            }
            Write-AtomicJson $compat (Join-Path $runDir $outJsonName) 4
        } catch { }
    }
    Write-StudioCompatSummary 0 'pass0_prologue' 'prologue.json'
    if (Test-Path -LiteralPath (Join-Path $runDir 'metrics_pass3.json')) {
        Write-StudioCompatSummary 3 'pass3_city' 'openworld.json'
        Write-StudioCompatSummary 3 'pass3_city' 'run.json'
    } elseif (Test-Path -LiteralPath (Join-Path $runDir 'metrics_pass1.json')) {
        Write-StudioCompatSummary 1 'pass1_save1' 'openworld.json'
        Write-StudioCompatSummary 1 'pass1_save1' 'run.json'
    } else {
        Write-StudioCompatSummary 0 'pass0_prologue' 'run.json'
    }

    # 5c. Write Cyberpunk-style results screen JSON + PNG snapshot (inside zip when publishable)
    $script:ResultsRunDir = $runDir
    $script:ResultsManifest = $manifest
    $script:ResultsFair = $fairObj
    $script:ResultsCfg = $cfg
    $script:ResultsProfile = $Profile
    $script:ResultsPasses = $passResults
    $script:ResultsPngPath = Join-Path $runDir 'results_screen.png'
    $manifest['directorMode'] = $script:DirectorMode
    $manifest['directorDllSha256'] = $script:DirectorDllSha
    $manifest['directorReason'] = $script:DirectorReason
    $manifest['directorTimelineSha256'] = $script:DirectorTimelineSha
    $manifest['directorTimelines'] = $script:DirectorTimelineByPass
    $manifest['resultsScreen'] = [ordered]@{ json = 'results_screen.json'; png = 'results_screen.png' }
    $manifest['appliedEnvVars'] = $appliedEnvVars
    $manifest['compileRetries'] = [int]$script:CompileRetries
    $manifest['restored'] = @($script:Restores.ToArray())
    $manifest['ranOnOwnSettings'] = [bool]$script:RanOnOwnSettings
    Write-AtomicJson $manifest (Join-Path $runDir 'manifest.json') 6
    try { Write-ResultsScreenArtifacts } catch { Write-Host "WARNING: results_screen generation failed: $($_.Exception.Message)" -ForegroundColor Yellow }

    # 6. Delivery decision:
    #    COMPLETED (all 4 passes clean + consoleValuesHeld=true) -> atomic zip.tmp -> zip in out/ + mirrors + .ready.
    #    CRASHED run (owner ruling 2026-12-19: a crash is a result) -> the same normal result ZIP delivery.
    #    OUT_OF_MEMORY run (watchdog stopped the build) -> the same normal result ZIP delivery.
    #    Other CANCELLED / broken runs -> archive logs & forensics to failed_runs\<run_id>\, NO zip/.ready in Luna watch dirs.
    if ($deliverResultZip) {
        New-Item -ItemType Directory -Force -Path $outDir, $zipsDir, $tempLatestDir | Out-Null
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $stageZipDir = Join-Path $env:TEMP "fairbench_stage_$runId"
        if (Test-Path -LiteralPath $stageZipDir) { Remove-Item -LiteralPath $stageZipDir -Recurse -Force -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Force -Path (Join-Path $stageZipDir 'logs') | Out-Null

        # Copy result artifacts excluding staging data_pass* directories and huge dumps
        foreach ($f in Get-ChildItem -LiteralPath $runDir -File) {
            if ($f.Extension -in '.dmp', '.mdmp', '.etl', '.evtx') { continue }
            Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $stageZipDir $f.Name) -Force
        }
        foreach ($lf in Get-ChildItem -LiteralPath $runLogsDir -File -ErrorAction SilentlyContinue) {
            Copy-Item -LiteralPath $lf.FullName -Destination (Join-Path $stageZipDir "logs\$($lf.Name)") -Force
        }
        # The source build-info manifest rides in every result zip, including
        # re-runs under a name such as vodka-ss-2 (resolved to the base build).
        [void](Copy-BuildInfoToStage $stageZipDir $buildInfoPath $buildInfoHint)

        $tmpZip = Join-Path $outDir "$runId.zip.tmp"
        $finalOutZip = Join-Path $outDir $zipFileName
        $finalStudioZip = Join-Path $zipsDir $zipFileName
        $finalTempZip = Join-Path $tempLatestDir $zipFileName

        Remove-Item -LiteralPath $tmpZip -Force -ErrorAction SilentlyContinue
        [IO.Compression.ZipFile]::CreateFromDirectory($stageZipDir, $tmpZip, [IO.Compression.CompressionLevel]::Optimal, $false)
        Move-Item -LiteralPath $tmpZip -Destination $finalOutZip -Force
        Remove-Item -LiteralPath $stageZipDir -Recurse -Force -ErrorAction SilentlyContinue
        # Scrub on-device before mirroring. Scrubbing is ON by default and
        # FAILS CLOSED without -NoScrub: if the CLI is missing or exits
        # non-zero, remove the unscrubbed ZIP and write NO mirrors and NO
        # .ready marker.
        $workbenchScrubOk = Invoke-WorkbenchScrub $finalOutZip
        if (-not $NoScrub -and -not $workbenchScrubOk) {
            Write-Host "Delivery FAILED CLOSED: scrub did not complete; removing unscrubbed ZIP from out\ and writing no mirrors or .ready marker." -ForegroundColor Red
            Remove-Item -LiteralPath $finalOutZip, (Join-Path $outDir "$runId.ready") -Force -ErrorAction SilentlyContinue
            Write-Output "FAIRBENCH_SCRUB_FAILED=$runId"
        } else {
            Copy-AtomicFile $finalOutZip $finalStudioZip
            Copy-AtomicFile $finalOutZip $finalTempZip
            if ($StudioZipDir) {
                Copy-AtomicFile $finalOutZip (Join-Path $StudioZipDir $zipFileName)
            }

            $zipSha = (Get-FileHash -LiteralPath $finalOutZip -Algorithm SHA256).Hash
            $zipLen = (Get-Item -LiteralPath $finalOutZip).Length
            $readyObj = [ordered]@{
                runId         = $runId
                zipPath       = $finalOutZip
                studioZipPath = $finalStudioZip
                tempZipPath   = $finalTempZip
                sha256        = $zipSha
                sizeBytes     = $zipLen
                overallStatus = $overallStatus
                failureKind   = $failureKind
                crashedResult = [bool]$isCrashResult
                outOfMemoryResult = [bool]$isOomResult
                readyUtc      = ([DateTime]::UtcNow.ToString('o'))
            }
            Write-AtomicJson $readyObj (Join-Path $outDir "$runId.ready") 4

            Write-Host "Archive ready ($zipLen bytes, SHA256 $zipSha)" -ForegroundColor Green
            if ($isCrashResult -and -not $isPublishable) {
                Write-Host "Crash result delivered as a normal result ZIP (failureKind=CRASHED, stoppedAtPass=$stoppedAtPass)." -ForegroundColor Yellow
            }
            if ($isOomResult -and -not $isPublishable) {
                Write-Host "Out-of-memory result delivered as a normal result ZIP (failureKind=out_of_memory, stoppedAtPass=$stoppedAtPass)." -ForegroundColor Yellow
            }
            Write-Output "FAIRBENCH_ZIP=$finalOutZip"
        }
    } else {
        $failedRunDir = Join-Path $failedRunsDir $runId
        if (Test-Path -LiteralPath $failedRunDir) { Remove-Item -LiteralPath $failedRunDir -Recurse -Force -ErrorAction SilentlyContinue }
        New-Item -ItemType Directory -Force -Path (Join-Path $failedRunDir 'logs') | Out-Null

        # Flush all runtime logs, status files, crash forensics and audit files for manual audit
        foreach ($f in Get-ChildItem -LiteralPath $runDir -File -ErrorAction SilentlyContinue) {
            if ($f.Extension -in '.dmp', '.mdmp', '.etl', '.evtx') { continue }
            Copy-Item -LiteralPath $f.FullName -Destination (Join-Path $failedRunDir $f.Name) -Force
        }
        foreach ($lf in Get-ChildItem -LiteralPath $runLogsDir -File -ErrorAction SilentlyContinue) {
            Copy-Item -LiteralPath $lf.FullName -Destination (Join-Path $failedRunDir "logs\$($lf.Name)") -Force
        }
        [void](Copy-BuildInfoToStage $failedRunDir $buildInfoPath $buildInfoHint)
        $cancelObj = [ordered]@{
            runId         = $runId
            overallStatus = 'CANCELLED'
            failureKind   = $failureKind
            stoppedAtPass = $stoppedAtPass
            stopReason    = $stopReason
            failedRunDir  = $failedRunDir
            loggedUtc     = ([DateTime]::UtcNow.ToString('o'))
            noLunaDelivery = $true
        }
        Write-AtomicJson $cancelObj (Join-Path $failedRunDir 'CANCELLED.json') 5
        # Scrub the crash bundle into a sibling scrubbed ZIP (original audit folder kept local).
        # A scrub failure here produces no scrubbed sibling and publishes
        # nothing (this path never mirrors ZIPs or writes .ready markers).
        $null = Invoke-WorkbenchScrub $failedRunDir

        # Defense in depth: no .zip.tmp / .ready for this cancelled run in out\ (prior clean build zips are untouched)
        try {
            Remove-Item -LiteralPath (Join-Path $outDir "$runId.zip.tmp"), (Join-Path $outDir "$runId.ready") -Force -ErrorAction SilentlyContinue
        } catch { }

        Write-Host "Run CANCELLED ($failureKind). Audit logs: $failedRunDir" -ForegroundColor Red
        Write-Host "No .zip or .ready placed in out\, zips\ or %TEMP%\fairbench-latest." -ForegroundColor Yellow
        Write-Output "FAIRBENCH_CANCELLED=$failedRunDir"
    }
}
