from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from queue import Empty, SimpleQueue
import sqlite3
from statistics import median
from threading import Thread
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from rebuild_history_groups import JOIN_WINDOW
from session_ids import session_reference
from timing_report import lap_report_lines


TIME_FORMAT = "%d/%m/%Y %H:%M"
PAGE_SIZE = 200
NON_SCORING_SOURCES = {"finished-kart", "swapped-kart"}


@dataclass(frozen=True)
class Crossing:
    tx: str
    stamp: datetime
    recorded_stamp: str
    reference: str
    source: str

    @property
    def session(self):
        reference = self.reference or ""
        session, _, suffix = reference.rpartition(":")
        return session if suffix == self.tx and session else reference

    @property
    def scoring(self):
        return self.source not in NON_SCORING_SOURCES

    @property
    def event_key(self):
        return self.tx, self.stamp.replace(microsecond=0) if self.recorded_stamp and "." not in self.recorded_stamp else self.stamp


def read_replay(path, start, through, source):
    first = start.isoformat(timespec="seconds")
    limit = (through + timedelta(minutes=1)).isoformat(timespec="seconds")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        statement = """SELECT tx, pass_time, source_timestamp_text, session_key, source FROM hits
                       WHERE pass_time >= ? AND pass_time < ?"""
        args = (first, limit)
        if source:
            statement += " AND source = ?"
            args += (source,)
        return [Crossing(tx, datetime.fromisoformat(stamp), original, reference, origin)
                for tx, stamp, original, reference, origin in
                db.execute(statement + " ORDER BY pass_time, id", args)]


def isolate_crossings(events, labels, karts, reference):
    names = {name.strip().casefold() for name in karts.split(",") if name.strip()}
    reference = reference.strip().casefold()
    return [event for event in events if (
        (not names or event.tx.casefold() in names or labels.get(event.tx, "").casefold() in names)
        and (not reference or reference in (event.reference or "").casefold()))]


def suggest_groups(events, join_window=JOIN_WINDOW, *, keep_recorded=True, set_ranges=None):
    runs = []
    latest = {}
    recorded = defaultdict(set)
    for index, event in enumerate(events):
        if not event.scoring:
            continue
        run_key = event.tx
        if keep_recorded and event.session.startswith("IR-"):
            ranges = (set_ranges or {}).get(event.session, ())
            matched = next((number for start, end, number in ranges if start <= event.stamp <= end), None)
            if not ranges or matched is not None:
                recorded[(event.session, matched)].add(index)
                continue
            run_key = event.tx, event.session
        run = latest.get(run_key)
        if run is None or event.stamp - events[run[-1]].stamp >= join_window:
            run = [index]
            latest[run_key] = run
            runs.append(run)
        else:
            run.append(index)
    groups = []
    for run in runs:
        start = events[run[0]].stamp
        event = events[run[0]]
        tx = event.tx
        session = event.session if keep_recorded and event.session.startswith("IR-") else ""
        destination = None
        for anchor, reference, members, indices in reversed(groups):
            if start - anchor >= join_window:
                break
            if session == reference and tx not in members:
                destination = members, indices
                break
        if destination is None:
            groups.append((start, session, {tx}, set(run)))
        else:
            members, indices = destination
            members.add(tx)
            indices.update(run)
    return sorted([*recorded.values(), *(indices for _, _, _, indices in groups)], key=min)


def replay_laps(events):
    crossings = defaultdict(dict)
    for event in events:
        if event.scoring:
            crossings[event.tx].setdefault(event.event_key, event.stamp)
    return {tx: sorted(set(stamps.values())) for tx, stamps in crossings.items()}


def running_lap_stats(track, archive, now):
    """Count continuous coil-to-coil laps ending inside the last 21 days."""
    cutoff = now - timedelta(days=21)
    first = cutoff - timedelta(minutes=3)
    events = read_replay(track, first, now, None)
    if archive and archive.is_file() and archive.resolve() != track.resolve():
        events.extend(read_replay(archive, first, now, "pixel_history"))

    seen, previous = set(), {}
    candidates = defaultdict(list)
    for event in sorted(events, key=lambda item: item.stamp):
        if event.stamp > now:
            break
        if not event.scoring:
            previous.pop(event.tx, None)
            continue
        if event.event_key in seen:
            continue
        seen.add(event.event_key)
        last = previous.get(event.tx)
        previous[event.tx] = event
        if last is None or event.stamp < cutoff or (last.session and event.session and last.session != event.session):
            continue
        gap = (event.stamp - last.stamp).total_seconds()
        if 5 <= gap <= 180:
            candidates[event.tx].append((event.stamp.date(), gap))
    totals, dates = {}, set()
    for tx, laps in candidates.items():
        typical = median(seconds for _, seconds in laps)
        ceiling = max(typical * 1.75, typical + 10)
        running = [(day, seconds) for day, seconds in laps if seconds <= ceiling]
        totals[tx] = len(running), sum(seconds for _, seconds in running)
        dates.update(day for day, _ in running)
    return totals, dates


