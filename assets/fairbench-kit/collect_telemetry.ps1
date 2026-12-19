<#
.SYNOPSIS
  1 Hz hardware/process telemetry sampler and PresentMon ETW metrics parser for fairbench-kit.

.DESCRIPTION
  Mode Sample:
    Polls every 1s using Win32 GlobalMemoryStatusEx, .NET Process working set / private bytes,
    PerformanceCounter CPU load/frequency, and nvidia-smi / amd-smi / Windows GPU counters.
    Writes unbuffered (AutoFlush) rows to hw_telemetry_pass<N>.csv until StopFile appears or
    the target process exits.

  Mode Metrics:
    Reads presentmon_pass<N>.csv and hw_telemetry_pass<N>.csv and emits metrics_pass<N>.json
    with Avg, Median, 1% Low, 0.1% Low, 0.01% Low FPS & frametimes (ms), stutter counts
    (>2x median, >33.3 ms, >50 ms, total hitch ms), PresentMode breakdown,
    MsBetweenDisplayChange / MsBetweenPresents ratio, Application vs Displayed frame counts,
    and hardware peaks/averages.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Sample', 'Metrics')][string]$Mode,
    [int]$TargetPid = 0,
    [string]$ProcessName = '',
    [string]$OutCsv = '',
    [string]$StopFile = '',
    [int]$IntervalMs = 1000,
    [string]$PresentMonCsv = '',
    [string]$HwCsv = '',
    [string]$OutJson = '',
    [string]$PassName = '',
    # Optional in-world measurement window start in PresentMon CSV TimeInMs.
    # -1 keeps the full pass (legacy). Frame-time/FPS/stutter/low metrics use
    # only rows at/after this time; raw row counters stay full-pass for gates.
    [double]$MeasureStartMs = -1
)

$ErrorActionPreference = 'Continue'
$Inv = [Globalization.CultureInfo]::InvariantCulture

if (-not ('FairBenchMem' -as [type])) {
    Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class FairBenchMem {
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

    public static void GetMemoryMb(out int commitMb, out int freeRamMb) {
        var st = new MEMORYSTATUSEX();
        if (GlobalMemoryStatusEx(st)) {
            ulong commitBytes = st.ullTotalPageFile - st.ullAvailPageFile;
            commitMb = (int)(commitBytes / 1048576UL);
            freeRamMb = (int)(st.ullAvailPhys / 1048576UL);
        } else {
            commitMb = -1;
            freeRamMb = -1;
        }
    }
}
'@
}

function Parse-Double([string]$v, [double]$fallback = [double]::NaN) {
    if ([string]::IsNullOrWhiteSpace($v) -or $v -eq 'NA' -or $v -eq 'N/A') { return $fallback }
    $d = 0.0
    if ([double]::TryParse($v.Trim(), [Globalization.NumberStyles]::Float, $Inv, [ref]$d) -and -not [double]::IsNaN($d) -and -not [double]::IsInfinity($d)) {
        return $d
    }
    return $fallback
}

function Get-Percentile([double[]]$sorted, [double]$q) {
    if (-not $sorted -or $sorted.Count -eq 0) { return $null }
    $idx = [int][math]::Floor($q * ($sorted.Count - 1))
    $idx = [math]::Max(0, [math]::Min($sorted.Count - 1, $idx))
    return $sorted[$idx]
}

function Invoke-CaptureWithTimeout([string]$FilePath, [string[]]$Arguments, [int]$TimeoutMs = 2000) {
    $outFile = [System.IO.Path]::GetTempFileName()
    $errFile = [System.IO.Path]::GetTempFileName()
    $proc = $null
    try {
        $proc = Start-Process -FilePath $FilePath -ArgumentList $Arguments -NoNewWindow -PassThru -RedirectStandardOutput $outFile -RedirectStandardError $errFile -ErrorAction Stop
        if (-not $proc.WaitForExit($TimeoutMs)) {
            try { $proc.Kill() } catch { }
            try { [void]$proc.WaitForExit(1000) } catch { }
            return $null
        }
        if ($proc.ExitCode -ne 0) { return $null }
        return (Get-Content -LiteralPath $outFile -Raw -ErrorAction SilentlyContinue)
    } catch {
        return $null
    } finally {
        if ($proc -and -not $proc.HasExited) { try { $proc.Kill() } catch { } }
        Remove-Item -LiteralPath $outFile, $errFile -Force -ErrorAction SilentlyContinue
    }
}

