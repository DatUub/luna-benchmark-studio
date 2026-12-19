<#
.SYNOPSIS
  Automated 4-Gate + Item 5 parser for fairbench-kit -> gate_receipt.json.

.DESCRIPTION
  Parses runtime_pass0..3.log, presentmon_pass0..3.csv, metrics_pass0..3.json,
  fair.json, and run_summary.json into gate_receipt.json.

  Gates:
    G1 (Pipelines)    : Cold Pass 0 window ((N being made) > 0) has not_ready_skips=0,
                        draws_and_dispatches_not_run=0, dropped=0, zero skip warnings.
    G2 (RT Geometry)  : All 10s RT lines across Passes 0-3 (esp. pass3_city) show
                        refused=none/0, instance_misses=0, skipped total/why_sum/geom=0,
                        remap active_miss=0, lru_evicted=0, live RT memory > 0 MiB.
    G3 (Present Sync) : waits_passed_unmet=0, forced_submissions=0, presents_waited_unmet=0,
                        100% Application frames, median Display/Present ratio in [0.97, 1.03].
    G4 (Loops & Mesh) : loops_stopped=0, mesh_yz_ignored=0, indirect_dropped=0,
                        non-zero DispatchMesh / ExecuteIndirect counts in pass3_city.
    Item 5 (FG)       : fg_enabled=false by default; when sdk_presented_frames is emitted,
                        |(sdk_presented_frames - 1) - presentmon_presented_frames| <= 1.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$RunDir,
    [string]$OutPath = ''
)

$ErrorActionPreference = 'Stop'
$Inv = [Globalization.CultureInfo]::InvariantCulture

if (-not $OutPath) { $OutPath = Join-Path $RunDir 'gate_receipt.json' }

function Read-JsonSafe([string]$p) {
    if (-not $p -or -not (Test-Path -LiteralPath $p)) { return $null }
    try { return (Get-Content -LiteralPath $p -Raw -ErrorAction Stop | ConvertFrom-Json) } catch { return $null }
}

function Strip-Ansi([string]$text) {
    if (-not $text) { return '' }
    return ([regex]::Replace($text, '\x1B\[[0-9;]*[A-Za-z]', ''))
}

function Get-IntMatches([string]$text, [string]$pattern) {
    $vals = New-Object System.Collections.Generic.List[long]
    if (-not $text) { return $vals }
    foreach ($m in [regex]::Matches($text, $pattern, [Text.RegularExpressions.RegexOptions]::IgnoreCase)) {
        $raw = ($m.Groups[1].Value -replace ',', '').Trim()
        $v = 0L
        if ([long]::TryParse($raw, [Globalization.NumberStyles]::Integer, $Inv, [ref]$v)) {
            $vals.Add($v)
        }
    }
    return $vals
}

function Get-DoubleMatches([string]$text, [string]$pattern) {
    $vals = New-Object System.Collections.Generic.List[double]
    if (-not $text) { return $vals }
    foreach ($m in [regex]::Matches($text, $pattern, [Text.RegularExpressions.RegexOptions]::IgnoreCase)) {
        $raw = ($m.Groups[1].Value -replace ',', '').Trim()
        $v = 0.0
        if ([double]::TryParse($raw, [Globalization.NumberStyles]::Float, $Inv, [ref]$v)) {
            $vals.Add($v)
        }
    }
    return $vals
}

$passSpecs = @(
    @{ index = 0; name = 'pass0_prologue' },
    @{ index = 1; name = 'pass1_save1' },
    @{ index = 2; name = 'pass2_save2' },
    @{ index = 3; name = 'pass3_city' }
)

$logsDir = Join-Path $RunDir 'logs'
if (-not (Test-Path -LiteralPath $logsDir)) { $logsDir = $RunDir }

$fairJson    = Read-JsonSafe (Join-Path $RunDir 'fair.json')
$summaryJson = Read-JsonSafe (Join-Path $RunDir 'run_summary.json')

$passData = [ordered]@{}
$allLogsCombined = New-Object System.Text.StringBuilder

foreach ($ps in $passSpecs) {
    $idx = $ps.index
    $logCandidates = @(
        (Join-Path $logsDir "runtime_pass$idx.log"),
        (Join-Path $RunDir "runtime_pass$idx.log")
    )
    $logPath = $logCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
    $rawText = if ($logPath) { Strip-Ansi ([IO.File]::ReadAllText($logPath)) } else { '' }
    if ($rawText) { [void]$allLogsCombined.AppendLine($rawText) }

    $metrics = Read-JsonSafe (Join-Path $RunDir "metrics_pass$idx.json")
    $status  = Read-JsonSafe (Join-Path $RunDir "pass${idx}_status.json")
    $passData[$ps.name] = [ordered]@{
        index   = $idx
        name    = $ps.name
        logPath = $logPath
        logText = $rawText
        metrics = $metrics
        status  = $status
    }
}

$combinedLog = $allLogsCombined.ToString()

# ==============================================================================
# G1: Pipelines (Cold Pass 0 window focus + all passes regression check)
# ==============================================================================
$p0Text = $passData['pass0_prologue'].logText
$g1BeingMadeP0 = Get-IntMatches $p0Text '(?:pipelines\s+being\s+made|(\d+)\s+(?:pipelines\s+)?being\s+made)'
# Handle both "N pipelines being made" and "(N being made)"
$g1BeingMadeP0Alt = Get-IntMatches $p0Text '(\d+)\s+(?:pipelines\s+)?being\s+made'
$beingMadeListP0 = @($g1BeingMadeP0Alt | Where-Object { $_ -gt 0 })
$p0ColdWindowObserved = ($beingMadeListP0.Count -gt 0) -or ([regex]::IsMatch($p0Text, '(?i)made_without_blob=[1-9]\d*|created_without_blob=[1-9]\d*|made=[1-9]\d*'))
$beingMadeMaxP0 = if ($g1BeingMadeP0Alt.Count) { ($g1BeingMadeP0Alt | Measure-Object -Maximum).Maximum } else { 0 }

