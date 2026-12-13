# Benchmark Studio

Benchmark Studio is a Windows desktop app for compiling builds, running bench kits, and comparing results. It includes the supplied actiVIty FAIRkit and supports custom kits that use UniversalFAIRkit's collector.

## Launch

Download the Windows x64 executable from the [latest release](https://github.com/ScikuVRC/luna-benchmark-studio/releases/latest) and open it. It includes Python, the original actiVIty kit, and the custom benchmark collector. Game and build prerequisites are still handled by each kit.

For a source checkout, double-click **Launch Benchmark Studio.cmd** with Python 3.10 or newer on your PATH. Run **Install Collector Support.cmd** once to enable custom benchmarks from the source checkout.

To rebuild the executable, install the collector dependencies and PyInstaller into a Windows Python environment, then run `python -m PyInstaller --noconfirm "Benchmark Studio.spec"` from the project folder. The build writes `dist/Benchmark Studio.exe`.

Use **Settings → Animate launcher** to turn splash, Home, and navigation motion on or off. Launcher motion pauses while a benchmark is running.

## Run the bundled kit

1. On **Home**, pick the build destination and your game executable. Use a local drive for the build destination. A path without spaces gives the kit's build tools the best compatibility. To add a source or a different release, paste its GitHub release link, or enter its HTTPS Git URL and an optional tag or commit, then choose **Add source to builds**, or click **Browse activity.wtf/review** to pick repositories currently under review.
2. In **Builds**, click **+ Add source** to add a custom Git/release URL (with an optional expected SHA-256) or import repositories directly from [`https://activity.wtf/review`](https://activity.wtf/review). Inside **+ Add source**, use **Detect GPUs** to probe repository READMEs, filter by GPU vendor (including **My GPU** or **My GPU + ?**), and click **Add all visible** to import matching sources at once. The footer also links directly to **activity.wtf/review ↗**. Click **Download** next to a single build, or click **Queue visible** to download, compile, verify SHA-256, and queue all visible builds sequentially (skipping any build that fails). Progress and errors are shown in Studio, and **Open job log** opens the detailed output. Install Git, Rust, and the Visual Studio C++/Windows SDK prerequisites before downloading. **Update** appears when Studio finds a newer revision for an installed build. **Delete** removes that build's source, binaries, and queue entry.
3. Click **Verify SHA** in **Builds** to verify downloaded runtime DLLs, Intel PresentMon, git commit SHAs, compiled build executables, and your game executable against official or user-pinned SHA-256 hashes. Studio records each compiled build's SHA-256 after setup and warns before running if any verified file mismatches or changed. From the **SHA-256 & Malware Scan** dialog you can pin or set expected hashes, look up any computed hash on VirusTotal, or run an on-demand local **Windows Defender** (`MpCmdRun.exe`) scan.
4. In **Settings**, you can pick PresentMon and edit the queue, controller bindings, Series S and X profiles, and other actiVIty configuration files in the kit copy. Save each file after editing. Downloads and updates change only the queue entry for the affected build.
5. On **Home**, choose **Run benchmark** or **Resume**. **All queued builds** runs the queue on both console profiles. Leave the run code blank for local testing. PresentMon needs administrator access or a suitably configured Performance Log Users account. The kit can take over game input and capture screenshots while it runs.
6. **Results** shows summary comparisons and game FPS and process memory timelines where those measurements exist. Use the session and pass filters to compare matching runs. Select rows to focus the graph or CSV export. Existing actiVIty and UniversalFAIRkit result ZIPs can be imported here.

In **Settings**, choose **ZIP output folder** to copy completed archives into a separate subfolder for each benchmark session. A stopped actiVIty run copies the ZIPs it has already completed. Resuming uses the same session folder. **Copy current ZIPs** exports the current actiVIty session again or to a newly selected location. Leave the field blank to use the kit's own ZIP location.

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

To graph capture FPS and frame time, configure the game or a capture wrapper to write a fresh CSV with a frame-time column such as `frame_time_ms` or `MsBetweenPresents`. Runs without a frame capture can still show process memory. Each custom session writes its raw data and result ZIP under the build destination's `benchmark-results` folder. The studio stores the kit library and project settings under `%LOCALAPPDATA%\Benchmark Studio`.

## LUNA artwork

The app uses the supplied `assets/luna-asset-sheet.png` for the Home banner, Windows icon, navigation icons, kit chooser, first-run splash, and empty Results view. The charts display recorded data separately from the Results illustration.

### Original banner

The built-in ImageGen tool generated `assets/lunar-orbit.png` from this prompt.

> Use case: photorealistic-natural. Create a 3:1 landscape background banner for a desktop PC benchmark dashboard. Cinematic realistic lunar orbit seen from space. A large, cratered waxing crescent moon on the far right at about 80 percent of the image width, centered vertically, lit by a cool blue-white rim. Indigo-black skies, a few subtle stars, and understated cold blue atmospheric haze around the moon. Left half almost uniformly dark navy with generous negative space for high-contrast overlay text. Crisp lunar surface details. Dark lower edge. No graphics, no interface, no text, no logos, no watermark.
