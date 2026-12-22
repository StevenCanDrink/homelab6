"""Global hotkey manager using Win32 RegisterHotKey in a dedicated message loop."""
from __future__ import annotations

import ctypes
import logging
import threading
import time
from typing import Callable, Optional

from ..core.threads import StoppableThread
from . import user32 as u

log = logging.getLogger("goc.hotkeys")


class HotkeyManager(StoppableThread):
    """Registers global hotkeys (no modifier) and dispatches callbacks.

    ``set_hotkeys`` accepts ``{slot_id: (vk, callback)}`` where vk > 0.
    """

    def __init__(self, logger: logging.Logger | None = None) -> None:
        super().__init__("hotkeys")
        self.log = logger or log
        self._lock = threading.RLock()
        self._registered: dict[int, tuple[int, Callable[[], None]]] = {}
        # Slots whose RegisterHotKey failed (e.g. error 1409: another GoC Lite
        # backend/orphan still owns the global hotkey).  They are polled with
        # GetAsyncKeyState so this instance still reacts to F10/F8/etc.
        self._polled: dict[int, tuple[int, Callable[[], None]]] = {}
        self._poll_down: dict[int, bool] = {}
        self._pending: list[tuple[str, int, Optional[tuple[int, Callable[[], None]]]]] = []

    def start(self) -> None:  # type: ignore[override]
        if not self.is_alive():
            super().start()

    # -- API --------------------------------------------------------------
    def register_hotkey(self, slot: int, vk: int, callback: Callable[[], None]) -> None:
        self._pending.append(("reg", int(slot), (int(vk), callback)))

    def unregister_hotkey(self, slot: int) -> None:
        self._pending.append(("unreg", int(slot), None))

    def update_hotkey(self, slot: int, vk: int, callback: Callable[[], None]) -> None:
        self._pending.append(("unreg", int(slot), None))
        self._pending.append(("reg", int(slot), (int(vk), callback)))

    def set_hotkeys(self, mapping: dict[int, tuple[int, Callable[[], None]]]) -> None:
        self._pending.append(("clear", 0, None))
        for slot, (vk, cb) in mapping.items():
            self._pending.append(("reg", int(slot), (int(vk), cb)))

    def shutdown(self) -> None:
        self.stop(timeout=2.0)

    # -- worker -----------------------------------------------------------
    def _process_pending(self) -> None:
        pending = self._pending
        self._pending = []
        for op, slot, payload in pending:
            if op == "clear":
                with self._lock:
                    slots = set(self._registered) | set(self._polled)
                for s in slots:
                    self._do_unregister(s)
            elif op == "unreg":
                self._do_unregister(slot)
            elif op == "reg" and payload is not None:
                vk, cb = payload
                if vk <= 0:
                    continue
                self._do_unregister(slot)
                if self._do_register(slot, vk):
                    with self._lock:
                        self._registered[slot] = (vk, cb)
                        self.log.info("Registered hotkey slot=%d code=0x%02X", slot, vk)
                else:
                    # Fallback: poll the global key state (works even when
                    # another process owns the RegisterHotKey slot).
                    with self._lock:
                        self._polled[slot] = (vk, cb)
                        self._poll_down[slot] = self._key_down(vk)
                    self.log.warning(
                        "Hotkey slot=%d code=0x%02X unavailable; using polling fallback"
                        " (close old GoC Lite/backend instances to avoid conflicts)",
                        slot, vk)

    def _do_register(self, slot: int, vk: int) -> bool:
        if not u.IS_WINDOWS:
            return True
        hid = 0x1000 + slot
        ok = u.user32.RegisterHotKey(None, hid, u.MOD_NOREPEAT, vk)
        if not ok:
            err = u.get_last_error()
            if err == 1409:
                self.log.warning("Hotkey already registered (code=0x%02X, error=%lu)", vk, err)
            else:
                self.log.warning("Failed to register hotkey (code=0x%02X, error=%lu)", vk, err)
        return bool(ok)

    def _do_unregister(self, slot: int) -> None:
        with self._lock:
            was_registered = slot in self._registered
            self._registered.pop(slot, None)
            self._polled.pop(slot, None)
            self._poll_down.pop(slot, None)
        if was_registered and u.IS_WINDOWS:
            u.user32.UnregisterHotKey(None, 0x1000 + slot)

    def _key_down(self, vk: int) -> bool:
        if not u.IS_WINDOWS:
            return False
        try:
            return bool(u.user32.GetAsyncKeyState(int(vk)) & 0x8000)
        except Exception:
            return False

    def _poll_once(self) -> None:
        """Fire callbacks for polled hotkeys on a fresh up->down edge."""
        with self._lock:
            if not self._polled:
                return
            entries = list(self._polled.items())
        callbacks: list[tuple[int, Callable[[], None]]] = []
        for slot, (vk, cb) in entries:
            down = self._key_down(vk)
            with self._lock:
                if slot not in self._polled:
                    continue
                prev = self._poll_down.get(slot, False)
                self._poll_down[slot] = down
            if down and not prev:
                callbacks.append((slot, cb))
        for slot, cb in callbacks:
            self.log.debug("Polled hotkey pressed, slot=%d", slot)
            try:
                cb()
            except Exception as exc:  # pragma: no cover
                self.log.exception("Hotkey callback failed: %s", exc)

    def loop(self) -> None:
        msg = u.MSG()
        while not self.stop_requested():
            self._process_pending()
            if u.IS_WINDOWS:
                while u.user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, u.PM_REMOVE):
                    if msg.message == u.WM_HOTKEY:
                        hid = int(msg.wParam)
                        slot = hid - 0x1000
                        with self._lock:
                            entry = self._registered.get(slot)
                        if entry is not None:
                            self.log.debug("WM_HOTKEY received, slot=%d", slot)
                            try:
                                entry[1]()
                            except Exception as exc:  # pragma: no cover
                                self.log.exception("Hotkey callback failed: %s", exc)
                    else:
                        u.user32.TranslateMessage(ctypes.byref(msg))
                        u.user32.DispatchMessageW(ctypes.byref(msg))
                self._poll_once()
            self.sleep(0.02)
        self._pending.append(("clear", 0, None))
        self._process_pending()
