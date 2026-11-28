"""Reconstruct historical group membership from saved runs and decoder crossings."""

import argparse
from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3

from session_ids import session_reference


JOIN_WINDOW = timedelta(minutes=5)
ADJACENT_CROSSINGS = timedelta(seconds=90)


def initialize_history_groups(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS history_group_hits (
            dataset TEXT NOT NULL, hit_id INTEGER NOT NULL, result_id TEXT NOT NULL,
            PRIMARY KEY (dataset, hit_id)
        ) WITHOUT ROWID
    """)


def read_crossings(db, dataset, crossings):
    for row_id, tx, stamp, raw_stamp, reference in db.execute(
            """SELECT id, tx, pass_time, source_timestamp_text, session_key FROM hits
               WHERE source_timestamp_text IS NOT NULL AND source_timestamp_text != ''"""):
        stamp = datetime.fromisoformat(stamp)
        if "." not in raw_stamp:
            # Historical console rows use receive-time milliseconds when the coil supplied whole seconds.
            stamp = stamp.replace(microsecond=0)
        key = (stamp, tx, dataset)
        event = crossings.setdefault(key, {"stamp": stamp, "tx": tx, "dataset": dataset, "ids": [], "references": set()})
        event["ids"].append(row_id)
        if reference and ":" in reference:
            event["references"].add(reference.rsplit(":", 1)[0])


def saved_runs(db):
    by_kart = {}
    for _, payload in db.execute("SELECT result_id,result FROM completed_sessions WHERE result_id NOT LIKE 'history-group:%'"):
        report = json.loads(payload, object_hook=decode_date)
        for tx, laps in report["lap_times"].items():
            run = {
                "tx": tx, "dataset": "main", "start": report["start_time"], "end": report["end_time"],
                "reference": report["session_id"], "laps": laps, "events": [],
                "driver": report.get("driver_assignments", {}).get(tx),
                "last_scored": report.get("last_crossings", {}).get(tx),
            }
            by_kart.setdefault(tx, []).append(run)
    return by_kart


def collect_runs(crossings, confirmed):
    inferred, open_runs = [], {}
    for _, event in sorted(crossings.items()):
        tx, stamp, dataset = (event[field] for field in ("tx", "stamp", "dataset"))
        key = (dataset, tx)
        candidates = [run for run in confirmed.get(tx, ()) if dataset == "main"
                      and run["start"] - timedelta(milliseconds=1) <= stamp <= run["end"]]
        if candidates:
            run = max(candidates, key=lambda item: (item["reference"] in event["references"], item["start"]))
            run["events"].append(event)
            open_runs.pop(key, None)
            continue
        run = open_runs.get(key)
        if run is None or run["end"].date() != stamp.date() or stamp - run["end"] >= JOIN_WINDOW:
            run = {"tx": tx, "dataset": dataset, "start": stamp, "end": stamp, "laps": [], "events": []}
            open_runs[key] = run
            inferred.append(run)
        else:
            run["laps"].append((stamp - run["end"]).total_seconds())
            run["last_scored"] = stamp
        run["events"].append(event)
        run["end"] = stamp

    # Short fragments beside a saved run often contain staging or exit crossings.
    # Use them to locate the first crossing, while retaining the saved lap splits.
    separate = []
    for run in inferred:
        candidates = []
        if run["dataset"] == "main" and run["end"] - run["start"] <= ADJACENT_CROSSINGS:
            for saved in confirmed.get(run["tx"], ()):
                if not saved["events"]:
                    continue
                gap = max(saved["events"][0]["stamp"] - run["end"], run["start"] - saved["end"])
                if timedelta(0) <= gap <= ADJACENT_CROSSINGS:
                    candidates.append((gap, saved))
        if candidates:
            _, saved = min(candidates, key=lambda candidate: candidate[0])
            saved.setdefault("adjacent_events", []).extend(run["events"])
        else:
            separate.append(run)

    for runs in confirmed.values():
        for run in runs:
            if run["events"]:
                run["events"].extend(run.pop("adjacent_events", ()))
                run["events"].sort(key=lambda event: event["stamp"])
                run["start"] = run["events"][0]["stamp"]
                run["end"] = max(run["end"], run["events"][-1]["stamp"])
                separate.append(run)
    return sorted(separate, key=lambda run: (run["start"], run["dataset"], run["tx"]))


def assemble_groups(runs, kart_labels):
    groups = []
    for run in runs:
        start, tx, dataset = (run[field] for field in ("start", "tx", "dataset"))
        destination = None
        for group in reversed(groups):
            if start - group["start"] >= JOIN_WINDOW:
                break
            if group["dataset"] == dataset and start.date() == group["start"].date() and tx not in group["runs"]:
                destination = group
                break
        if destination is None:
            destination = {"start": start, "dataset": dataset, "runs": {}}
            groups.append(destination)
        destination["runs"][tx] = run

    reports, links, daily = {}, [], Counter()
    for group in groups:
        start, dataset, members = (group[field] for field in ("start", "dataset", "runs"))
        daily[start.date().isoformat()] += 1
        session_id = session_reference("H", start, stable=True)
        result_id = f"history-group:{dataset}:{session_id}"
        if result_id in reports:
            raise ValueError("Duplicate reconstructed group identifier.")
        laps = {tx: run["laps"] for tx, run in members.items()}
        reports[result_id] = {
            "result_id": result_id, "session_id": session_id, "history_dataset": dataset,
            "session_name": f"Reconstructed group {daily[start.date().isoformat()]}",
            "start_time": start, "end_time": max(run["end"] for run in members.values()),
            "join_until": start + JOIN_WINDOW, "kart_count": len(members),
            "karts": ", ".join(kart_labels[dataset].get(tx, "Unassigned") for tx in members),
            "first_crossings": {tx: run["start"] for tx, run in members.items()},
            "laps": sum(map(len, laps.values())), "lap_times": laps,
            "passes": len(members) + sum(map(len, laps.values())),
            "last_crossings": {tx: run["last_scored"] for tx, run in members.items() if run.get("last_scored")},
            "driver_assignments": {tx: run["driver"] for tx, run in members.items() if run.get("driver")},
            "source_sessions": sorted({run["reference"] for run in members.values() if "reference" in run}),
            "auto_print": False,
        }
        if dataset == "archive":
            reports[result_id]["archive_id"] = result_id
        links.extend((dataset, row_id, result_id) for run in members.values() for event in run["events"] for row_id in event["ids"])
    return reports, links, daily


def decode_date(obj):
    return datetime.fromisoformat(obj["_datetime"]) if "_datetime" in obj else obj


def encode_date(value):
    if isinstance(value, datetime):
        return {"_datetime": value.isoformat()}
    raise TypeError(f"Unexpected historical result value {type(value)}")


def reconstruct(db, archive):
    crossings = {}
    read_crossings(db, "main", crossings)
    read_crossings(archive, "archive", crossings)
    labels = {
        "main": {tx: f"Kart {number}" for tx, number in db.execute(
            """SELECT t.tx,k.kart_number FROM fleet_transponders t
               JOIN fleet_karts k ON k.pixel_id=t.pixel_kart_id WHERE t.kind='Common'""")},
        "archive": {tx: f"Kart {number}" for tx, number in archive.execute("SELECT tx,kart_number FROM demo_karts")},
    }
    reports, links, daily = assemble_groups(collect_runs(crossings, saved_runs(db)), labels)
    unique_events = len(crossings)
    if len(links) != sum(len(event["ids"]) for event in crossings.values()):
        raise ValueError("A historical crossing did not receive exactly one group.")
    for report in reports.values():
        if not all(report["start_time"] <= stamp < report["join_until"] for stamp in report["first_crossings"].values()):
            raise ValueError("A kart was grouped outside its first-crossing window.")
    return reports, links, {"groups": dict(daily), "unique_crossings": unique_events, "raw_rows": len(links)}


def rebuild(live_path, archive_path, backup_path=None):
    with closing(sqlite3.connect(live_path.resolve().as_uri() + ("?mode=rw" if backup_path else "?mode=ro"),
                                 uri=True, timeout=5)) as db, closing(sqlite3.connect(
            archive_path.resolve().as_uri() + "?mode=ro", uri=True)) as archive:
        if backup_path:
            with backup_path.open("xb"):
                pass
            with closing(sqlite3.connect(backup_path)) as backup:
                db.backup(backup)
                if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("The database backup could not be verified.")
        db.execute("BEGIN IMMEDIATE" if backup_path else "BEGIN")
        with db:
            reports, links, summary = reconstruct(db, archive)
            if backup_path:
                initialize_history_groups(db)
                db.execute("DELETE FROM history_group_hits")
                db.execute("DELETE FROM completed_sessions WHERE result_id LIKE 'history-group:%'")
                db.executemany("INSERT INTO completed_sessions (result_id,result) VALUES (?,?)",
                               ((key, json.dumps(report, default=encode_date)) for key, report in reports.items()))
                db.executemany("INSERT INTO history_group_hits VALUES (?,?,?)", links)
        return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("live", type=Path)
    cli.add_argument("archive", type=Path)
    cli.add_argument("--apply-with-backup", type=Path)
    args = cli.parse_args()
    print(json.dumps(rebuild(args.live, args.archive, args.apply_with_backup), indent=2))
