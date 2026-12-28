"""PartyFeature – automatic party accept / invite / scan / share settings.

Port of the reference go_client.exe ``PartyFeature``:

* **Auto accept** is event driven like the original: the ``PartyInviteReq``
  packet hook (logical frame type 0x70) calls :meth:`on_party_invite_req`
  with the inviter name; the dialog OCR fallback (``dialog_2.png``) still
  exists for captures where the logical frame is unavailable.  The decision
  checks mirror ``PartyFeature::AutoAccept`` in the original binary (bot off,
  auto-accept off, empty name, blacklist, AcceptOnly list, CAPTCHA states,
  chat sending -> do not spam keys, accept-all flag).
* While an invite is being accepted the normal-attack key
  (``key_normal_attack``, the exact key the original wait thread spams with
  ``UseSkill`` every 200 ms) is pressed until the party roster contains the
  inviter, a ``ResponseDialog`` packet arrives, a newer invite replaces the
  pending one, the bot stops, or 10 s elapse.
* **Party roster / share settings** are driven by the party packet hooks
  (``PartyUpdate`` 0x74, ``PartyLeave`` 0x72, ``PartyDisband`` 0x73,
  ``PartyHPUpdate`` 0x75) and only fall back to an OCR scan occasionally.
* **Polling frequency is halved** (the heavy screenshot checks are the
  "party hooks"): the auto-accept dialog check runs every 1.0 s instead of
  0.5 s, the member scan every 10 s instead of 5 s, and the idle worker tick
  is 0.5 s instead of 0.25 s.  A faster 0.1 s tick is only used while an
  invite accept is pending (to keep the original 200 ms key cadence).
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

# Check cadence (halved vs. the previous 0.25 s tick / 0.5 s / 5.0 s hooks).
PARTY_TICK = 0.5             # idle worker tick (was 0.25 s)
ACCEPT_TICK = 0.1            # fast tick only while an invite accept is pending
DIALOG_CHECK_INTERVAL = 1.0  # screenshot dialog_2 hook (was 0.5 s)
PARTY_SCAN_INTERVAL = 10.0   # party roster OCR scan (was 5.0 s)

# Original PartyFeature wait-thread constants.
ACCEPT_KEY_INTERVAL = 0.2    # UseSkill(normal attack key) every 200 ms
ACCEPT_TIMEOUT = 10.0        # 10 s deadline (0x2540be400 ns in go_client.exe)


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
        self._next_scan = time.monotonic() + PARTY_SCAN_INTERVAL
        self._next_dialog_check = 0.0
        self._original_shares: Optional[tuple[int, int]] = None
        self._shares_changed = False
        self._last_accept_ts = 0.0
        self._player_cache: dict[str, Any] = {}
        self._cached_images_scanned = False
        # Pending incoming invite accept (original: [this+0x12d3] flag + wait
        # thread; single pending slot, newer invite replaces the older one).
        self._invite_generation = 0
        self._pending_accept: Optional[dict[str, Any]] = None
        # Invite-send response-dialog tracking (original [this+0x12d2]/[0x12d1]).
        self._invite_waiting_response = False
        self._invite_response_seen = False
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

    def _self_in_party(self) -> bool:
        st = self.ctx.state.get()
        pid = st.player.session_id
        return any(m.session_id == pid for m in st.party)

    # -- incoming invite accept (original AutoAccept + wait thread) ---------
    def handle_party_invite(self, name: str, known_name: bool = True) -> bool:
        """Original ``PartyFeature::AutoAccept`` decision + wait start.

        ``known_name=False`` is used by the dialog fallback where the inviter
        name is unknown ('?'); blacklist / AcceptOnly cannot be evaluated then.
        """
        cfg = self.cfg
        name = (name or "").strip()
        display = name or "?"
        if not self.ctx.bot_running:
            self.log.info("[PartyFeature] Bỏ qua lời mời: Bot đang TẮT. (%s)", display)
            return False
        if not bool(cfg.get("party_auto_accept", False)):
            self.log.info("[PartyFeature] Bỏ qua lời mời: Tính năng tự động nhận party đang TẮT. (%s)",
                          display)
            return False
        if not name:
            self.log.info("[PartyFeature] Bỏ qua lời mời: Tên người mời trống.")
            return False
        if known_name and bool(cfg.get("use_blacklist", False)):
            blacklist = {n.lower() for n in self._names("party_blacklist")}
            if name.lower() in blacklist:
                self.log.info("[PartyFeature] Từ chối lời mời: '%s' nằm trong DANH SÁCH ĐEN.", name)
                return False
        if known_name:
            accept_only = {n.lower() for n in self._names("party_accept_only")}
            if accept_only and name.lower() not in accept_only:
                self.log.info(
                    "[PartyFeature] Từ chối lời mời: '%s' KHÔNG nằm trong danh sách được phép (AcceptOnly).",
                    name)
                return False
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active():
            self.log.info("[PartyFeature] Bỏ qua lời mời: Đang giải CAPTCHA.")
            return False
        if coord.is_captcha_pending() or coord.is_captcha_inputting():
            self.log.info("[PartyFeature] Bỏ qua lời mời: Đang giải CAPTCHA (pending/inputting).")
            return False
        accept_all = bool(cfg.get("party_accept_all", False))
        self.log.info("[PartyFeature] TIẾN HÀNH TỰ ĐỘNG NHẬN PARTY từ '%s'. (Chấp nhận tất cả: %s)",
                      name, "Bật" if accept_all else "Tắt")
        if coord.is_chat_sending():
            # Original returns here without pressing keys: Enter in chat will
            # accept the invite dialog naturally.
            self.log.info("[PartyFeature] Đang Chat, không spam phím (Enter sẽ tự nhận party).")
            return False
        old = self._pending_accept
        if old is not None:
            self.log.info("[PartyFeature] Lời mời từ '%s' bị thay bằng lời mời mới hơn.",
                          old.get("name", "?"))
        self._invite_generation += 1
        now = time.monotonic()
        self._pending_accept = {
            "name": name,
            "generation": self._invite_generation,
            "deadline": now + ACCEPT_TIMEOUT,
            "next_at": now,
            "accept_all": accept_all,
        }
        return True

    def _tick_accept(self, now: float) -> None:
        """Original wait-thread loop: spam the normal attack key every 200 ms."""
        pend = self._pending_accept
        if pend is None:
            return
        if not self.ctx.bot_running:
            self.log.info("[PartyFeature] Dừng nhận party từ '%s': bot đã dừng.",
                          pend.get("name", "?"))
            self._pending_accept = None
            return
        if pend["generation"] != self._invite_generation:
            return
        if now >= pend["deadline"]:
            self.log.info(
                "[PartyFeature] Nhận party từ '%s' hết giờ: spam phím đánh thường nhưng không thấy vào party",
                pend.get("name", "?"))
            self._pending_accept = None
            return
        if now >= pend["next_at"]:
            pend["next_at"] = now + ACCEPT_KEY_INTERVAL
            try:
                # InputManager::UseSkill(input, key_normal_attack) in the original
                self.ctx.input.attack()
            except Exception:  # noqa: BLE001
                pass

    def _finish_accept_joined(self, inviter: str) -> None:
        if self._pending_accept is not None:
            self._pending_accept = None
        self.log.info("[PartyFeature] Đã vào party của '%s'.", inviter or "?")

    def on_party_invite_req(self, session_id: int, name: str) -> bool:
        """Packet hook: logical frame 0x70 PartyInviteReq."""
        name = (name or "").strip()
        if not name and session_id:
            # Original resolves the inviter from the known players cache.
            st = self.ctx.state.get()
            for m in st.party:
                if m.session_id == session_id and m.name:
                    name = m.name
                    break
        return self.handle_party_invite(name, known_name=True)

    def on_response_dialog(self, response_id: int = 0) -> None:
        """Packet hook: logical frame 0x17 ResponseDialog."""
        had_pending = self._pending_accept is not None
        if had_pending:
            self._pending_accept = None
        if had_pending or self._invite_waiting_response:
            self.log.info(
                "[PartyFeature] Nhận dialog phản hồi khi đang chờ mời (responseID=%d)",
                int(response_id))
            if self._invite_waiting_response:
                self._invite_response_seen = True
                self._invite_waiting_response = False

    # -- chat / magic word -------------------------------------------------
    def _invite_eligibility(self, sender: str) -> Optional[str]:
        """Return a skip reason (None = allowed) for an outgoing invite."""
        cfg = self.cfg
        if not bool(cfg.get("party_auto_party", False)):
            return "Tự động Party đang tắt"
        if not bool(cfg.get("party_by_magic_word", True)):
            return "Chỉ party theo magic word đang tắt"
        state = self.ctx.state.get()
        party_names = {m.name.lower() for m in state.party if m.name}
        sender_l = sender.lower()
        if bool(cfg.get("party_always_leader", False)) and not self._player_is_leader() \
                and len(state.party) > 0:
            return "đang trong party nhưng không phải chủ party"
        if self._party_full():
            return "party đã đầy (6/6)"
        if bool(cfg.get("party_by_list", False)):
            whitelist = {n.lower() for n in self._names("party_whitelist")}
            if sender_l not in whitelist:
                return "không có trong danh sách mời"
        if sender_l in party_names:
            return "đã có trong party"
        if bool(cfg.get("use_blacklist", False)):
            blacklist = {n.lower() for n in self._names("party_blacklist")}
            if sender_l in blacklist:
                return "nằm trong blacklist"
        if bool(cfg.get("party_use_priority_list", False)):
            priority = {n.lower() for n in self._names("party_priority_list")}
            if sender_l not in priority:
                reserved = [p for p in priority
                            if p not in party_names and p != sender_l]
                if len(state.party) + len(reserved) >= MAX_PARTY_SIZE:
                    return "slot đang giữ cho danh sách ưu tiên"
        return None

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
        reason = self._invite_eligibility(sender)
        if reason:
            if reason == "nằm trong blacklist":
                self.log.info("[CHAT DEBUG] Skipping: %s is in the BLACKLIST.", sender)
            elif reason == "không có trong danh sách mời":
                self.log.info("[CHAT DEBUG] Skipping: %s is not in the WHITELIST (partyByList enabled).", sender)
            elif reason == "slot đang giữ cho danh sách ưu tiên":
                self.log.info("[PartyFeature] Skipping invite for %s - slot is reserved for priority members", sender)
            elif reason == "đã có trong party":
                self.log.info("[CHAT DEBUG] Skipping: %s is already in party.", sender)
            elif reason == "party đã đầy (6/6)":
                self.log.info("[CHAT DEBUG] Skipping: Party is full (6/6).")
            else:
                self.log.info("[CHAT DEBUG] Skipping %s: %s", sender, reason)
            return
        self.log.info("[CHAT DEBUG] Magic Word detected from %s (invite-by-list enabled).", sender)
        self.log.info("[CHAT DEBUG] Valid magic word from %s. Added to party invite queue...", sender)
        with self._queue_lock:
            self._invite_queue.append((sender, time.monotonic()))
            qlen = len(self._invite_queue)
        self.log.info("[PartyFeature] Xếp hàng mời '%s' | hàng đợi: %d", sender, qlen)

    def enqueue_invite(self, name: str) -> None:
        with self._queue_lock:
            self._invite_queue.append((name.strip(), time.monotonic()))

    def clear_pending(self) -> None:
        with self._queue_lock:
            self._invite_queue.clear()
        self._pending_accept = None

    # -- worker -----------------------------------------------------------
    def loop(self) -> None:
        while not self.stop_requested():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001
                self.log.exception("[PartyFeature] error: %s", exc)
            self.sleep(ACCEPT_TICK if self._pending_accept is not None else PARTY_TICK)

    def _tick(self) -> None:
        now = time.monotonic()
        if self._pending_accept is not None:
            self._tick_accept(now)
        if not self.ctx.bot_running:
            return
        if not self.ctx.input.is_game_window_focused():
            return
        coord = self.ctx.coordinator
        if coord.is_critical_mode_active() or coord.is_captcha_pending() or coord.is_captcha_inputting():
            return
        self._process_invite_queue(now)
        if now >= self._next_dialog_check:
            self._next_dialog_check = now + DIALOG_CHECK_INTERVAL
            self._check_auto_accept()
        if now >= self._next_scan:
            self._next_scan = now + PARTY_SCAN_INTERVAL
            self.scan_party_members()
            self._update_shares()

    # -- auto accept dialog (fallback when no packet hook fires) -----------
    def _check_auto_accept(self) -> None:
        cfg = self.cfg
        if not bool(cfg.get("party_auto_accept", False)):
            return
        coord = self.ctx.coordinator
        if coord.is_captcha_pending() or coord.is_captcha_inputting():
            self.log.debug("[DEBUG DIALOG] Skipping invite: solving CAPTCHA (pending/inputting).")
            return
        if coord.is_chat_sending():
            self.log.debug("[DEBUG DIALOG] Chat is active, not spamming keys (Enter auto-accepts party).")
            return
        if self._pending_accept is not None:
            return
        now = time.monotonic()
        if now - self._last_accept_ts < DIALOG_CHECK_INTERVAL:
            return
        self._last_accept_ts = now
        screen = self.capture()
        if screen is None:
            return
        dialog = self.find_template(inven_tpl("dialog_2.png"), screen=screen)
        if dialog is None:
            return
        # Inviter name is unknown from the dialog image: same as '?' in the old
        # dialog path; packet hook path enforces the real name rules.
        self.handle_party_invite("?", known_name=False)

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
        reason = self._invite_eligibility(name)
        if reason:
            self.log.info("[PartyFeature] Bỏ mời '%s': %s", name, reason)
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
            self._invite_waiting_response = True
            self._invite_response_seen = False
            self._next_scan = time.monotonic() + PARTY_TICK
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

    # -- party roster packet hooks ----------------------------------------
    def on_party_update(self, members: list[Any]) -> None:
        """Packet hook: logical frame 0x74 PartyUpdate (roster is in state)."""
        pend = self._pending_accept
        if pend is not None:
            inviter = str(pend.get("name") or "").lower()
            names = {str(getattr(m, "name", "") or "").lower() for m in members}
            if (inviter and inviter != "?" and inviter in names) or (
                    inviter == "?" and len(members) >= 2):
                self._finish_accept_joined(pend.get("name", "?"))
        if self._invite_waiting_response and len(members) > 1:
            self._invite_waiting_response = False
        self._update_shares()

    def on_party_leave(self, session_id: int) -> None:
        """Packet hook: logical frame 0x72 PartyLeave."""
        party = self.ctx.state.get().party
        if not party and self._shares_changed:
            self._on_disbanded()

    def on_party_disband(self) -> None:
        """Packet hook: logical frame 0x73 PartyDisband."""
        self._on_disbanded()

    def on_party_hp_update(self, session_id: int) -> None:
        """Packet hook: logical frame 0x75 PartyHPUpdate (state already updated)."""
        return

    def _on_disbanded(self) -> None:
        if self._shares_changed:
            self.log.info("[PartyFeature] Party disbanded. Resetting states.")
            self._shares_changed = False
            self.log.info("[PartyFeature] Restoring original Loot Share to 0")
        self._invite_waiting_response = False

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
