# FairBench Director companion

`tools/fairbench_director.dll` is a native injected companion (`\\.\pipe\fairbench_director`).
It never hooks D3D12/DXGI. On connect the runner injects it into the launched build, sends `{"cmd":"hello"}`,
and uses it only when the host executable exports `fairbench_director_camera` and
`fairbench_director_set_camera` (see `schema/ipc_schema.json`). Otherwise the run falls back to the
existing 80ms-hold input path and records `"mode": "input_fallback"` in `fair.json`.

## Modes

- **Record Mode:** arm with `record_arm`, then press `F9` to start/stop recording and `F10` to drop a
  timestamped marker. Samples camera `(x,y,z,pitch,yaw,roll,t)` at ~60 Hz into
  `timelines\pass<N>_spline.json` in the `fairbench_spline_v1` format.
- **Benchmark Mode:** the runner sends `replay` with a timeline. The director thread replays keyframes
  with time-based Catmull-Rom interpolation and triggers weather, follow-entity, seeded firefight
  (`seed: 1337`) and explosion events at their exact timeline timestamps.
- **Fallback:** injection failure, pipe timeout, missing timeline, or missing host exports yields
  `input_fallback` cleanly without failing the run.

## Build

From PowerShell: `powershell -ExecutionPolicy Bypass -File director\build.ps1` (requires Rust + MSVC build tools).
