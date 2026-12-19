<#
.SYNOPSIS
  FairBench memory watchdog: stops the benched build if the machine is about
  to run out of RAM, which can freeze Windows.

.DESCRIPTION
  run_fairbench.ps1 starts this script once per run. It samples memory every
  0.5 s using the thresholds in fair\memory.json, writes a heartbeat file
  (memguard.alive, about every 1 s), and ends by itself when the bench parent
  pid dies or a memguard.quit file appears in the state directory.

  It only ever stops the benched build tree: the root pid passed with
  -TargetPid and/or published by the runner in -PidFile immediately before a
  pass, plus that root's descendants. A pid whose process name does not match
  -TargetName (when given) is refused, and no process is ever killed by name
  alone. Before killing, it writes memguard_oom.txt in the state directory;
  the runner reads that marker and records an out-of-memory result.

  -Replay "free:left,free:left,..." (MB, two readings a second) runs no
  watching and prints what the rule would have done ("STOP at reading N: ..."
  or "no stop"). It is the test mode for every threshold in fair\memory.json.
#>
[CmdletBinding()]
param(
    [int]$ParentPid = 0,
    [int]$TargetPid = 0,
    [string]$TargetName = '',
    [string]$PidFile = '',
    [string]$StateDir = '',
    [string]$MemoryConfig = '',
    [string]$LogFile = '',
    [string]$Replay = ''
)

$ErrorActionPreference = 'Continue'
$Inv = [Globalization.CultureInfo]::InvariantCulture
$KitRoot = Split-Path -Parent $PSScriptRoot

if (-not $MemoryConfig) { $MemoryConfig = Join-Path $KitRoot 'fair\memory.json' }
$limits = Get-Content -LiteralPath $MemoryConfig -Raw | ConvertFrom-Json
function Get-Limit([string]$Name, [double]$Fallback) {
    $prop = $limits.PSObject.Properties[$Name]
    if ($prop -and $null -ne $prop.Value) { return [double]$prop.Value }
    return $Fallback
}
$freeCriticalMb = Get-Limit 'free_critical_mb' 500
$freeLowMb = Get-Limit 'free_low_mb' 1000
$freeLowSeconds = Get-Limit 'free_low_seconds' 2
$fallingBelowMb = Get-Limit 'falling_below_mb' 4000
$fallingLookAheadSeconds = Get-Limit 'falling_look_ahead_seconds' 2
$commitLeftMb = Get-Limit 'commit_left_mb' 2048

$Step = 0.5
$script:Recent = New-Object System.Collections.Generic.List[double]
$script:LowFor = 0.0

# Why the benched build has to stop, or nothing. The last five free-RAM
# readings (2 s at 2 Hz) drive the falling-mid-run projection below.
function Test-MemoryRule([double]$Free, [double]$Left) {
    $script:Recent.Add($Free)
    while ($script:Recent.Count -gt 5) { $script:Recent.RemoveAt(0) }
    if ($Free -lt $freeLowMb) { $script:LowFor += $Step } else { $script:LowFor = 0.0 }
    if ($Free -lt $freeCriticalMb) { return "only $([int]$Free) MB of memory free" }
    if ($script:LowFor -ge $freeLowSeconds) { return "under $freeLowMb MB of memory free for $freeLowSeconds s" }
    if ($Free -lt $fallingBelowMb) {
        if ($Left -lt $commitLeftMb) { return "only $([int]$Free) MB of memory free and $([int]$Left) MB left to hand out" }
        if ($script:Recent.Count -ge 3) {
            $perSecond = ($script:Recent[0] - $Free) / (($script:Recent.Count - 1) * $Step)
            if ($perSecond -gt 0 -and ($Free - $perSecond * $fallingLookAheadSeconds) -lt 0) {
                return "$([int]$Free) MB of memory free and falling $([int]$perSecond) MB a second"
            }
        }
    }
    return $null
}

if ($Replay) {
    $readings = @($Replay -split ',' | Where-Object { $_.Trim() })
    for ($i = 0; $i -lt $readings.Count; $i++) {
        $parts = $readings[$i] -split ':'
        $why = Test-MemoryRule ([double]::Parse($parts[0], $Inv)) ([double]::Parse($parts[1], $Inv))
        if ($why) { "STOP at reading $($i + 1): $why"; exit 0 }
    }
    'no stop'
    exit 0
}

if (-not $StateDir) { $StateDir = Join-Path $KitRoot 'memguard-state' }
New-Item -ItemType Directory -Force -Path $StateDir | Out-Null
if (-not $PidFile) { $PidFile = Join-Path $StateDir 'memguard.pid' }
if (-not $LogFile) { $LogFile = Join-Path $StateDir 'memguard.log' }
$alive = Join-Path $StateDir 'memguard.alive'
$marker = Join-Path $StateDir 'memguard_oom.txt'
$quit = Join-Path $StateDir 'memguard.quit'
Remove-Item -LiteralPath $quit -Force -ErrorAction SilentlyContinue

