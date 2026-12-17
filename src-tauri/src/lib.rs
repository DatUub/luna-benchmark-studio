use base64::{engine::general_purpose::STANDARD, Engine as _};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager, State};

#[derive(Default)]
struct AppState {
    job_pid: Arc<Mutex<Option<u32>>>,
    job_status: Arc<Mutex<Value>>,
    queue_running: Arc<Mutex<bool>>,
    abort_flag: Arc<Mutex<bool>>,
    started_at: Arc<Mutex<Option<Instant>>>,
}

#[derive(Clone)]
struct RunContext {
    app: AppHandle,
    job_pid: Arc<Mutex<Option<u32>>>,
    job_status: Arc<Mutex<Value>>,
    queue_running: Arc<Mutex<bool>>,
    abort_flag: Arc<Mutex<bool>>,
    started_at: Arc<Mutex<Option<Instant>>>,
}

struct PreparedRun {
    command: tokio::process::Command,
    item_id: Option<String>,
    name: String,
    kit_label: String,
}

struct FinishedRun {
    exit_code: i32,
    zip_marker: Option<String>,
    cancel_marker: Option<String>,
}

fn app_data_dir() -> PathBuf {
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        return PathBuf::from(local).join("Benchmark Studio");
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join(".local/share/benchmark-studio");
    }
    PathBuf::from(".bench-studio")
}

fn state_path() -> PathBuf {
    app_data_dir().join("projects.json")
}

const GTA_BG_BYTES: &[u8] = include_bytes!("../../assets/gta-vi-wallpaper.png");

fn ensure_gta_background(dir: &Path) {
    let target = dir.join("gta-vi-wallpaper.png");
    if !target.is_file() {
        let _ = fs::write(target, GTA_BG_BYTES);
    }
}

fn themes_dir() -> PathBuf {
    let base = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|p| p.to_path_buf()))
        .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")));
    base.join("themes")
}

fn mime_for_path(path: &Path) -> Option<&'static str> {
    match path.extension().and_then(|s| s.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
        "png" => Some("image/png"),
        "jpg" | "jpeg" => Some("image/jpeg"),
        "webp" => Some("image/webp"),
        "gif" => Some("image/gif"),
        "svg" => Some("image/svg+xml"),
        _ => None,
    }
}

fn file_to_data_url(path: &Path) -> Option<String> {
    let mime = mime_for_path(path)?;
    let bytes = fs::read(path).ok()?;
    Some(format!("data:{};base64,{}", mime, STANDARD.encode(bytes)))
}

fn resolve_theme_background(value: &str, theme_dir: &Path) -> String {
    let trimmed = value.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let lower = trimmed.to_ascii_lowercase();
    if lower.starts_with("data:") || lower.starts_with("https://") || lower.starts_with("http://") {
        return trimmed.to_string();
    }
    let candidate = Path::new(trimmed);
    if candidate.is_absolute() {
        return file_to_data_url(candidate).unwrap_or_default();
    }
    if candidate.components().any(|c| matches!(c, std::path::Component::ParentDir)) {
        return String::new();
    }
    file_to_data_url(&theme_dir.join(candidate)).unwrap_or_default()
}

fn default_extra_vars(id: &str) -> Option<Vec<(&'static str, &'static str)>> {
    match id {
        "nova-blue" => Some(vec![
            ("--accent-2", "#2563EB"),
            ("--accent-3", "#38BDF8"),
            ("--cta-gradient", "linear-gradient(135deg, var(--accent), var(--accent-2))"),
            ("--cta-text", "#04141B"),
        ]),
        "blue-pink" => Some(vec![
            ("--accent-2", "#38BDF8"),
            ("--accent-3", "#8B5CF6"),
            ("--cta-gradient", "linear-gradient(135deg, var(--accent-2), var(--accent))"),
            ("--cta-text", "#FFFFFF"),
        ]),
        "gta-vi" => Some(vec![
            ("--accent-2", "#FF2E93"),
            ("--accent-3", "#00D4FF"),
            ("--cta-gradient", "linear-gradient(135deg, var(--accent-2), var(--accent))"),
            ("--cta-text", "#FFFFFF"),
        ]),
        _ => None,
    }
}

fn seed_theme_files(dir: &Path) -> Result<(), String> {
    fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    ensure_gta_background(dir);
    let has_json = fs::read_dir(dir).map_err(|e| e.to_string())?
        .flatten()
        .any(|entry| entry.path().extension().and_then(|s| s.to_str()).map(|s| s.eq_ignore_ascii_case("json")).unwrap_or(false));
    if has_json {
        return Ok(());
    }
    let seeds: [(&str, Value); 3] = [
        ("nova-blue.json", json!({
            "id": "nova-blue",
            "name": "Nova Blue",
            "author": "Bench Studio",
            "vars": {
                "--bg-base": "#040B18",
                "--bg-panel": "rgba(10, 14, 24, 0.58)",
                "--bg-sidebar": "rgba(8, 11, 20, 0.65)",
                "--border-subtle": "rgba(56, 189, 248, 0.14)",
                "--accent": "#0EA5E9",
                "--accent-soft": "rgba(14, 165, 233, 0.16)",
                "--glow-1": "rgba(6, 182, 212, 0.22)",
                "--glow-2": "rgba(37, 99, 235, 0.20)",
                "--accent-2": "#2563EB",
                "--accent-3": "#38BDF8",
                "--cta-gradient": "linear-gradient(135deg, var(--accent), var(--accent-2))",
                "--cta-text": "#04141B"
            }
        })),
        ("blue-pink.json", json!({
            "id": "blue-pink",
            "name": "Blue Pink",
            "author": "Bench Studio",
            "vars": {
                "--bg-base": "#0D061B",
                "--bg-panel": "rgba(10, 14, 24, 0.58)",
                "--bg-sidebar": "rgba(8, 11, 20, 0.65)",
                "--border-subtle": "rgba(236, 72, 153, 0.14)",
                "--accent": "#EC4899",
                "--accent-soft": "rgba(236, 72, 153, 0.16)",
                "--glow-1": "rgba(56, 189, 248, 0.22)",
                "--glow-2": "rgba(236, 72, 153, 0.20)",
                "--accent-2": "#38BDF8",
                "--accent-3": "#8B5CF6",
                "--cta-gradient": "linear-gradient(135deg, var(--accent-2), var(--accent))",
                "--cta-text": "#FFFFFF"
            }
        })),
        ("gta-vi.json", json!({
            "id": "gta-vi",
            "name": "GTA VI Vibe",
            "author": "Bench Studio",
            "backgroundImage": "gta-vi-wallpaper.png",
            "vars": {
                "--bg-base": "#160814",
                "--bg-panel": "rgba(10, 14, 24, 0.58)",
                "--bg-sidebar": "rgba(8, 11, 20, 0.65)",
                "--border-subtle": "rgba(255, 138, 76, 0.14)",
                "--accent": "#FF8A4C",
                "--accent-soft": "rgba(255, 138, 76, 0.16)",
                "--glow-1": "rgba(255, 138, 76, 0.22)",
                "--glow-2": "rgba(255, 46, 147, 0.20)",
                "--accent-2": "#FF2E93",
                "--accent-3": "#00D4FF",
                "--cta-gradient": "linear-gradient(135deg, var(--accent-2), var(--accent))",
                "--cta-text": "#FFFFFF"
            }
        })),
    ];
    for (filename, value) in seeds {
        let text = serde_json::to_string_pretty(&value).map_err(|e| e.to_string())?;
        fs::write(dir.join(filename), text + "\n").map_err(|e| e.to_string())?;
    }
    Ok(())
}

fn load_themes() -> Vec<Value> {
    let dir = themes_dir();
    let _ = seed_theme_files(&dir);
    let mut themes: Vec<Value> = Vec::new();
    let mut seen_ids: HashSet<String> = HashSet::new();
    if let Ok(entries) = fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().and_then(|s| s.to_str()).map(|s| !s.eq_ignore_ascii_case("json")).unwrap_or(true) {
                continue;
            }
            let Ok(text) = fs::read_to_string(&path) else { continue; };
            let Ok(mut data) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) else { continue; };
            let Some(id) = data.get("id").and_then(|v| v.as_str()).map(|s| s.trim().to_string()) else { continue; };
            let Some(name) = data.get("name").and_then(|v| v.as_str()).map(|s| s.trim().to_string()) else { continue; };
            if id.is_empty() || name.is_empty() || !data.get("vars").map(|v| v.is_object()).unwrap_or(false) {
                continue;
            }
            if !seen_ids.insert(id.clone()) { continue; }
            let author = data.get("author").and_then(|v| v.as_str()).unwrap_or("Custom").to_string();
            if let Some(extras) = default_extra_vars(&id) {
                if let Some(vars) = data.get_mut("vars").and_then(|v| v.as_object_mut()) {
                    for (key, value) in extras {
                        if !vars.contains_key(key) {
                            vars.insert(key.to_string(), json!(value));
                        }
                    }
                    if let Some(panel) = vars.get("--bg-panel").and_then(|v| v.as_str()) {
                        if panel == "rgba(10, 14, 24, 0.55)" {
                            vars.insert("--bg-panel".to_string(), json!("rgba(10, 14, 24, 0.58)"));
                        }
                    }
                }
            }
            if id == "gta-vi" {
                ensure_gta_background(&dir);
                let has_bg = data.get("backgroundImage").and_then(|v| v.as_str()).map(|s| !s.trim().is_empty()).unwrap_or(false);
                if !has_bg {
                    data["backgroundImage"] = json!("gta-vi-wallpaper.png");
                }
            }
            let background_raw = data.get("backgroundImage").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
            let background_data = if background_raw.is_empty() {
                String::new()
            } else {
                resolve_theme_background(&background_raw, &dir)
            };
            if !background_data.is_empty() {
                data["backgroundImageData"] = json!(background_data);
            }
            data["id"] = json!(id);
            data["name"] = json!(name);
            data["author"] = json!(author);
            themes.push(data);
        }
    }
    let order = |id: &str| -> usize {
        match id { "nova-blue" => 0, "blue-pink" => 1, "gta-vi" => 2, _ => 3 }
    };
    themes.sort_by(|a, b| {
        let ai = a.get("id").and_then(|v| v.as_str()).unwrap_or("");
        let bi = b.get("id").and_then(|v| v.as_str()).unwrap_or("");
        order(ai).cmp(&order(bi)).then_with(|| ai.cmp(bi))
    });
    themes
}

fn resolve_theme_id(value: &str, themes: &[Value]) -> String {
    let needle = value.trim();
    for theme in themes {
        if theme.get("id").and_then(|v| v.as_str()) == Some(needle) {
            return needle.to_string();
        }
    }
    for theme in themes {
        if theme.get("name").and_then(|v| v.as_str()) == Some(needle) {
            return theme.get("id").and_then(|v| v.as_str()).unwrap_or(needle).to_string();
        }
    }
    themes.first().and_then(|t| t.get("id")).and_then(|v| v.as_str()).unwrap_or("nova-blue").to_string()
}

