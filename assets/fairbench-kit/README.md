# FairBench-Kit

Unified 4-pass parity benchmark suite with fail-fast cancellation, crash-safe unbuffered logging,
input-injection cleanup, TDR forensics, automated 4-Gate + Item 5 auditing, a memory watchdog,
and atomic ZIP delivery for Luna Benchmark Studio.

## Directory Structure

- `run_fairbench.ps1` - Main orchestrator (`try`/`finally` cleanup, deterministic pass3 city traversal,
  fail-fast crash/hang/parity cancellation, unbuffered `ProcessStartInfo` `AutoFlush` logging, save
  restore, env/cache hygiene).
- `audit_gates.ps1` - Automated 4-Gate (`G1`-`G4`) + `Item 5` parser generating `gate_receipt.json`.
- `collect_telemetry.ps1` - 1 Hz hardware/process telemetry sampler (`hw_telemetry_pass<N>.csv`) and
  PresentMon ETW metrics parser (`metrics_pass<N>.json`).
- `config\series_s.json`, `config\series_x.json` - Console parity `settings.ini` (90 keys), readback
  expectations, 46 fair env switches, and shortcut/downscale/shader-replacement rules.
- `scripts\memguard.ps1` - Memory watchdog. Started by `run_fairbench.ps1`, it samples memory every
  0.5 s and stops only the benched build tree when the thresholds in `fair\memory.json` trip.
