from datetime import date, datetime, time, timedelta, timezone
from contextlib import closing
from email import policy
from email.parser import BytesParser
from http.cookies import SimpleCookie
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from html import escape
from io import BytesIO
from pathlib import Path
import re
from secrets import token_hex, token_urlsafe
import sqlite3
from struct import pack
from threading import Thread
from urllib.parse import parse_qs, urlsplit
from zlib import compress, crc32

from customer_bookings import BOOKING_HORIZON_DAYS, initialize_customer_bookings, request_booking
from race_control_server import is_lan_address


RISK_VERSION = "2026-11-27.1"
PAGE = Path(__file__).with_name("customer_signup.html")
LOGO = Path(__file__).with_name("assets") / "indoorraceway-logo.png"
CUSTOMER_APK = Path(__file__).with_name("android") / "build" / "customer" / "Indoor-Raceway-Customer.apk"
DRIVER_CODE = re.compile(r"IR-D-[A-F0-9]{10}", re.ASCII)
DRIVER_QR_PREFIX = "indoorraceway-driver:"
KART_QR_PREFIX = "indoorraceway-kart:"
RACE_LENGTHS = (10, 15, 20, 30, 45, 60)
QR_TAG = re.compile(r"[0-9a-f]{32}", re.ASCII)
MAX_PHOTO_UPLOAD = 12 * 1024 * 1024


def qr_png(payload, scale=8):
    import qrcode

    code = qrcode.QRCode(border=4)
    code.add_data(payload)
    grid = code.get_matrix()
    size = len(grid) * scale
    raw = b"".join((b"\0" + b"".join((b"\0" if dark else b"\xff") * scale for dark in row)) * scale
                   for row in grid)

    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0)) +
            chunk(b"IDAT", compress(raw)) + chunk(b"IEND", b""))


