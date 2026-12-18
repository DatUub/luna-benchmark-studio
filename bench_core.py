"""Local project, kit and result handling for Benchmark Studio."""
from __future__ import annotations

import csv
import hashlib
import http.client
import io
import json
import math
import os
import platform
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

import activity_client
import scrub

APP_VERSION = '0.3.0'
APP_REPO = "ScikuVRC/luna-benchmark-studio"
APP = Path(__file__).resolve().parent
BUNDLE = APP / "assets" / "activity-bench-kit.zip"
ACTIVITY_BUILD_SNAPSHOT = APP / "assets" / "activity-builds.json"
WINDOWS = sys.platform == "win32"
PLATFORM = "windows" if WINDOWS else "linux" if sys.platform.startswith("linux") else sys.platform
XDG_DATA = Path(os.environ.get("XDG_DATA_HOME", ""))
DEFAULT_DATA = (Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Benchmark Studio" if WINDOWS else
                (XDG_DATA if XDG_DATA.is_absolute() else Path.home() / ".local" / "share") / "benchmark-studio")
DATA = Path(os.environ.get("BENCHMARK_STUDIO_HOME") or DEFAULT_DATA)
CREATE_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
POWERSHELL = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) /
                 r"System32\WindowsPowerShell\v1.0\powershell.exe")
ACTIVITY_REVIEW_URL = "https://activity.wtf/review"
ACTIVITY_REVIEW_API = "https://activity.wtf/api/review"
ACTIVITY_BUILDS_API = "https://activity.wtf/api/builds"
ACTIVITY_BUILDS_URL = "https://activity.wtf/builds"
ACTIVITY_GIT_HOSTS = {"github.com", "gitlab.com", "codeberg.org", "oceanport.site",
                      "git.gtahub.st", "git.leonida.now", "gitgud.io"}
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
GITHUB_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
HASH_CHUNK_BYTES = 65536
MAX_REVIEW_BYTES = 2 * 1024 * 1024
MAX_REVIEW_REPOS = 500
MAX_SLUG_ATTEMPTS = 64
MAX_DEFENDER_TARGETS = 64
MAX_SCAN_ITEMS = 512
MAX_README_BYTES = 8192
MAX_GPU_PROBE_REPOS = 50
MAX_BATCH_BUILDS = 50
GPU_VENDORS = ("NVIDIA", "AMD", "Intel")
SHA_STATUSES = frozenset({"verified", "mismatch", "modified", "unpinned", "missing"})
DEFENDER_STATUSES = frozenset({"clean", "threat", "unavailable", "error"})
METRICS = {
    "Frame capture average FPS": ("capture", "FPS"),
    "Game-reported average FPS": ("game", "FPS"),
    "99th-percentile frame time": ("p99", "ms"),
    "Process memory peak": ("ram", "MiB"),
}
TEST_KITS = (("standard", "Standard Kit"), ("fairbench", "FairBench Kit"))
TEST_KIT_LABELS = dict(TEST_KITS)
FAIRBENCH_PROFILES = ("series-s", "series-x")
FAIRBENCH_RUNNER = "run_fairbench.ps1"
FAIRBENCH_GATE_KEYS = ("G1", "G2", "G3", "G4", "Item5")
LOCAL_BUILD_HELPER_EXES = {
    "presentmon.exe", "benchmark studio.exe", "lunaconsole.exe", "uninstall.exe",
    "unins000.exe", "vcredist_x64.exe", "vcredist_x86.exe", "dxwebsetup.exe",
    "crashreportclient.exe", "crashpad_handler.exe", "createdump.exe",
    "update.exe", "setuphost.exe", "report.exe",
}


def read_text(path):
    raw = Path(path).read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def read_json(path, default=None):
    try:
        return json.loads(read_text(path))
    except (FileNotFoundError, PermissionError):
        # An elevated bench may own results\run-info.json; the non-elevated
        # studio must treat an unreadable file like a missing one, not crash.
        return default


def atomic_text(path, text, encoding="utf-8"):
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", encoding=encoding, newline="", delete=False,
                                     dir=path.parent) as stream:
        stream.write(text)
        temporary = Path(stream.name)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, data):
    atomic_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def visible_kit_folder(name, game_exe):
    """Dedicated visible kit folder right beside the target game executable."""
    game = Path(game_exe)
    base = game if game.is_dir() else game.parent
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", str(name or "kit")).strip("-._") or "kit"
    candidate = base / f"LunaKit-{slug}"
    index = 2
    while candidate.exists():
        candidate = base / f"LunaKit-{slug}-{index}"
        index += 1
    return candidate


