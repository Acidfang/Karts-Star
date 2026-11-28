from math import ceil
from datetime import timedelta
from pixel_timer_frame import display_countdown_snapshot, race_display_text


ACTIVE_RACE = ("Running", "Paused", "Countdown", "Waiting for pass")
FLASH_STEP = 0.5
FLASH_DURATION = 3.0
GROUP_INTRO = 2.0
GROUP_SLOT = 12.0


def countdown_deadline(timer):
    minutes = timer.get("minutes", timer.get("session_minutes"))
    return timer["start_time"] + timedelta(minutes=minutes, seconds=timer.get("paused_seconds", 0))


def countdown_remaining(timer, now):
    if timer["start_time"] is None:
        return timedelta(minutes=timer["minutes"])
    return countdown_deadline(timer) - (timer.get("paused_at") or now)


def set_countdown_running(timer, action, now):
    if timer["start_time"] is not None and countdown_remaining(timer, now) <= timedelta(0):
        raise ValueError("This countdown has ended.")
    if action == "start":
        if timer["start_time"] is None:
            timer.update(start_time=now, held=False)
        elif paused := timer.get("paused_at"):
            timer["paused_seconds"] = timer.get("paused_seconds", 0) + max(0, (now - paused).total_seconds())
            timer["paused_at"] = None
            return True
    elif action == "stop":
        if timer["start_time"] is None:
            timer["held"] = True
        elif timer.get("paused_at") is None:
            timer["paused_at"] = now
    elif action == "arm" and timer["start_time"] is None:
        timer.update(held=False, armed_at=now)
    else:
        raise ValueError("That clock control is unavailable.")
    return False


class SessionCountdownDisplay:
    def __init__(self):
        self.running_groups = set()
        self.race_id = None
        self.race_status = None
        self.flash_started = None
        self.cycle_sources = ()
        self.group_codes = {}
        self.cycle_started = 0.0
        self.group_slot, self.group_intro, self.finish_flash = GROUP_SLOT, GROUP_INTRO, FLASH_DURATION

    def configure(self, rules):
        self.group_slot = rules["cycle_seconds"]
        self.group_intro = rules["intro_seconds"]
        self.finish_flash = rules["finish_flash_seconds"]
        self.cycle_sources = ()

    @staticmethod
    def group_reading(race, candidate):
        milliseconds, source, name, paused = candidate
        return {**race, "status": "Paused" if paused else "Running", "phase": name,
                "seconds": (milliseconds + 999) // 1000, "remaining_ms": milliseconds,
                "start_seconds": None, "lap_target": 0, "timer_source": source}

    def flash_lap_finish(self, steady, finished, age):
        if not 0 <= age < self.finish_flash:
            return steady
        return {**finished, "blank": int(age / FLASH_STEP) % 2 == 1,
                "flash_text": race_display_text(finished), "flash_elapsed_ms": round(age * 1000),
                "flash_duration_ms": round(self.finish_flash * 1000), "flash_step_ms": round(FLASH_STEP * 1000),
                "continuing_timer": steady.get("continuing_timer") or display_countdown_snapshot(steady)}

    def cycle(self, readings, preferred, counter):
        sources = tuple(readings)
        if sources != self.cycle_sources:
            self.cycle_sources = sources
            self.cycle_started = counter
            self.cycle_order = (preferred, *(source for source in sources if source != preferred))
            self.group_codes = {source: code for source, code in self.group_codes.items() if source in readings}
            available = iter(sorted(set(range(1, 100)) - set(self.group_codes.values())))
            for source in sources:
                if source not in self.group_codes:
                    self.group_codes[source] = next(available)
        if len(sources) < 2:
            return readings[preferred]
        elapsed = counter - self.cycle_started
        slot = int(elapsed / self.group_slot)
        source = self.cycle_order[slot % len(sources)]
        code = self.group_codes[source]
        reading = {**readings[source], "phase": f"{readings[source]['phase']} · GP:{code:02d}"}
        intro = elapsed % self.group_slot
        if intro >= self.group_intro:
            return reading
        return {**reading, "group_code": code, "blank": int(intro / FLASH_STEP) % 2 == 1,
                "flash_text": f"GP:{code:02d}", "flash_elapsed_ms": round(intro * 1000),
                "flash_duration_ms": round(self.group_intro * 1000), "flash_step_ms": round(FLASH_STEP * 1000),
                "continuing_timer": display_countdown_snapshot(reading)}

    def select(self, race, groups, now, counter, *, race_live, rotate=False):
        running = []
        for key, group in groups.items():
            if not group["finished"] and group["start_time"] is not None:
                milliseconds = ceil(countdown_remaining(group, now).total_seconds() * 1000)
                if milliseconds > 0:
                    running.append((milliseconds, key, group["name"], bool(group.get("paused_at"))))

        running_keys = {key for _, key, _, _ in running}
        race_in_use = race_live and race["status"] in ACTIVE_RACE
        groups_advancing = any(not candidate[3] for candidate in running)
        race_advancing = race_in_use and race["status"] in ("Running", "Countdown")
        eligible_groups = [candidate for candidate in running
                           if not candidate[3] or not (groups_advancing or race_advancing)]
        race_eligible = race_in_use and (not groups_advancing or race_advancing)
        manual_in_use = race.get("manual_clock") and race["status"] in ACTIVE_RACE and not running
        race_finished = (race["session_id"] == self.race_id and self.race_status in ACTIVE_RACE
                         and race["status"] == "Finished")
        continuing = race_in_use or running or manual_in_use
        if continuing and (race_finished or self.running_groups - running_keys):
            self.flash_started = counter
        self.running_groups = running_keys
        self.race_id, self.race_status = race["session_id"], race["status"] if race_in_use else None

        reading = race
        if not continuing:
            reading = {**race, "status": "Ready", "phase": "No live timer", "seconds": 0, "remaining_ms": 0,
                       "start_seconds": None, "lap_target": 0, "track_idle": True}
        if eligible_groups:
            candidate = min(eligible_groups, key=lambda group: group[0])
            milliseconds = candidate[0]
            phase_milliseconds = race.get("remaining_ms", race["seconds"] * 1000)
            can_compare = not race["lap_target"] and race["start_seconds"] is None
            if not race_eligible or (can_compare and milliseconds < phase_milliseconds):
                reading = self.group_reading(race, candidate)
        if self.flash_started is not None:
            elapsed = counter - self.flash_started
            if continuing and elapsed < self.finish_flash:
                return {**reading, "status": "Finished", "phase": "Session complete",
                        "blank": int(elapsed / FLASH_STEP) % 2 == 1,
                        "flash_elapsed_ms": round(elapsed * 1000),
                        "flash_duration_ms": round(self.finish_flash * 1000),
                        "flash_step_ms": round(FLASH_STEP * 1000),
                        "continuing_timer": display_countdown_snapshot(reading)}
            self.flash_started = None
        if rotate and eligible_groups and not reading["lap_target"] and reading["start_seconds"] is None:
            timed = {candidate[1]: self.group_reading(race, candidate) for candidate in eligible_groups}
            if race_eligible and not race["lap_target"] and race["status"] in ("Running", "Paused"):
                timed[race["session_id"]] = race
            if len(timed) > 1 and len(timed) <= 99:
                return self.cycle(timed, reading.get("timer_source", race["session_id"]), counter)
        self.cycle_sources = ()
        if not running:
            self.group_codes.clear()
        return reading