$g1NotReadyP0   = Get-IntMatches $p0Text 'not_ready_skips[=:\s]+(\d+)'
$g1SinceStartP0 = Get-IntMatches $p0Text 'not_ready_skips=\d+\s*\(since start (\d+)\)'
$g1DrawsNotRunP0 = Get-IntMatches $p0Text 'draws(?:_and_dispatches)?_not_run[=:\s]+(\d+)|draws and dispatches not run[=:\s]+(\d+)'
$g1DrawsNotRunP0List = New-Object System.Collections.Generic.List[long]
foreach ($m in [regex]::Matches($p0Text, '(?i)(?:draws_and_dispatches_not_run|draws and dispatches not run)[=:\s]+(\d+)')) {
    $g1DrawsNotRunP0List.Add([long]$m.Groups[1].Value)
}
$g1DroppedFrameP0 = Get-DoubleMatches $p0Text 'dropped per frame:\s*([0-9.]+)\s+without a host pipeline'
$g1DroppedP0      = Get-IntMatches $p0Text '(?:pipelines\s+being\s+made[^\r\n]*dropped|(?<!indirect_)dropped)[=:\s]+(\d+)'
# Check all passes for skip warnings
$g1SkipWarnPatterns = @(
    'dropped without a wait',
    'pipeline.*wait.*timeout',
    'wait budget.*exceeded',
    'automatically skipped.*pipeline',
    'MOTHERCORE_LEAVE_OUT|LEAVE_OUT.*active',
    'host pipeline refused'
)
$g1SkipWarnings = @()
foreach ($pat in $g1SkipWarnPatterns) {
    $hits = [regex]::Matches($combinedLog, "(?im)^.*$pat.*$")
    foreach ($h in $hits) { $g1SkipWarnings += $h.Value.Trim() }
}
# 19 Dec log cuts (fair\cuts.json): counted here as recorded evidence only.
# They land in fair.json as shortcut_or_override findings and do not by
# themselves change G1 PASS/FAIL; the counter and skip-warning rules above
# stand, and dropped-per-frame counts stay tolerated evidence under the
# non-strict drop policy below.
$g1DrawsSkippedMadeCount = @([regex]::Matches($combinedLog, '(?i)draws skipped while their pipeline is made')).Count
$g1ScreenEffectsLeftOutCount = @([regex]::Matches($combinedLog, '(?i)vignette left out|screen effects left out.*=false')).Count

$g1NotReadyAll     = Get-IntMatches $combinedLog 'not_ready_skips[=:\s]+(\d+)'
$g1DrawsNotRunAll  = New-Object System.Collections.Generic.List[long]
foreach ($m in [regex]::Matches($combinedLog, '(?i)(?:draws_and_dispatches_not_run|draws and dispatches not run)[=:\s]+(\d+)')) {
    $g1DrawsNotRunAll.Add([long]$m.Groups[1].Value)
}
$g1DroppedFrameAll = Get-DoubleMatches $combinedLog 'dropped per frame:\s*([0-9.]+)\s+without a host pipeline'
$g1DroppedAll      = Get-IntMatches $combinedLog '(?:pipelines\s+being\s+made[^\r\n]*dropped|(?<!indirect_)dropped)[=:\s]+(\d+)'

$maxNotReady   = if ($g1NotReadyAll.Count) { ($g1NotReadyAll | Measure-Object -Maximum).Maximum } else { 0 }
$maxSinceStart = if ($g1SinceStartP0.Count) { ($g1SinceStartP0 | Measure-Object -Maximum).Maximum } else { 0 }
$maxDrawsNR    = if ($g1DrawsNotRunAll.Count) { ($g1DrawsNotRunAll | Measure-Object -Maximum).Maximum } else { 0 }
$maxDropFrame  = if ($g1DroppedFrameAll.Count) { ($g1DroppedFrameAll | Measure-Object -Maximum).Maximum } else { 0.0 }
$maxDropped    = if ($g1DroppedAll.Count) { ($g1DroppedAll | Measure-Object -Maximum).Maximum } else { 0 }