def _extract_kit_payload(source, extracted):
    if source.is_dir():
        candidates = [source]
        if not any((source / marker).is_file() for marker in ("Start-Bench.ps1", "benchkit.json")):
            candidates.extend(p for p in source.iterdir() if p.is_dir())
        kit, mode = locate_kit(candidates)
        if kit == DATA or DATA.is_relative_to(kit):
            raise ValueError("Pick the kit folder itself.")
        shutil.copytree(kit, extracted)
        return mode
    if source.name.lower() == "benchkit.json":
        kit, mode = locate_kit([source.parent])
        if DATA.is_relative_to(kit):
            raise ValueError("Pick a dedicated folder for the kit.")
        shutil.copytree(kit, extracted)
        return mode
    extracted.mkdir()
    with zipfile.ZipFile(source) as archive:
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename.replace("\\", "/"))
            if (not path.parts or path.is_absolute() or ".." in path.parts
                    or any(re.search(r'[:<>"|?*]', part) or part.rstrip(" .") != part
                           or Path(part.split(".")[0]).is_reserved() for part in path.parts)
                    or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("The ZIP contains an unsupported path.")
            output = extracted.joinpath(*path.parts)
            if not output.resolve().is_relative_to(extracted.resolve()):
                raise ValueError("The ZIP contains an unsupported path.")
            if entry.is_dir():
                output.mkdir(parents=True, exist_ok=True)
            else:
                output.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as data, output.open("wb") as destination:
                    shutil.copyfileobj(data, destination)
    _, mode = locate_kit([extracted, *(p for p in extracted.iterdir() if p.is_dir())])
    return mode


def import_kit(source, name, *, keep_activity=WINDOWS, game_exe=None, destination_dir=None):
    source = Path(source).resolve()
    visible = bool(game_exe) or bool(destination_dir)
    target = Path(destination_dir) if destination_dir else (
        visible_kit_folder(name, game_exe) if game_exe else DATA / "kits" / uuid.uuid4().hex)
    if not target.is_absolute():
        raise ValueError("Choose an absolute kit folder beside the game executable.")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        extracted = Path(temp) / "payload"
        mode = _extract_kit_payload(source, extracted)
        kit = next((p for p in [extracted, *(p for p in extracted.iterdir() if p.is_dir())]
                    if (p / "benchkit.json").is_file() or (p / "Start-Bench.ps1").is_file()
                    or (p / FAIRBENCH_RUNNER).is_file()), extracted)
        if target.exists():
            raise ValueError(f"The kit folder already exists: {target}")
        shutil.move(str(kit), str(target))
    kit_mode = mode
    fairbench_root = ""
    if mode == "fairbench":
        if not (target / "benchkit.json").is_file():
            write_json(target / "benchkit.json", starter_manifest())
        mode = "custom"
        fairbench_root = str(target)
    elif mode == "activity" and not keep_activity:
        write_json(target / "benchkit.json", starter_manifest())
        mode = "custom"
    return {"name": name, "root": str(target), "mode": mode, "kit_mode": kit_mode, "build_dir": "",
            "game": "", "presentmon": "", "source": "", "ref": "", "code": "",
            "only": "", "catalog_builds": [], "imports": [], "visible": visible,
            "test_kit": "fairbench" if kit_mode == "fairbench" else "standard",
            "fairbench_root": fairbench_root, "run_queue": [], "local_builds": []}


def starter_manifest():
    return {
        "version": 1,
        "sample_interval_seconds": 1,
        "build": {"cwd": "{build}", "command": []},
        "run": {"cwd": "{game_dir}", "command": ["{game}"], "duration_seconds": 60,
                "frame_csv": "", "capture_tool": "Frame CSV", "gpu_vendor": "auto",
                "gpu_index": 0, "input_backend": "none", "screenshot_interval_seconds": 0,
                "input_events": [], "environment": {}},
    }


def create_custom_kit(name, game_exe=None):
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        write_json(folder / "benchkit.json", starter_manifest())
        return import_kit(folder, name, game_exe=game_exe)


def inherit_kit_paths(project, previous):
    game = Path(previous.get("game") or "")
    if not game.is_absolute() or not game.is_file() or (WINDOWS and game.suffix.lower() != ".exe"):
        return
    if not project.get("game"):
        project["game"] = str(game)
    previous_work = Path(previous.get("build_dir") or "")
    if (not project.get("build_dir") and Path(project["game"]) == game
            and previous_work.is_absolute() and previous_work.is_dir()):
        project["build_dir"] = str(previous_work)


def locate_kit(candidates):
    for kit in candidates:
        if (kit / "benchkit.json").is_file():
            manifest = read_json(kit / "benchkit.json")
            if not isinstance(manifest, dict) or manifest.get("version") != 1:
                raise ValueError("benchkit.json must be a JSON object with version 1.")
            return kit, "custom"
        if (kit / FAIRBENCH_RUNNER).is_file() and (kit / "config" / "series_s.json").is_file():
            return kit, "fairbench"
        if all((kit / item).is_file() for item in (
                "Start-Bench.ps1", "scripts/setup.ps1", "config.ps1", "builds/catalog.txt", "queue.txt")):
            return kit, "activity"
    raise ValueError("No actiVIty kit, FairBench kit or benchkit.json was found at the top of the import.")


def _as_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off", ""):
            return False
        return default
    if value is None:
        return default
    return bool(value)


def default_activity_settings():
    """actiVIty connection opt-ins. Every switch defaults OFF (see docs/TELEMETRY-SCHEMA.md)."""
    return {
        "connect_activity": False,
        "send_screenshots": False,
        "auto_send_runs": False,
        "check_github_updates": False,
        "api_base_url": "",
        "paired_token": "",
        "paired_discord_id": "",
        "device_label": "Luna Desktop",
        "transparency_accepted": False,
    }


ACTIVITY_SETTINGS_DEFAULTS = default_activity_settings()


def activity_settings(state=None):
    """Return the merged activity_settings dict for a Studio state (or defaults).

    Missing keys are filled from the all-OFF defaults so older projects.json
    files migrate without enabling anything. When ``state`` is a dict the
    merged settings are stored back under ``state["activity_settings"]``.
    """
    merged = default_activity_settings()
    stored = state.get("activity_settings") if isinstance(state, dict) else None
    if isinstance(stored, dict):
        for key in merged:
            if key in stored:
                merged[key] = stored[key]
    for key in ACTIVITY_SETTINGS_DEFAULTS:
        if key in ("api_base_url", "paired_token", "paired_discord_id", "device_label"):
            merged[key] = str(merged[key] or "")
        else:
            merged[key] = _as_bool(merged[key], False)
    if not merged["device_label"]:
        merged["device_label"] = "Luna Desktop"
    if isinstance(state, dict):
        state["activity_settings"] = merged
    return merged


def _settings_view(settings_or_state=None):
    """Accept a full Studio state, an activity_settings dict, or None."""
    if isinstance(settings_or_state, dict) and isinstance(settings_or_state.get("activity_settings"), dict):
        return activity_settings(settings_or_state)
    if isinstance(settings_or_state, dict):
        merged = default_activity_settings()
        for key in merged:
            if key in settings_or_state:
                merged[key] = settings_or_state[key]
        # Reuse coercion rules by round-tripping through a scratch state.
        return activity_settings({"activity_settings": merged})
    return default_activity_settings()


def github_updates_enabled(settings_or_state=None):
    """GitHub release update checks run only behind the explicit opt-in."""
    return bool(_settings_view(settings_or_state).get("check_github_updates", False))


def initial_state():
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "projects.json"
    stored = read_json(path)
    if stored is not None:
        activity_settings(stored)  # migrate activity opt-ins, all default OFF
        return stored
    bundled = import_kit(BUNDLE, "actiVIty FAIRkit", keep_activity=True)
    example = bundled if WINDOWS else create_custom_kit("Linux benchmark")
    state = {"active": 0, "projects": [example], "collector_root": bundled["root"],
             "activity_settings": default_activity_settings()}
    write_json(path, state)
    return state


def bundled_runner(state):
    root = state.get("collector_root") or state["projects"][0]["root"]
    return Path(root) / "universal" / "universal_fairkit.py"


def catalog(root):
    return [row.strip().split("|") for row in read_text(root / "builds" / "catalog.txt").splitlines()
            if row.strip() and not row.lstrip().startswith("#") and len(row.split("|")) == 6]


_LATEST_REF_CACHE = {}


def latest_upstream_ref(source, timeout=10):
    """Latest stable GitHub release tag for a repository URL (cached 10 min).

    Catalog pins are snapshots and go stale; downloads/UI prefer the live
    upstream release. Returns None offline / rate-limited / no stable release,
    in which case callers fall back to the catalog pin."""
    repo = github_repository(source)
    if not repo:
        return None
    now = time.monotonic()
    cached = _LATEST_REF_CACHE.get(repo)
    if cached and now - cached[1] < 600:
        return cached[0]
    try:
        req = urllib.request.Request(
            f"https://github.com/{repo}/releases/latest", method="HEAD",
            headers={"User-Agent": f"LUNA-Benchmark-Studio/{APP_VERSION}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _, tag = release_link(resp.geturl())
        if tag and not re.search(r"[|\s]", tag) and not tag.startswith("-"):
            _LATEST_REF_CACHE[repo] = (tag, now)
            return tag
    except urllib.error.HTTPError as error:
        if error.code == 404:
            _LATEST_REF_CACHE[repo] = (None, now)
            return None
    except (OSError, urllib.error.URLError, ValueError):
        pass
    return cached[0] if cached else None


def resolve_catalog_ref(row):
    """Ref to install/display for a catalog row: latest upstream release when
    resolvable, otherwise the catalog pin (row[3])."""
    source = row[2] if len(row) > 2 else ""
    latest = latest_upstream_ref(source) if source else None
    if latest:
        return latest
    return row[3] if len(row) > 3 else ""


def queue(root):
    return [row.split("|")[0].strip() for row in read_text(root / "queue.txt").splitlines()
            if row.strip() and not row.lstrip().startswith("#") and len(row.split("|")) >= 6]


def batch_catalog_rows(root, slugs):
    """Catalog rows for the given slugs, in slug order, de-duplicated and batch-bounded."""
    wanted = []
    for slug in (slugs or [])[:MAX_BATCH_BUILDS]:
        text = str(slug or "").strip()
        if text and text not in wanted:
            wanted.append(text)
    by_slug = {row[0]: row for row in catalog(root)[:MAX_REVIEW_REPOS]}
    rows = [by_slug[slug] for slug in wanted if slug in by_slug]
    assert len(rows) <= MAX_BATCH_BUILDS
    return rows


def test_kit_label(value):
    return TEST_KIT_LABELS[normalize_test_kit(value)]


def normalize_test_kit(value):
    text = str(value or "").strip().lower().replace("_", "-").replace(" ", "-")
    if text in ("fairbench", "fairbench-kit", "fairbenchkit", "fairbench-kit"):
        return "fairbench"
    return "standard"


def normalize_profile(value):
    text = str(value or "").strip().lower()
    if text in ("series-x", "seriesx", "series_x", "sx", "x"):
        return "series-x"
    return "series-s"


def project_run_queue(project):
    items = project.get("run_queue")
    if not isinstance(items, list):
        items = []
        project["run_queue"] = items
    return items


def _save_run_queue(project, items):
    project["run_queue"] = items
    return items


def queue_add_item(project, slug, *, name="", revision="", profile="series-s", test_kit=None,
                   source="", exe_path="", item_id=""):
    items = project_run_queue(project)
    item = {
        "id": item_id or uuid.uuid4().hex[:10],
        "slug": str(slug or "").strip(),
        "name": str(name or slug or "build").strip(),
        "revision": str(revision or "").strip(),
        "profile": normalize_profile(profile),
        "test_kit": normalize_test_kit(test_kit if test_kit is not None else project.get("test_kit")),
        "source": str(source or "").strip(),
        "exe_path": str(exe_path or "").strip(),
        "paused": False,
        "status": "queued",
        "last_result": "",
    }
    items.append(item)
    return item


def project_test_kit(project):
    value = normalize_test_kit(project.get("test_kit"))
    project["test_kit"] = value
    return value


def set_project_test_kit(project, value):
    project["test_kit"] = normalize_test_kit(value)
    return project["test_kit"]


def runnable_queue_items(project, selected_ids=None):
    selected = set(selected_ids) if selected_ids is not None else None
    return [item for item in project_run_queue(project)
            if not item.get("paused") and (selected is None or item.get("id") in selected)]


def queue_update_item(project, item_id, **changes):
    for item in project_run_queue(project):
        if item.get("id") != item_id:
            continue
        for key, value in changes.items():
            if key == "profile":
                value = normalize_profile(value)
            elif key == "test_kit":
                value = normalize_test_kit(value)
            elif key == "paused":
                value = bool(value)
            item[key] = value
        return item
    raise ValueError("That run queue item no longer exists.")


def queue_remove_item(project, item_id):
    items = project_run_queue(project)
    kept = [item for item in items if item.get("id") != item_id]
    _save_run_queue(project, kept)
    return len(items) - len(kept)


def queue_move_item(project, item_id, offset):
    items = project_run_queue(project)
    index = next((i for i, item in enumerate(items) if item.get("id") == item_id), -1)
    if index < 0:
        raise ValueError("That run queue item no longer exists.")
    destination = max(0, min(len(items) - 1, index + int(offset)))
    if destination != index:
        items.insert(destination, items.pop(index))
    return destination


def queue_set_paused(project, item_id, paused=None):
    for item in project_run_queue(project):
        if item.get("id") == item_id:
            item["paused"] = (not bool(item.get("paused"))) if paused is None else bool(paused)
            return item
    raise ValueError("That run queue item no longer exists.")


def parse_source_entries(text):
    """Parse newline/comma separated Git/release URLs with optional tag or commit."""
    entries = []
    for raw in re.split(r"[\r\n,;]+", str(text or "")):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        ref = ""
        if re.search(r"\s", line):
            source, ref = line.split(None, 1)
            ref = ref.strip().lstrip("@")
        elif re.search(r"https?://[^@\s]+@[^/@\s]+$", line):
            source, ref = line.rsplit("@", 1)
        else:
            source = line
        if source and len(entries) < MAX_BATCH_BUILDS:
            entries.append((source.strip(), ref.strip()))
    return entries


def add_catalog_sources(project, text=None, entries=None, *, display_name="", gpu="?"):
    parsed = list(entries) if entries is not None else parse_source_entries(text)
    if not parsed:
        raise ValueError("Paste at least one HTTPS Git or release URL.")
    slugs = []
    for source, ref in parsed[:MAX_BATCH_BUILDS]:
        slug = add_catalog_source(project, source, ref, display_name=display_name, gpu=gpu)
        if slug not in slugs:
            slugs.append(slug)
    return slugs


def validate_paths(project, game_required=True, check_game=True):
    work = Path(project["build_dir"])
    if not work.is_absolute():
        raise ValueError("Pick an absolute build folder.")
    if not check_game:
        return work
    if project["game"]:
        game = Path(project["game"])
        if not game.is_absolute() or not game.is_file() or (WINDOWS and game.suffix.lower() != ".exe"):
            raise ValueError("Pick an existing game .exe." if WINDOWS else "Pick an existing game executable or script.")
    elif game_required:
        raise ValueError("Pick the game executable.")
    return work


def native_environment(overrides=None):
    env = dict(os.environ)
    if WINDOWS:
        # A PSModulePath inherited from PowerShell 7 makes powershell.exe (5.1) fail to
        # autoload inbox cmdlets such as Get-FileHash; put the 5.1 module dir first.
        # (dict(os.environ) keys keep their original case, e.g. PSMODULEPATH, so match any case.)
        inbox = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "Modules")
        entries = []
        for key in [k for k in env if k.upper() == "PSMODULEPATH"]:
            entries.extend(p for p in env.pop(key).split(os.pathsep)
                           if p and p.rstrip("\\").lower() != inbox.rstrip("\\").lower())
        env["PSModulePath"] = os.pathsep.join([inbox, *entries])
    if PLATFORM == "linux" and getattr(sys, "frozen", False):
        previous = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if previous is not None:
            env["LD_LIBRARY_PATH"] = previous
    env.update(overrides or {})
    return env


def open_path(path):
    if WINDOWS:
        target = str(path)
        try:
            os.startfile(target)
            return
        except OSError:
            subprocess.Popen(["explorer", target], creationflags=HIDDEN)
            return
    opener = shutil.which("xdg-open")
    if not opener:
        raise ValueError(f"Open this location in your file manager: {path}")
    subprocess.Popen([opener, str(path)], env=native_environment())


def linux_hardware():
    def proc_fields(name):
        try:
            return dict(line.split(":", 1) for line in (Path("/proc") / name).read_text().splitlines() if ":" in line)
        except OSError:
            return {}

    cpu_fields = {key.strip(): value.strip() for key, value in proc_fields("cpuinfo").items()}
    ram = proc_fields("meminfo").get("MemTotal", "").strip().split()
    adapters = []
    for name, arguments in (("nvidia-smi", ["--query-gpu=name", "--format=csv,noheader"]),
                            ("lspci", [])):
        if not shutil.which(name):
            continue
        try:
            output = subprocess.check_output([name, *arguments], text=True, timeout=4,
                                             stderr=subprocess.DEVNULL, env=native_environment())
        except (OSError, subprocess.SubprocessError):
            continue
        adapters = ([line.split(": ", 1)[-1].strip() for line in output.splitlines()
                     if re.search(r"VGA compatible controller|3D controller|Display controller", line, re.I)]
                    if name == "lspci" else [line.strip() for line in output.splitlines() if line.strip()])
        if adapters:
            break
    try:
        system = platform.freedesktop_os_release().get("PRETTY_NAME", "Linux")
    except OSError:
        system = "Linux"
    return {"Processor": cpu_fields.get("model name") or cpu_fields.get("Hardware") or platform.machine(),
            "Graphics": ", ".join(dict.fromkeys(adapters)) or "Unavailable",
            "Memory": f"{round(int(ram[0]) / 1024 ** 2)} GB" if ram and ram[0].isdigit() else "Unavailable",
            "OS": system}


def source_revision(source, ref):
    source, ref = source.strip().rstrip("/"), ref.strip()
    if ref.startswith("https://"):
        repo, tag = release_link(ref)
        if not tag:
            raise ValueError("Use a tag, a commit, or a GitHub release link for the revision.")
        if source:
            given_repo, _ = release_link(source)
            if repo.removesuffix(".git").casefold() != given_repo.removesuffix(".git").casefold():
                raise ValueError("The release link belongs to a different repository.")
        return repo, tag
    repo, tag = release_link(source)
    return repo, ref or tag


def release_link(source):
    parsed = urlsplit(source)
    if parsed.netloc.lower() == "github.com" and parsed.scheme == "https":
        path = parsed.path.rstrip("/")
        match = re.fullmatch(r"/([^/]+)/([^/]+)/releases/tag/(.+)", path)
        if match:
            owner, repo, tag = match.groups()
            return f"https://github.com/{owner}/{repo}", unquote(tag)
        match = re.fullmatch(r"/([^/]+)/([^/]+)/(?:tree|commit)/([^/]+)", path)
        if match:
            owner, repo, ref = match.groups()
            return f"https://github.com/{owner}/{repo}", unquote(ref)
        match = re.fullmatch(r"/([^/]+)/([^/]+)/(?:releases(?:/latest)?|tags|commits(?:/.*)?)", path)
        if match:
            owner, repo = match.groups()
            return f"https://github.com/{owner}/{repo}", ""
    return source, ""


def is_activity_review_url(value):
    text = (value or "").strip()
    if not text:
        return False
    if text.lower().startswith("activity.wtf/review"):
        text = "https://" + text
    parsed = urlsplit(text)
    return (parsed.scheme in ("http", "https")
            and (parsed.hostname or "").lower() == "activity.wtf"
            and parsed.path.rstrip("/") == "/review")


_DISCRETE_GPU_RE = re.compile(
    r"\b(geforce|rtx|gtx|quadro|rx\s*[56789]\d{2,3}|arc\s+[ab]\d{3})\b"
    r"|\bradeon(?!\s*\(?tm\)?\s+graphics|\s+graphics)\b", re.I)
_VIRTUAL_GPU_RE = re.compile(
    r"\b(microsoft\s+basic|virtual|parsec|citrix|vnc|rdp|oculus|spacedesk|iddsample)\b", re.I)
# CPU model tokens after a CPU name; never swallow a following GPU vendor word.
_CPU_TAIL = r"(?:\s+(?!amd\b|nvidia\b|radeon\b|geforce\b|intel\b)[a-z0-9-]+){0,2}"
# CPU names, cross-vendor upscalers, driver DLLs and legal boilerplate say nothing about GPU support.
_GPU_NOISE_RES = tuple(re.compile(pattern, re.I) for pattern in (
    r"\bamd\s+(ryzen|epyc|threadripper|athlon)" + _CPU_TAIL,
    r"\bryzen\s+\d" + _CPU_TAIL,
    r"\bintel\s+(core|xeon|celeron|pentium|ultra)" + _CPU_TAIL,
    r"\bcore\s+(i[3579]|ultra)[ -]?[a-z0-9-]*",
    r"\b(amd|intel|nvidia)\s+(cpu|processor|machine|chipset|platform)\b",
    r"\b(amd64|x86\s?64)\b",
    r"\bamd\s+(fsr|fidelityfx|anti-lag)(\s*[\d.]+)?",
    r"\bnvidia\s+(dlss|reflex|streamline)(\s+(frame\s+gen\w*|super\s+resolution|ray\s+reconstruction|[\d.]+))?",
    r"\bintel\s+(xess|xefg)(\s*[\d.]+)?",
    r"\b(pnpm|pw)\s+intel\b|\bintel\.json\b|\bintelligence\b",
    r"\brdna\s*[0-9]\s*(?:/\s*gfx\w*|instructions?|architecture)?",
    r"[^.\n]*\btrademarks?\b[^.\n]*",
    r"\b(not\s+affiliated\s+with|endorsed\s+by)[^\n.]*",
))


def strip_gpu_noise(text):
    cleaned = re.sub(r"!?\[([^\]]*)\]\([^)]+\)", r"\1", text or "")
    cleaned = re.sub(r"<[^>]+>|[*_`~]+", " ", cleaned)
    cleaned = re.sub(r"[-_]+", " ", cleaned)
    for pattern in _GPU_NOISE_RES:
        cleaned = pattern.sub(" ", cleaned)
    return cleaned


def is_virtual_gpu_adapter(name):
    """True for remote/virtual display adapters that say nothing about the real GPU."""
    return bool(_VIRTUAL_GPU_RE.search(str(name or "")))


def detect_gpu_vendors(graphics_text):
    """Vendors of the PC's graphics adapters, discrete cards first, CPU graphics last."""
    adapters = [part.strip() for part in (graphics_text or "").split(",") if part.strip()][:32]
    real = [a for a in adapters if not is_virtual_gpu_adapter(a)] or adapters
    ordered = sorted(real, key=lambda a: 0 if _DISCRETE_GPU_RE.search(a) else 1)
    vendors = []
    for adapter in ordered:
        text = adapter.lower()
        if re.search(r"\b(nvidia|geforce|rtx|gtx|quadro)\b", text):
            vendor = "NVIDIA"
        elif re.search(r"\b(amd|radeon|rdna|rx\s*\d{3,4})\b", text):
            vendor = "AMD"
        elif re.search(r"\b(intel|arc\s+[ab]\d{3})\b", text):
            vendor = "Intel"
        else:
            continue
        if vendor not in vendors:
            vendors.append(vendor)
    assert all(v in GPU_VENDORS for v in vendors)
    return vendors


def infer_gpu_support(text):
    sample = strip_gpu_noise((text or "")[:MAX_README_BYTES]).lower()
    if not sample.strip():
        return "?"
    if re.search(r"\bamd[- ]only\b|\btested\s+only\s+on\s+(an\s+)?amd\b", sample):
        return "AMD"
    if re.search(r"\bnvidia[- ]only\b|\btested\s+only\s+on\s+(an\s+)?nvidia\b", sample):
        return "NVIDIA"
    if re.search(r"\bintel[- ]only\b|\btested\s+only\s+on\s+(an\s+)?intel\b", sample):
        return "Intel"
    has_amd = bool(re.search(r"\b(amd|radeon|rx\s*\d{3,4})\b", sample))
    has_nv = bool(re.search(r"\b(nvidia|geforce|quadro|rtx\s*\d{3,4}|gtx\s*\d{3,4}|cuda)\b", sample))
    has_intel = bool(re.search(
        r"\bintel\s+arc\b|\bintel\s+(?:uhd|iris|graphics)\b|\barc\s+[ab]\d{3}\b", sample))
    vendors = [name for name, found in (("NVIDIA", has_nv), ("AMD", has_amd), ("Intel", has_intel)) if found]
    return ", ".join(vendors) if vendors else "?"


def gpu_matches_filter(gpu_field, vendor, include_unknown=False):
    target = (vendor or "").strip().upper()
    if not target or target == "ALL":
        return True
    raw = (gpu_field or "").strip()
    if raw.lower() == "unavailable":
        return False
    if not raw or raw == "?":
        return bool(include_unknown)
    tokens = {part.strip().upper() for part in re.split(r"[,/]", raw) if part.strip()}
    return target in tokens


def fetch_activity_builds(timeout=10):
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")
    request = urllib.request.Request(
        ACTIVITY_BUILDS_API,
        headers={"User-Agent": "LUNA-Benchmark-Studio", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(MAX_REVIEW_BYTES + 1)
    if len(raw) > MAX_REVIEW_BYTES:
        raise ValueError("The actiVIty Builds response is too large.")
    return parse_activity_builds(json.loads(raw.decode("utf-8")))


def load_bundled_activity_builds():
    return parse_activity_builds(read_json(ACTIVITY_BUILD_SNAPSHOT, {"builds": []}))


def parse_activity_builds(payload):
    builds = payload.get("builds") if isinstance(payload, dict) else None
    if not isinstance(builds, list):
        raise ValueError("The actiVIty Builds response is missing its builds list.")
    entries = []
    for entry in builds[:MAX_REVIEW_REPOS]:
        if not isinstance(entry, dict):
            continue
        link = str(entry.get("repoUrl") or entry.get("releasesUrl") or "").strip()
        try:
            parsed = urlsplit(link)
            valid = (parsed.scheme == "https" and parsed.hostname and not parsed.username
                     and not re.search(r"[\s\\|]", link))
        except ValueError:
            valid = False
        source = ""
        if valid:
            path = parsed.path.rstrip("/").removesuffix("/releases")
            if ((parsed.hostname in ACTIVITY_GIT_HOSTS or path.endswith(".git"))
                    and re.fullmatch(r"(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*){2,}", path)
                    and parsed.netloc.lower() == parsed.hostname and not parsed.query):
                source = parsed._replace(path=path, fragment="").geturl()
        slug = str(entry.get("id") or "").strip()
        if not slug and source:
            slug = re.sub(r"[^a-z0-9-]+", "-", path.rsplit("/", 1)[-1].removesuffix(".git").lower())[:55]
        name = re.sub(r"[|\s]+", " ", str(entry.get("name") or slug)).strip()[:120]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,54}", slug) or not name:
            continue
        raw_vendors = entry.get("vendors")
        vendors = [v.strip().upper() for v in raw_vendors if isinstance(v, str)] if isinstance(raw_vendors, list) else []
        gpu = ", ".join(vendor for vendor in GPU_VENDORS if vendor.upper() in vendors) or "?"
        status = str(entry.get("status") or "").strip()
        if status not in ("Playable", "In-Game"):
            status = ""
        entries.append({"id": slug, "name": name, "source": source, "link": link if valid else "",
                        "gpu": gpu, "status": status})
    return entries


def catalog_source_key(source):
    return source.rstrip("/").removesuffix(".git").casefold()


# Builds Studio refuses to download, queue or run, keyed by source repository (any slug a kit gave it) and by catalog id.
UNSAFE_BUILDS = {
    "https://github.com/imtaneax/victory-rtx3050-4gb": (
        "VIctory-RTX3050-4gb is blocked: its shader precompile never finishes. A test run wrote about 1.6 TB of "
        "shader cache in 23 minutes and filled the disk. It stays blocked until its author fixes the precompile."),
}
UNSAFE_BUILD_IDS = {"victory-rtx3050-4gb": "https://github.com/imtaneax/victory-rtx3050-4gb"}


def unsafe_build_reason(slug="", source=""):
    if source and (reason := UNSAFE_BUILDS.get(catalog_source_key(str(source)))):
        return reason
    key = UNSAFE_BUILD_IDS.get(str(slug or "").strip().lower())
    return UNSAFE_BUILDS.get(key, "") if key else ""


def refuse_unsafe_builds(root, slugs, sources=None):
    listed = root and (Path(root) / "builds" / "catalog.txt").is_file()
    rows = {row[0].strip().lower(): row[2].strip() for row in catalog(Path(root))} if listed else {}
    for slug in slugs:
        slug = str(slug or "").strip()
        if not slug:
            continue
        source = (sources or {}).get(slug) or rows.get(slug.lower(), "")
        if reason := unsafe_build_reason(slug, source):
            raise ValueError(reason)


def merge_activity_catalog(root, entries, *, refresh_gpu=True):
    path = Path(root) / "builds" / "catalog.txt"
    raw = read_text(path)
    lines = raw.splitlines()
    sources = {}
    used = set()
    for index, line in enumerate(lines):
        row = line.split("|")
        if len(row) == 6 and not line.lstrip().startswith("#"):
            used.add(row[0].strip().lower())
            sources.setdefault(catalog_source_key(row[2].strip()), []).append(index)
    changed = False
    for entry in entries:
        source = entry["source"]
        if not source or unsafe_build_reason(entry["id"], source):
            continue
        key = catalog_source_key(source)
        if key in sources:
            if refresh_gpu and entry["gpu"] != "?":
                for index in sources[key]:
                    row = lines[index].split("|")
                    if row[4] != entry["gpu"]:
                        row[4] = entry["gpu"]
                        lines[index] = "|".join(row)
                        changed = True
            continue
        slug = entry["id"]
        base = slug
        version = 2
        while slug in used or (path.parent / slug).exists():
            slug = f"{base}-{version}"
            version += 1
        used.add(slug)
        sources[key] = [len(lines)]
        lines.append("|".join((slug, entry["name"], source, "", entry["gpu"], "auto")))
        changed = True
    if changed:
        atomic_text(path, "\n".join(lines) + "\n")
    return changed


def fetch_activity_builds_vendors(timeout=10):
    try:
        entries = fetch_activity_builds(timeout)
    except (OSError, UnicodeError, ValueError):
        return {}
    return {catalog_source_key(entry["source"]): entry["gpu"] for entry in entries
            if entry["source"] and entry["gpu"] != "?"}


def probe_github_readme_gpu(owner, repo, timeout=5):
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")
    owner_s, repo_s = (owner or "").strip(), (repo or "").strip()
    if (not owner_s or not repo_s or owner_s in (".", "..") or repo_s in (".", "..")
            or not GITHUB_SEGMENT_RE.fullmatch(owner_s) or not GITHUB_SEGMENT_RE.fullmatch(repo_s)):
        raise ValueError("Invalid GitHub repository name.")
    fallback = infer_gpu_support(f"{owner_s}/{repo_s}")
    url = f"https://raw.githubusercontent.com/{owner_s}/{repo_s}/HEAD/README.md"
    request = urllib.request.Request(url, headers={"User-Agent": "LUNA-Benchmark-Studio"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            readme = response.read(MAX_README_BYTES).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        return "Unavailable" if error.code == 404 else fallback
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError):
        return fallback
    return infer_gpu_support(f"{owner_s}/{repo_s}\n{readme}")


def _parse_review_repo(item, vendor_map):
    if isinstance(item, str):
        item = {"url": item}
    if not isinstance(item, dict):
        return None
    owner = str(item.get("owner") or "").strip()
    repo = str(item.get("repo") or "").strip()
    if not (owner and repo):
        link_text = str(item.get("url") or item.get("repoUrl") or item.get("html_url") or "").strip()
        link = re.fullmatch(r"(?:https?://github\.com/)?([^/\s]+)/([^/\s]+?)(?:\.git)?/?", link_text)
        owner, repo = link.groups() if link else ("", "")
    if (not owner or not repo or owner in (".", "..") or repo in (".", "..")
            or not GITHUB_SEGMENT_RE.fullmatch(owner) or not GITHUB_SEGMENT_RE.fullmatch(repo)):
        return None
    url = f"https://github.com/{owner}/{repo}"
    gpu = vendor_map.get(url.casefold()) or infer_gpu_support(f"{owner}/{repo}")
    return {
        "name": f"{owner}/{repo}",
        "owner": owner,
        "repo": repo,
        "url": url,
        "gpu": gpu,
        "position": item.get("position"),
        "opened_at": str(item.get("openedAt") or item.get("firstSeenAt") or ""),
    }


def validate_review_api_url(api_url):
    """Return a review API URL stripped, or raise ValueError if it is not a usable HTTPS URL.

    A pasted activity.wtf/review page link is normalised to its JSON API URL;
    no API is assumed when the user has not entered one.
    """
    text = (api_url or "").strip()
    if is_activity_review_url(text):
        return ACTIVITY_REVIEW_API
    parsed = urlsplit(text)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        raise ValueError("Enter an HTTPS review API URL.")
    return text


def fetch_activity_review(timeout=10, api_url=None):
    """Load a review list from an HTTPS JSON API the caller opted into: {"repos": [...]} or a bare array.

    Entries may be {"owner", "repo"}, {"url"} / {"repoUrl"}, or "owner/repo" strings.
    There is no default API: api_url is required, so nothing is fetched until the
    user enters a link (the activity.wtf list is only one possible API).
    """
    if timeout <= 0:
        raise ValueError("Timeout must be positive.")
    api_url = validate_review_api_url(api_url)
    request = urllib.request.Request(
        api_url,
        headers={"User-Agent": "LUNA-Benchmark-Studio", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_REVIEW_BYTES + 1)
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise RuntimeError(f"Could not load the review list: {error}") from error
    if len(raw) > MAX_REVIEW_BYTES:
        raise RuntimeError("The review list exceeded the size limit.")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError) as error:
        raise RuntimeError(f"Could not parse the review list: {error}") from error
    items = payload.get("repos") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise RuntimeError("Unexpected review list format; expected a repos array.")
    # Vendor tags from activity.wtf's scored builds only apply to its own review list.
    vendor_map = (fetch_activity_builds_vendors(timeout=min(timeout, 6))
                  if api_url == ACTIVITY_REVIEW_API else {})
    repos = []
    for item in items[:MAX_REVIEW_REPOS]:
        parsed = _parse_review_repo(item, vendor_map)
        if parsed:
            repos.append(parsed)
    assert isinstance(repos, list)
    synced = payload.get("syncedAt") if isinstance(payload, dict) else ""
    return {"synced_at": str(synced or ""), "repos": repos}


def normalize_sha256(value):
    text = (value or "").strip()
    if not text:
        return ""
    if not SHA256_RE.fullmatch(text):
        raise ValueError("Expected SHA-256 must be 64 hexadecimal characters.")
    return text.upper()


def file_sha256(path):
    target = Path(path)
    if not target.is_file():
        raise FileNotFoundError(f"File not found for SHA-256 hashing: {target}")
    size = target.stat().st_size
    max_chunks = (size // HASH_CHUNK_BYTES) + 2
    digest = hashlib.sha256()
    reached_eof = False
    with target.open("rb") as stream:
        for _ in range(max_chunks):
            chunk = stream.read(HASH_CHUNK_BYTES)
            if not chunk:
                reached_eof = True
                break
            digest.update(chunk)
    if not reached_eof:
        raise RuntimeError(f"File grew unexpectedly during hashing: {target}")
    result = digest.hexdigest().upper()
    assert len(result) == 64
    return result


def virustotal_hash_url(sha256):
    normalized = normalize_sha256(sha256)
    if not normalized:
        raise ValueError("Select an item with a computed SHA-256 first.")
    return f"https://www.virustotal.com/gui/file/{normalized.lower()}"


def activity_sha_manifest(root):
    setup_path = Path(root) / "scripts" / "setup.ps1"
    if not setup_path.is_file():
        return {"runtime_files": {}, "archives": {}, "presentmon": ""}
    text = read_text(setup_path)
    runtime_files = {}
    block = re.search(r"\$RuntimeFiles\s*=\s*\[ordered\]@\{(.*?)\}", text, re.S)
    if block:
        for rel, sha in re.findall(r"'([^']+)'\s*=\s*'([0-9A-Fa-f]{64})'", block.group(1)):
            runtime_files[rel] = sha.upper()
    presentmon = ""
    pm_block = re.search(r"\$PresentMon\s*=\s*@\{(.*?)\}", text, re.S)
    if pm_block:
        match = re.search(r"Sha\s*=\s*'([0-9A-Fa-f]{64})'", pm_block.group(1))
        if match:
            presentmon = match.group(1).upper()
    archives = {}
    for var in ("Streamline", "Agility", "Sdl"):
        var_block = re.search(rf"\${var}\s*=\s*@\{{\s*(.*?)\}}", text, re.S)
        if not var_block:
            continue
        sha_match = re.search(r"Sha\s*=\s*'([0-9A-Fa-f]{64})'", var_block.group(1))
        file_match = re.search(r"File\s*=\s*'([^']+)'", var_block.group(1))
        if sha_match and file_match:
            archives[file_match.group(1)] = sha_match.group(1).upper()
    return {"runtime_files": runtime_files, "archives": archives, "presentmon": presentmon}


def update_catalog_gpu(root, slug, gpu):
    clean = re.sub(r"[\r\n|]+", " ", (gpu or "")).strip()
    if not clean or clean == "?":
        return False
    path = Path(root) / "builds" / "catalog.txt"
    raw = read_text(path)
    lines = raw.splitlines(keepends=True)
    changed = False
    for index, line in enumerate(lines[:MAX_SCAN_ITEMS]):
        if line.lstrip().startswith("#"):
            continue
        row = line.rstrip("\r\n").split("|")
        if len(row) == 6 and row[0].strip() == slug and row[4].strip() != clean:
            row[4] = clean
            ending = line[len(line.rstrip("\r\n")):]
            lines[index] = "|".join(row) + ending
            changed = True
            break
    if changed:
        atomic_text(path, "".join(lines))
    return changed


def detect_local_source_gpu(work, slug):
    src_dir = Path(work) / f"{slug}-src"
    for filename in ("README.md", "readme.md"):
        readme = src_dir / filename
        if readme.is_file():
            try:
                with readme.open("rb") as stream:
                    text = stream.read(MAX_README_BYTES).decode("utf-8", errors="replace")
                return infer_gpu_support(f"{slug}\n{text}")
            except OSError:
                break
    return infer_gpu_support(slug)


def github_repository(source):
    url, _ = release_link(source)
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        return None
    path = parsed.path.rstrip("/").removesuffix(".git")
    match = re.fullmatch(r"/([a-zA-Z0-9][a-zA-Z0-9-]*)/([a-zA-Z0-9_.-]+)", path)
    if match and match[2] not in {".", ".."}:
        return f"{match[1]}/{match[2]}".lower()
    return None


def repository_visibility(source):
    repo = github_repository(source)
    if not repo:
        return "Unverified"
    choices = {"public": "Public", "private": "Private", "internal": "Internal"}
    gh = shutil.which("gh")
    if gh:
        env = native_environment({"GH_PROMPT_DISABLED": "1", "GH_DEBUG": ""})
        try:
            checked = subprocess.run([gh, "api", "--hostname", "github.com", f"repos/{repo}", "--jq", ".visibility"],
                                     env=env, capture_output=True, text=True, timeout=6, creationflags=HIDDEN)
        except (OSError, subprocess.TimeoutExpired):
            pass
        else:
            value = choices.get(checked.stdout.strip()) if checked.returncode == 0 else None
            if value:
                return value
    request = urllib.request.Request(
        f"https://api.github.com/repos/{repo}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "LUNA-Benchmark-Studio"},
    )
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            value = json.loads(response.read(256 * 1024)).get("visibility")
    except urllib.error.HTTPError as error:
        if error.code == 429 or (error.code == 403 and error.headers
                                 and error.headers.get("X-RateLimit-Remaining") == "0"):
            return "Rate limited"
        return "Not accessible" if error.code in (401, 403, 404, 451) else "Check failed"
    except (OSError, ValueError, AttributeError):
        return "Check failed"
    return choices.get(value, "Check failed") if isinstance(value, str) else "Check failed"


def add_catalog_source(project, source, ref="", display_name="", expected_sha="", gpu="?"):
    if not isinstance(project, dict) or not project.get("root"):
        raise ValueError("Invalid project configuration.")
    root = Path(project["root"])
    expected = normalize_sha256(expected_sha)
    gpu_val = re.sub(r"[\r\n|]+", " ", (gpu or "?")).strip() or "?"
    if is_activity_review_url(source):
        raise ValueError("Pick a repository from the review list instead.")
    source, ref = source_revision(source, ref)
    parsed = urlsplit(source)
    if (parsed.scheme != "https" or not parsed.hostname or not parsed.path.strip("/")
            or parsed.username or re.search(r"[|\s]", source)
            or re.search(r"[|\s]", ref) or ref.startswith("-") or "://" in ref):
        raise ValueError("Enter an HTTPS Git URL and an optional tag or commit.")
    rows = catalog(root)
    for name, _, url, version, *_ in rows:
        if url.rstrip("/").removesuffix(".git") == source.removesuffix(".git") and version == ref:
            if expected:
                project.setdefault("expected_sha256", {})[f"build:{name}"] = expected
            if gpu_val != "?":
                update_catalog_gpu(root, name, gpu_val)
            return name
    raw_label = re.sub(r"[\r\n|]+", " ", (display_name or "")).strip()
    label = raw_label or parsed.path.rsplit("/", 1)[-1].removesuffix(".git")
    base = re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-")[:55] or "build"
    used = {row[0].lower() for row in rows}
    name = ""
    for attempt in range(MAX_SLUG_ATTEMPTS):
        candidate = base if attempt == 0 else f"{base}-{uuid.uuid4().hex[:6]}"
        if candidate not in used and not (root / "builds" / candidate).exists():
            name = candidate
            break
    if not name:
        raise RuntimeError("Could not allocate a unique build ID.")
    file = root / "builds" / "catalog.txt"
    atomic_text(file, read_text(file).rstrip("\r\n") + f"\n{name}|{label}|{source}|{ref}|{gpu_val}|auto\n")
    if expected:
        project.setdefault("expected_sha256", {})[f"build:{name}"] = expected
    return name


def add_source(project):
    source, ref = source_revision(project["source"], project["ref"])
    name = add_catalog_source(project, source, ref)
    project.update(source=source, ref=ref)
    return name


def repair_release_revisions(root, selected):
    path = root / "builds" / "catalog.txt"
    raw = read_text(path)
    lines = raw.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        row = line.rstrip("\r\n").split("|")
        if len(row) != 6 or row[0].strip() not in selected:
            continue
        source, ref = source_revision(row[2], row[3])
        if (source, ref) != (row[2].strip(), row[3].strip()):
            row[2:4] = source, ref
            lines[index] = "|".join(row) + line[len(line.rstrip("\r\n")):]
    repaired = "".join(lines)
    if repaired != raw:
        atomic_text(path, repaired)


def configure_activity(project, game_required=True):
    work = validate_paths(project, game_required, check_game=game_required)
    if not work.drive or work.drive.startswith("\\\\"):
        raise ValueError("actiVIty Setup requires a local drive letter for its build folder.")
    root = Path(project["root"])
    pm = project["presentmon"]
    if pm and (not Path(pm).is_absolute() or not Path(pm).is_file()):
        raise ValueError("Pick an existing PresentMon executable.")
    if pm:
        pinned = normalize_sha256((project.get("expected_sha256") or {}).get("presentmon", ""))
        if not pinned:
            pinned = activity_sha_manifest(root).get("presentmon", "")
        if pinned and file_sha256(pm) != pinned:
            raise ValueError(
                "Picked PresentMon does not match the pinned Intel PresentMon SHA-256 "
                f"({pinned}). NVIDIA FrameView PresentMon exits silently and records no "
                "frames; pick the official Intel PresentMon build instead."
            )
    config = root / "config.ps1"
    updated = read_text(config)
    for key, value in {"GameExe": project["game"], "BuildsDir": str(work), "BenchPresentMon": pm}.items():
        # Single-quoted PowerShell strings are literal (no variable expansion) and avoid base64 AV heuristics.
        literal = "'" + value.replace("'", "''") + "'"
        assignment = f"${key} = {literal}"
        updated, count = re.subn(rf"(?m)^\${key}\s*=.*$", lambda _: assignment, updated, count=1)
        if not count:
            raise ValueError(f"config.ps1 is missing the {key} assignment.")
    atomic_text(config, updated, "utf-8-sig")
    return root, work


def build_executable(work, slug, info):
    return (work / f"{slug}-run" / info["runExe"] if info.get("runExe") else
            work / f"{slug}-src" / str(info.get("exe", "")))


def installed_build(work, slug):
    if not work or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug):
        return None
    try:
        info = read_json(work / "build-info" / f"{slug}.json", {})
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict) or not info.get("ready"):
        return None
    return info if build_executable(work, slug, info).is_file() else None


def detect_build_family(exe_path="", source="", name="", info=None):
    if isinstance(info, dict):
        family = str(info.get("family") or "").strip().lower()
        if family in ("victory", "larp"):
            return family
    text = " ".join([str(exe_path or ""), str(source or ""), str(name or "")]).lower()
    if re.search(r"victory|vertex|qfv|revive|vesper|hyphen|miranda|foxhound|leila|echidna", text):
        return "victory"
    if re.search(r"larp|mothercore|kaixabank|dagorhir|clancy|oreo|aura|xcl|funk|vodka|jaxe|darner|ocean", text):
        return "larp"
    return "larp"


def _normalize_env_prefixes(values):
    out = []
    def add(value):
        for part in str(value or "").split(","):
            norm = re.sub(r"[^A-Za-z0-9_]", "_", part.strip()).upper()
            if norm and norm not in out:
                out.append(norm)
    if isinstance(values, (list, tuple, set)):
        for value in values:
            add(value)
    else:
        add(values)
    return out


def detect_env_prefixes(exe_path="", source="", name="", info=None):
    if isinstance(info, dict):
        values = []
        if str(info.get("envPrefix") or "").strip():
            values.append(info.get("envPrefix"))
        prefixes = info.get("prefixes")
        if isinstance(prefixes, (list, tuple)):
            values.extend(prefixes)
        elif prefixes:
            values.append(prefixes)
        normalized = _normalize_env_prefixes(values)
        if normalized:
            return normalized
    leaf = Path(str(exe_path or name or "")).stem.upper()
    for prefix in ("MOTHERCORE", "CLANCY", "OREOMC", "OREO", "AURA", "XCL", "KAIXA", "VICTYX", "VICTORY"):
        if prefix.lower() in leaf.lower():
            return [prefix]
    text = " ".join([str(source or ""), str(exe_path or ""), str(name or "")]).lower()
    if re.search(r"victory|vertex|qfv|revive|vesper|hyphen|miranda|foxhound|leila|echidna", text):
        return ["VICTORY"]
    if "mothercore" in text:
        return ["MOTHERCORE"]
    if "clancy" in text:
        return ["CLANCY"]
    if "kaixabank" in text or "kaixa" in text:
        return ["KAIXABANK"]
    if "funk" in text:
        return ["FUNK_LARP"]
    return ["LARP"]


def detect_env_prefix(exe_path="", source="", name="", info=None):
    return detect_env_prefixes(exe_path, source=source, name=name, info=info)[0]

def detect_local_build_exe(path):
    target = Path(path).resolve()
    if target.is_file():
        return target
    if not target.is_dir():
        raise ValueError(f"Build path not found: {path}")
    candidates = [p for p in target.rglob("*.exe")
                  if p.is_file() and p.name.lower() not in LOCAL_BUILD_HELPER_EXES]
    if not candidates:
        raise ValueError("No executable was found in that build folder.")
    tokens = [token.lower() for token in re.split(r"[^A-Za-z0-9]+", target.name) if len(token) > 2]

    def score(item):
        name = item.stem.lower()
        top = 0 if item.parent == target else 1 if item.parent.name.endswith("-run") else 2
        named = 0 if any(token in name for token in tokens) else 1
        family = 0 if re.search(r"larp|victory|mothercore|funk|kaixa|clancy|oreo", name) else 1
        return (top, named, family, len(item.parts), str(item).lower())

    return sorted(candidates, key=score)[0]


def local_builds(project):
    items = project.get("local_builds")
    if not isinstance(items, list):
        items = []
        project["local_builds"] = items
    return items


def find_local_build(project, slug):
    for item in local_builds(project):
        if item.get("slug") == slug or item.get("id") == slug:
            return item
    return None


def register_local_build(project, path, *, name="", slug="", version="", commit="",
                         env_prefix="", family=""):
    exe = detect_local_build_exe(path)
    sha = file_sha256(exe)
    items = local_builds(project)
    for existing in items:
        if existing.get("sha256") == sha:
            old = existing.get("exe")
            if old and Path(old) != exe:
                existing.setdefault("previousPaths", []).append(old)
            existing.update(exe=str(exe), root=str(exe.parent), updated=datetime.now().isoformat(timespec="seconds"))
            if version:
                existing["version"] = version
            if commit:
                existing["commit"] = commit
            return existing["slug"]
    label = name.strip() if name else exe.stem
    base = slug or (re.sub(r"[^a-z0-9-]+", "-", label.lower()).strip("-")[:48] or "local-build")
    used = {item.get("slug") for item in items}
    root_dir = Path(project.get("root") or ".")
    if (root_dir / "builds" / "catalog.txt").is_file():
        used |= {row[0] for row in catalog(root_dir)}
    candidate = base
    for index in range(2, MAX_SLUG_ATTEMPTS):
        if candidate not in used:
            break
        candidate = f"{base}-{index}"
    info = {"slug": candidate, "id": candidate, "name": label, "exe": str(exe), "root": str(exe.parent),
            "sha256": sha, "version": version or commit or "", "commit": commit or version or "",
            "family": family or detect_build_family(str(exe), name=label),
            "envPrefix": env_prefix or detect_env_prefix(str(exe), name=label),
            "registered": datetime.now().isoformat(timespec="seconds"), "previousPaths": [], "paths": [str(exe)]}
    items.append(info)
    return candidate


def refresh_local_builds(project, search_paths=None):
    roots = []
    for value in [*(search_paths or []), project.get("build_dir", ""), str(Path(project.get("game", "") or ".").parent)]:
        if value:
            root = Path(value)
            if root.is_dir() and root not in roots:
                roots.append(root)
    updated = refresh_build_registry(project, roots)
    for item in local_builds(project):
        exe = Path(item.get("exe", ""))
        if exe.is_file():
            continue
        old_parent = exe.parent.parent if exe.parent.name.lower().endswith("-run") else exe.parent.parent
        candidates = [old_parent, *roots]
        found = None
        for root in candidates:
            if not root.is_dir():
                continue
            matches = [p for p in root.rglob(exe.name) if p.is_file()]
            for match in matches[:64]:
                try:
                    if file_sha256(match) == item.get("sha256"):
                        found = match
                        break
                except OSError:
                    continue
            if found:
                break
        if found:
            item.setdefault("previousPaths", []).append(str(exe))
            item.setdefault("paths", []).append(str(found))
            item["exe"], item["root"] = str(found), str(found.parent)
            item["updated"] = datetime.now().isoformat(timespec="seconds")
            updated += 1
    return updated


def refresh_build_registry(project, search_paths=None):
    registry = project.get("build_registry")
    if not isinstance(registry, dict) or not registry:
        return 0
    roots = []
    for value in [*(search_paths or []), project.get("build_dir", ""),
                  str(Path(project.get("game", "") or ".").parent)]:
        if value and Path(value).is_dir() and Path(value) not in roots:
            roots.append(Path(value))
    updated = 0
    for rec in registry.values():
        if not isinstance(rec, dict):
            continue
        exe = Path(rec.get("exe", ""))
        if exe.is_file():
            continue
        for root in roots:
            found = None
            for match in list(root.rglob(exe.name))[:64]:
                try:
                    if match.is_file() and (not rec.get("sha256") or file_sha256(match) == rec.get("sha256")):
                        found = match
                        break
                except OSError:
                    continue
            if found:
                rec["previousExe"] = str(exe)
                rec["exe"] = str(found)
                rec["updated"] = datetime.now().isoformat(timespec="seconds")
                updated += 1
                break
    return updated


def resolve_build(project, slug):
    item = find_local_build(project, slug)
    if item and Path(item.get("exe", "")).is_file():
        return {"slug": slug, "name": item.get("name") or slug, "exe": Path(item["exe"]),
                "root": Path(item.get("exe", "")).parent, "info": dict(item), "local": True}
    raw_work = (project.get("build_dir") or "").strip()
    work = Path(raw_work) if raw_work else None
    if work and work.is_absolute():
        info = installed_build(work, slug)
        if info:
            return {"slug": slug, "name": slug, "exe": build_executable(work, slug, info),
                    "root": build_executable(work, slug, info).parent, "info": info, "local": False}
    registry = project.get("build_registry") or {}
    rec = registry.get(slug) if isinstance(registry, dict) else None
    if isinstance(rec, dict) and Path(rec.get("exe", "")).is_file():
        exe = Path(rec["exe"])
        if not rec.get("sha256") or file_sha256(exe) == rec.get("sha256"):
            return {"slug": slug, "name": rec.get("name") or slug, "exe": exe, "root": exe.parent,
                    "info": dict(rec), "local": True}
    return None


def remember_installed_build(project, slug, work, info, exe=None):
    if not isinstance(project, dict):
        return
    exe = Path(exe) if exe else build_executable(Path(work), slug, info)
    registry = project.setdefault("build_registry", {})
    if not isinstance(registry, dict):
        registry = project["build_registry"] = {}
    rec = {"slug": slug, "name": slug, "exe": str(exe), "work": str(work),
           "version": info.get("version", ""), "commit": info.get("commit", ""),
           "family": info.get("family", ""), "envPrefix": info.get("envPrefix", ""),
           "updated": datetime.now().isoformat(timespec="seconds")}
    try:
        if exe.is_file():
            rec["sha256"] = file_sha256(exe)
    except OSError:
        pass
    registry[slug] = rec


def record_build_sha(work, slug, expected_sha=""):
    if not work or not slug:
        raise ValueError("Build folder and slug are required for SHA verification.")
    work = Path(work)
    info_path = work / "build-info" / f"{slug}.json"
    info = read_json(info_path, {})
    if not isinstance(info, dict) or not info.get("ready"):
        raise RuntimeError("Build metadata could not be read for SHA verification.")
    exe_path = build_executable(work, slug, info)
    if not exe_path.is_file():
        raise RuntimeError("Compiled build executable could not be found for SHA verification.")
    actual = file_sha256(exe_path)
    assert len(actual) == 64
    expected = normalize_sha256(expected_sha)
    if expected and actual != expected:
        raise RuntimeError(f"SHA-256 mismatch for {slug}: expected {expected}, got {actual}.")
    info["exeSha256"] = actual
    info["exeSha256RecordedAt"] = datetime.now().isoformat(timespec="seconds")
    write_json(info_path, info)
    return actual


def managed_build_paths(root, work, row):
    slug = row[0]
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug) or Path(slug).is_reserved():
        raise ValueError("This catalog entry has an unsupported build ID.")
    paths = [(work, Path(f"{slug}-src")), (work, Path(f"{slug}-run")),
             (work, Path("build-info") / f"{slug}.json")]
    if row[-1] == "auto":
        paths.extend((root, Path("builds") / slug / script) for script in ("play.ps1", "prep.ps1"))
    for base, relative in paths:
        base = base.resolve()
        path = base / relative
        if path.resolve() != path:
            raise ValueError(f"The managed build path is redirected: {path}")
        yield path


def _retry_fs(operation, *args, attempts=6, delay=0.4):
    for attempt in range(attempts):
        try:
            return operation(*args)
        except PermissionError:
            if attempt == attempts - 1:
                raise RuntimeError("Could not move or delete build files because another process is using them. "
                                   "Close any running build executable and try again.")
            time.sleep(delay * (attempt + 1))


def remove_path(path):
    if path.is_dir() and not path.is_symlink():
        def clear_readonly(operation, name, _error):
            if Path(name).is_symlink():
                raise OSError(f"Unable to remove {name}")
            os.chmod(name, stat.S_IWRITE)
            operation(name)
        _retry_fs(lambda: shutil.rmtree(path, onerror=clear_readonly))
    else:
        _retry_fs(lambda: path.unlink(missing_ok=True))


@contextmanager
def replace_build_files(paths, *, keep_new):
    """Park each managed path on its own volume so a failed update can restore it."""
    token = uuid.uuid4().hex[:8]
    moved = {}
    started = False
    try:
        for path in paths:
            if path.exists():
                backup = path.with_name(f".luna-{token}-{path.name}")
                _retry_fs(path.rename, backup)
                moved[path] = backup
        started = True
        yield
    except BaseException:
        failed = []
        if started and keep_new:
            for path in paths:
                if path.exists():
                    failed.append(_retry_fs(path.rename, path.with_name(f".luna-{token}-failed-{path.name}")))
        for path, backup in moved.items():
            _retry_fs(backup.rename, path)
        for path in failed:
            remove_path(path)
        raise
    else:
        for backup in moved.values():
            remove_path(backup)


def write_queue_entry(root, slug, new_line=""):
    path = root / "queue.txt"
    lines = read_text(path).splitlines()
    original = next((index for index, line in enumerate(lines) if line.split("|")[0].strip() == slug), len(lines))
    if new_line and original < len(lines):
        fields, prior = new_line.split("|"), lines[original].split("|")
        if len(fields) >= 6 and len(prior) >= 6:
            fields[4:6] = prior[4:6]
            new_line = "|".join(fields)
    lines = [line for line in lines if line.split("|")[0].strip() != slug]
    if new_line:
        lines.insert(original, new_line)
    atomic_text(path, "\n".join(lines) + "\n")


def add_libdeflate_retry(source):
    signature = 'function Invoke-Cargo([string]$src, [string]$pkg, [string]$blog, [bool]$locked)'
    anchor = "# 1. This PC"
    if signature not in source or anchor not in source:
        return source
    source = source.replace(signature, signature.replace("Invoke-Cargo", "Invoke-KitCargo"), 1)
    # MSVC 14.44 can expose stdatomic.h to this crate in its default C mode.
    # Apply C11 only to a failed Rust build with the specific native compiler error.
    retry = r"""
function Invoke-Cargo([string]$src, [string]$pkg, [string]$blog, [bool]$locked) {
    $exitCode = Invoke-KitCargo $src $pkg $blog $locked
    if ($exitCode -eq 0 -or -not (Test-Path -LiteralPath $blog)) { return $exitCode }
    if (-not (Select-String -LiteralPath $blog -Pattern 'failed to run custom build command for .*libdeflate-sys' -Quiet)) {
        return $exitCode
    }
    if (-not (Select-String -LiteralPath $blog -Pattern 'fatal error C1189:.*C atomics require C11 or later' -Quiet)) {
        return $exitCode
    }
    $variable = 'CFLAGS_x86_64-pc-windows-msvc'
    $previous = [Environment]::GetEnvironmentVariable($variable)
    if ($previous -match '(?:^|\s)[-/]std:c(?:11|17|latest)(?:\s|$)') { return $exitCode }
    Copy-Item -LiteralPath $blog -Destination "$blog.before-c11" -Force
    Write-Host '       Retrying libdeflate-sys with MSVC C11 mode...'
    try {
        [Environment]::SetEnvironmentVariable($variable, "$previous /std:c11".Trim())
        return (Invoke-KitCargo $src $pkg $blog $locked)
    } finally {
        [Environment]::SetEnvironmentVariable($variable, $previous)
    }
}
"""
    return source.replace(anchor, retry + "\n" + anchor, 1)


def add_resilient_network(source):
    # Make runtime downloads resumable/retried (handles dropped 276 MB downloads and HTTP 429/5xx)
    # and make git fetches retry transient errors and fall back when shallow SHA fetch is unsupported.
    anchor = "# 1. This PC"
    if anchor not in source:
        return source
    has_get_verified = "function Get-Verified([string]$url, [string]$file, [string]$sha, [string]$what)" in source
    has_get_source = "function Get-Source($b)" in source
    if has_get_verified:
        source = source.replace(
            "function Get-Verified([string]$url, [string]$file, [string]$sha, [string]$what)",
            "function Get-KitVerified([string]$url, [string]$file, [string]$sha, [string]$what)",
            1,
        )
    if has_get_source:
        source = source.replace("function Get-Source($b)", "function Get-KitSource($b)", 1)
    helpers = []
    if has_get_verified:
        helpers.append(r"""
function Invoke-ResilientDownload([string]$url, [string]$part) {
    $curl = Join-Path $env:SystemRoot 'System32\curl.exe'
    $ua = 'LUNA-Benchmark-Studio/""" + APP_VERSION + r"""'
    if (Test-Path -LiteralPath $curl) {
        for ($try = 1; $try -le 2; $try++) {
            $args = @('-fsSL', '--retry', '5', '--retry-delay', '3', '--retry-max-time', '180',
                      '--connect-timeout', '30', '-A', $ua)
            if ($try -eq 1 -and (Test-Path -LiteralPath $part)) { $args += @('--continue-at', '-') }
            elseif (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
            $args += @('-o', $part, $url)
            # PS 5.1 turns native-command stderr into a terminating error under Stop; curl errors must not abort the retry loop.
            $prevEap = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                & $curl @args 2>$null
            } finally {
                $ErrorActionPreference = $prevEap
            }
            if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $part)) { return }
        }
    }
    $lastErr = $null
    for ($attempt = 1; $attempt -le 4; $attempt++) {
        try {
            if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue }
            Invoke-WebRequest -UseBasicParsing -Headers @{ 'User-Agent' = $ua } -Uri $url -OutFile $part
            return
        } catch {
            $lastErr = $_.Exception.Message
            if ($attempt -lt 4) {
                $wait = [int]([math]::Pow(2, $attempt) * 2)
                if ($lastErr -match '429|Too Many Requests|rate limit') {
                    Warn "Rate-limited downloading $url; waiting ${wait}s before retry ($attempt/4)..."
                } else {
                    Warn "Download interrupted; retrying in ${wait}s ($attempt/4)..."
                }
                Start-Sleep -Seconds $wait
            }
        }
    }
    Fail "The download failed: $url`n       $lastErr`n       Check your internet connection or try again later if rate-limited."
}

function Get-Verified([string]$url, [string]$file, [string]$sha, [string]$what) {
    if (Test-Hash $file $sha) { Ok "$what (already downloaded)"; return }
    Info "Downloading $what ..."
    $part = "$file.part"
    $hadPart = Test-Path -LiteralPath $part
    Invoke-ResilientDownload $url $part
    $h = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash
    if ($h -ne $sha -and $hadPart) {
        Warn "Resumed partial download did not match expected checksum; re-downloading cleanly..."
        Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        Invoke-ResilientDownload $url $part
        $h = (Get-FileHash -LiteralPath $part -Algorithm SHA256).Hash
    }
    if ($h -ne $sha) {
        Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
        Fail "The file from $url is not the expected one (its SHA-256 is $h). Nothing from it was used. Tell the actiVIty team."
    }
    Move-Item -LiteralPath $part -Destination $file -Force
    Ok $what
}
""")
    if has_get_source:
        helpers.append(r"""
function Invoke-GitRetry([string[]]$argv, [string]$glog, [int]$maxAttempts = 3) {
    $rc = 1
    for ($attempt = 1; $attempt -le $maxAttempts; $attempt++) {
        $rc = Invoke-Quiet $git $argv $glog
        if ($rc -eq 0) { return 0 }
        $err = if (Test-Path -LiteralPath "$glog.err") { Get-Content -LiteralPath "$glog.err" -Raw -ErrorAction SilentlyContinue } else { '' }
        if ($err -match 'DMCA|Repository not found|Authentication failed|403') { return $rc }
        if ($attempt -lt $maxAttempts) {
            $wait = $attempt * 3
            if ($err -match '429|rate limit|Too Many Requests') {
                Warn "Git host rate-limited request; waiting ${wait}s before retry ($attempt/$maxAttempts)..."
            } else {
                Warn "Git network step failed; retrying in ${wait}s ($attempt/$maxAttempts)..."
            }
            Start-Sleep -Seconds $wait
        }
    }
    return $rc
}

function Get-Source($b) {
    $src = Join-Path $BuildsDir "$($b.Name)-src"
    $glog = Join-Path $BuildsDir "logs\git-$($b.Name).log"
    $ref = $b.Version
    $gitUrl = if ($b.Url -match '\.git$') { $b.Url } else { "$($b.Url).git" }
    if (-not $ref) {
        $rc = Invoke-GitRetry @('ls-remote', '--tags', '--refs', '--sort=-v:refname', $gitUrl) $glog
        if ($rc -ne 0) { throw "its git page could not be reached ($($b.Url))." }
        $first = Get-Content $glog | Select-Object -First 1
        $ref = if ($first -match 'refs/tags/(.+)$') { $Matches[1] } else { 'HEAD' }
    }
    $marker = Join-Path $src '.git\bench-ref'
    if ($ref -ne 'HEAD' -and (Test-Path $marker) -and ((Get-Content $marker -Raw).Trim() -eq "$($b.Url) $ref")) {
        return @{ Ref = $ref; Commit = (& $git -C $src rev-parse HEAD).Trim() }
    }
    if (-not (Test-Path (Join-Path $src '.git'))) {
        if (Test-Path $src) {
            Warn "Removing incomplete source folder $src ..."
            Remove-Item -LiteralPath $src -Recurse -Force
        }
        $null = Invoke-Quiet $git @('init', '--quiet', "`"$src`"") $glog
    }
    $null = Invoke-Quiet $git @('-C', "`"$src`"", 'remote', 'remove', 'origin') $glog
    $null = Invoke-Quiet $git @('-C', "`"$src`"", 'remote', 'add', 'origin', $gitUrl) $glog
    Info "downloading $ref from $($b.Url) ..."
    $checkoutTarget = 'FETCH_HEAD'
    $rc = Invoke-GitRetry @('-C', "`"$src`"", 'fetch', '--quiet', '--depth', '1', 'origin', $ref) $glog
    if ($rc -ne 0) {
        Warn "Shallow fetch of $ref failed; trying full repository fetch..."
        $rc = Invoke-GitRetry @('-C', "`"$src`"", 'fetch', '--quiet', '--tags', 'origin') $glog
        if ($rc -ne 0) { throw "git could not download version $ref from $($b.Url) (details in $glog.err)." }
        $checkoutTarget = if ($ref -eq 'HEAD') { 'origin/HEAD' } else { $ref }
    }
    $rc = Invoke-Quiet $git @('-C', "`"$src`"", '-c', 'advice.detachedHead=false', 'checkout', '--quiet', '--force', '--detach', $checkoutTarget) $glog
    if ($rc -ne 0) { throw "git could not check out $ref (details in $glog.err)." }
    $commit = (& $git -C $src rev-parse HEAD).Trim()
    if ($ref -match '^[0-9a-f]{40}$' -and $commit -ne $ref) { throw "it came out as $commit instead of $ref." }
    Set-Content $marker "$($b.Url) $ref" -Encoding ascii
    @{ Ref = $ref; Commit = $commit }
}
""")
    if not helpers:
        return source
    return source.replace(anchor, "\n".join(helpers) + "\n" + anchor, 1)


NESTED_ENGINE_BUILD = r"""
        # Benchmark Studio: a VIctory front end that ships its own larp engine (ReVIve) starts that
        # engine from larp\target\release and falls back to the legacy engine without it.
        if ((Test-Path -LiteralPath (Join-Path $src 'larp\Cargo.toml')) -and (Test-Path -LiteralPath (Join-Path $src 'larp\apps\larp\Cargo.toml'))) {
            $elog = Join-Path $BuildsDir "logs\build-$($b.Name)-engine.log"
            $esrc = Join-Path $src 'larp'
            Info 'it ships its own engine in larp\: compiling that too ...'
            # The game runs inside the engine, so the mod hook goes there as well. The front end starts the
            # engine with its own environment, so the engine reads the same {P}_MOD the bench sets.
            $ehook = Add-ViperLink $esrc 'larp' $prefixes[0]
            if ($ehook.Added) { Ok "engine mod hook: $(if ($ehook.Why) { $ehook.Why } else { 'added' })" }
            else { Warn "engine mod hook: not added, $($ehook.Why)" }
            $erc = Invoke-Cargo $esrc 'larp' $elog $true
            if ($erc -ne 0 -and (Select-String -LiteralPath $elog -Pattern 'lock file|--locked' -SimpleMatch -Quiet)) { $erc = Invoke-Cargo $esrc 'larp' $elog $false }
            if ($erc -ne 0 -and $ehook.Saved.Count) {
                Warn 'its engine did not compile with the mod hook: compiling it as published'
                Undo-ViperLink $ehook
                $erc = Invoke-Cargo $esrc 'larp' $elog $true
                if ($erc -ne 0 -and (Select-String -LiteralPath $elog -Pattern 'lock file|--locked' -SimpleMatch -Quiet)) { $erc = Invoke-Cargo $esrc 'larp' $elog $false }
            }
            if ($erc -ne 0) {
                Get-Content -LiteralPath $elog -Tail 15 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host "       $_" -ForegroundColor DarkGray }
                throw "its engine in larp\ didn't compile. The full output is in ${elog}."
            }
            Ok 'compiled its engine in larp\target\release'
        }
"""


def add_nested_engine_build(source):
    anchor = '        Ok "compiled: $built"\n'
    normalized = source.replace("\r\n", "\n")
    if normalized.count(anchor) != 1 or "larp\\apps\\larp\\Cargo.toml" in normalized:
        return source
    return normalized.replace(anchor, anchor + NESTED_ENGINE_BUILD.lstrip("\n"), 1)


def studio_setup_script(source):
    # Reuse the kit's tooling, downloads and launchers while taking selections and output from Studio.
    selection = r"""
# Selection supplied by Benchmark Studio
$chosen = @(Read-Catalog | Where-Object { $_.Name -eq $env:LUNA_BUILD_ID })
if ($chosen.Count -ne 1) { Fail 'The selected catalog build could not be resolved.' }
if ($env:LUNA_BUILD_REF) { $chosen[0].Version = $env:LUNA_BUILD_REF }

"""
    source, count = re.subn(r"(?ms)^# 5\. Pick the builds\b.*?(?=^# 6\. Runtime files\b)",
                            lambda _: selection, source, count=1)
    source, game_step = re.subn(r"(?ms)^# 2\. The game\b.*?(?=^# 3\. Work folder\b)", "", source, count=1)
    target = "Set-Content (Join-Path $Kit 'queue.txt')"
    prompt = "function Read-Line([string]$p)"
    if count != 1 or game_step != 1 or source.count(target) != 1 or source.count(prompt) != 1:
        raise ValueError("This actiVIty setup script does not support Studio's download controls.")
    source = source.replace(target, "Set-Content -LiteralPath $env:LUNA_BUILD_QUEUE")
    source = re.sub(
        r"(?m)^function Read-Line\([^\n]*\n",
        lambda _: (
            'function Read-Line([string]$p) { '
            r'if ($p -match "Continue anyway\?") { return "y" }; '
            'throw "Setup needs attention: $p. Review the prerequisite above and retry." }\n'
        ),
        source,
        count=1,
    )
    # The original banner's next steps apply to its interactive menu.
    source = source.split("Write-Host '  Next:'", 1)[0]
    source = re.sub(r"(?m)^([ \t]*)(\$rc = Invoke-Cargo\b)", r"\1Write-Host 'Compiling build'\n\1\2",
                    source, count=1)
    source = add_nested_engine_build(source)
    source = add_resilient_network(add_libdeflate_retry(source))
    return "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n" + source


def activity_kit_is_victory_only(root):
    try:
        setup = read_text(Path(root) / "scripts" / "setup.ps1")
    except FileNotFoundError:
        return False
    return "it benches victory-family builds only" in setup.casefold()


def activity_build_needs_larp(row, info=None):
    family = (info or {}).get("family", "")
    if family in ("larp", "victory"):
        return family == "larp"
    return activity_build_requires_native_link(row)


def activity_build_requires_native_link(row):
    return (github_repository(row[2]) or "").casefold() == "dagorhir-larpiest/dagorhir"


def activity_runner_entry(slug):
    return f"{slug}|builds/{slug}/runner.json|{slug}||1|2400|BENCH_DATA_DIR|none"


def write_activity_build_runner(root, work, row, info):
    slug = row[0]
    destination = root / "builds" / slug / "runner.json"
    existing = read_json(destination, {}) or {}
    if existing and not (existing.get("_studioFamily") or existing.get("generatedFrom")):
        return
    runner = read_json(root / "builds" / "_template" / "runner.json")
    if not isinstance(runner, dict):
        raise ValueError("The imported kit is missing its runner template.")
    family = info.get("family", "victory")
    exe = build_executable(work, slug, info)
    source = work / f"{slug}-src"
    prefixes = info.get("prefixes") or [info.get("envPrefix") or family.upper()]
    if isinstance(prefixes, str):
        prefixes = [prefixes]
    prefixes = [prefix for prefix in prefixes if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", prefix)]
    link = "build" if info.get("viperLink") is True else "copy"
    runner.update(name=slug, display=row[1], exe=str(exe), workDir=str(exe.parent if family == "larp" else source),
                  sourceDir=str(source) if source.is_dir() else "", family=family,
                  prefixes=prefixes or [family.upper()], link=link,
                  boot="keys", keepAlive="keys", requires=[], _studioFamily=family)
    prep = (info.get("prep") or "").split()
    runner["prep"] = [f"{command} {{game}}" if command != "warm" else command for command in prep]
    if family == "larp":
        runner["args"] = ["run", '"{gamePath}"', "--execute", "--console", "{console}", "--", "-skipToIIS"]
    rt = re.fullmatch(r"env:([A-Z0-9_]+)=([^/]*)/.*", info.get("rayTracing") or "")
    if rt:
        runner.setdefault("env", {})[rt[1]] = rt[2]
    runner.pop("generatedFrom", None)
    destination.parent.mkdir(parents=True, exist_ok=True)
    write_json(destination, runner)


def stage_activity_build_setup(project, root, temporary):
    stage = temporary / "multi-family-setup"
    # A retry stages again into the same temporary folder.
    shutil.rmtree(stage, ignore_errors=True)
    with zipfile.ZipFile(BUNDLE) as bundle:
        fair_files = [name.removeprefix("activity-bench-kit/") for name in bundle.namelist()
                      if name.startswith("activity-bench-kit/fair/") and not name.endswith("/")]
        for name in ("scripts/setup.ps1", "config.ps1", *fair_files):
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(bundle.read(f"activity-bench-kit/{name}"))
    (stage / "builds").mkdir()
    shutil.copyfile(root / "builds" / "catalog.txt", stage / "builds" / "catalog.txt")
    for name in ("scripts/viper-link.ps1", "scripts/viper-link/viper_link.rs"):
        hook = root / name
        if not hook.is_file():
            break
        (stage / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(hook, stage / name)
    presentmon = root / "tools" / "PresentMon.exe"
    if presentmon.is_file():
        (stage / "tools").mkdir()
        shutil.copyfile(presentmon, stage / "tools" / "PresentMon.exe")
    configure_activity({**project, "root": str(stage)}, game_required=False)
    return stage


def studio_viper_build_setup(source):
    """Use the imported kit's mod hook when building through the bundled setup."""
    compile_marker = "        # Compile."
    failure_marker = "        if ($rc -ne 0 -or -not (Test-Path $built)) {"
    output_marker = '        Ok "compiled: $built"'
    metadata_marker = "            launcher = $b.Launcher; prep ="
    if any(source.count(marker) != 1 for marker in (compile_marker, failure_marker, output_marker, metadata_marker)):
        raise ValueError("Studio could not attach the kit's native mod hook to this setup script.")
    source = source.replace(compile_marker, r'''        . (Join-Path $Kit 'scripts\viper-link.ps1')
        $hook = Add-ViperLink $src $pk.Package $prefixes[0]
        if ($hook.Added) { Ok "kit mod hook: $($hook.Why)" }
        elseif ($env:LUNA_REQUIRE_VIPER) { throw "The kit could not add the required mod hook: $($hook.Why)" }
        else { Warn "kit mod hook unavailable: $($hook.Why)" }
''' + compile_marker)
    source = source.replace(failure_marker, r'''        if ($rc -ne 0 -and $hook.Added -and $hook.Saved.Count -and -not $env:LUNA_REQUIRE_VIPER) {
            Warn 'The mod hook did not compile. Restoring the upstream source before retrying.'
            Undo-ViperLink $hook
            $hook.Added = $false
            $rc = Invoke-Cargo $src $pk.Package $blog $true
        }
''' + failure_marker)
    source = source.replace(output_marker, r'''        $viperLink = $hook.Added -and [Text.Encoding]::ASCII.GetString(
            [IO.File]::ReadAllBytes($built)).Contains("$($prefixes[0])_VIPER_PATCH")
        if ($env:LUNA_REQUIRE_VIPER -and -not $viperLink) { throw "The compiled build does not expose the required kit mod hook." }
''' + output_marker)
    return source.replace(metadata_marker, "            viperLink = $viperLink\n" + metadata_marker)


BUILD_SIDECAR_FOLDERS = ("shader-replace",)
BLAKE3_INTRINSICS_ENV = {"CARGO_FEATURE_PREFER_INTRINSICS": "1"}


# Upstream data files that some forks leave out of their repositories. Restored from another
# installed build only when the build log names the file and the donor matches this SHA-256.
SHARED_SOURCE_FILES = {
    "crates/larp-formats/src/bcpack-tables.bin":
        "1f1d4760419202bb5672f0c428ce51e456b5d08fbaec8f371d043fd94e01c36b",
}


def _build_log_text(work, slug):
    text = []
    for name in (f"build-{slug}.log", f"build-{slug}-engine.log"):
        try:
            text.append((Path(work) / "logs" / name).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    return "\n".join(text)


def build_hit_masm_line_limit(work, slug):
    return "A1009" in _build_log_text(work, slug)


def _github_get(url, timeout=30, limit=None):
    request = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "LUNA-Benchmark-Studio"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read(limit) if limit else response.read()


def source_has_rust_program(source):
    source = Path(source)
    return (source / "Cargo.toml").is_file() or any(source.glob("apps/*/Cargo.toml"))


def restore_release_source(work, slug, row, fetch=_github_get):
    """Use a release's checksummed source zip when the repository itself holds no Rust source.

    Some projects (Project Luna) keep notes and patches in the repository and attach their
    complete source to each release as <name>-source.zip, listed in SHA256SUMS.txt. The zip is
    unpacked over the git checkout so Setup builds it; nothing is used unless its SHA-256 matches."""
    source = Path(work) / f"{slug}-src"
    repo = github_repository(row[2])
    if not repo or not (source / ".git").is_dir() or source_has_rust_program(source):
        return ""
    release = json.loads(fetch(f"https://api.github.com/repos/{repo}/releases/latest", limit=1024 * 1024))
    assets = {a.get("name"): a.get("browser_download_url") for a in release.get("assets", [])
              if isinstance(a, dict)}
    zips = [name for name in assets if isinstance(name, str) and name.endswith("-source.zip")]
    if len(zips) != 1 or "SHA256SUMS.txt" not in assets:
        return ""
    name = zips[0]
    sums = fetch(assets["SHA256SUMS.txt"], limit=64 * 1024).decode("utf-8", "replace")
    expected = next((line.split()[0].lower() for line in sums.splitlines()
                     if len(line.split()) == 2 and line.split()[1].lstrip("*") == name), "")
    data = fetch(assets[name], timeout=120)
    if not re.fullmatch(r"[0-9a-f]{64}", expected) or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"{name} from {repo}'s release does not match its SHA256SUMS.txt.")
    base = source.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [info.filename for info in archive.infolist() if not info.is_dir()]
        tops = {n.split("/", 1)[0] for n in names}
        strip = (tops.pop() + "/") if len(tops) == 1 and all("/" in n for n in names) else ""
        for info in archive.infolist():
            rel = info.filename[len(strip):] if info.filename.startswith(strip) else info.filename
            if info.is_dir() or not rel or rel.split("/", 1)[0] == ".git":
                continue
            dest = (base / rel).resolve()
            if base not in dest.parents:
                raise ValueError(f"{name} contains an unsafe path: {info.filename}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(archive.read(info))
    if not source_has_rust_program(source):
        raise ValueError(f"{name} from {repo}'s release has no Rust program either.")
    return f"{release.get('tag_name', 'latest')}/{name}"


def restore_shared_source_files(work, slug):
    """Copy upstream data files a fork's repository is missing, verified by SHA-256."""
    work = Path(work)
    text = _build_log_text(work, slug).replace("\\", "/")
    source = work / f"{slug}-src"
    restored = []
    for rel, sha in SHARED_SOURCE_FILES.items():
        dest = source / rel
        if f"couldn't read `{rel}`" not in text or dest.exists():
            continue
        for donor_root in sorted(work.glob("*-src")):
            donor = donor_root / rel
            if donor_root == source or not donor.is_file():
                continue
            if hashlib.sha256(donor.read_bytes()).hexdigest() == sha:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(donor, dest)
                restored.append(rel)
                break
    return restored


def link_build_sidecars(work, slug, info):
    """Expose folders a build compiles under target/ next to its executable.

    Some builds (JAXE) compile replacement shaders into target/<name> but look for
    them beside the executable at runtime. Link them with a junction so the build
    starts from Studio's layout without copying the files."""
    exe = build_executable(work, slug, info or {})
    target = work / f"{slug}-src" / "target"
    linked = []
    if not exe.name or not target.is_dir():
        return linked
    for name in BUILD_SIDECAR_FOLDERS:
        source, dest = target / name, exe.parent / name
        if not source.is_dir() or dest.exists() or os.path.lexists(dest):
            continue
        try:
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(source), str(dest))
            else:
                dest.symlink_to(source, target_is_directory=True)
        except OSError:
            shutil.copytree(source, dest)
        linked.append(name)
    return linked


AGILITY_PACKAGE = "microsoft.direct3d.d3d12"
AGILITY_FILES = ("D3D12Core.dll", "d3d12SDKLayers.dll")


def pe_file_version(path):
    """(major, minor, build, revision) from a PE file's VS_FIXEDFILEINFO, or None."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    at = data.find(b"\xbd\x04\xef\xfe")
    if at < 0 or len(data) < at + 16:
        return None
    ms = int.from_bytes(data[at + 8:at + 12], "little")
    ls = int.from_bytes(data[at + 12:at + 16], "little")
    return ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF


def declared_agility_version(tree, skip=()):
    """The D3D12SDKVersion a Rust program exports, from its source, or None."""
    tree = Path(tree)
    pattern = re.compile(r"\bD3D12SDKVersion\s*:\s*u32\s*=\s*(\d+)")
    for path in tree.rglob("*.rs"):
        parts = path.relative_to(tree).parts
        if "target" in parts or (parts and parts[0] in skip):
            continue
        try:
            match = pattern.search(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if match:
            return int(match[1])
    return None


def fetch_agility_runtime(work, minor, fetch=_github_get):
    """Microsoft's Agility SDK runtime 1.<minor>.x from nuget.org, checked against NuGet's catalog hash."""
    import base64
    index = json.loads(fetch(f"https://api.nuget.org/v3-flatcontainer/{AGILITY_PACKAGE}/index.json", limit=1024 * 1024))
    versions = [v for v in index.get("versions", []) if re.fullmatch(rf"1\.{minor}\.\d+", v)]
    if not versions:
        raise ValueError(f"nuget.org has no Agility SDK 1.{minor}.x.")
    version = max(versions, key=lambda v: int(v.rsplit(".", 1)[1]))
    cache = Path(work) / "runtimes" / f"D3D12-{version}"
    if all((cache / name).is_file() for name in AGILITY_FILES):
        return cache, version
    leaf = json.loads(fetch(f"https://api.nuget.org/v3/registration5-semver1/{AGILITY_PACKAGE}/{version}.json",
                            limit=1024 * 1024))
    entry = json.loads(fetch(leaf["catalogEntry"], limit=4 * 1024 * 1024))
    if entry.get("packageHashAlgorithm", "").upper() != "SHA512":
        raise ValueError("NuGet's catalog gave no SHA-512 for the Agility SDK package.")
    package = fetch(f"https://api.nuget.org/v3-flatcontainer/{AGILITY_PACKAGE}/{version}/{AGILITY_PACKAGE}.{version}.nupkg",
                    timeout=120)
    if base64.b64encode(hashlib.sha512(package).digest()).decode() != entry.get("packageHash"):
        raise ValueError(f"The Agility SDK {version} package does not match NuGet's catalog hash.")
    cache.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        for name in AGILITY_FILES:
            (cache / name).write_bytes(archive.read(f"build/native/bin/x64/{name}"))
    return cache, version


def ensure_agility_runtimes(work, slug, info, fetch=_github_get):
    """Put the Agility SDK version each of the build's programs exports into its D3D12 folder.

    The kit copies one runtime (1.620.x) beside every build; a program that exports another
    D3D12SDKVersion (JAXE: 621) gets no device with it. ReVIve's engine in larp\\ needs one too."""
    work = Path(work)
    source = work / f"{slug}-src"
    exe = build_executable(work, slug, info or {})
    places = []
    if exe.name:
        places.append((exe.parent, declared_agility_version(source, skip=("larp",))))
    engine_dir = source / "larp" / "target" / "release"
    if any((engine_dir / name).is_file() for name in ("ReVIve.exe", "larp.exe")):
        places.append((engine_dir, declared_agility_version(source / "larp")))
    shipped = work / "runtimes" / "D3D12"
    done = []
    for folder, minor in places:
        current = pe_file_version(folder / "D3D12" / "D3D12Core.dll")
        if minor is None:
            if current or not (shipped / "D3D12Core.dll").is_file():
                continue
            origin, label = shipped, "the kit's"
        else:
            if current and current[1] == minor:
                continue
            kit_version = pe_file_version(shipped / "D3D12Core.dll")
            if kit_version and kit_version[1] == minor:
                origin, label = shipped, "the kit's"
            else:
                origin, label = fetch_agility_runtime(work, minor, fetch)
        (folder / "D3D12").mkdir(parents=True, exist_ok=True)
        for name in AGILITY_FILES:
            if (origin / name).is_file():
                shutil.copyfile(origin / name, folder / "D3D12" / name)
        done.append(f"{folder.relative_to(source) if source in folder.parents else folder}: Agility SDK {label}")
    return done


def install_activity_build(project, row, revision, log):
    slug = row[0]
    revision = revision or resolve_catalog_ref(row)
    root, work = configure_activity(project, game_required=False)
    paths = list(managed_build_paths(root, work, row))
    repair_release_revisions(root, [slug])
    work.mkdir(parents=True, exist_ok=True)
    mixed_runner = activity_kit_is_victory_only(root) and (root / "builds" / "_template" / "runner.json").is_file()
    current = installed_build(work, slug)
    retry_env = {}
    with tempfile.TemporaryDirectory(prefix="luna-build-") as temporary:
        scratch = Path(temporary)
        entry_file = scratch / "queue.txt"
        fallback = scratch / "use-multi-family-setup"

        def run_setup(setup_root, detect_fallback=False):
            scaffold = setup_root / "scripts" / f".luna-setup-{uuid.uuid4().hex}.ps1"
            setup = studio_setup_script(read_text(setup_root / "scripts" / "setup.ps1"))
            require_viper = setup_root != root and activity_build_requires_native_link(row)
            if setup_root != root and (setup_root / "scripts/viper-link/viper_link.rs").is_file():
                setup = studio_viper_build_setup(setup)
            elif require_viper:
                raise ValueError("The imported kit is missing its native mod hook files. Reimport the complete kit before rebuilding.")
            if detect_fallback:
                setup = re.sub(r"(?m)^([ \t]*)\$pk = Find-Package \$src[ \t]*\r?$",
                               lambda m: m[1] + "$pk = Find-Package $src\n" + m[1] +
                               "if (-not $pk -or ($pk.Package -notin 'victory', 'mothercore' -and "
                               "(Test-Path -LiteralPath (Join-Path $src 'apps\\larp\\Cargo.toml')))) { "
                               "New-Item -ItemType File -Path $env:LUNA_BUILD_FALLBACK -Force | Out-Null; "
                               "throw 'The build needs multi-family setup.' }", setup, count=1)
            entry_file.unlink(missing_ok=True)
            try:
                atomic_text(scaffold, setup, "utf-8-sig")
                run_logged([POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-File", str(scaffold)], setup_root,
                           {"LUNA_BUILD_ID": slug, "LUNA_BUILD_REF": revision,
                            "LUNA_BUILD_QUEUE": str(entry_file), "LUNA_BUILD_FALLBACK": str(fallback), "GIT_TERMINAL_PROMPT": "0",
                            "GCM_INTERACTIVE": "never", "LUNA_REQUIRE_VIPER": "1" if require_viper else "",
                            # Some builds commit deeply nested save files; let git create them.
                            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.longpaths",
                            "GIT_CONFIG_VALUE_0": "true",
                            **retry_env}, log)
            finally:
                scaffold.unlink(missing_ok=True)

        def install():
            fallback.unlink(missing_ok=True)
            use_fallback = mixed_runner and activity_build_needs_larp(row, current)
            if not use_fallback:
                try:
                    run_setup(root, detect_fallback=mixed_runner)
                except RuntimeError:
                    if not fallback.is_file():
                        raise
                    use_fallback = True
            if use_fallback:
                log.write(b"> Using multi-family setup for this build in the current benchmark kit.\n")
                run_setup(stage_activity_build_setup(project, root, scratch))
            rows = read_text(entry_file).splitlines() if entry_file.is_file() else []
            entry = next((line for line in rows if line.startswith(slug + "|")), "")
            info = installed_build(work, slug)
            if not entry or not info:
                raise RuntimeError("Setup ended before the build was ready. See the build log.")
            if use_fallback and activity_build_requires_native_link(row) and info.get("viperLink") is not True:
                raise ValueError(f"{row[1]} needs the kit's native mod hook before it can run.")
            expected = (project.get("expected_sha256") or {}).get(f"build:{slug}", "")
            sha = record_build_sha(work, slug, expected)
            info = installed_build(work, slug)
            remember_installed_build(project, slug, work, info)
            log.write(f"> Verified build executable SHA-256: {sha}\n".encode("utf-8"))
            for name in link_build_sidecars(work, slug, info):
                log.write(f"> Linked {name} beside the build executable.\n".encode("utf-8"))
            try:
                for note in ensure_agility_runtimes(work, slug, info):
                    log.write(f"> Installed {note} for the version this build exports.\n".encode("utf-8"))
            except (OSError, ValueError, KeyError, zipfile.BadZipFile) as error:
                log.write(f"> Could not install the Agility SDK version this build exports: {error}\n".encode("utf-8"))
            if len(row) > 4 and row[4].strip() == "?":
                detected_gpu = detect_local_source_gpu(work, slug)
                if detected_gpu != "?":
                    update_catalog_gpu(root, slug, detected_gpu)
            if use_fallback:
                write_activity_build_runner(root, work, row, info)
                entry = activity_runner_entry(slug)
            write_queue_entry(root, slug, entry)

        def install_with_retry():
            for _attempt in range(3):
                try:
                    return install()
                except RuntimeError:
                    repaired = False
                    if not retry_env and build_hit_masm_line_limit(work, slug):
                        # blake3's MASM step fails when the build folder's path is long (A1009). Its C
                        # intrinsics give the same hashing without the assembler, so rebuild with them.
                        retry_env.update(BLAKE3_INTRINSICS_ENV)
                        log.write(b"> The assembler rejected a long build path. Rebuilding blake3 with C intrinsics.\n")
                        repaired = True
                    for rel in restore_shared_source_files(work, slug):
                        log.write(f"> Restored {rel} (SHA-256 verified) that this build's repository leaves out.\n".encode("utf-8"))
                        repaired = True
                    if not repaired:
                        try:
                            used = restore_release_source(work, slug, row)
                        except (OSError, ValueError, zipfile.BadZipFile) as error:
                            log.write(f"> Release source could not be used: {error}\n".encode("utf-8"))
                            used = ""
                        if used:
                            log.write(f"> The repository holds no Rust source; using its release source {used} (SHA-256 verified).\n".encode("utf-8"))
                            repaired = True
                    if not repaired:
                        raise
            install()

        if revision and current:
            with replace_build_files(paths, keep_new=True):
                install_with_retry()
        else:
            install_with_retry()


def delete_activity_build(project, row):
    root = Path(project["root"])
    work = validate_paths(project, game_required=False, check_game=False)
    slug = row[0]
    paths = list(managed_build_paths(root, work, row))
    runner = root.resolve() / "builds" / slug / "runner.json"
    if runner.resolve() == runner and (read_json(runner, {}) or {}).get("_studioFamily"):
        paths.append(runner)
    if not (installed_build(work, slug) or any(path.exists() for path in paths)):
        raise ValueError("There is no managed download to delete for this build.")
    with replace_build_files(paths, keep_new=False):
        write_queue_entry(root, slug)


def check_build_update(row, info):
    url = row[2]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username:
        return None
    git = shutil.which("git")
    if not git:
        raise RuntimeError("Git is needed to check for build updates.")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    result = None
    last_stderr = ""
    for attempt in range(3):
        try:
            proc = subprocess.run([git, "ls-remote", "--symref", "--", url], timeout=18, check=False,
                                  env=env, capture_output=True, text=True, creationflags=HIDDEN)
        except subprocess.TimeoutExpired:
            last_stderr = "Connection timed out"
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise RuntimeError(f"Timed out checking updates for {row[1]}.")
        if proc.returncode == 0:
            result = proc
            break
        last_stderr = (proc.stderr or "").strip()
        lower = last_stderr.lower()
        if any(token in lower for token in ("429", "too many requests", "rate limit")):
            if attempt < 2:
                time.sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError(f"Rate-limited by {parsed.hostname} while checking updates.")
        if any(token in lower for token in ("dmca", "403", "not found", "authentication")):
            raise RuntimeError(last_stderr.splitlines()[0] if last_stderr else f"Could not reach {url}.")
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    if result is None:
        raise RuntimeError(last_stderr.splitlines()[0] if last_stderr else f"Could not reach {url}.")
    refs = {ref: sha for line in result.stdout.splitlines() if "\t" in line
            for sha, ref in [line.split("\t", 1)] if re.fullmatch("[0-9a-f]{40,64}", sha)}
    current, commit = str(info.get("version") or "HEAD"), info.get("commit")
    if not commit:
        return None
    tag = f"refs/tags/{current}"
    current_ref = tag if tag in refs else current

    def version(name):
        match = re.fullmatch(r"v?(\d+(?:\.\d+){0,3})(?:-([0-9a-zA-Z.-]+))?", name)
        if not match:
            return None
        parts = tuple(map(int, match[1].split(".")))
        suffix = tuple((0, int(token)) if token.isdecimal() else (1, token.lower())
                       for token in (match[2] or "").split("."))
        return (parts + (0,) * (4 - len(parts)), match[2] is None, suffix)

    baseline = version(current) if current_ref == tag else None
    if baseline:
        candidates = []
        for ref in refs:
            if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
                name = ref.removeprefix("refs/tags/")
                candidate = version(name)
                if candidate and candidate > baseline and (not baseline[1] or candidate[1]):
                    candidates.append((candidate, name, refs.get(ref + "^{}", refs[ref])))
        if candidates:
            _, name, head = max(candidates)
            return name if head != commit else None
    # Commit-pinned builds (40/64 hex SHA): offer update to HEAD (or a versioned tag on HEAD) when newer commits exist.
    if current_ref == current and re.fullmatch(r"[0-9a-fA-F]{40,64}", current):
        head = refs.get("HEAD")
        if head and head != commit:
            head_tags = []
            for ref in refs:
                if ref.startswith("refs/tags/") and not ref.endswith("^{}"):
                    target = refs.get(ref + "^{}", refs[ref])
                    if target == head:
                        name = ref.removeprefix("refs/tags/")
                        parsed_ver = version(name)
                        if parsed_ver:
                            head_tags.append((parsed_ver, name))
            if head_tags:
                return max(head_tags)[1]
            return "HEAD"
        return None
    if not current_ref.startswith("refs/") and current_ref != "HEAD":
        current_ref = f"refs/heads/{current_ref}"
    head = refs.get(current_ref + "^{}", refs.get(current_ref))
    return current if head and head != commit else None


def activity_run_builds(project):
    root = Path(project["root"])
    names = queue(root)
    # Newer kits generate runner.json from an installed build at launch.
    if (not (root / "builds" / "_template" / "runner.json").is_file()
            or not (root / "lib" / "kit.ps1").is_file()):
        return names
    work = Path(project.get("build_dir") or "")
    if not work.is_absolute():
        return names
    mixed_runner = activity_kit_is_victory_only(root)
    for row in catalog(root):
        slug = row[0]
        if slug not in names:
            info = installed_build(work, slug)
            if info and (mixed_runner or detect_build_family(source=row[2], name=row[1], info=info) == "victory"):
                names.append(slug)
    return names


def reusable_project_setup(project, projects):
    """Find one usable set of saved paths, preferring an already installed build for this kit."""
    setups = {}
    for previous in projects:
        if previous is project:
            continue
        candidate = dict(project)
        inherit_kit_paths(candidate, previous)
        if not candidate.get("game") or not candidate.get("build_dir"):
            continue
        game, work = Path(candidate["game"]), Path(candidate["build_dir"])
        if not game.is_file() or not work.is_dir() or not (game.is_absolute() and work.is_absolute()):
            continue
        installed = []
        if candidate["mode"] == "activity":
            installed = [slug for slug in activity_run_builds(candidate) if installed_build(work, slug)]
        setup = {"game": str(game), "build_dir": str(work)}
        if not candidate.get("only") and len(installed) == 1:
            setup["only"] = installed[0]
        setups[game, work] = (setup, bool(installed))
    ready = [setup for setup, installed in setups.values() if installed]
    choices = ready or [setup for setup, _ in setups.values()]
    return choices[0] if len(choices) == 1 else None


def prepare_activity_run(project, fresh):
    root, work = configure_activity(project)
    names = queue(root)
    only = project["only"]
    register = only and only not in names and only in activity_run_builds(project)
    if register:
        names.append(only)
    if not names or (only and only not in names):
        raise ValueError("Open Builds and download a build or use Finish setup to register it with this kit.")
    catalog_rows = {row[0]: row for row in catalog(root)}
    unavailable = [slug for slug in ([only] if only else names)
                   if slug in catalog_rows and not resolve_build(project, slug)]
    if unavailable:
        raise ValueError("Download the missing build(s) at the selected destination: " + ", ".join(unavailable))
    code = project["code"].strip().upper()
    info = read_json(root / "results" / "run-info.json", {}) if not fresh else {}
    if info and not code:
        code = info.get("code") or ""
    if info and code != (info.get("code") or ""):
        raise ValueError("Resume with the previous run code or start a fresh run.")
    if code and (not re.fullmatch(r"AV-[A-Z0-9]{4}-[A-Z0-9]{4}", code)
                 or code in {"AV-XXXX-XXXX", "AV-7K3Q-9M2P"}):
        raise ValueError("Enter an actiVIty run code or leave it blank for local testing.")
    if activity_kit_is_victory_only(root) and (root / "builds" / "_template" / "runner.json").is_file():
        for slug in ([only] if only else names):
            row = catalog_rows.get(slug)
            build = installed_build(work, slug) if row else None
            if build and activity_build_needs_larp(row, build):
                if activity_build_requires_native_link(row) and build.get("viperLink") is not True:
                    raise ValueError(f"{row[1]}'s installed launcher cannot use this kit's linked game copy. "
                                     "Select Repair launcher on its Builds row to rebuild it with the native mod hook.")
                write_activity_build_runner(root, work, row, build)
    if register:
        write_queue_entry(root, only, activity_runner_entry(only))
    return root, code, only


def zip_output_folder(project):
    value = project.get("zip_output", "").strip()
    if not value:
        return None
    folder = Path(value)
    if not folder.is_absolute():
        raise ValueError("Choose an absolute ZIP output folder.")
    folder = folder.resolve()
    if project["mode"] == "activity":
        root = Path(project["root"]).resolve()
        if folder == root / "zips":
            return None
        if any(folder.is_relative_to(root / name) for name in ("results", "zips", "gamelogs", "old-results")):
            raise ValueError("Choose a ZIP output folder outside the kit's benchmark data folders.")
    return folder


def check_zip_output(project):
    folder = zip_output_folder(project)
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            pass
    return folder


def copy_result_zips(files, folder):
    count = 0
    for source in files:
        if not zipfile.is_zipfile(source):
            continue
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
            temporary = Path(stream.name)
        try:
            shutil.copyfile(source, temporary)
            temporary.replace(folder / source.name)
        finally:
            temporary.unlink(missing_ok=True)
        count += 1
    return count


def export_activity_zips(project):
    destination = zip_output_folder(project)
    root = Path(project["root"])
    archives = sorted((root / "zips").glob("*.zip"))
    if not destination or not archives:
        return 0
    # Store the name with the session so resumes and manual exports use the same folder.
    results = root / "results"
    results.mkdir(exist_ok=True)
    marker = results / ".luna-zip-export"
    try:
        session = read_text(marker).strip()
    except FileNotFoundError:
        session = ""
    if not re.fullmatch(r"actiVIty-\d{8}-\d{6}-[0-9a-f]{8}", session):
        session = "actiVIty-" + datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]
        atomic_text(marker, session)
    return copy_result_zips(archives, destination / session)


def recent_result_zips(root, limit=8):
    """Result ZIPs in <kit>/zips, newest first (for the completion popup)."""
    folder = Path(root) / "zips"
    if not folder.is_dir():
        return []
    files = [p for p in folder.glob("*.zip") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    out = []
    for p in files[:limit]:
        try:
            st = p.stat()
        except OSError:
            continue
        out.append({"path": str(p), "name": p.name, "size": st.st_size, "mtime": st.st_mtime})
    return out


def fairbench_kit_root():
    candidates = []
    if os.environ.get("LUNA_FAIRBENCH_KIT"):
        candidates.append(Path(os.environ["LUNA_FAIRBENCH_KIT"]))
    candidates.extend([APP / "assets" / "fairbench-kit", APP.parent / "fairbench-kit",
                       Path.cwd() / "fairbench-kit"])
    for candidate in candidates:
        if (candidate / FAIRBENCH_RUNNER).is_file():
            return candidate.resolve()
    return None


def fairbench_project_root(project=None):
    if isinstance(project, dict):
        for value in (project.get("fairbench_root"), project.get("root")):
            if value and (Path(value) / FAIRBENCH_RUNNER).is_file():
                return Path(value).resolve()
    return fairbench_kit_root()


def fairbench_available(project=None):
    return fairbench_project_root(project) is not None


def build_fairbench_params(project, item=None, fairbench_root=None):
    root = Path(fairbench_root) if fairbench_root else fairbench_project_root(project)
    if not root or not (root / FAIRBENCH_RUNNER).is_file():
        raise ValueError("FairBench Kit was not found. Set LUNA_FAIRBENCH_KIT or place fairbench-kit beside Studio.")
    item = item or {}
    game = Path(project.get("game") or "")
    if not game.is_file():
        raise ValueError("Pick the game executable before running FairBench Kit.")
    slug = item.get("slug") or project.get("only") or ""
    resolved = resolve_build(project, slug) if slug else None
    exe_value = item.get("exe_path") or (str(resolved["exe"]) if resolved else "")
    if not exe_value:
        raise ValueError("Select or import a build for the FairBench queue item first.")
    exe = Path(exe_value)
    if not exe.is_file():
        raise ValueError(f"The build executable was not found: {exe}")
    info = resolved["info"] if resolved else {}
    if reason := unsafe_build_reason(slug or exe.stem, item.get("source") or info.get("source") or ""):
        raise ValueError(reason)
    prefixes = detect_env_prefixes(str(exe), source=item.get("source", ""), name=item.get("name") or slug, info=info)
    prefix = prefixes[0]
    family = detect_build_family(str(exe), source=item.get("source", ""), name=item.get("name") or slug, info=info)
    profile = normalize_profile(item.get("profile") or project.get("profile") or "series-s")
    build_name = item.get("name") or (resolved["name"] if resolved else exe.stem) or slug or exe.stem
    commit = item.get("revision") or info.get("commit") or info.get("version") or project.get("ref") or "unknown"
    params = {"ExePath": str(exe), "GameExe": str(game), "Profile": profile,
              "BuildName": str(build_name), "CommitId": str(commit), "Prefix": prefix,
              "Prefixes": prefixes}
    bench_profile = None
    for candidate in (item, project):
        if isinstance(candidate, dict) and isinstance(candidate.get("bench_profile"), dict):
            bench_profile = candidate["bench_profile"]
            break
    if bench_profile is None and isinstance(project, dict):
        registry = project.get("build_registry")
        if isinstance(registry, dict):
            record = registry.get(slug)
            if isinstance(record, dict):
                if isinstance(record.get("bench_profile"), dict):
                    bench_profile = record["bench_profile"]
                elif isinstance(record.get("benchProfile"), dict):
                    bench_profile = record["benchProfile"]
    if isinstance(bench_profile, dict):
        params["NoLegacyFamilyDefaults"] = True
        bp_prefixes = _normalize_env_prefixes(bench_profile.get("prefixes"))
        if bp_prefixes:
            params["Prefixes"] = bp_prefixes
            params["Prefix"] = bp_prefixes[0]
        for param_key, keys in (("TitleArgs", ("title_args", "titleArgs")),
                                ("LaunchArgs", ("launch_args", "launchArgs")),
                                ("MenuDismiss", ("menu_dismiss", "menuDismiss"))):
            value = next((bench_profile[k] for k in keys if k in bench_profile), None)
            if isinstance(value, (list, tuple)):
                params[param_key] = [str(v) for v in value]
            elif isinstance(value, str) and value.strip():
                params[param_key] = value
        settings_value = next((bench_profile[k] for k in ("settings_ini", "settingsIni") if k in bench_profile), None)
        if settings_value is not None:
            if isinstance(settings_value, str):
                params["SettingsIni"] = settings_value.strip().lower() in ("1", "true", "yes", "on")
            else:
                params["SettingsIni"] = bool(settings_value)
    runtime = project.get("runtime_dir") or (exe.parent if (exe.parent / "SDL3.dll").is_file() else "")
    if runtime:
        params["RuntimeDir"] = str(runtime)
    if project.get("cache_dir"):
        params["CacheDir"] = str(project["cache_dir"])
    if project.get("fairbench_pass_seconds"):
        params["PassDurationSec"] = int(project["fairbench_pass_seconds"])
    if project.get("fairbench_world_timeout"):
        params["WorldTimeoutSec"] = int(project["fairbench_world_timeout"])
    if project.get("fairbench_stall_threshold"):
        params["StallThresholdSec"] = int(project["fairbench_stall_threshold"])
    return {"root": str(root), "params": params, "family": family, "profile": profile,
            "exe": str(exe), "slug": slug or exe.stem, "build_name": build_name}


# Kits are passed between people. Elevated runs and copied kits leave explicit, admin-only or other people's
# permissions on the output; drop every explicit entry so the files only inherit from wherever the kit now lives.
# Runs before the benchmark (clears the last owner's leftovers) and after it (clears what the elevated run wrote).
RESET_KIT_PERMISSIONS_PS = r"""function Reset-KitPermissions([string[]]$Paths) {
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    foreach ($p in $Paths) {
        if (-not $p -or -not (Test-Path -LiteralPath $p)) { continue }
        # Elevated: hand ownership to the Administrators group (no one person) so even a locked-out ACL can be reset.
        if ($admin) { try { takeown /F $p /R /A /D Y 2>&1 | Out-Null } catch {} }
        try { icacls $p /reset /T /C /Q 2>&1 | Out-Null } catch {}
    }
    $global:LASTEXITCODE = 0
}"""


def _fairbench_wrapper_body(root, payload, log_path):
    return r"""$ErrorActionPreference = 'Continue'
$d = Get-Content -LiteralPath '__PAYLOAD__' -Raw | ConvertFrom-Json
__RESET_KIT_PERMISSIONS__
$params = @{}
foreach ($prop in $d.params.PSObject.Properties) { $params[$prop.Name] = $prop.Value }
$outLog = [string]$d.log
$runner = [string]$d.runner
$kit = Split-Path -Parent $runner
$kitOutput = @((Split-Path -Parent $outLog), (Join-Path $kit 'out'), (Join-Path $kit 'zips'), (Join-Path $kit 'failed_runs'))
Reset-KitPermissions $kitOutput
$ok = $true
$global:LASTEXITCODE = 0
try {
    & $runner @params *> $outLog
    $ok = $?
} catch {
    Add-Content -LiteralPath $outLog -Value $_.Exception.Message
    $ok = $false
}
$ec = $LASTEXITCODE
if (-not $ec -and -not $ok) { $ec = 1 }
Reset-KitPermissions $kitOutput
exit $ec
""".replace("__PAYLOAD__", str(payload).replace("'", "''")).replace("__RESET_KIT_PERMISSIONS__", RESET_KIT_PERMISSIONS_PS)


def start_fairbench_run(project, item=None, *, elevated=False, fairbench_root=None):
    plan = build_fairbench_params(project, item, fairbench_root)
    root = Path(plan["root"])
    kit_root = Path(project["root"])
    scripts = kit_root / "scripts"
    logs = kit_root / "studio-logs"
    scripts.mkdir(parents=True, exist_ok=True)
    logs.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    payload = scripts / f".luna-fairbench-{stamp}.json"
    wrapper = scripts / f".luna-fairbench-{stamp}.ps1"
    log_path = logs / f"fairbench_{stamp}.log"
    write_json(payload, {"runner": str(root / FAIRBENCH_RUNNER), "log": str(log_path), "params": plan["params"]})
    # Created here, not by the elevated runner, so it never starts out as an admin-only file.
    log_path.touch()
    atomic_text(wrapper, _fairbench_wrapper_body(root, payload, log_path), "utf-8-sig")
    args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(wrapper)]
    _record_run_marker(root)
    started = time.time()
    if elevated:
        quoted_file = '"' + str(wrapper).replace('"', '""') + '"'
        escaped = quoted_file.replace("'", "''")
        escaped_root = str(root).replace("'", "''")
        broker = (
            "try { $p = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
            f"-ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','{escaped}') "
            f"-WorkingDirectory '{escaped_root}' "
            "-Verb RunAs -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode } catch { exit 1 }"
        )
        proc = subprocess.Popen([POWERSHELL, "-NoProfile", "-Command", broker], cwd=root, creationflags=HIDDEN)
    else:
        proc = subprocess.Popen([POWERSHELL, *args], cwd=root, creationflags=HIDDEN)
    return {"proc": proc, "log": log_path, "root": root, "params": plan["params"],
            "payload": payload, "wrapper": wrapper, "started": started,
            "item_id": (item or {}).get("id", ""), "project_root": str(kit_root),
            "profile": plan["profile"], "slug": plan["slug"], "build_name": plan["build_name"]}


RUN_GROWTH_LIMIT_GB = 20
RUN_MIN_FREE_GB = 5
RUN_GUARD_INTERVAL = 15


RUN_GUARD_MAX_HOURS = 72


def tree_bytes(path):
    total = 0
    for folder, _, files in os.walk(path, onerror=lambda error: None):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_size
            except OSError:
                pass
    return total


def guard_roots(*paths):
    roots = []
    for value in paths:
        if not value:
            continue
        try:
            path = Path(value).resolve()
        except OSError:
            continue
        if path.is_dir() and path not in roots:
            roots.append(path)
    # A folder inside another watched folder would be counted twice.
    return [p for p in roots if not any(o != p and o in p.parents for o in roots)]


class RunDiskGuard:
    """Stops a benchmark whose files grow without end (a runaway shader cache) before it fills the disk."""

    def __init__(self, roots, *, growth_limit_gb=RUN_GROWTH_LIMIT_GB, min_free_gb=RUN_MIN_FREE_GB,
                 interval=RUN_GUARD_INTERVAL):
        self.roots = guard_roots(*roots)
        self.growth_limit = float(growth_limit_gb) * 1024 ** 3
        self.min_free = float(min_free_gb) * 1024 ** 3
        self.interval = interval
        self.tripped = ""
        self.handled = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True, name="run-disk-guard")

    def start(self):
        if self.roots:
            self._thread.start()
        return self

    def stop(self):
        self._stop.set()

    def check(self, baseline):
        for root in self.roots:
            try:
                free = shutil.disk_usage(root).free
            except OSError:
                continue
            if free < self.min_free:
                return (f"Run stopped: the drive of {root} is down to {free / 1024 ** 3:.1f} GB free "
                        f"(the guard stops runs below {self.min_free / 1024 ** 3:.0f} GB).")
        grown = sum(max(0, tree_bytes(root) - baseline.get(root, 0)) for root in self.roots)
        if grown > self.growth_limit:
            return (f"Run stopped: it wrote {grown / 1024 ** 3:.0f} GB to the kit and build folders "
                    f"(limit {self.growth_limit / 1024 ** 3:.0f} GB). A build's shader cache is likely growing without end.")
        return ""

    def _watch(self):
        baseline = {root: tree_bytes(root) for root in self.roots}
        for _ in range(int(RUN_GUARD_MAX_HOURS * 3600 / max(self.interval, 0.01))):
            if self._stop.wait(self.interval):
                return
            reason = self.check(baseline)
            if reason:
                self.tripped = reason
                return


def kill_run(proc, roots, kit_root=None):
    """Ends a run hard: STOP for the kit queue, the launcher's process tree, and any process started from the roots."""
    if kit_root:
        try:
            (Path(kit_root) / "STOP").touch()
        except OSError:
            pass
    if proc is not None and proc.poll() is None:
        if WINDOWS:
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True,
                           creationflags=HIDDEN, timeout=60, check=False)
        else:
            proc.kill()
    roots = [str(Path(root)) for root in roots or [] if root]
    if WINDOWS and roots:
        script = ("$roots = $env:LUNA_KILL_ROOTS -split '\\|'; "
                  "Get-CimInstance Win32_Process | Where-Object { $exe = $_.ExecutablePath; "
                  "$exe -and ($roots | Where-Object { $exe.StartsWith($_.TrimEnd('\\') + '\\', "
                  "[StringComparison]::OrdinalIgnoreCase) }) } | "
                  "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
        subprocess.run([POWERSHELL, "-NoProfile", "-Command", script], capture_output=True, creationflags=HIDDEN,
                       env={**os.environ, "LUNA_KILL_ROOTS": "|".join(roots)}, timeout=120, check=False)


def wait_for_file_stable(path, timeout=15, settle=0.4):
    path = Path(path)
    deadline = time.monotonic() + timeout
    last_size = -1
    stable_since = None
    while time.monotonic() < deadline:
        try:
            size = path.stat().st_size
            with path.open("rb") as stream:
                stream.read(1)
        except OSError:
            time.sleep(0.15)
            continue
        if size == last_size:
            stable_since = stable_since if stable_since is not None else time.monotonic()
            if time.monotonic() - stable_since >= settle and not Path(str(path) + ".tmp").exists():
                return True
        else:
            last_size = size
            stable_since = None
        time.sleep(0.15)
    return path.exists()


def parse_fairbench_output(text):
    clean = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text or "")
    zips = re.findall(r"(?mi)^\s*FAIRBENCH_ZIP\s*=\s*(.+?)\s*$", clean)
    cancelled = re.findall(r"(?mi)^\s*FAIRBENCH_CANCELLED\s*=\s*(.+?)\s*$", clean)
    def clean_path(values):
        if not values:
            return ""
        return values[-1].strip().strip('"').strip("'")
    return {"zip": clean_path(zips), "cancelled": clean_path(cancelled)}


def _latest_fairbench_ready(zip_path, since=0.0):
    folder = Path(zip_path).parent if zip_path else None
    if not folder or not folder.is_dir():
        return None
    ready = [p for p in folder.glob("*.ready") if p.is_file() and p.stat().st_mtime >= since - 2]
    return max(ready, key=lambda p: p.stat().st_mtime) if ready else None


def collect_fairbench_result(run_info, exit_code, project=None):
    log_path = Path(run_info["log"])
    root = Path(run_info["root"])
    wait_for_file_stable(log_path, timeout=6, settle=0.25)
    text = read_text(log_path) if log_path.is_file() else ""
    parsed = parse_fairbench_output(text)
    zip_path = Path(parsed["zip"]) if parsed["zip"] else None
    failed_dir = Path(parsed["cancelled"]) if parsed["cancelled"] else None
    base = {"log": str(log_path), "root": str(root), "exit_code": exit_code,
            "item_id": run_info.get("item_id", ""), "log_text": text}
    if exit_code != 0 or parsed["cancelled"]:
        if not failed_dir or not failed_dir.is_dir():
            failed_root = root / "failed_runs"
            dirs = [p for p in failed_root.glob("*") if p.is_dir() and p.stat().st_mtime >= run_info.get("started", 0) - 5]
            failed_dir = max(dirs, key=lambda p: p.stat().st_mtime) if dirs else None
        status = "CANCELLED" if (parsed["cancelled"] or exit_code != 0) else "INVALID"
        return {**base, "status": status,
                "zip_path": "", "failed_run_dir": str(failed_dir) if failed_dir else "",
                "reason": (f"FairBench cancelled; see failed_runs logs" if parsed["cancelled"]
                           else f"FairBench run ended with exit code {exit_code}")}
    if zip_path and zip_path.suffix.lower() == ".tmp":
        final_zip = zip_path.with_suffix("")
        deadline = time.monotonic() + 20
        while not final_zip.is_file() and time.monotonic() < deadline:
            time.sleep(0.15)
        zip_path = final_zip if final_zip.is_file() else zip_path
    if not zip_path or not zip_path.is_file():
        # Fallback: pull from runner output directory using atomic .ready markers / newest zip.
        for folder in (root / "out", root / "zips"):
            if not folder.is_dir():
                continue
            ready_files = sorted((p for p in folder.glob("*.ready") if p.is_file()
                                  and p.stat().st_mtime >= run_info.get("started", 0) - 5),
                                 key=lambda p: p.stat().st_mtime, reverse=True)
            if ready_files:
                ready_data = read_json(ready_files[0], {}) or {}
                candidate = Path(ready_data.get("zipPath") or "")
                if candidate.is_file():
                    zip_path = candidate
                    break
            zips = sorted((p for p in folder.glob("*.zip") if p.is_file()
                           and p.stat().st_mtime >= run_info.get("started", 0) - 5),
                          key=lambda p: p.stat().st_mtime, reverse=True)
            if zips:
                zip_path = zips[0]
                break
    if not zip_path or not zip_path.is_file():
        return {**base, "status": "INVALID", "zip_path": "", "failed_run_dir": "",
                "reason": "FairBench finished without a final result ZIP."}
    wait_for_file_stable(zip_path, timeout=20, settle=0.4)
    ready_path = _latest_fairbench_ready(zip_path, since=run_info.get("started", 0))
    ready = read_json(ready_path, {}) if ready_path else {}
    if ready and ready.get("overallStatus") not in (None, "COMPLETED"):
        failed_root = root / "failed_runs"
        failed_dir = Path(ready.get("failedRunDir", "")) if ready.get("failedRunDir") else None
        return {**base, "status": "CANCELLED", "zip_path": "", "failed_run_dir": str(failed_dir or failed_root),
                "reason": f"FairBench run status {ready.get('overallStatus')}", "overall_status": ready.get("overallStatus")}
    if not zipfile.is_zipfile(zip_path):
        return {**base, "status": "INVALID", "zip_path": "", "failed_run_dir": "",
                "reason": "FairBench result ZIP is not readable.", "overall_status": ready.get("overallStatus", "")}
    return {**base, "status": "COMPLETED", "zip_path": str(zip_path),
            "failed_run_dir": "", "overall_status": ready.get("overallStatus", "COMPLETED"),
            "ready_path": str(ready_path) if ready_path else "", "reason": "completed"}


def pull_fairbench_result(project, result):
    if not result or result.get("status") != "COMPLETED" or not result.get("zip_path"):
        return ""
    source = Path(result["zip_path"])
    if not source.is_file() or not zipfile.is_zipfile(source):
        raise ValueError("FairBench result ZIP is not ready or is incomplete.")
    destination = zip_output_folder(project) if project else None
    imported = source
    if destination:
        session = destination / f"fairbench-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        if copy_result_zips([source], session) != 1:
            raise RuntimeError("Could not copy the FairBench result ZIP.")
        imported = session / source.name
    if project is not None:
        imports = list(dict.fromkeys([*project.get("imports", []), str(imported)]))
        project["imports"] = imports
        project["fairbench_last"] = {key: result.get(key, "") for key in
                                     ("status", "zip_path", "failed_run_dir", "reason", "overall_status")}
    return str(imported)


def fairbench_failed_runs(root_or_project=None, limit=20):
    if isinstance(root_or_project, dict):
        root = fairbench_project_root(root_or_project) or Path(".")
    elif root_or_project is None:
        root = fairbench_kit_root()
    else:
        root = Path(root_or_project)
    if not root:
        return []
    folder = root / "failed_runs"
    if not folder.is_dir():
        return []
    rows = []
    for item in folder.iterdir():
        if not item.is_dir():
            continue
        summary = read_json(item / "CANCELLED.json", {}) or read_json(item / "run_summary.json", {})
        rows.append({"name": item.name, "path": str(item),
                     "status": summary.get("overallStatus", "CANCELLED"),
                     "failureKind": summary.get("failureKind", "CANCELLED"),
                     "stopReason": summary.get("stopReason", ""),
                     "mtime": item.stat().st_mtime})
    rows.sort(key=lambda row: row["mtime"], reverse=True)
    return rows[:limit]


def read_fairbench_gates(source):
    """Read gate_receipt.json and fair.json from a result folder or ZIP."""
    if not source:
        return {}
    source = Path(source)
    screen = {}
    if source.is_dir():
        gate = read_json(source / "gate_receipt.json", {}) or {}
        fair = read_json(source / "fair.json", {}) or {}
        screen = read_json(source / "results_screen.json", {}) or {}
    elif source.is_file() and source.suffix.lower() == ".zip":
        gate, fair, screen = {}, {}, {}
        try:
            with zipfile.ZipFile(source) as archive:
                names = set(archive.namelist())
                if "gate_receipt.json" in names:
                    gate = json.loads(archive.read("gate_receipt.json").decode("utf-8-sig"))
                if "fair.json" in names:
                    fair = json.loads(archive.read("fair.json").decode("utf-8-sig"))
                if "results_screen.json" in names:
                    screen = json.loads(archive.read("results_screen.json").decode("utf-8-sig"))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return {}
    else:
        return {}
    gates = gate.get("gates") if isinstance(gate, dict) else {}
    if not isinstance(gates, dict):
        gates = {}
    return {"gate_overall": gate.get("overall", "") if isinstance(gate, dict) else "",
            "run_status": gate.get("runStatus", "") if isinstance(gate, dict) else "",
            "gates": {key: (gates.get(key) or {}).get("status", "") if isinstance(gates.get(key), dict) else ""
                      for key in FAIRBENCH_GATE_KEYS},
            "console_values_held": fair.get("consoleValuesHeld") if isinstance(fair, dict) else None,
            "gate_receipt": gate if isinstance(gate, dict) else {},
            "fair": fair if isinstance(fair, dict) else {},
            "results_screen": screen if isinstance(screen, dict) else {}}


def repair_activity_pass_launcher(root):
    path = root / "scripts" / "bench.ps1"
    if not path.is_file():
        return
    source = read_text(path)
    unquoted = "Start-Process powershell -ArgumentList '-ExecutionPolicy', 'Bypass', '-File', $Play"
    if unquoted not in source:
        return
    # Windows PowerShell joins ArgumentList into one string. Quote the nested
    # launcher path too, since the kit lives under "Benchmark Studio" by default.
    repaired = source.replace(unquoted, unquoted[:-len("$Play")] + r'"`"$Play`""', 1)
    repaired = repaired.replace('Remove-Item "Env:$DataEnv"',
                                '$null = $launcher.Handle\nRemove-Item "Env:$DataEnv"', 1)
    wait = "    if (-not $p) { Start-Sleep -Milliseconds 500 }"
    if wait in repaired:
        repaired = repaired.replace(wait, r"""
    if (-not $p -and $launcher.HasExited -and $launcher.ExitCode -ne 0) {
        Write-Output "$Tag : launcher exited with code $($launcher.ExitCode)"
        $launchError = Join-Path $Out "$Tag.stderr.log"
        if (Test-Path -LiteralPath $launchError) { Get-Content -LiteralPath $launchError -Tail 6 }
        break
    }
""".lstrip("\n") + wait, 1)
    atomic_text(path, repaired, "utf-8-sig")


def repair_activity_start_launcher(root):
    """Kit Start-Bench.ps1: preserve the kit dir across its self-elevation relaunch
    (Start-Process -Verb RunAs otherwise starts in C:\\Windows\\System32) and fail
    loudly (not silently return) when the configured game exe is missing."""
    path = root / "Start-Bench.ps1"
    if not path.is_file():
        return
    source = read_text(path)
    repaired = source
    old_relaunch = "Start-Process powershell -Verb RunAs -ArgumentList $argList"
    if old_relaunch in repaired and "-WorkingDirectory $dir" not in repaired:
        repaired = repaired.replace(old_relaunch,
                                     "Start-Process powershell -Verb RunAs -WorkingDirectory $dir -ArgumentList $argList", 1)
    old_game = """if (-not ($GameExe -and (Test-Path $GameExe))) { "Game not found ('$GameExe'): run '1 - Setup.cmd' first."; return }"""
    new_game = """if (-not ($GameExe -and (Test-Path $GameExe))) { Write-Host "STOP: Game not found ('$GameExe'): run '1 - Setup.cmd' first." -ForegroundColor Red; exit 1 }"""
    if old_game in repaired:
        repaired = repaired.replace(old_game, new_game, 1)
    # Kits already injected with the QuickEdit snippet carry a C# type error
    # (uint & long) that fails Add-Type on every launch; fix it in place.
    if "SetConsoleMode(h, m & ~0x0040)" in repaired:
        repaired = repaired.replace("SetConsoleMode(h, m & ~0x0040)", "SetConsoleMode(h, m & ~0x40u)")
    # Disable console QuickEdit: a text selection in the elevated window freezes
    # the bench mid-output ("Select Administrator: Windows PowerShell", CPU idle).
    if "LunaConsoleMode" not in repaired:
        anchor = ")\n$dir = $PSScriptRoot"
        snippet = (
            ")\n"
            "try {\n"
            "    $cm = @'\n"
            "using System;\n"
            "using System.Runtime.InteropServices;\n"
            "public static class LunaConsoleMode {\n"
            "    [DllImport(\"kernel32.dll\")] static extern bool GetConsoleMode(IntPtr h, out uint m);\n"
            "    [DllImport(\"kernel32.dll\")] static extern bool SetConsoleMode(IntPtr h, uint m);\n"
            "    [DllImport(\"kernel32.dll\")] static extern IntPtr GetStdHandle(int n);\n"
            "    public static void DisableQuickEdit() {\n"
            "        IntPtr h = GetStdHandle(-10);\n"
            "        uint m;\n"
            "        if (GetConsoleMode(h, out m)) SetConsoleMode(h, m & ~0x40u);\n"
            "    }\n"
            "}\n"
            "'@\n"
            "    if (-not ([System.Management.Automation.PSTypeName]'LunaConsoleMode').Type) { Add-Type -TypeDefinition $cm }\n"
            "    [LunaConsoleMode]::DisableQuickEdit()\n"
            "} catch {}\n"
            "$dir = $PSScriptRoot"
        )
        if anchor in repaired:
            repaired = repaired.replace(anchor, snippet, 1)
        else:
            anchor_crlf = ")\r\n$dir = $PSScriptRoot"
            if anchor_crlf in repaired:
                repaired = repaired.replace(anchor_crlf, snippet.replace("\n", "\r\n"), 1)
    if repaired != source:
        atomic_text(path, repaired, "utf-8-sig")


def repair_activity_gpu_tool_guards(root):
    """Kit scripts call nvidia-smi unguarded. On AMD/Intel-only PCs without
    NVIDIA tools in PATH that is a terminating CommandNotFoundException:
    in pc_info.ps1 it aborts the whole bench under Studio's
    $ErrorActionPreference='Stop' launcher, and in bench.ps1's Gpu() sampler
    it kills the pass. Fall through to the existing amd-smi / Windows
    counter paths when nvidia-smi is absent."""
    replacements = (
        ("scripts/pc_info.ps1",
         "$nv = & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null",
         "$nv = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { & nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv,noheader 2>$null }"),
        ("scripts/bench.ps1",
         "$q = & nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>$null",
         "$q = if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { & nvidia-smi --query-gpu=utilization.gpu,memory.used,memory.total --format=csv,noheader,nounits 2>$null }"),
    )
    for relative, old, new in replacements:
        path = Path(root) / relative
        if not path.is_file():
            continue
        source = read_text(path)
        if old in source:
            atomic_text(path, source.replace(old, new, 1), "utf-8-sig")


def repair_activity_input_hold(root):
    """Bundled activity kit: hold synthetic key taps >= 80ms, never 0ms, and verify focus with retries."""
    path = Path(root) / "scripts" / "bench.ps1"
    if not path.is_file():
        return
    source = read_text(path)
    repaired = source
    old_alt = "[BenchWin]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); [BenchWin]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)"
    new_alt = "[BenchWin]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60; [BenchWin]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)"
    if old_alt in repaired:
        repaired = repaired.replace(old_alt, new_alt, 1)
    focus_fn = (
        "function Focus($p) {\n"
        "    if (-not $p) { return $false }\n"
        "    $p.Refresh(); $h = $p.MainWindowHandle\n"
        "    if ($h -eq [IntPtr]::Zero -or [BenchWin]::IsIconic($h)) { return $false }\n"
        "    for ($attempt = 0; $attempt -lt 3; $attempt++) {\n"
        "        if ([BenchWin]::GetForegroundWindow() -eq $h) { return $true }\n"
        "        [BenchWin]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero); Start-Sleep -Milliseconds 60; "
        "[BenchWin]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)\n"
        "        [void][BenchWin]::SetForegroundWindow($h); Start-Sleep -Milliseconds 150\n"
        "    }\n"
        "    return ([BenchWin]::GetForegroundWindow() -eq $h)\n"
        "}"
    )
    repaired = re.sub(r"function Focus\(\$p\) \{.*?\n\}", lambda _: focus_fn, repaired, count=1, flags=re.S)
    repaired = repaired.replace("Start-Sleep -Milliseconds 150; Key 0x0D $false",
                                "Start-Sleep -Milliseconds 150; Key 0x0D $false", 1)
    if repaired != source:
        atomic_text(path, repaired, "utf-8-sig")


# Game settings Studio adds to every run through the kit's BENCH_EXTRA_ENV (the kit strips a
# build's own prefixed variables from the shell, and records BENCH_EXTRA_ENV in results.json).
# DARNER_NV_HEAP_OFFER=0: Darner otherwise raises NVIDIA's shader heap as administrator and
# restarts itself mid-start, which loses the process the kit is watching.
STUDIO_GAME_ENV = {"DARNER_NV_HEAP_OFFER": "0"}


def studio_extra_env(existing=""):
    names = {part.split("=", 1)[0].strip().upper() for part in (existing or "").split(";") if "=" in part}
    added = [f"{name}={value}" for name, value in STUDIO_GAME_ENV.items() if name.upper() not in names]
    return ";".join(part for part in [*(existing or "").split(";"), *added] if part.strip())


def start_activity(root, code, only, elevated, fresh):
    # Launch via a plain-text script + JSON payload instead of -EncodedCommand to avoid AV false positives.
    queued = queue(Path(root)) if (Path(root) / "queue.txt").is_file() else []
    refuse_unsafe_builds(root, [only] if only else queued)
    repair_activity_pass_launcher(root)
    repair_activity_start_launcher(root)
    repair_activity_gpu_tool_guards(root)
    repair_activity_input_hold(root)
    (root / "STOP").unlink(missing_ok=True)
    scripts_dir = root / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    payload_path = scripts_dir / ".luna-run.json"
    launcher_path = scripts_dir / ".luna-run.ps1"
    write_json(payload_path, {"root": str(root), "code": code, "only": only, "fresh": fresh,
                              "extraEnv": studio_extra_env(os.environ.get("BENCH_EXTRA_ENV", ""))})
    body = r"""$ErrorActionPreference = 'Stop'
try {
    $cm = @'
using System;
using System.Runtime.InteropServices;
public static class LunaConsoleMode {
    [DllImport("kernel32.dll")] static extern bool GetConsoleMode(IntPtr h, out uint m);
    [DllImport("kernel32.dll")] static extern bool SetConsoleMode(IntPtr h, uint m);
    [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int n);
    public static void DisableQuickEdit() {
        IntPtr h = GetStdHandle(-10);
        uint m;
        if (GetConsoleMode(h, out m)) SetConsoleMode(h, m & ~0x40u);
    }
}
'@
    if (-not ([System.Management.Automation.PSTypeName]'LunaConsoleMode').Type) { Add-Type -TypeDefinition $cm }
    [LunaConsoleMode]::DisableQuickEdit()
} catch {}
$d = Get-Content -LiteralPath (Join-Path $PSScriptRoot '.luna-run.json') -Raw | ConvertFrom-Json
__RESET_KIT_PERMISSIONS__
Set-Location -LiteralPath $d.root
if ($d.extraEnv) { $env:BENCH_EXTRA_ENV = [string]$d.extraEnv }
try {
    if ($d.fresh -and (@('results','zips','gamelogs') | Where-Object { Test-Path -LiteralPath $_ })) {
        $archive = Join-Path 'old-results' ((Get-Date -Format 'yyyy-MM-dd_HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0,6))
        New-Item -ItemType Directory -Path $archive -Force | Out-Null
        foreach ($item in 'results','zips','gamelogs') {
            if (Test-Path -LiteralPath $item) { Move-Item -LiteralPath $item -Destination $archive }
        }
    }
    Reset-KitPermissions @('results', 'zips', 'gamelogs', 'studio-logs')
    & '.\Start-Bench.ps1' -Code ([string]$d.code) -Only ([string]$d.only)
    $benchCode = $LASTEXITCODE
    Reset-KitPermissions @('results', 'zips', 'gamelogs', 'studio-logs')
    if ($benchCode -and $benchCode -ne 0) {
        Write-Host "Benchmark exited with code $benchCode." -ForegroundColor Red
        exit $benchCode
    }
} catch {
    Write-Host $_ -ForegroundColor Red
    Reset-KitPermissions @('results', 'zips', 'gamelogs', 'studio-logs')
    exit 1
}
"""
    atomic_text(launcher_path, body.replace("__RESET_KIT_PERMISSIONS__", RESET_KIT_PERMISSIONS_PS), "utf-8-sig")
    args = ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(launcher_path)]
    _record_run_marker(root)
    if not elevated:
        return subprocess.Popen([POWERSHELL, *args], cwd=root, creationflags=HIDDEN)
    # Windows PowerShell 5.1 Start-Process joins -ArgumentList without quoting spaces, so quote -File explicitly.
    quoted_file = '"' + str(launcher_path).replace('"', '""') + '"'
    escaped = quoted_file.replace("'", "''")
    escaped_root = str(root).replace("'", "''")
    broker = (
        "try { $p = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
        f"-ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','{escaped}') "
        f"-WorkingDirectory '{escaped_root}' "
        "-Verb RunAs -Wait -PassThru -ErrorAction Stop; exit $p.ExitCode } catch { exit 1 }"
    )
    return subprocess.Popen([POWERSHELL, "-NoProfile", "-Command", broker],
                            cwd=root, creationflags=HIDDEN)


def custom_fields(project):
    root = Path(project["root"])
    manifest = read_json(root / "benchkit.json")
    if not isinstance(manifest, dict) or manifest.get("version") != 1:
        raise ValueError("The custom kit requires benchkit.json with version 1.")
    for key in ("build", "run"):
        values = manifest.get(key, {})
        if not isinstance(values, dict):
            raise ValueError(f"{key} must be a JSON object.")
    return root, manifest


def custom_runs(manifest):
    defaults = manifest.get("run", {})
    entries = manifest.get("runs", [{"id": "capture"}])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("The benchmark queue must be a JSON array of run objects.")
    runs = {}
    for entry in entries:
        run_id = entry.get("id")
        if (not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id)
                or Path(run_id).is_reserved()):
            raise ValueError("Give every queued run a short ID using letters, numbers, dashes, or underscores.")
        combined = {**defaults, **entry}
        if not combined.get("enabled", True):
            continue
        if any(existing.casefold() == run_id.casefold() for existing in runs):
            raise ValueError(f"The queue contains duplicate run ID {run_id}.")
        runs[run_id] = combined
    return runs


