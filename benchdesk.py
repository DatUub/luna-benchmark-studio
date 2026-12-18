"""Benchmark Studio desktop application."""
import csv
import importlib.util
import json
import math
import os
import queue
import re
import runpy
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import NamedTuple

import bench_core as core
from bench_art import AssetSheet, VICE_LOGO_STOPS, gradient_logo, sunset_foreground, sway_palms
from bench_nebula import nebula_beacon
from bench_scroll import SmoothScrolling

@dataclass(frozen=True)
class Palette:
    bg: str
    side: str
    panel: str
    line: str
    text: str
    muted: str
    accent: str
    field: str
    alt: str
    select: str
    button: str
    danger: str
    chart: tuple
    action_text: str
    action_hover: str
    action_solid: str
    action_pressed: str
    disabled: str
    success: str
    warning: str


@dataclass(frozen=True)
class Layout:
    sidebar_width: int
    sidebar_padding: int
    logo_size: int
    hero_height: int
    font_delta: int
    card_padding: tuple
    row_height: int
    field_gap: int
    home_layout: str


@dataclass(frozen=True)
class Theme:
    palette: Palette
    layout: Layout


DEFAULT_THEME = "Lunar Dark"
LUNAR_THEME = "Lunar Studio"
MACABRE_THEME = "Crimson Macabre"
NEBULA_LOGO_STOPS = ((0, "#8B7CF6"), (.52, "#2DD4BF"), (1, "#C9D6E8"))
NAV_TABS = {
    "Workspace": ("Home", "home"),
    "Builds": ("Builds", "builds"),
    "Results": ("Results", "results_icon"),
    "Settings": ("Settings", "settings"),
}
MACABRE_TAB_CAPTIONS = {"Builds": "Cultist Builds", "Results": "Results & Rituals", "Settings": "Eldritch Settings"}


def activity_status_text(settings=None):
    """Settings status label: Disconnected / Linked (<discord_id>)."""
    settings = settings or {}
    discord_id = str(settings.get("paired_discord_id") or "")
    if settings.get("paired_token"):
        return f"Linked ({discord_id})" if discord_id else "Linked"
    return "Disconnected"


def transparency_screen_text():
    """Exact text of the transparency screen shown before /luna/pair."""
    return (
        "Before Luna links to actiVIty, here is exactly what can leave this PC.\n\n"
        "COLLECTED AND SENT (in scrubbed drafts)\n"
        "- Hardware class info: GPU model, CPU, RAM, VRAM, OS name and build\n"
        "- FPS, frametime, and pacing numbers per pass (averages, lows, frame counts)\n"
        "- Gate receipts (G1-G4) and fair-check status\n"
        "- Crash flags and scrubbed crash log lines, including module names and error codes\n\n"
        "NEVER SENT\n"
        "- Windows usernames, PC names, and home folder paths\n"
        "- Serial numbers, MAC addresses, and IP addresses\n"
        "- Unscrubbed logs (everything is scrubbed on this device first)\n"
        "- Memory dumps (.dmp, .mdmp, .etl, .evtx are stripped at pack time)\n\n"
        "HOW SCRUBBING WORKS\n"
        "Private substrings become [folder], [user], or [redacted]; log lines, module "
        "names, and error codes stay intact. Finished runs save as local scrubbed drafts "
        "you can preview in full before sending. The server re-scans every upload and "
        "quarantines anything it flags.\n\n"
        "VERIFY IT YOURSELF (open source)\n"
        "- Telemetry schema: docs/TELEMETRY-SCHEMA.md\n"
        "- Scrub rules: scrub.py (bundled with Luna; also ships standalone in the manual kit)\n"
        "- Client code: activity_client.py\n\n"
        "All connection switches default OFF. OFF means zero fetching and zero sending. "
        "Unlinking in Settings cuts the Luna connection without affecting Discord claims "
        "or manual kit runs."
    )
THEMES = {
    DEFAULT_THEME: Theme(
        Palette(
            bg="#101820", side="#141e28", panel="#1a2632", line="#334455",
            text="#edf3f8", muted="#acbed0", accent="#83d6f4", field="#111c26",
            alt="#192733", select="#244153", button="#263847", danger="#ffc2b9",
            chart=("#83d6f4", "#a9a0ff", "#6fdfb3", "#ffc585", "#fd8fb2"),
            action_text="#10212a", action_hover="#abe9fa", action_solid="#83d6f4",
            action_pressed="#abe9fa", disabled="#658095",
            success="#83dbc5", warning="#e6ba87",
        ),
        Layout(194, 15, 140, 144, 0, (15, 11), 33, 3, "split"),
    ),
    "Vice City Nights": Theme(
        Palette(
            bg="#150A2E", side="#100820", panel="#221142", line="#664D91",
            text="#FFF3E0", muted="#C9B8E8", accent="#35E0FF", field="#150A2E",
            alt="#1B1035", select="#442D69", button="#301B50", danger="#FFACC5",
            chart=("#35E0FF", "#FF3E9A", "#FF8A3D", "#C9B8E8", "#FFD166"),
            action_text="#150A2E", action_hover="#9AEEFF", action_solid="#FF3E9A",
            action_pressed="#FF8A3D", disabled="#A391BE",
            success="#8CE6C2", warning="#FFD166",
        ),
        Layout(272, 22, 176, 188, 2, (22, 16), 39, 5, "stacked"),
    ),
    LUNAR_THEME: Theme(
        Palette(
            bg="#070512", side="#100C24", panel="#14102E", line="#65588A",
            text="#EDEAFF", muted="#C9D6E8", accent="#7DD3FC", field="#0D0A20",
            alt="#191531", select="#382D67", button="#252049", danger="#FFB2CA",
            chart=("#7DD3FC", "#A99AFF", "#2DD4BF", "#FFC88D", "#F5A9DD"),
            action_text="#070512", action_hover="#B6A9FF", action_solid="#8B7CF6",
            action_pressed="#A99AFF", disabled="#9187AB",
            success="#2DD4BF", warning="#FFD28F",
        ),
        Layout(272, 22, 176, 188, 2, (22, 16), 39, 5, "stacked"),
    ),
    MACABRE_THEME: Theme(
        Palette(
            bg="#151311", side="#1B1815", panel="#241F1B", line="#584735",
            text="#F5E8D2", muted="#C9BBA7", accent="#D8B784", field="#1A1614",
            alt="#211B18", select="#482823", button="#312722", danger="#FFB3A8",
            chart=("#E08675", "#D8B784", "#ACC4AA", "#ADBBD6", "#DCB0BD"),
            action_text="#FFF2DF", action_hover="#A2493D", action_solid="#86372E",
            action_pressed="#6F2A23", disabled="#A09282", success="#BCCBB0", warning="#EAC18A",
        ),
        Layout(230, 18, 151, 220, 0, (22, 15), 35, 4, "split"),
    ),
}


def theme_name(value):
    return value if isinstance(value, str) and value in THEMES else DEFAULT_THEME


MAX_QUEUE_BATCH = 64


def blend_color(start, end, amount):
    values = (round(int(start[index:index + 2], 16) * (1 - amount)
                    + int(end[index:index + 2], 16) * amount) for index in (1, 3, 5))
    return "#" + "".join(f"{value:02x}" for value in values)


def slide_meter(canvas, elapsed=None):
    width = canvas.winfo_width()
    if width < 2:
        return
    length = max(20, width * .24)
    left = ((elapsed % 1.15) / 1.15 * (width + length) - length
            if elapsed is not None else (width - length) / 2)
    height = canvas.winfo_height()
    canvas.coords("track", 0, 0, width, height)
    canvas.coords("segment", left, 0, left + length, height)
    canvas.coords("shine", left + length * .75, 0, left + length, height)
    canvas.coords("ember", left + length - 2, 1, left + length, height - 1)


class BuildTransfer(NamedTuple):
    name: str
    log: Path | None
    position: str = ""


def build_transfer_phase(log_text):
    for original in reversed(log_text.splitlines()):
        if original.startswith("Downloading test patch ·"):
            return original
        line = original.lower()
        if "[8/8]" in line or "compiled:" in line:
            return "Finishing setup"
        if line == "compiling build" or "compiling without --locked" in line:
            return "Compiling build"
        if "[7/8]" in line:
            return "Downloading source"
        if "[6/8]" in line:
            return "Downloading runtime files"
    return "Preparing build"


class BuildFailure(NamedTuple):
    summary: str
    log: Path


def log_stamp(path):
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_mtime_ns, info.st_size


def build_diagnostic(error, job_log, candidates):
    # Prefer the real compiler or Git diagnostic over the kit's cleanup messages.
    diagnostic = re.compile(r"\b(?:(?:fatal\s+)?error\s+(?:C|D|LNK)\d+:|error\[E\d+\]:|fatal:)\s*.+", re.I)
    fallback = job_log
    for path, before in candidates:
        current = log_stamp(path)
        if current is None or current == before or not current[1]:
            continue
        try:
            with path.open(encoding="utf-8-sig", errors="replace") as log:
                match = next((found for line in log if (found := diagnostic.search(line))), None)
        except OSError:
            continue
        if match:
            return BuildFailure(match.group().strip()[:480], path)
        if fallback == job_log:
            fallback = path
    return BuildFailure(str(error)[:480], fallback)