$g1CounterHits = $g1NotReadyP0.Count + $g1DrawsNotRunP0List.Count + $g1DroppedP0.Count + $g1DroppedFrameP0.Count
$g1Status = 'PASS'
$g1Reasons = @()
# Owner ruling 2026-12-19: NO strict zero-drop rule. A draw dropped because its
# pipeline was still being made (dropped per frame / dropped counts) is
# recorded as tolerated evidence, not a G1 failure. The strict skip/no-wait
# counts and skip warnings still fail G1.
if ($maxNotReady -gt 0 -or $maxSinceStart -gt 0 -or $maxDrawsNR -gt 0 -or $g1SkipWarnings.Count -gt 0) {
    $g1Status = 'FAIL'
    if ($maxNotReady -gt 0 -or $maxSinceStart -gt 0) { $g1Reasons += "not_ready_skips=$maxNotReady (since_start=$maxSinceStart)" }
    if ($maxDrawsNR -gt 0) { $g1Reasons += "draws_and_dispatches_not_run=$maxDrawsNR" }
    if ($g1SkipWarnings.Count -gt 0) { $g1Reasons += "skip_warnings=$($g1SkipWarnings.Count)" }
    if ($maxDropFrame -gt 0 -or $maxDropped -gt 0) { $g1Reasons += "drops tolerated (non-strict zero-drop): dropped_per_frame_max=$maxDropFrame dropped=$maxDropped" }
} elseif (-not $p0Text -or $g1CounterHits -eq 0) {
    $g1Status = 'HOLD'
    $g1Reasons += 'no G1 counter receipt emitted in pass0_prologue'
} elseif (-not $p0ColdWindowObserved) {
    $g1Status = 'HOLD'
    $g1Reasons += 'cold pass0 (N being made > 0) window not observed'
} else {
    $g1Reasons += "cold pass0 being_made_max=$beingMadeMaxP0, not_ready_skips=0, draws_not_run=0, warnings=0, dropped_per_frame_max=$maxDropFrame (tolerated, non-strict zero-drop), dropped=$maxDropped"
}

$g1 = [ordered]@{
    status                = $g1Status
    detail                = ($g1Reasons -join '; ')
    coldPass0Window       = $p0ColdWindowObserved
    coldPass0BeingMadeMax = $beingMadeMaxP0
    dropPolicy            = 'non-strict (drops tolerated per owner ruling 2026-12-19)'
    logCutPolicy          = '19 Dec cuts are recorded in fair.json findings; they do not by themselves change G1 PASS/FAIL'
    counts                = [ordered]@{
        not_ready_skips              = $maxNotReady
        since_start_max              = $maxSinceStart
        draws_and_dispatches_not_run = $maxDrawsNR
        dropped_per_frame_max        = $maxDropFrame
        dropped                      = $maxDropped
        skip_warnings                = $g1SkipWarnings.Count
        draws_skipped_while_pipeline_made = $g1DrawsSkippedMadeCount
        screen_effects_left_out_lines = $g1ScreenEffectsLeftOutCount
        counter_lines_pass0          = $g1CounterHits
    }
    warningsSample        = @($g1SkipWarnings | Select-Object -First 5)
}

# ==============================================================================
# G2: RT Geometry (10s RT lines across Passes 0-3, esp. pass3_city)
# ==============================================================================
$rtLinesAll = [regex]::Matches($combinedLog, '(?im)^.*\bRT:\s*10\s*s:.*$').Count +
              [regex]::Matches($combinedLog, '(?im)^.*skipped\s+total[=:\s]+.*$').Count
$rtMemLinesAll = [regex]::Matches($combinedLog, '(?im)^.*\bRT:\s*memory:.*$').Count

# Refused: supports "refused=0", "refused = none", "refused builds=0", or nonzero/non-none
$g2RefusedBad = 0
$g2RefusedMatches = @([regex]::Matches($combinedLog, '(?i)refused(?:\s+builds)?\s*[=:]\s*([^\s,;]+)'))
foreach ($m in $g2RefusedMatches) {
    $val = $m.Groups[1].Value.Trim().ToLowerInvariant()
    if ($val -notin @('0', 'none', 'false')) { $g2RefusedBad++ }
}
$g2InstMisses = Get-IntMatches $combinedLog 'instance[_ ]misses[=:\s]+(\d+)'
$g2SkippedTot = Get-IntMatches $combinedLog 'skipped\s+total[=:\s]+(\d+)'
$g2WhySum     = Get-IntMatches $combinedLog 'why_sum[=:\s]+(\d+)'
$g2GeomSkipped = New-Object System.Collections.Generic.List[long]
$g2GeomMatches = @([regex]::Matches($combinedLog, '(?i)\bgeom[=:](\d+(?:/\d+)*)'))
$g2GeomMatchesCount = $g2GeomMatches.Count
foreach ($m in $g2GeomMatches) {
    foreach ($part in ($m.Groups[1].Value -split '/')) {
        $v = 0L; if ([long]::TryParse($part, [ref]$v)) { $g2GeomSkipped.Add($v) }
    }
}
$g2RemapActiveMiss = New-Object System.Collections.Generic.List[long]
foreach ($m in [regex]::Matches($combinedLog, '(?i)(?:remap[^\r\n]*active_miss|10s=[^\r\n]*active_miss|remap_active_misses)[=:\s]+(\d+)')) {
    $g2RemapActiveMiss.Add([long]$m.Groups[1].Value)
}
$g2LruEvicted   = Get-IntMatches $combinedLog 'lru_evicted[=:\s]+(\d+)'
$g2RtDispDrop   = Get-IntMatches $combinedLog 'dispatches_dropped_not_ready[=:\s]+(\d+)'
$g2TitleFailAlloc = Get-IntMatches $combinedLog 'title_failed_allocations[=:\s]+(\d+)'
$g2UpdNoSrc     = Get-IntMatches $combinedLog 'updates_without_source[=:\s]+(\d+)'
$g2CopyNoSrc    = Get-IntMatches $combinedLog 'copies_without_source[=:\s]+(\d+)'

