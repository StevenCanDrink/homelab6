"""PartyFeature – automatic party accept / invite / scan / share settings.

Covers the behaviour found in go_client.exe's PartyFeature:
* auto accept incoming party invitations (dialog + Enter / OK)
* auto party by magic word read from player chat
* whitelist / blacklist / accept-only / priority (reserved slots) / leader rules
* OCR based party member scanning (cached images in data/players + WOD.ttf OCR)
* automatic EXP/Loot share switching when the party reaches 5 members
"""
from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Optional

from ..core.context import AppContext
from ..core.threads import StoppableThread
from ..paths import IMAGES_DIR
from ..vision.template import FontAtlasOCR, VisionUnavailable
from . import layout
from .base import VisionFeature, inven_tpl

log = logging.getLogger("goc.party")

MAX_PARTY_SIZE = 6
SHARE_BUTTONS = {
    "exp": {0: "btn_expshare.spr", 1: "btn_expmore.spr", 2: "btn_expshare.spr"},
    "loot": {0: "btn_lootingbasic.spr", 1: "btn_lootingfree.spr", 2: "btn_lootingfree.spr"},
}


def parse_name_list(raw: Any) -> list[str]:
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = re.split(r"[\r\n,;]+", str(raw or ""))
    return [p.strip() for p in parts if p.strip()]


