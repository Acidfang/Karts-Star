import csv
from datetime import datetime
from pathlib import Path
import re


def read_manifest(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        sample = stream.read(8192)
        stream.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(stream, dialect=dialect)
        headers = reader.fieldnames
        if not headers or len(headers) < 2 or len(set(headers)) != len(headers):
            raise ValueError("Choose a CSV with unique column headers for the session start and item.")
        try:
            return headers, list(reader)
        except csv.Error as error:
            raise ValueError(f"Could not read the manifest CSV: {error}") from error


def manifest_start(value, day, date_format):
    value = re.sub(r"(?<=\d)\s*([ap]m)$", r" \1", value.strip(), flags=re.I)
    try:
        start = datetime.fromisoformat(value)
    except ValueError:
        for clock in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I:%M:%S %p"):
            try:
                return datetime.combine(day, datetime.strptime(value, clock).time())
            except ValueError:
                pass
            try:
                return datetime.strptime(value, f"{date_format} {clock}")
            except ValueError:
                pass
        raise ValueError("Unrecognised session start. Use a time or a date and time.") from None
    if len(value) == 10:
        raise ValueError("The start column must include a time.")
    # Manifest times with offsets already express the local wall time of the availability.
    return start


def manifest_sessions(rows, day, start_column, item_column, date_format, day_column=""):
    sessions = {}
    for line, row in enumerate(rows, start=2):
        start_text = (row.get(start_column) or "").strip()
        item = (row.get(item_column) or "").strip()
        if not start_text and not item:
            continue
        try:
            row_day = day
            if day_column:
                raw_day = (row.get(day_column) or "").strip()
                try:
                    row_day = datetime.strptime(raw_day, "%Y-%m-%d").date()
                except ValueError:
                    row_day = datetime.strptime(raw_day, date_format).date()
            start = manifest_start(start_text, row_day, date_format)
            if start.date() != day:
                continue
            if not item:
                raise ValueError("The item is blank.")
            if start.second or start.microsecond:
                raise ValueError("The planner stores start times to the minute.")
        except ValueError as error:
            raise ValueError(f"CSV row {line}: {error}") from error
        sessions.setdefault(start.strftime("%H:%M"), set()).add(item)
    return {start: " / ".join(sorted(items)) for start, items in sessions.items()}