fn current_theme_id(state: &Value, themes: &[Value]) -> String {
    let stored = state.get("theme").and_then(|v| v.as_str()).unwrap_or("");
    resolve_theme_id(stored, themes)
}

fn sha256_file(path: &Path) -> String {
    let mut hasher = Sha256::new();
    if let Ok(bytes) = fs::read(path) {
        hasher.update(&bytes);
        return format!("{:x}", hasher.finalize());
    }
    String::new()
}

fn normalize_kit(value: &str) -> String {
    let text = value.trim().to_lowercase().replace('_', "-").replace(' ', "-");
    if text == "fairbench" || text == "fairbench-kit" || text == "fairbenchkit" {
        "fairbench".to_string()
    } else {
        "standard".to_string()
    }
}

fn kit_label(value: &str) -> String {
    if normalize_kit(value) == "fairbench" {
        "FairBench Kit".to_string()
    } else {
        "Standard Kit".to_string()
    }
}

fn normalize_profile(value: &str) -> String {
    let text = value.trim().to_lowercase();
    if text.contains("x") || text == "series-x" || text == "seriesx" {
        "series-x".to_string()
    } else {
        "series-s".to_string()
    }
}

fn read_state() -> Value {
    let path = state_path();
    if let Ok(text) = fs::read_to_string(&path) {
        if let Ok(mut state) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
            if state.get("projects").and_then(|v| v.as_array()).map(|a| !a.is_empty()).unwrap_or(false) {
                if state.get("active").and_then(|v| v.as_u64()).is_none() {
                    state["active"] = json!(0);
                }
                return state;
            }
        }
    }
    json!({
        "active": 0,
        "projects": [{
            "name": "Standard Kit",
            "root": "",
            "mode": "activity",
            "build_dir": "",
            "game": "",
            "presentmon": "",
            "source": "",
            "ref": "",
            "code": "",
            "only": "",
            "imports": [],
            "zip_output": "",
            "test_kit": "standard",
            "profile": "series-s",
            "run_queue": [],
            "local_builds": [],
            "build_registry": {}
        }],
        "theme": "Nova Blue"
    })
}

fn write_state(state: &Value) -> Result<(), String> {
    let path = state_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let text = serde_json::to_string_pretty(state).map_err(|e| e.to_string())?;
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, text).map_err(|e| e.to_string())?;
    fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    Ok(())
}

fn active_index(state: &Value) -> usize {
    let len = state.get("projects").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0);
    if len == 0 { return 0; }
    let idx = state.get("active").and_then(|v| v.as_u64()).unwrap_or(0) as usize;
    idx.min(len - 1)
}

fn active_project<'a>(state: &'a Value) -> &'a Value {
    let idx = active_index(state);
    state["projects"].get(idx).unwrap_or(&state["projects"][0])
}

fn project_root(project: &Value) -> PathBuf {
    PathBuf::from(project.get("root").and_then(|v| v.as_str()).unwrap_or(""))
}

fn find_fairbench_root(project: &Value) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(env_kit) = std::env::var("LUNA_FAIRBENCH_KIT") {
        if !env_kit.trim().is_empty() {
            candidates.push(PathBuf::from(env_kit));
        }
    }
    if let Some(fb) = project.get("fairbench_root").and_then(|v| v.as_str()) {
        if !fb.trim().is_empty() {
            candidates.push(PathBuf::from(fb));
        }
    }
    let root = project_root(project);
    if !root.as_os_str().is_empty() {
        candidates.push(root.clone());
    }
    let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(|p| p.to_path_buf())).unwrap_or_else(|| cwd.clone());
    for base in [cwd.clone(), exe_dir.clone()] {
        let mut cursor = Some(base.as_path());
        for _ in 0..6 {
            if let Some(dir) = cursor {
                candidates.push(dir.join("fairbench-kit"));
                candidates.push(dir.join("luna-benchmark-studio").join("assets").join("fairbench-kit"));
                cursor = dir.parent();
            }
        }
    }
    if let Ok(d) = std::env::var("USERPROFILE") {
        candidates.push(PathBuf::from(d).join("luna-benchmark-studio").join("assets").join("fairbench-kit"));
    }
    candidates.push(PathBuf::from(r"D:\Game DEV\luna-benchmark-studio\assets\fairbench-kit"));
    candidates.into_iter().find(|p| p.join("run_fairbench.ps1").is_file())
}

fn project_builds(project: &Value) -> Vec<Value> {
    let work = PathBuf::from(project.get("build_dir").and_then(|v| v.as_str()).unwrap_or(""));
    let mut cards = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();
    let queue = project.get("run_queue").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut add_card = |seen: &mut HashSet<String>, slug: &str, name: &str, revision: &str, exe_path: &str, status: &str, status_class: &str,
                        queued: bool, queue_id: &str, folder_override: &str| {
        if slug.is_empty() || !seen.insert(slug.to_string()) { return; }
        let folder = if !folder_override.is_empty() {
            folder_override.to_string()
        } else if !exe_path.is_empty() {
            Path::new(exe_path).parent().map(|p| p.to_string_lossy().to_string()).unwrap_or_default()
        } else if !work.as_os_str().is_empty() {
            work.join(format!("{}-run", slug)).to_string_lossy().to_string()
        } else {
            String::new()
        };
        let has_exe = !exe_path.is_empty() && Path::new(exe_path).is_file();
        let final_status = if has_exe { status } else { "NOT_BUILT" };
        let final_class = if has_exe { status_class } else { "not-built" };
        cards.push(json!({
            "slug": slug,
            "name": name,
            "revision": if revision.is_empty() { "latest" } else { revision },
            "path": if exe_path.is_empty() { "not built yet" } else { exe_path },
            "folder": folder,
            "status": final_status,
            "statusClass": final_class,
            "installed": has_exe && (final_status == "INSTALLED" || final_status == "LOCAL"),
            "local": has_exe && final_status == "LOCAL",
            "queued": queued,
            "queueItem": queue_id,
        }));
    };
    for item in &queue {
        let slug = item.get("slug").and_then(|v| v.as_str()).unwrap_or("");
        if slug.is_empty() { continue; }
        let qid = item.get("id").and_then(|v| v.as_str()).unwrap_or("");
        let name = item.get("name").and_then(|v| v.as_str()).unwrap_or(slug);
        let mut revision = item.get("revision").and_then(|v| v.as_str()).unwrap_or("latest").to_string();
        let info_path = work.join("build-info").join(format!("{}.json", slug));
        let info = fs::read_to_string(&info_path).ok().and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok());
        let mut exe_path = item.get("exe_path").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let mut status = "QUEUED";
        let mut status_class = "queued";
        if let Some(info) = info {
            if info.get("version").and_then(|v| v.as_str()).is_some() && revision == "latest" {
                revision = info["version"].as_str().unwrap_or("latest").to_string();
            }
            if exe_path.is_empty() {
                let run_exe = info.get("runExe").and_then(|v| v.as_str()).unwrap_or("");
                if !run_exe.is_empty() {
                    exe_path = work.join(format!("{}-run", slug)).join(run_exe).to_string_lossy().to_string();
                }
            }
            if !exe_path.is_empty() && Path::new(&exe_path).is_file() {
                status = "INSTALLED";
                status_class = "installed";
            } else {
                status = "NOT_BUILT";
                status_class = "not-built";
            }
        }
        add_card(&mut seen, slug, name, &revision, &exe_path, status, status_class, true, qid, "");
    }
    for local in project.get("local_builds").and_then(|v| v.as_array()).cloned().unwrap_or_default() {
        let slug = local.get("slug").and_then(|v| v.as_str()).unwrap_or("");
        let name = local.get("name").and_then(|v| v.as_str()).unwrap_or(slug);
        let rev = local.get("version").or_else(|| local.get("commit")).and_then(|v| v.as_str()).unwrap_or("local");
        let exe = local.get("exe").and_then(|v| v.as_str()).unwrap_or("");
        let queued_item = queue.iter().find(|q| q.get("slug").and_then(|v| v.as_str()) == Some(slug));
        add_card(&mut seen, slug, name, rev, exe, "LOCAL", "local", queued_item.is_some(),
                 queued_item.and_then(|q| q.get("id")).and_then(|v| v.as_str()).unwrap_or(""),
                 local.get("root").and_then(|v| v.as_str()).unwrap_or(""));
    }
    if work.is_dir() {
        if let Ok(entries) = fs::read_dir(work.join("build-info")) {
            for entry in entries.flatten() {
                let path = entry.path();
                if path.extension().and_then(|e| e.to_str()) != Some("json") { continue; }
                let slug = path.file_stem().and_then(|s| s.to_str()).unwrap_or("").to_string();
                if slug.is_empty() || seen.contains(&slug) { continue; }
                if let Ok(text) = fs::read_to_string(&path) {
                    if let Ok(info) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
                        let ready = info.get("ready").and_then(|v| v.as_bool()).unwrap_or(false);
                        let run_exe = info.get("runExe").and_then(|v| v.as_str()).unwrap_or("");
                        let exe_path = if run_exe.is_empty() {
                            String::new()
                        } else {
                            work.join(format!("{}-run", slug)).join(run_exe).to_string_lossy().to_string()
                        };
                        if ready {
                            let name = info.get("display").and_then(|v| v.as_str()).unwrap_or(&slug);
                            let rev = info.get("version").and_then(|v| v.as_str()).unwrap_or("latest");
                            let has_exe = !exe_path.is_empty() && Path::new(&exe_path).is_file();
                            add_card(&mut seen, &slug, name, rev, &exe_path,
                                     if has_exe { "INSTALLED" } else { "NOT_BUILT" },
                                     if has_exe { "installed" } else { "not-built" }, false, "", "");
                        }
                    }
                }
            }
        }
    }
    cards
}

fn queue_rows(project: &Value) -> Vec<Value> {
    project.get("run_queue").and_then(|v| v.as_array()).cloned().unwrap_or_default()
        .into_iter().map(|item| {
            let profile_key = normalize_profile(item.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
            let kit_raw = item.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard");
            let paused = item.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
            let status = if paused {
                "Paused".to_string()
            } else {
                let s = item.get("status").and_then(|v| v.as_str()).unwrap_or("queued");
                let mut chars = s.chars();
                match chars.next() {
                    Some(c) => c.to_uppercase().collect::<String>() + chars.as_str(),
                    None => "Queued".into(),
                }
            };
            json!({
                "id": item.get("id").and_then(|v| v.as_str()).unwrap_or(""),
                "slug": item.get("slug").and_then(|v| v.as_str()).unwrap_or(""),
                "name": item.get("name").or_else(|| item.get("slug")).and_then(|v| v.as_str()).unwrap_or(""),
                "revision": item.get("revision").and_then(|v| v.as_str()).unwrap_or("latest"),
                "profile": if profile_key == "series-x" { "Series X" } else { "Series S" },
                "profileKey": profile_key,
                "testKit": kit_label(kit_raw),
                "testKitKey": normalize_kit(kit_raw),
                "status": status,
                "paused": paused,
            })
        }).collect()
}

fn command_output_with_timeout(program: &str, args: &[&str], timeout_ms: u64) -> Option<String> {
    let mut child = Command::new(program)
        .args(args)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::null())
        .spawn()
        .ok()?;
    let started = Instant::now();
    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                if !status.success() {
                    return None;
                }
                if let Some(mut out) = child.stdout.take() {
                    let mut text = String::new();
                    if std::io::Read::read_to_string(&mut out, &mut text).is_ok() {
                        return Some(text);
                    }
                }
                return None;
            }
            Ok(None) => {
                if started.elapsed() >= Duration::from_millis(timeout_ms) {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                std::thread::sleep(Duration::from_millis(25));
            }
            Err(_) => {
                let _ = child.kill();
                let _ = child.wait();
                return None;
            }
        }
    }
}