def platform_option(values, field, default):
    options = values.get(field, {})
    if not isinstance(options, dict):
        raise ValueError(f"{field} must be a JSON object keyed by platform.")
    return options.get(PLATFORM, default)


def native_command(values, expand, default):
    command = platform_option(values, "platform_commands", values.get("command", default))
    if not isinstance(command, list) or not all(isinstance(arg, str) for arg in command):
        raise ValueError("Commands must be JSON arrays of strings.")
    args = [expand(arg) for arg in command]
    if not args or not args[0]:
        raise ValueError("Configure a command in benchkit.json or pick the game executable.")
    if not WINDOWS and Path(args[0]).is_absolute() and Path(args[0]).is_file() and not os.access(args[0], os.X_OK):
        raise ValueError(f"This file lacks execute permission: {args[0]}. Pick a launcher or configure a command to run it.")
    cwd = Path(expand(values.get("cwd", "{build}"))).resolve()
    env = values.get("environment", {})
    if not isinstance(env, dict) or not all(isinstance(value, str) for value in env.values()):
        raise ValueError("Environment values must be strings.")
    return args, cwd, {key: expand(value) for key, value in env.items()}


def collector_entries(runs, expand, run_path):
    entries = []
    captures = set()
    for run_id, values in runs.items():
        def for_run(value):
            return expand(value, run_id)

        args, cwd, env = native_command(values, for_run, ["{game}"])
        if not cwd.is_dir():
            raise ValueError(f"The working folder for {run_id} does not exist: {cwd}")
        duration = float(values.get("duration_seconds", 60))
        if not math.isfinite(duration) or duration < 1:
            raise ValueError(f"Use a duration of at least one second for {run_id}.")
        entry = {**values, "id": run_id, "cwd": str(cwd), "platform_commands": {PLATFORM: args},
                 "environment": env, "duration_seconds": duration}
        for key in ("save_source", "save_target"):
            if entry.get(key):
                entry[key] = for_run(entry[key])
        if entry.get("save_target") and not Path(entry["save_target"]).resolve().is_relative_to(run_path.resolve()):
            raise ValueError("Set save_target inside {output} to stage a fresh save copy.")
        frame = platform_option(values, "platform_frame_csv", values.get("frame_csv"))
        if frame:
            frame_path = (cwd / for_run(frame)).resolve()
            if frame_path.exists():
                raise ValueError("The frame CSV already exists. Use a unique path such as {output}/{run}-frames.csv.")
            if frame_path in captures:
                raise ValueError("Queue entries need different frame CSV paths. Include {run} in each path.")
            captures.add(frame_path)
            entry["platform_frame_csv"] = {PLATFORM: str(frame_path)}
            tool = platform_option(values, "platform_capture_tools", values.get("capture_tool", "Frame CSV"))
            entry["platform_capture_tools"] = {PLATFORM: tool}
        entries.append(entry)
    return entries


