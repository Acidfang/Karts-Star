import base64
from bisect import bisect_right
from dataclasses import asdict, dataclass, replace
from itertools import accumulate
from io import BytesIO
from math import acos, floor, hypot, isfinite, pi
from pathlib import Path
from statistics import median
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from spectator_display import FullscreenDisplay, add_venue_logo


@dataclass(frozen=True)
class PitArea:
    name: str
    x: float
    y: float
    length: float
    width: float

    def __post_init__(self):
        if (not self.name.strip() or not 0 <= self.x < 1 or not 0 <= self.y < 1
                or not 0 < self.length <= 1 - self.x + 1e-9
                or not 0 < self.width <= 1 - self.y + 1e-9):
            raise ValueError("Keep each named pit area inside the track footprint.")


@dataclass(frozen=True)
class AlternatePath:
    name: str
    split: int
    merge: int
    points: tuple = ()

    def follows_coil(self, point_count):
        return (0 <= self.split < point_count and 0 <= self.merge < point_count
                and self.split != self.merge and (self.merge == 0 or self.split < self.merge))


def interpolate_track_widths(points, widths, aspect):
    samples = [index for index, width in enumerate(widths) if width is not None]
    if not samples:
        return ()
    if len(samples) == 1:
        return (widths[samples[0]],) * len(points)
    lengths = [hypot((end[0] - start[0]) * aspect, end[1] - start[1])
               for start, end in zip(points, points[1:] + points[:1])]
    result = list(widths)
    for start, end in zip(samples, samples[1:] + [samples[0] + len(points)]):
        steps = [index % len(points) for index in range(start, end)]
        distance = sum(lengths[index] for index in steps)
        first, last = widths[start], widths[end % len(points)]
        travelled = 0
        for index in steps:
            result[index] = first + (last - first) * (travelled / distance if distance else 0)
            travelled += lengths[index]
    return tuple(result)


@dataclass(frozen=True)
class TrackLayout:
    points: tuple
    sector_seconds: tuple
    reference_seconds: float
    aspect: float = 1.6
    length: float | None = None
    width: float | None = None
    track_widths: tuple = ()
    pits: tuple = ()
    corner_slowdown: float = 45
    coils: tuple = ()
    paths: tuple = ()
    active_path: int | None = None

    def __post_init__(self):
        if (not 3 <= len(self.points) <= 250 or len(self.points) != len(self.sector_seconds)
                or not isfinite(self.reference_seconds) or not 5 <= self.reference_seconds <= 300
                or not isfinite(self.aspect) or not 0.05 <= self.aspect <= 20
                or any(not 0 <= value <= 1 for point in self.points for value in point)):
            raise ValueError("Draw at least 3 points and use a reference lap from 5 to 300 seconds.")
        if any(length < 0.001 for length in self.segment_lengths()):
            raise ValueError("Separate any neighbouring points that overlap.")
        if self.length is not None or self.width is not None:
            if (self.length is None or self.width is None or not 1 <= self.length <= 10000
                    or not 1 <= self.width <= 10000 or abs(self.aspect - self.length / self.width) > 1e-9):
                raise ValueError("Enter valid footprint dimensions in metres.")
        if self.track_widths and (len(self.track_widths) != len(self.points) or self.width is None
                                  or any(width is not None and not 0.1 <= width <= min(self.length, self.width)
                                         for width in self.track_widths)):
            raise ValueError("Set track widths in metres within the footprint.")
        if not 0 <= self.corner_slowdown <= 80 or (self.coils and len(self.coils) != len(self.points)):
            raise ValueError("Set the maximum corner slowdown between 0 and 80 percent.")
        for path in self.paths:
            if (not path.name.strip() or not path.follows_coil(len(self.points))
                    or any(not 0 <= value <= 1 for point in path.points for value in point)):
                raise ValueError("Alternate paths must join two loop points without bypassing the start / finish coil.")
        if self.active_path is not None and not 0 <= self.active_path < len(self.paths):
            raise ValueError("Choose an existing path for live timing.")
        self.schedule()
        if self.active_path is not None:
            self.timing_route()

    def timing_route(self):
        if self.active_path is None:
            return self
        path = self.paths[self.active_path]
        points = (*self.points[:path.split+1], *path.points, *(self.points[path.merge:] if path.merge else ()))
        sectors = (*self.sector_seconds[:path.split], *((None,) * (len(path.points)+1)),
                   *(self.sector_seconds[path.merge:] if path.merge else ()))
        return TrackLayout(points, sectors, self.reference_seconds, self.aspect, corner_slowdown=self.corner_slowdown)

    def segment_lengths(self):
        return tuple(hypot((end[0] - start[0]) * self.aspect, end[1] - start[1])
                     for start, end in zip(self.points, self.points[1:] + self.points[:1]))

    def schedule(self):
        lengths = self.segment_lengths()
        speeds = self.speed_factors()
        weights_by_distance = tuple(length * 2 / (speeds[index] + speeds[(index+1) % len(speeds)])
                                    for index, length in enumerate(lengths))
        manual = [seconds for seconds in self.sector_seconds if seconds is not None]
        if any(not isfinite(seconds) or seconds <= 0 for seconds in manual):
            raise ValueError("Sector travel times must be positive.")
        auto_distance = sum(weight for weight, seconds in zip(weights_by_distance, self.sector_seconds) if seconds is None)
        remaining = self.reference_seconds - sum(manual)
        if auto_distance and remaining <= 0:
            raise ValueError("Leave part of the reference lap available for automatic sectors.")
        weights = tuple(seconds if seconds is not None else remaining * length / auto_distance
                        for length, seconds in zip(weights_by_distance, self.sector_seconds))
        total = sum(weights)
        return (0, *accumulate(weight / total for weight in weights))

    def speed_factors(self):
        vectors = tuple(((end[0] - start[0]) * self.aspect, end[1] - start[1])
                        for start, end in zip(self.points, self.points[1:] + self.points[:1]))
        factors = []
        for index, (dx, dy) in enumerate(vectors):
            prev_x, prev_y = vectors[index - 1]
            cosine = (prev_x*dx + prev_y*dy) / (hypot(prev_x, prev_y) * hypot(dx, dy))
            turn = acos(max(-1, min(1, cosine))) / pi
            factors.append(1 - turn * self.corner_slowdown / 100)
        return tuple(factors)


