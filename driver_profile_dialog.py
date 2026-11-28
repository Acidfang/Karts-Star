import tkinter as tk
from tkinter import ttk


def choose_profiles(parent, connection, selected=None, *, multiple=True):
    dialog = tk.Toplevel(parent)
    dialog.title("Driver Profiles")
    dialog.transient(parent.winfo_toplevel())
    panel = ttk.Frame(dialog, padding=14)
    panel.pack(fill="both", expand=True)
    ttk.Label(panel, text="Search by driver name or registration code").pack(anchor="w")
    query = tk.StringVar()
    search = ttk.Entry(panel, textvariable=query, width=48)
    search.pack(fill="x", pady=(4, 6))
    roster = tk.Listbox(panel, height=12, selectmode="extended" if multiple else "browse",
                        exportselection=False)
    roster.pack(fill="both", expand=True)
    found = []
    chosen = dict(selected or {})
    result = None

    def sync(event=None):
        for code, name in found:
            chosen.pop(code, None)
        chosen.update(found[index] for index in roster.curselection())

    def search_profiles(*args):
        text = query.get().strip()
        found[:] = connection.execute(
            """SELECT code, first_name || ' ' || last_name FROM driver_profiles
               WHERE instr(lower(first_name || ' ' || last_name || ' ' || code), lower(?)) > 0
               ORDER BY accepted_at DESC LIMIT 150""", (text,),
        ).fetchall()
        roster.delete(0, "end")
        for index, (code, name) in enumerate(found):
            roster.insert("end", f"{name}   ·   {code}")
            if code in chosen:
                roster.selection_set(index)
        if not found:
            roster.insert("end", "No driver profiles found")

    def finish(event=None):
        nonlocal result
        if not found and not multiple:
            return
        if multiple:
            if found:
                sync()
            result = chosen
        else:
            selection = roster.curselection()
            if not selection:
                return
            result = dict([found[selection[0]]])
        dialog.destroy()

    def selection_changed(event):
        if found and multiple:
            sync()

    ttk.Label(panel, text="Use Ctrl or Shift to select multiple drivers." if multiple else "Select a driver profile."
              ).pack(anchor="w", pady=(5, 0))
    actions = ttk.Frame(panel)
    actions.pack(fill="x", pady=(8, 0))
    ttk.Button(actions, text="Cancel", command=dialog.destroy).pack(side="right")
    ttk.Button(actions, text="Use Profiles" if multiple else "Use Profile", command=finish).pack(side="right", padx=6)
    roster.bind("<<ListboxSelect>>", selection_changed)
    if not multiple:
        roster.bind("<Double-1>", finish)
    query.trace_add("write", search_profiles)
    search_profiles()
    dialog.grab_set()
    search.focus_set()
    dialog.wait_window()
    if parent.winfo_exists() and isinstance(parent, tk.Toplevel) and parent.grab_current() is None:
        parent.grab_set()
    return result