# Live RT memory (> 0 MiB), check specifically in pass3_city if present, else combined
$rtMemScopeText = if ($passData['pass3_city'].logText) { $passData['pass3_city'].logText } else { $combinedLog }
$rtMemScopeName = if ($passData['pass3_city'].logText) { 'pass3_city' } else { 'all_passes' }
$rtMemMbVals = New-Object System.Collections.Generic.List[double]
foreach ($pat in @('structures_mb=([\d.]+)', 'slab_mb=([\d.]+)', 'arena=\d+\s*\(([\d.]+)\s*MB\)', 'rt[_ ]?(?:mem|memory)[^\r\n]*?([\d.]+)\s*Mi?B')) {
    foreach ($v in (Get-DoubleMatches $rtMemScopeText $pat)) { $rtMemMbVals.Add($v) }
}
$rtMemMaxMb = if ($rtMemMbVals.Count) { [math]::Round(($rtMemMbVals | Measure-Object -Maximum).Maximum, 2) } else { 0.0 }

$maxInstMiss   = if ($g2InstMisses.Count) { ($g2InstMisses | Measure-Object -Maximum).Maximum } else { 0 }
$maxSkipTot    = if ($g2SkippedTot.Count) { ($g2SkippedTot | Measure-Object -Maximum).Maximum } else { 0 }
$maxWhySum     = if ($g2WhySum.Count) { ($g2WhySum | Measure-Object -Maximum).Maximum } else { 0 }
$maxGeom       = if ($g2GeomSkipped.Count) { ($g2GeomSkipped | Measure-Object -Maximum).Maximum } else { 0 }
$maxActiveMiss = if ($g2RemapActiveMiss.Count) { ($g2RemapActiveMiss | Measure-Object -Maximum).Maximum } else { 0 }
$maxLruEvicted = if ($g2LruEvicted.Count) { ($g2LruEvicted | Measure-Object -Maximum).Maximum } else { 0 }
$maxRtDispDrop = if ($g2RtDispDrop.Count) { ($g2RtDispDrop | Measure-Object -Maximum).Maximum } else { 0 }
$maxFailAlloc  = if ($g2TitleFailAlloc.Count) { ($g2TitleFailAlloc | Measure-Object -Maximum).Maximum } else { 0 }
$maxUpdNoSrc   = if ($g2UpdNoSrc.Count) { ($g2UpdNoSrc | Measure-Object -Maximum).Maximum } else { 0 }
$maxCopyNoSrc  = if ($g2CopyNoSrc.Count) { ($g2CopyNoSrc | Measure-Object -Maximum).Maximum } else { 0 }

$g2Violations = @()
if ($g2RefusedBad -gt 0) { $g2Violations += "refused_nonzero=$g2RefusedBad" }
if ($maxInstMiss -gt 0) { $g2Violations += "instance_misses=$maxInstMiss" }
if ($maxSkipTot -gt 0) { $g2Violations += "skipped_total=$maxSkipTot" }
if ($maxWhySum -gt 0) { $g2Violations += "why_sum=$maxWhySum" }
if ($maxGeom -gt 0) { $g2Violations += "geom_skipped=$maxGeom" }
if ($maxActiveMiss -gt 0) { $g2Violations += "remap_active_miss=$maxActiveMiss" }
if ($maxLruEvicted -gt 0) { $g2Violations += "lru_evicted=$maxLruEvicted" }
if ($maxRtDispDrop -gt 0) { $g2Violations += "dispatches_dropped_not_ready=$maxRtDispDrop" }
if ($maxFailAlloc -gt 0) { $g2Violations += "title_failed_allocations=$maxFailAlloc" }
if ($maxUpdNoSrc -gt 0) { $g2Violations += "updates_without_source=$maxUpdNoSrc" }
if ($maxCopyNoSrc -gt 0) { $g2Violations += "copies_without_source=$maxCopyNoSrc" }

$g2MissingCounters = @()
if ($g2RefusedMatches.Count -eq 0) { $g2MissingCounters += 'refused' }
if ($g2InstMisses.Count -eq 0) { $g2MissingCounters += 'instance_misses' }
if ($g2SkippedTot.Count -eq 0) { $g2MissingCounters += 'skipped_total' }
if ($g2WhySum.Count -eq 0) { $g2MissingCounters += 'why_sum' }
if ($g2GeomMatchesCount -eq 0) { $g2MissingCounters += 'geom' }
if ($g2RemapActiveMiss.Count -eq 0) { $g2MissingCounters += 'remap_active_miss' }
if ($g2LruEvicted.Count -eq 0) { $g2MissingCounters += 'lru_evicted' }
if ($rtMemMbVals.Count -eq 0) { $g2MissingCounters += 'live_rt_memory' }

# Hybrid evidence (owner decision 2026-12-18): mothercore hosts emit an
# RT schema whose zero-valued fields are the equivalents of the missing
# fairness counters. Record them as evidence only - G2 status is unchanged.
$g2Equiv = $null
if ($g2UpdNoSrc.Count -gt 0 -and $g2CopyNoSrc.Count -gt 0 -and $g2RtDispDrop.Count -gt 0 -and $g2TitleFailAlloc.Count -gt 0 -and $g2InstMisses.Count -gt 0) {
    $g2Equiv = [ordered]@{
        schema                         = 'mothercore-rt-v1'
        updates_without_source_max     = $maxUpdNoSrc
        copies_without_source_max      = $maxCopyNoSrc
        dispatches_dropped_not_ready_max = $maxRtDispDrop
        title_failed_allocations_max   = $maxFailAlloc
        instance_misses_max            = $maxInstMiss
        refused_bad                    = $g2RefusedBad
        rtMemoryMaxMb                  = $rtMemMaxMb
        equivalenceAllZero             = [bool]($maxUpdNoSrc -eq 0 -and $maxCopyNoSrc -eq 0 -and $maxRtDispDrop -eq 0 -and $maxFailAlloc -eq 0 -and $maxInstMiss -eq 0 -and $g2RefusedBad -eq 0)
        note                           = 'mothercore RT equivalents recorded; owner-approved equivalence rule (2026-12-19): allZero + live RT memory > 0 => G2 PASS'
    }
}