fn json_find_number(node: &Value, names: &[&str]) -> Option<f64> {
    match node {
        Value::Object(map) => {
            for (key, value) in map {
                let norm: String = key.chars().filter(|c| c.is_ascii_alphanumeric()).collect::<String>().to_ascii_lowercase();
                if names.iter().any(|name| *name == norm) {
                    let num = match value {
                        Value::Number(n) => n.as_f64(),
                        Value::String(s) => s.trim().parse::<f64>().ok(),
                        Value::Object(o) => o.get("value").and_then(|v| {
                            v.as_f64().or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
                        }),
                        _ => None,
                    };
                    if num.is_some() {
                        return num;
                    }
                }
            }
            for value in map.values() {
                if let Some(num) = json_find_number(value, names) {
                    return Some(num);
                }
            }
            None
        }
        Value::Array(items) => items.iter().find_map(|item| json_find_number(item, names)),
        _ => None,
    }
}

fn probe_gpu_memory_mb() -> Option<f64> {
    static CACHE: std::sync::OnceLock<Option<f64>> = std::sync::OnceLock::new();
    *CACHE.get_or_init(|| {
        if let Some(out) = command_output_with_timeout(
            "nvidia-smi",
            &["--query-gpu=memory.total", "--format=csv,noheader,nounits"],
            2500,
        ) {
            for line in out.lines() {
                let first = line.split(',').next().unwrap_or("").trim();
                if let Ok(value) = first.parse::<f64>() {
                    if value > 0.0 {
                        return Some(value);
                    }
                }
            }
        }
        if let Some(out) = command_output_with_timeout(
            "amd-smi",
            &["metric", "--gpu", "0", "--mem-usage", "--json"],
            2000,
        ) {
            if let Ok(val) = serde_json::from_str::<Value>(out.trim_start_matches('\u{feff}')) {
                if let Some(mut value) = json_find_number(
                    &val,
                    &["vramtotal", "totalvram", "memorytotal", "memtotal", "total"],
                ) {
                    if value > 1048576.0 {
                        value = (value / 1048576.0).round();
                    }
                    if value > 0.0 {
                        return Some(value);
                    }
                }
            }
        }
        let ps_script = r#"$k=Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*' -Name HardwareInformation.qwMemorySize -ErrorAction SilentlyContinue | Sort-Object { $_.'HardwareInformation.qwMemorySize' } -Descending | Select-Object -First 1; if($k){ [math]::Round([double]$k.'HardwareInformation.qwMemorySize'/1MB) }"#;
        if let Some(out) = command_output_with_timeout(
            "powershell",
            &["-NoProfile", "-NonInteractive", "-Command", ps_script],
            4000,
        ) {
            if let Ok(value) = out.trim().parse::<f64>() {
                if value > 0.0 {
                    return Some(value);
                }
            }
        }
        None
    })
}

fn normalize_results_screen(screen: &mut Value) {
    let Some(spec) = screen.get_mut("systemSpecification").and_then(|v| v.as_object_mut()) else { return; };
    let normalized_ver = spec.get("Game Version").and_then(|v| v.as_str()).map(|ver| {
        let trimmed = ver.trim();
        if trimmed.starts_with('v') || trimmed.starts_with('V') {
            let rest = trimmed.trim_start_matches(|c| c == 'v' || c == 'V');
            if rest.is_empty() { trimmed.to_string() } else { format!("v{}", rest) }
        } else if trimmed.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false) {
            format!("v{}", trimmed)
        } else {
            trimmed.to_string()
        }
    });
    if let Some(ver) = normalized_ver {
        if spec.get("Game Version").and_then(|v| v.as_str()) != Some(ver.as_str()) {
            spec.insert("Game Version".to_string(), json!(ver));
        }
    }
    let mem = spec.get("GPU Memory (MB)").and_then(|v| {
        v.as_f64().or_else(|| v.as_str().and_then(|s| s.trim().parse::<f64>().ok()))
    });
    let needs_probe = match mem {
        None => true,
        Some(v) => v <= 0.0 || v == 4095.0 || v == 4096.0,
    };
    if needs_probe {
        if let Some(probe) = probe_gpu_memory_mb() {
            if probe > 0.0 {
                spec.insert("GPU Memory (MB)".to_string(), json!(probe.round() as i64));
            }
        }
    }
}

fn results_data(project: &Value) -> Value {
    let mut history: Vec<Value> = Vec::new();
    let mut latest_screen = Value::Object(Default::default());
    let mut latest_gate = Value::Object(Default::default());
    let mut latest_fair = Value::Object(Default::default());
    let mut latest_held: Option<bool> = None;
    let mut latest_label = String::new();
    let mut latest_gates = Value::Object(Default::default());
    let imports = project.get("imports").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    // newest last; process in order so latest screen/gate override
    for import in &imports {
        let Some(p) = import.as_str().map(PathBuf::from) else { continue; };
        if !p.is_file() || p.extension().and_then(|e| e.to_str()) != Some("zip") { continue; }
        let Ok(file) = fs::File::open(&p) else { continue; };
        let Ok(mut archive) = zip::ZipArchive::new(file) else { continue; };
        let mut screen = Value::Null;
        let mut gate = Value::Null;
        let mut fair = Value::Null;
        let mut summary = Value::Null;
        let mut pass_name = "prologue".to_string();
        let names: Vec<String> = (0..archive.len()).filter_map(|i| archive.by_index(i).ok().map(|f| f.name().to_string())).collect();
        for name in names {
            let base = Path::new(&name).file_name().and_then(|s| s.to_str()).unwrap_or("");
            if base == "results_screen.json" || base == "gate_receipt.json" || base == "fair.json" ||
               base == "openworld.json" || base == "prologue.json" || base == "run.json" {
                if let Ok(mut entry) = archive.by_name(&name) {
                    let mut text = String::new();
                    if std::io::Read::read_to_string(&mut entry, &mut text).is_ok() {
                        if let Ok(val) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
                            match base {
                                "results_screen.json" => screen = val,
                                "gate_receipt.json" => gate = val,
                                "fair.json" => fair = val,
                                "openworld.json" => { pass_name = "openworld".into(); summary = val; }
                                "prologue.json" => { pass_name = "prologue".into(); summary = val; }
                                "run.json" => { if summary.is_null() { summary = val; } }
                                _ => {}
                            }
                        }
                    }
                }
            }
        }
        if !screen.is_null() {
            normalize_results_screen(&mut screen);
        }
        let stem = p.file_stem().and_then(|s| s.to_str()).unwrap_or("result").to_string();
        let run_name = stem.trim_end_matches("-ss").trim_end_matches("-sx");
        let label = format!("{} / {}", run_name, pass_name);
        let capture = summary.get("avg_fps").cloned().unwrap_or(Value::Null);
        let game = summary.get("frametime_avg_fps").cloned().or_else(|| summary.pointer("/frame_times/avg_fps").cloned()).unwrap_or(Value::Null);
        let p99 = summary.get("p99_ms").cloned().or_else(|| summary.pointer("/frame_times/p99_ms").cloned()).unwrap_or(Value::Null);
        let ram = summary.get("ram_ws_peak_mb").cloned().unwrap_or(Value::Null);
        let crashed = summary.get("crashed").and_then(|v| v.as_bool()).unwrap_or(false);
        let gate_overall = gate.get("overall").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let held = fair.get("consoleValuesHeld").and_then(|v| v.as_bool());
        history.push(json!({
            "label": label,
            "scope": "Imported",
            "pass": pass_name,
            "status": if crashed { "Crashed" } else if summary.is_null() { "Recorded" } else { "Recorded" },
            "capture": capture,
            "game": game,
            "p99": p99,
            "ram": ram,
            "gateOverall": gate_overall,
            "consoleValuesHeld": held,
        }));
        if !screen.is_null() || !gate.is_null() || history.len() == imports.len() {
            if !screen.is_null() { latest_screen = screen; }
            if !gate.is_null() { latest_gate = gate; }
            if !fair.is_null() { latest_fair = fair; }
            if held.is_some() { latest_held = held; }
            latest_label = label;
            latest_gates = latest_gate.get("gates").cloned().unwrap_or(json!({}));
        }
    }
    let gate_overall = latest_gate.get("overall").and_then(|v| v.as_str()).unwrap_or("").to_string();
    json!({
        "latestLabel": latest_label,
        "screen": latest_screen,
        "gateReceipt": latest_gate,
        "fair": latest_fair,
        "history": history,
        "gateOverall": gate_overall,
        "consoleValuesHeld": latest_held,
        "gates": latest_gates,
        "count": history.len(),
    })
}

fn failed_runs(project: &Value) -> Vec<Value> {
    let Some(fb_root) = find_fairbench_root(project) else { return Vec::new(); };
    let folder = fb_root.join("failed_runs");
    let Ok(entries) = fs::read_dir(&folder) else { return Vec::new(); };
    let mut rows = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_dir() { continue; }
        let summary = fs::read_to_string(path.join("CANCELLED.json")).ok()
            .and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok())
            .or_else(|| fs::read_to_string(path.join("run_summary.json")).ok().and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok()))
            .unwrap_or_else(|| json!({}));
        let crash = fs::read_to_string(path.join("crash_report.json")).ok()
            .and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok()).unwrap_or(Value::Null);
        let mut codes: Vec<String> = Vec::new();
        let mut push_code = |c: String| { if !codes.contains(&c) { codes.push(c); } };
        if let Some(events) = crash.get("displayTdrEvents").and_then(|v| v.as_array()) {
            for ev in events {
                push_code(ev.get("id").and_then(|v| v.as_i64()).map(|n| n.to_string()).unwrap_or_else(|| "4101".into()));
            }
        }
        if let Some(events) = crash.get("appCrashEvents").and_then(|v| v.as_array()) {
            for ev in events {
                if let Some(id) = ev.get("id").and_then(|v| v.as_i64()) { push_code(id.to_string()); }
            }
        }
        let blob = crash.to_string().to_lowercase();
        for code in ["4101", "0x887a0005", "0xc0000005"] {
            if blob.contains(code) { push_code(code.to_uppercase()); }
        }
        rows.push(json!({
            "name": path.file_name().and_then(|s| s.to_str()).unwrap_or(""),
            "path": path.to_string_lossy(),
            "status": summary.get("overallStatus").and_then(|v| v.as_str()).unwrap_or("CANCELLED"),
            "failureKind": summary.get("failureKind").and_then(|v| v.as_str()).unwrap_or("CANCELLED"),
            "reason": summary.get("stopReason").and_then(|v| v.as_str()).unwrap_or(""),
            "codes": if codes.is_empty() { "-".to_string() } else { codes.join(", ") },
        }));
    }
    rows.sort_by(|a, b| b["name"].as_str().unwrap_or("").cmp(a["name"].as_str().unwrap_or("")));
    rows.truncate(30);
    rows
}