if (-not ('FairBenchMemGuardMem' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class FairBenchMemGuardMem {
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Auto)]
    public class MEMORYSTATUSEX {
        public uint dwLength;
        public uint dwMemoryLoad;
        public ulong ullTotalPhys;
        public ulong ullAvailPhys;
        public ulong ullTotalPageFile;
        public ulong ullAvailPageFile;
        public ulong ullTotalVirtual;
        public ulong ullAvailVirtual;
        public ulong ullAvailExtendedVirtual;
        public MEMORYSTATUSEX() { this.dwLength = (uint)Marshal.SizeOf(typeof(MEMORYSTATUSEX)); }
    }
    [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool GlobalMemoryStatusEx([In, Out] MEMORYSTATUSEX lpBuffer);
    // Returns { free physical RAM MB, commit headroom MB } or null.
    public static long[] Read() {
        var st = new MEMORYSTATUSEX();
        if (!GlobalMemoryStatusEx(st)) { return null; }
        return new long[] { (long)(st.ullAvailPhys / 1048576UL), (long)(st.ullAvailPageFile / 1048576UL) };
    }
}
'@
}

function Say([string]$Text) {
    for ($attempt = 0; $attempt -lt 5; $attempt++) {
        try {
            [IO.File]::AppendAllText($LogFile, "$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $Text`r`n")
            return
        } catch { Start-Sleep -Milliseconds 200 }
    }
}

function Get-VerifiedRootPids {
    $roots = New-Object System.Collections.Generic.List[int]
    if ($TargetPid -gt 0) { $roots.Add($TargetPid) }
    if ($PidFile -and (Test-Path -LiteralPath $PidFile)) {
        $text = (Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        $pidFromFile = 0
        if ([int]::TryParse(("$text").Trim(), [Globalization.NumberStyles]::Integer, $Inv, [ref]$pidFromFile) -and $pidFromFile -gt 0 -and $pidFromFile -notin $roots) {
            $roots.Add($pidFromFile)
        }
    }
    $verified = New-Object System.Collections.Generic.List[int]
    foreach ($rootPid in $roots) {
        $proc = Get-Process -Id $rootPid -ErrorAction SilentlyContinue
        if (-not $proc) { continue }
        if ($TargetName -and ($proc.ProcessName -ine $TargetName)) {
            Say "refused to stop pid $rootPid named $($proc.ProcessName): expected $TargetName"
            continue
        }
        $verified.Add($proc.Id)
    }
    return @($verified.ToArray())
}

function Get-BenchedTree {
    $rootPids = @(Get-VerifiedRootPids)
    if (-not $rootPids.Count) { return @() }
    $byParent = @{}
    try {
        foreach ($cim in @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)) {
            $parent = [int]$cim.ParentProcessId
            if (-not $byParent.ContainsKey($parent)) { $byParent[$parent] = New-Object System.Collections.Generic.List[int] }
            $byParent[$parent].Add([int]$cim.ProcessId)
        }
    } catch { }
    $ordered = New-Object System.Collections.Generic.List[object]
    $seen = New-Object System.Collections.Generic.HashSet[int]
    foreach ($rootPid in $rootPids) {
        $queue = New-Object System.Collections.Generic.Queue[int]
        $queue.Enqueue($rootPid)
        while ($queue.Count -gt 0) {
            $current = $queue.Dequeue()
            if (-not $seen.Add($current)) { continue }
            $proc = Get-Process -Id $current -ErrorAction SilentlyContinue
            if ($proc) { $ordered.Add($proc) }
            if ($byParent.ContainsKey($current)) {
                foreach ($child in @($byParent[$current])) { $queue.Enqueue($child) }
            }
        }
    }
    return @($ordered.ToArray())
}

try { (Get-Process -Id $PID).PriorityClass = 'High' } catch { }
Say "watchdog started (pid $PID, bench pid $ParentPid, target pid $TargetPid, name $TargetName)"
$tick = 0
while ($true) {
    if (Test-Path -LiteralPath $quit) { break }
    if ($ParentPid -gt 0 -and -not (Get-Process -Id $ParentPid -ErrorAction SilentlyContinue)) { break }
    $reading = [FairBenchMemGuardMem]::Read()
    if ($reading) {
        if (($tick++ % 2) -eq 0) {
            try { [IO.File]::WriteAllText($alive, "$(Get-Date -Format s) free=$($reading[0]) left=$($reading[1])") } catch { }
        }
        $why = Test-MemoryRule ([double]$reading[0]) ([double]$reading[1])
        if ($why) {
            $victims = @(Get-BenchedTree)
            if ($victims.Count) {
                $what = ($victims | ForEach-Object { "$($_.Name) pid $($_.Id) $([int]($_.PrivateMemorySize64 / 1MB)) MB" }) -join '; '
                # The marker first: the runner must find it as soon as the build is gone.
                try {
                    [IO.File]::WriteAllText($marker, "$(Get-Date -Format s)`r`nreason: $why`r`nfree_ram_mb: $($reading[0])`r`ncommit_left_mb: $($reading[1])`r`nstopped: $what")
                } catch { }
                $victimsReversed = @($victims)
                [Array]::Reverse($victimsReversed)
                foreach ($victim in $victimsReversed) {
                    try { $victim.Kill() } catch { }
                }
                Say "STOPPED ($why): $what"
                Start-Sleep -Seconds 3
            }
            $script:Recent.Clear()
            $script:LowFor = 0.0
        }
    }
    Start-Sleep -Milliseconds ([int]($Step * 1000))
}
Remove-Item -LiteralPath $alive, $quit -Force -ErrorAction SilentlyContinue
Say 'watchdog ended with the bench'
