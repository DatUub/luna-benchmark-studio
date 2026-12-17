use super::*;

pub fn add_compiling_log_ps(source: &str) -> String {
    let needle = "$rc = Invoke-Cargo";
    let Some(pos) = source.find(needle) else { return source.to_string(); };
    let line_start = source[..pos].rfind('\n').map(|i| i + 1).unwrap_or(0);
    let indent: String = source[line_start..pos].chars().take_while(|c| *c == ' ' || *c == '\t').collect();
    let mut out = source.to_string();
    out.insert_str(line_start, &format!("{}Write-Host 'Compiling build'\n", indent));
    out
}

pub fn add_libdeflate_retry_ps(source: &str) -> String {
    let anchor = "# 1. This PC";
    if !source.contains(anchor) || source.contains("function Invoke-KitCargo") {
        return source.to_string();
    }
    let sig = "function Invoke-Cargo([string]$src, [string]$pkg, [string]$blog, [bool]$locked)";
    if source.matches(sig).count() != 1 { return source.to_string(); }
    let mut s = source.replace(sig, "function Invoke-KitCargo([string]$src, [string]$pkg, [string]$blog, [bool]$locked)");
    let wrapper = r#"function Invoke-Cargo([string]$src, [string]$pkg, [string]$blog, [bool]$locked) {
    $rc = Invoke-KitCargo $src $pkg $blog $locked
    if ($rc -eq 0) { return $rc }
    $log = if (Test-Path -LiteralPath $blog) { Get-Content -LiteralPath $blog -Raw -ErrorAction SilentlyContinue } else { '' }
    if ($log -match 'failed to run custom build command for .*libdeflate-sys' -and $log -match 'fatal error C1189:.*C atomics require C11 or later') {
        Copy-Item -LiteralPath $blog -Destination "$blog.before-c11" -Force -ErrorAction SilentlyContinue
        $prev = $env:CFLAGS_x86_64_pc_windows_msvc
        try {
            $env:CFLAGS_x86_64_pc_windows_msvc = (("$prev /std:c11").Trim())
            $rc = Invoke-KitCargo $src $pkg $blog $locked
        } finally {
            if ($null -eq $prev) { Remove-Item Env:CFLAGS_x86_64_pc_windows_msvc -ErrorAction SilentlyContinue }
            else { $env:CFLAGS_x86_64_pc_windows_msvc = $prev }
        }
    }
    return $rc
}

"#;
    s.replace(anchor, &format!("{}{}", wrapper, anchor))
}

pub fn add_nested_engine_build_ps(source: &str) -> String {
    let anchor = "        Ok \"compiled: $built\"\n";
    if !source.contains(anchor) || source.contains("larp\\apps\\larp\\Cargo.toml") {
        return source.to_string();
    }
    let inject = r#"        if ((Test-Path -LiteralPath (Join-Path $src 'larp\Cargo.toml')) -and (Test-Path -LiteralPath (Join-Path $src 'larp\apps\larp\Cargo.toml'))) {
            $elog = Join-Path $BuildsDir "logs\build-$($b.Name)-engine.log"
            $esrc = Join-Path $src 'larp'
            $ehook = $null
            if (Get-Command Add-ViperLink -ErrorAction SilentlyContinue) { $ehook = Add-ViperLink $esrc 'larp' $prefixes[0] }
            $erc = Invoke-Cargo $esrc 'larp' $elog $true
            if ($erc -ne 0) { $erc = Invoke-Cargo $esrc 'larp' $elog $false }
            if ($erc -ne 0) {
                if ($ehook) { try { Undo-ViperLink $ehook } catch {} }
                $erc = Invoke-Cargo $esrc 'larp' $elog $false
            }
            if ($erc -ne 0) {
                if (Test-Path -LiteralPath $elog) { Get-Content -LiteralPath $elog -Tail 40 | Write-Host }
                throw "engine build failed (details in $elog)"
            }
            Ok 'compiled its engine in larp\target\release'
        }
"#;
    source.replace(anchor, &format!("{}{}", anchor, inject))
}

pub fn download_file(url: &str, dest: &Path) -> bool {
    if let Some(parent) = dest.parent() { let _ = fs::create_dir_all(parent); }
    Command::new("curl.exe")
        .args(["-fsSL", "--retry", "3", "--connect-timeout", "20", "-o"])
        .arg(dest)
        .arg(url)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .map(|s| s.success())
        .unwrap_or(false)
}