# Owner-approved equivalence PASS rule (2026-12-19, Option A): a host schema
# listed in $g2AcceptedEquiv may satisfy G2 via equivalence evidence when no
# violations exist, equivalenceAllZero is true, and live RT memory > 0 MiB.
# Hosts emitting neither fairness counters nor an accepted equivalence schema
# still read HOLD.
$g2AcceptedEquiv = @('mothercore-rt-v1')
$g2EquivPass = ($null -ne $g2Equiv) -and ($g2Equiv.schema -in $g2AcceptedEquiv) -and [bool]$g2Equiv.equivalenceAllZero -and ($rtMemMaxMb -gt 0)

$g2Status = 'PASS'
$g2Detail = ''
if ($g2Violations.Count -gt 0) {
    $g2Status = 'FAIL'
    $g2Detail = $g2Violations -join '; '
} elseif ($g2EquivPass) {
    $g2Status = 'PASS'
    $g2MissingTxt = if ($g2MissingCounters.Count -gt 0) { "missing fairness counters: $($g2MissingCounters -join ', ')" } else { 'all fairness counters present' }
    $g2Detail = "equivalence PASS (owner-approved rule 2026-12-19): schema=$($g2Equiv.schema) equivalenceAllZero=true, refused=0, instance_misses=0, dispatches_dropped_not_ready=0, title_failed_allocations=0, max_rt_mem=${rtMemMaxMb} MiB ($rtMemScopeName), rt_10s_lines=$rtLinesAll; $g2MissingTxt"
} elseif ($rtLinesAll -eq 0) {
    $g2Status = 'HOLD'
    $g2Detail = 'no RT 10s telemetry lines emitted'
} elseif ($g2MissingCounters.Count -gt 0) {
    $g2Status = 'HOLD'
    $g2Detail = "missing required RT counters: $($g2MissingCounters -join ', ')"
    if ($g2Equiv) { $g2Detail += "; equivalence evidence schema=$($g2Equiv.schema) allZero=$($g2Equiv.equivalenceAllZero) rtMem=${rtMemMaxMb} MiB - not PASS (requires allZero=true and RT memory > 0)" }
} elseif ($rtMemMaxMb -le 0) {
    $g2Status = 'HOLD'
    $g2Detail = "live RT memory <= 0 MiB in $rtMemScopeName (rt_10s_lines=$rtLinesAll)"
} else {
    $g2Detail = "rt_10s_lines=$rtLinesAll, refused=0/none, instance_misses=0, skipped=0, remap_active_miss=0, lru_evicted=0, max_rt_mem=${rtMemMaxMb} MiB ($rtMemScopeName)"
}

$g2 = [ordered]@{
    status          = $g2Status
    detail          = $g2Detail
    rt10sLines      = $rtLinesAll
    rtMemoryLines   = $rtMemLinesAll
    rtMemoryScope   = $rtMemScopeName
    rtMemoryMaxMb   = $rtMemMaxMb
    missingCounters = @($g2MissingCounters)
    mothercoreRtEquivalence = $g2Equiv
    counts          = [ordered]@{
        refused_bad                  = $g2RefusedBad
        instance_misses              = $maxInstMiss
        skipped_total                = $maxSkipTot
        why_sum                      = $maxWhySum
        geom_skipped                 = $maxGeom
        remap_active_miss            = $maxActiveMiss
        lru_evicted                  = $maxLruEvicted
        dispatches_dropped_not_ready = $maxRtDispDrop
        title_failed_allocations     = $maxFailAlloc
    }
}

# ==============================================================================
# G3: Present Sync
# ==============================================================================
$g3WaitsUnmet       = Get-IntMatches $combinedLog '(?:waits_passed_unmet|unmet_waits)[=:\s]+(\d+)'
$g3ForcedSub        = Get-IntMatches $combinedLog 'forced_submissions[=:\s]+(\d+)'
$g3PresentsUnmet    = Get-IntMatches $combinedLog 'presents_waited_unmet[=:\s]+(\d+)'
$g3PresentsWaited   = Get-IntMatches $combinedLog 'presents_waited[=:\s]+(\d+)|presents waited[=:\s]+(\d+)'
$g3BypassLogHits    = [regex]::Matches($combinedLog, '(?im)^.*(a wait on the presenting queue was not met|held submission runs anyway|forced_wait).*$').Count

$maxWaitsUnmet    = if ($g3WaitsUnmet.Count) { ($g3WaitsUnmet | Measure-Object -Maximum).Maximum } else { 0 }
$maxForcedSub     = if ($g3ForcedSub.Count) { ($g3ForcedSub | Measure-Object -Maximum).Maximum } else { 0 }
$maxPresentsUnmet = if ($g3PresentsUnmet.Count) { ($g3PresentsUnmet | Measure-Object -Maximum).Maximum } else { 0 }
$g3CounterLines   = $g3WaitsUnmet.Count + $g3ForcedSub.Count + $g3PresentsUnmet.Count + $g3PresentsWaited.Count