fn director_data(project: &Value) -> Value {
    let fb = find_fairbench_root(project);
    let mut timelines = Vec::new();
    let mut dll_sha = String::new();
    let mut dll_path = String::new();
    if let Some(root) = &fb {
        let dll = root.join("tools").join("fairbench_director.dll");
        if dll.is_file() {
            dll_sha = sha256_file(&dll);
            dll_path = dll.to_string_lossy().to_string();
        }
        let tdir = root.join("timelines");
        if tdir.is_dir() {
            if let Ok(entries) = fs::read_dir(&tdir) {
                let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path())
                    .filter(|p| p.file_name().and_then(|s| s.to_str()).map(|s| s.ends_with("_spline.json")).unwrap_or(false))
                    .collect();
                paths.sort();
                for path in paths {
                    let data = fs::read_to_string(&path).ok().and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok()).unwrap_or_else(|| json!({}));
                    let events = data.get("events").and_then(|v| v.as_array()).cloned().unwrap_or_default();
                    let count_type = |kind: &str| events.iter().filter(|ev| ev.get("type").and_then(|v| v.as_str()) == Some(kind)).count();
                    let pass = data.get("pass").and_then(|v| v.as_str()).map(|s| s.to_string())
                        .unwrap_or_else(|| path.file_stem().and_then(|s| s.to_str()).unwrap_or("").replace("_spline", ""));
                    timelines.push(json!({
                        "pass": pass,
                        "file": path.file_name().and_then(|s| s.to_str()).unwrap_or(""),
                        "path": path.to_string_lossy(),
                        "keyframes": data.get("keyframes").and_then(|v| v.as_array()).map(|a| a.len()).unwrap_or(0),
                        "events": events.len(),
                        "weather": count_type("weather"),
                        "follow": count_type("follow_entity") + count_type("end_follow"),
                        "firefight": count_type("firefight"),
                        "explosion": count_type("explosion"),
                        "sha256": sha256_file(&path),
                        "seed": data.get("seed").and_then(|v| v.as_i64()).unwrap_or(1337),
                        "duration": data.get("duration").and_then(|v| v.as_f64()).unwrap_or(90.0),
                    }));
                }
            }
        }
    }
    json!({
        "fbRoot": fb.as_ref().map(|p| p.to_string_lossy().to_string()).unwrap_or_default(),
        "directorDir": fb.as_ref().map(|p| p.join("director").to_string_lossy().to_string()).unwrap_or_default(),
        "timelineDir": fb.as_ref().map(|p| p.join("timelines").to_string_lossy().to_string()).unwrap_or_default(),
        "dllPath": dll_path,
        "dllSha256": dll_sha,
        "pipe": r"\\.\pipe\fairbench_director",
        "timelines": timelines,
        "schemaPath": fb.as_ref().map(|p| p.join("director").join("schema").join("ipc_schema.json").to_string_lossy().to_string()).unwrap_or_default(),
    })
}