pub fn extract_zip_to(zip_path: &Path, dest: &Path) -> Result<(), String> {
    let file = fs::File::open(zip_path).map_err(|e| e.to_string())?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    fs::create_dir_all(dest).map_err(|e| e.to_string())?;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e| e.to_string())?;
        let rel = PathBuf::from(entry.name());
        if rel.is_absolute() || rel.components().any(|c| matches!(c, std::path::Component::ParentDir)) { continue; }
        let out = dest.join(rel);
        if entry.is_dir() { let _ = fs::create_dir_all(&out); continue; }
        if let Some(parent) = out.parent() { let _ = fs::create_dir_all(parent); }
        let mut f = fs::File::create(&out).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut f).map_err(|e| e.to_string())?;
    }
    Ok(())
}

pub fn github_repo_from_url(url: &str) -> Option<String> {
    let trimmed = url.trim().trim_end_matches('/').trim_end_matches(".git");
    let rest = trimmed.strip_prefix("https://github.com/").or_else(|| trimmed.strip_prefix("http://github.com/"))?;
    let parts: Vec<&str> = rest.split('/').filter(|s| !s.is_empty()).collect();
    if parts.len() >= 2 { Some(format!("{}/{}", parts[0], parts[1])) } else { None }
}

pub fn source_has_rust_program(source_dir: &Path) -> bool {
    if source_dir.join("Cargo.toml").is_file() { return true; }
    if let Ok(entries) = fs::read_dir(source_dir.join("apps")) {
        for entry in entries.flatten() {
            if entry.path().join("Cargo.toml").is_file() { return true; }
        }
    }
    false
}

pub fn restore_release_source(work: &Path, slug: &str, source_url: &str) -> Result<bool, String> {
    let source_dir = work.join(format!("{}-src", slug));
    if source_has_rust_program(&source_dir) { return Ok(true); }
    let Some(repo) = github_repo_from_url(source_url) else { return Ok(false); };
    let tmp = std::env::temp_dir().join(format!("luna-release-{}", next_id()));
    let _ = fs::create_dir_all(&tmp);
    let rel_json = tmp.join("release.json");
    if !download_file(&format!("https://api.github.com/repos/{}/releases/latest", repo), &rel_json) { let _ = fs::remove_dir_all(&tmp); return Ok(false); }
    let Ok(text) = fs::read_to_string(&rel_json) else { return Ok(false); };
    let Ok(json) = serde_json::from_str::<Value>(&text) else { return Ok(false); };
    let assets = json.get("assets").and_then(|v| v.as_array()).cloned().unwrap_or_default();
    let zip_asset = assets.iter().find(|a| a.get("name").and_then(|v| v.as_str()).map(|n| n.contains("source") && n.ends_with(".zip")).unwrap_or(false));
    let sums_asset = assets.iter().find(|a| a.get("name").and_then(|v| v.as_str()).map(|n| n.to_ascii_uppercase().contains("SHA256")).unwrap_or(false));
    let (Some(zip_asset), Some(sums_asset)) = (zip_asset, sums_asset) else { let _ = fs::remove_dir_all(&tmp); return Ok(false); };
    let (Some(zip_url), Some(zip_name)) = (zip_asset.get("browser_download_url").and_then(|v| v.as_str()), zip_asset.get("name").and_then(|v| v.as_str())) else { let _ = fs::remove_dir_all(&tmp); return Ok(false); };
    let (Some(sums_url), Some(sums_name)) = (sums_asset.get("browser_download_url").and_then(|v| v.as_str()), sums_asset.get("name").and_then(|v| v.as_str())) else { let _ = fs::remove_dir_all(&tmp); return Ok(false); };
    let _ = sums_name;
    let zip_path = tmp.join("source.zip");
    let sums_path = tmp.join("sums.txt");
    if !download_file(zip_url, &zip_path) || !download_file(sums_url, &sums_path) { let _ = fs::remove_dir_all(&tmp); return Ok(false); }
    let expected = fs::read_to_string(&sums_path).ok().and_then(|t| t.lines().find_map(|line| {
        let mut parts = line.split_whitespace();
        let hash = parts.next()?.to_string();
        let name = parts.next()?.trim_start_matches('*');
        if name == zip_name { Some(hash.to_ascii_lowercase()) } else { None }
    }));
    let actual = sha256_file(&zip_path).to_ascii_lowercase();
    if expected.is_none() || expected.as_deref() != Some(actual.as_str()) { let _ = fs::remove_dir_all(&tmp); return Ok(false); }
    let extract = tmp.join("src");
    let _ = extract_zip_to(&zip_path, &extract);
    let top = fs::read_dir(&extract).ok().and_then(|rd| rd.flatten().map(|e| e.path()).find(|p| p.is_dir()));
    if let Some(top) = top {
        if source_dir.exists() { /* keep existing files; copy extracted tree over */ }
        copy_dir_recursive(&top, &source_dir)?;
    }
    let _ = fs::remove_dir_all(&tmp);
    Ok(source_has_rust_program(&source_dir))
}