function Find-Num($node, [string[]]$names) {
    if ($null -eq $node) { return $null }
    if ($node -is [System.Collections.IEnumerable] -and $node -isnot [string]) { foreach ($x in $node) { $r = Find-Num $x $names; if ($null -ne $r) { return $r } }; return $null }
    if ($node -isnot [pscustomobject]) { return $null }
    foreach ($pr in $node.PSObject.Properties) {
        if (($pr.Name -replace '[^A-Za-z0-9]', '').ToLower() -in $names) {
            $v = $pr.Value; if ($v -is [pscustomobject] -and $v.PSObject.Properties['value']) { $v = $v.value }
            if ("$v" -match '^\s*(-?[\d.]+)') { return [double]$Matches[1] }
        }
    }
    foreach ($pr in $node.PSObject.Properties) { $r = Find-Num $pr.Value $names; if ($null -ne $r) { return $r } }
    $null
}

function Get-GpuSample {
    $vramUsed = -1; $vramTotal = -1; $coreClk = -1; $memClk = -1; $gpuLoad = -1; $powerW = -1.0; $tempC = -1.0; $hotspotC = -1.0
    $nv = $null
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        try {
            $nv = & nvidia-smi --query-gpu=memory.used,memory.total,clocks.current.graphics,clocks.current.memory,utilization.gpu,power.draw,temperature.gpu --format=csv,noheader,nounits 2>$null
        } catch { $nv = $null }
    }
    if ($nv -and ("$nv" -match '^\s*([\d.-]+),\s*([\d.-]+),\s*([\d.-]+),\s*([\d.-]+),\s*([\d.-]+),\s*([\d.-]+|\[N/A\]),\s*([\d.-]+)')) {
        $vramUsed  = [int](Parse-Double $Matches[1] -1)
        $vramTotal = [int](Parse-Double $Matches[2] -1)
        $coreClk   = [int](Parse-Double $Matches[3] -1)
        $memClk    = [int](Parse-Double $Matches[4] -1)
        $gpuLoad   = [int](Parse-Double $Matches[5] -1)
        $powerW    = [math]::Round((Parse-Double $Matches[6] -1.0), 2)
        $tempC     = [math]::Round((Parse-Double $Matches[7] -1.0), 1)
        return @($vramUsed, $vramTotal, $coreClk, $memClk, $gpuLoad, $powerW, $tempC, $hotspotC)
    }

    $amdCmd = Get-Command amd-smi -ErrorAction SilentlyContinue
    if ($amdCmd) {
        try {
            $amdRaw = Invoke-CaptureWithTimeout $amdCmd.Path @('metric', '--gpu', '0', '--usage', '--mem-usage', '--clock', '--power', '--temperature', '--json') 2000
            if ($amdRaw) {
                $j = $amdRaw | ConvertFrom-Json
                if ($j) {
                    $u = Find-Num $j @('gfxactivity', 'gpuutil', 'gpuutilization', 'gpuusage', 'gfxutilization')
                    $usedRaw = Find-Num $j @('vramused', 'usedvram', 'memoryused', 'memused')
                    $totRaw = Find-Num $j @('vramtotal', 'totalvram', 'memorytotal', 'memtotal')
                    $coreRaw = Find-Num $j @('gfxclock', 'gfxclk', 'coreclock', 'gpuclock')
                    $memRaw = Find-Num $j @('memclock', 'memclk', 'memoryclock')
                    $powerRaw = Find-Num $j @('averagesocketpower', 'socketpower', 'averagepower', 'power', 'ppower', 'gfxpower')
                    $tempRaw = Find-Num $j @('temperature', 'temp', 'edge', 'gputemp')
                    $hotRaw = Find-Num $j @('hotspot', 'junction', 'hotspottemperature', 'junctiontemperature')
                    $parsed = $false
                    if ($null -ne $usedRaw) { $vramUsed = [int]$usedRaw; if ($vramUsed -gt 1048576) { $vramUsed = [int]($vramUsed / 1MB) }; $parsed = $true }
                    if ($null -ne $totRaw) { $vramTotal = [int]$totRaw; if ($vramTotal -gt 1048576) { $vramTotal = [int]($vramTotal / 1MB) }; $parsed = $true }
                    if ($null -ne $u) { $gpuLoad = [int]$u; $parsed = $true }
                    if ($null -ne $coreRaw) { $coreClk = [int]$coreRaw; $parsed = $true }
                    if ($null -ne $memRaw) { $memClk = [int]$memRaw; $parsed = $true }
                    if ($null -ne $powerRaw) { $powerW = [math]::Round([double]$powerRaw, 2); $parsed = $true }
                    if ($null -ne $tempRaw) { $tempC = [math]::Round([double]$tempRaw, 1); $parsed = $true }
                    if ($null -ne $hotRaw) { $hotspotC = [math]::Round([double]$hotRaw, 1); $parsed = $true }
                    if ($parsed) { return @($vramUsed, $vramTotal, $coreClk, $memClk, $gpuLoad, $powerW, $tempC, $hotspotC) }
                }
            }
        } catch { }
    }
    try {
        $c = Get-Counter '\GPU Adapter Memory(*)\Dedicated Usage', '\GPU Engine(*engtype_3D)\Utilization Percentage' -ErrorAction Stop
        $mem = @($c.CounterSamples | Where-Object { $_.Path -like '*dedicated usage' })
        $eng = @($c.CounterSamples | Where-Object { $_.Path -like '*utilization percentage' })
        if ($mem.Count) { $vramUsed = [int](($mem | Measure-Object CookedValue -Maximum).Maximum / 1MB) }
        if ($eng.Count) { $gpuLoad = [int][math]::Min(100, ($eng | Measure-Object CookedValue -Sum).Sum) }
    } catch { }
    return @($vramUsed, $vramTotal, $coreClk, $memClk, $gpuLoad, $powerW, $tempC, $hotspotC)
}

