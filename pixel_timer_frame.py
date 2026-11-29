import re


LAP_L = 17
LAP_P = 18


def parse_clock(text, *, allow_zero=False):
    match = re.fullmatch(r"(?:(\d{1,2}):([0-5]\d):|([0-9]{1,3}):)([0-5]\d)", text.strip(), re.ASCII)
    if not match:
        raise ValueError("Enter a time such as 15:00 or 01:15:00.")
    hours, hour_minutes, minutes, seconds = (int(value or 0) for value in match.groups())
    remaining = hours * 3600 + (hour_minutes + minutes) * 60 + seconds
    if not (0 if allow_zero else 1) <= remaining <= 59_999:
        minimum = "00:00" if allow_zero else "00:01"
        raise ValueError(f"Set the time between {minimum} and 999:59.")
    return remaining


def format_clock_seconds(seconds):
    minutes, remainder = divmod(max(0, int(seconds)), 60)
    return f"{minutes:02}:{remainder:02}"


def pixel_timer_frame(*, seconds=None, laps=None):
    """Encode a PixelIO timer or lap-counter display frame."""
    if (seconds is None) == (laps is None):
        raise ValueError("Specify seconds or laps.")
    if laps is not None:
        if not 0 <= laps <= 999:
            raise ValueError("Lap count must be between 0 and 999.")
        digits = (18, laps // 100 if laps >= 100 else 20, laps // 10 % 10, laps % 10)
    else:
        if not 0 <= seconds < 360_000:
            raise ValueError("The timer display supports up to 99 hours and 59 minutes.")
        left, right = timer_fields(seconds)
        digits = (*divmod(left, 10), *divmod(right, 10))
    return pixel_display_digits(digits)


def pixel_display_digits(digits):
    return bytes((0x67, 4, 4, 0x67, *digits, sum(digits) % 256, 0x16))


def timer_fields(seconds):
    if seconds >= 3600:
        hours, remainder = divmod(seconds, 3600)
        return hours, remainder // 60
    return divmod(seconds, 60)


def race_display_value(state):
    if state.get("lap_target") and "set_laps_completed" in state and state["start_seconds"] is None and state["phase"] != "Session complete":
        return "laps", state["set_laps_completed"]
    if state["status"] == "Finished":
        return ("laps" if state.get("lap_target") and state.get("phase") != "Session complete" else "seconds"), 0
    if state["start_seconds"] is not None:
        return "seconds", state["start_seconds"]
    if state["lap_target"]:
        return "laps", state.get("laps_remaining", max(0, state["lap_target"] - state["laps"]))
    return "seconds", state["seconds"]


def race_display_text(state):
    if state.get("blank"):
        return ""
    if state.get("flash_text"):
        return state["flash_text"]
    mode, count = race_display_value(state)
    if mode == "laps":
        if "set_laps_max" in state:
            return f"{state['set_laps_max']} / {count} laps max/min"
        return f"{count} laps done" if "set_laps_completed" in state else f"{count} laps"
    return format_clock_seconds(count)


def display_countdown_snapshot(state):
    mode, count = race_display_value(state)
    remaining = count * 1000 if mode == "seconds" else 0
    if mode == "seconds" and state["status"] == "Running" and state["start_seconds"] is None:
        remaining = state.get("remaining_ms", remaining)
    return {
        "phase": state["phase"],
        "mode": mode,
        "count": count,
        "count_up": mode == "laps" and "set_laps_completed" in state,
        "lap_max": state.get("set_laps_max") if mode == "laps" else None,
        "lap_leader": state.get("lap_leader", "") if mode == "laps" else "",
        "remaining_ms": remaining,
        "advancing": mode == "seconds" and (state["status"] == "Running" or state["start_seconds"] is not None),
    }


def serial_lap_count(state):
    mode, _ = race_display_value(state)
    if mode == "laps":
        return state.get("set_laps_max", state["laps"])
    return None


def serial_display_text(state):
    if state.get("blank"):
        return "blank"
    if (laps := serial_lap_count(state)) is not None:
        return f"LP:{laps:02}" if laps < 100 else f"L{laps}"
    return race_display_text(state) or "blank"


def race_display_frame(state):
    if state.get("blank"):
        return pixel_display_digits((20, 20, 20, 20))
    if (laps := serial_lap_count(state)) is not None:
        if laps < 100:
            return pixel_display_digits((LAP_L, LAP_P, *divmod(laps, 10)))
        return pixel_display_digits((LAP_L, laps // 100, *divmod(laps % 100, 10)))
    if code := state.get("group_code"):
        return pixel_display_digits((*divmod(code, 10), 20, 20))
    mode, count = race_display_value(state)
    return pixel_timer_frame(**{mode: count})
