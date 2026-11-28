from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from driver_profiles import RACE_LENGTHS


DEFAULT_RULES = {"join_minutes": 5, "cycle_groups": False, "cycle_seconds": 12,
                 "intro_seconds": 2, "finish_flash_seconds": 3, "rearm_idle_seconds": 90, "set_rearm_idle_seconds": 45, "duration_presets": list(RACE_LENGTHS)}
DEFAULT_LAYOUT = {
    "tabs": [
        ["live", "Live Timing"], ["history", "Hit History"], ["sessions", "Session Summary"],
        ["decoder", "Decoder Output"], ["editor", "Track Editor"], ["race_defaults", "Race Defaults"],
        ["kart_manager", "Kart Manager"], ["bookings", "Bookings"],
    ],
    "menus": [
        ["Track", [["track_edit", "Track Editor"], ["track_map", "Live Track Map"]]],
        ["Karts", [["fleet", "Kart Manager"]]],
        ["Drivers", [["signup", "Customer Signup QR"], ["driver_link", "Link Driver to Race"],
                     ["venue_tags", "Helmet and Kart QR Codes"], ["signup_stop", "Stop Customer Signup"]]],
        ["Help", [["feedback", "Bugs and Feature Requests"], ["config", "App Configuration"]]],
    ],
    "mobile": [
        ["settings", "Settings"], ["live", "Live Timing"],
        ["groups", "Groups"], ["fleet", "Karts"], ["scan", "Driver / Helmet QR"],
        ["setup", "Set up Race"], ["results", "Results"], ["assign", "Assign Driver"], ["lap_karts", "Race Karts"],
    ],
    "live_columns": [
        ["Session ID", "Session ID"], ["Driver", "Driver"], ["TimeRemaining", "Time Remaining"],
        ["SetTime", "Set Time"], ["EditTime", "Clock"], ["StartTime", "Start Time"],
        ["LapsRemaining", "Laps Remaining"], ["Laps", "Laps"], ["BestLap", "Best Lap"], ["LastLap", "Last Lap"],
    ],
    "mobile_sections": [["clock", "Race Control"], ["track", "Live Timing"]],
}
DOCUMENTS = {"rules": DEFAULT_RULES, "layout": DEFAULT_LAYOUT}


def item_keys(items):
    if not isinstance(items, list) or any(not isinstance(item, list) or len(item) != 2 or
                                         not all(isinstance(part, str) and 0 < len(part.strip()) <= 60
                                                 for part in item) for item in items):
        raise ValueError("Use [action, caption] pairs with captions up to 60 characters.")
    keys = [item[0] for item in items]
    if len(keys) != len(set(keys)):
        raise ValueError("Each action or screen can appear only once.")
    return set(keys)


