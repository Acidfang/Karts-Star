from pathlib import Path
import subprocess
from textwrap import wrap


def duration_text(seconds):
    millis = round(seconds * 1000)
    minutes, remainder = divmod(millis, 60_000)
    whole, fraction = divmod(remainder, 1000)
    return f"{minutes}:{whole:02}.{fraction:03}"


SUMMARY_KART_LIMIT = 30


def ranked_karts(session):
    start = session["start_time"]
    times = session["lap_times"]
    last_crossings = session.get("last_crossings", {})

    def rank_key(tx):
        laps = times[tx]
        crossing = last_crossings.get(tx)
        elapsed = (crossing - start).total_seconds() if crossing is not None else sum(laps)
        return -len(laps), round(elapsed * 1000), min(laps, default=float("inf")), tx

    return sorted(times, key=rank_key)


def lap_report_lines(session, kart_names, extended=False):
    start, end = session["start_time"], session["end_time"]
    times = session["lap_times"]
    drivers = ranked_karts(session)
    best_overall = min((min(laps) for laps in times.values() if laps), default=0)
    visible = drivers if extended else drivers[:SUMMARY_KART_LIMIT]
    names = {tx: " ".join(str(kart_names.get(tx, "")).split()) or "Unassigned" for tx in visible}
    kart_width = max(9, max(map(len, names.values()), default=0))
    assignments = session.get("driver_assignments", {})
    printed_drivers = {tx: " ".join(assignments.get(tx, {}).get("name", "").split()) for tx in visible}
    driver_width = min(32, max((len(name) for name in printed_drivers.values()), default=0))
    driver_heading = f" {'Driver':<{max(6, driver_width)}}" if driver_width else ""
    heading = f"{'Rank':>4} {'Kart name':<{kart_width}}{driver_heading} {'Laps':>4} {'Best':>10} {'Gap':>10} {'Average':>10}"
    unassigned = [name for name in session.get("drivers", ()) if name not in printed_drivers.values()]
    lines = [
        "INDOOR RACEWAY  /  " + ("EXTENDED LAP REPORT" if extended else "LAP TIME SUMMARY"),
        f"Session {session['session_id']}  |  {start:%d/%m/%Y %H:%M} - {end:%H:%M}"
        f"  |  {session['kart_count']} karts",
        *([session["session_name"]] if session.get("session_name") else []),
        *(wrap("Other registered drivers: " + ", ".join(unassigned), width=92) if unassigned else []),
        "Ranked by laps, then quickest elapsed time, then best lap.",
        "",
        heading,
        "-" * len(heading),
    ]
    splits = []
    for rank, tx in enumerate(visible, 1):
        laps = times[tx]
        kart = names[tx]
        best = min(laps, default=0)
        stats = (best, best - best_overall, sum(laps) / len(laps)) if laps else ()
        values = [duration_text(value) for value in stats] if stats else ["-"] * 3
        driver = printed_drivers[tx]
        name = driver if len(driver) <= 32 else driver[:31] + "…"
        driver_column = f" {name:<{max(6, driver_width)}}" if driver_width else ""
        lines.append(f"{str(rank) if laps else '-':>4} {kart:<{kart_width}}{driver_column} {len(laps):>4} "
                     + " ".join(f"{value:>10}" for value in values))
        if extended:
            splits.extend(("", f"{kart} · {driver}" if driver else kart, " Lap       Time  Cumulative"))
            cumulative = 0
            for number, lap in enumerate(laps, 1):
                cumulative += lap
                mark = " *" if lap == best else ""
                splits.append(f"{number:>4} {duration_text(lap):>10} {duration_text(cumulative):>11}{mark}")
            if not laps:
                splits.append("No complete laps recorded.")
    if len(drivers) > len(visible):
        lines.append(f"{len(drivers) - len(visible)} more karts are listed in the extended report.")
    return lines + splits


def print_lap_report(session, kart_names, extended=False, *, colour=True):
    script = Path(__file__).with_name("print_lap_report.ps1")
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    if extended:
        args.append("-Extended")
    if not colour:
        args.append("-Monochrome")
    result = subprocess.run(
        args, input="\n".join(lap_report_lines(session, kart_names, extended)), capture_output=True,
        text=True, encoding="utf-8", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise OSError(result.stderr.strip() or "Windows could not print the report.")