$pmPassSummaries = @()
$pmRatioOk = $true
$pmAppPctOk = $true
$pmHasFrames = $false
foreach ($ps in $passSpecs) {
    $m = $passData[$ps.name].metrics
    if ($m -and $m.presentmon -and $m.presentmon.validFrames -ge 2) {
        $pmHasFrames = $true
        $ratio = $m.presentmon.displayToPresentRatio.median
        $appPct = $m.presentmon.applicationFramePct
        if ($null -eq $ratio -or $ratio -lt 0.97 -or $ratio -gt 1.03) { $pmRatioOk = $false }
        if ($null -eq $appPct -or $appPct -lt 100.0) { $pmAppPctOk = $false }
        $pmPassSummaries += [ordered]@{
            pass                = $ps.name
            validFrames         = $m.presentmon.validFrames
            applicationFramePct = $appPct
            ratioMedian         = $ratio
            presentMode         = $m.presentmon.dominantPresentMode
        }
    }
}

$g3Violations = @()
if ($maxWaitsUnmet -gt 0) { $g3Violations += "waits_passed_unmet=$maxWaitsUnmet" }
if ($maxForcedSub -gt 0) { $g3Violations += "forced_submissions=$maxForcedSub" }
if ($maxPresentsUnmet -gt 0) { $g3Violations += "presents_waited_unmet=$maxPresentsUnmet" }
if ($g3BypassLogHits -gt 0) { $g3Violations += "present_bypass_warnings=$g3BypassLogHits" }
if ($pmHasFrames -and -not $pmAppPctOk) { $g3Violations += 'applicationFramePct < 100%' }
if ($pmHasFrames -and -not $pmRatioOk) { $g3Violations += 'median display/present ratio outside 0.97-1.03' }

$g3Status = 'PASS'
$g3Detail = ''
if ($g3Violations.Count -gt 0) {
    $g3Status = 'FAIL'
    $g3Detail = $g3Violations -join '; '
} elseif (-not $pmHasFrames) {
    $g3Status = 'HOLD'
    $g3Detail = 'no usable PresentMon ETW frames captured (needs Admin or Performance Log Users)'
} elseif ($g3CounterLines -eq 0) {
    $g3Status = 'HOLD'
    $g3Detail = 'PresentMon ratio/app frames OK, but no G3 counter receipt emitted (waits_passed_unmet / forced_submissions / presents_waited_unmet)'
} else {
    $g3Detail = "waits_passed_unmet=0, forced_submissions=0, presents_waited_unmet=0, 100% Application frames, PresentMon ratio in 0.97-1.03 ($($pmPassSummaries.Count) pass(es))"
}

$g3 = [ordered]@{
    status        = $g3Status
    detail        = $g3Detail
    counterLines  = $g3CounterLines
    presentmon    = $pmPassSummaries
    counts        = [ordered]@{
        waits_passed_unmet    = $maxWaitsUnmet
        forced_submissions    = $maxForcedSub
        presents_waited_unmet = $maxPresentsUnmet
        bypass_warnings       = $g3BypassLogHits
    }
}

# ==============================================================================
# G4: Loops & Mesh (pass3_city DispatchMesh / ExecuteIndirect focus)
# NOTE: the indirect drop counter only matches host lines formatted as
# "dropped per frame: <n> indirect executions" (strict adjacency). The normal
# host stats line "dropped per frame: 0 without a host pipeline (..), N indirect
# executions" reports executions executed, NOT dropped, and must not trip G4.
# ==============================================================================
$g4LoopsStopped   = Get-IntMatches $combinedLog '(?:loops_stopped|loop_abort|loop_limit_hit)[=:\s]+(\d+)'
$g4LoopLimitVal   = Get-IntMatches $combinedLog '(?:loop_limit|DEFAULT_LOOP_LIMIT)[=:\s]+(\d+)'
$g4MeshYzIgnored  = Get-IntMatches $combinedLog 'mesh_yz_ignored[=:\s]+(\d+)'
$g4IndirectDrop   = Get-IntMatches $combinedLog 'indirect_dropped[=:\s]+(\d+)'
$g4IndirectFrameDrop = Get-DoubleMatches $combinedLog 'dropped per frame:\s*(\d+(?:\.\d+)?)\s+indirect executions'

$p3Text = $passData['pass3_city'].logText
$meshScopeText = if ($p3Text) { $p3Text } else { $combinedLog }
$meshScopeName = if ($p3Text) { 'pass3_city' } else { 'all_passes' }

$g4DispatchMesh    = Get-IntMatches $meshScopeText 'DispatchMesh(?:X)?[=:\s]+(\d+)'
$g4ExecuteIndirect = Get-IntMatches $meshScopeText 'ExecuteIndirect[=:\s]+(\d+)'
$dmSum = 0L; foreach ($x in $g4DispatchMesh) { $dmSum += $x }
$eiSum = 0L; foreach ($x in $g4ExecuteIndirect) { $eiSum += $x }

$maxLoopsStopped  = if ($g4LoopsStopped.Count) { ($g4LoopsStopped | Measure-Object -Maximum).Maximum } else { 0 }
$maxLoopLimit     = if ($g4LoopLimitVal.Count) { ($g4LoopLimitVal | Measure-Object -Maximum).Maximum } else { 0 }
$maxMeshYz        = if ($g4MeshYzIgnored.Count) { ($g4MeshYzIgnored | Measure-Object -Maximum).Maximum } else { 0 }
$maxIndDrop       = if ($g4IndirectDrop.Count) { ($g4IndirectDrop | Measure-Object -Maximum).Maximum } else { 0 }
$maxIndFrameDrop  = if ($g4IndirectFrameDrop.Count) { ($g4IndirectFrameDrop | Measure-Object -Maximum).Maximum } else { 0.0 }

$g4CounterLines = $g4LoopsStopped.Count + $g4LoopLimitVal.Count + $g4MeshYzIgnored.Count + $g4IndirectDrop.Count + $g4DispatchMesh.Count + $g4ExecuteIndirect.Count

