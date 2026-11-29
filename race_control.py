from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from math import ceil
import re
from threading import Lock
from time import perf_counter, time
from uuid import uuid4

from session_ids import session_reference


RACE_FORMATS = {"Standard": (), "Enduro": ("Warm-up",), "Grand Prix": ("Practice", "Qualifying"), "Competition": ()}
DEFAULT_LAP_TARGET = 10
DEFAULT_GRAND_PRIX_SETS = 3
DEFAULT_GRAND_PRIX_FINAL_LAPS = 15
PREPARATION_MINUTES = {"Warm-up": 5, "Practice": 5, "Qualifying": 5}
SPEED_PRESETS = {"speed1": 2100, "speed2": 2500, "speed3": 3000, "speed4": 4000}
FINISH_RED_SECONDS = 60
DECODER_SETTLE_SECONDS = 6


def booking_group_name(ids):
    return " + ".join(f"#{booking_id}" for booking_id in ids)


def driver_names(text):
    names = (name.strip() for name in re.split(r"[,;\n]+", text))
    return tuple(dict.fromkeys(name for name in names if name))


@dataclass(frozen=True)
class Phase:
    name: str
    minutes: int
    laps: int = 0
    clock_seconds: int | None = None
    set_number: int = 0
    scheduled_laps: int = 0


def lap_set_plan(count, default, overrides=""):
    if type(count) is not int or not 1 <= count <= 999 or type(default) is not int or not 1 <= default <= 999:
        raise ValueError("Set the number of sets and laps per set from 1 to 999.")
    fields = overrides.split(",") if overrides.strip() else []
    if len(fields) > count:
        raise ValueError("Enter at most one lap override per set.")
    try:
        laps = [int(value.strip()) if value.strip() else default for value in fields]
    except ValueError:
        raise ValueError("Use comma-separated lap counts from 1 to 999.") from None
    if any(not 1 <= value <= 999 for value in laps):
        raise ValueError("Use comma-separated lap counts from 1 to 999.")
    return (*laps, *([default] * (count - len(laps))))


def grand_prix_plan(count, default, overrides="", final=DEFAULT_GRAND_PRIX_FINAL_LAPS):
    if type(final) is not int or not 1 <= final <= 999:
        raise ValueError("Set the final from 1 to 999 laps.")
    return (*lap_set_plan(count, default, overrides), final)


def trim_laps_after(laps, last_crossing, cutoff):
    while laps and last_crossing > cutoff:
        last_crossing -= timedelta(seconds=laps.pop())
    return last_crossing


