from datetime import datetime
from pathlib import Path
from queue import SimpleQueue
import subprocess
from threading import Thread
from time import monotonic

from pixel_timer_frame import race_display_frame, race_display_text


class RaceTimerOutput:
    def __init__(self, log_path=None):
        self.process = None
        self.port = ""
        self.last_frame = None
        self.last_sent = 0.0
        self.pending = None
        self.receipts = SimpleQueue()
        self.resend = False
        self.live_phase = None
        self.retry_at = 0.0
        self.status = ""
        self.last_error = ""
        self.log_path = log_path

    @staticmethod
    def read_receipts(stream, receipts):
        with stream:
            for line in stream:
                if line.startswith("SENT "):
                    receipts.put(line[5:].strip())

    def update(self, port, state, *, force=False):
        if port != self.port:
            self.stop()
            self.port = port
        if not port:
            return ""

        now = monotonic()
        if self.process and self.process.poll() is not None:
            error = self.process.stderr.read().strip()
            self.fail(now, error.splitlines()[0] if error else "Serial connection closed.")
        if now < self.retry_at:
            return self.status

        try:
            self.resend |= force
            while not self.receipts.empty():
                packet = self.receipts.get()
                if self.pending and packet == self.pending[0]:
                    self.last_frame, label, transition = self.pending
                    self.pending = None
                    self.status = f"{port} wrote {label}"
                    if self.last_error:
                        self.log(f"{port} serial output recovered.")
                        self.last_error = ""
                    if transition:
                        self.log(f"{self.status} · {transition}")
            if self.pending:
                if now - self.last_sent >= 5:
                    self.fail(now, "No confirmation from serial writer.")
                return self.status
            if self.process is None:
                script = Path(__file__).with_name("send_timer_frame.ps1")
                self.process = subprocess.Popen(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                     "-File", str(script), "-Port", port, "-Stream"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="ascii", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
                )
                Thread(target=self.read_receipts, args=(self.process.stdout, self.receipts), daemon=True).start()
                self.status = f"Opening {port}…"
            phase = None if state.get("track_idle") else (state.get("timer_source", state["session_id"]), state["phase"])
            transition = phase != self.live_phase
            self.live_phase = phase
            packet = race_display_frame(state).hex()
            if self.resend or transition or packet != self.last_frame or now - self.last_sent >= 2:
                self.pending = (packet, race_display_text(state) or "blank",
                                (phase[1] if phase else "No active lap or time session") if transition else "")
                self.process.stdin.write(packet + "\n")
                self.process.stdin.flush()
                self.resend = transition and phase is not None
                self.last_sent = now
        except OSError as error:
            self.fail(now, str(error))
        return self.status

    def log(self, message):
        if self.log_path is not None:
            try:
                with self.log_path.open("a", encoding="utf-8") as stream:
                    stream.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {message}\n")
            except OSError:
                pass

    def fail(self, now, message):
        port = self.port
        self.stop()
        self.port = port
        self.retry_at = now + 3
        self.status = f"Timer {port}: {message} Retrying."
        if self.status != self.last_error:
            self.log(self.status)
            self.last_error = self.status

    def stop(self):
        process, self.process = self.process, None
        self.port = ""
        self.last_frame = None
        self.pending = None
        self.receipts = SimpleQueue()
        self.resend = False
        self.live_phase = None
        self.retry_at = 0.0
        self.status = ""
        if process:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                process.terminate()
            process.stderr.close()
