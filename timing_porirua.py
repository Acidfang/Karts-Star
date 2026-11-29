import argparse
from base64 import b64encode
from hashlib import sha256
import json
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import ctypes
import re
import time
from ctypes import wintypes
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from math import ceil
from statistics import median
from contextlib import closing, nullcontext, suppress
from collections import Counter, defaultdict
from shutil import copyfile
from traceback import format_exc
from uuid import uuid4
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from app_feedback import FeedbackWindow, initialize_feedback
from driver_profile_dialog import choose_profiles
from driver_profiles import (DRIVER_CODE, DRIVER_QR_PREFIX, KART_QR_PREFIX, QR_TAG, DriverSignupServer,
                             helmet_tag_from_url, initialize_driver_profiles, qr_png)
from history_replay import HistoryReplay, running_lap_stats
from kart_pixel_inventory import initialize_pixel_inventory, pixel_inventory_details
from passing_delays import average_max_pass_seconds, passing_delays
from race_planner import RacePlanner, grand_prix_preset_labels, race_preparation
from race_control import (
    DECODER_SETTLE_SECONDS, RACE_FORMATS, RaceControl, booking_group_name, grand_prix_plan, lap_set_plan,
    trim_laps_after,
)
from race_control_panel import RaceControlPanel
from race_control_server import find_lan_address
from rebuild_history_groups import initialize_history_groups
from runtime_config import ConfigWindow, DEFAULT_LAYOUT, RuntimeConfig
from pixel_timer_frame import display_countdown_snapshot, format_clock_seconds, race_display_text
from spectator_display import SpectatorDisplay, TrackStatusDisplay
from spectator_monitors import connected_monitors, identify_monitors, restore_window_bounds, show_on_monitor, window_bounds
from session_ids import session_reference
from session_countdown_display import ACTIVE_RACE, SessionCountdownDisplay, countdown_deadline, countdown_remaining, set_countdown_running
from timing_report import duration_text, lap_report_lines, print_lap_report, ranked_karts
from timing_host import TimingOwnership, launch_standby
from track_map import AlternatePath, PitArea, TrackEditor, TrackLayout, TrackMapDisplay
from track_survey import build_walk_draft