def custom_operation(project, runner, operation, log):
    root, manifest = custom_fields(project)
    work = validate_paths(project, game_required=False)
    values = manifest.get(operation, {})
    source = project["source"].strip()
    remote = source.startswith("https://")
    if remote:
        url = urlsplit(source)
        if not url.hostname or url.username or any(c.isspace() for c in source):
            raise ValueError("Enter an HTTPS Git URL without credentials.")
    elif source and not (Path(source).is_absolute() and Path(source).is_dir()):
        raise ValueError("Choose a local source folder or enter an HTTPS Git URL.")
    clone = work / ".benchstudio-source" / root.name
    stage = clone if remote else Path(source or root)
    run_path = work / "benchmark-results" / root.name / (
        datetime.now().strftime("%Y-%m-%d_%H%M%S") + "-" + uuid.uuid4().hex[:6])
    locations = {"source": str(stage), "build": str(work), "game": project["game"],
                 "game_dir": str(Path(project["game"]).parent) if project["game"] else str(work),
                 "kit": str(root), "output": str(run_path)}

    def expand(value, run_id="capture"):
        return re.sub(r"\{(source|build|game|game_dir|kit|output|run)\}",
                      lambda m: run_id if m[1] == "run" else locations[m[1]], value)

    if operation == "build":
        args, cwd, env = native_command(values, expand, [])
    work.mkdir(parents=True, exist_ok=True)
    if operation == "build" and remote:
        ref = project["ref"].strip()
        git = ["git", "-C", str(stage)]
        if stage.exists():
            existing = subprocess.check_output([*git, "remote", "get-url", "origin"],
                                               text=True, creationflags=HIDDEN, env=native_environment()).strip()
            if existing != source:
                raise ValueError(f"The source URL changed. Choose a new build folder or move {stage}.")
            run_logged([*git, "fetch", "origin"], work, {}, log)
        else:
            stage.parent.mkdir(parents=True, exist_ok=True)
            run_logged(["git", "clone", "--", source, str(stage)], work, {}, log)
        if ref:
            revision = subprocess.check_output([*git, "rev-parse", "--verify", "--end-of-options",
                                                ref + "^{commit}"], text=True, creationflags=HIDDEN,
                                               env=native_environment()).strip()
            run_logged([*git, "checkout", "--detach", revision], work, {}, log)
        else:
            run_logged([*git, "checkout", "--detach", "origin/HEAD"], work, {}, log)
    if operation == "build":
        if not cwd.is_dir():
            raise ValueError(f"The command working folder does not exist: {cwd}")
        run_logged(args, cwd, env, log)
        return
    zip_destination = check_zip_output(project)
    if not runner.is_file():
        raise ValueError("The bundled UniversalFAIRkit runner is missing.")
    interval = float(manifest.get("sample_interval_seconds", 1))
    if not math.isfinite(interval) or interval <= 0:
        raise ValueError("Use a positive sampling interval.")
    runs = custom_runs(manifest)
    only = project.get("only", "")
    if only:
        if only not in runs:
            raise ValueError("Choose an enabled benchmark run from the queue.")
        runs = {only: runs[only]}
    if not runs:
        raise ValueError("Enable at least one benchmark run in benchkit.json.")
    entries = collector_entries(runs, expand, run_path)
    run_path.mkdir(parents=True)
    config = run_path / "config.json"
    write_json(config, {"results_dir": str(run_path), "sample_interval_seconds": interval, "runs": entries})
    if getattr(sys, "frozen", False):
        # The windowed executable has no Python console streams. Its collector mode opens the job log itself.
        log.write(b"> Starting the bundled UniversalFAIRkit collector\n")
        child = subprocess.run([sys.executable, "--collect", str(runner), str(config), str(log.name)],
                               cwd=run_path, check=False)
        if child.returncode:
            raise RuntimeError(f"The collector exited with code {child.returncode}. See the job log.")
    else:
        run_logged([sys.executable, str(runner), "--config", str(config)], run_path, {}, log)
    if zip_destination:
        archives = [run_path / f"{entry['id']}.zip" for entry in entries]
        if copy_result_zips(archives, zip_destination / run_path.name) != len(archives):
            raise RuntimeError("The collector did not produce every ZIP. See the job log.")


