"""RevivePetFeature – revives the pet after a PetDie packet.

Sequence (from reverse engineering): close dialogs -> open inventory -> Pet tab
-> find pet item template -> double click to equip (verify slot disappears) ->
verify Guard/TANK stance template (press pet action hotkey to switch) -> heal
pet once.
"""
from __future__ import annotations

import logging
import threading
import time

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from . import layout
from .base import VisionFeature, inven_tpl
from .inventory import InventoryHelper, resolve_item_template

log = logging.getLogger("goc.revivepet")


class RevivePetFeature(VisionFeature):
    feature_name = "revive_pet"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.inv = InventoryHelper(self)
        self._pending = threading.Event()
        self._pet_session = 0
        ctx.state.add_pet_death_listener(self.on_pet_die)

    # -- event ------------------------------------------------------------
    def on_pet_die(self, session_id: int) -> None:
        p = self.ctx.state.get().player
        self.log.info("[RevivePetFeature] Pet is dead (sessionID matched: %d). Triggering revive feature.", session_id)
        self._pet_session = session_id
        self._pending.set()

    def trigger_now(self) -> None:
        self._pending.set()

    def clear_pending(self) -> None:
        self._pending.clear()

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                if self._pending.is_set():
                    self._pending.clear()
                    self._try_revive()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[RevivePetFeature] error: %s", exc)
            self.sleep(0.3)

    def _try_revive(self) -> None:
        if not self.ctx.bot_running:
            return
        heal = self.ctx.config.bot.heal
        if not bool(heal.get("pet_revive_enabled", False)):
            self.log.info("[RevivePetFeature] Pet death detected but Revive option is disabled. Skipping.")
            return
        item_icon = str(heal.get("pet_revive_item_icon", "") or "").strip()
        if not item_icon:
            self.log.info("[RevivePetFeature] Pet death detected but no Pet Icon selected. Skipping.")
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            self._pending.set()
            return
        if not coord.request_action(FeaturePriority.REVIVE_PET, self.feature_name, wait=0.5):
            self.log.info("[RevivePetFeature] RequestAction denied (higher priority action running). Retrying later.")
            self._pending.set()
            return
        self.set_status("running")
        self.log.info("[RevivePetFeature] Pet death detected. Queuing revive sequence...")
        try:
            self.run_revive_sequence(item_icon)
        finally:
            coord.release_action(self.feature_name)
            self.set_status("idle")
            self.log.info("[RevivePetFeature] Stopped.")

    def run_revive_sequence(self, item_icon: str) -> bool:
        inp = self.ctx.input
        if not inp.is_game_window_focused():
            self.log.info("[RevivePetFeature] Game window is not focused. Focusing game window...")
            self.ctx.window.focus_game_window()
            time.sleep(0.2)
        self.log.info("[RevivePetFeature] 1. Closing active dialogs...")
        self.close_all_dialogs()
        self.log.info("[RevivePetFeature] 2. Opening Inventory and switching to Pet tab...")
        if not self.inv.open_inventory():
            self.log.info("[RevivePetFeature] Failed to open inventory and select Pet tab.")
            return False
        try:
            if not self.ctx.bot_running:
                return False
            if not self.inv.select_tab("pet"):
                self.log.info("[RevivePetFeature] Failed to open inventory and select Pet tab.")
                return False
            tmpl = resolve_item_template(item_icon)
            if tmpl is None:
                self.log.info("[RevivePetFeature] Warning: No pet item icon configured. Attempting to use default placeholder.")
                return False
            self.log.info("[RevivePetFeature] 3. [SCAN] Start scanning for pet item icon: '%s'", item_icon)
            m = self.inv.find_item_by_template(tmpl, scroll=True)
            if m is None:
                self.log.info("[RevivePetFeature] [SCAN] Failed to find pet item by template '%s'. Stopping revive sequence.", item_icon)
                return False
            self.log.info("[RevivePetFeature] [SCAN] Successfully found pet item '%s' at position (%d, %d)", item_icon, *m.center)
            # 4. equip via double click with verification (max 3 attempts)
            for attempt in range(1, 4):
                self.log.info("[RevivePetFeature] 4. Equipping pet (Double left-clicking on slot) - Attempt %d/3...", attempt)
                inp.mouse_click(*m.center, button="left", double=True)
                time.sleep(0.35)
                still = self.inv.find_item_by_template(tmpl)
                if still is None:
                    self.log.info("[RevivePetFeature] Verification SUCCESS: Pet item '%s' is no longer in inventory (equipped).", item_icon)
                    break
                self.log.info("[RevivePetFeature] Verification WARNING: Pet item '%s' is still detected in inventory at (%d, %d). Retrying...",
                              item_icon, *still.center)
            else:
                self.log.info("[RevivePetFeature] Error: Failed to equip pet after 3 attempts. Stopping revive sequence.")
                return False
            # 5. stance verification / switching to TANK (Guard)
            self.log.info("[RevivePetFeature] 5. Post Revive: Verifying and switching pet stance to TANK (Guard)...")
            roi = layout.get_roi("pet_stance")
            if roi is None:
                h, w = (inp.capture_game_window().shape[:2]
                        if inp.capture_game_window() is not None else (720, 1280))
                roi = (max(0, w - 350), 0, min(350, w), min(150, h))
            screen = self.capture()
            guard = self.find_template(inven_tpl("btn_pet_action_guard.spr"), screen=screen, roi=roi)
            if guard is not None:
                self.log.info("[RevivePetFeature] [STANCE] SUCCESS: Guard (TANK) icon found in 350x150 ROI (score: %.3f)", guard.score)
            else:
                pet_key = int(self.ctx.config.bot.key_config.get("key_pet_action", 221))
                if pet_key > 0:
                    for retry in range(3):
                        self.log.info("[RevivePetFeature] [STANCE] Guard (TANK) icon not found in 350x150 ROI. Pressing pet action hotkey (code: %d) to switch stance (retry %d)...",
                                      pet_key, retry + 1)
                        inp.key_press(pet_key)
                        time.sleep(0.3)
                        guard = self.find_template(inven_tpl("btn_pet_action_guard.spr"), roi=roi)
                        if guard is not None:
                            self.log.info("[RevivePetFeature] [STANCE] SUCCESS: Guard (TANK) icon found in 350x150 ROI (score: %.3f)", guard.score)
                            break
            # 6. heal pet once
            heal = self.ctx.config.bot.heal
            if bool(heal.get("pet_heal_enabled", False)) and int(heal.get("pet_heal_keycode", 0)) > 0:
                self.log.info("[RevivePetFeature] 6. Healing pet 1 time...")
                inp.key_press(int(heal.get("pet_heal_keycode", 0)))
            else:
                self.log.info("[RevivePetFeature] Pet heal config not enabled or keycode invalid, skipping heal step.")
            self.log.info("[RevivePetFeature] Revive sequence completed successfully.")
            self.ctx.state.update_player(pet_dead=False)
            return True
        finally:
            if self.ctx.bot_running:
                self.log.info("[RevivePetFeature] Closing Inventory...")
                self.inv.close_inventory()
