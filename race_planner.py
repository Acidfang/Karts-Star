from calendar import Calendar
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import webbrowser

from customer_bookings import OPENING_TIME, decide_booking
from fareharbor_browser_import import (
    booked_heat_count, booked_racer_counts, booked_ticket_clocks, initialize as initialize_fareharbor_browser,
)
from fareharbor_import import manifest_sessions, read_manifest
from race_control import DEFAULT_GRAND_PRIX_SETS, DEFAULT_LAP_TARGET, PREPARATION_MINUTES, RACE_FORMATS, grand_prix_plan, lap_set_plan
from driver_profile_dialog import choose_profiles
from driver_profiles import RACE_LENGTHS, booking_profiles
from timing_report import duration_text


FAREHARBOR_MANIFEST = "https://fareharbor.com/indoorraceway/dashboard/manifest/date/{day}/availabilities/"
SINGLE_RACE_TICKET = re.compile(r"(\d+)\s+(\d{1,3})\s*(?:-\s*)?min(?:s|utes?)?\s*-?\s*(?:adults?|juniors?)", re.I)


def grand_prix_preset_labels(plans):
    return tuple(f"Preset {index} - {len(plan) - 1} sets + {plan[-1]}-lap final"
                 for index, plan in enumerate(plans, 1))


def race_preparation(defaults, race_format):
    if race_format == "Grand Prix":
        return defaults["grand_prix_preparation"]
    if race_format == "Enduro":
        return {"Warm-up": defaults["enduro"]["warmup"]}
    return {}


@dataclass(frozen=True)
class BookingRace:
    format: str
    minutes: int
    laps: int
    sets: tuple
    preparation: dict | None
    runs: int = 1
    booking_ids: tuple = ()

    @property
    def clock_label(self):
        if self.sets:
            if self.format == "Grand Prix":
                return f"{len(self.sets) - 1} heats + final"
            return f"{len(self.sets)} sets"
        if self.laps:
            return f"{self.laps} laps"
        return f"{self.runs} × {self.minutes} min" if self.runs > 1 else f"{self.minutes} min"


def booking_races(booking, tickets, defaults):
    sets = tuple(json.loads(booking["grand_prix_sets"]))
    kind, minutes, laps = booking["race_format"], booking["race_minutes"], booking["race_laps"]
    prep = json.loads(booking["preparation"]) if booking["preparation"] is not None else None
    if booking["category"] == "FareHarbor" and kind == "Standard" and not laps and not sets:
        if re.search(r"\bgrand prix\b", booking["race_name"], re.I):
            heats = booked_heat_count(tickets)
            venue_plan = defaults["grand_prix"]
            plan = next((tuple(preset) for preset in defaults["grand_prix_presets"] if len(preset) == heats + 1),
                        grand_prix_plan(heats, venue_plan[0], final=venue_plan[-1])) if heats else tuple(venue_plan)
            return (BookingRace("Grand Prix", 0, plan[0], plan, defaults["grand_prix_preparation"]),)
        clocks = booked_ticket_clocks(tickets)
        if clocks:
            return tuple(BookingRace(kind, duration, 0, (), prep, runs) for runs, duration in clocks)
    return (BookingRace(kind, minutes, laps, sets, prep),)


def identified_booking_races(booking, parties, defaults):
    options = booking_races(booking, [tickets for _, tickets in parties], defaults)
    clocks = [(booking_id, booked_ticket_clocks((tickets,))) for booking_id, tickets in parties]
    identified = []
    for option in options:
        ids = tuple(booking_id for booking_id, durations in clocks if (option.runs, option.minutes) in durations)
        if not ids and len(options) == 1:
            ids = tuple(booking_id for booking_id, _ in parties)
        identified.append(replace(option, booking_ids=ids))
    return tuple(identified)