def run_logged(args, cwd, env, log):
    log.write(("> " + (subprocess.list2cmdline(args) if WINDOWS else shlex.join(args)) + "\n").encode("utf-8"))
    child = subprocess.run(args, cwd=cwd, env=native_environment(env), stdout=log, stderr=subprocess.STDOUT,
                           creationflags=HIDDEN, check=False)
    if child.returncode:
        raise RuntimeError(f"{Path(args[0]).name} exited with code {child.returncode}. See the job log.")


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) and result >= 0 else None
    except (TypeError, ValueError):
        return None


def csv_series(raw, x, y):
    if raw is None:
        return []
    points = []
    for row in csv.DictReader(io.StringIO(raw)):
        t, v = number(row.get(x)), number(row.get(y))
        if t is not None and v is not None:
            points.append((t, v))
    return points


def result_records(file_names, read, group, run):
    records = []
    for name in sorted(set(file_names) & {"openworld.json", "openworld-rtoff.json", "prologue.json", "run.json"}):
        try:
            raw = read(name)
            summary = json.loads(raw) if raw else None
        except (ValueError, UnicodeError, OSError, zipfile.BadZipFile):
            continue
        if not isinstance(summary, dict):
            continue
        tag = name.removesuffix(".json")
        frame = summary.get("frame_times") or {}
        game_trace = [] if tag == "run" else csv_series(read(tag + ".csv"), "t", "fps")
        memory_trace = (csv_series(read("samples.csv"), "elapsed_s", "process_rss_mib") if tag == "run"
                        else csv_series(read(tag + ".mem.csv"), "t", "game_ws_mb"))
        memory = [value for _, value in memory_trace]
        record = {"label": f"{run} / {tag}", "scope": group, "pass": tag,
                  "capture": number(frame.get("avg_fps", summary.get("frametime_avg_fps"))),
                  "game": number(summary.get("avg_fps")),
                  "p99": number(frame.get("p99_ms", summary.get("p99_ms"))),
                  "ram": number(summary.get("ram_ws_peak_mb", max(memory, default=None))),
                  "game_trace": game_trace, "ram_trace": memory_trace,
                  "status": ("Crashed" if summary.get("crashed") else
                             "World not reached" if summary.get("reached_world") is False else
                             f"Exit {summary['exit_code']}" if summary.get("exit_code") else "Recorded")}
        for key in ("watched_pid", "watched_proc", "last_title"):
            if key in summary:
                record[key] = summary[key]
        records.append(record)
    return records


