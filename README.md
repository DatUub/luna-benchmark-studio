# LUNA Benchmark Studio

LUNA Benchmark Studio is a desktop app for Windows and Linux for compiling builds, running bench kits, and comparing results. It includes the supplied actiVIty FAIRkit (Windows) and supports custom kits that use UniversalFAIRkit's collector on both Windows and Linux.

## Launch

Download a package for your platform from [GitHub Releases](https://github.com/ScikuVRC/luna-benchmark-studio/releases). On Windows, extract the ZIP and open `Benchmark Studio.exe` with the `_internal` folder beside it. On Linux, extract the `.tar.gz` archive when a release provides one. The packaged builds include Python, the original actiVIty kit, and the custom benchmark collector. Game and build prerequisites are still handled by each kit.

For a source checkout, double-click **Launch Benchmark Studio.cmd** with Python 3.10 or newer on your PATH. Run **Install Collector Support.cmd** once to enable custom benchmarks from the source checkout.

To rebuild the executable, install the collector dependencies and PyInstaller into a Windows Python environment, then run `python -m PyInstaller --noconfirm "Benchmark Studio.spec"` from the project folder. The build writes `dist/Benchmark Studio/Benchmark Studio.exe`.

Studio checks GitHub Releases for updates and verifies the package against `SHA256SUMS.txt` before installing. Each published release needs a package and checksum entry for every platform it supports.

Use **Settings → Animate launcher** to turn splash, Home, and navigation motion on or off. Launcher motion pauses while a benchmark is running.

## Themes

The sidebar **Theme** picker switches between **Lunar Dark**, **Vice City Nights**, **Lunar Studio** and **Crimson Macabre** with no restart. The default choice is Lunar Dark. The choice is saved as the `theme` key in `projects.json`. Older builds ignore the unknown key. Each theme changes colors, fonts and layout sizes. No theme loads artwork files. Switching themes rebuilds the current page and preserves the Settings editor undo history.

## Linux

Extract the Linux x64 archive and run `./luna-benchmark-studio` from a graphical desktop session. The portable build targets Ubuntu 22.04 or newer and compatible x86-64 distributions with glibc 2.35 or newer. The launcher keeps project settings under `${XDG_DATA_HOME:-~/.local/share}/benchmark-studio`.

The Linux starter kit runs a native game or benchmark executable. Set the build destination and executable on **Home**, and use **Settings** to set launch arguments, duration, frame capture, or a queue. **Builds** compiles a local source folder or HTTPS Git checkout with the kit's build command. A kit can also launch Wine or Proton explicitly through its command array. The actiVIty catalog installer and its PowerShell launchers are Windows-specific. On Linux, importing an actiVIty ZIP makes a configurable native kit using UniversalFAIRkit. The Results view can import existing ZIPs from either platform.

From a source checkout, install Python 3.10 or newer with Tk (`python3-tk` on Ubuntu), then run:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements-linux.txt
sh launch-linux.sh
```

Some systems need a C compiler, Python development headers, and Linux API headers to install `pynput` from source. To build the standalone binary, install PyInstaller in the same environment and run `.venv/bin/python -m PyInstaller --noconfirm "Benchmark Studio.spec"` on Linux.

## Run the bundled kit

1. On **Home**, pick the build destination and your game executable. Use a local drive for the build destination. A path without spaces gives the kit's build tools the best compatibility. To add a source or a different release, paste its GitHub release link, or enter its HTTPS Git URL and an optional tag or commit, then choose **Add source to builds**, or click **Browse review list** to open the optional review-list importer.
2. In **Builds**, click **+ Add source** to add a custom Git/release URL (with an optional expected SHA-256) or load a review list. The review list is opt-in: nothing is fetched until you enter a **Review API URL** and click **Load** — there is no built-in default. Any HTTPS JSON API works — it should return a `repos` array (or a bare array) of `{"owner", "repo"}`, `{"url"}`/`{"repoUrl"}`, or `"owner/repo"` entries. (Paste `https://activity.wtf/api/review` — or its `https://activity.wtf/review` page link — only if you want that particular list.) Adding repos from a list asks whether to download, compile, and queue them right away. Inside **+ Add source**, use **Detect GPUs** to probe repository READMEs for supported GPUs — CPU names (such as AMD Ryzen or Intel Core), cross-vendor upscalers (FSR, DLSS, XeSS) and legal boilerplate are ignored, and a discrete card outranks integrated CPU graphics for **My GPU** — then filter by GPU vendor (including **My GPU**, **My GPU + ?**, AMD, NVIDIA or Intel) and click **Add all visible** to import matching sources at once. Click **Download** next to a single build, or click **Queue visible** to download, compile, verify SHA-256, and queue all visible builds sequentially (skipping any build that fails). Progress and errors are shown in Studio, and **Open job log** opens the detailed output. Install Git, Rust, and the Visual Studio C++/Windows SDK prerequisites before downloading. **Update** appears when Studio finds a newer revision for an installed build. **Delete** removes that build's source, binaries, and queue entry.
3. Click **Verify SHA** in **Builds** to verify downloaded runtime DLLs, Intel PresentMon, git commit SHAs, compiled build executables, and your game executable against official or user-pinned SHA-256 hashes. Studio records each compiled build's SHA-256 after setup and warns before running if any verified file mismatches or changed. From the **SHA-256 & Malware Scan** dialog you can pin or set expected hashes, look up any computed hash on VirusTotal, or run an on-demand local **Windows Defender** (`MpCmdRun.exe`) scan.
4. In **Settings**, you can pick PresentMon and edit the queue, controller bindings, Series S and X profiles, and other actiVIty configuration files in the kit copy. Save each file after editing. Downloads and updates change only the queue entry for the affected build.
5. On **Home**, choose **Run benchmark** or **Resume**. **All queued builds** runs the queue on both console profiles. Leave the run code blank for local testing. PresentMon needs administrator access or a suitably configured Performance Log Users account. The kit can take over game input and capture screenshots while it runs.
6. **Results** shows summary comparisons and game FPS and process memory timelines where those measurements exist. Use the session and pass filters to compare matching runs. Select rows to focus the graph or CSV export. Existing actiVIty and UniversalFAIRkit result ZIPs can be imported here.

In **Settings**, choose **ZIP output folder** to copy completed archives into a separate subfolder for each benchmark session. A stopped actiVIty run copies the ZIPs it has already completed. Resuming uses the same session folder. **Copy current ZIPs** exports the current actiVIty session again or to a newly selected location. Leave the field blank to use the kit's own ZIP location.

## FairBench Kit, run queue and build management (0.1.9)

- **Test Kit selector:** choose **Standard Kit** (actiVIty FAIRkit) or **FairBench Kit** in the sidebar or on Home. Each Run Queue row stores its own target profile (Series S / Series X) and Test Kit; select rows and use **Apply to selected** to change them.
- **FairBench Kit (`fairbench-kit`):** runs the 4-pass suite (`pass0_prologue` cold boot, `pass1_save1`, `pass2_save2`, deterministic `pass3_city` sprint/pan), G1–G4 + Item 5 auditing (`gate_receipt.json`), `fair.json` guardrails, 1 Hz VRAM telemetry and PresentMon frametime/stutter metrics. Studio locates `fairbench-kit` beside the app, via `LUNA_FAIRBENCH_KIT`, or you can import it as a kit (imported kits extract to a visible `LunaKit-<name>` folder beside the game `.exe`; use **Open Kit Folder**).
- **Clean-only ZIP pulls:** Study waits for the runner process to exit, follows `FAIRBENCH_ZIP=`, `.zip.tmp` → `.zip` + `.ready` markers and the runner output directory, then copies completed zips atomically. Cancelled/invalid/crashed runs never upload or import a broken zip; their `failed_runs/<run_id>/` logs are opened from **Failed runs** / the cancellation dialog.
- **Gate verdicts:** the Results page shows the selected run's `gate_receipt.json` verdicts (`G1`–`G4`, `Item 5`, overall receipt and `consoleValuesHeld`).
- **Batch GitHub imports:** paste multiple GitHub/release URLs separated by newlines or commas in **+ Add source(s)**; all are added to the catalog and Run Queue in one action and can be downloaded/compiled in the background batch.
- **Interactive Run Queue:** the Home Run Queue panel lists every queued build, its revision/commit, profile, test kit and status. Reorder with Up/Down, pause/resume or remove individual rows, edit profile/test kit per row, or launch **Run selected** / **Run queue**.
- **Local builds:** import an already-downloaded or locally compiled `.exe`/folder from **Builds** → **Import local .exe / Import local folder**. Metadata is stored by SHA-256 and path; re-importing/moving the same build updates the reference instead of re-cloning or rebuilding.
- **Input hold + focus:** synthetic keys (Enter, menu confirmations, pass3 city traversal) hold at least 80 ms; focus acquisition retries and verifies the target window handle. Activity-kit Alt focus taps are repaired at launch to a held tap (≥60 ms).
- **Larp-family builds:** Larp, Larp RTX and Funk Larp (plus other forks) are detected via build-info/env-prefix metadata and exe names; FairBench receives the detected prefix (e.g. `LARP`, `FUNK_LARP`) and Studio passes per-item profile/test kit settings cleanly.

## Add a custom kit

Choose **Add bench kit** to import a kit ZIP or folder, or to create an editable `benchkit.json`. Imported kits are copied into the studio's local data folder. A custom kit can build from an existing source folder or clone an HTTPS Git remote into the selected build destination. Use a tag, commit, or remote branch such as `origin/main` to pin the source.

Example manifest for a CMake project with a built-in benchmark:

```json
{
  "version": 1,
  "sample_interval_seconds": 1,
  "build": {
    "cwd": "{build}",
    "command": ["cmake", "-S", "{source}", "-B", "{build}"]
  },
  "run": {
    "cwd": "{game_dir}",
    "command": ["{game}", "--benchmark", "--frame-csv", "{output}/frames.csv"],
    "duration_seconds": 120,
    "frame_csv": "{output}/frames.csv",
    "capture_tool": "Game benchmark",
    "input_backend": "none",
    "environment": {}
  }
}
```

The example build command configures CMake. For a compile step as well, call a kit script that runs both `cmake -S ... -B ...` and `cmake --build ...`. Replace the sample game flags with those supported by your executable. Commands use argument arrays. `{source}`, `{build}`, `{game}`, `{game_dir}`, `{kit}`, and `{output}` expand in paths, arguments and environment values. The custom run can use the selected executable or a launcher defined in the manifest. Optional run settings include GPU vendor and index, screenshot interval, timed input, and save staging within `{output}`. UniversalFAIRkit records process telemetry for the launched process, so prefer launching the benchmark executable directly.

Use `platform_commands` in a build or run to provide separate `linux` and `windows` argument arrays. For a benchmark queue, add a top-level `runs` array. Each run has its own `id` and can override any option in the shared `run` object. The app runs enabled entries in order and creates one ZIP per entry. Frame capture paths should include the ID, for example `{output}/{run}-frames.csv`, when multiple entries generate frame data.

To graph capture FPS and frame time, configure the game or a capture wrapper to write a fresh CSV with a frame-time column such as `frame_time_ms` or `MsBetweenPresents`. Runs without a frame capture can still show process memory. Each custom session writes its raw data and result ZIP under the build destination's `benchmark-results` folder. The studio stores the kit library and project settings under `%LOCALAPPDATA%\Benchmark Studio`.

## Plain interface

The interface ships with no artwork files. The Home banner, the startup splash, the sidebar mark and the navigation rows render as plain text and solid colors. The empty Results view shows text only. The charts draw recorded data as before.

## FairBench Director + Results Screen (0.3.0)

- FairBench Kit now ships an injected `fairbench_director.dll` companion (`\\.\pipe\fairbench_director`) with Record Mode hotkeys (`F9` start/stop, `F10` marker), Catmull-Rom timeline replay, weather/follow-entity/firefight/explosion triggers (seed 1337), and clean `input_fallback` when a build has no director exports.
- `audit_gates.ps1` now requires all RT counters for G2, requires both `DispatchMesh` and `ExecuteIndirect` for G4, and holds Item 5 when `sdk_presented_frames` is absent; console parity fails on missing expected readback keys and shader-replacement findings.
- Every completed run writes a cyberpunk-style `results_screen.json` + `results_screen.png` into the ZIP; Luna's Results page renders the sections, per-pass breakdown, and integrity gate strip.