def initialize_driver_profiles(connection):
    initialize_customer_bookings(connection)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS driver_profiles (
            code TEXT PRIMARY KEY, first_name TEXT NOT NULL, last_name TEXT NOT NULL,
            risk_version TEXT NOT NULL, accepted_at TEXT NOT NULL, request_key TEXT NOT NULL UNIQUE
        )
    """)
    if "race_minutes" not in {column[1] for column in connection.execute("PRAGMA table_info(driver_profiles)")}:
        connection.execute("ALTER TABLE driver_profiles ADD COLUMN race_minutes INTEGER")
    connection.execute("""
        CREATE TABLE IF NOT EXISTS helmet_tags (
            tag TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE,
            driver_code TEXT REFERENCES driver_profiles(code), kart_tx TEXT
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS kart_tags (kart_id INTEGER PRIMARY KEY, tag TEXT NOT NULL UNIQUE)
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS driver_photos (
            code TEXT PRIMARY KEY REFERENCES driver_profiles(code) ON DELETE CASCADE,
            thumbnail BLOB NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS booking_driver_profiles (
            race_date TEXT NOT NULL, slot_start TEXT NOT NULL, code TEXT NOT NULL REFERENCES driver_profiles(code),
            PRIMARY KEY (race_date, slot_start, code)
        )
    """)
    connection.execute("""
        CREATE TABLE IF NOT EXISTS customer_signup (
            id INTEGER PRIMARY KEY, host TEXT NOT NULL, port INTEGER NOT NULL,
            token TEXT NOT NULL, enabled INTEGER NOT NULL
        )
    """)


def photo_thumbnail(data):
    from PIL import Image, ImageOps

    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as source:
            if source.width * source.height > 40_000_000:
                raise ValueError("Choose a smaller photo.")
            portrait = ImageOps.fit(ImageOps.exif_transpose(source).convert("RGB"), (112, 112))
            portrait.info.clear()
            output = BytesIO()
            portrait.save(output, "PNG")
            return output.getvalue()
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("Use a JPEG, PNG or WebP photo.") from error


def save_driver_photo(connection, code, photo):
    if photo is None:
        connection.execute("DELETE FROM driver_photos WHERE code=?", (code,))
    else:
        connection.execute(
            """INSERT INTO driver_photos (code, thumbnail) VALUES (?, ?)
               ON CONFLICT(code) DO UPDATE SET thumbnail=excluded.thumbnail""", (code, photo))


def helmet_tag_from_url(url, token):
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.query or parts.fragment:
        return None
    path = parts.path
    marker = f"/register/{token}/helmet/"
    tag = path.removeprefix(marker)
    return tag if tag != path and QR_TAG.fullmatch(tag) else None


def booking_profiles(connection, day, slot):
    return dict(connection.execute(
        """SELECT p.code, p.first_name || ' ' || p.last_name
           FROM booking_driver_profiles b JOIN driver_profiles p ON p.code = b.code
           WHERE b.race_date = ? AND b.slot_start = ? ORDER BY p.last_name, p.first_name, p.code""",
        (day, slot),
    ))


class DriverSignupServer(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, host, database, port=0, token=None):
        if not is_lan_address(host):
            raise ValueError("Use the timing PC’s private Wi-Fi or LAN address.")
        self.database = database
        self.token = token or token_urlsafe(24)
        self.template = PAGE.read_text(encoding="utf-8")
        self.logo = LOGO.read_bytes()
        super().__init__((host, port), SignupHandler)
        Thread(target=self.serve_forever, kwargs={"poll_interval": 0.15}, daemon=True).start()

    @property
    def registration_url(self):
        host, port = self.server_address
        return f"http://{host}:{port}/register/{self.token}"

    def close(self):
        self.shutdown()
        self.server_close()


class SignupHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(5)
        super().setup()

    def log_message(self, format, *args):
        pass

    def send_content(self, code, body, content_type, download=None, client_key=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        if client_key:
            self.send_header("Set-Cookie", f"ir_driver_key={client_key}; Max-Age=31536000; "
                             f"Path=/register/{self.server.token}; SameSite=Lax; HttpOnly")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def authorized_path(self, route):
        path = f"/{route}/{self.server.token}"
        return is_lan_address(self.client_address[0]) and compare_digest(self.path.encode(), path.encode())

    def render(self, *, status=200, error="", notice="", first_name="", last_name="", request_key="", code="", has_photo=False):
        helmet = self.helmet_tag()
        minutes, helmet_name = None, ""
        requests = []
        if code or helmet:
            with closing(sqlite3.connect(self.server.database, timeout=3)) as connection:
                if code:
                    minutes = connection.execute("SELECT race_minutes FROM driver_profiles WHERE code=?", (code,)).fetchone()[0]
                    requests = connection.execute("""SELECT race_date,slot_start,minutes,status FROM customer_booking_requests
                        WHERE driver_code=? ORDER BY race_date DESC, slot_start DESC, id DESC LIMIT 8""", (code,)).fetchall()
                if helmet:
                    row = connection.execute("SELECT name FROM helmet_tags WHERE tag=?", (helmet,)).fetchone()
                    helmet_name = row[0] if row else ""
        today = date.today()
        values = {
            "heading": "Driver profile created" if code else "Driver registration",
            "intro": ("Show this code to race staff." if code else
                      "Enter your name to create a driver profile for Indoor Raceway."),
            "request_key": request_key or token_urlsafe(18),
            "risk_version": RISK_VERSION,
            "first_name": first_name,
            "last_name": last_name,
            "error": error,
            "code": code,
            "pass_url": f"/driver-pass/{self.server.token}/{code}" if code else "/brand.png",
            "save_url": f"/save-pass/{self.server.token}/{code}",
            "new_url": f"/new-profile/{self.server.token}",
            "photo_url": f"/register/{self.server.token}",
            "remove_photo_visibility": "" if has_photo else "hidden",
            "photo_heading": "Replace driver photo" if has_photo else "Add a driver photo",
            "registration_action": f"/register/{self.server.token}" + (f"/helmet/{helmet}" if helmet else ""),
            "helmet_name": helmet_name,
            "helmet_visibility": "" if helmet_name else "hidden",
            "profile_button": "Create profile and link helmet" if helmet_name else "Create driver profile",
            "notice": notice,
            "notice_visibility": "" if notice else "hidden",
            "booking_today": today.isoformat(),
            "booking_limit": (today + timedelta(days=BOOKING_HORIZON_DAYS)).isoformat(),
            "booking_history": "\n".join(f"{date.fromisoformat(day):%d/%m/%Y} · {time.fromisoformat(clock):%I:%M %p} · {duration} min · {status}"
                                         for day, clock, duration, status in requests),
            "booking_history_visibility": "" if requests else "hidden",
            **{f"selected_{value}": "selected" if minutes == value else "" for value in RACE_LENGTHS},
        }
        values.update(error_visibility="" if error else "hidden", form_visibility="hidden" if code else "",
                      result_visibility="" if code else "hidden",
                      apk_href=f"/download/{self.server.token}",
                      apk_visibility="" if CUSTOMER_APK.is_file()
                      and "IndoorRacewayCustomer/" not in self.headers.get("User-Agent", "") else "hidden")
        body = re.sub(r"\{\{(\w+)\}\}", lambda match: escape(values[match[1]], quote=True), self.server.template)
        self.send_content(status, body.encode("utf-8"), "text/html; charset=utf-8",
                          client_key=request_key if code else None)

    def remembered_profile(self):
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        key = cookies.get("ir_driver_key")
        if not key or not re.fullmatch(r"[A-Za-z0-9_-]{24}", key.value):
            return "", "", False
        connection = sqlite3.connect(self.server.database, timeout=3)
        try:
            profile = connection.execute(
                """SELECT p.code, photo.code IS NOT NULL FROM driver_profiles p
                   LEFT JOIN driver_photos photo ON photo.code=p.code WHERE p.request_key=?""", (key.value,)).fetchone()
            return (profile[0], key.value, bool(profile[1])) if profile else ("", "", False)
        finally:
            connection.close()

    def helmet_tag(self):
        if is_lan_address(self.client_address[0]):
            return helmet_tag_from_url(self.path, self.server.token)
        return None

    def send_driver_qr(self, code, download):
        if not DRIVER_CODE.fullmatch(code) or not is_lan_address(self.client_address[0]):
            self.send_error(404)
            return
        connection = sqlite3.connect(self.server.database, timeout=3)
        try:
            found = connection.execute("SELECT 1 FROM driver_profiles WHERE code=?", (code,)).fetchone()
        finally:
            connection.close()
        if found is None:
            self.send_error(404)
            return
        self.send_content(200, qr_png(DRIVER_QR_PREFIX + code), "image/png", download=f"{code}.png" if download else None)

    def do_GET(self):
        if self.path == "/brand.png" and is_lan_address(self.client_address[0]):
            self.send_content(200, self.server.logo, "image/png")
        elif self.authorized_path("register") or self.helmet_tag():
            code, key, has_photo = self.remembered_profile()
            self.render(code=code, request_key=key, has_photo=has_photo)
        elif self.authorized_path("new-profile"):
            self.render()
        elif (parts := self.path.split("/"))[:2] in (["", "driver-pass"], ["", "save-pass"]) and len(parts) == 4:
            if compare_digest(parts[2].encode(), self.server.token.encode()):
                self.send_driver_qr(parts[3], parts[1] == "save-pass")
            else:
                self.send_error(404)
        elif self.authorized_path("download"):
            try:
                self.send_content(200, CUSTOMER_APK.read_bytes(), "application/vnd.android.package-archive",
                                  download=CUSTOMER_APK.name)
            except FileNotFoundError:
                self.send_error(404)
        else:
            self.send_error(404)

    def read_registration_form(self):
        length = int(self.headers.get("Content-Length", "0"))
        content_type = self.headers.get_content_type()
        if content_type == "application/x-www-form-urlencoded" and 0 < length <= 2048:
            return parse_qs(self.rfile.read(length).decode("utf-8"), max_num_fields=8,
                            encoding="utf-8", errors="strict"), b""
        if not 0 < length <= MAX_PHOTO_UPLOAD + 4096 or content_type != "multipart/form-data":
            raise ValueError("Use a photo under 12 MB and submit the form again.")
        header = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode("ascii")
        body = self.rfile.read(length)
        form = BytesParser(policy=policy.default).parsebytes(header + body)
        if not form.is_multipart() or form.defects:
            raise ValueError("Open the registration link again and submit the form.")
        fields, photo = {}, b""
        parts = form.get_payload()
        if len(parts) > 8:
            raise ValueError("Open the registration link again and submit the form.")
        for part in parts:
            name = part.get_param("name", header="content-disposition")
            data = part.get_payload(decode=True)
            if name == "driver_photo" and data and part.get_filename():
                if len(data) > MAX_PHOTO_UPLOAD:
                    raise ValueError("Use a photo under 12 MB.")
                photo = data
            elif name in ("first_name", "last_name", "risk", "risk_version", "request_key", "action", "race_minutes"):
                if data is None or len(data) > 1024 or name in fields:
                    raise ValueError("Open the registration link again and submit the form.")
                fields[name] = [data.decode("utf-8")]
        return fields, photo

    def change_photo(self, action, request_key, data):
        code, key, has_photo = self.remembered_profile()
        if not code or not compare_digest(request_key, key):
            self.render(status=403, error="Open your saved driver profile first.")
            return
        try:
            if action == "photo" and not data:
                raise ValueError("Take or choose a photo first.")
            photo = photo_thumbnail(data) if action == "photo" else None
            connection = sqlite3.connect(self.server.database, timeout=3)
            try:
                with connection:
                    save_driver_photo(connection, code, photo)
            finally:
                connection.close()
        except (ValueError, sqlite3.Error) as error:
            message = str(error) if isinstance(error, ValueError) else "The photo could not be saved. Try again."
            self.render(status=400, error=message, code=code, request_key=key, has_photo=has_photo)
            return
        self.render(code=code, request_key=key, has_photo=photo is not None)

    def do_POST(self):
        helmet = self.helmet_tag()
        if not (self.authorized_path("register") or self.authorized_path("new-profile") or helmet):
            self.send_error(404)
            return
        try:
            fields, photo_data = self.read_registration_form()
        except ValueError as error:
            code, key, has_photo = self.remembered_profile()
            self.render(status=400, error=str(error) if type(error) is ValueError else "Submit the form again.",
                        code=code, request_key=key, has_photo=has_photo)
            return

        first, last = (" ".join(fields.get(key, [""])[0].split()) for key in ("first_name", "last_name"))
        request_key = fields.get("request_key", [""])[0]
        if not re.fullmatch(r"[A-Za-z0-9_-]{24}", request_key):
            self.render(status=400, error="Open the registration link again and submit the form.")
            return
        action = fields.get("action", [""])[0]
        if action in ("photo", "remove_photo"):
            self.change_photo(action, request_key, photo_data)
            return
        duration = fields.get("race_minutes", [""])[0]
        minutes = int(duration) if duration in tuple(map(str, RACE_LENGTHS)) else None
        if action == "book":
            self.book_saved_profile(fields, request_key, minutes)
            return
        if duration and minutes is None:
            code, key, has_photo = self.remembered_profile()
            self.render(status=400, error="Choose one of the listed race lengths.", code=code, request_key=key or request_key,
                        has_photo=has_photo, first_name=first, last_name=last)
            return
        if action in ("duration", "helmet"):
            self.update_saved_profile(action, request_key, minutes, helmet)
            return
        if not all(0 < len(name) <= 60 and name.isprintable() and any(char.isalpha() for char in name)
                   for name in (first, last)):
            self.render(status=400, error="Enter your first and last name.", first_name=first[:60],
                        last_name=last[:60], request_key=request_key)
            return
        if fields.get("risk") != ["accepted"] or fields.get("risk_version") != [RISK_VERSION]:
            self.render(status=400, error="Read and acknowledge the karting risks to continue.",
                        first_name=first, last_name=last, request_key=request_key)
            return
        try:
            photo = photo_thumbnail(photo_data) if photo_data else None
        except ValueError as error:
            self.render(status=400, error=str(error), first_name=first, last_name=last, request_key=request_key)
            return

        try:
            connection = sqlite3.connect(self.server.database, timeout=3)
            try:
                with connection:
                    inserted = connection.execute("""
                        INSERT INTO driver_profiles (code, first_name, last_name, risk_version, accepted_at, request_key, race_minutes)
                        VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(request_key) DO NOTHING
                    """, ("IR-D-" + token_hex(5).upper(), first, last, RISK_VERSION,
                          datetime.now(timezone.utc).isoformat(), request_key, minutes)).rowcount
                    code = connection.execute("SELECT code FROM driver_profiles WHERE request_key=?",
                                              (request_key,)).fetchone()[0]
                    if inserted and photo is not None:
                        save_driver_photo(connection, code, photo)
                    if inserted and helmet:
                        self.claim_helmet(connection, helmet, code)
                    has_photo = connection.execute("SELECT 1 FROM driver_photos WHERE code=?", (code,)).fetchone() is not None
            finally:
                connection.close()
        except (ValueError, sqlite3.Error) as error:
            message = str(error) if isinstance(error, ValueError) else "Registration is temporarily unavailable. Try again or see race staff."
            self.render(status=400 if isinstance(error, ValueError) else 503, error=message,
                        first_name=first, last_name=last, request_key=request_key)
            return
        self.render(code=code, request_key=request_key, has_photo=has_photo,
                    notice="Helmet linked to your driver profile." if helmet else "")

    def book_saved_profile(self, fields, request_key, minutes):
        code, key, has_photo = self.remembered_profile()
        if not code or not compare_digest(request_key, key):
            self.render(status=403, error="Open your saved driver profile first.")
            return
        try:
            if minutes is None:
                raise ValueError("Choose a race length.")
            day, clock = (fields.get(field, [""])[0] for field in ("booking_date", "booking_time"))
            with closing(sqlite3.connect(self.server.database, timeout=3)) as connection:
                notice = request_booking(connection, code, day, clock, minutes, datetime.now())
        except ValueError as error:
            self.render(status=400, error=str(error), code=code, request_key=key, has_photo=has_photo)
        except sqlite3.Error:
            self.render(status=503, error="Booking requests are temporarily unavailable. Try again shortly.",
                        code=code, request_key=key, has_photo=has_photo)
        else:
            self.render(code=code, request_key=key, has_photo=has_photo, notice=notice)

    @staticmethod
    def claim_helmet(connection, tag, code):
        result = connection.execute(
            """UPDATE helmet_tags SET driver_code=? WHERE tag=? AND (kart_tx IS NULL OR driver_code=?)""",
            (code, tag, code))
        if not result.rowcount:
            raise ValueError("This helmet is unavailable. Ask race staff for a helmet.")

    def update_saved_profile(self, action, request_key, minutes, helmet):
        code, key, has_photo = self.remembered_profile()
        if not code or not compare_digest(request_key, key):
            self.render(status=403, error="Open your saved driver profile first.")
            return
        try:
            with closing(sqlite3.connect(self.server.database, timeout=3)) as connection, connection:
                if action == "duration":
                    connection.execute("UPDATE driver_profiles SET race_minutes=? WHERE code=?", (minutes, code))
                elif helmet:
                    self.claim_helmet(connection, helmet, code)
        except (ValueError, sqlite3.Error) as error:
            message = str(error) if isinstance(error, ValueError) else "Could not save your selection. Try again."
            self.render(status=400, error=message, code=code, request_key=key, has_photo=has_photo)
            return
        self.render(code=code, request_key=key, has_photo=has_photo,
                    notice="Race length saved." if action == "duration" else "Helmet linked to your driver profile.")
