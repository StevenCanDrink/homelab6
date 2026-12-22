"""FillCashShopHpFeature – automatically refill Cash Shop HP/MP potions."""
from __future__ import annotations

import logging
import time

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from . import layout
from .base import VisionFeature
from .inventory import InventoryHelper, resolve_item_template

log = logging.getLogger("goc.fill")

DEFAULT_HP_ITEM = "spend/hp/8820131.png"
DEFAULT_MP_ITEM = "spend/mana/8810111.png"


class FillCashShopHpFeature(VisionFeature):
    feature_name = "fill_cashshop"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self.inv = InventoryHelper(self)
        self._last_fill = {"hp": 0.0, "mp": 0.0}
        self._force: set[str] = set()

    def trigger_fill(self, kind: str = "hp") -> None:
        self._force.add(kind.lower())

    def clear_pending(self) -> None:
        self._force.clear()

    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[FillCashShopHpFeature] error: %s", exc)
            self.sleep(0.5)

    # -- helpers ----------------------------------------------------------
    def _items_for(self, kind: str) -> list[str]:
        heal = self.ctx.config.bot.heal
        raw = heal.get(f"fill_cash_shop_{kind}_items", [])
        if isinstance(raw, str):
            items = [s.strip() for s in raw.replace(";", ",").split(",") if s.strip()]
        else:
            items = [str(s).strip() for s in raw if str(s).strip()]
        if not items:
            items = [DEFAULT_HP_ITEM if kind == "hp" else DEFAULT_MP_ITEM]
        return items

    def read_cash_shop_bar(self, kind: str) -> float | None:
        """OCR the Cash Shop HP/MP bar percent; requires a layout ROI."""
        roi = layout.get_roi(f"cash_shop_{kind}_bar")
        if roi is None:
            return None
        screen = self.capture()
        if screen is None:
            return None
        try:
            text, _ = self.ctx.vision.ocr_bitmap(screen, roi, "bitmap_font/lower", threshold=0.5)
        except Exception:
            return None
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits:
            return None
        try:
            return float(digits)
        except ValueError:
            return None

    # -- worker -----------------------------------------------------------
    def _tick(self) -> None:
        if not self.ctx.bot_running:
            self._force.clear()
            return
        heal = self.ctx.config.bot.heal
        now = time.monotonic()
        for kind in ("hp", "mp"):
            enabled = bool(heal.get(f"fill_cash_shop_{kind}_enabled", False))
            forced = kind in self._force
            if not enabled and not forced:
                continue
            if not forced and not self.ctx.input.is_game_window_focused():
                continue
            trigger = float(heal.get(f"fill_cash_shop_{kind}_trigger", 50.0))
            interval = max(1, int(heal.get(f"fill_cash_shop_{kind}_interval", 30))) * 60
            if not forced and now - self._last_fill[kind] < interval:
                continue
            bar = self.read_cash_shop_bar(kind)
            if bar is None:
                if not forced:
                    self.throttled_log(logging.DEBUG,
                                       "[FillCashShopHpFeature] Cash Shop %s Bar: ROI not configured/unreadable, skipping.",
                                       kind.upper(), interval=30)
                    continue
                bar = 0.0
            log_prefix = "[FillCashShopHpFeature] Cash Shop %s Bar: " % kind.upper()
            self.log.info(log_prefix + str(bar))
            if not forced and bar >= trigger:
                continue
            self.log.info("[FillCashShopHpFeature] %s %s%% < Trigger %s%%. Can fill.",
                          kind.upper(), bar, trigger)
            self._force.discard(kind)
            self._last_fill[kind] = time.monotonic()
            self._fill(kind)

    def _fill(self, kind: str) -> bool:
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return False
        if coord.is_item_management_active() or coord.is_quick_quest_active():
            self.log.info("[FillCashShopHpFeature] Feature khac dang chay, bo qua dot fill nay.")
            return False
        if not coord.request_action(FeaturePriority.FILL_CASH_SHOP, self.feature_name, wait=0.5):
            self.log.info("[FillCashShopHpFeature] RequestAction bi tu choi do feature khac dang chiem quyen.")
            return False
        self.set_status("running")
        ok = False
        try:
            self.log.info("[FillCashShopHpFeature] Tien hanh fill %s Cash Shop...", kind.upper())
            self.log.info("[FillCashShopHpFeature] Dong cac dialog dang mo...")
            self.close_all_dialogs()
            if not self.inv.open_inventory():
                self.log.info("[FillCashShopHpFeature] Khong tim thay cua so inventory.")
                return False
            self.log.info("[FillCashShopHpFeature] Tien hanh fill %s Cash Shop...", kind.upper())
            if not self.inv.select_tab("spend"):
                self.log.info("[FillCashShopHpFeature] Khong tim thay vat pham fill cho shop %s trong tab spend.", kind.upper())
                return False
            items = self._items_for(kind)
            trigger = float(self.ctx.config.bot.heal.get(f"fill_cash_shop_{kind}_trigger", 50.0))
            used_any = False
            for _round in range(10):
                if not self.ctx.bot_running:
                    break
                bar = self.read_cash_shop_bar(kind)
                if bar is not None and bar >= trigger:
                    break
                used = False
                for item in items:
                    if not self.ctx.bot_running:
                        break
                    tmpl = resolve_item_template(item)
                    if tmpl is None:
                        self.log.info("[FillCashShopHpFeature] Khong tim thay anh template cho item %s", item)
                        continue
                    m = self.inv.find_item_by_template(tmpl, scroll=True)
                    if m is None:
                        self.log.info("[FillCashShopHpFeature] Khong tim thay binh shop %s trong tab spend.", item)
                        continue
                    self.ctx.input.mouse_click(*m.center, button="right")
                    time.sleep(0.25)
                    self.inv.confirm_dialog(self.capture())
                    used = True
                    used_any = True
                    time.sleep(0.2)
                if not used:
                    break
            ok = used_any
            self.log.info("[FillCashShopHpFeature] Fill sequence %s.",
                          "completed successfully" if ok else "failed or skipped")
            return ok
        finally:
            if self.ctx.bot_running:
                self.inv.close_inventory()
            coord.release_action(self.feature_name)
            self.set_status("idle")
