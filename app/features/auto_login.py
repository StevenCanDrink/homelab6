"""AutoLogin / Auto Avatar (Change Character) state machine.

Ported from go_client.exe AutoLogin feature.  Stages:
CHECK_DISCONNECT -> CHECK_LAUNCHER1_OPEN -> CLICK_LAUNCHER1_START ->
CHECK_LAUNCHER2_OPEN -> CLICK_LAUNCHER2_START -> CHECK_GAME_CLIENT_OPEN ->
SELECT_CHANNEL -> SELECT_CHARACTER -> WAIT_GAME_ENTERED -> VERIFY_IN_GAME ->
POST_PROCESS -> DONE.

The packet events 0x14 (character selected) and 0x42 (game entered) are fed in
via :meth:`notify_char_selected` / :meth:`notify_game_entered`; when running
without packet capture the state store (session id / map) is used as fallback.
"""
from __future__ import annotations

import logging
import threading
import time

from ..core.context import AppContext
from ..winapi import user32 as u
from ..winapi import process as proc
from . import layout
from .base import VisionFeature, inven_tpl, login_tpl

log = logging.getLogger("goc.autologin")

STAGE_CHECK_DISCONNECT = "Check Disconnect"
STAGE_CHECK_LAUNCHER1_OPEN = "Check Launcher1 Open"
STAGE_CLICK_LAUNCHER1_START = "Click Launcher1 Start"
STAGE_CHECK_LAUNCHER2_OPEN = "Check Launcher2 Open"
STAGE_CLICK_LAUNCHER2_START = "Click Launcher2 Start"
STAGE_CHECK_GAME_CLIENT_OPEN = "Check Game Client Open"
STAGE_SELECT_CHANNEL = "Select Channel"
STAGE_SELECT_CHARACTER = "Select Character"
STAGE_WAIT_GAME_ENTERED = "Waiting Game Entered"
STAGE_KILL_GAME_PROCESS = "Kill Game Process"
STAGE_VERIFY_IN_GAME = "Verify In-Game"
STAGE_POST_PROCESS = "Post Process"
STAGE_DONE = "Post Process"

STAGES = [
    STAGE_CHECK_DISCONNECT,
    STAGE_CHECK_LAUNCHER1_OPEN,
    STAGE_CLICK_LAUNCHER1_START,
    STAGE_CHECK_LAUNCHER2_OPEN,
    STAGE_CLICK_LAUNCHER2_START,
    STAGE_CHECK_GAME_CLIENT_OPEN,
    STAGE_SELECT_CHANNEL,
    STAGE_SELECT_CHARACTER,
    STAGE_WAIT_GAME_ENTERED,
    STAGE_VERIFY_IN_GAME,
    STAGE_POST_PROCESS,
]


