from math import ceil, isfinite
from statistics import mean, median


RECENT_SESSIONS = 24
MIN_STINTS = 5
FALLBACK_TEST_SECONDS = 120


def average_max_pass_seconds(reports):
    """Average the slowest representative coil gap from each recent kart stint."""
    sessions = {}
    for report in reports:
        if report.get("session_type") == "reconstructed":
            continue
        session = report["session_id"]
        count = sum(map(len, report.get("lap_times", {}).values()))
        prior = sessions.get(session)
        if count and (prior is None or (count, report["end_time"]) > (prior[0], prior[1]["end_time"])):
            sessions[session] = (count, report)
    recent = sorted((report for _, report in sessions.values()), key=lambda report: report["end_time"], reverse=True)
    maxima = []
    for report in recent[:RECENT_SESSIONS]:
        for laps in report["lap_times"].values():
            usable = [lap for lap in laps if type(lap) in (int, float) and 5 <= lap <= 180 and isfinite(lap)]
            if len(usable) < 3:
                continue
            typical = median(usable)
            ceiling = max(typical * 1.75, typical + 10)
            continuous = [lap for lap in usable if lap <= ceiling]
            if len(continuous) >= 3:
                maxima.append(max(continuous))
    return mean(maxima) if len(maxima) >= MIN_STINTS else None


def passing_delays(average_max, rules):
    if average_max is None:
        return rules["rearm_idle_seconds"], rules["set_rearm_idle_seconds"], FALLBACK_TEST_SECONDS
    return max(15, ceil(2 * average_max)), max(15, ceil(1.5 * average_max)), max(30, ceil(3 * average_max))
