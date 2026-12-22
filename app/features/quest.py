"""QuestFeature – Quick Quest automation (accept / complete selected quest)."""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from ..core.coordinator import FeaturePriority
from ..core.context import AppContext
from ..paths import IMAGES_DIR
from . import layout
from .base import VisionFeature, inven_tpl, quest_tpl

log = logging.getLogger("goc.quest")


def list_quest_catalog() -> dict[str, Any]:
    """Read data/images/quest/0/category/categories.json + item templates for the UI."""
    base = IMAGES_DIR / "quest" / "0" / "category"
    catalog: dict[str, Any] = {"categories": []}
    index = base / "categories.json"
    cats: list[dict] = []
    if index.is_file():
        try:
            cats = json.loads(index.read_text(encoding="utf-8"))
        except Exception:
            cats = []
    for cat in cats:
        cid = cat.get("id")
        cdir = base / str(cid)
        items = []
        if cdir.is_dir():
            for p in sorted(cdir.glob("item_*.png"), key=lambda x: _num(x.stem)):
                if p.stem.endswith("_title"):
                    continue
                title = cdir / f"{p.stem}_title.png"
                items.append({
                    "id": p.stem.replace("item_", ""),
                    "template": p.relative_to(IMAGES_DIR).as_posix(),
                    "title": title.relative_to(IMAGES_DIR).as_posix() if title.is_file() else "",
                })
        catalog["categories"].append({
            "id": cid,
            "name": cat.get("name", str(cid)),
            "image": f"quest/0/category/{cat.get('image', f'category_{cid}.png')}",
            "items": items,
        })
    return catalog


def _num(name: str) -> int:
    try:
        return int("".join(ch for ch in name if ch.isdigit()) or 0)
    except ValueError:
        return 0