class NebulaSurfaces:
    """Coordinate static backdrop slices with the settled Tk layout."""

    def __init__(self, studio):
        self.studio = studio
        self.timer = None
        self.cards = ()
        self.sidebar_size = None
        self._drawn_page = None

    def cancel(self):
        if self.timer is not None:
            self.studio.after_cancel(self.timer)
            self.timer = None

    def schedule(self):
        if self.studio.nebula:
            self.cancel()
            self.timer = self.studio.after(55, self.draw)

    def watch(self, widget, *, moves=False):
        geometry = None

        def configured(event):
            nonlocal geometry
            size = event.width, event.height
            if moves:
                size += event.x, event.y
            if size != geometry:
                geometry = size
                self.schedule()

        widget.bind("<Configure>", configured, add="+")

    @staticmethod
    def box(widget, origin, offset=(0, 0)):
        x = widget.winfo_rootx() - origin.winfo_rootx() + offset[0]
        y = widget.winfo_rooty() - origin.winfo_rooty() + offset[1]
        return x, y, x + widget.winfo_width(), y + widget.winfo_height()

    def draw(self):
        self.timer = None
        app = self.studio
        if not app.nebula or not app.winfo_viewable():
            return
        width, height = app.winfo_width(), app.winfo_height()
        sidebar_size = width, app.sidebar.winfo_height()
        canvas, hero = app.home_canvas, app.hero
        if canvas is None and sidebar_size == self.sidebar_size and self._drawn_page == app.page:
            return
        p = app.palette
        body = app.body
        if canvas is not None:
            offset = self.box(canvas, app)[:2]
            hero_box = self.box(hero, body, offset)
            scene_bottom = offset[1] + body.winfo_height()
        else:
            left = app.sidebar.winfo_width() + 25
            hero_box = left, 20, max(left + 1, width - 25), 20 + app.theme.layout.hero_height
            scene_bottom = height
        size = ((width + 15) // 16 * 16, (max(1120, height, scene_bottom) + 15) // 16 * 16)
        if not app.art.prepare_nebula(size, hero_box, p.bg, p.panel):
            if hero is not None:
                self.hero_picture(hero, None)
            return

        self.paint_panel(app.sidebar, app, (0, 0), p.side)
        self.sidebar_size = sidebar_size
        self._drawn_page = app.page
        if canvas is None:
            # Builds/Results/Settings: backdrop behind the body plus glass slices
            # on every top-level card/toolbar surface, so transparency reads on
            # every scene, not just Home.
            self.paint_image(body, self.box(body, app, (0, 0)))
            for frame, base in self._surface_frames(body):
                self.paint_panel(frame, app, (0, 0), base)
            for frame, base in self._surface_frames(app.main, skip=body):
                self.paint_panel(frame, app, (0, 0), base)
            return
        self.paint_image(body, self.box(body, body, offset))
        for card in self.cards:
            self.paint_panel(card, body, offset, p.panel)
        canvas.delete("nebula_floor")
        bottom = body.winfo_height()
        if bottom < canvas.winfo_height():
            x, y = offset
            canvas.nebula_floor = app.art.nebula_photo(
                (x, y + bottom, x + canvas.winfo_width(), y + canvas.winfo_height()))
            canvas.create_image(0, bottom, image=canvas.nebula_floor, anchor="nw", tags="nebula_floor")
        else:
            canvas.nebula_floor = None
        self.hero_picture(hero, hero_box)

    def _surface_frames(self, root, skip=None):
        found = []

        def visit(widget):
            for child in widget.winfo_children():
                if child is skip or not child.winfo_manager():
                    continue
                if isinstance(child, tk.Frame) and child.cget("bg") in (self.studio.palette.panel, self.studio.palette.bg):
                    found.append((child, child.cget("bg")))
                elif isinstance(child, tk.Frame):
                    visit(child)

        visit(root)
        return found

    def paint_panel(self, panel, origin, offset, base):
        box = self.box(panel, origin, offset)
        self.paint_image(panel, box, glass=True)
        plate = getattr(panel, "nebula_plate", None)
        for child in panel.winfo_children():
            if child is plate or not child.winfo_manager():
                continue
            if isinstance(child, tk.Frame) and child.cget("bg") == base:
                # Navigation rows already carry solid, independently styled controls.
                if panel is not self.studio.sidebar:
                    self.paint_panel(child, origin, offset, base)
            elif isinstance(child, (tk.Label, ttk.Checkbutton)):
                self.sample_widget(child, origin, offset)
            elif child is getattr(self.studio, "nebula_logo", None):
                child.nebula_picture = self.studio.art.nebula_photo(self.box(child, origin, offset), glass=True)
                child.itemconfigure("plate", image=child.nebula_picture)

    def sample_widget(self, widget, origin, offset):
        left, top, right, bottom = self.box(widget, origin, offset)
        color = self.studio.art.nebula_color((left + right) // 2, (top + bottom) // 2)
        if isinstance(widget, ttk.Checkbutton):
            self.studio.style.configure("Nebula.TCheckbutton", background=color)
            widget.configure(style="Nebula.TCheckbutton")
        else:
            widget.configure(bg=color)

    def paint_image(self, widget, box, *, glass=False):
        inset = int(widget.cget("highlightthickness"))
        left, top, right, bottom = box
        inner = left + inset, top + inset, right - inset, bottom - inset
        if inner[2] <= inner[0] or inner[3] <= inner[1]:
            return
        plate = getattr(widget, "nebula_plate", None)
        if plate is None or not plate.winfo_exists():
            plate = widget.nebula_plate = tk.Label(widget, bd=0, highlightthickness=0)
            plate.lower()
        plate.picture = self.studio.art.nebula_photo(inner, glass=glass)
        plate.configure(image=plate.picture)
        plate.place(x=inset, y=inset, width=inner[2] - inner[0], height=inner[3] - inner[1], bordermode="ignore")

    def hero_picture(self, hero, box):
        app = self.studio
        hero.delete("art", "beacon", "station_label")
        hero.beacon_lit = False
        if box is None:
            size = (max(16, round(hero.winfo_width() * .82 / 16) * 16), max(1, hero.winfo_height() - 2))
            hero.picture = app.art.photo("hero", size, background=app.palette.field)
            item = hero.create_image(hero.winfo_width() - 1, hero.winfo_height() / 2,
                                     anchor="e", image=hero.picture, tags="art")
        else:
            left, top, right, bottom = box
            hero.picture = app.art.nebula_photo((left + 1, top + 1, right - 1, bottom - 1))
            item = hero.create_image(1, 1, anchor="nw", image=hero.picture, tags="art")
            x, y, scale = nebula_beacon(box)
            x, y = x - left, y - top
            radius = 6 * scale
            hero.create_oval(x - radius, y - radius, x + radius, y + radius, outline=app.palette.accent,
                             state="hidden", tags="beacon")
            hero.create_text(x - 70 * scale, y + 16 * scale, text="ORB-01", anchor="e", fill=app.palette.text,
                             font=app.font(7, "bold"), tags="station_label")
        hero.tag_lower(item)


class SidebarDropdown(tk.Menubutton):
    """Reliable menu dropdown used in the sidebar (native menus always open)."""

    def __init__(self, parent, values, value, command, **kwargs):
        super().__init__(parent, text=str(value), anchor="w", indicatoron=True, relief="flat",
                         bd=1, padx=9, pady=5, cursor="hand2", **kwargs)
        self._values = [str(v) for v in values]
        self._command = command
        self._menu = tk.Menu(self, tearoff=0)
        self.configure(menu=self._menu)
        self._style_menu()
        self._rebuild()

    def _style_menu(self, **colors):
        opts = {"bg": colors.get("bg", self.cget("bg")), "fg": colors.get("fg", self.cget("fg")),
                "activebackground": colors.get("activebackground", self.cget("bg")),
                "activeforeground": colors.get("activeforeground", self.cget("fg"))}
        self._menu.configure(**opts)

    def apply_colors(self, bg, fg, activebackground, activeforeground):
        self.configure(bg=bg, fg=fg, activebackground=activebackground, activeforeground=activeforeground,
                       highlightbackground=bg)
        self._menu.configure(bg=activebackground, fg=fg, activebackground=activebackground,
                             activeforeground=fg)

    def _rebuild(self):
        self._menu.delete(0, "end")
        for value in self._values:
            self._menu.add_command(label=value, command=lambda v=value: self._choose(v))

    def _choose(self, value):
        self.set(value)
        if self._command:
            self._command()

    def get(self):
        return self.cget("text")

    def set(self, value):
        self.configure(text=str(value))

    def current(self, index=None):
        if index is None:
            try:
                return self._values.index(self.get())
            except ValueError:
                return -1
        if isinstance(index, int) and 0 <= index < len(self._values):
            self.set(self._values[index])
        return index

    def configure(self, cnf=None, **kwargs):
        if isinstance(cnf, dict) and "values" in cnf:
            cnf = dict(cnf)
            values = cnf.pop("values")
            self._values = [str(v) for v in values]
            self._rebuild()
            if not cnf and not kwargs:
                return None
        if "values" in kwargs:
            values = kwargs.pop("values")
            self._values = [str(v) for v in values]
            self._rebuild()
        if cnf is not None and kwargs:
            return super().configure(cnf, **kwargs)
        if cnf is not None:
            return super().configure(cnf)
        return super().configure(**kwargs)

    config = configure


class Studio(tk.Tk):
    def __init__(self, test_patch=None):
        super().__init__()
        self.smooth_scrolling = SmoothScrolling(self)
        self.test_patch = test_patch
        self.withdraw()
        self.title(f"LUNA Benchmark Studio {core.APP_VERSION}")
        self.geometry("1210x790")
        self.minsize(980, 720)
        self.art = AssetSheet(core.APP / "assets" / "luna-asset-sheet.png")
        self.window_icon = self.art.photo("desktop", (64, 64))
        self.iconphoto(True, self.window_icon)
        self.state = self.load_library()
        core.activity_settings(self.state)  # migrate actiVIty opt-ins, all default OFF
        self.claimed_assignments = []
        self.claimed_assignments_error = ""
        for item in self.state.get("projects", []):
            if isinstance(item, dict):
                core.project_test_kit(item)
                core.project_run_queue(item)
                item.setdefault("local_builds", [])
        self.style = ttk.Style(self)
        self.style.theme_use("clam")
        self.default_field_borders = {name: self.style.map(name, "bordercolor")
                                      for name in ("TEntry", "TCombobox")}
        self.default_background = self.style.map(".", "background")
        self.default_trough = self.style.lookup(".", "troughcolor")
        self.default_check = self.style.lookup("TCheckbutton", "indicatorbackground")
        self.default_check_map = self.style.map("TCheckbutton", "indicatorbackground")
        self._logo_cache = {}
        self.configure_theme()
        self.job = None
        self.activity_zip_project = None
        self.messages = queue.Queue()
        self.hang_queue = queue.Queue()
        self.tdr_queue = queue.Queue()
        self.hang_seen_stamp = None
        self.tdr_started = False
        self.crash_banner = None
        self.crash_banner_bar = None
        self.update_messages = queue.Queue()
        self.update_cache = {}
        self.visibility_cache = {}
        self.visibility_pending = set()
        self.visibility_messages = queue.Queue()
        self.visibility_buttons = {}
        self.latest_ref_cache = {}
        self.latest_pending = set()
        self.latest_messages = queue.Queue()
        self.build_title_labels = {}
        self.update_scan = None
        self.activity_catalog = core.load_bundled_activity_builds()
        self.activity_catalog_live = False
        self.activity_catalog_kit = None
        self.activity_catalog_due = 0
        self.activity_catalog_loading = False
        self.activity_catalog_messages = queue.Queue()
        self.auto_update = not test_patch and bool(self.state.get("auto_update", True))
        self.update_channel = "prerelease" if str(self.state.get("update_channel", "stable")).strip().lower() in ("prerelease", "pre-release", "beta", "preview", "all") else "stable"
        self.app_update_queue = queue.Queue()
        self.app_update_info = None
        self.app_update_file = None
        self.app_update_checking = False
        self.app_update_downloading = False
        self.app_update_progress = ""
        self.app_update_dismissed = False
        self.app_update_prompted_key = ""
        self.app_update_timer = None
        self.build_log = None
        self.last_failed_build_log = None
        self.build_job = ""
        self.build_transfer = None
        self.transfer_card = None
        self.find_build = ""
        self.batch_cancel = None
        self.gpu_choice = "All GPUs"
        self.gpu_filter = None
        self.queue_visible_btn = None
        self.fields = {}
        self.field_values = {}
        self.queue_active = False
        self.queue_selection_ids = None
        self.active_queue_item_id = ""
        self.fairbench_run = None
        self.last_failed_run = ""
        self.queue_tree = None
        self.gate_labels = {}
        self.page = ""
        self.setup_open = False
        self.hardware = None
        self.hero = None
        self.nav_started = None
        self.motion_timer = None
        self.macabre_candle = None
        self.macabre_sigil = None
        self.macabre_run_paint = None
        self.nebula_surfaces = NebulaSurfaces(self)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.status = tk.StringVar(value="Ready")
        self.sidebar = tk.Frame(self, pady=20, highlightthickness=1)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        self.nebula_surfaces.watch(self.sidebar)
        self.build_sidebar()
        self.right = tk.Frame(self, bg=self.palette.bg)
        self.right.pack(side="left", fill="both", expand=True)
        self.update_banner = tk.Frame(self.right, bg=self.palette.bg)
        self.main = tk.Frame(self.right, bg=self.palette.bg, padx=25, pady=20)
        self.main.pack(side="top", fill="both", expand=True)
        self.nebula_surfaces.watch(self.main, moves=True)
        self.show("Workspace")
        self.bind("<FocusIn>", self.reveal_home_focus, add="+")
        self.bind("<Map>", self.window_visibility, add="+")
        self.bind("<Unmap>", self.window_visibility, add="+")
        self.poll_timer = self.after(250, self.poll)
        self.hardware_queue = queue.Queue()
        threading.Thread(target=self.read_hardware, args=(self.hardware_queue,), daemon=True).start()
        threading.Thread(target=self.watch_gpu_hang, daemon=True).start()
        self.hardware_timer = self.after(200, self.poll_hardware)
        self.app_update_timer = self.after(1500, self.maybe_check_app_update)
        self.deiconify()
        self.schedule_tdr_check()
        if test_patch:
            self.activity_catalog_due = float("inf")
            self.show("Builds")
            self.after(400, self.start_test_download)

    @property
    def palette(self):
        return self.theme.palette

    # The stacked layout shares sizing, typography and solid action button metrics.
    # Nebula selects its own artwork independently of these layout metrics.
    @property
    def roomy(self):
        return self.theme.layout.home_layout == "stacked"

    @property
    def nebula(self):
        return self.theme is THEMES[LUNAR_THEME]

    @property
    def macabre(self):
        return self.theme is THEMES[MACABRE_THEME]

    def font(self, size, weight="normal", family="Segoe UI"):
        if core.PLATFORM == "linux":
            family = {"Segoe UI": "DejaVu Sans", "Consolas": "DejaVu Sans Mono"}.get(family, family)
        return family, size + self.theme.layout.font_delta, weight

    def heading_font(self, size):
        family = ("DejaVu Serif" if core.PLATFORM == "linux" else "Georgia") if self.macabre else "Segoe UI"
        return self.font(size, "bold", family)

    def configure_theme(self):
        p, layout = self.palette, self.theme.layout
        self.configure(bg=p.bg)
        style = self.style
        style.configure(".", font=self.font(10)[:2], background=p.panel, foreground=p.text,
                        fieldbackground=p.field, bordercolor=p.line, lightcolor=p.line, darkcolor=p.line,
                        selectbackground=p.select, selectforeground=p.text,
                        troughcolor=p.field if self.roomy else self.default_trough)
        style.map(".", background=[("disabled", p.panel), ("active", p.select)]
                  if self.roomy else self.default_background)
        style.configure("TCheckbutton", indicatorbackground=p.field if self.roomy or self.macabre else self.default_check)
        style.map("TCheckbutton", indicatorbackground=[("disabled", p.panel), ("selected", p.accent), ("pressed", p.select)]
                  if self.roomy or self.macabre else self.default_check_map)
        style.configure("TEntry", padding=5 + layout.font_delta, insertcolor=p.text)
        style.configure("TCombobox", padding=6 + layout.font_delta, arrowsize=13, arrowcolor=p.accent)
        style.map("TCombobox", fieldbackground=[("readonly", p.field)], background=[("readonly", p.panel)],
                  foreground=[("readonly", p.text), ("disabled", p.muted)])
        for name, default in self.default_field_borders.items():
            style.map(name, bordercolor=[("focus", p.accent)] if self.roomy else default)
        style.configure("Treeview", rowheight=layout.row_height, background=p.field, fieldbackground=p.field,
                        foreground=p.text)
        style.map("Treeview", background=[("selected", p.select)], foreground=[("selected", p.text)])
        style.configure("Treeview.Heading", font=self.font(10, "bold"), padding=(10, 8),
                        background=p.panel, foreground=p.text)
        style.map("Treeview.Heading", background=[("active", p.select)])
        style.configure("Vertical.TScrollbar", background=p.select, troughcolor=p.field, arrowcolor=p.muted)
        style.configure("Horizontal.TScrollbar", background=p.select, troughcolor=p.field, arrowcolor=p.muted)
        menu_bg, menu_fg = ("#E6D4B2", "#2F2118") if self.macabre else (p.field, p.text)
        menu_selected = "#77362F" if self.macabre else p.select
        for option, value in (("background", menu_bg), ("foreground", menu_fg),
                              ("selectBackground", menu_selected), ("selectForeground", p.text)):
            self.option_add(f"*TCombobox*Listbox.{option}", value)
        field_font = self.font(10)[:2] if self.roomy else "TkTextFont"
        for widget in ("TEntry", "TCombobox", "TCombobox*Listbox"):
            self.option_add(f"*{widget}.font", field_font)

    def build_sidebar(self):
        layout = self.theme.layout
        self.nebula_surfaces.sidebar_size = None
        for child in self.sidebar.winfo_children():
            child.destroy()
        self.macabre_candle = None
        self.sidebar.configure(bg=self.palette.side, width=layout.sidebar_width, padx=layout.sidebar_padding,
                               highlightbackground=self.palette.line)
        if self.macabre:
            self.macabre_plate(self.sidebar, corner_size=35)
        try:
            self.logo_image = self.logo()
        except Exception:
            self.logo_image = tk.PhotoImage(width=1, height=1)
            self.logo_image.transparency_set(0, 0)
        self.nebula_logo = None
        if self.nebula:
            logo = self.nebula_logo = tk.Canvas(self.sidebar, width=layout.logo_size, height=layout.logo_size,
                                                bg=self.palette.side, highlightthickness=0)
            logo.create_image(0, 0, anchor="nw", tags="plate")
            logo.create_image(layout.logo_size / 2, layout.logo_size / 2, image=self.logo_image)
        else:
            logo = tk.Label(self.sidebar, image=self.logo_image, bg=self.palette.side, bd=0)
        logo.pack(pady=(1, 12))
        divider = self.macabre_icon(self.sidebar, "divider", (161, 18)) if self.macabre else None
        if divider:
            divider.pack(pady=(0, 8))
        else:
            self.separator(self.sidebar).pack(fill="x", pady=(0, 12))
        self.nav = {}
        self.nav_art = {}
        for name, (caption, glyph) in NAV_TABS.items():
            if self.macabre:
                caption = MACABRE_TAB_CAPTIONS.get(name, caption)
            row = tk.Frame(self.sidebar, bg=self.palette.side, highlightthickness=1,
                           highlightbackground=self.palette.side)
            row.pack(fill="x", pady=3)
            indicator = tk.Frame(row, width=3, bg=self.palette.side)
            indicator.pack(side="left", fill="y")
            size = 18 + layout.font_delta
            sprite = self.art.macabre_sprite(glyph, (size, size)) if self.macabre else None
            self.nav_art[name] = (sprite, sprite) if sprite else tuple(
                self.art.photo(glyph, (size, size), tint=color, recolor=True)
                for color in (self.palette.muted, self.palette.accent))
            button = self.button(row, f"  {caption}", lambda name=name: self.show(name))
            button.configure(anchor="w", image=self.nav_art[name][0], compound="left", padx=10,
                             pady=7 + layout.font_delta)
            button.pack(side="left", fill="x", expand=True)
            button.bind("<Enter>", lambda _, tab=name: self.style_navigation_tab(tab, hover=True))
            button.bind("<Leave>", lambda _, tab=name: self.style_navigation_tab(tab))
            button.bind("<Return>", lambda _, item=button: item.invoke())
            for key, step in (("<Up>", -1), ("<Down>", 1)):
                button.bind(key, lambda _, tab=name, offset=step: self.navigate_tab(tab, offset))
            self.nav[name] = (button, indicator, row)
        self.separator(self.sidebar).pack(fill="x", pady=(14 if self.roomy else 18, 12))
        caption = self.palette.accent if self.roomy else self.palette.muted
        selectors = tk.Frame(self.sidebar, bg=self.palette.side)
        if not self.macabre:
            selectors.pack(fill="x")
        theme_caption = tk.Frame(selectors, bg=self.palette.side)
        theme_caption.pack(fill="x", pady=(0, 7))
        self.label(theme_caption, "Theme", 10, caption, True).pack(side="left")
        if self.macabre and (wax := self.macabre_icon(theme_caption, "wax", (15, 16))):
            wax.pack(side="left", padx=(5, 0))
        self.theme_picker = SidebarDropdown(
            selectors, list(THEMES), theme_name(self.state.get("theme")),
            lambda: self.safely(self.switch_theme))
        self.theme_picker.apply_colors(self.palette.field, self.palette.text, self.palette.select,
                                       self.palette.text)
        self.theme_picker.pack(fill="x")
        self.label(selectors, "Project kit", 10, caption, True).pack(anchor="w", pady=(10, 7))
        self.project_picker = SidebarDropdown(
            selectors, [p["name"] for p in self.state["projects"]], "",
            lambda: self.safely(self.activate_selection))
        self.project_picker.apply_colors(self.palette.field, self.palette.text, self.palette.select,
                                         self.palette.text)
        self.project_picker.pack(fill="x")
        self.label(selectors, "Run kit", 10, caption, True).pack(anchor="w", pady=(10, 7))
        self.test_kit_picker = SidebarDropdown(
            selectors, [label for _, label in core.TEST_KITS], "",
            lambda: self.safely(self.switch_test_kit))
        self.test_kit_picker.apply_colors(self.palette.field, self.palette.text, self.palette.select,
                                          self.palette.text)
        self.test_kit_picker.pack(fill="x")
        kit_actions = tk.Frame(selectors, bg=self.palette.side)
        kit_actions.pack(fill="x", pady=(8, 0))
        self.button(kit_actions, "Add kit", self.choose_kit).pack(side="left", fill="x", expand=True)
        self.remove_kit_button = self.button(kit_actions, "Remove kit", self.remove_project)
        self.remove_kit_button.pack(side="left", fill="x", expand=True, padx=(5, 0))
        status_bar = tk.Frame(self.sidebar, bg=self.palette.panel, padx=9, pady=7,
                              highlightbackground=self.palette.line, highlightthickness=1)
        status_bar.pack(side="bottom", fill="x")
        if self.macabre:
            self.macabre_candle = self.macabre_icon(status_bar, "candle", (25, 29))
            if self.macabre_candle:
                self.macabre_candle.pack(side="right", padx=(4, 0))
        tk.Label(status_bar, textvariable=self.status, bg=self.palette.panel, fg=self.palette.muted,
                 wraplength=layout.sidebar_width - 2 * layout.sidebar_padding - (52 if self.macabre else 22),
                 justify="left", anchor="sw", font=self.font(9)).pack(fill="x")
        if self.macabre:
            selectors.pack(side="bottom", fill="x", pady=(0, 12))
        self.job_meter = self.make_meter(self.sidebar)
        self.update_projects()

    def macabre_icon(self, parent, sprite, size):
        picture = self.art.macabre_sprite(sprite, size)
        if picture is None:
            return None
        label = tk.Label(parent, image=picture, bg=parent.cget("bg"), bd=0, highlightthickness=0)
        label.picture = picture
        label.sprite_size = size
        return label

    def macabre_animation(self, now=None):
        active = bool(self.job or self.update_scan)
        for label, sprite, frame in (
            (self.macabre_candle, "candle", 0 if now is None else int(now * 9) % 10),
            (self.macabre_sigil, "sigil", 0 if not active or now is None else 1 + int(now * 12) % 9),
        ):
            if label and label.winfo_viewable():
                picture = self.art.macabre_sprite(sprite, label.sprite_size, frame)
                if picture and picture != label.picture:
                    label.picture = picture
                    label.configure(image=picture)
        if self.macabre_run_paint:
            self.macabre_run_paint(now)

    def navigate_tab(self, current, offset):
        pages = tuple(NAV_TABS)
        target = pages[(pages.index(current) + offset) % len(pages)]
        self.safely(lambda: self.show(target))
        self.nav[target][0].focus_set()
        return "break"

    def load_library(self):
        saved = core.read_json(core.DATA / "projects.json")
        if not isinstance(saved, dict):
            saved = None
        self.theme = THEMES[theme_name((saved or {}).get("theme"))]
        self.animate_launcher = bool((saved or {}).get("animate_launcher", True))
        if saved is not None and not self.animate_launcher:
            return saved
        splash = tk.Toplevel(self, bg=self.palette.panel, highlightbackground=self.palette.line, highlightthickness=1)
        splash.title("LUNA Benchmark Studio Startup")
        splash.overrideredirect(True)
        splash.attributes("-topmost", True)
        picture = self.art.photo("splash", (407, 210))
        splash_width = picture.width()
        x = (self.winfo_screenwidth() - splash_width) // 2
        y = (self.winfo_screenheight() - picture.height()) // 2
        splash.geometry(f"+{x}+{y}")
        tk.Label(splash, image=picture, bg=self.palette.panel, bd=0).pack(fill="x")
        self.label(splash, "Loading bench kits…", 11, self.palette.text).pack(anchor="w", padx=14, pady=9)
        meter = self.make_meter(splash)
        meter.pack(fill="x", padx=14, pady=(0, 13))
        answers = queue.Queue()
        complete = tk.BooleanVar(self, value=False)
        answer = None

        def load():
            try:
                answers.put((core.initial_state(), None))
            except Exception as error:
                answers.put((None, error))

        if saved is None:
            threading.Thread(target=load, daemon=True).start()
        else:
            answers.put((saved, None))
        started = time.monotonic()

        def tick():
            nonlocal answer
            if answer is None:
                try:
                    answer = answers.get_nowait()
                except queue.Empty:
                    pass
            elapsed = time.monotonic() - started
            if answer is not None and elapsed >= .48:
                complete.set(True)
                return
            splash.attributes("-alpha", min(1, .28 + elapsed / .21))
            slide_meter(meter, elapsed + .14)
            splash.after(24, tick)

        try:
            tick()
            self.wait_variable(complete)
            state, error = answer
            if error:
                raise error
            return state
        finally:
            splash.destroy()

    def make_meter(self, parent, *, download=False):
        canvas = tk.Canvas(parent, height=7 if download else 3, bg=parent.cget("bg"),
                           highlightthickness=0, takefocus=False)
        canvas.create_rectangle(0, 0, 0, 0, fill=self.palette.line, outline="", tags="track")
        color = self.palette.action_solid if download else self.palette.accent
        canvas.create_rectangle(0, 0, 0, 0, fill=color, outline="", tags="segment")
        if download:
            highlight = blend_color(self.palette.accent, self.palette.text, .36)
            canvas.create_rectangle(0, 0, 0, 0, fill=highlight, outline="", tags="shine")
            if self.macabre:
                canvas.itemconfigure("track", fill="#221815", outline="#785A3E")
                canvas.itemconfigure("shine", fill="#E36941")
                canvas.create_rectangle(0, 0, 0, 0, fill="#FFF0B8", outline="", tags="ember")
        return canvas

    def moving_allowed(self):
        return (self.animate_launcher and self.wm_state() == "normal" and self.winfo_viewable()
                and not (self.job and self.job[1] in {"Benchmark", "Custom benchmark"}))

    def window_visibility(self, event):
        if event.widget == self:
            self.sync_motion()
            if self.nebula and self.winfo_viewable():
                self.nebula_surfaces.schedule()

    def sync_motion(self):
        allowed = self.moving_allowed()
        transfer_visible = (self.page == "Builds" and self.transfer_card is not None
                            and bool(self.transfer_card.winfo_manager()))
        busy = allowed and bool(self.job or self.update_scan)
        sidebar_meter = busy and not transfer_visible
        if sidebar_meter and not self.job_meter.winfo_manager():
            self.job_meter.pack(side="bottom", fill="x", pady=(0, 7))
        elif not sidebar_meter and self.job_meter.winfo_manager():
            self.job_meter.pack_forget()
        if transfer_visible and not allowed:
            slide_meter(self.transfer_meter)
        if allowed and (self.hero is not None or self.nav_started is not None or busy or self.macabre_candle):
            if self.motion_timer is None:
                self.motion_timer = self.after(40, self.animate_frame)
        else:
            if self.motion_timer is not None:
                self.after_cancel(self.motion_timer)
                self.motion_timer = None
            if self.nav_started is not None:
                self.paint_navigation(1)
                self.nav_started = None
            if self.hero is not None:
                self.paint_hero(0, moving=False)
            if self.macabre:
                self.macabre_animation()

    def animate_frame(self):
        self.motion_timer = None
        if self.moving_allowed():
            now = time.monotonic()
            if self.nav_started is not None:
                progress = min(1, (now - self.nav_started) / .20)
                self.paint_navigation(1 - (1 - progress) ** 3)
                if progress >= 1:
                    self.nav_started = None
            if self.hero is not None:
                self.paint_hero(now - self.hero_started)
            if self.job_meter.winfo_manager():
                slide_meter(self.job_meter, now)
            if self.page == "Builds" and self.transfer_card and self.transfer_card.winfo_manager():
                slide_meter(self.transfer_meter, now)
            if self.macabre:
                self.macabre_animation(now)
        self.sync_motion()

    def paint_navigation(self, amount):
        self.style_navigation_tab(self.page, amount=amount)

    def style_navigation_tab(self, name, *, hover=False, amount=1):
        selected = name == self.page
        button, indicator, row = self.nav[name]
        p = self.palette
        base = p.field
        fill = blend_color(base, p.select, amount) if selected else p.button if hover else base
        edge = blend_color(p.line, p.accent, amount * .5) if selected else p.line
        if self.macabre and selected:
            edge = blend_color(p.line, "#D18B65", amount * .78)
        button.configure(bg=fill, fg=p.text if selected else p.muted, highlightbackground=fill,
                         activebackground=p.select, activeforeground=p.text, image=self.nav_art[name][selected],
                         font=self.font(10, "bold" if selected else "normal"))
        indicator.configure(bg=blend_color(base, p.accent, amount) if selected else fill)
        row.configure(highlightbackground=edge)

    def paint_hero(self, elapsed, moving=True):
        hero = self.hero
        if self.nebula:
            lit = moving and elapsed % 2.4 < .35
            if lit != hero.beacon_lit:
                hero.itemconfigure("beacon", state="normal" if lit else "hidden")
                hero.beacon_lit = lit
            return
        if not hero.find_withtag("art") or (not moving and not hero.motion_active):
            return
        hero.motion_active = moving
        if self.roomy:
            sway_palms(hero, elapsed if moving else None)
            return
        width, height = hero.winfo_width(), hero.winfo_height()
        if self.macabre:
            position = min(width - 28, 27 + width * .32)
            color = blend_color(self.palette.line, self.palette.accent,
                                .55 + .31 * math.sin(elapsed * math.tau / 4) if moving else .55)
            hero.itemconfigure("ornament_line", fill=color)
            hero.coords("ornament_line", 27, height - 45, position, height - 45)
            return
        shift = 7 * math.sin(elapsed * math.tau / 9) if moving else 0
        slide = 24 * (1 - min(1, elapsed / .50)) ** 3 if moving else 0
        hero.coords("art", width - 1 + slide, height / 2 + shift)
        hero.itemconfigure("glint", state="normal" if moving else "hidden")
        if moving:
            start = width * (.48 + .46 * ((elapsed % 4.6) / 4.6))
            hero.coords("glint", start, height - 3, min(width - 2, start + 54), height - 3)

    def logo(self):
        # The supplied artwork is monochrome. Render its luminance as opacity so the
        # original mark, including its antialiased edges, sits directly on the sidebar.
        asset = core.APP / "assets" / "luna-logo.png"
        if self.macabre:
            size = self.theme.layout.logo_size
            try:
                return self.art.photo("macabre_crest", (size, size))
            except OSError:
                pass
        if self.roomy:
            try:
                stops = NEBULA_LOGO_STOPS if self.nebula else VICE_LOGO_STOPS
                key = (stops, self.theme.layout.logo_size)
                if key not in self._logo_cache:
                    self._logo_cache[key] = gradient_logo(asset, self.theme.layout.logo_size, stops)
                return self._logo_cache[key]
            except Exception:
                pass  # fall through to the monochrome rendering below
        try:
            from PIL import Image, ImageTk
        except ImportError:
            source = tk.PhotoImage(file=asset)
            icon = source.subsample(max(1, round(max(source.width(), source.height()) / 140)))
            for y in range(icon.height()):
                for x in range(icon.width()):
                    if max(icon.get(x, y)) < 30:
                        icon.transparency_set(x, y, True)
            return icon
        with Image.open(asset) as original:
            opacity = original.convert("L")
            opacity.thumbnail((140, 140), Image.Resampling.LANCZOS)
        artwork = Image.new("RGBA", opacity.size, self.palette.text)
        artwork.putalpha(opacity.point(lambda value: 0 if value <= 12 else value))
        return ImageTk.PhotoImage(artwork)

    def separator(self, parent):
        return tk.Frame(parent, height=1, bg=self.palette.line)

    @property
    def project(self):
        return self.state["projects"][self.state["active"]]

    @property
    def activity(self):
        return bool(self.state["projects"]) and self.project["mode"] == "activity"

    @property
    def fairbench(self):
        return core.project_test_kit(self.project) == "fairbench"

    @property
    def kit(self):
        return Path(self.project["root"])

    def label(self, parent, text, size=10, color=None, bold=False):
        return tk.Label(parent, text=text, bg=parent.cget("bg"), fg=color or self.palette.text,
                        font=self.font(size, "bold" if bold else "normal"), anchor="w", justify="left")

    def button(self, parent, text, action, primary=False, danger=False, *, action_style=None):
        command = lambda: self.safely(action)
        if self.roomy and action_style:
            # Solid colours only: ttk gradient image elements are re-scaled by Tk on
            # every repaint, which made navigation/switching lag badly at high DPI.
            return tk.Button(parent, text=text, command=command, cursor="hand2",
                             bg=self.palette.action_solid, fg=self.palette.action_text,
                             activeforeground=self.palette.action_text,
                             activebackground=self.palette.action_pressed,
                             disabledforeground=self.palette.disabled, relief="flat", bd=0,
                             highlightthickness=2, highlightbackground=(
                                 self.palette.action_solid if self.nebula else self.palette.accent),
                             highlightcolor=self.palette.accent, takefocus=True,
                             font=self.font(14 if action_style == "Run" else 10, "bold"),
                             padx=14, pady=13 if action_style == "Run" else 7 + self.theme.layout.font_delta)
        p = self.palette
        fg = p.action_text if primary else p.danger if danger else p.text
        primary_bg = p.action_solid if self.macabre else p.accent
        outline = ("#A66E50" if primary else "#745C43") if self.macabre else p.accent if primary else p.line
        return tk.Button(parent, text=text, command=command, cursor="hand2",
                         bg=primary_bg if primary else p.button, fg=fg, activeforeground=fg,
                         activebackground=p.action_hover if primary else p.select,
                         disabledforeground=p.disabled, relief="flat", bd=0, highlightthickness=1,
                         highlightbackground=outline, highlightcolor=p.accent,
                         takefocus=True, font=(self.heading_font(12) if self.macabre and action_style == "Run"
                                               else self.font(10, "bold" if primary else "normal")),
                         padx=12, pady=7 + self.theme.layout.font_delta)

    def safely(self, callback):
        try:
            callback()
        except (OSError, ValueError, TypeError, RuntimeError, zipfile.BadZipFile, tk.TclError) as error:
            messagebox.showerror("Benchmark Studio", str(error), parent=self)

    def save(self):
        for key, variable in self.fields.items():
            value = variable.get().strip()
            self.project[key] = self.field_values.get(key, {}).get(value, value)
        if hasattr(self, "test_kit_picker") and self.state.get("projects"):
            self.test_kit_picker.set(core.test_kit_label(core.project_test_kit(self.project)))
        core.write_json(core.DATA / "projects.json", self.state)

    def _theme_view_capture(self):
        def alive(widget):
            try:
                return widget is not None and widget.winfo_exists()
            except tk.TclError:
                return False

        editor_view = build_view = result_view = None
        try:
            editor = getattr(self, "kit_editor", None)
            if self.page == "Settings" and alive(editor) and alive(getattr(self, "kit_file", None)):
                self._editor_snapshot(editor)
                history = getattr(self, "_kit_editor_history", {}) or {}
                editor_view = (self.kit_file.get(), editor.get("1.0", "end-1c"), editor.index("insert"),
                               editor.xview()[0], editor.yview()[0],
                               list(history.get("states") or []), history.get("pos", 0))
            elif self.page == "Builds" and self.activity:
                canvas = getattr(self, "build_canvas", None)
                query = getattr(self, "build_filter", None)
                if query is not None and alive(canvas) and alive(getattr(self, "build_status", None)):
                    self.find_build = query.get()
                    build_view = canvas.yview()[0], self.build_status.cget("text")
            elif self.page == "Results":
                rows = getattr(self, "result_rows", None)
                controls = (getattr(self, "scope", None), getattr(self, "metric", None), getattr(self, "pass_filter", None))
                if alive(rows) and all(alive(widget) for widget in controls):
                    result_view = (controls[0].get(), controls[1].get(), controls[2].get(), rows.selection())
        except (AttributeError, KeyError, TypeError, tk.TclError, ValueError):
            pass
        return editor_view, build_view, result_view

    def _theme_view_restore(self, build_view, result_view):
        def alive(widget):
            try:
                return widget is not None and widget.winfo_exists()
            except tk.TclError:
                return False

        try:
            canvas = getattr(self, "build_canvas", None)
            status = getattr(self, "build_status", None)
            if build_view is not None and alive(canvas) and alive(status):
                canvas.yview_moveto(build_view[0])
                status.configure(text=build_view[1])
        except (AttributeError, KeyError, TypeError, tk.TclError, ValueError):
            pass
        try:
            rows = getattr(self, "result_rows", None)
            controls = (getattr(self, "scope", None), getattr(self, "metric", None), getattr(self, "pass_filter", None))
            if result_view is not None and alive(rows) and all(alive(widget) for widget in controls):
                *values, selected = result_view
                for widget, value in zip(controls, values):
                    if value in widget.cget("values"):
                        widget.set(value)
                self.update_results()
                rows.selection_set([item for item in selected if rows.exists(item)])
        except (AttributeError, KeyError, TypeError, tk.TclError, ValueError):
            pass

    def switch_theme(self):
        previous = self.state.get("theme")
        previous_theme = self.theme
        choice = theme_name(self.theme_picker.get())
        if THEMES[choice] is self.theme:
            return
        editor_view, build_view, result_view = self._theme_view_capture()
        self.state["theme"] = choice
        try:
            self.save()
        except (OSError, ValueError, TypeError, RuntimeError, tk.TclError):
            if previous is None:
                self.state.pop("theme", None)
            else:
                self.state["theme"] = previous
            self.theme_picker.set(theme_name(previous))
            raise

        def rebuild(theme):
            self.nebula_surfaces.cancel()
            self.theme = theme
            self.configure_theme()
            self.art.clear_cache()
            self.build_sidebar()
            for widget in (self.right, self.main, self.update_banner):
                widget.configure(bg=self.palette.bg)
            self._recolor_crash_banner()
            self.render_app_update_banner()
            self.show(self.page, restyle=True, editor_view=editor_view)
            self._theme_view_restore(build_view, result_view)

        try:
            rebuild(THEMES[choice])
        except Exception:
            self.theme = previous_theme
            if previous is None:
                self.state.pop("theme", None)
            else:
                self.state["theme"] = previous
            try:
                self.save()
            except Exception:
                pass
            try:
                rebuild(previous_theme)
            except Exception:
                pass
            try:
                self.theme_picker.set(theme_name(previous))
            except Exception:
                pass
            raise

        editor = getattr(self, "kit_editor", None)
        if editor_view is not None and editor is not None:
            try:
                editor.focus_set()
            except tk.TclError:
                self.theme_picker.focus_set()
        else:
            self.theme_picker.focus_set()

    def update_projects(self):
        projects = self.state["projects"]
        state = "normal" if projects else "disabled"
        self.project_picker.configure(values=[p["name"] for p in projects], state=state)
        self.test_kit_picker.configure(state=state)
        self.remove_kit_button.configure(state=state)
        if projects:
            self.project_picker.current(self.state["active"])
            self.test_kit_picker.set(core.test_kit_label(core.project_test_kit(self.project)))
        else:
            self.project_picker.set("No project kits")
            self.test_kit_picker.set("—")

    def remove_project(self):
        self.available()
        if self.queue_active:
            raise ValueError("Wait for the run queue to finish before removing a kit.")
        if not self.state["projects"]:
            return
        project = self.project
        if not messagebox.askyesno("Remove project kit",
            f"Remove {project['name']} from Studio? The kit folder, builds, and results will be kept.",
            parent=self):
            return
        self.save()
        index = self.state["active"]
        projects = self.state["projects"]
        remaining = projects[:index] + projects[index + 1:]
        updated = {**self.state, "projects": remaining, "active": max(0, min(index, len(remaining) - 1))}
        core.write_json(core.DATA / "projects.json", updated)
        self.state = updated
        self.fields.clear()
        self.field_values.clear()
        self.update_projects()
        self.show("Workspace", restyle=True)
        self.status.set(f"Removed {project['name']} from Studio")

    def switch_test_kit(self):
        choice = self.test_kit_picker.get()
        self.save()
        core.set_project_test_kit(self.project, choice)
        if "test_kit" in self.fields:
            self.fields["test_kit"].set(core.test_kit_label(self.project.get("test_kit")))
        self.save()
        self.status.set(f"Test kit: {core.test_kit_label(self.project.get('test_kit'))}")
        if self.page == "Workspace":
            self.show("Workspace")

    def switch_project(self, _event):
        self.safely(self.activate_selection)

    def activate_selection(self):
        self.save()
        self.state["active"] = self.project_picker.current()
        self.fields.clear()
        self.field_values.clear()
        core.project_test_kit(self.project)
        core.project_run_queue(self.project)
        self.update_projects()
        self.show("Workspace")

    def close(self):
        if self.job:
            messagebox.showinfo("Job in progress", "Leave the studio open until the active job finishes.", parent=self)
            return
        self.safely(self.save)
        self.destroy()

    def destroy(self):
        self.nebula_surfaces.cancel()
        for name in ("motion_timer", "poll_timer", "hardware_timer", "app_update_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                self.after_cancel(timer)
                setattr(self, name, None)
        super().destroy()

    def show(self, page, *, restyle=False, editor_view=None):
        if not restyle:
            self.save()
        self.fields.clear()
        self.field_values.clear()
        self.nebula_surfaces.cancel()
        self.nebula_surfaces.cards = ()
        self.hero = None
        self.transfer_card = None
        self.macabre_sigil = None
        self.macabre_run_paint = None
        self.hardware_labels = {}
        for child in self.main.winfo_children():
            child.destroy()
        have_projects = bool(self.state["projects"])
        if not have_projects:
            page = "Workspace"
        animate_nav = page != self.page and self.moving_allowed()
        self.page = page
        nebula_home = self.nebula and page == "Workspace" and have_projects
        self.main.configure(padx=0 if nebula_home else 25, pady=0 if nebula_home else 20)
        self.nav_started = time.monotonic() if animate_nav else None
        for name in self.nav:
            self.style_navigation_tab(name, amount=0 if name == page and animate_nav else 1)
            self.nav[name][0].configure(state="normal" if have_projects or name == "Workspace" else "disabled")
        if page != "Workspace":
            self.page_header(page)
        self.body = tk.Frame(self.main, bg=self.palette.bg)
        self.body.pack(fill="both", expand=True)
        self.home_canvas = None
        self.detail_canvas = None
        if not have_projects:
            empty = self.card(self.body, "No project kits")
            empty.pack(fill="x")
            self.button(empty, "Add a kit", self.choose_kit, True).pack(anchor="w")
            self.sync_motion()
            return
        if page == "Workspace" and (self.roomy or self.macabre):
            self.home_canvas, self.body = self.scroll_area(self.body, self.palette.bg, hide_when_full=True)
            if nebula_home:
                self.body.configure(padx=25, pady=20)
                self.nebula_surfaces.watch(self.home_canvas)
                self.nebula_surfaces.watch(self.body)
        if self.macabre and page in ("Results", "Settings"):
            self.detail_canvas, self.body = self.scroll_area(self.body, self.palette.bg, hide_when_full=True)
        render_page = {"Workspace": self.workspace, "Builds": lambda: self.builds(scan=not restyle),
                       "Settings": lambda: self.settings(editor_view), "Results": self.result_page}[page]
        if restyle:
            render_page()
        else:
            self.safely(render_page)
        self.sync_motion()
        self.nebula_surfaces.schedule()

    def page_header(self, page):
        title, glyph = NAV_TABS[page]
        header = self.card(self.main, engraved=not self.macabre)
        header.pack(fill="x", pady=(0, 12))
        icon = tk.Label(header, bg=self.palette.panel, bd=0)
        size = 31 if self.macabre else 23
        sprite = self.art.macabre_sprite(glyph, (size, size)) if self.macabre else None
        icon.picture = sprite or self.art.photo(glyph, (size, size), tint=self.palette.accent, recolor=True)
        icon.configure(image=icon.picture)
        icon.pack(side="left", padx=(0, 10))
        captions = tk.Frame(header, bg=self.palette.panel) if self.macabre else header
        if self.macabre:
            captions.pack(side="left", fill="x", expand=True)
        heading = self.label(captions, title.upper() if self.macabre else title, 22, self.palette.text, True)
        heading.configure(font=self.heading_font(22))
        heading.pack(side="top" if self.macabre else "left", anchor="w")
        if self.macabre:
            kit = self.project["name"]
            if page == "Builds" and self.activity:
                kit += " · Repository"
            caption = self.label(captions, kit, 10, self.palette.muted)
            caption.pack(fill="x")
            captions.bind("<Configure>", lambda event: caption.configure(wraplength=event.width))
            return
        kit = self.label(header, self.project["name"], 10, self.palette.muted)
        kit.configure(anchor="e", justify="right", wraplength=300)
        kit.pack(side="right", padx=(12, 0))

    def card(self, parent, title=None, *, engraved=True, background=None):
        padx, pady = self.theme.layout.card_padding
        panel = tk.Frame(parent, bg=background or self.palette.panel, padx=padx, pady=pady,
                         highlightbackground=self.palette.line, highlightthickness=1)
        if self.macabre and engraved:
            self.macabre_plate(panel)
        if title:
            heading = self.label(panel, title, 13, self.palette.text, True)
            heading.configure(font=self.heading_font(13))
            if self.macabre and engraved:
                heading.configure(padx=12, pady=3, highlightbackground=self.palette.line, highlightthickness=1)
                heading.pack(anchor="center", pady=(0, 10))
            else:
                heading.pack(anchor="w", pady=(0, 6))
        return panel

    def macabre_plate(self, panel, *, corner_size=35, lit=False):
        plate = tk.Label(panel, bg=panel.cget("bg"), bd=0, highlightthickness=0)
        plate.place(x=0, y=0, relwidth=1, relheight=1, bordermode="ignore")
        plate.lower()
        last_size = None

        def refresh():
            nonlocal last_size
            if not panel.winfo_exists() or not plate.winfo_exists():
                return
            size = panel.winfo_width(), panel.winfo_height()
            if size == last_size:
                return
            last_size = size
            try:
                plate.picture = self.art.macabre_frame(size, panel.cget("bg"), corner_size=corner_size, lit=lit)
            except OSError:
                return
            if plate.picture:
                plate.configure(image=plate.picture)

        binding = panel.bind("<Configure>", lambda event: refresh() if event.widget is panel else None, add="+")
        def unbind_plate(_):
            if panel.winfo_exists():
                panel.unbind("<Configure>", binding)
        plate.bind("<Destroy>", unbind_plate, add="+")
        panel.after_idle(refresh)

    def macabre_run_button(self, button):
        last_style = None
        entered = None
        pressed = False

        def paint(now=None):
            nonlocal last_style
            size = button.winfo_width() - 2, button.winfo_height() - 2
            if pressed:
                frame = 2
            elif entered is None:
                frame = 0
            elif now is not None and .10 <= now - entered < .35:
                frame = 3 if now - entered < .22 else 4
            else:
                frame = 1
            style = size, frame
            if style == last_style or min(size) < 14:
                return
            last_style = style
            picture = self.art.macabre_sprite("run", size, frame)
            if picture:
                button.picture = picture
                button.configure(image=picture, compound="none")
                return
            try:
                button.picture = self.art.macabre_frame(size, "#87392E" if frame else "#5C211C",
                                                        corner_size=24, lit=True)
            except OSError:
                return
            if button.picture:
                button.configure(image=button.picture, compound="center")

        def pointer(inside):
            nonlocal entered, pressed
            entered = time.monotonic() if inside else None
            if not inside:
                pressed = False
            paint()

        def press(down):
            nonlocal pressed
            pressed = down
            paint()

        self.macabre_run_paint = paint
        button.bind("<Configure>", lambda _: paint(), add="+")
        button.bind("<Enter>", lambda _: pointer(True), add="+")
        button.bind("<Leave>", lambda _: pointer(False), add="+")
        button.bind("<ButtonPress-1>", lambda _: press(True), add="+")
        button.bind("<ButtonRelease-1>", lambda _: press(False), add="+")
        button.bind("<KeyPress-space>", lambda _: press(True), add="+")
        button.bind("<KeyRelease-space>", lambda _: press(False), add="+")

    def field(self, parent, label, key, picker=None, options=None, label_width=21, *, stacked=False):
        row = tk.Frame(parent, bg=self.palette.panel)
        row.pack(fill="x", pady=self.theme.layout.field_gap)
        caption = self.label(row, label, color=self.palette.muted)
        if stacked:
            caption.pack(anchor="w", pady=(0, 4))
            entry_row = tk.Frame(row, bg=self.palette.panel)
            entry_row.pack(fill="x")
        else:
            caption.pack(side="left", padx=(0, 8))
            caption.configure(width=label_width)
            entry_row = row
        value = self.project.get(key, "")
        if isinstance(options, dict):
            self.field_values[key] = options
            value = next((label for label, stored in options.items() if stored == value), value)
        self.fields[key] = var = tk.StringVar(value=value)
        if picker:
            self.button(entry_row, "Browse", lambda: self.pick(var, picker)).pack(side="right", padx=(7, 0))
        if options is None:
            widget = ttk.Entry(entry_row, textvariable=var)
        else:
            widget = ttk.Combobox(entry_row, textvariable=var, values=list(options), state="readonly")
        widget.pack(fill="x", expand=self.roomy)
        return widget

    def scroll_area(self, parent, background, *, hide_when_full=False):
        canvas = tk.Canvas(parent, bg=background, highlightthickness=0)
        canvas.smooth_scroll = True
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        scrollbar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)
        def update_scrollbar(first, last):
            scrollbar.set(first, last)
            if hide_when_full:
                if float(first) == 0 and float(last) == 1:
                    scrollbar.pack_forget()
                elif not scrollbar.winfo_manager():
                    scrollbar.pack(side="right", fill="y", padx=(8, 0), before=canvas)

        canvas.configure(yscrollcommand=update_scrollbar)
        content = tk.Frame(canvas, bg=background)
        window = canvas.create_window(0, 0, window=content, anchor="nw")
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        content.bind("<Configure>", lambda _: canvas.configure(scrollregion=canvas.bbox(window)))
        return canvas, content

    def pick(self, variable, picker):
        if picker == "folder":
            value = filedialog.askdirectory(parent=self, mustexist=False)
        else:
            filetypes = [("Windows executable", "*.exe")] if core.WINDOWS else [("All files", "*")]
            value = filedialog.askopenfilename(parent=self, filetypes=filetypes)
        if value:
            variable.set(value)

    @staticmethod
    def read_hardware(result_queue):
        if not core.WINDOWS:
            result_queue.put(core.linux_hardware())
            return
        script = (
            "$c=Get-CimInstance Win32_Processor | Select-Object -First 1; "
            "$g=@(Get-CimInstance Win32_VideoController | ForEach-Object Name); "
            "$s=Get-CimInstance Win32_ComputerSystem; $o=Get-CimInstance Win32_OperatingSystem; "
            "@{cpu=$c.Name;gpu=$g;ram=[Math]::Round($s.TotalPhysicalMemory/1GB);"
            "os=$o.Caption -replace '^Microsoft ',''} | ConvertTo-Json -Compress"
        )
        try:
            output = subprocess.check_output(
                [core.POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", script],
                creationflags=core.HIDDEN, timeout=12, text=True,
            )
            info = json.loads(output)
            gpu = info.get("gpu") or []
            if isinstance(gpu, str):
                gpu = [gpu]
            visible = [card for card in gpu if not core.is_virtual_gpu_adapter(card)]
            result_queue.put({
                "Processor": (info.get("cpu") or "Unavailable").strip(),
                "Graphics": ", ".join(visible or gpu) or "Unavailable",
                "Memory": f"{info['ram']} GB" if info.get("ram") else "Unavailable",
                "OS": info.get("os") or "Unavailable",
            })
        except (OSError, ValueError, subprocess.SubprocessError):
            result_queue.put({})

    def watch_gpu_hang(self):
        result = core.last_gpu_hang() or {}
        if not result.get("hang"):
            # Baseline only: a reset predating this session must not banner later.
            result["reset"] = core.latest_gpu_reset()
        self.hang_queue.put(result)

    def poll_gpu_hang(self):
        try:
            result = self.hang_queue.get_nowait()
        except queue.Empty:
            return
        if result.get("hang"):
            self.hang_seen_stamp = result["hang"]
        elif result.get("reset") and self.hang_seen_stamp is None:
            self.hang_seen_stamp = result["reset"]
            return
        if self.crash_banner is not None or not result.get("hang"):
            return
        self.show_crash_banner(
            f"Last session ended in a GPU hang (driver reset at {result['hang']}) — check run logs.")

    def show_crash_banner(self, text):
        if self.crash_banner is not None and self.crash_banner.winfo_exists():
            self.crash_banner.configure(text=text)
            return
        bar = tk.Frame(self.right, bg=self.palette.panel, padx=14, pady=8,
                       highlightbackground=self.palette.danger, highlightthickness=1)
        self.crash_banner_bar = bar
        self.crash_banner = self.label(bar, text, 10, self.palette.danger, True)
        self.crash_banner.pack(anchor="w")
        bar.pack(side="top", fill="x", padx=25, pady=(12, 0), before=self.main)

    def schedule_tdr_check(self):
        if not core.WINDOWS:
            return
        self.after(60000, self.start_tdr_check)

    def start_tdr_check(self):
        threading.Thread(target=self.watch_tdr_reset, daemon=True).start()
        self.after(60000, self.start_tdr_check)

    def watch_tdr_reset(self):
        stamp = core.latest_gpu_reset()
        if stamp:
            self.tdr_queue.put(stamp)

    def poll_tdr_reset(self):
        try:
            stamp = self.tdr_queue.get_nowait()
        except queue.Empty:
            return
        if not stamp or stamp == self.hang_seen_stamp:
            return
        self.hang_seen_stamp = stamp
        self.show_crash_banner(
            f"GPU driver reset detected ({stamp}) — window refreshed. Runs during this session may be affected.")
        self.refresh_after_driver_reset()

    def refresh_after_driver_reset(self):
        try:
            self.configure_theme()
            self._recolor_crash_banner()
            self.render_app_update_banner()
            self.update_idletasks()
            self.withdraw()
            self.after(80, self.deiconify)
        except tk.TclError:
            pass

    def _recolor_crash_banner(self):
        def alive(widget):
            try:
                return widget is not None and widget.winfo_exists()
            except tk.TclError:
                return False
        bar = getattr(self, "crash_banner_bar", None)
        if alive(bar):
            bar.configure(bg=self.palette.panel, highlightbackground=self.palette.danger)
            label = getattr(self, "crash_banner", None)
            if alive(label):
                label.configure(bg=self.palette.panel, fg=self.palette.danger)

    def poll_hardware(self):
        self.hardware_timer = None
        try:
            self.hardware = self.hardware_queue.get_nowait()
        except queue.Empty:
            self.hardware_timer = self.after(200, self.poll_hardware)
            return
        if self.page == "Workspace":
            for name, widget in self.hardware_labels.items():
                widget.configure(text=self.hardware.get(name, "Unavailable"))
        elif self.page == "Builds" and self.activity and self.gpu_filter and self.gpu_filter.winfo_exists():
            self.gpu_filter.configure(values=self.gpu_filter_options())

    def detected_gpu_vendor(self):
        graphics = (self.hardware or {}).get("Graphics", "")
        vendors = core.detect_gpu_vendors(graphics)
        return vendors[0] if vendors else ""

    def gpu_filter_options(self):
        vendor = self.detected_gpu_vendor()
        if vendor:
            return ["All GPUs", f"My GPU ({vendor})", f"My GPU ({vendor}) + ?", "AMD", "NVIDIA", "Intel"]
        return ["All GPUs", "AMD", "NVIDIA", "Intel", "AMD + ?", "NVIDIA + ?", "Intel + ?"]

    def parse_gpu_filter(self, selection):
        text = (selection or "").strip()
        if not text or text == "All GPUs":
            return "", True
        include_unknown = "+ ?" in text
        if text.startswith("My GPU"):
            return self.detected_gpu_vendor(), include_unknown
        if text.startswith("AMD"):
            return "AMD", include_unknown
        if text.startswith("NVIDIA"):
            return "NVIDIA", include_unknown
        if text.startswith("Intel"):
            return "Intel", include_unknown
        return "", True

    def build_queue_panel(self, parent):
        card = self.card(parent, "Run Queue")
        card.pack(fill="x", pady=(0, 13) if self.roomy else 0)
        self.label(card, "Double-click any row (or press Run selected) to run it now. "
                   "Select rows to reorder, pause, remove, or change profile and test kit.", 9, self.palette.muted).pack(anchor="w")
        frame = tk.Frame(card, bg=self.palette.panel)
        frame.pack(fill="x", pady=(6, 4))
        columns = ("Build", "Revision", "Profile", "Test kit", "Status")
        widths = (160, 100, 70, 100, 80)
        self.queue_tree = ttk.Treeview(frame, columns=columns, show="headings", height=6, selectmode="extended")
        for name, width in zip(columns, widths):
            self.queue_tree.heading(name, text=name, anchor="w")
            self.queue_tree.column(name, width=width, minwidth=50, anchor="w")
        self.queue_tree.tag_configure("even", background=self.palette.field)
        self.queue_tree.tag_configure("odd", background=self.palette.alt)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.queue_tree.yview)
        self.queue_tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.queue_tree.pack(side="left", fill="x", expand=True)
        self.queue_tree.bind("<<TreeviewSelect>>", self.queue_selection_changed)
        self.queue_tree.bind("<Double-1>", lambda _: self.safely(self.run_selected_queue_item))
        self.queue_tree.bind("<Return>", lambda _: self.safely(self.run_selected_queue_item))
        self.queue_tree.bind("<Button-3>", self.queue_context_menu)
        edit = tk.Frame(card, bg=self.palette.panel)
        edit.pack(fill="x", pady=(4, 2))
        self.label(edit, "Profile", 9, self.palette.muted, True).pack(side="left", padx=(0, 4))
        self.queue_profile_box = ttk.Combobox(edit, state="readonly", width=10, values=["Series S", "Series X"])
        self.queue_profile_box.current(0)
        self.queue_profile_box.pack(side="left", padx=(0, 8))
        self.label(edit, "Test kit", 9, self.palette.muted, True).pack(side="left", padx=(0, 4))
        self.queue_kit_box = ttk.Combobox(edit, state="readonly", width=15,
                                          values=[label for _, label in core.TEST_KITS])
        self.queue_kit_box.current(0)
        self.queue_kit_box.pack(side="left", padx=(0, 8))
        self.button(edit, "Apply to selected", self.queue_apply_selected).pack(side="left")
        row = tk.Frame(card, bg=self.palette.panel)
        row.pack(fill="x", pady=(5, 0))
        self.button(row, "Up", lambda: self.queue_move_selected(-1)).pack(side="left")
        self.button(row, "Down", lambda: self.queue_move_selected(1)).pack(side="left", padx=(4, 0))
        self.button(row, "Pause / Resume", self.queue_toggle_pause).pack(side="left", padx=(4, 0))
        self.button(row, "Remove", self.queue_remove_selected, danger=True).pack(side="left", padx=(4, 0))
        self.button(row, "Run queue", lambda: self.start_queue_runner(None), True).pack(side="right")
        self.button(row, "Run selected", lambda: self.start_queue_runner(self.queue_selected_ids())).pack(side="right", padx=(0, 6))
        self.render_queue_panel()

    def queue_selected_ids(self):
        if not self.queue_tree or not self.queue_tree.winfo_exists():
            return []
        return list(self.queue_tree.selection())

    def render_queue_panel(self):
        tree = getattr(self, "queue_tree", None)
        if tree is None:
            return
        try:
            if not tree.winfo_exists():
                return
        except tk.TclError:
            return
        selected = list(tree.selection())
        tree.delete(*tree.get_children())
        profiles = {"series-s": "Series S", "series-x": "Series X"}
        for index, item in enumerate(core.project_run_queue(self.project)):
            revision = str(item.get("revision") or "Latest")
            if len(revision) in (40, 64) and all(c in "0123456789abcdef" for c in revision.lower()):
                revision = revision[:12]
            status = "Paused" if item.get("paused") else str(item.get("status") or "queued").title()
            tree.insert("", "end", iid=item["id"], values=(item.get("name") or item.get("slug"), revision,
                        profiles.get(item.get("profile"), "Series S"), core.test_kit_label(item.get("test_kit")), status),
                        tags=("odd" if index % 2 else "even",))
        for item_id in selected:
            if tree.exists(item_id):
                tree.selection_add(item_id)

    def queue_selection_changed(self, _event=None):
        ids = self.queue_selected_ids()
        if not ids:
            return
        item = next((it for it in core.project_run_queue(self.project) if it.get("id") == ids[0]), None)
        if not item:
            return
        if hasattr(self, "queue_profile_box"):
            self.queue_profile_box.set("Series X" if item.get("profile") == "series-x" else "Series S")
        if hasattr(self, "queue_kit_box"):
            self.queue_kit_box.set(core.test_kit_label(item.get("test_kit")))

    def run_selected_queue_item(self, item_id=None):
        ids = [item_id] if item_id else self.queue_selected_ids()
        if not ids:
            raise ValueError("Click a queued build first, then run it.")
        self.available()
        self.save()
        self.start_queue_runner([ids[0]])

    def queue_context_menu(self, event):
        tree = self.queue_tree
        if tree is None:
            return
        row = tree.identify_row(event.y)
        if row:
            if row not in tree.selection():
                tree.selection_set(row)
            self.queue_selection_changed()
        menu = tk.Menu(self, tearoff=0, bg=self.palette.panel, fg=self.palette.text,
                       activebackground=self.palette.select, activeforeground=self.palette.text)
        menu.add_command(label="Run now", command=lambda r=row: self.safely(lambda: self.run_selected_queue_item(r)) if r else None)
        menu.add_command(label="Run selected", command=lambda: self.safely(lambda: self.start_queue_runner(self.queue_selected_ids() or None)))
        menu.add_separator()
        menu.add_command(label="Pause / Resume", command=lambda: self.safely(self.queue_toggle_pause))
        menu.add_command(label="Move up", command=lambda: self.safely(lambda: self.queue_move_selected(-1)))
        menu.add_command(label="Move down", command=lambda: self.safely(lambda: self.queue_move_selected(1)))
        menu.add_separator()
        menu.add_command(label="Remove", command=lambda: self.safely(self.queue_remove_selected))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def queue_apply_selected(self):
        ids = self.queue_selected_ids()
        if not ids:
            raise ValueError("Select one or more run queue items first.")
        profile = "series-x" if self.queue_profile_box.get() == "Series X" else "series-s"
        kit = next((key for key, label in core.TEST_KITS if label == self.queue_kit_box.get()), "standard")
        for item_id in ids:
            core.queue_update_item(self.project, item_id, profile=profile, test_kit=kit)
        self.save()
        self.render_queue_panel()

    def queue_move_selected(self, offset):
        ids = self.queue_selected_ids()
        if not ids:
            raise ValueError("Select a run queue item to reorder.")
        ordered = list(reversed(ids)) if offset > 0 else ids
        for item_id in ordered:
            core.queue_move_item(self.project, item_id, offset)
        self.save()
        self.render_queue_panel()
        remaining = [i for i in self.queue_selected_ids() if self.queue_tree.exists(i)]
        if remaining:
            self.queue_tree.selection_set(remaining)

    def queue_toggle_pause(self):
        ids = self.queue_selected_ids()
        if not ids:
            raise ValueError("Select a run queue item to pause or resume.")
        for item_id in ids:
            core.queue_set_paused(self.project, item_id)
        self.save()
        self.render_queue_panel()

    def queue_remove_selected(self):
        ids = self.queue_selected_ids()
        if not ids:
            raise ValueError("Select a run queue item to remove.")
        for item_id in ids:
            core.queue_remove_item(self.project, item_id)
        self.save()
        self.render_queue_panel()

    def add_slugs_to_run_queue(self, slugs, profile="series-s"):
        rows = {row[0]: row for row in core.catalog(self.kit)} if self.activity else {}
        added = []
        existing = {(item.get("slug"), item.get("profile"), item.get("test_kit")) for item in core.project_run_queue(self.project)}
        for slug in slugs:
            row = rows.get(slug, [slug, slug, "", "", "?", ""])
            kit = core.project_test_kit(self.project)
            if (slug, profile, kit) in existing:
                continue
            item = core.queue_add_item(self.project, slug, name=row[1], revision=row[3],
                                       profile=profile, test_kit=kit, source=row[2])
            existing.add((slug, profile, kit))
            added.append(item)
        return added

    def import_local_build(self, folder=False):
        self.available()
        self.save()
        if folder:
            path = filedialog.askdirectory(parent=self, mustexist=True)
        else:
            path = filedialog.askopenfilename(parent=self, filetypes=[("Executable", "*.exe"), ("All files", "*")])
        if not path:
            return
        slug = core.register_local_build(self.project, path)
        core.refresh_local_builds(self.project)
        self.save()
        self.status.set(f"Local build registered · {slug}")
        self.render_local_build_rows()

    def queue_local_build(self, slug):
        self.save()
        build = core.find_local_build(self.project, slug)
        if not build:
            raise ValueError("That local build reference no longer exists.")
        existing = {(item.get("slug"), item.get("profile"), item.get("test_kit")) for item in core.project_run_queue(self.project)}
        kit = core.project_test_kit(self.project)
        if (slug, "series-s", kit) not in existing:
            core.queue_add_item(self.project, slug, name=build.get("name", slug),
                                revision=build.get("version") or build.get("sha256", "")[:12],
                                profile="series-s", test_kit=kit, exe_path=build.get("exe", ""))
        self.save()
        self.status.set(f"Queued local build · {build.get('name', slug)}")
        self.show(self.page or "Workspace")

    def run_build_now(self, slug, name="", revision="", source="", exe_path=""):
        self.available()
        if reason := core.unsafe_build_reason(slug, source):
            raise ValueError(reason)
        self.save()
        kit = core.project_test_kit(self.project)
        item = next((it for it in core.project_run_queue(self.project)
                     if it.get("slug") == slug and it.get("test_kit") == kit), None)
        if item is None:
            item = core.queue_add_item(self.project, slug, name=name or slug, revision=revision,
                                       profile="series-s", test_kit=kit, source=source, exe_path=exe_path)
            self.save()
        self.start_queue_runner([item["id"]])

    def run_local_build(self, slug):
        build = core.find_local_build(self.project, slug)
        if not build:
            raise ValueError("That local build reference no longer exists.")
        self.run_build_now(slug, build.get("name", slug),
                           build.get("version") or build.get("sha256", "")[:12],
                           exe_path=build.get("exe", ""))

    def open_kit_folder(self):
        self.save()
        folder = Path(self.project["root"])
        if not folder.is_dir():
            raise ValueError("The kit folder does not exist.")
        core.open_path(folder)

    def open_fairbench_folder(self):
        self.save()
        folder = core.fairbench_project_root(self.project)
        if not folder or not Path(folder).is_dir():
            raise ValueError("FairBench Kit folder was not found. Place fairbench-kit beside Studio or import it.")
        core.open_path(folder)

    def show_failed_runs_dialog(self):
        rows = core.fairbench_failed_runs(self.project)
        if not rows:
            raise ValueError("No cancelled FairBench failed_runs folders were found.")
        dialog = tk.Toplevel(self, bg=self.palette.bg, padx=18, pady=14)
        dialog.title("FairBench failed runs")
        dialog.transient(self)
        self.label(dialog, "Cancelled / broken FairBench runs (logs kept local, never uploaded)", 12,
                   self.palette.text, True).pack(anchor="w", pady=(0, 8))
        tree = self.tree(dialog, [("Run", 300), ("Failure", 120), ("Reason", 260)], height=8)
        for row in rows:
            tree.insert("", "end", iid=row["path"], values=(row["name"], row["failureKind"], row["stopReason"][:120]))
        if rows:
            tree.selection_set(rows[0]["path"])
        actions = tk.Frame(dialog, bg=self.palette.bg)
        actions.pack(fill="x", pady=(10, 0))
        def open_selected():
            selection = tree.selection()
            if selection:
                core.open_path(Path(selection[0]))
        self.button(actions, "Open failed run logs", open_selected, True).pack(side="left")
        self.button(actions, "Close", dialog.destroy).pack(side="right")

    def workspace(self):
        hero = tk.Canvas(self.body, height=self.theme.layout.hero_height, bg=self.palette.field, highlightthickness=1,
                         highlightbackground=self.palette.line)
        self.hero = hero
        hero.beacon_lit = False
        self.hero_started = time.monotonic()
        hero.pack(fill="x", pady=(0, 13))

        def draw_hero(event):
            if self.nebula:
                hero.delete("caption")
                title = hero.create_text(26, 58, anchor="w", text="LUNA Benchmark", fill=self.palette.text,
                                         font=self.font(30, "bold"), tags="caption")
                edge = hero.bbox(title)[2] + 20
                hero.create_text(28, 103, anchor="w", text=self.project["name"], fill=self.palette.muted,
                                 width=max(1, edge - 28), font=self.font(12), tags="caption")
                return
            if getattr(hero, "drawn_size", None) == (event.width, event.height) and hero.find_withtag("art"):
                return
            hero.drawn_size = (event.width, event.height)
            hero.delete("all")
            hero.motion_active = False
            if self.macabre:
                width, height = event.width, event.height
                art_width = min(width, round(height * 4.8))
                size = (max(1, art_width), max(1, height))
                try:
                    hero.picture = self.art.photo("crimson_macabre", size, background=self.palette.field)
                    hero.create_image(width - 1, height / 2, image=hero.picture, anchor="e", tags="art")
                    hero.moulding = self.art.macabre_frame((width - 2, height - 2), self.palette.field,
                                                          corner_size=44, textured=False)
                    if hero.moulding:
                        hero.create_image(1, 1, anchor="nw", image=hero.moulding)
                except OSError:
                    hero.picture = None
                hero.create_text(35, height * .40, anchor="w", text="LUNA Benchmark",
                                 fill=self.palette.text, font=self.heading_font(29))
                hero.create_text(36, height * .62, anchor="w", text=self.project["name"],
                                 fill=self.palette.muted, width=max(80, round(width * .46) - 36),
                                 font=self.font(11))
                hero.create_line(35, height - 45, 35 + width * .32, height - 45,
                                 fill=self.palette.line, tags="ornament_line")
            elif self.roomy:
                size = (max(16, round(event.width * .82 / 16) * 16), max(1, event.height))
                if getattr(hero, "art_size", None) != size:
                    try:
                        hero.picture = self.art.photo("lunar_orbit", size, background=self.palette.field)
                        hero.art_size = size
                    except Exception:
                        hero.picture = None
                if hero.picture is not None:
                    hero.create_image(event.width - 1, event.height / 2, image=hero.picture, anchor="e", tags="art")
                title = hero.create_text(26, 58, anchor="w", text="LUNA Benchmark", fill=self.palette.text,
                                         font=self.font(30, "bold"), tags="caption")
                title_box = hero.bbox(title)
                edge = (title_box[2] if title_box else event.width * .6) + 20
                hero.create_text(28, 103, anchor="w", text=self.project["name"], fill=self.palette.muted,
                                 width=max(1, edge - 28), font=self.font(12), tags="caption")
                sunset_foreground(hero, event.width, event.height, edge, self.palette.accent)
                hero.tag_raise("caption")
            else:
                size = (max(16, round(event.width * .69 / 16) * 16), max(1, event.height + 16))
                if getattr(hero, "art_size", None) != size:
                    try:
                        hero.picture = self.art.photo("hero", size, background=self.palette.field)
                        hero.art_size = size
                    except Exception:
                        hero.picture = None
                if hero.picture is not None:
                    hero.create_image(event.width - 1, event.height / 2, image=hero.picture, anchor="e", tags="art")
                hero.create_line(0, 0, 0, 0, fill=self.palette.accent, state="hidden", tags="glint")
                hero.create_text(26, 57, anchor="w", text="LUNA Benchmark", fill=self.palette.text,
                                  font=self.font(30, "bold"))
                hero.create_text(28, 92, anchor="w", text=self.project["name"], fill=self.palette.muted,
                                  font=self.font(12))
            if self.moving_allowed():
                self.paint_hero(time.monotonic() - self.hero_started)
            self.sync_motion()

        hero.bind("<Configure>", draw_hero)
        if self.nebula:
            # Pack the three glass cards directly against the scrollable scene.
            upper = self.body
        else:
            upper = tk.Frame(self.body, bg=self.palette.bg)
            upper.pack(fill="x", pady=(0, 13))
        specs = self.card(upper, "System specs")
        if not self.roomy:
            upper.grid_columnconfigure(0, weight=3 if self.macabre else 2, uniform="overview")
            upper.grid_columnconfigure(1, weight=3, uniform="overview")
            specs.grid(row=0, column=0, sticky="nsew", padx=(0, 7))
        self.hardware_labels = {}
        for name in ("Processor", "Graphics", "Memory", "OS"):
            line = tk.Frame(specs, bg=self.palette.panel)
            line.pack(fill="x", pady=6)
            if self.macabre and (icon := self.macabre_icon(line, name.lower(), (19, 17))):
                icon.pack(side="left", anchor="n", padx=(0, 5))
            category = self.label(line, name, 9, self.palette.muted)
            category.configure(width=20 if self.roomy else 10)
            category.pack(side="left", anchor="n", padx=(0, 5))
            value = self.hardware.get(name, "Unavailable") if self.hardware is not None else "Detecting…"
            widget = self.label(line, value, 10, self.palette.text, True)
            if self.nebula:
                widget.pack(side="left")
            else:
                widget.pack(side="left", fill="x", expand=True)
            line.bind("<Configure>", lambda event, label=widget, key=category:
                      label.configure(wraplength=max(70, event.width - key.winfo_reqwidth() - 5)))
            self.hardware_labels[name] = widget
            if self.roomy and name != "OS":
                self.separator(specs).pack(fill="x")

        controls = self.card(upper, "Benchmark control" if self.macabre else None)
        if self.roomy:
            controls.pack(fill="x", pady=(0, 13))
            specs.pack(fill="x", pady=(0, 13) if self.nebula else 0)
        else:
            controls.grid(row=0, column=1, sticky="nsew", padx=(7, 0))
        primary_host = controls
        if self.macabre:
            primary_host = tk.Frame(controls, bg=self.palette.panel, padx=4, pady=2, height=93)
            primary_host.pack_propagate(False)
            primary_host.pack(fill="x", padx=10, pady=(4, 11))
        caption = "Run selected build"
        primary = self.button(primary_host, caption, lambda: self.run(True), True, action_style="Run")
        if self.macabre:
            primary.configure(highlightbackground=self.palette.panel, pady=0, bg=self.palette.panel,
                              activebackground=self.palette.panel)
            primary.pack(fill="both", expand=True)
            self.macabre_run_button(primary)
        elif not self.roomy:
            primary.configure(font=self.font(12, "bold"), pady=9)
        if not self.macabre:
            primary.pack(fill="x", pady=(1, 9))
        self.elevate = tk.BooleanVar(value=self.project.get("elevated", True))
        test_kit_options = {label: key for key, label in core.TEST_KITS}
        self.field(controls, "Test kit", "test_kit", options=test_kit_options,
                   label_width=21 if self.roomy else 16)
        kit_description = self.label(controls, "FairBench Kit runs pass0_prologue, pass1_save1, pass2_save2 and "
                                    "deterministic pass3_city with G1-G4 gate auditing, fair.json guardrails and "
                                    "PresentMon telemetry.", 9, self.palette.muted)
        if self.macabre:
            kit_description.pack(fill="x", pady=(2, 5))
            kit_description.bind("<Configure>", lambda event: kit_description.configure(wraplength=event.width))
        else:
            kit_description.pack(anchor="w", pady=(2, 5))
        if self.activity:
            names = core.activity_run_builds(self.project)
            if self.project.get("only") and self.project["only"] not in names:
                self.project["only"] = ""
            labels = {row[0]: f"{row[1]} · {row[3]}" if row[3] else row[1] for row in core.catalog(self.kit)}
            options = {"All queued builds" if core.queue(self.kit) else "Choose a build": ""}
            for slug in names:
                name = labels.get(slug, slug)
                options[name if name not in options else f"{name} ({slug})"] = slug
            run_label_width = 21 if self.roomy else 16
            build_field = self.field(controls, "Build scope", "only", options=options, label_width=run_label_width)
            if not names:
                build_field.configure(state="disabled")
            self.field(controls, "Run code (optional)", "code", label_width=run_label_width)
            actions = tk.Frame(controls, bg=self.palette.panel)
            actions.pack(fill="x", pady=(5, 0))
            ttk.Checkbutton(actions, text="Elevate PresentMon", variable=self.elevate,
                            command=lambda: self.project.update(elevated=self.elevate.get())).pack(side="left")
            self.button(actions, "Stop after run", self.stop).pack(side="right")
            self.button(actions, "Resume", lambda: self.run(False)).pack(side="right", padx=5)
            self.label(controls, "Series S + Series X  ·  Automated input and screenshots",
                       9, self.palette.muted).pack(anchor="w", pady=(7, 0))
        elif self.fairbench:
            fb_root = core.fairbench_project_root(self.project)
            self.label(controls, "FairBench Kit: pass0_prologue cold boot, pass1_save1, pass2_save2 and "
                       "deterministic pass3_city city sprint/pan. G1-G4 + Item 5 receipt, fair.json guardrails, "
                       "1 Hz VRAM telemetry and PresentMon stutter metrics.", 9, self.palette.muted).pack(anchor="w", pady=4)
            self.label(controls, f"FairBench folder: {fb_root or 'not found (place fairbench-kit beside Studio)'}",
                       9, self.palette.muted).pack(anchor="w")
            fb_actions = tk.Frame(controls, bg=self.palette.panel)
            fb_actions.pack(fill="x", pady=(4, 0))
            ttk.Checkbutton(fb_actions, text="Elevate PresentMon", variable=self.elevate,
                            command=lambda: self.project.update(elevated=self.elevate.get())).pack(side="left")
            self.button(fb_actions, "Open FairBench folder", self.open_fairbench_folder).pack(side="right", padx=(0, 7))
            self.button(fb_actions, "Open kit settings", lambda: self.show("Settings")).pack(side="right")
        else:
            _, manifest = core.custom_fields(self.project)
            runs = core.custom_runs(manifest)
            if self.project.get("only") not in runs:
                self.project["only"] = ""
            if len(runs) > 1 or "runs" in manifest:
                options = {"All queued runs": "", **{run_id: run_id for run_id in runs}}
                scope = self.field(controls, "Run scope", "only", options=options, label_width=16)
                if not runs:
                    scope.configure(state="disabled")
            self.label(controls, "Edit launch arguments, duration and capture options in Settings.",
                       10, self.palette.muted).pack(anchor="w", pady=6)
            custom_actions = tk.Frame(controls, bg=self.palette.panel)
            custom_actions.pack(fill="x", pady=(2, 0))
            ttk.Checkbutton(custom_actions, text="Elevate PresentMon", variable=self.elevate,
                            command=lambda: self.project.update(elevated=self.elevate.get())).pack(side="left")
            self.button(custom_actions, "Open kit settings", lambda: self.show("Settings")).pack(side="right")

        self.build_queue_panel(self.body)
        inputs = self.card(self.body)
        inputs.pack(fill="x", pady=(0, 2) if self.roomy else 0)
        header = tk.Frame(inputs, bg=self.palette.panel)
        header.pack(fill="x")
        self.label(header, "Project setup", 13, self.palette.text, True).pack(side="left")
        configured = bool((self.project.get("game") or "").strip() and (self.project.get("build_dir") or "").strip())
        setup_open = bool(getattr(self, "setup_open", False)) or not configured
        toggle = self.button(header, "Hide" if setup_open else "Show",
                             self.toggle_project_setup)
        toggle.pack(side="right")
        if not setup_open:
            self.label(inputs, "Game executable, build folder, source and kit tools are hidden. Click Show to edit.",
                       9, self.palette.muted).pack(anchor="w", pady=(4, 0))
            body = None
        else:
            body = inputs
        if body is not None:
            self.field(body, "Build destination", "build_dir", "folder")
            self.field(body, "Game executable", "game", "exe")
            if not configured and len(self.state["projects"]) > 1:
                self.button(body, "Reuse kit paths", self.reuse_kit_paths).pack(anchor="w", pady=(3, 6))
            self.field(body, "Git or release URL" if self.activity else "URL or source folder", "source",
                       None if self.activity else "folder")
            self.field(body, "Tag or commit", "ref")
            actions = tk.Frame(body, bg=self.palette.panel)
            actions.pack(anchor="e", pady=(6, 0))
            self.button(actions, "Save project", self.save_notice, action_style="Action").pack(side="left")
            self.button(actions, "Open Kit Folder", self.open_kit_folder).pack(side="left", padx=(8, 0))
            self.button(actions, "Failed runs", self.show_failed_runs_dialog).pack(side="left", padx=(8, 0))
            if self.activity:
                self.button(actions, "Browse review list",
                            lambda: self.open_add_source_dialog(focus_review=True)).pack(side="left", padx=(8, 0))
                self.button(actions, "Add source to builds", self.add_source).pack(side="left", padx=(8, 0))
        if self.nebula:
            self.nebula_surfaces.cards = controls, specs, inputs
            for card in self.nebula_surfaces.cards:
                self.nebula_surfaces.watch(card)

    def toggle_project_setup(self):
        configured = bool((self.project.get("game") or "").strip() and (self.project.get("build_dir") or "").strip())
        self.setup_open = not (bool(getattr(self, "setup_open", False)) or not configured)
        self.show("Workspace")

    def save_notice(self):
        self.save()
        self.status.set("Project saved")

    def reuse_kit_paths(self):
        self.available()
        self.save()
        setup = core.reusable_project_setup(self.project, self.state["projects"])
        if not setup:
            raise ValueError("Choose the game executable and build destination in Project setup.")
        self.project.update(setup)
        self.fields.clear()
        self.field_values.clear()
        self.show("Workspace")
        self.status.set("Reused saved game and build paths")

    def add_source(self):
        self.available()
        self.save()
        source_text = (self.project.get("source", "") or "").strip()
        if core.is_activity_review_url(source_text) or source_text.rstrip("/") == core.ACTIVITY_REVIEW_API:
            self.open_add_source_dialog(focus_review=True, review_api=core.ACTIVITY_REVIEW_API)
            return
        name = core.add_source(self.project)
        for key in ("source", "ref"):
            self.fields[key].set(self.project[key])
        self.find_build = name
        self.status.set(f"Source selected · {name}")
        self.show("Builds")

    def open_add_source_dialog(self, focus_review=False, review_api=None):
        self.available()
        self.save()
        AddSourceDialog(self, focus_review=focus_review, review_api=review_api)

    def open_integrity_dialog(self):
        self.save()
        IntegrityDialog(self)

    def tree(self, parent, columns, height=8, select="browse"):
        frame = tk.Frame(parent, bg=self.palette.panel)
        frame.pack(fill="both", expand=True)
        widget = ttk.Treeview(frame, columns=[name for name, _ in columns], show="headings",
                              height=height, selectmode=select)
        for name, width in columns:
            widget.heading(name, text=name, anchor="w")
            widget.column(name, width=width, minwidth=55, anchor="w")
        widget.tag_configure("even", background=self.palette.field)
        widget.tag_configure("odd", background=self.palette.alt)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        widget.pack(side="left", fill="both", expand=True)
        return widget

    def claimed_assignments_panel(self):
        panel = self.card(self.body, "Claimed assignments")
        panel.pack(fill="x", pady=(0, 11))
        self.label(panel, "All claiming stays in Discord #tester-claims. Luna runs claimed tests only.",
                   9, self.palette.muted).pack(anchor="w", pady=(0, 4))
        settings = core.activity_settings(self.state)
        header = tk.Frame(panel, bg=self.palette.panel)
        header.pack(fill="x")
        self.button(header, "Refresh assignments", self.refresh_claimed_assignments).pack(side="right")
        if not settings.get("connect_activity") or not settings.get("paired_token"):
            self.label(header, "Disconnected. Link Luna in Settings to see claimed tests.",
                       10, self.palette.muted).pack(side="left")
            self.claimed_assignments = []
            return panel
        if self.claimed_assignments_error:
            self.label(panel, f"Could not fetch assignments: {self.claimed_assignments_error}",
                       9, self.palette.danger).pack(anchor="w", pady=(4, 0))
        if not self.claimed_assignments:
            self.label(panel, "No claimed tests. Claim a build in Discord #tester-claims, then refresh.",
                       9, self.palette.muted).pack(anchor="w", pady=(4, 0))
        for assignment in self.claimed_assignments:
            row = tk.Frame(panel, bg=self.palette.panel)
            row.pack(fill="x", pady=(4, 0))
            snapshot = assignment.get("snapshot_tag") or assignment.get("snapshot_commit") or "unpinned"
            self.label(row, f"{assignment.get('build_label', '')} · {snapshot} · console "
                            f"{assignment.get('console_label', '')} · {core.claim_countdown_text(assignment)} · "
                            f"{assignment.get('run_code', '')}", 10, self.palette.text).pack(side="left")
            self.button(row, "Run Claimed Test",
                        lambda a=assignment: self.safely(lambda: self.run_claimed_assignment(a))).pack(side="right")
        return panel

    def refresh_claimed_assignments(self, *, opener=None):
        settings = core.activity_settings(self.state)
        if not settings.get("connect_activity"):
            self.status.set("actiVIty connection is OFF (connect_activity=False); nothing was fetched.")
            return []
        try:
            self.claimed_assignments = core.fetch_claimed_assignments(self.state, opener=opener)
            self.claimed_assignments_error = ""
        except Exception as error:
            self.claimed_assignments = []
            self.claimed_assignments_error = str(error)
            self.status.set(f"Could not fetch claimed assignments: {error}")
            return []
        core.write_json(core.DATA / "projects.json", self.state)
        self.status.set(f"Loaded {len(self.claimed_assignments)} claimed test(s).")
        if self.page == "Builds":
            self.show("Builds")
        return self.claimed_assignments

    def run_claimed_assignment(self, assignment, artifact_path=None, expected_sha256="", **kwargs):
        prepared = core.prepare_claim_run(assignment, artifact_path, expected_sha256, **kwargs)
        snapshot = prepared["snapshot"]
        message = (f"Claim prepared: {prepared['run_code']} · profiles "
                   f"{', '.join(prepared['profile_names'])} · snapshot "
                   f"{snapshot.get('tag') or snapshot.get('commit') or 'unpinned'} · "
                   f"SHA-256 {prepared['sha256']['status']} · Defender {prepared['defender']['status']}")
        self.status.set(message)
        messagebox.showinfo("Claimed test prepared", message, parent=self)
        return prepared

    def builds(self, *, scan=True):
        self.transfer_card = self.card(self.body)
        title = tk.Frame(self.transfer_card, bg=self.palette.panel)
        title.pack(fill="x")
        if self.macabre:
            self.macabre_sigil = self.macabre_icon(title, "sigil", (29, 29))
            if self.macabre_sigil:
                self.macabre_sigil.pack(side="left", padx=(0, 7))
        self.transfer_title = self.label(title, "", 11, self.palette.text, True)
        self.transfer_title.pack(side="left", fill="x", expand=True)
        self.transfer_position = self.label(title, "", 9, self.palette.accent, True)
        self.transfer_position.pack(side="right")
        self.transfer_detail = self.label(self.transfer_card, "", 9, self.palette.muted)
        self.transfer_detail.pack(anchor="w", pady=(3, 7))
        self.transfer_meter = self.make_meter(self.transfer_card, download=True)
        self.transfer_meter.pack(fill="x")
        self.transfer_meter.bind("<Configure>", lambda event: slide_meter(event.widget))
        self.refresh_build_transfer()
        if not self.activity:
            self.claimed_assignments_panel()
            box = self.card(self.body, "Custom build")
            box.pack(fill="both", expand=True)
            _, manifest = core.custom_fields(self.project)
            self.label(box, "Build command", color=self.palette.muted, bold=True).pack(anchor="w")
            build = manifest.get("build", {})
            command = core.platform_option(build, "platform_commands", build.get("command", []))
            self.label(box, json.dumps(command)).pack(anchor="w", pady=5)
            self.label(box, self.project["build_dir"] or "Choose a build folder on Home.").pack(anchor="w", pady=5)
            for build in core.local_builds(self.project):
                row = tk.Frame(box, bg=self.palette.panel)
                row.pack(fill="x", pady=2)
                self.label(row, f"{build.get('name', build.get('slug'))} · local build · {build.get('exe', '')}",
                           9, self.palette.text).pack(side="left")
                self.button(row, "Queue", lambda slug=build.get("slug", ""): self.queue_local_build(slug)).pack(side="right")
            entries = self.tree(box, [("Recent build logs for this kit", 500)])
            for path in sorted((self.kit / "studio-logs").glob("*build*.log"), reverse=True):
                entries.insert("", "end", values=(path.name,))
            actions = tk.Frame(self.body, bg=self.palette.bg)
            actions.pack(fill="x", pady=9)
            self.button(actions, "Build project", lambda: self.custom_job("build"), True).pack(side="left")
            self.button(actions, "Open build folder", self.open_build_folder).pack(side="left", padx=7)
            self.button(actions, "Open job log", self.open_log).pack(side="left")
            self.button(actions, "Verify SHA", self.open_integrity_dialog).pack(side="left", padx=7)
            self.button(actions, "Import local .exe", lambda: self.import_local_build(False)).pack(side="left")
            self.button(actions, "Import local folder", lambda: self.import_local_build(True)).pack(side="left", padx=7)
            return

        tools = self.card(self.body, engraved=not self.macabre)
        tools.pack(fill="x", pady=(0, 11))
        self.claimed_assignments_panel()
        toolbar = tk.Frame(tools, bg=self.palette.panel)
        toolbar.pack(fill="x")
        self.build_filter = tk.StringVar(value=self.find_build)
        self.find_build = ""
        self.label(toolbar, "Search", 10, self.palette.muted, True).pack(side="left", padx=(0, 7))
        ttk.Entry(toolbar, textvariable=self.build_filter, width=17).pack(side="left")
        filters = toolbar
        if self.macabre:
            self.button(toolbar, "+ Add source", self.open_add_source_dialog, True).pack(side="right")
            filters = tk.Frame(tools, bg=self.palette.panel)
            filters.pack(fill="x", pady=(8, 0))
        self.label(filters, "GPU", 10, self.palette.muted, True).pack(side="left", padx=(0 if self.macabre else 11, 6))
        options = self.gpu_filter_options()
        if self.gpu_choice not in options:
            self.gpu_choice = options[0]
        self.gpu_var = tk.StringVar(value=self.gpu_choice)
        self.gpu_filter = ttk.Combobox(filters, textvariable=self.gpu_var, values=options,
                                       state="readonly", width=17)
        self.gpu_filter.pack(side="left")
        self.gpu_filter.bind("<<ComboboxSelected>>", lambda _: self.safely(self._on_gpu_filter_change))
        toolbar_actions = filters
        if self.roomy:
            toolbar_actions = tk.Frame(tools, bg=self.palette.panel)
            toolbar_actions.pack(fill="x", pady=(8, 0))
        self.button(toolbar_actions, "Check updates", lambda: self.refresh_activity_builds(manual=True)).pack(side="right")
        self.button(toolbar_actions, "Verify SHA", self.open_integrity_dialog).pack(side="right", padx=7)
        if not self.macabre:
            self.button(toolbar_actions, "+ Add source", self.open_add_source_dialog, True).pack(side="right")
        if self.test_patch:
            self.button(toolbar_actions, "Test download", self.start_test_download, primary=True).pack(side="right")

        box = self.card(self.body, engraved=not self.macabre)
        box.pack(fill="both", expand=True)
        if not self.roomy:
            header_color = self.palette.button if self.macabre else self.palette.panel
            header = tk.Frame(box, bg=header_color, height=34)
            header.pack(fill="x")
            header.pack_propagate(False)
            self.label(header, "Build", 10, self.palette.muted, True).pack(side="left", padx=14)
            header_actions = tk.Frame(header, bg=header_color, width=185 if self.macabre else 197)
            header_actions.pack(side="right", fill="y", padx=(0, 28))
            header_actions.pack_propagate(False)
            self.label(header_actions, "Actions", 9, self.palette.muted, True).pack(side="right", fill="y")
            column = self.label(header, "Status", 9, self.palette.muted, True)
            column.configure(width=17)
            column.pack(side="right", fill="y", padx=(5, 7))
            visibility = self.label(header, "Visibility", 9, self.palette.muted, True)
            visibility.configure(width=14)
            visibility.pack(side="right", fill="y", padx=(4, 12))
        list_box = tk.Frame(box, bg=self.palette.field)
        list_box.pack(fill="both", expand=True)
        self.build_canvas, self.build_list = self.scroll_area(list_box, self.palette.field)
        self.build_filter.trace_add("write", lambda *_: self.safely(self.render_build_rows))

        footer = tk.Frame(self.body, bg=self.palette.bg)
        footer.pack(fill="x", pady=(10, 0))
        self.button(footer, "Open job log", self.open_log).pack(side="right")
        self.button(footer, "Open build folder", self.open_build_folder).pack(side="right", padx=7)
        caption = "Stop batch" if self.batch_cancel else "Queue visible"
        self.queue_visible_btn = self.button(footer, caption, self.queue_visible_builds)
        self.queue_visible_btn.pack(side="right", padx=(0, 7))
        self.button(footer, "Import local .exe", lambda: self.import_local_build(False)).pack(side="right", padx=(0, 7))
        self.button(footer, "Import local folder", lambda: self.import_local_build(True)).pack(side="right", padx=(0, 7))
        self.build_status = self.label(footer, "", 10, self.palette.muted)
        self.build_status.pack(side="left", fill="x", expand=True)
        self.render_build_rows()
        if scan:
            self.refresh_activity_builds()

    def refresh_build_transfer(self):
        if self.page != "Builds" or self.transfer_card is None:
            return
        transfer = self.build_transfer if self.job and self.job[2] == self.kit else None
        if not transfer:
            self.transfer_card.pack_forget()
            return
        self.transfer_title.configure(text=transfer.name)
        self.transfer_position.configure(text=transfer.position)
        if self.activity:
            try:
                phase = build_transfer_phase(self.log_excerpt(transfer.log))
            except OSError:
                phase = "Preparing build"
        else:
            phase = "Running build command"
        self.transfer_detail.configure(text=phase)
        if not self.transfer_card.winfo_manager():
            siblings = self.body.pack_slaves()
            options = {"before": siblings[0]} if siblings else {}
            self.transfer_card.pack(fill="x", pady=(0, 11), **options)

    def start_test_download(self):
        self.available()
        source = self.test_patch
        log_path = core.DATA / "test-download.log"
        self.build_transfer = BuildTransfer("Studio test patch", log_path)

        def worker():
            try:
                with tempfile.TemporaryDirectory(dir=core.DATA) as staging, log_path.open(
                    "w", encoding="utf-8", buffering=1
                ) as log:
                    def progress(done, total):
                        if total:
                            log.write(f"Downloading test patch · {done * 100 // total}%\n")
                        time.sleep(.065)

                    core.download_app_update(
                        {"asset_name": source.name, "asset_url": source.as_uri(),
                         "sha256": core.file_sha256(source)},
                        dest_dir=staging, progress=progress,
                    )
            except (OSError, ValueError, RuntimeError) as error:
                self.messages.put((False, str(error)))
            else:
                self.messages.put((True, "Test download complete · SHA-256 verified"))

        thread = threading.Thread(target=worker, daemon=True)
        self.job = (thread, "Test download", self.kit)
        self.status.set("Downloading Studio test patch")
        self.refresh_build_transfer()
        self.sync_motion()
        thread.start()

    def reveal_home_focus(self, event):
        canvas = self.home_canvas or self.detail_canvas
        widget = event.widget
        if canvas is None or not str(widget).startswith(f"{canvas}."):
            return
        top = widget.winfo_rooty() - canvas.winfo_rooty()
        bottom = top + widget.winfo_height()
        offset = min(0, top - 5) if top < 5 else max(0, bottom + 5 - canvas.winfo_height())
        region = canvas.bbox("all")
        if offset and region and region[3] > 0:
            canvas.yview_moveto((canvas.canvasy(0) + offset) / region[3])

    def build_records(self):
        work = Path(self.project["build_dir"]) if self.project["build_dir"] else None
        if work and not work.is_absolute():
            work = None
        rows = []
        for row in core.catalog(self.kit):
            slug = row[0]
            info = core.installed_build(work, slug)
            cache_key = (str(work), slug, row[2], info.get("commit")) if info else None
            partial = bool(work and re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug)
                           and ((work / f"{slug}-src").exists() or (work / f"{slug}-run").exists()))
            rows.append((row, info, cache_key, partial))
        return rows

    def _on_gpu_filter_change(self):
        self.gpu_choice = self.gpu_var.get()
        self.render_build_rows()

    def visible_build_records(self, records=None):
        entries = self.build_records() if records is None else records
        query = self.build_filter.get().casefold().strip()
        vendor, include_unknown = self.parse_gpu_filter(
            self.gpu_var.get() if hasattr(self, "gpu_var") else self.gpu_choice)
        shown = []
        for entry in entries:
            row, info = entry[0], entry[1]
            if query and query not in " ".join(row[:5]).casefold() and not (
                    info and query in str(info.get("version", "")).casefold()):
                continue
            if not core.gpu_matches_filter(row[4], vendor, include_unknown):
                continue
            shown.append(entry)
        return shown

    def render_build_rows(self):
        if self.page != "Builds" or not self.activity:
            return
        self._ensure_latest_state()
        canvas = self.build_canvas
        start = canvas.yview()[0]
        for child in self.build_list.winfo_children():
            child.destroy()
        self.visibility_buttons = {}
        self.build_title_labels = {}
        work = Path(self.project["build_dir"])
        records = self.build_records()
        shown = self.visible_build_records(records)
        queued = set(core.queue(self.kit))
        native_runner = core.activity_kit_is_victory_only(self.kit)
        for index, (row, info, key, partial) in enumerate(shown):
            slug, name, source, ref, gpu, _ = row
            revision = info.get("version") if info else ref
            latest, _ = self.latest_ref_cache.get(source, (None, 0))
            if not info and latest:
                revision = latest
            if "/releases/tag/" in (revision or ""):
                revision = core.release_link(revision)[1]
            if revision and len(revision) in (40, 64) and all(char in "0123456789abcdef" for char in revision.lower()):
                revision = revision[:12]
            remote = self.update_cache.get(key)
            frame = tk.Frame(self.build_list, bg=self.palette.field if index % 2 == 0 else self.palette.alt, padx=13, pady=7)
            frame.pack(fill="x")
            title = tk.Frame(frame, bg=frame.cget("bg"))
            details = frame
            if self.roomy:
                title.pack(fill="x")
                details = tk.Frame(frame, bg=frame.cget("bg"))
                details.pack(fill="x", pady=(6, 0))
            title_label = self.label(title, f"{name}   ·   {revision or 'Latest'}", 11, self.palette.text, True)
            title_label.pack(anchor="w")
            label_entries = self.build_title_labels.setdefault(source, [])
            if not info:
                label_entries.append((title_label, name))
            github_repo = core.github_repository(source)
            flag = self.build_visibility(github_repo)
            repo = "Private repository" if flag in {"Private", "Internal"} else source.split("://", 1)[-1]
            support = gpu if gpu != "?" else "GPU support unspecified"
            metadata = self.label(title, f"{support}   ·   {repo}", 9, self.palette.muted)
            metadata.pack(fill="x")
            def wrap_build_text(event, heading=title_label, detail=metadata):
                heading.configure(wraplength=event.width)
                detail.configure(wraplength=event.width)
            title.bind("<Configure>", wrap_build_text)
            actions = tk.Frame(details, bg=frame.cget("bg"), width=185 if self.macabre else 197)
            actions.pack(side="right", fill="y")
            actions.pack_propagate(self.roomy)
            busy = bool(self.job)
            current_job = self.build_job == slug
            unsafe = core.unsafe_build_reason(slug, source)
            if unsafe:
                status, color = "Blocked · unsafe", self.palette.warning
                self.button(actions, "Why blocked", lambda reason=unsafe, name=name: messagebox.showwarning(
                    name, reason, parent=self)).pack(side="right", padx=(6, 0))
            elif current_job:
                status, color = "Working…", self.palette.accent
            elif remote:
                status, color = f"Update · {remote}", self.palette.accent
            elif info:
                status, color = ("Ready to run" if slug in queued else "Installed"), self.palette.success
            elif partial:
                status, color = "Partial download", self.palette.warning
            else:
                status, color = "Available", self.palette.muted
            if info or partial:
                delete = self.button(actions, "Delete", lambda row=row: self.delete_build(row), danger=True)
                delete.configure(state="disabled" if busy else "normal")
                delete.pack(side="right", padx=(6, 0))
            repair_launcher = bool(info and native_runner and core.activity_build_requires_native_link(row)
                                   and info.get("viperLink") is not True)
            if not unsafe and (not info or remote or slug not in queued or repair_launcher):
                caption = "Repair launcher" if repair_launcher else "Update" if remote else "Finish setup" if info else "Download"
                target = (info.get("version") or remote) if repair_launcher else remote
                button = self.button(actions, caption, lambda row=row, target=target: self.download_build(row, target),
                                     primary=bool(remote))
                button.configure(state="disabled" if busy else "normal")
                button.pack(side="right")
            state = self.label(details, status if len(status) < 25 else status[:23] + "…", 9, color, True)
            state.configure(width=17 if not self.roomy else 21)
            if self.macabre:
                badge_bg, badge_edge, badge_text = (
                    ("#2E3020", "#6A6440", self.palette.success) if status == "Available" else
                    ("#3C231E", "#85543F", self.palette.warning) if unsafe or remote or current_job or partial else
                    ("#27291F", "#53604B", self.palette.success))
                state.configure(bg=badge_bg, fg=badge_text, highlightbackground=badge_edge,
                                highlightthickness=1, padx=3, pady=4)
            if github_repo:
                checking = github_repo in self.visibility_pending
                access = self.button(details, "Checking…" if checking else flag or "Check visibility",
                                     lambda row=row: self.check_build_visibility(row))
                access.configure(width=12, state="disabled" if checking or busy else "normal",
                                 fg={"Public": self.palette.success, "Private": self.palette.warning}.get(flag, self.palette.text))
                self.visibility_buttons[github_repo] = access
            else:
                access = self.label(details, "Unverified", 9, self.palette.muted)
                access.configure(width=14)
                if self.macabre:
                    access.configure(bg="#3A271D", fg="#D7A579", highlightbackground="#79553E",
                                     highlightthickness=1, pady=4)
            if self.roomy:
                access.pack(side="left")
                state.pack(side="left", padx=(12, 0))
            else:
                state.pack(side="right", padx=(5, 7))
                access.pack(side="right", padx=(4, 12))
                title.pack(side="left", fill="x", expand=True)
            if info and not unsafe:
                exe_path = str(core.build_executable(work, slug, info))
                queued_now = slug in queued
                run_btn = self.button(actions, "Run", lambda row=row, rev=revision, exe=exe_path:
                                      self.run_build_now(row[0], row[1], rev, row[2], exe), primary=True)
                run_btn.configure(state="disabled" if busy else "normal")
                run_btn.pack(side="right", padx=(6, 0))
                if not queued_now:
                    q_btn = self.button(actions, "Queue", lambda row=row: self.queue_build_row(row))
                    q_btn.configure(state="disabled" if busy else "normal")
                    q_btn.pack(side="right", padx=(6, 0))
                click = lambda event, slug=slug, name=row[1], rev=revision, src=row[2], exe=exe_path: (
                    self.safely(lambda: self.run_build_now(slug, name, rev, src, exe)))
                for widget in (frame, title, details, title_label):
                    widget.bind("<Double-1>", click)
                    widget.configure(cursor="hand2")
            if self.macabre:
                controls = actions.winfo_children()
                if len(controls) > 2:
                    row_height = max(control.winfo_reqheight() for control in controls) + 4
                    actions.configure(height=2 * row_height)
                    actions.grid_propagate(False)
                    actions.grid_columnconfigure((0, 1), weight=1, uniform="build_actions")
                    for index, control in enumerate(controls):
                        control.pack_forget()
                        control.configure(padx=4)
                        control.grid(row=index // 2, column=1 - index % 2, sticky="ew", padx=2, pady=2)
                self.separator(self.build_list).pack(fill="x")
        external = self.render_external_builds()
        local_count = self._render_local_build_rows()
        if not shown and not external and not local_count:
            self.label(self.build_list, "No builds match the search.", color=self.palette.muted).pack(anchor="w", padx=12, pady=14)
        self._fetch_latest_refs(shown)
        installed = sum(bool(record[1]) for record in records) + local_count
        available = sum(bool(self.update_cache.get(record[2])) for record in records)
        self.build_status.configure(text=f"{len(shown) + external + local_count} shown   ·   "
                                         f"{installed} installed   ·   {available} updates available")
        canvas.update_idletasks()
        canvas.yview_moveto(start)

    def _render_local_build_rows(self):
        builds = core.local_builds(self.project)
        if not builds or not hasattr(self, "build_list"):
            return 0
        for index, build in enumerate(builds):
            frame = tk.Frame(self.build_list, bg=self.palette.alt if index % 2 else self.palette.field, padx=13, pady=7)
            frame.pack(fill="x")
            title = f"{build.get('name', build.get('slug'))}   ·   local build"
            self.label(frame, title, 11, self.palette.text, True).pack(anchor="w")
            self.label(frame, f"{build.get('exe', '')}   ·   SHA-256 {(build.get('sha256') or '')[:16]}…",
                       9, self.palette.muted).pack(anchor="w")
            actions = tk.Frame(frame, bg=frame.cget("bg"))
            actions.pack(side="right")
            slug = build.get("slug", "")
            self.button(actions, "Run", lambda slug=slug: self.run_local_build(slug), primary=True).pack(side="right")
            self.button(actions, "Queue", lambda slug=slug: self.queue_local_build(slug)).pack(side="right", padx=(6, 0))
            self.button(actions, "Open folder", lambda path=build.get("root", ""): core.open_path(path)).pack(side="right", padx=6)
            self.button(actions, "Remove", lambda slug=slug: self.remove_local_build(slug), danger=True).pack(side="right")
            frame.bind("<Double-1>", lambda _e, slug=slug: self.safely(lambda: self.run_local_build(slug)))
            frame.configure(cursor="hand2")
        return len(builds)

    def render_local_build_rows(self):
        if self.page == "Builds" and self.activity:
            self.render_build_rows()
        elif self.page == "Workspace":
            self.show("Workspace")
        else:
            self.status.set("Local build registered")

    def remove_local_build(self, slug):
        builds = core.local_builds(self.project)
        kept = [b for b in builds if b.get("slug") != slug]
        self.project["local_builds"] = kept
        queue = [item for item in core.project_run_queue(self.project) if item.get("slug") != slug]
        self.project["run_queue"] = queue
        self.save()
        self.show("Builds")

    def render_external_builds(self):
        query = self.build_filter.get().casefold().strip()
        vendor, include_unknown = self.parse_gpu_filter(self.gpu_var.get())
        count = 0
        for entry in self.activity_catalog or []:
            if entry["source"] or not core.gpu_matches_filter(entry["gpu"], vendor, include_unknown):
                continue
            if query and query not in f"{entry['name']} {entry['id']} {entry['gpu']} {entry['status']}".casefold():
                continue
            count += 1
            frame = tk.Frame(self.build_list, bg=self.palette.field, padx=13, pady=7)
            frame.pack(fill="x")
            link = entry["link"]
            self.button(frame, "Open source" if link else "View catalog",
                        lambda url=link or core.ACTIVITY_BUILDS_URL: webbrowser.open(url)).pack(side="right")
            self.label(frame, entry["name"], 11, self.palette.text, True).pack(anchor="w")
            if entry["status"] == "In-Game":
                detail = "In-game build"
            else:
                detail = "External source" if link else "Source on actiVIty"
            self.label(frame, f"{detail}   ·   {entry['gpu']}", 9, self.palette.muted).pack(anchor="w")
        return count

    def _ensure_latest_state(self):
        # __dict__ checks only: Tk __getattr__ delegation must never be consulted.
        if "latest_ref_cache" not in self.__dict__:
            self.latest_ref_cache = {}
        if "latest_pending" not in self.__dict__:
            self.latest_pending = set()
        if "latest_messages" not in self.__dict__:
            self.latest_messages = queue.Queue()
        if "build_title_labels" not in self.__dict__:
            self.build_title_labels = {}

    def _fetch_latest_refs(self, shown):
        if self.test_patch:
            return
        self._ensure_latest_state()
        jobs = []
        now = time.monotonic()
        for row, info, _, _ in shown:
            source = row[2]
            _, expires = self.latest_ref_cache.get(source, (None, 0))
            if info or expires > now or source in self.latest_pending or not core.github_repository(source):
                continue
            self.latest_pending.add(source)
            jobs.append(source)
        if not jobs:
            return

        def worker():
            for source in jobs:
                self.latest_messages.put((source, core.latest_upstream_ref(source)))

        threading.Thread(target=worker, daemon=True).start()

    def poll_latest_refs(self):
        self._ensure_latest_state()
        while True:
            try:
                source, ref = self.latest_messages.get_nowait()
            except queue.Empty:
                break
            self.latest_pending.discard(source)
            old_ref, _ = self.latest_ref_cache.get(source, (None, 0))
            self.latest_ref_cache[source] = (ref or old_ref, time.monotonic() + 600)
            if not ref:
                continue
            for label, name in self.build_title_labels.get(source, []):
                try:
                    if label.winfo_exists():
                        label.configure(text=f"{name}   ·   {ref}")
                except tk.TclError:
                    pass

    def build_visibility(self, repo):
        cached = self.visibility_cache.get(repo)
        return cached[0] if cached and time.monotonic() - cached[1] < 300 else None

    def refresh_activity_builds(self, manual=False):
        if not self.activity or self.job:
            if manual and self.job:
                self.status.set("Build updates will be checked after the current job finishes")
                self.activity_catalog_due = 0
            return
        kit_changed = self.activity_catalog_kit != self.kit
        if kit_changed:
            self.apply_activity_catalog()
        if self.activity_catalog_loading:
            return
        if not manual and time.monotonic() < self.activity_catalog_due:
            if kit_changed:
                self.scan_updates()
            return
        self.activity_catalog_loading = True
        if manual:
            self.status.set("Refreshing actiVIty builds")

        def worker():
            try:
                entries = core.fetch_activity_builds()
            except (OSError, ValueError, UnicodeError) as error:
                self.activity_catalog_messages.put((manual, None, str(error)))
            else:
                self.activity_catalog_messages.put((manual, entries, ""))

        threading.Thread(target=worker, daemon=True).start()

    def apply_activity_catalog(self):
        try:
            core.merge_activity_catalog(self.kit, self.activity_catalog, refresh_gpu=self.activity_catalog_live)
        except OSError as error:
            self.status.set(f"Could not save actiVIty builds: {error}")
        self.activity_catalog_kit = self.kit
        self.render_build_rows()

    def poll_activity_catalog(self):
        if not self.activity or self.job:
            return
        try:
            manual, entries, error = self.activity_catalog_messages.get_nowait()
        except queue.Empty:
            self.refresh_activity_builds()
            return
        self.activity_catalog_loading = False
        self.activity_catalog_due = time.monotonic() + (120 if entries is None else 900)
        if entries is not None:
            self.activity_catalog = entries
            self.activity_catalog_live = True
            self.apply_activity_catalog()
            if manual:
                self.status.set(f"Refreshed {len(entries)} actiVIty listings")
        elif manual:
            self.status.set(f"Could not refresh actiVIty builds: {error}")
        self.scan_updates(force=True, quiet=not manual)

    def check_build_visibility(self, row):
        self.available()
        repo = core.github_repository(row[2])
        if not repo or repo in self.visibility_pending:
            return
        self.visibility_pending.add(repo)
        self.status.set(f"Checking visibility · {row[1]}")
        self._set_visibility_button(repo, "Checking…", state="disabled")

        def worker():
            result = core.repository_visibility(row[2])
            self.visibility_messages.put((repo, row[1], result))

        threading.Thread(target=worker, daemon=True).start()

    def _set_visibility_button(self, repo, text, state=None, flag=None):
        button = self.visibility_buttons.get(repo)
        if button is None:
            return
        try:
            if not button.winfo_exists():
                return
        except tk.TclError:
            return
        button.configure(text=text,
                         fg={"Public": self.palette.success, "Private": self.palette.warning}.get(flag or text, self.palette.text))
        if state is not None:
            button.configure(state=state)

    def poll_visibility(self):
        for _ in range(MAX_QUEUE_BATCH):
            try:
                repo, name, result = self.visibility_messages.get_nowait()
            except queue.Empty:
                break
            self.visibility_pending.discard(repo)
            self.visibility_cache[repo] = (result, time.monotonic())
            if not self.job:
                self.status.set(f"{name} · {result}")
            self._set_visibility_button(repo, result or "Check visibility",
                                        state="disabled" if self.job else "normal", flag=result)

    def scan_updates(self, force=False, quiet=False):
        if self.update_scan:
            if force and not quiet:
                self.status.set("Already checking for updates")
            return
        pending = [(row, info, key) for row, info, key, _ in self.build_records()
                   if info and (force or key not in self.update_cache)]
        if not pending:
            return
        origin = self.kit
        if not quiet:
            self.status.set("Checking for build updates")

        def worker():
            errors = 0
            rate_limited = 0
            for index, (row, info, key) in enumerate(pending):
                if index:
                    time.sleep(0.25)
                try:
                    revision = core.check_build_update(row, info)
                except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as error:
                    errors += 1
                    if "rate-limit" in str(error).lower() or "429" in str(error):
                        rate_limited += 1
                else:
                    self.update_messages.put((origin, key, revision))
            self.update_messages.put((origin, None, (errors, rate_limited, quiet)))

        self.update_scan = threading.Thread(target=worker, daemon=True)
        self.update_scan.start()

    def poll_updates(self):
        changed = False
        active_kit = self.kit if self.state["projects"] else None
        while True:
            try:
                origin, key, value = self.update_messages.get_nowait()
            except queue.Empty:
                break
            if key is None:
                self.update_scan = None
                errors, rate_limited, quiet = value
                if origin == active_kit and not self.job and not quiet:
                    if rate_limited:
                        self.status.set("Rate-limited while checking updates; try again shortly")
                    elif errors:
                        self.status.set(f"Could not check {errors} source(s)")
                    else:
                        self.status.set("Update check complete")
                elif self.page == "Builds" and self.activity and origin != active_kit:
                    self.scan_updates()
            else:
                self.update_cache[key] = value
                changed |= origin == active_kit
        if changed:
            self.render_build_rows()

    def after_build_installed(self, slug):
        work = Path(self.project.get("build_dir") or "")
        if work.is_absolute():
            info = core.installed_build(work, slug)
            if info:
                core.remember_installed_build(self.project, slug, work, info)
        if not any(item.get("slug") == slug for item in core.project_run_queue(self.project)):
            self.add_slugs_to_run_queue([slug])
        self.save()
        self.render_queue_panel()

    def queue_build_row(self, row):
        self.available()
        self.save()
        added = self.add_slugs_to_run_queue([row[0]])
        self.save()
        self.render_queue_panel()
        if added:
            self.status.set(f"Added to queue · {row[1]}")
        else:
            self.status.set(f"Already queued · {row[1]}")

    def download_build(self, row, revision=None):
        self.available()
        if reason := core.unsafe_build_reason(row[0], row[2]):
            raise ValueError(reason)
        repo = core.github_repository(row[2])
        if repo and (repo in self.visibility_pending or not self.build_visibility(repo)):
            self.check_build_visibility(row)
            return
        self.save()
        core.validate_paths(self.project, game_required=False, check_game=False)
        label = ("Updating " if revision else "Downloading ") + row[1]
        self.build_action(row, label, revision)

    def delete_build(self, row):
        self.available()
        self.save()
        if not messagebox.askyesno("Delete build", f"Delete the downloaded files for {row[1]}? "
                                   "Saved benchmark results and shared runtimes will be kept.", parent=self):
            return
        self.build_action(row, f"Deleting {row[1]}", deleting=True)

    def build_action(self, row, label, revision=None, deleting=False):
        logs = self.kit / "studio-logs"
        logs.mkdir(exist_ok=True)
        self.build_log = logs / f"{datetime.now():%Y-%m-%d_%H%M%S_%f}-{row[0]}.log"
        self.project.setdefault("build_registry", {})
        project, log_path = dict(self.project), self.build_log
        self.last_failed_build_log = None
        candidates = []
        work = Path(project["build_dir"])
        if not deleting and work.is_absolute() and re.fullmatch(r"[a-z0-9][a-z0-9-]*", row[0]):
            for name in (f"build-{row[0]}.log", f"git-{row[0]}.log.err"):
                diagnostic_log = work / "logs" / name
                candidates.append((diagnostic_log, log_stamp(diagnostic_log)))

        def worker():
            try:
                with log_path.open("wb", buffering=0) as log:
                    if deleting:
                        core.delete_activity_build(project, row)
                    else:
                        core.install_activity_build(project, row, revision or "", log)
            except Exception as error:
                failure = str(error) if deleting else build_diagnostic(error, log_path, candidates)
                self.messages.put((False, failure))
            else:
                self.messages.put((True, f"{row[1]} {'deleted' if deleting else 'ready to run'}"))

        thread = threading.Thread(target=worker, daemon=True)
        self.job = (thread, label, self.kit)
        self.build_job = row[0]
        self.build_transfer = None if deleting else BuildTransfer(row[1], log_path)
        self.status.set(label)
        self.render_build_rows()
        self.refresh_build_transfer()
        self.sync_motion()
        thread.start()

    def queue_visible_builds(self):
        if self.batch_cancel:
            self.batch_cancel.set()
            self.status.set("Stopping batch after current build")
            return
        self.available()
        self.save()
        core.validate_paths(self.project, game_required=False, check_game=False)
        queued = set(core.queue(self.kit))
        targets = [row for row, info, _, _ in self.visible_build_records()
                   if not (info and row[0] in queued)][:core.MAX_BATCH_BUILDS]
        if not targets:
            raise ValueError("All visible builds are already installed and queued.")
        if not messagebox.askyesno(
                "Download & queue builds",
                f"Download, compile, and queue {len(targets)} visible build(s)?\n"
                "Any build that fails to compile will be skipped.",
                parent=self):
            return
        self.add_slugs_to_run_queue([row[0] for row in targets])
        self.save()
        self._start_batch_build(targets)

    def queue_added_builds(self, slugs):
        """Offer to download, compile, and queue builds just added from a review list or batch paste."""
        if not slugs:
            return
        self.available()
        self.save()
        core.validate_paths(self.project, game_required=False, check_game=False)
        targets = core.batch_catalog_rows(self.kit, slugs)
        if not targets:
            return
        self.add_slugs_to_run_queue(slugs)
        self.save()
        if messagebox.askyesno(
                "Download & queue builds",
                f"Download, compile, and queue {len(targets)} build(s) added to the run queue?\n"
                "Any build that fails to compile will be skipped.",
                parent=self):
            self._start_batch_build(targets)

    def _start_batch_build(self, targets):
        assert targets
        self.batch_cancel = threading.Event()
        logs = self.kit / "studio-logs"
        logs.mkdir(exist_ok=True)
        self.project.setdefault("build_registry", {})
        project = dict(self.project)
        cancel_event = self.batch_cancel
        thread = threading.Thread(target=self._run_batch_build,
                                  args=(project, targets, logs, cancel_event), daemon=True)
        self.job = (thread, "Batch build", self.kit)
        self.build_job = targets[0][0]
        self.build_transfer = BuildTransfer(targets[0][1], None, f"Build 1 of {len(targets)}")
        self.status.set(f"Batch build (0/{len(targets)})")
        if self.queue_visible_btn and self.queue_visible_btn.winfo_exists():
            self.queue_visible_btn.configure(text="Stop batch")
        self.render_build_rows()
        self.refresh_build_transfer()
        self.sync_motion()
        thread.start()

    def _run_batch_build(self, project, targets, logs, cancel_event):
        succeeded, failed = 0, []
        total = len(targets)
        for index, row in enumerate(targets[:core.MAX_BATCH_BUILDS], start=1):
            if cancel_event.is_set():
                break
            self.build_job = row[0]
            log_path = logs / f"{datetime.now():%Y-%m-%d_%H%M%S_%f}-{row[0]}.log"
            self.build_log = log_path
            self.build_transfer = BuildTransfer(row[1], log_path, f"Build {index} of {total}")
            try:
                with log_path.open("wb", buffering=0) as log:
                    core.install_activity_build(project, row, "", log)
                succeeded += 1
            except Exception as error:
                failed.append(f"{row[1]}: {error}")
        if failed and succeeded == 0 and not cancel_event.is_set():
            self.messages.put((False, "\n".join(failed[:8])))
            return
        summary = f"Batch queued {succeeded}/{total} builds"
        if failed:
            summary += f" ({len(failed)} skipped)"
        elif cancel_event.is_set():
            summary += " (stopped)"
        self.messages.put((True, summary))

    @staticmethod
    def log_excerpt(path):
        if not path or not path.is_file():
            return ""
        with path.open("rb") as stream:
            stream.seek(max(0, path.stat().st_size - 4500))
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
        return "\n".join(line.strip() for line in lines if line.strip())

    def _editor_history_reset(self, editor):
        history = getattr(self, "_kit_editor_history", None)
        if history and history.get("timer"):
            try:
                self.after_cancel(history["timer"])
            except tk.TclError:
                pass
        self._kit_editor_history = {
            "editor": editor,
            "states": [(editor.get("1.0", "end-1c"), editor.index("insert"))],
            "pos": 0, "applying": False, "timer": None,
        }

    def _editor_snapshot(self, editor):
        history = getattr(self, "_kit_editor_history", None)
        if not history or history.get("editor") is not editor or history.get("applying"):
            return
        if history.get("timer"):
            try:
                self.after_cancel(history["timer"])
            except tk.TclError:
                pass
            history["timer"] = None
        try:
            state = (editor.get("1.0", "end-1c"), editor.index("insert"))
        except tk.TclError:
            return
        states = history["states"]
        if states and states[history["pos"]] == state:
            return
        del states[history["pos"] + 1:]
        states.append(state)
        history["pos"] += 1
        if len(states) > 100:
            del states[0]
            history["pos"] -= 1

    def _editor_modified(self, editor):
        history = getattr(self, "_kit_editor_history", None)
        if not history or history.get("editor") is not editor:
            return
        try:
            editor.edit_modified(False)
        except tk.TclError:
            return
        if history.get("applying"):
            return
        if history.get("timer"):
            try:
                self.after_cancel(history["timer"])
            except tk.TclError:
                pass
        history["timer"] = self.after(250, lambda: self._editor_snapshot(editor))

    def _editor_apply_state(self, editor, state):
        history = getattr(self, "_kit_editor_history", None)
        if history:
            history["applying"] = True
        try:
            editor.delete("1.0", "end")
            editor.insert("1.0", state[0])
            editor.mark_set("insert", state[1])
        finally:
            if history:
                history["applying"] = False
            try:
                editor.edit_modified(False)
            except tk.TclError:
                pass

    def _editor_undo(self, editor):
        history = getattr(self, "_kit_editor_history", None)
        if not history or history.get("editor") is not editor:
            return "break"
        self._editor_snapshot(editor)
        if history["pos"] <= 0:
            return "break"
        history["pos"] -= 1
        self._editor_apply_state(editor, history["states"][history["pos"]])
        return "break"

    def _editor_redo(self, editor):
        history = getattr(self, "_kit_editor_history", None)
        if not history or history.get("editor") is not editor:
            return "break"
        self._editor_snapshot(editor)
        if history["pos"] >= len(history["states"]) - 1:
            return "break"
        history["pos"] += 1
        self._editor_apply_state(editor, history["states"][history["pos"]])
        return "break"

    # -- actiVIty connection (all opt-ins default OFF) -------------------------

    def _activity_var(self, name, value):
        existing = getattr(self, name, None)
        if existing is not None:
            existing.set(value)
            return existing
        var = tk.BooleanVar(self, value=bool(value)) if isinstance(value, bool) else tk.StringVar(self, value=str(value or ""))
        setattr(self, name, var)
        return var

    def _sync_activity_vars(self):
        settings = core.activity_settings(self.state)
        self._activity_var("act_connect_var", settings["connect_activity"])
        self._activity_var("act_screenshots_var", settings["send_screenshots"])
        self._activity_var("act_auto_send_var", settings["auto_send_runs"])
        self._activity_var("act_github_updates_var", settings["check_github_updates"])
        self._activity_var("act_url_var", settings["api_base_url"])
        self._activity_var("act_code_var", "")
        self._activity_var("act_device_var", settings["device_label"])
        self._activity_var("act_status_var", activity_status_text(settings))
        return settings

    def _read_activity_vars(self):
        settings = core.activity_settings(self.state)
        if hasattr(self, "act_connect_var"):
            settings["connect_activity"] = bool(self.act_connect_var.get())
            settings["send_screenshots"] = bool(self.act_screenshots_var.get())
            settings["auto_send_runs"] = bool(self.act_auto_send_var.get())
            settings["check_github_updates"] = bool(self.act_github_updates_var.get())
            settings["api_base_url"] = self.act_url_var.get().strip()
            settings["device_label"] = self.act_device_var.get().strip() or "Luna Desktop"
        self.state["activity_settings"] = settings
        return settings

    def _refresh_activity_status(self):
        var = getattr(self, "act_status_var", None)
        if var is not None:
            var.set(activity_status_text(core.activity_settings(self.state)))

    def set_activity_setting(self, key, value):
        settings = self._read_activity_vars() if hasattr(self, "act_connect_var") else core.activity_settings(self.state)
        settings[key] = bool(value)
        self.state["activity_settings"] = settings
        self.save()
        self._refresh_activity_status()
        if key == "check_github_updates" and value:
            self.maybe_check_app_update()

    def link_activity_clicked(self):
        return self._link_activity_with_code(
            self.act_code_var.get().strip() if hasattr(self, "act_code_var") else "",
            confirm=self.show_transparency_dialog)

    def _link_activity_with_code(self, code, *, confirm=None, opener=None):
        settings = self._read_activity_vars()
        if not settings.get("connect_activity"):
            message = "Turn on 'Connect Luna to actiVIty' first. With it OFF, Luna makes no network requests."
            self._activity_note(message)
            return None
        if not str(code or "").strip():
            self._activity_note("Paste a one-time pairing code from Discord first.")
            return None
        if confirm is not None and not confirm():
            self._activity_note("Link cancelled. Nothing was sent to actiVIty.")
            return None
        try:
            payload = core.link_activity(self.state, str(code).strip(), transparency_accepted=True, opener=opener)
        except Exception as error:
            self._activity_note(f"Link failed: {error}")
            return None
        self.save()
        self._refresh_activity_status()
        self._activity_note(f"Linked ({settings.get('paired_discord_id', '')}).")
        return payload

    def _activity_note(self, message):
        var = getattr(self, "act_status_var", None)
        if var is not None:
            var.set(message)
        status = self.__dict__.get("status")
        if status is not None:
            try:
                status.set(message)
            except Exception:
                pass

    def unlink_activity_clicked(self, *, opener=None):
        self._read_activity_vars()
        result = core.unlink_activity(self.state, opener=opener)
        self.save()
        if hasattr(self, "act_code_var"):
            self.act_code_var.set("")
        self._refresh_activity_status()
        self._activity_note("Unlinked. Discord claims and manual kit runs are unaffected.")
        return result

    def show_transparency_dialog(self):
        dialog = tk.Toplevel(self, bg=self.palette.panel, padx=20, pady=16)
        dialog.title("Link Luna to actiVIty — transparency")
        dialog.transient(self)
        dialog.geometry("680x560")
        self.label(dialog, "What Luna sends (only after you link)", 13, self.palette.text, True).pack(anchor="w")
        body = tk.Text(dialog, wrap="word", height=22, bg=self.palette.field, fg=self.palette.text,
                       font=self.font(10), padx=10, pady=8, relief="flat")
        body.insert("1.0", transparency_screen_text())
        body.configure(state="disabled")
        body.pack(fill="both", expand=True, pady=(8, 10))
        answer = tk.BooleanVar(value=False)
        row = tk.Frame(dialog, bg=self.palette.panel)
        row.pack(fill="x")
        self.button(row, "Cancel", dialog.destroy).pack(side="left")
        def accept():
            answer.set(True)
            dialog.destroy()
        self.button(row, "Accept and link", accept, True).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self.wait_window(dialog)
        return bool(answer.get())

    def activity_connection_panel(self):
        panel = self.card(self.body, "actiVIty Connection")
        panel.pack(fill="x", pady=(0, 10))
        settings = self._sync_activity_vars()
        self.label(panel, "Linking is opt-in. Everything defaults OFF: with Connect OFF, Luna makes zero "
                          "requests to actiVIty or GitHub.", 9, self.palette.muted).pack(anchor="w", pady=(0, 6))
        toggles = (
            ("act_connect_var", "connect_activity", "Connect Luna to actiVIty (master switch)"),
            ("act_screenshots_var", "send_screenshots", "Send screenshots with results"),
            ("act_auto_send_var", "auto_send_runs", "Auto-send finished runs (retry only inside this opt-in)"),
            ("act_github_updates_var", "check_github_updates", "Check Luna for updates on GitHub"),
        )
        for var_name, key, caption in toggles:
            var = getattr(self, var_name)
            ttk.Checkbutton(panel, text=caption, variable=var,
                            command=lambda k=key, v=var: self.safely(lambda: self.set_activity_setting(k, v.get()))
                            ).pack(anchor="w", pady=(0, 3))
        for caption, var_name in (("Server API URL", "act_url_var"), ("Device label", "act_device_var"),
                                  ("One-time pairing code (from Discord, valid 10 minutes)", "act_code_var")):
            row = tk.Frame(panel, bg=self.palette.panel)
            row.pack(fill="x", pady=(4, 0))
            self.label(row, caption, 9, self.palette.muted, True).pack(side="left", padx=(0, 8))
            tk.Entry(row, textvariable=getattr(self, var_name), width=44, bg=self.palette.field,
                     fg=self.palette.text, insertbackground=self.palette.text, relief="flat").pack(side="left", fill="x", expand=True)
        actions = tk.Frame(panel, bg=self.palette.panel)
        actions.pack(fill="x", pady=(8, 0))
        self.button(actions, "Link to actiVIty", self.link_activity_clicked, True).pack(side="left")
        self.button(actions, "Unlink", self.unlink_activity_clicked).pack(side="left", padx=7)
        tk.Label(actions, textvariable=self.act_status_var, bg=self.palette.panel,
                 fg=self.palette.text, anchor="w").pack(side="left", padx=10)
        self.label(panel, "Open schema: docs/TELEMETRY-SCHEMA.md and scrub rules: scrub.py (bundled with Studio).",
                   9, self.palette.muted).pack(anchor="w", pady=(6, 0))
        return panel

    def settings(self, editor_view=None):
        panel = self.card(self.body, "Output and tools", engraved=not self.macabre)
        panel.pack(fill="x", pady=(0, 10))
        field_width = 23 if self.roomy else 21
        self.config_root = self.kit
        if self.fairbench:
            self.config_root = core.fairbench_project_root(self.project) or self.kit
            files = {"FairBench Series S profile": "config/series_s.json",
                     "FairBench Series X profile": "config/series_x.json",
                     "FairBench runner": "run_fairbench.ps1", "FairBench README": "README.md"}
            files = {label: name for label, name in files.items() if (self.config_root / name).is_file()}
            if not files:
                raise ValueError("FairBench Kit folder was not found. Place fairbench-kit beside Studio or import it.")
        elif self.activity:
            self.field(panel, "PresentMon executable", "presentmon", "exe", label_width=field_width,
                       stacked=self.macabre)
            files = {"Queue": "queue.txt", "Controller bindings": "builds/bindings.ini",
                     "Series S profile": "fair/profiles/series-s.ini", "Series X profile": "fair/profiles/series-x.ini",
                     "Series S expectations": "fair/profiles/series-s.expect", "Series X expectations": "fair/profiles/series-x.expect",
                     "Shortcut policy": "fair/switches.json", "Detection rules": "fair/cuts.json",
                     "Benchmark runner": "scripts/run_bench.ps1"}
            files = {label: name for label, name in files.items() if (self.kit / name).is_file()}
        else:
            files = {"Custom kit settings": "benchkit.json"}
        self.field(panel, "ZIP output folder", "zip_output", "folder", label_width=field_width,
                   stacked=self.macabre)
        self.label(panel, "Leave blank to use the kit default. A custom location gets one folder per session.",
                   9, self.palette.muted).pack(anchor="w", pady=(3, 5))
        output_actions = tk.Frame(panel, bg=self.palette.panel)
        output_actions.pack(fill="x", pady=(0, 6))
        self.button(output_actions, "Open ZIP folder", self.open_zip_folder).pack(side="left")
        self.button(output_actions, "Open run logs", self.open_run_logs).pack(side="left", padx=7)
        if self.activity:
            self.button(output_actions, "Copy current ZIPs", self.copy_current_zips).pack(side="left", padx=7)
        save_bar = output_actions
        if self.macabre:
            save_bar = tk.Frame(panel, bg=self.palette.panel)
            save_bar.pack(fill="x", pady=(0, 3))
        self.button(save_bar, "Save project", self.save_notice, action_style="Action").pack(
            side="left" if self.macabre else "right")
        preferences = self.card(self.body, engraved=not self.macabre)
        preferences.pack(fill="x", pady=(0, 10))
        preference_header = tk.Frame(preferences, bg=self.palette.panel)
        preference_header.pack(fill="x", pady=(0, 5))
        preference_title = self.label(preference_header, "Studio preferences", 13, self.palette.text, True)
        preference_title.configure(font=self.heading_font(13))
        preference_title.pack(side="left")
        if not self.macabre:
            self.button(preference_header, "Check for updates", lambda: self.check_app_update(manual=True)).pack(side="right")
        preference_row = tk.Frame(preferences, bg=self.palette.panel)
        preference_row.pack(fill="x")
        packing = {"anchor": "w", "pady": (0, 3)} if self.macabre else {"side": "left"}
        auto_upd = tk.BooleanVar(self, value=self.auto_update)
        ttk.Checkbutton(preference_row, text="Automatic updates", variable=auto_upd,
                        command=lambda: self.safely(lambda: self.set_auto_update(auto_upd.get()))).pack(**packing)
        pre = tk.BooleanVar(self, value=(self.update_channel == "prerelease"))
        ttk.Checkbutton(preference_row, text="Include prereleases", variable=pre,
                        command=lambda: self.safely(lambda: self.set_update_channel("prerelease" if pre.get() else "stable"))).pack(
                            padx=0 if self.macabre else 12, **packing)
        motion = tk.BooleanVar(self, value=self.animate_launcher)
        ttk.Checkbutton(preference_row, text="Animate launcher", variable=motion,
                        command=lambda: self.safely(lambda: self.set_launcher_motion(motion.get()))).pack(**packing)
        if self.macabre:
            self.button(preference_row, "Check for updates", lambda: self.check_app_update(manual=True)).pack(
                anchor="w", pady=(5, 0))
        self.activity_connection_panel()
        box = self.card(self.body, engraved=not self.macabre)
        box.pack(fill="both", expand=True)
        files_bar = tk.Frame(box, bg=self.palette.panel)
        files_bar.pack(fill="x", pady=(0, 8))
        files_title = self.label(files_bar, "Kit file", 10, self.palette.muted, True)
        if self.macabre:
            files_title.configure(font=self.heading_font(13), fg=self.palette.text)
        files_title.pack(side="left", padx=(0, 8))
        self.kit_file = picker = ttk.Combobox(files_bar, values=list(files), state="readonly", width=28)
        picker.current(0)
        picker.pack(side="left", fill="none" if self.macabre else "x", expand=not self.macabre)
        self.kit_editor = editor = tk.Text(
            box, bg=self.palette.side, fg=self.palette.text, insertbackground=self.palette.text, relief="flat",
            undo=False, wrap="word" if self.macabre else "none", height=12 if self.macabre else 24,
            font=self.font(11, family="Consolas")[:2],
            padx=10, pady=8, highlightthickness=1 if self.macabre else 0, highlightbackground=self.palette.line)
        self._editor_history_reset(editor)
        editor.bind("<<Modified>>", lambda _: self._editor_modified(editor))
        editor.bind("<Control-z>", lambda _: self._editor_undo(editor))
        editor.bind("<Control-y>", lambda _: self._editor_redo(editor))
        editor.bind("<Control-Shift-Z>", lambda _: self._editor_redo(editor))
        def load():
            editor.delete("1.0", "end")
            editor.insert("1.0", core.read_text(self.config_root / files[picker.get()]))
            editor.edit_reset()
            self._editor_history_reset(editor)
        def save_file():
            self.available()
            filename = files[picker.get()]
            contents = editor.get("1.0", "end-1c")
            if filename.endswith(".json"):
                parsed = json.loads(contents)
                if filename == "benchkit.json" and (not isinstance(parsed, dict) or parsed.get("version") != 1):
                    raise ValueError("A custom kit must declare version 1.")
            core.atomic_text(self.config_root / filename, contents, "utf-8-sig" if filename.endswith(".ps1") else "utf-8")
            self.save()
            self.status.set(f"Saved {filename}")
        picker.bind("<<ComboboxSelected>>", lambda _: self.safely(load))
        actions = tk.Frame(box, bg=self.palette.panel)
        actions.pack(side="bottom", fill="x", pady=(8, 0))
        self.button(actions, "Save kit settings", save_file, True, action_style="KitSave").pack(side="left")
        self.button(actions, "Open Kit Folder", self.open_kit_folder).pack(side="left", padx=8)
        scroll = ttk.Scrollbar(box, orient="vertical", command=editor.yview)
        scroll.pack(side="right", fill="y")
        editor.configure(yscrollcommand=scroll.set)
        if not self.macabre:
            horizontal = ttk.Scrollbar(box, orient="horizontal", command=editor.xview)
            horizontal.pack(side="bottom", fill="x")
            editor.configure(xscrollcommand=horizontal.set)
        editor.pack(fill="both", expand=True)
        if editor_view is None:
            load()
        else:
            filename, contents, cursor, x, y = editor_view[:5]
            picker.set(filename)
            editor.insert("1.0", contents)
            editor.edit_reset()
            self._editor_history_reset(editor)
            if len(editor_view) > 5 and editor_view[5]:
                self._kit_editor_history["states"] = list(editor_view[5])
                self._kit_editor_history["pos"] = min(max(0, editor_view[6]), len(editor_view[5]) - 1)
            editor.mark_set("insert", cursor)
            editor.update_idletasks()
            editor.xview_moveto(x)
            editor.yview_moveto(y)

    def set_launcher_motion(self, enabled):
        self.animate_launcher = enabled
        self.state["animate_launcher"] = enabled
        self.save()
        self.sync_motion()

    def set_auto_update(self, enabled):
        self.auto_update = enabled
        self.state["auto_update"] = enabled
        self.save()
        if enabled:
            self.maybe_check_app_update()

    def set_update_channel(self, channel):
        self.update_channel = "prerelease" if str(channel).strip().lower() in ("prerelease", "pre-release", "beta", "preview", "all") else "stable"
        self.state["update_channel"] = self.update_channel
        self.save()
        self.app_update_dismissed = False
        if self.auto_update:
            self.maybe_check_app_update()

    def maybe_check_app_update(self):
        self.app_update_timer = None
        if self.auto_update and core.github_updates_enabled(self.state):
            self.check_app_update(manual=False)
            self.app_update_timer = self.after(15 * 60 * 1000, self.maybe_check_app_update)

    def check_app_update(self, manual=False):
        if not core.github_updates_enabled(self.state):
            if manual:
                self.status.set("GitHub update checks are OFF. Enable 'Check Luna for updates on GitHub' "
                                "in the actiVIty Connection section of Settings.")
            return
        if self.app_update_checking or self.app_update_downloading:
            if manual:
                self.status.set("Already checking for app updates")
            return
        if self.app_update_file:
            if manual:
                self.app_update_dismissed = False
                self.render_app_update_banner()
            return
        self.app_update_checking = True
        if manual:
            self.app_update_dismissed = False
            self.status.set("Checking GitHub for app updates…")

        def worker():
            try:
                info = core.check_app_update(channel=getattr(self, "update_channel", "stable"),
                                             github_updates_enabled=core.github_updates_enabled(self.state))
            except Exception as error:
                self.app_update_queue.put(("check_error", manual, str(error)))
            else:
                self.app_update_queue.put(("check_done", manual, info))

        threading.Thread(target=worker, daemon=True).start()

    def start_app_update_download(self, info, auto_prompt=False):
        if not core.github_updates_enabled(self.state):
            self.status.set("GitHub update checks are OFF (check_github_updates=False); download skipped.")
            return
        if self.app_update_downloading:
            return
        if not getattr(sys, "frozen", False):
            self.apply_staged_app_update()
            return
        self.app_update_downloading = True
        self.app_update_progress = f"Downloading v{info['version']}…"
        self.render_app_update_banner()

        def on_progress(done, total):
            pct = f" {int(done * 100 / total)}%" if total else ""
            self.app_update_queue.put(("progress", auto_prompt, f"Downloading v{info['version']}…{pct}"))

        def worker():
            try:
                path = core.download_app_update(info, progress=on_progress,
                                                github_updates_enabled=core.github_updates_enabled(self.state))
            except Exception as error:
                self.app_update_queue.put(("download_error", auto_prompt, str(error)))
            else:
                self.app_update_queue.put(("download_done", auto_prompt, path))

        threading.Thread(target=worker, daemon=True).start()

    def apply_staged_app_update(self):
        if self.job:
            messagebox.showinfo("Update ready", "Wait for the current job or benchmark to finish, then click Install & Restart.", parent=self)
            return
        try:
            self.save()
            core.apply_app_update(self.app_update_file)
        except Exception as error:
            messagebox.showerror("App update failed", str(error), parent=self)
            return
        self.destroy()

    def dismiss_app_update(self):
        self.app_update_dismissed = True
        self.render_app_update_banner()

    def render_app_update_banner(self):
        for child in self.update_banner.winfo_children():
            child.destroy()
        info = self.app_update_info
        if not info or self.app_update_dismissed:
            self.update_banner.pack_forget()
            return
        bar = tk.Frame(self.update_banner, bg=self.palette.select, padx=16, pady=8,
                       highlightbackground=self.palette.accent, highlightthickness=1)
        bar.pack(fill="x", padx=25, pady=(12, 0))
        if self.app_update_downloading:
            text = self.app_update_progress or f"Downloading LUNA Benchmark Studio v{info['version']}…"
        elif self.app_update_file:
            text = f"LUNA Benchmark Studio v{info['version']} is ready (SHA-256 verified)."
        else:
            text = f"Update available: LUNA Benchmark Studio v{info['version']} (current v{core.APP_VERSION})."
        self.label(bar, text, 10, self.palette.text, True).pack(side="left")
        if not self.app_update_downloading:
            self.button(bar, "Dismiss", self.dismiss_app_update).pack(side="right", padx=(6, 0))
            if self.app_update_file or not getattr(sys, "frozen", False):
                self.button(bar, "Install & Restart", self.apply_staged_app_update, primary=True).pack(side="right")
            else:
                self.button(bar, "Update now", lambda: self.start_app_update_download(info, auto_prompt=True), primary=True).pack(side="right")
        self.update_banner.pack(side="top", fill="x", before=self.main)

    def poll_app_update(self):
        for _ in range(32):
            try:
                kind, flag, payload = self.app_update_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "check_done":
                self.app_update_checking = False
                if payload:
                    key = payload.get("sha256") or payload.get("tag") or payload.get("version") or ""
                    if key != self.app_update_prompted_key:
                        self.app_update_dismissed = False
                    self.app_update_info = payload
                    self.render_app_update_banner()
                    should_ask = (flag or key != self.app_update_prompted_key) and not self.job
                    if should_ask:
                        self.app_update_prompted_key = key
                        if messagebox.askyesno(
                            "Update available",
                            f"A new update is available on GitHub: LUNA Benchmark Studio v{payload['version']}.\n\n"
                            "Download and install it now?",
                            parent=self,
                        ):
                            self.start_app_update_download(payload, auto_prompt=True)
                elif flag:
                    self.status.set(f"LUNA Benchmark Studio v{core.APP_VERSION} is up to date")
            elif kind == "check_error":
                self.app_update_checking = False
                if flag:
                    self.status.set("Could not check for app updates")
                    messagebox.showerror("Could not check for app updates", payload, parent=self)
            elif kind == "progress":
                self.app_update_progress = payload
                self.render_app_update_banner()
            elif kind == "download_done":
                self.app_update_downloading = False
                self.app_update_file = payload
                self.render_app_update_banner()
                if not self.job:
                    self.apply_staged_app_update()
            elif kind == "download_error":
                self.app_update_downloading = False
                self.app_update_progress = ""
                self.render_app_update_banner()
                if flag:
                    messagebox.showerror("App update failed", payload, parent=self)

    def choose_kit(self):
        self.available()
        self.save()
        previous = self.project if self.state["projects"] else {}
        game = previous.get("game") or None
        if game and not Path(game).is_file():
            game = None
        dialog = tk.Toplevel(self, bg=self.palette.bg, padx=20, pady=15)
        dialog.title("Add bench kit")
        dialog.transient(self)
        dialog.grab_set()
        dialog.cover = self.art.photo("cover", (124, 170))
        tk.Label(dialog, image=dialog.cover, bg=self.palette.bg, bd=0).pack(side="left", padx=(0, 18))
        content = tk.Frame(dialog, bg=self.palette.bg)
        content.pack(side="left", fill="both", expand=True)
        self.label(content, "Add a bench kit", 18, self.palette.text, True).pack(anchor="w", pady=(11, 9))
        help_text = ("Import a kit or create a custom project. Studio will reuse your configured game and build paths."
                     if game else "Import a kit or create a custom project. Set your game and build paths on Home.")
        self.label(content, help_text, color=self.palette.muted).pack(anchor="w", pady=(0, 14))
        row = tk.Frame(content, bg=self.palette.bg)
        row.pack(fill="x")
        def finish(path):
            if path:
                p = Path(path)
                project = core.import_kit(
                    path, p.parent.name if p.name == "benchkit.json" else p.stem, game_exe=game)
                self.install_project(project)
                if game:
                    self.status.set(f"Kit extracted beside game exe · {project['root']}")
                dialog.destroy()
        def create():
            name = simpledialog.askstring("New bench kit", "Kit name", parent=dialog)
            if not name or not name.strip():
                return
            self.install_project(core.create_custom_kit(name.strip(), game_exe=game))
            dialog.destroy()

        self.button(row, "Import file", lambda: finish(filedialog.askopenfilename(
            parent=dialog, filetypes=[("Kit ZIP or manifest", "*.zip *.json")]))).pack(side="left")
        self.button(row, "Import folder", lambda: finish(filedialog.askdirectory(parent=dialog))).pack(side="left", padx=7)
        self.button(row, "Create custom kit", create, True).pack(side="left")

    def install_project(self, project):
        self.save()
        if self.state["projects"]:
            core.inherit_kit_paths(project, self.project)
        self.fields.clear()
        self.field_values.clear()
        self.state["projects"].append(project)
        self.state["active"] = len(self.state["projects"]) - 1
        self.update_projects()
        self.show("Workspace")

    def available(self):
        if self.job:
            raise ValueError("Wait for the current build or benchmark to finish.")

    def confirm_run_integrity(self, slugs=None):
        checks = core.verify_project_shas(self.project, slugs=slugs)
        issues = [c for c in checks if c["status"] in ("mismatch", "modified")]
        if not issues:
            return True
        preview = "\n".join(f"• {c['name']}: {c['detail']}" for c in issues[:8])
        if len(issues) > 8:
            preview += f"\n…and {len(issues) - 8} more."
        return messagebox.askyesno(
            "SHA-256 mismatch detected",
            f"The following files failed SHA-256 verification:\n\n{preview}\n\n"
            "Continue running the benchmark anyway?",
            parent=self,
        )

    def _single_run_queue_item(self):
        items = core.project_run_queue(self.project)
        if not items:
            return None
        selected = self.queue_selected_ids() if hasattr(self, "queue_tree") else []
        if selected:
            selected_item = next((item for item in items if item.get("id") == selected[0]), None)
            if selected_item:
                return selected_item
        only = self.project.get("only")
        if only:
            match = next((item for item in items if item.get("slug") == only and not item.get("paused")), None)
            if match:
                return match
        kit = core.project_test_kit(self.project)
        candidates = [item for item in core.runnable_queue_items(self.project) if item.get("test_kit") == kit]
        if candidates:
            return candidates[0]
        candidates = core.runnable_queue_items(self.project)
        return candidates[0] if candidates else None

    def start_fairbench_for_item(self, item, fresh=False):
        if not core.fairbench_available(self.project):
            raise ValueError("FairBench Kit was not found. Place fairbench-kit beside Studio or set LUNA_FAIRBENCH_KIT.")
        self.save()
        run_info = core.start_fairbench_run(
            self.project, item,
            elevated=bool(self.elevate.get()) if hasattr(self, "elevate") else bool(self.project.get("elevated", True)))
        self.fairbench_run = run_info
        self.fairbench_project_index = self.state["active"]
        self.job = (run_info["proc"], "FairBench", self.kit)
        self.start_disk_guard(self.project.get("root"), run_info["root"], self.project.get("cache_dir"),
                              self.project.get("build_dir"))
        self.status.set(f"FairBench running · {item.get('name') or item.get('slug')} ({item.get('profile')})")
        self.sync_motion()

    def start_queue_runner(self, selected_ids=None):
        self.available()
        self.save()
        selected = list(selected_ids) if selected_ids is not None else None
        items = core.runnable_queue_items(self.project, selected)
        if not items:
            raise ValueError("No unpaused run queue items are available. Add builds to the Run Queue first.")
        for item in items:
            item["status"] = "queued"
            item["last_result"] = ""
        self.queue_active = True
        self.queue_selection_ids = selected
        self.status.set(f"Run queue started · {len(items)} item(s)")
        self.save()
        self.render_queue_panel()
        self.advance_queue()

    def advance_queue(self):
        if not self.queue_active:
            return
        items = core.project_run_queue(self.project)
        allowed = set(self.queue_selection_ids) if self.queue_selection_ids is not None else None
        nxt = next((item for item in items if not item.get("paused") and item.get("status") == "queued"
                    and (allowed is None or item["id"] in allowed)), None)
        if not nxt:
            self.queue_active = False
            self.active_queue_item_id = ""
            self.status.set("Run queue finished")
            self.render_queue_panel()
            return
        nxt["status"] = "running"
        self.active_queue_item_id = nxt["id"]
        self.fairbench_project_index = self.state["active"]
        self.save()
        self.render_queue_panel()
        try:
            self.start_queue_item(nxt)
        except Exception as error:
            nxt["status"] = "error"
            nxt["last_result"] = str(error)
            self.active_queue_item_id = ""
            self.save()
            self.render_queue_panel()
            self.status.set(f"Queue item failed · {error}")
            self.advance_queue()

    def start_queue_item(self, item):
        if core.normalize_test_kit(item.get("test_kit")) == "fairbench":
            self.start_fairbench_for_item(item, False)
            return
        self.project["only"] = item.get("slug", "")
        self.save()
        if self.activity:
            root, code, only = core.prepare_activity_run(self.project, False)
            slugs = [only] if only else core.queue(root)
            if not self.confirm_run_integrity(slugs):
                raise ValueError("Run cancelled at SHA-256 verification.")
            destination = core.check_zip_output(self.project)
            self.job = (core.start_activity(root, code, only, self.elevate.get(), False), "Benchmark", root)
            self.start_disk_guard(root, self.project.get("build_dir"))
            self.activity_zip_project = dict(self.project) if destination else None
            self.status.set(f"Benchmark starting · {item.get('name') or item.get('slug')}")
            self.sync_motion()
        else:
            self.custom_job("run")

    def run(self, fresh):
        self.available()
        self.save()
        needs_game = self.activity or self.fairbench
        if not needs_game and not self.project.get("game"):
            _, manifest = core.custom_fields(self.project)
            runs = core.custom_runs(manifest)
            only = self.project.get("only")
            for name, settings in runs.items():
                if only and name != only:
                    continue
                command = core.platform_option(settings, "platform_commands", settings.get("command", ["{game}"]))
                if isinstance(command, list) and any(isinstance(arg, str) and "{game}" in arg for arg in command):
                    needs_game = True
                    break
        if not self.project.get("build_dir") or (needs_game and not self.project.get("game")):
            self.setup_open = True
            self.show("Workspace")
            raise ValueError("Fill in the missing build destination or game executable in Project setup on Home.")
        core.project_test_kit(self.project)
        if core.project_test_kit(self.project) == "fairbench":
            item = self._single_run_queue_item()
            if not item:
                raise ValueError("Add a build to the Run Queue before running the FairBench Kit.")
            item["status"] = "running"
            self.active_queue_item_id = item["id"]
            self.save()
            self.render_queue_panel()
            try:
                self.start_fairbench_for_item(item, fresh)
            except Exception:
                item["status"] = "error"
                self.active_queue_item_id = ""
                self.save()
                self.render_queue_panel()
                raise
            return
        if self.activity:
            if fresh and (self.kit / "results").exists() and not messagebox.askyesno(
                    "Start fresh run", "Archive the current results and start a new run?", parent=self):
                return
            root, code, only = core.prepare_activity_run(self.project, fresh)
            slugs = [only] if only else core.queue(root)
            if not self.confirm_run_integrity(slugs):
                return
            destination = core.check_zip_output(self.project)
            self.job = (core.start_activity(root, code, only, self.elevate.get(), fresh), "Benchmark", root)
            self.start_disk_guard(root, self.project.get("build_dir"))
            self.activity_zip_project = dict(self.project) if destination else None
            self.status.set("Benchmark starting")
            self.sync_motion()
        else:
            if not self.confirm_run_integrity():
                return
            self.custom_job("run")

    def start_disk_guard(self, *roots):
        self.stop_disk_guard()
        limit = self.project.get("disk_guard_gb") or core.RUN_GROWTH_LIMIT_GB
        self.disk_guard = core.RunDiskGuard(roots, growth_limit_gb=limit).start()

    def stop_disk_guard(self):
        # __dict__ only: Tk __getattr__ delegation must never be consulted.
        guard = self.__dict__.pop("disk_guard", None)
        if guard:
            guard.stop()
        return guard

    def enforce_disk_guard(self, proc, kit):
        guard = self.__dict__.get("disk_guard")
        if not guard or not guard.tripped or guard.handled:
            return
        guard.handled = True
        self.status.set("Stopping a runaway run…")
        threading.Thread(target=core.kill_run, args=(proc, guard.roots, kit), daemon=True).start()

    def stop(self):
        if not self.job or not isinstance(self.job[0], subprocess.Popen) or self.job[2] != self.kit:
            raise ValueError("There is no active actiVIty benchmark for this kit.")
        (self.kit / "STOP").touch()
        self.status.set("Stopping after the current run")

    def custom_job(self, operation):
        self.available()
        self.save()
        if operation == "run" and importlib.util.find_spec("psutil") is None:
            install = "Install Collector Support.cmd" if core.WINDOWS else "python3 -m pip install -r requirements-linux.txt"
            raise ValueError(f"Install the collector dependencies with {install}.")
        logs = self.kit / "studio-logs"
        logs.mkdir(exist_ok=True)
        log_path = logs / f"{datetime.now():%Y-%m-%d_%H%M%S_%f}-{operation}.log"
        project = dict(self.project)
        runner = core.bundled_runner(self.state)
        label = "Custom build" if operation == "build" else "Custom benchmark"
        def worker():
            try:
                with log_path.open("wb", buffering=0) as log:
                    core.custom_operation(project, runner, operation, log)
            except Exception as error:
                self.messages.put((False, str(error)))
            else:
                self.messages.put((True, f"{label} finished"))
        thread = threading.Thread(target=worker, daemon=True)
        self.job = (thread, label, self.kit)
        if operation == "build":
            self.build_transfer = BuildTransfer(project["name"], log_path)
            self.refresh_build_transfer()
        self.status.set(f"{label} running")
        self.sync_motion()
        thread.start()

    def finish_fairbench_job(self, code):
        run_info, self.fairbench_run = self.fairbench_run, None
        if not run_info:
            return {"status": "INVALID", "reason": "FairBench run metadata was lost.", "ui_status": "FairBench invalid"}
        result = core.collect_fairbench_result(run_info, code)
        index = getattr(self, "fairbench_project_index", self.state.get("active", 0))
        projects = self.state.get("projects", [])
        project = projects[index] if 0 <= index < len(projects) else self.project
        if result.get("status") == "COMPLETED":
            try:
                result["imported_zip"] = core.pull_fairbench_result(project, result)
                result["ui_status"] = "FairBench finished"
                self.show_benchmark_done(Path(run_info["root"]), "FairBench finished")
            except Exception as error:
                result.update(status="INVALID", reason=str(error), ui_status="FairBench result pull failed")
        if result.get("status") != "COMPLETED":
            self.last_failed_run = result.get("failed_run_dir", "")
            self.show_fairbench_failed(result)
            result["ui_status"] = ("FairBench cancelled" if result.get("status") == "CANCELLED" else "FairBench invalid")
        self._save_fairbench_draft(result, run_info, project)
        project["fairbench_last"] = {key: result.get(key, "") for key in
                                     ("status", "zip_path", "failed_run_dir", "reason", "log", "ui_status")}
        core.write_json(core.DATA / "projects.json", self.state)
        return result

    def _save_fairbench_draft(self, result, run_info, project):
        """Save the finished run as a local scrubbed draft (sends only under auto-send opt-in)."""
        try:
            source = result.get("imported_zip") or result.get("zip_path") or result.get("failed_run_dir")
            if not source or not Path(source).exists():
                return None
            settings = core.activity_settings(self.state)
            crashed = result.get("status") != "COMPLETED"
            profile = str((run_info or {}).get("profile") or "")
            console = "X" if profile.endswith("x") else "S" if profile.endswith("s") else ""
            run_code = str(project.get("code") or "")
            claimed = None
            if run_code:
                claimed = next((a for a in getattr(self, "claimed_assignments", [])
                                if a.get("run_code") == run_code), None)
            seed = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(source).stem).strip("-._") or "run"
            draft = core.build_scrubbed_draft(
                source, run_code=run_code, console=console,
                claimed_console=(claimed or {}).get("console") if claimed else None,
                expires_at=(claimed or {}).get("expires_at") if claimed else None,
                crashed=crashed, settings=settings, draft_id=f"fairbench-{seed}")
            result["scrubbed_draft_id"] = draft["draft_id"]
            if settings.get("connect_activity") and settings.get("auto_send_runs"):
                core.send_draft(draft, self.state)
            return draft
        except Exception as error:
            try:
                self.status.set(f"Scrubbed draft was not created: {error}")
            except Exception:
                pass
            return None

    def show_fairbench_failed(self, result):
        dialog = tk.Toplevel(self, bg=self.palette.panel, padx=20, pady=16)
        dialog.title(f"FairBench {result.get('status', 'INVALID').lower()}")
        dialog.transient(self)
        self.label(dialog, f"FairBench run {result.get('status', 'INVALID')} — no broken ZIP was uploaded",
                   13, self.palette.danger, True).pack(anchor="w")
        self.label(dialog, str(result.get("reason") or "The run did not complete cleanly."),
                   10, self.palette.muted).pack(anchor="w", pady=(8, 4))
        failed = result.get("failed_run_dir", "")
        if failed:
            self.label(dialog, f"Local audit logs: {failed}", 9, self.palette.text).pack(anchor="w")
        log_path = result.get("log", "")
        if log_path:
            self.label(dialog, f"Runner log: {log_path}", 9, self.palette.muted).pack(anchor="w", pady=(3, 0))
        row = tk.Frame(dialog, bg=self.palette.panel)
        row.pack(fill="x", pady=(14, 0))
        def open_failed():
            target = Path(failed) if failed else Path(log_path).parent
            if target.exists():
                core.open_path(target)
        def open_logs_dialog():
            dialog.destroy()
            self.safely(self.show_failed_runs_dialog)
        self.button(row, "Open failed run logs", open_failed, True).pack(side="left")
        self.button(row, "All failed runs", open_logs_dialog).pack(side="left", padx=(6, 0))
        if log_path and Path(log_path).is_file():
            self.button(row, "Open runner log", lambda: self.open_log_file(Path(log_path))).pack(side="left", padx=(6, 0))
        self.button(row, "Close", dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def poll(self):
        self.poll_timer = None
        try:
            self.poll_gpu_hang()
            self.poll_tdr_reset()
            self.poll_updates()
            self.poll_activity_catalog()
            self.poll_visibility()
            self.poll_latest_refs()
            self.poll_app_update()
            if not self.job:
                return
            proc, label, kit = self.job
            self.refresh_build_transfer()
            build_action = bool(self.build_job)
            completed_build_slug = self.build_job if build_action else ""
            job_success = True
            resume_queue = False
            if isinstance(proc, subprocess.Popen):
                self.enforce_disk_guard(proc, kit)
                code = proc.poll()
                if code is None:
                    return
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
                guard = self.stop_disk_guard()
                if label == "FairBench":
                    result = self.finish_fairbench_job(code)
                    job_success = result.get("status") == "COMPLETED"
                    status = result.get("ui_status") or f"FairBench {result.get('status', '').lower()}"
                elif code:
                    status = f"{label} exited with code {code}"
                    job_success = False
                else:
                    stopped = (kit / "STOP").exists()
                    status = "Benchmark stopped" if stopped else "Benchmark finished"
                    job_success = not stopped
                if guard and guard.tripped:
                    status, job_success = guard.tripped, False
                    messagebox.showerror("Run stopped", guard.tripped, parent=self)
                if label == "Benchmark":
                    try:
                        core.finish_run_marker()
                    except Exception:
                        pass
                    self.show_benchmark_done(kit, status)
                export_project, self.activity_zip_project = self.activity_zip_project, None
                if export_project and not code:
                    self.start_zip_copy(export_project, status)
                    if status == "Benchmark finished" and kit == self.kit and self.page in ("Workspace", "Results"):
                        self.show("Results")
                    return
            else:
                try:
                    success, status = self.messages.get_nowait()
                except queue.Empty:
                    if build_action and self.page == "Builds" and self.kit == kit:
                        lines = self.log_excerpt(self.build_log).splitlines()
                        self.build_status.configure(text=(lines[-1][:100] if lines else label))
                    return
                job_success = bool(success)
                if not success:
                    if isinstance(status, BuildFailure):
                        self.last_failed_build_log = (kit, status.log)
                        self.show_build_failure(label, status)
                    else:
                        detail = "\n".join(status.splitlines()[-12:])
                        messagebox.showerror(label, detail, parent=self)
                    status = label + " failed"
            self.job = None
            self.build_job = ""
            self.build_transfer = None
            self.refresh_build_transfer()
            self.batch_cancel = None
            if self.queue_visible_btn and self.queue_visible_btn.winfo_exists():
                self.queue_visible_btn.configure(text="Queue visible")
            if self.active_queue_item_id:
                items = core.project_run_queue(self.project)
                item = next((it for it in items if it.get("id") == self.active_queue_item_id), None)
                if item:
                    item["status"] = "done" if job_success else ("cancelled" if "cancelled" in status.lower() else "error")
                    item["last_result"] = status
                self.active_queue_item_id = ""
                resume_queue = self.queue_active and job_success
                if not job_success:
                    self.queue_active = False
                self.save()
                self.render_queue_panel()
            self.status.set(status)
            success = job_success
            if kit == self.kit:
                if self.page == "Builds" and self.activity:
                    if build_action and success and completed_build_slug:
                        self.after_build_installed(completed_build_slug)
                    self.render_build_rows()
                    if build_action and success:
                        self.scan_updates()
                elif self.page == "Workspace" and label in {"Benchmark", "Custom benchmark", "FairBench"} and status.endswith("finished"):
                    self.show("Results")
                elif self.page in {"Builds", "Results", "Workspace"}:
                    self.show(self.page)
            if resume_queue:
                self.advance_queue()
            elif not self.queue_active and self.active_queue_item_id == "" and self.queue_tree is not None:
                self.render_queue_panel()
        finally:
            self.sync_motion()
            self.poll_timer = self.after(350, self.poll)

    def open_zip_folder(self):
        self.save()
        folder = core.zip_output_folder(self.project)
        if folder:
            folder.mkdir(parents=True, exist_ok=True)
        elif self.activity:
            folder = self.kit / "zips"
        else:
            work = core.validate_paths(self.project, game_required=False, check_game=False)
            folder = work / "benchmark-results" / self.kit.name
        if not folder.is_dir():
            raise ValueError("The kit has not produced any ZIPs yet.")
        core.open_path(folder)

    def open_run_logs(self):
        target = self.kit / "studio-logs"
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        core.open_path(target if target.is_dir() else self.kit)

    def copy_current_zips(self):
        self.available()
        self.save()
        if not core.zip_output_folder(self.project):
            raise ValueError("Choose a custom ZIP output folder first.")
        self.start_zip_copy(dict(self.project))

    def show_benchmark_done(self, kit, status):
        try:
            files = core.recent_result_zips(kit)
            folder = Path(kit) / "zips"
            dialog = tk.Toplevel(self, bg=self.palette.panel, padx=20, pady=16)
            dialog.title("Benchmark finished")
            dialog.transient(self)
            dialog.grab_set()
            self.label(dialog, status, 12, self.palette.text, True).pack(anchor="w")
            if files:
                self.label(dialog, "Files created:", 10, self.palette.muted, True).pack(anchor="w", pady=(10, 2))
                for f in files:
                    self.label(dialog, f"{f['name']}  ({f['size'] / 1048576:.1f} MiB)", 11, self.palette.text).pack(anchor="w")
            else:
                self.label(dialog, "No ZIP results were produced - check run logs.", 11, self.palette.warning, True).pack(anchor="w", pady=(10, 0))
            row = tk.Frame(dialog, bg=self.palette.panel)
            row.pack(fill="x", pady=(14, 0))

            def open_folder():
                try:
                    core.open_path(folder)
                except Exception:
                    pass

            def show_results():
                dialog.destroy()
                self.show("Results")

            self.button(row, "Open folder", open_folder, primary=True).pack(side="left")
            self.button(row, "Show results", show_results).pack(side="left", padx=(8, 0))
            self.button(row, "Close", dialog.destroy).pack(side="right")
            dialog.lift()
        except tk.TclError:
            pass

    def start_zip_copy(self, project, benchmark_status=""):
        def worker():
            try:
                count = core.export_activity_zips(project)
            except (OSError, ValueError) as error:
                self.messages.put((False, str(error)))
            else:
                status = f"Copied {count} benchmark ZIPs" if count else "No completed ZIPs to copy"
                self.messages.put((True, f"{benchmark_status} · {status}" if benchmark_status else status))
        thread = threading.Thread(target=worker, daemon=True)
        self.job = (thread, "ZIP export", Path(project["root"]))
        self.status.set("Copying benchmark ZIPs")
        thread.start()

    def open_build_folder(self):
        self.save()
        path = Path(self.project["build_dir"])
        if not path.is_absolute() or not path.is_dir():
            raise ValueError("Choose an existing build destination first.")
        core.open_path(path)

    def open_log(self):
        if self.last_failed_build_log and self.last_failed_build_log[0] == self.kit:
            saved_log = self.last_failed_build_log[1]
            if saved_log.is_file():
                self.open_log_file(saved_log)
                return
        paths = list((self.kit / "studio-logs").glob("*.log"))
        if self.activity:
            paths.extend((self.kit / "results").glob("*.log"))
            if self.project["build_dir"]:
                paths.extend(path for path in (Path(self.project["build_dir"]) / "logs").glob("*.log*")
                             if path.is_file() and path.stat().st_size)
        if not paths:
            raise ValueError("No build or benchmark logs were found.")
        self.open_log_file(max(paths, key=lambda p: p.stat().st_mtime))

    @staticmethod
    def open_log_file(path):
        if not core.WINDOWS:
            core.open_path(path)
            return
        viewer = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "notepad.exe"
        subprocess.Popen([str(viewer), str(path)], creationflags=core.HIDDEN)

    def show_build_failure(self, label, failure):
        dialog = tk.Toplevel(self, bg=self.palette.panel, padx=21, pady=17)
        dialog.title(f"{label} failed")
        dialog.transient(self)
        dialog.grab_set()
        self.label(dialog, "Build could not be completed", 16, self.palette.text, True).pack(anchor="w", pady=(0, 8))
        detail = self.label(dialog, failure.summary, color=self.palette.muted)
        detail.configure(wraplength=480)
        detail.pack(anchor="w")
        actions = tk.Frame(dialog, bg=self.palette.panel)
        actions.pack(fill="x", pady=(14, 0))
        if failure.log.is_file():
            self.button(actions, "Open full log", lambda: self.open_log_file(failure.log), True).pack(side="left")
        self.button(actions, "Close", dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        self.wait_window(dialog)

    def scrubbed_drafts_panel(self):
        panel = self.card(self.body, "Scrubbed drafts")
        panel.pack(fill="x", pady=(10, 0))
        try:
            if self.fairbench:
                core.ensure_crash_drafts(self.project, settings=core.activity_settings(self.state))
            drafts = core.list_drafts()
        except Exception as error:
            drafts = []
            self.label(panel, f"Could not load drafts: {error}", 9, self.palette.danger).pack(anchor="w")
        self.label(panel, "Drafts are scrubbed on this device first. Preview every file before sending. "
                          "Expired unsent drafts are dead unless a Lead accepts a late override in Discord.",
                   9, self.palette.muted).pack(anchor="w", pady=(0, 4))
        header = tk.Frame(panel, bg=self.palette.panel)
        header.pack(fill="x")
        self.button(header, "Batch Send Pending", self.batch_send_drafts_clicked, True).pack(side="right")
        self.button(header, "Refresh drafts", lambda: self.show("Results")).pack(side="right", padx=7)
        if not drafts:
            self.label(panel, "No scrubbed drafts yet. Finished runs and failed-run crash evidence land here.",
                       9, self.palette.muted).pack(anchor="w", pady=(4, 0))
        for draft in drafts[:20]:
            row = tk.Frame(panel, bg=self.palette.panel)
            row.pack(fill="x", pady=(4, 0))
            expiry = core.claim_countdown_text(draft) if draft.get("expires_at") else "no claim expiry"
            self.label(row, f"{draft.get('draft_id', '')} · {draft.get('run_code') or 'no run code'} · "
                            f"console {draft.get('claimed_console') or draft.get('console') or '—'} · "
                            f"{draft.get('status', 'pending')} · {core.draft_replacement_summary(draft)} · "
                            f"send-by: {expiry}", 10, self.palette.text).pack(side="left")
            self.button(row, "Preview Scrubbed Files",
                        lambda d=draft: self.safely(lambda: self.preview_scrubbed_draft(d))).pack(side="right")
            self.button(row, "Send Draft",
                        lambda d=draft: self.safely(lambda: self.send_draft_clicked(d)),
                        primary=True).pack(side="right", padx=7)
        sent = core.read_sent_log(limit=5)
        if sent:
            lines = "\n".join(f"{e.get('sent_at', '')} · {e.get('run_code', '')} · "
                              f"{e.get('draft_id', '')} · HTTP {e.get('status', '')}" for e in sent)
            self.label(panel, f"Sent log (latest first):\n{lines}", 9, self.palette.muted).pack(anchor="w", pady=(8, 0))
        else:
            self.label(panel, "Sent log: empty", 9, self.palette.muted).pack(anchor="w", pady=(8, 0))
        return panel

    def preview_scrubbed_draft(self, draft):
        dialog = tk.Toplevel(self, bg=self.palette.panel, padx=20, pady=16)
        dialog.title(f"Scrubbed draft {draft.get('draft_id', '')}")
        dialog.transient(self)
        dialog.geometry("820x620")
        self.label(dialog, f"{draft.get('status', '')} · {core.draft_replacement_summary(draft)} · "
                           f"total replacements: {draft.get('total_replacements', 0)}",
                   11, self.palette.text, True).pack(anchor="w", pady=(0, 8))
        body = tk.Text(dialog, wrap="word", bg=self.palette.field, fg=self.palette.text,
                       font=self.font(10, family="Consolas")[:2], padx=10, pady=8, relief="flat")
        chunks = []
        for name, entry in (draft.get("files") or {}).items():
            chunks.append(f"===== {name} ({entry.get('count', 0)} replacements) =====\n")
            content = entry.get("content")
            chunks.append(content if content is not None else "[binary file kept as-is; no text preview]\n")
            chunks.append("\n")
        if draft.get("stripped_files"):
            chunks.append(f"Stripped (never sent): {', '.join(draft['stripped_files'])}\n")
        body.insert("1.0", "".join(chunks) or "No files in this draft.")
        body.pack(fill="both", expand=True)
        actions = tk.Frame(dialog, bg=self.palette.panel)
        actions.pack(fill="x", pady=(10, 0))
        self.button(actions, "Close", dialog.destroy).pack(side="right")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        return dialog

    def send_draft_clicked(self, draft, *, upload_fn=None, opener=None):
        result = core.send_draft(draft, self.state, upload_fn=upload_fn, opener=opener)
        status = result.get("draft", {}).get("status", "")
        if result.get("quarantined"):
            messagebox.showwarning("Draft quarantined",
                                   f"The server quarantined this draft (PII double-check): "
                                   f"{result.get('pii_hits')}. Fix the draft locally and resend.", parent=self)
        elif result.get("blocked") == "dead_expired":
            messagebox.showwarning("Draft expired", result.get("error", ""), parent=self)
        elif result.get("ok"):
            self.status.set(f"Draft sent ({status}).")
        else:
            self.status.set(f"Send failed: {result.get('error') or result.get('blocked') or 'unknown error'}")
        self.show("Results")
        return result

    def batch_send_drafts_clicked(self, *, upload_fn=None, opener=None):
        result = core.batch_send_pending(self.state, upload_fn=upload_fn, opener=opener)
        self.status.set(f"Batch send: {result['sent']} sent, {result['failed']} failed, "
                        f"{result['skipped']} skipped.")
        self.show("Results")
        return result

    def result_page(self):
        self.records = core.results(self.project)
        if self.records and self.macabre:
            self.macabre_result_summary(self.records[-1])
        elif self.records:
            latest = self.records[-1]
            summary = self.card(self.body, latest["label"])
            summary.pack(fill="x", pady=(0, 12))
            metrics_row = tk.Frame(summary, bg=self.palette.panel)
            metrics_row.pack(fill="x")
            for index, (key, label, unit) in enumerate((
                    ("capture", "Average FPS · capture", " FPS"), ("game", "Average FPS · game", " FPS"),
                    ("p99", "P99 frame time", " ms"), ("ram", "Peak process memory", " MiB"))):
                metrics_row.grid_columnconfigure(index, weight=1, uniform="results")
                cell = tk.Frame(metrics_row, bg=self.palette.panel)
                cell.grid(row=0, column=index, sticky="w", padx=(0, 12))
                value = latest[key]
                self.label(cell, f"{value:g}{unit}" if value is not None else "—", 18, self.palette.accent, True).pack(anchor="w")
                self.label(cell, label, 9, self.palette.muted).pack(anchor="w")
            if any(key in latest for key in ("watched_pid", "last_title")):
                proc = latest.get("watched_proc") or "unknown"
                self.label(summary, f"Watched pid {latest.get('watched_pid', '—')} ({proc}) — {latest.get('last_title', '')}",
                           9, self.palette.muted).pack(anchor="w", pady=(4, 0))
        gates_card = self.card(self.body, "FairBench gates")
        gates_card.pack(fill="x", pady=(0, 10))
        gate_row = tk.Frame(gates_card, bg=self.palette.panel)
        gate_row.pack(fill="x")
        self.gate_labels = {}
        gate_fields = (("gate_overall", "Gate receipt"), ("G1", "G1 Pipelines"), ("G2", "G2 RT Geometry"),
                       ("G3", "G3 Present Sync"), ("G4", "G4 Loops/Mesh"), ("Item5", "Item 5 FG"),
                       ("consoleValuesHeld", "consoleValuesHeld"))
        for index, (key, caption) in enumerate(gate_fields):
            gate_row.grid_columnconfigure(index, weight=1, uniform="gates")
            cell = tk.Frame(gate_row, bg=self.palette.panel)
            cell.grid(row=0, column=index, sticky="w", padx=(0, 8))
            value = self.label(cell, "—", 12, self.palette.muted, True)
            value.pack(anchor="w")
            self.label(cell, caption, 8, self.palette.muted).pack(anchor="w")
            self.gate_labels[key] = value
        screen_card = tk.Frame(self.body, bg="#080A16", padx=12, pady=10,
                               highlightbackground="#00F0FF", highlightthickness=1)
        screen_card.pack(fill="x", pady=(0, 10))
        self.label(screen_card, "FAIRBENCH // CYBERPUNK RESULTS SCREEN", 12, "#00F0FF", True).pack(anchor="w")
        self.results_screen_text = tk.Text(screen_card, height=22, bg="#080A16", fg="#E8F3FF", bd=0,
                                           wrap="word", font=("Consolas", 9), insertbackground="#FF28B4",
                                           highlightthickness=0, selectbackground="#1A2440")
        self.results_screen_text.pack(fill="x", pady=(6, 0))
        self.results_screen_text.tag_configure("title", foreground="#00F0FF", font=("Consolas", 11, "bold"))
        self.results_screen_text.tag_configure("section", foreground="#FF28B4", font=("Consolas", 9, "bold"))
        self.results_screen_text.tag_configure("value", foreground="#E8F3FF", font=("Consolas", 9))
        self.results_screen_text.tag_configure("muted", foreground="#8FA3BE", font=("Consolas", 9))
        self.results_screen_text.tag_configure("pass", foreground="#F0FF4A", font=("Consolas", 9, "bold"))
        self.results_screen_text.tag_configure("fail", foreground="#FF4D6D", font=("Consolas", 9, "bold"))
        self.results_screen_text.tag_configure("hold", foreground="#FFB347", font=("Consolas", 9, "bold"))
        tools = self.card(self.body, engraved=not self.macabre)
        tools.pack(fill="x", pady=(0, 9))
        controls = tk.Frame(tools, bg=self.palette.panel)
        controls.pack(fill="x")
        self.scope = self.filter_control(controls, "All sessions", "scope", 17)
        options = [*core.METRICS, "Game FPS over time", "Process memory over time"]
        self.metric = ttk.Combobox(controls, state="readonly", width=28, values=options)
        self.metric.current(next((i for i, (key, _) in enumerate(core.METRICS.values())
                                  if any(r[key] is not None for r in self.records)), 0))
        self.metric.pack(side="left", padx=(0, 7))
        actions = controls
        if self.roomy or self.macabre:
            actions = tk.Frame(tools, bg=self.palette.panel)
            actions.pack(fill="x", pady=(8, 0))
        self.pass_filter = self.filter_control(actions if self.macabre else controls, "All passes", "pass", 14)
        self.button(actions, "Import ZIP", self.import_result).pack(side="right")
        self.button(actions, "Export CSV", self.export_results).pack(side="right", padx=7)
        self.button(actions, "Failed runs", self.show_failed_runs_dialog).pack(side="right", padx=(0, 7))
        graph = self.card(self.body, engraved=not self.macabre)
        graph.pack(fill="both", expand=True, pady=(0, 10))
        self.chart = tk.Canvas(graph, bg=self.palette.panel, highlightthickness=0, height=232 if self.macabre else 220)
        self.chart.pack(fill="both", expand=True)
        rows = self.card(self.body, "Recorded passes", engraved=not self.macabre)
        rows.pack(fill="x")
        columns = [("Run / pass", 185), ("Session", 110), ("Capture FPS", 79),
                   ("Game FPS", 76), ("P99 ms", 63), ("RAM MiB", 71), ("Status", 103)]
        if self.macabre:
            columns = [("Pass / run", 178), ("Session", 102), ("Capture", 82),
                       ("Game", 69), ("P99 ms", 76), ("RAM MiB", 81), ("Status", 91)]
        self.result_rows = self.tree(rows, columns,
                                     height=4, select="extended")
        for control in (self.scope, self.metric, self.pass_filter):
            control.bind("<<ComboboxSelected>>", self.update_results)
        self.result_rows.bind("<<TreeviewSelect>>", lambda _: self.draw())
        self.chart.bind("<Configure>", lambda _: self.draw())
        self.scrubbed_drafts_panel()
        self.update_results()

    def macabre_result_summary(self, latest):
        background = "#321C18"
        card = self.card(self.body, background=background)
        card.pack(fill="x", pady=(0, 12))
        title = self.label(card, latest["label"], 14, self.palette.text, True)
        title.configure(font=self.heading_font(14))
        title.pack(anchor="w")
        rule = tk.Frame(card, bg=self.palette.line, height=1)
        rule.pack(fill="x", pady=(6, 8))
        run = latest["label"].rsplit(" / ", 1)[0]
        related = [record for record in self.records
                   if record["scope"] == latest["scope"] and record["label"].rsplit(" / ", 1)[0] == run]
        metrics = tk.Frame(card, bg=background)
        metrics.pack(fill="x")
        has_trends = False
        for index, (key, caption, unit) in enumerate((
                ("capture", "Capture avg FPS", " FPS"), ("game", "Game avg FPS", " FPS"),
                ("p99", "P99 frame time", " ms"), ("ram", "Peak process memory", " MiB"))):
            metrics.grid_columnconfigure(index, weight=1, uniform="summary")
            cell = tk.Frame(metrics, bg=background)
            cell.grid(row=0, column=index, sticky="nsew", padx=(0, 8))
            value = latest.get(key)
            self.label(cell, "—" if value is None else f"{value:g}{unit}", 17, self.palette.accent, True).pack(anchor="w")
            self.label(cell, caption, 9, self.palette.muted).pack(anchor="w")
            values = [record[key] for record in related if record.get(key) is not None]
            if len(values) > 1:
                has_trends = True
                spark = tk.Canvas(cell, height=21, bg=background, highlightthickness=0)
                spark.pack(fill="x", pady=(5, 0))
                color = self.palette.chart[0 if index < 2 else 1]
                spark.bind("<Configure>", lambda event, points=values, ink=color:
                           self.draw_pass_trend(event.widget, points, ink))
        if has_trends:
            self.label(card, "Trends across recorded passes", 9, self.palette.muted).pack(anchor="w", pady=(4, 0))
        if any(key in latest for key in ("watched_pid", "last_title")):
            proc = latest.get("watched_proc") or "unknown"
            self.label(card, f"Watched pid {latest.get('watched_pid', '—')} ({proc}) — {latest.get('last_title', '')}",
                       9, self.palette.muted).pack(anchor="w", pady=(4, 0))

    def draw_pass_trend(self, canvas, values, color):
        canvas.delete("all")
        width, height = canvas.winfo_width(), canvas.winfo_height()
        low, high = min(values), max(values)
        if high == low:
            points = [(0, height / 2), (width - 1, height / 2)]
        else:
            points = [(i * (width - 1) / (len(values) - 1), height - 3 - (value - low) * (height - 6) / (high - low))
                      for i, value in enumerate(values)]
        base = [(0, height), *points, (width - 1, height)]
        for x in range(0, width, 18):
            canvas.create_line(x, 0, x, height, fill=self.palette.line, stipple="gray50")
        canvas.create_line(0, height // 2, width, height // 2, fill=self.palette.line, stipple="gray50")
        canvas.create_polygon(*base, fill=blend_color(canvas.cget("bg"), color, .25), outline="")
        canvas.create_line(*points, fill=color, width=1.5)

    def filter_control(self, parent, label, key, width):
        widget = ttk.Combobox(parent, state="readonly", width=width,
                              values=[label, *dict.fromkeys(r[key] for r in self.records)])
        widget.current(0)
        widget.pack(side="left", padx=(0, 7))
        return widget

    def filtered(self, selected=False):
        data = [r for r in self.records if self.scope.get() in ("All sessions", r["scope"])
                and self.pass_filter.get() in ("All passes", r["pass"])]
        rows = self.result_rows.selection() if selected else ()
        return [data[int(i)] for i in rows if int(i) < len(data)] if rows else data

    def update_results(self, _event=None):
        existing = self.result_rows.get_children()
        if existing:
            self.result_rows.delete(*existing)
        for index, row in enumerate(self.filtered()):
            metrics = tuple("—" if row[key] is None else f"{row[key]:g}" for key in ("capture", "game", "p99", "ram"))
            title = row["label"]
            if self.macabre:
                run, _, pass_name = title.rpartition(" / ")
                title = f"{pass_name} · {run.rsplit(' / ', 1)[-1]}" if run else pass_name
            self.result_rows.insert("", "end", iid=str(index), values=(title, row["scope"], *metrics, row["status"]),
                                    tags=("odd" if index % 2 else "even",))
        self.draw()

    def render_gate_summary(self):
        labels = getattr(self, "gate_labels", {})
        if not labels:
            return
        selected = self.filtered(selected=True) if hasattr(self, "result_rows") else []
        record = selected[0] if selected else (self.records[-1] if self.records else None)
        gates = (record or {}).get("gates") or {}
        values = {
            "gate_overall": (record or {}).get("gate_overall") or "—",
            "G1": gates.get("G1") or "—", "G2": gates.get("G2") or "—",
            "G3": gates.get("G3") or "—", "G4": gates.get("G4") or "—",
            "Item5": gates.get("Item5") or "—",
            "consoleValuesHeld": ("true" if (record or {}).get("console_values_held") is True
                                  else "false" if (record or {}).get("console_values_held") is False else "—"),
        }
        colors = {"PASS": self.palette.success, "FAIL": self.palette.danger, "HOLD": self.palette.warning,
                  "true": self.palette.success, "false": self.palette.danger}
        for key, label in labels.items():
            text = str(values.get(key, "—"))
            try:
                label.configure(text=text, fg=colors.get(text, self.palette.muted))
            except tk.TclError:
                pass

        try:
            self.render_results_screen(record)
        except (tk.TclError, KeyError, TypeError, ValueError):
            pass

    def render_results_screen(self, record):
        widget = getattr(self, "results_screen_text", None)
        if widget is None:
            return
        try:
            if not widget.winfo_exists():
                return
        except tk.TclError:
            return
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        screen = ((record or {}).get("fairbench") or {}).get("results_screen") or {}
        if not isinstance(screen, dict) or not screen:
            widget.insert("end", "No FairBench results screen in this result. Run the FairBench Kit to generate results_screen.json / results_screen.png inside the ZIP.\n", "muted")
            widget.configure(state="disabled")
            return
        def line(text, tag="value"):
            widget.insert("end", str(text) + "\n", tag)
        def section(title):
            line("")
            line("// " + title, "section")
        screen_results = screen.get("results") or {}
        line(f"RUN {screen.get('runId', '')}", "title")
        section("RESULTS")
        line(f"Average FPS: {screen_results.get('Average FPS', '—')}    Min FPS: {screen_results.get('Min FPS', '—')}    Max FPS: {screen_results.get('Max FPS', '—')}")
        line(f"1% Low FPS: {screen_results.get('1% Low FPS', '—')}    0.1% Low FPS: {screen_results.get('0.1% Low FPS', '—')}")
        line(f"Time: {screen_results.get('Time', '—')} s    Number of Frames: {screen_results.get('Number of Frames', '—')}")
        for row in screen_results.get("Per-Pass Breakdown") or []:
            if isinstance(row, dict):
                line(f"  {row.get('pass', ''):<16} avg {row.get('avgFps', '—')} FPS | low1 {row.get('low1Fps', '—')} | frames {row.get('frames', '—')} | {row.get('status', '')}", "pass")
        section("SYSTEM SPECIFICATION")
        for key, value in (screen.get("systemSpecification") or {}).items():
            line(f"{key}: {value}")
        section("SETTINGS (PARITY LOCKED)")
        for key, value in (screen.get("settings") or {}).items():
            line(f"{key}: {value}")
        section("FRAME GENERATION / RESOLUTION SCALING")
        for group_key in ("frameGeneration", "resolutionScaling"):
            for key, value in (screen.get(group_key) or {}).items():
                line(f"{key}: {value}")
        section("RAY TRACING")
        for key, value in (screen.get("rayTracing") or {}).items():
            line(f"{key}: {value}")
        section("INTEGRITY GATE STRIP")
        strip = screen.get("integrityGateStrip") or {}
        badges = []
        for key in ("G1", "G2", "G3", "G4", "Item 5", "consoleValuesHeld"):
            val = str(strip.get(key, "—"))
            tag = "pass" if val in ("PASS", "true") else "fail" if val in ("FAIL", "false") else "hold" if val == "HOLD" else "value"
            badges.append((f"{key}={val}", tag))
        for idx, (text, tag) in enumerate(badges):
            widget.insert("end", text + ("    " if idx < len(badges) - 1 else "\n"), tag)
        line(f"fairbench_director.dll SHA-256: {strip.get('fairbench_director.dll SHA-256', '—')}", "muted")
        line(f"Active Timeline SHA-256: {strip.get('Active Timeline SHA-256', '—')}", "muted")
        line(f"Director Mode: {strip.get('directorMode', '—')}    Active Timeline: {strip.get('Active Timeline JSON', '—')}", "muted")
        widget.configure(state="disabled")

    def draw(self):
        self.render_gate_summary()
        c = self.chart
        c.delete("all")
        width, height = c.winfo_width(), c.winfo_height()
        if width < 200 or height < 120:
            return
        if not self.records:
            size = (max(1, round(width * .76)), height)
            if getattr(c, "art_size", None) != size:
                c.art_size = size
                art = "macabre_results" if self.macabre else "results"
                c.picture = self.art.photo(art, size, background=self.palette.panel)
            c.create_image(width, height / 2, image=c.picture, anchor="e")
            c.create_text(18, height / 2 - 13, anchor="w", text="No benchmark results yet",
                          fill=self.palette.text, font=self.font(15, "bold"))
            c.create_text(18, height / 2 + 15, anchor="w", text="Run a benchmark or import a result ZIP.",
                          fill=self.palette.muted, font=self.font(10))
            return
        metric = self.metric.get()
        timeline = metric not in core.METRICS
        key, unit = core.METRICS.get(metric, ("game_trace", "FPS") if metric.startswith("Game")
                                     else ("ram_trace", "MiB"))
        data = [(r["label"], r[key]) for r in self.filtered(selected=True)
                if r[key] is not None and (not timeline or r[key])]
        c.create_text(7, 10, anchor="nw", text=metric, fill=self.palette.text, font=self.heading_font(14))
        if not data:
            c.create_text(width / 2, height / 2, text="No measurements for this metric in the selected runs.",
                          fill=self.palette.muted, font=self.font(11))
            return
        if timeline:
            self.draw_lines(data, unit, width, height)
        else:
            self.draw_bars(data, unit, width, height)

    def draw_bars(self, data, unit, width, height):
        c = self.chart
        spacing = 39 if self.macabre else 24
        count = max(1, (height - 36) // spacing if self.macabre else (height - 46) // spacing)
        maximum = max(value for _, value in data) or 1
        left, right = min(265, width * .40), width - 105
        for i, (label, value) in enumerate(data[:count]):
            y = (50 if self.macabre else 47) + spacing * i
            end = left + (right - left) * value / maximum
            if self.macabre:
                run, _, pass_name = label.rpartition(" / ")
                name = run.rsplit(" / ", 1)[-1]
                name = name if len(name) <= 31 else f"{name[:29]}…"
                c.create_text(7, y, text=f"{name} /\n{pass_name}" if run else label, anchor="w",
                              fill=self.palette.text, font=self.font(9))
                c.create_rectangle(left, y - 10, right, y + 10, fill=self.palette.button, outline="")
                if value:
                    featured = value == maximum
                    start, finish = ("#7A5B38", "#E6C992") if featured else ("#662A25", "#BC584B")
                    for band in range(10):
                        color = blend_color(start, finish, band / 9)
                        top = y - 10 + 2 * band
                        c.create_rectangle(left, top, end, top + 2, fill=color, outline="")
                    c.create_rectangle(left, y - 10, end, y + 10, outline=finish)
            else:
                c.create_text(7, y, text=label if len(label) < 37 else label[:33] + "…", anchor="w",
                              fill=self.palette.text)
                c.create_rectangle(left, y - 6, right, y + 6, fill=self.palette.line, outline="")
            if value and not self.macabre:
                c.create_rectangle(left, y - 6, end, y + 6, fill=self.palette.chart[i % len(self.palette.chart)], outline="")
            c.create_text(end + 8, y, text=f"{value:g} {unit}", anchor="w", fill=self.palette.muted)
        if len(data) > count:
            c.create_text(width - 7, 12, anchor="ne", fill=self.palette.muted,
                          text=f"{count} of {len(data)} · Select rows to compare")

    def draw_lines(self, data, unit, width, height):
        c = self.chart
        shown = data[:len(self.palette.chart)]
        left, right, top, bottom = 66, width - 30, 48, height - 50
        xmax = max(t for _, trace in shown for t, _ in trace) or 1
        ymax = max(v for _, trace in shown for _, v in trace) or 1
        for i in range(5):
            y = bottom - (bottom - top) * i / 4
            x = left + (right - left) * i / 4
            c.create_line(left, y, right, y, fill=self.palette.line)
            c.create_text(left - 8, y, text=f"{ymax*i/4:.3g} {unit}", anchor="e", fill=self.palette.muted)
            c.create_text(x, bottom + 13, text=f"{xmax*i/4:.3g}s", fill=self.palette.muted)
        for i, (label, trace) in enumerate(shown):
            color = self.palette.chart[i]
            coords = [(left + (right-left)*t/xmax, bottom - (bottom-top)*v/ymax) for t, v in trace]
            if len(coords) > 1:
                c.create_line(coords, fill=color, width=2)
            else:
                x, y = coords[0]
                c.create_oval(x-3, y-3, x+3, y+3, fill=color, outline="")
            position = left + i * (right - left) / len(shown)
            c.create_text(position, height - 12, text=label[:19], anchor="w", fill=color)
        if len(data) > len(shown):
            c.create_text(width - 7, 12, anchor="ne", fill=self.palette.muted,
                          text=f"{len(shown)} of {len(data)} · Select rows to compare")

    def import_result(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Benchmark result ZIP", "*.zip")])
        if path:
            if not core.zip_results(Path(path)):
                raise ValueError("No supported result summaries were found in this ZIP.")
            self.project["imports"] = list(dict.fromkeys([*self.project.get("imports", []), path]))
            self.show("Results")

    def export_results(self):
        records = self.filtered(selected=True)
        if not records:
            raise ValueError("There are no results to export.")
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".csv", initialfile="benchmark-results.csv",
                                           filetypes=[("CSV", "*.csv")])
        if not path:
            return
        keys = ("label", "scope", "pass", "capture", "game", "p99", "ram", "status")
        def spreadsheet_safe(value):
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                return "'" + value
            return value
        with open(path, "w", newline="", encoding="utf-8-sig") as file:
            writer = csv.writer(file)
            writer.writerow(("Run", "Session", "Pass", "Capture average FPS", "Game average FPS",
                             "P99 frame time (ms)", "Peak process RAM (MiB)", "Status"))
            writer.writerows([spreadsheet_safe(record[key]) for key in keys] for record in records)
        self.status.set("Results exported")


class AddSourceDialog(tk.Toplevel):
    """Modal dialog for adding a Git/release source or importing from an optional review list API."""

    def __init__(self, studio, focus_review=False, review_api=None):
        assert studio is not None
        self.studio = studio
        self.palette = studio.palette
        super().__init__(studio, bg=self.palette.bg, padx=20, pady=16)
        self.title("Add source")
        self.geometry("760x600")
        self.minsize(640, 500)
        self.transient(studio)
        self.grab_set()
        self.queue = queue.Queue()
        self.repos = []
        self.fetching = False
        self.probing_gpu = False
        self.review_api_var = tk.StringVar(value=review_api or studio.state.get("review_api", ""))
        self.build_manual_card(focus_review)
        self.build_review_card(focus_review)
        if review_api:
            # The caller handed us a link the user explicitly pasted; load that list now.
            self.refresh_review()
        elif self.review_api_var.get().strip():
            self.review_status.configure(
                text="Saved review API URL — click Load to fetch the list.", fg=self.palette.muted)
        else:
            self.review_status.configure(
                text="Optional: enter a review list API URL above and click Load.", fg=self.palette.muted)

    def build_manual_card(self, focus_review):
        card = self.studio.card(self, "Add source to builds")
        card.pack(fill="x", pady=(0, 12))
        initial_url = "" if focus_review else (self.studio.project.get("source") or "")
        if core.is_activity_review_url(initial_url):
            initial_url = ""
        self.url_var = tk.StringVar(value=initial_url)
        self.ref_var = tk.StringVar(value="" if focus_review else (self.studio.project.get("ref") or ""))
        self.sha_var = tk.StringVar()
        row = tk.Frame(card, bg=self.palette.panel)
        row.pack(fill="x", pady=3)
        label = self.studio.label(row, "Git or release URL(s)", color=self.palette.muted)
        label.configure(width=25)
        label.pack(side="left", anchor="n", padx=(0, 8))
        self.urls_text = tk.Text(row, height=4, wrap="none", bg=self.palette.field, fg=self.palette.text,
                                 insertbackground=self.palette.text, relief="flat", padx=6, pady=4)
        self.urls_text.insert("1.0", initial_url)
        self.urls_text.pack(side="left", fill="x", expand=True)
        self._entry_row(card, "Tag or commit (optional)", self.ref_var)
        self._entry_row(card, "Expected SHA-256 (optional)", self.sha_var)
        footer = tk.Frame(card, bg=self.palette.panel)
        footer.pack(fill="x", pady=(6, 0))
        self.studio.label(footer, "Paste one or more GitHub URLs (newline or comma separated) to batch-queue builds.",
                          9, self.palette.muted).pack(side="left")
        self.studio.button(footer, "Add source(s)", self.add_manual, True).pack(side="right")

    def _entry_row(self, parent, caption, var):
        row = tk.Frame(parent, bg=self.palette.panel)
        row.pack(fill="x", pady=3)
        label = self.studio.label(row, caption, color=self.palette.muted)
        label.configure(width=25)
        label.pack(side="left", padx=(0, 8))
        ttk.Entry(row, textvariable=var).pack(fill="x")

    def _build_review_toolbar(self, card, focus_review):
        bar = tk.Frame(card, bg=self.palette.panel)
        bar.pack(fill="x", pady=(0, 8))
        self.filter_var = tk.StringVar()
        self.studio.label(bar, "Filter", 10, self.palette.muted, True).pack(side="left", padx=(0, 6))
        filter_entry = ttk.Entry(bar, textvariable=self.filter_var, width=16)
        filter_entry.pack(side="left")
        self.studio.label(bar, "GPU", 10, self.palette.muted, True).pack(side="left", padx=(10, 6))
        options = self.studio.gpu_filter_options()
        initial_gpu = self.studio.gpu_choice if self.studio.gpu_choice in options else options[0]
        self.gpu_var = tk.StringVar(value=initial_gpu)
        gpu_box = ttk.Combobox(bar, textvariable=self.gpu_var, values=options, state="readonly", width=16)
        gpu_box.pack(side="left")
        gpu_box.bind("<<ComboboxSelected>>", lambda _: self.render_review())
        self.studio.button(bar, "Refresh", self.refresh_review).pack(side="right", padx=6)
        self.detect_btn = self.studio.button(bar, "Detect GPUs", self.start_gpu_probe)
        self.detect_btn.pack(side="right")
        if focus_review:
            filter_entry.focus_set()

    def build_review_card(self, focus_review):
        card = self.studio.card(self, "Review list (optional)")
        card.pack(fill="both", expand=True)
        source_row = tk.Frame(card, bg=self.palette.panel)
        source_row.pack(fill="x", pady=(0, 8))
        self.studio.label(source_row, "Review API URL", 10, self.palette.muted, True).pack(side="left", padx=(0, 6))
        ttk.Entry(source_row, textvariable=self.review_api_var).pack(side="left", fill="x", expand=True)
        self.studio.button(source_row, "Load", self.refresh_review).pack(side="left", padx=(6, 0))
        self._build_review_toolbar(card, focus_review)
        self.review_status = self.studio.label(card, "", 9, self.palette.muted)
        self.review_status.pack(anchor="w", pady=(0, 6))
        self.review_tree = self.studio.tree(
            card, [("#", 42), ("Repository", 230), ("GPU", 95), ("Opened", 125), ("Status", 95)],
            height=9, select="extended",
        )
        self.review_tree.bind("<Double-1>", lambda _: self.studio.safely(self.add_selected))
        self.filter_var.trace_add("write", lambda *_: self.render_review())
        actions = tk.Frame(card, bg=self.palette.panel)
        actions.pack(fill="x", pady=(8, 0))
        self.studio.button(actions, "Add selected to builds", self.add_selected, True).pack(side="left")
        self.studio.button(actions, "Add all visible", self.add_all_visible).pack(side="left", padx=7)
        self.studio.button(actions, "Open on GitHub ↗", self.open_selected_github).pack(side="left")
        self.studio.button(actions, "Close", self.destroy).pack(side="right")

    def _manual_text(self):
        text = self.urls_text.get("1.0", "end-1c").strip() if hasattr(self, "urls_text") else ""
        return text or self.url_var.get().strip()

    def add_manual(self):
        text = self._manual_text()
        if core.is_activity_review_url(text) or text.rstrip("/") == core.ACTIVITY_REVIEW_API:
            self.url_var.set("")
            self.review_api_var.set(core.ACTIVITY_REVIEW_API)
            self.refresh_review()
            return
        entries = core.parse_source_entries(text)
        if not entries:
            raise ValueError("Paste at least one HTTPS Git or release URL.")
        slugs = []
        ref_default = self.ref_var.get().strip()
        for source, ref in entries:
            slug = core.add_catalog_source(
                self.studio.project, source, ref or ref_default,
                expected_sha=self.sha_var.get() if len(entries) == 1 else "",
            )
            if slug not in slugs:
                slugs.append(slug)
        self._finish_add(slugs[-1] if len(slugs) == 1 else "",
                         status_text=f"Added {len(slugs)} source(s)", queue_slugs=slugs)

    def _finish_add(self, slug, status_text=None, queue_slugs=None):
        self.studio.add_slugs_to_run_queue(queue_slugs or ([slug] if slug else []))
        self.studio.save()
        self.studio.find_build = slug
        self.studio.status.set(status_text or f"Source added · {slug}")
        self.destroy()
        self.studio.show("Builds")
        if queue_slugs:
            self.studio.queue_added_builds(queue_slugs)

    def refresh_review(self):
        if self.fetching:
            return
        try:
            api_url = core.validate_review_api_url(self.review_api_var.get())
        except ValueError as error:
            self.review_status.configure(text=str(error), fg=self.palette.danger)
            return
        self.review_api_var.set(api_url)
        self.studio.state["review_api"] = api_url
        self.fetching = True
        self.review_status.configure(text="Loading the review list…", fg=self.palette.muted)

        def worker():
            try:
                self.queue.put(("review", True, core.fetch_activity_review(api_url=api_url)))
            except Exception as error:
                self.queue.put(("review", False, str(error)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, self.poll_review)

    def start_gpu_probe(self):
        if self.probing_gpu or self.fetching:
            return
        targets = [item for item in self.repos[:core.MAX_GPU_PROBE_REPOS] if item.get("gpu", "?") == "?"]
        if not targets:
            self.review_status.configure(text="All loaded review repos already have GPU labels.", fg=self.palette.muted)
            return
        self.probing_gpu = True
        self.detect_btn.configure(state="disabled")
        self.review_status.configure(text=f"Probing READMEs for GPU support (0/{len(targets)})…", fg=self.palette.accent)

        def worker():
            total = len(targets)
            for idx, item in enumerate(targets, start=1):
                detected = core.probe_github_readme_gpu(item["owner"], item["repo"])
                self.queue.put(("gpu", idx, total, item["url"], detected))
            self.queue.put(("gpu_done", total))

        threading.Thread(target=worker, daemon=True).start()
        self.after(100, self.poll_review)

    def _handle_review_msg(self, msg):
        kind = msg[0]
        if kind == "review":
            _, ok, payload = msg
            self.fetching = False
            if ok:
                self.repos = payload.get("repos", [])
                synced = (payload.get("synced_at") or "").replace("T", " ").replace("Z", " UTC")
                note = f"{len(self.repos)} repos in review"
                self.review_status.configure(text=f"{note} · synced {synced}" if synced else note, fg=self.palette.muted)
                self.render_review()
            else:
                self.review_status.configure(text=payload, fg=self.palette.danger)
        elif kind == "gpu":
            _, idx, total, url, detected = msg
            for item in self.repos[:core.MAX_REVIEW_REPOS]:
                if item["url"] == url:
                    item["gpu"] = detected
                    break
            self.review_status.configure(text=f"Probing READMEs for GPU support ({idx}/{total})…", fg=self.palette.accent)
            self.render_review()
        elif kind == "gpu_done":
            self.probing_gpu = False
            self.detect_btn.configure(state="normal")
            self.review_status.configure(text=f"GPU probe finished for {msg[1]} repos.", fg=self.palette.success)
            self.render_review()

    def poll_review(self):
        if not self.winfo_exists():
            return
        for _ in range(MAX_QUEUE_BATCH):
            try:
                msg = self.queue.get_nowait()
            except queue.Empty:
                break
            self._handle_review_msg(msg)
        if self.fetching or self.probing_gpu:
            self.after(100, self.poll_review)

    def _catalog_urls(self):
        urls = set()
        for row in core.catalog(self.studio.kit):
            urls.add(row[2].rstrip("/").removesuffix(".git").casefold())
        return urls

    def render_review(self):
        existing = self.review_tree.get_children()
        if existing:
            self.review_tree.delete(*existing)
        query = self.filter_var.get().casefold().strip()
        vendor, include_unknown = self.studio.parse_gpu_filter(self.gpu_var.get())
        urls = self._catalog_urls()
        row_idx = 0
        for item in self.repos[:core.MAX_REVIEW_REPOS]:
            gpu = item.get("gpu", "?")
            if query and query not in item["name"].casefold() and query not in gpu.casefold():
                continue
            if not core.gpu_matches_filter(gpu, vendor, include_unknown):
                continue
            status = "In catalog" if item["url"].casefold() in urls else "Available"
            pos = "" if item.get("position") is None else str(item["position"])
            opened = item.get("opened_at", "")[:16].replace("T", " ")
            tag = "odd" if row_idx % 2 else "even"
            self.review_tree.insert("", "end", iid=item["url"],
                                    values=(pos, item["name"], gpu, opened, status), tags=(tag,))
            row_idx += 1

    def add_selected(self):
        selection = self.review_tree.selection()
        if not selection:
            raise ValueError("Select at least one repository from the review list.")
        by_url = {item["url"]: item for item in self.repos}
        last_slug = ""
        added_slugs = []
        for url in selection[:core.MAX_REVIEW_REPOS]:
            item = by_url.get(url)
            if item:
                last_slug = core.add_catalog_source(
                    self.studio.project, item["url"], display_name=item["repo"], gpu=item.get("gpu", "?"),
                )
                if last_slug not in added_slugs:
                    added_slugs.append(last_slug)
        if last_slug:
            self._finish_add(last_slug, queue_slugs=added_slugs)

    def add_all_visible(self):
        visible_urls = self.review_tree.get_children()
        if not visible_urls:
            raise ValueError("No visible repositories match the current filter.")
        by_url = {item["url"]: item for item in self.repos}
        added_slugs = []
        for url in visible_urls[:core.MAX_REVIEW_REPOS]:
            item = by_url.get(url)
            if item and item.get("gpu") != "Unavailable":
                slug = core.add_catalog_source(
                    self.studio.project, item["url"], display_name=item["repo"], gpu=item.get("gpu", "?"),
                )
                if slug not in added_slugs:
                    added_slugs.append(slug)
        self.studio.gpu_choice = self.gpu_var.get()
        self._finish_add("", status_text=f"Added {len(added_slugs)} review source(s)",
                         queue_slugs=added_slugs)

    def open_selected_github(self):
        selection = self.review_tree.selection()
        if not selection:
            raise ValueError("Select a repository to open on GitHub.")
        webbrowser.open(selection[0])


class IntegrityDialog(tk.Toplevel):
    """Modal dialog for SHA-256 verification, hash pinning, VirusTotal lookup, and Defender scans."""

    def __init__(self, studio):
        assert studio is not None
        self.studio = studio
        self.palette = studio.palette
        super().__init__(studio, bg=self.palette.bg, padx=20, pady=16)
        self.title("SHA-256 & Malware Scan")
        self.geometry("900x620")
        self.minsize(740, 520)
        self.transient(studio)
        self.grab_set()
        self.queue = queue.Queue()
        self.records = []
        self.defender_results = {}
        self.scanning_sha = False
        self.scanning_defender = False
        self.meter_started = time.monotonic()
        self.build_ui()
        self.start_sha_scan()

    def build_ui(self):
        top = tk.Frame(self, bg=self.palette.bg)
        top.pack(fill="x", pady=(0, 8))
        self.studio.label(top, "SHA-256 & Malware Scan", 17, self.palette.text, True).pack(side="left")
        self.summary_label = self.studio.label(top, "Scanning SHA-256 hashes…", 10, self.palette.muted)
        self.summary_label.pack(side="right")
        self.meter = self.studio.make_meter(self)
        self.meter.pack(fill="x", pady=(0, 8))
        box = self.studio.card(self)
        box.pack(fill="both", expand=True)
        self.result_tree = self.studio.tree(
            box, [("Item", 220), ("Category", 95), ("SHA Status", 100),
                  ("SHA-256", 165), ("Defender", 110), ("Details", 175)],
            height=13, select="browse",
        )
        self.result_tree.tag_configure("ok", foreground=self.palette.success)
        self.result_tree.tag_configure("bad", foreground=self.palette.danger)
        self.result_tree.tag_configure("warn", foreground=self.palette.warning)
        self.result_tree.tag_configure("muted", foreground=self.palette.muted)
        self.result_tree.bind("<<TreeviewSelect>>", lambda _: self.update_inspector())
        self.build_inspector(box)
        self.build_actions()

    def build_inspector(self, parent):
        info = tk.Frame(parent, bg=self.palette.panel, pady=8)
        info.pack(fill="x")
        self.path_var = tk.StringVar()
        self.actual_var = tk.StringVar()
        self.expected_var = tk.StringVar()
        for caption, var in (("Path", self.path_var), ("Actual SHA-256", self.actual_var),
                             ("Expected SHA-256", self.expected_var)):
            row = tk.Frame(info, bg=self.palette.panel)
            row.pack(fill="x", pady=2)
            lbl = self.studio.label(row, caption, 9, self.palette.muted)
            lbl.configure(width=16)
            lbl.pack(side="left", padx=(0, 6))
            ttk.Entry(row, textvariable=var, state="readonly").pack(fill="x")

    def build_actions(self):
        bar = tk.Frame(self, bg=self.palette.bg)
        bar.pack(fill="x", pady=(10, 0))
        self.rescan_btn = self.studio.button(bar, "Rescan SHA", self.start_sha_scan, True)
        self.rescan_btn.pack(side="left")
        self.studio.button(bar, "Pin selected SHA", self.pin_selected).pack(side="left", padx=6)
        self.studio.button(bar, "Set expected SHA…", self.set_expected).pack(side="left")
        self.studio.button(bar, "Copy SHA-256", self.copy_sha).pack(side="left", padx=6)
        self.studio.button(bar, "VirusTotal ↗", self.open_virustotal).pack(side="left")
        self.defender_btn = self.studio.button(bar, "Malware scan (Defender)", self.start_defender_scan)
        self.defender_btn.pack(side="right")

    def start_sha_scan(self):
        if self.scanning_sha or self.scanning_defender:
            return
        self.scanning_sha = True
        self.rescan_btn.configure(state="disabled")
        self.defender_btn.configure(state="disabled")
        self.summary_label.configure(text="Scanning SHA-256 hashes…", fg=self.palette.muted)
        project = dict(self.studio.project)

        def worker():
            try:
                self.queue.put(("sha", True, core.verify_project_shas(project)))
            except Exception as error:
                self.queue.put(("sha", False, str(error)))

        threading.Thread(target=worker, daemon=True).start()
        self.after(60, self.poll_worker)

    def start_defender_scan(self):
        if self.scanning_sha or self.scanning_defender:
            return
        targets = []
        seen = set()
        for rec in self.records[:core.MAX_SCAN_ITEMS]:
            path = rec.get("path", "")
            if path and path not in seen and Path(path).is_file():
                seen.add(path)
                targets.append(path)
            if len(targets) >= core.MAX_DEFENDER_TARGETS:
                break
        if not targets:
            raise ValueError("No existing files found to scan with Windows Defender.")
        self.scanning_defender = True
        self.rescan_btn.configure(state="disabled")
        self.defender_btn.configure(state="disabled")
        self.summary_label.configure(text=f"Running Defender scan (0/{len(targets)})…", fg=self.palette.accent)

        def worker():
            total = len(targets)
            for idx, path in enumerate(targets, start=1):
                res = core.scan_malware_defender(Path(path))
                self.queue.put(("defender_item", idx, total, res))
            self.queue.put(("defender_done", total, None, None))

        threading.Thread(target=worker, daemon=True).start()
        self.after(60, self.poll_worker)

    def poll_worker(self):
        if not self.winfo_exists():
            return
        if self.scanning_sha or self.scanning_defender:
            slide_meter(self.meter, time.monotonic() - self.meter_started)
        for _ in range(MAX_QUEUE_BATCH):
            try:
                msg = self.queue.get_nowait()
            except queue.Empty:
                break
            self._handle_message(msg)
        if self.scanning_sha or self.scanning_defender:
            self.after(60, self.poll_worker)

    def _handle_message(self, msg):
        kind = msg[0]
        if kind == "sha":
            _, ok, payload = msg
            self.scanning_sha = False
            self.rescan_btn.configure(state="normal")
            self.defender_btn.configure(state="normal")
            if ok:
                self.records = payload
                self.render_rows()
            else:
                self.summary_label.configure(text=payload, fg=self.palette.danger)
        elif kind == "defender_item":
            _, idx, total, res = msg
            self.defender_results[res["path"]] = res
            self.summary_label.configure(text=f"Running Defender scan ({idx}/{total})…", fg=self.palette.accent)
            self.render_rows()
        elif kind == "defender_done":
            self.scanning_defender = False
            self.rescan_btn.configure(state="normal")
            self.defender_btn.configure(state="normal")
            self.render_rows()

    def render_rows(self):
        selected = self.result_tree.selection()
        existing = self.result_tree.get_children()
        if existing:
            self.result_tree.delete(*existing)
        labels = {"verified": "Verified", "mismatch": "Mismatch", "modified": "Modified",
                  "unpinned": "Unpinned", "missing": "Missing"}
        tags = {"verified": "ok", "mismatch": "bad", "modified": "bad", "unpinned": "warn", "missing": "muted"}
        for idx, rec in enumerate(self.records[:core.MAX_SCAN_ITEMS]):
            dres = self.defender_results.get(rec.get("path", ""))
            d_label = dres["status"].capitalize() if dres else "—"
            tag = "bad" if dres and dres["status"] == "threat" else tags[rec["status"]]
            sha_short = rec["actual"][:16] + "…" if rec["actual"] else "—"
            self.result_tree.insert(
                "", "end", iid=str(idx),
                values=(rec["name"], rec["category"], labels[rec["status"]], sha_short, d_label, rec["detail"]),
                tags=(tag,),
            )
        if selected and selected[0] in self.result_tree.get_children():
            self.result_tree.selection_set(selected[0])
        self._update_summary()
        self.update_inspector()

    def _update_summary(self):
        counts = {s: 0 for s in core.SHA_STATUSES}
        for rec in self.records[:core.MAX_SCAN_ITEMS]:
            counts[rec["status"]] += 1
        bad = counts["mismatch"] + counts["modified"]
        threats = sum(1 for r in self.defender_results.values() if r["status"] == "threat")
        parts = [f"{counts['verified']} verified", f"{bad} mismatch", f"{counts['unpinned']} unpinned",
                 f"{counts['missing']} missing"]
        if self.defender_results:
            parts.append(f"{threats} threats" if threats else "Defender clean")
        color = self.palette.danger if (bad or threats) else self.palette.success if counts["verified"] else self.palette.muted
        self.summary_label.configure(text=" · ".join(parts), fg=color)

    def _selected_record(self):
        sel = self.result_tree.selection()
        if not sel:
            raise ValueError("Select an item first.")
        idx = int(sel[0])
        if idx < 0 or idx >= len(self.records):
            raise ValueError("Selected item is out of range.")
        return self.records[idx]

    def update_inspector(self):
        sel = self.result_tree.selection()
        if not sel:
            for var in (self.path_var, self.actual_var, self.expected_var):
                var.set("")
            return
        idx = int(sel[0])
        if 0 <= idx < len(self.records):
            rec = self.records[idx]
            self.path_var.set(rec.get("path", ""))
            self.actual_var.set(rec.get("actual", ""))
            self.expected_var.set(rec.get("expected", ""))

    def pin_selected(self):
        rec = self._selected_record()
        actual = core.normalize_sha256(rec.get("actual", ""))
        if not actual:
            raise ValueError("Selected item has no computed SHA-256 to pin.")
        self.studio.project.setdefault("expected_sha256", {})[rec["key"]] = actual
        self.studio.save()
        self.start_sha_scan()

    def set_expected(self):
        rec = self._selected_record()
        entered = simpledialog.askstring(
            "Set expected SHA-256",
            f"Enter expected 64-character SHA-256 for {rec['name']} (leave blank to clear):",
            initialvalue=rec.get("expected", ""),
            parent=self,
        )
        if entered is None:
            return
        normalized = core.normalize_sha256(entered)
        pins = self.studio.project.setdefault("expected_sha256", {})
        if normalized:
            pins[rec["key"]] = normalized
        else:
            pins.pop(rec["key"], None)
        self.studio.save()
        self.start_sha_scan()

    def copy_sha(self):
        rec = self._selected_record()
        actual = rec.get("actual", "")
        if not actual:
            raise ValueError("Selected item has no computed SHA-256.")
        self.clipboard_clear()
        self.clipboard_append(actual)
        self.summary_label.configure(text=f"Copied SHA-256 for {rec['name']}", fg=self.palette.accent)

    def open_virustotal(self):
        rec = self._selected_record()
        webbrowser.open(core.virustotal_hash_url(rec.get("actual", "")))


def collect(runner, config, log_path):
    # UniversalFAIRkit expects normal CLI arguments and writable console streams.
    from contextlib import redirect_stderr, redirect_stdout
    import traceback

    sys.argv = [runner, "--config", config]
    if core.PLATFORM == "linux" and getattr(sys, "frozen", False):
        original_env = core.native_environment()
        for name in ("LD_LIBRARY_PATH", "LD_LIBRARY_PATH_ORIG"):
            if name in original_env:
                os.environ[name] = original_env[name]
            else:
                os.environ.pop(name, None)
    with open(log_path, "a", encoding="utf-8", buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                runpy.run_path(runner, run_name="__main__")
            except SystemExit as exit_request:
                if isinstance(exit_request.code, str):
                    print(exit_request.code, file=sys.stderr)
                    return 1
                return exit_request.code or 0
            except Exception:
                traceback.print_exc()
                return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "--collect":
        raise SystemExit(collect(*sys.argv[2:]))
    try:
        if len(sys.argv) == 3 and sys.argv[1] == "--test-download":
            patch = Path(sys.argv[2]).resolve(strict=True)
            if not patch.is_file() or not zipfile.is_zipfile(patch):
                raise ValueError("Select a ZIP file for the test download.")
            with tempfile.TemporaryDirectory(prefix="luna-test-download-", ignore_cleanup_errors=True) as profile:
                core.DATA = Path(profile)
                Studio(test_patch=patch).mainloop()
        else:
            Studio().mainloop()
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        messagebox.showerror("Benchmark Studio", str(error))
        raise SystemExit(1)