def _attach_gate_extras(records, extras):
    if not extras or not records:
        return records
    for record in records:
        record["gates"] = dict(extras.get("gates") or {})
        record["gate_overall"] = extras.get("gate_overall", "")
        record["console_values_held"] = extras.get("console_values_held")
        record["fairbench"] = {"gate_receipt": extras.get("gate_receipt", {}), "fair": extras.get("fair", {}),
                               "results_screen": extras.get("results_screen", {})}
    return records


def folder_results(folder, scope, label=""):
    if not folder.is_dir():
        return []
    def load(name):
        try:
            return read_text(folder / name)
        except (UnicodeError, OSError):
            return None
    records = result_records((p.name for p in folder.iterdir() if p.is_file()), load, scope, label or folder.name)
    return _attach_gate_extras(records, read_fairbench_gates(folder))


def zip_results(path):
    with zipfile.ZipFile(path) as archive:
        parents = {}
        for entry in archive.infolist():
            if not entry.is_dir():
                part = PurePosixPath(entry.filename)
                parents.setdefault(part.parent, {})[part.name] = entry
        output = []
        for parent, names in parents.items():
            def load(name):
                entry = names.get(name)
                if not entry or entry.file_size > 32 * 1024 * 1024:
                    return None
                return archive.read(entry).decode("utf-8-sig", errors="replace")
            suffix = "" if parent == PurePosixPath(".") else f" / {parent.name}"
            output.extend(result_records(names, load, "Imported", path.stem + suffix))
    return _attach_gate_extras(output, read_fairbench_gates(path))


def results(project):
    root = Path(project["root"])
    all_results = []
    if project["mode"] == "activity":
        sessions = [("Current", root / "results")]
        sessions.extend((folder.name, folder / "results") for folder in sorted((root / "old-results").glob("*")))
        for scope, directory in sessions:
            for folder in sorted(directory.glob("*")):
                all_results.extend(folder_results(folder, scope))
    elif project["build_dir"]:
        work = Path(project["build_dir"]) / "benchmark-results" / root.name
        for folder in sorted(work.glob("*/*")):
            if folder.is_dir():
                label = folder.parent.name if folder.name == "capture" else f"{folder.parent.name} / {folder.name}"
                all_results.extend(folder_results(folder, "Custom runs", label))
    for name in project.get("imports", []):
        try:
            all_results.extend(zip_results(Path(name)))
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    return all_results


def _sha_record(key, name, category, path, status, actual="", expected="", detail=""):
    assert status in SHA_STATUSES
    return {
        "key": key,
        "name": name,
        "category": category,
        "path": str(path) if path else "",
        "status": status,
        "actual": actual,
        "expected": expected,
        "detail": detail,
    }


def _check_file_sha(key, name, category, path, expected="", recorded="", missing_detail="File not found"):
    target = Path(path) if path else None
    if target is None or not target.is_file():
        return _sha_record(key, name, category, target, "missing", "", expected or recorded, missing_detail)
    actual = file_sha256(target)
    if expected:
        ok = actual == expected
        status = "verified" if ok else "mismatch"
        detail = "Matches expected SHA-256" if ok else f"Expected {expected[:12]}â€¦"
        return _sha_record(key, name, category, target, status, actual, expected, detail)
    if recorded:
        ok = actual == recorded
        status = "verified" if ok else "modified"
        detail = "Matches build-time SHA-256" if ok else "Changed since build completed"
        return _sha_record(key, name, category, target, status, actual, recorded, detail)
    return _sha_record(key, name, category, target, "unpinned", actual, "", "No expected SHA-256 pinned yet")


def _check_presentmon_shas(project, root, manifest, expected_map):
    records = []
    kit_pm = root / "tools" / "PresentMon.exe"
    official_pm = manifest.get("presentmon", "")
    records.append(_check_file_sha(
        "presentmon", "PresentMon.exe (kit)", "Tool", kit_pm,
        expected=expected_map.get("presentmon") or official_pm,
        missing_detail="Not downloaded yet",
    ))
    custom_pm = (project.get("presentmon") or "").strip()
    if custom_pm:
        custom_path = Path(custom_pm)
        try:
            same = custom_path.resolve() == kit_pm.resolve()
        except OSError:
            same = False
        if not same:
            records.append(_check_file_sha(
                "presentmon_custom", f"PresentMon ({custom_path.name})", "Tool", custom_path,
                expected=expected_map.get("presentmon_custom") or official_pm,
            ))
    return records


def _check_runtime_shas(work, manifest, has_installed):
    records = []
    if not work:
        return records
    runtimes_dir = work / "runtimes"
    if runtimes_dir.is_dir() or has_installed:
        for rel, sha in manifest.get("runtime_files", {}).items():
            records.append(_check_file_sha(
                f"runtime:{rel}", rel, "Runtime DLL", runtimes_dir / rel,
                expected=sha, missing_detail="Not downloaded yet",
            ))
    downloads_dir = work / "downloads"
    for fname, sha in manifest.get("archives", {}).items():
        archive_path = downloads_dir / fname
        if archive_path.is_file():
            records.append(_check_file_sha(
                f"archive:{fname}", fname, "Archive", archive_path, expected=sha,
            ))
    return records


def _check_git_commit_sha(work, slug, row, info):
    src_dir = work / f"{slug}-src"
    git = shutil.which("git")
    if not (src_dir / ".git").exists() or not git:
        return None
    expected_commit = str(info.get("commit") or "").strip().lower()
    pinned_ref = row[3].strip().lower() if len(row) > 3 else ""
    if re.fullmatch(r"[0-9a-f]{40,64}", pinned_ref):
        expected_commit = pinned_ref
    try:
        res = subprocess.run([git, "-C", str(src_dir), "rev-parse", "HEAD"], timeout=8, check=False,
                             capture_output=True, text=True, creationflags=HIDDEN)
    except (OSError, subprocess.SubprocessError) as error:
        return _sha_record(f"build_commit:{slug}", f"{row[1]} (git HEAD)", "Build commit", src_dir,
                           "mismatch", "", expected_commit, f"Git check failed: {error}")
    actual_commit = res.stdout.strip().lower() if res.returncode == 0 else ""
    if res.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40,64}", actual_commit):
        return _sha_record(f"build_commit:{slug}", f"{row[1]} (git HEAD)", "Build commit", src_dir,
                           "mismatch", actual_commit, expected_commit, "Could not read git HEAD commit")
    if not expected_commit:
        return _sha_record(f"build_commit:{slug}", f"{row[1]} (git HEAD)", "Build commit", src_dir,
                           "unpinned", actual_commit, "", "No recorded commit SHA")
    ok = actual_commit == expected_commit
    detail = "Matches recorded commit" if ok else f"Expected {expected_commit[:12]}â€¦"
    return _sha_record(f"build_commit:{slug}", f"{row[1]} (git HEAD)", "Build commit", src_dir,
                       "verified" if ok else "mismatch", actual_commit, expected_commit, detail)


def _matches_cached_agility(work, path):
    """A D3D12 runtime file Studio installed for the version the build exports (NuGet-verified cache)."""
    path = Path(path)
    if not path.is_file() or path.name not in AGILITY_FILES:
        return False
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return any(hashlib.sha256(cached.read_bytes()).hexdigest() == digest
               for cached in (Path(work) / "runtimes").glob(f"D3D12-1.*/{path.name}") if cached.is_file())


def _check_build_runtime_dlls(work, slug, display, manifest):
    run_dir = work / f"{slug}-run"
    d3d12_dir = work / f"{slug}-src" / "target" / "release" / "D3D12"
    runtime_map = manifest.get("runtime_files", {})
    if run_dir.is_dir():
        pairs = list(runtime_map.items())
        base_dir = run_dir
    elif d3d12_dir.is_dir():
        pairs = [(rel, sha) for rel, sha in runtime_map.items() if rel.startswith("D3D12\\")]
        base_dir = work / f"{slug}-src" / "target" / "release"
    else:
        return []
    if not pairs:
        return []
    failures = []
    for rel, sha in pairs:
        rec = _check_file_sha(f"build_dll:{slug}:{rel}", f"{display} Â· {rel}", "Build DLL",
                              base_dir / rel, expected=sha)
        if rec["status"] != "verified" and _matches_cached_agility(work, base_dir / rel):
            continue
        if rec["status"] != "verified":
            failures.append(rec)
    if failures:
        return failures
    return [_sha_record(f"build_dlls:{slug}", f"{display} runtime DLLs ({len(pairs)}/{len(pairs)})",
                        "Build DLL", base_dir, "verified", "", "", "All copied runtime DLLs match SHA-256")]


