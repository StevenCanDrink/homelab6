"""Process enumeration / termination helpers (Toolhelp32 + taskkill)."""
from __future__ import annotations

import ctypes
import subprocess
from ctypes import wintypes

from . import user32 as u

TH32CS_SNAPPROCESS = 0x00000002


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def list_processes() -> list[tuple[int, str]]:
    """Return [(pid, exe_name)] for all processes."""
    if not u.IS_WINDOWS:
        return []
    k32 = u.kernel32
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (0, -1, wintypes.HANDLE(-1).value):
        return []
    out: list[tuple[int, str]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def find_processes(name: str) -> list[int]:
    if not name:
        return []
    target = name.lower()
    return [pid for pid, exe in list_processes() if exe.lower() == target]


def is_process_running(name: str) -> bool:
    return bool(find_processes(name))


def find_window_for_process(process_name: str) -> int:
    """Return the HWND of the first visible top-level window of *process_name*."""
    if not u.IS_WINDOWS or not process_name:
        return 0
    pids = set(find_processes(process_name))
    if not pids:
        return 0
    import ctypes
    from ctypes import wintypes
    found = 0
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, lparam):
        nonlocal found
        if not found and u.user32.IsWindowVisible(hwnd):
            pid = wintypes.DWORD(0)
            u.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value in pids and u.window_title(hwnd):
                found = int(hwnd)
                return False
        return True

    cb = EnumProc(_cb)
    u.user32.EnumWindows(cb, 0)
    return found


def kill_process(pid: int) -> bool:
    """Force kill a process (same behaviour as GoC's ``taskkill /F /PID``)."""
    try:
        res = subprocess.run(["taskkill", "/F", "/PID", str(int(pid))],
                             capture_output=True, text=True, timeout=10,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return res.returncode == 0
    except Exception:
        return False