def estimate_position(points, schedule, age, recent_laps, reference_seconds, speeds=()):
    if age < 0:
        return None
    usable = [lap for lap in recent_laps[-5:] if max(3, reference_seconds * 0.35) <= lap <= reference_seconds * 3]
    pace = reference_seconds
    if usable:
        typical = median(usable)
        latest = min(max(usable[-1], typical * 0.8), typical * 1.2)
        pace = (typical + latest) / 2
    if age > pace * 1.3:
        return None
    progress = min(age / pace, 0.995)
    sector = bisect_right(schedule, progress) - 1
    fraction = (progress - schedule[sector]) / (schedule[sector + 1] - schedule[sector])
    if speeds:
        entry, exit = speeds[sector], speeds[(sector + 1) % len(points)]
        fraction *= (2 * entry + (exit - entry) * fraction) / (entry + exit)
    start, end = points[sector], points[(sector + 1) % len(points)]
    return (start[0] + (end[0] - start[0]) * fraction, start[1] + (end[1] - start[1]) * fraction,
            age >= pace)


class TrackCanvas(tk.Canvas):
    def __init__(self, parent):
        super().__init__(parent, bg="#101723", highlightthickness=0, width=720, height=450)

    def viewport(self, aspect):
        padding = min(80, max(16, min(self.winfo_width(), self.winfo_height()) * 0.24))
        width, height = max(1, self.winfo_width() - padding), max(1, self.winfo_height() - padding)
        height = min(height, width / aspect)
        width = height * aspect
        return (self.winfo_width() - width) / 2, (self.winfo_height() - height) / 2, width, height

    def project(self, point, aspect):
        x, y, width, height = self.viewport(aspect)
        return x + point[0] * width, y + point[1] * height

    def draw_route(self, points, aspect, *, editing=False, selected=None,
                   widths=(), footprint_width=None, pits=(), selected_pit=None, coils=(),
                   paths=(), active_path=None, selected_path=None):
        self.delete("route")
        pixels = [self.project(point, aspect) for point in points]
        if editing:
            x, y, width, height = self.viewport(aspect)
            self.create_rectangle(x, y, x + width, y + height, dash=(4, 4), outline="#95a5b8", tags="route")
        for index, pit in enumerate(pits):
            left, top = self.project((pit.x, pit.y), aspect)
            right, bottom = self.project((pit.x + pit.length, pit.y + pit.width), aspect)
            color = "#ffd15a" if selected_pit == index else "#67c8ad"
            self.create_rectangle(left, top, right, bottom, fill="#164239", outline=color, width=2, tags="route")
            if selected_pit == index:
                self.create_rectangle(right-5, bottom-5, right+5, bottom+5, fill=color, tags="route")
            self.create_text((left + right) / 2, (top + bottom) / 2, text=pit.name, width=max(1, right-left-6),
                             fill="#e4f4ef", font=("Segoe UI", 10, "bold"), tags="route")
        if len(points) >= 2:
            edges = list(zip(pixels, pixels[1:] + (pixels[:1] if len(points) > 2 else [])))
            if widths and footprint_width:
                scale = self.viewport(aspect)[3] / (2 * footprint_width)
                radii = [max(5, width * scale) for width in widths]
            else:
                radii = [7 if editing else 13] * len(points)
            self.draw_track_surface(edges, pixels, radii, "#344656")
            self.draw_tyres(pixels, radii, closed=len(points) > 2)
            for index, path in enumerate(paths):
                if max(path.split, path.merge) >= len(points):
                    continue
                bends = [self.project(point, aspect) for point in path.points]
                branch = [pixels[path.split], *bends, pixels[path.merge]]
                radius = min(radii[path.split], radii[path.merge])
                branch_edges = tuple(zip(branch, branch[1:]))
                self.draw_track_surface(branch_edges, branch, [radius] * len(branch),
                                        "#48664e" if active_path == index else "#35414d")
                self.draw_tyres(branch, [radius] * len(branch), closed=False)
                self.create_line(*(value for point in branch for value in point), dash=(5, 5),
                                 fill="#a6f0aa" if active_path == index else "#a1b6c9", width=2, tags="route")
                if editing and selected_path == index:
                    for x, y in bends:
                        self.create_oval(x-5, y-5, x+5, y+5, fill="#a6f0aa", outline="#101723", tags="route")
            for index, (start, end) in enumerate(edges):
                color = "#ffd15a" if selected == index else "#273548"
                self.create_line(*start, *end, width=2, fill=color, capstyle="round", tags="route")
                x, y = start[0] * 0.35 + end[0] * 0.65, start[1] * 0.35 + end[1] * 0.65
                if hypot(end[0] - start[0], end[1] - start[1]) > 20:
                    self.create_line(x, y, x + (end[0] - start[0]) * 0.12, y + (end[1] - start[1]) * 0.12,
                                     fill="#e4ebf4" if index != selected else "#101723", width=2, arrow="last",
                                     tags="route")
        if editing:
            for index, (x, y) in enumerate(pixels):
                color = "#ffd15a" if selected == index else "#dbe5f0"
                self.create_oval(x-5, y-5, x+5, y+5, fill=color, outline="#101723", tags="route")
        if pixels:
            for index, name in enumerate(coils):
                if index and name:
                    x, y = pixels[index]
                    self.create_rectangle(x-5, y-5, x+5, y+5, fill="#80d9ed", outline="#101723", tags="route")
                    self.create_text(x, y-18, text=name, font=("Segoe UI", 9, "bold"),
                                     fill="#a9eafb", tags="route")
            x, y = pixels[0]
            self.create_rectangle(x-6, y-6, x+6, y+6, fill="#ffffff", outline="#101723", tags="route")
            self.create_text(x, y-19, text="START / FINISH COIL", font=("Segoe UI", 10, "bold"),
                             fill="white", tags="route")

    def draw_track_surface(self, edges, pixels, radii, color):
        for index, ((x, y), (end_x, end_y)) in enumerate(edges):
            length = hypot(end_x-x, end_y-y)
            if not length:
                continue
            nx, ny = (y-end_y) / length, (end_x-x) / length
            start_radius, end_radius = radii[index], radii[(index+1) % len(radii)]
            self.create_polygon(x+nx*start_radius, y+ny*start_radius, end_x+nx*end_radius, end_y+ny*end_radius,
                                end_x-nx*end_radius, end_y-ny*end_radius, x-nx*start_radius, y-ny*start_radius,
                                fill=color, tags="route")
        for (x, y), radius in zip(pixels, radii):
            self.create_oval(x-radius, y-radius, x+radius, y+radius, fill=color, outline="", tags="route")

    def draw_tyres(self, points, radii, *, closed):
        if len(points) < 2:
            return
        edges = list(zip(points, points[1:] + (points[:1] if closed else [])))
        normals = []
        for (x, y), (end_x, end_y) in edges:
            length = hypot(end_x-x, end_y-y)
            normals.append(((y-end_y)/length, (end_x-x)/length) if length else (0, 0))
        for side_sign in (-1, 1):
            border = []
            for index, (x, y) in enumerate(points):
                incoming = normals[index-1] if index or closed else normals[0]
                outgoing = normals[index] if index < len(normals) else normals[-1]
                nx, ny = incoming[0] + outgoing[0], incoming[1] + outgoing[1]
                magnitude = hypot(nx, ny)
                if magnitude < 0.05:
                    nx, ny = outgoing
                    magnitude = 1
                border.append((x + side_sign * nx/magnitude * radii[index],
                               y + side_sign * ny/magnitude * radii[index]))
            for (x, y), (end_x, end_y) in zip(border, border[1:] + (border[:1] if closed else [])):
                length = hypot(end_x-x, end_y-y)
                tyres = max(1, round(length / 8))
                for index in range(tyres):
                    fraction = (index + 0.5) / tyres
                    tx, ty = x + (end_x-x)*fraction, y + (end_y-y)*fraction
                    self.create_oval(tx-4.5, ty-4.5, tx+4.5, ty+4.5, fill="#202a34", outline="#9aa7b3", tags="route")
                    self.create_oval(tx-1.7, ty-1.7, tx+1.7, ty+1.7, fill="#0e141c", outline="", tags="route")