if ($Mode -eq 'Sample') {
    if (-not $OutCsv) { throw 'OutCsv is required in Sample mode.' }
    $outDir = Split-Path -Parent $OutCsv
    if ($outDir) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

    $cpuCounter = $null
    $freqCounter = $null
    $baseCpuClk = 0
    try {
        $cpuCounter = New-Object System.Diagnostics.PerformanceCounter('Processor', '% Processor Time', '_Total')
        $null = $cpuCounter.NextValue()
    } catch { $cpuCounter = $null }
    try {
        $freqCounter = New-Object System.Diagnostics.PerformanceCounter('Processor Information', 'Processor Frequency', '_Total')
        $baseCpuClk = [int]$freqCounter.NextValue()
    } catch {
        try {
            $baseCpuClk = [int]((Get-CimInstance Win32_Processor -ErrorAction SilentlyContinue | Select-Object -First 1).MaxClockSpeed)
        } catch { $baseCpuClk = -1 }
    }
    $perfPctCounter = $null
    try {
        $perfPctCounter = New-Object System.Diagnostics.PerformanceCounter('Processor Information', '% Processor Performance', '_Total')
        $null = $perfPctCounter.NextValue()
    } catch { $perfPctCounter = $null }

    $sw = New-Object System.IO.StreamWriter($OutCsv, $false, [Text.Encoding]::UTF8)
    $sw.AutoFlush = $true
    $sw.WriteLine('timestamp_utc,elapsed_s,pid,dedicated_vram_mb,vram_total_mb,process_ws_mb,process_private_mb,system_commit_mb,free_ram_mb,gpu_core_clock_mhz,gpu_mem_clock_mhz,gpu_load_pct,board_power_w,gpu_temp_c,hotspot_temp_c,cpu_load_pct,cpu_clock_mhz')

    $startUtc = [DateTime]::UtcNow
    try {
        while ($true) {
            if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
            $loopBegan = [DateTime]::UtcNow

            $proc = $null
            if ($TargetPid -gt 0) {
                $proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
            }
            if (-not $proc -and $ProcessName) {
                $proc = Get-Process -Name $ProcessName -ErrorAction SilentlyContinue | Sort-Object WorkingSet64 -Descending | Select-Object -First 1
            }

            $wsMb = -1; $privMb = -1; $activePid = $TargetPid
            if ($proc) {
                try {
                    $proc.Refresh()
                    $activePid = $proc.Id
                    $wsMb = [int]($proc.WorkingSet64 / 1MB)
                    $privMb = [int]($proc.PrivateMemorySize64 / 1MB)
                } catch { }
            }

            $commitMb = 0; $freeRamMb = 0
            [FairBenchMem]::GetMemoryMb([ref]$commitMb, [ref]$freeRamMb)

            $g = Get-GpuSample
            $cpuLoad = -1.0
            if ($cpuCounter) {
                try { $cpuLoad = [math]::Round($cpuCounter.NextValue(), 1) } catch { $cpuLoad = -1.0 }
            }
            $cpuClk = $baseCpuClk
            if ($perfPctCounter -and $baseCpuClk -gt 0) {
                try {
                    $pct = $perfPctCounter.NextValue()
                    if ($pct -gt 0) { $cpuClk = [int][math]::Round($baseCpuClk * ($pct / 100.0)) }
                } catch { }
            }

            $nowUtc = [DateTime]::UtcNow
            $elapsed = [math]::Round(($nowUtc - $startUtc).TotalSeconds, 2)
            $line = [string]::Format($Inv, '{0},{1},{2},{3},{4},{5},{6},{7},{8},{9},{10},{11},{12},{13},{14},{15},{16}',
                $nowUtc.ToString('o'), $elapsed, $activePid,
                $g[0], $g[1], $wsMb, $privMb, $commitMb, $freeRamMb,
                $g[2], $g[3], $g[4], $g[5], $g[6], $g[7],
                $cpuLoad, $cpuClk)
            $sw.WriteLine($line)

            $spentMs = ([DateTime]::UtcNow - $loopBegan).TotalMilliseconds
            $sleepMs = [int][math]::Max(50, $IntervalMs - $spentMs)
            $slept = 0
            while ($slept -lt $sleepMs) {
                if ($StopFile -and (Test-Path -LiteralPath $StopFile)) { break }
                $chunk = [math]::Min(200, $sleepMs - $slept)
                Start-Sleep -Milliseconds $chunk
                $slept += $chunk
            }
        }
    } finally {
        $sw.Flush()
        $sw.Dispose()
        if ($cpuCounter) { $cpuCounter.Dispose() }
        if ($freqCounter) { $freqCounter.Dispose() }
        if ($perfPctCounter) { $perfPctCounter.Dispose() }
    }
    return
}