def replay_report(name, events, labels, drivers):
    events = [event for event in events if event.scoring]
    crossings = replay_laps(events)
    splits = {tx: tuple((b - a).total_seconds() for a, b in zip(stamps, stamps[1:]))
              for tx, stamps in crossings.items()}
    start, end = events[0].stamp, events[-1].stamp
    distinct_drivers = defaultdict(list)
    for event in events:
        assignment = drivers.get(event.session, {}).get(event.tx)
        if assignment and assignment not in distinct_drivers[event.tx]:
            distinct_drivers[event.tx].append(assignment)
    assignments = {tx: names[0] for tx, names in distinct_drivers.items() if len(names) == 1}
    return {
        "session_id": session_reference("H", start),
        "session_name": name,
        "result_id": "replay:" + sha256(repr(sorted({(event.tx, event.event_key[1].isoformat())
                                                      for event in events})).encode("utf-8")).hexdigest(),
        "session_type": "reconstructed", "auto_print": False,
        "start_time": start, "end_time": end,
        "kart_count": len(crossings), "karts": ", ".join(labels.get(tx, "Unassigned") for tx in crossings),
        "passes": sum(map(len, crossings.values())), "laps": sum(map(len, splits.values())),
        "lap_times": splits, "last_crossings": {tx: stamps[-1] for tx, stamps in crossings.items() if len(stamps) > 1},
        "driver_assignments": assignments,
        "drivers": tuple(dict.fromkeys(driver["name"] for driver in assignments.values())),
    }