fn settings_data(state: &Value, project: &Value) -> Value {
    let fb_kit = normalize_kit(project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard")) == "fairbench";
    let kit_root = if fb_kit {
        find_fairbench_root(project).map(|p| p.to_string_lossy().to_string()).unwrap_or_default()
    } else {
        project.get("root").and_then(|v| v.as_str()).unwrap_or("").to_string()
    };
    let fields = [
        ("build_dir", "Build destination", "Build output folder"),
        ("game", "Game executable", "Benchmark game executable"),
        ("source", "Git or release URL", "Default source URL"),
        ("ref", "Default tag or commit", "Optional ref"),
        ("presentmon", "PresentMon executable", "Override path"),
        ("zip_output", "ZIP output folder", "Blank uses kit default"),
    ].iter().map(|(key, label, desc)| json!({
        "key": key, "label": label, "desc": desc,
        "value": project.get(*key).and_then(|v| v.as_str()).unwrap_or("")
    })).collect::<Vec<_>>();
    let profile = normalize_profile(project.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
    let background_image = project.get("background_image").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let background_image_data = if background_image.is_empty() {
        String::new()
    } else if background_image.starts_with("data:") || background_image.starts_with("https://") || background_image.starts_with("http://") {
        background_image.clone()
    } else {
        file_to_data_url(Path::new(&background_image)).unwrap_or_default()
    };
    let background_dim = project.get("background_dim").and_then(|v| v.as_f64()).unwrap_or(0.90);
    let background_blur = project.get("background_blur").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let themes = load_themes();
    let theme_names: Vec<String> = themes.iter()
        .filter_map(|t| t.get("name").and_then(|v| v.as_str()).map(|s| s.to_string()))
        .collect();
    json!({
        "fields": fields,
        "kitRoot": kit_root,
        "projectRoot": project.get("root").and_then(|v| v.as_str()).unwrap_or(""),
        "testKit": kit_label(project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard")),
        "profile": if profile == "series-x" { "Series X" } else { "Series S" },
        "theme": current_theme_id(state, &themes),
        "themeOptions": theme_names,
        "background_image": background_image,
        "background_image_data": background_image_data,
        "background_dim": background_dim,
        "background_blur": background_blur,
        "animate_launcher": true,
        "update_channel": "stable",
        "statePath": state_path().to_string_lossy(),
    })
}

fn full_state(project: &Value, state: &Value, live: Value, status: &str) -> Value {
    let test_kit = kit_label(project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard"));
    let profile = normalize_profile(project.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
    json!({
        "project": {
            "name": project.get("name").and_then(|v| v.as_str()).unwrap_or("Bench Studio"),
            "root": project.get("root").and_then(|v| v.as_str()).unwrap_or(""),
            "mode": project.get("mode").and_then(|v| v.as_str()).unwrap_or(""),
            "testKit": test_kit,
            "testKitOptions": ["Standard Kit", "FairBench Kit"],
            "profile": if profile == "series-x" { "Series X" } else { "Series S" },
            "profiles": ["Series S", "Series X"],
            "buildDir": project.get("build_dir").and_then(|v| v.as_str()).unwrap_or(""),
            "game": project.get("game").and_then(|v| v.as_str()).unwrap_or(""),
        },
        "themes": load_themes(),
        "builds": project_builds(project),
        "queue": queue_rows(project),
        "results": results_data(project),
        "failedRuns": failed_runs(project),
        "director": director_data(project),
        "settings": settings_data(state, project),
        "live": live,
        "status": status,
    })
}

fn live_status(state: &State<'_, AppState>) -> Value {
    if let Ok(mut guard) = state.job_pid.lock() {
        if let Some(pid) = *guard {
            // If process is gone, mark idle.
            let output = Command::new("tasklist").args(["/FI", &format!("PID eq {}", pid), "/NH"]).output();
            let alive = output.map(|o| String::from_utf8_lossy(&o.stdout).contains(&pid.to_string())).unwrap_or(false);
            if !alive {
                *guard = None;
                if let Ok(mut st) = state.job_status.lock() { *st = json!({}); }
                if let Ok(mut started) = state.started_at.lock() { *started = None; }
            }
        }
    }
    if let Ok(st) = state.job_status.lock() {
        if !st.is_null() && st.get("running").and_then(|v| v.as_bool()).unwrap_or(false) {
            let mut live = st.clone();
            if let Ok(started) = state.started_at.lock() {
                if let Some(t0) = *started {
                    let elapsed = (t0.elapsed().as_secs_f64() * 10.0).round() / 10.0;
                    if let Some(obj) = live.as_object_mut() {
                        obj.insert("elapsed".to_string(), json!(elapsed));
                    }
                }
            }
            return live;
        }
    }
    json!({"state":"IDLE","running":false,"pass":"pass0_prologue -> pass3_city","elapsed":0.0,"fps":"-","vram":"-","label":""})
}

#[tauri::command]
fn load_project_state(state: State<'_, AppState>) -> Value {
    let st = read_state();
    let project = active_project(&st);
    full_state(project, &st, live_status(&state), "Ready")
}

#[tauri::command]
fn save_project_settings(payload: Value, state: State<'_, AppState>) -> Result<Value, String> {
    let mut st = read_state();
    let mut ok_msg = "Settings saved".to_string();
    let idx = active_index(&st);
    let mut theme_update: Option<String> = None;
    if let Some(obj) = payload.as_object() {
        for (key, value) in obj {
            match key.as_str() {
                "theme" => {
                    let val = value.as_str().unwrap_or("Nova Blue");
                    let themes = load_themes();
                    theme_update = Some(resolve_theme_id(val, &themes));
                }
                "test_kit" => {
                    let norm = normalize_kit(value.as_str().unwrap_or("standard"));
                    st["projects"][idx]["test_kit"] = json!(norm);
                    ok_msg = format!("Active kit: {}", kit_label(&norm));
                }
                "profile" => {
                    let norm = normalize_profile(value.as_str().unwrap_or("series-s"));
                    st["projects"][idx]["profile"] = json!(norm);
                    ok_msg = format!("Profile: {}", if norm == "series-x" { "Series X" } else { "Series S" });
                }
                "background_dim" => {
                    let dim = value.as_f64().unwrap_or(0.90).clamp(0.15, 0.90);
                    st["projects"][idx]["background_dim"] = json!(dim);
                }
                "background_blur" => {
                    let blur = value.as_f64().unwrap_or(0.0).clamp(0.0, 24.0);
                    st["projects"][idx]["background_blur"] = json!(blur);
                }
                _ => {
                    st["projects"][idx][key.as_str()] = value.clone();
                }
            }
        }
    }
    if let Some(theme) = theme_update {
        st["theme"] = json!(theme);
    }
    write_state(&st)?;
    let project = active_project(&st);
    let state_data = full_state(project, &st, live_status(&state), &ok_msg);
    Ok(json!({"ok": true, "state": state_data, "message": ok_msg}))
}

#[tauri::command]
fn list_builds() -> Value {
    let st = read_state();
    json!({"ok": true, "builds": project_builds(active_project(&st))})
}

#[tauri::command]
fn list_kits() -> Value {
    let st = read_state();
    let kits: Vec<Value> = st.get("projects").and_then(|v| v.as_array()).map(|arr| arr.iter().map(|p| json!({
        "name": p.get("name").and_then(|v| v.as_str()).unwrap_or("Kit"),
        "root": p.get("root").and_then(|v| v.as_str()).unwrap_or(""),
        "testKit": kit_label(p.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard")),
    })).collect()).unwrap_or_default();
    json!({"ok": true, "kits": kits, "active": active_index(&st)})
}

fn next_id() -> String {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    format!("{:x}", nanos & 0xffff_ffff_ffff)
}

fn slug_from_url(url: &str, ref_part: &str) -> String {
    let clean = url.trim_end_matches('/').trim_end_matches(".git");
    let tail = clean.rsplit('/').next().unwrap_or("build");
    let base: String = tail.chars().map(|c| if c.is_ascii_alphanumeric() { c.to_ascii_lowercase() } else { '-' }).collect();
    let short = sha256_file(Path::new(url));
    let _ = &short;
    let mut hasher = Sha256::new();
    hasher.update(url.as_bytes());
    hasher.update(ref_part.as_bytes());
    let digest = format!("{:x}", hasher.finalize());
    let base = base.trim_matches('-');
    if base.is_empty() { format!("build-{}", &digest[..6]) } else { format!("{}-{}", base, &digest[..6]) }
}

#[tauri::command]
fn add_builds_batch(text: String) -> Result<Value, String> {
    let mut st = read_state();
    let entries: Vec<String> = text.split(|c| c == '\n' || c == '\r' || c == ',')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty() && (s.starts_with("http://") || s.starts_with("https://") || s.starts_with("git@")))
        .collect();
    if entries.is_empty() {
        return Ok(json!({"ok": false, "message": "Paste at least one HTTPS Git or release URL."}));
    }
    let mut added = 0usize;
    {
        let idx = active_index(&st);
        let project = &mut st["projects"][idx];
        let profile = normalize_profile(project.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
        let kit = normalize_kit(project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard"));
        if !project.get("run_queue").map(|v| v.is_array()).unwrap_or(false) {
            project["run_queue"] = json!([]);
        }
        for entry in entries {
            let (url, reference) = if let Some(pos) = entry.rfind('@') {
                if pos > entry.find("://").map(|i| i + 3).unwrap_or(0) && !entry[pos + 1..].contains('/') {
                    (entry[..pos].to_string(), entry[pos + 1..].to_string())
                } else {
                    (entry.clone(), String::new())
                }
            } else {
                (entry.clone(), String::new())
            };
            let slug = slug_from_url(&url, &reference);
            let name = url.trim_end_matches('/').rsplit('/').next().unwrap_or(&slug).trim_end_matches(".git").to_string();
            let item = json!({
                "id": next_id(),
                "slug": slug,
                "name": name,
                "revision": if reference.is_empty() { "latest" } else { &reference },
                "profile": profile,
                "test_kit": kit,
                "source": url,
                "exe_path": "",
                "paused": false,
                "status": "queued",
                "last_result": "",
            });
            if let Some(queue) = project["run_queue"].as_array_mut() {
                queue.push(item);
                added += 1;
            }
        }
    }
    write_state(&st)?;
    let msg = format!("Added {} build source(s) to the queue", added);
    let state_data = full_state(active_project(&st), &st,
        json!({"state":"IDLE","running":false,"pass":"pass0_prologue -> pass3_city","elapsed":0.0,"fps":"-","vram":"-","label":""}), &msg);
    Ok(json!({"ok": true, "added": added, "state": state_data, "message": msg}))
}

#[tauri::command]
fn import_local_build(path: String) -> Result<Value, String> {
    let target = PathBuf::from(path.trim());
    if !target.exists() {
        return Ok(json!({"ok": false, "message": format!("Path not found: {}", target.display())}));
    }
    let exe = if target.is_dir() {
        fs::read_dir(&target).ok().and_then(|mut entries| {
            entries.find_map(|e| {
                let p = e.ok()?.path();
                if p.extension().and_then(|s| s.to_str()).map(|s| s.eq_ignore_ascii_case("exe")).unwrap_or(false) { Some(p) } else { None }
            })
        }).unwrap_or_else(|| target.clone())
    } else {
        target.clone()
    };
    let name = exe.file_stem().and_then(|s| s.to_str()).unwrap_or("local-build").to_string();
    let slug_base: String = name.chars().map(|c| if c.is_ascii_alphanumeric() { c.to_ascii_lowercase() } else { '-' }).collect();
    let digest = sha256_file(&exe);
    let slug = format!("{}-{}", slug_base.trim_matches('-'), &digest[..digest.len().min(6)]);
    let mut st = read_state();
    {
        let idx = active_index(&st);
        let project = &mut st["projects"][idx];
        if !project.get("local_builds").map(|v| v.is_array()).unwrap_or(false) {
            project["local_builds"] = json!([]);
        }
        if let Some(locals) = project["local_builds"].as_array_mut() {
            if !locals.iter().any(|b| b.get("slug").and_then(|v| v.as_str()) == Some(slug.as_str())) {
                locals.push(json!({
                    "slug": slug,
                    "name": name,
                    "exe": exe.to_string_lossy(),
                    "root": exe.parent().map(|p| p.to_string_lossy().to_string()).unwrap_or_default(),
                    "version": "local",
                    "sha256": digest,
                }));
            }
        }
    }
    write_state(&st)?;
    let msg = format!("Local build registered: {}", slug);
    let proj = active_project(&st);
    let profile = normalize_profile(proj.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
    let kit = normalize_kit(proj.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard"));
    let item = json!({
        "id": next_id(), "slug": slug, "name": name, "revision": "local",
        "profile": profile, "test_kit": kit, "source": "", "exe_path": exe.to_string_lossy(),
        "paused": false, "status": "queued", "last_result": ""
    });
    let idx2 = active_index(&st);
    if let Some(queue) = st["projects"][idx2]["run_queue"].as_array_mut() {
        queue.push(item);
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "message": msg}))
}

#[tauri::command]
fn get_queue() -> Value {
    let st = read_state();
    json!({"ok": true, "queue": queue_rows(active_project(&st))})
}

#[tauri::command]
fn reorder_queue(ids: Vec<String>, offset: i32) -> Result<Value, String> {
    let mut st = read_state();
    {
        let idx = active_index(&st);
        let queue = st["projects"][idx]["run_queue"].as_array_mut().ok_or("No run queue")?;
        let ordered: Vec<String> = if offset > 0 { ids.iter().rev().cloned().collect() } else { ids.clone() };
        for id in ordered {
            if let Some(pos) = queue.iter().position(|it| it.get("id").and_then(|v| v.as_str()) == Some(id.as_str())) {
                let new_pos = (pos as i32 + offset).clamp(0, queue.len() as i32 - 1) as usize;
                if new_pos != pos { let item = queue.remove(pos); queue.insert(new_pos, item); }
            }
        }
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "state": full_state(active_project(&st), &st, json!({}), "Queue reordered")}))
}

#[tauri::command]
fn remove_queue_item(id: String) -> Result<Value, String> {
    let mut st = read_state();
    {
        let idx = active_index(&st);
        if let Some(queue) = st["projects"][idx]["run_queue"].as_array_mut() {
            queue.retain(|it| it.get("id").and_then(|v| v.as_str()) != Some(id.as_str()));
        }
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "message": "Queue item removed"}))
}

#[tauri::command]
fn pause_resume_queue(ids: Vec<String>) -> Result<Value, String> {
    if ids.is_empty() {
        return Ok(json!({"ok": false, "message": "Select a queue item first"}));
    }
    let mut st = read_state();
    {
        let idx = active_index(&st);
        if let Some(queue) = st["projects"][idx]["run_queue"].as_array_mut() {
            for item in queue.iter_mut() {
                let id = item.get("id").and_then(|v| v.as_str()).unwrap_or("");
                if ids.iter().any(|x| x == id) {
                    let cur = item.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
                    item["paused"] = json!(!cur);
                }
            }
        }
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "message": "Queue pause state updated"}))
}

#[tauri::command]
fn open_folder(path: String) -> Value {
    let p = PathBuf::from(path.trim());
    let target = if p.is_file() { p.parent().map(|x| x.to_path_buf()).unwrap_or(p.clone()) } else { p };
    if !target.exists() {
        return json!({"ok": false, "message": format!("Folder not found: {}", target.display())});
    }
    let result = Command::new("explorer").arg(target.to_string_lossy().as_ref()).spawn();
    match result {
        Ok(_) => json!({"ok": true, "message": "Opened folder"}),
        Err(err) => json!({"ok": false, "message": err.to_string()}),
    }
}

#[tauri::command]
fn add_kit(path: Option<String>) -> Result<Value, String> {
    let Some(path) = path else {
        return Ok(json!({"ok": false, "message": "Kit folder path required."}));
    };
    let p = PathBuf::from(path);
    if !p.is_dir() {
        return Ok(json!({"ok": false, "message": "Kit folder not found."}));
    }
    let name = p.file_name().and_then(|s| s.to_str()).unwrap_or("Kit").to_string();
    let kit_mode = if p.join("run_fairbench.ps1").is_file() { "fairbench" } else { "standard" };
    let mut st = read_state();
    if let Some(projects) = st["projects"].as_array_mut() {
        projects.push(json!({
            "name": name, "root": p.to_string_lossy(), "mode": if kit_mode == "fairbench" { "fairbench" } else { "activity" },
            "build_dir": "", "game": "", "presentmon": "", "source": "", "ref": "", "code": "", "only": "",
            "imports": [], "zip_output": "", "test_kit": kit_mode, "profile": "series-s",
            "run_queue": [], "local_builds": [], "build_registry": {}, "fairbench_root": if kit_mode == "fairbench" { p.to_string_lossy().to_string() } else { String::new() }
        }));
        st["active"] = json!(projects.len() - 1);
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "message": format!("Added kit: {}", name)}))
}

#[tauri::command]
fn remove_kit() -> Result<Value, String> {
    let mut st = read_state();
    let len = st["projects"].as_array().map(|a| a.len()).unwrap_or(0);
    if len <= 1 {
        return Ok(json!({"ok": false, "message": "At least one kit must remain."}));
    }
    let idx = active_index(&st);
    if let Some(projects) = st["projects"].as_array_mut() {
        projects.remove(idx);
        st["active"] = json!(idx.min(projects.len() - 1));
    }
    write_state(&st)?;
    Ok(json!({"ok": true, "message": "Kit removed"}))
}

fn idle_live() -> Value {
    json!({"state":"IDLE","running":false,"pass":"pass0_prologue -> pass3_city","elapsed":0.0,"fps":"-","vram":"-","label":""})
}