pub fn restore_shared_source_files(work: &Path, slug: &str) -> bool {
    let target = work.join(format!("{}-src", slug)).join("crates").join("larp-formats").join("src").join("bcpack-tables.bin");
    if target.is_file() { return false; }
    let want = "1f1d4760419202bb5672f0c428ce51e456b5d08fbaec8f371d043fd94e01c36b";
    if let Ok(rd) = fs::read_dir(work) {
        for entry in rd.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if !name.ends_with("-src") || name == format!("{}-src", slug) { continue; }
            let donor = entry.path().join("crates").join("larp-formats").join("src").join("bcpack-tables.bin");
            if donor.is_file() && sha256_file(&donor).eq_ignore_ascii_case(want) {
                if let Some(parent) = target.parent() { let _ = fs::create_dir_all(parent); }
                return fs::copy(&donor, &target).is_ok();
            }
        }
    }
    false
}

pub fn copy_dir_recursive(src: &Path, dst: &Path) -> Result<(), String> {
    fs::create_dir_all(dst).map_err(|e| e.to_string())?;
    for entry in fs::read_dir(src).map_err(|e| e.to_string())?.flatten() {
        let sp = entry.path();
        let dp = dst.join(entry.file_name());
        if sp.is_dir() { copy_dir_recursive(&sp, &dp)?; } else { let _ = fs::copy(&sp, &dp); }
    }
    Ok(())
}

pub fn link_build_sidecars(work: &Path, slug: &str, source_dir: &Path, exe_path: &str) -> Result<(), String> {
    let _ = (work, slug);
    let Some(exe_dir) = Path::new(exe_path).parent() else { return Ok(()); };
    if !exe_dir.is_dir() { return Ok(()); }
    let dest = exe_dir.join("shader-replace");
    if dest.exists() { return Ok(()); }
    let target_root = source_dir.join("target");
    if !target_root.is_dir() { return Ok(()); }
    let donor = walkdir::WalkDir::new(&target_root)
        .max_depth(4)
        .into_iter()
        .filter_map(Result::ok)
        .map(|e| e.path().to_path_buf())
        .find(|p| p.is_dir() && p.file_name().and_then(|n| n.to_str()).map(|n| n.eq_ignore_ascii_case("shader-replace")).unwrap_or(false));
    let Some(donor) = donor else { return Ok(()); };
    if Command::new("cmd").args(["/C", "mklink", "/J"]).arg(&dest).arg(&donor)
        .stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null())
        .status().map(|s| s.success()).unwrap_or(false) {
        return Ok(());
    }
    copy_dir_recursive(&donor, &dest)
}

pub fn declared_agility_version(source_dir: &Path) -> Option<u32> {
    for entry in walkdir::WalkDir::new(source_dir).max_depth(7).into_iter().filter_map(Result::ok) {
        if !entry.file_type().is_file() { continue; }
        if entry.path().extension().and_then(|e| e.to_str()) != Some("rs") { continue; }
        let rel = entry.path().strip_prefix(source_dir).unwrap_or(entry.path()).to_string_lossy().to_string();
        if rel.starts_with("target") || rel.starts_with("larp\\") || rel.starts_with("larp/") { continue; }
        let Ok(text) = fs::read_to_string(entry.path()) else { continue; };
        let Some(idx) = text.find("D3D12SDKVersion") else { continue; };
        let tail = &text[idx..text.len().min(idx + 160)];
        let Some(eq) = tail.find('=') else { continue; };
        let digits: String = tail[eq + 1..].chars().skip_while(|c| c.is_whitespace()).take_while(|c| c.is_ascii_digit()).collect();
        if let Ok(v) = digits.parse::<u32>() { return Some(v); }
    }
    None
}

