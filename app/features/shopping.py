"""ShoppingFeature – automated Cash Shop HP/MP purchase.

Pipeline (from reverse engineering):
  wait for ItemManagement gap -> optional SafePlace movement -> close dialogs ->
  open inventory 'other' tab -> use shop opener item (Hawker) -> wait shop
  dialog -> Consumable tab -> find HP/MP item template -> click Buy ->
  enter exact quantity (or detect inventory full) -> confirm -> write
  log_shopping.txt.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from . import layout
from .base import VisionFeature, inven_tpl
from .inventory import InventoryHelper, resolve_item_template

log = logging.getLogger("goc.shopping")

OPENER_TEMPLATE = "other/8950604.png"
SHOP_DIALOG = "inven/1/Dialog_Shop.spr"
SHOP_CATEGORY = "inven/1/tab_NpcShop_Category.spr"


class ShoppingFeature(VisionFeature):
    feature_name = "shopping"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.inv = InventoryHelper(self)
        self._force = threading.Event()
        self._next_run = time.monotonic() + 5.0
        self._stop_requested = False
        self._log_path = ctx.root / "log_shopping.txt"

    def trigger_now(self) -> None:
        self._stop_requested = False
        self._force.set()

    def request_cancel(self) -> None:
        self._stop_requested = True
        self._force.clear()

    def reset_cancel(self) -> None:
        self._stop_requested = False

    def _aborted(self) -> bool:
        return bool(self._stop_requested or self.stop_requested())

    def _shop_log(self, msg: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            with self._log_path.open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp} - {msg}\n")
        except Exception:
            pass

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                cfg = self.ctx.config.item.shopping
                if bool(cfg.get("enable_shopping", False)) or self._force.is_set():
                    if self._force.is_set():
                        self._force.clear()
                        self._next_run = 0.0
                    if time.monotonic() >= self._next_run:
                        self._stop_requested = False
                        self.run_cycle()
                        interval = max(1, int(cfg.get("shopping_interval_minutes", 60)))
                        self._next_run = time.monotonic() + interval * 60
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[ShoppingFeature] error: %s", exc)
                self._next_run = time.monotonic() + 60
            self.sleep(0.5)

    def run_cycle(self) -> bool:
        if not self.ctx.bot_running and not self._force.is_set():
            return False
        coord = self.ctx.coordinator
        # wait for ItemManagement non-overlap and 2 minute gap
        self.log.info("[ShoppingFeature] Checking ItemManagement status (waiting for non-overlap and 2m gap)...")
        last = coord.get_last_item_management_finish_time()
        if last > 0 and time.monotonic() - last < 120:
            remaining = int(120 - (time.monotonic() - last))
            self.log.info("[ShoppingFeature] Waiting for 2m gap after ItemManagement (last finished %ds ago)...", 120 - remaining)
            return False
        if coord.is_item_management_active():
            self.log.info("[ShoppingFeature] ItemManagement is active, waiting...")
            return False
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return False
        if not coord.request_action(FeaturePriority.SHOPPING, self.feature_name, wait=0.5):
            return False
        self.set_status("running")
        self.log.info("[Shopping] Waiting for game window to be focused...")
        try:
            self.log.info("[Shopping] Starting shopping cycle...")
            ok = self.start_shopping()
            self._shop_log(f"StartShopping: {'Success' if ok else 'Failed'}")
            return ok
        finally:
            coord.release_action(self.feature_name)
            self.set_status("idle")

    # -- pipeline ---------------------------------------------------------
    def _ensure_focus(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self._aborted():
            if self.ctx.input.is_game_window_focused():
                return True
            self.ctx.window.focus_game_window()
            time.sleep(0.1)
        return not self._aborted() and self.ctx.input.is_game_window_focused()

    def start_shopping(self) -> bool:
        cfg = self.ctx.config.item.shopping
        if self._aborted():
            return False
        if not self._ensure_focus():
            self.log.info("[Shopping] Waiting for game window to be focused...")
            return False
        hp_qty = int(cfg.get("buy_hp_quantity", 0))
        mp_qty = int(cfg.get("buy_mp_quantity", 0))
        if hp_qty <= 0 and mp_qty <= 0:
            self.log.info("[Shopping] No quantities configured.")
            return False
        self.log.info("[Shopping] StartShopping: Starting procedure...")
        # optional SafePlace movement
        if bool(cfg.get("shopping_use_safe_place", False)):
            if not self._go_to_safe_place():
                self.log.info("[Shopping] Failed to reach SafePlace.")
                self._shop_log("StartShopping: Failed to reach SafePlace")
                return False
        if self._aborted():
            self.log.info("[Shopping] Stop bot — stopping shopping.")
            return False
        # Step 1: shop already open?
        self.log.info("[Shopping] [Stage 1/6] Checking if shop is already open...")
        if self.find_template(SHOP_DIALOG) is None:
            self.log.info("[Shopping] Shop not open → opening inventory.")
            if not self._open_shop_via_inventory():
                return False
        else:
            self.log.info("[Shopping] Shop already open → skipping straight to SelectCategory.")
        if self._aborted():
            return False
        # Stage 5: select Consumable / category tab
        self.log.info("[Shopping] [Stage 5/6] Selecting Consumable tab...")
        if self.find_template(SHOP_CATEGORY) is None:
            self.log.info("[Shopping] Could not select Consumable tab. Stopping.")
            return False
        # Stage 6: buy items
        ok_hp = True
        ok_mp = True
        if hp_qty > 0:
            self.log.info("[Shopping] Mode Exact: Mua %d HP (%s)", hp_qty, cfg.get("buy_hp_item_id", ""))
            ok_hp = self.buy_item(str(cfg.get("buy_hp_item_id", "")), hp_qty)
        if mp_qty > 0 and ok_hp and not self._aborted():
            self.log.info("[Shopping] Mode Exact: Mua %d MP (%s)", mp_qty, cfg.get("buy_mp_item_id", ""))
            ok_mp = self.buy_item(str(cfg.get("buy_mp_item_id", "")), mp_qty)
        return ok_hp and ok_mp

    def _go_to_safe_place(self) -> bool:
        state = self.ctx.state.get()
        map_key = state.map_key
        safe = self.ctx.config.safeplaces.get(map_key)
        if safe is None:
            self.log.info("[Shopping] No SafePlace defined for map %s", map_key)
            self.log.info("Skipping SafePlace")
            return False
        self.log.info("[Shopping] Pathfinding to: %.1f, %.1f", float(safe["x"]), float(safe["y"]))
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline and not self.stop_requested() and not self._stop_requested:
            p = self.ctx.state.get().player
            dx = float(safe["x"]) - p.x
            if abs(dx) <= 12:
                self.ctx.input.stop_move()
                self.log.info("Arrived at SafePlace")
                return True
            if dx > 0:
                self.ctx.input.move_right()
            else:
                self.ctx.input.move_left()
            time.sleep(0.1)
        self.ctx.input.stop_move()
        self.log.info("[Shopping] Pathfinding timeout.")
        return False

    def _open_shop_via_inventory(self) -> bool:
        self.log.info("[Shopping] [Stage 2/6] Opening inventory...")
        self.close_all_dialogs()
        if not self.inv.open_inventory():
            self.log.info("[Shopping] Could not open inventory. Stopping.")
            self._shop_log("StartShopping [OpenInven]: Failed to open inventory")
            return False
        if not self.inv.select_tab("other"):
            self.log.info("[Shopping] Could not switch to 'other' tab. Stopping.")
            self._shop_log("StartShopping [OpenInven]: Failed to select tab 'other'")
            return False
        self.log.info("[Shopping] [Stage 3/6] Looking for shop opener item...")
        opener = resolve_item_template(OPENER_TEMPLATE) or OPENER_TEMPLATE
        m = self.inv.find_item_by_template(opener, scroll=True)
        if m is None:
            self.log.info("[Shopping] Shop opener item not found. Stopping.")
            self._shop_log("StartShopping [FindOpener]: Shop opener item not found")
            return False
        self.log.info("[Shopping] ActionOpenShop: Opening storage + finding shop opener item...")
        self.ctx.input.mouse_click(*m.center, button="left", double=True)
        self.log.info("[Shopping] [Stage 4/6] Waiting for shop dialog...")
        deadline = time.monotonic() + 2.4
        tries = 0
        while time.monotonic() < deadline and not self._aborted():
            tries += 1
            if self.find_template(SHOP_DIALOG) is not None:
                self.log.info("[Shopping] Shop dialog appeared after %d waits.", tries)
                return True
            time.sleep(0.2)
        self.log.info("[Shopping] Shop dialog did not appear after 2.4s. Stopping.")
        self._shop_log("[WaitDialog]: Shop dialog timed out (2.4s)")
        return False

    def buy_item(self, item_id: str, quantity: int) -> bool:
        cfg = self.ctx.config.item.shopping
        if self._aborted():
            return False
        tmpl = resolve_item_template(item_id) or item_id
        screen = self.capture()
        if screen is None:
            self.log.info("BuyAnItem: Capture failed")
            return False
        roi = layout.get_roi("shop_items")
        m = self.find_template(tmpl, screen=screen, threshold=float(self.ctx.config.item.detection.get("item_detection_threshold", 0.4)), roi=roi)
        if m is None:
            self.log.info("BuyAnItem: Item %s not found in shop.", item_id)
            self.log.info("[Shopping] Shop opener item (%s) not found in inventory.", item_id)
            return False
        self.log.info("[Shopping] Found item %s, clicking at (%d, %d)", item_id, *m.center)
        self.ctx.input.mouse_click(*m.center)
        time.sleep(0.25)
        # Buy button: optional layout point / ok-like template
        buy_pt = layout.get_point("shop_buy_button")
        if buy_pt is not None:
            self.log.info("[Shopping] Clicking Buy button at (%d, %d)", *buy_pt)
            self.ctx.input.mouse_click(*buy_pt)
            time.sleep(0.3)
        screen = self.capture()
        if self.inv.find_ok_button(screen) is None and self.inv.read_input_number(screen) == "":
            self.log.info("[Shopping] BuyAnItem Error: Confirm dialog (OK button) not found after clicking Buy.")
            return False
        digits = self.inv.read_input_number(screen)
        if digits == "":
            self.log.info("[Shopping] Input field NOT found in confirm dialog. INVENTORY FULL. Stopping shopping.")
            self.log.info("BuyAnItem: Inventory FULL detected (no input field in confirm dialog)")
            self._shop_log("StartShopping [BuyItems]: Inventory full")
            return False
        sval = str(int(quantity))
        self.log.info("[Shopping] Input field found. Inventory NOT full. Entering quantity '%s'...", sval)
        if bool(cfg.get("shopping_use_cancel_as_confirm", False)):
            self.log.info("[Shopping] Using Cancel-as-Confirm mode")
        self.inv.input_number(sval, clear_mask=digits)
        time.sleep(0.2)
        self.confirm_dialog(self.capture())
        if bool(cfg.get("shopping_debug", False)):
            self.ctx.vision.save_debug("shopping", self.capture(), self.ctx.root / "debug")
        self.log.info("[Shopping] BuyAnItem: bought %s x%d", item_id, quantity)
        return True
