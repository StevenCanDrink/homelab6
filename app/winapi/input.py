"""Keyboard / mouse input simulation and game-window interactions.

Ported from GhostCore::InputManager.  Supports a ``dry_run`` mode used by the
built-in simulator and unit tests: actions are logged and recorded instead of
being sent to the operating system.
"""
from __future__ import annotations

import ctypes
import logging
import random
import threading
import time
from typing import Any, Callable, Optional

from ..core.threads import StoppableThread
from . import user32 as u
from .capture import ScreenCapture
from .window import WindowFocusMonitor

log = logging.getLogger("goc.input")

MOVE_LEFT_VK = u.VK_LEFT
MOVE_RIGHT_VK = u.VK_RIGHT
MOVE_UP_VK = u.VK_UP
MOVE_DOWN_VK = u.VK_DOWN

# ASCII / character -> virtual key for simple chat typing fallback
VK_NAMES = {
    "BACK": u.VK_BACK, "TAB": u.VK_TAB, "ENTER": u.VK_RETURN, "SHIFT": u.VK_SHIFT,
    "CTRL": u.VK_CONTROL, "ALT": u.VK_MENU, "ESC": u.VK_ESCAPE, "SPACE": u.VK_SPACE,
    "PAGEUP": u.VK_PRIOR, "PAGEDOWN": u.VK_NEXT, "END": u.VK_END, "HOME": u.VK_HOME,
    "LEFT": u.VK_LEFT, "UP": u.VK_UP, "RIGHT": u.VK_RIGHT, "DOWN": u.VK_DOWN,
    "INSERT": u.VK_INSERT, "DELETE": u.VK_DELETE,
}


class _FastKeyReleaseLoop(StoppableThread):
    def __init__(self, owner: "InputManager") -> None:
        super().__init__("fast-key-release")
        self.owner = owner

    def loop(self) -> None:
        while not self.stop_requested():
            now = time.monotonic()
            due = []
            with self.owner._lock:
                for item in list(self.owner._pending_releases):
                    if item[0] <= now:
                        due.append(item)
                for item in due:
                    self.owner._pending_releases.remove(item)
            for _, vk in due:
                self.owner.key_up(vk)
            self.sleep(0.005)


