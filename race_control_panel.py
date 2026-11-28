import tkinter as tk
from tkinter import messagebox, simpledialog, ttk
from ipaddress import IPv4Address
from pathlib import Path
from datetime import datetime, timedelta
from driver_profiles import RACE_LENGTHS, booking_profiles
import subprocess
import sqlite3
from secrets import token_urlsafe
from time import monotonic
import winreg

from pixel_timer_frame import race_display_frame, race_display_text
from race_control import SPEED_PRESETS
from race_control_server import ControlServer, find_lan_address
from race_planner import identified_booking_races
from race_timer_output import RaceTimerOutput

STAFF_CONTROL_PORT = 51935
BASE = "#121922"
SURFACE = "#202b39"
INK = "#f4f6fa"
MUTED = "#a9b5c5"
AMBER = "#ffcc53"
RED_TEXT = "#ff9c96"
SIGNAL_COLOURS = {"Green": "#33c477", "Yellow": "#ffcc42", "Red": "#fb5056"}


class RaceControlPanel(tk.Frame):
    def __init__(self, parent, control, connection, demo=False, display_state=None, group_action=None, group_catalog=None,
                 clock_catalog=None, timer_log=None, cycle_track_groups=None, change_display_cycle=None,
                 desktop_actions=(), individual_timers=None, change_timer_mode=None, duration_options=None,
                 booking_defaults=None):
        super().__init__(parent, background=BASE, padx=8, pady=6)
        self.control = control
        self.connection = connection
        self.demo = demo
        self.display_state = display_state
        self.group_action = group_action
        self.group_catalog = group_catalog
        self.clock_catalog = clock_catalog
        self.cycle_track_groups = cycle_track_groups
        self.change_display_cycle = change_display_cycle
        self.duration_options = duration_options if duration_options is not None else lambda: RACE_LENGTHS
        self.booking_defaults = booking_defaults
        self.next_group_refresh = 0.0
        self.timer_tests = {}
        self.timer_test_status = tk.StringVar(value="")
        self.live_timer_status = tk.StringVar(value="")
        self.live_timer_output = RaceTimerOutput(timer_log)
        with connection:
            connection.execute("CREATE TABLE IF NOT EXISTS hardware_outputs (role TEXT PRIMARY KEY, ipv4 TEXT NOT NULL)")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS phone_pairing (
                    id INTEGER PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL, token TEXT NOT NULL
                )"""
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(hardware_outputs)")}
            if "serial_port" not in columns:
                connection.execute("ALTER TABLE hardware_outputs ADD COLUMN serial_port TEXT NOT NULL DEFAULT ''")
            columns = {row[1] for row in connection.execute("PRAGMA table_info(phone_pairing)")}
            if "enabled" not in columns:
                connection.execute("ALTER TABLE phone_pairing ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1")
            if "helper_token" not in columns:
                connection.execute("ALTER TABLE phone_pairing ADD COLUMN helper_token TEXT NOT NULL DEFAULT ''")
        self.live_timer_port = self.read_live_timer_port()
        self.server = None
        self.has_saved_pairing = False
        self.pairing_status = tk.StringVar()
        self.next_booking_refresh = 0.0
        self.columnconfigure(0, weight=1)
        body = tk.Frame(self, bg=BASE)
        body.grid(row=0, column=0, sticky="ew")
        body.columnconfigure(1, weight=1)
        body.columnconfigure(2, weight=1)
        self.clock_block = tk.Frame(body, bg=SURFACE, padx=8, pady=5)
        self.clock_block.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self.session = tk.Label(self.clock_block, bg=SURFACE, fg=INK, font=("Segoe UI", 12, "bold"),
                                wraplength=225, justify="center")
        self.session.pack(fill="x")
        self.clock_text = tk.StringVar()
        self.clock_status = tk.StringVar()
        self.clock_phase = None
        self.clock_display = tk.Frame(self.clock_block, bg=SURFACE)
        self.clock_display.pack()
        self.clock_digits = tk.Frame(self.clock_display, bg=SURFACE)
        self.clock_digits.grid(row=0, column=0)
        self.lap_display = tk.Label(self.clock_display, textvariable=self.clock_text, fg=AMBER, bg=SURFACE,
                                    font=("Consolas", 24, "bold"), pady=10)
        self.lap_display.grid(row=0, column=0)
        self.digits = []
        for column, character in enumerate("000:00 "):
            self.clock_digits.grid_columnconfigure(column, minsize=36, uniform="clock")
            label = tk.Label(self.clock_digits, text=character, width=1, fg=AMBER, bg=SURFACE,
                             font=("Consolas", 22, "bold"), padx=4)
            label.grid(row=0, column=column)
            if character != "0":
                continue
            self.digits.append(label)
        tk.Label(self.clock_block, textvariable=self.clock_status, bg=SURFACE, fg=MUTED, wraplength=225,
                 font=("Segoe UI", 9)).pack(fill="x")
        self.edit_clock_button = self.control_button(self.clock_block, "Unlock Clock", self.edit_clock, colour=AMBER)
        self.edit_clock_button.pack(fill="x", pady=(4, 0))
        self.clock_edit_actions = tk.Frame(self.clock_block, bg=SURFACE)
        self.clock_preset = ttk.Combobox(self.clock_edit_actions, state="readonly", width=20)
        self.clock_preset.pack(fill="x", pady=3)
        self.clock_preset.bind("<<ComboboxSelected>>", self.apply_clock_preset)

        self.race_actions = tk.Frame(body, bg=SURFACE, padx=6, pady=5)
        self.race_actions.grid(row=0, column=1, sticky="nsew", padx=(0, 6))
        self.buttons = {}
        for row, commands in enumerate((
            (("start", "Start", AMBER), ("pause", "Stop", INK), ("finish", "Finish", INK)),
            (("hold", "Hold race · Red", RED_TEXT), ("reset", "Reset Clock", INK), ("next", "Next phase", AMBER)),
        )):
            for column, (command, label, colour) in enumerate(commands):
                self.race_actions.columnconfigure(column, weight=1, uniform="race")
                action = self.reset_clock if command == "reset" else (
                    self.next_race_step if command == "next" else lambda command=command: self.apply(command)
                )
                button = self.control_button(self.race_actions, label, action, colour=colour,
                                             wraplength=94, padding=10)
                button.grid(row=row, column=column, sticky="nsew", padx=3, pady=3)
                self.buttons[command] = button
        self.track = tk.Label(self.race_actions, bg=SURFACE, fg=MUTED, font=("Segoe UI", 9), wraplength=345)
        self.track.grid(row=2, column=0, columnspan=3, sticky="w", padx=3, pady=3)
        self.alternate_clock = tk.Label(self.race_actions, bg=SURFACE, fg=MUTED, font=("Segoe UI", 9))
        self.alternate_clock.grid(row=3, column=0, columnspan=3, sticky="w", padx=3)

        self.track_controls = tk.Frame(body, bg=SURFACE, padx=6, pady=5)
        self.track_controls.grid(row=0, column=2, sticky="nsew")
        signal_group = tk.Frame(self.track_controls, bg=SURFACE)
        signal_group.pack(side="left", anchor="n", padx=(0, 8))
        tk.Label(signal_group, text="Track signal", bg=SURFACE, fg=INK, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        signals = tk.Frame(signal_group, bg=SURFACE)
        signals.pack(anchor="w", pady=(6, 0))
        self.signal_lights = {}
        for name, colour in SIGNAL_COLOURS.items():
            light = tk.Canvas(signals, width=39, height=39, bg=SURFACE, highlightthickness=0, takefocus=True, cursor="hand2")
            light.pack(side="left", padx=(0, 4))
            circle = light.create_oval(4, 4, 35, 35, fill=colour, outline=colour, width=3)
            for event in ("<Button-1>", "<Return>", "<space>"):
                light.bind(event, lambda event, name=name: self.apply(name.lower()))
            self.signal_lights[name] = (light, circle)
        speed = tk.Frame(self.track_controls, bg=SURFACE)
        speed.pack(side="left", fill="both", expand=True)
        tk.Label(speed, text="Kart slowdown", bg=SURFACE, fg=INK, font=("Segoe UI", 11, "bold")).pack(anchor="w")
        self.kart_target = tk.StringVar()
        targets = self.control.snapshot()["kart_targets"]
        self.kart_target_picker = ttk.Combobox(speed, textvariable=self.kart_target, values=targets, width=12, state="readonly")
        self.kart_target_picker.pack(fill="x", pady=4)
        self.kart_target_picker.bind("<<ComboboxSelected>>", lambda event: self.apply("target:" + self.kart_target.get()))
        self.speed_buttons = {}
        for entries in (list(SPEED_PRESETS.items()), [("normal", "Normal"), ("stop-karts", "Stop")]):
            row = tk.Frame(speed, bg=SURFACE)
            row.pack(fill="x")
            for command, label in entries:
                colour = INK if command == "normal" else RED_TEXT if command == "stop-karts" else AMBER
                button = self.control_button(row, str(label), lambda command=command: self.apply(command),
                                             colour=colour, padding=4)
                button.pack(side="left", expand=True, fill="x", padx=(0, 2), pady=2)
                self.speed_buttons[command] = button
        pairing = ttk.Frame(self)
        pairing.grid(row=2, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(pairing, text="Pair Android", command=self.show_pairing).pack(side="left")
        self.disconnect_button = ttk.Button(pairing, text="Disconnect Phones", command=self.stop_pairing)
        self.disconnect_button.pack(side="left", padx=6)
        ttk.Button(pairing, text="Hardware Outputs", command=self.show_outputs).pack(side="left")
        desk = ttk.Frame(self)
        desk.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        for label, action in desktop_actions:
            ttk.Button(desk, text=label, command=action).pack(side="left", padx=(0, 5))
        self.set_laps_button = ttk.Button(desk, text="Set Laps", command=self.edit_set_laps)
        self.set_laps_button.pack(side="left", padx=(0, 5))
        if individual_timers is not None:
            ttk.Checkbutton(desk, text="Individual timers", variable=individual_timers,
                            command=change_timer_mode).pack(side="left", padx=(7, 0))
        tk.Label(pairing, textvariable=self.pairing_status, fg="#465467", background="#f0f0f0").pack(side="left", padx=9)
        tk.Label(pairing, textvariable=self.live_timer_status, fg="#465467", background="#f0f0f0").pack(side="right", padx=5)
        self.narrow_layout = None
        body.bind("<Configure>", self.arrange_controls)
        self.restore_pairing()
        self.refresh()
        self.after(200, self.refresh_companion)

    @staticmethod
    def control_button(parent, label, action, *, colour=INK, padding=6, wraplength=0):
        return tk.Button(
            parent, text=label, command=action, fg=colour, bg=BASE, activeforeground=colour,
            activebackground="#344258", disabledforeground="#788392", relief="flat", borderwidth=0,
            font=("Segoe UI", 12, "bold"), padx=5, pady=padding, wraplength=wraplength,
            highlightbackground=SURFACE, highlightcolor=AMBER, highlightthickness=1,
        )

    def arrange_controls(self, event):
        narrow = event.width < 900
        if narrow == self.narrow_layout:
            return
        self.narrow_layout = narrow
        self.track_controls.grid_configure(row=1 if narrow else 0, column=0 if narrow else 2,
                                           columnspan=3 if narrow else 1, pady=(5, 0) if narrow else 0)
        self.track_controls.master.columnconfigure(2, weight=0 if narrow else 1)

    def apply(self, command):
        try:
            self.control.snapshot(command)
            self.sync_live_timer()
        except ValueError as error:
            messagebox.showerror("Race Control", str(error), parent=self)

    def reset_clock(self):
        if messagebox.askyesno("Reset Clock", "Save the current results and reset this phase?", parent=self):
            self.apply("reset")

    def next_race_step(self):
        state = self.control.snapshot()
        self.apply("next-leg" if state["lap_target"] and not state["set_number"] else "next")

    def edit_set_laps(self):
        race = self.control.snapshot()
        if not race["set_number"] or race["status"] != "Ready":
            return
        phase = self.control.phase_key
        laps = simpledialog.askinteger(
            "Set Laps", f"{race['phase']} lap target (1–999)\nScheduled target is {race['scheduled_laps']} laps.",
            parent=self, initialvalue=race["scheduled_laps"], minvalue=1, maxvalue=999)
        if laps is not None:
            try:
                self.control.snapshot(command=f"set-laps:{laps}", expected_phase=phase)
            except ValueError as error:
                messagebox.showerror("Set Laps", str(error), parent=self)

    def edit_clock(self):
        race = self.control.snapshot()
        if race["lap_target"] or race["status"] not in ("Ready", "Running", "Paused", "Finished"):
            messagebox.showinfo("Edit Clock", "Select a timed phase to edit its allotted time.", parent=self)
            return
        self.clock_phase = None if self.clock_phase else self.control.phase_key
        if self.clock_phase:
            self.clock_preset.configure(values=tuple(f"{minutes} minutes" for minutes in self.duration_options()))
            self.clock_preset.set("Choose total duration")
        self.paint_clock(race, self.shown_state)

    def apply_clock_preset(self, event=None):
        if self.clock_preset.current() >= 0:
            self.apply_clock(int(self.clock_preset.get().split()[0]))

    def apply_clock(self, minutes):
        if self.clock_phase is None:
            return
        race = self.control.snapshot()
        try:
            command = "allotted" if race["status"] in ("Running", "Paused") else "clock"
            self.control.snapshot(command=f"{command}:{minutes * 60}", expected_phase=self.clock_phase,
                                  expected_statuses=(race["status"],))
        except ValueError as error:
            messagebox.showerror("Edit Clock", str(error), parent=self)
        else:
            self.clock_phase = None
            self.sync_live_timer(force=True)

    def paint_clock(self, race, display=None):
        timed = not race["lap_target"] and race["start_seconds"] is None
        if not timed or self.clock_phase != self.control.phase_key:
            self.clock_phase = None
        editing = self.clock_phase is not None
        reading = race if display is None else display
        display_text = race_display_text(reading)
        self.clock_text.set(display_text)
        self.edit_clock_button.configure(text="Lock Clock" if editing else "Unlock Clock",
                                         state="normal" if timed else "disabled")
        if not reading["lap_target"] and reading["start_seconds"] is None and not reading.get("group_code"):
            value = 0 if reading["status"] == "Finished" else min(59999, reading["seconds"])
            displayed = f"{value // 60:03}{value % 60:02}"
            for index, label in enumerate(self.digits):
                label.configure(text="" if reading.get("blank") or (index == 0 and value < 6000) else displayed[index])
            self.lap_display.grid_remove()
            self.clock_digits.grid()
        else:
            self.clock_digits.grid_remove()
            self.lap_display.grid()
        if editing:
            if not self.clock_edit_actions.winfo_manager():
                self.clock_edit_actions.pack(fill="x")
        else:
            self.clock_edit_actions.pack_forget()

    def refresh_companion(self):
        self.after(200, self.refresh_companion)
        if self.server and self.group_catalog:
            if monotonic() >= self.next_group_refresh:
                self.server.group_catalog = self.group_catalog()
                self.next_group_refresh = monotonic() + 1
            self.server.process_groups(self.group_action, self.group_catalog)
        if self.server and monotonic() >= self.next_booking_refresh:
            self.refresh_phone_bookings()

    def refresh(self):
        self.after(200, self.refresh)
        state = self.control.snapshot(include_standings=True)
        reading = self.shown_state if hasattr(self, "shown_state") else self.sync_live_timer(state)
        if state["set_number"]:
            label = "Final" if state["set_final"] else f"Set {state['set_number']} of {state['set_count']}"
            self.session.configure(text=f"{state['name']} · {label}")
        else:
            self.session.configure(text=f"{state['name']} · Leg {state['leg']}" if state["lap_target"] else state["name"])
        self.clock_status.set(f"Race clock · {state['status']}")
        alternate = reading["phase"] != state["phase"]
        label = f"Track clock · {reading['phase']}" if alternate else ""
        if state["manual_clock"] and (alternate or reading.get("timer_source")):
            label = f"{label}   Manual clock {race_display_text(state)}".strip()
        self.alternate_clock.configure(text=label)
        mode = state["speed_setting"]
        speed = SPEED_PRESETS.get(mode, "Stop" if mode == "stop-karts" else "Normal")
        signal = state["signal"] + (" (flashing)" if state["signal_blinking"] else "")
        self.kart_target.set(state["kart_target"])
        if tuple(self.kart_target_picker["values"]) != state["kart_targets"]:
            self.kart_target_picker.configure(values=state["kart_targets"])
        self.track.configure(text=f"{state['status']}  ·  Software signal {signal}  ·  {state['kart_target']}: {speed}")
        status = state["status"]
        for name, (light, circle) in self.signal_lights.items():
            light.itemconfigure(circle, outline="white" if state["signal"] == name else SIGNAL_COLOURS[name])
        for command, button in self.speed_buttons.items():
            button.configure(bg="#344258" if command == mode else BASE)
        if state["lap_target"] and status == "Ready" and state.get("auto_lap_roster"):
            self.clock_status.set("Grid forms at the coil")
        elif state["lap_target"] and status == "Ready" and not state["lap_karts"]:
            self.clock_status.set("Choose the lap race karts")
        elif status == "Ready":
            self.clock_status.set("Clock held" if state["clock_held"] else "Starts on first crossing")
        elif state["lap_target"]:
            self.clock_status.set(f"{state['lap_completed']}/{len(state['lap_karts'])} karts at zero")
        if alternate and not reading.get("track_idle") and self.clock_phase is None:
            self.clock_status.set(f"{reading['phase']} · {reading['status']}")
        has_time = bool(state["lap_karts"]) if state["lap_target"] else state["seconds"] > 0
        self.buttons["start"].configure(text="Resume" if status == "Paused" else "Start")
        self.buttons["pause"].configure(text=("Arm First Pass" if state["clock_held"] else "Hold Clock")
                                        if status == "Ready" else "Stop")
        self.buttons["next"].configure(text=state["next_label"])
        self.set_laps_button.configure(state="normal" if state["set_number"] and status == "Ready" else "disabled")
        enabled = {
            "start": status in ("Ready", "Paused") and has_time,
            "pause": status == "Running" or (status == "Ready" and (has_time or not state["clock_held"])),
            "finish": status in ("Running", "Paused"),
            "hold": status in ("Running", "Paused"),
            "next": state["can_advance"],
        }
        for command, active in enabled.items():
            self.buttons[command].configure(state="normal" if active else "disabled")
        self.disconnect_button.state(["!disabled" if self.has_saved_pairing else "disabled"])

    def sync_live_timer(self, state=None, *, now=None, force=False):
        if state is None:
            state = self.control.snapshot(include_standings=True)
        reading = self.display_state(state, now=now) if self.display_state else state
        self.shown_state = reading
        self.paint_clock(state, reading)
        if self.server and self.clock_catalog:
            self.server.clock_catalog = self.clock_catalog()
        self.poll_timer_tests()
        if not self.demo:
            if self.live_timer_port in self.timer_tests and not reading.get("track_idle"):
                self.stop_timer_test(self.live_timer_port)
                self.timer_test_status.set(f"Live timing resumed on {self.live_timer_port}.")
            if self.live_timer_port in self.timer_tests:
                self.live_timer_status.set(f"Manual timer test on {self.live_timer_port}")
            else:
                self.live_timer_status.set(self.live_timer_output.update(self.live_timer_port, reading, force=force))
        return reading

    def refresh_phone_bookings(self):
        now = datetime.now()
        dates = (now.date().isoformat(), (now + timedelta(days=1)).date().isoformat())
        earliest = max(now.replace(hour=0, minute=0), now - timedelta(hours=2))
        rows = self.connection.execute(
            """
            SELECT *
            FROM race_bookings WHERE race_date IN (?, ?)
              AND (race_date > ? OR slot_start >= ?)
            ORDER BY race_date, slot_start LIMIT 12
            """,
            (*dates, dates[0], earliest.strftime("%H:%M")),
        ).fetchall()
        bookings = []
        defaults = self.booking_defaults()
        for row in rows:
            slot = row["race_date"], row["slot_start"]
            start = " ".join(slot)
            details = self.connection.execute("""
                SELECT booking_id, tickets, drivers FROM fareharbor_booking_ids WHERE race_date=? AND slot_start=? ORDER BY booking_id
                """, slot).fetchall()
            profiles = booking_profiles(self.connection, *slot)
            drivers = row["drivers"] or ", ".join(dict.fromkeys(
                name for _, _, roster in details for name in roster.split(", ") if name))
            plans = identified_booking_races(row, [(identity, tickets) for identity, tickets, _ in details], defaults)
            for plan in plans:
                selection = f"{start} · {plan.clock_label}"
                if len(plans) == 1:
                    # Keep the existing command key for a single race option.
                    selection = start
                bookings.append((selection, start, plan.runs, plan.booking_ids, row["race_name"], plan.format, plan.minutes, plan.laps,
                                 drivers, profiles, plan.sets, plan.preparation, plan.clock_label))
        self.control.configure_bookings(bookings)
        self.next_booking_refresh = monotonic() + 2

    def read_live_timer_port(self):
        ports = dict(self.connection.execute("SELECT role, serial_port FROM hardware_outputs"))
        timer = ports.get("timer", "")
        return "" if timer in (ports.get("lights"), ports.get("visors")) else timer

    def show_outputs(self):
        dialog = tk.Toplevel(self)
        dialog.title("Hardware Outputs")
        dialog.transient(self.winfo_toplevel())
        panel = ttk.Frame(dialog, padding=12)
        panel.pack(fill="both", expand=True)
        configured = {row[0]: tuple(row[1:]) for row in self.connection.execute(
            "SELECT role, ipv4, serial_port FROM hardware_outputs"
        )}
        ports = self.connected_serial_ports()
        ttk.Label(panel, text="Detected serial ports: " + (", ".join(ports) or "None")).grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        ttk.Label(panel, text="Hardware assignments").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Label(panel, text="Serial port").grid(row=1, column=1, sticky="w")
        ttk.Label(panel, text="Wi-Fi address").grid(row=1, column=2, sticky="w")
        fields = {}
        for row, (role, label) in enumerate((
            ("lights", "Lights · TCP 24"),
            ("timer", "Timer / lap display"),
            ("visors", "Shutdown / visors · TCP 23"),
        ), start=2):
            ip, port = configured.get(role, ("", ""))
            ip_field, serial_field = tk.StringVar(value=ip), tk.StringVar(value=port)
            fields[role] = (ip_field, serial_field)
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            ttk.Combobox(panel, textvariable=serial_field, values=("", *ports), state="readonly", width=8).grid(
                row=row, column=1, padx=(0, 8)
            )
            if role != "timer":
                ttk.Entry(panel, textvariable=ip_field, width=18).grid(row=row, column=2)

        def save():
            try:
                rows = []
                for role, (ip_field, serial_field) in fields.items():
                    value = ip_field.get().strip()
                    rows.append((role, str(IPv4Address(value)) if value else "", serial_field.get()))
                with self.connection:
                    self.connection.executemany(
                        """INSERT INTO hardware_outputs (role, ipv4, serial_port) VALUES (?, ?, ?)
                           ON CONFLICT(role) DO UPDATE SET ipv4=excluded.ipv4, serial_port=excluded.serial_port""", rows,
                    )
            except ValueError:
                messagebox.showerror("Hardware Outputs", "Enter valid IPv4 addresses or leave the fields blank.", parent=dialog)
                return
            self.live_timer_port = self.read_live_timer_port()
            dialog.destroy()

        def preview():
            packet = race_display_frame(self.shown_state)
            messagebox.showinfo("Timer Frame Preview", packet.hex(" ").upper(), parent=dialog)

        tests = {"COM3": 342, "COM4": 451}

        def start_tests(selected):
            connected = self.connected_serial_ports()
            reserved = {
                port for role in ("lights", "visors")
                for port in (fields[role][1].get(), configured.get(role, ("", ""))[1])
            }
            if any(port not in connected or port in reserved for port in selected):
                messagebox.showerror(
                    "Timer Display", "Select a connected test port with no lights or shutdown assignment.", parent=dialog
                )
                return
            for port in selected:
                try:
                    self.start_timer_test(port, tests[port])
                except OSError as error:
                    messagebox.showerror("Timer Display", str(error), parent=dialog)
                    return
            self.timer_test_status.set("Countdown running on " + ", ".join(self.timer_tests))

        ttk.Button(panel, text="Preview Timer Frame", command=preview).grid(row=5, column=0, sticky="w", pady=(8, 0))
        ttk.Button(panel, text="Resend Live Clock", command=lambda: self.sync_live_timer(force=True)).grid(
            row=5, column=1, pady=(8, 0))
        ttk.Button(panel, text="Save", command=save).grid(row=5, column=2, sticky="e", pady=(8, 0))
        test_panel = ttk.LabelFrame(panel, text="Manual timer countdown tests", padding=8)
        test_panel.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        for port, seconds in tests.items():
            minutes, remainder = divmod(seconds, 60)
            button = ttk.Button(test_panel, text=f"{port} · {minutes:02}:{remainder:02}",
                                command=lambda port=port: start_tests((port,)))
            button.pack(side="left", padx=(0, 6))
            if self.demo or port not in ports:
                button.state(["disabled"])
        both = ttk.Button(test_panel, text="Start Both", command=lambda: start_tests(tuple(tests)))
        both.pack(side="left", padx=(0, 6))
        if self.demo or not tests.keys() <= set(ports):
            both.state(["disabled"])
        ttk.Button(test_panel, text="Stop Tests", command=self.stop_timer_tests).pack(side="left")
        ttk.Label(panel, textvariable=self.timer_test_status, wraplength=420).grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(6, 0)
        )
        if self.cycle_track_groups is not None:
            ttk.Checkbutton(panel, text="Cycle group clocks on the track timer",
                            variable=self.cycle_track_groups, command=self.change_display_cycle).grid(
                row=8, column=0, columnspan=3, sticky="w", pady=(6, 0))
        dialog.grab_set()

    def start_timer_test(self, port, seconds):
        self.poll_timer_tests()
        if port == self.live_timer_port and not self.shown_state.get("track_idle"):
            raise OSError("The track timer is following a live session.")
        if port in self.timer_tests:
            return
        if port == self.live_timer_output.port:
            self.live_timer_output.stop()
        script = Path(__file__).with_name("send_timer_frame.ps1")
        self.timer_tests[port] = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(script), "-Port", port, "-CountdownSeconds", str(seconds)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def poll_timer_tests(self):
        messages = []
        for port, process in list(self.timer_tests.items()):
            result = process.poll()
            if result is not None:
                _, error = process.communicate()
                detail = error.strip().splitlines()[0] if error.strip() else f"Windows error {result}"
                messages.append(f"{port}: {detail}" if result else f"{port} reached 00:00.")
                del self.timer_tests[port]
        if messages:
            self.timer_test_status.set(" ".join(messages))

    def stop_timer_tests(self):
        for port in tuple(self.timer_tests):
            self.stop_timer_test(port)
        self.timer_test_status.set("Countdown tests stopped.")

    def stop_timer_test(self, port):
        process = self.timer_tests.pop(port)
        if process.poll() is None:
            process.terminate()
        process.stderr.close()

    @staticmethod
    def connected_serial_ports():
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                return tuple(sorted({winreg.EnumValue(key, index)[1] for index in range(winreg.QueryInfoKey(key)[1])}))
        except OSError:
            return ()

    def show_pairing(self):
        try:
            import qrcode
        except ImportError:
            messagebox.showerror("Pair Android", "Install qrcode using requirements.txt and try again.", parent=self)
            return
        if self.server is None:
            saved = self.connection.execute("SELECT host,port,token,helper_token FROM phone_pairing WHERE id=1").fetchone()
            host = simpledialog.askstring(
                "Pair Android", "Timing PC IPv4 address on the private track Wi-Fi",
                initialvalue=(saved[0] if saved else find_lan_address()), parent=self,
            )
            if not host:
                return
            try:
                self.refresh_phone_bookings()
                port, token, helper_token = tuple(saved[1:]) if saved else (STAFF_CONTROL_PORT, None, None)
                self.server = ControlServer(host.strip(), self.control, port=port, token=token,
                                            helper_token=helper_token or None)
                host, port = self.server.server_address
                with self.connection:
                    self.connection.execute(
                        """INSERT INTO phone_pairing (id,host,port,token,enabled,helper_token) VALUES (1,?,?,?,1,?)
                           ON CONFLICT(id) DO UPDATE SET host=excluded.host,port=excluded.port,
                               token=excluded.token,enabled=1,helper_token=excluded.helper_token""",
                        (host, port, self.server.token, self.server.helper_token),
                    )
                self.has_saved_pairing = True
                self.pairing_status.set(f"Phone pairing available at {host}:{port}")
            except (OSError, ValueError, sqlite3.Error) as error:
                self.stop_pairing(forget=False)
                messagebox.showerror("Pair Android", str(error), parent=self)
                return

        dialog = tk.Toplevel(self)
        dialog.title("Pair Android Race Control")
        dialog.transient(self.winfo_toplevel())
        ttk.Label(dialog, text="Connect the phone to the timing PC’s local network, then scan.", padding=12).pack()
        host, port = self.server.server_address
        ttk.Label(dialog, text=f"Timing PC  {host}:{port}").pack(pady=(0, 6))
        role = ttk.Combobox(dialog, values=("Track helper", "Race control"), state="readonly")
        role.pack(pady=(0, 6))
        role.current(0)
        route = ttk.Combobox(dialog, values=("Track network", "USB test"), state="readonly")
        route.pack(pady=(0, 6))
        route.current(0)
        legacy = tk.BooleanVar(value=False)
        ttk.Checkbutton(dialog, text="Legacy Android QR", variable=legacy,
                        command=lambda: render_code()).pack(pady=(0, 6))
        scale = 6
        canvas = tk.Canvas(dialog, highlightthickness=0, background="white")
        canvas.pack(padx=12, pady=(0, 12))

        def pairing_link():
            return self.server.role_pairing_code("helper" if role.current() == 0 else "operator",
                                                 "lan" if route.current() == 0 else "usb", legacy=legacy.get())

        def render_code(event=None):
            code = qrcode.QRCode(border=4)
            code.add_data(pairing_link())
            matrix = code.get_matrix()
            size = len(matrix) * scale
            canvas.configure(width=size, height=size)
            canvas.delete("all")
            for y, row in enumerate(matrix):
                for x, dark in enumerate(row):
                    if dark:
                        canvas.create_rectangle(x * scale, y * scale, (x + 1) * scale, (y + 1) * scale,
                                                fill="black", width=0)

        role.bind("<<ComboboxSelected>>", render_code)
        route.bind("<<ComboboxSelected>>", render_code)
        render_code()
        def copy_key():
            key = self.server.helper_token if role.current() == 0 else self.server.token
            dialog.clipboard_clear()
            dialog.clipboard_append(key)

        ttk.Button(dialog, text="Copy Pairing Key", command=copy_key).pack(pady=(0, 6))
        def copy_link():
            dialog.clipboard_clear()
            dialog.clipboard_append(pairing_link())

        ttk.Button(dialog, text="Copy Pairing Link", command=copy_link).pack(pady=(0, 6))
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(pady=(0, 12))
        dialog.grab_set()

    def restore_pairing(self):
        saved = self.connection.execute(
            "SELECT host,port,token,helper_token FROM phone_pairing WHERE id=1 AND enabled=1").fetchone()
        if not saved:
            return
        self.has_saved_pairing = True
        host, port, token, helper_token = saved
        try:
            self.server = ControlServer(host, self.control, port=port, token=token, helper_token=helper_token or None)
            if not helper_token:
                with self.connection:
                    self.connection.execute("UPDATE phone_pairing SET helper_token=? WHERE id=1", (self.server.helper_token,))
        except (OSError, ValueError, sqlite3.Error):
            self.stop_pairing(forget=False)
            self.pairing_status.set(f"Saved phone connection {host}:{port} is unavailable. Check the network or pair again.")
        else:
            self.pairing_status.set(f"Phone pairing available at {host}:{port}")

    def stop_pairing(self, forget=True):
        if self.server:
            self.server.close()
            self.server = None
        if forget:
            with self.connection:
                self.connection.execute("UPDATE phone_pairing SET token=?, helper_token=?, enabled=0 WHERE id=1",
                                        (token_urlsafe(32), token_urlsafe(32)))
            self.has_saved_pairing = False
            self.pairing_status.set("")