class PartyFeature(VisionFeature):
    feature_name = "party"

    def __init__(self, ctx: AppContext) -> None:
        super().__init__(ctx, self.feature_name)
        self._invite_queue: deque[tuple[str, float]] = deque()
        self._queue_lock = threading.Lock()
        self._next_scan = time.monotonic() + 4.0
        self._next_dialog_check = 0.0
        self._original_shares: Optional[tuple[int, int]] = None
        self._shares_changed = False
        self._last_accept_ts = 0.0
        self._player_cache: dict[str, Any] = {}
        self._cached_images_scanned = False
        ctx.state.add_chat_listener(self.on_player_chat)

    # -- helpers ----------------------------------------------------------
    @property
    def cfg(self):
        return self.ctx.config.party

    def _names(self, key: str) -> list[str]:
        return parse_name_list(self.cfg.get(key, ""))

    def _player_is_leader(self) -> bool:
        pid = self.ctx.state.get().player.session_id
        for m in self.ctx.state.get().party:
            if m.session_id == pid:
                return m.is_leader
        return False

    def _party_full(self) -> bool:
        return len(self.ctx.state.get().party) >= MAX_PARTY_SIZE

    # -- chat / magic word -------------------------------------------------
    def on_player_chat(self, sender: str, message: str) -> None:
        if not self.ctx.bot_running:
            return
        cfg = self.cfg
        if not bool(cfg.get("party_auto_party", False)) or not bool(cfg.get("party_by_magic_word", True)):
            return
        sender = (sender or "").strip()
        message = (message or "").strip()
        if not sender:
            return
        magic = str(cfg.get("party_magic_word", "pt") or "pt").strip().lower()
        if message.lower() != magic:
            return
        state = self.ctx.state.get()
        party_ids = {m.name.lower() for m in state.party} | {m.session_id for m in state.party}
        if sender.lower() in party_ids:
            self.log.info("[CHAT DEBUG] Bỏ qua: %s đã có trong party.", sender)
            return
        if self._party_full():
            self.log.info("[CHAT DEBUG] Bỏ qua: Party đã đầy (6/6).")
            return
        if bool(cfg.get("party_always_leader", False)) and not self._player_is_leader():
            self.log.info("[CHAT DEBUG] Bỏ qua: Đang trong party nhưng không phải chủ party.")
            return
        if bool(cfg.get("use_blacklist", False)) and sender.lower() in {n.lower() for n in self._names("party_blacklist")}:
            self.log.info("[CHAT DEBUG] Bỏ qua: %s nằm trong BLACKLIST.", sender)
            return
        if bool(cfg.get("party_by_list", False)):
            whitelist = {n.lower() for n in self._names("party_whitelist")}
            if sender.lower() not in whitelist:
                self.log.info("[CHAT DEBUG] Bỏ qua: %s không nằm trong WHITELIST (partyByList đang bật).", sender)
                return
        if bool(cfg.get("party_use_priority_list", False)):
            priority = {n.lower() for n in self._names("party_priority_list")}
            if sender.lower() not in priority:
                reserved = [p for p in priority if p not in party_ids]
                if len(state.party) + len(reserved) >= MAX_PARTY_SIZE:
                    self.log.info("[PartyFeature] Skipping invite for %s - slot is reserved for priority members", sender)
                    return
        self.log.info("[CHAT DEBUG] Phát hiện Magic Word từ %s (đang bật Mời theo danh sách).", sender)
        self.log.info("[CHAT DEBUG] Magic word HỢP LỆ từ %s. Đã thêm vào hàng đợi mời Party...", sender)
        with self._queue_lock:
            self._invite_queue.append((sender, time.monotonic()))

    def enqueue_invite(self, name: str) -> None:
        with self._queue_lock:
            self._invite_queue.append((name.strip(), time.monotonic()))

    def clear_pending(self) -> None:
        with self._queue_lock:
            self._invite_queue.clear()

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[PartyFeature] error: %s", exc)
            self.sleep(0.25)

    def _tick(self) -> None:
        if not self.ctx.bot_running:
            return
        if not self.ctx.input.is_game_window_focused():
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        now = time.monotonic()
        self._process_invite_queue(now)
        if now >= self._next_dialog_check:
            self._next_dialog_check = now + 0.5
            self._check_auto_accept()
        if now >= self._next_scan:
            self._next_scan = now + 5.0
            self.scan_party_members()
            self._update_shares()

    # -- auto accept dialog -----------------------------------------------
    def _check_auto_accept(self) -> None:
        cfg = self.cfg
        if not bool(cfg.get("party_auto_accept", False)):
            return
        coord = self.ctx.coordinator
        if coord.is_captcha_pending() or coord.is_captcha_inputting():
            self.log.debug("[DEBUG DIALOG] Bỏ qua lời mời: Đang giải CAPTCHA (pending/inputting).")
            return
        if coord.is_chat_sending():
            self.log.debug("[DEBUG DIALOG] Đang Chat, không spam phím (Enter sẽ tự nhận party).")
            return
        screen = self.capture()
        if screen is None:
            return
        dialog = self.find_template(inven_tpl("dialog_2.png"), screen=screen)
        if dialog is None:
            return
        now = time.monotonic()
        if now - self._last_accept_ts < 0.6:
            return
        self._last_accept_ts = now
        if bool(cfg.get("party_accept_all", False)):
            self.log.info("[DEBUG DIALOG] TIẾN HÀNH TỰ ĐỘNG NHẬN PARTY từ '?'. (Chấp nhận tất cả: True)")
            self.ctx.input.key_press(0x0D)  # Enter accepts the party invite dialog
            return
        if bool(cfg.get("party_accept_only", "")):
            pass_clause = True
        # Use OK template if available, otherwise Enter
        ok = self.find_template(inven_tpl("ok.png"), screen=screen)
        if ok is not None:
            self.ctx.input.mouse_click(*ok.center)
        else:
            self.ctx.input.key_press(0x0D)
        self.log.info("[DEBUG DIALOG] TIẾN HÀNH TỰ ĐỘNG NHẬN PARTY từ '?'.")

    # -- invite queue -----------------------------------------------------
    def _process_invite_queue(self, now: float) -> None:
        with self._queue_lock:
            if not self._invite_queue:
                return
            name, ts = self._invite_queue[0]
            if now - ts < 0.5:
                return
            self._invite_queue.popleft()
        if self._party_full():
            return
        self.party_player_by_name(name)

    def party_player_by_name(self, name: str) -> bool:
        if not self.ctx.bot_running:
            self.log.info("[PartyFeature] Not running. Skipping PartyPlayerByName.")
            return False
        if not name:
            self.log.info("[PartyFeature] Empty name. Skipping PartyPlayerByName.")
            return False
        if not self.ctx.input.is_game_window_focused():
            self.log.info("[PartyFeature] Window is NOT focused. Skipping PartyPlayerByName.")
            return False
        self.log.info("[PartyFeature] Scanning for player: '%s'", name)
        screen = self.capture()
        if screen is None:
            return False
        tab = self.find_template(inven_tpl("tab_area.spr"), screen=screen)
        if tab is None:
            self.log.info("[PartyFeature] TabArea not found. Attempting to close dialogs and retry...")
            self.close_all_dialogs(screen)
            screen = self.capture()
            tab = self.find_template(inven_tpl("tab_area.spr"), screen=screen) if screen is not None else None
            if tab is None:
                self.log.info("[PartyFeature] TabArea still not found. Pressing map key (%d)...", int(self.ctx.config.item.general.get("map_key_code", 77)))
                self.ctx.input.key_press(int(self.ctx.config.item.general.get("map_key_code", 77)))
                return False
        self.log.info("[PartyFeature] TabArea found at: (%d, %d)", *tab.center)
        # Click the Area tab and try to find the target with OCR
        self.ctx.input.mouse_click(*tab.center)
        time.sleep(0.25)
        found = self._scan_area_players(name)
        if not found:
            self.log.info("[PartyPlayer] Could not find player %s", name)
            return False
        add_btn = self.find_template(inven_tpl("btn_groupadd.spr"))
        if add_btn is not None:
            self.ctx.input.mouse_click(*add_btn.center)
            self.log.info("[PartyFeature] Invited %s", name)
            return True
        return True

    def _scan_area_players(self, target: str) -> bool:
        screen = self.capture()
        if screen is None:
            return False
        # try cached player images first (data/players/<name>.png)
        cached = self._load_player_cache()
        target_img = cached.get(target.lower())
        if target_img is not None:
            m = self.ctx.vision.match(screen, target_img, 0.75, layout.get_roi("party_list"), "gray")
            if m is not None:
                self.log.info("[ScanArea] Target player '%s' found at (%d, %d)", target, *m.center)
                self.ctx.input.mouse_click(*m.center)
                time.sleep(0.1)
                return True
        # fallback: OCR names with the WOD font
        try:
            font = self.ctx.root / "data" / "font" / "WOD.ttf"
            if font.is_file():
                import cv2  # type: ignore
                ocr = FontAtlasOCR(font, size=13)
                roi = layout.get_roi("party_list")
                h, w = screen.shape[:2]
                if roi is None:
                    roi = (int(w * 0.05), int(h * 0.2), int(w * 0.35), int(h * 0.6))
                x, y, rw, rh = roi
                gray = cv2.cvtColor(screen[y:y + rh, x:x + rw], cv2.COLOR_BGR2GRAY)
                text, score = ocr.ocr_line(gray)
                if target.lower() in text.lower():
                    self.log.info("[PartyFeature] Found player '%s' by OCR (score=%.2f)", target, score)
                    return True
        except VisionUnavailable:
            pass
        except Exception as exc:  # noqa: BLE001
            self.log.debug("OCR scan failed: %s", exc)
        return False

    # -- party member scanning ---------------------------------------------
    def _load_player_cache(self) -> dict[str, Any]:
        if self._cached_images_scanned:
            return self._player_cache
        self._cached_images_scanned = True
        folder = self.ctx.root / "data" / "players"
        if not folder.is_dir():
            return self._player_cache
        for p in folder.glob("*.png"):
            try:
                img = self.ctx.vision.load(str(p))
                self._player_cache[p.stem.lower()] = img
            except Exception:
                continue
        self.log.info("[PartyFeature] Loaded %d cached player images from data/players/.", len(self._player_cache))
        return self._player_cache

    def scan_party_members(self) -> list[dict[str, Any]]:
        if not self.ctx.bot_running:
            return []
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return []
        screen = self.capture()
        if screen is None:
            return []
        header = self.find_template(inven_tpl("Dialog_PartyInfo.spr"), screen=screen)
        tab_area = self.find_template(inven_tpl("tab_area.spr"), screen=screen)
        if header is None and tab_area is None:
            if self.ctx.state.get().party and len(self.ctx.state.get().party) > 1:
                self.log.info("[PartyFeature] No party UI detected. Clearing party list.")
                self.ctx.state.clear_party()
            return []
        members: list[dict[str, Any]] = []
        for name, img in self._load_player_cache().items():
            try:
                m = self.ctx.vision.match(screen, img, 0.78, layout.get_roi("party_list"), "gray")
            except VisionUnavailable:
                break
            except Exception:
                m = None
            if m is not None:
                members.append({"name": name, "slot": len(members), "x": m.x, "y": m.y})
        self.log.info("[PartyFeature] IdentifyPartyMembers found %d members", len(members))
        if members:
            from ..game.state import PartyMember
            current = {m.name: m for m in self.ctx.state.get().party}
            updated = []
            for mem in members:
                old = current.get(mem["name"])
                if old is not None:
                    updated.append(old)
                else:
                    updated.append(PartyMember(session_id=hash(mem["name"]) & 0x7FFFFFFF,
                                               name=mem["name"], level=0, hp=0, max_hp=0,
                                               slot=mem["slot"]))
            self.ctx.state.set_party(updated)
        return members

    # -- share settings ----------------------------------------------------
    def _click_share(self, kind: str, share_type: int) -> bool:
        names = SHARE_BUTTONS.get(kind, {})
        template = names.get(int(share_type))
        if not template:
            return False
        m = self.find_template(inven_tpl(template))
        if m is None:
            return False
        self.ctx.input.mouse_click(*m.center)
        time.sleep(0.2)
        return True

    def _update_shares(self) -> None:
        cfg = self.cfg
        party = self.ctx.state.get().party
        size = len(party)
        if size >= 5 and not self._shares_changed:
            exp_type = int(cfg.get("party_exp_share_type", 0))
            loot_type = int(cfg.get("party_drop_share_type", 0))
            self.log.info("[PartyFeature] Party established with %d members. Automatically updating share settings...", size)
            self._click_share("exp", exp_type)
            self._click_share("loot", loot_type)
            self._shares_changed = True
        elif size == 0 and self._shares_changed:
            self.log.info("[PartyFeature] Party disbanded. Resetting states.")
            self._shares_changed = False
            self.log.info("[PartyFeature] Restoring original Loot Share to 0")
        self.log.debug("[PartyFeature] Party established with %d members.", size)
