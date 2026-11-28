from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import Future, TimeoutError
import json
from secrets import compare_digest, token_urlsafe
import socket
from queue import Empty, Full, Queue
from threading import Thread
from time import monotonic
from pairing_codes import is_track_address as is_lan_address, pairing_code


HELPER_COMMANDS = {
    "green", "yellow", "red", "slow", "normal", "stop-karts", "speed1", "speed2", "speed3", "speed4",
    "start", "pause", "hold", "finish", "reset", "next", "next-leg",
    "setup-race", "lap-karts", "create-group", "group-live", "edit-group-time", "session-clock",
    "next-group-duration", "edit-group-rules", "next-group-set", "change-group-kart",
    "assign-driver", "link-driver", "assign-helmet", "track-walk", "set-live-duration",
    "live-drop", "finish-live-kart", "recompute-live-set",
}


def find_lan_address():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 80))
            host = probe.getsockname()[0]
        except OSError:
            host = ""
    return host if is_lan_address(host) else ""


class ControlServer(ThreadingHTTPServer):
    request_queue_size = 8

    def __init__(self, host, control, port=0, token=None, helper_token=None):
        if not is_lan_address(host):
            raise ValueError("Enter the timing PC's private IPv4 address.")
        self.token = token if token is not None else token_urlsafe(32)
        self.helper_token = helper_token if helper_token is not None else token_urlsafe(32)
        self.control = control
        self.group_catalog = None
        self.clock_catalog = None
        self.group_requests = Queue(maxsize=16)
        super().__init__((host, port), ControlHandler)
        self.thread = Thread(target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    @property
    def pairing_code(self):
        return self.role_pairing_code("operator")

    def role_pairing_code(self, role, transport="lan", *, legacy=False):
        host, port = self.server_address
        token = self.helper_token if role == "helper" else self.token
        return pairing_code(host, port, token, role, transport, legacy=legacy)

    def close(self):
        self.shutdown()
        self.server_close()

    def mobile_state(self, role="operator", **kwargs):
        state = self.control.snapshot(mobile=True, **kwargs)
        if self.group_catalog is not None:
            state.update(self.group_catalog)
        if self.clock_catalog is not None:
            state.update(self.clock_catalog)
        sampled_at = state.pop("_clock_sampled_at", None)
        if sampled_at is not None:
            state["track_status"] = {**state["track_status"], "sample_age_ms": max(0, round((monotonic() - sampled_at) * 1000))}
        if role == "helper":
            allowed = ("phase_key", "name", "phase", "format", "status", "leg", "phase_index", "phase_count",
                       "set_number", "set_count", "set_final", "scheduled_laps", "can_advance", "next_label",
                       "seconds", "start_seconds", "clock_held", "clock_edit_seconds", "clock_edit_supported",
                       "lap_target", "laps", "lap_karts", "race_karts", "lap_completed", "laps_remaining",
                       "signal", "kart_target", "kart_targets", "speed_setting", "speed_presets",
                       "live_timing", "track_status", "grouping", "lap_race", "bookings", "race_drivers",
                       "driver_link_supported", "helmet_assignment_supported", "app_layout")
            state = {key: state[key] for key in allowed if key in state}
        state["role"] = role
        return state

    def submit_group(self, payload, role="operator"):
        if self.group_catalog is None:
            raise ValueError("Timing controls are starting. Try again shortly.")
        result = Future()
        try:
            self.group_requests.put_nowait((payload, result))
        except Full:
            raise ValueError("The timing PC is busy. Try again.") from None
        try:
            extra = result.result(timeout=1)
        except TimeoutError:
            if result.cancel():
                raise ValueError("The timing PC did not process the control. Try again.") from None
            raise ValueError("Control result is unknown. Check the live state before retrying.") from None
        response = self.mobile_state(role)
        if role == "operator" and extra:
            response.update(extra)
        elif extra and "assignment_notice" in extra:
            response["assignment_notice"] = extra["assignment_notice"]
        return response

    def process_groups(self, action, catalog):
        for _ in range(16):
            try:
                payload, result = self.group_requests.get_nowait()
            except Empty:
                break
            if not result.set_running_or_notify_cancel():
                continue
            try:
                extra = action(payload)
                self.group_catalog = catalog()
            except ValueError as error:
                result.set_exception(error)
            else:
                result.set_result(extra)


class ControlHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(3)
        super().setup()

    def log_message(self, format, *args):
        pass

    def send_json(self, code, value):
        body = json.dumps(value).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def authorized(self):
        supplied = self.headers.get("Authorization", "").encode("utf-8")
        if is_lan_address(self.client_address[0]):
            for role, token in (("operator", self.server.token), ("helper", self.server.helper_token)):
                if compare_digest(supplied, f"Bearer {token}".encode("ascii")):
                    return role
        self.send_json(401, {"error": "Pair with the timing PC again."})
        return None

    def do_GET(self):
        role = self.authorized()
        if role:
            if self.path == "/state":
                self.send_json(200, self.server.mobile_state(role))
            else:
                self.send_json(404, {"error": "Unknown endpoint."})

    def do_POST(self):
        role = self.authorized()
        if not role:
            return
        if self.path not in ("/control", "/track-walk"):
            self.send_json(404, {"error": "Unknown endpoint."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (98304 if self.path == "/track-walk" else 8192):
                raise ValueError
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or not isinstance(payload.get("command"), str):
                raise ValueError
            if (self.path == "/track-walk") != (payload["command"] == "track-walk"):
                raise ValueError
        except ValueError:
            self.send_json(400, {"error": "Invalid control request."})
            return
        command = payload["command"]
        if role == "helper" and command not in HELPER_COMMANDS and not command.startswith(
                ("target:", "booking:", "clock:", "set-laps:")):
            self.send_json(403, {"error": "This control requires the race-control role."})
            return
        try:
            state = self.server.submit_group(payload, role)
        except ValueError as error:
            self.send_json(409, {"error": str(error)})
        else:
            self.send_json(200, state)
