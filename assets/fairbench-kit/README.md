# FairBench-Kit

Unified 4-pass parity benchmark suite with fail-fast cancellation, crash-safe unbuffered logging,
input-injection cleanup, TDR forensics, automated 4-Gate + Item 5 auditing, and clean-only atomic
ZIP delivery for Luna Benchmark Studio.

## Directory Structure

- `run_fairbench.ps1` - Main orchestrator (`try`/`finally` cleanup, deterministic pass3 city traversal,
  fail-fast crash/hang/parity cancellation, unbuffered `ProcessStartInfo` `AutoFlush` logging, save
  restore, env/cache hygiene).
- `audit_gates.ps1` - Automated 4-Gate (`G1`-`G4`) + `Item 5` parser generating `gate_receipt.json`.
- `collect_telemetry.ps1` - 1 Hz hardware/process telemetry sampler (`hw_telemetry_pass<N>.csv`) and
  PresentMon ETW metrics parser (`metrics_pass<N>.json`).
- `config\series_s.json`, `config\series_x.json` - Console parity `settings.ini` (90 keys), readback
  expectations, 38 fair env switches, and shortcut/downscale/shader-replacement rules.
- `saves\pass0_prologue\` - Cold-boot + opening cutscene (`(Autosave) Prologue`), read-only snapshot.
- `saves\pass1_save1\` - Save 1 (`Gone Fishing`), read-only snapshot.
- `saves\pass2_save2\` - Save 2 (`(Autosave) Lab Fees`), read-only snapshot.
- `saves\pass3_city\` - Personal in-city save (`(Autosave) Welcome to Vice City`), read-only snapshot
  with clean baseline `settings.xml`. Driven automatically by the deterministic input loop below; no
  human driving/input is required.
- `tools\PresentMon.exe` - Intel PresentMon 2.6.1.
- `out\` (created at runtime) - Atomic final ZIPs (`fairbench_<build>_<commit>_<profile>.zip`) and
  `<run_id>.ready` markers. Written when all 4 passes complete cleanly with
  `consoleValuesHeld=true`, and also when a run crashes (`failureKind: "CRASHED"`): a crash is a
  result and is delivered as a normal ZIP (the ZIP carries `crash_report.json`, per-pass statuses
  and `run_summary.json` with `overallStatus: "CANCELLED"`, `failureKind: "CRASHED"`).
- `zips\` (created at runtime) - Mirrored result ZIP copy for Luna Benchmark Studio
  (`recent_result_zips` / `export_activity_zips` watch folder). Receives clean runs and crash-result
  ZIPs (same scrub, mirror and `.ready` treatment).
- `failed_runs\<run_id>\` (created at runtime) - Manual audit archive for non-crash `CANCELLED` runs
  (flushed `logs\runtime_full.log`, `logs\runtime_pass<N>.log`, `pass<N>_status.json`,
  `crash_report.json`, `run_summary.json`, `fair.json`, `gate_receipt.json`, `CANCELLED.json`, etc.).

## Quick Start

Run from an **Administrator** PowerShell (required for Intel PresentMon ETW frame capture; pass
`-AllowNoEtw` only for unprivileged dry-runs):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\run_fairbench.ps1" `
  -ExePath "D:\builds\mothercore-run\mothercore.exe" `
  -GameExe "F:\GTA VI\game_scarlett_master.exe" `
  -Profile series-s `
  -BuildName mothercore `
  -CommitId 64f700e `
  -PassDurationSec 90
```

## Ranking FPS Window (in-world only)

Ranking FPS, 1% / 0.1% lows and stutter are measured **only while in world**. PresentMon
records from just before the game starts, but menu, loading and save-check frames are excluded:
the window begins at world entry (`draws >= 200`, the same moment the measurement timer starts).
The raw row counters (`totalRows`, application frame percentage, display/present ratio) stay
full-pass for the G1-G4 gates and Item 5, and `metrics_pass<N>.json` records the window under
`presentmon.measurementWindow` (`mode: "in_world"`, `startMs`, `endMs`, `windowRows`,
`excludedRows`, `windowSeconds`). Per-pass and overall `Average FPS`, `Min` / `Max`, `1%` / `0.1%`
lows, `Time` and `Number of Frames` on the results screen come from this window. A run that never
reaches the world has no ranking FPS (`windowRows: 0`, `avgFps: null`), though crash results are
still delivered as normal ZIPs.

## Deterministic Pass 3 (`pass3_city`) Input

`pass3_city` uses a fixed, repeatable keyboard + mouse injection schedule instead of any manual
driving assumption:

- `-CityTraversal sprint_pan` (default): holds `W` (forward) + `Shift` (forward sidewalk sprint) for the
  whole measurement window, and every 10 s cycle sends a fixed camera pan: `+180` mouse counts right at
  t+3 s and `-180` back at t+5 s.
