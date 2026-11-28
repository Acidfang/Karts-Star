import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import tkinter as tk


@dataclass(frozen=True)
class Monitor:
    name: str
    bounds: tuple[int, int, int, int]
    primary: bool

    @property
    def display_number(self):
        return self.name.rsplit("\\", 1)[-1].removeprefix("DISPLAY")

    @property
    def label(self):
        left, top, right, bottom = self.bounds
        return f"Display {self.display_number} · {right - left} × {bottom - top}" + (" · Primary" if self.primary else "")

    def label_relative_to(self, primary):
        if self.primary or primary is None:
            return self.label
        left, top, right, bottom = self.bounds
        main_left, main_top, main_right, main_bottom = primary.bounds
        if right <= main_left:
            position = "Left of primary"
        elif left >= main_right:
            position = "Right of primary"
        elif bottom <= main_top:
            position = "Above primary"
        elif top >= main_bottom:
            position = "Below primary"
        else:
            return self.label
        return f"{self.label} · {position}"


class MonitorInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
        ("flags", wintypes.DWORD), ("device", wintypes.WCHAR * 32),
    ]


def connected_monitors():
    user32 = ctypes.WinDLL("user32")
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                      ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), callback_type, wintypes.LPARAM]
    user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
    monitors = []

    @callback_type
    def add_monitor(handle, dc, bounds, data):
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            rect = info.monitor
            monitors.append(Monitor(info.device, (rect.left, rect.top, rect.right, rect.bottom), bool(info.flags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, add_monitor, 0)
    return sorted(monitors, key=lambda monitor: (not monitor.primary, monitor.name))


def position_window(window, x, y, size=None):
    user32 = ctypes.WinDLL("user32")
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wintypes.UINT]
    window.update_idletasks()
    handle = user32.GetAncestor(window.winfo_id(), 2)
    width, height = size if size is not None else (0, 0)
    flags = 0x0014 if size is not None else 0x0015
    user32.SetWindowPos(handle, None, x, y, width, height, flags)


def window_bounds(window):
    user32 = ctypes.WinDLL("user32")
    user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetAncestor.restype = wintypes.HWND
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    rect = wintypes.RECT()
    handle = user32.GetAncestor(window.winfo_id(), 2)
    if user32.GetWindowRect(handle, ctypes.byref(rect)):
        return [rect.left, rect.top, window.winfo_width(), window.winfo_height()]
    return None


def restore_window_bounds(window, position):
    x, y, width, height = position
    monitors = connected_monitors()
    if not monitors:
        window.geometry(f"{width}x{height}")
        return

    def overlap(monitor):
        left, top, right, bottom = monitor.bounds
        return max(0, min(x + width, right) - max(x, left)) * max(0, min(y + height, bottom) - max(y, top))

    left, top, right, bottom = max(monitors, key=overlap).bounds
    width = max(100, min(width, right - left - 30))
    height = max(80, min(height, bottom - top - 65))
    window.geometry(f"{width}x{height}")
    position_window(window, min(max(x, left), right - width - 15),
                    min(max(y, top), bottom - height - 48))


def show_on_monitor(window, monitor):
    left, top, right, bottom = monitor.bounds
    # Move before switching mode so Tk enters fullscreen on the requested monitor.
    position_window(window, left + 24, top + 24)
    if not window.attributes("-fullscreen"):
        window.toggle_fullscreen()
    # Tk can create a new top-level Windows wrapper when fullscreen is enabled.
    position_window(window, left, top, (right - left, bottom - top))


def identify_monitors(picker, monitors):
    for monitor in monitors:
        marker = tk.Toplevel(picker)
        marker.withdraw()
        marker.overrideredirect(True)
        marker.attributes("-topmost", True)
        marker.configure(background="#101723", padx=25, pady=10)
        tk.Label(marker, text="DISPLAY", font=("Segoe UI", 15, "bold"),
                 background="#101723", foreground="white").pack()
        tk.Label(marker, text=monitor.display_number, font=("Segoe UI", 60, "bold"),
                 background="#101723", foreground="#ffc74c").pack()
        marker.update_idletasks()
        width, height = marker.winfo_reqwidth(), marker.winfo_reqheight()
        left, top, right, bottom = monitor.bounds
        marker.deiconify()
        position_window(marker, max(left, right - width - 40), max(top, bottom - height - 60), (width, height))
