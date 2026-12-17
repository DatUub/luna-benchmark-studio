// FairBench Director companion DLL.
// Injected into the target game process; exposes a named-pipe controller on
// \\.\pipe\fairbench_director. It never hooks D3D12 or DXGI. Camera/scene
// control calls optional game-exported hooks; if the build does not export
// them the runner falls back to the input path.
#![allow(non_snake_case, non_camel_case_types)]

use std::ffi::c_void;
use std::fs;
use std::ptr;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

type HANDLE = *mut c_void;
type BOOL = i32;
type DWORD = u32;
type LPWSTR = *mut u16;

const PIPE_ACCESS_DUPLEX: DWORD = 0x00000003;
const PIPE_TYPE_BYTE: DWORD = 0x00000000;
const PIPE_READMODE_BYTE: DWORD = 0x00000000;
const PIPE_WAIT: DWORD = 0x00000000;
const PIPE_UNLIMITED_INSTANCES: DWORD = 255;
const INVALID_HANDLE_VALUE: HANDLE = -1isize as HANDLE;
const ERROR_PIPE_CONNECTED: DWORD = 535;
const VK_F9: i32 = 0x78;
const VK_F10: i32 = 0x79;

#[link(name = "kernel32")]
extern "system" {
    fn CreateThread(
        attrs: *mut c_void,
        stack: usize,
        start: Option<unsafe extern "system" fn(*mut c_void) -> DWORD>,
        param: *mut c_void,
        flags: DWORD,
        tid: *mut DWORD,
    ) -> HANDLE;
    fn CreateNamedPipeW(
        name: *const u16,
        open_mode: DWORD,
        pipe_mode: DWORD,
        max_instances: DWORD,
        out_buf: DWORD,
        in_buf: DWORD,
        timeout: DWORD,
        security: *mut c_void,
    ) -> HANDLE;
    fn ConnectNamedPipe(h: HANDLE, overlapped: *mut c_void) -> BOOL;
    fn DisconnectNamedPipe(h: HANDLE) -> BOOL;
    fn PeekNamedPipe(
        h: HANDLE,
        buf: *mut c_void,
        size: DWORD,
        read: *mut DWORD,
        avail: *mut DWORD,
        left: *mut DWORD,
    ) -> BOOL;
    fn ReadFile(h: HANDLE, buf: *mut c_void, n: DWORD, read: *mut DWORD, overlapped: *mut c_void) -> BOOL;
    fn WriteFile(h: HANDLE, buf: *const c_void, n: DWORD, written: *mut DWORD, overlapped: *mut c_void) -> BOOL;
    fn FlushFileBuffers(h: HANDLE) -> BOOL;
    fn CloseHandle(h: HANDLE) -> BOOL;
    fn GetLastError() -> DWORD;
    fn GetModuleHandleW(name: *const u16) -> HANDLE;
    fn GetProcAddress(module: HANDLE, name: *const u8) -> *const c_void;
    fn Sleep(ms: DWORD);
}

#[link(name = "user32")]
extern "system" {
    fn GetAsyncKeyState(vk: i32) -> i16;
}

const PIPE_NAME: &[u16] = &[
    92, 92, 46, 92, 112, 105, 112, 101, 92, 102, 97, 105, 114, 98, 101, 110, 99, 104, 95, 100,
    105, 114, 101, 99, 116, 111, 114, 0,
]; // \\.\pipe\fairbench_director

static RUNNING: AtomicBool = AtomicBool::new(false);
static REPLAY_GEN: AtomicU32 = AtomicU32::new(0);

type CameraFn = unsafe extern "system" fn(*mut f64) -> i32;
type SetCameraFn = unsafe extern "system" fn(f64, f64, f64, f64, f64, f64) -> i32;
type SetWeatherFn = unsafe extern "system" fn(i32) -> i32;
type FollowEntityFn = unsafe extern "system" fn(i32, f64) -> i32;
type FirefightFn = unsafe extern "system" fn(u32, f64) -> i32;
type ExplosionFn = unsafe extern "system" fn(f64, f64, f64, f64) -> i32;