- `-CityTraversal sprint`: holds `W` + `Shift` only (forward sidewalk sprint).
- `-CityTraversal throttle_pan`: holds `W` only (constant throttle) + the fixed camera pan pulses.
- `-CityTraversal throttle`: holds `W` only.
- `-NoInput` disables all injected input (dry diagnostics only).

All injected keys/buttons are tracked by the input injector and released in the `finally` block
(and immediately when a pass monitor loop ends), so no key can remain held after a crash, hang,
exception, or cancellation. The mode/schedule and final cleanup state are recorded in
`fair.json` and `input_injector.json`.

## Fail-Fast, Cancellation & Result Delivery

The runner stops the current pass and marks remaining passes `SKIPPED` when a pass:

- crashes (`ExitCode != 0` or a `0x887A0005` / DXGI device-removed log line) -> failureKind
  `CRASHED`,
- hangs or stalls for more than `-StallThresholdSec` (default 15 s) with no new frames/presents or
  log heartbeats (or misses the world-load timeout) -> failureKind `HUNG_TIMEOUT`, or
- fails setup -> failureKind `SETUP_FAILED`.

On any failure the runner immediately kills the game + PresentMon, releases all injected
keys/buttons, flushes the unbuffered `runtime_full.log` / per-pass logs / status files / Event Log
`4101` + crash forensics `crash_report.json` + `run_summary.json` (`overallStatus: "CANCELLED"`,
with `failureKind` and `stoppedAtPass`).

**Crash is a result (owner ruling 2026-12-19).** When the run stops because of a crash
(`failureKind: "CRASHED"`), `finally` builds the normal result archive through the same atomic
path as a clean run: `out\<run_id>.zip.tmp` -> `out\fairbench_<build>_<commit>_<profile>.zip`,
scrub, mirror to `zips\`, `%TEMP%\fairbench-latest\` and `-StudioZipDir` when set, write
`out\<run_id>.ready` (with `failureKind` and `crashedResult: true`), and print
`FAIRBENCH_ZIP=<full_path>`. The ZIP contains the crash report, pass statuses and summary so the
result is inspectable without a separate folder.

Any other cancellation (hang/timeout, setup failure, incomplete pass set) is fail-closed: the full
audit set is copied to `failed_runs\<run_id>\`, no `.zip` or `.ready` is written into `out\`,
`zips\`, `%TEMP%\fairbench-latest\` or `-StudioZipDir` (prior clean ZIPs are left untouched), and
the run prints `FAIRBENCH_CANCELLED=<failed_runs path>`.

A clean run completes with **all four passes (`pass0_prologue`..`pass3_city`) at `COMPLETED` and
`consoleValuesHeld=true`**; both clean runs and crash results use the same atomic delivery path.

## Timeouts, Warm Cache & Dry-Run Options

- `-WorldTimeoutSec` defaults to `2400` (40 min): a cold Pass 0 has to compile tens of thousands of
  title pipelines before the world is reported in the window title (`draws >= 200`).
- `-StallThresholdSec` defaults to `15` per fail-fast contract. On a cold pipeline rebuild some
  engines freeze frames briefly while compiling a single heavy pipeline; pass a larger value such as
  `-StallThresholdSec 120` for a cold-start validation run if needed.
- `-CacheDir <path>` overrides `cache\<build>_<profile>` (useful to reuse a warmed title cache).
- `-SkipColdCacheWipe` skips `Clear-ColdCaches` on Pass 0 and records `"skipped": true` in
  `fair.json`'s `cacheClean`; **dry-run validation only** - do not use for a production G1 cold-boot
  receipt.
- `Clear-ColdCaches` is scoped to the bench's own working cache directory (`cache\<build>_<profile>`
  or `-CacheDir`). It **never** clears `%LOCALAPPDATA%\D3DSCache`, `NVIDIA\DXCache`, `AMD\DxCache`
  or other games' and other forks' cache folders (owner ruling 2026-12-19). `fair.json`'s
  `cacheClean` records `scope: "build working cache only"`.
- Unprivileged dry-runs must pass `-AllowNoEtw` (G3 will read `HOLD` because PresentMon ETW needs
  Admin or Performance Log Users). Gates whose counters are not emitted by a given title log also
  read `HOLD` rather than a false `PASS`.
- A dry-run restricted with `-Passes` (fewer than all 4 passes) is treated as incomplete and
  `CANCELLED` (`failureKind: "INCOMPLETE"`); it will not publish a ZIP.

## Audit Only (Standalone)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File ".\audit_gates.ps1" `
  -RunDir ".\logs\<run_id>"
```

After `audit_gates.ps1` writes `gate_receipt.json`, `run_fairbench.ps1` runs a
warn-only schema v1 shape check against `schemas\gate_receipt.schema.json` at the
repo root (when present) and prints `SCHEMA_OK` or yellow `SCHEMA_WARN` lines.
Warnings never change the receipt, gate statuses, overall result, or exit code;
legacy unversioned receipts (no `schema`/`schemaVersion` fields) warn once and
continue. When the schema file is absent the check is skipped silently.