def _check_build_shas(project, root, work, manifest, expected_map, slugs=None):
    if not work:
        return []
    records = []
    allowed = set(slugs) if slugs is not None else None
    for row in catalog(root)[:MAX_SCAN_ITEMS]:
        slug, display = row[0], row[1]
        if allowed is not None and slug not in allowed:
            continue
        info = installed_build(work, slug)
        if not info:
            continue
        exe_path = build_executable(work, slug, info)
        records.append(_check_file_sha(
            f"build:{slug}", f"{display} ({exe_path.name})", "Build", exe_path,
            expected=expected_map.get(f"build:{slug}", ""),
            recorded=str(info.get("exeSha256") or "").upper(),
        ))
        commit_rec = _check_git_commit_sha(work, slug, row, info)
        if commit_rec:
            records.append(commit_rec)
        records.extend(_check_build_runtime_dlls(work, slug, display, manifest))
    return records


def verify_project_shas(project, slugs=None):
    if not isinstance(project, dict) or not project.get("root"):
        raise ValueError("Invalid project configuration.")
    expected_map = project.get("expected_sha256") or {}
    records = []
    if project.get("mode") == "activity":
        root = Path(project["root"])
        manifest = activity_sha_manifest(root)
        raw_work = (project.get("build_dir") or "").strip()
        work = Path(raw_work) if raw_work and Path(raw_work).is_absolute() else None
        has_installed = bool(work and any(installed_build(work, row[0]) for row in catalog(root)[:MAX_SCAN_ITEMS]))
        records.extend(_check_presentmon_shas(project, root, manifest, expected_map))
        records.extend(_check_runtime_shas(work, manifest, has_installed))
        records.extend(_check_build_shas(project, root, work, manifest, expected_map, slugs))
    game_path = (project.get("game") or "").strip()
    if game_path:
        exe = Path(game_path)
        records.append(_check_file_sha("game", f"Game ({exe.name})", "Game", exe,
                                       expected=expected_map.get("game", "")))
    assert len(records) <= MAX_SCAN_ITEMS
    return records


def find_defender():
    program_data = Path(os.environ.get("ProgramData", r"C:\ProgramData"))
    platform_root = program_data / "Microsoft" / "Windows Defender" / "Platform"
    if platform_root.is_dir():
        versions = sorted((p for p in platform_root.iterdir() if p.is_dir()),
                          key=lambda p: p.name, reverse=True)[:64]
        for folder in versions:
            candidate = folder / "MpCmdRun.exe"
            if candidate.is_file():
                return candidate
    fallback = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe"
    return fallback if fallback.is_file() else None


def _classify_defender_result(returncode, combined):
    if returncode == 0:
        status, detail = "clean", "No threats found (Windows Defender)"
    elif returncode == 2:
        lower = combined.lower()
        is_threat = (bool(re.search(r"found\s+[1-9]\d*\s+threat", lower))
                     or "list of threats" in lower
                     or ("threat" in lower and "no threats" not in lower))
        if is_threat:
            status, detail = "threat", "Threat detected by Windows Defender (remediation disabled)"
        else:
            lines = [line.strip() for line in combined.splitlines() if line.strip()]
            status = "error"
            detail = lines[-1] if lines else "Windows Defender could not complete the scan (exit 2)."
    else:
        status = "error"
        detail = f"Windows Defender exited with code {returncode}."
    assert status in DEFENDER_STATUSES
    return status, detail


def scan_malware_defender(target, timeout=180):
    if timeout <= 0:
        raise ValueError("Defender scan timeout must be positive.")
    target_path = Path(target)
    defender = find_defender()
    if defender is None:
        result = {"path": str(target_path), "status": "unavailable",
                  "detail": "Windows Defender (MpCmdRun.exe) was not found.", "output": ""}
    elif not target_path.exists():
        result = {"path": str(target_path), "status": "error",
                  "detail": "Target path does not exist.", "output": ""}
    else:
        args = [str(defender), "-Scan", "-ScanType", "3", "-File", str(target_path), "-DisableRemediation"]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                                  check=False, creationflags=HIDDEN)
            combined = "\n".join(part for part in (proc.stdout, proc.stderr) if part).strip()
            status, detail = _classify_defender_result(proc.returncode, combined)
            result = {"path": str(target_path), "status": status, "detail": detail, "output": combined}
        except (OSError, subprocess.SubprocessError) as error:
            result = {"path": str(target_path), "status": "error",
                      "detail": f"Defender scan failed: {error}", "output": ""}
    assert result["status"] in DEFENDER_STATUSES
    return result


# ---------------------------------------------------------------------------
# actiVIty connection: claimed assignments, claim-run preparation, and
# on-device scrubbed drafts. Everything here is opt-in (see
# docs/TELEMETRY-SCHEMA.md): with connect_activity OFF no socket is opened.
# ---------------------------------------------------------------------------

DRAFT_STATUSES = frozenset({"pending", "sent", "dead_expired", "quarantined", "override_needed"})
DRAFT_DUMP_EXTS = frozenset({".dmp", ".mdmp", ".etl", ".evtx"})
SCREENSHOT_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"})
_SENT_LOG_NAME = "sent-log.json"


def _epoch_of(value):
    """Epoch seconds for an expires_at value (ISO string, epoch number, or datetime)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.astimezone()
        return moment.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None
    if not parsed.tzinfo:
        parsed = parsed.astimezone()
    return parsed.timestamp()


def _iso_of(value):
    epoch = _epoch_of(value)
    if epoch is None:
        return str(value) if value not in (None, "") else None
    return datetime.fromtimestamp(epoch, tz=timezone.utc).astimezone().isoformat()


def _now_epoch(now=None):
    if now is None:
        return datetime.now().timestamp()
    if isinstance(now, datetime):
        return _epoch_of(now)
    epoch = _epoch_of(now)
    return epoch if epoch is not None else datetime.now().timestamp()


def expand_claim_consoles(console):
    """Claim console value -> ['S'], ['X'], or ['S', 'X'] (BOTH / S+X / lists)."""
    if isinstance(console, (list, tuple, set)):
        out = []
        for item in console:
            for token in expand_claim_consoles(item):
                if token not in out:
                    out.append(token)
        return out
    text = str(console or "").strip().upper()
    if text in ("BOTH", "S+X", "SX", "X+S", "ALL"):
        return ["S", "X"]
    if text in ("S", "SERIES-S", "SERIES S", "SCARLETT_S"):
        return ["S"]
    if text in ("X", "SERIES-X", "SERIES X", "SCARLETT_X"):
        return ["X"]
    return []


def claim_console_label(console):
    consoles = console if isinstance(console, list) else expand_claim_consoles(console)
    if consoles == ["S", "X"]:
        return "S+X"
    return consoles[0] if consoles else ""


def normalize_assignment(raw):
    """Normalize one /luna/assignments entry; keep server fields, add derived ones."""
    raw = raw if isinstance(raw, dict) else {}
    consoles = expand_claim_consoles(raw.get("console") or raw.get("consoles") or raw.get("claimed_console"))
    owner, repo = str(raw.get("owner") or ""), str(raw.get("repo") or "")
    out = dict(raw)
    out.update({
        "claim_id": raw.get("claim_id", ""),
        "build_id": raw.get("build_id", ""),
        "owner": owner,
        "repo": repo,
        "repo_url": str(raw.get("repo_url") or ""),
        "build_label": f"{owner}/{repo}" if owner or repo else str(raw.get("build_label") or ""),
        "console": raw.get("console", ""),
        "consoles": consoles,
        "console_label": claim_console_label(consoles),
        "run_code": str(raw.get("run_code") or ""),
        "snapshot_tag": str(raw.get("snapshot_tag") or ""),
        "snapshot_commit": str(raw.get("snapshot_commit") or ""),
        "expires_at": raw.get("expires_at"),
        "expires_at_iso": _iso_of(raw.get("expires_at")),
    })
    return out


def claim_countdown_text(assignment, now=None):
    """Human countdown to a claim/draft expiry ('expires in 3h 12m', 'expired')."""
    epoch = _epoch_of((assignment or {}).get("expires_at"))
    if epoch is None:
        return "no expiry set"
    remaining = int(epoch - _now_epoch(now))
    if remaining <= 0:
        return "expired"
    days, remaining = divmod(remaining, 86400)
    hours, remaining = divmod(remaining, 3600)
    minutes, seconds = divmod(remaining, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    if not days and not hours and seconds and minutes < 1:
        parts.append(f"{seconds}s")
    return "expires in " + " ".join(parts)


def assignments_from_payload(payload):
    """Claimed tests only: exactly what the server assignment feed returned."""
    if not isinstance(payload, dict):
        return []
    items = payload.get("assignments") or []
    return [normalize_assignment(item) for item in items if isinstance(item, dict)]


def fetch_claimed_assignments(settings_or_state=None, *, opener=None, timeout=10):
    """Fetch claimed assignments for the linked tester. Opt-in gated."""
    settings = _settings_view(settings_or_state)
    if not settings.get("connect_activity"):
        raise activity_client.OptInRequired(
            "actiVIty connection is OFF (connect_activity=False); refusing to fetch assignments.")
    if not settings.get("api_base_url") or not settings.get("paired_token"):
        raise ValueError("Link Luna to actiVIty in Settings before fetching claimed assignments.")
    payload = activity_client.fetch_assignments(
        settings["api_base_url"], settings["paired_token"], settings=settings,
        connect_activity=True, timeout=timeout, opener=opener)
    if isinstance(settings_or_state, dict) and isinstance(settings_or_state.get("activity_settings"), dict):
        if payload.get("discord_id"):
            settings_or_state["activity_settings"]["paired_discord_id"] = str(payload["discord_id"])
    return assignments_from_payload(payload)


def link_activity(state, code, *, base_url=None, device_label=None, transparency_accepted=False, opener=None):
    """Redeem a one-time pairing code. Requires opt-in + transparency acceptance."""
    settings = activity_settings(state if isinstance(state, dict) else {})
    if not settings.get("connect_activity"):
        raise activity_client.OptInRequired(
            "actiVIty connection is OFF (connect_activity=False); refusing to link.")
    if not (transparency_accepted or settings.get("transparency_accepted")):
        raise activity_client.TransparencyRequired(
            "Transparency screen must be accepted before linking Luna to actiVIty.")
    base = str(base_url or settings.get("api_base_url") or "").strip()
    if not base:
        raise ValueError("Enter the actiVIty server URL in Settings first.")
    payload = activity_client.pair(
        base, str(code or ""), str(device_label or settings.get("device_label") or "Luna Desktop"),
        settings=settings, connect_activity=True, transparency_accepted=True, opener=opener)
    settings["api_base_url"] = base
    settings["paired_token"] = str(payload.get("token") or "")
    settings["paired_discord_id"] = str(payload.get("discord_id") or "")
    settings["transparency_accepted"] = True
    if isinstance(state, dict):
        state["activity_settings"] = settings
    return payload


def unlink_activity(state, *, opener=None):
    """Best-effort server unlink (only when connect_activity ON); always clears locally."""
    settings = activity_settings(state if isinstance(state, dict) else {})
    result = {"unlinked": True, "local_only": True}
    if settings.get("connect_activity") and settings.get("paired_token") and settings.get("api_base_url"):
        try:
            payload = activity_client.unlink(
                settings["api_base_url"], settings["paired_token"], settings=settings,
                connect_activity=True, opener=opener)
            result = {"unlinked": True, "local_only": False, "server": payload}
        except Exception as error:  # best-effort: local unlink still happens
            result["server_error"] = str(error)
    settings["paired_token"] = ""
    settings["paired_discord_id"] = ""
    settings["transparency_accepted"] = False
    if isinstance(state, dict):
        state["activity_settings"] = settings
    return result


def verify_sha256(path, expected_sha256=""):
    """Verify a file against an expected SHA-256. Returns a status dict."""
    expected = normalize_sha256(expected_sha256).lower() if str(expected_sha256 or "").strip() else ""
    target = Path(path) if path else None
    if target is None or not target.is_file():
        return {"path": str(target or ""), "expected": expected, "actual": "",
                "status": "missing", "ok": False, "verified": False}
    actual = file_sha256(target).lower()
    if not expected:
        status = "unpinned"
    elif actual == expected:
        status = "verified"
    else:
        status = "mismatch"
    return {"path": str(target), "expected": expected, "actual": actual,
            "status": status, "ok": status == "verified", "verified": status == "verified"}


def build_defender_scan_command(path, defender=None):
    """MpCmdRun scan command for a file, or None when Defender is unavailable."""
    exe = Path(defender) if defender else find_defender()
    if exe is None:
        return None
    return [str(exe), "-Scan", "-ScanType", "3", "-File", str(path), "-DisableRemediation"]


def run_defender_scan(path, *, defender_runner=None):
    """Windows Defender scan with graceful skipped status off Windows / without Defender."""
    command = build_defender_scan_command(path) if WINDOWS else None
    if not WINDOWS:
        return {"status": "skipped", "path": str(path), "command": command,
                "detail": "Windows Defender scan is only available on Windows.", "output": ""}
    if command is None:
        return {"status": "skipped", "path": str(path), "command": None,
                "detail": "Windows Defender (MpCmdRun.exe) was not found.", "output": ""}
    if defender_runner is not None:
        outcome = defender_runner(list(command))
        if isinstance(outcome, dict):
            status = str(outcome.get("status") or "error")
            if status == "unavailable":
                status = "skipped"
            return {"status": status, "path": str(path), "command": command,
                    "detail": str(outcome.get("detail") or status),
                    "output": str(outcome.get("output") or "")}
        if isinstance(outcome, (list, tuple)) and len(outcome) == 2:
            status, detail = _classify_defender_result(int(outcome[0]), str(outcome[1]))
            return {"status": status, "path": str(path), "command": command,
                    "detail": detail, "output": str(outcome[1])}
        returncode = int(getattr(outcome, "returncode", 1))
        combined = "\n".join(str(p) for p in (getattr(outcome, "stdout", ""), getattr(outcome, "stderr", "")) if p)
        status, detail = _classify_defender_result(returncode, combined)
        return {"status": status, "path": str(path), "command": command,
                "detail": detail, "output": combined}
    result = scan_malware_defender(path)
    status = "skipped" if result["status"] == "unavailable" else result["status"]
    return {"status": status, "path": str(path), "command": command,
            "detail": result.get("detail", ""), "output": result.get("output", "")}


def resolve_claim_snapshot(assignment):
    """Pin the claimed release snapshot (commit preferred, tag fallback)."""
    item = normalize_assignment(assignment)
    ref = item.get("snapshot_commit") or item.get("snapshot_tag") or ""
    return {"tag": item.get("snapshot_tag", ""), "commit": item.get("snapshot_commit", ""),
            "ref": ref, "repo_url": item.get("repo_url", ""), "owner": item.get("owner", ""),
            "repo": item.get("repo", ""), "build_label": item.get("build_label", "")}


def claim_launch_profiles(assignment):
    """Per-console launch profiles: S-only, X-only, or both, never the other console."""
    item = normalize_assignment(assignment)
    return [{"console": console, "profile": f"series-{console.lower()}",
             "run_code": item.get("run_code", ""),
             "launch_args": {"Profile": f"series-{console.lower()}", "RunCode": item.get("run_code", "")}}
            for console in item.get("consoles", [])]


def prepare_claim_run(assignment, artifact_path=None, expected_sha256="", *, download=None,
                      download_url="", run_defender=True, defender_runner=None, project=None):
    """Prepare a claimed test run: pin snapshot, verify SHA-256, Defender scan,
    inject the claim run code, and produce per-console launch profiles."""
    item = normalize_assignment(assignment)
    if not item.get("consoles"):
        raise ValueError("Claimed assignment has no recognised console (expected S, X, or S+X).")
    artifact = str(artifact_path or "")
    if not artifact and download is not None:
        url = download_url or str(item.get("download_url") or item.get("url") or "")
        if url:
            artifact = str(download(url) or "")
    sha = verify_sha256(artifact, expected_sha256 or item.get("sha256") or item.get("expected_sha256") or "") \
        if artifact else {"path": "", "expected": "", "actual": "", "status": "unpinned",
                          "ok": False, "verified": False}
    if sha["status"] == "mismatch":
        raise ValueError(f"SHA-256 mismatch for claimed snapshot artifact: {artifact}")
    if run_defender and artifact:
        defender = run_defender_scan(artifact, defender_runner=defender_runner)
    else:
        defender = {"status": "skipped", "path": artifact, "command": None,
                    "detail": "No artifact to scan." if not artifact else "Defender scan disabled.",
                    "output": ""}
    if defender.get("status") == "threat":
        raise ValueError(f"Windows Defender reported a threat in the claimed snapshot: {artifact}")
    run_code = item.get("run_code", "")
    return {
        "assignment": item,
        "run_code": run_code,
        "consoles": item["consoles"],
        "console_label": item["console_label"],
        "profiles": claim_launch_profiles(item),
        "profile_names": [p["profile"] for p in claim_launch_profiles(item)],
        "snapshot": resolve_claim_snapshot(item),
        "artifact_path": artifact,
        "sha256": sha,
        "defender": defender,
        "environment": {"ACTIVITY_RUN_CODE": run_code, "LUNA_RUN_CODE": run_code},
    }


def drafts_root(data_dir=None):
    return (Path(data_dir) / "drafts") if data_dir else (DATA / "drafts")


def _draft_dir(draft_id, data_dir=None):
    return drafts_root(data_dir) / str(draft_id)


def _manifest_path(draft_id, data_dir=None):
    return _draft_dir(draft_id, data_dir) / "manifest.json"


def save_draft(draft, data_dir=None):
    folder = _draft_dir(draft["draft_id"], data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    write_json(folder / "manifest.json", draft)
    return draft


def load_draft(draft_id, data_dir=None):
    return read_json(_manifest_path(draft_id, data_dir))


def draft_is_expired(draft, now=None):
    epoch = _epoch_of((draft or {}).get("expires_at"))
    return epoch is not None and epoch < _now_epoch(now)


def refresh_draft_expiry(draft, now=None, *, data_dir=None, persist=True):
    """Flip an unsent pending draft past its claim expiry to dead_expired."""
    if draft and draft.get("status") == "pending" and draft_is_expired(draft, now):
        draft["status"] = "dead_expired"
        if persist:
            save_draft(draft, data_dir)
    return draft


def list_drafts(data_dir=None, now=None):
    root = drafts_root(data_dir)
    if not root.is_dir():
        return []
    drafts = []
    for folder in sorted(root.iterdir()):
        if folder.is_dir():
            manifest = read_json(folder / "manifest.json")
            if isinstance(manifest, dict) and manifest.get("draft_id"):
                drafts.append(refresh_draft_expiry(manifest, now, data_dir=data_dir))
    drafts.sort(key=lambda d: str(d.get("created_at") or ""), reverse=True)
    return drafts


def draft_replacement_counts(draft):
    totals = {}
    for entry in (draft or {}).get("files", {}).values():
        if isinstance(entry, dict):
            for key, value in (entry.get("counts") or {}).items():
                totals[key] = totals.get(key, 0) + int(value or 0)
    return totals


_REPLACEMENT_LABELS = {
    "folder_paths": "paths redacted",
    "user_fields": "usernames redacted",
    "emails": "emails redacted",
    "tokens": "tokens redacted",
    "network_ids": "network ids redacted",
}


def draft_replacement_summary(draft):
    totals = draft_replacement_counts(draft)
    parts = [f"{totals[key]} {_REPLACEMENT_LABELS[key]}" for key in _REPLACEMENT_LABELS if totals.get(key)]
    return ", ".join(parts) if parts else "no replacements"


def _draft_source_entries(source):
    source = Path(source)
    if source.is_dir():
        entries = []
        for item in sorted(source.rglob("*")):
            if item.is_file():
                entries.append((item.relative_to(source).as_posix(), item.read_bytes()))
        return entries, "folder"
    if source.is_file() and source.suffix.lower() == ".zip":
        entries = []
        with zipfile.ZipFile(source) as archive:
            for info in archive.infolist():
                if not info.is_dir():
                    entries.append((scrub._sanitize_zip_member_name(info.filename), archive.read(info)))
        return entries, "zip"
    if source.is_file():
        return [(source.name, source.read_bytes())], "file"
    raise FileNotFoundError(f"Draft source not found: {source}")


def build_scrubbed_draft(source, *, run_code="", console="", claimed_console=None, expires_at=None,
                         crashed=False, send_screenshots=None, settings=None, draft_id=None,
                         data_dir=None, now=None):
    """Build and persist a scrubbed on-device draft from a run ZIP or folder.

    Runs scrub.py rules locally, strips dumps (always) and screenshots
    (unless send_screenshots is explicitly True), computes per-file
    replacement counts, saves under drafts/<draft_id>/, and runs a pre-send
    scan_payload_for_pii check before anything can be uploaded.
    """
    settings_view = _settings_view(settings)
    if send_screenshots is None:
        send_screenshots = bool(settings_view.get("send_screenshots", False))
    send_screenshots = bool(send_screenshots)
    entries, source_kind = _draft_source_entries(source)
    consoles = expand_claim_consoles(claimed_console or console)
    files = {}
    stripped = []
    archive_entries = []
    pc_info = {}
    total = 0
    for name, data in entries:
        ext = Path(name).suffix.lower()
        base = Path(name).name.lower()
        if ext in DRAFT_DUMP_EXTS:
            stripped.append(name)
            continue
        if ext in SCREENSHOT_EXTS and not send_screenshots:
            stripped.append(name)
            continue
        counts = {}
        content = None
        out_data = data
        if ext == ".zip":
            try:
                scrubbed, report = scrub.scrub_zip_bytes(data)
                out_data = scrubbed
                for sub in report.values():
                    for key, value in sub.items():
                        counts[key] = counts.get(key, 0) + int(value or 0)
            except ValueError:
                stripped.append(name)
                continue
        elif base == "pc-info.json":
            text = scrub._decode_text_bytes(data)
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                cleaned, counts = scrub.scrub_pc_info(parsed)
                pc_info = cleaned
                content = json.dumps(cleaned, indent=2, ensure_ascii=False)
            else:
                content, counts = scrub.scrub_text(text)
            out_data = content.encode("utf-8")
        elif ext in scrub.TEXT_EXTS or data.startswith((b"\xff\xfe", b"\xfe\xff")) \
                or (ext not in scrub.BINARY_EXTS and b"\x00" not in data[:512]):
            content, counts = scrub.scrub_text(scrub._decode_text_bytes(data))
            out_data = content.encode("utf-8")
        count = sum(int(v or 0) for v in counts.values())
        total += count
        files[name] = {"count": count, "counts": dict(counts), "content": content}
        archive_entries.append((name, out_data))
    created = datetime.fromtimestamp(_now_epoch(now)).astimezone().isoformat()
    identifier = str(draft_id or f"draft-{uuid.uuid4().hex[:12]}")
    identifier = re.sub(r"[^A-Za-z0-9._-]+", "-", identifier).strip("-._") or f"draft-{uuid.uuid4().hex[:12]}"
    payload = {
        "files": {name: entry["content"] for name, entry in files.items() if entry.get("content") is not None},
        "entries": sorted(files),
        "stripped": list(stripped),
        "source_kind": source_kind,
    }
    manifest = {
        "draft_id": identifier,
        "status": "dead_expired" if _epoch_of(expires_at) is not None and _epoch_of(expires_at) < _now_epoch(now) else "pending",
        "created_at": created,
        "run_code": str(run_code or ""),
        "console": consoles[0] if consoles else str(console or ""),
        "consoles": consoles,
        "claimed_console": claim_console_label(consoles),
        "expires_at": _iso_of(expires_at) if expires_at is not None else None,
        "crashed": bool(crashed),
        "source_path": str(source),
        "source_kind": source_kind,
        "send_screenshots": send_screenshots,
        "stripped_files": list(stripped),
        "total_replacements": total,
        "files": files,
        "pc_info": pc_info,
        "payload": payload,
        "pre_send_pii_hits": {},
        "pii_hits": None,
        "server_response": None,
    }
    manifest["pre_send_pii_hits"] = scrub.scan_payload_for_pii(
        {"payload": manifest["payload"], "pc_info": manifest["pc_info"]})
    folder = _draft_dir(identifier, data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / "draft.zip", "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in archive_entries:
            archive.writestr(name, data)
    save_draft(manifest, data_dir)
    return manifest


def ensure_crash_drafts(project=None, root=None, *, data_dir=None, settings=None, now=None):
    """Build scrubbed crash drafts for failed_runs folders that lack one yet."""
    for row in fairbench_failed_runs(root or project):
        identifier = "crash-" + re.sub(r"[^A-Za-z0-9._-]+", "-", str(row.get("name") or "run")).strip("-._")
        if load_draft(identifier, data_dir) is not None:
            continue
        try:
            build_scrubbed_draft(row["path"], crashed=True, draft_id=identifier,
                                 settings=settings, data_dir=data_dir, now=now)
        except (OSError, ValueError, zipfile.BadZipFile):
            continue
    return list_drafts(data_dir, now)


def read_sent_log(data_dir=None, limit=20):
    entries = read_json(drafts_root(data_dir) / _SENT_LOG_NAME, []) or []
    if not isinstance(entries, list):
        return []
    return list(reversed(entries))[:limit]


def append_sent_log(entry, data_dir=None):
    path = drafts_root(data_dir) / _SENT_LOG_NAME
    entries = read_json(path, []) or []
    if not isinstance(entries, list):
        entries = []
    entries.append(entry)
    write_json(path, entries)
    return entry


def _draft_upload_payload(draft):
    return {
        "run_code": str(draft.get("run_code") or ""),
        "console": str(draft.get("console") or ""),
        "crashed": bool(draft.get("crashed", False)),
        "pc_info": dict(draft.get("pc_info") or {}),
        "payload": dict(draft.get("payload") or {}),
    }


def send_draft(draft, settings=None, *, data_dir=None, now=None, upload_fn=None, opener=None, timeout=10):
    """Send one scrubbed draft. Opt-in gated; dead-expired drafts never send."""
    settings = _settings_view(settings)
    draft = dict(draft or {})
    refresh_draft_expiry(draft, now, data_dir=data_dir, persist=False)
    base_result = {"ok": False, "status": 0, "payload": {}, "error": None,
                   "quarantined": False, "pii_hits": {}, "late": False, "attempts": 0,
                   "draft": draft, "draft_id": draft.get("draft_id", "")}
    if draft.get("status") == "dead_expired":
        if draft.get("draft_id"):
            save_draft(draft, data_dir)
        return {**base_result, "blocked": "dead_expired",
                "error": "Draft expired before sending. It counts only if a Tester Lead or "
                         "Trusted accepts a logged late-draft override in Discord."}
    if draft.get("status") == "sent":
        return {**base_result, "blocked": "already_sent", "error": "Draft was already sent."}
    if not settings.get("connect_activity"):
        return {**base_result, "blocked": "connect_activity_off",
                "error": "actiVIty connection is OFF (connect_activity=False); nothing was sent."}
    if not settings.get("api_base_url") or not settings.get("paired_token"):
        return {**base_result, "blocked": "not_linked",
                "error": "Link Luna to actiVIty in Settings before sending drafts."}
    request_payload = _draft_upload_payload(draft)
    hits = scrub.scan_payload_for_pii(
        {"payload": request_payload.get("payload", {}), "pc_info": request_payload.get("pc_info", {})})
    draft["pre_send_pii_hits"] = hits
    if hits:
        if draft.get("draft_id"):
            save_draft(draft, data_dir)
        return {**base_result, "blocked": "pii_pre_send", "pii_hits": hits, "draft": draft,
                "error": f"Pre-send scrub check found private data {hits}; draft was not uploaded."}
    uploader = upload_fn or activity_client.upload_draft
    try:
        result = uploader(settings["api_base_url"], settings["paired_token"], request_payload,
                          settings=settings, connect_activity=True,
                          auto_retry=bool(settings.get("auto_send_runs", False)),
                          opener=opener, timeout=timeout)
    except TypeError:
        result = uploader(settings["api_base_url"], settings["paired_token"], request_payload)
    except activity_client.ActivityClientError as error:
        result = {"ok": False, "status": error.status, "payload": error.payload,
                  "error": str(error), "quarantined": bool(error.payload.get("quarantined")),
                  "pii_hits": error.payload.get("pii_hits") or error.payload.get("pii_counts") or {},
                  "late": bool(error.payload.get("late")), "attempts": 1}
    payload = result.get("payload") if isinstance(result.get("payload"), dict) else {}
    pii_hits = result.get("pii_hits") or payload.get("pii_hits") or payload.get("pii_counts") or {}
    quarantined = bool(result.get("quarantined") or payload.get("quarantined"))
    late = bool(result.get("late") or payload.get("late") or payload.get("awaiting_lead_override"))
    delivered = bool(result.get("ok")) and not quarantined
    draft["server_response"] = payload
    draft["pii_hits"] = pii_hits if quarantined else draft.get("pii_hits")
    if quarantined:
        draft["status"] = "quarantined"
    elif delivered and late:
        draft["status"] = "override_needed"
    elif delivered:
        draft["status"] = "sent"
    if draft.get("draft_id"):
        save_draft(draft, data_dir)
    if draft["status"] == "sent":
        append_sent_log({"draft_id": draft.get("draft_id", ""), "run_code": draft.get("run_code", ""),
                         "console": draft.get("console", ""), "crashed": bool(draft.get("crashed", False)),
                         "status": int(result.get("status") or 200),
                         "sent_at": datetime.fromtimestamp(_now_epoch(now)).astimezone().isoformat(),
                         "server_draft_id": payload.get("draft_id")}, data_dir)
    return {**result, "payload": payload, "quarantined": quarantined,
            "pii_hits": pii_hits if isinstance(pii_hits, dict) else {},
            "late": late, "draft": draft, "draft_id": draft.get("draft_id", "")}


def batch_send_pending(settings=None, *, data_dir=None, now=None, upload_fn=None, opener=None, timeout=10):
    """Send every pending, unexpired draft. Returns per-draft results and counts."""
    results = []
    sent = failed = skipped = 0
    for draft in list_drafts(data_dir, now):
        if draft.get("status") != "pending":
            skipped += 1
            continue
        result = send_draft(draft, settings, data_dir=data_dir, now=now,
                            upload_fn=upload_fn, opener=opener, timeout=timeout)
        results.append(result)
        if result.get("draft", {}).get("status") == "sent":
            sent += 1
        else:
            failed += 1
    return {"sent": sent, "failed": failed, "skipped": skipped, "results": results}


# ---------------------------------------------------------------------------
# App auto-updater (GitHub releases redirect + SHA-256 verification)
# ---------------------------------------------------------------------------

def parse_semver(value):
    match = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?", str(value or "").strip())
    if not match:
        return None
    parts = tuple(int(p) for p in match.group(1).split("."))
    return parts + (0,) * (4 - len(parts))


def version_key(value):
    base = parse_semver(value)
    if base is None:
        return None
    match = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?", str(value or "").strip())
    suffix = match.group(2)
    if not suffix:
        return base + (1, ())
    pre = tuple((0, int(part), "") if part.isdigit() else (1, 0, part)
                for part in re.split(r"[.-]", suffix))
    return base + (0, pre)


def is_prerelease_version(value):
    match = re.fullmatch(r"v?(\d+(?:\.\d+){1,3})(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?", str(value or "").strip())
    return bool(match and match.group(2))


def _run_marker_path():
    return DATA / ".last-run.json"


def _record_run_marker(root):
    """Mark that a Studio benchmark launch actually started now. GPU-hang
    attribution only counts hangs inside [started, finished] of this marker,
    so a pre-launch exit (nothing initialized) can never record a hang."""
    try:
        write_json(_run_marker_path(), {"started": datetime.now().isoformat(), "root": str(root)})
    except OSError:
        pass


def finish_run_marker():
    try:
        marker = read_json(_run_marker_path(), {}) or {}
        if isinstance(marker, dict) and marker.get("started") and not marker.get("finished"):
            marker["finished"] = datetime.now().isoformat()
            write_json(_run_marker_path(), marker)
    except OSError:
        pass


def _run_marker_window():
    marker = read_json(_run_marker_path(), None)
    if not isinstance(marker, dict) or not marker.get("started"):
        return None
    try:
        since = datetime.fromisoformat(str(marker["started"])).replace(tzinfo=None)
    except ValueError:
        return None
    until = None
    if marker.get("finished"):
        try:
            until = datetime.fromisoformat(str(marker["finished"])).replace(tzinfo=None)
        except ValueError:
            until = None
    return since, until


def parse_gpu_hang_events(rows, since=None, until=None):
    boots, hangs = [], []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            event_id = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        stamp = str(row.get("time") or "").strip()
        if not stamp:
            continue
        if event_id == 41:
            boots.append(stamp)
        elif event_id == 153:
            hangs.append(stamp)
    if not boots:
        return None
    boot = max(boots)
    try:
        boot_dt = datetime.fromisoformat(boot).replace(tzinfo=None)
    except ValueError:
        return None
    latest = None
    for stamp in hangs:
        try:
            hang_dt = datetime.fromisoformat(stamp).replace(tzinfo=None)
        except ValueError:
            continue
        if since is not None and hang_dt < since:
            continue
        if until is not None and hang_dt > until:
            continue
        if hang_dt < boot_dt and (boot_dt - hang_dt).total_seconds() <= 21600:
            if latest is None or stamp > latest:
                latest = stamp
    if latest is None:
        return None
    return {"boot": boot, "hang": latest}


def last_gpu_hang():
    if not WINDOWS:
        return None
    window = _run_marker_window()
    if window is None:
        return None
    since, until = window
    script = ("Get-WinEvent -FilterHashtable @{LogName='System';Id=41,153} -MaxEvents 8 "
              "-EA SilentlyContinue | ForEach-Object { [pscustomobject]@{id=$_.Id; "
              "time=$_.TimeCreated.ToString('o')} } | ConvertTo-Json -Compress")
    try:
        proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=8,
                              creationflags=HIDDEN, check=False)
        raw = (proc.stdout or "").strip()
        if not raw:
            return None
        data = json.loads(raw)
        rows = data if isinstance(data, list) else [data]
        return parse_gpu_hang_events((row for row in rows if isinstance(row, dict)), since=since, until=until)
    except Exception:
        return None


def parse_gpu_reset_events(rows):
    latest = None
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        try:
            event_id = int(row.get("id"))
        except (TypeError, ValueError):
            continue
        if event_id != 153:
            continue
        stamp = str(row.get("time") or "").strip()
        if not stamp:
            continue
        if latest is None or stamp > latest:
            latest = stamp
    return latest


def latest_gpu_reset():
    if not WINDOWS:
        return None
    script = ("Get-WinEvent -FilterHashtable @{LogName='System';Id=153} -MaxEvents 5 "
              "-EA SilentlyContinue | ForEach-Object { [pscustomobject]@{id=$_.Id; "
              "time=$_.TimeCreated.ToString('o')} } | ConvertTo-Json -Compress")
    try:
        proc = subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                              capture_output=True, text=True, timeout=8,
                              creationflags=HIDDEN, check=False)
        raw = (proc.stdout or "").strip()
        if not raw:
            return None
        data = json.loads(raw)
        rows = data if isinstance(data, list) else [data]
        return parse_gpu_reset_events(row for row in rows if isinstance(row, dict))
    except Exception:
        return None


def parse_sha256sums(text):
    hashes = {}
    for line in (text or "").splitlines():
        match = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if match:
            hashes[match.group(2).strip()] = match.group(1).lower()
    return hashes


def _platform_release_asset(version):
    if WINDOWS:
        return f"Benchmark-Studio-{version}-win-x64.zip"
    if PLATFORM == "linux":
        return f"LUNA-Benchmark-Studio-{version}-linux-x86_64.tar.gz"
    return ""


def _installed_app_sha():
    marker = DATA / "updates" / "installed-release-sha.txt"
    if getattr(sys, "frozen", False):
        local_marker = Path(sys.executable).with_name(".luna-release-sha")
        if local_marker.is_file():
            return normalize_sha256(read_text(local_marker)).lower()
    if getattr(sys, "frozen", False) and WINDOWS:
        exe = Path(sys.executable)
        if marker.is_file():
            return normalize_sha256(read_text(marker)).lower()
        if (exe.parent / "_internal").is_dir():
            return ""
        if exe.is_file():
            return file_sha256(exe).lower()
    if marker.is_file():
        return normalize_sha256(read_text(marker)).lower()
    return ""


def _check_git_source_update(repo=APP_REPO, timeout=12):
    if getattr(sys, "frozen", False) or not (APP / ".git").exists():
        return None
    git = shutil.which("git")
    if not git:
        return None
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    local_head = subprocess.check_output([git, "-C", str(APP), "rev-parse", "HEAD"],
                                         text=True, timeout=timeout, creationflags=HIDDEN, env=env).strip()
    remote = subprocess.check_output([git, "-C", str(APP), "ls-remote", "origin", "HEAD"],
                                     text=True, timeout=timeout, creationflags=HIDDEN, env=env).strip()
    remote_head = remote.split()[0] if remote else ""
    if remote_head and re.fullmatch(r"[0-9a-f]{40,64}", remote_head) and remote_head != local_head:
        return {
            "version": f"{APP_VERSION} ({remote_head[:7]})",
            "tag": remote_head[:7],
            "hotfix": True,
            "release_url": f"https://github.com/{repo}/commit/{remote_head}",
            "asset_name": "",
            "asset_url": "",
            "sha256": remote_head,
        }
    return None


def _latest_release_via_api(repo, headers, timeout=12):
    """(tag, asset_url) from the releases API, or (None, ''). Used when the
    /releases/latest redirect lags behind a freshly published release."""
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/releases/latest",
            headers={**headers, "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            item = json.loads(resp.read(1024 * 1024).decode("utf-8", errors="replace"))
        if not isinstance(item, dict) or item.get("draft") or item.get("prerelease"):
            return None, ""
        tag = str(item.get("tag_name") or "").strip()
        if not tag:
            return None, ""
        version = tag.lstrip("vV")
        preferred = _platform_release_asset(version)
        for asset in item.get("assets") or []:
            if isinstance(asset, dict) and asset.get("name") == preferred:
                return tag, str(asset.get("browser_download_url") or "")
        return tag, ""
    except (OSError, urllib.error.URLError, ValueError):
        return None, ""


def check_app_update(current_version=APP_VERSION, repo=APP_REPO, timeout=12, local_sha=None, channel="stable",
                     github_updates_enabled=True):
    if not github_updates_enabled:
        return None
    headers = {"User-Agent": f"LUNA-Benchmark-Studio/{current_version}"}
    prerelease = str(channel or "").strip().lower() in ("prerelease", "pre-release", "beta", "preview", "all")
    asset_url_override = ""
    if prerelease:
        api_url = f"https://api.github.com/repos/{repo}/releases?per_page=30"
        api_headers = {**headers, "Accept": "application/vnd.github+json"}
        req = urllib.request.Request(api_url, headers=api_headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                releases = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as error:
            if error.code in (403, 429):
                return check_app_update(current_version, repo, timeout, local_sha, "stable",
                                        github_updates_enabled=github_updates_enabled)
            raise
        if not isinstance(releases, list):
            return None
        item = next((r for r in releases if isinstance(r, dict) and not r.get("draft") and r.get("tag_name")), None)
        if not item:
            return None
        tag = item["tag_name"]
        version = tag.lstrip("vV")
        preferred = _platform_release_asset(version)
        assets = [a for a in (item.get("assets") or []) if isinstance(a, dict) and a.get("name")]
        chosen = next((a for a in assets if a.get("name") == preferred), None)
        if chosen is None and WINDOWS:
            chosen = next((a for a in assets if str(a.get("name")).endswith("-win-x64.zip")), None)
            if chosen is None:
                chosen = next((a for a in assets if str(a.get("name")).endswith("-win-x64.exe")), None)
        elif chosen is None and PLATFORM == "linux":
            chosen = next((a for a in assets if str(a.get("name")).endswith(".tar.gz")), None)
        asset_name = chosen["name"] if chosen else preferred
        asset_url_override = (chosen.get("browser_download_url") or "") if chosen else ""
    else:
        latest_url = f"https://github.com/{repo}/releases/latest"
        req = urllib.request.Request(latest_url, method="HEAD", headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                final_url = resp.geturl()
        except urllib.error.HTTPError as err:
            if err.code == 405:
                req = urllib.request.Request(latest_url, headers=headers)
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    final_url = resp.geturl()
            else:
                raise
        match = re.search(r"/releases/tag/([^/?#]+)$", urlsplit(final_url).path)
        if not match:
            return _check_git_source_update(repo=repo, timeout=timeout)
        tag = unquote(match.group(1))
        version = tag.lstrip("vV")
        asset_name = _platform_release_asset(version)
    remote_ver = parse_semver(tag)
    local_ver = parse_semver(current_version)
    remote_key = version_key(tag)
    local_key = version_key(current_version)
    if (not prerelease and remote_ver and local_ver and remote_key <= local_key):
        # The /releases/latest redirect can lag a fresh publish; cross-check the API.
        api_tag, api_asset_url = _latest_release_via_api(repo, headers, timeout)
        if api_tag and version_key(api_tag) > local_key:
            tag = api_tag
            version = tag.lstrip("vV")
            remote_ver = parse_semver(tag)
            remote_key = version_key(tag)
            asset_name = _platform_release_asset(version)
            asset_url_override = api_asset_url
    if not remote_ver or not local_ver or remote_key < local_key:
        return None
    base = f"https://github.com/{repo}/releases/download/{tag}"
    expected_sha = ""
    if asset_name:
        try:
            sums_req = urllib.request.Request(f"{base}/SHA256SUMS.txt", headers=headers)
            with urllib.request.urlopen(sums_req, timeout=timeout) as resp:
                sums_text = resp.read(65536).decode("utf-8", errors="replace")
            sums = parse_sha256sums(sums_text)
            if WINDOWS and not prerelease and asset_name not in sums:
                legacy = f"Benchmark-Studio-{version}-win-x64.exe"
                if legacy in sums:
                    asset_name = legacy
            expected_sha = sums.get(asset_name, "")
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
    hotfix = False
    if remote_key == local_key:
        if not getattr(sys, "frozen", False) and local_sha is None:
            return _check_git_source_update(repo=repo, timeout=timeout)
        installed = (local_sha if local_sha is not None else _installed_app_sha()).lower()
        if not expected_sha or not installed or expected_sha == installed:
            return None
        hotfix = True
    if getattr(sys, "frozen", False) and not expected_sha:
        raise RuntimeError(f"GitHub release {tag} has no verified {PLATFORM} package.")
    return {
        "version": f"{version} (new fix)" if hotfix else version,
        "tag": tag,
        "hotfix": hotfix,
        "release_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "asset_name": asset_name,
        "asset_url": asset_url_override or (f"{base}/{asset_name}" if asset_name else ""),
        "sha256": expected_sha,
    }


def download_app_update(update_info, dest_dir=None, progress=None, timeout=60, github_updates_enabled=True):
    if not github_updates_enabled:
        raise RuntimeError("GitHub update checks are OFF (check_github_updates=False); refusing to download.")
    asset_url = update_info.get("asset_url") or ""
    asset_name = update_info.get("asset_name") or ""
    if not asset_url or not asset_name or Path(asset_name).name != asset_name:
        raise RuntimeError("No downloadable package is available for this platform.")
    expected = normalize_sha256(update_info.get("sha256")).lower()
    if not expected:
        raise RuntimeError("The release is missing a SHA-256 checksum for this package.")
    folder = Path(dest_dir) if dest_dir else (DATA / "updates")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / asset_name
    if target.is_file() and file_sha256(target).lower() == expected:
        return target
    req = urllib.request.Request(asset_url, headers={"User-Agent": f"LUNA-Benchmark-Studio/{APP_VERSION}"})
    for attempt in range(3):
        part = None
        try:
            hasher = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=timeout) as resp, tempfile.NamedTemporaryFile(
                dir=folder, prefix=".update-", suffix=".part", delete=False
            ) as stream:
                part = Path(stream.name)
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    stream.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress:
                        progress(downloaded, total)
            if total and downloaded != total:
                raise http.client.IncompleteRead(b"", max(0, total - downloaded))
            if hasher.hexdigest() != expected:
                raise RuntimeError("Downloaded update failed SHA-256 verification and was discarded.")
            part.replace(target)
            return target
        except urllib.error.HTTPError as error:
            if error.code not in (500, 502, 503, 504) or attempt == 2:
                raise
        except (TimeoutError, ConnectionError, urllib.error.URLError, http.client.IncompleteRead):
            if attempt == 2:
                raise
        finally:
            if part is not None:
                part.unlink(missing_ok=True)
        time.sleep(2 ** attempt)


def _write_windows_updater(workspace):
    script = workspace / "install.ps1"
    atomic_text(script, r"""
