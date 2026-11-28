from datetime import datetime
from pathlib import Path
import json
import sqlite3
import tkinter as tk
from tkinter import filedialog, messagebox, ttk


def initialize_feedback(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS app_feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK(kind IN ('Bug', 'Feature request')),
            title TEXT NOT NULL,
            details TEXT NOT NULL,
            created TEXT NOT NULL,
            resolved TEXT
        )
    """)


def save_feedback(connection, kind, title, details):
    title, details = title.strip(), details.strip()
    if kind not in ("Bug", "Feature request") or not 1 <= len(title) <= 150 or not details:
        raise ValueError("Enter a title of up to 150 characters and describe the bug or request.")
    with connection:
        return connection.execute("INSERT INTO app_feedback(kind,title,details,created) VALUES (?,?,?,?)",
                                  (kind, title, details, datetime.now().isoformat(timespec="seconds"))).lastrowid


def read_feedback(connection):
    cursor = connection.execute("SELECT id, kind, title, details, created, resolved FROM app_feedback ORDER BY id DESC")
    fields = tuple(field[0] for field in cursor.description)
    return [dict(zip(fields, row)) for row in cursor]


class FeedbackWindow(tk.Toplevel):
    def __init__(self, parent, connection):
        super().__init__(parent)
        self.title("Bugs and Feature Requests")
        self.geometry("820x630")
        self.connection = connection
        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        actions = ttk.Frame(frame)
        actions.pack(fill="x", pady=(0, 6))
        ttk.Button(actions, text="New Report", command=self.new).pack(side="left")
        ttk.Button(actions, text="Resolve / Reopen", command=self.toggle).pack(side="left", padx=6)
        ttk.Button(actions, text="Export Reports", command=self.export).pack(side="right")
        self.tree = ttk.Treeview(frame, columns=("ID", "Type", "Title", "Status", "Logged"),
                                 show="headings", height=10, selectmode="browse")
        for name, width in (("ID", 60), ("Type", 115), ("Title", 330), ("Status", 85), ("Logged", 145)):
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width)
        self.tree.pack(fill="both", expand=True)
        self.details = tk.Text(frame, wrap="word", height=7, state="disabled")
        self.details.pack(fill="both", expand=True, pady=(6, 0))
        self.tree.bind("<<TreeviewSelect>>", self.show_details)
        self.refresh()

    def refresh(self, focus=None):
        self.reports = {str(item["id"]): item for item in read_feedback(self.connection)}
        self.tree.delete(*self.tree.get_children())
        for iid, item in self.reports.items():
            created = datetime.fromisoformat(item["created"]).strftime("%d/%m/%Y %H:%M")
            self.tree.insert("", "end", iid=iid, values=(f"IR-{iid}", item["kind"], item["title"],
                                                         "Resolved" if item["resolved"] else "Open", created))
        if focus and self.tree.exists(str(focus)):
            self.tree.selection_set(str(focus))
            self.tree.see(str(focus))
        self.show_details()

    def selected(self):
        selection = self.tree.selection()
        return self.reports.get(selection[0]) if selection else None

    def show_details(self, event=None):
        item = self.selected()
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if item:
            self.details.insert("1.0", item["details"])
        self.details.configure(state="disabled")

    def new(self):
        dialog = tk.Toplevel(self)
        dialog.title("New Report")
        dialog.transient(self)
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        kind, title = tk.StringVar(value="Bug"), tk.StringVar()
        ttk.Combobox(frame, values=("Bug", "Feature request"), textvariable=kind, state="readonly").pack(fill="x")
        ttk.Label(frame, text="Title").pack(anchor="w", pady=(8, 0))
        entry = ttk.Entry(frame, textvariable=title)
        entry.pack(fill="x")
        ttk.Label(frame, text="What happened or what would you like to change?").pack(anchor="w", pady=(8, 0))
        details = tk.Text(frame, width=65, height=10, wrap="word")
        details.pack(fill="both", expand=True)

        def save():
            try:
                item_id = save_feedback(self.connection, kind.get(), title.get(), details.get("1.0", "end-1c"))
            except (ValueError, sqlite3.Error) as error:
                messagebox.showerror("Save Report", str(error), parent=dialog)
                return
            self.refresh(item_id)
            dialog.destroy()

        ttk.Button(frame, text="Save Report", command=save).pack(anchor="e", pady=(8, 0))
        entry.focus_set()
        dialog.grab_set()

    def toggle(self):
        item = self.selected()
        if not item:
            return
        try:
            with self.connection:
                self.connection.execute("UPDATE app_feedback SET resolved=? WHERE id=?",
                                        (None if item["resolved"] else datetime.now().isoformat(timespec="seconds"),
                                         item["id"]))
        except sqlite3.Error as error:
            messagebox.showerror("Update Report", str(error), parent=self)
            return
        self.refresh(item["id"])

    def export(self):
        name = filedialog.asksaveasfilename(parent=self, defaultextension=".json",
                                           initialfile=f"Indoor-Raceway-Reports-{datetime.now():%Y-%m-%d}.json",
                                           filetypes=(("JSON", "*.json"),))
        if name:
            try:
                Path(name).write_text(json.dumps(read_feedback(self.connection), ensure_ascii=False, indent=2),
                                      encoding="utf-8")
            except (OSError, sqlite3.Error) as error:
                messagebox.showerror("Export Reports", str(error), parent=self)
