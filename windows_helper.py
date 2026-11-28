import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
from select import select
from socket import create_connection
from socketserver import BaseRequestHandler, ThreadingTCPServer
import sqlite3
from time import monotonic
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from race_control import RACE_FORMATS, grand_prix_plan, lap_set_plan
from race_planner import grand_prix_preset_labels
from driver_profiles import RACE_LENGTHS
from race_control_server import is_lan_address
from pairing_codes import read_pairing_code


PORT = 51935


def saved_helper(data_dir):
    database = data_dir / "timing_porirua_hits.sqlite3"
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("SELECT host,port,helper_token FROM phone_pairing WHERE id=1 AND enabled=1").fetchone()
    if not row or not row[2]:
        raise ValueError("Open Pair Android on the timing PC to enable helper pairing.")
    return row


def request(endpoint, command=None):
    host, port, key = endpoint
    with closing(HTTPConnection(host, port, timeout=2)) as connection:
        headers = {"Authorization": f"Bearer {key}"}
        if command is not None:
            headers["Content-Type"] = "application/json"
        connection.request("GET" if command is None else "POST", "/state" if command is None else "/control",
                           body=None if command is None else json.dumps(command), headers=headers)
        response = connection.getresponse()
        state = json.loads(response.read(131073))
        if response.status != 200:
            raise ValueError(state.get("error", "The timing host rejected the request."))
        if state.get("role") != "helper":
            raise ValueError("Use the Track helper pairing key.")
        return state


class UsbBridge(ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, host, port):
        if not is_lan_address(host):
            raise ValueError("USB forwarding requires the saved timing PC address.")
        self.destination = (host, port)
        super().__init__(("127.0.0.1", port), UsbForwarder)


class UsbForwarder(BaseRequestHandler):
    def handle(self):
        try:
            with create_connection(self.server.destination, timeout=2) as upstream:
                self.request.settimeout(2)
                sockets = (self.request, upstream)
                while readable := select(sockets, (), (), 5)[0]:
                    for source in readable:
                        data = source.recv(16384)
                        if not data:
                            return
                        (upstream if source is self.request else self.request).sendall(data)
        except OSError:
            pass


def remaining_text(clock, captured, now):
    if clock["mode"] == "laps":
        if clock.get("lap_max") is not None:
            return f"{clock['lap_max']} laps"
        return f"{clock['count']} laps done" if clock.get("count_up") else f"{clock['count']} laps left"
    elapsed = max(0, round((now - captured) * 1000)) if clock.get("advancing") else 0
    seconds = (max(0, clock["remaining_ms"] - elapsed) + 999) // 1000
    return f"{seconds // 60:02}:{seconds % 60:02}"


