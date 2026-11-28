import argparse
from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import sys

from fareharbor_import import manifest_start


TICKET_CLOCK = re.compile(r"(?<![\dx×])(?:(\d{1,2})\s*[x×]\s*)?(\d{1,3})\s*(?:-\s*)?min(?:s|utes?)?\b", re.I)
TICKET_QUANTITY = re.compile(
    r"(?<!\S)(\d+)\s+(?=(?:\d+\s*(?:-\s*)?(?:min(?:s|utes?)?|heats?|laps?)\b|"
    r"(?:adults?|juniors?|double|combo)\b))", re.I)
TICKET_CATEGORY = re.compile(r"\b(adults?|juniors?|double)\b", re.I)


def booked_ticket_clocks(tickets):
    return tuple(sorted({(int(runs or 1), int(minutes)) for text in tickets
                         for runs, minutes in TICKET_CLOCK.findall(text)
                         if int(runs or 1) > 0 and int(minutes) > 0}, key=lambda clock: (clock[1], clock[0])))


def booked_heat_count(tickets):
    heats = {int(count) for text in tickets for count in re.findall(r"\b(\d{1,3})\s*heats?\b", text, re.I)}
    return next(iter(heats)) if len(heats) == 1 and 0 not in heats else None


def booked_racer_counts(ticket_rows):
    counts = {"adult": 0, "junior": 0, "double": 0}
    total = unclassified = 0
    for tickets in ticket_rows:
        matches = list(TICKET_QUANTITY.finditer(tickets))
        if not matches or tickets[:matches[0].start()].strip():
            return None
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(tickets)
            quantity = int(match[1])
            category = TICKET_CATEGORY.search(tickets, match.end(), end)
            total += quantity
            if category:
                counts[category[1].lower().removesuffix("s")] += quantity
            else:
                unclassified += quantity
    return (counts["adult"], counts["junior"], total, unclassified) if total else None


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fareharbor_browser_sync (
        race_date TEXT PRIMARY KEY, checked_at TEXT NOT NULL, revision INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fareharbor_browser_slots (
        race_date TEXT NOT NULL, slot_start TEXT NOT NULL, title TEXT NOT NULL, minutes INTEGER NOT NULL,
        missing_once INTEGER NOT NULL DEFAULT 0, booked_count INTEGER,
        PRIMARY KEY(race_date,slot_start))""")
    if "booked_count" not in {row[1] for row in db.execute("PRAGMA table_info(fareharbor_browser_slots)")}:
        db.execute("ALTER TABLE fareharbor_browser_slots ADD COLUMN booked_count INTEGER")
    db.execute("""CREATE TABLE IF NOT EXISTS fareharbor_booking_ids (
        booking_id TEXT PRIMARY KEY, race_date TEXT NOT NULL, slot_start TEXT NOT NULL,
        contact TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '', email TEXT NOT NULL DEFAULT '',
        drivers TEXT NOT NULL DEFAULT '', tickets TEXT NOT NULL DEFAULT '')""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(fareharbor_booking_ids)")}
    for column in ("contact", "phone", "email", "drivers", "tickets"):
        if column not in columns:
            db.execute(f"ALTER TABLE fareharbor_booking_ids ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")


def driver_names(text):
    pieces = re.split(r"[,;\n]+|\s+(?:and|&)\s+", re.sub(r"\s*,?\s*\b\d{1,2}\b", "\n", text), flags=re.I)
    return ", ".join(dict.fromkeys(piece.strip(" -") for piece in pieces
                                  if any(char.isalpha() for char in piece)))[:500]


def summarize(day, records, default):
    groups = {}
    for record in records:
        title = record["title"].strip()
        if not title or not isinstance(record["count"], int) or record["count"] < 1:
            raise ValueError("The Manifest returned an invalid booked session.")
        clocks = re.split(r"\s+[-\u2013\u2014]\s+", record["time"], maxsplit=1)
        start = manifest_start(clocks[0], day, "%d/%m/%Y")
        minutes = default
        if len(clocks) == 2:
            end = manifest_start(clocks[1], day, "%d/%m/%Y")
            if end < start:
                end += timedelta(days=1)
            minutes = round((end - start).total_seconds() / 60) or default
        if not 1 <= minutes <= 999 or start.date() != day:
            raise ValueError("The Manifest returned an invalid scheduled time.")
        groups.setdefault(start.strftime("%H:%M"), []).append((title, minutes))
    return {slot: (" / ".join(dict.fromkeys(title for title, _ in entries)), max(minutes for _, minutes in entries))
            for slot, entries in groups.items()}


def update_day(db, day, records, *, adopt=False):
    day_key = day.isoformat()
    with db:
        db.execute("BEGIN IMMEDIATE")
        initialize(db)
        state = db.execute("SELECT state FROM timing_app_state WHERE id=1").fetchone()
        default = json.loads(state[0]).get("default_time", 15) if state else 15
        incoming = summarize(day, records, default)
        managed = {slot: (title, minutes, missing_once) for slot, title, minutes, missing_once in db.execute(
            "SELECT slot_start,title,minutes,missing_once FROM fareharbor_browser_slots WHERE race_date=?", (day_key,))}
        protected = set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='booking_results'").fetchone():
            protected = {slot for slot, in db.execute("SELECT slot_start FROM booking_results WHERE race_date=?", (day_key,))}
        existing = {slot: (title, minutes, source_only) for slot, title, minutes, source_only in db.execute("""
            SELECT b.slot_start,b.race_name,b.race_minutes,
                   b.category='FareHarbor' AND b.drivers='' AND b.race_format='Standard' AND b.race_laps=0
                   AND b.grand_prix_sets='[]' AND b.preparation IS NULL AND NOT EXISTS (
                       SELECT 1 FROM booking_driver_profiles p WHERE p.race_date=b.race_date AND p.slot_start=b.slot_start)
            FROM race_bookings b WHERE b.race_date=?""", (day_key,))}
        changed = 0
        handled = set()
        for slot, (title, minutes, missing_once) in managed.items():
            prior = title, minutes
            row = existing.get(slot)
            if slot in protected:
                handled.add(slot)
                continue
            if not row or not row[2] or row[:2] != prior:
                # Staff edits take ownership, including a deliberate removal.
                if slot not in incoming:
                    db.execute("DELETE FROM fareharbor_browser_slots WHERE race_date=? AND slot_start=?", (day_key, slot))
                handled.add(slot)
                continue
            if slot not in incoming:
                if missing_once:
                    db.execute("DELETE FROM race_bookings WHERE race_date=? AND slot_start=?", (day_key, slot))
                    db.execute("DELETE FROM fareharbor_browser_slots WHERE race_date=? AND slot_start=?", (day_key, slot))
                    changed += 1
                else:
                    db.execute("UPDATE fareharbor_browser_slots SET missing_once=1 WHERE race_date=? AND slot_start=?",
                               (day_key, slot))
            else:
                if incoming[slot] != prior:
                    db.execute("UPDATE race_bookings SET race_name=?,race_minutes=? WHERE race_date=? AND slot_start=?",
                               (*incoming[slot], day_key, slot))
                    changed += 1
                if incoming[slot] != prior or missing_once:
                    db.execute("UPDATE fareharbor_browser_slots SET title=?,minutes=?,missing_once=0 WHERE race_date=? AND slot_start=?",
                               (*incoming[slot], day_key, slot))
            handled.add(slot)
        for slot, fields in incoming.items():
            if slot in handled:
                continue
            row = existing.get(slot)
            if row is None:
                db.execute("""INSERT INTO race_bookings (race_date,slot_start,race_name,category,drivers,race_minutes)
                    VALUES (?,?,?,'FareHarbor','',?)""", (day_key, slot, *fields))
                changed += 1
            elif not (adopt and slot not in protected and row[2] and row[:2] == fields):
                continue
            db.execute("INSERT INTO fareharbor_browser_slots (race_date,slot_start,title,minutes) VALUES (?,?,?,?)",
                       (day_key, slot, *fields))
        owned = {slot for slot, in db.execute("SELECT slot_start FROM fareharbor_browser_slots WHERE race_date=?", (day_key,))}
        totals, listed_ids, complete_details = {}, {}, {}
        for record in records:
            clock = re.split(r"\s+[-\u2013\u2014]\s+", record["time"], maxsplit=1)[0]
            slot = manifest_start(clock, day, "%d/%m/%Y").strftime("%H:%M")
            if slot in owned:
                parties = record.get("bookings", ())
                counts = booked_racer_counts([booking.get("tickets", "") for booking in parties])
                totals[slot] = totals.get(slot, 0) + record["count"]
                complete_details[slot] = complete_details.get(slot, True) and counts is not None and counts[2] == record["count"]
                for booking in parties:
                    booking_id = booking.get("id")
                    if not isinstance(booking_id, str) or not re.fullmatch(r"[0-9]{5,20}", booking_id):
                        raise ValueError("An invalid booking ID was displayed on the Manifest.")
                    listed_ids.setdefault(slot, set()).add(booking_id)
                    fields = tuple(" ".join(booking.get(field, "").split())[:160] for field in ("contact", "phone", "email"))
                    fields += (driver_names(booking.get("drivers", "")), " ".join(booking.get("tickets", "").split())[:300])
                    previous = db.execute("""SELECT race_date,slot_start,contact,phone,email,drivers,tickets
                        FROM fareharbor_booking_ids WHERE booking_id=?""", (booking_id,)).fetchone()
                    if previous:
                        fields = tuple(new or old for new, old in zip(fields, previous[2:]))
                    updated = (day_key, slot, *fields)
                    if previous != updated:
                        changed += db.execute("""INSERT INTO fareharbor_booking_ids
                            (booking_id,race_date,slot_start,contact,phone,email,drivers,tickets) VALUES (?,?,?,?,?,?,?,?)
                            ON CONFLICT(booking_id) DO UPDATE SET race_date=excluded.race_date,slot_start=excluded.slot_start,
                                contact=excluded.contact,phone=excluded.phone,email=excluded.email,
                                drivers=excluded.drivers,tickets=excluded.tickets""", (booking_id, *updated)).rowcount
        for slot, booked_count in totals.items():
            changed += db.execute("""UPDATE fareharbor_browser_slots SET booked_count=?
                WHERE race_date=? AND slot_start=? AND booked_count IS NOT ?""",
                                  (booked_count, day_key, slot, booked_count)).rowcount
            if complete_details[slot]:
                for booking_id, in db.execute(
                    "SELECT booking_id FROM fareharbor_booking_ids WHERE race_date=? AND slot_start=?", (day_key, slot)
                ).fetchall():
                    if booking_id not in listed_ids[slot]:
                        changed += db.execute("DELETE FROM fareharbor_booking_ids WHERE booking_id=?", (booking_id,)).rowcount
        db.execute("""INSERT INTO fareharbor_browser_sync VALUES (?,?,?) ON CONFLICT(race_date) DO UPDATE SET
            checked_at=excluded.checked_at, revision=revision+excluded.revision""",
            (day_key, datetime.now().isoformat(timespec="seconds"), int(bool(changed))))
    return len(incoming), changed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("database", type=Path)
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("--adopt", action="store_true")
    parser.add_argument("--rolling-due", action="store_true")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("The timing database does not exist.")
    with closing(sqlite3.connect(args.database, timeout=8)) as db:
        if args.rolling_due:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='fareharbor_browser_sync'").fetchone():
                print("yes")
                return
            count = db.execute("""SELECT COUNT(*) FROM fareharbor_browser_sync
                WHERE race_date>? AND race_date<=? AND checked_at>=?""",
                (args.day.isoformat(), (args.day + timedelta(days=7)).isoformat(), args.day.isoformat())).fetchone()[0]
            print("yes" if count < 7 else "no")
            return
        records = json.load(sys.stdin)
        if args.preview:
            print(f"{args.day}: {len(summarize(args.day, records, 15))} booked starts")
            return
        total, changed = update_day(db, args.day, records, adopt=args.adopt)
        print(f"{args.day}: {total} booked starts, {changed} changes")


if __name__ == "__main__":
    main()
