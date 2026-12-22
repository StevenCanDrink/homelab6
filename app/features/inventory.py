"""Shared inventory / dialog helpers used by ItemManagement, ItemBuff,
FillCashShop, RevivePet and Shopping features."""
from __future__ import annotations

import glob
import logging
import time
from pathlib import Path
from typing import Any, Optional

from ..paths import IMAGES_DIR
from ..vision.template import Match
from . import layout
from .base import Feature, inven_tpl

log = logging.getLogger("goc.inventory")

ITEM_DIRS = [
    "spend/fragment", "spend/hp", "spend/mana", "spend/buff", "spend/craft",
    "pet/pet", "other", "seal",
]


def resolve_item_template(item: str) -> Optional[str]:
    """Resolve an item identifier to a template path under data/images.

    Accepts either a relative image path (``spend/hp/8820131.png``) or a bare
    item ID / file stem (``8820131``) searched in the known item folders.
    """
    item = str(item).strip()
    if not item:
        return None
    if item.endswith(".png") or "/" in item:
        rel = item if not item.startswith("data/images/") else item[len("data/images/"):]
        p = IMAGES_DIR / rel
        if p.is_file():
            return rel
        # try with .png appended
        p2 = IMAGES_DIR / (rel + ".png")
        if p2.is_file():
            return rel + ".png"
        return rel if (IMAGES_DIR / rel).exists() else None
    stem = item[:-4] if item.endswith(".png") else item
    for d in ITEM_DIRS:
        folder = IMAGES_DIR / d
        if not folder.is_dir():
            continue
        direct = folder / f"{stem}.png"
        if direct.is_file():
            return f"{d}/{stem}.png"
        if (folder / stem).is_file():
            return f"{d}/{stem}"
    # fallback recursive search (limited)
    for p in IMAGES_DIR.rglob(f"{stem}.png"):
        rel = p.relative_to(IMAGES_DIR).as_posix()
        if rel.split("/", 1)[0] not in ("bitmap_font", "captcha", "inven", "login", "quest"):
            return rel
    return None