class TrackEditor(ttk.Frame):
    def __init__(self, parent, layout, image_data, reference_seconds, save_draft, draft=None, read_walk=None):
        super().__init__(parent)
        self.save_draft = save_draft
        self.unlocked = False
        self.saved_draft = None
        self.saved_image = None
        self.points = list(layout.points) if layout else []
        self.sectors = list(layout.sector_seconds) if layout else []
        self.widths = list(layout.track_widths or (None,) * len(self.points)) if layout else []
        self.coils = list(layout.coils or ("",) * len(self.points)) if layout else []
        self.pits = list(layout.pits) if layout else []
        self.paths = list(layout.paths) if layout else []
        self.active_path = layout.active_path if layout else None
        self.aspect = layout.aspect if layout else 1.6
        self.length_m = layout.length if layout else None
        self.width_m = layout.width if layout else None
        self.selected = None
        self.selected_pit = None
        self.selected_path = None
        self.dragging = False
        self.pit_drag = None
        self.path_drag = None
        self.selected_bend = None
        self.image_data = None
        self.reference_image = None
        self.scaled_image = None
        self.trace_points = tk.BooleanVar(value=not self.points)
        tools = ttk.Frame(self, padding=(6, 6))
        tools.pack(fill="x")
        for label, command in (
            ("Starter Loop", self.start_loop), ("Import Trace PNG", self.import_image),
            ("Insert Point", self.insert_point), ("Reverse", self.reverse_direction),
            ("Set Start / Finish", self.set_start), ("Add Pit", self.add_pit),
        ):
            button = ttk.Button(tools, text=label, command=command)
            button.pack(side="left", padx=(0, 5))
            if command == self.start_loop:
                self.starter_button = button
        self.lock_button = ttk.Button(tools, text="Unlock Track", command=self.toggle_lock)
        self.lock_button.pack(side="right")
        self.walk_button = ttk.Button(tools, text="Review Walk", command=lambda: self.review_walk(read_walk()))
        if read_walk is not None:
            self.walk_button.pack(side="right", padx=5)
        status_bar = ttk.Frame(self, padding=(6, 0, 6, 4))
        status_bar.pack(fill="x")
        ttk.Checkbutton(status_bar, text="Trace Points", variable=self.trace_points).pack(side="left")
        self.status = tk.StringVar(value="Track locked")
        ttk.Label(status_bar, textvariable=self.status).pack(side="left", padx=8)
        workspace = ttk.Frame(self)
        workspace.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.inspector = ttk.Notebook(workspace)
        self.inspector.pack(side="right", fill="y", padx=(6, 0))
        self.track_fields = ttk.Frame(self.inspector, padding=7)
        self.point_fields = ttk.Frame(self.inspector, padding=7)
        self.pit_fields = ttk.Frame(self.inspector, padding=7)
        self.path_fields = ttk.Frame(self.inspector, padding=7)
        for tab, label in ((self.track_fields, "Track"), (self.point_fields, "Point"),
                           (self.pit_fields, "Pit"), (self.path_fields, "Paths")):
            self.inspector.add(tab, text=label)
        self.canvas = TrackCanvas(workspace)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", self.redraw_background)
        self.canvas.bind("<Button-1>", self.select_or_add)
        self.canvas.bind("<B1-Motion>", self.move_point)
        self.canvas.bind("<ButtonRelease-1>", self.stop_drag)
        self.canvas.bind("<Button-3>", self.show_point_menu)
        self.canvas.bind("<Delete>", lambda event: self.delete_selected())
        self.point_menu = tk.Menu(self.canvas, tearoff=False)

        self.length = tk.StringVar(value="" if self.length_m is None else f"{self.length_m:g}")
        self.width = tk.StringVar(value="" if self.width_m is None else f"{self.width_m:g}")
        self.reference = tk.StringVar(value=f"{layout.reference_seconds if layout else reference_seconds:g}")
        self.slowdown = tk.StringVar(value=f"{layout.corner_slowdown if layout else 45:g}")
        for row, (label, variable) in enumerate((("Length (m)", self.length), ("Width (m)", self.width),
                                                ("Reference lap (s)", self.reference), ("Corner slowdown (%)", self.slowdown))):
            self.field(self.track_fields, row, label, variable)
        ttk.Button(self.track_fields, text="Apply Dimensions", command=self.apply_dimensions).grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.sector = tk.StringVar()
        self.point_width = tk.StringVar()
        self.coil = tk.StringVar()
        self.sector_label = tk.StringVar(value="Select a loop point")
        ttk.Label(self.point_fields, textvariable=self.sector_label).grid(row=0, column=0, columnspan=2, sticky="w")
        self.point_entries = tuple(self.field(self.point_fields, row, label, variable) for row, (label, variable)
                                   in enumerate((("Track width (m)", self.point_width), ("Sector time (s)", self.sector),
                                                 ("Coil name", self.coil)), 1))
        for entry in self.point_entries:
            entry.bind("<Return>", self.apply_point)
        self.point_actions = self.edit_actions(self.point_fields, 4, self.apply_point, self.delete_point)
        ttk.Label(self.point_fields, text="Blank width and sector values\nare calculated from the loop.").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))

        self.pit_values = [tk.StringVar() for _ in range(5)]
        self.pit_entries = tuple(self.field(self.pit_fields, row, title, variable) for row, (title, variable)
                                 in enumerate(zip(("Name", "Left (m)", "Top (m)", "Length (m)", "Width (m)"), self.pit_values)))
        self.pit_actions = self.edit_actions(self.pit_fields, 5, self.apply_pit, self.delete_pit)
        self.path_picker = ttk.Combobox(self.path_fields, state="readonly", width=23)
        self.path_picker.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.path_picker.bind("<<ComboboxSelected>>", self.pick_path)
        self.path_name = tk.StringVar(value="Alternate path")
        self.field(self.path_fields, 1, "Name", self.path_name)
        self.anchors = []
        for row, label in ((2, "Split at"), (3, "Merge at")):
            ttk.Label(self.path_fields, text=label).grid(row=row, column=0, sticky="w")
            anchor = ttk.Combobox(self.path_fields, state="readonly", width=12)
            anchor.grid(row=row, column=1, sticky="ew", pady=2)
            self.anchors.append(anchor)
        ttk.Button(self.path_fields, text="Add / Update", command=self.apply_path).grid(row=4, column=0, sticky="w")
        ttk.Button(self.path_fields, text="Delete Path", command=self.delete_path).grid(row=4, column=1, sticky="e")
        self.timing_path = tk.BooleanVar()
        ttk.Checkbutton(self.path_fields, text="Use for live timing", variable=self.timing_path,
                        command=self.choose_timing_path).grid(row=5, column=0, columnspan=2, sticky="w")
        ttk.Label(self.path_fields, text="Click to add bends. Drag to adjust.").grid(
            row=6, column=0, columnspan=2, sticky="w")
        if draft is not None:
            self.restore_draft(draft)
        self.sync_selection()
        if image_data:
            self.load_image(image_data)
        self.disable_controls()
        self.after(450, self.autosave)

    def disable_controls(self):
        self.disabled_controls = []

        def visit(parent):
            for widget in parent.winfo_children():
                if (isinstance(widget, (ttk.Button, ttk.Checkbutton, ttk.Entry, ttk.Combobox))
                        and widget not in (self.lock_button, self.walk_button) and not widget.instate(("disabled",))):
                    self.disabled_controls.append(widget)
                    widget.state(("disabled",))
                visit(widget)

        visit(self)

    def toggle_lock(self):
        if self.unlocked:
            if not self.commit_draft():
                return
            self.unlocked = False
            self.disable_controls()
            self.lock_button.configure(text="Unlock Track")
        else:
            self.unlocked = True
            for widget in self.disabled_controls:
                widget.state(("!disabled",))
            self.lock_button.configure(text="Lock Track")
            self.status.set("Drag points or right-click to edit. Changes save automatically.")
        self.redraw()

    def autosave(self):
        if self.unlocked:
            self.commit_draft()
        self.after(450, self.autosave)

    def review_walk(self, draft):
        if not draft:
            messagebox.showinfo("Review Walk", "Send a track walk from the Android helper first.", parent=self)
            return
        points = tuple(map(tuple, draft["points"]))
        pits = tuple(PitArea(**pit) for pit in draft["pits"])
        coils = tuple(draft["coils"])
        length, width = draft["width"], draft["height"]
        aspect = length / width
        preview = tk.Toplevel(self)
        preview.title("Review Track Walk")
        preview.transient(self.winfo_toplevel())
        canvas = TrackCanvas(preview)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<Configure>", lambda event: canvas.draw_route(points, aspect, editing=True, pits=pits, coils=coils))
        method = "GPS" if draft["method"] == "gps" else "Indoor motion sensors"
        accuracy = f" · GPS reported {draft['accuracy']:g} m accuracy" if draft["accuracy"] else ""
        ttk.Label(preview, padding=8, text=(f"{method} · Approx. {length:g} × {width:g} m · "
                  f"{draft['gap']:g} m closure error{accuracy}")).pack()

        def apply():
            try:
                layout = TrackLayout(points, (None,) * len(points), float(self.reference.get()), aspect,
                                     length, width, pits=pits, corner_slowdown=float(self.slowdown.get()), coils=coils)
            except ValueError as error:
                messagebox.showerror("Review Walk", str(error), parent=preview)
                return
            if not messagebox.askyesno("Apply Track Walk", "Replace the current outline, pits and alternate paths with this walk?",
                                       parent=preview):
                return
            editor_draft = {"points": list(points), "sectors": list(layout.sector_seconds), "widths": [None] * len(points),
                            "coils": list(coils), "pits": list(draft["pits"]), "paths": [], "active_path": None,
                            "aspect": aspect, "length_m": length, "width_m": width, "trace_points": False,
                            "fields": [f"{length:g}", f"{width:g}", self.reference.get(), self.slowdown.get()]}
            try:
                self.save_draft(editor_draft, None, layout)
            except OSError as error:
                messagebox.showerror("Review Walk", str(error), parent=preview)
                return
            self.selected = self.selected_pit = self.selected_path = self.selected_bend = None
            self.restore_draft(editor_draft)
            self.saved_draft, self.saved_image = editor_draft, None
            self.image_data = self.reference_image = self.scaled_image = None
            self.sync_selection()
            self.redraw_background()
            self.status.set("Walk applied · live map updated")
            preview.destroy()

        button = ttk.Button(preview, text="Use This Walk", command=apply)
        button.pack(pady=(0, 8))
        if not self.unlocked:
            button.state(("disabled",))
            ttk.Label(preview, text="Unlock Track to apply this walk.", padding=5).pack()
        preview.grab_set()

    def restore_draft(self, draft):
        self.points = list(map(tuple, draft["points"]))
        self.sectors = draft["sectors"]
        self.widths = draft["widths"]
        self.coils = draft["coils"]
        self.pits = [PitArea(**pit) for pit in draft["pits"]]
        self.paths = [AlternatePath(path["name"], path["split"], path["merge"], tuple(map(tuple, path["points"])))
                      for path in draft["paths"]]
        self.active_path = draft["active_path"]
        self.aspect = draft["aspect"]
        self.length_m, self.width_m = draft["length_m"], draft["width_m"]
        self.trace_points.set(draft["trace_points"])
        for field, value in zip((self.length, self.width, self.reference, self.slowdown), draft["fields"]):
            field.set(value)

    @staticmethod
    def field(parent, row, title, variable):
        ttk.Label(parent, text=title).grid(row=row, column=0, sticky="w", pady=2)
        entry = ttk.Entry(parent, textvariable=variable, width=12)
        entry.grid(row=row, column=1, sticky="ew", padx=(8, 0), pady=2)
        return entry

    @staticmethod
    def edit_actions(parent, row, apply, delete):
        save = ttk.Button(parent, text="Apply", command=apply)
        remove = ttk.Button(parent, text="Delete", command=delete)
        save.grid(row=row, column=0, sticky="w", pady=4)
        remove.grid(row=row, column=1, sticky="e", pady=4)
        return save, remove

    def start_loop(self):
        if self.points:
            return
        self.points = [(0.18, 0.24), (0.75, 0.24), (0.87, 0.42), (0.76, 0.76), (0.25, 0.76), (0.12, 0.55)]
        self.sectors = [""] * len(self.points)
        self.widths = [""] * len(self.points)
        self.coils = [""] * len(self.points)
        self.trace_points.set(False)
        self.select(0)

    def update_dimensions(self):
        length = self.length.get().strip()
        width = self.width.get().strip()
        if not length and not width:
            self.length_m = self.width_m = None
            return
        try:
            metres, across = float(length), float(width)
            if not (1 <= metres <= 10000 and 1 <= across <= 10000 and 0.05 <= metres / across <= 20):
                raise ValueError
        except ValueError:
            raise ValueError("Enter length and width from 1 to 10,000 metres with a ratio between 1:20 and 20:1.") from None
        self.length_m, self.width_m, self.aspect = metres, across, metres / across

    def apply_dimensions(self):
        try:
            self.update_dimensions()
        except ValueError as error:
            self.status.set(str(error))
            return
        self.sync_pit_fields()
        self.redraw_background()
        self.status.set("Footprint updated.")
    def load_image(self, data):
        from PIL import Image

        if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
            raise ValueError("Select a PNG image.")
        width, height = (int.from_bytes(data[index:index + 4], "big") for index in (16, 20))
        if not (1 <= width <= 4096 and 1 <= height <= 4096 and 0.25 <= width / height <= 4):
            raise ValueError("Use a PNG up to 4096 × 4096 with an aspect ratio between 1:4 and 4:1.")
        with Image.open(BytesIO(data), formats=("PNG",)) as source:
            self.reference_image = source.convert("RGBA")
        self.image_data = data
        if not self.width_m:
            self.aspect = width / height

    def import_image(self):
        file = filedialog.askopenfilename(parent=self, filetypes=[("PNG image", "*.png")])
        if not file:
            return
        try:
            path = Path(file)
            if path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("Use a PNG smaller than 8 MB.")
            self.load_image(path.read_bytes())
        except (OSError, ValueError, tk.TclError) as error:
            messagebox.showerror("Track Editor", str(error), parent=self)
            return
        self.redraw_background()

    def redraw_background(self, event=None):
        self.canvas.delete("reference")
        if self.reference_image:
            from PIL import ImageTk

            x, y, width, height = self.canvas.viewport(self.aspect)
            image = self.reference_image.resize((max(1, round(width)), max(1, round(height))))
            self.scaled_image = ImageTk.PhotoImage(image, master=self.canvas)
            self.canvas.create_image(x + width / 2, y + height / 2, image=self.scaled_image, tags="reference")
        self.redraw()

    def redraw(self):
        defined = []
        for value in self.widths:
            try:
                metres = float(value)
                defined.append(metres if self.width_m and 0.1 <= metres <= min(self.length_m, self.width_m) else None)
            except (TypeError, ValueError):
                defined.append(None)
        widths = interpolate_track_widths(self.points, defined, self.aspect)
        self.canvas.draw_route(self.points, self.aspect, editing=self.unlocked, selected=self.selected, widths=widths,
                               footprint_width=self.width_m, pits=self.pits, selected_pit=self.selected_pit,
                               coils=self.coils, paths=self.paths, active_path=self.active_path,
                               selected_path=self.selected_path)

    def point_at(self, event):
        x, y, width, height = self.canvas.viewport(self.aspect)
        return (event.x - x) / width, (event.y - y) / height

    def point_index_at(self, event, points):
        matches = []
        for index, point in enumerate(points):
            x, y = self.canvas.project(point, self.aspect)
            distance = hypot(event.x - x, event.y - y)
            if distance <= 10:
                matches.append((distance, index))
        return min(matches)[1] if matches else None

    def show_point_menu(self, event):
        if not self.unlocked:
            return "break"
        self.canvas.focus_set()
        editing_path = self.selected_path is not None and self.inspector.select() == str(self.path_fields)
        points = self.paths[self.selected_path].points if editing_path else self.points
        index = self.point_index_at(event, points)
        point = self.point_at(event)
        self.point_menu.delete(0, "end")
        if index is not None:
            def remove():
                if editing_path:
                    self.selected_bend = index
                    self.delete_selected()
                else:
                    self.select(index)
                    self.delete_point()

            self.point_menu.add_command(label="Remove point", command=remove)
        elif all(0 <= value <= 1 for value in point):
            def add():
                if editing_path:
                    self.add_path_point(event, point)
                elif len(self.points) < 2:
                    self.append_point(point)
                elif len(self.points) < 250:
                    chain = (*self.points, self.points[0]) if len(self.points) > 2 else self.points
                    self.select(self.closest_segment(event, chain))
                    self.insert_point(point)

            state = "normal" if len(points) < (80 if editing_path else 250) else "disabled"
            self.point_menu.add_command(label="Add point", command=add, state=state)
        else:
            return
        try:
            self.point_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.point_menu.grab_release()
        return "break"

    def append_point(self, point):
        self.points.append(point)
        self.sectors.append("")
        self.widths.append("")
        self.coils.append("")
        self.select(len(self.points) - 1)

    def select_or_add(self, event):
        if not self.unlocked:
            return
        self.canvas.focus_set()
        point = self.point_at(event)
        if (self.selected_path is not None and self.inspector.select() == str(self.path_fields)
                and all(0 <= value <= 1 for value in point)):
            self.start_path_drag(event, point)
            return
        pit = self.pit_at(point)
        if pit is not None and self.inspector.select() == str(self.pit_fields):
            self.start_pit_drag(pit, event, point)
            return
        index = self.point_index_at(event, self.points)
        if index is not None:
            self.select(index)
            self.dragging = True
        elif pit is not None:
            self.start_pit_drag(pit, event, point)
        elif self.trace_points.get() and len(self.points) < 250 and all(0 <= value <= 1 for value in point):
            self.append_point(point)
            self.dragging = True

    def move_point(self, event):
        if not self.unlocked:
            return
        if self.path_drag is not None:
            path = self.paths[self.selected_path]
            points = list(path.points)
            points[self.path_drag] = tuple(max(0, min(1, value)) for value in self.point_at(event))
            self.paths[self.selected_path] = replace(path, points=tuple(points))
            self.redraw()
            return
        if self.pit_drag is not None:
            resize, offset_x, offset_y = self.pit_drag
            pit = self.pits[self.selected_pit]
            x, y = self.point_at(event)
            if resize:
                pit = replace(pit, length=max(min(0.02, 1-pit.x), min(1-pit.x, x-pit.x)),
                              width=max(min(0.02, 1-pit.y), min(1-pit.y, y-pit.y)))
            else:
                pit = replace(pit, x=min(max(0, x-offset_x), 1-pit.length),
                              y=min(max(0, y-offset_y), 1-pit.width))
            self.pits[self.selected_pit] = pit
            self.sync_pit_fields()
        if self.dragging and self.selected is not None:
            self.points[self.selected] = tuple(max(0, min(1, value)) for value in self.point_at(event))
        if self.dragging or self.pit_drag is not None:
            self.redraw()

    def stop_drag(self, event):
        self.dragging = False
        self.pit_drag = None
        self.path_drag = None

    def remember_point(self):
        if self.selected is not None:
            self.sectors[self.selected] = self.sector.get().strip()
            self.widths[self.selected] = self.point_width.get().strip()
            if self.selected != 0:
                self.coils[self.selected] = self.coil.get().strip()[:48]

    def apply_point(self, event=None):
        self.remember_point()
        self.redraw()
        self.status.set("Point updated.")

    def select(self, index):
        self.remember_point()
        self.selected_pit = None
        self.selected_bend = None
        self.selected = index
        self.sync_selection()
        self.inspector.select(self.point_fields)

    def sync_selection(self):
        index = self.selected
        self.starter_button.configure(state="disabled" if self.points else "normal")
        for widget in (*self.point_entries, *self.point_actions):
            widget.configure(state="disabled" if index is None else "normal")
        if index is None:
            self.sector_label.set("Select a loop point")
        else:
            self.sector_label.set(f"Point {index + 1} to {(index + 1) % len(self.points) + 1}")
            value = self.sectors[index]
            self.sector.set("" if value is None else str(value))
            self.point_width.set("" if self.widths[index] is None else str(self.widths[index]))
            self.coil.set(self.coils[index] if index else "Start / Finish")
            if index == 0:
                self.point_entries[-1].configure(state="disabled")
        self.sync_pit_fields()
        self.sync_path_fields()
        self.redraw()

    def set_start(self):
        if self.selected is not None:
            self.remember_point()
            index = self.selected
            rotated = [replace(path, split=(path.split-index) % len(self.points),
                               merge=(path.merge-index) % len(self.points)) for path in self.paths]
            if any(not path.follows_coil(len(self.points)) for path in rotated):
                self.status.set("Choose a coil point that every alternate path passes.")
                return
            self.paths = rotated
            self.points = self.points[index:] + self.points[:index]
            self.sectors = self.sectors[index:] + self.sectors[:index]
            self.widths = self.widths[index:] + self.widths[:index]
            self.coils = self.coils[index:] + self.coils[:index]
            self.coils[0] = ""
            self.selected = 0
            self.sync_selection()

    def reverse_direction(self):
        if len(self.points) > 1:
            self.remember_point()
            self.points[1:] = reversed(self.points[1:])
            self.widths[1:] = reversed(self.widths[1:])
            self.coils[1:] = reversed(self.coils[1:])
            self.sectors.reverse()
            self.paths = [replace(path, split=-path.merge % len(self.points), merge=-path.split % len(self.points),
                                  points=path.points[::-1]) for path in self.paths]
            if self.selected is not None:
                self.selected = -self.selected % len(self.points)
            self.sync_selection()

    def insert_point(self, point=None):
        if self.selected is None or not 2 <= len(self.points) < 250:
            return
        self.remember_point()
        index = self.selected
        start, end = self.points[index], self.points[(index + 1) % len(self.points)]
        if point is None:
            point = tuple((a + b) / 2 for a, b in zip(start, end))
        self.points.insert(index + 1, point)
        try:
            half = str(float(self.sectors[index]) / 2)
        except (TypeError, ValueError):
            half = self.sectors[index]
        self.sectors[index] = half
        self.sectors.insert(index + 1, half)
        self.widths.insert(index + 1, "")
        self.coils.insert(index + 1, "")
        self.paths = [replace(path, split=path.split + (path.split > index), merge=path.merge + (path.merge > index))
                      for path in self.paths]
        self.selected = index + 1
        self.sync_selection()

    def delete_point(self):
        if self.selected is not None:
            index = self.selected
            if any(index in (path.split, path.merge) for path in self.paths):
                self.status.set("Remove the alternate path or move its split or merge before deleting this point.")
                return
            if index == 0 and self.paths:
                self.status.set("Move the start / finish coil before deleting this point.")
                return
            self.points.pop(index)
            self.sectors.pop(index)
            self.widths.pop(index)
            self.coils.pop(index)
            self.paths = [replace(path, split=path.split - (path.split > index), merge=path.merge - (path.merge > index))
                          for path in self.paths]
            if self.sectors:
                self.sectors[(index - 1) % len(self.sectors)] = ""
            self.selected = min(index, len(self.points) - 1) if self.points else None
            self.sync_selection()

    def pit_at(self, point):
        x, y = point
        for index in reversed(range(len(self.pits))):
            pit = self.pits[index]
            if pit.x <= x <= pit.x + pit.length and pit.y <= y <= pit.y + pit.width:
                return index
        if self.selected_pit is not None:
            pit = self.pits[self.selected_pit]
            end_x, end_y = self.canvas.project((pit.x + pit.length, pit.y + pit.width), self.aspect)
            x, y = self.canvas.project(point, self.aspect)
            if hypot(x - end_x, y - end_y) <= 10:
                return self.selected_pit
        return None

    def start_pit_drag(self, index, event, point):
        self.select_pit(index)
        pit = self.pits[index]
        end_x, end_y = self.canvas.project((pit.x + pit.length, pit.y + pit.width), self.aspect)
        left, top = self.canvas.project((pit.x, pit.y), self.aspect)
        handle_size = min(10, (end_x-left)/3, (end_y-top)/3)
        self.pit_drag = (hypot(event.x - end_x, event.y - end_y) <= handle_size, point[0] - pit.x, point[1] - pit.y)

    def select_pit(self, index):
        self.remember_point()
        self.selected = None
        self.selected_bend = None
        self.selected_pit = index
        self.sync_selection()
        self.inspector.select(self.pit_fields)

    def add_pit(self):
        name_index = 1
        while any(pit.name == f"Pit {name_index}" for pit in self.pits):
            name_index += 1
        offset = min((name_index-1) * 0.07, 0.35)
        self.pits.append(PitArea(f"Pit {name_index}", 0.10 + offset, 0.10, 0.20, 0.14))
        self.select_pit(len(self.pits) - 1)

    def sync_pit_fields(self):
        pit = self.pits[self.selected_pit] if self.selected_pit is not None else None
        for index, widget in enumerate(self.pit_entries):
            widget.configure(state="normal" if pit and (index == 0 or self.width_m) else "disabled")
        for widget in self.pit_actions:
            widget.configure(state="normal" if pit else "disabled")
        if pit:
            self.pit_values[0].set(pit.name)
            for variable, amount, scale in zip(self.pit_values[1:], (pit.x, pit.y, pit.length, pit.width),
                                                (self.length_m, self.width_m, self.length_m, self.width_m)):
                variable.set(f"{amount * scale:.12g}" if scale else "")

    def update_pit(self):
        if self.selected_pit is None:
            return
        pit = self.pits[self.selected_pit]
        name = self.pit_values[0].get().strip()[:48]
        if self.width_m:
            try:
                x, y, length, width = [float(variable.get()) for variable in self.pit_values[1:]]
            except ValueError:
                raise ValueError("Enter the pit position and dimensions in metres.") from None
            pit = PitArea(name, x/self.length_m, y/self.width_m, length/self.length_m, width/self.width_m)
        else:
            pit = replace(pit, name=name)
        self.pits[self.selected_pit] = pit

    def apply_pit(self):
        try:
            self.update_pit()
        except ValueError as error:
            self.status.set(str(error))
            return
        self.redraw()
        self.status.set("Pit updated. Save Track to update the live map.")

    def delete_pit(self):
        if self.selected_pit is not None:
            self.pits.pop(self.selected_pit)
            self.selected_pit = None
            self.sync_selection()

    def delete_selected(self):
        if not self.unlocked:
            return
        if self.selected_bend is not None and self.inspector.select() == str(self.path_fields):
            path = self.paths[self.selected_path]
            index = self.selected_bend
            self.paths[self.selected_path] = replace(path, points=path.points[:index] + path.points[index+1:])
            self.path_drag = None
            self.selected_bend = None
            self.redraw()
        elif self.selected_pit is not None:
            self.delete_pit()
        else:
            self.delete_point()

    def sync_path_fields(self):
        self.path_picker.configure(values=("New path", *(path.name for path in self.paths)))
        self.path_picker.current(0 if self.selected_path is None else self.selected_path + 1)
        values = ["1 · Start / Finish"] + [str(index) for index in range(2, len(self.points)+1)] if self.points else []
        for selector in self.anchors:
            selector.configure(values=values)
        if self.selected_path is None:
            self.path_name.set("Alternate path")
            for index, selector in enumerate(self.anchors):
                if len(values) > index:
                    selector.current(index)
                else:
                    selector.set("")
        else:
            path = self.paths[self.selected_path]
            self.path_name.set(path.name)
            self.anchors[0].current(path.split)
            self.anchors[1].current(path.merge)
        self.timing_path.set(self.selected_path is not None and self.active_path == self.selected_path)

    def pick_path(self, event=None):
        index = self.path_picker.current()
        self.selected_path = index-1 if index > 0 else None
        self.selected_bend = None
        self.sync_path_fields()
        self.redraw()

    def apply_path(self):
        name = self.path_name.get().strip()[:48]
        split, merge = (selector.current() for selector in self.anchors)
        points = self.paths[self.selected_path].points if self.selected_path is not None else ()
        path = AlternatePath(name, split, merge, points)
        if not name or not path.follows_coil(len(self.points)):
            self.status.set("Choose a name and a split / merge in race order that keeps the start / finish coil.")
            return False
        if self.selected_path is None:
            if len(self.paths) >= 12:
                self.status.set("Remove an existing alternate path before adding another.")
                return False
            self.selected_path = len(self.paths)
            self.paths.append(path)
        else:
            self.paths[self.selected_path] = path
        self.sync_path_fields()
        self.redraw()
        self.status.set("Path updated. Click its map to add drag points.")
        return True

    def choose_timing_path(self):
        if self.selected_path is None:
            self.timing_path.set(False)
            return
        self.active_path = self.selected_path if self.timing_path.get() else None
        self.redraw()

    def delete_path(self):
        if self.selected_path is not None:
            self.paths.pop(self.selected_path)
            if self.active_path == self.selected_path:
                self.active_path = None
            elif self.active_path is not None and self.active_path > self.selected_path:
                self.active_path -= 1
            self.selected_path = None
            self.selected_bend = None
            self.sync_path_fields()
            self.redraw()

    def start_path_drag(self, event, point):
        path = self.paths[self.selected_path]
        index = self.point_index_at(event, path.points)
        if index is None:
            index = self.add_path_point(event, point)
        self.path_drag = self.selected_bend = index

    def add_path_point(self, event, point):
        path = self.paths[self.selected_path]
        if len(path.points) >= 80:
            return None
        chain = (self.points[path.split], *path.points, self.points[path.merge])
        index = self.closest_segment(event, chain)
        self.paths[self.selected_path] = replace(path, points=(*path.points[:index], point, *path.points[index:]))
        self.selected_bend = index
        self.redraw()
        return index

    def closest_segment(self, event, chain):
        candidates = []
        for index, (start, end) in enumerate(zip(chain, chain[1:])):
            x, y = self.canvas.project(start, self.aspect)
            end_x, end_y = self.canvas.project(end, self.aspect)
            dx, dy = end_x-x, end_y-y
            length_squared = dx*dx + dy*dy
            fraction = max(0, min(1, ((event.x-x)*dx+(event.y-y)*dy) / length_squared)) if length_squared else 0
            candidates.append((hypot(event.x-x-fraction*dx, event.y-y-fraction*dy), index))
        return min(candidates)[1]

    def commit_draft(self):
        if not self.unlocked:
            return True
        self.remember_point()
        layout = None
        issue = None
        try:
            self.update_pit()
            self.update_dimensions()
            widths = tuple(float(value) if value not in (None, "") else None for value in self.widths)
            layout = TrackLayout(tuple(self.points),
                                 tuple(float(value) if value not in (None, "") else None for value in self.sectors),
                                 float(self.reference.get()), self.aspect, length=self.length_m, width=self.width_m,
                                 track_widths=widths if any(value is not None for value in widths) else (),
                                 pits=tuple(self.pits), corner_slowdown=float(self.slowdown.get()),
                                 coils=tuple(self.coils), paths=tuple(self.paths), active_path=self.active_path)
        except ValueError as error:
            issue = str(error)
        draft = {"points": list(self.points), "sectors": list(self.sectors), "widths": list(self.widths),
                 "coils": list(self.coils), "pits": [asdict(pit) for pit in self.pits],
                 "paths": [asdict(path) for path in self.paths], "active_path": self.active_path,
                 "aspect": self.aspect, "length_m": self.length_m, "width_m": self.width_m,
                 "trace_points": self.trace_points.get(),
                 "fields": [field.get() for field in (self.length, self.width, self.reference, self.slowdown)]}
        if draft == self.saved_draft and self.image_data is self.saved_image:
            return True
        try:
            self.save_draft(draft, self.image_data, layout)
        except OSError as error:
            self.status.set(str(error))
            return False
        self.saved_draft, self.saved_image = draft, self.image_data
        self.status.set("Draft saved · " + issue if issue else "Track saved · live map updated")
        return True