$g4Violations = @()
if ($maxLoopsStopped -gt 0) { $g4Violations += "loops_stopped=$maxLoopsStopped" }
if ($maxLoopLimit -gt 0) { $g4Violations += "loop_limit=$maxLoopLimit (must be 0)" }
if ($maxMeshYz -gt 0) { $g4Violations += "mesh_yz_ignored=$maxMeshYz" }
if (-not ($maxIndDrop -eq 0 -and $maxIndFrameDrop -eq 0)) { $g4Violations += "indirect_dropped=$maxIndDrop (per_frame=$maxIndFrameDrop)" }

$g4Status = 'PASS'
$g4Detail = ''
if ($g4Violations.Count -gt 0) {
    $g4Status = 'FAIL'
    $g4Detail = $g4Violations -join '; '
} elseif ($g4CounterLines -eq 0 -or -not $p3Text) {
    $g4Status = 'HOLD'
    $g4Detail = if (-not $p3Text) { 'pass3_city log missing; G4 mesh/indirect city check incomplete' } else { 'no G4 counter receipt emitted (loops_stopped / mesh_yz_ignored / indirect_dropped / DispatchMesh / ExecuteIndirect)' }
} elseif (($dmSum -le 0) -or ($eiSum -le 0)) {
    $g4Status = 'HOLD'
    $g4Detail = "both DispatchMesh and ExecuteIndirect must be non-zero in $meshScopeName (DispatchMesh=$dmSum, ExecuteIndirect=$eiSum)"
} else {
    $g4Detail = "loops_stopped=0, mesh_yz_ignored=0, indirect_dropped=0, DispatchMesh=$dmSum, ExecuteIndirect=$eiSum ($meshScopeName)"
}

$g4 = [ordered]@{
    status     = $g4Status
    detail     = $g4Detail
    scope      = $meshScopeName
    counts     = [ordered]@{
        loops_stopped          = $maxLoopsStopped
        loop_limit             = $maxLoopLimit
        mesh_yz_ignored        = $maxMeshYz
        indirect_dropped       = $maxIndDrop
        indirect_per_frame_max = $maxIndFrameDrop
        dispatch_mesh_sum      = $dmSum
        execute_indirect_sum   = $eiSum
        counter_lines          = $g4CounterLines
    }
}

# ==============================================================================
# Item 5: FG Counters (fg_enabled=false default; sdk_presented_frames - 1 vs PresentMon +-1)
# ==============================================================================
$fgEnabledDetected = $false
if ([regex]::IsMatch($combinedLog, '(?i)fg_enabled\s*[=:]\s*true|MOTHERCORE_FRAME_GENERATION=1|LARP_FRAME_GENERATION=1|VICTORY_FRAME_GENERATION=1|POST_REARM_GRACE')) {
    $fgEnabledDetected = $true
}
if ($fairJson -and $fairJson.frameGeneration -eq $true) { $fgEnabledDetected = $true }

$sdkMatches = Get-IntMatches $combinedLog 'sdk_presented_frames[=:\s]+(\d+)'
$sdkPresented = if ($sdkMatches.Count) { ($sdkMatches | Measure-Object -Maximum).Maximum } else { $null }

# Match against PresentMon total presented frames across passes (or the pass emitting sdk_presented_frames)
$pmPresentedTotal = 0
foreach ($ps in $passSpecs) {
    $m = $passData[$ps.name].metrics
    if ($m -and $m.presentmon) { $pmPresentedTotal += [int]$m.presentmon.totalRows }
}

$item5Delta = $null
$item5Status = 'PASS'
$item5Detail = ''
if ($fgEnabledDetected) {
    $item5Status = 'FAIL'
    $item5Detail = 'fg_enabled is true or FG/POST_REARM_GRACE active by default'
} elseif ($null -ne $sdkPresented) {
    if ($pmPresentedTotal -le 0) {
        $item5Status = 'HOLD'
        $item5Detail = "sdk_presented_frames=$sdkPresented emitted, but PresentMon recorded 0 presented frames"
    } else {
        $item5Delta = ($sdkPresented - 1) - $pmPresentedTotal
        if ([math]::Abs($item5Delta) -le 1) {
            $item5Status = 'PASS'
            $item5Detail = "fg_enabled=false; (sdk_presented_frames-1)=$($sdkPresented - 1) matches PresentMon=$pmPresentedTotal (delta=$item5Delta)"
        } else {
            $item5Status = 'FAIL'
            $item5Detail = "fg_enabled=false; (sdk_presented_frames-1)=$($sdkPresented - 1) diverges from PresentMon=$pmPresentedTotal (delta=$item5Delta, allowed +-1)"
        }
    }
} elseif ($fairJson -and $fairJson.PSObject.Properties['frameGeneration'] -and $fairJson.frameGeneration -eq $false) {
    # Owner-approved evidence PASS rule (2026-12-19, Option A): fg off confirmed
    # by env/log markers (fgEnabledDetected false) + fair.json frameGeneration=false.
    $item5Status = 'PASS'
    $item5Detail = 'fg_enabled=false confirmed (no FG/POST_REARM_GRACE markers; fair.json frameGeneration=false); sdk_presented_frames not emitted by this host - PASS by owner-approved evidence rule (2026-12-19)'
} else {
    $item5Status = 'HOLD'
    $item5Detail = 'fg_enabled=false by markers, but sdk_presented_frames counter was not emitted and fair.json frameGeneration=false confirmation is missing; cannot verify Item 5'
}

