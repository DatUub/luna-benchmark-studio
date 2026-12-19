# Luna Bench

Luna Bench (`bench-studio-rs`) is a Tauri 2 / Rust desktop application for
Windows with a WebView2 frontend. It manages benchmark builds, runs
FairBench and standard benchmark kits in sequence, streams live telemetry
while a run is in progress, and lets you inspect the verified results when
the run completes.

> **Naming:** the display name is **Luna Bench** (see `productName` / window
> title in [src-tauri/tauri.conf.json](src-tauri/tauri.conf.json)). The
> repository and Rust crate keep the earlier name `bench-studio-rs` /
> `bench-studio`, and the on-disk data directory is deliberately preserved
> as `%LOCALAPPDATA%\Benchmark Studio\` so existing `projects.json`, kits
> and history keep working. Only the display branding changed.

## What it does

- **Manage builds** — register benchmark builds/kits, their paths and
  profiles in `projects.json`, and pick the active build.
- **Run benchmarks** — dispatch FairBench kits (`run_fairbench.ps1`) or
  standard kits, one run at a time or as an ordered multi-build queue.
- **Stream telemetry live** — runner stdout/stderr and FPS/VRAM telemetry
  are forwarded to the UI over Tauri events as they happen.
- **Verify and inspect results** — completed runs are auto-imported from
  their result ZIPs; gate receipts (G1–G4 + Item 5) and
  `results_screen.json` metrics are shown in the Results and Gates & Logs
  views. Crashed or timed-out runs are quarantined under `failed_runs/`
  instead of being silently dropped.

## Requirements

- **Running benchmarks:** Windows 10 or Windows 11 (WebView2, ETW /
  PresentMon capture and the `taskkill` process-tree handling are
  Windows-specific).
- **Development:** Rust (Cargo), Node.js (only used for the
  `node --check ui/app.js` syntax check — there is no npm build step; the
  frontend in `ui/` is served as static files), and optionally the Tauri
  CLI (`cargo tauri`) for `dev`/`build` commands.

## Architecture / Process Flow

![Luna Bench end-to-end architecture workflow: UI layer, Rust IPC, runner & director, completion & ZIP pull, output & dashboard](docs/architecture.png)

The pipeline has five stages:

### Stage 1 — UI Layer (WebView2)

The static frontend in `ui/` (`index.html`, `app.js`, `styles.css`) provides:

- **Benchmarks** — builds list and run controls.
- **Queue** — multi-build order and per-item states for sequential runs.
- **Results** — metrics and run history for imported results.
- **Gates & Logs** — the 4-gate verification view plus live/failed logs.
- **Director** — recorded-timeline (`fairbench_director`) manager, including
  Record Mode.
- **Settings** — paths, defaults, profiles and appearance.

**Theme Plugins:** drop-in `themes/*.json` files inject custom CSS
variables at runtime (see `load_themes()` in
[src-tauri/src/lib.rs](src-tauri/src/lib.rs) and the theme variables at the
top of [ui/styles.css](ui/styles.css)). Settings → *Open Themes Folder*
opens the folder; drop a theme JSON in and it appears in the theme picker —
no rebuild needed.

### Stage 2 — Rust IPC (`src-tauri`)

The Rust backend bridges the UI and the runner:

- `invoke()` commands and Tauri 2 events (`run:log`, `run:status`,
  `run:telemetry`, `run:completed`) connect the WebView2 UI to the backend.
- **State Manager** — reads/writes `projects.json` (builds, settings,
  active project, theme) and assembles the state snapshot sent to the UI.
- **Queue Runner** — dispatches queued builds one at a time, in order.
- **`spawn_run()`** — spawns the kit runner as a child process via
  `tokio::process`, piping stdout/stderr back as events.
- **Abort Controller** — stops an active run by killing the whole process
  tree (`taskkill`).

### Stage 3 — Runner & Director

For FairBench kits, `spawn_run()` launches `run_fairbench.ps1`, which plays
four passes in order:

```text
pass0_prologue → pass1_save1 → pass2_save2 → pass3_city
```

During the run the script drives `fairbench_director.dll` over the named
pipe `\\.\pipe\fairbench_director`. The director plays back recorded
splines (no clipping), cycles the weather, fires seeded
explosions/firefights and follows pedestrian traffic cars so every run
follows the same deterministic timeline. If the pipe does not answer
within **80 ms**, the runner falls back to the **Standard Input Loop**
(`input_fallback`) so a missing/slow director never stalls the benchmark.

Standard kits (no `run_fairbench.ps1` in the kit root) skip the director
and use the standard input loop directly.

### Stage 4 — Completion & ZIP Pull

**Success path:**

1. The runner prints `FAIRBENCH_ZIP=<path>` on stdout.
2. The result archive is written atomically: `<name>.zip.tmp` is renamed
   to `<name>.zip` and a `<name>.ready` marker is dropped next to it.
3. Luna Bench sees the marker, **verifies and auto-imports** the ZIP
   (extracting `results_screen.json`, the gate receipt and screenshots
   into the results store) and refreshes the UI.

**Failure path:** if the run is cancelled/crashes, the runner prints
`FAIRBENCH_CANCELLED=<run_id>` and the partial output is quarantined under
`failed_runs/<run_id>/` (TDR / crash quarantine) for post-mortem, instead
of being imported as a result.

### Stage 5 — Output & Dashboard

Imported runs land in the dashboard as:

- **`results_screen.json`** — Average FPS, 1% / 0.1% Lows, run Time and
  system Specs for the run.
- **G1–G4 + Item 5 Gate Receipt** — Pipelines, RT Geometry, Present Sync,
  Loops/Mesh, and FG (frame generation) checks that decide whether a
  result is trustworthy.
- Gate receipts are consumed as `activity/gate-receipt` schema v1 (`schemaVersion: 1`, per-gate `manualReviewRequired`) when present, with graceful fallback to legacy unversioned receipts.
- **Live Telemetry Engine** — during a run, `run:log` / `run:telemetry`
  events stream into the UI, and the **State Auto-Refresh & Live Telemetry
  Loop** feeds state changes back into the UI so Benchmarks, Queue,
  Results, Gates & Logs and the live console stay current without manual
  refreshes.

## GPU & Kit Compatibility

- **Windows 10/11 only** for running benchmarks (ETW capture, WebView2 and
  process-tree control are Windows technologies).
- Frame pacing is captured with **Intel PresentMon**, which is
  multi-vendor: the same capture path works for **NVIDIA, AMD and Intel**
  GPUs.
- Vendor probing is guarded so a missing tool never blocks a run:
  `nvidia-smi` is only called after checking it exists
  (`Get-Command nvidia-smi`), `amd-smi` calls time out after **2 s**, and
  when a vendor tool is absent or returns nothing usable the app falls
  back to Windows-reported GPU data (the `.value`-aware parsing of
  `amd-smi`/counter output, then the Windows registry
  `HardwareInformation.qwMemorySize` VRAM value).

## No-UAC / Dry-Run Mode

Real runs capture ETW/PresentMon telemetry and therefore normally need
elevation. The no-ETW path is **opt-in only** — pass `-AllowNoEtw` style
behaviour explicitly, either per-process:

```powershell
$env:BENCH_ALLOW_NO_ETW = "1"
```

or per project in `projects.json`:

```jsonc
{
  "allow_no_etw": true
  // `"dry_run": true` is accepted as an alias
}
```

With either set, `spawn_run()` adds `-AllowNoEtw` to the runner command
line and the run proceeds without ETW capture (useful for dry runs and
pipeline smoke tests). Unset (the default), runs capture ETW/PresentMon as
normal.

## Data Paths & Themes

| What | Where |
|---|---|
| App state (`projects.json`: builds/kits, settings, active project) | `%LOCALAPPDATA%\Benchmark Studio\projects.json` |
| Imported result artefacts / backgrounds | `%LOCALAPPDATA%\Benchmark Studio\` (`backgrounds\`, extracted results) |
| Theme plugins (`themes/*.json` drop-ins) | `themes\` next to the Luna Bench executable — use Settings → *Open Themes Folder* (this is where the app loads/seed theme files from) |
| Frontend sources | [`ui/`](ui/) (`index.html`, `app.js`, `styles.css`) |
| Rust backend | [`src-tauri/`](src-tauri/) (`src/lib.rs`, `tauri.conf.json`) |
| Bundled wallpaper asset | [`assets/gta-vi-wallpaper.png`](assets/gta-vi-wallpaper.png) |

On non-Windows hosts the data directory falls back to
`~/.local/share/benchmark-studio` (development only — benchmark runs
require Windows).

## Development & Build

From the repository root (`bench-studio-rs`):

```powershell
# Rust type/borrow check (workspace root Cargo.toml includes src-tauri)
cargo check

# Frontend syntax check (no bundler; plain JS/CSS/HTML in ui/)
node --check ui/app.js

# Dev run with the Tauri CLI (requires: cargo install tauri-cli)
cargo tauri dev

# Release build with the Tauri CLI
cargo tauri build
```

Without the Tauri CLI, `cargo run -p bench-studio` builds and launches the
same app (the `ui/` frontend is embedded via `frontendDist` in
[tauri.conf.json](src-tauri/tauri.conf.json)). `cargo check` and
`node --check ui/app.js` should both pass clean before committing.

## Repository Layout

```text
bench-studio-rs/
├── README.md                  # this file
├── Cargo.toml                 # workspace (member: src-tauri)
├── docs/
│   └── architecture.png       # end-to-end workflow diagram (above)
├── assets/
│   └── gta-vi-wallpaper.png   # bundled background asset
├── ui/                        # WebView2 frontend (static, no build step)
│   ├── index.html
│   ├── app.js
│   └── styles.css             # theme-plugin CSS variables live here
└── src-tauri/                 # Tauri 2 / Rust backend
    ├── Cargo.toml             # crate: bench-studio
    ├── tauri.conf.json        # productName/title: Luna Bench
    └── src/
        ├── main.rs
        └── lib.rs             # State Manager, Queue Runner, spawn_run, IPC
```