# --- Metrics mode -------------------------------------------------------------
if (-not $OutJson) { throw 'OutJson is required in Metrics mode.' }

$pmMetrics = [ordered]@{
    present                      = $false
    csvPath                      = $PresentMonCsv
    totalRows                    = 0
    validFrames                  = 0
    applicationFrames            = 0
    displayedFrames              = 0
    applicationFramePct          = $null
    avgFps                       = $null
    medianFps                    = $null
    low1Fps                      = $null
    low01Fps                     = $null
    low001Fps                    = $null
    avgMs                        = $null
    medianMs                     = $null
    p90Ms                        = $null
    p95Ms                        = $null
    p99Ms                        = $null
    low1Ms                       = $null
    low01Ms                      = $null
    low001Ms                     = $null
    minMs                        = $null
    maxMs                        = $null
    stutter                      = [ordered]@{
        gt2xMedianCount = 0
        gt33_3msCount   = 0
        gt50msCount     = 0
        gt100msCount    = 0
        totalHitchMs    = 0.0
    }
    presentModes                 = [ordered]@{}
    dominantPresentMode          = $null
    displayToPresentRatio        = [ordered]@{
        samples = 0
        median  = $null
        avg     = $null
        p95     = $null
        min     = $null
        max     = $null
    }
    measurementWindow            = [ordered]@{
        mode         = 'full_pass'
        startMs      = $null
        endMs        = $null
        windowRows   = 0
        excludedRows = 0
        windowSeconds = 0.0
    }
}