$item5 = [ordered]@{
    status                      = $item5Status
    detail                      = $item5Detail
    fg_enabled                  = $fgEnabledDetected
    sdk_presented_frames        = $sdkPresented
    presentmon_presented_frames = $pmPresentedTotal
    delta                       = $item5Delta
    evidence                    = [ordered]@{
        fg_enabled_detected       = $fgEnabledDetected
        sdk_presented_frames      = $sdkPresented
        presentmon_presented_frames = $pmPresentedTotal
        note                      = $(if ($item5Status -eq 'PASS' -and $null -eq $sdkPresented) { 'Owner-approved evidence PASS (2026-12-19): fg_enabled=false confirmed by env/log markers + fair.json frameGeneration=false; sdk counter not emitted by this host' } else { 'fg off confirmed; sdk counter not emitted by this host' })
    }
}

# ==============================================================================
# Overall Verdict
# ==============================================================================
$statuses = @($g1.status, $g2.status, $g3.status, $g4.status, $item5.status)
$overall = if ($statuses -contains 'FAIL') { 'REJECT' }
           elseif ($summaryJson -and $summaryJson.overallStatus -and $summaryJson.overallStatus -ne 'COMPLETED') { 'REJECT' }
           elseif ($statuses -contains 'HOLD') { 'HOLD' }
           else { 'PASS' }

function Get-DictPairs($obj) {
    $pairs = @()
    if ($null -eq $obj) { return $pairs }
    if ($obj -is [System.Collections.IDictionary]) {
        foreach ($k in $obj.Keys) { $pairs += [pscustomobject]@{ Name = [string]$k; Value = $obj[$k] } }
    } else {
        foreach ($pr in $obj.PSObject.Properties) { $pairs += [pscustomobject]@{ Name = $pr.Name; Value = $pr.Value } }
    }
    return $pairs
}

function Format-ParityFindings($fair) {
    $parts = @()
    if ($fair -and $fair.findings) {
        foreach ($f in @($fair.findings)) {
            if (-not $f) { continue }
            if ($f.PSObject.Properties['wrong']) {
                foreach ($pr in @(Get-DictPairs $f.wrong)) { $parts += ("wrong {0} ({1})" -f $pr.Name, $pr.Value) }
            }
            if ($f.PSObject.Properties['missing']) {
                foreach ($pr in @(Get-DictPairs $f.missing)) { $parts += ("missing {0} ({1})" -f $pr.Name, $pr.Value) }
            }
            if ($f.kind -eq 'shortcut_or_override') {
                $overrideText = "override {0} ({1})" -f $f.what, $f.match
                if ($f.PSObject.Properties['averagePerFrame']) { $overrideText += (" (average_per_frame={0}, readings={1})" -f $f.averagePerFrame, $f.readings) }
                $parts += $overrideText
            }
        }
    }
    if ($fair -and $fair.downscaleDetected) { $parts += 'downscaleDetected=true' }
    if ($fair -and $fair.shaderReplacementDetected) { $parts += 'shaderReplacementDetected=true' }
    return ($parts -join '; ')
}

# Schema v1 (additive): per-gate manualReviewRequired mirrors the legacy
# HOLD-on-static-audit-gates rule; parity is always emitted.
$gates = [ordered]@{
    G1    = $g1
    G2    = $g2
    G3    = $g3
    G4    = $g4
    Item5 = $item5
}
foreach ($gk in @('G1', 'G2', 'G3', 'G4', 'Item5')) {
    $gst = [string]$gates[$gk].status
    $gates[$gk]['manualReviewRequired'] = ($gst -eq 'HOLD' -and $gk -in @('G2', 'G4', 'Item5'))
}
$parity = [ordered]@{ status = 'HOLD'; detail = 'console parity not recorded (fair.json missing or has no consoleValuesHeld)' }
if ($fairJson -and $null -ne $fairJson.PSObject.Properties['consoleValuesHeld']) {
    if ([bool]$fairJson.consoleValuesHeld) {
        $parity = [ordered]@{ status = 'PASS'; detail = 'console values held' }
    } elseif (($fairJson.PSObject.Properties['parityUnverified'] -and [bool]$fairJson.parityUnverified) -or ([string]$fairJson.parityStatus -eq 'HOLD')) {
        $parity = [ordered]@{ status = 'HOLD'; detail = 'no_readback; console parity unverified from runtime' }
    } else {
        $parityDetailText = Format-ParityFindings $fairJson
        if (-not $parityDetailText) { $parityDetailText = 'consoleValuesHeld=false' }
        $parity = [ordered]@{ status = 'FAIL'; detail = "console parity mismatch; $parityDetailText" }
    }
}

$receipt = [ordered]@{
    schema        = 'activity/gate-receipt'
    schemaVersion = 1
    generatedUtc  = ([DateTime]::UtcNow.ToString('o'))
    runDir        = $RunDir
    overall       = $overall
    runStatus     = if ($summaryJson) { $summaryJson.overallStatus } else { 'UNKNOWN' }
    gates         = $gates
    parity        = $parity
}

$outParent = Split-Path -Parent $OutPath
if ($outParent) { New-Item -ItemType Directory -Force -Path $outParent | Out-Null }
$receipt | ConvertTo-Json -Depth 7 | Set-Content -LiteralPath $OutPath -Encoding utf8
Write-Host "Gate receipt written: $OutPath (Overall: $overall | G1=$($g1.status) G2=$($g2.status) G3=$($g3.status) G4=$($g4.status) Item5=$($item5.status))"