unsafe fn host_proc(name: &[u8]) -> *const c_void {
    let module = GetModuleHandleW(ptr::null());
    if module.is_null() {
        return ptr::null();
    }
    GetProcAddress(module, name.as_ptr())
}

struct Hooks {
    camera: *const c_void,
    set_camera: *const c_void,
    weather: *const c_void,
    follow_entity: *const c_void,
    firefight: *const c_void,
    explosion: *const c_void,
}

unsafe fn load_hooks() -> Hooks {
    Hooks {
        camera: host_proc(b"fairbench_director_camera\0"),
        set_camera: host_proc(b"fairbench_director_set_camera\0"),
        weather: host_proc(b"fairbench_director_set_weather\0"),
        follow_entity: host_proc(b"fairbench_director_follow_entity\0"),
        firefight: host_proc(b"fairbench_director_firefight\0"),
        explosion: host_proc(b"fairbench_director_explosion\0"),
    }
}

impl Hooks {
    fn supported(&self) -> bool {
        !self.camera.is_null() && !self.set_camera.is_null()
    }
    fn features(&self) -> Vec<&'static str> {
        let mut f = Vec::new();
        if self.supported() { f.push("camera"); }
        if !self.set_camera.is_null() { f.push("set_camera"); }
        if !self.weather.is_null() { f.push("weather"); }
        if !self.follow_entity.is_null() { f.push("follow_entity"); }
        if !self.firefight.is_null() { f.push("firefight"); }
        if !self.explosion.is_null() { f.push("explosion"); }
        f
    }
}

unsafe fn sample_camera() -> Option<[f64; 7]> {
    let p = host_proc(b"fairbench_director_camera\0");
    if p.is_null() { return None; }
    let f: CameraFn = std::mem::transmute(p);
    let mut out = [0.0f64; 7];
    if f(out.as_mut_ptr()) == 1 { Some(out) } else { None }
}

unsafe fn apply_camera(h: &Hooks, x: f64, y: f64, z: f64, pitch: f64, yaw: f64, roll: f64) -> bool {
    if h.set_camera.is_null() { return false; }
    let f: SetCameraFn = std::mem::transmute(h.set_camera);
    f(x, y, z, pitch, yaw, roll) == 1
}

unsafe fn apply_weather(h: &Hooks, state: i32) -> bool {
    if h.weather.is_null() { return false; }
    let f: SetWeatherFn = std::mem::transmute(h.weather);
    f(state) == 1
}
unsafe fn apply_follow(h: &Hooks, entity: i32, orbit: f64) -> bool {
    if h.follow_entity.is_null() { return false; }
    let f: FollowEntityFn = std::mem::transmute(h.follow_entity);
    f(entity, orbit) == 1
}
unsafe fn apply_firefight(h: &Hooks, seed: u32, t: f64) -> bool {
    if h.firefight.is_null() { return false; }
    let f: FirefightFn = std::mem::transmute(h.firefight);
    f(seed, t) == 1
}
unsafe fn apply_explosion(h: &Hooks, x: f64, y: f64, z: f64, t: f64) -> bool {
    if h.explosion.is_null() { return false; }
    let f: ExplosionFn = std::mem::transmute(h.explosion);
    f(x, y, z, t) == 1
}

fn json_string(src: &str, key: &str) -> Option<String> {
    let needle = format!("\"{}\"", key);
    let pos = src.find(&needle)?;
    let after = &src[pos + needle.len()..];
    let colon = after.find(':')?;
    let rest = after[colon + 1..].trim_start();
    if !rest.starts_with('"') { return None; }
    let mut out = String::new();
    let mut chars = rest[1..].chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Some(out),
            '\\' => {
                if let Some(n) = chars.next() {
                    match n { 'n' => out.push('\n'), 't' => out.push('\t'), _ => out.push(n) }
                }
            }
            _ => out.push(c),
        }
    }
    None
}

fn json_number(src: &str, key: &str) -> Option<f64> {
    let needle = format!("\"{}\"", key);
    let pos = src.find(&needle)?;
    let after = &src[pos + needle.len()..];
    let colon = after.find(':')?;
    let rest = after[colon + 1..].trim_start();
    let end = rest
        .find(|c: char| !(c.is_ascii_digit() || c == '.' || c == '-' || c == '+' || c == 'e' || c == 'E'))
        .unwrap_or(rest.len());
    rest[..end].parse::<f64>().ok()
}