if ($PresentMonCsv -and (Test-Path -LiteralPath $PresentMonCsv)) {
    $pmMetrics.present = $true
    $ftList = New-Object System.Collections.Generic.List[double]
    $ratioList = New-Object System.Collections.Generic.List[double]
    $modeCounts = @{}
    $totalRows = 0
    $appFrames = 0
    $displayedFrames = 0
    $excludedWindowRows = 0
    $windowFirstMs = $null
    $windowLastMs = $null
    $windowFramesKept = 0
    $useWindow = ($MeasureStartMs -ge 0)

    $sr = New-Object System.IO.StreamReader($PresentMonCsv, [Text.Encoding]::UTF8, $true)
    try {
        $headerLine = $sr.ReadLine()
        if ($headerLine) {
            $cols = $headerLine -split ','
            $idx = @{}
            for ($i = 0; $i -lt $cols.Count; $i++) { $idx[$cols[$i].Trim()] = $i }
            $iPresents = if ($idx.ContainsKey('MsBetweenPresents')) { $idx['MsBetweenPresents'] } elseif ($idx.ContainsKey('FrameTime')) { $idx['FrameTime'] } else { -1 }
            $iDisp     = if ($idx.ContainsKey('MsBetweenDisplayChange')) { $idx['MsBetweenDisplayChange'] } else { -1 }
            $iMode     = if ($idx.ContainsKey('PresentMode')) { $idx['PresentMode'] } else { -1 }
            $iType     = if ($idx.ContainsKey('FrameType')) { $idx['FrameType'] } else { -1 }
            $iUntil    = if ($idx.ContainsKey('MsUntilDisplayed')) { $idx['MsUntilDisplayed'] } else { -1 }
            $iTime     = if ($idx.ContainsKey('TimeInMs')) { $idx['TimeInMs'] } else { -1 }
            if ($useWindow -and $iTime -lt 0) {
                # Older CSV without TimeInMs: cannot window; fall back to full pass.
                $useWindow = $false
            }

            while ($null -ne ($line = $sr.ReadLine())) {
                if ([string]::IsNullOrWhiteSpace($line)) { continue }
                $parts = $line -split ','
                $totalRows++

                $isApp = $true
                if ($iType -ge 0 -and $iType -lt $parts.Count) {
                    $ftType = $parts[$iType].Trim()
                    if ($ftType -and $ftType -ne 'Application' -and $ftType -ne 'NA') { $isApp = $false }
                }
                if ($isApp) { $appFrames++ }

                $isDisp = $false
                if ($iDisp -ge 0 -and $iDisp -lt $parts.Count) {
                    $dc = Parse-Double $parts[$iDisp] -1.0
                    if ($dc -gt 0.0) { $isDisp = $true }
                } elseif ($iUntil -ge 0 -and $iUntil -lt $parts.Count) {
                    $ud = Parse-Double $parts[$iUntil] -1.0
                    if ($ud -ge 0.0) { $isDisp = $true }
                }
                if ($isDisp) { $displayedFrames++ }

                if ($iMode -ge 0 -and $iMode -lt $parts.Count) {
                    $m = $parts[$iMode].Trim()
                    if ($m) {
                        if (-not $modeCounts.ContainsKey($m)) { $modeCounts[$m] = 0 }
                        $modeCounts[$m]++
                    }
                }

                $rowTimeMs = if ($iTime -ge 0 -and $iTime -lt $parts.Count) { Parse-Double $parts[$iTime] -1.0 } else { -1.0 }
                if ($iPresents -ge 0 -and $iPresents -lt $parts.Count) {
                    $bp = Parse-Double $parts[$iPresents] -1.0
                    if ($bp -gt 0.0) {
                        if ($iDisp -ge 0 -and $iDisp -lt $parts.Count) {
                            $dc = Parse-Double $parts[$iDisp] -1.0
                            if ($dc -gt 0.0) {
                                $ratioList.Add($dc / $bp)
                            }
                        }
                        $inWindow = $true
                        if ($useWindow -and $rowTimeMs -ge 0.0 -and $rowTimeMs -lt $MeasureStartMs) { $inWindow = $false }
                        if ($inWindow) {
                            $ftList.Add($bp)
                            $windowFramesKept++
                            if ($rowTimeMs -ge 0.0) {
                                if ($null -eq $windowFirstMs -or $rowTimeMs -lt $windowFirstMs) { $windowFirstMs = $rowTimeMs }
                                if ($null -eq $windowLastMs -or $rowTimeMs -gt $windowLastMs) { $windowLastMs = $rowTimeMs }
                            }
                        } else {
                            $excludedWindowRows++
                        }
                    }
                }
            }
        }
    } finally {
        $sr.Dispose()
    }

    $pmMetrics.totalRows = $totalRows
    $pmMetrics.applicationFrames = $appFrames
    $pmMetrics.displayedFrames = $displayedFrames
    if ($totalRows -gt 0) {
        $pmMetrics.applicationFramePct = [math]::Round(100.0 * $appFrames / $totalRows, 2)
    }
    $winSeconds = 0.0
    if ($useWindow) {
        if ($null -ne $windowLastMs) {
            $wStart = if ($null -ne $windowFirstMs) { [math]::Max($MeasureStartMs, $windowFirstMs) } else { $MeasureStartMs }
            $winSeconds = [math]::Max(0.0, ($windowLastMs - $MeasureStartMs) / 1000.0)
        }
        $pmMetrics.measurementWindow.mode = 'in_world'
        $pmMetrics.measurementWindow.startMs = [math]::Round($MeasureStartMs, 2)
        if ($null -ne $windowLastMs) { $pmMetrics.measurementWindow.endMs = [math]::Round($windowLastMs, 2) }
        $pmMetrics.measurementWindow.windowRows = $windowFramesKept
        $pmMetrics.measurementWindow.excludedRows = $excludedWindowRows
        $pmMetrics.measurementWindow.windowSeconds = [math]::Round($winSeconds, 2)
    } else {
        $pmMetrics.measurementWindow.windowRows = $windowFramesKept
        $pmMetrics.measurementWindow.excludedRows = 0
        if ($null -ne $windowLastMs -and $null -ne $windowFirstMs) {
            $pmMetrics.measurementWindow.windowSeconds = [math]::Round((($windowLastMs - $windowFirstMs) / 1000.0), 2)
        }
    }

    foreach ($k in ($modeCounts.Keys | Sort-Object { -$modeCounts[$_] })) {
        $pmMetrics.presentModes[$k] = $modeCounts[$k]
        if (-not $pmMetrics.dominantPresentMode) { $pmMetrics.dominantPresentMode = $k }
    }

    if ($ftList.Count -ge 2) {
        $arr = $ftList.ToArray()
        [Array]::Sort($arr)
        $n = $arr.Count
        $sumMs = 0.0
        foreach ($v in $arr) { $sumMs += $v }
        $avgMs = $sumMs / $n
        $medMs = Get-Percentile $arr 0.50
        $p90Ms = Get-Percentile $arr 0.90
        $p95Ms = Get-Percentile $arr 0.95
        $p99Ms = Get-Percentile $arr 0.99
        $p999Ms = Get-Percentile $arr 0.999
        $p9999Ms = Get-Percentile $arr 0.9999

        # Tail averages for 1%, 0.1%, 0.01% lows (worst N frametimes)
        $n1   = [math]::Max(1, [int][math]::Ceiling($n * 0.01))
        $n01  = [math]::Max(1, [int][math]::Ceiling($n * 0.001))
        $n001 = [math]::Max(1, [int][math]::Ceiling($n * 0.0001))
        $avgTail = {
            param($cnt)
            $s = 0.0
            for ($k = $n - $cnt; $k -lt $n; $k++) { $s += $arr[$k] }
            $s / $cnt
        }
        $low1TailMs   = & $avgTail $n1
        $low01TailMs  = & $avgTail $n01
        $low001TailMs = & $avgTail $n001

        $gt2x = 0; $gt33 = 0; $gt50 = 0; $gt100 = 0; $hitchMs = 0.0
        $hitchThresh = [math]::Max(33.3, 2.0 * $medMs)
        foreach ($v in $arr) {
            if ($v -gt (2.0 * $medMs)) { $gt2x++ }
            if ($v -gt 33.3) { $gt33++ }
            if ($v -gt 50.0) { $gt50++ }
            if ($v -gt 100.0) { $gt100++ }
            if ($v -gt $hitchThresh) { $hitchMs += ($v - $medMs) }
        }

        $pmMetrics.validFrames = $n
        $pmMetrics.avgMs       = [math]::Round($avgMs, 3)
        $pmMetrics.medianMs    = [math]::Round($medMs, 3)
        $pmMetrics.p90Ms       = [math]::Round($p90Ms, 3)
        $pmMetrics.p95Ms       = [math]::Round($p95Ms, 3)
        $pmMetrics.p99Ms       = [math]::Round($p99Ms, 3)
        $pmMetrics.low1Ms      = [math]::Round($p99Ms, 3)
        $pmMetrics.low01Ms     = [math]::Round($p999Ms, 3)
        $pmMetrics.low001Ms    = [math]::Round($p9999Ms, 3)
        $pmMetrics.minMs       = [math]::Round($arr[0], 3)
        $pmMetrics.maxMs       = [math]::Round($arr[-1], 3)

        $pmMetrics.avgFps      = [math]::Round(1000.0 / $avgMs, 2)
        $pmMetrics.medianFps   = [math]::Round(1000.0 / $medMs, 2)
        $pmMetrics.low1Fps     = [math]::Round(1000.0 / $low1TailMs, 2)
        $pmMetrics.low01Fps    = [math]::Round(1000.0 / $low01TailMs, 2)
        $pmMetrics.low001Fps   = [math]::Round(1000.0 / $low001TailMs, 2)

        $pmMetrics.stutter.gt2xMedianCount = $gt2x
        $pmMetrics.stutter.gt33_3msCount   = $gt33
        $pmMetrics.stutter.gt50msCount     = $gt50
        $pmMetrics.stutter.gt100msCount    = $gt100
        $pmMetrics.stutter.totalHitchMs    = [math]::Round($hitchMs, 1)
    }

    if ($ratioList.Count -ge 1) {
        $rarr = $ratioList.ToArray()
        [Array]::Sort($rarr)
        $rsum = 0.0
        foreach ($rv in $rarr) { $rsum += $rv }
        $pmMetrics.displayToPresentRatio.samples = $rarr.Count
        $pmMetrics.displayToPresentRatio.median  = [math]::Round((Get-Percentile $rarr 0.50), 4)
        $pmMetrics.displayToPresentRatio.avg     = [math]::Round(($rsum / $rarr.Count), 4)
        $pmMetrics.displayToPresentRatio.p95     = [math]::Round((Get-Percentile $rarr 0.95), 4)
        $pmMetrics.displayToPresentRatio.min     = [math]::Round($rarr[0], 4)
        $pmMetrics.displayToPresentRatio.max     = [math]::Round($rarr[-1], 4)
    }
}