DECODER_VENDOR_DIR = Path(os.environ.get("INDOOR_RACEWAY_DECODER_VENDOR_DIR") or (
    Path(os.environ.get("ProgramFiles(x86)") or os.environ.get("ProgramFiles", "")) / "Pixelcom" / "Pixel Decoder Service"
))
ATTACH_WINDOW_TITLE = "Pixel Decoder Service"
STD_OUTPUT_HANDLE = -11
DATABASE_PATH = Path(__file__).with_name("timing_porirua_hits.sqlite3")
DEMO_DATABASE_PATH = Path(__file__).with_name("pixel_history_demo.sqlite3")
PUBLIC_DISPLAYS = ("spectator", "track_status", "track_map")
CUSTOMER_SIGNUP_PORT = 8766
DECODER_OUTBOX = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "IndoorRaceway" / "DecoderQueue"
INSERT_HITS = """
    INSERT OR IGNORE INTO hits (
        tx, hits, pass_time, received_at, used_source_precision, source_timestamp_text,
        session_id, session_key, source, raw_line
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""
FAST_CONSOLE_POLL_MS = 50
SLOW_CONSOLE_POLL_MS = 500
FAST_POLL_HOLD_SECONDS = 2.0
DECODER_CHECK_MS = 3000
DECODER_HEARTBEAT_TIMEOUT = 12
FINISHED_LIVE_SECONDS = 120
FINISHED_RACE_LIVE_SECONDS = 300
TX_HIT_PATTERN = re.compile(
    r"^(?P<timestamp>\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2}:\d{2}(?:\.\d{1,6})? [AP]M) \| "
    r"DECODER RSSI:(?P<rssi>\d+)(?: TX:(?P<tx>\d+) HITS:(?P<hits>\d+))?$"
)


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class SMALL_RECT(ctypes.Structure):
    _fields_ = [
        ("Left", wintypes.SHORT),
        ("Top", wintypes.SHORT),
        ("Right", wintypes.SHORT),
        ("Bottom", wintypes.SHORT),
    ]


class CONSOLE_SCREEN_BUFFER_INFO(ctypes.Structure):
    _fields_ = [
        ("dwSize", COORD),
        ("dwCursorPosition", COORD),
        ("wAttributes", wintypes.WORD),
        ("srWindow", SMALL_RECT),
        ("dwMaximumWindowSize", COORD),
    ]


kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenMutexW.restype = wintypes.HANDLE
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL

EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

user32.EnumWindows.argtypes = [EnumWindowsProc, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD

kernel32.AttachConsole.argtypes = [wintypes.DWORD]
kernel32.AttachConsole.restype = wintypes.BOOL
kernel32.FreeConsole.argtypes = []
kernel32.FreeConsole.restype = wintypes.BOOL
kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
kernel32.GetStdHandle.restype = wintypes.HANDLE
kernel32.GetConsoleScreenBufferInfo.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(CONSOLE_SCREEN_BUFFER_INFO),
]
kernel32.GetConsoleScreenBufferInfo.restype = wintypes.BOOL
kernel32.ReadConsoleOutputCharacterW.argtypes = [
    wintypes.HANDLE,
    wintypes.LPWSTR,
    wintypes.DWORD,
    COORD,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.ReadConsoleOutputCharacterW.restype = wintypes.BOOL


class TimingPoriruaApp:
    def __init__(self, root: tk.Tk, database_path=DATABASE_PATH, demo=False, headless=False) -> None:
        self.root = root
        self.root.title("Indoor Raceway Timing · Demo" if demo else "Indoor Raceway Timing")
        self.database_path = database_path
        self.demo = demo
        self.headless = headless
        self.saved_displays = {}
        self.summary_sessions = {}
        self.session_history_totals = {}
        self.next_booking_highlight = 0.0
        self.kart_numbers = {}
        self.spectator = None
        self.spectator_capacity = 12
        self.track_status = None
        self.track_map = None
        self.track_editor = None
        self.signup_server = None
        self.window_positions = {}
        self.root.geometry("1349x563")

        self.bridge_process = None
        self.bridge_spawned_at = None
        self.decoder_status = tk.StringVar(value="Demo mode" if demo else "Checking decoder")
        self.started_at = time.time()
        self.outbox_error = None
        self.output_queue: queue.Queue[tuple[str, datetime, float]] = queue.Queue()
        self.print_errors: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.auto_print_lock = threading.Lock()
        self.pending_auto_reports = {}
        self.walk_in_groups = {}
        self.swap_holds = {}
        self.countdown_display = SessionCountdownDisplay()
        self.completed_sessions = {}
        self.average_max_pass = None
        self.passing_delay_summary = tk.StringVar()
        self.pending_session_results = {}
        self.result_save_error = None
        self.timer_enabled = tk.BooleanVar(value=False)
        self.cycle_track_groups = tk.BooleanVar(value=False)
        self.print_colour = tk.BooleanVar(value=True)
        self.default_time = tk.IntVar(value=15)
        self.next_group_minutes = None
        self.next_group_armed_at = None
        self.next_group_label = tk.StringVar(value="Next Group · Default")
        self.race_control = RaceControl()
        self.session_gap_minutes = tk.IntVar(value=5)
        self.attached_console_pid: int | None = None
        self.console_snapshot: list[str] = []
        self.kart_rows: dict[str, str] = {}
        self.finished_live_rows: set[str] = set()
        self.kart_state: dict[str, dict[str, object]] = {}
        self.active_session_karts: dict[str, str] = {}
        self.queued_drivers = {}
        self.next_helmet_refresh = 0
        self.current_session_id = 0
        self.live_session_ref = ""
        self.last_session_hit_monotonic: float | None = None
        self.last_data_refresh_monotonic = 0.0
        self.fast_poll_until_monotonic = 0.0
        self.db_connection = sqlite3.connect(self.database_path)
        self.db_connection.row_factory = sqlite3.Row
        self.db_write_queue: queue.Queue[list[tuple[object, ...]] | None] = queue.Queue()
        self.db_refresh_pending = False
        self.initialize_database()
        initialize_pixel_inventory(self.db_connection)
        self.config_store = RuntimeConfig(self.db_connection)
        self.rules_revision, self.runtime_rules = self.config_store.current("rules")
        self.layout_revision, self.desktop_layout = self.config_store.current("layout")
        self.countdown_display.configure(self.runtime_rules)
        self.cycle_track_groups.set(self.runtime_rules["cycle_groups"])
        self.track_layout, self.track_reference_image = self.load_track_layout()
        self.load_completed_sessions()
        self.reload_fleet()
        self.ensure_hit_metadata_columns()
        self.backfill_hit_metadata()
        self.archived_sessions, self.archived_kart_numbers, self.archived_kart_names = self.load_pixel_archive()
        saved = self.restore_app_state()
        self.start_db_worker()

        self._build_ui()
        if saved:
            self.window_positions = saved.get("window_positions", {})
        if not self.headless:
            self.remember_window(self.root, "main")
        self.restore_signup()
        if self.demo:
            self.kart_numbers.update(self.archived_kart_numbers)
            if self.archived_sessions:
                self.race_planner.show_day(self.archived_sessions[-1]["end_time"].date())
        if saved:
            if not self.demo:
                try:
                    while self.drain_decoder_outbox(recovering=True) == 250:
                        pass
                except (OSError, sqlite3.Error) as error:
                    self.output_queue.put((f"Decoder recovery will retry: {error}", datetime.now(), time.perf_counter()))
            race = self.race_control.snapshot()
            now = datetime.now()
            live_keys = self.reconcile_live_karts(self.kart_state, race, now)
            self.finished_live_rows = self.recent_finished_live_keys(self.kart_state, live_keys, race, now)
            for session_key in (*live_keys, *sorted(self.finished_live_rows)):
                self.add_dgv_item(session_key)
            self.race_planner.show_day(datetime.fromisoformat(saved["planner_day"]).date())
            titles = [self.notebook.tab(tab, "text") for tab in self.notebook.tabs()]
            title = saved.get("tab_title")
            saved_tab = saved["tab"]
            pane = self.workspace_tabs.get(saved.get("tab_key"))
            tab = pane if pane and str(pane) in self.notebook.tabs() else (
                titles.index(title) if title in titles else min(saved_tab, len(titles) - 1))
            self.notebook.select(tab)
            if self.sessions_tree.exists(saved.get("selected_session", "")) and saved.get("selected_session"):
                self.sessions_tree.selection_set(saved["selected_session"])
                self.sessions_tree.see(saved["selected_session"])
            for kind in PUBLIC_DISPLAYS:
                if saved.get(kind):
                    self.saved_displays[kind] = saved[kind]
                    if not self.headless:
                        self.restore_public_display(kind, saved[kind])
            for job_id, report in self.pending_auto_reports.copy().items():
                self.submit_lap_report(report, self.kart_names, job_id=job_id)
        self._schedule_output_poll()
        if not self.demo:
            self._schedule_decoder_outbox()
            self.root.after_idle(self._schedule_decoder_check)
            self.root.after(SLOW_CONSOLE_POLL_MS, self._schedule_console_poll)
            self.root.after(1000, self.checkpoint)
        self._schedule_grid_refresh()
        self._schedule_data_tab_refresh()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def remember_window(self, window, key):
        saved = self.window_positions.get(key, {})

        def capture(event=None):
            if (event is not None and event.widget is not window) or not window.winfo_ismapped():
                return
            position = self.window_positions.setdefault(key, {})
            state = window.state()
            if state in ("normal", "zoomed"):
                position["maximized"] = state == "zoomed"
            if state == "normal" and not window.attributes("-fullscreen") and window.winfo_width() > 40:
                bounds = window_bounds(window)
                if bounds:
                    position["bounds"] = bounds

        if saved.get("bounds"):
            restore_window_bounds(window, saved["bounds"])
        if saved.get("maximized"):
            window.state("zoomed")
        window.bind("<Configure>", capture, add="+")
        window.bind("<Map>", capture, add="+")
        window.after_idle(capture)

    def reload_fleet(self):
        self.phone_fleet = []
        pixel_details = pixel_inventory_details(self.db_connection)
        self.pixel_fleet_details = pixel_details
        assignments = defaultdict(lambda: {"Common": [], "Shutdown": []})
        tx_owners = defaultdict(set)
        for kart_id, kind, tx in self.db_connection.execute(
                "SELECT pixel_kart_id,kind,tx FROM fleet_transponders ORDER BY tx"):
            if kind in ("Common", "Shutdown") and tx:
                assignments[kart_id][kind].append(tx)
                tx_owners[kind, tx].add(kart_id)
        rows = self.db_connection.execute(
            """
            SELECT pixel_id, kart_number, name, active, operational FROM fleet_karts ORDER BY kart_number, pixel_id
            """
        )
        rows = rows.fetchall()
        active_numbers = Counter(number for _, number, _, active, _ in rows if active)
        active_names = Counter(name.strip().casefold() for _, _, name, active, _ in rows if active and name.strip())
        self.kart_display_labels = {}
        for kart_id, number, name, active, operational in rows:
            timing, shutdown = assignments[kart_id]["Common"], assignments[kart_id]["Shutdown"]
            kart = {"id": kart_id, "number": number, "name": name, "active": bool(active),
                    "operational": bool(operational), "timing": timing[0] if timing else "",
                    "shutdown": shutdown[0] if shutdown else "", "timing_ids": timing, "shutdown_ids": shutdown}
            kart["revision"] = sha256(json.dumps(kart, sort_keys=True).encode()).hexdigest()[:16]
            issues = []
            label = name.strip() or f"Kart {number}"
            if active and active_names[name.strip().casefold()] > 1:
                issues.append("Duplicate active kart name")
            for tx in timing:
                self.kart_display_labels[tx] = label
            if active and active_numbers[number] > 1:
                issues.append("Duplicate active kart number")
            for kind, label, entries in (("Common", "timing", timing), ("Shutdown", "shutdown", shutdown)):
                if kind == "Common" and active and operational and not entries:
                    issues.append("Missing timing transponder")
                if len(entries) > 1:
                    issues.append(f"Multiple {label} transponders")
                if any(not (tx.isascii() and tx.isdecimal() and int(tx)) for tx in entries):
                    issues.append(f"Invalid {label} transponder ID")
                if any(len(tx_owners[kind, tx]) > 1 for tx in entries):
                    issues.append(f"Shared {label} transponder")
            kart["issues"] = issues
            self.phone_fleet.append(kart)
        fleet = self.db_connection.execute(
            """
            SELECT t.tx, k.kart_number, k.name FROM fleet_transponders t
            JOIN fleet_karts k ON k.pixel_id = t.pixel_kart_id WHERE t.kind = 'Common'
            """
        ).fetchall()
        self.kart_numbers = {tx: number for tx, number, _ in fleet}
        self.kart_names = {tx: name for tx, _, name in fleet}
        self.walk_in_fleet = self.db_connection.execute(
            """
            SELECT t.tx, k.kart_number, k.name FROM fleet_transponders t
            JOIN fleet_karts k ON k.pixel_id=t.pixel_kart_id
            WHERE t.kind='Common' AND k.active=1 AND k.operational=1
            ORDER BY k.kart_number, t.tx
            """
        ).fetchall()
        self.race_control.configure_kart_names({tx: self.live_kart_label(tx) for tx in self.kart_numbers})
        self.race_control.configure_targets(
            row[0] for row in self.db_connection.execute(
                """
                SELECT k.kart_number FROM fleet_karts k
                JOIN fleet_transponders t ON t.pixel_kart_id = k.pixel_id AND t.kind = 'Shutdown'
                WHERE k.active = 1 AND k.operational = 1 AND t.tx != '' AND t.tx NOT GLOB '*[^0-9]*'
                  AND (SELECT COUNT(*) FROM fleet_karts k2 WHERE k2.kart_number=k.kart_number AND k2.active=1)=1
                  AND (SELECT COUNT(*) FROM fleet_transponders t2 WHERE t2.kind='Shutdown' AND t2.tx=t.tx)=1
                GROUP BY k.kart_number HAVING COUNT(*)=1 ORDER BY k.kart_number
                """
            )
        )

    def _build_ui(self) -> None:
        controls = ttk.Frame(self.root, padding=12)
        controls.pack(fill="x")

        ttk.Label(controls, text="Default Time (min)").grid(row=0, column=0, padx=(0, 6), sticky="w")
        default_time = self.duration_picker(controls, self.default_time.get() * 60, width=14)
        self.default_time_picker = default_time
        default_time.grid(row=0, column=1, sticky="w")

        def save_default_time(event=None):
            if default_time.current() >= 0:
                minutes = self.picked_duration(default_time) // 60
                if minutes != self.default_time.get():
                    self.default_time.set(minutes)

        def sync_default_time(*_):
            minutes = self.default_time.get()
            self.select_duration(default_time, minutes * 60)
            self.race_control.set_open_default(minutes, clear_override=True)
            self.timer_tick()
            self.save_app_state()

        self.default_time.trace_add("write", sync_default_time)
        default_time.bind("<<ComboboxSelected>>", save_default_time)
        ttk.Label(controls, text="Session Gap").grid(row=0, column=2, padx=(24, 6), sticky="w")
        ttk.Spinbox(controls, from_=1, to=999, width=5, textvariable=self.session_gap_minutes).grid(
            row=0, column=3, sticky="w"
        )
        ttk.Button(controls, text="Spectator Display", command=lambda: self.choose_spectator_monitor("spectator")).grid(
            row=0, column=4, padx=(24, 0), sticky="w"
        )
        ttk.Button(controls, text="Track Status", command=lambda: self.choose_spectator_monitor("track_status")).grid(
            row=0, column=5, padx=(6, 0), sticky="w"
        )
        ttk.Button(controls, textvariable=self.next_group_label, command=self.edit_next_group_duration).grid(
            row=0, column=6, padx=(12, 0), sticky="w"
        )
        race_area = ttk.LabelFrame(self.root, text="Race Control")
        race_area.pack(side="bottom", fill="x", padx=12, pady=(0, 8))
        workspace = ttk.Panedwindow(self.root, orient="horizontal")
        workspace.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        notebook = ttk.Notebook(workspace)
        self.notebook = notebook
        workspace.add(notebook, weight=3)
        bookings_tab = ttk.Frame(notebook)
        planner_options = dict(archived_sessions=self.archived_sessions, open_session=self.open_tracker_session,
                               completed_sessions=self.completed_sessions, kart_label=self.result_kart_label,
                               duration_options=self.duration_options)
        self.race_planner = RacePlanner(bookings_tab, self.db_connection, self.default_time, self.race_control,
                                       join_current=self.show_walk_in_groups,
                                       browser_sync=not self.demo and not self.headless, **planner_options)
        self.race_planner.pack(fill="both", expand=True)
        self.session_sidebar = RacePlanner(workspace, self.db_connection, self.default_time, self.race_control,
                                          sessions_only=True, **planner_options)
        self.race_planner.peer = self.session_sidebar
        self.session_sidebar.peer = self.race_planner
        self.race_planner.result_link_changed = self.session_sidebar.result_link_changed = self.refresh_sessions_tree
        workspace.add(self.session_sidebar, weight=1)

        live_tab = ttk.Frame(notebook, padding=(0, 8, 0, 0))
        history_tab = ttk.Frame(notebook, padding=(0, 8, 0, 0))
        sessions_tab = ttk.Frame(notebook, padding=(0, 8, 0, 0))
        decoder_tab = ttk.Frame(notebook, padding=(0, 8, 0, 0))
        self.sessions_tab = sessions_tab
        self.track_editor_tab = ttk.Frame(notebook)
        race_defaults_tab = ttk.Frame(notebook, padding=14)
        kart_manager_tab = ttk.Frame(notebook)
        self.track_editor_zoomed = False
        self.workspace_tabs = {"live": live_tab, "history": history_tab, "sessions": sessions_tab,
                               "decoder": decoder_tab, "editor": self.track_editor_tab, "race_defaults": race_defaults_tab,
                               "kart_manager": kart_manager_tab, "bookings": bookings_tab}
        self.apply_desktop_layout()
        notebook.bind("<<NotebookTabChanged>>", self.load_track_editor, add="+")
        self.race_control_panel = RaceControlPanel(
            race_area, self.race_control, self.db_connection, demo=self.demo,
            display_state=self.display_countdown,
            group_action=self.apply_companion_action, group_catalog=self.companion_catalog,
            clock_catalog=self.companion_clock_catalog,
            timer_log=None if self.demo else self.database_path.with_name("track-timer.log"),
            cycle_track_groups=self.cycle_track_groups,
            change_display_cycle=self.change_display_cycle,
            duration_options=self.duration_options,
            booking_defaults=self.race_planner.setup_defaults,
            desktop_actions=(
                ("Add Kart / Group Clock", self.show_walk_in_groups), ("Group Selected", self.group_selected_karts),
                ("Group Timers", self.show_group_time_editor), ("Selected Clock", self.edit_selected_timer),
                ("Assign Driver", self.assign_selected_driver), ("Race Karts", self.show_lap_karts),
            ),
            individual_timers=self.timer_enabled, change_timer_mode=self.checkbox_changed,
        )
        self.race_control_panel.pack(fill="x")

        main = ttk.Frame(live_tab)
        main.pack(fill="both", expand=True)
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)

        live_header = ttk.Frame(main)
        live_header.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(live_header, text="Karts On Track  ·  Drag onto a group or Individual karts").grid(
            row=0, column=0, sticky="w")
        live_header.columnconfigure(1, weight=1)
        self.finish_kart_button = ttk.Button(live_header, text="Finish Selected Kart", command=self.finish_selected_kart,
                                             state="disabled")
        self.finish_kart_button.grid(row=0, column=1, sticky="e", padx=(0, 8))
        ttk.Button(live_header, text="Print Sets", command=self.print_completed_sets).grid(
            row=0, column=2, sticky="e", padx=(0, 16))
        columns = tuple(column for column, _ in DEFAULT_LAYOUT["live_columns"])
        self.grid = ttk.Treeview(main, columns=columns, show="tree headings", height=14)
        self.grid.heading("#0", text="Group / Kart")
        self.grid.column("#0", width=220, minwidth=165, stretch=False)
        self.grid.tag_configure("live-group", background="#e4eaf3")
        self.grid.tag_configure("drop-target", background="#c0e4f8")
        self.grid.tag_configure("swap-target", background="#ffde85")
        self.grid.tag_configure("finished-live", background="#e4e8eb", foreground="#47515b")
        self.live_group_rows = {}
        self.live_drag = None
        self.live_drop_row = None
        self.live_swap_target = None
        self.live_group_menu = tk.Menu(self.grid, tearoff=False)
        self.live_group_menu.add_command(label="Race Settings")
        self.live_group_menu.add_command(label="Switch to Lap Mode")
        self.live_group_menu.add_command(label="Next Set")
        self.live_group_menu.add_command(label="Add Kart")
        self.live_group_menu.add_command(label="Kart Swap")
        self.live_group_menu.add_command(label="Recompute Current Set")
        self.live_group_menu.add_command(label="Finish Current Set?")
        for column in columns:
            self.grid.column(column, width={"Session ID": 175, "EditTime": 80, "StartTime": 155}.get(column, 105), anchor="w")
        self.apply_live_columns()

        self.grid.grid(row=1, column=0, sticky="nsew", padx=(0, 16))
        live_scroll = ttk.Scrollbar(main, orient="horizontal", command=self.grid.xview)
        live_scroll.grid(row=2, column=0, sticky="ew", padx=(0, 16))
        self.grid.configure(xscrollcommand=live_scroll.set)
        vertical = ttk.Scrollbar(main, orient="vertical", command=self.grid.yview)
        vertical.grid(row=1, column=1, sticky="ns")
        self.grid.configure(yscrollcommand=vertical.set)
        self.grid.bind("<ButtonPress-1>", self.begin_live_drag)
        self.grid.bind("<B1-Motion>", self.drag_live_kart)
        self.grid.bind("<ButtonRelease-1>", self.release_live_drag)
        self.grid.bind("<Button-3>", self.show_live_group_menu)
        self.grid.bind("<<TreeviewSelect>>", self.update_finish_kart_button)

        right = ttk.Frame(decoder_tab)
        right.pack(fill="both", expand=True)
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)

        ttk.Label(right, textvariable=self.decoder_status).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))

        self.listbox = tk.Listbox(right)
        self.listbox.grid(row=1, column=0, sticky="nsew")

        scrollbar = ttk.Scrollbar(right, orient="vertical", command=self.listbox.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.listbox.configure(yscrollcommand=scrollbar.set)

        footer = ttk.Frame(right)
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        footer.columnconfigure(0, weight=1)

        ttk.Button(footer, text="Clear", command=self.clear_list).grid(row=0, column=1, sticky="e")

        self._build_history_tab(history_tab)
        self._build_sessions_tab(sessions_tab)
        self.build_race_defaults(race_defaults_tab)
        self.build_kart_manager(kart_manager_tab)
        self.refresh_data_tabs(force=True)

    def duration_options(self):
        return tuple(self.runtime_rules["duration_presets"])

    def select_duration(self, picker, seconds):
        options = self.duration_options()
        picker.configure(values=tuple(f"{minutes} minutes" for minutes in options))
        if seconds in tuple(minutes * 60 for minutes in options):
            picker.current(options.index(seconds // 60))
        else:
            picker.set(f"{format_clock_seconds(seconds)} (current)")

    def duration_picker(self, parent, seconds, width=27):
        picker = ttk.Combobox(parent, state="readonly", width=width)
        self.select_duration(picker, seconds)
        return picker

    @staticmethod
    def picked_duration(picker):
        if picker.current() < 0:
            raise ValueError("Choose a duration from the list.")
        return int(picker.get().split()[0]) * 60

    def build_race_defaults(self, parent):
        defaults = self.race_planner.setup_defaults()
        sections = ttk.Notebook(parent)
        sections.pack(fill="x")
        general, prix, enduro = (ttk.Frame(sections, padding=10) for _ in range(3))
        for panel, title in ((general, "General"), (prix, "Grand Prix"), (enduro, "Enduro")):
            sections.add(panel, text=title)
            panel.columnconfigure(1, weight=1)

        def place(panel, row, label, widget):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
            widget.grid(row=row, column=1, sticky="ew", pady=4)
            return widget

        def entry(panel, row, label, initial):
            widget = ttk.Entry(panel)
            widget.insert(0, initial)
            return place(panel, row, label, widget)

        def stage(panel, row, label, minutes):
            widget = self.duration_picker(panel, minutes * 60)
            widget.configure(values=("Off", *widget["values"]))
            if minutes == 0:
                widget.set("Off")
            return place(panel, row, label, widget)

        def stage_minutes(widget):
            value = widget.get()
            if value == "Off":
                return 0
            return int(value.split(":")[0] if widget.current() < 0 else value.split()[0])

        def lap_targets(widget):
            values = tuple(int(value.strip()) for value in widget.get().split(","))
            return lap_set_plan(len(values), values[0], widget.get())

        def sequence(plan):
            return ", ".join(map(str, plan))

        time_value = place(general, 0, "Default time", self.duration_picker(general, self.default_time.get() * 60))
        presets = entry(general, 1, "Duration presets (minutes)", sequence(self.duration_options()))
        laps = entry(general, 2, "Lap race sets", sequence(defaults["lap"]))
        rearm = entry(general, 3, "Fallback kart re-arm (seconds)", str(self.runtime_rules["rearm_idle_seconds"]))
        set_rearm = entry(general, 4, "Fallback between-set re-arm (seconds)", str(self.runtime_rules["set_rearm_idle_seconds"]))
        ttk.Label(general, textvariable=self.passing_delay_summary,
                  wraplength=470).grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))
        practice = stage(prix, 0, "Practice", defaults["grand_prix_preparation"].get("Practice", 0))
        qualifying = stage(prix, 1, "Qualifying", defaults["grand_prix_preparation"].get("Qualifying", 0))
        plans = []
        for index, plan in enumerate(defaults["grand_prix_presets"], 1):
            sets = entry(prix, 2 * index, f"Preset {index} laps by set", sequence(plan[:-1]))
            final = entry(prix, 2 * index + 1, f"Preset {index} final laps", str(plan[-1]))
            plans.append((sets, final))
        ttk.Label(prix, text="Enter one lap target per set, separated by commas.").grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(4, 0))
        enduro_defaults = defaults["enduro"]
        warmup = stage(enduro, 0, "Warm-up", enduro_defaults["warmup"])
        mode = place(enduro, 1, "Default session rule",
                     ttk.Combobox(enduro, values=("Time Mode", "Lap Mode"), state="readonly"))
        mode.current(1 if enduro_defaults["lap"] else 0)
        enduro_time = place(enduro, 2, "Race duration", self.duration_picker(enduro, enduro_defaults["minutes"] * 60))
        enduro_laps = entry(enduro, 3, "Race laps by set", sequence(enduro_defaults["lap"] or defaults["lap"]))

        time_widgets = (enduro_time, enduro.grid_slaves(row=2, column=0)[0])
        lap_widgets = (enduro_laps, enduro.grid_slaves(row=3, column=0)[0])

        def show_enduro_rule(event=None):
            for widgets, visible in ((time_widgets, mode.current() == 0), (lap_widgets, mode.current() == 1)):
                for widget in widgets:
                    widget.grid() if visible else widget.grid_remove()

        mode.bind("<<ComboboxSelected>>", show_enduro_rule)
        show_enduro_rule()
        status = tk.StringVar()

        def save():
            try:
                minutes = self.picked_duration(time_value) // 60 if time_value.current() >= 0 else self.default_time.get()
                lap_sets = lap_targets(laps)
                gp_plans = []
                for sets, final in plans:
                    targets = lap_targets(sets)
                    gp_plans.append(grand_prix_plan(len(targets), targets[0], sets.get(), int(final.get())))
                prep = {"Practice": stage_minutes(practice), "Qualifying": stage_minutes(qualifying)}
                enduro_duration = stage_minutes(enduro_time)
                enduro_settings = {"minutes": enduro_duration, "warmup": stage_minutes(warmup),
                                   "lap": lap_targets(enduro_laps) if mode.current() == 1 else []}
                duration_values = [int(value.strip()) for value in presets.get().split(",")]
                updated = {**self.runtime_rules, "duration_presets": duration_values,
                           "rearm_idle_seconds": int(rearm.get()), "set_rearm_idle_seconds": int(set_rearm.get())}
                if updated != self.runtime_rules:
                    self.config_store.save("rules", updated, expected=self.rules_revision)
                    self.refresh_runtime_config()
                    self.select_duration(time_value, minutes * 60)
                    self.select_duration(enduro_time, enduro_duration * 60)
                    for widget, value in ((practice, prep["Practice"]), (qualifying, prep["Qualifying"]),
                                          (warmup, enduro_settings["warmup"])):
                        self.select_duration(widget, value * 60)
                        widget.configure(values=("Off", *widget["values"]))
                        if not value:
                            widget.set("Off")
                self.race_planner.save_setup_defaults(lap_sets, gp_plans, prep, enduro_settings)
                if minutes != self.default_time.get():
                    self.default_time.set(minutes)
            except (ValueError, sqlite3.Error) as error:
                status.set(str(error) if "invalid literal" not in str(error) else "Enter whole numbers from 1 to 999.")
                return
            status.set("Defaults saved for new race setups.")

        self.default_time.trace_add("write", lambda *_: self.select_duration(time_value, self.default_time.get() * 60))
        controls = ttk.Frame(parent)
        controls.pack(fill="x", pady=(8, 0))
        ttk.Button(controls, text="Save Defaults", command=save).pack(side="left")
        ttk.Label(controls, textvariable=status, wraplength=380).pack(side="left", padx=8)

    def apply_desktop_layout(self):
        handlers = {
            "track_edit": self.edit_track_layout,
            "track_map": lambda: self.choose_spectator_monitor("track_map"),
            "fleet": lambda: self.select_workspace("kart_manager"),
            "signup": self.show_customer_signup,
            "driver_link": self.link_desktop_driver,
            "venue_tags": self.show_venue_tags,
            "signup_stop": self.stop_signup,
            "feedback": lambda: FeedbackWindow(self.root, self.db_connection),
            "config": lambda: ConfigWindow(self.root, self.config_store, self.refresh_runtime_config),
        }
        bar = tk.Menu(self.root)
        for caption, actions in self.desktop_layout["menus"]:
            menu = tk.Menu(bar, tearoff=False)
            for action, label in actions:
                menu.add_command(label=label, command=handlers[action])
            bar.add_cascade(label=caption, menu=menu)
        self.root.configure(menu=bar)
        old_menu = getattr(self, "app_menu", None)
        self.app_menu = bar
        if old_menu is not None:
            old_menu.destroy()

        visible = {str(self.workspace_tabs[key]) for key, _ in self.desktop_layout["tabs"]}
        for tab in self.notebook.tabs():
            if tab not in visible:
                self.notebook.forget(tab)
        for index, (key, label) in enumerate(self.desktop_layout["tabs"]):
            pane = self.workspace_tabs[key]
            if str(pane) not in self.notebook.tabs():
                self.notebook.add(pane, text=label)
            if self.notebook.index(pane) != index:
                self.notebook.insert(index, pane)
            self.notebook.tab(pane, text=label)

    def apply_live_columns(self):
        columns = self.desktop_layout["live_columns"]
        self.grid.configure(displaycolumns=tuple(column for column, _ in columns))
        for column, label in columns:
            self.grid.heading(column, text=label)

    def select_workspace(self, key):
        pane = self.workspace_tabs[key]
        if str(pane) not in self.notebook.tabs():
            self.notebook.add(pane, text=dict(DEFAULT_LAYOUT["tabs"])[key])
        self.notebook.select(pane)

    def refresh_runtime_config(self):
        revision, rules = self.config_store.current("rules")
        if revision != self.rules_revision:
            self.rules_revision, self.runtime_rules = revision, rules
            self.refresh_passing_delays()
            self.countdown_display.configure(rules)
            self.cycle_track_groups.set(rules["cycle_groups"])
            self.select_duration(self.default_time_picker, self.default_time.get() * 60)
            self.race_control_panel.sync_live_timer(force=True)
        revision, layout = self.config_store.current("layout")
        if revision != self.layout_revision:
            self.layout_revision, self.desktop_layout = revision, layout
            self.apply_desktop_layout()
            self.apply_live_columns()

    def change_display_cycle(self):
        try:
            self.config_store.save("rules", {**self.runtime_rules, "cycle_groups": self.cycle_track_groups.get()},
                                   expected=self.rules_revision)
            self.refresh_runtime_config()
        except (ValueError, sqlite3.Error) as error:
            self.cycle_track_groups.set(self.runtime_rules["cycle_groups"])
            messagebox.showerror("Track Timer", str(error), parent=self.root)

    def _build_history_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(parent)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.columnconfigure(0, weight=1)

        ttk.Label(toolbar, text="Recent kart crossings").grid(row=0, column=0, sticky="w")
        ttk.Button(toolbar, text="Replay Time Range", command=self.open_history_replay).grid(
            row=0, column=1, padx=(0, 6), sticky="e"
        )
        ttk.Button(toolbar, text="Refresh", command=lambda: self.refresh_data_tabs(force=True)).grid(
            row=0, column=2, sticky="e"
        )

        columns = ("PassTime", "Hits", "Source")
        self.history_tree = ttk.Treeview(parent, columns=columns, show="tree headings")
        self.history_tree.heading("#0", text="Session / Kart")
        self.history_tree.column("#0", width=285, minwidth=140, stretch=False)
        self.history_signature = None
        widths = {
            "PassTime": 170,
            "Hits": 60,
            "Source": 100,
        }
        for column in columns:
            self.history_tree.heading(column, text=column)
            self.history_tree.column(column, width=widths.get(column, 120), anchor="w")

        self.history_tree.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=self.history_tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.history_tree.configure(yscrollcommand=scrollbar.set)
        horizontal = ttk.Scrollbar(parent, orient="horizontal", command=self.history_tree.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        self.history_tree.configure(xscrollcommand=horizontal.set)

    def open_history_replay(self):
        labels = {tx: self.live_kart_label(tx) for tx in self.kart_numbers}
        sources = {"Track history": (self.database_path, labels, {**labels, **self.kart_names}, None)}
        archive = self.database_path.with_name(DEMO_DATABASE_PATH.name)
        if not archive.is_file():
            archive = DEMO_DATABASE_PATH
        if archive.is_file():
            labels = {tx: f"Kart {number}" for tx, number in self.archived_kart_numbers.items()}
            sources["Imported history"] = (archive, labels, {**labels, **self.archived_kart_names}, "pixel_history")
        drivers = {result["session_id"]: result["driver_assignments"] for result in self.completed_sessions.values()
                   if result.get("driver_assignments")}
        set_ranges = {}
        for result in self.completed_sessions.values():
            if result.get("lap_set"):
                set_ranges.setdefault(result["session_id"], []).append(
                    (result["start_time"], result["end_time"], result["lap_set"]))
        HistoryReplay(self.root, sources, drivers, self.submit_lap_report,
                      join_window=timedelta(minutes=self.runtime_rules["join_minutes"]),
                      set_ranges=set_ranges, save_report=self.save_reconstructed_session)

    def save_reconstructed_session(self, report):
        if not self.store_calendar_results((report,)):
            return False
        self.db_refresh_pending = True
        if report["end_time"].date() == self.race_planner.day:
            self.race_planner.render_slots()
        return True

    def display_countdown(self, race, *, now=None):
        now = datetime.now() if now is None else now
        captured_at = time.monotonic()
        keys = self.current_live_keys(self.kart_rows, race, now)
        live = set(keys)
        timers = {
            group_id: group for group_id, group in self.walk_in_groups.items()
            if not group["finished"] and not group.get("manual_end") and not group.get("lap_target")
            and any(key in live for key in group["karts"].values())
        }
        for group_id, group in timers.items():
            if booked_name := self.group_booking_label(group):
                timers[group_id] = {**group, "name": booked_name}
            elif not self.shared_walk_in(group):
                tx = next(tx for tx, key in group["karts"].items() if key in live)
                timers[group_id] = {**group, "name": self.solo_walk_in_name(tx)}
        race_karts = []
        for key in keys:
            state = self.kart_state[key]
            if state.get("shared_clock"):
                race_karts.append(state["tx"])
            elif state.get("auto_timer"):
                tx = state["tx"]
                name = self.live_kart_label(tx)
                timers[key] = {**state, "name": name, "finished": state["timer_finished"]}
        phase_reading = race
        if race["lap_target"] and (race_karts or race.get("lap_finish_at")):
            completed = min((race["lap_progress"].get(tx, 0) for tx in race["race_karts"]
                             if tx not in race["retired_karts"]), default=0)
            leader = next((tx for tx, *_ in race["standings"] if tx not in race["retired_karts"]), None)
            phase_reading = {**race, "set_laps_completed": completed, "set_laps_max": race["laps"],
                             "lap_leader": self.live_kart_label(leader) if leader is not None else ""}
        reading = self.countdown_display.select(phase_reading, timers, now, captured_at,
                                                race_live=bool(race_karts), rotate=self.cycle_track_groups.get())
        if reading.get("track_idle"):
            lap_groups = [group for group in self.walk_in_groups.values()
                          if group.get("lap_target") and not group["finished"]
                          and any(key in live for key in group["karts"].values())]
            if lap_groups:
                group = min(lap_groups, key=self.group_laps_left)
                reading = self.lap_group_reading(race, group)
            elif race["status"] == "Finished" and race["can_advance"] and "set_laps_completed" in phase_reading:
                reading = phase_reading
        finish = race.get("lap_finish_at")
        recent = (finish, phase_reading) if finish and 0 <= (now - finish).total_seconds() < self.countdown_display.finish_flash else None
        for group in self.walk_in_groups.values():
            finish = group.get("lap_finish_received_at")
            if (group.get("lap_target") and finish and not group.get("manual_end")
                    and 0 <= (now - finish).total_seconds() < self.countdown_display.finish_flash
                    and (recent is None or finish > recent[0])):
                recent = finish, self.lap_group_reading(race, group)
        if recent:
            finish, finished = recent
            reading = self.countdown_display.flash_lap_finish(reading, finished, (now - finish).total_seconds())
        self.track_clock_sample = (race, reading, now, captured_at, keys)
        return reading

    def lap_group_reading(self, race, group):
        target = group["lap_target"]
        contenders = [self.kart_state[key] for key in group["karts"].values() if key in self.kart_state
                      and (self.kart_state[key]["timer_laps"] or not self.kart_state[key].get("timer_reset_pass"))
                      and not self.kart_state[key].get("manual_finish")]
        leader = min(contenders, key=lambda kart: (-len(kart["timer_laps"]), kart["timer_last_pass"], kart["tx"]),
                     default=None)
        return {**race, "track_idle": False, "status": "Running", "phase": self.group_set_label(group),
                "start_seconds": None, "timer_source": group["id"], "lap_target": target,
                "set_laps_completed": target - self.group_laps_left(group),
                "set_laps_max": len(leader["timer_laps"]) if leader else 0,
                "lap_leader": self.live_kart_label(leader["tx"]) if leader else ""}

    def _build_sessions_tab(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        toolbar = ttk.Frame(parent)
        toolbar.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        toolbar.columnconfigure(0, weight=1)
        ttk.Label(toolbar, text="Select a session to print lap times").grid(row=0, column=0, sticky="w")
        ttk.Button(toolbar, text="Print Lap Times", command=self.print_lap_times).grid(
            row=0, column=2, padx=(6, 0), sticky="e"
        )
        ttk.Button(toolbar, text="Extended Report", command=lambda: self.print_lap_times(extended=True)).grid(
            row=0, column=3, padx=(6, 0), sticky="e"
        )
        ttk.Checkbutton(toolbar, text="Colour", variable=self.print_colour).grid(
            row=0, column=4, padx=(8, 0), sticky="e"
        )
        ttk.Button(toolbar, text="Refresh", command=lambda: self.refresh_data_tabs(force=True)).grid(
            row=0, column=1, sticky="e"
        )

        columns = ("Session ID", "Scheduled", "StartTime", "EndTime", "FareHarbor ID", "KartCount", "Karts", "Drivers", "Passes", "Laps")
        self.sessions_tree = ttk.Treeview(parent, columns=columns, show=("tree", "headings"), selectmode="browse")
        self.sessions_tree.heading("#0", text="Name")
        self.sessions_tree.column("#0", width=190, minwidth=120, stretch=False)
        widths = {
            "Session ID": 175,
            "Scheduled": 225,
            "StartTime": 170,
            "EndTime": 170,
            "KartCount": 80,
            "Karts": 240,
            "Passes": 80,
            "Laps": 70,
        }
        for column in columns:
            self.sessions_tree.heading(column, text={"StartTime": "Actual start", "EndTime": "Actual finish"}.get(column, column))
            self.sessions_tree.column(column, width=widths.get(column, 120), anchor="w")

        self.sessions_tree.grid(row=1, column=0, sticky="nsew")
        horizontal = ttk.Scrollbar(parent, orient="horizontal", command=self.sessions_tree.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        self.sessions_tree.configure(xscrollcommand=horizontal.set)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=self.sessions_tree.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.sessions_tree.configure(yscrollcommand=scrollbar.set)

    def _schedule_decoder_check(self):
        try:
            self.ensure_decoder()
        finally:
            self.root.after(DECODER_CHECK_MS, self._schedule_decoder_check)

    def ensure_decoder(self) -> None:
        if self.bridge_is_running():
            self.attached_console_pid = None
            self.console_snapshot = []
            heartbeat = DECODER_OUTBOX / "bridge.status"
            try:
                status = heartbeat.read_text(encoding="utf-8").strip()
                fresh = time.time() - heartbeat.stat().st_mtime < DECODER_HEARTBEAT_TIMEOUT
            except OSError:
                status = "Decoder bridge running · Hardware status unavailable"
            else:
                if not fresh:
                    status = "Decoder bridge running · Heartbeat overdue"
            if self.decoder_mutex_exists("IndoorRacewayDecoderSpare"):
                status += " · Spare ready"
            elif (DECODER_VENDOR_DIR / "Decoder17.dll").is_file():
                self.start_receiver(status)
                return
            self.decoder_status.set(status)
            return
        if self.attached_console_pid is not None or self.attach_existing_console():
            self.decoder_status.set("Reading from the Pixel Decoder Service")
            return
        if not (DECODER_VENDOR_DIR / "Decoder17.dll").is_file():
            self.decoder_status.set("Decoder unavailable · Pixelcom library missing")
            return

        self.start_receiver("Starting the decoder bridge")

    def start_receiver(self, status):
        now = time.monotonic()
        if self.bridge_spawned_at is not None and now - self.bridge_spawned_at < 8:
            self.decoder_status.set(status)
            return
        self.bridge_spawned_at = now
        log = DECODER_OUTBOX / "bridge-error.log"
        try:
            DECODER_OUTBOX.mkdir(parents=True, exist_ok=True)
            if self.bridge_process is not None and self.bridge_process.poll():
                with log.open(encoding="utf-8", errors="replace") as errors:
                    detail = errors.readline(250).strip()
                if detail:
                    status = f"Decoder bridge retrying · {detail}"
            bridge = Path(__file__).with_name("decoder_bridge.ps1")
            with log.open("wb") as errors:
                self.bridge_process = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(bridge), "-Standby"],
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
        except OSError as error:
            status = f"Decoder bridge will retry · {error}"
        self.decoder_status.set(status)

    def bridge_is_running(self):
        return self.decoder_mutex_exists("IndoorRacewayDecoderBridge")

    @staticmethod
    def decoder_mutex_exists(name):
        handle = kernel32.OpenMutexW(0x00100000, False, rf"Local\{name}")
        if not handle:
            return False
        kernel32.CloseHandle(handle)
        return True

    def _schedule_decoder_outbox(self):
        try:
            self.drain_decoder_outbox()
            self.outbox_error = None
        except (OSError, sqlite3.Error) as error:
            if str(error) != self.outbox_error:
                self.outbox_error = str(error)
                self.add_list_item(f"Decoder queue will retry: {error}")
        self.root.after(250, self._schedule_decoder_outbox)

    def drain_decoder_outbox(self, recovering=False):
        entries = []
        for path in sorted(DECODER_OUTBOX.glob("*.hit"))[:250]:
            try:
                with path.open("r", encoding="utf-8") as stream:
                    line = stream.readline().rstrip("\r\n")
                    receipt_epoch = os.fstat(stream.fileno()).st_mtime
            except FileNotFoundError:
                continue
            receipt = datetime.fromtimestamp(receipt_epoch)
            hit = self.parse_hit_line(line, receipt)
            if hit is None:
                path.rename(path.with_suffix(".invalid"))
                if not recovering:
                    self.add_list_item(f"Invalid decoder entry kept at {path.with_suffix('.invalid')}")
                continue
            tx, hits, stamp, precision, original_time = hit
            fresh = receipt_epoch >= self.started_at
            group = self.find_walk_in_group(tx, receipt)
            kart = self.kart_state.get(self.active_session_karts.get(tx), {})
            source = ("walk-in" if group else "lap-race" if self.race_control.phase.laps and not kart.get("auto_timer")
                      else "live" if fresh else "decoder-backlog")
            record = (tx, hits, stamp.isoformat(timespec="milliseconds"), receipt.isoformat(timespec="milliseconds"),
                      int(precision), original_time, None, f"{group['session_id']}:{tx}" if group else None,
                      source, line)
            entries.append((path, record, receipt, receipt_epoch, fresh, hit))
        if not entries:
            return 0

        entries.sort(key=lambda entry: (entry[5][2], entry[3]))
        inserted = []
        with self.db_connection:
            for path, record, receipt, receipt_epoch, fresh, hit in entries:
                result = self.db_connection.execute(INSERT_HITS, record)
                if result.rowcount and (fresh or recovering):
                    inserted.append((result.lastrowid, record[-1], receipt, receipt_epoch, hit[0]))
            for row_id, line, receipt, receipt_epoch, tx in inserted:
                received_monotonic = time.perf_counter() - max(0, time.time() - receipt_epoch)
                if not recovering:
                    self.add_list_item(line)
                reference = self.transponder_pass(line, receipt, received_monotonic, store_hit=False, recovering=recovering)
                if reference:
                    self.db_connection.execute(
                        """UPDATE hits SET session_key=?, source=CASE
                           WHEN ? LIKE 'IR-W-%' THEN 'walk-in' WHEN ? LIKE 'IR-I-%' THEN 'individual' ELSE source END
                           WHERE id=?""", (f"{reference}:{tx}", reference, reference, row_id),
                    )
            if inserted:
                self.save_app_state(within_transaction=True)
        self.db_refresh_pending = True
        for path, *_ in entries:
            path.unlink(missing_ok=True)
        return len(entries)

    def _schedule_output_poll(self) -> None:
        self._poll_output_queue()
        while not self.print_errors.empty():
            error = self.print_errors.get_nowait()
            if self.headless:
                self.add_list_item(f"Print Lap Times: {error}")
            else:
                messagebox.showerror("Print Lap Times", error, parent=self.root)
        self.root.after(100, self._schedule_output_poll)

    def _schedule_console_poll(self) -> None:
        self.poll_existing_console()
        self.root.after(self.get_console_poll_interval_ms(), self._schedule_console_poll)

    def _poll_output_queue(self) -> None:
        while True:
            try:
                line, received_at, received_monotonic = self.output_queue.get_nowait()
            except queue.Empty:
                break

            self.add_list_item(line)
            if "TX:" in line and "HITS:" in line:
                self.transponder_pass(line, received_at, received_monotonic)

    def attach_existing_console(self) -> bool:
        pid = self.find_console_process_id(ATTACH_WINDOW_TITLE)
        if pid is None:
            self.attached_console_pid = None
            self.console_snapshot = []
            return False

        changed = pid != self.attached_console_pid
        self.attached_console_pid = pid

        if changed:
            self.console_snapshot = []
            self._capture_console_output(reset_snapshot=True)

        return self.attached_console_pid is not None

    def poll_existing_console(self) -> None:
        if self.attached_console_pid is not None:
            self._capture_console_output(reset_snapshot=False)

    def _capture_console_output(self, reset_snapshot: bool) -> None:
        if self.attached_console_pid is None:
            return

        try:
            lines = self.read_console_lines(self.attached_console_pid)
        except OSError:
            self.attached_console_pid = None
            self.console_snapshot = []
            return

        if reset_snapshot:
            self.store_historical_console_hits(lines)
            self.console_snapshot = lines
            return

        overlap = self._find_overlap(self.console_snapshot, lines)
        new_lines = lines[overlap:]

        self.console_snapshot = lines

        if new_lines:
            self.fast_poll_until_monotonic = time.perf_counter() + FAST_POLL_HOLD_SECONDS

        for line in new_lines:
            self.output_queue.put((line, datetime.now(), time.perf_counter()))

    def get_console_poll_interval_ms(self) -> int:
        if time.perf_counter() < self.fast_poll_until_monotonic:
            return FAST_CONSOLE_POLL_MS
        return SLOW_CONSOLE_POLL_MS

    @staticmethod
    def _find_overlap(previous: list[str], current: list[str]) -> int:
        max_overlap = min(len(previous), len(current))
        for size in range(max_overlap, 0, -1):
            if previous[-size:] == current[:size]:
                return size
        return 0

    @staticmethod
    def find_console_process_id(title_fragment: str) -> int | None:
        matched_pid: int | None = None
        title_fragment = title_fragment.lower()

        def callback(hwnd: int, _: int) -> bool:
            nonlocal matched_pid
            if not user32.IsWindowVisible(hwnd):
                return True

            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True

            buffer = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buffer, length + 1)
            window_title = buffer.value.strip()
            if title_fragment not in window_title.lower():
                return True

            process_id = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
            matched_pid = int(process_id.value)
            return False

        user32.EnumWindows(EnumWindowsProc(callback), 0)
        return matched_pid

    @staticmethod
    def read_console_lines(process_id: int) -> list[str]:
        if not kernel32.FreeConsole():
            error = ctypes.get_last_error()
            if error not in (0, 6):
                raise OSError(error, "Unable to detach from current console")

        if not kernel32.AttachConsole(process_id):
            raise OSError(ctypes.get_last_error(), f"Unable to attach to console PID {process_id}")

        try:
            handle = kernel32.GetStdHandle(STD_OUTPUT_HANDLE)
            if handle in (None, 0, wintypes.HANDLE(-1).value):
                raise OSError(ctypes.get_last_error(), "Unable to access console output handle")

            info = CONSOLE_SCREEN_BUFFER_INFO()
            if not kernel32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info)):
                raise OSError(ctypes.get_last_error(), "Unable to read console buffer info")

            width = info.dwSize.X
            height = info.dwSize.Y
            if width <= 0 or height <= 0:
                return []

            lines: list[str] = []
            for row in range(height):
                buffer = ctypes.create_unicode_buffer(width)
                chars_read = wintypes.DWORD()
                origin = COORD(0, row)
                if not kernel32.ReadConsoleOutputCharacterW(
                    handle,
                    buffer,
                    width,
                    origin,
                    ctypes.byref(chars_read),
                ):
                    continue

                text = buffer.value[: chars_read.value].rstrip()
                if text:
                    lines.append(text)

            return lines
        finally:
            kernel32.FreeConsole()

    def transponder_pass(self, pass_string: str, received_at: datetime, received_monotonic: float,
                         store_hit=True, recovering=False) -> str | None:
        hit_data = self.parse_hit_line(pass_string, received_at)
        if hit_data is None:
            return

        tx, hits, pass_time, used_source_precision, source_timestamp_text = hit_data
        kart_rearm, set_rearm, _ = passing_delays(self.average_max_pass, self.runtime_rules)
        if hold := self.swap_holds.get(tx):
            if pass_time < hold["last"] + timedelta(seconds=kart_rearm):
                hold["last"] = max(hold["last"], pass_time)
                if store_hit:
                    self.record_hit(tx, hits, pass_time, received_at, used_source_precision, source_timestamp_text,
                                    pass_string, None, f"{hold['session']}:{tx}", "swapped-kart")
                return hold["session"]
            self.swap_holds.pop(tx, None)
        enrolled = tx in self.race_control.lap_karts or tx in self.race_control.timed_karts
        queued = tx in self.queued_drivers
        previous_key = self.active_session_karts.get(tx)
        previous = self.kart_state.get(previous_key, {})
        independent = bool(previous.get("auto_timer") and not previous.get("timer_finished")
                           and pass_time >= previous["start_time"]
                           and countdown_remaining(previous, pass_time) >= timedelta(0))
        group = self.find_walk_in_group(tx, received_at)
        group_kart = self.kart_state.get(group["karts"][tx], {}) if group else {}
        missed_minutes = None
        if group and not group_kart and tx not in group.get("kart_armed_at", {}) and self.join_window_closed(group, pass_time):
            missed_minutes = group["minutes"]
            del group["karts"][tx]
            group = None
        group_running = (group is not None and not group["finished"] and not group.get("manual_end")
                         and not group_kart.get("manual_finish")
                         and (not (end := self.group_end_time(group, pass_time)) or pass_time <= end))
        if group_running or (group and group.get("lap_target") and not group["finished"]):
            assigned = group.get("kart_armed_at", {}).get(tx)
            if not assigned or pass_time >= assigned:
                self.try_rearm_live_group(group, pass_time)
            return self.route_walk_in_crossing(group, hit_data, pass_string, received_at, received_monotonic,
                                               store_hit, recovering)

        race = self.race_control
        if (not independent and previous.get("shared_phase") == race.phase_key and race.status == "Finished"
                and race.record_pass(tx, pass_time, received_monotonic,
                                     self.build_event_key(tx, hits, source_timestamp_text))):
            if store_hit:
                self.record_hit(tx, hits, pass_time, received_at, used_source_precision, source_timestamp_text,
                                pass_string, None, f"{race.session_id}:{tx}", "lap-race" if race.phase.laps else "live")
            return race.session_id

        if not independent and self.race_control.rearm_lap_set(
                tx, pass_time, received_monotonic, set_rearm):
            enrolled = tx in self.race_control.lap_karts or tx in self.race_control.timed_karts
        finished_kart, finished_at = self.last_finished_run(tx, previous, pass_time)
        known_next_set = self.race_control.auto_lap_roster and tx in self.race_control.previous_lap_karts
        explicitly_entered = queued or ((enrolled or known_next_set)
                                        and self.race_control.status in ("Ready", *ACTIVE_RACE)
                                        and previous.get("shared_phase") != self.race_control.phase_key)
        waiting = False
        if finished_kart and not independent and not explicitly_entered:
            last_crossing = max(finished_at, finished_kart.get("post_finish_crossing", finished_at))
            waiting = pass_time < last_crossing + timedelta(seconds=kart_rearm)
            if waiting and pass_time > last_crossing:
                finished_kart["post_finish_crossing"] = pass_time
        retired = tx in self.race_control.retired_karts and self.race_control.status in ACTIVE_RACE
        if waiting or retired:
            reference = finished_kart["display_id"] if waiting else self.race_control.session_id
            if store_hit:
                self.record_hit(tx, hits, pass_time, received_at, used_source_precision, source_timestamp_text,
                                pass_string, None, f"{reference}:{tx}", "finished-kart")
            return reference
        lap_target = self.race_control.phase.laps
        existing_lap_entry = self.race_control.passes.get(tx)
        lap_complete = bool(lap_target and existing_lap_entry and existing_lap_entry[1] >= lap_target)
        auto_entry = self.race_control.auto_lap_roster and any(tx == kart for kart, *_ in self.walk_in_fleet)
        individual_queued = queued and ((not enrolled and not auto_entry) or self.race_control.status == "Finished")
        booked_entry = (not individual_queued and not independent and not lap_target
                        and self.race_control.booking_key and self.race_control.phase.name.startswith("Race")
                        and not self.race_control.timed_karts and self.race_control.status == "Running"
                        and 0 <= received_monotonic - self.race_control.started_at < self.runtime_rules["join_minutes"] * 60
                        and any(tx == kart for kart, *_ in self.walk_in_fleet))
        if missed_minutes is not None or (not booked_entry and
                self.can_join_automatic_group(tx, enrolled, independent, individual_queued)):
            default_minutes = self.default_time.get()
            if self.race_control.status == "Ready" and self.race_control.name == "Open session":
                clock_seconds = self.race_control.phase.clock_seconds
                if clock_seconds is not None:
                    default_minutes = clock_seconds / 60
            assigned_minutes = self.queued_drivers.get(tx, {}).get("minutes") or missed_minutes
            group = self.join_automatic_group(tx, pass_time, received_at, assigned_minutes or default_minutes,
                                              use_next_duration=assigned_minutes is None)
            return self.route_walk_in_crossing(group, hit_data, pass_string, received_at, received_monotonic,
                                               store_hit, recovering)
        managed = not independent and not individual_queued and self.race_control.record_pass(
            tx, pass_time, received_monotonic, self.build_event_key(tx, hits, source_timestamp_text),
            allow_open_start=not self.timer_enabled.get(),
            lap_entry_seconds=self.runtime_rules["join_minutes"] * 60 if auto_entry else 0,
            allow_timed_entry=bool(booked_entry),
        )
        if (not managed and not independent and not individual_queued
                and (lap_target or (self.race_control.clock_held and not self.timer_enabled.get()))):
            reference = self.race_control.session_id if lap_target and tx in self.race_control.lap_karts else None
            if store_hit:
                self.record_hit(tx, hits, pass_time, received_at, used_source_precision,
                                source_timestamp_text, pass_string, None, f"{reference}:{tx}" if reference else None,
                                "lap-race" if lap_target else "live")
            return reference
        phase = self.race_control.phase_key
        shared_key = f"race:{phase}:{tx}"
        if previous.get("shared_phase") == phase:
            shared_key = previous_key
        finished_shared = (not independent and not individual_queued and not managed and shared_key in self.kart_state
                           and self.race_control.status == "Finished")
        individual_start = not managed and not finished_shared and (individual_queued or not lap_target)
        previous_session = self.current_session_id
        if managed or finished_shared:
            session_key = shared_key
        elif independent:
            session_key = previous_key
        elif individual_queued or (individual_start and finished_kart is previous):
            self.resolve_session_key(tx, received_monotonic)
            session_key = f"individual:{uuid4().hex}:{tx}"
        else:
            session_key = self.resolve_session_key(tx, received_monotonic)
        if not finished_shared:
            self.active_session_karts[tx] = session_key
        if previous_session != self.current_session_id or not self.live_session_ref:
            self.live_session_ref = session_reference("T", pass_time, stable=True)
        existing = self.kart_state.get(session_key, {})
        session_id = existing.get("session_id", self.current_session_id)
        if managed or finished_shared:
            session_ref = self.race_control.session_id
        else:
            session_ref = existing.get("display_id") or (
                session_reference("I", pass_time) if individual_start else self.live_session_ref
            )
        if store_hit:
            self.record_hit(
                tx=tx,
                hits=hits,
                pass_time=pass_time,
                received_at=received_at,
                used_source_precision=used_source_precision,
                source_timestamp_text=source_timestamp_text,
                raw_line=pass_string,
                session_id=int(session_id),
                session_key=f"{session_ref}:{tx}",
                source="lap-race" if lap_target and not independent else "individual" if individual_start else "live",
            )
        if not finished_shared and not lap_complete:
            self.update_kart_from_hit(
                session_key,
                tx,
                hits,
                pass_time,
                received_monotonic,
                used_source_precision,
                source_timestamp_text,
                managed=managed,
                recovering=recovering,
                individual_start=individual_start,
                display_ref=session_ref,
            )
        return session_ref

    def parse_hit_line(
        self, pass_string: str, received_at: datetime
    ) -> tuple[str, int, datetime, bool, str] | None:
        match = TX_HIT_PATTERN.match(pass_string.strip())
        if not match:
            return None

        tx = match.group("tx")
        hits_text = match.group("hits")
        timestamp_text = match.group("timestamp")
        if tx is None or hits_text is None:
            return None

        pass_time, used_source_precision = self.resolve_pass_time(timestamp_text, received_at)
        return tx, int(hits_text), pass_time, used_source_precision, timestamp_text

    @staticmethod
    def resolve_pass_time(timestamp_text: str, received_at: datetime) -> tuple[datetime, bool]:
        if "." in timestamp_text:
            return datetime.strptime(timestamp_text, "%d/%m/%Y %I:%M:%S.%f %p"), True

        base_time = datetime.strptime(timestamp_text, "%d/%m/%Y %I:%M:%S %p")
        return base_time.replace(microsecond=received_at.microsecond), False

    def update_kart_from_hit(
        self,
        session_key: str,
        tx: str,
        hits: int,
        pass_time: datetime,
        received_monotonic: float,
        used_source_precision: bool,
        source_timestamp_text: str,
        managed=False,
        walk_in=None,
        recovering=False,
        individual_start=False,
        display_ref=None,
    ) -> None:
        state = self.kart_state.get(session_key)
        if state is None:
            driver = self.queued_drivers.pop(tx, {})
            if driver and managed:
                self.race_control.assign_driver(tx, driver["name"], driver.get("profile_id"), self.race_control.phase_key)
            state = {
                "session_id": self.current_session_id,
                "display_id": walk_in["session_id"] if walk_in else display_ref or self.live_session_ref,
                "display_group": walk_in["name"] if walk_in else self.race_control.entry_groups.get(tx, "") if managed else "",
                "tx": tx,
                "start_time": walk_in["start_time"] if walk_in else pass_time,
                "first_crossing": pass_time,
                "session_minutes": walk_in["minutes"] if walk_in else driver.get("minutes") or self.default_time.get(),
                "driver": driver if not managed else {},
                "paused_at": walk_in.get("paused_at") if walk_in else None,
                "paused_seconds": walk_in.get("paused_seconds", 0) if walk_in else 0,
                "auto_timer": walk_in is None and not managed and (individual_start or self.timer_enabled.get()),
                "individual_clock": individual_start,
                "walk_in": walk_in is not None,
                "shared_clock": managed,
                "shared_phase": self.race_control.phase_key if managed else None,
                "timer_finished": False,
                "timer_laps": [],
                "timer_last_pass": pass_time,
                "timer_last_event": self.build_event_key(tx, hits, source_timestamp_text),
                "last_seen": pass_time,
                "last_monotonic": received_monotonic,
                "last_used_source_precision": used_source_precision,
                "last_event_key": self.build_event_key(tx, hits, source_timestamp_text),
                "last_hits": hits,
                "laps": 0,
                "best_lap": None,
                "last_lap": None,
            }
            self.kart_state[session_key] = state
            if not recovering:
                self.add_dgv_item(session_key)
                self.refresh_kart_row(session_key)
                self.race_control_panel.sync_live_timer(force=True)
            return

        previous_seen = state["last_seen"]
        if not isinstance(previous_seen, datetime):
            previous_seen = pass_time

        event_key = self.build_event_key(tx, hits, source_timestamp_text)
        if event_key == state.get("last_event_key") or pass_time <= previous_seen:
            return

        if state.pop("replacement_waiting", False):
            state["first_crossing"] = pass_time
            if state.get("auto_timer"):
                state["start_time"] = pass_time
        if managed:
            state["auto_timer"] = False
            if state.get("shared_phase") != self.race_control.phase_key:
                state.pop("display_group", None)
            state["shared_clock"] = True
            state["shared_phase"] = self.race_control.phase_key
            state["display_id"] = self.race_control.session_id
        elif not state.get("shared_clock") and not state.get("timer_finished"):
            self.record_kart_lap(state, pass_time, event_key, use_laps=bool(walk_in and walk_in.get("lap_target")))

        lap_duration = pass_time - previous_seen
        state["last_lap"] = lap_duration
        best_lap = state["best_lap"]
        if best_lap is None or lap_duration < best_lap:
            state["best_lap"] = lap_duration
        state["laps"] = int(state["laps"]) + 1
        state["position_laps"] = [*state.get("position_laps", ())[-4:], lap_duration.total_seconds()]

        state["last_hits"] = hits
        state["last_seen"] = pass_time
        state["last_monotonic"] = received_monotonic
        state["last_used_source_precision"] = used_source_precision
        state["last_event_key"] = event_key
        if not recovering:
            self.refresh_kart_row(session_key)

    @staticmethod
    def build_event_key(tx: str, hits: int, source_timestamp_text: str) -> str:
        return f"{tx}|{hits}|{source_timestamp_text}"

    def resolve_session_key(self, tx: str, received_monotonic: float) -> str:
        gap_seconds = self.session_gap_minutes.get() * 60
        if self.last_session_hit_monotonic is None:
            self.current_session_id += 1
            self.active_session_karts = {kart: key for kart, key in self.active_session_karts.items()
                                         if self.kart_state.get(key, {}).get("shared_clock")}
        elif received_monotonic - self.last_session_hit_monotonic > gap_seconds:
            self.current_session_id += 1
            self.active_session_karts = {kart: key for kart, key in self.active_session_karts.items()
                                         if self.kart_state.get(key, {}).get("shared_clock") or
                                         (self.kart_state.get(key, {}).get("auto_timer") and
                                          not self.kart_state[key].get("timer_finished") and
                                          countdown_remaining(self.kart_state[key], datetime.now()) > timedelta(0))}

        self.last_session_hit_monotonic = received_monotonic

        session_key = self.active_session_karts.get(tx)
        if session_key is None or self.kart_state.get(session_key, {}).get("shared_clock"):
            session_key = f"{self.current_session_id}:{tx}"
            self.active_session_karts[tx] = session_key

        return session_key

    def initialize_database(self) -> None:
        initialize_feedback(self.db_connection)
        self.db_connection.execute("PRAGMA journal_mode=WAL")
        initialize_driver_profiles(self.db_connection)
        self.db_connection.execute(
            "CREATE TABLE IF NOT EXISTS timing_app_state (id INTEGER PRIMARY KEY, state TEXT NOT NULL)"
        )
        self.db_connection.execute(
            "CREATE TABLE IF NOT EXISTS automatic_print_receipts (job_id TEXT PRIMARY KEY)"
        )
        self.db_connection.execute(
            "CREATE TABLE IF NOT EXISTS automatic_print_jobs (job_id TEXT PRIMARY KEY, report TEXT NOT NULL)"
        )
        self.db_connection.execute(
            "CREATE TABLE IF NOT EXISTS completed_sessions (result_id TEXT PRIMARY KEY, result TEXT NOT NULL)"
        )
        initialize_history_groups(self.db_connection)
        self.db_connection.execute(
            "CREATE TABLE IF NOT EXISTS track_layout (id INTEGER PRIMARY KEY, layout TEXT NOT NULL, trace BLOB)"
        )
        self.db_connection.execute(
            """
            CREATE TABLE IF NOT EXISTS hits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tx TEXT NOT NULL,
                hits INTEGER NOT NULL,
                pass_time TEXT NOT NULL,
                received_at TEXT NOT NULL,
                used_source_precision INTEGER NOT NULL,
                source_timestamp_text TEXT,
                session_id INTEGER,
                session_key TEXT,
                source TEXT NOT NULL,
                raw_line TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(tx, pass_time, hits, raw_line)
            )
            """
        )
        self.db_connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_hits_pass_time ON hits(pass_time)"
        )
        self.db_connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_hits_tx_pass_time ON hits(tx, pass_time)"
        )
        self.db_connection.execute(
            """
            CREATE TABLE IF NOT EXISTS fleet_karts (
                pixel_id INTEGER PRIMARY KEY, kart_number INTEGER NOT NULL, name TEXT NOT NULL,
                active INTEGER NOT NULL, operational INTEGER
            )
            """
        )
        self.db_connection.execute(
            """
            CREATE TABLE IF NOT EXISTS fleet_transponders (
                pixel_id INTEGER PRIMARY KEY, pixel_kart_id INTEGER NOT NULL REFERENCES fleet_karts(pixel_id),
                tx TEXT NOT NULL, kind TEXT NOT NULL
            )
            """
        )
        self.db_connection.commit()

    def ensure_hit_metadata_columns(self) -> None:
        columns = {
            row[1] for row in self.db_connection.execute("PRAGMA table_info(hits)").fetchall()
        }
        if "source_timestamp_text" not in columns:
            self.db_connection.execute("ALTER TABLE hits ADD COLUMN source_timestamp_text TEXT")
            self.db_connection.commit()

    def backfill_hit_metadata(self) -> None:
        rows = self.db_connection.execute(
            "SELECT id, raw_line, received_at FROM hits WHERE source_timestamp_text IS NULL OR source_timestamp_text = ''"
        ).fetchall()
        if not rows:
            return

        updates: list[tuple[str, int]] = []
        for row in rows:
            received_at_text = row["received_at"]
            try:
                received_at = datetime.fromisoformat(received_at_text)
            except ValueError:
                received_at = datetime.now()

            parsed = self.parse_hit_line(row["raw_line"], received_at)
            if parsed is None:
                continue

            _, _, _, _, source_timestamp_text = parsed
            updates.append((source_timestamp_text, int(row["id"])))

        if updates:
            self.db_connection.executemany(
                "UPDATE hits SET source_timestamp_text = ? WHERE id = ?",
                updates,
            )
            self.db_connection.commit()

    def record_hit(
        self,
        tx: str,
        hits: int,
        pass_time: datetime,
        received_at: datetime,
        used_source_precision: bool,
        source_timestamp_text: str,
        raw_line: str,
        session_id: int | None,
        session_key: str | None,
        source: str,
    ) -> None:
        self.record_hits_batch(
            [
                (
                tx,
                hits,
                pass_time.isoformat(timespec="milliseconds"),
                received_at.isoformat(timespec="milliseconds"),
                int(used_source_precision),
                source_timestamp_text,
                session_id,
                session_key,
                source,
                raw_line,
                )
            ]
        )

    def record_hits_batch(self, records: list[tuple[object, ...]]) -> None:
        if not records:
            return

        self.db_write_queue.put(records)

    def get_latest_stored_hit_reference(self) -> tuple[str, str] | None:
        row = self.db_connection.execute(
            """
            SELECT raw_line, pass_time
            FROM hits
            WHERE source IN ('history-import', 'live')
            ORDER BY pass_time DESC, id DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        return str(row["raw_line"]), str(row["pass_time"])

    def store_historical_console_hits(self, lines: list[str]) -> None:
        latest_reference = self.get_latest_stored_hit_reference()
        start_index = 0
        if latest_reference is not None:
            latest_raw_line, latest_pass_time = latest_reference
            for index in range(len(lines) - 1, -1, -1):
                if lines[index] == latest_raw_line:
                    start_index = index + 1
                    break
            else:
                for index, line in enumerate(lines):
                    hit_data = self.parse_hit_line(line, datetime.now())
                    if hit_data is None:
                        continue
                    _, _, pass_time, _, _ = hit_data
                    if pass_time.isoformat(timespec="milliseconds") >= latest_pass_time:
                        start_index = index
                        break
                else:
                    start_index = len(lines)

        records: list[tuple[object, ...]] = []
        for line in lines[start_index:]:
            if "TX:" not in line or "HITS:" not in line:
                continue

            hit_data = self.parse_hit_line(line, datetime.now())
            if hit_data is None:
                continue

            tx, hits, pass_time, used_source_precision, source_timestamp_text = hit_data
            records.append(
                (
                    tx,
                    hits,
                    pass_time.isoformat(timespec="milliseconds"),
                    pass_time.isoformat(timespec="milliseconds"),
                    int(used_source_precision),
                    source_timestamp_text,
                    None,
                    None,
                    "history-import",
                    line,
                )
            )

        self.record_hits_batch(records)

    def start_db_worker(self) -> None:
        self.db_worker = threading.Thread(target=self.db_worker_loop, daemon=True)
        self.db_worker.start()

    def db_worker_loop(self) -> None:
        connection = sqlite3.connect(self.database_path)
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            while True:
                records = self.db_write_queue.get()
                if records is None:
                    break

                connection.executemany(INSERT_HITS, records)
                connection.commit()
                self.db_refresh_pending = True
        finally:
            connection.close()

    def _schedule_data_tab_refresh(self) -> None:
        if self.db_refresh_pending:
            self.db_refresh_pending = False
            self.refresh_data_tabs(force=True)
        self.root.after(500, self._schedule_data_tab_refresh)

    def refresh_data_tabs(self, force: bool = False) -> None:
        now = time.perf_counter()
        if not force and now - self.last_data_refresh_monotonic < 1.0:
            return

        self.last_data_refresh_monotonic = now
        self.refresh_history_tree()
        self.refresh_sessions_tree()
        self.refresh_visible_kart_manager()

    def refresh_history_tree(self) -> None:
        if not hasattr(self, "history_tree"):
            return

        rows = self.db_connection.execute(
            """
            SELECT hits.id, tx, pass_time, hits, session_key, source, regroup.result_id AS regrouped
            FROM hits LEFT JOIN history_group_hits regroup ON regroup.dataset='main' AND regroup.hit_id=hits.id
            ORDER BY pass_time DESC, hits.id DESC
            LIMIT 300
            """
        ).fetchall()

        signature = (self.session_gap_minutes.get(), tuple(self.kart_numbers.items()),
                     tuple((row["id"], row["session_key"], row["regrouped"]) for row in rows))
        if signature == self.history_signature:
            return
        self.history_signature = signature
        tree = self.history_tree
        selection = tree.selection()
        roots = tree.get_children()
        expanded = {item: tree.item(item, "open") for root in roots for item in (root, *tree.get_children(root))}
        groups = {}
        previous = None
        estimated = None
        gap = timedelta(minutes=self.session_gap_minutes.get())
        for row in reversed(rows):
            stamp = datetime.fromisoformat(row["pass_time"])
            reference = row["session_key"]
            if row["regrouped"]:
                key = row["regrouped"]
            elif reference and reference.startswith(("IR-", "race:", "walk-in:")):
                key = reference.rsplit(":", 1)[0]
            else:
                if previous is None or stamp - previous > gap:
                    estimated = f"estimated:{row['id']}"
                key = estimated
                previous = stamp
            groups.setdefault(key, []).append(row)

        if roots:
            tree.delete(*roots)
        sessions = sorted(groups.items(), key=lambda item: item[1][-1]["pass_time"], reverse=True)
        for session_index, (key, hits) in enumerate(sessions):
            first = self.format_summary_datetime(datetime.fromisoformat(hits[0]["pass_time"]))
            label = key if key.startswith("IR-") else "Estimated session" if key.startswith("estimated:") else "Recorded session"
            if key in self.completed_sessions and key.startswith("history-group:"):
                label = self.completed_sessions[key]["session_name"]
            session_node = f"history:{key}"
            tree.insert("", "end", iid=session_node, text=f"{label} · {first}", open=expanded.get(session_node, session_index == 0))
            karts = {}
            for hit in reversed(hits):
                karts.setdefault(hit["tx"], []).append(hit)
            for tx, passes in karts.items():
                kart_node = f"{session_node}:kart:{tx}"
                number = self.kart_numbers.get(tx, self.archived_kart_numbers.get(tx))
                kart = f"Kart {number}" if number is not None else "Unassigned"
                tree.insert(session_node, "end", iid=kart_node, text=f"{kart} · {len(passes)} hits",
                            open=expanded.get(kart_node, False))
                for hit in passes:
                    tree.insert(kart_node, "end", iid=f"hit:{hit['id']}",
                                values=(self.format_summary_datetime(datetime.fromisoformat(hit["pass_time"])),
                                        hit["hits"], hit["source"]))
        tree.selection_set([item for item in selection if tree.exists(item)])

    def refresh_sessions_tree(self) -> None:
        if not hasattr(self, "sessions_tree"):
            return

        tree = self.sessions_tree
        selected = tree.selection()
        expanded = {item for item in tree.get_children() if tree.item(item, "open")}
        tree.delete(*tree.get_children())

        rows = self.db_connection.execute(
            """
            SELECT tx, hits, pass_time, source_timestamp_text FROM (
                SELECT id, tx, hits, pass_time, source_timestamp_text
                FROM hits
                WHERE source_timestamp_text IS NOT NULL AND source_timestamp_text != ''
                  AND source NOT IN ('pixel_history', 'walk-in', 'lap-race', 'individual', 'finished-kart')
                  AND NOT EXISTS (SELECT 1 FROM history_group_hits regroup WHERE regroup.dataset='main' AND regroup.hit_id=hits.id)
                ORDER BY pass_time DESC, id DESC
                LIMIT 5000
            )
            ORDER BY pass_time, id
            """
        ).fetchall()

        sessions = sorted(
            self.derive_sessions(rows)[-300:] + self.archived_sessions + list(self.completed_sessions.values()),
            key=lambda session: session["start_time"],
        )
        bookings = {result_id: (f"{self.format_summary_datetime(datetime.fromisoformat(f'{day}T{clock}'))} · {name}", identity)
                    for result_id, day, clock, name, identity in self.db_connection.execute("""
                    SELECT r.result_id,b.race_date,b.slot_start,b.race_name,r.fareharbor_id FROM booking_results r
                    JOIN race_bookings b ON b.race_date=r.race_date AND b.slot_start=r.slot_start""")}
        self.summary_sessions = {
            session.get("archive_id") or session.get("result_id") or session["start_time"].isoformat(): session
            for session in sessions
        }
        self.session_history_totals = {}
        children = defaultdict(list)
        scope_by_row = {}
        for row_id, session in self.summary_sessions.items():
            scope, set_number = self.set_report_scope(session)
            if scope:
                children[scope].append((set_number, row_id))
                scope_by_row[row_id] = scope
        totals = {scope: f"walk-in:{scope}" for scope in children if f"walk-in:{scope}" in self.summary_sessions}
        scope_by_row.update((row_id, scope) for scope, row_id in totals.items())

        def insert(row_id, session, parent="", label=None, shared_session=None, shared_booking=("", "")):
            booking = bookings.get(row_id, ("", ""))
            scheduled, booking_id = ("", "") if booking == shared_booking and parent else booking
            tree.insert(
                parent,
                tk.END,
                iid=row_id,
                text=(session.get("session_name") or "Session") if label is None else label,
                open=row_id in expanded,
                values=(
                    "" if session["session_id"] == shared_session else session["session_id"],
                    scheduled,
                    self.format_summary_datetime(session["start_time"]),
                    self.format_summary_datetime(session["end_time"]),
                    booking_id,
                    session["kart_count"],
                    session["karts"],
                    ", ".join(session.get("drivers", ())),
                    session["passes"],
                    session["laps"],
                ),
            )

        displayed = set()
        for row_id, session in self.summary_sessions.items():
            scope = scope_by_row.get(row_id)
            if scope is None:
                insert(row_id, session)
                continue
            if scope in displayed:
                continue
            displayed.add(scope)
            sets = sorted(children[scope])
            parent_id = totals.get(scope)
            if parent_id is None:
                parent_id = f"history-series:{scope}"
                total = self.session_history_total([self.summary_sessions[child] for _, child in sets])
                self.session_history_totals[parent_id] = total
            else:
                total = self.summary_sessions[parent_id]
            if parent_id not in bookings:
                linked = {bookings[child] for _, child in sets if child in bookings}
                if len(linked) == 1:
                    bookings[parent_id] = linked.pop()
            count = len(sets)
            name = total.get("session_name") or "Lap race"
            insert(parent_id, total, label=f"{name} · {count} {'set' if count == 1 else 'sets'}")
            for number, child in sets:
                report = self.summary_sessions[child]
                label = "Final" if report.get("session_name", "").endswith(" / Final") else f"Set {number}"
                insert(child, report, parent_id, label, shared_session=total["session_id"],
                       shared_booking=bookings.get(parent_id, ("", "")))
        if selected and tree.exists(selected[0]):
            tree.selection_set(selected[0])
            tree.focus(selected[0])

    def session_history_total(self, reports):
        laps = defaultdict(list)
        drivers = dict.fromkeys(driver for report in reports for driver in report.get("drivers", ()))
        assignments = {}
        for report in reports:
            for tx, times in report["lap_times"].items():
                laps[tx].extend(times)
            assignments.update(report.get("driver_assignments", {}))
        first = reports[0]
        name = first.get("session_name", "")
        name = re.sub(r" (?:- |/ )(?:Set \d+|Final)$", "", name)
        return {
            "session_id": first["session_id"], "session_name": name or "Lap race",
            "start_time": min(report["start_time"] for report in reports),
            "end_time": max(report["end_time"] for report in reports),
            "lap_times": dict(laps), "laps": sum(map(len, laps.values())),
            "passes": sum(report["passes"] for report in reports),
            "kart_count": len(laps),
            "karts": ", ".join(self.result_kart_label(tx, False) or "Unassigned" for tx in laps),
            "drivers": tuple(drivers), "driver_assignments": assignments,
        }

    def load_pixel_archive(self):
        archive_path = self.database_path.with_name(DEMO_DATABASE_PATH.name)
        if not archive_path.is_file():
            archive_path = DEMO_DATABASE_PATH
        if not archive_path.is_file():
            return [], {}, {}
        with closing(sqlite3.connect(archive_path.as_uri() + "?mode=ro", uri=True)) as archive:
            archive.row_factory = sqlite3.Row
            rebuilt = {row[0] for row in self.db_connection.execute(
                "SELECT hit_id FROM history_group_hits WHERE dataset='archive'")}
            rows = archive.execute(
                """SELECT id, tx, hits, pass_time, source_timestamp_text FROM hits
                   WHERE source='pixel_history' AND source_timestamp_text IS NOT NULL
                   ORDER BY pass_time, id"""
            )
            sessions = self.derive_sessions([row for row in rows if row["id"] not in rebuilt], gap_minutes=5)
            karts = dict(archive.execute("SELECT tx, kart_number FROM demo_karts"))
            columns = {row[1] for row in archive.execute("PRAGMA table_info(demo_karts)")}
            names = dict(archive.execute(
                "SELECT tx, kart_name FROM demo_karts WHERE kart_name IS NOT NULL"
            )) if "kart_name" in columns else {}
        for session in sessions:
            session["archive_id"] = "pixel_" + session["start_time"].isoformat()
            session["session_id"] = session_reference("P", session["start_time"], stable=True)
            session["session_name"] = "PixelTiming history"
        return sessions, karts, names

    def open_tracker_session(self, row_id):
        if not self.sessions_tree.exists(row_id):
            self.refresh_sessions_tree()
        self.select_workspace("sessions")
        self.sessions_tree.selection_set(row_id)
        self.sessions_tree.focus(row_id)
        self.sessions_tree.see(row_id)

    def result_kart_label(self, tx, archived):
        names = self.archived_kart_names if archived else self.kart_names
        numbers = self.archived_kart_numbers if archived else self.kart_numbers
        return names.get(tx) or (f"Kart {numbers[tx]}" if tx in numbers else "")

    def live_kart_label(self, tx):
        if tx in self.kart_display_labels:
            return self.kart_display_labels[tx]
        name = self.kart_names.get(tx, "").strip()
        number = self.kart_numbers.get(tx)
        return name or (f"Kart {number}" if number is not None else "Unassigned")

    def restore_signup(self):
        saved = self.db_connection.execute("SELECT host,port,token FROM customer_signup WHERE id=1 AND enabled=1").fetchone()
        if saved:
            try:
                self.signup_server = DriverSignupServer(saved[0], self.database_path, port=saved[1], token=saved[2])
            except (OSError, ValueError) as error:
                self.add_list_item(f"Customer signup on port {saved[1]} is unavailable: {error}")

    def ensure_customer_signup(self):
        if self.signup_server is None:
            saved = self.db_connection.execute("SELECT host,port,token FROM customer_signup WHERE id=1").fetchone()
            host = (saved[0] if saved else "") or find_lan_address()
            port, token = (saved[1], saved[2]) if saved else (CUSTOMER_SIGNUP_PORT, None)
            try:
                self.signup_server = DriverSignupServer(host, self.database_path, port=port, token=token)
                with self.db_connection:
                    self.db_connection.execute(
                        """INSERT INTO customer_signup (id, host, port, token, enabled) VALUES (1, ?, ?, ?, 1)
                           ON CONFLICT(id) DO UPDATE SET host=excluded.host, port=excluded.port,
                               token=excluded.token, enabled=1""", (host, port, self.signup_server.token),
                    )
            except (OSError, sqlite3.Error, ValueError) as error:
                if self.signup_server:
                    self.signup_server.close()
                    self.signup_server = None
                messagebox.showerror("Customer Signup QR", f"Unable to start customer signup on port {port}.\n{error}",
                                     parent=self.root)
                return
        return self.signup_server.registration_url

    def show_customer_signup(self):
        url = self.ensure_customer_signup()
        if url:
            self.show_qr_label("Customer Signup QR", url, "Join the venue Wi-Fi and scan with an iPhone or Android camera.",
                               "Indoor-Raceway-Driver-Signup.png", "signup_qr", show_address=True)

    def show_qr_label(self, title, payload, detail, filename, window_key, *, show_address=False):
        qr = qr_png(payload, scale=7)
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        panel = ttk.Frame(dialog, padding=16)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=detail).pack()
        photo = tk.PhotoImage(master=dialog, data=b64encode(qr), format="png")
        picture = ttk.Label(panel, image=photo)
        picture.image = photo
        picture.pack(pady=12)
        if show_address:
            address = ttk.Entry(panel, width=64)
            address.insert(0, payload)
            address.configure(state="readonly")
            address.pack(fill="x")

        def save():
            file = filedialog.asksaveasfilename(parent=dialog, defaultextension=".png",
                                                initialfile=filename,
                                                filetypes=[("PNG image", "*.png")])
            if file:
                try:
                    Path(file).write_bytes(qr)
                except OSError as error:
                    messagebox.showerror("Customer Signup QR", str(error), parent=dialog)

        ttk.Button(panel, text="Save QR", command=save).pack(pady=(8, 0))
        self.remember_window(dialog, window_key)

    def show_venue_tags(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Helmet and Kart QR Codes")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=12)
        form.pack(fill="both", expand=True)
        kind = ttk.Combobox(form, values=("Helmets", "Karts"), state="readonly")
        kind.pack(fill="x")
        kind.current(0)
        roster = tk.Listbox(form, width=36, height=10, exportselection=False)
        roster.pack(fill="both", expand=True, pady=8)
        tags = []

        def refresh(event=None):
            roster.delete(0, "end")
            if kind.get() == "Helmets":
                tags[:] = self.db_connection.execute("SELECT name,tag FROM helmet_tags ORDER BY name").fetchall()
            else:
                tags[:] = [(f"Kart {kart['number']}", kart["id"]) for kart in self.phone_fleet if kart["active"]]
            for label, _ in tags:
                roster.insert("end", label)

        def create_helmet():
            name = simpledialog.askstring("Add Helmet", "Helmet label or number", parent=dialog)
            if not name or not name.strip():
                return
            with self.db_connection:
                self.db_connection.execute("INSERT OR IGNORE INTO helmet_tags (tag,name) VALUES (?,?)",
                                           (uuid4().hex, name.strip()[:48]))
            kind.current(0)
            refresh()

        def show():
            selection = roster.curselection()
            if not selection:
                return
            label, tag = tags[selection[0]]
            if kind.get() == "Helmets":
                url = self.ensure_customer_signup()
                if not url:
                    return
                payload = f"{url}/helmet/{tag}"
            else:
                with self.db_connection:
                    self.db_connection.execute("INSERT OR IGNORE INTO kart_tags (kart_id,tag) VALUES (?,?)", (tag, uuid4().hex))
                payload = KART_QR_PREFIX + self.db_connection.execute("SELECT tag FROM kart_tags WHERE kart_id=?", (tag,)).fetchone()[0]
            filename = re.sub(r"[^a-zA-Z0-9_-]+", "-", label)
            self.show_qr_label(label, payload, label, f"Indoor-Raceway-{filename}.png", "venue_qr")

        kind.bind("<<ComboboxSelected>>", refresh)
        ttk.Button(form, text="Add Helmet", command=create_helmet).pack(side="left")
        ttk.Button(form, text="Show QR", command=show).pack(side="right")
        refresh()
        self.remember_window(dialog, "venue_tags")

    def stop_signup(self):
        if self.signup_server:
            self.signup_server.close()
            self.signup_server = None
        with self.db_connection:
            self.db_connection.execute("UPDATE customer_signup SET enabled=0 WHERE id=1")

    def link_desktop_driver(self):
        phase = self.race_control.phase_key
        selected = choose_profiles(self.root, self.db_connection, multiple=False)
        if selected:
            try:
                code, name = next(iter(selected.items()))
                self.race_control.link_driver(code, name, phase)
                messagebox.showinfo("Link Driver to Race", f"Linked {name} to this race.", parent=self.root)
            except ValueError as error:
                messagebox.showerror("Link Driver to Race", str(error), parent=self.root)

    def assign_selected_driver(self, entry_key=None):
        selected = set(self.grid.selection())
        keys = [key for key, item in self.kart_rows.items() if item in selected]
        if entry_key is None and len(keys) != 1:
            self.choose_grid_driver()
            return
        key = entry_key or keys[0]
        kart = self.kart_state.get(key)
        tx = kart["tx"] if kart else key.split(":", 1)[1]
        shared = kart.get("shared_clock") if kart else key.startswith("grid:")
        phase = self.race_control.phase_key
        drivers, profiles, assignments = self.race_control.driver_roster()
        existing = assignments.get(tx, {}) if shared else kart.get("driver", {}) if kart else self.queued_drivers.get(tx, {})
        dialog = tk.Toplevel(self.root)
        dialog.title("Assign Driver")
        dialog.transient(self.root)
        panel = ttk.Frame(dialog, padding=14)
        panel.pack(fill="both", expand=True)
        label = self.live_kart_label(tx)
        ttk.Label(panel, text=label).pack(anchor="w")
        options = tuple(dict.fromkeys((*drivers, *profiles.values()))) if shared else ()
        name = ttk.Combobox(panel, values=options, width=34)
        name.pack(fill="x", pady=6)
        name.set(existing.get("name", ""))
        if existing.get("assigned_via") and existing.get("assigned_at"):
            assigned = self.format_summary_datetime(datetime.fromisoformat(existing["assigned_at"]))
            ttk.Label(panel, text=f"{existing['assigned_via']} · {assigned}").pack(anchor="w")
        selected_profile = dict(existing)

        def select():
            profile = choose_profiles(dialog, self.db_connection, multiple=False)
            if profile:
                code, driver_name = next(iter(profile.items()))
                selected_profile.update(profile_id=code, name=driver_name)
                name.set(driver_name)

        def save():
            text = " ".join(name.get().split())
            code = selected_profile.get("profile_id") if text == selected_profile.get("name") else None
            if not code:
                matches = [profile for profile, driver in profiles.items() if text == driver] if shared else []
                if len(matches) == 1:
                    code = matches[0]
            try:
                if len(text) > 121:
                    raise ValueError("Enter a driver name up to 121 characters.")
                self.assign_driver_to_kart(key, text, code, phase)
            except ValueError as error:
                messagebox.showerror("Assign Driver", str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(panel, text="Choose Profile", command=select).pack(side="left")
        ttk.Button(panel, text="Save Driver", command=save).pack(side="right")
        self.remember_window(dialog, "assign_driver")
        dialog.grab_set()
        name.focus_set()

    def choose_grid_driver(self):
        race = self.race_control.snapshot()
        karts = self.driver_assignment_keys(race)
        if not karts:
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Assign Driver")
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Choose a kart").pack(anchor="w")
        picker = ttk.Combobox(form, state="readonly", width=30,
                              values=tuple(self.live_kart_label(tx) for tx in karts))
        picker.pack(fill="x", pady=5)
        picker.current(0)

        def choose():
            key = tuple(karts.values())[picker.current()]
            dialog.destroy()
            self.assign_selected_driver(key)

        ttk.Button(form, text="Assign Driver", command=choose).pack(anchor="e")

    def driver_assignment_keys(self, race):
        keys = {self.kart_state[key]["tx"]: key for key in self.current_live_keys(self.kart_rows, race, datetime.now())}
        finished = set()
        if race["status"] in ("Ready", "Running", "Paused"):
            finished = set(race["retired_karts"])
            finished.update(tx for tx, laps in race.get("lap_progress", {}).items() if laps >= race["lap_target"])
            for tx in race["race_karts"]:
                if tx not in finished:
                    keys.setdefault(tx, f"grid:{tx}")
        for tx, _, _ in self.walk_in_fleet:
            if tx not in finished:
                keys.setdefault(tx, f"next:{tx}")
        return keys

    def assign_driver_to_kart(self, key, name, code, phase, *, source="Main app"):
        race = self.race_control.snapshot()
        kart = self.kart_state.get(key)
        tx = kart["tx"] if kart else key.partition(":")[2]
        if self.driver_assignment_keys(race).get(tx) != key:
            raise ValueError("This kart's assignment changed. Select it again.")
        if key.startswith("grid:") or (kart and kart.get("shared_clock")):
            self.race_control.assign_driver(tx, name, code, phase)
        else:
            preference = self.db_connection.execute("SELECT race_minutes FROM driver_profiles WHERE code=?", (code,)).fetchone()
            minutes = preference[0] if preference else None
            driver = ({"name": name, "profile_id": code, "minutes": minutes,
                       "assigned_via": source, "assigned_at": datetime.now().isoformat(timespec="seconds")} if name else {})
            if kart is None:
                if driver:
                    self.queued_drivers[tx] = driver
                else:
                    self.queued_drivers.pop(tx, None)
            else:
                previous = kart.get("driver", {})
                if minutes and kart.get("auto_timer") and (previous.get("profile_id"), previous.get("minutes")) != (code, minutes):
                    self.set_individual_remaining(key, minutes * 60, allotted=True)
                kart["driver"] = driver
        self.refresh_kart_row(key)

    def lap_kart_options(self, race):
        now = datetime.now()
        options = []
        for tx, number, _ in self.walk_in_fleet:
            group = self.find_walk_in_group(tx, now)
            kart = self.kart_state.get(self.active_session_karts.get(tx))
            if (group and not group["finished"]) or (kart and kart.get("auto_timer") and self.kart_is_live(kart, race, now)):
                continue
            options.append({"id": tx, "label": self.live_kart_label(tx)})
        return options

    def update_lap_karts(self, kart_ids, phase):
        race = self.race_control.snapshot()
        available = {kart["id"] for kart in self.lap_kart_options(race)}
        if (not isinstance(kart_ids, list) or not 1 <= len(kart_ids) <= 64
                or any(not isinstance(tx, str) or tx not in available for tx in kart_ids)):
            raise ValueError("Choose available karts for this leg.")
        self.race_control.set_race_karts(kart_ids, phase)
        for tx in kart_ids:
            self.swap_holds.pop(tx, None)

    def show_lap_karts(self):
        race = self.race_control.snapshot()
        phase = self.race_control.phase_key
        if race["status"] != "Ready":
            messagebox.showinfo("Race Karts", "Choose the karts before starting the race.", parent=self.root)
            return
        dialogue = tk.Toplevel(self.root)
        dialogue.title("Race Karts")
        form = ttk.Frame(dialogue, padding=14)
        form.pack(fill="both", expand=True)
        caption = (f"Leg {race['leg']} · {race['lap_target']} laps per kart"
                   if race["lap_target"] else "These karts will share the race clock.")
        ttk.Label(form, text=caption).pack(anchor="w")
        listbox = tk.Listbox(form, selectmode="multiple", exportselection=False, width=34, height=12)
        listbox.pack(fill="both", expand=True, pady=6)
        options = self.lap_kart_options(race)
        for index, kart in enumerate(options):
            listbox.insert("end", kart["label"])
            if kart["id"] in race["race_karts"]:
                listbox.selection_set(index)

        def save():
            try:
                self.update_lap_karts([options[index]["id"] for index in listbox.curselection()], phase)
            except ValueError as error:
                messagebox.showerror("Lap Race Karts", str(error), parent=dialogue)
                return
            dialogue.destroy()

        ttk.Button(form, text="Save Race Karts", command=save).pack(anchor="e")

    def show_walk_in_groups(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Add Kart or Group Clock")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Group name (optional)").grid(row=0, column=0, sticky="w")
        name = ttk.Entry(form, width=28)
        name.grid(row=0, column=1, sticky="ew")
        ttk.Label(form, text="Group minutes").grid(row=1, column=0, sticky="w")
        duration = self.duration_picker(form, self.default_time.get() * 60)
        duration.grid(row=1, column=1, sticky="w", pady=5)
        ttk.Label(form, text="Select one kart or several karts to share a countdown.").grid(
            row=2, column=0, columnspan=2, sticky="w",
        )
        roster = tk.Listbox(form, selectmode="multiple", exportselection=False, height=10)
        roster.grid(row=3, column=0, columnspan=2, sticky="ew", pady=5)
        choices = []
        for tx, number, _ in self.walk_in_fleet:
            group = self.find_walk_in_group(tx, datetime.now())
            if group is None or group["finished"]:
                choices.append(tx)
                roster.insert("end", self.live_kart_label(tx))
        active_groups = [group for group in self.walk_in_groups.values() if not group["finished"]]
        if active_groups:
            ttk.Label(
                form, text="Concurrent groups: " + ", ".join(group["name"] for group in active_groups),
                wraplength=320,
            ).grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
        start_now = tk.BooleanVar()
        ttk.Checkbutton(form, text="Start immediately", variable=start_now).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(5, 0),
        )

        def join():
            try:
                self.register_walk_in_group(name.get().strip(), self.picked_duration(duration) // 60,
                                            [choices[index] for index in roster.curselection()],
                                            start_now=start_now.get())
            except ValueError as error:
                messagebox.showerror("Join Current Race", str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(form, text="Add Group", command=join).grid(row=4, column=1, sticky="e")
        ttk.Button(form, text="Cancel", command=dialog.destroy).grid(row=4, column=0, sticky="w")
        self.remember_window(dialog, "add_group")
        dialog.grab_set()
        roster.focus_set()

    def register_walk_in_group(self, name, minutes, transponders, *, start_now=False):
        if not 1 <= minutes <= 999 or not transponders:
            raise ValueError("Enter 1 to 999 minutes and select at least one kart.")
        available = {tx for tx, *_ in self.walk_in_fleet}
        now = datetime.now()
        assignments = [self.find_walk_in_group(tx, now) for tx in transponders]
        if any(tx not in available for tx in transponders) or any(group and not group["finished"] for group in assignments):
            raise ValueError("Each kart must be active and available for this group.")
        for tx in transponders:
            state = self.kart_state.get(self.active_session_karts.get(tx))
            if (state and state.get("auto_timer") and not state.get("timer_finished")
                    and countdown_remaining(state, now) > timedelta(0)):
                raise ValueError("A selected kart already has an individual countdown.")
        phase = self.race_control.walk_in_phase(transponders)
        for tx in transponders:
            self.swap_holds.pop(tx, None)
        group_id = uuid4().hex
        name = self.walk_in_group_name(name)
        self.walk_in_groups[group_id] = {
            "name": name, "minutes": minutes, "phase": phase, "armed_at": now,
            "karts": {tx: f"walk-in:{group_id}:{tx}" for tx in transponders},
            "start_time": now if start_now else None, "first_crossing": None, "finished": False, "id": group_id,
            "session_id": session_reference("W", now),
            "join_from_crossing": True,
        }
        status = "started" if start_now else "waiting for first crossing"
        self.add_list_item(f"{name}: {len(transponders)} karts, {minutes}-minute countdown {status}.")

    def group_selected_karts(self):
        selected = set(self.grid.selection())
        keys = [key for key, row in self.kart_rows.items() if row in selected]
        if len(keys) < 2:
            messagebox.showinfo("Group Selected Karts", "Select at least two live kart rows.", parent=self.root)
            return
        name = simpledialog.askstring("Group Selected Karts", "Group name (optional)", parent=self.root)
        if name is None:
            return
        try:
            self.group_live_karts(name.strip(), keys)
        except ValueError as error:
            messagebox.showerror("Group Selected Karts", str(error), parent=self.root)

    def update_finish_kart_button(self, event=None):
        selected = self.grid.selection()
        key = next((key for key, row in self.kart_rows.items() if selected == (row,)), None)
        enabled = key is not None and key not in self.finished_live_rows
        self.finish_kart_button.configure(state="normal" if enabled else "disabled")

    def finish_selected_kart(self):
        selected = self.grid.selection()
        if len(selected) != 1:
            return
        key = next((key for key, row in self.kart_rows.items() if row == selected[0]), None)
        if key is None:
            return
        label = self.live_kart_label(self.kart_state[key]["tx"])
        if not messagebox.askyesno("Finish Selected Kart", f"Finish the current run for {label}?",
                                   parent=self.root, default="no"):
            return
        try:
            self.finish_kart_run(key)
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("Finish Selected Kart", str(error), parent=self.root)

    def finish_kart_run(self, key, *, flush=True):
        kart = self.kart_state[key]
        now = datetime.now()
        race = self.race_control.snapshot()
        if key not in self.kart_rows or not self.kart_is_live(kart, race, now):
            raise ValueError("This kart's run has already ended.")
        tx = kart["tx"]
        times = kart["timer_laps"]
        last = kart.get("timer_last_scored", kart["timer_last_pass"])
        driver = kart.get("driver")
        name = self.live_group_label(kart)
        if kart.get("shared_clock"):
            self.race_control.finish_kart(tx, kart["shared_phase"])
            times = self.race_control.lap_times[tx]
            last = self.race_control.last_scored.get(tx)
            driver = self.race_control.driver_assignments.get(tx)
            name = race["name"]
        kart.update(timer_finished=True, manual_finish=now)
        if kart.get("walk_in"):
            group = self.find_walk_in_group(tx, now)
            if group and all(self.kart_state.get(member, {}).get("timer_finished")
                             for _, member in self.current_group_roster(group, now)):
                group["manual_end"] = now
        result_id = f"manual-kart:{key}"
        report = {
            "result_id": result_id, "session_id": session_reference("I", now),
            "session_name": f"{name} · {self.live_kart_label(tx)}",
            "start_time": self.first_kart_crossing(kart), "end_time": now,
            "kart_count": 1, "lap_times": {tx: tuple(times)}, "auto_print": False,
            "last_crossings": {tx: last} if times and last else {},
            "driver_assignments": {tx: driver} if driver else {},
        }
        self.add_result_totals(report, 1)
        self.pending_session_results[result_id] = report
        if flush:
            self.save_app_state()
            self.timer_tick()

    def companion_groups(self, race=None, now=None):
        now = datetime.now() if now is None else now
        race = self.race_control.snapshot(include_standings=True) if race is None else race
        involved = {tx for tx, *_ in race["standings"]} if race["status"] in ("Running", "Paused") else set()
        if race["status"] != "Finished":
            involved.update(race["race_karts"])
        walk_in = []
        for tx, number, _ in self.walk_in_fleet:
            group = self.find_walk_in_group(tx, now)
            if tx in involved or (group and not group["finished"]):
                continue
            kart = self.kart_state.get(self.active_session_karts.get(tx))
            if kart and kart.get("auto_timer") and self.kart_is_live(kart, race, now):
                continue
            walk_in.append({"id": tx, "label": self.live_kart_label(tx)})
        live = []
        individuals = []
        for key in self.kart_rows:
            kart = self.kart_state[key]
            if (kart.get("walk_in") and self.uses_live_group_heading(kart)) or not self.kart_is_live(kart, race, now):
                continue
            tx = kart["tx"]
            clock = "Race clock" if kart.get("shared_clock") else "Individual"
            name = self.live_kart_label(tx)
            live.append({"id": key, "label": f"{name.strip()[:40]} · {clock}"})
            if kart.get("auto_timer"):
                individuals.append({
                    "id": key, "name": name.strip()[:48], "karts": 1,
                    "remaining": self.timer_label(kart, now), "clock_state": self.timer_state(kart),
                    "individual": True, "duration": max(1, round(countdown_remaining(kart, now).total_seconds())),
                    "allotted_seconds": round(kart["session_minutes"] * 60),
                })
        groups = []
        for group in self.walk_in_groups.values():
            if group["finished"] or (not group.get("lap_target") and self.group_end_time(group, now)):
                continue
            members = [self.live_kart_label(tx) for tx, key in self.current_group_roster(group, now)
                       if not self.kart_state.get(key, {}).get("manual_finish")]
            roster = {"roster_id": group["id"], "roster": self.group_kart_choices(group["id"], race, now)}
            if group.get("lap_target"):
                groups.append({"id": group["id"], "name": self.group_set_label(group), "members": members, **roster,
                               "karts": len(members), "remaining": f"{self.group_laps_left(group)} laps",
                               "lap_plan": group["lap_plan"], "lap_set": group["lap_set"] + 1,
                               "supports_rules": True,
                               "can_next_set": bool(self.group_has_next_set(group) and self.group_end_time(group, now))})
                continue
            groups.append({
                "id": group["id"], "name": (self.group_booking_label(group)
                                             or (group["name"] if self.shared_walk_in(group) or len(members) != 1
                                                 else f"Walk-in · {members[0]}"))[:64],
                "remaining": self.timer_label(group, now),
                "remaining_seconds": max(0, ceil(countdown_remaining(group, now).total_seconds())),
                "clock_state": self.timer_state(group),
                "karts": len(members), "duration": round(group["minutes"] * 60), "members": members,
                "supports_rules": True, **roster,
            })
        groups.extend(self.shared_race_groups(race))
        return {"walk_in": walk_in[:64], "live": live[:64], "groups": groups[:32],
                "individuals": individuals[:64], "minutes": self.default_time.get(),
                "kart_swap_options": self.kart_swap_choices(race, now)[:64],
                "duration_options": self.duration_options(),
                "setup_defaults": self.race_planner.setup_defaults(),
                "next_group_minutes": self.next_group_minutes}

    def shared_race_kart(self, tx):
        kart = self.kart_state.get(self.active_session_karts.get(tx), {})
        return kart if kart.get("shared_phase") == self.race_control.phase_key else {}

    def shared_race_groups(self, race):
        if race["status"] not in ACTIVE_RACE and not (race["status"] == "Finished" and race["can_advance"]):
            return []
        groups = {}
        roster = race["race_karts"] or tuple(row[0] for row in race["standings"])
        for tx in roster:
            if tx in race["retired_karts"]:
                continue
            kart = self.shared_race_kart(tx)
            entry_group = kart.get("display_group", self.race_control.entry_groups.get(tx, ""))
            label = entry_group or (race["phase"] if race["set_number"] else "Main race")
            group = groups.setdefault((label, entry_group),
                                      {"name": self.shared_booking_label(entry_group) or label, "members": [], "karts": 0})
            group["members"].append(self.live_kart_label(tx))
            group["karts"] += 1
            if race["lap_target"]:
                left = race["lap_target"] - race["lap_progress"][tx]
                group["laps_remaining"] = max(group.get("laps_remaining", 0), left)
        for (label, entry_group), group in groups.items():
            roster_id = f"race:{entry_group}"
            group.update(roster_id=roster_id, roster=self.group_kart_choices(roster_id, race, datetime.now()))
            if race["lap_target"]:
                plan = [phase.laps for phase in race["phase_plan"] if phase.set_number] or [race["lap_target"]]
                group.update(id=f"race:{label}", shared_rules=True, supports_rules=True,
                             lap_plan=plan, lap_set=race["set_number"] or 1, can_next_set=race["can_advance"])
            group["remaining"] = (f"{group['laps_remaining']} laps" if "laps_remaining" in group
                                  else race_display_text(race))
        return list(groups.values())

    def companion_catalog(self):
        race, _, now, _, _ = self.track_clock_sample
        drivers, profiles, assignments = self.race_control.driver_roster()
        live = []
        for tx, key in self.driver_assignment_keys(race).items():
            kart = self.kart_state.get(key, {})
            if key.startswith("grid:") or kart.get("shared_clock"):
                driver = assignments.get(tx, {})
            else:
                driver = kart.get("driver", self.queued_drivers.get(tx, {}))
            wait = " · Next crossing" if key.startswith("next:") else ""
            live.append({"id": key, "kart": self.live_kart_label(tx) + wait, "driver": driver.get("name", "")})
        recent = sorted(self.summary_sessions.items(), key=lambda item: item[1]["end_time"], reverse=True)[:24]
        return {
            "grouping": self.companion_groups(race, now), "fleet": self.phone_fleet[:96],
            "app_layout": {"revision": self.layout_revision, "navigation": self.desktop_layout["mobile"],
                           "sections": self.desktop_layout["mobile_sections"]},
            **self.companion_clock_catalog(),
            "race_drivers": {"names": list(dict.fromkeys((*drivers, *profiles.values())))[:64], "live": live[:64]},
            "helmet_assignment_supported": True,
            "lap_race": {
                "options": self.lap_kart_options(race)[:64],
                "entrants": [{"id": tx, "kart": self.live_kart_label(tx),
                              "group": self.shared_race_kart(tx).get("display_group") or "Main race",
                              "remaining": max(0, race["lap_target"] - laps)}
                             for tx, laps in race.get("lap_progress", {}).items() if tx not in race["retired_karts"]]
            },
            "results": [{"id": key, "name": (session.get("session_name") or "Completed session")[:100],
                         "start": self.format_summary_datetime(session["start_time"]),
                         "karts": session["kart_count"], "laps": session["laps"]} for key, session in recent],
            "print_colour": self.print_colour.get(),
        }

    def companion_clock_catalog(self):
        race, output, now, captured_at, keys = self.track_clock_sample
        manual_timer = {"manual_timer": display_countdown_snapshot(race)} if (
            race["manual_clock"] and output is not race) else {}
        leader_flash = {"flash_leader_laps": output["set_laps_max"], "flash_leader_kart": output.get("lap_leader", "")} if (
            "flash_text" in output and "set_laps_max" in output and output.get("lap_target")) else {}
        return {
            "live_timing": self.companion_live_timing(race, now, keys),
            "_clock_sampled_at": captured_at,
            "track_status": {"decoder": self.decoder_status.get(), "display_clock": race_display_text(output),
                             "display_timer": output.get("continuing_timer") or display_countdown_snapshot(output),
                             "display_phase": output["phase"], "standby": self.headless,
                             **manual_timer, **leader_flash,
                             **{field: output[field] for field in ("flash_elapsed_ms", "flash_duration_ms", "flash_step_ms", "flash_text")
                                if field in output}},
        }

    def companion_live_timing(self, race, now, keys):
        groups = {}
        race_laps = {tx: laps for tx, laps, *_ in race["standings"]}
        for key in keys[:64]:
            kart = self.kart_state[key]
            tx = kart["tx"]
            row = {"kart": self.live_kart_label(tx), "laps": kart["laps"], "remaining": "", "key": key}
            group = groups.setdefault(self.live_group_key(kart),
                                      {"name": self.live_group_label(kart), "karts": [],
                                       "drop_group": self.live_drop_group(kart)})
            group["karts"].append(row)
            walk_in = self.live_walk_in_clock(kart) if kart.get("walk_in") else None
            if walk_in:
                group["rules_id"] = walk_in["id"]
                group["roster_id"] = walk_in["id"]
            elif kart.get("shared_clock"):
                group["roster_id"] = f"race:{kart.get('display_group', '')}"
            if walk_in and walk_in.get("lap_target"):
                scored = len(kart["timer_laps"])
                waiting = bool(kart.get("timer_reset_pass")) and scored == 0
                self.add_companion_lap_row(row, scored, scored + len(kart.get("completed_set_laps", ())),
                                           walk_in["lap_target"], waiting)
                group["set_time"] = f"{walk_in['lap_target']} laps"
                group["set_status"] = ("Set complete - ready for next set" if self.group_end_time(walk_in, now)
                                       and self.group_has_next_set(walk_in) else "")
                if group["set_status"]:
                    row["lap_status"] = "Set complete"
                continue
            if kart.get("shared_clock") and race["lap_target"]:
                scored = race["lap_progress"].get(tx, 0)
                self.add_companion_lap_row(row, scored, race["lap_tally"].get(tx, scored), race["lap_target"], False)
                group["rules_id"] = f"race:{kart.get('display_group') or (race['phase'] if race['set_number'] else 'Main race')}"
                group["set_time"] = f"{race['lap_target']} laps"
                group["set_status"] = ("Set complete - ready for next set" if race["can_advance"] else "")
                if group["set_status"]:
                    row["lap_status"] = "Set complete"
                continue
            clock = None
            if kart.get("shared_clock"):
                row["laps"] = race_laps.get(tx, 0)
                row["remaining"] = race_display_text(race) + (" - Stopped" if race["status"] == "Paused" else "")
                clock = display_countdown_snapshot(race)
            elif walk_in or kart.get("auto_timer"):
                row["laps"] = len(kart["timer_laps"])
                row["remaining"] = self.timer_label(kart, now)
                clock = {"mode": "seconds", "remaining_ms": max(0, ceil(countdown_remaining(kart, now).total_seconds() * 1000)),
                         "advancing": self.timer_state(kart) == "Running"}
            if clock and clock["advancing"]:
                row["timer"] = clock
            shared = self.uses_live_group_heading(kart)
            if walk_in:
                control = {"kind": "group", "id": walk_in["id"], "seconds": round(walk_in["minutes"] * 60)}
            elif kart.get("shared_clock"):
                control = {"kind": "race", "id": race["phase_key"], "seconds": race["allotted_seconds"]}
            elif kart.get("auto_timer"):
                control = {"kind": "kart", "id": key, "seconds": round(kart["session_minutes"] * 60)}
            else:
                control = None
            if control:
                (group if shared else row)["time_control"] = control
            if shared:
                group["remaining"] = row["remaining"]
                allotted = round(kart["session_minutes"] * 60) if walk_in else race["allotted_seconds"]
                group["set_time"] = format_clock_seconds(allotted)
                if "timer" in row:
                    group["timer"] = row["timer"]
        if race["lap_target"] and race["status"] == "Ready":
            roster = race["race_karts"] or self.race_control.previous_lap_karts
            waiting = {"name": self.shared_booking_label() or f"{race['name']} - {race['phase']}", "karts": [],
                       "set_time": f"{race['lap_target']} laps", "set_status": "Waiting for first crossing"}
            for tx in roster[:64]:
                row = {"kart": self.live_kart_label(tx)}
                self.add_companion_lap_row(row, 0, race["lap_tally"].get(tx, self.race_control.completed_set_laps.get(tx, 0)),
                                           race["lap_target"], True)
                waiting["karts"].append(row)
            groups[("race-ready", race["phase_key"])] = waiting
        return list(groups.values())

    @staticmethod
    def add_companion_lap_row(row, scored, tally, target, waiting):
        left = max(0, target - scored)
        row.update(laps=tally, set_laps=scored, lap_target=target,
                   remaining=f"{left} {'lap' if left == 1 else 'laps'} left",
                   lap_status="Waiting for coil" if waiting else "Set complete" if not left else "")

    def apply_companion_action(self, action):
        try:
            if action["command"] == "assign-helmet":
                return self.assign_scanned_helmet(action)
            if action["command"] == "track-walk":
                return self.receive_track_walk(action)
            result = self._apply_companion_action(action)
            self.race_control_panel.sync_live_timer()
            self.save_app_state()
        except sqlite3.Error as error:
            raise ValueError("The timing PC could not save the updated state. Check the live state before retrying.") from error
        return result

    def _apply_companion_action(self, action):
        command = action["command"]
        if command == "next-group-duration":
            self.set_next_group_duration(action.get("minutes"))
            return
        if command == "lap-karts":
            self.update_lap_karts(action.get("kart_ids"), action.get("phase_key"))
            return
        if command in ("result-detail", "print-result"):
            result_id = action.get("result_id")
            session = self.summary_sessions.get(result_id) if isinstance(result_id, str) else None
            if session is None:
                raise ValueError("That result is no longer available. Refresh the results list.")
            names = self.kart_names
            if "archive_id" in session:
                names = {**names, **self.archived_kart_names}
            if command == "result-detail":
                return {"result_detail": {"id": result_id, "lines": lap_report_lines(session, names)}}
            self.submit_lap_report(session, names, extended=action.get("extended") is True, colour=action.get("colour"))
            return
        if command == "assign-driver":
            self.assign_mobile_driver(action)
            return
        if command == "setup-race":
            self.setup_mobile_race(action)
            return
        if command == "change-group-kart":
            self.change_group_kart(action.get("group_id"), action.get("incoming"), action.get("outgoing"),
                                   action.get("phase_key"))
            return
        if command in ("live-drop", "finish-live-kart", "recompute-live-set"):
            if action.get("phase_key") != self.race_control.phase_key:
                raise ValueError("The race changed. Check Live Timing and try again.")
            if command == "live-drop":
                self.drop_live_kart(action.get("key"), action.get("group"), target=action.get("target"),
                                    swap=action.get("swap") is True)
            elif command == "finish-live-kart":
                key = action.get("key")
                if not isinstance(key, str) or key not in self.kart_rows:
                    raise ValueError("This kart is no longer on track.")
                self.finish_kart_run(key)
            else:
                group_id = action.get("group")
                group = self.walk_in_groups.get(group_id) if isinstance(group_id, str) else None
                if group is None:
                    raise ValueError("Select a lap group with a recorded set.")
                self.recompute_live_set(group)
            return
        if command in ("edit-group-rules", "next-group-set"):
            self.apply_group_rules_action(action)
            return
        if command == "save-kart":
            self.save_companion_kart(action.get("kart"))
            return
        if command == "set-live-duration":
            self.set_companion_live_duration(action)
            return
        if action["command"] not in ("session-clock", "edit-group-time", "link-driver", "create-group", "group-live"):
            self.race_control.snapshot(command=action["command"], expected_phase=action.get("phase_key"),
                                       expected_target=action.get("kart_target"))
            return
        if action["command"] == "session-clock":
            if action.get("action") == "set" and action.get("individual") is True:
                self.set_individual_remaining(action.get("timer_id"), action.get("duration"),
                                              allotted=action.get("allotted") is True)
            else:
                self.control_session_clock(action.get("timer_id"), action.get("action"), action.get("individual") is True)
            return
        if action["command"] == "edit-group-time":
            self.edit_group_duration(action.get("group_id"), action.get("duration"), action.get("expected_duration"),
                                     remaining=action.get("remaining") is True)
            return
        if not hasattr(self, "grid") or action.get("phase_key") != self.race_control.phase_key:
            raise ValueError("The session changed. Reopen the menu and try again.")
        if action["command"] == "link-driver":
            qr = action.get("driver_qr")
            if not isinstance(qr, str) or not qr.startswith(DRIVER_QR_PREFIX):
                raise ValueError("Scan a customer’s Indoor Raceway driver QR.")
            code = qr.removeprefix(DRIVER_QR_PREFIX)
            if not DRIVER_CODE.fullmatch(code):
                raise ValueError("This driver QR is invalid.")
            row = self.db_connection.execute(
                "SELECT first_name || ' ' || last_name FROM driver_profiles WHERE code=?", (code,)
            ).fetchone()
            if row is None:
                raise ValueError("This driver profile could not be found.")
            self.race_control.link_driver(code, row[0], action["phase_key"])
            return
        name = action.get("name")
        ids = action.get("kart_ids")
        if (not isinstance(name, str) or len(name.strip()) > 64 or not isinstance(ids, list)
                or not 1 <= len(ids) <= 64 or any(not isinstance(key, str) or len(key) > 120 for key in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError("Use a group name up to 64 characters and select distinct karts.")
        if action["command"] == "create-group":
            minutes = action.get("minutes")
            if type(minutes) is not int:
                raise ValueError("Enter the group's allotted minutes.")
            self.register_walk_in_group(name.strip(), minutes, ids, start_now=action.get("start_now") is True)
        else:
            if any(key not in self.kart_rows for key in ids):
                raise ValueError("A selected kart is no longer in Live Timing. Select the karts again.")
            self.group_live_karts(name.strip(), ids)

    def apply_group_rules_action(self, action):
        group_id = action.get("group_id")
        if not isinstance(group_id, str):
            raise ValueError("Select a current group.")
        next_set = action["command"] == "next-group-set"
        race = self.race_control.snapshot()
        shared = group_id.startswith("race:")
        group = None if shared else self.walk_in_groups.get(group_id)
        if shared:
            if race["phase_key"] != action.get("phase_key") or not race["lap_target"]:
                raise ValueError("The race changed. Reopen Race Settings.")
            current = [phase.laps for phase in race["phase_plan"] if phase.set_number] or [race["lap_target"]]
        elif group and not group["finished"]:
            current = group["lap_plan"] if group.get("lap_target") else []
            if action.get("expected_set") != (group["lap_set"] + 1 if current else 0):
                raise ValueError("The set changed. Reopen Race Settings.")
        else:
            raise ValueError("The group has finished.")
        if action.get("expected_plan") != current:
            raise ValueError("The lap plan changed. Reopen Race Settings.")
        if next_set:
            if shared:
                if not race["can_advance"]:
                    raise ValueError("Wait until the current set is complete.")
                self.race_control.snapshot(command="next", expected_phase=race["phase_key"], expected_statuses=("Finished",))
            else:
                self.advance_live_group_set(group)
        else:
            plan = action.get("lap_plan")
            if (not isinstance(plan, list) or len(plan) > (1000 if shared else 999)
                    or any(type(laps) is not int or not 1 <= laps <= 999 for laps in plan)):
                raise ValueError("Enter 1 to 999 laps for every set.")
            if shared:
                self.race_control.edit_lap_targets(plan, phase_key=race["phase_key"], expected_plan=race["phase_plan"])
            else:
                seconds = action.get("duration")
                if not plan and seconds is not None:
                    if type(seconds) is not int or seconds not in {minutes * 60 for minutes in self.duration_options()}:
                        raise ValueError("Choose a preset duration.")
                    now = datetime.now()
                    elapsed = group["minutes"] * 60 - countdown_remaining(group, now).total_seconds()
                    if seconds <= elapsed:
                        raise ValueError("Choose a duration longer than the time already elapsed.")
                    self.set_group_total_seconds(group, seconds)
                self.set_live_group_lap_plan(group, plan)
        self.timer_tick()

    def finish_group_set(self, group_id, phase, expected_set):
        now = datetime.now()
        race = self.race_control.snapshot()
        if phase != race["phase_key"]:
            raise ValueError("The race changed. Reopen the group menu.")
        if group_id.startswith("race:"):
            if not race["set_number"] or race["set_number"] != expected_set:
                raise ValueError("Select the current lap set.")
            self.race_control.snapshot("finish", expected_phase=phase, expected_statuses=("Running", "Paused"))
        else:
            group = self.walk_in_groups.get(group_id)
            if (not group or not group.get("lap_target") or group["finished"] or not group["start_time"]
                    or expected_set != group["lap_set"] + 1 or self.group_end_time(group, now)):
                raise ValueError("Select a current lap set that is still on track.")
            group.update(set_closed_at=now, lap_finish_received_at=now)
        self.save_app_state()

    def assign_mobile_driver(self, action):
        name = action.get("name")
        key = action.get("kart_id")
        if not isinstance(name, str) or len(name) > 121 or not isinstance(key, str):
            raise ValueError("Select a live kart and enter a driver name.")
        name = " ".join(name.split())
        _, profiles, _ = self.race_control.driver_roster()
        matched = [profile for profile, driver in profiles.items() if driver == name]
        code = matched[0] if len(matched) == 1 else None
        self.assign_driver_to_kart(key, name, code, action.get("phase_key"), source="Companion app")

    def assign_scanned_helmet(self, action):
        kart_qr, helmet_qr, driver_qr = (action.get(field, "") for field in ("kart_qr", "helmet_qr", "driver_qr"))
        if any(not isinstance(value, str) or len(value) > 200 for value in (kart_qr, helmet_qr, driver_qr)):
            raise ValueError("Scan an Indoor Raceway helmet and kart QR.")
        kart_tag = kart_qr.removeprefix(KART_QR_PREFIX)
        token = self.db_connection.execute("SELECT token FROM customer_signup WHERE id=1").fetchone()
        helmet_tag = helmet_tag_from_url(helmet_qr, token[0]) if token else None
        if not kart_qr.startswith(KART_QR_PREFIX) or not QR_TAG.fullmatch(kart_tag) or not helmet_tag:
            raise ValueError("Scan an Indoor Raceway helmet and kart QR.")
        kart = self.db_connection.execute(
            """SELECT k.kart_number, t.tx FROM kart_tags q JOIN fleet_karts k ON k.pixel_id=q.kart_id
               JOIN fleet_transponders t ON t.pixel_kart_id=k.pixel_id AND t.kind='Common'
               WHERE q.tag=? AND k.active=1 AND k.operational=1""", (kart_tag,)).fetchall()
        if len(kart) != 1:
            raise ValueError("This kart needs one active timing transponder assignment in Kart Manager.")
        number, tx = kart[0]
        with self.db_connection:
            # Take the write lock before reading a helmet that a customer can claim concurrently.
            self.db_connection.execute("UPDATE helmet_tags SET name=name WHERE tag=?", (helmet_tag,))
            helmet = self.db_connection.execute("SELECT driver_code,kart_tx FROM helmet_tags WHERE tag=?",
                                                (helmet_tag,)).fetchone()
            if not helmet or (helmet[1] is not None and helmet[1] != tx):
                raise ValueError("This helmet is unavailable or assigned to another kart.")
            code = driver_qr.removeprefix(DRIVER_QR_PREFIX) if driver_qr.startswith(DRIVER_QR_PREFIX) else helmet[0]
            if not code or not DRIVER_CODE.fullmatch(code):
                raise ValueError("Link a customer to this helmet or scan their driver QR.")
            profile = self.db_connection.execute(
                "SELECT first_name || ' ' || last_name FROM driver_profiles WHERE code=?", (code,)).fetchone()
            if profile is None:
                raise ValueError("This driver profile could not be found.")
            key = self.driver_assignment_keys(self.race_control.snapshot()).get(tx)
            if key is None:
                raise ValueError("This kart is unavailable.")
            self.assign_driver_to_kart(key, profile[0], code, action.get("phase_key"), source="Helmet QR scan")
            self.db_connection.execute("UPDATE helmet_tags SET kart_tx=NULL,driver_code=NULL WHERE kart_tx=? AND tag!=?",
                                       (tx, helmet_tag))
            self.db_connection.execute("UPDATE helmet_tags SET kart_tx=?,driver_code=? WHERE tag=?", (tx, code, helmet_tag))
            self.save_app_state(within_transaction=True)
        return {"assignment_notice": f"{profile[0]} assigned to Kart {number}."}

    def release_completed_helmets(self, race, live):
        counter = time.perf_counter()
        if counter < self.next_helmet_refresh:
            return
        self.next_helmet_refresh = counter + 1
        linked = self.db_connection.execute("SELECT tag,kart_tx,driver_code FROM helmet_tags WHERE kart_tx IS NOT NULL").fetchall()
        if not linked:
            return
        _, _, assignments = self.race_control.driver_roster()
        active = {}
        if race["status"] in ("Ready", "Running", "Paused"):
            active.update((tx, driver) for tx, driver in assignments.items()
                          if tx not in race["retired_karts"]
                          and (not race["lap_target"] or race["lap_progress"].get(tx, 0) < race["lap_target"]))
        active.update(self.queued_drivers)
        active.update((kart["tx"], kart.get("driver", {})) for key in live if
                      (kart := self.kart_state[key]) and not kart.get("shared_clock"))
        released = [(tag,) for tag, tx, code in linked if active.get(tx, {}).get("profile_id") != code]
        if released:
            with self.db_connection:
                self.db_connection.executemany("UPDATE helmet_tags SET kart_tx=NULL,driver_code=NULL WHERE tag=?", released)

    def setup_mobile_race(self, action):
        name, race_format, drivers = action.get("name"), action.get("format"), action.get("drivers", "")
        minutes, laps = action.get("minutes"), action.get("laps")
        sets = action.get("lap_sets", action.get("grand_prix_sets", []))
        final = race_format == "Grand Prix"
        if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 100
                or not isinstance(drivers, str) or len(drivers) > 500
                or not isinstance(race_format, str) or race_format not in RACE_FORMATS
                or type(minutes) is not int or not 0 <= minutes <= 999
                or type(laps) is not int or not 0 <= laps <= 999 or (race_format in ("Grand Prix", "Competition") and not laps)
                or bool(minutes) == bool(laps) or not isinstance(sets, list)
                or (sets and (not laps or not (2 if final else 1) <= len(sets) <= (1000 if final else 999)
                              or any(type(value) is not int or not 1 <= value <= 999 for value in sets)))):
            raise ValueError("Choose one session rule and enter its duration or laps per kart.")
        defaults = self.race_planner.setup_defaults()
        if final and not sets:
            plan = defaults["grand_prix"]
            sets = grand_prix_plan(len(plan) - 1, laps, final=plan[-1])
        elif laps and not sets:
            sets = (laps,)
        preparation = race_preparation(defaults, race_format)
        start = action.get("start")
        if not start:
            if action.get("phase_key") != self.race_control.phase_key:
                raise ValueError("The race changed. Reopen Set up Race before loading.")
            self.race_control.load(name.strip(), race_format, minutes, laps, drivers, set_laps=sets, preparation=preparation)
            return
        try:
            slot = datetime.strptime(start, "%d/%m/%Y %H:%M")
        except (TypeError, ValueError):
            raise ValueError("Enter the booking date and start as DD/MM/YYYY HH:MM.") from None
        with self.db_connection:
            inserted = self.db_connection.execute(
                """INSERT INTO race_bookings
                   (race_date,slot_start,race_name,category,drivers,race_minutes,race_format,race_laps,grand_prix_sets,preparation)
                   VALUES (?,?,?,'',?,?,?,?,?,?) ON CONFLICT(race_date,slot_start) DO NOTHING""",
                (slot.date().isoformat(), slot.strftime("%H:%M"), name.strip(), drivers.strip(), minutes, race_format, laps,
                 json.dumps(sets), json.dumps(preparation)),
            ).rowcount
        if not inserted:
            raise ValueError("There is already a booking at that time.")
        if self.race_planner.day == slot.date():
            self.race_planner.render_slots()
        self.race_control_panel.refresh_phone_bookings()

    def edit_group_duration(self, group_id, seconds, expected, *, remaining=False):
        group = self.walk_in_groups.get(group_id) if isinstance(group_id, str) else None
        now = datetime.now()
        if (group is None or group["finished"]
                or group.get("lap_target") or (group["start_time"] is not None and countdown_remaining(group, now) <= timedelta(0))):
            raise ValueError("This group’s countdown has finished or the group has closed.")
        if type(seconds) is not int or not 1 <= seconds <= 59_999:
            raise ValueError("Set the group duration between 00:01 and 999:59.")
        if type(expected) is not int or expected != round(group["minutes"] * 60):
            raise ValueError("The group duration changed. Reopen the group before editing.")
        elapsed = group["minutes"] * 60 - countdown_remaining(group, now).total_seconds()
        if remaining:
            seconds += elapsed
        if group["start_time"] is not None and seconds <= elapsed:
            raise ValueError("Enter a total duration longer than the time already elapsed.")
        self.set_group_total_seconds(group, seconds)

    def set_companion_live_duration(self, action):
        kind, identity = action.get("kind"), action.get("timer_id")
        seconds, expected = action.get("duration"), action.get("expected_duration")
        if (not isinstance(identity, str) or type(seconds) is not int or not 1 <= seconds <= 59_999
                or type(expected) is not int):
            raise ValueError("Select a live countdown and enter a duration from 00:01 to 999:59.")
        if kind == "group":
            self.edit_group_duration(identity, seconds, expected)
            return
        race = self.race_control.snapshot()
        if kind == "race":
            if race["lap_target"] or identity != race["phase_key"] or expected != race["allotted_seconds"]:
                raise ValueError("The shared countdown changed. Reopen its time controls.")
            if seconds <= expected - race["seconds"]:
                raise ValueError("Set a duration longer than the time already elapsed.")
            self.race_control.snapshot(command=f"allotted:{seconds}", expected_phase=identity,
                                       expected_statuses=("Running", "Paused"))
            return
        kart = self.kart_state.get(identity) if kind == "kart" else None
        if not kart or expected != round(kart["session_minutes"] * 60):
            raise ValueError("The kart countdown changed. Reopen its time controls.")
        if seconds <= expected - countdown_remaining(kart, datetime.now()).total_seconds():
            raise ValueError("Set a duration longer than the time already elapsed.")
        self.set_individual_remaining(identity, seconds, allotted=True)

    def set_group_total_seconds(self, group, seconds):
        group["minutes"] = seconds / 60
        for key in group["karts"].values():
            if key in self.kart_state:
                self.kart_state[key]["session_minutes"] = group["minutes"]
                self.refresh_kart_row(key)
        self.race_control_panel.sync_live_timer(force=True)

    @staticmethod
    def timer_state(timer):
        if timer["start_time"] is None:
            return "Held" if timer.get("held") else "Waiting"
        return "Stopped" if timer.get("paused_at") else "Running"

    def timer_label(self, timer, now):
        time = self.format_remaining(countdown_remaining(timer, now))
        status = self.timer_state(timer)
        return time if status == "Running" else f"{time} · {status}"

    def control_session_clock(self, timer_id, action, individual=False):
        if not isinstance(timer_id, str) or action not in ("start", "stop", "arm"):
            raise ValueError("Select a valid countdown and clock action.")
        now = datetime.now()
        timer = (self.kart_state if individual else self.walk_in_groups).get(timer_id)
        if (timer is None or timer.get("finished") or timer.get("timer_finished")
                or timer.get("superseded") or timer.get("lap_target")):
            raise ValueError("This countdown is no longer available.")
        if individual and (not timer.get("auto_timer") or timer.get("walk_in") or timer.get("shared_clock")):
            raise ValueError("Select an individual kart countdown.")
        resumed = set_countdown_running(timer, action, now)
        keys = [timer_id] if individual else timer["karts"].values()
        for key in keys:
            if (kart := self.kart_state.get(key)) is not None:
                kart.update(paused_at=timer.get("paused_at"), paused_seconds=timer.get("paused_seconds", 0))
                if resumed:
                    if kart["timer_laps"]:
                        kart.setdefault("timer_last_scored", kart["timer_last_pass"])
                    kart["timer_reset_pass"] = True
                self.refresh_kart_row(key)

    def show_group_time_editor(self, group_id=None):
        groups = tuple(group for group in self.companion_groups()["groups"] if "duration" in group)
        if not groups:
            messagebox.showinfo("Group Timers", "There are no groups with an individual countdown.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Group Timers")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        picker = ttk.Combobox(form, state="readonly", width=40, values=[
            f"{group['name']} · {group['remaining']}" for group in groups
        ])
        picker.pack(fill="x")
        status = ttk.Label(form)
        status.pack(anchor="w", pady=(6, 0))
        ttk.Label(form, text="Total allotted time").pack(anchor="w", pady=(10, 4))
        duration = self.duration_picker(form, 0)
        duration.pack(fill="x")

        def load_duration(event=None):
            selected = groups[picker.current()]
            self.select_duration(duration, selected["duration"])
            update_clock()

        def update_clock():
            group = self.walk_in_groups[groups[picker.current()]["id"]]
            state = self.timer_state(group)
            status.configure(text=self.timer_label(group, datetime.now()) if not group["finished"] else "Finished")
            start_button.state(["!disabled" if not group["finished"] and state != "Running" else "disabled"])
            stop_button.state(["!disabled" if not group["finished"] and state in ("Running", "Waiting") else "disabled"])
            arm_button.state(["!disabled" if not group["finished"] and state == "Held" else "disabled"])

        def control(action):
            try:
                self.control_session_clock(groups[picker.current()]["id"], action)
                self.timer_tick()
                self.save_app_state()
                update_clock()
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Group Timers", str(error), parent=dialog)

        def save():
            try:
                group = groups[picker.current()]
                self.edit_group_duration(group["id"], self.picked_duration(duration), group["duration"])
                self.timer_tick()
                self.save_app_state()
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Group Timers", str(error), parent=dialog)
                return
            dialog.destroy()

        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(10, 0))
        start_button = ttk.Button(actions, text="Start", command=lambda: control("start"))
        stop_button = ttk.Button(actions, text="Stop", command=lambda: control("stop"))
        arm_button = ttk.Button(actions, text="Arm First Crossing", command=lambda: control("arm"))
        for button in (start_button, stop_button, arm_button):
            button.pack(side="left", padx=(0, 5))
        duration.bind("<<ComboboxSelected>>", lambda event: save())
        picker.bind("<<ComboboxSelected>>", load_duration)
        picker.current(next((index for index, group in enumerate(groups) if group["id"] == group_id), 0))
        load_duration()
        self.remember_window(dialog, "group_timers")
        duration.focus_set()
        refresh_id = None

        def refresh_clock():
            nonlocal refresh_id
            update_clock()
            refresh_id = dialog.after(250, refresh_clock)

        def cancel_refresh(event):
            if event.widget is dialog and refresh_id:
                dialog.after_cancel(refresh_id)

        dialog.bind("<Destroy>", cancel_refresh, add="+")
        refresh_clock()

    def live_row_clock(self, key, race, now):
        kart = self.kart_state.get(key)
        if kart is None or not self.kart_is_live(kart, race, now):
            return None
        if kart.get("shared_clock"):
            if not race["lap_target"] and race["status"] in ("Running", "Paused") and race["seconds"] > 0:
                return "race", kart["shared_phase"]
        elif kart.get("walk_in"):
            group = self.find_walk_in_group(kart["tx"], now)
            if (group and not group["finished"] and group["karts"].get(kart["tx"]) == key
                    and not group.get("lap_target") and countdown_remaining(group, now) > timedelta(0)):
                return "group", group["id"]
        elif kart.get("auto_timer"):
            return "kart", key
        return None

    def open_row_time_editor(self, event):
        if self.grid.identify_region(event.x, event.y) != "cell":
            return
        row = self.grid.identify_row(event.y)
        if not row or self.grid.set(row, "EditTime") != "Edit Time":
            return
        column = next((column for column in ("EditTime", "TimeRemaining", "SetTime")
                       if (cell := self.grid.bbox(row, column)) and cell[0] <= event.x < cell[0] + cell[2]), None)
        if column is None:
            return
        group = next((group for group, node in self.live_group_rows.items() if node == row), None)
        if group and group[0] == "walk-in":
            timed_group = next((item for item in self.walk_in_groups.values() if item["session_id"] == group[1]), None)
            if timed_group:
                self.show_group_time_editor(timed_group["id"])
            return
        if group:
            row = self.grid.get_children(row)[0]
        key = next((key for key, item in self.kart_rows.items() if item == row), None)
        if key is not None:
            self.edit_row_remaining(key)

    def edit_row_remaining(self, key):
        now = datetime.now()
        race = self.race_control.snapshot()
        clock = self.live_row_clock(key, race, now)
        if clock is None:
            return
        kind, clock_id = clock
        if kind == "race":
            subject = f"{race['name']} race clock (all karts on this clock)"
            initial = race["allotted_seconds"]
        elif kind == "group":
            group = self.walk_in_groups[clock_id]
            subject = f"{group['name']} group clock (all karts in this group)"
            initial = round(group["minutes"] * 60)
        else:
            kart = self.kart_state[key]
            subject = self.live_kart_label(kart["tx"])
            initial = round(kart["session_minutes"] * 60)

        dialog = tk.Toplevel(self.root)
        dialog.title("Correct Allotted Time")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text=subject).pack(anchor="w")
        ttk.Label(form, text="Total allotted time").pack(anchor="w", pady=(8, 3))
        entry = self.duration_picker(form, initial)
        entry.pack(fill="x")

        def save(event=None):
            try:
                self.set_live_row_remaining(key, clock, self.picked_duration(entry), allotted=True)
                self.timer_tick()
                self.save_app_state()
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Correct Allotted Time", str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(form, text="Cancel", command=dialog.destroy).pack(side="right", padx=6)
        entry.bind("<<ComboboxSelected>>", save)
        dialog.bind("<Return>", save)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.grab_set()
        entry.focus_set()

    def set_live_row_remaining(self, key, clock, seconds, *, allotted=False):
        now = datetime.now()
        race = self.race_control.snapshot()
        if clock is None or self.live_row_clock(key, race, now) != clock:
            raise ValueError("This kart's clock changed or ended. Check Live Timing and try again.")
        if type(seconds) is not int or not 1 <= seconds <= 59_999:
            raise ValueError("Set the remaining time between 00:01 and 999:59.")
        kind, clock_id = clock
        if kind == "race":
            command = "allotted" if allotted else "clock"
            amended = self.race_control.snapshot(command=f"{command}:{seconds}", expected_phase=clock_id,
                                                 expected_statuses=("Running", "Paused"), include_standings=True)
            for member, kart in self.kart_state.items():
                if kart.get("shared_phase") == clock_id:
                    self.refresh_kart_row(member, amended)
        elif kind == "group":
            group = self.walk_in_groups[clock_id]
            elapsed = group["minutes"] * 60 - countdown_remaining(group, now).total_seconds()
            self.set_group_total_seconds(group, max(elapsed, seconds) if allotted else elapsed + seconds)
            return
        else:
            self.set_individual_remaining(key, seconds, allotted=allotted)
            return
        self.race_control_panel.sync_live_timer(force=True)

    def edit_selected_timer(self):
        selected = set(self.grid.selection())
        keys = [key for key, row in self.kart_rows.items() if row in selected]
        if len(keys) != 1:
            messagebox.showinfo("Edit Selected Timer", "Select one live kart row.", parent=self.root)
            return
        key = keys[0]
        kart = self.kart_state[key]
        if kart.get("walk_in"):
            group = self.find_walk_in_group(kart["tx"], datetime.now())
            if group:
                self.show_group_time_editor(group["id"])
            return
        if kart.get("shared_clock"):
            if kart.get("shared_phase") == self.race_control.phase_key:
                self.edit_row_remaining(key)
            return
        if not kart.get("auto_timer"):
            messagebox.showinfo("Edit Selected Timer", "This kart does not have an individual countdown.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Selected Kart Clock")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        status = ttk.Label(form)
        status.pack(anchor="w")
        ttk.Label(form, text="Total allotted time").pack(anchor="w", pady=(8, 3))
        duration = self.duration_picker(form, round(kart["session_minutes"] * 60))
        duration.pack(fill="x")

        def refresh():
            now = datetime.now()
            status.configure(text=self.timer_label(kart, now))
            start.state(["!disabled" if kart.get("paused_at") else "disabled"])
            stop.state(["disabled" if kart.get("paused_at") else "!disabled"])

        def control(action):
            try:
                self.control_session_clock(key, action, individual=True)
                refresh()
            except ValueError as error:
                messagebox.showerror("Selected Kart Clock", str(error), parent=dialog)

        def save():
            try:
                self.set_individual_remaining(key, self.picked_duration(duration), allotted=True)
                self.timer_tick()
                self.save_app_state()
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Selected Kart Clock", str(error), parent=dialog)
                return
            dialog.destroy()

        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(8, 0))
        start = ttk.Button(actions, text="Start", command=lambda: control("start"))
        stop = ttk.Button(actions, text="Stop", command=lambda: control("stop"))
        start.pack(side="left", padx=(0, 5))
        stop.pack(side="left")
        duration.bind("<<ComboboxSelected>>", lambda event: save())
        self.remember_window(dialog, "individual_clock")
        refresh()

    def set_individual_remaining(self, key, seconds, *, allotted=False):
        kart = self.kart_state.get(key) if isinstance(key, str) else None
        now = datetime.now()
        if (not kart or not kart.get("auto_timer") or kart.get("walk_in") or kart.get("shared_clock")
                or not self.kart_is_live(kart, self.race_control.snapshot(), now)):
            raise ValueError("This kart’s individual countdown changed or ended.")
        if type(seconds) is not int or not 1 <= seconds <= 59_999:
            raise ValueError("Set the remaining time between 00:01 and 999:59.")
        elapsed = ((kart.get("paused_at") or now) - kart["start_time"]).total_seconds() - kart.get("paused_seconds", 0)
        kart["session_minutes"] = (max(elapsed, seconds) if allotted else elapsed + seconds) / 60
        self.refresh_kart_row(key)
        self.race_control_panel.sync_live_timer(force=True)

    def save_companion_kart(self, data):
        if not isinstance(data, dict):
            raise ValueError("Enter kart details.")
        kart_id, number = data.get("id"), data.get("number")
        name = data.get("name")
        active, operational = data.get("active"), data.get("operational")
        if (type(kart_id) is not int or kart_id < 0 or type(number) is not int or not 1 <= number <= 9999
                or not isinstance(name, str) or not name.strip() or len(name.strip()) > 64
                or type(active) is not bool or type(operational) is not bool):
            raise ValueError("Enter a kart name, a number from 1 to 9999, and its availability.")
        previous = next((kart for kart in self.phone_fleet if kart["id"] == kart_id), None)
        if kart_id and (previous is None or data.get("revision") != previous["revision"]):
            raise ValueError("This kart changed on the timing PC. Reopen it before saving.")
        timing, shutdown = data.get("timing"), data.get("shutdown")
        changes = []
        for kind, field, value in (("Common", "timing", timing), ("Shutdown", "shutdown", shutdown)):
            if not isinstance(value, str) or len(value) > 32:
                raise ValueError("Enter valid transponder IDs or leave the assignment blank.")
            value = value.strip()
            if previous and value == previous[field]:
                continue
            if value and (not value.isascii() or not value.isdecimal() or len(value) > 16 or not int(value)):
                raise ValueError("Use a positive numeric transponder ID.")
            if value:
                value = str(int(value))
                if self.db_connection.execute(
                    "SELECT 1 FROM fleet_transponders WHERE kind=? AND tx=? AND pixel_kart_id!=?",
                    (kind, value, kart_id),
                ).fetchone():
                    raise ValueError(f"That {field} transponder is already assigned to another kart.")
            if previous and len(previous[f"{field}_ids"]) > 1 and data.get("replace_multiple") is not True:
                raise ValueError(f"This kart has multiple {field} IDs. Review and confirm replacing them on the timing PC.")
            changes.append((kind, value))
        if active and (previous is None or not previous["active"] or previous["number"] != number):
            if any(kart["id"] != kart_id and kart["active"] and kart["number"] == number for kart in self.phone_fleet):
                raise ValueError("That number already belongs to another active kart.")
        changes_registration = previous and (changes or number != previous["number"] or active != previous["active"]
                                             or operational != previous["operational"])
        if changes_registration:
            mapped = set(previous["timing_ids"])
            race = self.race_control.snapshot(include_standings=True)
            now = datetime.now()
            live = self.current_live_keys(self.kart_rows, race, now)
            assigned = (race["status"] in ("Ready", *ACTIVE_RACE) or race["can_advance"]) and mapped.intersection(race["race_karts"])
            on_track = any(self.kart_state[key]["tx"] in mapped for key in live)
            grouped = any(not group["finished"] and mapped.intersection(group["karts"])
                          for group in self.walk_in_groups.values())
            if assigned or on_track or grouped:
                raise ValueError("Finish the kart's current timing session before changing its number, assignment or status.")
        try:
            with self.db_connection:
                if kart_id:
                    self.db_connection.execute(
                        "UPDATE fleet_karts SET kart_number=?,name=?,active=?,operational=? WHERE pixel_id=?",
                        (number, name.strip(), active, operational, kart_id),
                    )
                else:
                    kart_id = self.db_connection.execute(
                        "INSERT INTO fleet_karts (kart_number,name,active,operational) VALUES (?,?,?,?)",
                        (number, name.strip(), active, operational),
                    ).lastrowid
                for kind, tx in changes:
                    self.db_connection.execute(
                        "DELETE FROM fleet_transponders WHERE pixel_kart_id=? AND kind=?", (kart_id, kind)
                    )
                    if tx:
                        self.db_connection.execute(
                            "INSERT INTO fleet_transponders (pixel_kart_id,tx,kind) VALUES (?,?,?)",
                            (kart_id, tx, kind),
                        )
        except sqlite3.Error as error:
            raise ValueError("The timing PC could not save the kart. Try again.") from error
        self.reload_fleet()
        self.refresh_kart_manager()
        return kart_id

    def kart_pass_verification(self):
        last_seen = dict(self.db_connection.execute("""
            SELECT tx, (
                SELECT pass_time FROM hits WHERE hits.tx = timing.tx
                AND source IN ('live', 'history-import', 'walk-in', 'lap-race', 'individual', 'finished-kart', 'swapped-kart')
                AND hits > 0
                ORDER BY pass_time DESC LIMIT 1
            ) FROM (SELECT DISTINCT tx FROM fleet_transponders WHERE kind='Common' AND tx <> '') AS timing
            """))
        verified = {}
        for kart in self.phone_fleet:
            ids = kart["timing_ids"]
            last = max((last_seen[tx] for tx in ids if last_seen.get(tx)), default="")
            if not ids:
                label = "No timing ID"
            elif (len(ids) != 1 or "Shared timing transponder" in kart["issues"]
                  or "Invalid timing transponder ID" in kart["issues"]):
                label = "Check assignment"
            else:
                label = "Pass verified" if last else "No pass recorded"
            verified[kart["id"]] = label, last
        return verified

    def build_kart_manager(self, parent):
        title = "Kart Manager"
        form = ttk.Frame(parent, padding=8)
        form.pack(fill="both", expand=True)
        form.columnconfigure(0, weight=1)
        form.rowconfigure(1, weight=1)
        search = tk.StringVar()
        filter_value = tk.StringVar(value="All karts")
        status = tk.StringVar()
        toolbar = ttk.Frame(form)
        toolbar.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(toolbar, text="Search number, name or transponder").pack(side="left")
        ttk.Entry(toolbar, textvariable=search, width=28).pack(side="left", padx=6)
        ttk.Combobox(toolbar, textvariable=filter_value, state="readonly", width=18, values=(
            "All karts", "Pass verified", "Not verified", "Ready", "Out of service", "Inactive", "Needs attention"
        )).pack(side="left", padx=(0, 8))
        roster = ttk.Treeview(form, columns=("Number", "Saved name", "21-day avg", "Laps", "Timing ID", "Shutdown ID", "Status",
                                             "Decoder pass", "Last pass"),
                              show="headings", selectmode="browse", height=10)
        roster.grid(row=1, column=0, sticky="nsew")
        for heading, width in zip(roster["columns"], (58, 114, 95, 55, 74, 80, 92, 118, 133)):
            roster.heading(heading, text=heading)
            roster.column(heading, width=width, minwidth=55, anchor="w" if heading == "Saved name" else "center")
        roster.tag_configure("attention", foreground="#8b3f00")
        roster.tag_configure("verified", foreground="#17665e")
        scroll = ttk.Scrollbar(form, command=roster.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        roster.configure(yscrollcommand=scroll.set)
        horizontal = ttk.Scrollbar(form, orient="horizontal", command=roster.xview)
        horizontal.grid(row=2, column=0, sticky="ew")
        roster.configure(xscrollcommand=horizontal.set)
        editor = ttk.LabelFrame(form, text="Kart details", padding=10)
        editor.grid(row=1, column=2, sticky="nsew", padx=(10, 0))
        editor.columnconfigure(1, weight=1)
        fields = {}
        for row, (key, label) in enumerate((
            ("number", "Kart number"), ("name", "Saved name"),
            ("timing", "Timing ID"), ("shutdown", "Shutdown ID"),
        )):
            ttk.Label(editor, text=label).grid(row=row, column=0, sticky="w", padx=(0, 6))
            fields[key] = tk.StringVar()
            ttk.Entry(editor, textvariable=fields[key], width=20).grid(row=row, column=1, sticky="ew", pady=3)
        flags = {key: tk.BooleanVar(value=True) for key in ("active", "operational")}
        for row, (label, flag) in enumerate(zip(("Active in fleet", "In service"), flags.values()), 4):
            ttk.Checkbutton(editor, text=label, variable=flag).grid(row=row, column=1, sticky="w")
        issues = tk.StringVar()
        ttk.Label(editor, textvariable=issues, wraplength=220, foreground="#8b3f00").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        current = {}
        sort_column = None
        descending = True
        rendered = None
        lap_totals = {}
        lap_days = set()
        stats_queue = queue.SimpleQueue()
        stats_running = False
        next_stats = 0.0
        stats_error = False

        def collect_stats():
            nonlocal lap_totals, lap_days, stats_running, stats_error
            try:
                result = stats_queue.get_nowait()
            except queue.Empty:
                form.after(80, collect_stats)
                return
            stats_running = False
            stats_error = result is None
            if result is not None:
                lap_totals, lap_days = result
            if self.notebook.select() == str(parent):
                refresh()

        def request_stats():
            nonlocal stats_running, next_stats
            now = time.monotonic()
            if stats_running or now < next_stats:
                return
            stats_running, next_stats = True, now + 15
            archive = self.database_path.with_name(DEMO_DATABASE_PATH.name)
            if not archive.is_file():
                archive = DEMO_DATABASE_PATH

            def read():
                try:
                    stats_queue.put(running_lap_stats(self.database_path, archive, datetime.now()))
                except (sqlite3.Error, OSError, ValueError):
                    stats_queue.put(None)

            threading.Thread(target=read, daemon=True).start()
            form.after(80, collect_stats)

        def load(kart):
            current.clear()
            current.update(kart)
            for key, field in fields.items():
                field.set(kart.get(key, ""))
            for key, flag in flags.items():
                flag.set(kart.get(key, True))
            issues.set("\n".join(kart.get("issues", ())))

        def refresh(selected=None):
            nonlocal rendered
            request_stats()
            terms = search.get().casefold().split()
            filter_name = filter_value.get()
            verification = self.kart_pass_verification()
            owners = Counter(tx for kart in self.phone_fleet for tx in set(kart["timing_ids"]))
            laps_by_kart = {}
            rows = []
            for kart in self.phone_fleet:
                finding, stamp = verification[kart["id"]]
                availability = ("Inactive" if not kart["active"] else "Ready" if kart["operational"] else "Out of service")
                if filter_name == "Needs attention":
                    if not kart["issues"]:
                        continue
                elif filter_name in ("Pass verified", "Not verified"):
                    if (filter_name == "Pass verified") != (finding == "Pass verified"):
                        continue
                elif filter_name not in ("All karts", availability):
                    continue
                ids = (*kart["timing_ids"], *kart["shutdown_ids"])
                text = " ".join((str(kart["number"]), kart["name"], *ids)).casefold()
                if all(term in text for term in terms):
                    sample = [lap_totals[tx] for tx in set(kart["timing_ids"]) if owners[tx] == 1 and tx in lap_totals]
                    count = sum(laps for laps, _ in sample)
                    average = sum(seconds for _, seconds in sample) / count if count else None
                    laps_by_kart[kart["id"]] = count, average
                    tags = ("attention",) if kart["issues"] else ("verified",) if finding == "Pass verified" else ()
                    values = (kart["number"], kart["name"], duration_text(average) if average is not None else "—",
                              count, ", ".join(kart["timing_ids"]), ", ".join(kart["shutdown_ids"]),
                              availability, finding, self.format_summary_datetime(datetime.fromisoformat(stamp)) if stamp else "")
                    rows.append((str(kart["id"]), values, tags))
            if sort_column == "Last pass":
                rows.sort(key=lambda row: verification[int(row[0])][1], reverse=descending)
            elif sort_column == "Decoder pass":
                order = {"Pass verified": 0, "Check assignment": 1, "No pass recorded": 2, "No timing ID": 3}
                rows.sort(key=lambda row: order[verification[int(row[0])][0]], reverse=not descending)
            elif sort_column == "Laps":
                rows.sort(key=lambda row: laps_by_kart[int(row[0])][0], reverse=descending)
            elif sort_column == "21-day avg":
                def average_key(row):
                    average = laps_by_kart[int(row[0])][1]
                    return average is None, (average or 0) * (1 if descending else -1)
                rows.sort(key=average_key)
            if rows != rendered:
                rendered = rows
                scroll_position = roster.yview()[0]
                roster.delete(*roster.get_children())
                for kart_id, values, tags in rows:
                    roster.insert("", "end", iid=kart_id, values=values, tags=tags)
                roster.yview_moveto(scroll_position)
            visible_selection = str(selected if selected is not None else current.get("id", ""))
            if roster.exists(visible_selection) and roster.selection() != (visible_selection,):
                roster.selection_set(visible_selection)
            if selected is not None and roster.exists(visible_selection):
                roster.see(visible_selection)
            coverage = ("Lap average unavailable" if stats_error else f"{len(lap_days)} recorded lap days in the last 21 days")
            status.set(f"{len(roster.get_children())} shown of {len(self.phone_fleet)} karts · {coverage}")

        def sort_by(column):
            nonlocal sort_column, descending
            descending = not descending if sort_column == column else True
            sort_column = column
            refresh()

        def select(event=None):
            selected = roster.selection()
            if selected:
                kart = next((kart for kart in self.phone_fleet if str(kart["id"]) == selected[0]), None)
                if kart and kart["id"] != current.get("id"):
                    load(kart)

        def add():
            roster.selection_remove(*roster.selection())
            load({})

        def show_pixel_details():
            details = self.pixel_fleet_details.get(current.get("id"))
            if not details:
                messagebox.showinfo("Pixel Details", "This kart has no imported Pixel details.", parent=self.root)
                return
            dialog = tk.Toplevel(self.root)
            dialog.title("Pixel Details")
            dialog.transient(self.root)
            panel = ttk.Frame(dialog, padding=12)
            panel.pack(fill="both", expand=True)
            ttk.Label(panel, text=current["name"], font=("Segoe UI", 12, "bold")).pack(anchor="w", pady=(0, 8))
            model = details.get("model", {})
            categories = ", ".join(category["name"] for category in details.get("categories", ()))
            engine = details.get("engine", {})
            service_date = details.get("service_date")
            if service_date and not service_date.startswith(("0000-", "0001-")):
                service_date = datetime.fromisoformat(service_date).strftime("%d/%m/%Y")
            else:
                service_date = ""
            last_use = engine.get("last")
            if last_use and not last_use.startswith("0000-"):
                last_use = self.format_summary_datetime(datetime.fromisoformat(last_use))
            for label, value in (
                ("Model", model.get("name")), ("Manufacturer", model.get("brand")), ("Power", model.get("power")),
                ("Description", model.get("description")), ("Categories", categories),
                ("In-service date", service_date), ("Fleet code", details.get("code")),
                ("Color", details.get("color")), ("Shutdown track", details.get("shutdown_track") or ""),
                ("Automatic engine logging", "Enabled" if details.get("automatic_engine_hours") else "Disabled"),
                ("Engine-use records", engine.get("events")), ("Logged engine-use minutes", engine.get("minutes")),
                ("Last engine-use record", last_use),
            ):
                if value and value != "0001-01-01":
                    ttk.Label(panel, text=f"{label}  -  {value}", wraplength=440).pack(anchor="w", pady=2)
            ttk.Button(panel, text="Close", command=dialog.destroy).pack(anchor="e", pady=(10, 0))

        def reload_selected():
            nonlocal next_stats
            next_stats = 0.0
            self.reload_fleet()
            kart = next((item for item in self.phone_fleet if item["id"] == current.get("id")), None)
            if kart:
                load(kart)
            refresh()

        def save():
            data = {key: field.get() for key, field in fields.items()}
            try:
                data["number"] = int(data["number"])
            except ValueError:
                messagebox.showerror(title, "Enter a kart number from 1 to 9999.", parent=self.root)
                return
            data.update(id=current.get("id", 0), revision=current.get("revision"),
                        **{key: flag.get() for key, flag in flags.items()})
            replace_multiple = any(len(current.get(f"{field}_ids", ())) > 1 and data[field].strip() != current[field]
                                   for field in ("timing", "shutdown"))
            if replace_multiple:
                if not messagebox.askyesno(title, "Replace all existing IDs in the changed assignment?",
                                           parent=self.root, default="no"):
                    return
                data["replace_multiple"] = True
            try:
                kart_id = self.save_companion_kart(data)
            except ValueError as error:
                messagebox.showerror(title, str(error), parent=self.root)
                return
            load(next(kart for kart in self.phone_fleet if kart["id"] == kart_id))
            refresh(kart_id)
            status.set(f"Saved {current['name']}.")

        roster.bind("<<TreeviewSelect>>", select)
        for column in ("21-day avg", "Laps", "Decoder pass", "Last pass"):
            roster.heading(column, command=lambda column=column: sort_by(column))
        search.trace_add("write", lambda *_: refresh())
        filter_value.trace_add("write", lambda *_: refresh())
        ttk.Button(toolbar, text="Add Kart", command=add).pack(side="left")
        ttk.Button(toolbar, text="Reload", command=reload_selected).pack(side="left", padx=5)
        ttk.Button(editor, text="Pixel Details", command=show_pixel_details).grid(row=7, column=0, sticky="w", pady=(12, 0))
        ttk.Button(editor, text="Save Kart", command=save).grid(row=7, column=1, sticky="e", pady=(12, 0))
        ttk.Label(form, textvariable=status).grid(row=3, column=0, sticky="w", pady=(6, 0))
        refresh(self.phone_fleet[0]["id"] if self.phone_fleet else None)
        select()
        self.refresh_kart_manager = refresh
        self.refresh_visible_kart_manager = lambda *_: refresh() if self.notebook.select() == str(parent) else None
        self.notebook.bind("<<NotebookTabChanged>>", self.refresh_visible_kart_manager, add="+")

    def group_live_karts(self, name, keys):
        states = [self.kart_state[key] for key in keys]
        now = datetime.now()
        race = self.race_control.snapshot()
        if len(states) < 2 or len({state["tx"] for state in states}) != len(states):
            raise ValueError("Select at least two different karts.")
        if any((state.get("walk_in") and self.uses_live_group_heading(state))
               or not self.kart_is_live(state, race, now) for state in states):
            raise ValueError("Select active karts that are available to group.")
        shared = [state.get("shared_clock") for state in states]
        if any(shared):
            if (not all(shared) or race["status"] not in ("Running", "Paused")
                    or any(state.get("shared_phase") != self.race_control.phase_key for state in states)):
                raise ValueError("Select karts on the same running race clock, or independently timed karts.")
            # Shared-race groups are display groups within the same race and retain its rules.
            taken = {state["display_group"].casefold() for state in self.kart_state.values()
                     if state.get("shared_phase") == self.race_control.phase_key and state.get("display_group")}
            name = self.available_group_name(name, "Group", taken | {"main race"})
            for state in states:
                state["display_group"] = name
        else:
            if any(state.get("paused_at") for state in states):
                raise ValueError("Resume stopped individual clocks before grouping those karts.")
            deadline = min(self.kart_deadline(state) for state in states)
            if deadline <= now:
                raise ValueError("Select karts whose timers are still running.")
            start = min(self.first_kart_crossing(state) for state in states)
            minutes = (deadline - start).total_seconds() / 60
            name = self.walk_in_group_name(name)
            group_id = uuid4().hex
            group_ref = session_reference("W", now)
            for state in states:
                if state.get("walk_in") and (previous := self.live_walk_in_clock(state)):
                    previous["karts"].pop(state["tx"], None)
                    if not previous["karts"]:
                        previous["finished"] = True
                        self.countdown_display.running_groups.discard(previous["id"])
            self.walk_in_groups[group_id] = {
                "name": name, "minutes": minutes, "phase": self.race_control.phase_key, "armed_at": now,
                "karts": {state["tx"]: key for key, state in zip(keys, states)},
                "start_time": start, "first_crossing": start,
                "finished": False, "id": group_id,
                "session_id": group_ref,
            }
            for key, state in zip(keys, states):
                tx = state["tx"]
                if self.active_session_karts.get(tx) == key:
                    self.active_session_karts.pop(tx)
                state.update(display_id=group_ref, display_group=name, start_time=start, session_minutes=minutes,
                             auto_timer=False, walk_in=True, paused_at=None, paused_seconds=0)
            self.countdown_display.running_groups.difference_update(keys)
        for key in keys:
            self.refresh_kart_row(key)

    @staticmethod
    def available_group_name(name, prefix, taken):
        base = name[:64]
        if base and base.casefold() not in taken:
            return base
        base = base or prefix
        number = 2 if name else 1
        while True:
            suffix = f" {number}"
            candidate = f"{base[:64 - len(suffix)]}{suffix}"
            if candidate.casefold() not in taken:
                return candidate
            number += 1

    def walk_in_group_name(self, name):
        names = [group["name"] for group in self.walk_in_groups.values() if not group["finished"]]
        taken = {label.casefold() for group_name in names for label in
                 (group_name, self.walk_in_label(group_name), group_name.removeprefix("Walk-in · "))}
        return self.available_group_name(name, "Walk-in", taken)

    def find_walk_in_group(self, tx, receipt):
        finished_group = None
        for group in reversed(self.walk_in_groups.values()):
            if tx not in group["karts"] or receipt < group["armed_at"]:
                continue
            if not group["finished"]:
                return group
            if finished_group is None and group["phase"] == self.race_control.phase_key:
                finished_group = group
        return finished_group

    def last_finished_run(self, tx, previous, stamp):
        finish = previous.get("manual_finish") or previous.get("finished_at")
        if finish is None and previous.get("auto_timer") and countdown_remaining(previous, stamp) <= timedelta(0):
            finish = self.kart_deadline(previous)
        kart, ended_at = (previous, finish) if finish is not None and finish <= stamp else (None, None)
        for group in reversed(self.walk_in_groups.values()):
            state = self.kart_state.get(group["karts"].get(tx))
            if state is None or not group["start_time"]:
                continue
            finish = state.get("manual_finish") or state.get("lap_finished_at") or self.group_end_time(group, stamp)
            if finish is not None and finish <= stamp and (ended_at is None or finish > ended_at):
                kart, ended_at = state, finish
            break
        return kart, ended_at

    def group_laps_left(self, group):
        target = group["lap_target"]
        return max((max(0, target - len(state.get("timer_laps", ())))
                    for key in group["karts"].values()
                    if not (state := self.kart_state.get(key, {})).get("manual_finish")), default=0)

    def group_end_time(self, group, stamp):
        if group.get("manual_end"):
            return group["manual_end"]
        if group["start_time"] is None:
            return None
        if group.get("lap_target"):
            if group.get("set_closed_at"):
                return group["set_closed_at"]
            return min((state.get("lap_finished_at") or state["timer_last_pass"]
                        for key in group["karts"].values()
                        if (state := self.kart_state.get(key)) and len(state["timer_laps"]) >= group["lap_target"]),
                       default=None)
        deadline = self.walk_in_deadline(group)
        return deadline if countdown_remaining(group, stamp) <= timedelta(0) else None

    @staticmethod
    def join_window_closed(group, stamp):
        if group.get("lap_target"):
            return False
        join_until = group.get("join_until")
        return join_until is not None and (stamp >= join_until or countdown_remaining(group, stamp) <= timedelta(0))

    def current_group_roster(self, group, now):
        closed = self.join_window_closed(group, now)
        return [(tx, key) for tx, key in group["karts"].items()
                if key in self.kart_state or tx in group.get("kart_armed_at", {}) or not closed]

    def can_join_automatic_group(self, tx, enrolled, independent, queued):
        control = self.race_control
        if (independent or self.timer_enabled.get() or control.phase.laps
                or not any(tx == candidate for candidate, _, _ in self.walk_in_fleet)):
            return False
        if queued:
            return True
        if enrolled or tx in control.passes or (control.status == "Ready" and control.clock_held):
            return False
        if control.status == "Ready":
            return control.name == "Open session"
        return control.status == "Finished" or bool(control.timed_karts or control.passes)

    def edit_next_group_duration(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("Next Group Duration")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text=f"Default duration · {self.default_time.get()} minutes").pack(anchor="w", pady=(0, 6))
        duration = self.duration_picker(form, (self.next_group_minutes or self.default_time.get()) * 60)
        duration.pack(fill="x")

        def save(use_default=False):
            try:
                minutes = 0 if use_default else self.picked_duration(duration) // 60
                self.apply_companion_action({"command": "next-group-duration", "minutes": minutes})
            except ValueError as error:
                messagebox.showerror("Next Group Duration", str(error), parent=dialog)
                return
            dialog.destroy()

        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(8, 0))
        ttk.Button(actions, text="Use Default", command=lambda: save(True)).pack(side="left")
        duration.bind("<<ComboboxSelected>>", lambda event: save())
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right", padx=6)
        dialog.grab_set()

    def set_next_group_duration(self, minutes):
        if type(minutes) is not int or not 0 <= minutes <= 999:
            raise ValueError("Set the next group from 1 to 999 minutes, or use 0 to clear it.")
        self.next_group_minutes = minutes or None
        self.next_group_armed_at = datetime.now() if minutes else None
        self.update_next_group_label()

    def update_next_group_label(self):
        value = f"{self.next_group_minutes} min queued" if self.next_group_minutes else "Default"
        self.next_group_label.set(f"Next Group · {value}")

    def join_automatic_group(self, tx, stamp, receipt, minutes, *, use_next_duration=True):
        join_key = "auto_join_minutes" if use_next_duration else "auto_join_duration"
        group = next(
            (group for group in reversed(self.walk_in_groups.values())
             if group.get("auto_join_minutes") is not None
             and group.get(join_key, group["auto_join_minutes"]) == minutes
             and not group["finished"] and not group.get("manual_end") and not group.get("lap_target")
             and tx not in group["karts"] and tx not in group.get("swapped_out", ()) and group["start_time"] <= stamp and not self.join_window_closed(group, stamp)),
            None,
        )
        if group is None:
            duration = minutes
            if (use_next_duration and self.next_group_minutes is not None
                    and self.next_group_armed_at is not None and stamp >= self.next_group_armed_at):
                duration = self.next_group_minutes
                self.set_next_group_duration(0)
            group_id = uuid4().hex
            group = {
                "name": self.walk_in_group_name(""), "minutes": duration, "phase": self.race_control.phase_key,
                "armed_at": receipt, "karts": {}, "start_time": stamp, "first_crossing": stamp,
                "finished": False, "id": group_id,
                "session_id": session_reference("W", stamp),
                "join_until": stamp + timedelta(minutes=self.runtime_rules["join_minutes"]),
                "auto_join_minutes": minutes, "auto_join_duration": duration,
            }
            self.walk_in_groups[group_id] = group
        group["karts"][tx] = f"walk-in:{group['id']}:{tx}"
        return group

    def route_walk_in_crossing(self, group, hit_data, line, receipt, counter, store_hit, recovering):
        tx, hits, stamp, precision, source_time = hit_data
        if store_hit:
            self.record_hit(tx, hits, stamp, receipt, precision, source_time, line, None,
                            f"{group['session_id']}:{tx}", "walk-in")
        self.process_walk_in_pass(group, tx, hits, stamp, counter, precision, source_time, recovering)
        kart = self.kart_state.get(group["karts"][tx], {})
        if group.get("lap_target") and kart.get("lap_finished_at") == stamp:
            group.setdefault("lap_finish_received_at", receipt)
        return group["session_id"]

    def process_walk_in_pass(self, group, tx, hits, stamp, counter, precision, source_time, recovering=False):
        assigned = group.get("kart_armed_at", {}).get(tx)
        if (group["finished"] or group.get("manual_end") or (assigned and stamp < assigned)
                or self.kart_state.get(group["karts"][tx], {}).get("manual_finish")):
            return
        if group["start_time"] is None:
            if group.get("held"):
                return
            group["start_time"] = stamp
        kart = self.kart_state.get(group["karts"][tx], {})
        target = group.get("lap_target", 0)
        end = self.group_end_time(group, stamp)
        if (stamp < group.get("set_armed_at", group["start_time"]) or (target and len(kart.get("timer_laps", ())) >= target)
                or (end and stamp > end)):
            return
        if target and end:
            result_id = f"walk-in:{group['id']}:set-{group['lap_set'] + 1}"
            if result_id in self.pending_session_results or result_id in self.completed_sessions:
                return
        if group.get("first_crossing") is None:
            group["first_crossing"] = self.group_first_crossing(group) or stamp
        if group.get("join_from_crossing") and "join_until" not in group:
            group["join_until"] = stamp + timedelta(minutes=self.runtime_rules["join_minutes"])
        self.update_kart_from_hit(
            group["karts"][tx], tx, hits, stamp, counter, precision, source_time,
            walk_in=group, recovering=recovering,
        )
        if target:
            kart = self.kart_state[group["karts"][tx]]
            if len(kart["timer_laps"]) >= target:
                kart.setdefault("lap_finished_at", stamp)
                if end is None or stamp < end:
                    group["set_closed_at"] = stamp
                if end and stamp < end:
                    for key in group["karts"].values():
                        state = self.kart_state.get(key, {})
                        last = state.get("timer_last_scored")
                        if last and last > stamp:
                            laps = state["timer_laps"]
                            last = trim_laps_after(laps, last, stamp)
                            state["timer_last_pass"] = last
                            state.pop("lap_finished_at", None)
                            if laps:
                                state["timer_last_scored"] = last
                            else:
                                state.pop("timer_last_scored", None)

    @staticmethod
    def set_report_scope(report):
        if report.get("lap_series") and report.get("lap_set"):
            return report["lap_series"], report["lap_set"]
        parts = report.get("result_id", "").rsplit(":set-", 1)
        if len(parts) == 2 and parts[0].startswith("walk-in:") and parts[1].isdigit():
            return parts[0].removeprefix("walk-in:"), int(parts[1])
        return None, 0

    def completed_set_reports(self):
        selected = self.grid.selection()
        node = (self.grid.parent(selected[0]) or selected[0]) if selected else None
        reference = next((key for key, row in self.live_group_rows.items() if node == row), None)
        scope = None
        if reference and reference[0] == "walk-in":
            scope = next((group["id"] for group in self.walk_in_groups.values()
                          if group["session_id"] == reference[1]), None)
        elif reference and reference[0] == "race":
            scope = self.race_control.series_id

        reports = []
        for report in self.completed_sessions.values():
            scope_id, number = self.set_report_scope(report)
            if scope_id:
                reports.append((scope_id, number, report))
        if not reports:
            return []
        if not scope:
            active = {group["id"] for group in self.walk_in_groups.values() if not group["finished"] and group.get("lap_target")}
            if self.race_control.phase.laps:
                active.add(self.race_control.series_id)
            available = [entry for entry in reports if entry[0] in active] or reports
            scope = max(available, key=lambda entry: entry[2]["end_time"])[0]
        selected_reports = [(number, report) for key, number, report in reports if key == scope]
        return [report for _, report in sorted(selected_reports, key=lambda entry: entry[0])]

    def print_completed_sets(self):
        reports = self.completed_set_reports()
        if not reports:
            messagebox.showinfo("Print Sets", "There are no completed sets for this race.", parent=self.root)
            return
        self.submit_lap_reports(reports, self.kart_names)

    def print_lap_times(self, extended=False) -> None:
        selected = self.sessions_tree.selection()
        if not selected:
            messagebox.showinfo("Print Lap Times", "Select a session in Session Summary.", parent=self.root)
            return
        session = self.summary_sessions.get(selected[0]) or self.session_history_totals[selected[0]]
        kart_names = self.kart_names
        if "archive_id" in session:
            kart_names = {**kart_names, **self.archived_kart_names}
        self.submit_lap_report(session, kart_names, extended=extended)

    def submit_lap_report(self, session, kart_names, extended=False, job_id=None, colour=None):
        self.submit_lap_reports((session,), kart_names, extended=extended, job_id=job_id, colour=colour)

    def submit_lap_reports(self, sessions, kart_names, *, extended=False, job_id=None, colour=None):
        colour = colour if type(colour) is bool else self.print_colour.get()

        def submit_report(session):
            try:
                print_lap_report(session, kart_names, extended=extended, colour=colour)
            except OSError as error:
                self.print_errors.put(str(error))
            else:
                if job_id is not None:
                    try:
                        with closing(sqlite3.connect(self.database_path)) as db, db:
                            db.execute("INSERT OR IGNORE INTO automatic_print_receipts VALUES (?)", (job_id,))
                            db.execute("DELETE FROM automatic_print_jobs WHERE job_id=?", (job_id,))
                    except sqlite3.Error as error:
                        self.print_errors.put(f"Windows accepted the print, but its receipt could not be saved: {error}")
                    with self.auto_print_lock:
                        self.pending_auto_reports.pop(job_id, None)

        def submit_batch():
            for session in sessions:
                submit_report(session)

        threading.Thread(target=submit_batch, name="lap-report-print", daemon=job_id is None and len(sessions) == 1).start()

    @staticmethod
    def encode_state_value(value):
        if isinstance(value, datetime):
            return {"_datetime": value.isoformat()}
        if isinstance(value, timedelta):
            return {"_seconds": value.total_seconds()}
        raise TypeError(f"Cannot save timing state value {type(value).__name__}.")

    @staticmethod
    def decode_state_value(value):
        if "_datetime" in value:
            return datetime.fromisoformat(value["_datetime"])
        if "_seconds" in value:
            return timedelta(seconds=value["_seconds"])
        return value

    def checkpoint(self):
        try:
            self.refresh_runtime_config()
            self.save_app_state()
        except sqlite3.Error as error:
            self.add_list_item(f"Timing state save will retry: {error}")
        self.root.after(1000, self.checkpoint)

    def save_app_state(self, *, within_transaction=False):
        selected = self.sessions_tree.selection()
        elapsed_offset = time.time() - time.perf_counter()
        with self.auto_print_lock:
            pending = self.pending_auto_reports.copy()
        displays = self.saved_displays.copy() if self.headless else {}
        for kind in PUBLIC_DISPLAYS:
            display = getattr(self, kind)
            if display and display.winfo_exists():
                displays[kind] = {"geometry": display.geometry(),
                                  "fullscreen": bool(display.attributes("-fullscreen")),
                                  "monitor": getattr(display, "monitor_name", None)}
        state = {
            "race": self.race_control.save_state(),
            "timer_enabled": self.timer_enabled.get(),
            "cycle_track_groups": self.cycle_track_groups.get(),
            "print_colour": self.print_colour.get(),
            "spectator_capacity": self.spectator_capacity,
            "default_time": self.default_time.get(),
            "next_group_minutes": self.next_group_minutes,
            "next_group_armed_at": self.next_group_armed_at,
            "session_gap": self.session_gap_minutes.get(),
            "kart_state": self.kart_state,
            "walk_in_groups": self.walk_in_groups,
            "swap_holds": self.swap_holds,
            "pending_session_results": self.pending_session_results,
            "active_session_karts": self.active_session_karts,
            "queued_drivers": self.queued_drivers,
            "current_session_id": self.current_session_id,
            "live_session_ref": self.live_session_ref,
            "last_session_hit": None if self.last_session_hit_monotonic is None else
                self.last_session_hit_monotonic + elapsed_offset,
            "pending_auto_reports": pending,
            "planner_day": self.race_planner.day.isoformat(),
            "tab": self.notebook.index(self.notebook.select()),
            "tab_title": self.notebook.tab(self.notebook.select(), "text"),
            "tab_key": next((key for key, pane in self.workspace_tabs.items()
                             if str(pane) == self.notebook.select()), None),
            "window_positions": self.window_positions,
            "selected_session": selected[0] if selected else "",
            **displays,
        }
        with (nullcontext() if within_transaction else self.db_connection):
            self.db_connection.execute(
                """INSERT INTO timing_app_state (id, state) VALUES (1, ?)
                   ON CONFLICT(id) DO UPDATE SET state=excluded.state""",
                (json.dumps(state, default=self.encode_state_value),),
            )

    def restore_app_state(self):
        saved = self.db_connection.execute("SELECT state FROM timing_app_state WHERE id=1").fetchone()
        if saved is None:
            return None
        state = json.loads(saved[0], object_hook=self.decode_state_value)
        self.race_control.restore_state(state["race"])
        self.timer_enabled.set(state["timer_enabled"])
        if "rules" in self.config_store.seeded and state.get("cycle_track_groups"):
            self.runtime_rules = {**self.runtime_rules, "cycle_groups": True}
            self.rules_revision = self.config_store.save("rules", self.runtime_rules, expected=self.rules_revision)
            self.cycle_track_groups.set(True)
        self.print_colour.set(state.get("print_colour", True))
        self.spectator_capacity = state.get("spectator_capacity", 12)
        self.default_time.set(state["default_time"])
        self.race_control.set_open_default(self.default_time.get())
        self.next_group_minutes = state.get("next_group_minutes")
        self.next_group_armed_at = state.get("next_group_armed_at")
        self.update_next_group_label()
        self.session_gap_minutes.set(state["session_gap"])
        self.kart_state = state["kart_state"]
        self.walk_in_groups = state.get("walk_in_groups", {})
        self.swap_holds = state.get("swap_holds", {})
        self.pending_session_results = state.get("pending_session_results", {})
        self.recover_calendar_results(state)
        self.active_session_karts = state["active_session_karts"]
        self.queued_drivers = state.get("queued_drivers", {})
        self.current_session_id = state["current_session_id"]
        self.live_session_ref = state.get("live_session_ref", "")
        if state["last_session_hit"] is not None:
            self.last_session_hit_monotonic = state["last_session_hit"] - (time.time() - time.perf_counter())
        pending = dict(state["pending_auto_reports"])
        pending.update((job_id, json.loads(report, object_hook=self.decode_state_value))
                       for job_id, report in self.db_connection.execute("SELECT job_id,report FROM automatic_print_jobs"))
        completed = {row[0] for row in self.db_connection.execute("SELECT job_id FROM automatic_print_receipts")}
        self.pending_auto_reports = {job_id: report for job_id, report in pending.items() if job_id not in completed}
        return state

    def load_completed_sessions(self):
        self.completed_sessions.update(
            (row[0], json.loads(row[1], object_hook=self.decode_state_value))
            for row in self.db_connection.execute("SELECT result_id, result FROM completed_sessions")
        )
        self.refresh_passing_delays(recalculate=True)

    def refresh_passing_delays(self, *, recalculate=False):
        if recalculate:
            self.average_max_pass = average_max_pass_seconds(self.completed_sessions.values())
        kart, between_sets, test = passing_delays(self.average_max_pass, self.runtime_rules)
        basis = (f"Average of slowest laps {self.average_max_pass:.1f} s" if self.average_max_pass is not None
                 else "Fallback delays while lap history builds")
        self.passing_delay_summary.set(f"{basis} · Kart re-arm {kart} s · Between sets {between_sets} s · Test crossing {test} s")

    def store_calendar_results(self, reports, *, automatic_print=False):
        inserted = {}
        with self.db_connection:
            for report in reports:
                result_id = str(report.get("result_id") or report["session_id"])
                report["result_id"] = result_id
                if self.db_connection.execute(
                    "INSERT OR IGNORE INTO completed_sessions (result_id,result) VALUES (?,?)",
                    (result_id, json.dumps(report, default=self.encode_state_value)),
                ).rowcount:
                    inserted[result_id] = report
                    if automatic_print and report.get("auto_print", True):
                        self.db_connection.execute(
                            "INSERT OR IGNORE INTO automatic_print_jobs VALUES (?,?)",
                            (f"result:{result_id}", json.dumps(report, default=self.encode_state_value)),
                        )
                    if report.get("booking_key"):
                        day, clock = report["booking_key"].split(" ", 1)
                        ids = {row[0] for row in self.db_connection.execute(
                            "SELECT booking_id FROM fareharbor_booking_ids WHERE race_date=? AND slot_start=?", (day, clock))}
                        selected = report.get("booking_ids") or tuple(ids)
                        identity = selected[0] if len(selected) == 1 and selected[0] in ids else ""
                        self.db_connection.execute("""INSERT OR IGNORE INTO booking_results
                            (result_id,race_date,slot_start,fareharbor_id)
                            SELECT ?,race_date,slot_start,? FROM race_bookings WHERE race_date=? AND slot_start=?""",
                            (result_id, identity, day, clock))
        if inserted:
            self.completed_sessions.update(inserted)
            self.refresh_passing_delays(recalculate=True)
        return inserted

    def recover_calendar_results(self, state):
        results = [*state.get("walk_in_results", []), *state.get("race_results", [])]
        recovered = self.race_control.recover_finished_report()
        if recovered:
            session_id = recovered["session_id"]
            queued = (*state["race"].get("completed_timed_reports", ()), *self.pending_session_results.values())
            if session_id not in self.completed_sessions and all(item["session_id"] != session_id for item in queued):
                self.add_result_totals(recovered, len(recovered["lap_times"]))
                results.append(recovered)
        return self.store_calendar_results(results)

    @staticmethod
    def kart_deadline(state):
        return countdown_deadline(state)

    def record_kart_lap(self, state, stamp, event_key, *, use_laps=False):
        if state.get("paused_at"):
            return
        if state.pop("timer_reset_pass", False):
            state["timer_last_pass"] = stamp
            state["timer_last_event"] = event_key
            return
        previous = state["timer_last_pass"]
        if previous < stamp and (use_laps or stamp <= self.kart_deadline(state)) and event_key != state["timer_last_event"]:
            state["timer_laps"].append((stamp - previous).total_seconds())
            state["timer_last_pass"] = stamp
            state["timer_last_scored"] = stamp
            state["timer_last_event"] = event_key

    @staticmethod
    def walk_in_deadline(group):
        return countdown_deadline(group)

    def queue_lap_set_result(self, group, end, *, revise=False):
        set_number = group["lap_set"] + 1
        result_id = f"walk-in:{group['id']}:set-{set_number}"
        saved = result_id in self.completed_sessions
        if not revise and (saved or result_id in self.pending_session_results):
            return
        states = {tx: self.kart_state[key] for tx, key in group["karts"].items() if key in self.kart_state}
        report = {
            "result_id": result_id,
            "session_id": group["session_id"],
            "session_name": f"{self.lap_group_name(group)} - Set {set_number}",
            "lap_series": group["id"], "lap_set": set_number,
            "start_time": group.get("set_armed_at") or self.group_first_crossing(group) or group["start_time"],
            "end_time": end,
            "kart_count": len(states),
            "lap_target": group["lap_target"],
            "lap_times": {tx: tuple(state["timer_laps"]) for tx, state in states.items()},
            "lap_tally": {tx: len(state.get("completed_set_laps", ())) + len(state["timer_laps"])
                          for tx, state in states.items()},
            "last_crossings": {tx: state.get("timer_last_scored", state["timer_last_pass"])
                               for tx, state in states.items() if state["timer_laps"]},
            "driver_assignments": {tx: state["driver"] for tx, state in states.items() if state.get("driver")},
            "auto_print": True,
        }
        self.add_result_totals(report, len(states))
        if saved:
            with self.db_connection:
                self.db_connection.execute("UPDATE completed_sessions SET result=? WHERE result_id=?",
                                           (json.dumps(report, default=self.encode_state_value), result_id))
            self.completed_sessions[result_id] = report
            self.refresh_passing_delays(recalculate=True)
            self.db_refresh_pending = True
        else:
            self.pending_session_results[result_id] = report

    def collect_timed_reports(self):
        reports = self.race_control.take_timed_reports()
        for report in reports:
            report["result_id"] = report["session_id"]
            for tx in report["lap_times"]:
                kart = self.kart_state.get(self.active_session_karts.get(tx))
                if kart and kart.get("display_id") == report["session_id"]:
                    kart["finished_at"] = report["end_time"]
            if report.get("session_name") == "Open session / Race" and report["kart_count"] == 1:
                tx = next(iter(report["lap_times"]))
                report.update(session_name=self.solo_walk_in_name(tx), session_type="walk-in")
                kart = self.kart_state.get(self.active_session_karts.get(tx))
                if kart and kart.get("display_id") == report["session_id"]:
                    report["start_time"] = kart.get("entry_first_crossing", self.first_kart_crossing(kart))
            self.add_result_totals(report, len(report["lap_times"]))
        now = datetime.now()
        settle_before = now - timedelta(seconds=DECODER_SETTLE_SECONDS)
        for group in self.walk_in_groups.values():
            if group["finished"] or group["start_time"] is None:
                continue
            end = self.group_end_time(group, now)
            if end is None or end > now:
                continue
            manual_end = group.get("manual_end")
            if manual_end is None and end > settle_before:
                continue
            if manual_end is None and group.get("lap_target"):
                self.queue_lap_set_result(group, end)
            if manual_end is None and self.group_has_next_set(group):
                continue
            group["finished"] = True
            group["finished_at"] = end
            kart_states = {tx: self.kart_state[key] for tx, key in group["karts"].items() if key in self.kart_state}
            if not kart_states or (len(kart_states) == 1 and next(iter(kart_states.values())).get("manual_finish")):
                continue
            solo = len(kart_states) == 1
            lap_times = {tx: (*state.get("completed_set_laps", ()), *state["timer_laps"]) for tx, state in kart_states.items()}
            for state in kart_states.values():
                if state:
                    state["timer_finished"] = True
            report = {
                "result_id": "walk-in:" + group["id"],
                "session_id": group["session_id"],
                "session_name": (self.lap_group_name(group) if group.get("lap_target") else
                                 self.solo_walk_in_name(next(iter(kart_states))) if solo else group["name"]),
                "session_type": "walk-in" if solo else "walk-in-group",
                "start_time": self.group_first_crossing(group) or group["start_time"],
                "end_time": end,
                "kart_count": len(lap_times), "lap_target": sum(group.get("lap_plan", ())) if group.get("lap_target") else 0,
                "last_set_target": group.get("lap_target", 0),
                "last_set_laps": {tx: len(kart["timer_laps"]) for tx, kart in kart_states.items()},
                "lap_times": lap_times,
                "auto_print": manual_end is None and not group.get("lap_target"),
                "last_crossings": {tx: state.get("timer_last_scored", state["timer_last_pass"]) for tx, state in kart_states.items()
                                   if state and state["timer_laps"]},
                "driver_assignments": {tx: state["driver"] for tx, state in kart_states.items()
                                       if state and state.get("driver")},
            }
            self.add_result_totals(report, sum(state is not None for state in kart_states.values()))
            reports.append(report)
        due = {}
        for state in self.kart_state.values():
            if (state.get("auto_timer") and not state.get("timer_finished")
                    and countdown_remaining(state, settle_before) <= timedelta(0)):
                state["timer_finished"] = True
                due.setdefault(state.get("display_id") or state["session_id"], []).append(state)
        for session_id, states in due.items():
            report = {
                "result_id": f"individual:{session_id}:{states[0]['start_time'].isoformat()}",
                "session_id": states[0].get("display_id") or session_id,
                "start_time": min(state["start_time"] for state in states),
                "end_time": max(self.kart_deadline(state) for state in states),
                "kart_count": len(states),
                "lap_times": {state["tx"]: tuple(state["timer_laps"]) for state in states},
                "last_crossings": {state["tx"]: state.get("timer_last_scored", state["timer_last_pass"])
                                   for state in states if state["timer_laps"]},
                "driver_assignments": {state["tx"]: state["driver"] for state in states if state.get("driver")},
            }
            self.add_result_totals(report, len(states))
            reports.append(report)
        return reports

    def add_result_totals(self, report, first_crossings):
        if "drivers" not in report:
            report["drivers"] = tuple(dict.fromkeys(driver["name"] for driver in report.get("driver_assignments", {}).values()))
        report["karts"] = ", ".join(self.kart_names.get(tx, "") or "Unassigned" for tx in report["lap_times"])
        report["laps"] = sum(map(len, report["lap_times"].values()))
        report["passes"] = report["laps"] + first_crossings

    def derive_sessions(self, rows: list[sqlite3.Row], gap_minutes=None) -> list[dict[str, object]]:
        gap = timedelta(minutes=self.session_gap_minutes.get() if gap_minutes is None else gap_minutes)
        current_session_id = 0
        last_pass_time: datetime | None = None
        session_data: dict[int, dict[str, object]] = {}
        session_kart_events = {}

        for row in rows:
            pass_time = datetime.fromisoformat(row["pass_time"])
            if last_pass_time is None or pass_time - last_pass_time > gap:
                current_session_id += 1
            last_pass_time = pass_time

            tx = row["tx"]
            event_key = self.build_event_key(tx, int(row["hits"]), row["source_timestamp_text"])
            state = session_data.get(current_session_id)
            if state is None:
                state = {
                    "session_id": current_session_id,
                    "start_time": pass_time,
                    "end_time": pass_time,
                    "passes": 0,
                    "karts": set(),
                    "lap_times": {},
                    "last_crossings": {},
                }
                session_data[current_session_id] = state

            kart_event_key = (current_session_id, tx)
            previous = session_kart_events.get(kart_event_key)
            if previous and previous[0] == event_key:
                state["end_time"] = pass_time
                continue

            state["passes"] = int(state["passes"]) + 1
            state["end_time"] = pass_time
            state["karts"].add(tx)
            laps = state["lap_times"].setdefault(tx, [])
            if previous and pass_time > previous[1]:
                laps.append((pass_time - previous[1]).total_seconds())
                state["last_crossings"][tx] = pass_time
            session_kart_events[kart_event_key] = (event_key, pass_time)

        ordered = sorted(
            session_data.values(),
            key=lambda item: (item["session_id"], item["start_time"]),
        )
        for item in ordered:
            item["session_id"] = session_reference("T", item["start_time"], stable=True)
            kart_list = sorted(str(kart) for kart in item["karts"])
            item["kart_count"] = len(kart_list)
            item["karts"] = ", ".join(kart_list)
            item["laps"] = sum(map(len, item["lap_times"].values()))
        return ordered

    def open_spectator(self) -> None:
        self.open_public_display("spectator")

    def load_track_layout(self):
        row = self.db_connection.execute("SELECT layout, trace FROM track_layout WHERE id=1").fetchone()
        if row is None:
            return None, None
        data = json.loads(row["layout"])
        return TrackLayout(tuple(map(tuple, data["points"])), tuple(data["sector_seconds"]),
                           data["reference_seconds"], data["aspect"], length=data.get("length"), width=data.get("width"),
                           track_widths=tuple(data.get("track_widths", ())),
                           pits=tuple(PitArea(**pit) for pit in data.get("pits", ())),
                           corner_slowdown=data.get("corner_slowdown", 45), coils=tuple(data.get("coils", ())),
                           paths=tuple(AlternatePath(path["name"], path["split"], path["merge"], tuple(map(tuple, path["points"])))
                                       for path in data.get("paths", ())),
                           active_path=data.get("active_path")), row["trace"]

    def save_track_draft(self, draft, trace, layout):
        try:
            with self.db_connection:
                statement = """INSERT INTO track_layout (id, layout, trace) VALUES (?, ?, ?)
                               ON CONFLICT(id) DO UPDATE SET layout=excluded.layout, trace=excluded.trace"""
                self.db_connection.execute(statement, (2, json.dumps(draft), trace))
                if layout is not None:
                    self.db_connection.execute(statement, (1, json.dumps(asdict(layout)), trace))
        except sqlite3.Error as error:
            raise OSError(f"Could not save the track layout: {error}") from error
        if layout is not None:
            self.track_layout, self.track_reference_image = layout, trace

    def edit_track_layout(self):
        self.select_workspace("editor")

    def receive_track_walk(self, action):
        capture, draft = build_walk_draft(action)
        try:
            with self.db_connection:
                self.db_connection.execute("""CREATE TABLE IF NOT EXISTS track_walks (
                    id INTEGER PRIMARY KEY, capture TEXT UNIQUE NOT NULL, draft TEXT NOT NULL)""")
                self.db_connection.execute("INSERT OR IGNORE INTO track_walks(capture, draft) VALUES (?, ?)",
                                           (capture, json.dumps(draft)))
        except sqlite3.Error as error:
            raise ValueError("Could not save the track walk on this timing PC. Try sending it again.") from error
        return {"assignment_notice": "Walk received. Open Track Editor > Review Walk on the timing PC."}

    def latest_track_walk(self):
        if self.db_connection.execute("SELECT 1 FROM sqlite_master WHERE name='track_walks'").fetchone():
            row = self.db_connection.execute("SELECT draft FROM track_walks ORDER BY id DESC LIMIT 1").fetchone()
            if row:
                return json.loads(row["draft"])
        return None

    def load_track_editor(self, event=None):
        if self.headless:
            return
        if self.notebook.select() != str(self.track_editor_tab):
            if self.track_editor_zoomed and self.root.state() == "zoomed":
                self.root.state("normal")
            self.track_editor_zoomed = False
            return
        if (self.root.state() == "normal" and self.notebook.winfo_height() < 340
                and self.root.winfo_screenheight() - self.root.winfo_height() > 90):
            self.root.state("zoomed")
            self.track_editor_zoomed = True
        if self.track_editor:
            return
        laps = [lap for session in self.archived_sessions[-25:] for times in session["lap_times"].values()
                for lap in times if 5 <= lap <= 300]
        reference = round(median(laps), 1) if laps else 30
        draft = self.db_connection.execute("SELECT layout,trace FROM track_layout WHERE id=2").fetchone()
        self.track_editor = TrackEditor(self.track_editor_tab, self.track_layout,
                                        draft["trace"] if draft else self.track_reference_image,
                                        reference, self.save_track_draft,
                                        draft=json.loads(draft["layout"]) if draft else None,
                                        read_walk=self.latest_track_walk)
        self.track_editor.pack(fill="both", expand=True)

    def track_map_data(self):
        race = self.race_control.snapshot()
        phase = self.race_control.phase_key
        _, _, assignments = self.race_control.driver_roster()
        now = datetime.now()
        karts = []
        if self.track_layout:
            for key in self.current_live_keys(self.kart_rows, race, now):
                kart = self.kart_state[key]
                tx = kart["tx"]
                if tx in self.kart_numbers:
                    laps = kart.get("position_laps", ())
                    if not laps and kart["last_lap"]:
                        laps = (kart["last_lap"].total_seconds(),)
                    driver = (assignments.get(tx, {}) if kart.get("shared_phase") == phase
                              else kart.get("driver", {}))
                    karts.append((self.kart_numbers[tx], (now - kart["last_seen"]).total_seconds(), laps,
                                  driver.get("profile_id")))
        return self.track_layout, race["name"], race_display_text(self.race_control_panel.shown_state), karts

    def track_map_photos(self, codes):
        if not codes:
            return {}
        parameters = ",".join("?" for _ in codes)
        return dict(self.db_connection.execute(
            f"SELECT code, thumbnail FROM driver_photos WHERE code IN ({parameters})", tuple(codes)))

    def open_public_display(self, kind):
        display = getattr(self, kind)
        if display is None or not display.winfo_exists():
            window, *args = {
                "spectator": (SpectatorDisplay, self.spectator_data, self.spectator_capacity),
                "track_status": (TrackStatusDisplay, self.track_status_data),
                "track_map": (TrackMapDisplay, self.track_map_data, self.track_map_photos),
            }[kind]
            display = window(self.root, *args)
            setattr(self, kind, display)
            self.remember_window(display, kind)
        else:
            display.deiconify()
            display.lift()
        return display

    def choose_spectator_monitor(self, kind):
        monitors = connected_monitors()
        if not monitors:
            self.open_public_display(kind)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Choose Spectator Display")
        dialog.transient(self.root)
        options = ttk.Frame(dialog, padding=14)
        options.pack(fill="both", expand=True)
        ttk.Label(options, text="Open full screen on").pack(anchor="w")
        primary = next((monitor for monitor in monitors if monitor.primary), None)
        display = ttk.Combobox(
            options, values=tuple(monitor.label_relative_to(primary) for monitor in monitors),
            state="readonly", width=48,
        )
        display.pack(fill="x", pady=(4, 8))
        if kind == "spectator":
            capacity = tk.StringVar(value=str(self.spectator_capacity))
            rows = ttk.Frame(options)
            rows.pack(fill="x", pady=(0, 8))
            ttk.Label(rows, text="Karts on track").pack(side="left")
            ttk.Spinbox(rows, from_=1, to=64, textvariable=capacity, width=5).pack(side="left", padx=6)
        previous = getattr(getattr(self, kind), "monitor_name", None)
        display.current(next((i for i, monitor in enumerate(monitors) if monitor.name == previous),
                             1 if len(monitors) > 1 else 0))

        def show():
            monitor = monitors[display.current()]
            if kind == "spectator":
                try:
                    value = int(capacity.get())
                    if not 1 <= value <= 64:
                        raise ValueError
                except ValueError:
                    messagebox.showerror("Spectator Display", "Set karts on track from 1 to 64.", parent=dialog)
                    return
                self.spectator_capacity = value
            dialog.destroy()
            window = self.open_public_display(kind)
            if kind == "spectator":
                window.set_capacity(self.spectator_capacity)
            window.monitor_name = monitor.name
            show_on_monitor(window, monitor)

        ttk.Button(options, text="Show", command=show).pack(side="right")
        ttk.Button(options, text="Cancel", command=dialog.destroy).pack(side="right", padx=6)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        identify_monitors(dialog, monitors)
        dialog.grab_set()
        dialog.lift()
        display.focus_set()

    def restore_public_display(self, kind, saved):
        window = self.open_public_display(kind)
        monitor_name = saved.get("monitor")
        monitor = next((item for item in connected_monitors() if item.name == monitor_name), None) if monitor_name else None
        if monitor:
            window.monitor_name = monitor.name
            if saved["fullscreen"]:
                show_on_monitor(window, monitor)
                return
        if monitor or not monitor_name:
            if not self.window_positions.get(kind, {}).get("bounds"):
                window.geometry(saved["geometry"])
            if saved["fullscreen"]:
                window.toggle_fullscreen()

    def track_status_data(self):
        race, output, now, _, _ = self.track_clock_sample
        groups = [f"{group['name']}  ·  {group['karts']} karts  ·  {group['remaining']}"
                  for group in self.shared_race_groups(race)]
        for group in self.walk_in_groups.values():
            if group["finished"] or (not group.get("lap_target") and self.group_end_time(group, now)):
                continue
            count = sum(not self.kart_state.get(key, {}).get("manual_finish")
                        for _, key in self.current_group_roster(group, now))
            progress = f"{self.group_laps_left(group)} laps" if group.get("lap_target") else self.timer_label(group, now)
            groups.append(f"{self.group_set_label(group)}  ·  {count} karts  ·  "
                          f"{progress}")
        for key in self.kart_rows:
            kart = self.kart_state[key]
            if kart.get("auto_timer") and self.kart_is_live(kart, race, now):
                label = self.live_kart_label(kart["tx"])
                groups.append(f"Walk-in · {label}  ·  {self.timer_label(kart, now)}")
        return (race["name"], f"{race['session_id']} · {race['phase']} · {race['status']}",
                race_display_text(output), race["signal"], groups)

    def spectator_data(self):
        race, output, now, _, live_keys = self.track_clock_sample
        clock = race_display_text(output)
        if not live_keys:
            latest = max((report for report in self.completed_sessions.values()
                          if report["lap_times"] and report.get("session_type") != "reconstructed"),
                         key=lambda report: report["end_time"], default=None)
            if latest:
                name = latest.get("session_name") or "Last race"
                rows = []
                for rank, tx in enumerate(ranked_karts(latest), 1):
                    times = latest["lap_times"][tx]
                    number = (self.live_kart_label(tx) if tx in self.kart_numbers else
                              self.archived_kart_names.get(tx) or self.archived_kart_numbers.get(tx, "Unassigned"))
                    number = self.spectator_driver_label(number, latest.get("driver_assignments", {}).get(tx))
                    complete = latest.get("lap_target", 0) > 0 and len(times) >= latest["lap_target"]
                    flash = complete and now - latest["end_time"] < timedelta(seconds=8)
                    target = latest.get("last_set_target") or latest.get("lap_target", 0)
                    set_laps = latest.get("last_set_laps", {}).get(tx, min(len(times), target))
                    tally = latest.get("lap_tally", {}).get(tx, len(times))
                    rows.append((rank if times else "—", number, name, "—", tally,
                                 min(times, default=None), times[-1] if times else None, ("finished",), "", f"{set_laps} / {target}" if target else "", flash))
                return name, f"Finished · {self.format_summary_datetime(latest['end_time'])}", clock, rows
        groups = [
            group for group in self.walk_in_groups.values()
            if not group["finished"] and (group.get("lap_target") or not self.group_end_time(group, now))
        ]
        if self.demo and self.summary_sessions and not groups and not self.kart_rows and race["status"] == "Ready":
            session = next(reversed(self.summary_sessions.values()))
            times = session["lap_times"]
            rows = [
                (rank, self.live_kart_label(tx), "Recorded results", "—", len(laps),
                 min(laps, default=None), laps[-1] if laps else None, ("archive",), "", "", False)
                for rank, (tx, laps) in enumerate(
                    sorted(times.items(), key=lambda item: (min(item[1], default=float("inf")), item[0])), 1
                )
            ]
            return "Indoor Raceway", f"Demo · Best-lap order · {session['start_time']:%d/%m/%Y %H:%M}", clock, rows

        rows = {}
        shown = set()
        shared_remaining = race_display_text(race)
        shared_set_time = f"{race['lap_target']} laps" if race["lap_target"] else format_clock_seconds(race["allotted_seconds"])
        between_sets = race["status"] == "Finished" and race["set_number"] and race["can_advance"]
        standings = race["standings"] if race["status"] in ACTIVE_RACE or between_sets else ()
        race_warning = not race["lap_target"] and race["status"] == "Running" and 0 < race["seconds"] <= 30
        _, _, drivers = self.race_control.driver_roster()
        for rank, (tx, laps, best, last) in enumerate(standings, 1):
            if tx in race["retired_karts"]:
                continue
            kart = self.shared_race_kart(tx)
            group_name = self.live_group_label({**kart, "shared_clock": True})
            remaining = (f"{max(0, race['lap_target'] - race['lap_progress'].get(tx, 0))} laps"
                         if race["lap_target"] else shared_remaining)
            group_key = self.live_group_key({**kart, "shared_clock": True})
            tally = race.get("lap_tally", {}).get(tx, laps)
            rows.setdefault(group_key, []).append(
                (rank, self.spectator_driver_label(self.live_kart_label(tx), drivers.get(tx)), group_name, remaining, tally, best, last,
                 group_key, shared_set_time, f"{laps} / {race['lap_target']}" if race["lap_target"] else "",
                 race_warning or bool(race["lap_target"] and (laps >= race["lap_target"] or between_sets)))
            )
            shown.add(tx)

        for group in groups:
            target = group.get("lap_target", 0)
            remaining = "" if target else self.timer_label(group, now)
            warning = not target and self.spectator_time_warning(group, now)
            entrants = [(tx, self.kart_state.get(key)) for tx, key in self.current_group_roster(group, now)
                        if tx not in shown and not self.kart_state.get(key, {}).get("manual_finish")]
            entrants.sort(key=lambda entrant: (
                -len(entrant[1]["timer_laps"]),
                entrant[1].get("timer_last_scored", entrant[1]["last_seen"]), entrant[0]
            ) if entrant[1] else (1, datetime.max, entrant[0]))
            shared = self.shared_walk_in(group) or bool(target)
            set_time = f"{target} laps" if target else format_clock_seconds(round(group["minutes"] * 60))
            for rank, (tx, kart) in enumerate(entrants, 1):
                if not shared and not kart:
                    continue
                group_key = ("walk-in", group["session_id"]) if shared else ("individual", tx, group["session_id"])
                label = self.group_set_label(group) if shared else "Walk-in"
                row = self.spectator_kart_row(rank if kart else "—", tx, label, remaining, kart)
                progress = 0
                if target:
                    progress = len(kart["timer_laps"]) if kart else 0
                    total = progress + (len(kart.get("completed_set_laps", ())) if kart else 0)
                    row = (*row[:3], f"{max(0, target - progress)} laps", total, *row[5:])
                rows.setdefault(group_key, []).append((*row, group_key, set_time, f"{progress} / {target}" if target else "",
                                                     warning or bool(target and (progress >= target or self.group_end_time(group, now)))))
                shown.add(tx)

        for key in self.kart_rows:
            kart = self.kart_state[key]
            tx = kart["tx"]
            if tx in shown or kart.get("shared_clock") or kart.get("walk_in") or not self.kart_is_live(kart, race, now):
                continue
            remaining = self.timer_label(kart, now)
            group_key = self.live_group_key(kart)
            row = self.spectator_kart_row("—", tx, self.live_group_label(kart), remaining, kart)
            warning = kart.get("auto_timer") and self.spectator_time_warning(kart, now)
            set_time = format_clock_seconds(round(kart["session_minutes"] * 60)) if kart.get("auto_timer") else ""
            rows.setdefault(group_key, []).append((*row, group_key, set_time, "", warning))
            shown.add(tx)
        title = race["name"] if race["name"] != "Open session" else "Indoor Raceway"
        return title, f"{race['phase']} · {race['status']}", clock, [row for group in rows.values() for row in group]

    def spectator_time_warning(self, timer, now):
        return self.timer_state(timer) == "Running" and timedelta(0) < countdown_remaining(timer, now) <= timedelta(seconds=30)

    def spectator_kart_row(self, rank, tx, group, remaining, kart):
        kart = kart or {}
        label = self.spectator_driver_label(self.live_kart_label(tx), kart.get("driver"))
        if kart.get("walk_in") or kart.get("auto_timer"):
            times = kart["timer_laps"]
            return (rank, label, group, remaining, len(times),
                    min(times, default=None), times[-1] if times else None)
        best, last = kart.get("best_lap"), kart.get("last_lap")
        return (rank, label, group, remaining, kart.get("laps", 0),
                best.total_seconds() if best else None, last.total_seconds() if last else None)

    @staticmethod
    def spectator_driver_label(kart, driver):
        name = (driver or {}).get("name", "").strip()
        return f"{kart} · {name}" if name else kart

    def add_list_item(self, item: str) -> None:
        self.listbox.insert(tk.END, item)
        self.listbox.yview_moveto(1.0)

    def add_dgv_item(self, session_key: str) -> None:
        state = self.kart_state[session_key]
        start_time = self.first_kart_crossing(state)
        if not isinstance(start_time, datetime):
            start_time = datetime.now()

        grouped = self.uses_live_group_heading(state)
        row_id = self.grid.insert(
            "",
            tk.END,
            text=self.live_kart_label(state["tx"]),
            values=(
                "" if grouped else state.get("display_id", state.get("session_id", "")),
                state.get("driver", {}).get("name", ""),
                "" if grouped else self.format_remaining(self.kart_deadline(state) - datetime.now()),
                "",
                "",
                "" if grouped else self.format_summary_datetime(start_time),
                "—",
                0,
                "",
                "",
            ),
        )
        self.kart_rows[session_key] = row_id

    def refresh_kart_row(self, session_key: str, race_state=None, *, now=None) -> None:
        row_id = self.kart_rows.get(session_key)
        state = self.kart_state.get(session_key)
        if row_id is None or state is None:
            return

        start_time = self.first_kart_crossing(state)
        last_seen = state["last_seen"]
        best_lap = state["best_lap"]
        last_lap = state["last_lap"]
        if not isinstance(start_time, datetime) or not isinstance(last_seen, datetime):
            return

        now = now or datetime.now()
        remaining = self.timer_label(state, now) if state.get("walk_in") or state.get("auto_timer") else "—"
        laps_remaining = "—"
        completed_laps = state["laps"]
        if state.get("walk_in") or state.get("auto_timer"):
            times = state["timer_laps"]
            completed_laps = len(times)
            best_lap = timedelta(seconds=min(times)) if times else None
            last_lap = timedelta(seconds=times[-1]) if times else None
        driver = state.get("driver", {}).get("name", "")
        race = race_state
        if state.get("shared_clock") and state.get("shared_phase") == self.race_control.phase_key:
            if race is None:
                race = self.race_control.snapshot(include_standings=True)
            result = next((row for row in race["standings"] if row[0] == state["tx"]), None)
            driver = race["driver_names_by_tx"].get(state["tx"], "")
            completed_laps = result[1] if result else 0
            best_lap = timedelta(seconds=result[2]) if result and result[2] is not None else None
            last_lap = timedelta(seconds=result[3]) if result and result[3] is not None else None
            if race["lap_target"]:
                remaining = "—"
                laps_remaining = max(0, race["lap_target"] - race["lap_progress"].get(state["tx"], 0))
                completed_laps = race["lap_tally"].get(state["tx"], completed_laps)
            else:
                remaining = race_display_text(race)
        lap_group = self.live_walk_in_clock(state) if state.get("walk_in") else None
        if lap_group and lap_group.get("lap_target"):
            remaining = ""
            laps_remaining = max(0, lap_group["lap_target"] - completed_laps)
        completed_laps += len(state.get("completed_set_laps", ()))
        grouped_time = self.uses_live_group_heading(state)
        set_time = ""
        if not grouped_time and (state.get("walk_in") or state.get("auto_timer")):
            set_time = format_clock_seconds(round(state["session_minutes"] * 60))
        elif not grouped_time and state.get("shared_clock") and race and not race["lap_target"]:
            set_time = format_clock_seconds(race["allotted_seconds"])
        edit_time = "Edit Time" if not grouped_time and self.live_row_clock(session_key, race, now) else ""
        self.grid.item(
            row_id,
            text=self.live_kart_label(state["tx"]),
            values=(
                "" if grouped_time else state.get("display_id", state.get("session_id", "")),
                driver,
                "" if grouped_time else remaining,
                set_time,
                edit_time,
                "" if grouped_time else self.format_summary_datetime(start_time),
                laps_remaining,
                completed_laps,
                self.format_duration(best_lap),
                self.format_duration(last_lap),
            ),
        )

    @staticmethod
    def first_kart_crossing(state):
        if "first_crossing" in state:
            return state["first_crossing"]
        if state.get("walk_in") and not state.get("paused_seconds") and state.get("timer_last_pass"):
            return state["timer_last_pass"] - timedelta(seconds=sum(state["timer_laps"]))
        return state["start_time"]

    def group_first_crossing(self, group):
        if group.get("first_crossing") is not None:
            return group["first_crossing"]
        return min((self.first_kart_crossing(self.kart_state[key]) for key in group["karts"].values()
                    if key in self.kart_state), default=None)

    @staticmethod
    def format_summary_datetime(value: datetime) -> str:
        return value.strftime("%d/%m/%Y ") + value.strftime("%I:%M %p").lstrip("0")

    @staticmethod
    def format_duration(value: object) -> str:
        if not isinstance(value, timedelta):
            return ""

        total_seconds = int(value.total_seconds())
        minutes, seconds = divmod(total_seconds, 60)
        milliseconds = value.microseconds // 1000
        return f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"

    @staticmethod
    def format_remaining(value: timedelta) -> str:
        return format_clock_seconds(ceil(value.total_seconds()))

    def checkbox_changed(self) -> None:
        enabled = self.timer_enabled.get()
        now = datetime.now()
        for state in self.kart_state.values():
            state["auto_timer"] = (
                (enabled or state.get("individual_clock")) and not state.get("walk_in") and not state.get("shared_clock")
                and not state.get("timer_finished") and not state.get("superseded")
                and countdown_remaining(state, now) > timedelta(0)
            )
        for session_key in list(self.kart_rows):
            self.refresh_kart_row(session_key)

    def _schedule_grid_refresh(self) -> None:
        self.root.after(100, self._schedule_grid_refresh)
        self.timer_tick()

    def sync_booking_highlight(self, race, live):
        key = race["booking_key"]
        if key:
            if race["status"] in ACTIVE_RACE:
                label = "Clock held" if race["status"] == "Paused" else "On track"
            elif race["start_seconds"] is not None:
                label = "Starting"
            elif ((race["status"] == "Finished" and race["phase_index"] < race["phase_count"])
                  or (race["status"] == "Ready" and race["phase_index"] > 1)):
                label = "Between rounds"
            else:
                label = ""
            if label:
                self.race_planner.set_live_booking(key, label)
                return

        groups = [(group, sum(key in live for key in group["karts"].values()))
                  for group in self.walk_in_groups.values()
                  if not group["finished"] and not group.get("lap_target") and group["start_time"] is not None
                  and any(key in live for key in group["karts"].values())]
        if len(groups) != 1:
            self.race_planner.set_live_booking(None)
        elif time.monotonic() >= self.next_booking_highlight:
            self.next_booking_highlight = time.monotonic() + 2
            group, karts = groups[0]
            slot, booking_id = self.race_planner.likely_live_party(group["start_time"], group["minutes"], karts)
            if booking_id:
                group["inferred_booking_id"] = booking_id
            self.race_planner.set_live_booking(slot, "Likely on track" if slot else "")

    def timer_tick(self) -> None:
        state = self.race_control.snapshot(include_standings=True)
        now = datetime.now()
        self.remove_test_crossings(state, now)
        live = set(self.reconcile_live_karts(self.kart_rows, state, now))
        self.race_control_panel.sync_live_timer(state, now=now)
        try:
            self.release_completed_helmets(state, live)
        except sqlite3.Error:
            pass
        for report in self.collect_timed_reports():
            self.pending_session_results[report["result_id"]] = report
        saved = {}
        if self.pending_session_results:
            try:
                saved = self.store_calendar_results(self.pending_session_results.values(), automatic_print=True)
            except sqlite3.Error as error:
                if str(error) != self.result_save_error:
                    self.result_save_error = str(error)
                    self.add_list_item(f"Calendar result save will retry: {error}")
            else:
                self.result_save_error = None
                self.pending_session_results.clear()
        if saved:
            self.db_refresh_pending = True
            if any(report["end_time"].date() == self.race_planner.day for report in saved.values()):
                self.race_planner.render_slots()
        for report in saved.values():
            if not report.get("auto_print", True):
                continue
            job_id = f"result:{report['result_id']}"
            with self.auto_print_lock:
                self.pending_auto_reports[job_id] = report
            self.submit_lap_report(report, self.kart_names, job_id=job_id)
        live = {key for key in live if not self.kart_state[key]["timer_finished"]}
        self.sync_booking_highlight(state, live)
        self.session_sidebar.refresh_sidebar_clock(now)
        self.finished_live_rows = self.recent_finished_live_keys(self.kart_rows, live, state, now)
        for session_key, row in list(self.kart_rows.items()):
            if session_key in live or session_key in self.finished_live_rows:
                self.refresh_kart_row(session_key, race_state=state, now=now)
                self.grid.item(row, tags=("finished-live",) if session_key in self.finished_live_rows else ())
                if session_key in self.finished_live_rows:
                    self.grid.set(row, "TimeRemaining", "Done")
                    self.grid.set(row, "EditTime", "")
            else:
                self.grid.delete(row)
                self.kart_rows.pop(session_key)
        self.update_live_group_rows(state, now)
        self.update_finish_kart_button()

    def remove_test_crossings(self, race, now):
        _, _, idle_seconds = passing_delays(self.average_max_pass, self.runtime_rules)
        idle = timedelta(seconds=idle_seconds)
        scored = []
        for key in self.current_live_keys(self.kart_rows, race, now):
            kart = self.kart_state[key]
            if not kart.get("shared_clock") and not any(lap < idle_seconds for lap in kart.get("timer_laps", ())):
                continue
            last = (self.race_control.last_scored.get(kart["tx"]) if kart.get("shared_clock")
                    else kart.get("timer_last_scored"))
            if last:
                scored.append((last, kart["tx"]))
        if not scored:
            return
        changed = False
        for group in self.walk_in_groups.values():
            if (group["finished"] or group.get("manual_end") or group.get("lap_target")
                    or group.get("auto_join_minutes") is None or group.get("paused_at")):
                continue
            removed = []
            for tx, key in group["karts"].items():
                kart = self.kart_state.get(key)
                if (not kart or kart.get("timer_finished") or kart.get("driver") or kart.get("timer_reset_pass")
                        or tx in group.get("kart_armed_at", {})
                        or any(lap < idle_seconds for lap in kart.get("timer_laps", ()))):
                    continue
                first = self.first_kart_crossing(kart)
                last = max(first, kart.get("last_seen", first))
                if now - last >= idle and any(other != tx and stamp > last for stamp, other in scored):
                    removed.append(tx)
                    kart.update(timer_finished=True, test_crossing=True)
                    self.add_list_item(f"{self.live_kart_label(tx)} · isolated crossing treated as a test lap")
            if not removed:
                continue
            changed = True
            for tx in removed:
                del group["karts"][tx]
            if not group["karts"]:
                group["finished"] = True
                continue
            remaining = [self.kart_state[key] for key in group["karts"].values() if key in self.kart_state]
            if remaining:
                first = min(map(self.first_kart_crossing, remaining))
                if group["start_time"] == group.get("first_crossing") and first > group["start_time"]:
                    for kart in remaining:
                        if kart["start_time"] == group["start_time"]:
                            kart["start_time"] = first
                    group["start_time"] = first
                    group["join_until"] = first + timedelta(minutes=self.runtime_rules["join_minutes"])
                group["first_crossing"] = first
        if changed:
            self.save_app_state()

    @staticmethod
    def walk_in_label(name):
        return name if name.casefold().startswith("walk-in") else f"Walk-in · {name}"

    @staticmethod
    def group_booking_label(group):
        booking_id = group.get("inferred_booking_id")
        return booking_group_name((booking_id,)) if booking_id else ""

    def shared_booking_label(self, subgroup=""):
        name = booking_group_name(self.race_control.booking_ids)
        if not name:
            return ""
        if subgroup:
            name = f"{name} · {subgroup}"
        phase = self.race_control.phase
        return f"{name} - {phase.name}" if phase.name != "Race" else name

    def lap_group_name(self, group):
        name = self.group_booking_label(group) or group["name"]
        auto = re.fullmatch(r"Walk-in(?: (\d+))?", name, re.IGNORECASE)
        if auto:
            return f"Lap Group {auto[1]}" if auto[1] else "Lap Group"
        return name.removeprefix("Walk-in \u00b7 ")

    def group_set_label(self, group):
        if group.get("lap_target"):
            return f"{self.lap_group_name(group)} - Set {group['lap_set'] + 1}/{len(group['lap_plan'])}"
        return self.group_booking_label(group) or self.walk_in_label(group["name"])

    def live_group_label(self, kart):
        name = kart.get("display_group")
        if kart.get("walk_in"):
            group = self.live_walk_in_clock(kart)
            if group and (group.get("lap_target") or group.get("inferred_booking_id")):
                return self.group_set_label(group)
            return self.walk_in_label(name or "Group") if self.uses_live_group_heading(kart) else "Walk-in"
        if kart.get("shared_clock"):
            if not self.uses_live_group_heading(kart):
                return "Walk-in"
            booking = self.shared_booking_label(name)
            if booking and kart.get("shared_phase", self.race_control.phase_key) == self.race_control.phase_key:
                return booking
            phase = self.race_control.phase
            if phase.set_number:
                return f"{name or self.race_control.name} - {phase.name}"
            return f"{name} · Race clock" if name else "Main race"
        return "Walk-in · Individual" if kart.get("auto_timer") else "Open timing"

    def solo_walk_in_name(self, tx):
        return f"Walk-in · {self.live_kart_label(tx)}"

    def shared_walk_in(self, group):
        return sum(key in self.kart_state for key in group["karts"].values()) > 1

    def live_walk_in_clock(self, kart):
        return next((group for group in reversed(self.walk_in_groups.values())
                     if group["session_id"] == kart.get("display_id")), None)

    def uses_live_group_heading(self, kart):
        if kart.get("walk_in"):
            clock = self.live_walk_in_clock(kart)
            return clock is not None and (self.shared_walk_in(clock) or bool(clock.get("lap_target")))
        if kart.get("shared_clock"):
            return (self.race_control.name != "Open session" or bool(self.race_control.timed_karts)
                    or len(self.race_control.passes) > 1)
        return False

    def live_group_key(self, kart):
        if kart.get("walk_in"):
            if self.uses_live_group_heading(kart):
                return "walk-in", kart["display_id"]
            return "individual", kart["tx"], kart["display_id"]
        if kart.get("shared_clock"):
            if self.uses_live_group_heading(kart):
                return "race", kart.get("display_group") or ""
            return "individual", kart["tx"], kart["display_id"]
        if kart.get("auto_timer"):
            return "individual", kart["tx"], kart.get("display_id", "")
        return ("individual",)

    def update_live_group_rows(self, race, now):
        groups = {}
        finished_nodes = {self.kart_rows[key] for key in self.finished_live_rows if key in self.kart_rows}
        for key, row in self.kart_rows.items():
            kart = self.kart_state[key]
            group = self.live_group_key(kart) if self.uses_live_group_heading(kart) else ("individual",)
            groups.setdefault(group, []).append((kart, row))
        if any(group[0] == "race" for group in groups):
            groups.setdefault(("race", ""), [])
        groups[("individual",)] = groups.pop(("individual",), [])
        for index, (group, karts) in enumerate(groups.items()):
            node = self.live_group_rows.get(group)
            if node is None:
                node = self.grid.insert("", "end", open=True, tags=("live-group",))
                self.live_group_rows[group] = node
            name = ("Individual karts / Walk-ins" if group[0] == "individual" else
                    self.live_group_label(karts[0][0]) if karts else "Main race")
            done = bool(karts) and all(row in finished_nodes for _, row in karts)
            self.grid.item(node, text=f"{name} ({len(karts)})" + (" - Done" if done else ""),
                           tags=("finished-live",) if done else ("live-group",))
            remaining = ""
            set_time = ""
            start_time = None
            session_id = ""
            if karts and group[0] == "walk-in":
                session_id = group[1]
                remaining = self.timer_label(karts[0][0], now)
                set_time = format_clock_seconds(round(karts[0][0]["session_minutes"] * 60))
                live_group = next((item for item in self.walk_in_groups.values() if item["session_id"] == group[1]), None)
                if live_group is not None:
                    start_time = self.group_first_crossing(live_group)
                    if live_group.get("lap_target"):
                        remaining = ""
                        set_time = f"{live_group['lap_target']} laps"
            elif karts and group[0] == "race" and not race["lap_target"]:
                remaining = race_display_text(race)
                set_time = format_clock_seconds(race["allotted_seconds"])
            elif karts and group[0] == "race":
                set_time = f"{race['lap_target']} laps"
            if karts and group[0] == "race":
                session_id = race["session_id"]
                start_time = race.get("phase_start") or min(
                    kart.get("entry_first_crossing", self.first_kart_crossing(kart)) for kart, _ in karts)
            self.grid.set(node, "TimeRemaining", "Done" if done else remaining)
            self.grid.set(node, "Session ID", session_id)
            self.grid.set(node, "SetTime", set_time)
            self.grid.set(node, "StartTime", self.format_summary_datetime(start_time) if start_time else "")
            editable = not done and remaining and (group[0] == "walk-in" or race["status"] in ("Running", "Paused"))
            self.grid.set(node, "EditTime", "Edit Time" if editable else "")
            laps = [self.grid.set(row, "LapsRemaining") for _, row in karts]
            self.grid.set(node, "LapsRemaining", max((int(left) for left in laps if left.isdecimal()), default="")
                          if group[0] in ("race", "walk-in") else "")
            if self.grid.index(node) != index:
                self.grid.move(node, "", index)
            for position, (_, row) in enumerate(karts):
                if done and group[0] != "individual":
                    self.grid.set(row, "TimeRemaining", "")
                if self.grid.parent(row) != node or self.grid.index(row) != position:
                    self.grid.move(row, node, position)
        for group in tuple(self.live_group_rows):
            if group not in groups:
                self.grid.delete(self.live_group_rows.pop(group))

    def begin_live_drag(self, event):
        self.live_drag = None
        self.live_swap_target = None
        row = self.grid.identify_row(event.y)
        if self.grid.identify_region(event.x, event.y) not in ("tree", "cell"):
            return
        key = next((key for key, item in self.kart_rows.items() if item == row), None)
        if key is not None and key not in self.finished_live_rows:
            self.live_drag = (key, event.x, event.y)

    @staticmethod
    def group_has_next_set(group):
        return bool(group.get("lap_target")) and group["lap_set"] + 1 < len(group["lap_plan"])

    def set_live_group_lap_plan(self, group, plan):
        if group["finished"] or group.get("manual_end"):
            raise ValueError("This group has already finished.")
        now = datetime.now()
        current = group.get("lap_plan", ()) if group.get("lap_target") else ()
        index = group["lap_set"] if current else 0
        if not plan:
            if countdown_remaining(group, now) <= timedelta(0):
                raise ValueError("The group's allotted time has elapsed. Choose a longer Set Time in Race Settings.")
            group["lap_target"] = 0
            group.pop("set_armed_at", None)
            group.pop("set_closed_at", None)
            group.pop("lap_finish_received_at", None)
            group.pop("between_set_last_crossing", None)
            return
        if index >= len(plan) or tuple(plan[:index]) != tuple(current[:index]):
            raise ValueError("Keep completed sets in the plan.")
        states = [self.kart_state[key] for key in group["karts"].values() if key in self.kart_state]
        scored = max((len(kart["timer_laps"]) for kart in states), default=0)
        target = plan[index]
        if scored > target or (current and scored >= current[index] and target != current[index]):
            raise ValueError("Keep all scored laps and keep the current target once a kart reaches it.")
        if group.get("paused_at"):
            group["paused_seconds"] += (now - group["paused_at"]).total_seconds()
            group["paused_at"] = None
            for kart in states:
                kart.update(paused_at=None, paused_seconds=group["paused_seconds"], timer_reset_pass=True)
        group.update(lap_plan=list(plan), lap_set=index, lap_target=target)
        if scored == target and (not current or current[index] != target):
            group["lap_finish_received_at"] = now

    def try_rearm_live_group(self, group, crossing):
        if not self.group_has_next_set(group) or group.get("manual_end"):
            return
        end = self.group_end_time(group, crossing)
        if end is None:
            return
        last = max(end, group.get("between_set_last_crossing", end))
        _, set_rearm, _ = passing_delays(self.average_max_pass, self.runtime_rules)
        if crossing >= last + timedelta(seconds=set_rearm):
            self.advance_live_group_set(group, first_crossing=crossing)
        elif crossing > last:
            group["between_set_last_crossing"] = crossing

    def advance_live_group_set(self, group, *, first_crossing=None):
        now = first_crossing or datetime.now()
        end = self.group_end_time(group, now)
        if group["finished"] or group.get("manual_end") or not self.group_has_next_set(group) or not end or end > now:
            raise ValueError("Wait for the first kart to reach the lap target before advancing the set.")
        self.queue_lap_set_result(group, end)
        group["lap_set"] += 1
        group.pop("set_closed_at", None)
        group.pop("between_set_last_crossing", None)
        group.pop("lap_finish_received_at", None)
        group.update(lap_target=group["lap_plan"][group["lap_set"]], set_armed_at=now)
        for key in group["karts"].values():
            if key not in self.kart_state:
                continue
            kart = self.kart_state[key]
            kart.setdefault("completed_set_laps", []).extend(kart["timer_laps"])
            kart["timer_laps"].clear()
            kart.pop("lap_replay_prefix", None)
            kart.pop("lap_finished_at", None)
            kart["timer_reset_pass"] = True

    def change_live_group_rule(self, group, action):
        try:
            if action == "next":
                self.advance_live_group_set(group)
            else:
                plan = () if group.get("lap_target") else self.race_planner.setup_defaults()["lap"]
                self.set_live_group_lap_plan(group, plan)
            self.timer_tick()
            self.save_app_state()
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("Race Settings", str(error), parent=self.root)

    def group_kart_choices(self, group_id, race, now):
        if group_id.startswith("race:"):
            label = group_id.removeprefix("race:")
            ids = race["race_karts"] or tuple(self.race_control.passes)
            choices = [tx for tx in ids if tx not in race["retired_karts"] and
                       self.shared_race_kart(tx).get("display_group", self.race_control.entry_groups.get(tx, "")) == label]
        elif group := self.walk_in_groups.get(group_id):
            choices = [tx for tx, key in self.current_group_roster(group, now)
                       if not self.kart_state.get(key, {}).get("manual_finish")]
        else:
            choices = []
        return [{"id": tx, "label": self.live_kart_label(tx)} for tx in choices]

    def kart_swap_choices(self, race, now):
        shared = set(race["race_karts"] or tuple(self.race_control.passes)) if (
            race["status"] != "Finished" or race["can_advance"]) else set()
        choices = []
        for tx, _, _ in self.walk_in_fleet:
            if tx in shared:
                continue
            source = self.find_walk_in_group(tx, now)
            key = source["karts"].get(tx) if source and not source["finished"] else self.active_session_karts.get(tx)
            kart = self.kart_state.get(key)
            if source and not source["finished"] and (source.get("lap_target") or not kart):
                continue
            on_track = bool(key in self.kart_rows and kart and self.kart_is_live(kart, race, now))
            choices.append({"id": tx, "label": self.live_kart_label(tx), "on_track": on_track})
        return sorted(choices, key=lambda choice: not choice["on_track"])

    def change_group_kart(self, group_id, incoming, outgoing, phase):
        if not isinstance(group_id, str) or not isinstance(incoming, str) or (outgoing is not None and not isinstance(outgoing, str)):
            raise ValueError("Choose a group and kart.")
        now = datetime.now()
        race = self.race_control.snapshot()
        shared = group_id.startswith("race:")
        group = None if shared else self.walk_in_groups.get(group_id)
        if (shared and phase != race["phase_key"]) or (not shared and
                (not group or group["finished"] or group.get("manual_end") or
                 (self.group_end_time(group, now) and not self.group_has_next_set(group)))):
            raise ValueError("This group changed or finished. Open Kart Swap again.")
        roster = {kart["id"] for kart in self.group_kart_choices(group_id, race, now)}
        if outgoing is not None and outgoing not in roster:
            raise ValueError("The outgoing kart is no longer in this group.")
        options = {kart["id"]: kart for kart in self.kart_swap_choices(race, now)}
        if incoming not in options or incoming in roster or (group and incoming in group["karts"]):
            raise ValueError("Choose a kart that is available outside this group.")

        incoming_group = self.find_walk_in_group(incoming, now)
        incoming_key = (incoming_group["karts"].get(incoming) if incoming_group and not incoming_group["finished"]
                        else self.active_session_karts.get(incoming))
        if shared:
            self.race_control.change_race_kart(incoming, outgoing, phase, group_id.removeprefix("race:"), now)
            reference = race["session_id"]
        else:
            reference = group["session_id"]
            if outgoing is not None and group.get("lap_target") and (ended := self.group_end_time(group, now)):
                group.setdefault("set_closed_at", ended)
                self.queue_lap_set_result(group, ended)

        if options[incoming]["on_track"]:
            self.finish_kart_run(incoming_key, flush=False)
        if incoming_group and not incoming_group["finished"]:
            incoming_group["karts"].pop(incoming, None)
            if not incoming_group["karts"]:
                incoming_group["finished"] = True
                self.countdown_display.running_groups.discard(incoming_group["id"])
        self.active_session_karts.pop(incoming, None)
        self.swap_holds.pop(incoming, None)
        if outgoing is not None:
            self.queued_drivers.pop(incoming, None)
            if shared:
                old_key = self.active_session_karts.pop(outgoing, None)
                new_key = f"race:{race['phase_key']}:{incoming}"
                if old_key and self.kart_state.get(old_key, {}).get("shared_phase") == phase:
                    self.kart_state[old_key]["superseded"] = True
                    old = self.kart_state[old_key]
                    self.kart_state[new_key] = {**old, "superseded": False, "tx": incoming, "replacement_waiting": True,
                                                "entry_first_crossing": old.get("entry_first_crossing", self.first_kart_crossing(old))}
                    self.active_session_karts[incoming] = new_key
            else:
                old_key = group["karts"].pop(outgoing)
                group.setdefault("kart_armed_at", {}).pop(outgoing, None)
                group.setdefault("swapped_out", []).append(outgoing)
                old = self.kart_state.get(old_key)
                if old:
                    old.setdefault("entry_first_crossing", self.first_kart_crossing(old))
                    old.update(tx=incoming, timer_reset_pass=True, replacement_waiting=True,
                               lap_replay_prefix=list(old["timer_laps"]))
                elif outgoing in self.queued_drivers:
                    self.queued_drivers[incoming] = self.queued_drivers.pop(outgoing)
            self.active_session_karts.pop(outgoing, None)
            self.swap_holds[outgoing] = {"session": reference, "last": now}
        if group:
            group["karts"][incoming] = old_key if outgoing is not None else f"walk-in:{group_id}:{uuid4().hex}:{incoming}"
            group.setdefault("kart_armed_at", {})[incoming] = now
        if shared and outgoing is not None and self.active_session_karts.get(incoming):
            self.add_dgv_item(new_key)
        with self.db_connection:
            if outgoing is not None:
                self.db_connection.execute("UPDATE helmet_tags SET kart_tx=NULL,driver_code=NULL WHERE kart_tx=?", (incoming,))
                self.db_connection.execute("UPDATE helmet_tags SET kart_tx=? WHERE kart_tx=?", (incoming, outgoing))
            self.save_app_state(within_transaction=True)
        self.timer_tick()

    def show_group_kart_picker(self, group_id, swap, outgoing=None):
        now = datetime.now()
        race = self.race_control.snapshot()
        roster = self.group_kart_choices(group_id, race, now)
        members = {item["id"] for item in roster}
        available = [item for item in self.kart_swap_choices(race, now) if item["id"] not in members]
        title = "Kart Swap" if swap else "Add Kart"
        if not available or (swap and not roster):
            messagebox.showinfo(title, "No eligible karts are available for this group.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        if swap:
            ttk.Label(form, text="Replace kart").pack(anchor="w")
            outgoing_picker = ttk.Combobox(form, state="readonly", width=30, values=[kart["label"] for kart in roster])
            outgoing_picker.pack(fill="x", pady=(2, 8))
            outgoing_picker.current(next((index for index, kart in enumerate(roster) if kart["id"] == outgoing), 0))
        ttk.Label(form, text="Kart to put in the group").pack(anchor="w")
        incoming_picker = ttk.Combobox(form, state="readonly", width=30,
                                       values=[kart["label"] + (" (on track)" if kart["on_track"] else "") for kart in available])
        incoming_picker.pack(fill="x", pady=(2, 8))

        def apply():
            choice = incoming_picker.current()
            if choice < 0:
                return
            try:
                old = roster[outgoing_picker.current()]["id"] if swap else None
                self.change_group_kart(group_id, available[choice]["id"], old, race["phase_key"])
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror(title, str(error), parent=dialog)
                return
            dialog.destroy()

        ttk.Button(form, text=title, command=apply).pack(anchor="e")
        incoming_picker.focus_set()

    def show_live_group_menu(self, event):
        if self.grid.identify_region(event.x, event.y) not in ("tree", "cell"):
            return
        row = self.grid.identify_row(event.y)
        node = (self.grid.parent(row) or row) if row else ""
        group = next((group for group, item in self.live_group_rows.items() if item == node), None)
        if group is None or group[0] == "individual":
            return
        self.live_group_menu.entryconfigure(0, command=lambda: self.show_live_group_settings(group))
        displayed_clock = next((item for item in self.walk_in_groups.values()
                                if group[0] == "walk-in" and item["session_id"] == group[1]), None)
        clock = displayed_clock if displayed_clock and not displayed_clock["finished"] else None
        label = "Switch to Time Mode" if clock and clock.get("lap_target") else "Switch to Lap Mode"
        self.live_group_menu.entryconfigure(1, label=label, state="normal" if clock else "disabled",
                                            command=lambda: self.change_live_group_rule(clock, "switch"))
        next_set = clock and self.group_has_next_set(clock) and self.group_end_time(clock, datetime.now())
        self.live_group_menu.entryconfigure(2, state="normal" if next_set else "disabled",
                                            command=lambda: self.change_live_group_rule(clock, "next"))
        group_id = clock["id"] if clock else f"race:{group[1]}" if group[0] == "race" else None
        kart = next((self.kart_state[key]["tx"] for key, item in self.kart_rows.items() if item == row), None)
        for index, swap in ((3, False), (4, True)):
            self.live_group_menu.entryconfigure(index, state="normal" if group_id else "disabled",
                                                command=lambda swap=swap: self.show_group_kart_picker(group_id, swap, kart))
        recomputable = (displayed_clock and displayed_clock.get("lap_target")
                        and displayed_clock.get("start_time") and not displayed_clock.get("manual_end"))
        self.live_group_menu.entryconfigure(5, state="normal" if recomputable else "disabled",
                                            command=lambda: self.recompute_live_set_from_menu(displayed_clock))
        race = self.race_control.snapshot()
        lap_set = (clock["lap_set"] + 1 if clock and clock.get("lap_target") and clock.get("start_time")
                   and not self.group_end_time(clock, datetime.now()) else
                   race["set_number"] if group[0] == "race" and race["status"] in ("Running", "Paused") else 0)
        name = clock["name"] if clock else race["name"]
        self.live_group_menu.entryconfigure(6, state="normal" if group_id and lap_set else "disabled",
                                            command=lambda: self.confirm_finish_set(group_id, name, race["phase_key"], lap_set))
        try:
            self.live_group_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.live_group_menu.grab_release()
        return "break"

    def confirm_finish_set(self, group_id, name, phase, lap_set):
        if not messagebox.askyesno("Finish Current Set", f"Finish the current set for {name} with the laps already scored?",
                                   parent=self.root, default="no"):
            return
        try:
            self.finish_group_set(group_id, phase, lap_set)
            self.timer_tick()
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("Finish Current Set", str(error), parent=self.root)

    def recompute_live_set_from_menu(self, group):
        if not messagebox.askyesno("Recompute Current Set", "Rebuild this set from its recorded coil crossings?",
                                   parent=self.root, default="no"):
            return
        try:
            self.recompute_live_set(group)
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("Recompute Current Set", str(error), parent=self.root)

    def recompute_live_set(self, group):
        if group.get("manual_end") or not group.get("lap_target") or not group["start_time"]:
            raise ValueError("Select a lap group with a recorded set.")
        set_start = group.get("set_armed_at") or group["start_time"]
        target = group["lap_target"]
        now = datetime.now()
        splits = {}
        previous_end = self.group_end_time(group, now)
        cutoff = previous_end or now
        for tx, key in group["karts"].items():
            kart = self.kart_state.get(key)
            if not kart or kart.get("manual_finish"):
                continue
            assigned = group.get("kart_armed_at", {}).get(tx, set_start)
            start = max(set_start, assigned)
            prefix = kart.get("lap_replay_prefix", ())
            rows = self.db_connection.execute(
                """SELECT pass_time,hits,source_timestamp_text FROM hits
                   WHERE tx=? AND session_key=? AND pass_time>=? AND pass_time<=? ORDER BY pass_time,id""",
                (tx, f"{group['session_id']}:{tx}", start.isoformat(timespec="milliseconds"),
                 cutoff.isoformat(timespec="milliseconds")),
            )
            entries = {}
            for stamp, hits, source in rows:
                when = datetime.fromisoformat(stamp)
                if when >= start.replace(microsecond=start.microsecond // 1000 * 1000):
                    entries.setdefault(when, (hits, self.build_event_key(tx, hits, source)))
            actual = kart["timer_last_pass"]
            if actual >= start and not kart.get("timer_reset_pass"):
                nearest = actual.replace(microsecond=actual.microsecond // 1000 * 1000)
                if nearest not in entries:
                    entries[actual] = (kart["last_hits"], kart["timer_last_event"])
            ordered = sorted(entries.items())
            if len(ordered) + len(prefix) <= len(kart["timer_laps"]) and len(prefix) < len(kart["timer_laps"]):
                raise ValueError(f"Recorded crossings for {self.live_kart_label(tx)} are still incomplete. Try again once they are saved.")
            remaining = target - len(prefix)
            if len(ordered) > remaining and remaining > 0:
                cutoff = min(cutoff, ordered[remaining][0])
            elif remaining <= 0 and (finish := kart.get("lap_finished_at")):
                cutoff = min(cutoff, finish)
            splits[key] = (prefix, ordered)

        for key, (prefix, entries) in splits.items():
            kart = self.kart_state[key]
            scored = [(when, event) for when, event in entries if when <= cutoff]
            if not scored:
                continue
            lap_times = [*prefix, *((later[0] - earlier[0]).total_seconds()
                                    for earlier, later in zip(scored, scored[1:]))]
            when, (hits, event_key) = scored[-1]
            kart.update(timer_laps=lap_times[:target], timer_last_pass=when, timer_last_event=event_key,
                        last_seen=when, last_event_key=event_key, last_hits=hits,
                        last_monotonic=time.perf_counter()-max(0, (now-when).total_seconds()))
            kart.pop("timer_reset_pass", None)
            kart.pop("timer_last_scored", None)
            kart.pop("lap_finished_at", None)
            if lap_times and len(scored) > 1:
                kart["timer_last_scored"] = when
            if len(lap_times) >= target:
                kart["lap_finished_at"] = min(when, cutoff)

        end = self.group_end_time(group, now)
        if end != previous_end:
            group.pop("lap_finish_received_at", None)
            group.pop("between_set_last_crossing", None)
        if end or (group["finished"] and previous_end):
            self.queue_lap_set_result(group, end or previous_end, revise=True)
            if group["finished"]:
                self.revise_completed_lap_group(group, end or previous_end)
        self.save_app_state()
        self.timer_tick()
        self.add_list_item(f"{self.group_set_label(group)} recomputed from recorded crossings.")

    def revise_completed_lap_group(self, group, end):
        result_id = f"walk-in:{group['id']}"
        saved = self.completed_sessions.get(result_id)
        if not saved:
            return
        report = {**saved, "end_time": end}
        states = {tx: self.kart_state[key] for tx, key in group["karts"].items() if key in self.kart_state}
        report["lap_times"] = {tx: (*kart.get("completed_set_laps", ()), *kart["timer_laps"])
                               for tx, kart in states.items()}
        report["last_set_laps"] = {tx: len(kart["timer_laps"]) for tx, kart in states.items()}
        report["last_crossings"] = {tx: kart.get("timer_last_scored", kart["timer_last_pass"])
                                    for tx, kart in states.items() if report["lap_times"][tx]}
        self.add_result_totals(report, len(states))
        with self.db_connection:
            self.db_connection.execute("UPDATE completed_sessions SET result=? WHERE result_id=?",
                                       (json.dumps(report, default=self.encode_state_value), result_id))
        self.completed_sessions[result_id] = report
        self.refresh_passing_delays(recalculate=True)
        self.db_refresh_pending = True

    def show_live_group_settings(self, group):
        notice = "This group has left Live Timing."
        node = self.live_group_rows.get(group)
        if node is None:
            messagebox.showinfo("Race Settings", notice, parent=self.root)
            return
        now = datetime.now()
        clock = race = None
        if group[0] == "walk-in":
            clock = next((timer for timer in self.walk_in_groups.values()
                          if timer["session_id"] == group[1] and not timer["finished"]), None)
            if clock is None:
                messagebox.showinfo("Race Settings", notice, parent=self.root)
                return
            start = self.group_first_crossing(clock)
            allotted = round(clock["minutes"] * 60)
            settings = [("Session ID", clock["session_id"]),
                        ("Session rules", "Lap Mode" if clock.get("lap_target") else "Time Mode")]
            if clock.get("lap_target"):
                settings.append(("Current set", f"{clock['lap_set'] + 1} of {len(clock['lap_plan'])}"))
                settings.append(("Laps remaining", self.group_laps_left(clock)))
            else:
                settings.append(("Time Remaining", self.timer_label(clock, now)))
        else:
            race = self.race_control.snapshot()
            start = None
            settings = [
                ("Session ID", race["session_id"]), ("Race", race["name"]), ("Format", race["format"]),
                ("Current phase", f"{race['phase']} ({race['phase_index']} of {race['phase_count']})"),
                ("Session rules", "Lap Mode" if race["lap_target"] else "Time Mode"), ("Status", race["status"]),
            ]
            allotted = race["allotted_seconds"]
            if not race["lap_target"]:
                settings.append(("Time Remaining", race_display_text(race)))
        if start:
            settings.append(("First coil crossing", self.format_summary_datetime(start)))
        settings.append(("Live karts", str(len(self.grid.get_children(node)))))

        dialog = tk.Toplevel(self.root)
        dialog.title("Race Settings")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text=self.grid.item(node, "text"), font=("Segoe UI", 12, "bold")).pack(anchor="w")
        for label, value in settings:
            ttk.Label(form, text=f"{label}  ·  {value}", wraplength=390).pack(anchor="w", pady=(4, 0))
        fields = ttk.Frame(form)
        fields.pack(fill="x", pady=(8, 0))
        fields.columnconfigure(1, weight=1)

        def field(row, label, initial, *, choices=()):
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 8))
            value = tk.StringVar(value=str(initial))
            options = {"textvariable": value, "width": 27}
            entry = (ttk.Combobox(fields, state="readonly", values=choices, **options)
                     if choices else ttk.Entry(fields, **options))
            entry.grid(row=row, column=1, sticky="ew", pady=3)
            return value, entry

        group_laps = clock and clock.get("lap_target")
        lap_mode = race is not None and race["lap_target"]
        grand_prix = lap_mode and race["phase_plan"][-1].name == "Final"
        if group_laps:
            plan, focus = field(0, "Laps by set (comma-separated)", ", ".join(map(str, clock["lap_plan"])))
        elif lap_mode:
            phases = tuple(phase for phase in race["phase_plan"] if phase.set_number)
            if not phases:
                phases = (race["phase_plan"][race["phase_index"] - 1],)
            regular = phases[:-1] if grand_prix else phases
            sets, focus = field(1, "Number of sets", len(regular))
            default, _ = field(2, "Default laps per set" if race["set_number"] else "Laps per kart", regular[0].laps)
            targets, _ = field(3, "Laps by set (comma-separated)",
                               ", ".join(str(phase.laps) for phase in regular) if len(regular) > 1 else "")
            if grand_prix:
                plans = self.race_planner.setup_defaults()["grand_prix_presets"]
                _, preset = field(0, "Grand Prix preset", "Custom",
                                  choices=("Custom", *grand_prix_preset_labels(plans)))
                final, _ = field(4, "Final laps", phases[-1].laps)

                def apply_preset(event=None):
                    if preset.current() > 0:
                        plan = plans[preset.current() - 1]
                        sets.set(str(len(plan) - 1))
                        default.set(str(plan[0]))
                        targets.set(", ".join(map(str, plan[:-1])))
                        final.set(str(plan[-1]))

                preset.bind("<<ComboboxSelected>>", apply_preset)
        else:
            ttk.Label(fields, text="Set Time").grid(row=0, column=0, sticky="w", padx=(0, 8), pady=3)
            duration = focus = self.duration_picker(fields, allotted)
            duration.grid(row=0, column=1, sticky="ew", pady=3)

        def save(event=None):
            try:
                if self.live_group_rows.get(group) != node:
                    raise ValueError(notice)
                if group_laps:
                    targets = [int(value.strip()) for value in plan.get().split(",")]
                    self.set_live_group_lap_plan(clock, lap_set_plan(len(targets), targets[0], plan.get()))
                elif lap_mode:
                    values = (grand_prix_plan(int(sets.get()), int(default.get()), targets.get(), int(final.get()))
                              if grand_prix else lap_set_plan(int(sets.get()), int(default.get()), targets.get()))
                    self.race_control.edit_lap_targets(values, phase_key=race["phase_key"], expected_plan=race["phase_plan"])
                else:
                    seconds = self.picked_duration(duration)
                    if clock is not None:
                        self.edit_group_duration(clock["id"], seconds, allotted)
                    else:
                        current = self.race_control.snapshot()
                        if current["allotted_seconds"] != allotted:
                            raise ValueError("The race duration changed. Reopen Race Settings and try again.")
                        self.race_control.snapshot(command=f"allotted:{seconds}", expected_phase=race["phase_key"],
                                                   expected_statuses=("Running", "Paused"))
                self.timer_tick()
                self.save_app_state()
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Race Settings", str(error), parent=dialog)
                return
            dialog.destroy()

        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(10, 0))
        if lap_mode or group_laps:
            ttk.Button(actions, text="Apply", command=save).pack(side="right")
        else:
            duration.bind("<<ComboboxSelected>>", save)
        ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right", padx=6)
        dialog.bind("<Return>", save)
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        focus.focus_set()

    def drag_live_kart(self, event):
        if self.live_drag is None:
            return
        _, x, y = self.live_drag
        if self.live_drop_row is None and abs(event.x - x) + abs(event.y - y) < 8:
            return
        if self.live_drop_row and self.grid.exists(self.live_drop_row):
            self.grid.item(self.live_drop_row, tags=() if self.live_swap_target else ("live-group",))
        self.live_swap_target = None
        row = ""
        if 0 <= event.x < self.grid.winfo_width() and 0 <= event.y < self.grid.winfo_height():
            row = self.grid.identify_row(event.y)
            if row and row not in self.live_group_rows.values():
                parent = self.grid.parent(row)
                self.live_swap_target = self.drag_swap_target(self.live_drag[0], row, parent)
                if not self.live_swap_target:
                    row = parent
            if not row and self.grid.identify_region(event.x, event.y) == "nothing":
                row = self.live_group_rows.get(("individual",))
        self.live_drop_row = row or ""
        if row:
            self.grid.item(row, tags=("swap-target",) if self.live_swap_target else ("drop-target",))
        self.grid.configure(cursor="hand2" if row else "")
        return "break"

    def drag_swap_target(self, source, row, parent):
        target = next((key for key, item in self.kart_rows.items() if item == row), None)
        if not parent or not target or target == source or target in self.finished_live_rows:
            return None
        return target, self.live_drop_group(self.kart_state[target])

    def release_live_drag(self, event):
        drag, row, swap = self.live_drag, self.live_drop_row, self.live_swap_target
        self.live_drag = self.live_drop_row = self.live_swap_target = None
        if row is None:
            self.open_row_time_editor(event)
            return
        self.grid.configure(cursor="")
        def apply(group_id, target=None, swap=False):
            try:
                self.drop_live_kart(drag[0], group_id, target=target, swap=swap)
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Move Kart", str(error), parent=self.root)

        if swap and row and self.grid.exists(row):
            self.grid.item(row, tags=())
            target, group_id = swap
            menu = tk.Menu(self.grid, tearoff=False)
            menu.add_command(label="Add to Group", command=lambda: apply(group_id, target))
            if group_id not in ("individual", self.live_drop_group(self.kart_state[drag[0]])):
                menu.add_command(label="Swap", command=lambda: apply(group_id, target, swap=True))
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
            return "break"
        if row and self.grid.exists(row):
            self.grid.item(row, tags=("live-group",))
            group = next(group for group, item in self.live_group_rows.items() if item == row)
            if group[0] == "race":
                apply(f"race:{group[1]}")
            elif group[0] == "walk-in":
                clock = next((item for item in self.walk_in_groups.values() if item["session_id"] == group[1]), None)
                if clock:
                    apply(clock["id"])
            else:
                apply("individual")
        return "break"

    def move_live_kart(self, key, destination):
        now = datetime.now()
        race = self.race_control.snapshot()
        kart = self.kart_state.get(key)
        if key not in self.kart_rows or not self.kart_is_live(kart, race, now):
            raise ValueError("This kart is no longer on track.")
        group_type, *identity = destination
        tx = kart["tx"]
        if kart.get("shared_clock"):
            if group_type == "walk-in":
                raise ValueError("Move race karts between groups on the same race clock.")
            kart["display_group"] = identity[0] if group_type == "race" else ""
        else:
            if group_type == "race":
                raise ValueError("Move independently timed karts into a timed group or Individual karts.")
            source = self.find_walk_in_group(tx, now) if kart.get("walk_in") else None
            if kart.get("walk_in") and (source is None or source["karts"].get(tx) != key):
                raise ValueError("This kart's group has changed. Check Live Timing and try again.")
            target = None
            if group_type == "walk-in":
                target = next((group for group in self.walk_in_groups.values()
                               if group["session_id"] == identity[0]), None)
                if (target is None or target["finished"] or target.get("manual_end") or target["start_time"] is None
                        or countdown_remaining(target, now) <= timedelta(0) or target["karts"].get(tx, key) != key):
                    raise ValueError("That group is no longer available for this kart.")
            if source is target:
                return
            if (source and source.get("lap_target")) or (target and target.get("lap_target")):
                raise ValueError("Karts stay in their Lap Mode group while its sets are in progress.")
            self.countdown_display.running_groups.discard(key)
            if source:
                del source["karts"][tx]
                if not source["karts"]:
                    source["finished"] = True
                    self.countdown_display.running_groups.discard(source["id"])
            if target:
                target["karts"][tx] = key
                self.active_session_karts.pop(tx, None)
                kart["timer_reset_pass"] = True
                target.setdefault("kart_armed_at", {})[tx] = now
                kart.update(display_id=target["session_id"], display_group=target["name"],
                            start_time=target["start_time"], session_minutes=target["minutes"],
                            paused_at=target.get("paused_at"), paused_seconds=target.get("paused_seconds", 0),
                            auto_timer=False, walk_in=True)
            else:
                self.active_session_karts[tx] = key
                kart.update(display_id=session_reference("I", now), display_group="", auto_timer=True,
                            individual_clock=True, walk_in=False, start_time=self.first_kart_crossing(kart))
        self.timer_tick()
        self.save_app_state()

    def live_drop_group(self, kart):
        if kart.get("shared_clock"):
            return f"race:{kart.get('display_group') or ''}"
        if kart.get("walk_in") and (group := self.live_walk_in_clock(kart)):
            return group["id"]
        return "individual"

    def drop_live_kart(self, key, group_id, *, target=None, swap=False):
        race, now = self.race_control.snapshot(), datetime.now()
        if not isinstance(key, str) or key not in self.kart_rows or not self.kart_is_live(self.kart_state[key], race, now):
            raise ValueError("This kart is no longer on track.")
        if not isinstance(group_id, str) or len(group_id) > 120:
            raise ValueError("Choose a destination group.")
        kart = self.kart_state[key]
        if target is not None:
            if (not isinstance(target, str) or target == key or target not in self.kart_rows
                    or not self.kart_is_live(self.kart_state[target], race, now)
                    or self.live_drop_group(self.kart_state[target]) != group_id):
                raise ValueError("The target kart changed. Check Live Timing and try again.")
        if swap:
            if target is None or group_id in ("individual", self.live_drop_group(kart)):
                raise ValueError("Choose a kart in another group to replace.")
            self.change_group_kart(group_id, kart["tx"], self.kart_state[target]["tx"], race["phase_key"])
        elif group_id == "individual":
            if target is None:
                self.move_live_kart(key, ("individual",))
            else:
                self.group_live_karts("", [target, key])
                self.timer_tick()
                self.save_app_state()
        elif group_id == self.live_drop_group(kart):
            return
        elif group_id.startswith("race:"):
            if kart.get("shared_clock"):
                self.move_live_kart(key, ("race", group_id.removeprefix("race:")))
            else:
                self.change_group_kart(group_id, kart["tx"], None, race["phase_key"])
        elif group := self.walk_in_groups.get(group_id):
            if group.get("lap_target") or group["start_time"] is None:
                self.change_group_kart(group_id, kart["tx"], None, race["phase_key"])
            else:
                self.move_live_kart(key, ("walk-in", group["session_id"]))
        else:
            raise ValueError("That group is no longer available.")

    def current_live_keys(self, keys, race, now):
        primary = {}
        for key in keys:
            kart = self.kart_state[key]
            if not self.kart_is_live(kart, race, now):
                continue
            priority = (3 if kart.get("walk_in") else 2 if kart.get("shared_clock") else
                        1 if kart.get("auto_timer") else 0)
            score = (priority, kart["last_seen"])
            tx = kart["tx"]
            if tx not in primary or score > primary[tx][0]:
                primary[tx] = (score, key)
        return [key for _, key in primary.values()]

    def reconcile_live_karts(self, keys, race, now):
        current = self.current_live_keys(keys, race, now)
        current_set = set(current)
        active = {self.kart_state[key]["tx"]: key for key in current}
        for key in keys:
            kart = self.kart_state[key]
            tx = kart["tx"]
            if key not in current_set and tx in active and self.kart_is_live(kart, race, now):
                kart.update(superseded=True, auto_timer=False)
        for tx, key in active.items():
            if not self.kart_state[key].get("walk_in"):
                self.active_session_karts[tx] = key
        return current

    def recent_finished_live_keys(self, keys, live_keys, race, now):
        active = {self.kart_state[key]["tx"] for key in live_keys}
        recent = {}
        for key in keys:
            kart = self.kart_state[key]
            tx = kart["tx"]
            if tx in active or kart.get("superseded") or kart.get("test_crossing"):
                continue
            end = kart.get("manual_finish") or kart.get("finished_at")
            group = self.live_walk_in_clock(kart) if kart.get("walk_in") else None
            race_row = kart.get("shared_clock") or (group and (group.get("lap_target") or self.shared_walk_in(group)))
            if not end and group and group["finished"]:
                end = self.group_end_time(group, now)
            if not end and kart.get("timer_finished") and kart.get("auto_timer"):
                end = self.kart_deadline(kart)
            if not end and kart.get("shared_clock") and kart.get("shared_phase") == race["phase_key"]:
                end = race.get("lap_finish_at")
            retention = FINISHED_RACE_LIVE_SECONDS if race_row else FINISHED_LIVE_SECONDS
            if end and timedelta(0) <= now - end < timedelta(seconds=retention):
                if tx not in recent or end > recent[tx][0]:
                    recent[tx] = (end, key)
        return {key for _, key in recent.values()}

    def kart_is_live(self, kart, race, now):
        if kart.get("timer_finished") or kart.get("superseded"):
            return False
        if kart.get("shared_clock"):
            return (kart.get("shared_phase") == self.race_control.phase_key
                    and (race["status"] in ACTIVE_RACE or
                         (race["status"] == "Finished" and race["set_number"] and race["can_advance"]))
                    and kart["tx"] not in race["retired_karts"]
                    and (not race["lap_target"] or race["set_number"]
                         or race["lap_progress"].get(kart["tx"], 0) < race["lap_target"]))
        if kart.get("walk_in"):
            group = self.live_walk_in_clock(kart)
            if group and group.get("lap_target"):
                return not group["finished"]
        return countdown_remaining(kart, now) > timedelta(0)

    def clear_list(self) -> None:
        self.listbox.delete(0, tk.END)

    def on_close(self) -> None:
        if self.track_editor is not None and not self.track_editor.commit_draft():
            return
        if self.signup_server:
            self.signup_server.close()
            self.signup_server = None
        self.race_control_panel.live_timer_output.stop()
        self.race_control_panel.stop_timer_tests()
        self.race_control_panel.stop_pairing(forget=False)
        try:
            self.save_app_state()
        except (sqlite3.Error, tk.TclError) as error:
            if not self.headless:
                messagebox.showerror("Save Timing State", str(error), parent=self.root)
        self.db_write_queue.put(None)
        if hasattr(self, "db_worker") and self.db_worker.is_alive():
            self.db_worker.join(timeout=1.0)
        self.db_connection.close()
        kernel32.FreeConsole()
        for callback in self.root.tk.call("after", "info"):
            self.root.tk.call("after", "cancel", callback)
        self.root.destroy()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true", help="Use the separate PixelTiming history demo database")
    parser.add_argument("--data-dir", type=Path, help="Directory for timing data and saved settings")
    parser.add_argument("--helper-host", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.helper_host and args.demo:
        parser.error("The helper standby uses the live timing database.")
    frozen_data = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "IndoorRaceway" / "Timing"
    data_dir = (args.data_dir or (frozen_data if getattr(sys, "frozen", False) else DATABASE_PATH.parent)).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    db = data_dir / (DEMO_DATABASE_PATH.name if args.demo else DATABASE_PATH.name)
    if args.demo and not db.exists():
        if not DEMO_DATABASE_PATH.is_file():
            parser.error("The PixelTiming demo database is missing.")
        copyfile(DEMO_DATABASE_PATH, db)
    if args.demo:
        run_timing_window(db, demo=True)
        return

    ownership = TimingOwnership(data_dir)
    try:
        if args.helper_host:
            if not ownership.claim_standby():
                return
            while True:
                if not ownership.desktop_requested and ownership.claim_owner(450):
                    try:
                        if not ownership.desktop_requested:
                            run_timing_window(db, ownership=ownership)
                    except Exception:
                        (data_dir / "helper-host.log").write_text(format_exc(), encoding="utf-8")
                        time.sleep(2)
                    finally:
                        ownership.release_owner()
                time.sleep(0.35)
        elif ownership.claim_desktop():
            try:
                launch_standby(data_dir)
                run_timing_window(db)
            finally:
                ownership.release_owner()
        else:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("Indoor Raceway Timing", "Timing is already open or its standby is busy.", parent=root)
            root.destroy()
    finally:
        ownership.close()


def run_timing_window(db, *, demo=False, ownership=None):
    root = tk.Tk()
    if ownership is not None:
        root.withdraw()
    try:
        app = TimingPoriruaApp(root, db, demo, headless=ownership is not None)
        if ownership is not None:
            def yield_to_desktop():
                if ownership.desktop_requested:
                    app.on_close()
                else:
                    root.after(250, yield_to_desktop)
            root.after(250, yield_to_desktop)
        root.mainloop()
    finally:
        with suppress(tk.TclError):
            if root.winfo_exists():
                root.destroy()


if __name__ == "__main__":
    main()