fn resolve_executable_path(project: &Value, item: &Value, slug: &str) -> String {
    let queued_exe = item.get("exe_path").and_then(|v| v.as_str()).unwrap_or("");
    if !queued_exe.is_empty() && Path::new(queued_exe).is_file() {
        return queued_exe.to_string();
    }
    if let Some(locals) = project.get("local_builds").and_then(|v| v.as_array()) {
        for local in locals {
            if local.get("slug").and_then(|v| v.as_str()) == Some(slug) {
                if let Some(exe) = local.get("exe").and_then(|v| v.as_str()) {
                    if Path::new(exe).is_file() {
                        return exe.to_string();
                    }
                }
            }
        }
    }
    let work = PathBuf::from(project.get("build_dir").and_then(|v| v.as_str()).unwrap_or(""));
    if !work.as_os_str().is_empty() {
        let info_path = work.join("build-info").join(format!("{}.json", slug));
        if let Ok(text) = fs::read_to_string(&info_path) {
            if let Ok(info) = serde_json::from_str::<Value>(text.trim_start_matches('\u{feff}')) {
                let run_exe = info.get("runExe").and_then(|v| v.as_str()).unwrap_or("");
                if !run_exe.is_empty() {
                    let candidate = work.join(format!("{}-run", slug)).join(run_exe);
                    if candidate.is_file() {
                        return candidate.to_string_lossy().to_string();
                    }
                }
                if let Some(exe_hint) = info.get("exe").and_then(|v| v.as_str()) {
                    if let Some(name) = Path::new(exe_hint).file_name() {
                        let candidate = work.join(format!("{}-run", slug)).join(name);
                        if candidate.is_file() {
                            return candidate.to_string_lossy().to_string();
                        }
                    }
                }
            }
        }
    }
    for card in project_builds(project) {
        let same_slug = card.get("slug").and_then(|v| v.as_str()) == Some(slug);
        let same_queue = item.get("id").and_then(|v| v.as_str())
            .map(|qid| !qid.is_empty() && card.get("queueItem").and_then(|v| v.as_str()) == Some(qid))
            .unwrap_or(false);
        if same_slug || same_queue {
            if let Some(path) = card.get("path").and_then(|v| v.as_str()) {
                if Path::new(path).is_file() {
                    return path.to_string();
                }
            }
        }
    }
    String::new()
}

fn set_queue_status(item_id: Option<&str>, status: &str, last_result: &str) {
    let Some(item_id) = item_id.filter(|s| !s.is_empty()) else { return; };
    let mut st = read_state();
    let idx = active_index(&st);
    let mut changed = false;
    if let Some(queue) = st["projects"][idx]["run_queue"].as_array_mut() {
        for item in queue.iter_mut() {
            if item.get("id").and_then(|v| v.as_str()) == Some(item_id) {
                item["status"] = json!(status);
                if !last_result.is_empty() {
                    item["last_result"] = json!(last_result);
                }
                changed = true;
                break;
            }
        }
    }
    if changed {
        let _ = write_state(&st);
    }
}

fn prepare_fail(item_id: Option<&str>, msg: String) -> Result<PreparedRun, String> {
    if item_id.is_some() {
        set_queue_status(item_id, "error", &msg);
    }
    Err(msg)
}

fn normalize_run_slug(slug: Option<String>) -> Option<String> {
    slug.and_then(|s| {
        let trimmed = s.trim().to_string();
        if trimmed.is_empty() { None } else { Some(trimmed) }
    })
}

fn repair_activity_kit_scripts(root: &Path) -> Result<(), String> {
    fn patch(path: &Path, replacements: &[(&str, &str)]) -> Result<(), String> {
        if !path.is_file() {
            return Ok(());
        }
        let original = fs::read_to_string(path)
            .map_err(|err| format!("Could not read {}: {}", path.display(), err))?;
        let mut updated = original.clone();
        for (old, new) in replacements {
            if updated.contains(old) {
                updated = updated.replace(old, new);
            }
        }
        if updated != original {
            fs::write(path, updated)
                .map_err(|err| format!("Could not update {}: {}", path.display(), err))?;
        }
        Ok(())
    }
    patch(
        &root.join("scripts").join("pc_info.ps1"),
        &[(
            "$nv = & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null",
            "$nv = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null }",
        )],
    )?;
    patch(
        &root.join("scripts").join("bench.ps1"),
        &[(
            "$q = & nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>$null",
            "$q = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { & nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>$null }",
        )],
    )?;
    let uint_fix = [(
        "SetConsoleMode(h, m & ~0x0040)",
        "SetConsoleMode(h, m & ~0x40u)",
    )];
    patch(&root.join("Start-Bench.ps1"), &uint_fix)?;
    patch(&root.join("scripts").join(".luna-run.ps1"), &uint_fix)?;
    Ok(())
}

fn prepare_run_for(slug: Option<String>, queue_mode: bool) -> Result<PreparedRun, String> {
    let st = read_state();
    let idx = active_index(&st);
    let project = st["projects"][idx].clone();
    let queue = project.get("run_queue").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let requested = normalize_run_slug(slug);
    let item: Value;
    if let Some(requested) = &requested {
        item = queue.iter().find(|q| {
            q.get("slug").and_then(|v| v.as_str()) == Some(requested.as_str()) ||
            q.get("id").and_then(|v| v.as_str()) == Some(requested.as_str())
        }).cloned().unwrap_or_else(|| json!({
            "slug": requested,
            "name": requested,
            "revision": "latest",
            "profile": project.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"),
            "test_kit": project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard"),
            "exe_path": ""
        }));
    } else if queue_mode {
        let Some(found) = queue.iter().find(|q| {
            let paused = q.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
            let status = q.get("status").and_then(|v| v.as_str()).unwrap_or("queued");
            !paused && (status == "queued" || status.is_empty())
        }).cloned() else {
            return Err("__QUEUE_EMPTY__".to_string());
        };
        item = found;
    } else {
        let Some(found) = queue.iter().find(|q| !q.get("paused").and_then(|v| v.as_bool()).unwrap_or(false))
            .or_else(|| queue.first()).cloned() else {
            return Err("No queued build selected.".to_string());
        };
        item = found;
    }
    let item_id = item.get("id").and_then(|v| v.as_str()).filter(|s| !s.is_empty()).map(|s| s.to_string());
    let target_slug = item.get("slug").and_then(|v| v.as_str()).map(|s| s.to_string())
        .or_else(|| requested.clone()).or_else(|| item_id.clone()).unwrap_or_default();
    if target_slug.is_empty() {
        return prepare_fail(item_id.as_deref(), "No queued build selected.".to_string());
    }
    if let Some(id) = item_id.as_deref() {
        set_queue_status(Some(id), "running", "");
    }
    let exe_path = resolve_executable_path(&project, &item, &target_slug);
    let kit_raw = item.get("test_kit").and_then(|v| v.as_str())
        .or_else(|| project.get("test_kit").and_then(|v| v.as_str())).unwrap_or("standard");
    let game_exe = project.get("game").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let profile_key = normalize_profile(item.get("profile").and_then(|v| v.as_str())
        .or_else(|| project.get("profile").and_then(|v| v.as_str())).unwrap_or("series-s"));
    let name = item.get("name").and_then(|v| v.as_str()).unwrap_or(&target_slug).to_string();
    let revision = item.get("revision").and_then(|v| v.as_str()).unwrap_or("latest").to_string();
    let standard_root = project_root(&project);
    let use_fairbench = normalize_kit(kit_raw) == "fairbench" || !standard_root.join("Start-Bench.ps1").is_file();
    let mut command = if use_fairbench {
        let Some(root) = find_fairbench_root(&project) else {
            return prepare_fail(item_id.as_deref(), "FairBench Kit folder not found.".to_string());
        };
        if exe_path.is_empty() || !Path::new(&exe_path).is_file() {
            return prepare_fail(item_id.as_deref(), "Build executable not found. Install or import the build first.".to_string());
        }
        let runner = root.join("run_fairbench.ps1");
        let mut cmd = tokio::process::Command::new("powershell");
        cmd.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"])
           .arg(runner)
           .arg("-ExePath").arg(&exe_path)
           .arg("-GameExe").arg(&game_exe)
           .arg("-Profile").arg(&profile_key)
           .arg("-BuildName").arg(&name)
           .arg("-CommitId").arg(&revision);
        let allow_no_etw = project.get("allow_no_etw").and_then(|v| v.as_bool()).unwrap_or(false)
            || project.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(false)
            || std::env::var("BENCH_ALLOW_NO_ETW")
                .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes" | "on"))
                .unwrap_or(false);
        if allow_no_etw {
            cmd.arg("-AllowNoEtw");
        }
        cmd.current_dir(&root);
        cmd
    } else {
        let root = standard_root;
        if let Err(err) = repair_activity_kit_scripts(&root) {
            return prepare_fail(item_id.as_deref(), format!("Could not prepare activity kit scripts: {}", err));
        }
        let runner = root.join("Start-Bench.ps1");
        let mut cmd = tokio::process::Command::new("powershell");
        cmd.args(["-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]).arg(runner)
           .arg("-Only").arg(&target_slug);
        // Start-Bench.ps1 only accepts -Only; pass selected profile/build paths through environment.
        cmd.env("BENCH_PROFILE", &profile_key)
           .env("BENCH_BUILD_EXE", &exe_path)
           .env("BENCH_GAME_EXE", &game_exe)
           .env("BENCH_BUILD_NAME", &name)
           .env("BENCH_BUILD_SLUG", &target_slug)
           .env("BENCH_COMMIT_ID", &revision);
        cmd.current_dir(&root);
        cmd
    };
    command.stdout(std::process::Stdio::piped()).stderr(std::process::Stdio::piped());
    let _ = &target_slug;
    Ok(PreparedRun { command, item_id, name, kit_label: kit_label(kit_raw) })
}

fn parse_metric_after(line: &str, key: &str) -> Option<String> {
    let lower = line.to_ascii_lowercase();
    let pos = lower.find(key)?;
    let after = line[pos + key.len()..].trim_start();
    let mut value = String::new();
    for ch in after.chars() {
        if ch.is_ascii_digit() || ch == '.' {
            value.push(ch);
        } else if !value.is_empty() {
            break;
        }
    }
    if value.is_empty() { return None; }
    let tail = after[value.len()..].trim_start().to_ascii_lowercase();
    if tail.starts_with("mb") {
        Some(format!("{} MB", value))
    } else {
        Some(value)
    }
}

fn update_job_metric(status: &Arc<Mutex<Value>>, field: &str, value: &str) {
    if let Ok(mut status) = status.lock() {
        if let Some(obj) = status.as_object_mut() {
            obj.insert(field.to_string(), json!(value));
        }
    }
}

async fn monitor_child(ctx: &RunContext, child: &mut tokio::process::Child, prepared: &PreparedRun) -> FinishedRun {
    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let zip_marker = Arc::new(Mutex::new(None::<String>));
    let cancel_marker = Arc::new(Mutex::new(None::<String>));
    let status_arc = ctx.job_status.clone();
    let app_handle = ctx.app.clone();
    let mut tasks = Vec::new();
    if let Some(stdout) = stdout {
        let app2 = app_handle.clone();
        let status2 = status_arc.clone();
        let zip2 = zip_marker.clone();
        let cancel2 = cancel_marker.clone();
        tasks.push(tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, BufReader};
            let mut reader = BufReader::new(stdout).lines();
            while let Ok(Some(line)) = reader.next_line().await {
                let _ = app2.emit("run:log", json!({"stream":"stdout","line":line}));
                if let Some(value) = line.strip_prefix("FAIRBENCH_ZIP=") {
                    let path = value.trim().trim_matches('"').trim_matches('\'').to_string();
                    if !path.is_empty() { if let Ok(mut g) = zip2.lock() { *g = Some(path); } }
                    let _ = app2.emit("run:status", json!({"event": line}));
                } else if let Some(value) = line.strip_prefix("FAIRBENCH_CANCELLED=") {
                    let path = value.trim().trim_matches('"').trim_matches('\'').to_string();
                    if !path.is_empty() { if let Ok(mut g) = cancel2.lock() { *g = Some(path); } }
                    let _ = app2.emit("run:status", json!({"event": line}));
                }
                let mut telemetry = serde_json::Map::new();
                if let Some(fps) = parse_metric_after(&line, "fps=") {
                    update_job_metric(&status2, "fps", &fps);
                    telemetry.insert("fps".to_string(), json!(fps));
                }
                if let Some(vram) = parse_metric_after(&line, "vram=") {
                    update_job_metric(&status2, "vram", &vram);
                    telemetry.insert("vram".to_string(), json!(vram));
                }
                if !telemetry.is_empty() {
                    let _ = app2.emit("run:telemetry", Value::Object(telemetry));
                }
            }
        }));
    }
    if let Some(stderr) = stderr {
        let app3 = app_handle.clone();
        tasks.push(tokio::spawn(async move {
            use tokio::io::{AsyncBufReadExt, BufReader};
            let mut reader = BufReader::new(stderr).lines();
            while let Ok(Some(line)) = reader.next_line().await {
                let _ = app3.emit("run:log", json!({"stream":"stderr","line":line}));
            }
        }));
    }
    for task in tasks { let _ = task.await; }
    let exit_code = child.wait().await.ok().and_then(|s| s.code()).unwrap_or(-1);
    let zip = zip_marker.lock().ok().and_then(|g| g.clone());
    let cancel = cancel_marker.lock().ok().and_then(|g| g.clone());
    let _ = prepared;
    FinishedRun { exit_code, zip_marker: zip, cancel_marker: cancel }
}