class HistoryReplay(tk.Toplevel):
    def __init__(self, parent, sources, drivers, print_report, *, join_window=JOIN_WINDOW,
                 set_ranges=None, save_report=None):
        super().__init__(parent)
        self.title("Indoor Raceway · History Replay")
        self.geometry("1120x640")
        self.sources, self.drivers, self.print_report = sources, drivers, print_report
        self.join_window, self.set_ranges, self.save_report = join_window, set_ranges, save_report
        self.loaded_events, self.filtered_events = [], []
        self.events, self.groups = [], {}
        self.labels, self.kart_names = {}, {}
        self.page, self.position = 0, -1
        self.replay_job = None
        self.result = SimpleQueue()
        self.load_job = None

        form = ttk.Frame(self, padding=10)
        form.pack(fill="x")
        now = datetime.now().replace(microsecond=0)
        self.source = tk.StringVar(value=next(iter(sources)))
        self.start = tk.StringVar(value=(now - timedelta(minutes=30)).strftime(TIME_FORMAT))
        self.through = tk.StringVar(value=now.strftime(TIME_FORMAT))
        ttk.Combobox(form, textvariable=self.source, values=tuple(sources), width=16, state="readonly").pack(side="left")
        for label, value in (("From", self.start), ("Through", self.through)):
            ttk.Label(form, text=label).pack(side="left", padx=(10, 4))
            ttk.Entry(form, textvariable=value, width=21).pack(side="left")
        self.load_button = ttk.Button(form, text="Load Crossings", command=self.load)
        self.load_button.pack(side="left", padx=8)
        filters = ttk.Frame(self, padding=(10, 0, 10, 6))
        filters.pack(fill="x")
        self.kart_filter, self.session_filter = tk.StringVar(), tk.StringVar()
        self.keep_recorded = tk.BooleanVar(value=True)
        for label, value in (("Karts (comma separated)", self.kart_filter), ("Session ID", self.session_filter)):
            ttk.Label(filters, text=label).pack(side="left", padx=(0, 4))
            entry = ttk.Entry(filters, textvariable=value, width=23)
            entry.pack(side="left", padx=(0, 12))
            entry.bind("<Return>", lambda _: self.apply_filters() if not self.load_button.instate(("disabled",)) else None)
        ttk.Button(filters, text="Apply Filters", command=self.apply_filters).pack(side="left")
        tools = ttk.Frame(self, padding=(10, 0, 10, 6))
        tools.pack(fill="x")
        ttk.Button(tools, text="Isolate Selection", command=self.isolate_selection).pack(side="left")
        ttk.Button(tools, text="Reset Isolation", command=self.reset_isolation).pack(side="left", padx=4)
        ttk.Checkbutton(tools, text="Keep recorded sessions", variable=self.keep_recorded).pack(side="left", padx=8)

        split = ttk.Panedwindow(self, orient="horizontal")
        split.pack(fill="both", expand=True, padx=10)
        timeline, grouped = ttk.Frame(split), ttk.Frame(split)
        split.add(timeline, weight=3)
        split.add(grouped, weight=2)
        self.timeline = self.table(timeline, (("Time", 152), ("Kart", 82), ("Recorded session", 186),
                                              ("Source", 100)), tree=False)
        self.timeline.tag_configure("replay", background="#ffe59d")
        self.timeline.tag_configure("excluded", foreground="#59616b")
        self.group_tree = self.table(grouped, (("Crossings", 72), ("Laps", 58)), tree=True)

        actions = ttk.Frame(self, padding=(10, 8))
        actions.pack(fill="x")
        self.play_button = ttk.Button(actions, text="Play", command=self.toggle)
        self.play_button.pack(side="left")
        for name, action in (("Step", self.advance), ("Previous Page", lambda: self.show_page(self.page - 1)),
                             ("Next Page", lambda: self.show_page(self.page + 1)), ("Reconstruct Groups", self.auto_group),
                             ("New Group", self.new_group), ("Move to Group", self.move_to_group),
                             ("Remove from Group", self.remove_from_group), ("Preview / Print", self.preview)):
            ttk.Button(actions, text=name, command=action).pack(side="left", padx=(4, 0))
        self.status = tk.StringVar(value="Enter a time range, then load crossings.")
        self.replay_status = tk.StringVar()
        ttk.Label(self, textvariable=self.status, padding=(10, 0)).pack(anchor="w")
        ttk.Label(self, textvariable=self.replay_status, padding=(10, 5)).pack(anchor="w")

    def destroy(self):
        self.pause()
        if self.load_job is not None:
            self.after_cancel(self.load_job)
        super().destroy()

    @staticmethod
    def table(parent, columns, *, tree):
        view = ttk.Treeview(parent, columns=tuple(name for name, _ in columns),
                            show="tree headings" if tree else "headings",
                            selectmode="browse" if tree else "extended")
        if tree:
            view.heading("#0", text="Group / Kart")
            view.column("#0", width=190)
        for name, width in columns:
            view.heading(name, text=name)
            view.column(name, width=width, minwidth=55)
        scroll = ttk.Scrollbar(parent, orient="vertical", command=view.yview)
        scroll.pack(side="right", fill="y")
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        return view

    def load(self):
        try:
            start, through = (datetime.strptime(value.get().strip(), TIME_FORMAT) for value in (self.start, self.through))
            if through < start:
                raise ValueError()
        except ValueError:
            messagebox.showerror("History Replay", "Enter a valid range using DD/MM/YYYY HH:MM (24-hour time).", parent=self)
            return
        self.pause()
        path, labels, kart_names, source = self.sources[self.source.get()]
        self.load_button.state(["disabled"])
        self.status.set("Loading recorded crossings…")

        def read():
            try:
                crossings = read_replay(path, start, through, source)
                self.result.put((crossings, labels, kart_names))
            except (sqlite3.Error, OSError, ValueError, OverflowError) as error:
                self.result.put(error)

        Thread(target=read, daemon=True).start()
        self.load_job = self.after(60, self.load_result)

    def load_result(self):
        try:
            loaded = self.result.get_nowait()
        except Empty:
            self.load_job = self.after(60, self.load_result)
            return
        self.load_job = None
        self.load_button.state(["!disabled"])
        if isinstance(loaded, Exception):
            self.status.set(str(loaded))
            return
        self.loaded_events, self.labels, self.kart_names = loaded
        self.apply_filters()

    def apply_filters(self):
        self.filtered_events = isolate_crossings(self.loaded_events, self.labels, self.kart_filter.get(),
                                                  self.session_filter.get())
        self.reset_isolation()

    def isolate_selection(self):
        selected = {(self.events[index].tx, self.events[index].session) for index in self.selection()}
        if selected:
            self.set_events([event for event in self.filtered_events if (event.tx, event.session) in selected])

    def reset_isolation(self):
        self.set_events(self.filtered_events)

    def set_events(self, events):
        self.pause()
        self.events = events
        self.position = -1
        self.replay_status.set("")
        self.auto_group()
        self.show_page(0)

    def show_page(self, page):
        self.page = max(0, min(page, (len(self.events) - 1) // PAGE_SIZE))
        self.timeline.delete(*self.timeline.get_children())
        first = self.page * PAGE_SIZE
        last = min(first + PAGE_SIZE, len(self.events))
        for index in range(first, last):
            crossing = self.events[index]
            self.timeline.insert("", "end", iid=str(index), values=(crossing.stamp.strftime("%d/%m/%Y %I:%M %p"),
                                 self.labels.get(crossing.tx, "Unassigned"), crossing.session, crossing.source),
                                 tags=() if crossing.scoring else ("excluded",))
        self.status.set(f"Crossings {first + 1}–{last} of {len(self.events)}" if last else "No crossings in this range.")

    def pause(self):
        if self.replay_job is not None:
            self.after_cancel(self.replay_job)
            self.replay_job = None
        self.play_button.configure(text="Play")

    def toggle(self):
        if self.replay_job is not None:
            self.pause()
        elif self.events:
            self.play_button.configure(text="Pause")
            self.play_next()

    def play_next(self):
        self.replay_job = None
        self.advance()
        if self.position + 1 < len(self.events):
            gap = self.events[self.position + 1].stamp - self.events[self.position].stamp
            self.replay_job = self.after(min(1000, max(100, round(gap.total_seconds() * 50))), self.play_next)
        else:
            self.pause()

    def advance(self):
        if not self.events:
            return
        old = str(self.position)
        if self.timeline.exists(old):
            self.timeline.item(old, tags=() if self.events[self.position].scoring else ("excluded",))
        self.position = (self.position + 1) % len(self.events)
        page, _ = divmod(self.position, PAGE_SIZE)
        if page != self.page:
            self.show_page(page)
        iid = str(self.position)
        self.timeline.item(iid, tags=("replay",))
        self.timeline.see(iid)
        event = self.events[self.position]
        self.replay_status.set(f"Replay {self.position + 1} of {len(self.events)} · "
                               f"{self.labels.get(event.tx, 'Unassigned')} · {event.stamp:%I:%M %p}")

    def auto_group(self):
        groups = suggest_groups(self.events, self.join_window, keep_recorded=self.keep_recorded.get(),
                                set_ranges=self.set_ranges)
        self.groups = {f"Group {i}": group for i, group in enumerate(groups, 1)}
        self.render_groups()

    def selected_group(self):
        selected = self.group_tree.selection()
        if not selected:
            return None
        return (self.group_tree.parent(selected[0]) or selected[0]).removeprefix("group:")

    def selection(self):
        return {int(item) for item in self.timeline.selection()}

    def new_group(self):
        indices = self.selection()
        if not indices:
            return
        name = simpledialog.askstring("New Replay Group", "Group name", parent=self)
        if name and name.strip():
            name = name.strip()
            if name in self.groups:
                messagebox.showerror("New Replay Group", "That group name is already used.", parent=self)
                return
            self.assign(name, indices)

    def move_to_group(self):
        name = self.selected_group()
        if name and self.selection():
            self.assign(name, self.selection())

    def remove_from_group(self):
        self.assign(None, self.selection())

    def assign(self, name, indices):
        indices = {index for index in indices if self.events[index].scoring}
        if not indices:
            return
        for group in self.groups.values():
            group.difference_update(indices)
        if name:
            self.groups.setdefault(name, set()).update(indices)
        self.groups = {label: group for label, group in self.groups.items() if group}
        self.render_groups()
        if name:
            self.group_tree.selection_set(f"group:{name}")

    def render_groups(self):
        self.group_tree.delete(*self.group_tree.get_children())
        for name, group in self.groups.items():
            crossed = replay_laps(self.events[index] for index in sorted(group))
            node = self.group_tree.insert("", "end", iid=f"group:{name}", text=f"{name} ({len(crossed)})",
                                   values=(len(group), sum(len(times) - 1 for times in crossed.values())))
            for tx, times in crossed.items():
                self.group_tree.insert(node, "end", text=self.labels.get(tx, "Unassigned"),
                                       values=(len(times), len(times) - 1))

    def preview(self):
        name = self.selected_group()
        if not name:
            messagebox.showinfo("History Replay", "Select a group to preview and print.", parent=self)
            return
        events = [self.events[index] for index in sorted(self.groups[name])]
        session = replay_report(name, events, self.labels, self.drivers)
        kart_names = self.kart_names
        window = tk.Toplevel(self)
        window.title(f"{name} · Print Preview")
        window.geometry("760x480")
        text = tk.Text(window, wrap="none", font=("Consolas", 10))
        text.insert("1.0", "\n".join(lap_report_lines(session, kart_names)))
        text.configure(state="disabled")
        text.pack(fill="both", expand=True, padx=8, pady=8)
        if self.save_report:
            ttk.Button(window, text="Save Reconstruction", command=lambda: self.save(session, window)).pack(
                side="left", padx=8, pady=6)
        for title, extended in (("Print Summary", False), ("Print Extended", True)):
            ttk.Button(window, text=title, command=lambda extended=extended:
                       self.print_report(session, kart_names, extended=extended)).pack(side="left", padx=8, pady=6)

    def save(self, session, window):
        try:
            stored = self.save_report(session)
        except sqlite3.Error as error:
            messagebox.showerror("History Replay", str(error), parent=window)
            return
        messagebox.showinfo("History Replay", "Saved to Session Summary." if stored else
                            "A reconstruction with these crossings is already saved.", parent=window)
