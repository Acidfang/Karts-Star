import ctypes
from ctypes import wintypes
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys


kernel = ctypes.WinDLL("kernel32", use_last_error=True)
kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
kernel.CreateMutexW.restype = wintypes.HANDLE
kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel.CreateEventW.restype = wintypes.HANDLE
kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel.WaitForSingleObject.restype = wintypes.DWORD
for operation in (kernel.ReleaseMutex, kernel.SetEvent, kernel.ResetEvent, kernel.CloseHandle):
    operation.argtypes = [wintypes.HANDLE]
    operation.restype = wintypes.BOOL


class TimingOwnership:
    def __init__(self, data_dir):
        key = sha256(str(data_dir.resolve()).casefold().encode()).hexdigest()[:16]
        name = rf"Local\IndoorRacewayTiming-{key}"
        self.owner = kernel.CreateMutexW(None, False, name + "-owner")
        self.request = kernel.CreateEventW(None, True, False, name + "-desktop")
        self.standby = kernel.CreateMutexW(None, False, name + "-standby")
        if not all((self.owner, self.request, self.standby)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    @property
    def desktop_requested(self):
        return kernel.WaitForSingleObject(self.request, 0) == 0

    def claim_desktop(self):
        kernel.SetEvent(self.request)
        try:
            return self.claim_owner(12000)
        finally:
            kernel.ResetEvent(self.request)

    def claim_standby(self):
        return kernel.WaitForSingleObject(self.standby, 0) in (0, 0x80)

    def claim_owner(self, timeout=0):
        return kernel.WaitForSingleObject(self.owner, timeout) in (0, 0x80)

    def release_owner(self):
        kernel.ReleaseMutex(self.owner)

    def close(self):
        for handle in (self.owner, self.request, self.standby):
            if handle:
                kernel.CloseHandle(handle)


def launch_standby(data_dir):
    command = [sys.executable]
    environment = os.environ.copy()
    if getattr(sys, "frozen", False):
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    else:
        command.append(str(Path(__file__).with_name("timing_porirua.py")))
    subprocess.Popen(
        [*command, "--helper-host", "--data-dir", str(data_dir)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        env=environment, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
    )