fn json_array_objects(src: &str, key: &str) -> Vec<String> {
    let mut out = Vec::new();
    let needle = format!("\"{}\"", key);
    let Some(mut pos) = src.find(&needle) else { return out; };
    let Some(start_rel) = src[pos + needle.len()..].find('[') else { return out; };
    pos = pos + needle.len() + start_rel + 1;
    let bytes = src.as_bytes();
    let mut depth = 0i32;
    let mut obj_start: Option<usize> = None;
    let mut in_str = false;
    let mut esc = false;
    let mut i = pos;
    while i < bytes.len() {
        let c = bytes[i] as char;
        if in_str {
            if esc { esc = false; } else if c == '\\' { esc = true; } else if c == '"' { in_str = false; }
        } else {
            match c {
                '"' => in_str = true,
                '{' => {
                    if depth == 0 { obj_start = Some(i); }
                    depth += 1;
                }
                '}' => {
                    depth -= 1;
                    if depth == 0 {
                        if let Some(s) = obj_start { out.push(src[s..=i].to_string()); }
                        obj_start = None;
                    }
                }
                ']' if depth == 0 => break,
                _ => {}
            }
        }
        i += 1;
    }
    out
}

fn catmull_rom(p0: f64, p1: f64, p2: f64, p3: f64, u: f64) -> f64 {
    let u2 = u * u;
    let u3 = u2 * u;
    0.5 * ((2.0 * p1) + (-p0 + p2) * u + (2.0 * p0 - 5.0 * p1 + 4.0 * p2 - p3) * u2
        + (-p0 + 3.0 * p1 - 3.0 * p2 + p3) * u3)
}

#[derive(Clone, Copy)]
struct Key {
    t: f64,
    x: f64,
    y: f64,
    z: f64,
    pitch: f64,
    yaw: f64,
    roll: f64,
}

fn interp(keys: &[Key], t: f64) -> Option<[f64; 6]> {
    if keys.is_empty() { return None; }
    if keys.len() == 1 || t <= keys[0].t {
        let k = &keys[0];
        return Some([k.x, k.y, k.z, k.pitch, k.yaw, k.roll]);
    }
    let last = keys.len() - 1;
    if t >= keys[last].t {
        let k = &keys[last];
        return Some([k.x, k.y, k.z, k.pitch, k.yaw, k.roll]);
    }
    let mut i = 0usize;
    while i + 1 < keys.len() && keys[i + 1].t <= t { i += 1; }
    let t0 = keys[i].t;
    let t1 = keys[i + 1].t;
    let span = if (t1 - t0).abs() < 1e-9 { 1.0 } else { t1 - t0 };
    let u = ((t - t0) / span).clamp(0.0, 1.0);
    let idx = |j: isize| -> Key {
        let clamped = j.clamp(0, last as isize) as usize;
        keys[clamped]
    };
    let a = idx(i as isize - 1);
    let b = keys[i];
    let c = keys[i + 1];
    let d = idx(i as isize + 2);
    Some([
        catmull_rom(a.x, b.x, c.x, d.x, u),
        catmull_rom(a.y, b.y, c.y, d.y, u),
        catmull_rom(a.z, b.z, c.z, d.z, u),
        catmull_rom(a.pitch, b.pitch, c.pitch, d.pitch, u),
        catmull_rom(a.yaw, b.yaw, c.yaw, d.yaw, u),
        catmull_rom(a.roll, b.roll, c.roll, d.roll, u),
    ])
}

fn weather_code(name: &str) -> i32 {
    match name.to_ascii_lowercase().as_str() {
        "clear" => 0,
        "overcast" => 1,
        "rain_wet" | "rain" | "wet" => 2,
        "dusk_neon" | "dusk" | "night_neon" | "night" => 3,
        other => other.parse::<i32>().unwrap_or(0),
    }
}