class RaceControl:
    def __init__(self):
        self.lock = Lock()
        self.clock_offset = time() - perf_counter()
        self.phase_key = uuid4().hex
        self.session_id = session_reference("R", datetime.now())
        self.booking_key = None
        self.booking_ids = ()
        self.series_id = uuid4().hex
        self.kart_names = {}
        self.upcoming_bookings = {}
        self.name = "Open session"
        self.finished_name = None
        self.renamed = False
        self.drivers = ()
        self.driver_profiles = {}
        self.driver_assignments = {}
        self.lap_karts = ()
        self.lap_roster_manual = False
        self.previous_lap_karts = ()
        self.completed_set_laps = {}
        self.timed_karts = ()
        self.leg_number = 1
        self.format = "Standard"
        self.phases = (Phase("Race", 15),)
        self.index = 0
        self.status = "Ready"
        self.auto_start_since = perf_counter()
        self.clock_held = False
        self.manual_clock = False
        self.signal = "Red"
        self.slowdown = False
        self.target = "All karts"
        self.targets = ("All karts",)
        self.speed_settings = {"All karts": "normal"}
        self.pending_until = None
        self.red_until = None
        self.remaining = 900
        self.clock_elapsed = 0.0
        self.started_at = 0.0
        self.passes = {}
        self.lap_times = {}
        self.last_scored = {}
        self.rebase_crossing = {}
        self.entry_groups = {}
        self.entry_after = {}
        self.retired_karts = ()
        self.lap_reset_at = None
        self.phase_start = None
        self.set_finished_at = None
        self.accept_finish_crossings = False
        self.between_set_last_crossing = None
        self.completed_timed_reports = []
        self.leader_laps = 0

    @property
    def phase(self):
        return self.phases[self.index]

    def load(self, name, race_format, minutes, laps=0, drivers="", profiles=None, set_laps=(), preparation=None,
             *, booking_key=None, timed_runs=1, booking_ids=()):
        with self.lock:
            self._expire(perf_counter())
            self._load(name, race_format, minutes, laps, drivers, profiles, set_laps, preparation,
                       booking_key=booking_key, timed_runs=timed_runs, booking_ids=booking_ids)

    def _load(self, name, race_format, minutes, laps, drivers="", profiles=None, set_laps=(), preparation=None,
              *, booking_key=None, timed_runs=1, booking_ids=()):
        if self.status not in ("Ready", "Finished"):
            raise ValueError("Finish the current phase before loading another session.")
        if race_format == "Competition" and laps < 1:
            raise ValueError("Set a lap target for the competition race.")
        final = race_format == "Grand Prix"
        if set_laps and (not laps or minutes or not (2 if final else 1) <= len(set_laps) <= (1000 if final else 999)
                         or any(type(value) is not int or not 1 <= value <= 999 for value in set_laps)):
            raise ValueError("Each set requires 1 to 999 laps.")
        if not set_laps and not laps and minutes < 1:
            raise ValueError("Set a duration for Time Mode.")
        if set_laps:
            race_phases = tuple(Phase("Final" if final and index == len(set_laps) else f"Set {index}", 0, value,
                                      set_number=index, scheduled_laps=value)
                                for index, value in enumerate(set_laps, 1))
        elif timed_runs > 1 and not laps:
            race_phases = tuple(Phase(f"Race {index}", minutes) for index in range(1, timed_runs + 1))
        else:
            race_phases = (Phase("Race", 0 if laps else minutes, laps),)
        if preparation is None:
            labels = () if set_laps and final else RACE_FORMATS[race_format]
            preparation = {label: PREPARATION_MINUTES[label] for label in labels}
        phases = tuple(Phase(label, preparation[label]) for label in RACE_FORMATS[race_format]
                       if preparation.get(label, 0) > 0)
        self.name = name
        self.renamed = False
        self.booking_key = booking_key
        self.booking_ids = tuple(booking_ids)
        self.series_id = uuid4().hex
        self.drivers = driver_names(drivers)
        self.driver_profiles = dict(profiles or {})
        self.driver_assignments = {}
        self.lap_karts = ()
        self.lap_roster_manual = False
        self.previous_lap_karts = ()
        self.completed_set_laps = {}
        self.timed_karts = ()
        self.leg_number = 1
        self.format = race_format
        self.phases = (*phases, *race_phases)
        self.index = 0
        self._prepare()

    def _prepare(self):
        self.finished_name = None
        self.phase_key = uuid4().hex
        self.session_id = session_reference("R", datetime.now())
        self.remaining = self.phase.clock_seconds if self.phase.clock_seconds is not None else self.phase.minutes * 60
        self.clock_elapsed = 0.0
        self.status = "Ready"
        self.auto_start_since = perf_counter()
        self.clock_held = False
        self.manual_clock = False
        self.signal = "Red"
        self.slowdown = False
        self.target = "All karts"
        self.speed_settings = {"All karts": "normal"}
        self.pending_until = None
        self.red_until = None
        self.passes = {}
        self.lap_times = {}
        self.last_scored = {}
        self.rebase_crossing = {}
        self.entry_groups = {}
        self.entry_after = {}
        self.retired_karts = ()
        self.lap_reset_at = None
        self.phase_start = None
        self.set_finished_at = None
        self.accept_finish_crossings = False
        self.between_set_last_crossing = None
        self.leader_laps = 0

    def configure_targets(self, kart_numbers):
        with self.lock:
            self.targets = ("All karts", *(f"Kart {number}" for number in kart_numbers))
            if self.target not in self.targets:
                self.target = "All karts"
            self.speed_settings = {target: value for target, value in self.speed_settings.items() if target in self.targets}
            self.slowdown = any(value != "normal" for value in self.speed_settings.values())

    def configure_kart_names(self, names):
        with self.lock:
            self.kart_names = dict(names)

    def walk_in_phase(self, transponders=()):
        with self.lock:
            self._expire(perf_counter())
            if (self.status in ("Ready", "Running", "Paused")
                    and any(tx in self.lap_karts or tx in self.timed_karts
                            or (self.status != "Ready" and tx in self.passes) for tx in transponders)):
                raise ValueError("A selected kart is already in the shared race. Choose a kart that has yet to cross.")
            return self.phase_key

    def configure_bookings(self, bookings):
        with self.lock:
            self.upcoming_bookings = {
                selection: (start, runs, ids, label, arguments)
                for selection, start, runs, ids, *arguments, label in bookings
            }

    def assign_driver(self, tx, name, profile_id, phase):
        with self.lock:
            self._expire(perf_counter())
            if phase != self.phase_key or self.status not in ("Ready", "Running", "Paused"):
                raise ValueError("The race changed or finished. Select a current kart.")
            if name:
                self.driver_assignments[tx] = {"name": name, "profile_id": profile_id}
                if profile_id:
                    self.driver_profiles[profile_id] = name
            else:
                self.driver_assignments.pop(tx, None)

    def driver_roster(self):
        with self.lock:
            return self.drivers, self.driver_profiles.copy(), self.driver_assignments.copy()

    def link_driver(self, profile_id, name, phase):
        with self.lock:
            self._expire(perf_counter())
            if phase != self.phase_key or self.status not in ("Ready", "Running", "Paused"):
                raise ValueError("Load or select a current race before linking this driver.")
            self.driver_profiles[profile_id] = name

    def set_lap_karts(self, kart_ids, phase):
        self.set_race_karts(kart_ids, phase)

    def set_race_karts(self, kart_ids, phase):
        with self.lock:
            if phase != self.phase_key or self.status != "Ready":
                raise ValueError("Choose the race karts before starting.")
            if not kart_ids:
                raise ValueError("Select at least one kart for the race clock.")
            if self.phase.laps:
                self.lap_karts = tuple(dict.fromkeys(kart_ids))
                self.lap_roster_manual = True
            else:
                self.timed_karts = tuple(dict.fromkeys(kart_ids))

    def change_race_kart(self, incoming, outgoing, phase, label, assigned_at):
        with self.lock:
            self._expire(perf_counter())
            between_sets = (self.status == "Finished" and self.phase.set_number
                            and self.index + 1 < len(self.phases))
            if phase != self.phase_key or (self.status not in ("Ready", "Running", "Paused") and not between_sets):
                raise ValueError("This race is no longer accepting karts.")
            roster = self.lap_karts if self.phase.laps else self.timed_karts or tuple(self.passes)
            if incoming in roster or incoming in self.passes or (outgoing is not None and
                    (outgoing not in roster or outgoing in self.retired_karts)):
                raise ValueError("The race roster changed. Open Kart Swap again.")
            updated = (tuple(incoming if tx == outgoing else tx for tx in roster) if outgoing is not None
                       else (*roster, incoming))
            if self.phase.laps:
                self.lap_karts = updated
            else:
                self.timed_karts = updated
            self.retired_karts = tuple(tx for tx in self.retired_karts if tx != incoming)
            self.entry_groups[incoming] = label
            self.entry_after[incoming] = assigned_at
            if outgoing is not None:
                self.retired_karts = (*self.retired_karts, outgoing)
                for mapping in (self.passes, self.lap_times, self.last_scored, self.driver_assignments, self.completed_set_laps):
                    if outgoing in mapping:
                        mapping[incoming] = mapping.pop(outgoing)
                self.entry_groups.pop(outgoing, None)
                self.entry_after.pop(outgoing, None)
                self.rebase_crossing.pop(outgoing, None)
                if incoming in self.passes:
                    self.rebase_crossing[incoming] = True

    @property
    def auto_lap_roster(self):
        return self.phase.laps > 0 and not self.lap_roster_manual

    def rename(self, name, phase_key):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError("Enter a race name from 1 to 100 characters.")
        with self.lock:
            self._expire(perf_counter())
            if phase_key != self.phase_key or (self.status == "Finished" and self.index + 1 == len(self.phases)):
                raise ValueError("This race has finished or changed.")
            self.name = name.strip()
            self.renamed = True

    def rename_entry_group(self, old_name, name, phase_key):
        with self.lock:
            if phase_key != self.phase_key:
                raise ValueError("The race phase changed.")
            for tx, label in self.entry_groups.items():
                if label == old_name:
                    self.entry_groups[tx] = name

    def edit_lap_targets(self, targets, *, phase_key, expected_plan):
        if not targets or any(type(laps) is not int or not 1 <= laps <= 999 for laps in targets):
            raise ValueError("Enter 1 to 999 laps per kart.")
        with self.lock:
            if phase_key != self.phase_key or expected_plan != self.phases or not self.phase.laps:
                raise ValueError("The race settings changed. Reopen Race Settings and try again.")
            if self.phase.set_number:
                self._edit_set_targets(targets)
            elif len(targets) == 1:
                self._validate_lap_target_change(targets[0])
                phases = list(self.phases)
                phases[self.index] = replace(self.phase, laps=targets[0])
                self.phases = tuple(phases)
            else:
                if self.status not in ("Ready", "Running", "Paused") or len(targets) > 999:
                    raise ValueError("Add sets to an active lap race, up to 999 sets.")
                self._validate_lap_target_change(targets[0])
                self.phases = (*self.phases[:self.index], *(
                    Phase(f"Set {index}", 0, laps, set_number=index, scheduled_laps=laps)
                    for index, laps in enumerate(targets, 1)
                ))
            if (self.status in ("Running", "Paused") and self.lap_karts
                    and any(tx not in self.retired_karts and self.lap_target_met(tx) for tx in self.lap_karts)):
                self._finish(perf_counter(), reached_target=True)

    def _validate_lap_target_change(self, target):
        if target == self.phase.laps:
            return
        if self.status not in ("Ready", "Running", "Paused"):
            raise ValueError("This phase is complete. Edit an upcoming set instead.")
        if self.leader_laps >= self.phase.laps or target < self.leader_laps:
            raise ValueError("Keep the current target once a kart has reached it, and keep all scored laps.")

    def _edit_set_targets(self, targets):
        final = self.phases[-1].name == "Final"
        if not (2 if final else 1) <= len(targets) <= (1000 if final else 999):
            raise ValueError("Enter 1 to 999 sets.")
        current = self.phase.set_number - 1
        offset = self.index - current
        if current >= len(targets) or (final and
                (current == len(targets) - 1) != (self.phase.name == "Final")):
            raise ValueError("Keep the current set or final in the plan.")
        if tuple(targets[:current]) != tuple(phase.laps for phase in self.phases[offset:self.index]):
            raise ValueError("Keep the lap targets for completed sets.")
        self._validate_lap_target_change(targets[current])
        upcoming = tuple(
            Phase("Final" if final and index == len(targets) - 1 else f"Set {index + 1}", 0, laps,
                  set_number=index + 1, scheduled_laps=laps)
            for index, laps in enumerate(targets) if index >= current
        )
        self.phases = (*self.phases[:self.index], *upcoming)

    def select_kart(self, target):
        with self.lock:
            if target not in self.targets:
                raise ValueError("This kart has no unambiguous active shutdown assignment.")
            self.target = target

    def set_open_default(self, minutes, *, clear_override=False):
        with self.lock:
            if self.name != "Open session" or len(self.phases) != 1 or self.phase.laps:
                return
            clock = self.phase.clock_seconds
            if clear_override and self.status in ("Ready", "Finished"):
                clock = None
            if self.phase.minutes == minutes and self.phase.clock_seconds == clock:
                return
            self.phases = (replace(self.phase, minutes=minutes, clock_seconds=clock),)
            if self.status == "Ready" and clock is None:
                self.remaining = minutes * 60

    def _finish(self, now, deadline=None, reached_target=False, crossing=None):
        self.set_finished_at = crossing or self.wall_time(now if deadline is None else deadline)
        self.accept_finish_crossings = deadline is not None or reached_target
        self.status = "Finished"
        self.signal = "Red"
        self.red_until = now + FINISH_RED_SECONDS
        report = self._finished_report(self.set_finished_at)
        if report is not None:
            report["auto_print"] = deadline is not None or reached_target or bool(self.phase.set_number)
            self.completed_timed_reports.append(report)
        if self.index == len(self.phases) - 1:
            self.finished_name, self.name = self.name, "Open session"

    def finish_kart(self, tx, phase):
        with self.lock:
            now = perf_counter()
            self._expire(now)
            roster = self.lap_karts if self.phase.laps else self.timed_karts or self.passes
            if (phase != self.phase_key or self.status not in ("Running", "Paused")
                    or tx not in roster or tx in self.retired_karts
                    or (self.phase.laps and self.lap_target_met(tx))):
                raise ValueError("This kart's race has already ended.")
            self.retired_karts = (*self.retired_karts, tx)
            self.lap_times.setdefault(tx, [])
            if all(kart in self.retired_karts or (self.phase.laps and self.lap_target_met(kart)) for kart in roster):
                self._apply("finish", now)

    def reset_current_laps(self, phase, expected_set, reset_at):
        with self.lock:
            now = perf_counter()
            self._expire(now)
            if (phase != self.phase_key or expected_set != (self.phase.set_number or 1)
                    or not self.phase.laps or self.status not in ("Running", "Paused")):
                raise ValueError("The current lap set changed or finished.")
            self.passes.clear()
            self.lap_times.clear()
            self.last_scored.clear()
            self.rebase_crossing.clear()
            self.leader_laps = 0
            self.lap_reset_at = reset_at
            self.phase_start = reset_at
            self.started_at = now

    def transfer_timed_kart(self, tx, phase, earlier_passes):
        with self.lock:
            now = perf_counter()
            self._expire(now)
            roster = self.timed_karts or tuple(self.passes)
            if (self.phase.laps or phase != self.phase_key or self.status not in ("Running", "Paused")
                    or tx not in roster or tx in self.retired_karts):
                raise ValueError("This kart is no longer in the timed race.")
            driver = self.driver_assignments.get(tx, {})
            self.retired_karts = (*self.retired_karts, tx)
            earlier_laps = [(later[0] - first[0]).total_seconds() for first, later in zip(earlier_passes, earlier_passes[1:])]
            if earlier_laps:
                last, event_key = earlier_passes[-1]
                self.passes[tx] = (last, len(earlier_laps), event_key, min(earlier_laps), earlier_laps[-1])
                self.lap_times[tx] = earlier_laps
                self.last_scored[tx] = last
            else:
                for mapping in (self.passes, self.lap_times, self.last_scored, self.driver_assignments):
                    mapping.pop(tx, None)
            self.leader_laps = max((result[1] for kart, result in self.passes.items() if kart not in self.retired_karts),
                                  default=0)
            if all(kart in self.retired_karts for kart in roster):
                self._apply("finish", now)
            return driver

    def lap_target_met(self, tx):
        return tx in self.passes and self.passes[tx][1] >= self.phase.laps

    def _finished_report(self, end):
        if not self.lap_times or self.phase_start is None:
            return None
        laps = {tx: tuple(times) for tx, times in self.lap_times.items()}
        if self.phase.laps:
            laps.update((tx, ()) for tx in self.lap_karts if tx not in laps)
        name = self.finished_name or self.name
        booking = booking_group_name(self.booking_ids)
        if booking and self.renamed:
            name = f"{booking} · {name}"
        elif booking:
            name = booking
        label = f"{name} / {self.phase.name}"
        if self.phase.laps and not self.phase.set_number:
            label += f" · Leg {self.leg_number}"
        return {
            "session_id": self.session_id,
            "session_name": label,
            **({"booking_key": self.booking_key, "booking_ids": self.booking_ids}
               if self.booking_key and (self.phase.name.startswith("Race") or self.phase.set_number) else {}),
            **({"lap_series": self.series_id, "lap_set": self.phase.set_number} if self.phase.set_number else {}),
            "start_time": self.phase_start,
            "end_time": max(self.phase_start, end),
            "kart_count": len(laps),
            "lap_target": self.phase.laps,
            "lap_times": laps,
            "lap_tally": {tx: self.completed_set_laps.get(tx, 0) + len(times) for tx, times in laps.items()},
            "last_crossings": {tx: self.last_scored.get(tx, result[0])
                               for tx, result in self.passes.items() if result[1]},
            "drivers": tuple(dict.fromkeys((*self.drivers, *self.driver_profiles.values(),
                                          *(driver["name"] for driver in self.driver_assignments.values())))),
            "driver_assignments": {tx: driver for tx, driver in self.driver_assignments.items() if tx in laps},
            "driver_profiles": self.driver_profiles.copy(),
        }

    def recover_finished_report(self):
        with self.lock:
            if self.status != "Finished" or not self.passes:
                return None
            end = self.set_finished_at or max(result[0] for result in self.passes.values())
            return self._finished_report(end)

    def _begin(self, now):
        if self.phase_start is None:
            self.phase_start = self.wall_time(now)
        self.started_at = now
        self.status = "Running"
        self.pending_until = None

    @staticmethod
    def wall_time(counter):
        return datetime.now() - timedelta(seconds=perf_counter() - counter)

    def take_timed_reports(self):
        with self.lock:
            self._expire(perf_counter())
            cutoff = datetime.now() - timedelta(seconds=DECODER_SETTLE_SECONDS)
            ready = [report for report in self.completed_timed_reports if report["end_time"] <= cutoff]
            self.completed_timed_reports = [report for report in self.completed_timed_reports if report["end_time"] > cutoff]
            return ready

    def save_state(self):
        with self.lock:
            return deepcopy({
                **{key: getattr(self, key) for key in (
                    "name", "finished_name", "renamed", "format", "index", "status", "signal", "slowdown", "target", "speed_settings", "phase_key", "booking_key",
                    "booking_ids",
                    "remaining", "clock_elapsed", "passes", "lap_times", "leader_laps", "phase_start", "completed_timed_reports", "session_id", "series_id",
                    "drivers", "driver_profiles", "driver_assignments", "clock_held", "last_scored", "rebase_crossing",
                    "lap_karts", "lap_roster_manual", "previous_lap_karts", "completed_set_laps", "set_finished_at",
                    "accept_finish_crossings",
                    "entry_groups", "entry_after", "lap_reset_at",
                    "between_set_last_crossing", "timed_karts", "leg_number", "retired_karts", "manual_clock",
                )},
                "phases": [asdict(phase) for phase in self.phases],
                **{key: getattr(self, key) + self.clock_offset if getattr(self, key) is not None else None
                   for key in ("started_at", "pending_until", "red_until", "auto_start_since")},
            })

    def restore_state(self, saved):
        with self.lock:
            for key, value in saved.items():
                if key == "phases":
                    phases = (Phase(**phase) for phase in value)
                    value = tuple(replace(phase, minutes=0, clock_seconds=None) if phase.laps else phase for phase in phases)
                elif key in ("started_at", "pending_until", "red_until", "auto_start_since") and value is not None:
                    value -= self.clock_offset
                setattr(self, key, value)
            if self.status == "Finished" and self.index == len(self.phases) - 1 and self.name != "Open session":
                self.finished_name, self.name = self.name, "Open session"
            if "lap_roster_manual" not in saved:
                self.lap_roster_manual = bool(self.lap_karts)
            if "manual_clock" not in saved:
                self.manual_clock = self.status in ("Running", "Paused") and not self.passes
            if self.target not in self.targets:
                self.target = "All karts"
            if self.status in ("Countdown", "Waiting for pass"):
                self.status = "Ready"
                self.pending_until = None
            if self.status == "Ready" and self.auto_start_since is None and not self.clock_held:
                self.auto_start_since = perf_counter()
            if self.phase.laps and not self.lap_karts and self.passes:
                self.lap_karts = tuple(self.passes)
            if self.phase.laps:
                self.remaining = 0
            if "clock_elapsed" not in saved and not self.phase.laps and self.phase_start:
                if self.status == "Running":
                    self.clock_elapsed = max(0, self.started_at + self.clock_offset - self.phase_start.timestamp())
                elif self.status == "Paused":
                    self.clock_elapsed = max(0, (self.phase.clock_seconds or self.phase.minutes * 60) - self.remaining)

    def _expire(self, now):
        if self.status == "Running" and not self.phase.laps and now - self.started_at >= self.remaining:
            deadline = self.started_at + self.remaining
            self.clock_elapsed += self.remaining
            self.remaining = 0
            self._finish(now, deadline=deadline)

    def _apply(self, command, now):
        match command:
            case "start" if self.status in ("Ready", "Paused"):
                if self.phase.laps and not self.lap_karts and not self.auto_lap_roster:
                    raise ValueError("Select the karts entered in the lap race.")
                if not self.phase.laps and self.remaining <= 0:
                    raise ValueError("Set a time before starting the clock.")
                if self.status == "Ready" and not self.phase.laps:
                    self.manual_clock = True
                self.clock_held = False
                if self.status == "Paused":
                    self.rebase_crossing = dict.fromkeys(self.passes, True)
                    for tx, entry in self.passes.items():
                        if entry[1]:
                            self.last_scored.setdefault(tx, entry[0])
                self._begin(now)
            case "pause" if self.status == "Ready":
                if self.clock_held and not self.phase.laps and self.remaining <= 0:
                    raise ValueError("Set a time before arming the clock.")
                self.clock_held = not self.clock_held
                if not self.clock_held:
                    self.auto_start_since = now
            case "pause" if self.status == "Running":
                if not self.phase.laps:
                    self.clock_elapsed += now - self.started_at
                    self.remaining = max(0, self.remaining - (now - self.started_at))
                self.status = "Paused"
            case "hold" if self.status in ("Running", "Paused"):
                if self.status == "Running":
                    self._apply("pause", now)
                self.signal = "Red"
                self.red_until = None
            case "finish" if self.status in ("Running", "Paused"):
                if self.status == "Running" and not self.phase.laps:
                    self.clock_elapsed += now - self.started_at
                    self.remaining = max(0, self.remaining - (now - self.started_at))
                self._finish(now)
            case "reset":
                if self.status in ("Running", "Paused"):
                    self._finish(now)
                if self.auto_lap_roster:
                    self.previous_lap_karts = tuple(self.lap_karts)
                    self.lap_karts = ()
                self._prepare()
            case _ if command.startswith("clock:"):
                self._edit_clock(command[6:], now)
            case _ if command.startswith("allotted:") and self.status in ("Running", "Paused"):
                self._edit_clock(command[9:], now, allotted=True)
            case "next" | "next-leg" if (self.status == "Finished" and self.index + 1 < len(self.phases)
                                        and (command == "next" or self.phase.set_number)):
                previous_set = self.phase.set_number
                if previous_set:
                    for tx, times in self.lap_times.items():
                        self.completed_set_laps[tx] = self.completed_set_laps.get(tx, 0) + len(times)
                self.index += 1
                if self.phase.set_number:
                    if previous_set:
                        self.driver_assignments = {}
                    if self.format == "Grand Prix":
                        self.previous_lap_karts = tuple(self.lap_karts or self.timed_karts)
                        if not self.lap_roster_manual:
                            self.lap_karts = ()
                    elif not previous_set and not self.lap_karts:
                        self.lap_karts = self.timed_karts
                self._prepare()
            case "next-leg" if self.status == "Finished" and self.phase.laps and not self.phase.set_number:
                self.leg_number += 1
                self.driver_assignments = {}
                self._prepare()
            case _ if command.startswith("set-laps:") and self.status == "Ready" and self.phase.laps:
                value = command.removeprefix("set-laps:")
                if not re.fullmatch(r"[0-9]{1,3}", value) or not 1 <= int(value) <= 999:
                    raise ValueError("Enter 1 to 999 laps for this set.")
                phases = list(self.phases)
                phases[self.index] = replace(self.phase, laps=int(value),
                                             scheduled_laps=self.phase.scheduled_laps or self.phase.laps)
                self.phases = tuple(phases)
            case _ if command.startswith("booking:") and command[8:] in self.upcoming_bookings:
                start, runs, ids, _, arguments = self.upcoming_bookings[command[8:]]
                self._load(*arguments, booking_key=start, timed_runs=runs, booking_ids=ids)
            case "green" | "yellow" | "red":
                self.signal = command.title()
                self.red_until = None
            case _ if command.startswith("target:") and command[7:] in self.targets:
                self.target = command[7:]
            case "slow" | "normal" | "stop-karts" | "speed1" | "speed2" | "speed3" | "speed4":
                setting = "speed1" if command == "slow" else command
                if self.target == "All karts":
                    self.speed_settings = {self.target: setting}
                else:
                    self.speed_settings[self.target] = setting
                self.slowdown = any(value != "normal" for value in self.speed_settings.values())
            case _:
                raise ValueError("That control is unavailable in the current phase.")

    def _edit_clock(self, value, now, *, allotted=False):
        if self.phase.laps or self.status not in ("Ready", "Running", "Paused", "Finished"):
            raise ValueError("Select a timed phase to edit its clock.")
        if not value.isascii() or not value.isdecimal() or len(value) > 5 or not 0 <= int(value) <= 59_999:
            raise ValueError("Set the clock to between 00:00 and 999:59.")
        seconds = int(value)
        if self.status == "Finished":
            if not seconds:
                raise ValueError("Enter a duration greater than zero for the next clock.")
            self._prepare()
        if self.status == "Ready":
            if seconds:
                phases = list(self.phases)
                phases[self.index] = replace(self.phase, clock_seconds=seconds)
                self.phases = tuple(phases)
            else:
                self.clock_held = True
        elif self.status == "Running":
            self.clock_elapsed += now - self.started_at
            self.started_at = now
        if allotted:
            seconds = max(0, seconds - self.clock_elapsed)
        self.remaining = seconds
        if (self.status == "Running" or allotted) and not seconds:
            self._finish(now, deadline=now)

    def snapshot(self, command=None, include_standings=False, mobile=False, expected_phase=None, expected_target=None,
                 *, expected_statuses=None):
        with self.lock:
            now = perf_counter()
            self._expire(now)
            if command is not None:
                if expected_phase is not None and expected_phase != self.phase_key:
                    raise ValueError("The race phase changed. Check the current phase and try again.")
                if expected_target is not None and expected_target != self.target:
                    raise ValueError("The selected kart changed. Check the target and try again.")
                if expected_statuses is not None and self.status not in expected_statuses:
                    raise ValueError("The race clock changed or ended. Check Live Timing and try again.")
                self._apply(command, now)
            seconds = self.remaining
            if self.status == "Running" and not self.phase.laps:
                seconds -= now - self.started_at
            state = {
                "name": self.name, "format": self.format, "phase": self.phase.name,
                "session_id": self.session_id, "phase_key": self.phase_key,
                "phase_index": self.index + 1, "phase_count": len(self.phases),
                "set_number": self.phase.set_number,
                "set_count": self.phases[-1].set_number - (self.phases[-1].name == "Final"),
                "set_final": self.phase.name == "Final",
                "scheduled_laps": self.phase.scheduled_laps or self.phase.laps,
                "next_label": ("Final" if self.index + 1 < len(self.phases) and self.phases[self.index + 1].name == "Final" else "Next Set")
                if self.phase.set_number else ("Next Leg" if self.phase.laps else "Next phase"),
                "can_advance": self.status == "Finished" and (self.index + 1 < len(self.phases)
                                                             or bool(self.phase.laps and not self.phase.set_number)),
                "status": self.status, "signal": self.signal, "slowdown": self.slowdown,
                "clock_held": self.clock_held,
                "manual_clock": self.manual_clock and not self.phase.laps and self.status in ("Running", "Paused"),
                "leg": self.leg_number,
                "seconds": max(0, ceil(seconds)), "laps": self.leader_laps, "lap_target": self.phase.laps,
                "remaining_ms": max(0, ceil(seconds * 1000)),
                "allotted_seconds": 0 if self.phase.laps else round(self.clock_elapsed + self.remaining),
                "mode": "laps" if self.phase.laps else "time",
                "race_karts": self.lap_karts if self.phase.laps else self.timed_karts,
                "retired_karts": self.retired_karts,
                "clock_edit_seconds": (0 if self.phase.laps else max(0, ceil(seconds))
                                       if seconds > 0 and self.status != "Finished"
                                       else self.phase.clock_seconds or self.phase.minutes * 60),
                "start_seconds": max(0, ceil(self.pending_until - now)) if self.pending_until is not None else None,
                "signal_blinking": self.red_until is not None and now < self.red_until,
                "kart_target": self.target,
                "kart_targets": self.targets,
                "speed_setting": self.speed_settings.get(self.target, self.speed_settings["All karts"]),
            }
            if self.phase.laps:
                progress = {tx: self.passes[tx][1] if tx in self.passes else 0 for tx in self.lap_karts}
                state.update(
                    lap_karts=self.lap_karts,
                    lap_progress=progress,
                    lap_tally={tx: self.completed_set_laps.get(tx, 0) + laps for tx, laps in progress.items()},
                    auto_lap_roster=self.auto_lap_roster,
                    lap_completed=sum(tx in self.retired_karts or laps >= self.phase.laps for tx, laps in progress.items()),
                    laps_remaining=max((self.phase.laps - laps for tx, laps in progress.items()
                                        if tx not in self.retired_karts), default=0),
                )
            if not mobile:
                state["booking_key"] = self.booking_key
                state["booking_ids"] = self.booking_ids
                state["phase_start"] = self.phase_start
                state["lap_finish_at"] = self.set_finished_at if self.phase.laps and self.status == "Finished" else None
                state["phase_plan"] = self.phases
                state["driver_names_by_tx"] = {tx: driver["name"] for tx, driver in self.driver_assignments.items()}
                state["end_time"] = (
                    datetime.fromtimestamp(self.clock_offset + self.started_at + self.remaining)
                    if self.status == "Running" and not self.phase.laps else None
                )
            if include_standings or mobile:
                ordered = sorted(self.passes.items(),
                                 key=lambda item: (-item[1][1], self.last_scored.get(item[0], item[1][0]), item[0]))
            if include_standings:
                state["standings"] = [
                    (tx, result[1], result[3], result[4])
                    for tx, result in ordered
                ]
            if mobile:
                state.update({
                    "clock_edit_supported": False,
                    "driver_link_supported": True,
                    "speed_presets": SPEED_PRESETS,
                    "kart_count": len(ordered),
                    "bookings": [
                        {"start": selection, "name": args[0][:64], "format": f"{args[1]} · {label}" if selection == start else args[1]}
                        for selection, (start, _, _, label, args) in self.upcoming_bookings.items()
                    ],
                    "standings": [
                        {"kart": self.kart_names.get(tx, "Unassigned")[:48], "laps": result[1],
                         "best": result[3], "last": result[4],
                         "driver": self.driver_assignments.get(tx, {}).get("name", "")}
                        for tx, result in ordered if tx not in self.retired_karts
                    ][:64],
                })
            return state

    def rearm_lap_set(self, tx, crossing, received_monotonic, delay_seconds):
        with self.lock:
            if (self.status != "Finished" or not self.phase.set_number or self.index + 1 >= len(self.phases)
                    or tx not in self.lap_karts
                    or not self.set_finished_at):
                return False
            last = max(self.set_finished_at, self.between_set_last_crossing or self.set_finished_at)
            if crossing < last + timedelta(seconds=delay_seconds):
                if crossing > last:
                    self.between_set_last_crossing = crossing
                return False
            self._apply("next", received_monotonic)
            self.auto_start_since = received_monotonic
            return True

    def record_pass(self, transponder, pass_time, received_monotonic, event_key, allow_open_start=True,
                    lap_entry_seconds=0, allow_timed_entry=False):
        with self.lock:
            self._expire(received_monotonic)
            if (self.lap_reset_at is not None and pass_time < self.lap_reset_at) or transponder in self.retired_karts or (
                                                     transponder in self.entry_after and
                                                     pass_time < self.entry_after[transponder]):
                return False
            late = (self.status == "Finished" and self.accept_finish_crossings and self.set_finished_at
                    and pass_time <= self.set_finished_at and transponder in self.passes
                    and any(report["session_id"] == self.session_id for report in self.completed_timed_reports))
            joining = self.phase.laps and transponder not in self.lap_karts
            if joining and (not self.auto_lap_roster or lap_entry_seconds <= 0 or self.clock_held
                            or self.status not in ("Ready", "Running")
                            or self.leader_laps >= self.phase.laps
                            or (self.status == "Ready" and (self.auto_start_since is None or received_monotonic < self.auto_start_since))
                            or (self.status == "Running" and not 0 <= received_monotonic - self.started_at <= lap_entry_seconds)):
                return False
            if not self.phase.laps:
                if self.timed_karts and transponder not in self.timed_karts:
                    return False
                if not self.timed_karts and self.passes and transponder not in self.passes and not allow_timed_entry:
                    return False
                if self.status == "Paused" and not self.timed_karts and transponder not in self.passes:
                    return False
            if (
                self.status == "Ready" and not self.clock_held and self.auto_start_since is not None
                and received_monotonic >= self.auto_start_since
                and (allow_open_start or self.name != "Open session" or self.timed_karts or self.lap_karts)
            ):
                delay = max(0, (self.wall_time(received_monotonic) - pass_time).total_seconds())
                self._begin(max(self.auto_start_since, received_monotonic - delay))
                self.signal = "Green"
            if not late and (self.status != "Running" or received_monotonic < self.started_at):
                return self.status not in ("Ready", "Finished")
            entry = self.passes.get(transponder)
            if entry and self.phase.laps and entry[1] >= self.phase.laps:
                return True
            if entry and (pass_time <= entry[0] or event_key == entry[2]):
                return True
            if entry and self.rebase_crossing.pop(transponder, None):
                self.passes[transponder] = (pass_time, entry[1], event_key, entry[3], entry[4])
                return True
            if joining:
                self.lap_karts = (*self.lap_karts, transponder)
            laps = entry[1] + 1 if entry else 0
            last = (pass_time - entry[0]).total_seconds() if entry else None
            best = min(last, entry[3]) if entry and entry[3] is not None else last
            self.passes[transponder] = (pass_time, laps, event_key, best, last)
            times = self.lap_times.setdefault(transponder, [])
            if last is not None:
                times.append(last)
                self.last_scored[transponder] = pass_time
            self.leader_laps = max(self.leader_laps, laps)
            if late:
                if self.phase.laps and laps >= self.phase.laps:
                    self.set_finished_at = min(self.set_finished_at, pass_time)
                    for tx, when in tuple(self.last_scored.items()):
                        if when > self.set_finished_at:
                            self.trim_laps_at_finish(tx, self.set_finished_at)
                    self.leader_laps = max((entry[1] for entry in self.passes.values()), default=0)
                for index, report in enumerate(self.completed_timed_reports):
                    if report["session_id"] == self.session_id:
                        self.completed_timed_reports[index] = {**self._finished_report(self.set_finished_at),
                                                               "auto_print": report["auto_print"]}
                        break
            elif self.phase.laps and laps >= self.phase.laps:
                self._finish(received_monotonic, reached_target=True, crossing=pass_time)
            return True

    def trim_laps_at_finish(self, tx, cutoff):
        _, _, event, _, _ = self.passes[tx]
        times = self.lap_times[tx]
        when = trim_laps_after(times, self.last_scored[tx], cutoff)
        self.passes[tx] = (when, len(times), event, min(times, default=None), times[-1] if times else None)
        if times:
            self.last_scored[tx] = when
        else:
            self.last_scored.pop(tx, None)