def validate_document(kind, document):
    if not isinstance(document, dict) or document.keys() != DOCUMENTS[kind].keys():
        raise ValueError(f"Expected these fields: {', '.join(DOCUMENTS[kind])}.")
    if kind == "rules":
        durations = document["duration_presets"]
        if (not isinstance(durations, list) or not durations or
                any(type(value) is not int or not 1 <= value <= 999 for value in durations)
                or len(durations) != len(set(durations))):
            raise ValueError("Enter a list of different preset durations from 1 to 999 minutes.")
        bounds = {"join_minutes": (1, 60), "cycle_seconds": (4, 120),
                  "intro_seconds": (1, 8), "finish_flash_seconds": (1, 10), "rearm_idle_seconds": (15, 900), "set_rearm_idle_seconds": (15, 900)}
        for key, (lower, upper) in bounds.items():
            if type(document[key]) is not int or not lower <= document[key] <= upper:
                raise ValueError(f"{key} must be a whole number from {lower} to {upper}.")
        if type(document["cycle_groups"]) is not bool or document["intro_seconds"] >= document["cycle_seconds"]:
            raise ValueError("Use true or false for cycle_groups and keep the intro shorter than each group slot.")
        return
    for field in ("tabs", "mobile", "live_columns", "mobile_sections"):
        if not item_keys(document[field]).issubset(item_keys(DEFAULT_LAYOUT[field])):
            raise ValueError(f"{field} contains an unknown screen or action.")
    if not {"live", "race_defaults"}.issubset(item_keys(document["tabs"])) or not {"settings", "live"}.issubset(item_keys(document["mobile"])):
        raise ValueError("Keep Live Timing, Race Defaults and mobile Settings available.")
    if not {"clock", "track"}.issubset(item_keys(document["mobile_sections"])):
        raise ValueError("Keep the clock and live timing sections available on Android.")
    if not {"TimeRemaining", "SetTime"}.issubset(item_keys(document["live_columns"])):
        raise ValueError("Keep the live countdown and Set Time columns available.")
    menus = document["menus"]
    if not isinstance(menus, list) or any(not isinstance(menu, list) or len(menu) != 2 or
                                          not isinstance(menu[0], str) or not 0 < len(menu[0].strip()) <= 60
                                          for menu in menus):
        raise ValueError("Use [menu caption, actions] pairs.")
    keys = item_keys([action for _, actions in menus for action in actions] if all(
        isinstance(actions, list) for _, actions in menus) else None)
    defaults = {action[0] for _, actions in DEFAULT_LAYOUT["menus"] for action in actions}
    if "config" not in keys or not keys.issubset(defaults):
        raise ValueError("Keep App Configuration and use the registered desktop actions.")