fn replay_thread(gen: u32, timeline_path: String, duration: f64) {
    unsafe {
        let hooks = load_hooks();
        if !hooks.supported() { return; }
        let Ok(text) = fs::read_to_string(&timeline_path) else { return; };
        let mut keys: Vec<Key> = Vec::new();
        for obj in json_array_objects(&text, "keyframes") {
            let t = json_number(&obj, "t").unwrap_or(-1.0);
            if t < 0.0 { continue; }
            keys.push(Key {
                t,
                x: json_number(&obj, "x").unwrap_or(0.0),
                y: json_number(&obj, "y").unwrap_or(0.0),
                z: json_number(&obj, "z").unwrap_or(0.0),
                pitch: json_number(&obj, "pitch").unwrap_or(0.0),
                yaw: json_number(&obj, "yaw").unwrap_or(0.0),
                roll: json_number(&obj, "roll").unwrap_or(0.0),
            });
        }
        keys.sort_by(|a, b| a.t.partial_cmp(&b.t).unwrap_or(std::cmp::Ordering::Equal));
        let seed_default = json_number(&text, "seed").unwrap_or(1337.0) as u32;
        let events = json_array_objects(&text, "events");
        let mut fired = vec![false; events.len()];
        let run_dur = if duration > 0.0 { duration } else {
            json_number(&text, "duration").unwrap_or(90.0)
        };
        let start = Instant::now();
        while RUNNING.load(Ordering::Relaxed) && REPLAY_GEN.load(Ordering::Relaxed) == gen {
            let elapsed = start.elapsed().as_secs_f64();
            if elapsed > run_dur + 0.25 { break; }
            if let Some(c) = interp(&keys, elapsed) {
                let _ = apply_camera(&hooks, c[0], c[1], c[2], c[3], c[4], c[5]);
            }
            for (i, ev) in events.iter().enumerate() {
                if fired[i] { continue; }
                let ev_t = json_number(ev, "t").unwrap_or(1e9);
                if elapsed >= ev_t {
                    fired[i] = true;
                    let kind = json_string(ev, "type").unwrap_or_default();
                    match kind.as_str() {
                        "weather" => {
                            let state = json_string(ev, "state").unwrap_or_else(|| "clear".into());
                            let _ = apply_weather(&hooks, weather_code(&state));
                        }
                        "follow_entity" => {
                            let entity = json_number(ev, "entity").unwrap_or(1.0) as i32;
                            let orbit = json_number(ev, "orbit").unwrap_or(1.0);
                            let _ = apply_follow(&hooks, entity, orbit);
                        }
                        "end_follow" => { let _ = apply_follow(&hooks, -1, 0.0); }
                        "firefight" => {
                            let seed = json_number(ev, "seed").unwrap_or(seed_default as f64) as u32;
                            let _ = apply_firefight(&hooks, seed, ev_t);
                        }
                        "explosion" => {
                            let x = json_number(ev, "x").unwrap_or(0.0);
                            let y = json_number(ev, "y").unwrap_or(0.0);
                            let z = json_number(ev, "z").unwrap_or(0.0);
                            let _ = apply_explosion(&hooks, x, y, z, ev_t);
                        }
                        _ => {}
                    }
                }
            }
            thread::sleep(Duration::from_millis(16));
        }
    }
}

fn write_recorded_timeline(path: &str, pass: &str, samples: &[[f64; 7]], markers: &[(f64, String)]) -> bool {
    let duration = samples.last().map(|s| s[0]).unwrap_or(0.0);
    let mut out = String::new();
    out.push_str("{\n  \"schema\": \"fairbench_spline_v1\",\n");
    out.push_str(&format!("  \"pass\": \"{}\",\n", pass.replace('"', "")));
    out.push_str("  \"mode\": \"recorded\",\n");
    out.push_str("  \"seed\": 1337,\n");
    out.push_str(&format!("  \"duration\": {:.3},\n", duration));
    out.push_str("  \"keyframes\": [\n");
    for (i, s) in samples.iter().enumerate() {
        let comma = if i + 1 < samples.len() { "," } else { "" };
        out.push_str(&format!(
            "    {{\"t\": {:.3}, \"x\": {:.4}, \"y\": {:.4}, \"z\": {:.4}, \"pitch\": {:.4}, \"yaw\": {:.4}, \"roll\": {:.4}}}{}\n",
            s[0], s[1], s[2], s[3], s[4], s[5], s[6], comma
        ));
    }
    out.push_str("  ],\n  \"events\": [],\n  \"markers\": [\n");
    for (i, (t, label)) in markers.iter().enumerate() {
        let comma = if i + 1 < markers.len() { "," } else { "" };
        out.push_str(&format!(
            "    {{\"t\": {:.3}, \"label\": \"{}\"}}{}\n",
            t, label.replace('"', ""), comma
        ));
    }
    out.push_str("  ]\n}\n");
    if let Some(parent) = std::path::Path::new(path).parent() {
        let _ = fs::create_dir_all(parent);
    }
    fs::write(path, out).is_ok()
}