class InventoryHelper:
    def __init__(self, feature: Feature) -> None:
        self.f = feature
        self.ctx = feature.ctx
        self.log = feature.log

    # -- inventory window -------------------------------------------------
    @property
    def inv_key(self) -> int:
        return int(self.ctx.config.item.general.get("inventory_key_code", 73))

    def _aborted(self) -> bool:
        try:
            if not self.ctx.bot_running:
                return True
            cancel = getattr(self.f, "_cancel", None)
            if cancel is not None and cancel.is_set():
                return True
            return bool(self.f.stop_requested())
        except Exception:
            return False

    def is_inventory_open(self, screen=None) -> bool:
        return self.f.find_template(inven_tpl("inventory.png"), screen=screen) is not None

    def open_inventory(self, retries: int = 3) -> bool:
        self.f.log.info("[ItemManagementFeature] Opening Inventory...")
        screen = self.f.capture()
        if screen is None:
            self.f.log.warning("[ItemManagementFeature] Screen capture failed (game window minimized/unfocused).")
            return False
        if self.is_inventory_open(screen):
            return True
        for attempt in range(max(1, retries)):
            if self._aborted():
                return False
            if not self.ctx.input.is_game_window_focused():
                self.f.log.info("[ItemManagementFeature] Game window unfocused — abort opening inventory.")
                return False
            self.ctx.input.key_press(self.inv_key)
            time.sleep(0.35)
            screen = self.f.capture()
            if screen is None:
                self.f.log.warning("[ItemManagementFeature] Screen capture failed (game window minimized/unfocused).")
                return False
            if self.is_inventory_open(screen):
                return True
            self.f.log.info("[ItemManagementFeature] Inventory not found. Pressing hotkey again to close potential glitched window...")
        return False

    def close_inventory(self) -> None:
        try:
            self.ctx.input.key_press(self.inv_key)
            time.sleep(0.15)
        except Exception:
            pass

    def select_tab(self, tab: str) -> bool:
        """Click an inventory tab template like 'spend', 'other', 'pet'."""
        screen = self.f.capture()
        m = self.f.find_template(inven_tpl(f"{tab}.png"), screen=screen)
        if m is None:
            return False
        self.ctx.input.mouse_click(*m.center)
        time.sleep(0.2)
        return True

    # -- item lookup ------------------------------------------------------
    def find_item(self, item: str, screen=None, threshold: Optional[float] = None,
                  scroll: bool = False, roi_name: str = "inventory_grid") -> Optional[Match]:
        tmpl = resolve_item_template(item)
        if tmpl is None:
            self.f.log.info("[ActionFindSpecificItem] FindItemPath failed for dynamic load: %s", item)
            return None
        if screen is None:
            screen = self.f.capture()
        if threshold is None:
            threshold = float(self.ctx.config.item.detection.get("item_detection_threshold", 0.4))
        roi = layout.get_roi(roi_name)
        m = self.f.find_template(tmpl, screen=screen, threshold=threshold, roi=roi)
        if m is not None or not scroll:
            return m
        max_retry = int(self.ctx.config.item.detection.get("max_retry_count", 3))
        for i in range(max(1, max_retry)):
            if self._aborted():
                return None
            self.f.log.info("[ItemManagementFeature] Scroll check (UsedItems) at %d", i)
            self.ctx.input.mouse_wheel(-480)
            time.sleep(0.18)
            screen = self.f.capture()
            m = self.f.find_template(tmpl, screen=screen, threshold=threshold, roi=roi)
            if m is not None:
                return m
        return None

    def find_item_by_template(self, template: str, screen=None, threshold: Optional[float] = None,
                              roi_name: str = "inventory_grid", scroll: bool = False) -> Optional[Match]:
        if screen is None:
            screen = self.f.capture()
        if threshold is None:
            threshold = float(self.ctx.config.item.detection.get("item_detection_threshold", 0.4))
        roi = layout.get_roi(roi_name)
        m = self.f.find_template(template, screen=screen, threshold=threshold, roi=roi)
        if m is not None or not scroll:
            return m
        for _ in range(max(1, int(self.ctx.config.item.detection.get("max_retry_count", 3)))):
            if self._aborted():
                return None
            self.ctx.input.mouse_wheel(-480)
            time.sleep(0.18)
            screen = self.f.capture()
            m = self.f.find_template(template, screen=screen, threshold=threshold, roi=roi)
            if m is not None:
                return m
        return None

    # -- dialogs ----------------------------------------------------------
    def find_ok_button(self, screen=None) -> Optional[Match]:
        if screen is None:
            screen = self.f.capture()
        roi = layout.get_roi("dialog_ok")
        for name in ("ok.png", "ok1.png", "ok2.png"):
            m = self.f.find_template(inven_tpl(name), screen=screen, roi=roi)
            if m is not None:
                return m
        return None

    def confirm_dialog(self, screen=None) -> bool:
        m = self.find_ok_button(screen)
        if m is None:
            return False
        self.f.log.info("[ItemManagementFeature] Clicking OK button at (%d, %d)", *m.center)
        self.ctx.input.mouse_click(*m.center)
        time.sleep(0.25)
        return True

    def read_input_number(self, screen=None) -> str:
        if screen is None:
            screen = self.f.capture()
        if screen is None:
            return ""
        roi = layout.get_roi("input_number")
        if roi is None:
            h, w = screen.shape[:2]
            roi = (int(w * 0.3), int(h * 0.35), int(w * 0.4), int(h * 0.25))
        try:
            text, score = self.ctx.vision.ocr_bitmap(screen, roi, "bitmap_font/lower", threshold=0.55)
        except Exception:
            return ""
        digits = "".join(ch for ch in text if ch.isdigit())
        self.f.log.info("[ItemManagementFeature] FindInputNumber: Width %d px detected -> Predicted %d digits.",
                        roi[2], len(digits))
        return digits

    def input_number(self, value: int | str, clear_mask: str = "00") -> None:
        """Type a quantity into the dialog input (clearing placeholder zeros)."""
        sval = str(int(value))
        self.log.info("[ItemManagementFeature] Input field found. Entering quantity '%s'...", sval)
        if clear_mask:
            for _ in range(len(clear_mask)):
                self.ctx.input.key_press(0x08)  # backspace
                time.sleep(0.03)
        for ch in sval:
            if ch.isdigit():
                self.ctx.input.key_press(0x30 + int(ch))
                time.sleep(0.04)
        self.ctx.input.key_press(0x0D)  # enter
        time.sleep(0.2)

    # -- item actions -----------------------------------------------------
    def use_item_at(self, match: Match, screen=None) -> bool:
        self.ctx.input.mouse_click(*match.center, button="right")
        time.sleep(0.25)
        screen = self.f.capture()
        # optional input-number dialog
        ok = self.confirm_dialog(screen)
        if not ok:
            # maybe dialog auto-closed (success)
            return True
        return True

    def trash_item(self, item: str, screen=None) -> bool:
        tmpl = resolve_item_template(item)
        if tmpl is None:
            return False
        m = self.find_item_by_template(tmpl, screen=screen, scroll=True)
        if m is None:
            self.f.log.info("[ItemManagementFeature] Trashing %s not found in inventory", item)
            return False
        trash = self.f.find_template(inven_tpl("trash_can.png"), screen=self.f.capture())
        if trash is None:
            self.f.log.info("[ItemManagementFeature] Trash can template not found")
            return False
        self.f.log.info("[ItemManagementFeature] Trashing %s", item)
        self.ctx.input.mouse_drag(m.center[0], m.center[1], trash.center[0], trash.center[1])
        time.sleep(0.35)
        self.confirm_dialog(self.f.capture())
        return True

    def drop_item(self, item: str, screen=None) -> bool:
        tmpl = resolve_item_template(item)
        if tmpl is None:
            return False
        m = self.find_item_by_template(tmpl, screen=screen, scroll=True)
        if m is None:
            self.f.log.info("[ItemManagementFeature] Dropping %s not found in inventory", item)
            return False
        if screen is None:
            screen = self.f.capture()
        h, w = (screen.shape[:2] if screen is not None else (720, 1280))
        drop_pt = layout.get_point("drop_point", (w - 40, h // 2))
        self.f.log.info("[ItemManagementFeature] Dropping %s", item)
        self.ctx.input.mouse_drag(m.center[0], m.center[1], drop_pt[0], drop_pt[1])
        time.sleep(0.35)
        self.confirm_dialog(self.f.capture())
        return True