class WindowsHelper:
    def __init__(self, root, data_dir):
        self.root = root
        self.data_dir = data_dir
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.endpoint = self.pending = self.state = None
        self.pending_endpoint = None
        self.command_pending = False
        self.captured = self.next_poll = 0.0
        self.timers = {}
        self.drop_groups, self.live_karts = {}, {}
        self.drag_source = None
        self.duration_targets = {}
        root.title("Indoor Raceway · Track Helper")
        root.geometry("840x620")
        root.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Indoor Raceway · Track Helper", font=("Segoe UI", 18, "bold")).pack(anchor="w")
        self.status = tk.StringVar(value="Enter the timing host IP and helper pairing key.")
        ttk.Label(frame, textvariable=self.status).pack(anchor="w", pady=(4, 8))

        connect = ttk.Frame(frame)
        connect.pack(fill="x")
        self.host = tk.StringVar()
        self.key = tk.StringVar()
        ttk.Entry(connect, textvariable=self.host, width=23).pack(side="left", padx=(0, 5))
        ttk.Entry(connect, textvariable=self.key, width=21, show="*").pack(side="left", padx=5)
        ttk.Button(connect, text="Connect by IP", command=self.connect_ip).pack(side="left", padx=5)
        ttk.Button(connect, text="Connect to This PC", command=self.connect_local).pack(side="left", padx=5)
        self.heading = tk.StringVar(value="Waiting for live timing")
        self.clock = tk.StringVar(value="--:--")
        ttk.Label(frame, textvariable=self.heading, font=("Segoe UI", 12, "bold")).pack(pady=(10, 0))
        ttk.Label(frame, textvariable=self.clock, font=("Consolas", 32, "bold")).pack()

        self.actions = {}
        for options in ((("Start", "start"), ("Stop", "pause"), ("Finish", "finish"), ("Next", "next"), ("Set Up Race", "setup"),
                         ("Kart Swap", "kart-swap"), ("Add Kart", "add-kart")),
                        (("Green", "green"), ("Yellow", "yellow"), ("Red", "red"), ("Slow", "slow"), ("Normal", "normal"))):
            row = ttk.Frame(frame)
            row.pack(fill="x", pady=(0, 5))
            for label, name in options:
                if name == "setup":
                    callback = self.setup
                elif name in ("kart-swap", "add-kart"):
                    callback = lambda swap=name == "kart-swap": self.edit_group_karts(swap)
                else:
                    callback = lambda action=name: self.send(action)
                button = ttk.Button(row, text=label, command=callback, state="disabled")
                button.pack(side="left", fill="x", expand=True, padx=2, ipady=5)
                self.actions[name] = button
        columns = (("Set Laps", 85), ("Total Laps", 85), ("Remaining", 110), ("Status", 180), ("Clock", 85))
        self.tree = ttk.Treeview(frame, columns=tuple(name for name, _ in columns),
                                 show="tree headings", selectmode="none")
        self.tree.heading("#0", text="Group / Kart")
        self.tree.column("#0", width=240, anchor="w")
        for name, width in columns:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor="w" if name == "Status" else "center")
        self.tree.tag_configure("set-complete", foreground="#17665e")
        self.tree.bind("<ButtonPress-1>", self.start_live_drag)
        self.tree.bind("<B1-Motion>", self.preview_live_drag)
        self.tree.bind("<ButtonRelease-1>", self.drop_live_drag)
        self.tree.bind("<Button-3>", self.live_row_options)
        self.tree.pack(fill="both", expand=True, pady=(5, 0))
        self.connect_local()
        self.refresh()

    def close(self):
        self.pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()

    def connect_local(self):
        try:
            host, port, key = saved_helper(self.data_dir)
        except (sqlite3.Error, ValueError) as error:
            self.status.set(str(error))
            return
        self.host.set(f"{host}:{port}")
        self.key.set(key)
        self.connect_ip()

    def connect_ip(self):
        try:
            address = self.host.get().strip()
            if address.startswith("porirua://"):
                host, port, key, role, via = read_pairing_code(address)
                if role == "operator" or via != "lan":
                    raise ValueError()
                self.host.set(f"{host}:{port}")
                self.key.set(key)
            else:
                host, separator, port = address.partition(":")
                host = str(IPv4Address(host))
                port = int(port) if separator else PORT
                key = self.key.get().strip()
            if not is_lan_address(host) or not 1 <= port <= 65535 or not re.fullmatch(r"[A-Za-z0-9_-]{43}", key):
                raise ValueError()
        except ValueError:
            self.status.set("Enter the timing PC’s private IPv4 address and Track helper pairing key.")
            return
        self.endpoint = (host, port, key)
        self.state = None
        self.next_poll = 0
        self.status.set(f"Connecting to {host}:{port}…")

    def send(self, action, **extra):
        if self.state is not None and not self.command_pending:
            self.pending = self.pool.submit(request, self.endpoint,
                                            {"command": action, "phase_key": self.state["phase_key"], **extra})
            self.pending_endpoint = self.endpoint
            self.command_pending = True

    def edit_row_time(self, event):
        row = self.tree.identify_row(event.y)
        selected = self.duration_targets.get(row)
        if self.tree.identify_column(event.x) != "#5" or selected is None or self.command_pending:
            return
        label, target = selected
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Edit Time · {label}")
        dialog.transient(self.root)
        form = ttk.Frame(dialog, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Total race time").pack(anchor="center")
        seconds = target["seconds"]
        value = tk.StringVar()
        buttons = ttk.Frame(form)
        buttons.pack(pady=8)

        def change(delta):
            nonlocal seconds
            seconds = max(1, min(59_999, seconds + delta))
            value.set(f"{seconds // 60:02d}:{seconds % 60:02d}")

        def save():
            if seconds != target["seconds"]:
                self.send("set-live-duration", kind=target["kind"], timer_id=target["id"],
                          expected_duration=target["seconds"], duration=seconds)
            dialog.destroy()

        ttk.Button(buttons, text="−1 min", command=lambda: change(-60)).pack(side="left", ipady=7)
        ttk.Label(buttons, textvariable=value, font=("Consolas", 24), width=7, anchor="center").pack(side="left", padx=8)
        ttk.Button(buttons, text="+1 min", command=lambda: change(60)).pack(side="left", ipady=7)
        presets = ttk.Frame(form)
        presets.pack(pady=(0, 8))
        for index, minutes in enumerate((self.state or {}).get("grouping", {}).get("duration_options", RACE_LENGTHS)):
            ttk.Button(presets, text=f"{minutes} min", command=lambda amount=minutes: change(amount * 60 - seconds)).grid(
                row=index // 4, column=index % 4, padx=2, pady=2)
        ttk.Button(form, text="Set Time", command=save).pack(anchor="e")
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        change(0)
        dialog.grab_set()

    def start_live_drag(self, event):
        row = self.tree.identify_row(event.y)
        self.drag_source = (row, event.x, event.y) if row in self.live_karts and not self.command_pending else None

    def preview_live_drag(self, event):
        if self.drag_source:
            self.tree.configure(cursor="hand2")

    def drop_live_drag(self, event):
        source, self.drag_source = self.drag_source, None
        self.tree.configure(cursor="")
        if not source or abs(source[1] - event.x) + abs(source[2] - event.y) < 8:
            self.edit_row_time(event)
            return
        row = self.tree.identify_row(event.y)
        if row == source[0] or self.command_pending:
            return
        key, source_group = self.live_karts[source[0]]
        target = self.live_karts.get(row)
        if target:
            target_key, group = target
            menu = tk.Menu(self.tree, tearoff=False)
            menu.add_command(label="Add to Group", command=lambda: self.send("live-drop", key=key, group=group, target=target_key))
            if group not in ("individual", source_group):
                menu.add_command(label="Swap", command=lambda: self.send("live-drop", key=key, group=group, target=target_key, swap=True))
            self.show_live_menu(menu, event)
        elif row in self.drop_groups:
            self.send("live-drop", key=key, group=self.drop_groups[row])
        return "break"

    def live_row_options(self, event):
        row = self.tree.identify_row(event.y)
        menu = tk.Menu(self.tree, tearoff=False)
        if row in self.live_karts:
            key, _ = self.live_karts[row]
            label = self.tree.item(row, "text")
            menu.add_command(label="Move to Individual Karts", command=lambda: self.send("live-drop", key=key, group="individual"))
            menu.add_command(label="Finish Kart", command=lambda: self.send("finish-live-kart", key=key)
                             if messagebox.askyesno("Finish Kart", f"Finish the current run for {label}?", parent=self.root) else None)
        else:
            group = self.drop_groups.get(row, "")
            settings = next((item for item in (self.state or {}).get("grouping", {}).get("groups", ())
                             if group and item.get("roster_id") == group), None)
            if settings and settings.get("supports_rules"):
                menu.add_command(label="Race Settings", command=lambda: self.edit_live_group_rules(settings))
                if settings.get("can_next_set"):
                    menu.add_command(label="Next Set", command=lambda: self.send_live_group_rules(settings, "next-group-set"))
            if settings and settings.get("lap_plan") and not settings.get("shared_rules"):
                menu.add_command(label="Recompute Current Set", command=lambda: self.send("recompute-live-set", group=group)
                                 if messagebox.askyesno("Recompute Current Set", "Rebuild this set from its recorded crossings?",
                                                        parent=self.root) else None)
        if menu.index("end") is not None:
            self.show_live_menu(menu, event)

    def send_live_group_rules(self, settings, action, **fields):
        self.send(action, group_id=settings["id"], expected_plan=settings.get("lap_plan", []),
                  expected_set=settings.get("lap_set", 0), **fields)

    def edit_live_group_rules(self, settings):
        prompt = "Enter lap targets by set, separated by commas."
        if not settings.get("shared_rules"):
            prompt += "\nLeave blank for Time Mode."
        plan = simpledialog.askstring("Race Settings", prompt, parent=self.root,
                                      initialvalue=", ".join(map(str, settings.get("lap_plan", ()))))
        if plan is None:
            return
        try:
            laps = [int(value.strip()) for value in plan.split(",")] if plan.strip() else []
            if any(not 1 <= value <= 999 for value in laps) or (settings.get("shared_rules") and not laps):
                raise ValueError()
        except ValueError:
            messagebox.showerror("Race Settings", "Enter 1 to 999 laps per set.", parent=self.root)
            return
        self.send_live_group_rules(settings, "edit-group-rules", lap_plan=laps)

    @staticmethod
    def show_live_menu(menu, event):
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def edit_group_karts(self, swap):
        grouping = self.state.get("grouping", {}) if self.state else {}
        groups = [group for group in grouping.get("groups", ()) if group.get("roster_id")]
        karts = grouping.get("kart_swap_options", ())
        if not groups or not karts:
            return
        window = tk.Toplevel(self.root)
        title = "Kart Swap" if swap else "Add Kart"
        window.title(title)
        form = ttk.Frame(window, padding=12)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Group").pack(anchor="w")
        group_picker = ttk.Combobox(form, values=[group["name"] for group in groups], state="readonly", width=35)
        group_picker.pack(fill="x", pady=(2, 6))
        if swap:
            ttk.Label(form, text="Replace kart").pack(anchor="w")
            outgoing = ttk.Combobox(form, state="readonly", width=35)
            outgoing.pack(fill="x", pady=(2, 6))
        ttk.Label(form, text="Kart to put in the group").pack(anchor="w")
        incoming = ttk.Combobox(form, state="readonly", width=35)
        incoming.pack(fill="x", pady=(2, 6))
        available = []
        roster = []

        def refresh(event=None):
            roster[:] = groups[group_picker.current()].get("roster", ())
            members = {kart["id"] for kart in roster}
            available[:] = [kart for kart in karts if kart["id"] not in members]
            if swap:
                outgoing.configure(values=[kart["label"] for kart in roster])
                outgoing.current(0) if roster else outgoing.set("")
            incoming.configure(values=[kart["label"] + (" (on track)" if kart["on_track"] else "") for kart in available])
            incoming.set("")

        def save():
            choice = incoming.current()
            if choice < 0 or (swap and outgoing.current() < 0):
                return
            self.send("change-group-kart", group_id=groups[group_picker.current()]["roster_id"],
                      incoming=available[choice]["id"], outgoing=roster[outgoing.current()]["id"] if swap else None)
            window.destroy()

        group_picker.bind("<<ComboboxSelected>>", refresh)
        group_picker.current(0)
        refresh()
        ttk.Button(form, text=title, command=save).pack(anchor="e")

    def setup(self):
        window = tk.Toplevel(self.root)
        window.title("Set Up Race")
        form = ttk.Frame(window, padding=12)
        form.pack()
        default = self.state.get("grouping", {}).get("minutes", 15)
        name, kind, rule, value = (tk.StringVar(value=initial) for initial in ("", "Standard", "Time", str(default)))
        grouping = self.state.get("grouping", {})
        defaults = grouping.get("setup_defaults", {})
        durations = tuple(grouping.get("duration_options", RACE_LENGTHS))
        selectors = {}
        for label, field, choices in (("Race name", name, ()), ("Format", kind, tuple(RACE_FORMATS)),
                                      ("Rule", rule, ("Time", "Laps")), ("Minutes or laps", value, ())):
            ttk.Label(form, text=label).pack(anchor="w")
            if choices:
                control = ttk.Combobox(form, textvariable=field, values=choices, state="readonly")
                control.pack(fill="x")
                selectors[label] = control
            elif field is value:
                limit = ttk.Combobox(form, textvariable=field, values=durations, state="readonly")
                limit.pack(fill="x")
            else:
                ttk.Entry(form, textvariable=field).pack(fill="x")
        set_fields = ttk.Frame(form)
        count, overrides, final = (tk.StringVar() for _ in range(3))
        gp_plans = defaults.get("grand_prix_presets", [defaults.get("grand_prix", (10, 10, 10, 15))])
        enduro = defaults.get("enduro", {})
        preset = ttk.Combobox(set_fields, state="readonly", values=grand_prix_preset_labels(gp_plans))
        preset.grid(row=3, column=0, columnspan=2, sticky="ew")
        final_widgets = []
        for row, (label, field) in enumerate((("Number of sets", count), ("Lap targets by set", overrides),
                                              ("Grand Prix final laps", final))):
            caption = ttk.Label(set_fields, text=label)
            caption.grid(row=row, column=0, sticky="w")
            entry = ttk.Entry(set_fields, textvariable=field)
            entry.grid(row=row, column=1, sticky="ew")
            if field is final:
                final_widgets.extend((caption, entry))

        def load_plan(plan, gp):
            regular = plan[:-1] if gp else plan
            value.set(str(regular[0]))
            count.set(str(len(regular)))
            overrides.set(", ".join(map(str, regular)) if len(set(regular)) > 1 else "")
            final.set(str(plan[-1]) if gp else "")

        def refresh(event=None):
            gp = kind.get() == "Grand Prix"
            endurance = kind.get() == "Enduro"
            lap_only = gp or kind.get() == "Competition"
            if event is not None and event.widget is selectors["Format"]:
                rule.set("Laps" if lap_only or (endurance and enduro.get("lap")) else "Time")
            selectors["Rule"].configure(state="disabled" if lap_only else "readonly")
            timed = rule.get() == "Time" and not lap_only
            if timed:
                limit.configure(state="readonly", values=durations)
                value.set(str(enduro.get("minutes", default) if endurance else default))
                set_fields.pack_forget()
                return
            limit.configure(state="normal", values=())
            ordinary_plan = defaults.get("lap", (10,))
            plan = gp_plans[0] if gp else (enduro.get("lap") or ordinary_plan) if endurance else ordinary_plan
            load_plan(plan, gp)
            if gp:
                preset.current(0)
            for widget in (preset, *final_widgets):
                widget.grid() if gp else widget.grid_remove()
            set_fields.pack(fill="x", pady=(6, 0), before=load_button)

        def save():
            try:
                amount = int(value.get())
                if not name.get().strip() or not 1 <= amount <= 999:
                    raise ValueError()
            except ValueError:
                window.title("Enter a race name and 1–999 minutes or laps")
                return
            timed = rule.get() == "Time"
            try:
                sets = [] if timed else (grand_prix_plan(int(count.get()), amount, overrides.get(), int(final.get()))
                                          if kind.get() == "Grand Prix" else lap_set_plan(int(count.get()), amount, overrides.get()))
            except ValueError as error:
                self.status.set(str(error))
                return
            self.send("setup-race", name=name.get().strip(), format=kind.get(),
                      minutes=amount if timed else 0, laps=0 if timed else amount, lap_sets=sets)
            window.destroy()

        load_button = ttk.Button(form, text="Load Race", command=save)
        load_button.pack(fill="x", pady=(6, 0))
        for control in selectors.values():
            control.bind("<<ComboboxSelected>>", refresh)
        preset.bind("<<ComboboxSelected>>", lambda event: load_plan(gp_plans[preset.current()], True))

    def refresh(self):
        now = monotonic()
        if self.pending and self.pending.done():
            try:
                result = self.pending.result()
                if self.endpoint == self.pending_endpoint:
                    self.state = result
                    host, port, _ = self.endpoint
                    self.status.set(f"Connected to {host}:{port} as Track helper")
                    age = self.state.get("track_status", {}).get("sample_age_ms", 0)
                    self.captured = now - age / 1000
            except (OSError, ValueError) as error:
                if self.endpoint == self.pending_endpoint:
                    self.status.set(str(error))
                    self.state = None
            self.pending = None
            self.command_pending = False
            self.next_poll = now + 0.45
            self.render_rows()
        if self.endpoint and self.pending is None and now >= self.next_poll:
            self.pending = self.pool.submit(request, self.endpoint)
            self.pending_endpoint = self.endpoint
        for row, clock in self.timers.items():
            self.tree.set(row, "Remaining", remaining_text(clock, self.captured, now))
        state = self.state or {}
        track = state.get("track_status", {})
        if state:
            reading = track.get("display_timer")
            leader = reading.get("lap_leader", "") if reading else ""
            heading = f"{track.get('display_phase', state['phase'])} - Signal {state['signal']}"
            display = remaining_text(reading, self.captured, now) if reading else track.get("display_clock", "--:--")
            flash_step = track.get("flash_step_ms", 0)
            flash_elapsed = track.get("flash_elapsed_ms", 0) + round((now - self.captured) * 1000)
            if flash_step and flash_elapsed < track["flash_duration_ms"]:
                leader = track.get("flash_leader_kart", leader)
                value = f"{track['flash_leader_laps']} laps" if "flash_leader_laps" in track else track.get("flash_text", "00:00")
                display = "" if flash_elapsed // flash_step % 2 else value
            self.heading.set(f"{heading} - Leader: {leader}" if leader else heading)
            self.clock.set(display)
        else:
            self.heading.set("Waiting for live timing")
            self.clock.set("--:--")
        status = state.get("status")
        controls = {
            "start": status in ("Ready", "Paused"),
            "pause": status in ("Ready", "Running"),
            "finish": status in ("Running", "Paused"),
            "next": state.get("can_advance", False),
            **dict.fromkeys(("setup", "green", "yellow", "red", "slow", "normal"), bool(state)),
        }
        grouping = state.get("grouping", {})
        groups = [group for group in grouping.get("groups", ()) if group.get("roster_id")]
        options = grouping.get("kart_swap_options")
        controls["kart-swap"] = bool(options and any(group.get("roster") for group in groups))
        controls["add-kart"] = bool(options and groups)
        self.actions["start"].configure(text="Resume" if status == "Paused" else "Start")
        for command, enabled in controls.items():
            self.actions[command].state(["!disabled" if enabled and not self.command_pending else "disabled"])
        self.root.after(100, self.refresh)

    def render_rows(self):
        if self.drag_source:
            return
        self.timers.clear()
        self.duration_targets.clear()
        self.drop_groups.clear()
        self.live_karts.clear()
        opened = {self.tree.item(row, "text"): self.tree.item(row, "open") for row in self.tree.get_children()}
        self.tree.delete(*self.tree.get_children())
        groups = (self.state or {}).get("live_timing", ())
        if groups and any("drop_group" in group for group in groups):
            row = self.tree.insert("", "end", text="Individual Karts · Drop here")
            self.drop_groups[row] = "individual"
        for group in groups:
            label = group["name"]
            karts = group["karts"]
            status = group.get("set_status", "")
            if not status and karts and all(kart.get("remaining") == "0 laps left" for kart in karts):
                status = "Set complete"
            group_clock = group.get("time_control")
            node = self.tree.insert("", "end", text=label, open=opened.get(label, True),
                                    values=(group.get("set_time", ""), "", group.get("remaining", ""), status,
                                            "Edit Time" if group_clock else ""),
                                    tags=("set-complete",) if status.startswith("Set complete") else ())
            if group_clock:
                self.duration_targets[node] = label, group_clock
            if "timer" in group:
                self.timers[node] = group["timer"]
            if group.get("drop_group"):
                self.drop_groups[node] = group["drop_group"]
            for kart in karts:
                shared = "remaining" in group
                left = "" if shared else kart.get("remaining") or "No timer"
                target = kart.get("lap_target", 0)
                scored = kart["set_laps"] if target else ""
                status = kart.get("lap_status") or ("Set complete" if left == "0 laps left" else "")
                if status == "Set complete" and group.get("set_status", "").startswith(status):
                    status = ""
                kart_clock = kart.get("time_control")
                row = self.tree.insert(node, "end", text=kart["kart"],
                                       values=(scored, kart.get("laps", ""), left, status, "Edit Time" if kart_clock else ""),
                                       tags=("set-complete",) if status == "Set complete" or
                                       group.get("set_status", "").startswith("Set complete") else ())
                if kart_clock:
                    self.duration_targets[row] = kart["kart"], kart_clock
                if kart.get("key") and group.get("drop_group"):
                    self.live_karts[row] = kart["key"], group["drop_group"]
                if not shared and "timer" in kart:
                    self.timers[row] = kart["timer"]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=Path.cwd())
    parser.add_argument("--usb-bridge", action="store_true")
    options = parser.parse_args()
    if options.usb_bridge:
        host, port, _ = saved_helper(options.data_dir)
        with UsbBridge(host, port) as bridge:
            bridge.serve_forever()
    else:
        root = tk.Tk()
        WindowsHelper(root, options.data_dir)
        root.mainloop()


if __name__ == "__main__":
    main()