class RuntimeConfig:
    def __init__(self, connection):
        self.connection = connection
        self.seeded = set()
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS app_runtime_config (
                    revision INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL CHECK(kind IN ('rules', 'layout')),
                    document TEXT NOT NULL,
                    changed TEXT NOT NULL
                )
            """)
            for kind, default in DOCUMENTS.items():
                inserted = connection.execute("""INSERT INTO app_runtime_config(kind,document,changed)
                                      SELECT ?,?,? WHERE NOT EXISTS
                                      (SELECT 1 FROM app_runtime_config WHERE kind=?)""",
                                   (kind, json.dumps(default), self.timestamp(), kind))
                if inserted.rowcount:
                    self.seeded.add(kind)

    @staticmethod
    def timestamp():
        return datetime.now().isoformat(timespec="seconds")

    def current(self, kind):
        rows = self.versions(kind, 1)
        revision, document, _ = rows[0]
        try:
            value = json.loads(document)
            if kind == "rules" and isinstance(value, dict):
                value = {**deepcopy(DEFAULT_RULES), **value}
            if kind == "layout" and isinstance(value, dict):
                value = {**deepcopy(DEFAULT_LAYOUT), **value}
                if isinstance(value["tabs"], list):
                    for tab_key, label in (("race_defaults", "Race Defaults"), ("kart_manager", "Kart Manager"), ("bookings", "Bookings")):
                        if not any(isinstance(tab, list) and tab[:1] == [tab_key] for tab in value["tabs"]):
                            value["tabs"] = [*value["tabs"], [tab_key, label]]
                if isinstance(value["live_columns"], list):
                    value["live_columns"] = [column for column in value["live_columns"]
                                             if not (isinstance(column, list) and column[:1] == ["EndTime"])]
                for field in ("mobile", "mobile_sections"):
                    if isinstance(value[field], list):
                        value[field] = [item for item in value[field]
                                        if not (isinstance(item, list) and item[:1] == ["standings"])]
            validate_document(kind, value)
            if kind == "layout":
                for _, actions in value["menus"]:
                    for action in actions:
                        if action[0] == "fleet" and action[1] in ("Kart Configuration", "Kart Inventory"):
                            action[1] = "Kart Manager"
        except ValueError:
            return revision, deepcopy(DOCUMENTS[kind])
        return revision, value

    def versions(self, kind, limit=20):
        return self.connection.execute("""SELECT revision,document,changed FROM app_runtime_config
                                          WHERE kind=? ORDER BY revision DESC LIMIT ?""", (kind, limit)).fetchall()

    def save(self, kind, document, *, expected=None):
        validate_document(kind, document)
        condition = """INSERT INTO app_runtime_config(kind,document,changed)
                       SELECT ?,?,? WHERE (? IS NULL OR ?=(SELECT max(revision) FROM app_runtime_config WHERE kind=?))"""
        with self.connection:
            cursor = self.connection.execute(condition, (kind, json.dumps(document), self.timestamp(),
                                                          expected, expected, kind))
            if cursor.rowcount != 1:
                raise ValueError("Another edit was applied. Reload the current revision before saving.")
            return cursor.lastrowid


class ConfigWindow(tk.Toplevel):
    def __init__(self, parent, store, apply_changes):
        super().__init__(parent)
        self.title("App Configuration")
        self.geometry("800x640")
        self.store, self.apply_changes = store, apply_changes
        self.kind = tk.StringVar(value="rules")
        self.revision = tk.StringVar()
        form = ttk.Frame(self, padding=10)
        form.pack(fill="both", expand=True)
        picker = ttk.Combobox(form, values=tuple(DOCUMENTS), textvariable=self.kind, state="readonly")
        picker.pack(anchor="w")
        picker.bind("<<ComboboxSelected>>", lambda event: self.reload())
        ttk.Label(form, textvariable=self.revision).pack(anchor="w", pady=(4, 0))
        ttk.Label(form, text="Edit timing rules or desktop and Android screen definitions as JSON.").pack(anchor="w")
        self.editor = tk.Text(form, wrap="none", font=("Consolas", 10))
        self.editor.pack(fill="both", expand=True, pady=(6, 0))
        actions = ttk.Frame(form)
        actions.pack(fill="x", pady=(6, 0))
        for label, callback in (("Reload Current", self.reload), ("Load Previous Revision", self.previous),
                                ("Import JSON", self.import_file), ("Export JSON", self.export_file),
                                ("Apply Live", self.apply)):
            ttk.Button(actions, text=label, command=callback).pack(side="left", padx=(0, 6))
        self.reload()

    def show(self, document):
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", json.dumps(document, ensure_ascii=False, indent=2))

    def reload(self):
        self.expected, document = self.store.current(self.kind.get())
        self.revision.set(f"Current revision {self.expected}")
        self.show(document)

    def previous(self):
        versions = self.store.versions(self.kind.get(), 2)
        if len(versions) == 2:
            document = json.loads(versions[1][1])
            if self.kind.get() == "rules" and isinstance(document, dict):
                document = {**deepcopy(DEFAULT_RULES), **document}
            self.show(document)
            self.revision.set(f"Editing revision {versions[1][0]} · apply to restore these values")

    def import_file(self):
        path = filedialog.askopenfilename(parent=self, filetypes=(("JSON", "*.json"),))
        if path:
            try:
                text = json.loads(Path(path).read_text(encoding="utf-8-sig"))
                if self.kind.get() == "rules" and isinstance(text, dict):
                    text = {**deepcopy(DEFAULT_RULES), **text}
                validate_document(self.kind.get(), text)
                self.show(text)
            except (OSError, ValueError) as error:
                messagebox.showerror("Import Configuration", str(error), parent=self)

    def export_file(self):
        path = filedialog.asksaveasfilename(parent=self, defaultextension=".json",
                                           initialfile=f"raceway-{self.kind.get()}.json")
        if path:
            try:
                document = json.loads(self.editor.get("1.0", "end-1c"))
                validate_document(self.kind.get(), document)
                Path(path).write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, ValueError) as error:
                messagebox.showerror("Export Configuration", str(error), parent=self)

    def apply(self):
        try:
            self.store.save(self.kind.get(), json.loads(self.editor.get("1.0", "end-1c")), expected=self.expected)
            self.apply_changes()
            self.reload()
        except (ValueError, sqlite3.Error) as error:
            messagebox.showerror("Apply Configuration", str(error), parent=self)
