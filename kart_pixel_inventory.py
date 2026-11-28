import json
from collections import defaultdict


def initialize_pixel_inventory(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS fleet_pixel_details (
            pixel_kart_id INTEGER PRIMARY KEY,
            details TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS fleet_pixel_engine_use (
            pixel_id INTEGER PRIMARY KEY,
            pixel_kart_id INTEGER NOT NULL,
            shutdown_id INTEGER,
            recorded_at TEXT,
            minutes INTEGER,
            address INTEGER,
            track_id INTEGER
        )
    """)
    connection.execute("""
        CREATE INDEX IF NOT EXISTS ix_fleet_pixel_engine_kart
        ON fleet_pixel_engine_use(pixel_kart_id, recorded_at)
    """)


def import_pixel_inventory(connection, records):
    by_kind = defaultdict(list)
    for record in records:
        by_kind[record["kind"]].append({key: value for key, value in record.items() if key != "kind"})
    models = {model["id"]: model for model in by_kind["model"]}
    categories = defaultdict(list)
    for category in by_kind["category"]:
        categories[category["kart_id"]].append(category)

    with connection:
        initialize_pixel_inventory(connection)
        details = []
        for kart in by_kind["kart"]:
            identity = kart["id"]
            current = connection.execute("SELECT 1 FROM fleet_karts WHERE pixel_id=?", (identity,)).fetchone()
            if current is None:
                raise ValueError(f"Pixel kart {identity} is missing from the fleet. Import its registration first.")
            metadata = {
                "code": kart.get("code"),
                "color": kart.get("color"),
                "service_date": kart.get("service_date"),
                "model": models.get(kart.get("model_id"), {}),
                "categories": categories[identity],
                "shutdown_track": kart.get("shutdown_track"),
                "automatic_engine_hours": kart.get("automatic_engine_hours"),
            }
            details.append((identity, json.dumps(metadata, ensure_ascii=False)))
        connection.executemany("""
            INSERT INTO fleet_pixel_details(pixel_kart_id, details) VALUES (?, ?)
            ON CONFLICT(pixel_kart_id) DO UPDATE SET details=excluded.details
        """, details)
        connection.executemany("""
            INSERT INTO fleet_pixel_engine_use VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pixel_id) DO UPDATE SET
                pixel_kart_id=excluded.pixel_kart_id, shutdown_id=excluded.shutdown_id,
                recorded_at=excluded.recorded_at, minutes=excluded.minutes,
                address=excluded.address, track_id=excluded.track_id
        """, [(row["id"], row["kart_id"], row["shutdown_id"], row["at"],
               row["minutes"], row["address"], row["track_id"]) for row in by_kind["engine"]])


def pixel_inventory_details(connection):
    usage = {
        kart_id: {"events": count, "minutes": total, "last": latest}
        for kart_id, count, total, latest in connection.execute("""
            SELECT pixel_kart_id, COUNT(*), COALESCE(SUM(minutes), 0), MAX(recorded_at)
            FROM fleet_pixel_engine_use GROUP BY pixel_kart_id
        """)
    }
    return {
        kart_id: {**json.loads(details), "engine": usage.get(kart_id, {})}
        for kart_id, details in connection.execute("SELECT pixel_kart_id, details FROM fleet_pixel_details")
    }