$ErrorActionPreference = 'Stop'
$workspace = $PSScriptRoot
$config = Get-Content -LiteralPath (Join-Path $workspace 'update.json') -Raw -Encoding UTF8 |
    ConvertFrom-Json
$target = $config.target
$install = Split-Path -LiteralPath $target
$runtime = Join-Path $install '_internal'
$oldExe = Join-Path $workspace 'previous.exe'
$oldRuntime = Join-Path $workspace 'previous-runtime'
$newRuntime = Join-Path $config.payload '_internal'
$runtimeInstalled = $false
$exeInstalled = $false
$stopped = $false
try {
    $app = Get-Process -Id $config.pid -ErrorAction SilentlyContinue
    if ($app -and -not $app.WaitForExit(45000)) { throw 'Studio did not exit before the update timed out.' }
    $stopped = $true
    [IO.File]::Move($target, $oldExe)
    if ([IO.Directory]::Exists($newRuntime)) {
        if ([IO.Directory]::Exists($runtime)) { [IO.Directory]::Move($runtime, $oldRuntime) }
        [IO.Directory]::Move($newRuntime, $runtime)
        $runtimeInstalled = $true
    }
    [IO.File]::Move((Join-Path $config.payload 'Benchmark Studio.exe'), $target)
    $exeInstalled = $true
    $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
    Start-Process -FilePath $target -WorkingDirectory $install
} catch {
    Add-Content -LiteralPath $config.log -Value $_.ToString()
    try {
        if ($exeInstalled) { [IO.File]::Delete($target) }
        if ($runtimeInstalled) { [IO.Directory]::Delete($runtime, $true) }
        if ([IO.Directory]::Exists($oldRuntime)) { [IO.Directory]::Move($oldRuntime, $runtime) }
        if ([IO.File]::Exists($oldExe)) { [IO.File]::Move($oldExe, $target) }
        if ($stopped) {
            $env:PYINSTALLER_RESET_ENVIRONMENT = '1'
            Start-Process -FilePath $target -WorkingDirectory $install
        }
        Remove-Item -LiteralPath $workspace -Recurse -Force
    } catch { Add-Content -LiteralPath $config.log -Value $_.ToString() }
    exit 1
}
try {
    [IO.File]::WriteAllText((Join-Path $install '.luna-release-sha'), $config.sha)
} catch { Add-Content -LiteralPath $config.log -Value $_.ToString() }
Remove-Item -LiteralPath $workspace -Recurse -Force
""")
    return script


def _extract_update_zip(zip_path, destination=None):
    zip_path = Path(zip_path)
    updates = destination or DATA / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix=f"{zip_path.stem}-extracted-", dir=updates))
    try:
        with zipfile.ZipFile(zip_path) as archive:
            archive.extractall(root)
        appdir = root if (root / "Benchmark Studio.exe").is_file() else None
        if appdir is None:
            candidates = [folder for folder in root.iterdir()
                          if folder.is_dir() and (folder / "Benchmark Studio.exe").is_file()]
            if len(candidates) == 1:
                appdir = candidates[0]
        if appdir is None:
            raise RuntimeError("Update package does not contain Benchmark Studio.exe.")
        if not (appdir / "_internal").is_dir():
            raise RuntimeError("Update package is not a folder build (missing _internal folder).")
        return appdir
    except BaseException:
        shutil.rmtree(root, ignore_errors=True)
        raise


def _apply_linux_update(archive_path, target_exe):
    target_exe = Path(target_exe).resolve()
    workspace = Path(tempfile.mkdtemp(prefix=".luna-update-", dir=target_exe.parent))
    old_exe = workspace / "previous"
    old_runtime = workspace / "previous-runtime"
    runtime = target_exe.parent / "_internal"
    runtime_installed = False
    try:
        with tarfile.open(archive_path, "r:gz") as tar:
            members = tar.getmembers()
            binary = next((m for m in members
                           if m.isfile() and PurePosixPath(m.name).name == "luna-benchmark-studio"), None)
            if binary is None:
                raise RuntimeError("Update archive does not contain luna-benchmark-studio.")
            binary_path = PurePosixPath(binary.name)
            runtime_path = binary_path.parent / "_internal"
            payload = workspace / "payload"
            files = [m for m in members if PurePosixPath(m.name).is_relative_to(runtime_path)]
            tar.extractall(payload, [binary, *files], filter="data")
        staged = payload / binary_path
        staged.chmod(0o755)
        sha = file_sha256(archive_path).lower()
        os.link(target_exe, old_exe)
        new_runtime = payload / runtime_path
        if new_runtime.is_dir():
            if runtime.exists():
                runtime.rename(old_runtime)
            new_runtime.rename(runtime)
            runtime_installed = True
        staged.replace(target_exe)
        subprocess.Popen([str(target_exe)], cwd=target_exe.parent,
                         env=native_environment({"PYINSTALLER_RESET_ENVIRONMENT": "1"}),
                         start_new_session=True)
    except BaseException:
        if old_exe.exists():
            if not os.path.samefile(old_exe, target_exe):
                old_exe.replace(target_exe)
            if runtime_installed:
                shutil.rmtree(runtime)
            if old_runtime.exists():
                old_runtime.rename(runtime)
        shutil.rmtree(workspace, ignore_errors=True)
        raise
    shutil.rmtree(workspace, ignore_errors=True)
    try:
        atomic_text(target_exe.with_name(".luna-release-sha"), sha + "\n")
    except OSError:
        pass
    return "restarting"


def _git_status_dirty(status_text):
    return any(line and not line.startswith("??") for line in (status_text or "").splitlines())


def apply_app_update(downloaded_path=None, *, target_exe=None, pid=None):
    if getattr(sys, "frozen", False):
        if not downloaded_path or not Path(downloaded_path).is_file():
            raise RuntimeError("Downloaded update file is missing.")
        exe = Path(target_exe or sys.executable).resolve()
        if WINDOWS:
            workspace = Path(tempfile.mkdtemp(prefix=".luna-update-", dir=exe.parent))
            try:
                package = Path(downloaded_path).resolve()
                if package.suffix.lower() == ".exe":
                    appdir = workspace / "payload"
                    appdir.mkdir()
                    shutil.copyfile(package, appdir / "Benchmark Studio.exe")
                else:
                    appdir = _extract_update_zip(package, workspace)
                log = DATA / "updates" / "install.log"
                log.parent.mkdir(parents=True, exist_ok=True)
                write_json(workspace / "update.json", {
                    "payload": str(appdir), "target": str(exe), "pid": pid or os.getpid(),
                    "sha": file_sha256(package).lower(), "log": str(log),
                })
                script = _write_windows_updater(workspace)
                subprocess.Popen(
                    [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", str(script)],
                    cwd=workspace.parent.parent, env=native_environment(), creationflags=HIDDEN, close_fds=True,
                )
            except BaseException:
                shutil.rmtree(workspace, ignore_errors=True)
                raise
            return "restarting"
        if PLATFORM == "linux":
            return _apply_linux_update(Path(downloaded_path), exe)
        raise RuntimeError("Self-update is supported on Windows and Linux builds.")
    if (APP / ".git").exists() and shutil.which("git"):
        status = subprocess.check_output(["git", "-C", str(APP), "status", "--porcelain", "--untracked-files=no"],
                                         text=True, creationflags=HIDDEN, env=native_environment()).strip()
        if _git_status_dirty(status):
            raise RuntimeError("Local Git changes detected; commit or stash them before auto-updating.")
        subprocess.run(["git", "-C", str(APP), "pull", "--ff-only"], check=True,
                       creationflags=HIDDEN, env=native_environment())
        if WINDOWS:
            pythonw = Path(sys.executable).with_name("pythonw.exe")
            if pythonw.is_file():
                subprocess.Popen([str(pythonw), str(APP / "benchdesk.py")], cwd=APP, env=native_environment())
            else:
                subprocess.Popen([sys.executable, str(APP / "benchdesk.py")], cwd=APP,
                                 env=native_environment(), creationflags=HIDDEN)
        else:
            subprocess.Popen([sys.executable, str(APP / "benchdesk.py")], cwd=APP, env=native_environment())
        return "restarting"
    raise RuntimeError("Auto-update requires a standalone build or a Git checkout.")