$hwSummary = [ordered]@{
    present           = $false
    samples           = 0
    peakVramMb        = $null
    avgVramMb         = $null
    vramBudgetMb      = $null
    peakWorkingSetMb  = $null
    peakPrivateMb     = $null
    peakSystemCommitMb = $null
    minFreeRamMb      = $null
    avgGpuLoadPct     = $null
    peakGpuLoadPct    = $null
    avgGpuClockMhz    = $null
    peakGpuClockMhz   = $null
    avgMemClockMhz    = $null
    avgBoardPowerW    = $null
    peakBoardPowerW   = $null
    avgGpuTempC       = $null
    peakGpuTempC      = $null
    avgCpuLoadPct     = $null
    avgCpuClockMhz    = $null
}

if ($HwCsv -and (Test-Path -LiteralPath $HwCsv)) {
    $rows = @(Import-Csv -LiteralPath $HwCsv -ErrorAction SilentlyContinue)
    if ($rows.Count -gt 0) {
        $hwSummary.present = $true
        $hwSummary.samples = $rows.Count
        function Stat-Col([string]$col, [string]$agg) {
            $vals = @(foreach ($r in $rows) { $v = Parse-Double $r.$col -1.0; if ($v -ge 0) { $v } })
            if (-not $vals.Count) { return $null }
            $m = $vals | Measure-Object -Average -Minimum -Maximum
            switch ($agg) {
                'max' { [math]::Round($m.Maximum, 2) }
                'min' { [math]::Round($m.Minimum, 2) }
                'avg' { [math]::Round($m.Average, 2) }
            }
        }
        $hwSummary.peakVramMb         = Stat-Col 'dedicated_vram_mb' 'max'
        $hwSummary.avgVramMb          = Stat-Col 'dedicated_vram_mb' 'avg'
        $hwSummary.vramBudgetMb       = Stat-Col 'vram_total_mb' 'max'
        $hwSummary.peakWorkingSetMb   = Stat-Col 'process_ws_mb' 'max'
        $hwSummary.peakPrivateMb      = Stat-Col 'process_private_mb' 'max'
        $hwSummary.peakSystemCommitMb = Stat-Col 'system_commit_mb' 'max'
        $hwSummary.minFreeRamMb       = Stat-Col 'free_ram_mb' 'min'
        $hwSummary.avgGpuLoadPct      = Stat-Col 'gpu_load_pct' 'avg'
        $hwSummary.peakGpuLoadPct     = Stat-Col 'gpu_load_pct' 'max'
        $hwSummary.avgGpuClockMhz     = Stat-Col 'gpu_core_clock_mhz' 'avg'
        $hwSummary.peakGpuClockMhz    = Stat-Col 'gpu_core_clock_mhz' 'max'
        $hwSummary.avgMemClockMhz     = Stat-Col 'gpu_mem_clock_mhz' 'avg'
        $hwSummary.avgBoardPowerW     = Stat-Col 'board_power_w' 'avg'
        $hwSummary.peakBoardPowerW    = Stat-Col 'board_power_w' 'max'
        $hwSummary.avgGpuTempC        = Stat-Col 'gpu_temp_c' 'avg'
        $hwSummary.peakGpuTempC       = Stat-Col 'gpu_temp_c' 'max'
        $hwSummary.avgCpuLoadPct      = Stat-Col 'cpu_load_pct' 'avg'
        $hwSummary.avgCpuClockMhz     = Stat-Col 'cpu_clock_mhz' 'avg'
    }
}

$outObj = [ordered]@{
    pass          = $PassName
    generatedUtc  = ([DateTime]::UtcNow.ToString('o'))
    presentmon    = $pmMetrics
    hardware      = $hwSummary
}
$outDir = Split-Path -Parent $OutJson
if ($outDir) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }
$outObj | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $OutJson -Encoding utf8
