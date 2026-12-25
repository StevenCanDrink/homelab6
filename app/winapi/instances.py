"""Detect and terminate stale GoC Lite backend instances (Windows).

Only one GoC Lite backend can own the global hotkeys and control the game at a
time.  An old backend that survived an ungraceful Tauri/cargo exit keeps
listening on a localhost port, keeps global hotkeys registered (RegisterHotKey
error 1409) and may react to F10/start-stop independently.  Before a new
backend starts its workers it locates other localhost HTTP servers whose
unauthenticated ``/api/health`` reports ``"name": "GoC Lite"`` and terminates
them.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import time
import urllib.request
from ctypes import wintypes
from typing import Any

from . import user32 as u

log = logging.getLogger("goc.instances")

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_TERMINATE = 0x0001
_LOOPBACK_ADDRS = {"127.0.0.1", "0.0.0.0", "[::1]", "[::]", "::1", "::"}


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


def _kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wintypes.BOOL
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wintypes.BOOL
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    return k32


def _process_names() -> dict[int, str]:
    """Map PID -> executable name (e.g. python3.13.exe)."""
    if not u.IS_WINDOWS:
        return {}
    try:
        k32 = _kernel32()
    except Exception:
        return {}
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return {}
    names: dict[int, str] = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            names[pid] = str(entry.szExeFile)
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return names


def _parse_netstat_listeners(text: str) -> list[tuple[int, int]]:
    """Parse ``netstat -ano -p tcp`` output into [(port, pid)] listeners.

    The state column is not inspected (netstat may localize it); a line is
    treated as a localhost listener when the foreign address is zero.
    """
    out: list[tuple[int, int]] = []
    zero_foreign = {"0.0.0.0:0", "[::]:0", "*:*"}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) != 5 or parts[0].upper() != "TCP":
            continue
        local, foreign, _state, pid_s = parts[1], parts[2], parts[3], parts[4]
        if ":" not in local or foreign not in zero_foreign:
            continue
        if not pid_s.isdigit() or int(pid_s) <= 0:
            continue
        addr, port_s = local.rsplit(":", 1)
        if addr not in _LOOPBACK_ADDRS or not port_s.isdigit():
            continue
        out.append((int(port_s), int(pid_s)))
    return out


def _listening_endpoints() -> list[tuple[int, int]]:
    if not u.IS_WINDOWS:
        return []
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        res = subprocess.run(
            ["netstat", "-ano", "-p", "tcp"],
            capture_output=True, text=True, timeout=5,
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            startupinfo=si,
        )
        return _parse_netstat_listeners(res.stdout)
    except Exception as exc:  # noqa: BLE001
        log.debug("[Instances] netstat failed: %s", exc)
        return []


def _is_goc_lite_health(port: int, timeout: float = 0.3) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(
            f"http://127.0.0.1:{int(port)}/api/health",
            headers={"Connection": "close"},
        )
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(4096)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        return bool(data.get("ok")) and str(data.get("name", "")) == "GoC Lite"
    except Exception:
        return False


def _find_stale_backends() -> list[dict[str, Any]]:
    """Find other GoC Lite backend processes listening on localhost."""
    names = _process_names()
    found: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    self_pid = os.getpid()
    for port, pid in _listening_endpoints():
        if pid == self_pid or pid <= 0:
            continue
        key = (pid, port)
        if key in seen:
            continue
        exe = names.get(pid, "")
        if exe and "python" not in exe.lower():
            continue
        if not _is_goc_lite_health(port):
            continue
        seen.add(key)
        found.append({"pid": pid, "port": port, "exe": exe})
    return found


def _terminate_pid(pid: int) -> bool:
    if not u.IS_WINDOWS:
        return False
    try:
        k32 = _kernel32()
        handle = k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return False
        try:
            return bool(k32.TerminateProcess(handle, 1))
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def cleanup_stale_backends(logger: logging.Logger | None = None,
                           timeout: float = 2.0) -> list[int]:
    """Terminate other running GoC Lite backends; return the PIDs signalled."""
    if not u.IS_WINDOWS:
        return []
    lg = logger or log
    try:
        found = _find_stale_backends()
    except Exception as exc:  # noqa: BLE001
        lg.debug("[Instances] stale backend scan failed: %s", exc)
        return []
    killed: list[int] = []
    for item in found:
        pid = int(item["pid"])
        if pid == os.getpid():
            continue
        lg.warning(
            "[Instances] Detected old GoC Lite backend PID=%d (port %s) — shutting down "
            "to avoid duplicate F8-F12 hotkeys and game control",
            pid, item.get("port"))
        if _terminate_pid(pid):
            killed.append(pid)
        else:
            lg.warning("[Instances] Could not terminate old backend PID=%d "
                       "(may be running as another Administrator)", pid)
    if killed:
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            if not any(u.process_alive(pid) for pid in killed):
                break
            time.sleep(0.05)
        lg.info("[Instances] Terminated old backend: %s", ", ".join(str(p) for p in killed))
    return killed