- `fair\memory.json` - Memory watchdog thresholds in MB and seconds.
- `fair\cuts.json` - The 19 Dec shortcut patterns scanned in each pass log. The runner merges this
  list with the per-profile `cuts` in `config\`, without duplicates.
- `saves\pass0_prologue\` - Cold-boot + opening cutscene (`(Autosave) Prologue`), read-only snapshot.
- `saves\pass1_save1\` - Save 1 (`Gone Fishing`), read-only snapshot.
- `saves\pass2_save2\` - Save 2 (`(Autosave) Lab Fees`), read-only snapshot.
- `saves\pass3_city\` - Personal in-city save (`(Autosave) Welcome to Vice City`), read-only snapshot
  with clean baseline `settings.xml`. Driven automatically by the deterministic input loop below; no
  human driving/input is required.
- `tools\PresentMon.exe` - Intel PresentMon 2.6.1.
- `out\` (created at runtime) - Atomic final ZIPs (`fairbench_<build>_<commit>_<profile>.zip`) and
  `<run_id>.ready` markers. Written when all 4 passes complete cleanly with
  `consoleValuesHeld=true`, when a run crashes (`failureKind: "CRASHED"`), and when the memory
  watchdog stops a build (`failureKind: "out_of_memory"`): a crash and an out-of-memory stop are
  both results and are delivered as normal ZIPs. The ZIP carries `crash_report.json`, per-pass
  statuses, `run_summary.json`, `build-info.json` when a manifest exists, and for an out-of-memory
  stop also `OUT-OF-MEMORY.json`.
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

## 19 Dec 2026 Protections (activity-bench-kit-4 Port)

These rules were ported from kit 4 dated 19 Dec 2026 and reimplemented in this kit's style and
file layout. The defaults in "Timeouts, Warm Cache & Dry-Run Options" below are unchanged:
4 passes at `-PassDurationSec 90` by default, in-world FPS only, cold wipe scoped to the bench
working cache directory, per-family build-info parity overrides, and the warn-only gate schema
v1 shape are all preserved.

### Fair-test switches

Both profile configs now carry the eight switches kit 4 added on 19 Dec, on top of the 38 that
were already here: `COMPILE_ASYNC=0` and `LAZY_PIPELINES=0` so draws wait for their shaders
instead of being skipped, plus `DEPTH_OF_FIELD`, `AIM_VIGNETTE`, `DARK_EDGES`, `HEAT_HAZE`,
`FILM_GRAIN` and `LENS_FLARES` all forced on. Together with the existing `VIGNETTE` and `DOF`
switches, every screen effect is forced on. The runner applies each switch under every detected
prefix, and the applied non-empty values are recorded in `manifest.json` under `appliedEnvVars`
and in `fair.json` under the same key. Empty values remove the variable so the build keeps its
own default, exactly as before.

### Log shortcut cuts

Each pass log is scanned for the cut patterns in `config\series_*.json` merged with
`fair\cuts.json`. The scan is the same one that already fed `Test-ConsoleParity`, now covering
the kit 4 additions: draws skipped while their pipeline is made, the wider post-effects pattern
covering a vignette left out and screen effects left out set to false, and draws dropped while
their pipeline is missing. The last pattern is averaged over every reading in the log and is
recorded only when the mean reaches 0.05 dropped per frame, with the average and reading counts
stored on the finding.

What is recorded and what is enforced stays as it was. A cut match is recorded in `fair.json`
as a `shortcut_or_override` finding and in the pass result as `logCutFindings`, and it appears
in the parity detail text when parity already fails. A generic cut alone does not flip
`consoleValuesHeld`. Only the pre-existing downscale and shader-replacement cuts flip it, and
the G1-G4 plus Item 5 gates keep their own counter rules in `audit_gates.ps1`. The gate receipt
counts the two newest lines as evidence under G1 without changing any gate status, and
dropped-per-frame counts remain tolerated evidence under the non-strict drop policy. Three
FairBench-only cuts remain in the profile configs: resolution downscale below the console
target, shader replacement active, and frame generation active.

### Memory watchdog

`scripts\memguard.ps1` runs for the whole bench with thresholds from `fair\memory.json`:
free RAM under 500 MB stops the build at once, free RAM under 1000 MB for 2 s stops it, and
below 4000 MB free it also stops when commit headroom falls under 2048 MB or when the recent
fall rate projects blowout within 2 s. Sampling is every 0.5 s and the heartbeat file
`memguard.alive` in the run directory is refreshed about every second. The runner fails closed
with a clear message if no fresh heartbeat appears within 20 s of starting it, and it restarts
the watchdog once if the heartbeat is lost mid-pass before failing closed.

The watchdog stops only the benched build tree. It resolves the root pid from the `-TargetPid`
argument and from `memguard.pid`, which the runner publishes after each launch and removes when
the pass ends. A pid whose process name does not match the benched exe is refused, descendants
come from that root only, and nothing is killed by process name alone. Before killing, it
writes `memguard_oom.txt` in the run directory. The runner reads that marker before its crash
path, records the pass as `OUT_OF_MEMORY` with `failureKind: "out_of_memory"`, writes
`OUT-OF-MEMORY.json`, skips every retry and switch search for that pass, and delivers the normal
result ZIP through the same path as a crash result. The watchdog log stays in the run directory
as `memguard.log`. Its heartbeat, quit and pid files are removed at the end of the run.
Replay mode for tests: `memguard.ps1 -Replay "free:left,free:left,..."` prints the reading at
which the rule would stop, or `no stop`.

### Shader-compile retry for a slow black pass

A completed pass that reached the world with an in-world average under 5 fps is treated as
still making its first shaders and runs again with the cache kept. This kit takes no game
screenshots, so it has no black-picture pixel check: the completed in-world window under 5 fps
is the trigger, where kit 4 also required its black screenshot verdict. The budget matches
kit 4: one shared counter for the whole run, at most 3 retries in total, and no switch is
blamed for a retry. The per-pass `compileRetries`, `compileRetryReason` and `attempts` fields
and the run-level `compileRetries` in `fair.json`, `run_summary.json`, `crash_report.json` and
`manifest.json` record what happened. Crashed, hung, aborted and out-of-memory passes never
retry through this path, and a retried pass0 does not re-run the cold cache wipe.

### Crash-switch search and fair restore

When a pass fails after the shader-compile retries above, and the failure is a crash, a hang or a pass that never reached the world, the runner looks for the fair switch the build cannot take before it gives up on the pass. Setup failures do not trigger the search. This kit takes no screenshots yet, so there is no black picture trigger. That check arrives with the screenshot work in Gap 3, and a completed slow pass is handled by the compile retry instead.

The candidate list is every switch in the profile config with a non-empty value, minus switches already restored earlier in the run. Restoring a switch means its env variable is absent from the launched process, so the build keeps its own default. A restored bare name is removed under every detected prefix. Empty config values are never candidates because they already mean the build default.

Each probe is a fresh save copy of the same pass run for 120 s by default through the same launch path as a normal pass. The `-ProbeDurationSec` parameter changes that length. A probe env restores the already restored switches plus the candidate subset for that probe. Probe stage folders, logs, metrics and status files use their own probe names, so a probe never overwrites the real pass result. A probe passes when it completes its measurement without a crash, a hang or a watchdog stop. Console parity stays report only during probes, as it does everywhere in this kit.

The bisect rules match kit 4. The first probe restores the whole remaining candidate list. If that probe fails there is no culprit switch. If it passes, the search restores the first half rounded down, and a pass narrows the list to that half while a fail narrows it to the other half. The search repeats until one switch remains, and that switch is the culprit. Probes per search are bounded by the base two logarithm of the candidate count rounded up, plus one probe. The 35 forced switches in the profile configs therefore need at most 7 probes.

When a culprit is found it joins the restored list for the rest of the run. The runner records switch name, pass name and reason, removes that switch from the applied env record, and reruns the failed pass. Rounds are bounded at 4 per pass, counting only crash search rounds. Compile retries run first and never consume a crash round, and the shared budget of 3 still applies. A culprit found on round 4 is recorded for later passes, but that pass has no rerun round left, so its crash stands. This matches the kit 4 loop.

If the first probe still fails with every candidate restored, the search has no culprit. The runner then switches to own settings mode once. It records an entry for the console settings file, stops injecting the console settings.ini for the rest of the run, and reruns the pass. Later passes keep that mode. If a pass fails while own settings mode is already on, that crash is the result and the search does not run again. When settings injection was already off for the run there is nothing to switch, so no identical rerun happens and the crash stands.

An out of memory stop ends probing at once. A main attempt stopped by the watchdog keeps the existing behaviour and never starts a search. A probe stopped by the watchdog makes the pass status OUT_OF_MEMORY and the run failure kind out_of_memory, with no further probes or retries. That result is delivered through the normal out of memory ZIP path.

Records land in `fair.json`, `run_summary.json`, `crash_report.json` and `manifest.json`. The `restored` list holds one object per restore with `switch`, `pass` and `why` fields, and `ranOnOwnSettings` is a boolean. Each pass status also carries `probeCount` and `culprit` next to the existing `attempts` field. The attempts field counts normal attempts only, so probe counts stay visible on their own.

### Stale frame-time recordings

An interrupted run can leave its PresentMon ETW session behind, and later captures then lose
events. Before starting PresentMon for a pass, after each pass, and again in the final cleanup,
the runner stops only sessions named `FairBench_Pass<N>` through `logman`, which is the
`--session_name` this kit passes to PresentMon along with `--stop_existing_session`. Kit 4 does
the equivalent for its own `Bench_<tag>` sessions right before it starts PresentMon. Sessions
belonging to other tools are never stopped, and the pass CSV and error log in the run directory
are removed before each attempt so a stale output file cannot be picked up. Stopped session
names are recorded in `fair.json` under `staleEtwCleanup`.

### Re-run ZIPs carry build-info.json

Every result ZIP now carries the source `build-info.json` manifest when one exists. A re-run
name such as `vodka-ss-2` or `vodka-sx-055` resolves back to the base build manifest, so the
re-run ZIP includes it just like a first-run ZIP. The same file is copied into the manual audit
bundle for non-delivered cancelled runs.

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
  log heartbeats (or misses the world-load timeout) -> failureKind `HUNG_TIMEOUT`,
- is stopped by the memory watchdog because the machine is about to run out of RAM ->
  failureKind `out_of_memory`, or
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

**Out of memory is a result too.** When the memory watchdog stops a build
(`failureKind: "out_of_memory"`), the run takes the same normal result ZIP path as a crash:
the ZIP carries `OUT-OF-MEMORY.json`, the watchdog log and marker, `crash_report.json` with
`outOfMemory: true`, and a `.ready` file with `outOfMemoryResult: true`. No retry and no switch
search runs after a watchdog stop. A clean run, a crash result and an out-of-memory result all
use this one delivery path.

Any other cancellation (hang/timeout, setup failure, incomplete pass set) is fail-closed: the full
audit set is copied to `failed_runs\<run_id>\`, no `.zip` or `.ready` is written into `out\`,
`zips\`, `%TEMP%\fairbench-latest\` or `-StudioZipDir` (prior clean ZIPs are left untouched), and
the run prints `FAIRBENCH_CANCELLED=<failed_runs path>`.

A clean run completes with **all four passes (`pass0_prologue`..`pass3_city`) at `COMPLETED` and
`consoleValuesHeld=true`**; clean runs, crash results and out-of-memory results use the same
atomic delivery path.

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