pub fn fetch_agility_runtime(work: &Path, version: u32) -> Result<PathBuf, String> {
    let dest = work.join("runtimes").join(format!("D3D12-{}", version));
    if dest.join("D3D12Core.dll").is_file() { return Ok(dest); }
    let tmp = std::env::temp_dir().join(format!("luna-agility-{}", next_id()));
    let _ = fs::create_dir_all(&tmp);
    let index_path = tmp.join("index.json");
    if !download_file("https://api.nuget.org/v3-flatcontainer/microsoft.direct3d.d3d12/index.json", &index_path) {
        let _ = fs::remove_dir_all(&tmp); return Err("could not reach NuGet for Agility SDK".to_string());
    }
    let text = fs::read_to_string(&index_path).map_err(|e| e.to_string())?;
    let json: Value = serde_json::from_str(&text).map_err(|e| e.to_string())?;
    let prefix = format!("1.{}.", version);
    let mut versions: Vec<String> = json.get("versions").and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).filter(|v| v.starts_with(&prefix)).collect())
        .unwrap_or_default();
    versions.sort();
    let Some(pkg_ver) = versions.last().cloned() else { let _ = fs::remove_dir_all(&tmp); return Err(format!("no NuGet package found for Agility SDK {}", version)); };
    let pkg_url = format!("https://api.nuget.org/v3-flatcontainer/microsoft.direct3d.d3d12/{}/microsoft.direct3d.d3d12.{}.nupkg", pkg_ver, pkg_ver);
    let pkg_path = tmp.join("pkg.nupkg");
    if !download_file(&pkg_url, &pkg_path) { let _ = fs::remove_dir_all(&tmp); return Err("could not download Agility runtime".to_string()); }
    let extract = tmp.join("x");
    extract_zip_to(&pkg_path, &extract)?;
    fs::create_dir_all(&dest).map_err(|e| e.to_string())?;
    for name in ["D3D12Core.dll", "d3d12SDKLayers.dll"] {
        let hit = walkdir::WalkDir::new(&extract).into_iter().filter_map(Result::ok)
            .find(|e| e.file_type().is_file() && e.file_name().to_string_lossy().eq_ignore_ascii_case(name));
        if let Some(hit) = hit { fs::copy(hit.path(), dest.join(name)).map_err(|e| e.to_string())?; }
    }
    let _ = fs::remove_dir_all(&tmp);
    Ok(dest)
}

pub fn ensure_agility_runtimes(work: &Path, source_dir: &Path, exe_path: &str) -> Result<(), String> {
    let Some(version) = declared_agility_version(source_dir) else { return Ok(()); };
    let runtime = fetch_agility_runtime(work, version)?;
    if let Some(exe_dir) = Path::new(exe_path).parent() {
        if exe_dir.is_dir() {
            let dst = exe_dir.join("D3D12");
            let _ = fs::create_dir_all(&dst);
            for name in ["D3D12Core.dll", "d3d12SDKLayers.dll"] {
                if runtime.join(name).is_file() { let _ = fs::copy(runtime.join(name), dst.join(name)); }
            }
        }
    }
    if source_dir.join("larp").is_dir() {
        let engine = source_dir.join("larp").join("target").join("release").join("D3D12");
        let _ = fs::create_dir_all(&engine);
        for name in ["D3D12Core.dll", "d3d12SDKLayers.dll"] {
            if runtime.join(name).is_file() { let _ = fs::copy(runtime.join(name), engine.join(name)); }
        }
    }
    Ok(())
}

pub fn build_hit_masm_line_limit(log: &str) -> bool {
    log.contains("A1009") || log.to_ascii_lowercase().contains("line limit")
}

pub fn activity_kit_is_victory_only(setup_source: &str) -> bool {
    setup_source.to_ascii_lowercase().contains("it benches victory-family builds only")
}

pub fn activity_build_requires_native_link(source: &str) -> bool {
    github_repo_from_url(source).map(|r| r.eq_ignore_ascii_case("dagorhir-larpiest/dagorhir")).unwrap_or(false)
}