struct RecordState {
    armed: bool,
    recording: bool,
    path: String,
    pass: String,
    t0: Option<Instant>,
    samples: Vec<[f64; 7]>,
    markers: Vec<(f64, String)>,
    last_sample: Instant,
}

impl RecordState {
    fn new() -> Self {
        Self {
            armed: false,
            recording: false,
            path: String::new(),
            pass: "pass3_city".into(),
            t0: None,
            samples: Vec::new(),
            markers: Vec::new(),
            last_sample: Instant::now(),
        }
    }
}

fn write_response(h: HANDLE, line: &str) {
    let mut written: DWORD = 0;
    let bytes = line.as_bytes();
    unsafe {
        let _ = WriteFile(h, bytes.as_ptr() as *const c_void, bytes.len() as DWORD, &mut written, ptr::null_mut());
        let _ = FlushFileBuffers(h);
    }
}

fn process_command(line: &str, hooks: &Hooks, rec: &mut RecordState, pipe_line: &str) -> Option<String> {
    let trimmed = line.trim();
    if trimmed.is_empty() { return None; }
    let cmd = json_string(trimmed, "cmd").unwrap_or_else(|| trimmed.to_ascii_lowercase());
    let ok = "true";
    match cmd.as_str() {
        "hello" | "ping" => {
            let features = hooks.features().iter().map(|f| format!("\"{}\"", f)).collect::<Vec<_>>().join(",");
            let reason = if hooks.supported() { "host director exports available" } else { "host build does not export fairbench_director_camera/set_camera" };
            Some(format!(
                "{{\"ok\":true,\"service\":\"fairbench_director\",\"version\":\"1.0\",\"supported\":{},\"features\":[{}],\"reason\":\"{}\"}}",
                if hooks.supported() { "true" } else { "false" }, features, reason
            ))
        }
        "record_arm" | "record" => {
            rec.armed = true;
            rec.recording = false;
            rec.path = json_string(trimmed, "timeline").or_else(|| json_string(trimmed, "path")).unwrap_or_else(|| "timelines/pass3_city_spline.json".into());
            rec.pass = json_string(trimmed, "pass").unwrap_or_else(|| "pass3_city".into());
            rec.samples.clear();
            rec.markers.clear();
            rec.t0 = None;
            Some(format!("{{\"ok\":true,\"armed\":true,\"path\":\"{}\",\"hotkeys\":{{\"start_stop\":\"F9\",\"marker\":\"F10\"}}}}", rec.path.replace('\\', "\\\\").replace('"', "")))
        }
        "record_stop" => {
            if rec.recording {
                rec.recording = false;
                let saved = write_recorded_timeline(&rec.path, &rec.pass, &rec.samples, &rec.markers);
                Some(format!("{{\"ok\":{},\"recording\":false,\"samples\":{},\"path\":\"{}\"}}", if saved { ok } else { "false" }, rec.samples.len(), rec.path.replace('\\', "\\\\").replace('"', "")))
            } else {
                Some("{\"ok\":true,\"recording\":false,\"samples\":0}".into())
            }
        }
        "record_status" => Some(format!(
            "{{\"ok\":true,\"armed\":{},\"recording\":{},\"samples\":{},\"markers\":{},\"path\":\"{}\"}}",
            rec.armed, rec.recording, rec.samples.len(), rec.markers.len(), rec.path.replace('\\', "\\\\").replace('"', "")
        )),
        "replay" => {
            if !hooks.supported() {
                return Some("{\"ok\":false,\"supported\":false,\"reason\":\"host director exports unavailable\"}".into());
            }
            let path = json_string(trimmed, "timeline").or_else(|| json_string(trimmed, "path")).unwrap_or_default();
            let duration = json_number(trimmed, "duration").unwrap_or(0.0);
            if path.is_empty() || !std::path::Path::new(&path).is_file() {
                return Some(format!("{{\"ok\":false,\"supported\":true,\"reason\":\"timeline not found: {}\"}}", path.replace('\\', "\\\\").replace('"', "")));
            }
            let gen = REPLAY_GEN.fetch_add(1, Ordering::Relaxed) + 1;
            let path_clone = path.clone();
            thread::spawn(move || replay_thread(gen, path_clone, duration));
            Some(format!("{{\"ok\":true,\"supported\":true,\"mode\":\"catmull_rom\",\"timeline\":\"{}\",\"duration\":{:.3}}}", path.replace('\\', "\\\\").replace('"', ""), duration))
        }
        "replay_stop" => {
            REPLAY_GEN.fetch_add(1, Ordering::Relaxed);
            Some("{\"ok\":true,\"stopped\":true}".into())
        }
        "set_camera" => {
            let x = json_number(trimmed, "x").unwrap_or(0.0);
            let y = json_number(trimmed, "y").unwrap_or(0.0);
            let z = json_number(trimmed, "z").unwrap_or(0.0);
            let pitch = json_number(trimmed, "pitch").unwrap_or(0.0);
            let yaw = json_number(trimmed, "yaw").unwrap_or(0.0);
            let roll = json_number(trimmed, "roll").unwrap_or(0.0);
            let applied = unsafe { apply_camera(hooks, x, y, z, pitch, yaw, roll) };
            Some(format!("{{\"ok\":{},\"applied\":{}}}", applied, applied))
        }
        "weather" => {
            let state = json_number(trimmed, "state").map(|v| v as i32)
                .unwrap_or_else(|| weather_code(&json_string(trimmed, "state").unwrap_or_default()));
            let applied = unsafe { apply_weather(hooks, state) };
            Some(format!("{{\"ok\":{},\"applied\":{},\"state\":{}}}", applied, applied, state))
        }
        "follow_entity" => {
            let entity = json_number(trimmed, "entity").unwrap_or(1.0) as i32;
            let orbit = json_number(trimmed, "orbit").unwrap_or(1.0);
            let applied = unsafe { apply_follow(hooks, entity, orbit) };
            Some(format!("{{\"ok\":{},\"applied\":{},\"entity\":{}}}", applied, applied, entity))
        }
        "firefight" => {
            let seed = json_number(trimmed, "seed").unwrap_or(1337.0) as u32;
            let t = json_number(trimmed, "t").unwrap_or(0.0);
            let applied = unsafe { apply_firefight(hooks, seed, t) };
            Some(format!("{{\"ok\":{},\"applied\":{},\"seed\":{},\"t\":{:.3}}}", applied, applied, seed, t))
        }
        "explosion" => {
            let x = json_number(trimmed, "x").unwrap_or(0.0);
            let y = json_number(trimmed, "y").unwrap_or(0.0);
            let z = json_number(trimmed, "z").unwrap_or(0.0);
            let t = json_number(trimmed, "t").unwrap_or(0.0);
            let applied = unsafe { apply_explosion(hooks, x, y, z, t) };
            Some(format!("{{\"ok\":{},\"applied\":{},\"t\":{:.3}}}", applied, applied, t))
        }
        "shutdown" => Some("{\"ok\":true,\"shutdown\":true}".into()),
        other => {
            let _ = pipe_line;
            Some(format!("{{\"ok\":false,\"error\":\"unknown command {}\"}}", other.replace('"', "")))
        }
    }
}