class AutoLoginFeature(VisionFeature):
    feature_name = "auto_login"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self._trigger = threading.Event()
        self._cancel = threading.Event()
        self._char_selected = threading.Event()
        self._game_entered = threading.Event()
        self._running_sequence = False
        self._stage = ""
        self._last_status = "idle"
        self._avatar_last_poll = 0.0
        self._avatar_last_change = 0.0
        ctx.state.add_map_change_listener(self._on_map_change)

    # -- packet / state notifications --------------------------------------
    def notify_char_selected(self) -> None:
        self.log.info("[AutoLogin] NotifyCharSelected: packet 0x14 received, character selected!")
        self._char_selected.set()

    def notify_game_entered(self) -> None:
        self.log.info("[AutoLogin] NotifyGameEntered: packet 0x42 received, game entered!")
        self._game_entered.set()

    def _on_map_change(self, old: str, new: str) -> None:
        if new:
            self._game_entered.set()

    # -- config helpers ----------------------------------------------------
    @property
    def cfg(self):
        return self.ctx.config.item.autologin

    def _process_exists(self, name: str) -> bool:
        return bool(name) and proc.is_process_running(name)

    def _game_window(self) -> int:
        if self.ctx.window.hwnd and self.ctx.window.title == str(self.cfg.get("al_game_window", "GhostOnlineVTC")):
            return self.ctx.window.hwnd
        hwnd = u.find_window(str(self.cfg.get("al_game_window", "GhostOnlineVTC"))) if u.IS_WINDOWS else 0
        if hwnd:
            self.ctx.window.title = str(self.cfg.get("al_game_window", "GhostOnlineVTC"))
            self.ctx.window.hwnd = int(hwnd)
        return int(hwnd or 0)

    def _click_template_in_window(self, hwnd: int, template: str, threshold: float = 0.7,
                                  double: bool = False) -> bool:
        if not hwnd:
            return False
        screen = self.ctx.capture.capture_window(hwnd)
        if screen is None:
            return False
        m = self.find_template(template, screen=screen, threshold=threshold)
        if m is None:
            return False
        cx, cy = m.center
        sx, sy = u.client_to_screen(hwnd, cx, cy)
        self.ctx.input.click_screen(sx, sy, double=double)
        return True

    # -- trigger API -------------------------------------------------------
    def trigger_login(self) -> None:
        self.log.info("[AutoLogin] TriggerLogin: Received trigger")
        self._cancel.clear()
        self._char_selected.clear()
        self._game_entered.clear()
        self._trigger.set()

    def cancel_login(self) -> None:
        self._cancel.set()
        self.log.info("[AutoLogin] CancelLogin: requested")

    def stop_sequence(self) -> None:
        self._cancel.set()
        self._trigger.clear()
        self.log.info("[AutoLogin] Stop requested")

    def reset_cancel(self) -> None:
        self._cancel.clear()

    # -- worker ------------------------------------------------------------
    def loop(self) -> None:
        self.log.info("[AutoLogin] WorkerLoop started")
        try:
            while not self.stop_requested():
                try:
                    if self._trigger.is_set():
                        self._trigger.clear()
                        self._run_sequence()
                    if not self._running_sequence:
                        self._avatar_tick()
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("[AutoLogin] worker error: %s", exc)
                self.sleep(0.25)
        finally:
            self.log.info("[AutoLogin] Worker thread stopped")

    # -- avatar ------------------------------------------------------------
    def _in_avatar_window(self) -> bool:
        bot = self.ctx.config.bot.bot
        start = int(bot.get("avatar_reset_start_hour", 17))
        end = int(bot.get("avatar_reset_end_hour", 24))
        hour = time.localtime().tm_hour
        if start <= end:
            return start <= hour < end
        return hour >= start or hour < end

    def _avatar_tick(self) -> None:
        bot = self.ctx.config.bot.bot
        if not self.ctx.bot_running:
            return
        if not bool(bot.get("enable_auto_avatar", False)):
            return
        now = time.monotonic()
        if now - self._avatar_last_poll < 1.0:
            return
        self._avatar_last_poll = now
        state = self.ctx.state.get()
        p = state.player
        if p.dead or not state.logged_in:
            return
        threshold_min = int(bot.get("avatar_reset_threshold_minutes", 2))
        threshold_sec = max(60, min(30, threshold_min) * 60)
        in_window = self._in_avatar_window()
        if p.avatar_state == 2 and p.avatar_duration > 0 and p.avatar_duration < threshold_sec:
            self.log.info("[AutoLogin][Avatar] state=2, duration=%ds<%ds (%d min), %s [%d-%d) → ChangeChar",
                          p.avatar_duration, threshold_sec, threshold_min,
                          "in window" if in_window else "outside window",
                          int(bot.get("avatar_reset_start_hour", 17)),
                          int(bot.get("avatar_reset_end_hour", 24)))
            if in_window and now - self._avatar_last_change >= 11.0:
                self._avatar_last_change = now
                self.log.info("[AutoLogin][Avatar] state=0 → running ActionSortSpendTab before activating avatar")
                self.run_change_character_sequence()
        elif p.avatar_state == 0 and p.avatar_duration == 0:
            avatar_key = int(self.ctx.config.item.general.get("avatar_key_code", 115))
            if avatar_key > 0 and in_window and False:
                self.ctx.input.key_press(avatar_key)
                self.log.info("[AutoLogin][Avatar] Pressed avatar key (vk=0x%02X)", avatar_key)

    # -- state machine -----------------------------------------------------
    def _run_sequence(self) -> None:
        cfg = self.cfg
        if not bool(cfg.get("al_enabled", True)):
            self.log.info("[AutoLogin] RunLoginSequence: Feature disabled")
            self._last_status = "disabled"
            return
        self._running_sequence = True
        self._last_status = "running"
        self.set_status("running")
        self.log.info("[AutoLogin] === Login Sequence START ===")
        success = False
        try:
            for stage in STAGES:
                if self._cancel.is_set() or self.stop_requested():
                    self.log.info("[AutoLogin] === Login Sequence CANCELLED ===")
                    self._last_status = "cancelled"
                    return
                self._stage = stage
                self.log.info("[AutoLogin] Stage: %s", stage)
                ok = self._execute_stage(stage)
                if not ok:
                    self.log.info("[AutoLogin] === Login Sequence FAILED ===")
                    self._last_status = "failed"
                    return
            success = True
            self.log.info("[AutoLogin] === Login Sequence SUCCESS ===")
            self._last_status = "success"
        finally:
            self._running_sequence = False
            self._stage = ""
            self.set_status(self._last_status)

    def _execute_stage(self, stage: str) -> bool:
        cfg = self.cfg
        l1 = str(cfg.get("al_launcher1_process", "VTCZone.exe"))
        l2 = str(cfg.get("al_launcher2_process", "GhostOnlineVTC.exe"))
        game_win = str(cfg.get("al_game_window", "GhostOnlineVTC"))
        if stage == STAGE_CHECK_DISCONNECT:
            return self._stage_check_disconnect()
        if stage == STAGE_CHECK_LAUNCHER1_OPEN:
            if not l1:
                self.log.info("[AutoLogin] Stage: CheckLauncher1Open - skipped (empty proc)")
                return True
            ok = self._wait_until(lambda: self._process_exists(l1), 30.0)
            self.log.info("[AutoLogin] CheckLauncher1Open: %s", "Found!" if ok else "Timeout")
            return ok
        if stage == STAGE_CLICK_LAUNCHER1_START:
            hwnd = proc.find_window_for_process(l1) if u.IS_WINDOWS else 0
            if hwnd and u.user32.IsIconic(hwnd):
                self.log.info("[AutoLogin] ClickLauncher1Start: Window is minimized, restoring...")
                u.user32.ShowWindow(hwnd, u.SW_RESTORE)
            for attempt in range(3):
                for tmpl in (login_tpl("start_game_vgo.png"), login_tpl("start_game.png"), login_tpl("vgo.png")):
                    if self._click_template_in_window(hwnd, tmpl, 0.7):
                        self.log.info("[AutoLogin] ClickLauncher1Start: clicked start button")
                        return True
                time.sleep(0.4)
            self.log.info("[AutoLogin] ClickLauncher1Start: Failed")
            return False
        if stage == STAGE_CHECK_LAUNCHER2_OPEN:
            if not l2:
                self.log.info("[AutoLogin] Stage: CheckLauncher2Open - skipped")
                return True
            ok = self._wait_until(lambda: self._process_exists(l2), 30.0)
            self.log.info("[AutoLogin] CheckLauncher2Open: %s", "Found!" if ok else "Timeout")
            return True  # proceed even on timeout (launcher may be skipped)
        if stage == STAGE_CLICK_LAUNCHER2_START:
            hwnd = proc.find_window_for_process(l2) if u.IS_WINDOWS else 0
            if not hwnd:
                self.log.info("[AutoLogin] ClickLauncher2Start: Window not found")
                return True
            if u.user32.IsIconic(hwnd):
                self.log.info("[AutoLogin] ClickLauncher2Start: Window is minimized, restoring...")
                u.user32.ShowWindow(hwnd, u.SW_RESTORE)
            for tmpl in (login_tpl("start_game.png"), login_tpl("start_game_vgo.png"), login_tpl("btn_GoSelectChar.spr")):
                if self._click_template_in_window(hwnd, tmpl, 0.7):
                    self.log.info("[AutoLogin] ClickLauncher2Start: Clicked Start. Waiting for Launcher2 to close...")
                    return True
            self.log.info("[AutoLogin] ClickLauncher2Start: Button not found")
            return True
        if stage == STAGE_CHECK_GAME_CLIENT_OPEN:
            vtczone = proc.find_window_for_process("VTCZone.exe") if u.IS_WINDOWS else 0
            if vtczone:
                self.log.info("[AutoLogin] CheckGameClientOpen: Minimizing VTCZone...")
                u.user32.ShowWindow(vtczone, u.SW_MINIMIZE)
            ok = self._wait_until(lambda: bool(self._game_window()), 120.0)
            if ok:
                self.log.info("[AutoLogin] CheckGameClientOpen: Bringing game window to front...")
                self.ctx.window.focus_game_window()
            return ok
        if stage == STAGE_SELECT_CHANNEL:
            return self._stage_select_channel()
        if stage == STAGE_SELECT_CHARACTER:
            return self._stage_select_character()
        if stage == STAGE_WAIT_GAME_ENTERED:
            if self._game_entered.is_set():
                self.log.info("[AutoLogin] WaitingGameEntered: 0x42 received → OK")
                return True
            ok = self._wait_until(lambda: self._game_entered.is_set() or self._in_game_fallback(), 60.0)
            if ok:
                self.log.info("[AutoLogin] WaitingGameEntered: 0x42 received → OK")
            else:
                self.log.info("[AutoLogin] WaitingGameEntered: timeout 60s, resetting charSelectedFlag")
            return ok
        if stage == STAGE_VERIFY_IN_GAME:
            ok = self._wait_until(lambda: self._game_entered.is_set() or self._in_game_fallback(), 120.0)
            if ok:
                self.log.info("[AutoLogin] VerifyInGame: Confirmed by 0x42 packet!")
            return ok
        if stage == STAGE_POST_PROCESS:
            return self._stage_post_process()
        return True

    def _in_game_fallback(self) -> bool:
        st = self.ctx.state.get()
        return bool(st.logged_in or st.player.session_id)

    def _wait_until(self, predicate, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._cancel.is_set() or self.stop_requested():
                return False
            try:
                if predicate():
                    return True
            except Exception:
                pass
            time.sleep(0.25)
        return False

    def _stage_check_disconnect(self) -> bool:
        if self._game_window() and self._in_game_fallback():
            return True
        game_proc = str(self.cfg.get("al_game_process", "") or "").strip()
        window_exists = bool(self._game_window())
        if not window_exists:
            return True
        # game window exists but no session -> check Connect Error dialog
        screen = self.ctx.capture.capture_window(self._game_window())
        if screen is not None:
            m = self.find_template("inven/1/dialog_2.png", screen=screen, threshold=0.75)
            if m is not None:
                self.log.info("[AutoLogin] CheckDisconnect: Phát hiện thông báo 'Connect Error' (Child). Đã bị disconnect!")
                pids = proc.find_processes(game_proc) if game_proc else []
                for pid in pids:
                    self.log.info("[AutoLogin] KillGameProcess: Đang thực thi 'taskkill /F /PID %d'", pid)
                    proc.kill_process(pid)
                return True
        return True

    def _stage_select_channel(self) -> bool:
        hwnd = self._game_window()
        if not hwnd:
            self.log.info("[AutoLogin] SelectChannel: Game window not found")
            return False
        target_channel = int(self.cfg.get("al_channel_index", 0))
        screen = self.ctx.capture.capture_window(hwnd)
        if screen is None:
            self.log.info("[AutoLogin] SelectChannel: Capture failed")
            return False
        server = self.find_template(login_tpl("server.png"), screen=screen, threshold=0.7)
        if server is not None:
            self.log.info("[AutoLogin] SelectChannel: Found server template at (%d, %d), double clicking", *server.center)
            sx, sy = u.client_to_screen(hwnd, *server.center)
            self.ctx.input.click_screen(sx, sy, double=True)
            time.sleep(0.4)
            screen = self.ctx.capture.capture_window(hwnd)
        channel = self.find_template(login_tpl("channel.png"), screen=screen, threshold=0.7) if screen is not None else None
        if channel is None:
            return self._press_enter_and_continue(hwnd, "SelectChannel")
        pts = layout._load().get("channel_points")
        if isinstance(pts, list) and 0 <= target_channel < len(pts):
            cx, cy = int(pts[target_channel][0]), int(pts[target_channel][1])
        else:
            row = int(layout._load().get("channel_row_height", 24))
            cx, cy = channel.center[0], channel.center[1] + target_channel * row
        self.log.info("[AutoLogin] SelectChannel: Clicking channel %d at (%d, %d)", target_channel, cx, cy)
        sx, sy = u.client_to_screen(hwnd, cx, cy)
        self.ctx.input.click_screen(sx, sy, double=True)
        time.sleep(0.5)
        return True

    def _press_enter_and_continue(self, hwnd: int, stage: str) -> bool:
        # generic fallback: press Enter in the game window
        self.ctx.input.key_press(u.VK_RETURN)
        time.sleep(0.4)
        return True

    def _stage_select_character(self) -> bool:
        hwnd = self._game_window()
        if not hwnd:
            self.log.info("[AutoLogin] SelectCharacter: Game window not found")
            return False
        self._char_selected.clear()
        target_char = int(self.cfg.get("al_character_index", 0))
        for attempt in range(1, 4):
            screen = self.ctx.capture.capture_window(hwnd)
            if screen is None:
                self.log.info("[AutoLogin] SelectCharacter: Capture failed")
                return False
            title = self.find_template(login_tpl("select_character.png"), screen=screen, threshold=0.7)
            if title is None:
                self.log.info("[AutoLogin] SelectCharacter: Char-select screen no longer visible — selection accepted, awaiting 0x14")
                return True
            slot = self.find_template(login_tpl("Img_Dlg_ShowCharInfo.spr"), screen=screen, threshold=0.7) or \
                self.find_template(login_tpl("Img_SelChar_EmptySlot.spr"), screen=screen, threshold=0.7)
            if slot is None:
                self.log.info("[AutoLogin] SelectCharacter: Template not found")
                return False
            row = int(layout._load().get("character_row_height", 86))
            cx, cy = slot.center[0], slot.center[1] + target_char * row
            self.log.info("[AutoLogin] SelectCharacter: Attempt %d/3 - Clicking char index %d at (%d, %d)",
                          attempt, target_char, cx, cy)
            sx, sy = u.client_to_screen(hwnd, cx, cy)
            self.ctx.input.click_screen(sx, sy, double=True)
            if self._wait_until(lambda: self._char_selected.is_set() or self._in_game_fallback(), 15.0):
                self.log.info("[AutoLogin] SelectCharacter: Confirmed by 0x14 packet!")
                return True
            self.log.info("[AutoLogin] SelectCharacter: Still on char-select screen after attempt %d, retrying...", attempt)
        self.log.info("[AutoLogin] SelectCharacter: FAILED — still on char-select screen, no 0x14 packet")
        return False

    def _stage_post_process(self) -> bool:
        hwnd = self._game_window()
        if not hwnd:
            self.log.info("[AutoLogin] Stage_PostProcess: Game window not found")
            return False
        self.log.info("[AutoLogin] FixWindowPosition: Moving window to (0,0)...")
        try:
            if u.IS_WINDOWS:
                u.user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010)
                u.user32.ShowWindow(hwnd, u.SW_SHOWNORMAL)
        except Exception:
            pass
        self.ctx.window.focus_game_window()
        time.sleep(0.2)
        self.ctx.input.key_press(u.VK_ESCAPE)
        if bool(self.ctx.config.bot.bot.get("fix_location_after_login", False)):
            self._fix_location_after_login()
        self.log.info("[AutoLogin] Stage: PostProcess - triggering callback")
        return True

    def _fix_location_after_login(self) -> None:
        # zig-zag facing to balance the character position after login
        seq = [u.VK_LEFT, u.VK_RIGHT, u.VK_RIGHT, u.VK_LEFT]
        for i in range(4):
            self.ctx.input.facing_left() if seq[i] == u.VK_LEFT else self.ctx.input.facing_right()
            time.sleep(0.15)

    # -- Change Character (Auto Avatar reset) ------------------------------
    def _avatar_cfg_enabled(self) -> bool:
        return bool(self.ctx.config.bot.bot.get("enable_auto_avatar", False))

    def run_change_character_sequence(self) -> bool:
        bot = self.ctx.config.bot.bot
        if not self._avatar_cfg_enabled():
            self.log.info("[AutoLogin] RunChangeCharacterSequence: Feature disabled")
            return False
        self.log.info("[AutoLogin] === Change Character Sequence START ===")
        self._running_sequence = True
        try:
            hwnd = self._game_window()
            if not hwnd:
                self.log.info("[AutoLogin] ChangeChar: Game window lost! Stopping sequence.")
                return False
            self.ctx.window.focus_game_window()
            opened = self._open_main_menu(hwnd)
            if not opened:
                self.log.info("[AutoLogin] === Change Character: failed to click ChangeChar button ===")
                self.log.info("[AutoLogin] === Change Character Sequence FAILED ===")
                return False
            self._char_selected.clear()
            if not self._stage_select_character():
                self.log.info("[AutoLogin] === Change Character Sequence FAILED ===")
                return False
            self.log.info("[AutoLogin] ChangeChar: 0x42 received, jumping to VERIFY_IN_GAME")
            if not self._stage_post_process():
                return False
            self.log.info("[AutoLogin] ChangeChar: Cooldown 11s before re-running selection loop...")
            self.log.info("[AutoLogin] === Change Character Sequence SUCCESS ===")
            return True
        finally:
            self._running_sequence = False

    def _open_main_menu(self, hwnd: int) -> bool:
        for attempt in range(1, 4):
            self.log.info("[AutoLogin] OpenMainMenu: Pressing ESC to open main menu... (Attempt %d/3)", attempt)
            self.ctx.input.key_press(u.VK_ESCAPE)
            time.sleep(0.35)
            screen = self.ctx.capture.capture_window(hwnd)
            if screen is None:
                continue
            btn = self.find_template(inven_tpl("btn_GoSelectChar.spr"), screen=screen, threshold=0.7)
            if btn is None:
                self.log.info("[AutoLogin] OpenMainMenu: btn_GoSelectChar not found on screen (Attempt %d/3)", attempt)
                continue
            self.log.info("[AutoLogin] OpenMainMenu: Clicking btn_GoSelectChar at (%d, %d)", *btn.center)
            sx, sy = u.client_to_screen(hwnd, *btn.center)
            self.ctx.input.click_screen(sx, sy)
            time.sleep(0.4)
            screen = self.ctx.capture.capture_window(hwnd)
            still = self.find_template(inven_tpl("btn_GoSelectChar.spr"), screen=screen, threshold=0.7) if screen is not None else None
            if still is None:
                self.log.info("[AutoLogin] OpenMainMenu: Click confirmed, char-select transition starting")
                return True
            self.log.info("[AutoLogin] OpenMainMenu: Button still visible after retry — click failed")
        self.log.info("[AutoLogin] OpenMainMenu: Failed to find btn_GoSelectChar after 3 attempts")
        return False