pub fn activity_build_needs_larp(work: &Path, slug: &str, source: &str) -> bool {
    let info = fs::read_to_string(work.join("build-info").join(format!("{}.json", slug))).ok()
        .and_then(|t| serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')).ok());
    if let Some(family) = info.as_ref().and_then(|i| i.get("family")).and_then(|v| v.as_str()) {
        if family == "larp" || family == "victory" { return family == "larp"; }
    }
    activity_build_requires_native_link(source)
}

pub fn activity_runner_entry(slug: &str) -> String {
    format!("{}|builds/{}/runner.json|{}||1|2400|BENCH_DATA_DIR|none", slug, slug, slug)
}

pub fn find_build_info_exe(work: &Path, slug: &str) -> Option<String> {
    let text = fs::read_to_string(work.join("build-info").join(format!("{}.json", slug))).ok()?;
    let info: Value = serde_json::from_str(text.trim_start_matches('\u{feff}')).ok()?;
    let run_exe = info.get("runExe").and_then(|v| v.as_str()).unwrap_or("");
    if !run_exe.is_empty() {
        let c = work.join(format!("{}-run", slug)).join(run_exe);
        if c.is_file() { return Some(c.to_string_lossy().to_string()); }
    }
    if let Some(hint) = info.get("exe").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
        let c = work.join(format!("{}-src", slug)).join(hint);
        if c.is_file() { return Some(c.to_string_lossy().to_string()); }
    }
    None
}

pub fn write_activity_build_runner(root: &Path, work: &Path, slug: &str, display: &str, source_url: &str) -> Result<bool, String> {
    let template_path = root.join("builds").join("_template").join("runner.json");
    if !template_path.is_file() { return Ok(false); }
    let runner_path = root.join("builds").join(slug).join("runner.json");
    if runner_path.is_file() {
        if let Ok(t) = fs::read_to_string(&runner_path) {
            if let Ok(existing) = serde_json::from_str::<Value>(t.trim_start_matches('\u{feff}')) {
                if existing.get("_studioFamily").is_none() && existing.get("generatedFrom").is_none() { return Ok(false); }
            }
        }
    }
    let template_text = fs::read_to_string(&template_path).map_err(|e| e.to_string())?;
    let mut runner: Value = serde_json::from_str(template_text.trim_start_matches('\u{feff}')).map_err(|e| e.to_string())?;
    let info_text = fs::read_to_string(work.join("build-info").join(format!("{}.json", slug))).unwrap_or_default();
    let info: Value = serde_json::from_str(info_text.trim_start_matches('\u{feff}')).unwrap_or_else(|_| json!({}));
    let family = info.get("family").and_then(|v| v.as_str()).unwrap_or("victory").to_string();
    let source_dir = work.join(format!("{}-src", slug));
    let exe = find_build_info_exe(work, slug).unwrap_or_default();
    let prefixes: Vec<String> = info.get("prefixes").and_then(|v| v.as_array())
        .map(|a| a.iter().filter_map(|v| v.as_str().map(|s| s.to_string())).filter(|s| s.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')).collect())
        .unwrap_or_else(|| info.get("envPrefix").and_then(|v| v.as_str()).map(|s| vec![s.to_string()]).unwrap_or_else(|| vec![family.to_ascii_uppercase()]));
    if let Some(obj) = runner.as_object_mut() {
        obj.insert("name".into(), json!(slug));
        obj.insert("display".into(), json!(display));
        obj.insert("exe".into(), json!(exe));
        obj.insert("workDir".into(), json!(if family == "larp" { Path::new(&exe).parent().map(|p| p.to_string_lossy().to_string()).unwrap_or_default() } else { source_dir.to_string_lossy().to_string() }));
        obj.insert("sourceDir".into(), json!(if source_dir.is_dir() { source_dir.to_string_lossy().to_string() } else { String::new() }));
        obj.insert("family".into(), json!(family));
        obj.insert("prefixes".into(), json!(if prefixes.is_empty() { vec![family.to_ascii_uppercase()] } else { prefixes }));
        obj.insert("link".into(), json!(if info.get("viperLink").and_then(|v| v.as_bool()).unwrap_or(false) { "build" } else { "copy" }));
        obj.insert("boot".into(), json!("keys"));
        obj.insert("keepAlive".into(), json!("keys"));
        obj.insert("requires".into(), json!([]));
        obj.insert("_studioFamily".into(), json!(family));
        if family == "larp" {
            obj.insert("args".into(), json!(["run", "\"{gamePath}\"", "--execute", "--console", "{console}", "--", "-skipToIIS"]));
        }
        obj.remove("generatedFrom");
    }
    if let Some(parent) = runner_path.parent() { let _ = fs::create_dir_all(parent); }
    fs::write(&runner_path, serde_json::to_string_pretty(&runner).unwrap_or_default()).map_err(|e| e.to_string())?;
    let _ = source_url;
    Ok(true)
}

pub fn stage_activity_build_setup(assets_root: &Path, root: &Path, stage: &Path) -> Result<(), String> {
    let zip_path = assets_root.join("activity-bench-kit.zip");
    let file = fs::File::open(&zip_path).map_err(|e| format!("Could not open bundled activity kit ZIP: {}", e))?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e| e.to_string())?;
        let name = entry.name().to_string();
        let wanted = name == "activity-bench-kit/scripts/setup.ps1" || name == "activity-bench-kit/config.ps1" || name.starts_with("activity-bench-kit/fair/");
        if !wanted { continue; }
        let rel = name.strip_prefix("activity-bench-kit/").unwrap_or(&name);
        let out = stage.join(rel);
        if let Some(parent) = out.parent() { let _ = fs::create_dir_all(parent); }
        let mut f = fs::File::create(&out).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut f).map_err(|e| e.to_string())?;
    }
    let _ = fs::create_dir_all(stage.join("builds"));
    let catalog = root.join("builds").join("catalog.txt");
    if catalog.is_file() { let _ = fs::copy(&catalog, stage.join("builds").join("catalog.txt")); }
    for rel in ["scripts/viper-link.ps1", "scripts/viper-link/viper_link.rs", "tools/PresentMon.exe"] {
        let src = root.join(rel);
        if src.is_file() { let dst = stage.join(rel); if let Some(p) = dst.parent() { let _ = fs::create_dir_all(p); } let _ = fs::copy(&src, &dst); }
    }
    Ok(())
}