class RacePlanner(ttk.Frame):
    def __init__(self, parent, connection: sqlite3.Connection, timing_minutes: tk.IntVar, race_control,
                 archived_sessions=(), open_session=None, join_current=None, completed_sessions=None, kart_label=None,
                 duration_options=None, sessions_only=False, browser_sync=False):
        super().__init__(parent, padding=(10, 8, 0, 0))
        self.connection = connection
        self.sessions_only = sessions_only
        self.walk_in_results = tk.BooleanVar(value=False)
        self.browser_revision = None
        self.result_link_changed = None
        self.peer = None
        self.timing_minutes = timing_minutes
        self.race_control = race_control
        self.duration_options = duration_options if duration_options is not None else lambda: RACE_LENGTHS
        self.archive_by_day = {}
        self.open_session = open_session
        self.kart_label = kart_label
        self.result_cards = []
        self.booking_cards = {}
        self.live_booking = (None, "")
        self.sidebar_today = None
        self.completed_sessions = completed_sessions if completed_sessions is not None else {}
        for session in archived_sessions:
            self.archive_by_day.setdefault(session["end_time"].date(), []).append(session)
        self.day = date.today()
        self.date_text = tk.StringVar()
        if not sessions_only:
            self.initialize_bookings()

        ttk.Label(self, text="Booked Sessions" if sessions_only else "Booking Calendar", font=("Segoe UI", 12, "bold")).pack(anchor="w")
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(6, 8))
        ttk.Button(toolbar, text="Today", command=lambda: self.show_day(date.today())).pack(side="left")
        ttk.Button(toolbar, text="‹", width=3, command=lambda: self.move_day(-1)).pack(side="left", padx=(6, 0))
        entry = ttk.Entry(toolbar, textvariable=self.date_text, width=12)
        entry.pack(side="left", padx=4)
        entry.bind("<Return>", self.go_to_date)
        ttk.Button(toolbar, text="Go", width=4, command=self.go_to_date).pack(side="left")
        ttk.Button(toolbar, text="›", width=3, command=lambda: self.move_day(1)).pack(side="left", padx=(4, 0))
        if not sessions_only:
            ttk.Button(toolbar, text="Choose Date", command=self.pick_date).pack(side="left", padx=(6, 0))
            views = ttk.Frame(self)
            views.pack(fill="x", pady=(0, 8))
            for text, value in (("Bookings", False), ("Completed Walk-ins", True)):
                ttk.Radiobutton(views, text=text, value=value, variable=self.walk_in_results,
                                command=self.switch_view).pack(side="left", padx=(0, 10))

        fareharbor = ttk.Frame(self)
        fareharbor.pack(fill="x", pady=(0, 8))
        if browser_sync:
            self.sync_button = ttk.Button(fareharbor, text="Open & Sync Manifest", command=self.sync_selected_date)
            self.sync_button.pack(side="left")
            self.sync_status = tk.StringVar()
            ttk.Label(fareharbor, textvariable=self.sync_status).pack(side="right", padx=6)
        else:
            ttk.Button(fareharbor, text="FareHarbor Manifest", command=self.open_fareharbor).pack(side="left")
        ttk.Button(fareharbor, text="Import Manifest CSV", command=self.import_manifest).pack(side="left", padx=4)
        booking_actions = ttk.Frame(self)
        booking_actions.pack(fill="x", pady=(0, 8))
        ttk.Button(booking_actions, text="Add at Time", command=self.add_at_time).pack(side="left")
        ttk.Button(booking_actions, text="Walk-in", command=lambda: self.add_at_time(walk_in=True)).pack(side="left", padx=4)
        if join_current is not None:
            ttk.Button(booking_actions, text="Join Current Race", command=join_current).pack(side="left")
        if not sessions_only:
            ttk.Button(booking_actions, text="Customer Requests", command=self.review_customer_requests).pack(side="left", padx=4)
        if sessions_only:
            booking_actions.pack_forget()
            fareharbor.pack_forget()
        self.booking_toolbars = (fareharbor, booking_actions)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, background="#edf1f4", highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.cards = ttk.Frame(self.canvas)
        window = self.canvas.create_window(0, 0, window=self.cards, anchor="nw")
        def fit_cards(event):
            self.canvas.itemconfigure(window, width=event.width)
            self.tile_cards(event.width)

        self.canvas.bind("<Configure>", fit_cards)
        self.cards.bind("<Configure>", lambda event: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<MouseWheel>", self.scroll_slots)
        self.cards.bind("<MouseWheel>", self.scroll_slots)
        self.show_day(self.day)
        if not sessions_only:
            self.after(2000, self.refresh_browser_bookings)

    def tile_cards(self, width):
        minimum = 226
        columns = min(5, max(1, width // minimum))
        for col in range(5):
            self.cards.columnconfigure(col, weight=int(col < columns), uniform="slot" if col < columns else "")
        for position, card in enumerate(self.result_cards):
            card.configure(wraplength=max(80, width // columns - 20))
            card.grid(row=position // columns, column=position % columns, sticky="nsew", padx=2, pady=2)

    def refresh_browser_bookings(self):
        try:
            table = self.connection.execute("SELECT 1 FROM sqlite_master WHERE name='fareharbor_browser_sync'").fetchone()
            if table:
                row = self.connection.execute("SELECT revision FROM fareharbor_browser_sync WHERE race_date=?",
                                              (self.day.isoformat(),)).fetchone()
                revision = self.day, row[0] if row else 0
                if revision != self.browser_revision:
                    self.browser_revision = revision
                    self.render_slots()
        except sqlite3.OperationalError:
            pass
        self.after(2000, self.refresh_browser_bookings)

    def switch_view(self):
        for toolbar in self.booking_toolbars:
            if self.walk_in_results.get():
                toolbar.pack_forget()
            else:
                toolbar.pack(fill="x", before=self.canvas.master, pady=(0, 8))
        self.render_slots(synchronize=False)
        self.canvas.yview_moveto(0)

    def open_fareharbor(self):
        webbrowser.open(FAREHARBOR_MANIFEST.format(day=self.day.isoformat()))

    def sync_selected_date(self):
        start = self.day
        database = Path(self.connection.execute("PRAGMA database_list").fetchone()[2])
        script = database.with_name("sync-fareharbor-browser.ps1")
        if not script.is_file():
            messagebox.showerror("FareHarbor Sync", "The Chrome sync script is missing from the timing folder.", parent=self)
            return
        try:
            process = subprocess.Popen(
                ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(script),
                 "-StartDate", start.isoformat(), "-Database", str(database), "-KeepDate", "-NextBooked"],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except OSError as error:
            messagebox.showerror("FareHarbor Sync", str(error), parent=self)
            return
        self.sync_button.state(["disabled"])
        self.sync_button.configure(text="Syncing…")
        self.sync_status.set("")

        def check():
            if process.poll() is None:
                self.after(200, check)
                return
            output = process.communicate()[0].decode(errors="replace").strip()
            self.sync_button.state(["!disabled"])
            self.sync_button.configure(text="Open & Sync Manifest")
            if process.returncode:
                messagebox.showerror("FareHarbor Sync", output.splitlines()[0] if output else "FareHarbor sync failed.", parent=self)
            else:
                summary = output.splitlines()[-1] if output else f"{start.isoformat()}: Checked"
                day_text, _, detail = summary.partition(": ")
                try:
                    synced_day = date.fromisoformat(day_text)
                except ValueError:
                    synced_day, detail = start, summary
                if self.day == start:
                    self.show_day(synced_day)
                self.sync_status.set(f"{synced_day:%d/%m/%Y} · {detail}")

        self.after(200, check)

    def review_customer_requests(self):
        dialog = tk.Toplevel(self)
        dialog.title("Customer Booking Requests")
        dialog.transient(self.winfo_toplevel())
        frame = ttk.Frame(dialog, padding=10)
        frame.pack(fill="both", expand=True)
        columns = ("Driver", "Date", "Start", "Minutes")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=9)
        for name, width in zip(columns, (200, 100, 90, 65)):
            tree.heading(name, text=name)
            tree.column(name, width=width)
        tree.grid(row=0, column=0, columnspan=3, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scrollbar.grid(row=0, column=3, sticky="ns")
        tree.configure(yscrollcommand=scrollbar.set)
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(2, weight=1)
        count = tk.StringVar()

        def refresh():
            tree.delete(*tree.get_children())
            rows = self.connection.execute("""SELECT r.id, p.first_name, p.last_name, r.race_date, r.slot_start, r.minutes
                FROM customer_booking_requests r JOIN driver_profiles p ON p.code=r.driver_code
                WHERE r.status='Pending' ORDER BY r.race_date,r.slot_start,r.id""").fetchall()
            for request_id, first, last, day, clock, minutes in rows:
                tree.insert("", "end", iid=str(request_id), values=(f"{first} {last}", f"{date.fromisoformat(day):%d/%m/%Y}",
                            f"{time.fromisoformat(clock):%I:%M %p}", minutes))
            count.set(f"{len(rows)} pending" if rows else "No pending requests")

        def decide(approved):
            selected = tree.selection()
            if not selected:
                return
            if not approved and not messagebox.askyesno("Customer Requests", "Decline this request?", parent=dialog):
                return
            try:
                day = decide_booking(self.connection, int(selected[0]), approved, datetime.now())
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Customer Requests", str(error), parent=dialog)
            else:
                if approved:
                    self.show_day(day)
            refresh()

        ttk.Button(frame, text="Confirm Booking", command=lambda: decide(True)).grid(row=1, column=0, sticky="w", pady=(8, 0))
        ttk.Button(frame, text="Decline", command=lambda: decide(False)).grid(row=1, column=1, sticky="w", pady=(8, 0))
        ttk.Button(frame, text="Refresh", command=refresh).grid(row=1, column=2, sticky="e", pady=(8, 0))
        ttk.Label(frame, textvariable=count).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
        refresh()

    def add_at_time(self, walk_in=False):
        now = datetime.now()
        day = now.date() if walk_in else self.day
        title = "Walk-in" if walk_in else "Add at Time"
        clock = simpledialog.askstring(
            title, f"Start time on {day:%d/%m/%Y} (24-hour HH:MM)",
            initialvalue=now.strftime("%H:%M") if walk_in else OPENING_TIME.strftime("%H:%M"),
            parent=self,
        )
        if clock is None:
            return
        try:
            start = datetime.strptime(clock.strip(), "%H:%M").time()
        except ValueError:
            messagebox.showerror(title, "Enter a 24-hour start time such as 14:05.", parent=self)
            return
        if day != self.day:
            self.show_day(day)
        slot = datetime.combine(day, start)
        booking = self.connection.execute(
            "SELECT * FROM race_bookings WHERE race_date = ? AND slot_start = ?",
            (day.isoformat(), start.strftime("%H:%M")),
        ).fetchone()
        if walk_in and booking:
            messagebox.showinfo(title, "This start time is already booked. Choose another time for the walk-in.", parent=self)
            return
        self.edit_slot(slot, booking, slot.strftime("%I:%M %p"), walk_in=walk_in)

    def import_manifest(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("CSV files", "*.csv")])
        if not path:
            return
        try:
            headers, rows = read_manifest(path)
        except (OSError, UnicodeError, ValueError) as error:
            messagebox.showerror("Import Manifest", str(error), parent=self)
            return

        day = self.day
        dialog = tk.Toplevel(self)
        dialog.title("Import FareHarbor Manifest")
        dialog.transient(self.winfo_toplevel())
        fields = ttk.Frame(dialog, padding=14)
        fields.pack(fill="both", expand=True)
        ttk.Label(fields, text=f"Sessions for {day:%d/%m/%Y}").grid(row=0, column=0, columnspan=2, sticky="w")
        normalized = {header.strip().casefold(): header for header in headers}

        def choose_column(row, label, aliases, options):
            value = tk.StringVar(value=next((normalized[name] for name in aliases if name in normalized), ""))
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            ttk.Combobox(fields, textvariable=value, values=options, state="readonly", width=28).grid(
                row=row, column=1, sticky="ew"
            )
            return value

        start = choose_column(1, "Start time or date/time", (
            "availability start", "availability start time", "start time", "start", "time"
        ), headers)
        item = choose_column(2, "Item / session name", ("item", "item name", "activity", "activity name"), headers)
        separate_date = choose_column(3, "Separate date (optional)", ("availability date",), ["", *headers])
        date_order = ttk.Combobox(fields, values=("DD/MM/YYYY", "MM/DD/YYYY"), state="readonly", width=28)
        ttk.Label(fields, text="Date order for slash dates").grid(row=4, column=0, sticky="w", padx=(0, 8), pady=4)
        date_order.grid(row=4, column=1, sticky="ew")
        date_order.current(0)

        def import_selected():
            mapped = [column for column in (start.get(), item.get(), separate_date.get()) if column]
            if not start.get() or not item.get() or len(mapped) != len(set(mapped)):
                messagebox.showerror("Import Manifest", "Select distinct start and item columns.", parent=dialog)
                return
            try:
                sessions = manifest_sessions(
                    rows, day, start.get(), item.get(),
                    "%d/%m/%Y" if date_order.current() == 0 else "%m/%d/%Y", separate_date.get(),
                )
                with self.connection:
                    result = self.connection.executemany(
                        """
                        INSERT INTO race_bookings (race_date, slot_start, race_name, category, drivers)
                        VALUES (?, ?, ?, 'FareHarbor', '')
                        ON CONFLICT(race_date, slot_start) DO NOTHING
                        """,
                        [(day.isoformat(), slot, title) for slot, title in sessions.items()],
                    )
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Import Manifest", str(error), parent=dialog)
                return
            dialog.destroy()
            self.render_slots()
            messagebox.showinfo(
                "Import Manifest",
                f"Added {result.rowcount} sessions. Skipped {len(sessions) - result.rowcount} occupied starts.",
                parent=self,
            )

        ttk.Button(fields, text="Import", command=import_selected).grid(row=5, column=1, sticky="e", pady=(8, 0))
        ttk.Button(fields, text="Cancel", command=dialog.destroy).grid(row=5, column=0, sticky="w", pady=(8, 0))
        dialog.grab_set()

    def initialize_bookings(self):
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            self.connection.execute(
                """
                CREATE TABLE IF NOT EXISTS race_bookings (
                    race_date TEXT NOT NULL,
                    slot_start TEXT NOT NULL,
                    race_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    drivers TEXT NOT NULL,
                    race_minutes INTEGER NOT NULL DEFAULT 15,
                    race_format TEXT NOT NULL DEFAULT 'Standard',
                    race_laps INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (race_date, slot_start)
                )
                """
            )
            columns = {row[1] for row in self.connection.execute("PRAGMA table_info(race_bookings)")}
            if "race_minutes" not in columns:
                self.connection.execute(
                    "ALTER TABLE race_bookings ADD COLUMN race_minutes INTEGER NOT NULL DEFAULT 15"
                )
            if "race_format" not in columns:
                self.connection.execute(
                    "ALTER TABLE race_bookings ADD COLUMN race_format TEXT NOT NULL DEFAULT 'Standard'"
                )
            if "race_laps" not in columns:
                self.connection.execute(
                    "ALTER TABLE race_bookings ADD COLUMN race_laps INTEGER NOT NULL DEFAULT 0"
                )
            if "grand_prix_sets" not in columns:
                self.connection.execute(
                    "ALTER TABLE race_bookings ADD COLUMN grand_prix_sets TEXT NOT NULL DEFAULT '[]'"
                )
            self.connection.execute("""CREATE TABLE IF NOT EXISTS race_setup_defaults (
                id INTEGER PRIMARY KEY CHECK(id=1), lap_sets TEXT NOT NULL, grand_prix_sets TEXT NOT NULL
            )""")

            if "preparation" not in columns:
                self.connection.execute("ALTER TABLE race_bookings ADD COLUMN preparation TEXT")
            if "format_settings" not in {row[1] for row in self.connection.execute("PRAGMA table_info(race_setup_defaults)")}:
                self.connection.execute("ALTER TABLE race_setup_defaults ADD COLUMN format_settings TEXT NOT NULL DEFAULT '{}'")
            self.connection.execute("""CREATE TABLE IF NOT EXISTS booking_results (
                result_id TEXT PRIMARY KEY, race_date TEXT NOT NULL, slot_start TEXT NOT NULL)""")
            if "fareharbor_id" not in {row[1] for row in self.connection.execute("PRAGMA table_info(booking_results)")}:
                self.connection.execute("ALTER TABLE booking_results ADD COLUMN fareharbor_id TEXT NOT NULL DEFAULT ''")
            initialize_fareharbor_browser(self.connection)

    def setup_defaults(self):
        row = self.connection.execute(
            "SELECT lap_sets, grand_prix_sets, format_settings FROM race_setup_defaults WHERE id=1"
        ).fetchone()
        first = json.loads(row[1]) if row else grand_prix_plan(DEFAULT_GRAND_PRIX_SETS, DEFAULT_LAP_TARGET)
        settings = json.loads(row[2]) if row else {}
        return {
            "lap": json.loads(row[0]) if row else [DEFAULT_LAP_TARGET],
            "grand_prix": first,
            "grand_prix_presets": [first, *settings.get("grand_prix_variants", [
                grand_prix_plan(4, DEFAULT_LAP_TARGET), grand_prix_plan(5, DEFAULT_LAP_TARGET)])],
            "grand_prix_preparation": settings.get("grand_prix_preparation", {}),
            "enduro": settings.get("enduro", {"minutes": self.timing_minutes.get(),
                                              "warmup": PREPARATION_MINUTES["Warm-up"], "lap": []}),
        }

    def save_setup_defaults(self, laps, plans, preparation, enduro):
        with self.connection:
            self.connection.execute(
                """INSERT INTO race_setup_defaults (id, lap_sets, grand_prix_sets, format_settings) VALUES (1, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET lap_sets=excluded.lap_sets, grand_prix_sets=excluded.grand_prix_sets,
                format_settings=excluded.format_settings""",
                (json.dumps(laps), json.dumps(plans[0]), json.dumps({
                    "grand_prix_variants": plans[1:], "grand_prix_preparation": preparation, "enduro": enduro,
                })),
            )

    def scroll_slots(self, event):
        self.canvas.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def move_day(self, offset):
        try:
            day = self.day + timedelta(days=offset)
        except OverflowError:
            return
        self.show_day(day)

    def go_to_date(self, event=None):
        try:
            day = datetime.strptime(self.date_text.get().strip(), "%d/%m/%Y").date()
        except ValueError:
            messagebox.showerror("Race Planner", "Enter a date in DD/MM/YYYY format.", parent=self)
            self.date_text.set(self.day.strftime("%d/%m/%Y"))
            return
        self.show_day(day)

    def show_day(self, day):
        self.set_day(day)
        self.render_slots()
        self.canvas.yview_moveto(0)

    def set_day(self, day):
        self.day = day
        self.date_text.set(day.strftime("%d/%m/%Y"))

    def pick_date(self):
        dialog = tk.Toplevel(self)
        dialog.title("Choose Booking Date")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        panel = ttk.Frame(dialog, padding=12)
        panel.pack()
        month = self.day.replace(day=1)

        def render():
            for child in panel.winfo_children():
                child.destroy()
            ttk.Button(panel, text="‹", width=4, command=lambda: move(-1)).grid(row=0, column=0)
            ttk.Label(panel, text=month.strftime("%B %Y"), font=("Segoe UI", 12, "bold")).grid(row=0, column=1, columnspan=5)
            ttk.Button(panel, text="›", width=4, command=lambda: move(1)).grid(row=0, column=6)
            for col, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")):
                ttk.Label(panel, text=name, anchor="center", width=6).grid(row=1, column=col, pady=(8, 4))
            next_month = (month + timedelta(days=32)).replace(day=1)
            booked = {date.fromisoformat(row[0]) for row in self.connection.execute(
                "SELECT DISTINCT race_date FROM race_bookings WHERE race_date >= ? AND race_date < ?",
                (month.isoformat(), next_month.isoformat()))}
            completed = set(self.archive_by_day) | {session["end_time"].date() for session in self.completed_sessions.values()}
            for row, week in enumerate(Calendar().monthdatescalendar(month.year, month.month), start=2):
                for col, day in enumerate(week):
                    if day.month != month.month:
                        continue
                    marker = (" B" if day in booked else "") + (" C" if day in completed else "")
                    button = ttk.Button(panel, text=f"{day.day}{marker}", width=7, command=lambda selected=day: select(selected))
                    button.grid(row=row, column=col, padx=2, pady=2)
                    if day == self.day:
                        button.focus_set()
            ttk.Label(panel, text="B  Booked     C  Completed").grid(row=8, column=0, columnspan=5, sticky="w", pady=(8, 0))
            ttk.Button(panel, text="Today", command=lambda: select(date.today())).grid(row=8, column=5, columnspan=2, pady=(8, 0))

        def move(offset):
            nonlocal month
            month = (month + timedelta(days=32 if offset > 0 else -1)).replace(day=1)
            render()

        def select(day):
            self.show_day(day)
            dialog.destroy()

        dialog.bind("<Escape>", lambda event: dialog.destroy())
        render()
        dialog.grab_set()

    def result_label(self, session):
        start, end = session["start_time"], session["end_time"]
        first = start.strftime("%I:%M %p").lstrip("0")
        last = end.strftime("%I:%M %p").lstrip("0")
        if end.date() != start.date():
            last = f"{end:%d/%m} {last}"
        kart_count = session["kart_count"]
        lap_count = session["laps"]
        best = min(((min(laps), tx) for tx, laps in session.get("lap_times", {}).items() if laps), default=None)
        best_line = "No completed laps"
        if best:
            lap, tx = best
            assignment = session.get("driver_assignments", {}).get(tx, {})
            kart = self.kart_label(tx, "archive_id" in session) if self.kart_label else None
            best_line = " · ".join(label for label in (f"Best lap {duration_text(lap)}", kart, assignment.get("name"))
                                   if label)
        return "\n".join((
            session.get("session_name") or "Completed session",
            f"Actual {first}–{last} · {kart_count} {'kart' if kart_count == 1 else 'karts'} · "
            f"{lap_count} {'lap' if lap_count == 1 else 'laps'}",
            best_line,
            str(session["session_id"]),
        ))

    def result_history(self):
        return {report.get("archive_id") or report["result_id"]: report
                for report in (*self.completed_sessions.values(),
                               *(item for reports in self.archive_by_day.values() for item in reports))}

    @staticmethod
    def booked_slot_end(slot, booking, tickets):
        durations = booked_ticket_clocks(tickets)
        return slot + timedelta(minutes=max((booking["race_minutes"] or 15,
                                            *(runs * minutes for runs, minutes in durations))))

    @staticmethod
    def results_during(slot, slot_end, history):
        candidates = {result_id: report for result_id, report in history.items()
                      if report["laps"] and report["start_time"] < slot_end and report["end_time"] > slot
                      and report["end_time"] > report["start_time"]}
        aggregate = {report["session_id"] for report in candidates.values() if not report.get("lap_set")}
        runs = {}
        seen = defaultdict(list)
        for result_id, report in sorted(candidates.items(), key=lambda item: (
                bool(item[1].get("history_dataset") or item[1].get("session_type") == "reconstructed"
                     or item[1].get("archive_id")), item[1]["start_time"])):
            if report.get("lap_set") and report["session_id"] in aggregate:
                continue
            if result_id.startswith("manual-kart:") and result_id.removeprefix("manual-kart:").rpartition(":")[0] in candidates:
                continue
            fingerprint = tuple(sorted((tx, tuple(laps)) for tx, laps in report["lap_times"].items()))
            if fingerprint and any(abs((report["start_time"] - prior).total_seconds()) < 60 for prior in seen[fingerprint]):
                continue
            seen[fingerprint].append(report["start_time"])
            runs[result_id] = report
        return dict(sorted(runs.items(), key=lambda item: item[1]["start_time"]))

    @staticmethod
    def result_time_range(result, day):
        start, end = result["start_time"], result["end_time"]
        first = start.strftime("%I:%M %p").lstrip("0")
        last = end.strftime("%I:%M %p").lstrip("0")
        if start.date() != day:
            first = f"{start:%d/%m} {first}"
        if end.date() != start.date():
            last = f"{end:%d/%m} {last}"
        return f"{first}–{last}"

    def booking_tile_label(self, booking, slot, label, parties, linked_results, other_runs=(), *, booked_count=None):
        lines = [f"Scheduled {label}", booking["race_name"]]
        sets = json.loads(booking["grand_prix_sets"])
        tickets = [party[4] for party in parties]
        counts = booked_racer_counts(tickets)
        if booked_count is not None and (counts is None or counts[2] != booked_count):
            parties, tickets, counts = (), (), None
        if sets:
            lines.append(f"{len(sets) - 1} sets + {sets[-1]}-lap final" if booking["race_format"] == "Grand Prix"
                         else f"{len(sets)} {'set' if len(sets) == 1 else 'sets'}")
        elif booking["race_laps"]:
            lines.append(f"{booking['race_laps']} laps")
        elif clocks := booked_ticket_clocks(tickets):
            durations = " / ".join(f"{runs} × {minutes} min" if runs > 1 else f"{minutes} min" for runs, minutes in clocks)
            lines[0] += f" · {durations}"
        elif booking["race_minutes"] and booking["category"] != "FareHarbor":
            lines.append(f"{booking['race_minutes']} min")
        for party in parties[:2]:
            number = party[5] or f"#{party[1]}"
            lines.append(" · ".join(part for part in (party[2], number) if part))
        if len(parties) > 2:
            lines.append(f"+{len(parties) - 2} more bookings")
        if counts:
            adults, juniors, total, unclassified = counts
            adult_text = f"{adults}+" if adults and unclassified else "—" if unclassified else str(adults)
            junior_text = f"{juniors}+" if juniors and unclassified else "—" if unclassified else str(juniors)
            lines.extend((f"Adults {adult_text} · Juniors {junior_text}", f"Total booked {total}"))
        elif booked_count is not None:
            lines.append(f"Total booked {booked_count}")

        if linked_results:
            lines.append("Completed")
        for result in linked_results:
            if result is None:
                lines.append("Result linked")
                continue
            karts, laps = result["kart_count"], result["laps"]
            lines.append(f"Actual {self.result_time_range(result, slot.date())}")
            lines.append(f"{karts} {'kart' if karts == 1 else 'karts'} · {laps} {'lap' if laps == 1 else 'laps'}")
        if other_runs:
            lines.append("Ran in this slot · Unmatched")
            for result in other_runs[:2]:
                name = result.get("session_name") or result["session_id"]
                karts = result["kart_count"]
                lines.append(f"{name} · {karts} {'kart' if karts == 1 else 'karts'}")
                lines.append(self.result_time_range(result, slot.date()))
            if len(other_runs) > 2:
                lines.append(f"+{len(other_runs) - 2} more in Results")
        return "\n".join(lines)

    def likely_live_party(self, start, minutes, karts):
        matches = defaultdict(list)
        day = start.date().isoformat()
        for slot, booking_id, tickets in self.connection.execute("""
            SELECT f.slot_start, f.booking_id, f.tickets
            FROM fareharbor_booking_ids f JOIN race_bookings b USING (race_date, slot_start)
            WHERE f.race_date=?
            """, (day,)):
            ticket = SINGLE_RACE_TICKET.fullmatch(tickets)
            if ticket and (int(ticket[1]), int(ticket[2])) == (karts, minutes):
                scheduled = datetime.combine(start.date(), time.fromisoformat(slot))
                if abs((start - scheduled).total_seconds()) <= 20 * 60:
                    matches[f"{day} {slot}"].append(booking_id)
        if len(matches) != 1:
            return None, None
        slot, ids = next(iter(matches.items()))
        return slot, ids[0] if len(ids) == 1 else None

    def set_live_booking(self, key, label="", *, synchronize=True):
        selected = key, label
        if selected != self.live_booking:
            previous, _ = self.live_booking
            self.live_booking = selected
            if self.sessions_only and previous != key:
                self.render_slots(synchronize=False)
            else:
                self.highlight_booking_card(previous)
                self.highlight_booking_card(key)
        if synchronize and self.peer is not None:
            self.peer.set_live_booking(key, label, synchronize=False)

    def highlight_booking_card(self, key):
        if key not in self.booking_cards:
            return
        card, detail, background = self.booking_cards[key]
        selected, label = self.live_booking
        if selected == key:
            detail = detail.replace("\nCompleted\n", "\nCompleted runs\n", 1)
            card.configure(text=f"{label.upper()}\n{detail}", background="#ffcf57", foreground="#182332",
                           activebackground="#ffe297", activeforeground="#182332")
        else:
            card.configure(text=detail, background=background, foreground="white",
                           activebackground="#36546b", activeforeground="white")

    def refresh_sidebar_clock(self, now):
        today = now.date()
        previous = self.sidebar_today
        if previous != today:
            self.sidebar_today = today
            if self.day in (today, previous):
                self.render_slots(synchronize=False)

    @staticmethod
    def booking_complete(parties, results, linked_ids):
        if not results:
            return False
        ids = {party[1] for party in parties}
        result_ids = {booking_id for report in results if report for booking_id in report.get("booking_ids", ())}
        confirmed_ids = result_ids | linked_ids
        return not confirmed_ids or ids <= confirmed_ids

    def render_slots(self, synchronize=True):
        if synchronize and self.peer is not None:
            changed = self.peer.day != self.day
            self.peer.set_day(self.day)
            self.peer.render_slots(synchronize=False)
            if changed:
                self.peer.canvas.yview_moveto(0)
        for card in self.cards.winfo_children():
            card.destroy()
        self.result_cards.clear()
        self.booking_cards.clear()

        if self.walk_in_results.get():
            self.render_walk_in_results()
            self.tile_cards(self.canvas.winfo_width())
            return
        day = self.day.isoformat()
        bookings = self.connection.execute("SELECT * FROM race_bookings WHERE race_date=? ORDER BY slot_start", (day,)).fetchall()
        parties = defaultdict(list)
        for party in self.connection.execute("""
                SELECT slot_start, booking_id, contact, drivers, tickets, phone
                FROM fareharbor_booking_ids WHERE race_date=? ORDER BY booking_id""", (day,)):
            parties[party[0]].append(party)
        slot_totals = dict(self.connection.execute("""
            SELECT slot_start, booked_count FROM fareharbor_browser_slots
            WHERE race_date=? AND booked_count IS NOT NULL""", (day,)))
        history = self.result_history()
        linked = defaultdict(list)
        linked_ids = defaultdict(set)
        for slot_start, result_id, booking_id in self.connection.execute("""
                SELECT slot_start, result_id, fareharbor_id FROM booking_results
                WHERE race_date=? ORDER BY slot_start, result_id""", (day,)):
            linked[slot_start].append(history.get(result_id))
            if booking_id:
                linked_ids[slot_start].add(booking_id)
        if self.sessions_only:
            today = self.sidebar_today or date.today()
            bookings = [booking for booking in bookings
                        if f"{day} {booking['slot_start']}" == self.live_booking[0] or (
                            self.day >= today and not self.booking_complete(
                                parties[booking["slot_start"]], linked[booking["slot_start"]], linked_ids[booking["slot_start"]]))]
        if not bookings:
            title = "No pending bookings" if self.sessions_only else "No bookings for this date"
            ttk.Label(self.cards, text=title, padding=10).grid(row=0, column=0, columnspan=2, sticky="w")
        for booking in bookings:
            slot = datetime.combine(self.day, time.fromisoformat(booking["slot_start"]))
            label = slot.strftime("%I:%M %p").lstrip("0")
            results = sorted(linked[booking["slot_start"]],
                             key=lambda result: result["start_time"] if result else datetime.max)
            contacts = parties[booking["slot_start"]]
            other_runs = ()
            if not results:
                slot_end = self.booked_slot_end(slot, booking, [party[4] for party in contacts])
                other_runs = tuple(self.results_during(slot, slot_end, history).values())
            detail = self.booking_tile_label(booking, slot, label, contacts, results, other_runs,
                                             booked_count=slot_totals.get(booking["slot_start"]))
            background = "#404c87" if results else "#17665e"
            card = tk.Button(self.cards, text=detail,
                             background=background, activebackground="#36546b", foreground="white",
                             activeforeground="white", relief="flat", font=("Segoe UI", 9), width=1, padx=8, pady=6,
                             anchor="w", justify="left",
                             wraplength=max(80, self.canvas.winfo_width() - 24),
                             command=lambda slot=slot, booking=booking, label=label: self.edit_slot(slot, booking, label))
            card.bind("<MouseWheel>", self.scroll_slots)
            self.result_cards.append(card)
            self.booking_cards[f"{day} {booking['slot_start']}"] = card, detail, background
        self.highlight_booking_card(self.live_booking[0])
        self.tile_cards(self.canvas.winfo_width())

    def render_walk_in_results(self):
        linked = {result for result, in self.connection.execute("SELECT result_id FROM booking_results")}
        results = sorted((session for session in self.completed_sessions.values()
                          if session["result_id"] not in linked and session["end_time"].date() == self.day and (
                              session.get("session_type") in ("walk-in", "walk-in-group")
                              or str(session.get("result_id", "")).startswith("individual:")
                              or (session.get("session_name") or "").casefold().startswith("walk-in"))),
                         key=lambda session: session["end_time"], reverse=True)
        if not results:
            ttk.Label(self.cards, text="No completed walk-ins for this date", padding=10).grid(
                row=0, column=0, columnspan=2, sticky="w")
        for session in results:
            result_id = session["result_id"]
            card = tk.Button(
                self.cards, text=self.result_label(session),
                background="#404c87", activebackground="#515fa2", foreground="white",
                activeforeground="white", relief="flat", font=("Segoe UI", 9), width=1,
                anchor="w", justify="left", padx=8, pady=5, wraplength=max(80, self.canvas.winfo_width() - 24),
                command=lambda row_id=result_id: self.open_session(row_id),
            )
            card.bind("<MouseWheel>", self.scroll_slots)
            self.result_cards.append(card)

    def show_booking_results(self, slot, booking, parent):
        key = slot.date().isoformat(), slot.strftime("%H:%M")
        dialog = tk.Toplevel(parent)
        dialog.title("Booking Results")
        dialog.transient(parent)
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        contacts = self.fareharbor_contacts(key)
        slot_end = self.booked_slot_end(slot, booking, [row[5] for row in contacts])
        ttk.Label(frame, text=f"{booking['race_name']} · Scheduled {slot:%d/%m/%Y %I:%M %p}–{slot_end:%I:%M %p}",
                  padding=(0, 0, 0, 8)).pack(anchor="w")
        ids = tuple(row[0] for row in contacts)
        booking_id = tk.StringVar(value=ids[0] if len(ids) == 1 else "")
        if ids:
            identity = ttk.Frame(frame)
            identity.pack(fill="x", pady=(0, 6))
            ttk.Label(identity, text="FareHarbor booking ID").pack(side="left", padx=(0, 6))
            ttk.Combobox(identity, values=("", *ids), textvariable=booking_id, width=18, state="readonly").pack(side="left")
        history = self.result_history()
        overlap = self.results_during(slot, slot_end, history)
        days = {value.strftime("%d/%m/%Y"): value for value in sorted({result["end_time"].date() for result in history.values()},
                                                                    reverse=True)}
        actual_day = tk.StringVar(value="Ran in this slot")
        date_row = ttk.Frame(frame)
        date_row.pack(fill="x", pady=(0, 6))
        ttk.Label(date_row, text="Show results").pack(side="left", padx=(0, 6))
        actual_picker = ttk.Combobox(date_row, textvariable=actual_day, state="readonly", width=22,
                                     values=("Ran in this slot", "Near scheduled date", "All dates", *days))
        actual_picker.pack(side="left")
        columns = ("Session", "Actual start", "Actual finish", "Karts", "Laps", "Booking link")
        tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse", height=12)
        for column, width in zip(columns, (210, 145, 145, 55, 55, 115)):
            tree.heading(column, text=column)
            tree.column(column, width=width)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        status = tk.StringVar(value="Select a result to review or link to this booking.")
        ttk.Label(frame, textvariable=status).pack(anchor="w", pady=(6, 0))

        def refresh():
            links = {result: ((day, clock), identity) for result, day, clock, identity in self.connection.execute(
                "SELECT result_id,race_date,slot_start,fareharbor_id FROM booking_results")}
            tree.delete(*tree.get_children())
            candidates = sorted(history.items(), key=lambda item: (
                links.get(item[0], (None, ""))[0] == key, item[0] in overlap, item[1]["start_time"]), reverse=True)
            result_filter = actual_day.get()
            for result_id, result in candidates:
                start, end = result["start_time"], result["end_time"]
                owned_by, identity = links.get(result_id, (None, ""))
                if owned_by != key:
                    if result_filter == "Ran in this slot" and result_id not in overlap:
                        continue
                    if result_filter in days and end.date() != days[result_filter]:
                        continue
                    if result_filter == "Near scheduled date" and all(abs((value.date() - slot.date()).days) > 1
                                                                       for value in (start, end)):
                        continue
                tree.insert("", "end", iid=result_id,
                            values=(result.get("session_name") or result["session_id"], f"{start:%d/%m/%Y %I:%M %p}",
                                    f"{end:%d/%m/%Y %I:%M %p}", result["kart_count"], result["laps"],
                                    f"#{identity}" if owned_by == key and identity else
                                    "This booking" if owned_by == key else "Other booking" if owned_by else
                                    "Unmatched" if result_id in overlap else ""))

        def save_link(remove=False):
            selected = tree.selection()
            if not selected:
                return
            with self.connection:
                if remove:
                    changed = self.connection.execute("DELETE FROM booking_results WHERE result_id=? AND race_date=? AND slot_start=?",
                                                      (selected[0], *key)).rowcount
                else:
                    changed = self.connection.execute("""INSERT INTO booking_results (result_id,race_date,slot_start,fareharbor_id)
                        SELECT ?,race_date,slot_start,? FROM race_bookings WHERE race_date=? AND slot_start=?
                        ON CONFLICT(result_id) DO UPDATE SET fareharbor_id=excluded.fareharbor_id
                        WHERE booking_results.race_date=excluded.race_date AND booking_results.slot_start=excluded.slot_start""",
                        (selected[0], booking_id.get(), *key)).rowcount
            status.set(("Result link removed." if remove else "Result linked.") if changed else
                       ("This result is not linked to this booking." if remove else "The result is already linked or the booking was removed."))
            refresh()
            self.render_slots()
            if changed and self.result_link_changed:
                self.result_link_changed()

        def close():
            dialog.destroy()
            parent.grab_set()

        def open_result():
            selected = tree.selection()
            if selected:
                dialog.destroy()
                parent.destroy()
                self.open_session(selected[0])

        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(8, 0))
        for text, call in (("Link Result", save_link), ("Unlink", lambda: save_link(True)), ("Open Result", open_result)):
            ttk.Button(actions, text=text, command=call).pack(side="left", padx=(0, 5))
        ttk.Button(actions, text="Done", command=close).pack(side="right")
        dialog.protocol("WM_DELETE_WINDOW", close)
        dialog.bind("<Escape>", lambda event: close())
        actual_picker.bind("<<ComboboxSelected>>", lambda _: refresh())
        refresh()
        dialog.grab_set()

    def fareharbor_contacts(self, key):
        return self.connection.execute("""SELECT booking_id,contact,phone,email,drivers,tickets FROM fareharbor_booking_ids
            WHERE race_date=? AND slot_start=? ORDER BY booking_id""", key).fetchall()

    def show_fareharbor_contacts(self, key, parent):
        sections = []
        for booking_id, contact, phone, email, drivers, tickets in self.fareharbor_contacts(key):
            sections.append("\n".join(line for line in (f"FareHarbor #{booking_id}", contact, phone, email,
                f"Drivers · {drivers}" if drivers else "", f"Tickets · {tickets}" if tickets else "") if line))
        messagebox.showinfo("FareHarbor Booking Contacts", "\n\n".join(sections) or "No contacts have been imported for this booking.",
                            parent=parent)

    def edit_slot(self, slot, booking, label, walk_in=False):
        dialog = tk.Toplevel(self)
        dialog.title("Walk-in" if walk_in else "Race Booking")
        dialog.transient(self.winfo_toplevel())
        dialog.resizable(False, False)
        fields = ttk.Frame(dialog, padding=14)
        fields.pack(fill="both", expand=True)
        fields.columnconfigure(1, weight=1)
        ttk.Label(fields, text=f"{slot:%d/%m/%Y}  ·  {label}").grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8)
        )
        entries = {}
        booking_key = slot.date().isoformat(), slot.strftime("%H:%M")
        contacts = self.fareharbor_contacts(booking_key) if booking else ()
        defaults = self.setup_defaults()
        plans = identified_booking_races(booking, [(row[0], row[5]) for row in contacts], defaults) if booking else ()
        initial = plans[0] if plans else BookingRace("Standard", self.timing_minutes.get(), 0, (), None)
        mixed = len(plans) > 1
        roster = ", ".join(dict.fromkeys(name for row in contacts
                                        for name in row[4].split(", ") if name)) if booking else ""
        for row, (key, label) in enumerate(
            (("race_name", "Race name"), ("category", "Category"), ("drivers", "Driver names")), start=1
        ):
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=4)
            entry = ttk.Entry(fields, width=40)
            entry.grid(row=row, column=1, sticky="ew", pady=4)
            if booking:
                entry.insert(0, booking[key] or (roster if key == "drivers" else ""))
            elif walk_in and key == "race_name":
                entry.insert(0, f"Walk-in {slot:%H:%M}")
            entries[key] = entry

        duration_label = ttk.Label(fields, text="Duration in minutes")
        duration_label.grid(row=7, column=0, sticky="w", padx=(0, 10), pady=4)
        race_minutes = tk.StringVar(value="" if mixed else str(initial.minutes or self.timing_minutes.get()))
        duration_choices = sorted({*self.duration_options(), *(plan.minutes for plan in plans if plan.minutes)})
        duration = ttk.Combobox(fields, state="readonly", values=duration_choices, width=6, textvariable=race_minutes)
        duration.grid(row=7, column=1, sticky="w", pady=4)
        package = ttk.Combobox(fields, state="readonly", values=[plan.clock_label for plan in plans], width=19)
        if mixed or initial.runs > 1:
            ttk.Label(fields, text="Booked package").grid(row=5, column=0, sticky="w", padx=(0, 10), pady=4)
            package.grid(row=5, column=1, sticky="w")
            if mixed:
                package.set("Select package")
            else:
                package.current(0)
            package.bind("<<ComboboxSelected>>", lambda event: race_minutes.set(str(plans[package.current()].minutes)))
        ttk.Label(fields, text="Race format").grid(row=4, column=0, sticky="w", padx=(0, 10), pady=4)
        race_format = tk.StringVar(value=initial.format)
        format_input = ttk.Combobox(fields, textvariable=race_format, values=tuple(RACE_FORMATS), state="readonly")
        format_input.grid(row=4, column=1, sticky="w")
        timed, lap_based = "Time Mode", "Lap Mode"
        mode = tk.StringVar(value=lap_based if initial.laps or race_format.get() == "Competition" else timed)
        ttk.Label(fields, text="Session rules").grid(row=6, column=0, sticky="w", padx=(0, 10), pady=4)
        mode_input = ttk.Combobox(fields, textvariable=mode, values=(timed, lap_based), state="readonly")
        mode_input.grid(row=6, column=1, sticky="w")
        laps_label = ttk.Label(fields, text="Laps per kart")
        laps_label.grid(row=7, column=0, sticky="w", padx=(0, 10), pady=4)
        race_laps = tk.StringVar(value=str(initial.laps or DEFAULT_LAP_TARGET))
        laps_input = ttk.Spinbox(fields, from_=1, to=999, width=6, textvariable=race_laps)
        laps_input.grid(row=7, column=1, sticky="w", pady=4)
        gp_plans = defaults["grand_prix_presets"]
        enduro_defaults = defaults["enduro"]
        previous_format = None
        set_count = tk.StringVar()
        set_values = tk.StringVar()
        final_laps = tk.StringVar()
        set_fields = ttk.Frame(fields)
        set_fields.grid(row=8, column=0, columnspan=2, sticky="ew")
        preset_label = ttk.Label(set_fields, text="Venue preset")
        preset_label.grid(row=0, column=0, sticky="w", padx=(0, 10), pady=4)
        preset = ttk.Combobox(set_fields, state="readonly", values=grand_prix_preset_labels(gp_plans))
        preset.grid(row=0, column=1, sticky="ew")

        def apply_preset(event=None):
            if preset.current() >= 0:
                load_plan(gp_plans[preset.current()], is_gp=True)

        preset.bind("<<ComboboxSelected>>", apply_preset)
        ttk.Label(set_fields, text="Number of sets").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Spinbox(set_fields, from_=1, to=999, width=6, textvariable=set_count).grid(row=1, column=1, sticky="w")
        ttk.Label(set_fields, text="Lap targets by set").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=4)
        ttk.Entry(set_fields, width=34, textvariable=set_values).grid(row=2, column=1, sticky="ew")
        ttk.Label(set_fields, text="Optional comma-separated overrides, such as 10, 12, 15.").grid(
            row=3, column=0, columnspan=2, sticky="w")
        final_label = ttk.Label(set_fields, text="Final laps")
        final_label.grid(row=4, column=0, sticky="w", pady=4)
        final_input = ttk.Spinbox(set_fields, from_=1, to=999, width=6, textvariable=final_laps)
        final_input.grid(row=4, column=1, sticky="w")
        use_duration = None
        loaded_kind = None

        def load_plan(plan, is_gp):
            regular = plan[:-1] if is_gp else plan
            race_laps.set(str(regular[0]))
            set_count.set(str(len(regular)))
            set_values.set(", ".join(map(str, regular)) if len(set(regular)) > 1 else "")
            final_laps.set(str(plan[-1]) if is_gp else "")

        def show_finish_mode(event=None):
            nonlocal loaded_kind, previous_format
            chosen = race_format.get()
            grand_prix = chosen == "Grand Prix"
            enduro = chosen == "Enduro"
            if chosen != previous_format:
                if not booking or previous_format is not None:
                    mode.set(lap_based if enduro and enduro_defaults["lap"] else timed)
                    race_minutes.set(str(enduro_defaults["minutes"] if enduro else self.timing_minutes.get()))
                previous_format = chosen
            lap_format = grand_prix or chosen == "Competition"
            if lap_format:
                mode.set(lap_based)
            mode_input.configure(state="disabled" if lap_format else "readonly")
            laps_label.configure(text="Default laps per set")
            lap_mode = mode.get() == lap_based
            if lap_mode:
                if chosen != loaded_kind:
                    plan = (defaults["grand_prix"] if grand_prix else
                            enduro_defaults["lap"] or defaults["lap"] if enduro else defaults["lap"])
                    if loaded_kind is None and initial.format == chosen and initial.laps:
                        plan = initial.sets or (grand_prix_plan(DEFAULT_GRAND_PRIX_SETS, initial.laps)
                                                if grand_prix else [initial.laps])
                    load_plan(plan, grand_prix)
                    preset.set("")
                    loaded_kind = chosen
                set_fields.grid()
            else:
                set_fields.grid_remove()
            for widget in (preset_label, preset, final_label, final_input):
                widget.grid() if grand_prix else widget.grid_remove()
            for widget in (duration_label, duration) if lap_mode else (laps_label, laps_input):
                widget.grid_remove()
            for widget in (laps_label, laps_input) if lap_mode else (duration_label, duration):
                widget.grid()
            if use_duration:
                if lap_mode:
                    use_duration.pack_forget()
                else:
                    use_duration.pack(side="left", padx=4)

        format_input.bind("<<ComboboxSelected>>", show_finish_mode)
        mode_input.bind("<<ComboboxSelected>>", show_finish_mode)
        show_finish_mode()
        slot_key = (slot.date().isoformat(), slot.strftime("%H:%M"))
        profiles = booking_profiles(self.connection, *slot_key)
        profile_summary = tk.StringVar()

        def show_profile_summary():
            profile_summary.set(f"{len(profiles)} linked" if profiles else "Optional")

        def choose_booking_profiles():
            nonlocal profiles
            chosen = choose_profiles(dialog, self.connection, profiles)
            if chosen is not None:
                profiles = chosen
                show_profile_summary()

        ttk.Label(fields, text="Driver profiles").grid(row=9, column=0, sticky="w", pady=4)
        profile_controls = ttk.Frame(fields)
        profile_controls.grid(row=9, column=1, sticky="w")
        ttk.Button(profile_controls, text="Choose Profiles", command=choose_booking_profiles).pack(side="left")
        ttk.Label(profile_controls, textvariable=profile_summary).pack(side="left", padx=8)
        show_profile_summary()

        def read_duration():
            if mode.get() == lap_based:
                return 0
            if mixed and package.current() < 0:
                messagebox.showerror("Race Booking", "Select the booked package for this race.", parent=dialog)
                package.focus_set()
                return None
            try:
                minutes = int(race_minutes.get())
                if 1 <= minutes <= 999:
                    return minutes
            except ValueError:
                pass
            messagebox.showerror("Race Booking", "Enter a race duration from 1 to 999 minutes.", parent=dialog)
            duration.focus_set()
            return None

        def read_laps():
            if mode.get() == timed:
                return 0
            try:
                laps = int(race_laps.get())
                if 1 <= laps <= 999:
                    return laps
            except ValueError:
                pass
            messagebox.showerror("Race Booking", "Enter a lap target from 1 to 999.", parent=dialog)
            laps_input.focus_set()
            return None

        def read_sets(laps):
            if not laps:
                return ()
            try:
                if race_format.get() == "Grand Prix":
                    return grand_prix_plan(int(set_count.get()), laps, set_values.get(), int(final_laps.get()))
                return lap_set_plan(int(set_count.get()), laps, set_values.get())
            except ValueError as error:
                messagebox.showerror("Lap Sets", str(error), parent=dialog)
                return None

        def preparation():
            if booking and initial.format == race_format.get():
                return initial.preparation
            return race_preparation(defaults, race_format.get())

        def save(load=False):
            values = [entry.get().strip() for entry in entries.values()]
            if not values[0]:
                messagebox.showerror("Race Booking", "Enter a race name.", parent=dialog)
                entries["race_name"].focus_set()
                return
            minutes = read_duration()
            if minutes is None:
                return
            laps = read_laps()
            if laps is None:
                return
            sets = read_sets(laps)
            if sets is None:
                return
            try:
                with self.connection:
                    self.connection.execute(
                        """
                        INSERT INTO race_bookings (
                            race_date, slot_start, race_name, category, drivers, race_minutes, race_format, race_laps,
                            grand_prix_sets, preparation
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(race_date, slot_start) DO UPDATE SET
                            race_name = excluded.race_name,
                            category = excluded.category,
                            drivers = excluded.drivers,
                            race_minutes = excluded.race_minutes,
                            race_format = excluded.race_format,
                            race_laps = excluded.race_laps,
                            grand_prix_sets = excluded.grand_prix_sets,
                            preparation = excluded.preparation
                        """,
                        (*slot_key, *values, minutes, race_format.get(), laps, json.dumps(sets), json.dumps(preparation())),
                    )
                    self.connection.execute(
                        "DELETE FROM booking_driver_profiles WHERE race_date=? AND slot_start=?", slot_key
                    )
                    self.connection.executemany(
                        "INSERT INTO booking_driver_profiles (race_date, slot_start, code) VALUES (?, ?, ?)",
                        [(*slot_key, code) for code in profiles],
                    )
            except sqlite3.Error as error:
                messagebox.showerror("Race Booking", str(error), parent=dialog)
                return
            dialog.destroy()
            self.render_slots()
            if load:
                apply_race(values[0], minutes, laps, values[2], sets, self)

        def remove():
            if not messagebox.askyesno("Race Booking", "Delete this booking?", parent=dialog):
                return
            try:
                with self.connection:
                    self.connection.execute(
                        "DELETE FROM race_bookings WHERE race_date = ? AND slot_start = ?", slot_key
                    )
                    self.connection.execute(
                        "DELETE FROM booking_driver_profiles WHERE race_date = ? AND slot_start = ?", slot_key
                    )
                    self.connection.execute("DELETE FROM booking_results WHERE race_date=? AND slot_start=?", slot_key)
                    self.connection.execute("""UPDATE customer_booking_requests SET status='Cancelled'
                        WHERE race_date=? AND slot_start=? AND status='Confirmed'""", slot_key)
            except sqlite3.Error as error:
                messagebox.showerror("Race Booking", str(error), parent=dialog)
                return
            dialog.destroy()
            self.render_slots()

        def apply_duration():
            if mode.get() != timed:
                return
            minutes = read_duration()
            if minutes is not None:
                self.timing_minutes.set(minutes)
                dialog.destroy()

        def apply_race(name, minutes, laps, drivers, sets, parent):
            selected = plans[package.current()] if package.current() >= 0 else initial
            try:
                self.race_control.load(name, race_format.get(), minutes, laps, drivers, profiles, sets, preparation(),
                                       booking_key=" ".join(booking_key) if booking else None,
                                       timed_runs=selected.runs if not laps else 1, booking_ids=selected.booking_ids)
            except ValueError as error:
                messagebox.showerror("Race Control", str(error), parent=parent)
                return False
            return True

        def load_race():
            minutes = read_duration()
            if minutes is None:
                return
            laps = read_laps()
            if laps is None:
                return
            sets = read_sets(laps)
            if sets is None:
                return
            name = entries["race_name"].get().strip() or f"Session {slot:%H:%M}"
            if apply_race(name, minutes, laps, entries["drivers"].get().strip(), sets, dialog):
                dialog.destroy()

        buttons = ttk.Frame(fields)
        buttons.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Save", command=save).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="right", padx=4)
        if walk_in:
            ttk.Button(buttons, text="Save & Load", command=lambda: save(load=True)).pack(side="left")
        else:
            ttk.Button(buttons, text="Load Race", command=load_race).pack(side="left")
        use_duration = ttk.Button(buttons, text="Use Duration", command=apply_duration)
        show_finish_mode()
        if booking:
            ttk.Button(buttons, text="Delete", command=remove).pack(side="left", padx=4)
            ttk.Button(buttons, text="Results", command=lambda: self.show_booking_results(slot, booking, dialog)).pack(side="left")
            if self.fareharbor_contacts(booking_key):
                ttk.Button(buttons, text="FareHarbor Contacts", command=lambda: self.show_fareharbor_contacts(booking_key, dialog)).pack(side="left", padx=4)
        dialog.bind("<Return>", lambda event: save())
        dialog.bind("<Escape>", lambda event: dialog.destroy())
        dialog.grab_set()
        entries["race_name"].focus_set()
