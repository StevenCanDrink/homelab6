"""Window focus monitoring (ported from GhostCore::WindowFocusMonitor)."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from ..core.threads import StoppableThread
from . import user32 as u

STATE_NOT_FOUND = "not_found"
STATE_FOCUSED = "focused"
STATE_UNFOCUSED = "unfocused"

STATE_CODES = {STATE_NOT_FOUND: 0, STATE_FOCUSED: 1, STATE_UNFOCUSED: 2}

log = logging.getLogger("goc.window")


class WindowFocusMonitor(StoppableThread):
    POLL_INTERVAL = 0.1
    DEBOUNCE_MS = 150

    def __init__(self, title: str = "GhostOnlineVTC", process_name: str = "") -> None:
        super().__init__("window-monitor")
        self.title = title
        self.process_name = process_name
        self.hwnd: int = 0
        self._state = STATE_NOT_FOUND
        self._listeners: dict[int, Callable[[int], None]] = {}
        self._next_listener_id = 1
        self._initialized = False
        self._lock = threading.RLock()
        self._last_change = 0.0

    # -- lifecycle --------------------------------------------------------
    def initialize(self, title: str | None = None, process_name: str | None = None) -> None:
        if title is not None:
            self.title = title
        if process_name is not None:
            self.process_name = process_name
        self._initialized = True
        self.log.info("WindowFocusMonitor initialized for: %s", self.title)
        if not self.is_alive() and not self.stop_requested():
            self.start()

    def shutdown(self) -> None:
        self.stop(timeout=2.0)
        self._initialized = False
        self.log.info("WindowFocusMonitor shutdown")

    # -- listeners --------------------------------------------------------
    def add_listener(self, callback: Callable[[int], None]) -> int:
        with self._lock:
            lid = self._next_listener_id
            self._next_listener_id += 1
            if len(self._listeners) >= 64:
                self.log.warning("WindowFocusMonitor callback limit reached")
                return 0
            self._listeners[lid] = callback
        self.log.info("WindowFocusMonitor callback added (total: %d)", len(self._listeners))
        return lid

    def remove_listener(self, lid: int) -> None:
        with self._lock:
            self._listeners.pop(lid, None)

    # -- queries ----------------------------------------------------------
    def refresh_window(self) -> int:
        """Locate the game window (FindWindowW by title)."""
        hwnd = 0
        if u.IS_WINDOWS:
            if self.title:
                hwnd = u.find_window(self.title)
            if not hwnd and self.process_name:
                # fallback: scan top-level windows by process name
                hwnd = self._find_window_by_process(self.process_name)
        with self._lock:
            self.hwnd = int(hwnd or 0)
        return self.hwnd

    def _find_window_by_process(self, process_name: str) -> int:
        if not u.IS_WINDOWS:
            return 0
        from .process import list_processes
        pids = {pid for pid, exe in list_processes() if exe.lower() == process_name.lower()}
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

    def get_current_state(self) -> str:
        with self._lock:
            return self._state

    def get_current_state_code(self) -> int:
        return STATE_CODES.get(self.get_current_state(), 0)

    def is_focused(self) -> bool:
        return self.get_current_state() == STATE_FOCUSED

    def get_window_title(self) -> str:
        with self._lock:
            hwnd = self.hwnd
        return u.window_title(hwnd) if hwnd else ""

    def focus_game_window(self) -> bool:
        with self._lock:
            hwnd = self.hwnd
        if not hwnd or not u.IS_WINDOWS:
            return False
        try:
            import ctypes
            from ctypes import wintypes
            u32 = u.user32
            k32 = ctypes.WinDLL("kernel32")
            u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
            u32.AttachThreadInput.restype = wintypes.BOOL
            k32.GetCurrentThreadId.restype = wintypes.DWORD
            if u32.IsIconic(hwnd):
                u32.ShowWindow(hwnd, u.SW_RESTORE)
            fg = int(u32.GetForegroundWindow() or 0)
            if fg == hwnd:
                return True
            cur_tid = k32.GetCurrentThreadId()
            fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
            tgt_tid = u32.GetWindowThreadProcessId(hwnd, None)
            if fg_tid and fg_tid != cur_tid:
                u32.AttachThreadInput(cur_tid, fg_tid, True)
            if tgt_tid and tgt_tid != cur_tid:
                u32.AttachThreadInput(cur_tid, tgt_tid, True)
            try:
                u32.BringWindowToTop(hwnd)
                u32.SetForegroundWindow(hwnd)
                u32.SetFocus(hwnd)
            finally:
                if tgt_tid and tgt_tid != cur_tid:
                    u32.AttachThreadInput(cur_tid, tgt_tid, False)
                if fg_tid and fg_tid != cur_tid:
                    u32.AttachThreadInput(cur_tid, fg_tid, False)
            # Verify the foreground really changed (SetForegroundWindow can be
            # refused by Windows' foreground lock).
            return int(u32.GetForegroundWindow() or 0) == hwnd
        except Exception as exc:  # pragma: no cover
            self.log.debug("focus_game_window failed: %s", exc)
            return False

    # -- polling thread ---------------------------------------------------
    def _check_focus_state(self) -> str:
        with self._lock:
            hwnd = self.hwnd
        if not u.IS_WINDOWS:
            return self._state
        if not hwnd or not u.user32.IsWindow(hwnd) or not u.user32.IsWindowVisible(hwnd):
            hwnd = self.refresh_window()
            if not hwnd:
                return STATE_NOT_FOUND
        fg = int(u.user32.GetForegroundWindow() or 0)
        if fg == hwnd or (fg and u.user32.IsChild(hwnd, fg)):
            return STATE_FOCUSED
        return STATE_UNFOCUSED

    def loop(self) -> None:
        self.log.info("WindowFocusMonitor thread started")
        try:
            while not self.stop_requested():
                new_state = self._check_focus_state()
                now = time.monotonic()
                with self._lock:
                    changed = new_state != self._state
                    if changed and (now - self._last_change) * 1000 >= self.DEBOUNCE_MS:
                        self._state = new_state
                        self._last_change = now
                        listeners = list(self._listeners.values())
                    elif changed:
                        # debounce: wait a bit before committing
                        listeners = []
                    else:
                        listeners = []
                if listeners:
                    self.log.debug("WindowFocusMonitor calling %d callbacks with state %s",
                                   len(listeners), new_state)
                    for cb in listeners:
                        try:
                            cb(STATE_CODES.get(new_state, 0))
                        except Exception as exc:  # pragma: no cover
                            self.log.debug("focus listener error: %s", exc)
                self.sleep(self.POLL_INTERVAL)
        finally:
            self.log.info("WindowFocusMonitor thread stopped")