class QuestFeature(VisionFeature):
    feature_name = "quick_quest"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self._next_run = time.monotonic() + 5.0
        self._force = False
        self._cancel = threading.Event()
        self.current_quest_id = ""
        self.processing = False

    def trigger_now(self) -> None:
        self._cancel.clear()
        self._force = True

    def request_cancel(self) -> None:
        self._cancel.set()
        self._force = False

    def reset_cancel(self) -> None:
        self._cancel.clear()

    def _aborted(self) -> bool:
        return bool(self._cancel.is_set() or self.stop_requested()
                    or not self.ctx.bot_running)

    @property
    def quest_key(self) -> int:
        return int(self.ctx.config.item.general.get("quest_key_code", 85))

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        self.log.info("[QuestFeature] Worker thread started running.")
        try:
            while not self.stop_requested():
                try:
                    self._tick()
                except Exception as exc:  # noqa: BLE001
                    self.log.exception("[QuestFeature] error: %s", exc)
                self.sleep(0.25)
        finally:
            self.log.info("[QuestFeature] Worker thread exited.")

    def _tick(self) -> None:
        if self._cancel.is_set():
            return
        general = self.ctx.config.item.general
        enabled = bool(general.get("enable_quick_quest", False))
        if not enabled:
            return
        interval = max(1, int(general.get("quick_quest_interval_seconds", 10)))
        now = time.monotonic()
        if not self._force and now < self._next_run:
            return
        if not self.ctx.bot_running:
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        if coord.is_item_management_active():
            return
        if not self.ctx.input.is_game_window_focused():
            return
        self._force = False
        self._next_run = now + interval
        if not coord.request_action(FeaturePriority.QUICK_QUEST, self.feature_name, wait=0.4):
            return
        coord.set_quick_quest_active(True)
        self.processing = True
        self.set_status("running", selectedQuest=general.get("selected_quest", ""),
                        currentQuestId=self.current_quest_id, processing=True)
        self.log.info("[QuestFeature] Processing Quick Quest...")
        try:
            self.process_quick_quest(str(general.get("selected_quest", "") or ""))
        finally:
            self.processing = False
            coord.set_quick_quest_active(False)
            coord.release_action(self.feature_name)
            self.set_status("idle", processing=False)

    # -- quest actions ----------------------------------------------------
    def open_quest_window(self) -> bool:
        self.close_all_dialogs()
        self.ctx.input.key_press(self.quest_key)
        time.sleep(0.35)
        screen = self.capture()
        dlg = self.find_template(quest_tpl("Dlg_Quest_Neo.png", "0"), screen=screen)
        if dlg is None:
            self.log.info("[QuestFeature] Failed to open Quest Window for AcceptQuest.")
            return False
        return True

    def close_quest_window(self) -> None:
        self.ctx.input.key_press(self.quest_key)
        time.sleep(0.15)

    def process_quick_quest(self, selected: str) -> bool:
        if not selected:
            self.log.info("[QuestFeature] WorkerLoop: QuestID=0 detected. No quest selected.")
            return False
        if self._aborted():
            return False
        if not self.open_quest_window():
            return False
        aborted = False
        try:
            # selected may be "category:item" or a template path "quest/0/category/1/item_3.png"
            tmpl = self._resolve_quest_template(selected)
            if tmpl is None:
                self.log.info("[QuestFeature] Quest template not found: %s", selected)
                return False
            category_id = tmpl.split("/")[-2] if "/" in tmpl else ""
            self.log.info("[QuestFeature] AcceptQuest: Category=%s, QuestID=%s", category_id, selected)
            if category_id and not self._aborted():
                cat_tmpl = f"quest/0/category/category_{category_id}.png"
                cat_match = self.find_template(cat_tmpl)
                if cat_match is not None:
                    self.log.info("[QuestFeature] Category found. Score: %.3f", cat_match.score)
                    self.ctx.input.mouse_click(*cat_match.center)
                    time.sleep(0.25)
            if self._aborted():
                aborted = True
                return False
            item_match = self.find_template(tmpl)
            if item_match is None:
                self.log.info("[QuestFeature] Quest template not found: %s", tmpl)
                return False
            if self._aborted():
                aborted = True
                return False
            self.log.info("[QuestFeature] Quest Item found. Score: %.3f", item_match.score)
            self.ctx.input.mouse_click(*item_match.center)
            time.sleep(0.25)
            self.current_quest_id = selected
            ok = False
            for btn in ("btn_LQuest_Accept.spr", "btn_LQuest_Complete.spr"):
                if self._aborted():
                    aborted = True
                    break
                for ver in ("0", "1"):
                    if self._aborted():
                        aborted = True
                        break
                    m = self.find_template(quest_tpl(btn, ver))
                    if m is not None:
                        self.ctx.input.mouse_click(*m.center)
                        time.sleep(0.25)
                        if not self._aborted():
                            self.confirm_dialog(self.capture())
                        ok = True
                        break
                if ok or aborted:
                    break
            if ok:
                self.log.info("[QuestFeature] Quick Quest processing completed for %s", selected)
            return ok
        finally:
            if not aborted and not self._aborted():
                self.close_quest_window()

    def _resolve_quest_template(self, selected: str) -> str | None:
        if selected.endswith(".png") or "/" in selected:
            return selected
        parts = selected.replace("-", ":").replace("_", ":").split(":")
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            return f"quest/0/category/{parts[0]}/item_{parts[1]}.png"
        # search all categories for item_<selected>.png
        base = IMAGES_DIR / "quest" / "0" / "category"
        if base.is_dir():
            hits = sorted(base.glob(f"*/item_{selected}.png"))
            if hits:
                return hits[0].relative_to(IMAGES_DIR).as_posix()
        return None

    # -- VGO specific flow (radio_LetterQuest_Auto) ------------------------
    def run_vgo_flow(self) -> bool:
        if not self.open_quest_window():
            self.log.info("[QuestFeature] VGO: Failed to open Quest Window.")
            return False
        try:
            radio = self.find_template(quest_tpl("radio_LetterQuest_Auto.spr", "1"))
            if radio is None:
                self.log.info("[QuestFeature] VGO: radio_LetterQuest_Auto not found.")
                return False
            self.log.info("[QuestFeature] VGO: Clicking radio at (%d, %d)", *radio.center)
            self.ctx.input.mouse_click(*radio.center)
            time.sleep(0.25)
            check = self.find_template(quest_tpl("btn_QuestNeo_Radio.spr", "1"))
            if check is not None:
                self.log.info("[QuestFeature] VGO: Radio checked confirmed. Score=%.3f", check.score)
                return True
            self.log.info("[QuestFeature] VGO: Radio check not confirmed.")
            return False
        finally:
            self.close_quest_window()