class TrackMapDisplay(FullscreenDisplay):
    def __init__(self, parent, read_display, read_photos):
        super().__init__(parent, read_display)
        self.read_photos = read_photos
        self.photos = {}
        self.next_photo_fetch = 0
        self.photo_codes = set()
        self.title("Indoor Raceway · Live Track Map")
        self.route_key = None
        header = tk.Frame(self, bg="#101723", padx=22, pady=12)
        header.pack(fill="x")
        add_venue_logo(header, side="left")
        self.heading = tk.Label(header, bg="#101723", fg="#f2f6fa", font=("Segoe UI", 25, "bold"))
        self.heading.pack(side="left", padx=16)
        self.clock = tk.Label(header, bg="#101723", fg="#ffc74c", font=("Consolas", 40, "bold"))
        self.clock.pack(side="right")
        self.canvas = TrackCanvas(self)
        self.canvas.pack(fill="both", expand=True)
        self.note = tk.Label(self, bg="#101723", fg="#e2e9f2", font=("Segoe UI", 14), pady=8)
        self.note.pack(fill="x")
        self.add_fullscreen_controls()
        self.refresh()

    def refresh(self):
        layout, title, clock, karts = self.read_display()
        codes = {code for _, _, _, code in karts if code}
        counter = perf_counter()
        if codes != self.photo_codes or counter >= self.next_photo_fetch:
            photos = self.read_photos(codes)
            self.photos = {
                code: self.photos[code] if code in self.photos and self.photos[code][0] == data else
                    (data, tk.PhotoImage(master=self, data=base64.b64encode(data)).subsample(2))
                for code, data in photos.items()
            }
            self.photo_codes = codes
            self.next_photo_fetch = counter + 1
        self.heading.configure(text=title)
        self.clock.configure(text=clock)
        route_key = (layout, self.canvas.winfo_width(), self.canvas.winfo_height())
        if route_key != self.route_key:
            self.route_key = route_key
            self.canvas.delete("all")
            if layout:
                self.route = layout.timing_route()
                self.schedule = self.route.schedule()
                self.speeds = self.route.speed_factors()
                widths = interpolate_track_widths(layout.points, layout.track_widths, layout.aspect)
                self.canvas.draw_route(layout.points, layout.aspect, widths=widths, footprint_width=layout.width,
                                       pits=layout.pits, coils=layout.coils, paths=layout.paths, active_path=layout.active_path)
        self.canvas.delete("kart")
        shown = 0
        if layout:
            for label, age, laps, code in karts:
                position = estimate_position(self.route.points, self.schedule, age, laps, layout.reference_seconds, self.speeds)
                if position is None:
                    continue
                px, py, waiting = position
                x, y = self.canvas.project((px, py), layout.aspect)
                color = "#aa9d80" if waiting else "#ffd15a"
                if code in self.photos:
                    _, photo = self.photos[code]
                    photo_x = min(max(x, 29), self.canvas.winfo_width() - 29)
                    photo_y = y - 44 if y >= 74 else y + 44
                    self.canvas.create_rectangle(photo_x-29, photo_y-29, photo_x+29, photo_y+29,
                                                 fill="#101723", outline=color, width=2, tags="kart")
                    self.canvas.create_image(photo_x, photo_y, image=photo, tags="kart")
                self.canvas.create_oval(x-14, y-14, x+14, y+14, fill=color, outline="#101723", width=2, tags="kart")
                self.canvas.create_text(x, y, text=label, fill="#101723", font=("Segoe UI", 11, "bold"), tags="kart")
                shown += 1
        note = "Positions estimated from start / finish crossings"
        if not layout:
            note = "Draw and save the circuit in the Track Editor tab on the timing PC."
        elif not shown:
            note = "Waiting for a recent start / finish crossing."
        elif shown != len(karts):
            note += " · Karts without a recent crossing are hidden"
        self.note.configure(text=note)
        self.refresh_id = self.after(125, self.refresh)
