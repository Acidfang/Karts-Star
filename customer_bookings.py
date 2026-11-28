from datetime import date, datetime, time, timedelta


OPENING_TIME = time(9, 30)
CLOSING_TIME = time(20)
SLOT_MINUTES = 15
BOOKING_HORIZON_DAYS = 90


def initialize_customer_bookings(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS customer_booking_requests (
        id INTEGER PRIMARY KEY, driver_code TEXT NOT NULL, race_date TEXT NOT NULL,
        slot_start TEXT NOT NULL, minutes INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'Pending' CHECK(status IN ('Pending','Confirmed','Declined','Cancelled'))
    )""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_customer_booking_request
        ON customer_booking_requests(driver_code, race_date, slot_start)
        WHERE status IN ('Pending','Confirmed')""")


def booking_slot(day_text, time_text, minutes, now):
    try:
        day = date.fromisoformat(day_text)
        clock = time.fromisoformat(time_text)
    except ValueError:
        raise ValueError("Choose a date and start time.") from None
    if (day.isoformat() != day_text or clock.strftime("%H:%M") != time_text or clock.second
            or clock.microsecond or clock.tzinfo is not None or clock.minute % SLOT_MINUTES):
        raise ValueError("Choose a start time on a 15-minute boundary.")
    start = datetime.combine(day, clock)
    if (start <= now or day > now.date() + timedelta(days=BOOKING_HORIZON_DAYS)
            or clock < OPENING_TIME or start + timedelta(minutes=minutes) > datetime.combine(day, CLOSING_TIME)):
        raise ValueError("Choose a future slot within the next 90 days between 9:30 AM and 8:00 PM.")
    return day, start


def ensure_available(connection, day, start, minutes):
    end = start + timedelta(minutes=max(SLOT_MINUTES, minutes))
    for clock, duration in connection.execute(
            "SELECT slot_start, race_minutes FROM race_bookings WHERE race_date=?", (day.isoformat(),)):
        booked = datetime.combine(day, time.fromisoformat(clock))
        if booked < end and start < booked + timedelta(minutes=max(SLOT_MINUTES, duration)):
            raise ValueError("That time overlaps an existing booking. Choose another time.")


def request_booking(connection, code, day_text, time_text, minutes, now):
    day, start = booking_slot(day_text, time_text, minutes, now)
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute("""SELECT status FROM customer_booking_requests
            WHERE driver_code=? AND race_date=? AND slot_start=? AND status IN ('Pending','Confirmed')""",
            (code, day_text, time_text)).fetchone()
        if existing:
            return f"You already have a {existing[0].lower()} booking request for this time."
        if connection.execute("SELECT COUNT(*) FROM customer_booking_requests WHERE driver_code=? AND status='Pending'",
                              (code,)).fetchone()[0] >= 5:
            raise ValueError("You have five pending requests. Please see race staff.")
        ensure_available(connection, day, start, minutes)
        connection.execute("""INSERT INTO customer_booking_requests(driver_code,race_date,slot_start,minutes)
            VALUES (?,?,?,?)""", (code, day_text, time_text, minutes))
    return "Request sent. Check this page for confirmation from race staff."


def decide_booking(connection, request_id, approve, now):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("""SELECT r.race_date, r.slot_start, r.minutes, r.driver_code, p.first_name, p.last_name
            FROM customer_booking_requests r JOIN driver_profiles p ON p.code=r.driver_code
            WHERE r.id=? AND r.status='Pending'""", (request_id,)).fetchone()
        if not row:
            raise ValueError("This request has already been handled.")
        day_text, clock, minutes, code, first, last = row
        if approve:
            day, start = booking_slot(day_text, clock, minutes, now)
            ensure_available(connection, day, start, minutes)
            name = f"{first} {last}"
            connection.execute("""INSERT INTO race_bookings(race_date,slot_start,race_name,category,drivers,race_minutes)
                VALUES (?,?,'Customer booking','Adults',?,?)""", (day_text, clock, name, minutes))
            connection.execute("""INSERT INTO booking_driver_profiles(race_date,slot_start,code)
                VALUES (?,?,?)""", (day_text, clock, code))
        connection.execute("UPDATE customer_booking_requests SET status=? WHERE id=?",
                           ("Confirmed" if approve else "Declined", request_id))
    return date.fromisoformat(day_text)
