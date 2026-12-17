/* Luna Bench - glassmorphism frontend. Bridges to bench_core.py through pywebview js_api. */
(() => {
  "use strict";

  const VIEWS = {
    benchmarks: { title: "Benchmarks", subtitle: "" },
    queue: { title: "Queue", subtitle: "Ordered run queue" },
    results: { title: "Results", subtitle: "Latest run summary and historical comparison" },
    gates: { title: "Gates & Logs", subtitle: "Gate checks and failed runs" },
    director: { title: "Director", subtitle: "fairbench_director timelines and Record Mode" },
    settings: { title: "Settings", subtitle: "Paths, defaults and appearance" },
  };

  let state = null;
  let current = "benchmarks";
  let selectedQueue = new Set();
  let selectedBuildSlug = null;
  let selectedPass = "All Passes";
  let settingsDraft = {};
  let toastTimer = null;
  let liveLogLines = [];
  let tauriEventsWired = false;

  function pushLiveLog(text) {
    const now = new Date();
    const stamp = [now.getHours(), now.getMinutes(), now.getSeconds()].map((n) => String(n).padStart(2, "0")).join(":");
    liveLogLines.push(`[${stamp}] ${String(text)}`);
    if (liveLogLines.length > 500) liveLogLines.splice(0, liveLogLines.length - 500);
    const el = $("#liveConsole");
    if (el) {
      el.textContent = liveLogLines.join("\n");
      el.scrollTop = el.scrollHeight;
    }
  }

  function wireTauriEvents() {
    if (tauriEventsWired || !isTauri()) return;
    tauriEventsWired = true;
    const ev = window.__TAURI__ && window.__TAURI__.event;
    if (!ev || typeof ev.listen !== "function") return;
    try {
      ev.listen("run:log", (event) => {
        const payload = event.payload || {};
        const prefix = payload.stream === "stderr" ? "[stderr] " : "";
        pushLiveLog(prefix + (payload.line ?? ""));
      });
      ev.listen("run:status", (event) => {
        const payload = event.payload || {};
        pushLiveLog("[run:status] " + JSON.stringify(payload));
        pollLive();
        if (payload.state === "FINISHED") setTimeout(() => refreshState(), 250);
      });
      ev.listen("run:telemetry", (event) => {
        const payload = event.payload || {};
        const fpsEl = $("#liveFps");
        if (fpsEl && payload.fps) fpsEl.textContent = `Live FPS: ${payload.fps}`;
        const vramEl = $("#liveVram");
        if (vramEl && payload.vram) vramEl.textContent = `VRAM: ${payload.vram}`;
      });
      ev.listen("run:completed", async (event) => {
        const payload = event.payload || {};
        pushLiveLog("[run:completed] " + JSON.stringify(payload));
        await refreshState();
        if (payload.ok) {
          toast("Run completed: results updated");
        } else if (payload.cancelled) {
          toast("Run cancelled: failed run logged");
        } else {
          toast("Run completed with issues - check the console/logs");
        }
      });
    } catch (_) {}
  }

  function displayKitName(value) {
    const text = String(value || "");
    if (/activity.*fairkit/i.test(text)) return "Standard Kit";
    return text || "Standard Kit";
  }

  let appliedThemeVars = [];

  function applyBackgroundAppearance(selectedTheme) {
    const settings = (state && state.settings) || {};
    const rawDim = Number(settings.background_dim);
    const rawBlur = Number(settings.background_blur);
    const dim = Number.isFinite(rawDim) ? rawDim : 0.90;
    const blur = Number.isFinite(rawBlur) ? rawBlur : 0;
    document.documentElement.style.setProperty("--bg-dim", String(dim));
    document.documentElement.style.setProperty("--bg-blur", `${blur}px`);
    const layer = $("#bg-layer");
    if (!layer) return;
    const override = settings.background_image_data || settings.background_image || "";
    const themeImage = (selectedTheme && selectedTheme.backgroundImageData) ? selectedTheme.backgroundImageData : "";
    const image = override || themeImage;
    layer.style.backgroundImage = image ? `url("${String(image).replace(/"/g, "%22")}")` : "none";
  }

  function applyTheme(themeOrName) {
    const themes = (state && Array.isArray(state.themes)) ? state.themes : [];
    const selected = (typeof themeOrName === "object" && themeOrName) ? themeOrName
      : themes.find((t) => t.id === themeOrName || t.name === themeOrName);
    appliedThemeVars.forEach((key) => document.documentElement.style.removeProperty(key));
    appliedThemeVars = [];
    if (selected && selected.vars && typeof selected.vars === "object") {
      Object.entries(selected.vars).forEach(([key, value]) => {
        if (!/^--[A-Za-z0-9_-]+$/.test(key)) return;
        document.documentElement.style.setProperty(key, String(value));
        appliedThemeVars.push(key);
      });
      document.body.dataset.theme = selected.name || selected.id || "Nova Blue";
      document.body.dataset.themeId = selected.id || "";
      applyBackgroundAppearance(selected);
      return;
    }
    const fallback = typeof themeOrName === "string" ? themeOrName : "Nova Blue";
    document.body.dataset.theme = fallback;
    document.body.dataset.themeId = fallback.toLowerCase().replace(/\s+/g, "-");
    applyBackgroundAppearance(null);
  }

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const esc = (value) => String(value ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");

  function isTauri() {
    return !!(window.__TAURI__ && window.__TAURI__.core && window.__TAURI__.core.invoke);
  }

  async function tauriInvoke(cmd, args = {}) {
    return await window.__TAURI__.core.invoke(cmd, args);
  }

  function tauriBridge() {
    return {
      get_state: async () => await tauriInvoke("load_project_state"),
      set_test_kit: async (label) => await tauriInvoke("save_project_settings", { payload: { test_kit: label } }),
      set_profile: async (profile) => await tauriInvoke("save_project_settings", { payload: { profile: profile } }),
      open_build_folder: async (slug) => {
        const card = (state?.builds || []).find((b) => b.slug === slug);
        return await tauriInvoke("open_folder", { path: card?.folder || "" });
      },
      open_kit_folder: async () => await tauriInvoke("open_folder", {
        path: state?.settings?.kitRoot || state?.project?.root || "",
      }),
      open_director_folder: async (kind) => {
        const d = state?.director || {};
        const path = kind === "director" ? d.directorDir : kind === "timelines" ? d.timelineDir : d.fbRoot;
        return await tauriInvoke("open_folder", { path: path || "" });
      },
      open_failed_folder: async (name) => {
        const row = (state?.failedRuns || []).find((r) => r.name === name);
        return await tauriInvoke("open_folder", { path: row?.path || "" });
      },
      queue_action: async (action, ids = []) => {
        ids = (ids || []).filter(Boolean);
        let res;
        if (action === "up" || action === "down") {
          res = await tauriInvoke("reorder_queue", { ids, offset: action === "up" ? -1 : 1 });
        } else if (action === "pause") {
          res = await tauriInvoke("pause_resume_queue", { ids });
        } else if (action === "remove") {
          if (!ids.length) return { ok: false, message: "Select a queued item first." };
          for (const id of ids) await tauriInvoke("remove_queue_item", { id });
          res = { ok: true, message: "Queue item removed" };
        } else if (action === "run_selected") {
          const item = (state?.queue || []).find((q) => ids.includes(q.id));
          if (!item) return { ok: false, message: "Select a queued item first." };
          res = await tauriInvoke("run_selected_build", { slug: item.slug });
        } else if (action === "run_queue") {
          res = await tauriInvoke("run_queue");
        } else {
          res = { ok: false, message: "Unknown queue action: " + action };
        }
        if (res && res.ok && !res.state) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      add_builds: async (text) => await tauriInvoke("add_builds_batch", { text }),
      enqueue_build: async (slug) => await tauriInvoke("enqueue_build", { slug }),
      import_local_build: async (folder = false) => {
        const path = window.prompt(folder ? "Local build folder path" : "Local .exe path", "");
        if (!path) return { ok: false, message: "No path entered." };
        const res = await tauriInvoke("import_local_build", { path: path.trim() });
        if (res && res.ok) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      add_kit: async () => {
        const path = window.prompt("Kit folder path", "");
        if (!path) return { ok: false, message: "No folder entered." };
        const res = await tauriInvoke("add_kit", { path: path.trim() });
        if (res && res.ok) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      remove_kit: async () => {
        const res = await tauriInvoke("remove_kit");
        if (res && res.ok) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      save_settings: async (payload) => await tauriInvoke("save_project_settings", { payload }),
      run_build: async (slug) => {
        const res = await tauriInvoke("run_selected_build", { slug: slug || null });
        if (res && res.ok) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      run_selected_build: async (slug) => {
        let target = slug || null;
        if (!target) {
          const first = (state?.queue || [])[0];
          target = first ? first.slug : null;
        }
        if (!target) return { ok: false, message: "No queued build selected." };
        const res = await tauriInvoke("run_selected_build", { slug: target });
        if (res && res.ok) {
          try { res.state = await tauriInvoke("load_project_state"); } catch (_) {}
        }
        return res;
      },
      abort_run: async () => await tauriInvoke("abort_active_run"),
      live_status: async () => await tauriInvoke("get_live_status"),
      export_results_png: async () => await tauriInvoke("export_results_png"),
      set_background_image: async (path) => await tauriInvoke("set_background_image", { path }),
      clear_background_image: async () => await tauriInvoke("clear_background_image"),
      open_themes_folder: async () => await tauriInvoke("open_themes_folder"),
    };
  }

  function api() {
    if (isTauri()) return tauriBridge();
    return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
  }

  function toast(message) {
    const el = $("#toast");
    if (!el) return;
    el.textContent = String(message || "");
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function badgeClass(value) {
    const v = String(value ?? "").toUpperCase();
    if (v === "PASS" || v === "TRUE" || v === "COMPLETED" || v === "YES") return "pass";
    if (v === "HOLD" || v === "PAUSED" || v === "QUEUED") return "hold";
    if (v === "MANUAL") return "manual";
    if (v === "FAIL" || v === "FALSE" || v === "REJECT" || v === "CANCELLED" || v === "CRASHED" || v === "ERROR") return "fail";
    return "";
  }

  const MANUAL_GATE_NOTE = "Static code-audit gates are verified manually; missing runtime counters do not fail a build.";
  function gateIsManual(key, status) {
    const k = String(key ?? "").replace(/\s+/g, "").toUpperCase();
    const s = String(status ?? "").toUpperCase();
    return s === "HOLD" && (k === "G2" || k === "G4" || k === "ITEM5");
  }
  function displayGateStatus(key, status) {
    return gateIsManual(key, status) ? "MANUAL" : String(status ?? "-").toUpperCase();
  }
  function gateTooltip(key, rawStatus) {
    if (gateIsManual(key, rawStatus)) return MANUAL_GATE_NOTE;
    const k = String(key ?? "").replace(/\s+/g, "").toUpperCase();
    if (k === "G3" && String(rawStatus ?? "").toUpperCase() === "HOLD") {
      return "PresentMon/ETW frames were skipped or unavailable; Present Sync is flagged HOLD.";
    }
    return "";
  }

  function pill(text, cls = "", title = "") {
    const extra = cls || badgeClass(text);
    const titleAttr = title ? ` title="${esc(title)}"` : "";
    return `<span class="pill ${extra}"${titleAttr}>${esc(text ?? "-")}</span>`;
  }

  function selectHtml(id, options, value, className = "") {
    return `<div class="select-wrap ${className}">
      <select id="${id}">${options.map((opt) => {
        const label = typeof opt === "string" ? opt : opt.label;
        const val = typeof opt === "string" ? opt : opt.value;
        return `<option value="${esc(val)}" ${String(val) === String(value) ? "selected" : ""}>${esc(label)}</option>`;
      }).join("")}</select>
      <svg class="chevron" viewBox="0 0 24 24" aria-hidden="true"><path d="m7 9 5 5 5-5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </div>`;
  }

  async function call(method, ...args) {
    const bridge = api();
    if (!bridge || typeof bridge[method] !== "function") {
      toast("Luna Bench bridge is not ready");
      return null;
    }
    try {
      const result = await bridge[method](...args);
      if (result && result.ok === false) {
        toast(result.message || "Action failed");
        return result;
      }
      if (result && result.state) {
        state = result.state;
        renderAll();
      } else if (result && result.ok && result.message) {
        state = await bridge.get_state();
        renderAll();
      }
      if (result && result.message && result.ok !== false) toast(result.message);
      return result;
    } catch (err) {
      toast(String(err && err.message ? err.message : err));
      return null;
    }
  }

  function setStatus(text) {
    const el = $("#sidebarStatus");
    if (el) el.textContent = text || "Ready";
  }

  function updateNav() {
    $$("#nav .nav-item").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === current));
  }

  function updateTopbar() {
    const meta = VIEWS[current] || VIEWS.benchmarks;
    $("#pageTitle").textContent = meta.title;
    $("#pageSubtitle").textContent = meta.subtitle;
    const pill = $("#projectPill");
    if (pill) pill.textContent = displayKitName(state?.project?.testKit || state?.project?.name);
  }

  function renderAll() {
    updateNav();
    updateTopbar();
    if (!state) return;
    applyTheme(state.settings?.theme || (state.themes && state.themes[0] && state.themes[0].id) || "Nova Blue");
    $("#sidebarKit").innerHTML = (state.project.testKitOptions || []).map((label) =>
      `<option value="${esc(label)}" ${label === state.project.testKit ? "selected" : ""}>${esc(label)}</option>`).join("");
    $("#sidebarRemoveKit").disabled = false;
    $("#sidebarStatus").textContent = state.status || "Ready";
    renderView();
  }

  // ------------------------------------------------------------------ views
  function renderBenchmarks() {
    const p = state.project;
    const b = state.builds || [];
    const hasExe = (card) => Boolean(
      card.status !== "NOT_BUILT" && card.installed !== false &&
      card.path && card.path !== "not built yet" && card.path !== "not installed");
    const statusFor = (card) => {
      if (!hasExe(card)) return card.queued ? "Queued" : "Not Built";
      if (card.local) return "Local";
      if (card.statusClass === "installed" || card.installed) return "Installed";
      return card.queued ? "Queued" : "Not Built";
    };
    const dotClassFor = (card) => {
      const st = statusFor(card);
      return st === "Installed" ? "installed" : st === "Local" ? "local" : st === "Queued" ? "queued" : "missing";
    };
    const rows = b.length ? b.map((card) => {
      const status = statusFor(card);
      const canRun = hasExe(card);
      return `<tr class="build-row ${selectedBuildSlug === card.slug ? "selected" : ""}" data-build-row="${esc(card.slug)}">
        <td class="build-name-cell">${esc(card.name)}</td>
        <td><span class="ref-pill mono">${esc(card.revision)}</span></td>
        <td class="path-cell"><span class="mono path-text" title="${esc(card.path)}">${esc(card.path)}</span></td>
        <td><span class="status-dot ${dotClassFor(card)}"></span><span class="status-label">${esc(status)}</span></td>
        <td class="row-actions">
          ${canRun ? `<button class="btn btn-sm row-run" data-build-run="${esc(card.slug)}">Run</button>` : ""}
          ${!card.queued && canRun ? `<button class="btn btn-sm row-action" data-build-queue="${esc(card.slug)}">Queue</button>` : ""}
          <button class="icon-btn" data-build-open="${esc(card.slug)}" title="Open Folder" aria-label="Open Folder">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6Zm2 3v9h14V9H5Z"/></svg>
          </button>
        </td>
      </tr>`;
    }).join("") : `<tr><td colspan="5" class="empty-state">No builds yet. Use + Add Build or Import Local.</td></tr>`;
    const results = state.results || {};
    const history = results.history || [];
    const last = history.length ? history[history.length - 1] : null;
    const screen = results.screen || {};
    const avgFps = screen?.results?.["Average FPS"] ?? last?.capture ?? null;
    const p99 = last?.p99 ?? null;
    const gates = results.gates || {};
    const gateKeys = ["G1", "G2", "G3", "G4", "Item5"];
    const gateDots = gateKeys.map((g) => {
      const raw = gates[g] || "-";
      const status = displayGateStatus(g, raw);
      const cls = status === "PASS" ? "pass" : status === "MANUAL" ? "manual" : status === "HOLD" ? "hold" : status === "FAIL" ? "fail" : "idle";
      const tip = gateTooltip(g, raw);
      return `<span class="gate-dot-wrap"${tip ? ` title="${esc(tip)}"` : ""}><i class="gate-dot ${cls}"></i>${esc(g)}</span>`;
    }).join("");
    const consoleText = liveLogLines.length ? liveLogLines.join("\n") : "Runner output will stream here.";
    return `<div class="view benchmarks-view">
      <div class="glass-card toolbar">
        <div class="tool profile">
          <label class="field-label">Profile</label>
          ${selectHtml("benchProfile", p.profiles || ["Series S", "Series X"], p.profile)}
        </div>
        <div class="toolbar-actions">
          <button class="btn btn-primary" id="runSelectedBuild">Run Selected</button>
          <button class="btn btn-danger" id="abortRun">Abort</button>
          <button class="btn" id="openAddBuild">+ Add Build</button>
          <button class="btn" id="importLocalBuild">Import Local</button>
        </div>
      </div>
      <div class="glass-card status-strip" id="statusStrip">
        <div class="strip-title">LIVE RUN STATUS</div>
        <span class="state" id="liveState">IDLE</span>
        <span class="pass" id="livePass">pass0_prologue -> pass3_city</span>
        <span class="metric" id="liveElapsed">Elapsed: 0.0s</span>
        <span class="metric" id="liveFps">Live FPS: -</span>
        <span class="metric" id="liveVram">VRAM: -</span>
      </div>
      <div class="bench-split">
        <section class="bench-main">
          <div class="glass-card builds-card">
            <div class="builds-head"><h2>Builds</h2><span class="build-count">${b.length}</span></div>
            <div class="table-wrap build-table-wrap">
              <table class="build-table">
                <thead><tr><th>Name</th><th>Ref</th><th>Path</th><th>Status</th><th></th></tr></thead>
                <tbody>${rows}</tbody>
              </table>
            </div>
          </div>
        </section>
        <aside class="bench-side">
          <div class="glass-card recent-card">
            <div class="recent-head"><h2>Recent Run</h2><button class="link-btn" id="viewResultsLink">View Results</button></div>
            <div class="recent-metrics">
              <div class="recent-stat"><div class="k">Avg FPS</div><div class="v">${esc(avgFps ?? "-")}</div></div>
              <div class="recent-stat"><div class="k">P99</div><div class="v">${p99 !== null && p99 !== undefined ? esc(p99) + " ms" : "-"}</div></div>
            </div>
            <div class="gate-dots">${gateDots}</div>
          </div>
          <div class="glass-card console-card">
            <div class="console-head"><h2>Live Console</h2><span class="console-sub">run:log</span></div>
            <pre class="live-console" id="liveConsole">${esc(consoleText)}</pre>
          </div>
        </aside>
      </div>
    </div>`;
  }

  function wireBenchmarks() {
    const profile = $("#benchProfile");
    if (profile) profile.onchange = () => call("set_profile", profile.value);
    const add = $("#openAddBuild");
    if (add) add.onclick = openModal;
    const imp = $("#importLocalBuild");
    if (imp) imp.onclick = () => call("import_local_build", false);
    $$("tr[data-build-row]", $("#viewRoot")).forEach((row) => {
      row.onclick = (event) => {
        if (event.target && event.target.closest("button")) return;
        selectedBuildSlug = row.dataset.buildRow;
        $$("tr[data-build-row]", $("#viewRoot")).forEach((other) => {
          other.classList.toggle("selected", other.dataset.buildRow === selectedBuildSlug);
        });
      };
    });
    const run = $("#runSelectedBuild");
    if (run) run.onclick = () => {
      if (!selectedBuildSlug) {
        toast("Select a build row first");
        return;
      }
      pushLiveLog(`Starting selected build: ${selectedBuildSlug}`);
      call("run_selected_build", selectedBuildSlug);
    };
    const abort = $("#abortRun");
    if (abort) abort.onclick = () => { pushLiveLog("Abort requested"); call("abort_run"); };
    const viewResults = $("#viewResultsLink");
    if (viewResults) viewResults.onclick = () => { current = "results"; updateNav(); updateTopbar(); renderView(); };
    $$("[data-build-open]", $("#viewRoot")).forEach((btn) => btn.onclick = () => call("open_build_folder", btn.dataset.buildOpen));
    $$("[data-build-run]", $("#viewRoot")).forEach((btn) => btn.onclick = () => {
      selectedBuildSlug = btn.dataset.buildRun;
      pushLiveLog(`Run build: ${btn.dataset.buildRun}`);
      call("run_build", btn.dataset.buildRun);
    });
    $$("[data-build-queue]", $("#viewRoot")).forEach((btn) => btn.onclick = () => call("enqueue_build", btn.dataset.buildQueue));
    const consoleEl = $("#liveConsole");
    if (consoleEl) consoleEl.scrollTop = consoleEl.scrollHeight;
  }

  function renderQueue() {
    const rows = state.queue || [];
    const body = rows.length ? rows.map((row) => `
      <tr data-queue-id="${esc(row.id)}" class="${selectedQueue.has(row.id) ? "selected" : ""}">
        <td><strong>${esc(row.name)}</strong><div class="build-meta">${esc(row.slug)}</div></td>
        <td class="mono">${esc(row.revision)}</td>
        <td>${esc(row.profile)}</td>
        <td>${esc(row.testKit)}</td>
        <td>${pill(row.status)}</td>
      </tr>`).join("") : `<tr><td colspan="5" class="empty-state">Queue is empty. Add builds from Benchmarks.</td></tr>`;
    return `<div class="view">
      <div class="glass-card">
        <h2 class="card-title">Run Queue</h2>
        <p class="card-sub">Select rows to reorder, pause, remove or run.</p>
        <div class="table-wrap"><table>
          <thead><tr><th>Build</th><th>Commit/Tag</th><th>Profile</th><th>Test Kit</th><th>Status</th></tr></thead>
          <tbody>${body}</tbody>
        </table></div>
        <div class="queue-toolbar">
          <div class="toolbar-group">
            <button class="btn btn-sm" data-queue-action="up">Up</button>
            <button class="btn btn-sm" data-queue-action="down">Down</button>
            <button class="btn btn-sm" data-queue-action="pause">Pause / Resume</button>
            <button class="btn btn-sm btn-danger" data-queue-action="remove">Remove</button>
          </div>
          <div class="toolbar-group">
            <button class="btn btn-sm" data-queue-action="run_selected">Run Selected</button>
            <button class="btn btn-sm btn-primary" data-queue-action="run_queue">Run Queue</button>
          </div>
        </div>
      </div>
    </div>`;
  }

  function wireQueue() {
    $$("tr[data-queue-id]", $("#viewRoot")).forEach((row) => {
      row.onclick = () => {
        const id = row.dataset.queueId;
        if (selectedQueue.has(id)) selectedQueue.delete(id); else selectedQueue.add(id);
        row.classList.toggle("selected", selectedQueue.has(id));
      };
      row.ondblclick = () => call("queue_action", "run_selected", [row.dataset.queueId]);
    });
    $$("[data-queue-action]", $("#viewRoot")).forEach((btn) => {
      btn.onclick = () => {
        const ids = Array.from(selectedQueue);
        const action = btn.dataset.queueAction;
        if (action === "pause" && !ids.length) {
          toast("Select a queue item first");
          return;
        }
        call("queue_action", action, ids);
      };
    });
  }

  function kvRows(obj) {
    return Object.entries(obj || {}).map(([k, v]) =>
      `<div class="kv"><span class="k">${esc(k)}</span><span class="v">${esc(v ?? "-")}</span></div>`).join("");
  }

  function renderResults() {
    const data = state.results || {};
    const screen = data.screen || {};
    const history = data.history || [];
    if (!screen || !Object.keys(screen).length) {
      return `<div class="view">
        <div class="glass-card">
          <h2 class="card-title">Results</h2>
          <p class="card-sub">No FairBench results screen yet.</p>
          ${history.length ? `<div class="table-wrap"><table>
            <thead><tr><th>Result</th><th>Scope</th><th>Pass</th><th>Status</th><th>Capture FPS</th><th>Game FPS</th><th>P99 ms</th><th>RAM MiB</th></tr></thead>
            <tbody>${history.slice().reverse().map((h) => `<tr>
              <td>${esc(h.label)}</td><td>${esc(h.scope)}</td><td>${esc(h.pass)}</td><td>${pill(h.status)}</td>
              <td class="mono">${esc(h.capture ?? "-")}</td><td class="mono">${esc(h.game ?? "-")}</td>
              <td class="mono">${esc(h.p99 ?? "-")}</td><td class="mono">${esc(h.ram ?? "-")}</td></tr>`).join("")}</tbody>
          </table></div>` : `<div class="empty-state">No recorded results yet.</div>`}
        </div>
      </div>`;
    }
    const res = screen.results || {};
    const passes = res["Per-Pass Breakdown"] || [];
    const tabs = ["All Passes", "pass0_prologue", "pass1_save1", "pass2_save2", "pass3_city"].map((name) =>
      `<button class="tab-btn ${selectedPass === name ? "active" : ""}" data-result-tab="${esc(name)}">${esc(name)}</button>`).join("");
    const breakdown = passes.filter((p) => selectedPass === "All Passes" || p.pass === selectedPass).map((p) => `
      <div class="pass-row">
        <span class="p-name">${esc(p.pass)}</span>
        <span>avg ${esc(p.avgFps ?? "-")} FPS &nbsp; min ${esc(p.minFps ?? "-")} &nbsp; max ${esc(p.maxFps ?? "-")} &nbsp; 1% ${esc(p.low1Fps ?? "-")} &nbsp; 0.1% ${esc(p.low01Fps ?? "-")}</span>
        <span>${esc(p.frames ?? "-")} fr &nbsp; ${esc(p.timeSec ?? "-")}s &nbsp; ${esc(p.status ?? "")}</span>
      </div>`).join("") || `<div class="empty-state">No pass breakdown for this selection.</div>`;
    const strip = screen.integrityGateStrip || {};
    const keys = ["G1", "G2", "G3", "G4", "Item 5", "consoleValuesHeld"];
    const stripPills = keys.map((k) => {
      const raw = strip[k] ?? "-";
      const shown = displayGateStatus(k, raw);
      return pill(`${k}: ${shown}`, badgeClass(shown), gateTooltip(k, raw));
    }).join("");
    const hasManualGate = keys.some((k) => displayGateStatus(k, strip[k]) === "MANUAL");
    return `<div class="view">
      <div class="glass-card">
        <div class="section-head" style="justify-content:space-between;">
          <div><h2>${esc(screen.runId || data.latestLabel || "FairBench Result")}</h2>
          <span class="hint">Latest FairBench summary</span></div>
          <button class="btn btn-sm btn-primary" id="exportResultsPng">Export PNG</button>
        </div>
        <div class="results-tabs">${tabs}</div>
        <div class="results-grid">
          <div class="glass-panel results-card">
            <div class="results-label">Results</div>
            <div class="hero-fps">${esc(res["Average FPS"] ?? "-")}</div>
            <div class="hero-caption">Average FPS</div>
            <div class="stat-grid">
              <div class="stat"><div class="k">Min FPS</div><div class="v">${esc(res["Min FPS"] ?? "-")}</div></div>
              <div class="stat"><div class="k">Max FPS</div><div class="v">${esc(res["Max FPS"] ?? "-")}</div></div>
              <div class="stat"><div class="k">1% Low FPS</div><div class="v">${esc(res["1% Low FPS"] ?? "-")}</div></div>
              <div class="stat"><div class="k">0.1% Low FPS</div><div class="v">${esc(res["0.1% Low FPS"] ?? "-")}</div></div>
              <div class="stat"><div class="k">Time (s)</div><div class="v">${esc(res["Time"] ?? "-")}</div></div>
              <div class="stat"><div class="k">Number of Frames</div><div class="v">${esc(res["Number of Frames"] ?? "-")}</div></div>
            </div>
            <div class="sub-heading">Per-Pass Breakdown</div>
            <div class="pass-breakdown">${breakdown}</div>
            <div class="results-label" style="margin-top:16px;">System Specification</div>
            <div class="kv-list">${kvRows(screen.systemSpecification)}</div>
          </div>
          <div class="glass-panel results-card">
            <div class="results-label">Settings &amp; RT Lock</div>
            <div class="kv-list">${kvRows(screen.settings)}</div>
            <div class="sub-heading">Frame Generation</div>
            <div class="kv-list">${kvRows(screen.frameGeneration)}</div>
            <div class="sub-heading">Resolution Scaling</div>
            <div class="kv-list">${kvRows(screen.resolutionScaling)}</div>
            <div class="sub-heading">Ray Tracing</div>
            <div class="kv-list">${kvRows(screen.rayTracing)}</div>
          </div>
        </div>
      </div>
      <div class="glass-card integrity-strip">
        <div class="results-label">Integrity Gate Strip</div>
        <div class="badge-row">${stripPills}</div>
        <div class="hash-line">fairbench_director.dll SHA-256: ${esc(strip["fairbench_director.dll SHA-256"] || "-")} &nbsp;|&nbsp; mode: ${esc(strip.directorMode || "-")}</div>
        <div class="hash-line">Active Timeline SHA-256: ${esc(strip["Active Timeline SHA-256"] || "-")} &nbsp;|&nbsp; ${esc(strip["Active Timeline JSON"] || "-")}</div>
        ${hasManualGate ? `<div class="hash-line manual-note" title="${esc(MANUAL_GATE_NOTE)}">${esc(MANUAL_GATE_NOTE)}</div>` : ""}
      </div>
      ${history.length ? `<div class="glass-card">
        <h2 class="card-title">Historical Comparison</h2>
        <div class="table-wrap"><table>
          <thead><tr><th>Result</th><th>Scope</th><th>Pass</th><th>Status</th><th>Gate</th><th>Capture FPS</th><th>Game FPS</th><th>P99 ms</th><th>RAM MiB</th></tr></thead>
          <tbody>${history.slice().reverse().map((h) => `<tr>
            <td>${esc(h.label)}</td><td>${esc(h.scope)}</td><td>${esc(h.pass)}</td><td>${pill(h.status)}</td>
            <td>${pill(h.gateOverall || "-")}</td>
            <td class="mono">${esc(h.capture ?? "-")}</td><td class="mono">${esc(h.game ?? "-")}</td>
            <td class="mono">${esc(h.p99 ?? "-")}</td><td class="mono">${esc(h.ram ?? "-")}</td></tr>`).join("")}</tbody>
        </table></div>
      </div>` : ""}
    </div>`;
  }

  function wireResults() {
    $$("[data-result-tab]", $("#viewRoot")).forEach((btn) => {
      btn.onclick = () => { selectedPass = btn.dataset.resultTab; renderView(); };
    });
    const exp = $("#exportResultsPng");
    if (exp) exp.onclick = () => call("export_results_png");
  }

  function renderGates() {
    const data = state.results || {};
    const receipt = data.gateReceipt || {};
    const gates = receipt.gates || {};
    const defs = [
      ["G1", "Pipelines"], ["G2", "RT Geometry"], ["G3", "Present Sync"], ["G4", "Loops & Mesh"], ["Item5", "Item 5 - FG Counters"],
    ];
    const anyManualGate = defs.some(([key]) => gateIsManual(key, (gates[key] || {}).status || "-"));
    const gateCards = defs.map(([key, caption]) => {
      const gate = gates[key] || {};
      const rawStatus = gate.status || "-";
      const status = displayGateStatus(key, rawStatus);
      const tip = gateTooltip(key, rawStatus);
      return `<div class="gate-card ${badgeClass(status)}"${tip ? ` title="${esc(tip)}"` : ""}>
        <div class="gate-status"${tip ? ` title="${esc(tip)}"` : ""}>${esc(status)}</div>
        <div class="gate-caption">${esc(caption)}</div>
        <div class="gate-detail">${esc(gate.detail || (rawStatus === "-" ? "No receipt" : ""))}</div>
      </div>`;
    }).join("");
    const failed = state.failedRuns || [];
    const failedRows = failed.length ? failed.map((row) => `
      <tr>
        <td class="mono">${esc(row.name)}</td>
        <td>${pill(row.status)}</td>
        <td>${pill(row.failureKind)}</td>
        <td class="mono">${esc(row.codes)}</td>
        <td class="reason-cell" title="${esc(row.reason)}">${esc(row.reason || "-")}</td>
        <td><button class="btn btn-sm" data-failed-open="${esc(row.name)}">Open Log Folder</button></td>
      </tr>`).join("") : `<tr><td colspan="6" class="empty-state">No quarantined failed runs found.</td></tr>`;
    const held = data.consoleValuesHeld;
    return `<div class="view">
      <div class="glass-card">
        <div class="section-head" style="justify-content:space-between;">
          <div><h2 class="card-title">4-Gate + Item 5</h2>
          <div class="card-sub">${esc(data.latestLabel || "No benchmark results yet")}</div></div>
          <div class="badge-row">
            ${pill(`Overall: ${data.gateOverall || "-"}`, badgeClass(data.gateOverall))}
            ${pill(`consoleValuesHeld: ${held === true ? "true" : held === false ? "false" : "-"}`, held === true ? "pass" : held === false ? "fail" : "")}
          </div>
        </div>
        <div class="gates-grid">${gateCards}</div>
        ${anyManualGate ? `<div class="gate-note" title="${esc(MANUAL_GATE_NOTE)}">${esc(MANUAL_GATE_NOTE)}</div>` : ""}
      </div>
      <div class="glass-card">
        <h2 class="card-title">Failed Runs Quarantine</h2>
        <p class="card-sub">Quarantined failed runs with crash details.</p>
        <div class="table-wrap"><table>
          <thead><tr><th>Run ID</th><th>Status</th><th>Failure</th><th>TDR / Crash Codes</th><th>Reason</th><th></th></tr></thead>
          <tbody>${failedRows}</tbody>
        </table></div>
      </div>
    </div>`;
  }

  function wireGates() {
    $$("[data-failed-open]", $("#viewRoot")).forEach((btn) => {
      btn.onclick = () => call("open_failed_folder", btn.dataset.failedOpen);
    });
  }

  function renderDirector() {
    const data = state.director || {};
    const timelines = data.timelines || [];
    const rows = timelines.length ? timelines.map((t) => `
      <tr>
        <td><strong>${esc(t.pass)}</strong></td>
        <td class="mono">${esc(t.file)}</td>
        <td class="mono">${esc(t.keyframes)}</td>
        <td class="mono">${esc(t.events)}</td>
        <td class="mono">${esc(t.weather)}</td>
        <td class="mono">${esc(t.follow)}</td>
        <td class="mono">${esc(t.firefight)}</td>
        <td class="mono">${esc(t.explosion)}</td>
        <td class="mono">${esc(t.seed)}</td>
        <td class="mono">${esc((t.sha256 || "").slice(0, 24))}</td>
      </tr>`).join("") : `<tr><td colspan="10" class="empty-state">No timelines found in fairbench-kit/timelines.</td></tr>`;
    return `<div class="view">
      <div class="glass-card">
        <h2 class="card-title">FairBench Director</h2>
        <p class="card-sub">Timeline replay, Record Mode and IPC status.</p>
        <div class="info-grid">
          <div class="info-cell"><div class="k">Pipe</div><div class="v">${esc(data.pipe || "-")}</div></div>
          <div class="info-cell"><div class="k">Record Mode</div><div class="v warn">F9 Start / Stop - F10 Drop Marker</div></div>
          <div class="info-cell"><div class="k">Replay</div><div class="v">Catmull-Rom time-based 60 Hz</div></div>
          <div class="info-cell"><div class="k">Seed</div><div class="v accent">1337</div></div>
        </div>
        <div class="hash-line" style="margin-top:10px;">fairbench_director.dll SHA-256: ${esc(data.dllSha256 || "not found")} &nbsp;|&nbsp; ${esc(data.dllPath || "")}</div>
        <div class="toolbar-group" style="margin-top:12px;">
          <button class="btn btn-sm btn-primary" id="openDirectorFolder">Open Director Folder</button>
          <button class="btn btn-sm" id="openTimelinesFolder">Open Timelines Folder</button>
          <button class="btn btn-sm" id="openFairbenchFolder">Open FairBench Folder</button>
        </div>
      </div>
      <div class="glass-card">
        <h2 class="card-title">Timelines / Splines</h2>
        <p class="card-sub">Deterministic camera, weather and trigger timelines.</p>
        <div class="table-wrap"><table>
          <thead><tr><th>Pass</th><th>File</th><th>Keyframes</th><th>Events</th><th>Weather</th><th>Follow</th><th>Firefight</th><th>Explosion</th><th>Seed</th><th>SHA-256</th></tr></thead>
          <tbody>${rows}</tbody>
        </table></div>
      </div>
    </div>`;
  }

  function wireDirector() {
    const d = $("#openDirectorFolder"); if (d) d.onclick = () => call("open_director_folder", "director");
    const t = $("#openTimelinesFolder"); if (t) t.onclick = () => call("open_director_folder", "timelines");
    const f = $("#openFairbenchFolder"); if (f) f.onclick = () => call("open_director_folder", "fb");
  }

  function renderSettings() {
    const s = state.settings || {};
    const fields = s.fields || [];
    if (!Object.keys(settingsDraft).length) {
      fields.forEach((f) => { settingsDraft[f.key] = f.value; });
    }
    const fieldRows = fields.map((f) => `
      <div class="setting-row">
        <div class="label-col"><div class="label">${esc(f.label)}</div><div class="desc">${esc(f.desc)}</div></div>
        <input class="setting-input" data-setting-key="${esc(f.key)}" value="${esc(settingsDraft[f.key] ?? "")}"
               style="width:46%;min-width:180px;background:rgba(9,13,22,.62);border:1px solid var(--border);border-radius:var(--radius-ctrl);padding:8px 10px;font-family:var(--mono);font-size:11px;outline:none;" />
      </div>`).join("");
    return `<div class="view">
      <div class="settings-grid">
        <div class="glass-card">
          <h2 class="card-title">Paths &amp; Defaults</h2>
          <p class="card-sub">Project paths and defaults.</p>
          ${fieldRows}
          <div class="toolbar-group" style="margin-top:12px;">
            <button class="btn btn-primary btn-sm" id="saveSettings">Save project</button>
            <button class="btn btn-sm" id="settingsOpenKit">Open Kit Folder</button>
          </div>
        </div>
        <div class="glass-card">
          <h2 class="card-title">Appearance</h2>
          <div class="setting-row">
            <div class="label-col"><div class="label">Theme</div></div>
            ${selectHtml("settingsTheme",
              (state.themes && state.themes.length
                ? state.themes
                : (s.themeOptions || ["Nova Blue", "Blue Pink", "GTA VI Vibe"]).map((name) => ({ id: name, name }))
              ).map((t) => ({ value: t.id, label: t.name })),
              s.theme || "Nova Blue")}
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Background Image</div></div>
            <div class="toolbar-group">
              <button class="btn btn-sm" id="settingsSetBackground">Background Image</button>
              <button class="btn btn-sm btn-ghost" id="settingsClearBackground">Clear</button>
            </div>
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Dim</div></div>
            <div style="display:flex;align-items:center;gap:8px;">
              <input type="range" id="bgDimSlider" min="0.15" max="0.90" step="0.01" value="${Number.isFinite(Number(s.background_dim)) ? Number(s.background_dim) : 0.90}" />
              <span class="value" id="bgDimValue" style="min-width:38px;text-align:right;">${(Number.isFinite(Number(s.background_dim)) ? Number(s.background_dim) : 0.90).toFixed(2)}</span>
            </div>
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Backdrop Blur</div></div>
            <div style="display:flex;align-items:center;gap:8px;">
              <input type="range" id="bgBlurSlider" min="0" max="24" step="1" value="${Number.isFinite(Number(s.background_blur)) ? Number(s.background_blur) : 0}" />
              <span class="value" id="bgBlurValue" style="min-width:38px;text-align:right;">${Number.isFinite(Number(s.background_blur)) ? Number(s.background_blur) : 0}px</span>
            </div>
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Themes</div></div>
            <button class="btn btn-sm" id="settingsOpenThemes">Open Themes Folder</button>
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Active Kit</div></div>
            <div class="value">${esc(s.testKit || "-")}</div>
          </div>
          <div class="setting-row">
            <div class="label-col"><div class="label">Profile</div></div>
            <div class="value">${esc(s.profile || "-")}</div>
          </div>
        </div>
        <div class="glass-card" style="grid-column:1/-1;">
          <h2 class="card-title">Kit &amp; Workspace</h2>
          <div class="kv-list">
            <div class="kv"><span class="k">Project kit</span><span class="v">${esc(s.projectRoot || "-")}</span></div>
            <div class="kv"><span class="k">Kit root</span><span class="v">${esc(s.kitRoot || "-")}</span></div>
            <div class="kv"><span class="k">State file</span><span class="v">${esc(s.statePath || "-")}</span></div>
          </div>
          <div class="toolbar-group" style="margin-top:12px;">
            <button class="btn btn-sm" id="settingsRefresh">Refresh</button>
            <button class="btn btn-sm" id="settingsOpenKitFolder">Open Kit Folder</button>
          </div>
        </div>
      </div>
    </div>`;
  }

  function wireSettings() {
    $$("[data-setting-key]", $("#viewRoot")).forEach((input) => {
      input.oninput = () => { settingsDraft[input.dataset.settingKey] = input.value; };
    });
    const save = $("#saveSettings");
    if (save) save.onclick = async () => {
      const payload = Object.assign({}, settingsDraft);
      const theme = $("#settingsTheme");
      if (theme) payload.theme = theme.value;
      const result = await call("save_settings", payload);
      if (result && result.ok) settingsDraft = {};
    };
    $$("#settingsOpenKit, #settingsOpenKitFolder").forEach((btn) => {
      btn.onclick = () => call("open_kit_folder");
    });
    const theme = $("#settingsTheme");
    if (theme) theme.onchange = async () => {
      applyTheme(theme.value);
      await call("save_settings", { theme: theme.value });
    };
    const setBg = $("#settingsSetBackground");
    if (setBg) setBg.onclick = () => {
      const path = window.prompt("Background image path (.png, .jpg, .jpeg, .webp)", "");
      if (!path || !path.trim()) return;
      call("set_background_image", path.trim());
    };
    const clearBg = $("#settingsClearBackground");
    if (clearBg) clearBg.onclick = () => call("clear_background_image");
    const dimSlider = $("#bgDimSlider");
    if (dimSlider) {
      dimSlider.oninput = () => {
        const value = Number(dimSlider.value);
        document.documentElement.style.setProperty("--bg-dim", String(value));
        const label = $("#bgDimValue");
        if (label) label.textContent = value.toFixed(2);
      };
      dimSlider.onchange = () => call("save_settings", { background_dim: Number(dimSlider.value) });
    }
    const blurSlider = $("#bgBlurSlider");
    if (blurSlider) {
      blurSlider.oninput = () => {
        const value = Number(blurSlider.value);
        document.documentElement.style.setProperty("--bg-blur", `${value}px`);
        const label = $("#bgBlurValue");
        if (label) label.textContent = `${value}px`;
      };
      blurSlider.onchange = () => call("save_settings", { background_blur: Number(blurSlider.value) });
    }
    const themesBtn = $("#settingsOpenThemes");
    if (themesBtn) themesBtn.onclick = () => call("open_themes_folder");
    const refresh = $("#settingsRefresh");
    if (refresh) refresh.onclick = () => refreshState();
  }

  function renderView() {
    const root = $("#viewRoot");
    if (!root || !state) return;
    let html = "";
    if (current === "benchmarks") { html = renderBenchmarks(); root.innerHTML = html; wireBenchmarks(); }
    else if (current === "queue") { html = renderQueue(); root.innerHTML = html; wireQueue(); }
    else if (current === "results") { html = renderResults(); root.innerHTML = html; wireResults(); }
    else if (current === "gates") { html = renderGates(); root.innerHTML = html; wireGates(); }
    else if (current === "director") { html = renderDirector(); root.innerHTML = html; wireDirector(); }
    else { html = renderSettings(); root.innerHTML = html; wireSettings(); }
    root.scrollTop = 0;
    updateLiveStrip(state.live || {});
  }

  function updateLiveStrip(live) {
    if (!live) return;
    const stateEl = $("#liveState");
    if (!stateEl) return;
    stateEl.textContent = live.state || "IDLE";
    stateEl.classList.toggle("running", Boolean(live.running));
    const p = $("#livePass"); if (p) p.textContent = live.pass || "pass0_prologue -> pass3_city";
    const e = $("#liveElapsed"); if (e) e.textContent = `Elapsed: ${Number(live.elapsed || 0).toFixed(1)}s`;
    const f = $("#liveFps"); if (f) f.textContent = `Live FPS: ${live.fps || "-"}`;
    const v = $("#liveVram"); if (v) v.textContent = `VRAM: ${live.vram || "-"}`;
  }

  async function refreshState() {
    const bridge = api();
    if (!bridge) return;
    try {
      state = await bridge.get_state();
      renderAll();
    } catch (err) {
      setStatus("Bridge error: " + String(err));
    }
  }

  async function pollLive() {
    const bridge = api();
    if (bridge && typeof bridge.live_status === "function") {
      try {
        const live = await bridge.live_status();
        updateLiveStrip(live);
      } catch (_) {}
    }
  }

  function openModal() {
    $("#modalBackdrop").classList.remove("hidden");
    $("#buildUrls").focus();
  }
  function closeModal() { $("#modalBackdrop").classList.add("hidden"); }

  function wireStatic() {
    $$("#nav .nav-item").forEach((btn) => {
      btn.onclick = () => { current = btn.dataset.view; updateNav(); updateTopbar(); renderView(); };
    });
    const sidebarKit = $("#sidebarKit");
    if (sidebarKit) sidebarKit.onchange = () => call("set_test_kit", sidebarKit.value);
    const addKit = $("#sidebarAddKit"); if (addKit) addKit.onclick = () => call("add_kit");
    const remKit = $("#sidebarRemoveKit"); if (remKit) remKit.onclick = () => call("remove_kit");
    const refresh = $("#refreshBtn"); if (refresh) refresh.onclick = () => refreshState();
    const modalClose = $("#modalClose"); if (modalClose) modalClose.onclick = closeModal;
    const cancel = $("#cancelModal"); if (cancel) cancel.onclick = closeModal;
    const backdrop = $("#modalBackdrop"); if (backdrop) backdrop.onclick = (e) => { if (e.target === backdrop) closeModal(); };
    const submit = $("#submitUrls");
    if (submit) submit.onclick = async () => {
      const text = $("#buildUrls").value.trim();
      const result = await call("add_builds", text);
      if (result && result.ok) { closeModal(); $("#buildUrls").value = ""; current = "queue"; updateNav(); updateTopbar(); renderView(); }
    };
    const impExe = $("#importExe"); if (impExe) impExe.onclick = () => call("import_local_build", false);
    const impFolder = $("#importFolder"); if (impFolder) impFolder.onclick = () => call("import_local_build", true);
    document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeModal(); });
  }

  window.previewShowView = (view) => {
    current = view;
    updateNav();
    updateTopbar();
    renderView();
  };

  window.previewApplyTheme = (name) => {
    const themes = (state && Array.isArray(state.themes)) ? state.themes : [];
    const match = themes.find((t) => t.id === name || t.name === name);
    applyTheme(match || name);
    if (state && state.settings && match) state.settings.theme = match.id;
    const sel = $("#settingsTheme");
    if (sel && match) sel.value = match.id;
  };

  async function initState() {
    setStatus("Connecting...");
    wireTauriEvents();
    try {
      state = await api().get_state();
      renderAll();
      setStatus(state.status || "Ready");
    } catch (err) {
      setStatus("Load error: " + String(err));
    }
    setInterval(pollLive, 1000);
  }

  window.addEventListener("pywebviewready", initState);

  document.addEventListener("DOMContentLoaded", () => {
    applyTheme("Nova Blue");
    wireStatic();
    if (isTauri()) {
      initState();
    } else if (window.pywebview && window.pywebview.api) {
      window.dispatchEvent(new Event("pywebviewready"));
    } else {
      setStatus("Waiting for Luna Bench bridge...");
    }
  });
})();