async fn process_zip_marker(app: AppHandle, raw_path: String) -> bool {
    let mut final_path = PathBuf::from(raw_path.trim());
    if final_path.to_string_lossy().ends_with(".tmp") {
        let text = final_path.to_string_lossy().to_string();
        let trimmed = text.trim_end_matches(".tmp").to_string();
        final_path = PathBuf::from(trimmed);
    }
    let tmp_path = PathBuf::from(format!("{}.tmp", final_path.to_string_lossy()));
    let ready_path = final_path.with_extension("ready");
    let deadline = Instant::now() + Duration::from_secs(30);
    loop {
        let tmp_exists = tmp_path.exists();
        if final_path.is_file() && !tmp_exists && (!ready_path.exists() || ready_path.is_file()) {
            break;
        }
        if Instant::now() >= deadline {
            break;
        }
        tokio::time::sleep(Duration::from_millis(250)).await;
    }
    let valid = if final_path.is_file() {
        match fs::File::open(&final_path).ok().map(zip::ZipArchive::new) {
            Some(Ok(archive)) => archive.len() > 0,
            _ => false,
        }
    } else {
        false
    };
    if valid {
        let absolute = fs::canonicalize(&final_path).unwrap_or(final_path);
        let path_str = absolute.to_string_lossy().to_string();
        let mut st = read_state();
        let idx = active_index(&st);
        if !st["projects"][idx].get("imports").map(|v| v.is_array()).unwrap_or(false) {
            st["projects"][idx]["imports"] = json!([]);
        }
        if let Some(imports) = st["projects"][idx]["imports"].as_array_mut() {
            let exists = imports.iter().filter_map(|v| v.as_str())
                .any(|s| s == path_str.as_str() || Path::new(s) == absolute);
            if !exists {
                imports.push(json!(path_str.clone()));
            }
        }
        let _ = write_state(&st);
        let _ = app.emit("run:completed", json!({"zip": path_str, "ok": true}));
        true
    } else {
        let _ = app.emit("run:completed", json!({"zip": final_path.to_string_lossy(), "ok": false}));
        false
    }
}

async fn run_task_loop(ctx: RunContext, first_child: tokio::process::Child, first_prepared: PreparedRun, queue_mode: bool) {
    let mut child = first_child;
    let mut prepared = first_prepared;
    loop {
        let finished = monitor_child(&ctx, &mut child, &prepared).await;
        if let Ok(mut guard) = ctx.job_pid.lock() { *guard = None; }
        let aborted = ctx.abort_flag.lock().ok().map(|g| *g).unwrap_or(false);
        let had_zip = finished.zip_marker.is_some();
        let mut zip_ok = true;
        if let Some(marker) = finished.zip_marker {
            zip_ok = process_zip_marker(ctx.app.clone(), marker).await;
        }
        let had_cancel = finished.cancel_marker.is_some();
        if let Some(marker) = finished.cancel_marker {
            // Rescan failed_runs so quarantine data is ready for the UI refresh triggered by the event.
            let st = read_state();
            let _ = failed_runs(active_project(&st));
            let _ = ctx.app.emit("run:completed", json!({"cancelled": marker, "ok": false}));
        }
        let final_status = if aborted {
            "cancelled"
        } else if had_cancel {
            "cancelled"
        } else if finished.exit_code == 0 && (!had_zip || zip_ok) {
            "completed"
        } else {
            "error"
        };
        if let Some(id) = prepared.item_id.as_deref() {
            let detail = if final_status == "error" { format!("Exit {}", finished.exit_code) } else { String::new() };
            set_queue_status(Some(id), final_status, &detail);
        }
        if let Ok(mut status) = ctx.job_status.lock() { *status = json!({}); }
        if let Ok(mut started) = ctx.started_at.lock() { *started = None; }
        let _ = ctx.app.emit("run:status", json!({
            "state": "FINISHED",
            "code": finished.exit_code,
            "label": prepared.kit_label,
            "status": final_status,
        }));
        if !queue_mode || aborted {
            break;
        }
        let still_queue = ctx.queue_running.lock().ok().map(|g| *g).unwrap_or(false);
        if !still_queue {
            break;
        }
        // Prepare and spawn next unpaused queued item; skip items whose preparation fails.
        let mut next: Option<(tokio::process::Child, PreparedRun)> = None;
        loop {
            match prepare_run_for(None, true) {
                Ok(mut next_prepared) => {
                    match next_prepared.command.spawn() {
                        Ok(next_child) => { next = Some((next_child, next_prepared)); break; }
                        Err(err) => {
                            if let Some(id) = next_prepared.item_id.as_deref() {
                                set_queue_status(Some(id), "error", &format!("Failed to start run: {}", err));
                            }
                        }
                    }
                }
                Err(err) if err == "__QUEUE_EMPTY__" => break,
                Err(_) => { /* prepare_fail already marked the item error; try next */ }
            }
        }
        let Some((next_child, next_prepared)) = next else { break; };
        if let Ok(mut guard) = ctx.job_pid.lock() { *guard = next_child.id(); }
        if let Ok(mut started) = ctx.started_at.lock() { *started = Some(Instant::now()); }
        let status_value = json!({
            "state": "RUNNING", "running": true,
            "pass": "pass0_prologue -> pass3_city", "elapsed": 0.0,
            "fps": "-", "vram": "-", "label": next_prepared.kit_label
        });
        if let Ok(mut status) = ctx.job_status.lock() { *status = status_value; }
        child = next_child;
        prepared = next_prepared;
    }
    if queue_mode {
        if let Ok(mut q) = ctx.queue_running.lock() { *q = false; }
    }
}

async fn spawn_run(app: AppHandle, state: &State<'_, AppState>, slug: Option<String>, queue_mode: bool) -> Result<Value, String> {
    {
        if let Ok(pid) = state.job_pid.lock() {
            if pid.is_some() {
                return Ok(json!({"ok": false, "message": "A run is already active."}));
            }
        }
    }
    if let Ok(mut q) = state.queue_running.lock() { *q = queue_mode; }
    if let Ok(mut ab) = state.abort_flag.lock() { *ab = false; }
    let mut prepared = match prepare_run_for(slug, queue_mode) {
        Ok(prepared) => prepared,
        Err(message) => {
            if queue_mode { if let Ok(mut q) = state.queue_running.lock() { *q = false; } }
            let text = if message == "__QUEUE_EMPTY__" { "No unpaused queued items.".to_string() } else { message };
            return Ok(json!({"ok": false, "message": text}));
        }
    };
    let child = match prepared.command.spawn() {
        Ok(child) => child,
        Err(err) => {
            if let Some(id) = prepared.item_id.as_deref() {
                set_queue_status(Some(id), "error", &format!("Failed to start run: {}", err));
            }
            if queue_mode { if let Ok(mut q) = state.queue_running.lock() { *q = false; } }
            return Ok(json!({"ok": false, "message": format!("Failed to start run: {}", err)}));
        }
    };
    let pid = child.id();
    if let Ok(mut guard) = state.job_pid.lock() { *guard = pid; }
    if let Ok(mut started) = state.started_at.lock() { *started = Some(Instant::now()); }
    let status_value = json!({
        "state": "RUNNING", "running": true,
        "pass": "pass0_prologue -> pass3_city", "elapsed": 0.0,
        "fps": "-", "vram": "-", "label": prepared.kit_label
    });
    if let Ok(mut status) = state.job_status.lock() { *status = status_value.clone(); }
    let ctx = RunContext {
        app: app.clone(),
        job_pid: state.job_pid.clone(),
        job_status: state.job_status.clone(),
        queue_running: state.queue_running.clone(),
        abort_flag: state.abort_flag.clone(),
        started_at: state.started_at.clone(),
    };
    let name = prepared.name.clone();
    tokio::spawn(async move {
        run_task_loop(ctx, child, prepared, queue_mode).await;
    });
    let st = read_state();
    Ok(json!({
        "ok": true,
        "message": format!("Running {}", name),
        "state": full_state(active_project(&st), &st, status_value, "Running"),
    }))
}

#[tauri::command]
async fn run_selected_build(app: AppHandle, state: State<'_, AppState>, slug: Option<String>) -> Result<Value, String> {
    spawn_run(app, &state, slug, false).await
}

#[tauri::command]
async fn run_queue(app: AppHandle, state: State<'_, AppState>) -> Result<Value, String> {
    // Reset every unpaused item to queued so the sequential runner processes the whole queue.
    let mut st = read_state();
    let idx = active_index(&st);
    if let Some(queue) = st["projects"][idx]["run_queue"].as_array_mut() {
        for item in queue.iter_mut() {
            let paused = item.get("paused").and_then(|v| v.as_bool()).unwrap_or(false);
            if !paused {
                item["status"] = json!("queued");
                item["last_result"] = json!("");
            }
        }
    }
    let _ = write_state(&st);
    spawn_run(app, &state, None, true).await
}