class InputManager:
    def __init__(self, logger: logging.Logger | None = None, dry_run: bool = False,
                 config_store=None, window_monitor: WindowFocusMonitor | None = None,
                 capture: ScreenCapture | None = None,
                 action_callback: Optional[Callable[[str, dict], None]] = None) -> None:
        self.log = logger or log
        self.dry_run = dry_run
        self.simulate = False
        self.config_store = config_store
        self.window_monitor = window_monitor
        self.capture = capture or ScreenCapture(self.log)
        self.action_callback = action_callback
        self._lock = threading.RLock()
        self._pressed: set[int] = set()
        self._pending_releases: list[tuple[float, int]] = []
        self._release_loop: Optional[_FastKeyReleaseLoop] = None
        self.actions: list[dict] = []  # dry-run history (bounded)
        self._target_hwnd = 0

        # state flags mirrored from GhostCore::InputManager
        self._block_attack = False
        self._blocked_attack_keys: set[int] = set()
        self._block_movement = False
        self._path_finding = False
        self._moving = False
        self._chat_mode_callback: Optional[Callable[[Any, Any], bool]] = None
        self._chat_template = None
        self._enable_chat_check = False
        self.game_version = 0

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        if self._release_loop is None:
            self._release_loop = _FastKeyReleaseLoop(self)
            self._release_loop.start()

    def shutdown(self) -> None:
        if self._release_loop is not None:
            self._release_loop.stop()
            self._release_loop = None
        self.release_all_keys()

    def release_all_keys(self) -> None:
        with self._lock:
            keys = list(self._pressed)
            self._pending_releases.clear()
        for vk in keys:
            self.key_up(vk)

    def is_pressed(self, vk: int) -> bool:
        with self._lock:
            return int(vk) in self._pressed

    # -- window -----------------------------------------------------------
    @property
    def target_window(self) -> int:
        if self.window_monitor is not None and self.window_monitor.hwnd:
            return self.window_monitor.hwnd
        return self._target_hwnd

    def set_target_window(self, hwnd: int) -> None:
        self._target_hwnd = int(hwnd or 0)

    def find_game_window(self, window_title: str, process_name: str = "") -> bool:
        if self.window_monitor is not None:
            self.window_monitor.title = window_title
            self.window_monitor.process_name = process_name
            hwnd = self.window_monitor.refresh_window()
            return bool(hwnd)
        hwnd = u.find_window(window_title) if window_title else 0
        self._target_hwnd = int(hwnd or 0)
        return bool(hwnd)

    def is_game_window_focused(self) -> bool:
        if self.simulate or self.window_monitor is None:
            return True
        return self.window_monitor.is_focused()

    def get_window_rect(self) -> tuple[int, int, int, int]:
        hwnd = self.target_window
        return u.get_window_rect(hwnd) if hwnd else (0, 0, 0, 0)

    def capture_game_window(self):
        hwnd = self.target_window
        if not hwnd:
            return None
        return self.capture.capture_window(hwnd)

    # -- callbacks / config ----------------------------------------------
    def set_capture_game_window_callback(self, cb) -> None:
        # capture is handled directly; kept for API parity
        self._capture_callback = cb

    def set_is_chat_mode_active_callback(self, cb) -> None:
        self._chat_mode_callback = cb

    def set_chat_template(self, template) -> None:
        self._chat_template = template

    def set_enable_chat_check(self, enabled: bool) -> None:
        self._enable_chat_check = bool(enabled)

    def set_game_version(self, version: int) -> None:
        self.game_version = int(version)

    # -- key sending ------------------------------------------------------
    def _fast_key_enabled(self) -> bool:
        if self.config_store is None:
            return False
        try:
            return bool(self.config_store.bot.bot.get("enable_fast_key", False))
        except Exception:
            return False

    def _record(self, name: str, **data: Any) -> None:
        entry = {"ts": time.time(), "action": name, **data}
        with self._lock:
            self.actions.append(entry)
            if len(self.actions) > 2000:
                del self.actions[:1000]
        if self.action_callback is not None:
            try:
                self.action_callback("input", entry)
            except Exception:
                pass

    def _get_random_delay(self) -> int:
        return random.randint(25, 65)  # ms, human-like key hold

    def _vk_to_scan(self, vk: int) -> int:
        if not u.IS_WINDOWS:
            return 0
        return int(u.user32.MapVirtualKeyW(int(vk) & 0xFF, u.MAPVK_VK_TO_VSC) & 0xFF)

    def _send_key(self, vk: int, up: bool) -> bool:
        if vk <= 0:
            return False
        if self.dry_run or not u.IS_WINDOWS:
            return True
        scan = self._vk_to_scan(vk)
        flags = 0
        if scan:
            flags |= u.KEYEVENTF_SCANCODE
        if vk in u.EXTENDED_VKS:
            flags |= u.KEYEVENTF_EXTENDEDKEY
        if up:
            flags |= u.KEYEVENTF_KEYUP
        inp = u.INPUT()
        inp.type = u.INPUT_KEYBOARD
        inp.ki = u.KEYBDINPUT(wVk=0 if scan else int(vk), wScan=scan, dwFlags=flags,
                              time=0, dwExtraInfo=0)
        sent = u.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(u.INPUT))
        return sent == 1

    def key_down(self, vk: int) -> bool:
        vk = int(vk)
        if vk <= 0:
            return False
        with self._lock:
            if vk in self._pressed:
                return True
            self._pressed.add(vk)
        if self.dry_run or not u.IS_WINDOWS:
            self._record("key_down", vk=vk)
            return True
        ok = self._send_key(vk, up=False)
        if not ok:
            self.log.debug("SendInput failed for VK 0x%02X", vk)
        return ok

    def key_up(self, vk: int) -> bool:
        vk = int(vk)
        with self._lock:
            self._pressed.discard(vk)
        if self.dry_run or not u.IS_WINDOWS:
            self._record("key_up", vk=vk)
            return True
        return self._send_key(vk, up=True)

    def key_press(self, vk: int, hold_ms: int | None = None) -> bool:
        """Press and release a key. When fast-key is enabled the release is
        scheduled asynchronously with a human-like delay."""
        vk = int(vk)
        if vk <= 0:
            return False
        if self._fast_key_enabled():
            self.key_down(vk)
            delay = (hold_ms if hold_ms is not None else self._get_random_delay()) / 1000.0
            with self._lock:
                self._pending_releases.append((time.monotonic() + delay, vk))
            if self._release_loop is None:
                self.start()
            return True
        self.key_down(vk)
        delay_ms = hold_ms if hold_ms is not None else self._get_random_delay()
        time.sleep(max(0.0, delay_ms / 1000.0))
        self.key_up(vk)
        return True

    # -- aliases matching GhostCore::InputManager -------------------------
    def UseSkill(self, vk: int) -> None:
        self.use_skill(vk)

    def use_skill(self, vk: int) -> bool:
        if self.is_attack_blocked():
            return False
        return self.key_press(vk)

    def KeyDown(self, vk: int) -> None:
        self.key_down(vk)

    def KeyUp(self, vk: int) -> None:
        self.key_up(vk)

    def KeyPress(self, vk: int, hold_ms: int = 0) -> None:
        self.key_press(vk, hold_ms if hold_ms > 0 else None)

    def SendChat(self, text: str) -> None:
        self.send_chat(text)

    def send_chat(self, text: str) -> bool:
        if self.dry_run or not u.IS_WINDOWS:
            self._record("send_chat", text=text)
            return True
        self.key_press(u.VK_RETURN)
        time.sleep(0.08)
        ok = u.set_clipboard_text(text)
        if ok:
            self.key_down(u.VK_CONTROL)
            self.key_press(ord("V"))
            self.key_up(u.VK_CONTROL)
        else:
            for ch in text:
                vk = ord(ch.upper()) if ch.isalnum() else (u.VK_SPACE if ch == " " else 0)
                if vk:
                    self.key_press(vk)
        time.sleep(0.05)
        self.key_press(u.VK_RETURN)
        return True

    # -- movement / action helpers ---------------------------------------
    def _key_cfg(self, name: str, default: int) -> int:
        if self.config_store is not None:
            try:
                return int(self.config_store.bot.key_config.get(name, default))
            except Exception:
                return default
        return default

    def move_left(self) -> None:
        if not self.is_movement_blocked():
            self.key_down(MOVE_LEFT_VK)
            self._moving = True

    def move_right(self) -> None:
        if not self.is_movement_blocked():
            self.key_down(MOVE_RIGHT_VK)
            self._moving = True

    def stop_move(self) -> None:
        self.key_up(MOVE_LEFT_VK)
        self.key_up(MOVE_RIGHT_VK)
        self.key_up(MOVE_UP_VK)
        self.key_up(MOVE_DOWN_VK)
        self._moving = False

    def CmdMoveLeft(self) -> None:
        self.move_left()

    def CmdMoveRight(self) -> None:
        self.move_right()

    def CmdStopMove(self) -> None:
        self.stop_move()

    def facing_left(self) -> None:
        # Do not tap/release the key if it is already held for movement
        # (key_press would schedule a release and stop the character).
        with self._lock:
            if MOVE_LEFT_VK in self._pressed:
                return
        self.key_press(MOVE_LEFT_VK, 20)

    def facing_right(self) -> None:
        with self._lock:
            if MOVE_RIGHT_VK in self._pressed:
                return
        self.key_press(MOVE_RIGHT_VK, 20)

    def _jump_modifier(self) -> int:
        """Modifier held for high jump / drop down (Ctrl in Ghost Online).

        ``key_jump`` in the profile stores this modifier key (legacy GoC
        default Ctrl=17).  Normal jump itself is always the Up arrow."""
        vk = self._key_cfg("key_jump", u.VK_CONTROL)
        return vk if vk > 0 else u.VK_CONTROL

    def jump(self) -> None:
        """Normal jump: press Up arrow."""
        self.key_press(MOVE_UP_VK)

    def high_jump(self) -> None:
        """High jump: hold Ctrl (modifier), press Up arrow."""
        mod = self._jump_modifier()
        self.key_down(mod)
        time.sleep(0.05)
        self.key_press(MOVE_UP_VK)
        time.sleep(0.05)
        self.key_up(mod)

    def double_jump(self) -> None:
        """Double jump: press Up arrow twice (slightly higher)."""
        self.key_press(MOVE_UP_VK)
        time.sleep(0.30)
        self.key_press(MOVE_UP_VK)

    def down(self) -> None:
        self.key_press(MOVE_DOWN_VK)

    def jump_down(self) -> None:
        """Drop down through a platform: hold Ctrl (modifier) + press Down."""
        mod = self._jump_modifier()
        self.key_down(mod)
        time.sleep(0.05)
        self.key_press(MOVE_DOWN_VK)
        time.sleep(0.05)
        self.key_up(mod)

    def double_down(self) -> None:
        mod = self._jump_modifier()
        self.key_down(mod)
        time.sleep(0.05)
        self.key_press(MOVE_DOWN_VK)
        time.sleep(0.30)
        self.key_press(MOVE_DOWN_VK)
        time.sleep(0.05)
        self.key_up(mod)

    def attack(self) -> None:
        if not self.is_attack_blocked():
            self.key_press(self._key_cfg("key_normal_attack", 32))

    # key_config entries the loot thread must never spam (the loot key is
    # pressed every ~0.3s while auto runs; if it collides with jump/attack/
    # skill keys the character jumps/casts non-stop and the game flickers).
    _LOOT_PROTECTED_KEYS = (
        ("key_jump", "Nhảy"),
        ("key_normal_attack", "Đánh thường"),
        ("key_fury", "Nộ"),
        ("key_pet_action", "Pet action"),
        ("key_start_stop", "Start/Stop"),
        ("key_item_manager", "Item manager"),
        ("key_shopping", "Shopping"),
        ("key_buff", "Buff"),
    )

    def loot_conflict(self, vk: int | None = None) -> str | None:
        """Return the name of the action *vk* would trigger, or None if safe."""
        if vk is None:
            vk = self._key_cfg("key_loot", 0)
        vk = int(vk or 0)
        if vk <= 0:
            return None
        if vk in (MOVE_LEFT_VK, MOVE_RIGHT_VK, MOVE_UP_VK, MOVE_DOWN_VK):
            return "phím di chuyển"
        for name, label in self._LOOT_PROTECTED_KEYS:
            if vk == self._key_cfg(name, -1):
                return label
        store = self.config_store
        if store is not None:
            try:
                bot = store.bot
                for i, sk in enumerate(bot.skills):
                    if int(sk.get("keycode", 0) or 0) == vk and int(sk.get("keycode", 0) or 0) > 0:
                        return f"skill {i} ({sk.get('key', '')})"
                for i, bf in enumerate(bot.buffs):
                    if int(bf.get("keycode", 0) or 0) == vk and int(bf.get("keycode", 0) or 0) > 0:
                        return f"buff {i}"
                for slot in ("hp_heal1_keycode", "hp_heal2_keycode",
                             "mp_heal1_keycode", "mp_heal2_keycode", "pet_heal_keycode"):
                    code = int(bot.heal.get(slot, 0) or 0)
                    if code == vk and code > 0:
                        return "phím hồi máu"
            except Exception:
                pass
        return None

    def loot(self) -> bool:
        vk = self._key_cfg("key_loot", 0)
        if vk <= 0:
            return False
        if self.loot_conflict(vk) is not None:
            return False
        self.key_press(vk)
        return True

    def use_fury(self) -> None:
        if not self.is_attack_blocked():
            self.key_press(self._key_cfg("key_fury", 96))

    # -- blocking flags ---------------------------------------------------
    def set_block_attack(self, blocked: bool, keys: list[int] | None = None) -> None:
        with self._lock:
            self._block_attack = bool(blocked)
            if keys is not None:
                self._blocked_attack_keys = {int(k) for k in keys}

    def set_block_movement(self, blocked: bool) -> None:
        self._block_movement = bool(blocked)
        if blocked:
            self.stop_move()

    def is_attack_blocked(self) -> bool:
        return self._block_attack

    def is_movement_blocked(self) -> bool:
        return self._block_movement

    def is_path_finding(self) -> bool:
        return self._path_finding

    def set_path_finding(self, active: bool) -> None:
        self._path_finding = bool(active)

    def is_moving(self) -> bool:
        return self._moving

    def is_key_down(self, vk: int) -> bool:
        if u.IS_WINDOWS and not self.dry_run:
            return bool(u.user32.GetAsyncKeyState(int(vk)) & 0x8000)
        with self._lock:
            return int(vk) in self._pressed

    def is_left_pressed(self) -> bool:
        return self.is_key_down(MOVE_LEFT_VK)

    def is_right_pressed(self) -> bool:
        return self.is_key_down(MOVE_RIGHT_VK)

    # -- mouse ------------------------------------------------------------
    def _client_to_screen(self, x: int, y: int) -> tuple[int, int]:
        hwnd = self.target_window
        if hwnd:
            return u.client_to_screen(hwnd, int(x), int(y))
        return int(x), int(y)

    def move_mouse(self, x: int, y: int) -> bool:
        sx, sy = self._client_to_screen(x, y)
        if self.dry_run or not u.IS_WINDOWS:
            self._record("mouse_move", x=x, y=y, sx=sx, sy=sy)
            return True
        u.user32.SetCursorPos(int(sx), int(sy))
        return True

    def _send_mouse_flag(self, flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
        if self.dry_run or not u.IS_WINDOWS:
            return
        inp = u.INPUT()
        inp.type = u.INPUT_MOUSE
        inp.mi = u.MOUSEINPUT(dx=dx, dy=dy, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
        u.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(u.INPUT))

    def click_screen(self, sx: int, sy: int, button: str = "left", double: bool = False) -> bool:
        """Click at absolute screen coordinates (used for launcher windows)."""
        if self.dry_run or not u.IS_WINDOWS:
            self._record("click_screen", x=sx, y=sy, button=button, double=double)
            return True
        u.user32.SetCursorPos(int(sx), int(sy))
        time.sleep(0.03)
        down, up = (u.MOUSEEVENTF_LEFTDOWN, u.MOUSEEVENTF_LEFTUP) if button == "left" else (
            u.MOUSEEVENTF_RIGHTDOWN, u.MOUSEEVENTF_RIGHTUP)
        for i in range(2 if double else 1):
            self._send_mouse_flag(down)
            time.sleep(random.uniform(0.03, 0.06))
            self._send_mouse_flag(up)
            if double and i == 0:
                time.sleep(random.uniform(0.06, 0.11))
        return True

    def mouse_click(self, x: int, y: int, button: str = "left", double: bool = False) -> bool:
        self.move_mouse(x, y)
        time.sleep(0.03)
        down, up = (u.MOUSEEVENTF_LEFTDOWN, u.MOUSEEVENTF_LEFTUP) if button == "left" else (
            u.MOUSEEVENTF_RIGHTDOWN, u.MOUSEEVENTF_RIGHTUP)
        count = 2 if double else 1
        for i in range(count):
            if self.dry_run or not u.IS_WINDOWS:
                self._record("mouse_click", x=x, y=y, button=button, double=double, n=i)
            else:
                self._send_mouse_flag(down)
                time.sleep(random.uniform(0.03, 0.06))
                self._send_mouse_flag(up)
            if double and i == 0:
                time.sleep(random.uniform(0.06, 0.11))
        self._record("mouse_click", x=x, y=y, button=button, double=double)
        return True

    def mouse_drag(self, x1: int, y1: int, x2: int, y2: int, steps: int = 12,
                   duration: float = 0.25) -> bool:
        self.move_mouse(x1, y1)
        time.sleep(0.04)
        if not (self.dry_run or not u.IS_WINDOWS):
            self._send_mouse_flag(u.MOUSEEVENTF_LEFTDOWN)
        for i in range(1, steps + 1):
            t = i / steps
            self.move_mouse(int(x1 + (x2 - x1) * t), int(y1 + (y2 - y1) * t))
            time.sleep(max(0.005, duration / steps))
        if not (self.dry_run or not u.IS_WINDOWS):
            self._send_mouse_flag(u.MOUSEEVENTF_LEFTUP)
        self._record("mouse_drag", x1=x1, y1=y1, x2=x2, y2=y2)
        return True

    def mouse_wheel(self, delta: int) -> None:
        if self.dry_run or not u.IS_WINDOWS:
            self._record("mouse_wheel", delta=delta)
            return
        self._send_mouse_flag(u.MOUSEEVENTF_WHEEL, data=int(delta))
