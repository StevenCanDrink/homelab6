"""ItemBuffFeature – periodic buff item usage (1 hour cycle, buff icon check)."""
from __future__ import annotations

import logging
import time

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from . import layout
from .base import VisionFeature
from .inventory import InventoryHelper, resolve_item_template

log = logging.getLogger("goc.itembuff")


class ItemBuffFeature(VisionFeature):
    feature_name = "item_buff"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.inv = InventoryHelper(self)
        self._next_run = time.monotonic() + 5.0
        self._exhausted = False
        self._last_icon_check = 0.0
        self.buff_icon_active: bool | None = None

    def reset_exhausted(self) -> None:
        self._exhausted = False
        self._next_run = time.monotonic() + 2.0

    def loop(self) -> None:
        self.log.info("[ItemBuffFeature] Worker started.")
        try:
            while not self.stop_requested():
                try:
                    self._tick()
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("[ItemBuffFeature] error: %s", exc)
                self.sleep(0.5)
        finally:
            self.log.info("[ItemBuffFeature] Worker stopped.")

    # -- icon check -------------------------------------------------------
    def check_buff_icon(self, screen=None) -> bool | None:
        """Return True if the buff icon is ACTIVE, False if NOT ACTIVE, None unknown."""
        if screen is None:
            screen = self.capture()
        if screen is None:
            return None
        roi = layout.get_roi("buff_icon")
        try:
            m = self.ctx.vision.match(screen, "icon/dobufficon.spr", 0.7, roi, "gray")
        except Exception as exc:  # noqa: BLE001
            self.throttled_log(logging.DEBUG, "[ItemBuffFeature] buff icon check error: %s", exc, interval=10)
            return None
        active = m is not None
        self.log.info("[ItemBuffFeature] Result: Buff icon %s.", "ACTIVE" if active else "NOT ACTIVE")
        return active

    # -- worker -----------------------------------------------------------
    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        if self._exhausted:
            return
        cfg = self.ctx.config.item
        if not bool(cfg.general.get("enable_buff_items", False)):
            return
        if not list(cfg.items_cfg.get("buff_items", [])):
            return
        if time.monotonic() < self._next_run:
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        if coord.is_item_management_active() or coord.is_quick_quest_active():
            return
        if not self.ctx.input.is_game_window_focused():
            self.throttled_log(logging.INFO, "[ItemBuffFeature] Game window not focused — waiting...")
            return
        screen = self.capture()
        active = self.check_buff_icon(screen)
        self.buff_icon_active = active
        if active is True:
            self.log.info("[ItemBuffFeature] Buff icon detected — skipping buff cycle.")
            self._next_run = time.monotonic() + 300
            return
        if active is None:
            return
        if not coord.request_action(FeaturePriority.ITEM_BUFF, self.feature_name, wait=0.5):
            self.log.info("[ItemBuffFeature] Another feature is active, waiting...")
            self._next_run = time.monotonic() + 5
            return
        try:
            self.set_status("running")
            self.perform_buff_cycle()
            self._next_run = time.monotonic() + 3600  # next run in 1 hour
            self.log.info("[ItemBuffFeature] Buff performed — next run in 1 hour.")
        finally:
            coord.release_action(self.feature_name)
            self.set_status("idle")

    def perform_buff_cycle(self) -> int:
        buff_items = list(self.ctx.config.item.items_cfg.get("buff_items", []))
        self.log.info("Starting PerformBuff process...")
        if not buff_items:
            self.log.info("FAILED: No buff items configured.")
            return 0
        if not self.ctx.input.is_game_window_focused():
            self.log.info("FAILED: Could not get focus to open inventory.")
            return 0
        self.close_all_dialogs()
        if not self.inv.open_inventory():
            self.log.info("FAILED: ActionScanInventory did not return Success.")
            return 0
        used = 0
        try:
            if not self.inv.select_tab("spend"):
                self.log.info("FAILED: Failed to select Spend tab.")
                return 0
            for item in buff_items:
                if (not self.ctx.bot_running
                        or self.ctx.coordinator.is_critical_mode_active()):
                    break
                tmpl = resolve_item_template(item)
                if tmpl is None:
                    continue
                m = self.inv.find_item_by_template(tmpl, scroll=True)
                if m is None:
                    self.log.info("[ItemBuffFeature] Buff item not found in inventory: %s", item)
                    continue
                self.log.info("[ItemBuffFeature] Found buff item: %s — attempting to use.", item)
                self.ctx.input.mouse_click(*m.center, button="right")
                time.sleep(0.25)
                if self.inv.confirm_dialog(self.capture()):
                    used += 1
                    self.log.info("SUCCESS: Item used: %s", item)
                else:
                    # dialog may auto-close after successful use
                    used += 1
                    self.log.info("SUCCESS: Item used (dialog auto-closed): %s", item)
        finally:
            if self.ctx.bot_running:
                self.inv.close_inventory()
        if used == 0:
            self.log.info("[ItemBuffFeature] No buff items found in inventory — disabling buff scan.")
            self.log.info("FINISHED: No buff items found in inventory - Disabling feature.")
            self._exhausted = True
            self.set_status("exhausted")
        else:
            self.log.info("[ItemBuffFeature] Buff cycle complete (Used %d items).", used)
        return used
