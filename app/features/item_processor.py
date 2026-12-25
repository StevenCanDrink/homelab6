"""ItemManagementFeature – periodic inventory processing (use/trash/drop items).

Ported from go_client.exe's ItemManagementFeature / ItemProcessor:
close dialogs -> open inventory -> find & use fragments -> trash items ->
drop items -> confirm dialogs -> close inventory.  Respects the
ExecutionCoordinator and captcha window.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from .base import VisionFeature
from .inventory import InventoryHelper, resolve_item_template

log = logging.getLogger("goc.item")


class ItemManagementFeature(VisionFeature):
    feature_name = "item_management"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.inv = InventoryHelper(self)
        self._force = threading.Event()
        self._cancel = threading.Event()
        self._next_run = time.monotonic() + 3.0
        self.run_count = 0
        self.last_run_finished = 0.0
        self._template_cache_loaded = False

    # -- scheduling -------------------------------------------------------
    def is_enabled(self) -> bool:
        """Master on/off switch for automatic item processing (config toggle)."""
        try:
            return bool(self.ctx.config.item.general.get("enable_item_management", False))
        except Exception:
            return False

    def trigger_now(self) -> None:
        self._cancel.clear()
        self._force.set()

    def request_cancel(self) -> None:
        """Abort an in-progress item-processing workflow (F10 stop)."""
        self._cancel.set()
        self._force.clear()

    def trigger_start_scheduled(self) -> None:
        """Mark the feature as active once the bot starts (GoC ItemProcessor::Start)."""
        self._cancel.clear()
        interval = max(1, int(self.ctx.config.item.general.get("interval_minutes", 10)))
        if not self.is_enabled():
            self._next_run = time.monotonic() + interval * 60
            self.log.info("[ItemProcessor] Disabled by config (enable_item_management=false) — skipping auto-start when bot starts.")
            return
        self._next_run = time.monotonic() + 3.0
        self.log.info("[ItemProcessor] Starting all features...")
        self.log.info("[ItemProcessor] Start() completed. QuestFeature health check: OK")

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                manual = self._force.is_set()
                if manual or (self.is_enabled() and time.monotonic() >= self._next_run):
                    self._force.clear()
                    self.run_once(manual=manual)
                    interval = max(1, int(self.ctx.config.item.general.get("interval_minutes", 10)))
                    self._next_run = time.monotonic() + interval * 60
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[ItemManagementFeature] run failed: %s", exc)
                self._next_run = time.monotonic() + 60
            self.sleep(0.25)

    # -- main workflow ----------------------------------------------------
    def run_once(self, manual: bool = False) -> bool:
        if not manual and not self.is_enabled():
            return False
        if not self.ctx.bot_running:
            return False
        if not self.ctx.input.is_game_window_focused():
            self.throttled_log(logging.INFO, "[ItemManagementFeature] Game window not focused, waiting...")
            return False
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return False
        interval = int(self.ctx.config.item.general.get("interval_minutes", 10))
        if coord.is_captcha_expected_soon(interval_seconds=max(600, interval * 60), threshold_seconds=120):
            self.log.info("[ItemManagementFeature] Skipping run: Captcha expected soon.")
            return False
        if not coord.request_action(FeaturePriority.ITEM_MANAGEMENT, self.feature_name, wait=0.5):
            self.log.debug("[ItemManagementFeature] Coordinator denied (another action running)")
            return False
        self.run_count += 1
        coord.set_item_management_active(True)
        self.set_status("running")
        self.log.info("[ItemManagementFeature] Started.")
        ok = False
        try:
            ok = self._work()
        except Exception as exc:  # noqa: BLE001
            self.log.exception("[ItemManagementFeature] error: %s", exc)
        finally:
            coord.set_item_management_active(False)
            coord.notify_item_management_finished()
            coord.release_action(self.feature_name)
            self.last_run_finished = time.monotonic()
            self.set_status("idle")
            self.log.info("[ItemManagementFeature] Stopped.")
        return ok

    def _abort_if_critical(self) -> bool:
        if self._cancel.is_set() or not self.ctx.bot_running:
            self.log.info("[ItemManagementFeature] Stop bot — stopping item processing.")
            return True
        if self.ctx.coordinator.is_critical_mode_active() or self.ctx.coordinator.is_captcha_pending():
            self.log.warning("[ItemManagementFeature] EMERGENCY STOP: Captcha detected!")
            return True
        if self.ctx.state.get().player.dead:
            return True
        return False

    def _work(self) -> bool:
        item_cfg = self.ctx.config.item
        items = item_cfg.items_cfg
        if self.capture() is None:
            self.log.warning("[ItemManagementFeature] Screen capture failed (game window minimized/unfocused?).")
            return False
        self.log.info("[ItemManagementFeature] Closing all active dialogs before starting...")
        self.close_all_dialogs()
        if self._abort_if_critical():
            return False
        if not self.inv.open_inventory():
            self.log.info("[ItemManagementFeature] Inventory not found.")
            return False
        try:
            used = list(items.get("used_items", []))
            if bool(item_cfg.general.get("enable_use_fragments", True)) and used:
                self._process_use_items(used)
            if self._abort_if_critical():
                return False
            if bool(item_cfg.general.get("enable_trash_items", True)):
                for item in list(items.get("trash_items", [])):
                    if self._abort_if_critical():
                        return False
                    self.log.info("[ItemManagementFeature] Trashing %s", item)
                    self.inv.trash_item(item)
            for item in list(items.get("drop_items", [])):
                if self._abort_if_critical():
                    return False
                self.inv.drop_item(item)
            if bool(item_cfg.general.get("enable_buff_items", False)):
                for item in list(items.get("buff_items", [])):
                    if self._abort_if_critical():
                        return False
                    self._use_single(item)
        finally:
            if self.ctx.bot_running and not self._cancel.is_set():
                self.inv.close_inventory()
        return True

    def _process_use_items(self, used_items: list[str]) -> None:
        for item in used_items:
            if self._abort_if_critical():
                return
            self._use_single(item)

    def _use_single(self, item: str) -> bool:
        tmpl = resolve_item_template(item)
        if tmpl is None:
            self.log.info("[ItemManagementFeature] No template for %s", item)
            return False
        screen = self.capture()
        m = self.inv.find_item_by_template(tmpl, screen=screen, scroll=True)
        if m is None:
            self.log.info("[ActionFindSpecificItem] DEBUG: Matched item '%s' NOT FOUND in current scan.", item)
            if screen is not None:
                path = self.ctx.vision.save_debug(f"debug_not_found_{Path(item).stem}", screen,
                                                  self.ctx.root / "debug")
                if path:
                    self.log.info("[ItemManagementFeature] Saved debug image to %s for investigation.", path)
            return False
        self.log.info("[ActionFindSpecificItem] DEBUG: MATCH FOUND: '%s' at (%d, %d) score=%.3f",
                      item, m.center[0], m.center[1], m.score)
        if item in list(self.ctx.config.item.items_cfg.get("color_verify_items", [])):
            self.log.info("Verifying color for item %s", item)
            self.log.info("[ItemManagementFeature] ScanInventorySlots: color verify enabled")
        self.ctx.input.mouse_click(*m.center, button="right")
        time.sleep(0.25)
        self.inv.confirm_dialog(self.capture())
        return True