unsafe extern "system" fn pipe_thread(_param: *mut c_void) -> DWORD {
    let hooks = load_hooks();
    let mut rec = RecordState::new();
    let mut prev_f9 = false;
    let mut prev_f10 = false;
    while RUNNING.load(Ordering::Relaxed) {
        let h = CreateNamedPipeW(
            PIPE_NAME.as_ptr(),
            PIPE_ACCESS_DUPLEX,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
            PIPE_UNLIMITED_INSTANCES,
            65536,
            65536,
            0,
            ptr::null_mut(),
        );
        if h == INVALID_HANDLE_VALUE {
            Sleep(250);
            continue;
        }
        let connected = ConnectNamedPipe(h, ptr::null_mut()) != 0 || GetLastError() == ERROR_PIPE_CONNECTED;
        if !connected {
            CloseHandle(h);
            Sleep(100);
            continue;
        }
        let mut pending = String::new();
        let mut shutdown = false;
        while RUNNING.load(Ordering::Relaxed) && !shutdown {
            let mut avail: DWORD = 0;
            let peek = PeekNamedPipe(h, ptr::null_mut(), 0, ptr::null_mut(), &mut avail, ptr::null_mut());
            if peek == 0 { break; }
            if avail > 0 {
                let mut buf = [0u8; 4096];
                let mut read: DWORD = 0;
                if ReadFile(h, buf.as_mut_ptr() as *mut c_void, avail.min(4096), &mut read, ptr::null_mut()) != 0 && read > 0 {
                    pending.push_str(&String::from_utf8_lossy(&buf[..read as usize]));
                }
                while let Some(pos) = pending.find('\n') {
                    let line = pending[..pos].to_string();
                    pending.drain(..=pos);
                    if let Some(resp) = process_command(&line, &hooks, &mut rec, &line) {
                        if resp.contains("\"shutdown\":true") { shutdown = true; }
                        write_response(h, &(resp + "\n"));
                    }
                }
            }
            // Hotkeys for Record Mode: F9 start/stop, F10 marker
            let f9 = (GetAsyncKeyState(VK_F9) as u16 & 0x8001) != 0;
            let f10 = (GetAsyncKeyState(VK_F10) as u16 & 0x8001) != 0;
            if rec.armed && f9 && !prev_f9 {
                if !rec.recording {
                    rec.recording = true;
                    rec.samples.clear();
                    rec.markers.clear();
                    rec.t0 = Some(Instant::now());
                    rec.last_sample = Instant::now();
                } else {
                    rec.recording = false;
                    let _ = write_recorded_timeline(&rec.path, &rec.pass, &rec.samples, &rec.markers);
                }
            }
            if rec.armed && f10 && !prev_f10 {
                if let Some(t0) = rec.t0 {
                    if rec.recording {
                        let t = t0.elapsed().as_secs_f64();
                        rec.markers.push((t, "marker".into()));
                    }
                }
            }
            prev_f9 = f9;
            prev_f10 = f10;
            if rec.recording {
                if rec.last_sample.elapsed() >= Duration::from_millis(16) {
                    rec.last_sample = Instant::now();
                    if let Some(cam) = sample_camera() {
                        let t = rec.t0.map(|t0| t0.elapsed().as_secs_f64()).unwrap_or(0.0);
                        rec.samples.push([t, cam[0], cam[1], cam[2], cam[3], cam[4], cam[5]]);
                        if rec.samples.len() > 20000 { rec.samples.remove(0); }
                    }
                }
            }
            Sleep(16);
        }
        let _ = DisconnectNamedPipe(h);
        let _ = CloseHandle(h);
    }
    0
}

#[no_mangle]
pub extern "system" fn DllMain(_hinst: *mut c_void, reason: DWORD, _reserved: *mut c_void) -> BOOL {
    match reason {
        1 => {
            RUNNING.store(true, Ordering::Relaxed);
            unsafe {
                let _ = CreateThread(ptr::null_mut(), 0, Some(pipe_thread), ptr::null_mut(), 0, ptr::null_mut());
            }
            1
        }
        0 => {
            RUNNING.store(false, Ordering::Relaxed);
            REPLAY_GEN.fetch_add(1, Ordering::Relaxed);
            1
        }
        _ => 1,
    }
}

// Silence unused warnings for imported timestamp helper retained for diagnostics.
#[allow(dead_code)]
fn utc_seconds() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}
