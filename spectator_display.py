import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont
from pathlib import Path
from time import perf_counter

from timing_report import duration_text

LOGO_PATH = Path(__file__).with_name("assets") / "indoorraceway-logo.png"

def spectator_scale(width, height):
    return max(0.82, min(2.3, width / 1100, height / 650))


def add_venue_logo(parent, **placement):
    try:
        image = tk.PhotoImage(master=parent, file=LOGO_PATH).subsample(4)
    except tk.TclError:
        return
    label = tk.Label(parent, image=image, bg="#101723", borderwidth=0)
    label.image = image
    label.pack(**placement)


class GroupDividers:
    def __init__(self, tree, color):
        self.tree = tree
        self.color = color
        self.items = ()
        self.boundaries = ()
        self.lines = []
        self.pending = None
        self.tree.bind("<Configure>", self.schedule, add="+")
        self.tree.bind("<Destroy>", self.cancel, add="+")

    def set_groups(self, items):
        items = tuple(items)
        if items != self.items:
            self.items = items
            self.boundaries = tuple(item for (_, previous), (item, group) in zip(items, items[1:]) if previous != group)
            self.schedule()

    def schedule(self, event=None):
        if self.pending is None:
            self.pending = self.tree.after_idle(self.draw)

    def cancel(self, event):
        if self.pending is not None:
            self.tree.after_cancel(self.pending)
            self.pending = None

    def draw(self):
        self.pending = None
        positions = [box[1] for item in self.boundaries if (box := self.tree.bbox(item)) and box[1] > 0]
        while len(self.lines) < len(positions):
            self.lines.append(tk.Frame(self.tree, bg=self.color, borderwidth=0))
        for line, y in zip(self.lines, positions):
            line.place(x=1, y=y, relwidth=1, width=-2, height=2)
        for line in self.lines[len(positions):]:
            line.place_forget()


class FullscreenDisplay(tk.Toplevel):
    def __init__(self, parent, read_display):
        super().__init__(parent)
        self.geometry("1000x640")
        self.configure(background="#101723")
        self.read_display = read_display
        self.refresh_id = None
        self.bind("<F11>", self.toggle_fullscreen)
        self.bind("<Escape>", self.leave_fullscreen)

    def add_fullscreen_controls(self):
        self.controls = ttk.Frame(self, padding=(22, 0, 22, 10))
        self.controls.pack(fill="x")
        ttk.Button(self.controls, text="Full Screen (F11)", command=self.toggle_fullscreen).pack(side="right")

    def toggle_fullscreen(self, event=None):
        if self.attributes("-fullscreen"):
            self.leave_fullscreen()
        else:
            self.controls.pack_forget()
            self.attributes("-fullscreen", True)

    def leave_fullscreen(self, event=None):
        self.attributes("-fullscreen", False)
        self.controls.pack(fill="x")

    def destroy(self):
        if self.refresh_id is not None:
            self.after_cancel(self.refresh_id)
        super().destroy()