#[tauri::command]
async fn abort_active_run(state: State<'_, AppState>) -> Result<Value, String> {
    if let Ok(mut ab) = state.abort_flag.lock() { *ab = true; }
    if let Ok(mut q) = state.queue_running.lock() { *q = false; }
    let pid = state.job_pid.lock().ok().and_then(|g| *g);
    if let Some(pid) = pid {
        let _ = tokio::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output().await;
    }
    if let Ok(mut guard) = state.job_pid.lock() { *guard = None; }
    if let Ok(mut st) = state.job_status.lock() { *st = json!({}); }
    if let Ok(mut started) = state.started_at.lock() { *started = None; }
    Ok(json!({"ok": true, "message": "Abort requested"}))
}

#[tauri::command]
fn get_live_status(state: State<'_, AppState>) -> Value {
    live_status(&state)
}

#[tauri::command]
fn enqueue_build(slug: String) -> Result<Value, String> {
    let slug = slug.trim().to_string();
    if slug.is_empty() {
        return Ok(json!({"ok": false, "message": "Select a build first."}));
    }
    let mut st = read_state();
    let idx = active_index(&st);
    let project = st["projects"][idx].clone();
    let queue = project.get("run_queue").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    if queue.iter().any(|q| q.get("slug").and_then(|v| v.as_str()) == Some(slug.as_str())) {
        let msg = "Build already in queue".to_string();
        let state_data = full_state(active_project(&st), &st, idle_live(), &msg);
        return Ok(json!({"ok": true, "state": state_data, "message": msg}));
    }
    let cards = project_builds(&project);
    let Some(card) = cards.iter().find(|c| c.get("slug").and_then(|v| v.as_str()) == Some(slug.as_str())).cloned() else {
        return Ok(json!({"ok": false, "message": format!("Build not found: {}", slug)}));
    };
    let name = card.get("name").and_then(|v| v.as_str()).unwrap_or(&slug).to_string();
    let revision = card.get("revision").and_then(|v| v.as_str()).unwrap_or("latest").to_string();
    let exe_path = card.get("path").and_then(|v| v.as_str())
        .filter(|p| Path::new(p).is_file()).unwrap_or("").to_string();
    let profile = normalize_profile(project.get("profile").and_then(|v| v.as_str()).unwrap_or("series-s"));
    let kit = normalize_kit(project.get("test_kit").and_then(|v| v.as_str()).unwrap_or("standard"));
    let item = json!({
        "id": next_id(),
        "slug": slug,
        "name": name,
        "revision": revision,
        "profile": profile,
        "test_kit": kit,
        "source": "",
        "exe_path": exe_path,
        "paused": false,
        "status": "queued",
        "last_result": "",
    });
    if !st["projects"][idx].get("run_queue").map(|v| v.is_array()).unwrap_or(false) {
        st["projects"][idx]["run_queue"] = json!([]);
    }
    if let Some(queue) = st["projects"][idx]["run_queue"].as_array_mut() {
        queue.push(item);
    }
    write_state(&st)?;
    let msg = format!("Queued {}", name);
    let state_data = full_state(active_project(&st), &st, idle_live(), &msg);
    Ok(json!({"ok": true, "state": state_data, "message": msg}))
}

#[tauri::command]
fn export_results_png() -> Value {
    let st = read_state();
    let project = active_project(&st);
    let imports = project.get("imports").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let mut found: Option<(String, Vec<u8>)> = None;
    for import in imports.iter().rev() {
        let Some(p) = import.as_str().map(PathBuf::from) else { continue; };
        if !p.is_file() { continue; }
        let Ok(file) = fs::File::open(&p) else { continue; };
        let Ok(mut archive) = zip::ZipArchive::new(file) else { continue; };
        let names: Vec<String> = (0..archive.len())
            .filter_map(|i| archive.by_index(i).ok().map(|f| f.name().to_string()))
            .collect();
        for name in names {
            if Path::new(&name).file_name().and_then(|s| s.to_str()) != Some("results_screen.png") {
                continue;
            }
            if let Ok(mut entry) = archive.by_name(&name) {
                let mut buf = Vec::new();
                if std::io::Read::read_to_end(&mut entry, &mut buf).is_ok() {
                    let stem = p.file_stem().and_then(|s| s.to_str()).unwrap_or("results").to_string();
                    found = Some((stem, buf));
                    break;
                }
            }
        }
        if found.is_some() { break; }
    }
    let Some((stem, bytes)) = found else {
        return json!({"ok": false, "message": "No results_screen.png found in imported result ZIPs."});
    };
    let profile = std::env::var("USERPROFILE").ok().map(PathBuf::from);
    let mut out_dir = profile.as_ref().map(|p| p.join("Downloads")).filter(|p| p.is_dir())
        .or_else(|| profile.as_ref().map(|p| p.join("Desktop")).filter(|p| p.is_dir()))
        .unwrap_or_else(app_data_dir);
    if fs::create_dir_all(&out_dir).is_err() {
        out_dir = app_data_dir();
        let _ = fs::create_dir_all(&out_dir);
    }
    let out_path = out_dir.join(format!("{}_results_screen.png", stem));
    if let Err(err) = fs::write(&out_path, &bytes) {
        return json!({"ok": false, "message": format!("Could not write PNG: {}", err)});
    }
    if let Some(parent) = out_path.parent() {
        let _ = Command::new("explorer").arg(parent.to_string_lossy().as_ref()).spawn();
    }
    json!({
        "ok": true,
        "path": out_path.to_string_lossy(),
        "message": format!("Exported results PNG: {}", out_path.display()),
    })
}

#[tauri::command]
fn get_director_status() -> Value {
    let st = read_state();
    let project = active_project(&st);
    let mut data = director_data(project);
    data["ok"] = json!(true);
    data
}

#[tauri::command]
fn set_background_image(path: String, state: State<'_, AppState>) -> Result<Value, String> {
    let src = PathBuf::from(path.trim());
    if !src.is_file() {
        return Ok(json!({"ok": false, "message": format!("Image not found: {}", src.display())}));
    }
    let ext = src.extension().and_then(|s| s.to_str()).unwrap_or("").to_ascii_lowercase();
    if !matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "webp") {
        return Ok(json!({"ok": false, "message": "Unsupported image type. Use .png, .jpg, .jpeg or .webp."}));
    }
    let bg_dir = app_data_dir().join("backgrounds");
    if let Err(err) = fs::create_dir_all(&bg_dir) {
        return Ok(json!({"ok": false, "message": format!("Could not create backgrounds folder: {}", err)}));
    }
    let digest = sha256_file(&src);
    let short = if digest.len() >= 12 { &digest[..12] } else { digest.as_str() };
    let dest = bg_dir.join(format!("{}.{}", short, ext));
    if let Err(err) = fs::copy(&src, &dest) {
        return Ok(json!({"ok": false, "message": format!("Could not copy image: {}", err)}));
    }
    let mut st = read_state();
    let idx = active_index(&st);
    st["projects"][idx]["background_image"] = json!(dest.to_string_lossy().to_string());
    if st["projects"][idx].get("background_dim").and_then(|v| v.as_f64()).is_none() {
        st["projects"][idx]["background_dim"] = json!(0.90);
    }
    if st["projects"][idx].get("background_blur").and_then(|v| v.as_f64()).is_none() {
        st["projects"][idx]["background_blur"] = json!(0.0);
    }
    write_state(&st)?;
    let msg = format!("Background image set: {}", dest.display());
    let project = active_project(&st);
    let state_data = full_state(project, &st, live_status(&state), &msg);
    Ok(json!({"ok": true, "state": state_data, "message": msg}))
}

#[tauri::command]
fn clear_background_image(state: State<'_, AppState>) -> Result<Value, String> {
    let mut st = read_state();
    let idx = active_index(&st);
    st["projects"][idx]["background_image"] = json!("");
    write_state(&st)?;
    let msg = "Background image cleared".to_string();
    let project = active_project(&st);
    let state_data = full_state(project, &st, live_status(&state), &msg);
    Ok(json!({"ok": true, "state": state_data, "message": msg}))
}

#[tauri::command]
fn open_themes_folder() -> Value {
    let dir = themes_dir();
    let _ = seed_theme_files(&dir);
    let _ = fs::create_dir_all(&dir);
    match Command::new("explorer").arg(dir.to_string_lossy().as_ref()).spawn() {
        Ok(_) => json!({"ok": true, "message": "Opened themes folder"}),
        Err(err) => json!({"ok": false, "message": err.to_string()}),
    }
}

fn preview_driver(window: tauri::WebviewWindow, dir: PathBuf) {
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(3));
        let steps = [
            ("benchmarks", "Nova Blue", "01_benchmarks.png"),
            ("queue", "Nova Blue", "02_queue.png"),
            ("results", "Nova Blue", "03_results.png"),
            ("gates", "Nova Blue", "04_gates_logs.png"),
            ("director", "Nova Blue", "05_director.png"),
            ("settings", "Nova Blue", "06_settings.png"),
            ("benchmarks", "Blue Pink", "07_benchmarks_blue_pink.png"),
            ("benchmarks", "GTA VI Vibe", "08_benchmarks_gta_vi_vibe.png"),
            ("results", "Blue Pink", "09_results_blue_pink.png"),
            ("results", "GTA VI Vibe", "10_results_gta_vi_vibe.png"),
        ];
        for (view, theme, filename) in steps {
            let js = format!(
                "window.previewShowView && window.previewShowView('{}'); if (window.previewApplyTheme) window.previewApplyTheme('{}');",
                view, theme
            );
            let _ = window.eval(&js);
            std::thread::sleep(Duration::from_millis(900));
            let marker = dir.join("_preview_step.json");
            let _ = fs::write(&marker, json!({"view": view, "theme": theme, "file": filename}).to_string());
            std::thread::sleep(Duration::from_millis(1100));
        }
        let _ = fs::write(dir.join("_preview_done.txt"), "done");
    });
}

pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(AppState::default())
        .setup(|app| {
            let _ = seed_theme_files(&themes_dir());
            if let Ok(dir) = std::env::var("BENCH_STUDIO_PREVIEW_DIR") {
                if !dir.trim().is_empty() {
                    let path = PathBuf::from(dir);
                    let _ = fs::create_dir_all(&path);
                    let _ = fs::remove_file(path.join("_preview_done.txt"));
                    if let Some(window) = app.get_webview_window("main") {
                        preview_driver(window, path);
                    }
                }
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            load_project_state,
            save_project_settings,
            list_builds,
            add_builds_batch,
            import_local_build,
            list_kits,
            add_kit,
            remove_kit,
            open_folder,
            get_queue,
            reorder_queue,
            remove_queue_item,
            pause_resume_queue,
            run_queue,
            run_selected_build,
            abort_active_run,
            get_live_status,
            get_director_status,
            enqueue_build,
            export_results_png,
            set_background_image,
            clear_background_image,
            open_themes_folder,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Bench Studio");
}