pub fn studio_viper_build_setup(source: &str, has_viper_script: bool) -> Result<String, String> {
    if !has_viper_script { return Ok(source.to_string()); }
    let compile = "        # Compile.";
    let fail = "        if ($rc -ne 0 -or -not (Test-Path $built)) {";
    let output = "        Ok \"compiled: $built\"";
    let meta = "            launcher = $b.Launcher; prep =";
    if source.matches(compile).count() != 1 || source.matches(fail).count() != 1 || source.matches(output).count() != 1 || source.matches(meta).count() != 1 {
        return Ok(source.to_string());
    }
    let mut s = source.to_string();
    s = s.replacen(compile, "        # Compile.\n        $viperHook = Add-ViperLink $src $pk.Package $prefixes[0]", 1);
    s = s.replacen(fail, "        if ($viperHook) { try { Undo-ViperLink $viperHook } catch {} }\n        if ($rc -ne 0 -or -not (Test-Path $built)) {", 1);
    s = s.replacen(meta, "            viperLink = [bool]$viperHook; launcher = $b.Launcher; prep =", 1);
    Ok(s)
}

pub fn add_resilient_network_ps(source: &str) -> String {
    let anchor = "# 1. This PC";
    if !source.contains(anchor) { return source.to_string(); }
    let has_get_verified = "function Get-Verified([string]$url, [string]$file, [string]$sha, [string]$what)" ;
    if source.contains(has_get_verified) && !source.contains("function Get-KitVerified") {
        let mut s = source.replacen(has_get_verified, "function Get-KitVerified([string]$url, [string]$file, [string]$sha, [string]$what)", 1);
        let wrapper = r#"function Invoke-ResilientDownload([string]$url, [string]$part) {
    $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
    if (Test-Path -LiteralPath $curl) {
        for ($try = 1; $try -le 2; $try++) {
            $args = @('-fsSL', '--retry', '5', '--retry-delay', '3', '--connect-timeout', '30')
            if ($try -eq 1 -and (Test-Path -LiteralPath $part)) { $args += @('--continue-at', '-') }
            elseif (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
            $args += @('-o', $part, $url)
            $prev = $ErrorActionPreference
            try { $ErrorActionPreference = 'Continue'; & $curl @args 2>$null } finally { $ErrorActionPreference = $prev }
            if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $part)) { return }
        }
    }
    for ($attempt = 1; $attempt -le 4; $attempt++) {
        try {
            if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
            Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $part
            return
        } catch {
            if ($attempt -lt 4) { Start-Sleep -Seconds ([int]([math]::Pow(2, $attempt) * 2)) }
        }
    }
    Fail "The download failed: $url"
}

function Get-Verified([string]$url, [string]$file, [string]$sha, [string]$what) {
    if (Test-Hash $file $sha) { Ok "$what (already downloaded)"; return }
    Info "Downloading $what ..."
    $part = "$file.part"
    Invoke-ResilientDownload $url $part
    $h = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash
    if ($h -ne $sha) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue; Fail "The file from $url is not the expected one." }
    Move-Item -LiteralPath $part -Destination $file -Force
    Ok $what
}

"#;
        s = s.replacen(anchor, &format!("{}{}", wrapper, anchor), 1);
        return s;
    }
    source.to_string()
}