class SpectatorDisplay(FullscreenDisplay):
    def __init__(self, parent, read_display, capacity=12):
        super().__init__(parent, read_display)
        self.title("Indoor Raceway · Spectator Display")
        self.last_rows = None
        self.capacity = capacity
        self.row_spacing = None
        self.board_fonts = {}
        for name, family, size in (
            ("heading", "Segoe UI", 36), ("clock", "Consolas", 82), ("caption", "Segoe UI", 20),
            ("status", "Segoe UI", 23), ("row", "Segoe UI", 29), ("column", "Segoe UI", 20),
        ):
            self.board_fonts[name] = (tkfont.Font(self, family=family, size=-size, weight="bold"), size)
        self.board_scale = None
        header = tk.Frame(self, background="#101723", padx=22, pady=14)
        header.pack(fill="x")
        add_venue_logo(header, side="left", padx=(0, 16))
        clock_block = tk.Frame(header, bg="#101723")
        clock_block.pack(side="right")
        self.heading = tk.Label(header, font=self.board_fonts["heading"][0], fg="#f2f6fa", bg="#101723",
                                anchor="w", justify="left")
        self.heading.pack(side="left", fill="x", expand=True)
        self.clock_caption = tk.Label(clock_block, font=self.board_fonts["caption"][0],
                                      fg="#e2e9f2", bg="#101723")
        self.clock_caption.pack(anchor="e")
        self.clock = tk.Label(clock_block, font=self.board_fonts["clock"][0], fg="#ffc74c", bg="#101723")
        self.clock.pack(anchor="e")
        self.status = tk.Label(self, font=self.board_fonts["status"][0], fg="#e2e9f2", bg="#101723",
                               anchor="w", justify="left", padx=24)
        self.status.pack(fill="x")
        self.board_style = ttk.Style(self)
        self.board_style.configure("Spectator.Treeview", font=self.board_fonts["row"][0], rowheight=46,
                        background="#182233", fieldbackground="#182233", foreground="#f2f6fa")
        self.board_style.configure("Spectator.Treeview.Heading", font=self.board_fonts["column"][0])
        board = tk.Frame(self, background="#101723")
        board.pack(fill="both", expand=True, padx=22, pady=12)
        columns = ("Position", "Kart", "Group", "Remaining", "Set Time", "Set Laps", "Total Laps", "Best lap", "Last lap")
        self.tree = ttk.Treeview(board, columns=columns, show="headings", style="Spectator.Treeview", selectmode="none")
        self.group_colours = ("#182233", "#2d2845", "#173a3c", "#3e3038", "#26374b", "#38372a")
        for index, colour in enumerate(self.group_colours):
            self.tree.tag_configure(f"clock-group-{index}", background=colour)
        self.tree.tag_configure("clock-warning", background="#b54b17", foreground="#ffffff")
        self.dividers = GroupDividers(self.tree, "#b0bdca")
        scrollbar = ttk.Scrollbar(board, command=self.tree.yview)
        def scroll_view(first, last):
            scrollbar.set(first, last)
            self.dividers.schedule()

        self.tree.configure(yscrollcommand=scroll_view)
        scrollbar.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<Configure>", self.resize_rows, add="+")
        for column in columns:
            self.tree.heading(column, text={"Position": "Pos", "Kart": "Kart / Driver"}.get(column, column))
            self.tree.column(column, anchor="center", width=130, minwidth=65)
        self.bind("<Configure>", self.resize_board, add="+")
        self.add_fullscreen_controls()
        self.refresh()

    def resize_board(self, event):
        if event.widget is not self:
            return
        scale = spectator_scale(event.width, event.height)
        if scale != self.board_scale:
            self.board_scale = scale
            for name, (face, size) in self.board_fonts.items():
                if name != "row":
                    face.configure(size=-round(size * scale))
        width = max(500, event.width - 67)
        for column, portion in zip(self.tree["columns"], (0.045, 0.215, 0.135, 0.112, 0.10, 0.092, 0.085, 0.108, 0.108)):
            self.tree.column(column, width=round(width * portion), minwidth=42)
        self.status.configure(wraplength=max(300, event.width - 54))
        self.heading.configure(wraplength=max(140, event.width - self.clock.winfo_reqwidth() - 270))
        self.resize_rows()

    def set_capacity(self, capacity):
        self.capacity = capacity
        self.resize_rows()

    def resize_rows(self, event=None):
        items = self.tree.get_children()
        first = self.tree.bbox(items[0]) if items else ()
        heading_height = first[1] if first else self.board_fonts["column"][0].metrics("linespace") + 8
        available = max(1, self.tree.winfo_height() - heading_height - 3)
        spacing = max(18, available // max(self.capacity, len(items)))
        face, target = self.board_fonts["row"]
        size = min(round(target * (self.board_scale or 1)), max(10, round(spacing * 0.64)))
        if (spacing, size) != self.row_spacing:
            self.row_spacing = (spacing, size)
            face.configure(size=-size)
            self.board_style.configure("Spectator.Treeview", rowheight=spacing)
            self.dividers.schedule()

    def refresh(self):
        title, status, clock, rows = self.read_display()
        displayed = []
        group_headers = set()
        for rank, kart, group, remaining, laps, best, last, key, set_time, set_laps, warning in rows:
            if key[0] in ("walk-in", "race") and set_time:
                time_mode = ":" in remaining
                if key not in group_headers:
                    displayed.append(("", "", group, remaining if time_mode else "", "", None, None, key, set_time, "",
                                      warning and time_mode))
                    group_headers.add(key)
                group = set_time = ""
                if time_mode:
                    remaining = ""
                if set_laps:
                    set_laps = set_laps.partition(" / ")[0]
            displayed.append((rank, kart, group, remaining, laps, best, last, key, set_time, set_laps, warning))
        rows = tuple(displayed)
        self.heading.configure(text=title)
        if clock.endswith(" laps max/min"):
            caption = "MAX / MIN LAPS"
            clock = clock.removesuffix(" laps max/min")
        elif clock.endswith(" laps done"):
            caption = "LAPS COMPLETED"
            clock = clock.removesuffix(" laps done")
        else:
            caption = "LAPS REMAINING" if clock.endswith(" laps") else "TIME REMAINING"
        self.clock_caption.configure(text=caption)
        self.clock.configure(text=clock)
        self.status.configure(text=status)
        flash = any(row[-1] for row in rows) and int(perf_counter() * 2) % 2 == 0
        if (rows, flash) != self.last_rows:
            items = self.tree.get_children()
            groups = []
            colour_by_group = {}
            for index, (rank, kart, group, remaining, laps, best, last, key, set_time, set_laps, warning) in enumerate(rows):
                colour = colour_by_group.setdefault(key, len(colour_by_group) % len(self.group_colours))
                tags = ("clock-warning" if warning and flash else f"clock-group-{colour}",)
                values = (
                    rank, kart, group, remaining, set_time, set_laps, laps, duration_text(best) if best is not None else "—",
                    duration_text(last) if last is not None else "—",
                )
                if index < len(items):
                    item = items[index]
                    self.tree.item(item, values=values, tags=tags)
                else:
                    item = self.tree.insert("", "end", values=values, tags=tags)
                groups.append((item, key))
            if len(items) > len(rows):
                self.tree.delete(*items[len(rows):])
            self.dividers.set_groups(groups)
            self.last_rows = (rows, flash)
        self.resize_rows()
        self.refresh_id = self.after(250, self.refresh)


class TrackStatusDisplay(FullscreenDisplay):
    SIGNAL_COLORS = {"Green": "#72e6a6", "Yellow": "#ffc74c", "Red": "#ff908c"}

    def __init__(self, parent, read_display):
        super().__init__(parent, read_display)
        self.title("Indoor Raceway · Track Status")
        add_venue_logo(self, pady=(14, 0))
        self.heading = self.label(29, "#f2f6fa")
        self.phase = self.label(19, "#e2e9f2")
        self.clock = self.label(76, "#ffc74c", font="Consolas")
        self.signal = self.label(29, "#ff908c")
        self.groups = self.label(21, "#e2e9f2", expand=True)
        self.bind("<Configure>", self.resize_status, add="+")
        self.add_fullscreen_controls()
        self.refresh()

    def label(self, size, color, font="Segoe UI", expand=False):
        label = tk.Label(self, font=(font, size, "bold"), fg=color, bg="#101723", justify="center")
        label.pack(fill="x", expand=expand, padx=24, pady=4)
        return label

    def resize_status(self, event):
        if event.widget is not self:
            return
        scale = spectator_scale(event.width, event.height)
        for widget, family, size in (
            (self.heading, "Segoe UI", 42), (self.phase, "Segoe UI", 29),
            (self.clock, "Consolas", 112), (self.signal, "Segoe UI", 42), (self.groups, "Segoe UI", 32),
        ):
            widget.configure(font=(family, -round(size * scale), "bold"), wraplength=max(340, event.width - 48))

    def refresh(self):
        name, phase, clock, signal, groups = self.read_display()
        self.heading.configure(text=name)
        self.phase.configure(text=phase)
        self.clock.configure(text=clock)
        self.signal.configure(text=f"Race Control signal · {signal.upper()}",
                              fg=self.SIGNAL_COLORS.get(signal, "#e2e9f2"))
        self.groups.configure(text="\n".join(groups))
        self.refresh_id = self.after(250, self.refresh)
