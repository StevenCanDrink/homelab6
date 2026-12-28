"""ApplicationService – wires config, state, input, features and hotkeys.

All account-related subsystems (login/register/EULA/subscription/payment/
Telegram/cloud protocol) were intentionally dropped; every other feature of
the original GoC client is orchestrated from here.
"""
from __future__ import annotations

import ctypes
import logging
import subprocess
import threading
import time
from collections import deque
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

from .. import APP_NAME, __version__
from ..config import ConfigStore
from ..core.context import AppContext
from ..core.coordinator import ExecutionCoordinator
from ..events import EventBus, RingLogHandler, setup_logging
from ..features.auto_login import AutoLoginFeature
from ..features.captcha import CaptchaFeature
from ..features.chat import ChatManager
from ..features.fill_cashshop import FillCashShopHpFeature
from ..features.item_buff import ItemBuffFeature
from ..features.item_processor import ItemManagementFeature
from ..features.party import PartyFeature
from ..features.patrol import PatrolController
from ..features.quest import QuestFeature
from ..features.recovery import RecoveryFeature
from ..features.revive_pet import RevivePetFeature
from ..features.shopping import ShoppingFeature
from ..game.controllers import (
    AutoFocusController, BuffController, CombatController, HealController,
    LAST_ATTACK_CAST, LAST_BUFF_CAST, LockMapController, LootController,
)
from ..game.live_hud import LiveHudReader
from ..game.live_map_detect import identify_map_strict
from ..game.map_decoder import MapFormatError
from ..game.map_service import MapService
from ..game.monster_data import MonsterCatalog
from ..game.navigator import PlatformNavigator
from ..game.pathfinder import PathFinder
from ..game.simulator import SimulationSource
from ..game.state import GameStateStore, MonsterInfo, PartyMember
from ..net import packet_capture as net_capture
from ..net.game_packet_decoder import GamePacket, GamePacketDecoder, special_event_for
from ..net.goc_protocol import (
    MSG_GAME_STATE,
    MSG_MAP_BINARY,
    MSG_MAP_SEGMENT,
    MSG_MONSTER_UPDATE,
    MSG_PARTY_DISBAND,
    MSG_PARTY_HP_UPDATE,
    MSG_PARTY_INVITE_REQ,
    MSG_PARTY_LEAVE,
    MSG_PARTY_UPDATE,
    MSG_PLAYER_CHAT,
    MSG_RESPONSE_DIALOG,
    decode_goc_frame,
)
from ..net.live_protocol import (
    OP_ENTITY_UPDATE,
    decode_live_frame,
    decode_live_udp,
    is_live_frame,
)
from ..paths import ROOT
from ..vision.template import TemplateMatcher
from ..winapi import user32 as u
from ..winapi.capture import ScreenCapture
from ..winapi.hotkeys import HotkeyManager
from ..winapi.input import InputManager
from ..winapi.window import WindowFocusMonitor

HOTKEY_SLOTS = {
    1: "start_stop",
    2: "item_manager",
    3: "shopping",
    4: "buff",
    5: "auto_login",
}


class ApplicationService:
    def __init__(self, root: Path | None = None, simulate: bool = False,
                 dry_run: bool = False, log_level: int = logging.INFO,
                 console_log: bool = True) -> None:
        self.root = Path(root or ROOT)
        self.simulate = bool(simulate)
        self.dry_run = bool(dry_run) or self.simulate
        self.bus = EventBus()
        self.ring_log: RingLogHandler = setup_logging(self.bus, log_level, console_log)
        self.log = logging.getLogger("goc.application")
        self.lock = threading.RLock()
        self.started = False
        self.bot_running = False
        self.started_at = time.time()
        self._last_bot_start = 0.0
        self._input_actions: deque[dict] = deque(maxlen=80)

        # Subsystems
        self.config = ConfigStore(self.root, self.bus)
        self.state = GameStateStore(self.bus)
        self.maps = MapService(self.root, self.bus)
        self.monster_catalog = MonsterCatalog(game_dirs=[self.root], map_dirs=self.maps.map_dirs)
        self.state.add_map_change_listener(self._on_map_changed)
        self.pathfinder = PathFinder(logging.getLogger("goc.pathfinder"))
        self.packet_decoder = GamePacketDecoder(logging.getLogger("goc.net"))
        self.packet_capture: Optional[net_capture.PacketCapture] = None
        self._net_packets: deque[dict] = deque(maxlen=120)
        self._ingest_stats: dict[str, Any] = {
            "goc_frames": 0, "raw_packets": 0, "last_frame_at": 0.0,
            "last_packet_at": 0.0, "by_type": {},
            "live_entity_updates": 0, "live_clears": 0, "live_udp": 0,
        }
        self._live_slots: dict[int, dict[str, Any]] = {}
        self._live_detect_sig: dict[int, tuple[int, int]] = {}
        self._live_detect_last = 0.0
        self._live_detect_busy = False
        self._live_map_epoch = 0
        self._warp_candidate: Optional[dict[str, Any]] = None
        self._warp_skip_clear = False
        self._capture_endpoints: list[tuple[str, int]] = []
        self.coordinator = ExecutionCoordinator()
        self.window = WindowFocusMonitor(str(self.config.item.autologin.get("al_game_window", "GhostOnlineVTC")))
        self.capture = ScreenCapture()
        self.input = InputManager(dry_run=self.dry_run, config_store=self.config,
                                  window_monitor=self.window, capture=self.capture,
                                  action_callback=self._on_input_action)
        self.input.simulate = self.simulate
        self.input.set_enable_chat_check(bool(self.config.item.general.get("enable_chat_check", True)))
        self.vision = TemplateMatcher(self.root, cc_path=str(self.config.item.general.get("cc_path", "data/images/")))
        self.ctx = AppContext(
            root=self.root, config=self.config, bus=self.bus, state=self.state,
            input=self.input, window=self.window, capture=self.capture,
            coordinator=self.coordinator, vision=self.vision,
            log=logging.getLogger("goc.ctx"), dry_run=self.dry_run, simulate=self.simulate,
        )
        self.ctx.app = self
        self.ctx.extra["maps"] = self.maps
        self.ctx.extra["pathfinder"] = self.pathfinder
        self.ctx.extra["warp_pending"] = False
        self.navigator: Optional[PlatformNavigator] = None
        self.ctx.extra["navigator"] = None

        # Controllers
        self.combat = CombatController(self.ctx)
        self.heal = HealController(self.ctx)
        self.buff = BuffController(self.ctx)
        self.loot = LootController(self.ctx)
        self.lockmap = LockMapController(self.ctx)
        self.ctx.extra["lockmap"] = self.lockmap
        self.autofocus = AutoFocusController(self.ctx)
        self.chat = ChatManager(self.ctx)
        self.patrol = PatrolController(self.ctx)

        # Features
        self.item_management = ItemManagementFeature(self.ctx)
        self.item_buff = ItemBuffFeature(self.ctx)
        self.fill_cashshop = FillCashShopHpFeature(self.ctx)
        self.revive_pet = RevivePetFeature(self.ctx)
        self.quest = QuestFeature(self.ctx)
        self.shopping = ShoppingFeature(self.ctx)
        self.party = PartyFeature(self.ctx)
        self.captcha = CaptchaFeature(self.ctx)
        self.auto_login = AutoLoginFeature(self.ctx)
        self.recovery = RecoveryFeature(self.ctx)

        self.features = {
            "item_management": self.item_management,
            "item_buff": self.item_buff,
            "fill_cashshop": self.fill_cashshop,
            "revive_pet": self.revive_pet,
            "quick_quest": self.quest,
            "shopping": self.shopping,
            "party": self.party,
            "captcha": self.captcha,
            "auto_login": self.auto_login,
            "recovery": self.recovery,
        }
        self._threads = [
            self.combat, self.heal, self.buff, self.loot, self.lockmap, self.autofocus,
            self.chat, self.patrol, *self.features.values(),
        ]
        self.hotkeys = HotkeyManager()
        self.hud_reader: Optional[LiveHudReader] = None
        self.sim_source: Optional[SimulationSource] = None
        if self.simulate:
            self.sim_source = SimulationSource(self.ctx)

        # wire state -> events
        self.state.add_map_change_listener(self._on_map_change)
        self.window.add_listener(self._on_focus_change)
        self._register_window_events()

    # -- lifecycle --------------------------------------------------------
    def start(self) -> None:
        with self.lock:
            if self.started:
                return
            self.started = True
            self.input.start()
            if not self.simulate:
                self.window.initialize(str(self.config.item.autologin.get("al_game_window", "GhostOnlineVTC")))
                self.hotkeys.start()
                self.refresh_hotkeys()
            for t in self._threads:
                if not t.is_alive():
                    t.start()
            if self.sim_source is not None:
                self.sim_source.start()
            if not self.simulate:
                if self.hud_reader is None:
                    self.hud_reader = LiveHudReader(self)
                if not self.hud_reader.is_alive():
                    self.hud_reader.start()
            self.log.info("%s backend ready (version %s, simulate=%s, dry_run=%s)",
                          APP_NAME, __version__, self.simulate, self.dry_run)
            self.bus.publish("app_ready", {"version": __version__, "simulate": self.simulate})

    def shutdown(self) -> None:
        with self.lock:
            if not self.started:
                return
            self.started = False
            self.log.info("Shutting down backend...")
            try:
                self.stop_bot()
            except Exception:
                pass
            try:
                self.stop_packet_capture()
            except Exception:
                pass
            for t in reversed(self._threads):
                try:
                    t.stop(timeout=2.0)
                except Exception:
                    pass
            if self.sim_source is not None:
                self.sim_source.stop(timeout=1.5)
            if self.hud_reader is not None:
                try:
                    self.hud_reader.stop(timeout=2.0)
                except Exception:
                    pass
                self.hud_reader = None
            try:
                self.auto_login.stop_sequence()
            except Exception:
                pass
            try:
                self.hotkeys.shutdown()
            except Exception:
                pass
            try:
                self.window.shutdown()
            except Exception:
                pass
            try:
                self.input.shutdown()
            except Exception:
                pass
            self.bus.publish("app_shutdown", None)

    # -- callbacks --------------------------------------------------------
    def _on_input_action(self, topic: str, entry: dict) -> None:
        self._input_actions.append(entry)
        self.bus.publish("input_action", entry)

    def _on_map_change(self, old: str, new: str) -> None:
        if new:
            self.log.info("[INFO] Map changed to: %s", new)
        else:
            self.log.info("[INFO] Map changed: %s → unidentified", old or "?")
        self.patrol.waypoint_index = 0
        if old and old != new and not self._warp_skip_clear:
            self._live_slots.clear()
            self._live_detect_sig.clear()
            self._live_detect_last = 0.0
            self.state.clear_monsters()
        if new:
            if old != new:
                self.navigator = None
                self.ctx.extra["navigator"] = None
            self._load_map(new)
            self.lockmap.note_map_identified(new)
        else:
            self.navigator = None
            self.ctx.extra["navigator"] = None

    def _on_focus_change(self, state_code: int) -> None:
        names = {0: "not_found", 1: "focused", 2: "unfocused"}
        self.log.info("[INFO] Game window focus: %s", names.get(state_code, state_code))

    def _register_window_events(self) -> None:
        """Event hooks expected from a packet source (Npcap or API debug)."""
        # Methods are exposed on the service; PacketCapture integration calls them.

    # -- map decoding / state ingestion ------------------------------------
    def _load_map(self, key: str, sync_navigator: bool = True):
        """Decode map ``key`` and sync platforms into the PathFinder."""
        if not key:
            return None
        decoded = self.maps.load(key)
        if decoded is None:
            return None
        md = self.maps.map_data_for_pathfinder(key)
        if md is not None:
            tile_mode = bool(self.config.bot.bot.get("enable_tile_pathfinding", False))
            self.pathfinder.init(md, tile_mode=tile_mode)
            self.log.info("[Map] PathFinder synced for %s: %d platforms (tile_mode=%s)",
                          key, len(md.platforms), tile_mode)
        if sync_navigator:
            try:
                self.navigator = PlatformNavigator(decoded)
                self.ctx.extra["navigator"] = self.navigator
                self.log.info("[Nav] Map graph %s: %d platforms, %d ropes, %d edges",
                              key, len(self.navigator.platforms), len(self.navigator.ropes),
                              sum(len(v) for v in self.navigator.edges.values()))
                self._refresh_monster_fly_flags()
            except Exception as exc:  # noqa: BLE001
                self.navigator = None
                self.ctx.extra["navigator"] = None
                self.log.debug("[Nav] Failed to build graph for %s: %s", key, exc)
        return decoded

    def _is_monster_flying(self, x: float, y: float) -> bool:
        """Live monster is flying when it is not standing on any terrain surface.

        Ground monsters from the live protocol sit ~1px above the exact
        heightfield surface (surface_y); a low-hovering flying monster can be
        only ~30px up, so the old ">60px above platform median" heuristic
        missed it.  With the exact heightfield platforms, any monster outside
        a small surface tolerance is airborne/flying.
        """
        nav = self.navigator
        if nav is None or not nav.platforms:
            return False
        return nav.platform_at(x, y, y_tol=8.0, x_margin=24.0) < 0

    def _refresh_monster_fly_flags(self) -> None:
        """Re-evaluate is_fly for monsters already in state after map load."""
        monsters = self.state.get().monsters
        if not monsters:
            return
        changed = False
        for m in monsters:
            info = self._live_slots.get(m.slot) or {}
            fly = bool(info.get("fly_flag")) or self._is_monster_flying(m.x, m.y)
            if m.is_fly != fly:
                m.is_fly = fly
                changed = True
        if changed:
            self.state.set_monsters(monsters)

    def prepare_map(self, key: str) -> Optional[dict]:
        """Load a decoded map for viewing (metadata only, no runtime side effects).

        Must not touch the live PathFinder / navigator / monster state: the
        Overview tab requests this every time it displays a map.
        """
        key = (key or "").strip()
        if not key:
            return None
        if self.maps.load(key) is None:
            return None
        return self.maps.metadata(key)

    def ingest_map_binary(self, key: str, data: bytes, select: bool = True,
                          source: str = "api") -> dict:
        key = (key or "").strip()
        if not key:
            raise ValueError("map key is required")
        self.maps.ingest_binary(key, data, source=source)
        self._load_map(key)
        if select:
            self.state.set_connection(connected=True, logged_in=True)
            self.state.set_map(key)
        return self.maps.snapshot_for(key)

    def ingest_goc_frame(self, frame: bytes) -> dict:
        """Decode one logical GoC ProtocolHandler message and apply it to state."""
        frame = bytes(frame)
        self._ingest_stats["goc_frames"] += 1
        self._ingest_stats["last_frame_at"] = time.time()
        try:
            decoded = decode_goc_frame(frame)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        mtype = decoded.get("type")
        if mtype is not None:
            by_type = self._ingest_stats["by_type"]
            by_type[str(mtype)] = by_type.get(str(mtype), 0) + 1
        summary: dict[str, Any] = {"ok": True, "type": mtype, "applied": False}
        if "error" in decoded:
            summary.update({"ok": False, "error": decoded["error"],
                            "length": decoded.get("length")})
            return summary
        if mtype == MSG_GAME_STATE:
            direction = 1 if int(decoded.get("direction", 1)) >= 0 else -1
            self.state.update_player(
                session_id=int(decoded["session_id"]),
                hp=int(decoded["hp"]), max_hp=int(decoded["max_hp"]),
                mp=int(decoded["mp"]), max_mp=int(decoded["max_mp"]),
                fury=int(decoded["fury"]), max_fury=int(decoded["max_fury"]),
                x=float(decoded["x"]), y=float(decoded["y"]),
                is_moving=bool(decoded["is_moving"]), direction=direction,
                avatar_state=max(0, min(2, int(decoded["avatar_state"]))),
                avatar_duration=int(decoded["avatar_duration"]),
                state_name="Moving" if decoded["is_moving"] else "Idle",
            )
            self.state.set_connection(connected=True, logged_in=True)
            summary.update({
                "applied": True, "x": float(decoded["x"]), "y": float(decoded["y"]),
                "hp": int(decoded["hp"]), "mp": int(decoded["mp"]),
                "monster_count": len(decoded.get("monsters", [])),
            })
        elif mtype == MSG_MONSTER_UPDATE:
            mid = int(decoded["id"])
            hp = int(decoded["hp"])
            if not decoded.get("alive", True) or hp <= 0:
                self.state.remove_monster(mid)
                summary.update({"applied": True, "removed": mid})
            else:
                m = MonsterInfo(
                    id=mid, name=str(decoded.get("name") or f"Monster {mid}"),
                    hp=hp, max_hp=int(decoded["max_hp"]),
                    x=float(decoded["x"]), y=float(decoded["y"]),
                    alive=True, is_boss=bool(decoded.get("is_boss", False)),
                    monster_type=int(decoded.get("monster_type", 0)),
                )
                self.state.upsert_monster(m)
                if self.state.get().player.target_id == mid:
                    self.state.set_target(mid, m.hp, m.max_hp)
                summary.update({
                    "applied": True,
                    "monster": {"id": mid, "name": m.name, "x": m.x, "y": m.y,
                                "hp": m.hp, "max_hp": m.max_hp},
                })
        elif mtype == MSG_MAP_BINARY:
            key = str(decoded.get("map_key") or "").strip()
            if not key:
                summary.update({"ok": False, "error": "empty map key"})
            else:
                try:
                    dm = self.maps.ingest_binary(key, decoded["data"], source="goc-packet")
                except MapFormatError as exc:
                    summary.update({"ok": False, "error": str(exc), "key": key})
                else:
                    self.state.set_connection(connected=True, logged_in=True)
                    self.state.set_map(key)
                    self._load_map(key)
                    summary.update({
                        "applied": True, "key": key, "width": dm.width,
                        "height": dm.height, "platforms": len(dm.platforms),
                        "markers": len(dm.markers),
                    })
        elif mtype == MSG_MAP_SEGMENT:
            key = str(decoded.get("map_key") or "").strip()
            segs = decoded.get("segments", [])
            self.ctx.extra.setdefault("map_segments", {})[key] = segs
            summary.update({"applied": True, "key": key, "segments": len(segs)})
        elif mtype == MSG_PARTY_INVITE_REQ:
            # Packet hook (original PartyInviteReq -> PartyFeature auto accept)
            sid = int(decoded.get("session_id", 0))
            name = str(decoded.get("name") or "")
            self.party.on_party_invite_req(sid, name)
            summary.update({"applied": True, "session_id": sid, "name": name})
        elif mtype == MSG_PARTY_UPDATE:
            leader_id = int(decoded.get("session_id", 0))
            old = {m.session_id: m for m in self.state.get().party}
            members: list[PartyMember] = []
            for item in decoded.get("members", []):
                sid = int(item.get("session_id", 0))
                prev = old.get(sid)
                has_leader = any(int(it.get("session_id", 0)) == leader_id
                                 for it in decoded.get("members", []))
                members.append(PartyMember(
                    session_id=sid,
                    name=str(item.get("name") or (prev.name if prev else "")),
                    level=int(item.get("level", prev.level if prev else 0)),
                    hp=prev.hp if prev else 0,
                    max_hp=prev.max_hp if prev else 0,
                    mp=prev.mp if prev else 0,
                    max_mp=prev.max_mp if prev else 0,
                    is_leader=bool(sid == leader_id and has_leader),
                    slot=int(item.get("slot", 0)),
                    image_path=prev.image_path if prev else "",
                ))
            self.state.set_party(members)
            self.party.on_party_update(members)
            summary.update({"applied": True, "session_id": leader_id,
                            "members": len(members)})
        elif mtype == MSG_PARTY_LEAVE:
            sid = int(decoded.get("session_id", 0))
            self.state.remove_party_member(sid)
            self.party.on_party_leave(sid)
            summary.update({"applied": True, "session_id": sid})
        elif mtype == MSG_PARTY_DISBAND:
            self.state.clear_party()
            self.party.on_party_disband()
            summary.update({"applied": True})
        elif mtype == MSG_PARTY_HP_UPDATE:
            sid = int(decoded.get("session_id", 0))
            self.state.update_party_hp(
                sid, hp=int(decoded.get("hp", 0)), max_hp=int(decoded.get("max_hp", 0)),
                mp=int(decoded.get("mp", 0)), max_mp=int(decoded.get("max_mp", 0)))
            self.party.on_party_hp_update(sid)
            summary.update({"applied": True, "session_id": sid})
        elif mtype == MSG_RESPONSE_DIALOG:
            rid = int(decoded.get("response_id", 0))
            self.party.on_response_dialog(rid)
            summary.update({"applied": True, "response_id": rid})
        elif mtype == MSG_PLAYER_CHAT:
            sender = str(decoded.get("name") or "")
            message = str(decoded.get("message") or "")
            self.state.emit_chat(sender, message)
            summary.update({"applied": True, "sender": sender, "message": message})
        else:
            summary["ignored"] = True
            summary["length"] = len(frame)
        self.bus.publish("goc_frame", summary)
        return summary

    def ingest_raw_packets(self, data: bytes, direction: str = "server",
                           flow: str = "") -> list[dict]:
        """Feed raw TCP payload bytes into the game framing decoder."""
        packets = self.packet_decoder.feed(bytes(data), direction)
        return [self._handle_game_packet(pkt, flow) for pkt in packets]

    def _handle_game_packet(self, pkt: GamePacket, flow: str = "") -> dict:
        # Live Ghost Online VTC framing (magic 0x0105): decode separately so
        # opcodes such as 0x0038/0x0051 are not mistaken for GoC batch events.
        if is_live_frame(pkt.data):
            self._ingest_stats["raw_packets"] += 1
            self._ingest_stats["last_packet_at"] = time.time()
            live = decode_live_frame(pkt.data)
            if live is None:
                return {"opcode": pkt.opcode, "live": "invalid"}
            if live.get("opcode") == 0x03C6:  # 12-byte server ack/heartbeat
                return {"opcode": 0x03C6, "live": "ack"}
            rec = pkt.as_dict()
            rec["event"] = None
            rec["live"] = live
            if flow:
                rec["flow"] = flow
            kind = live.get("kind")
            if kind in ("entity_update", "entity_clear", "entity_other"):
                rec["event"] = kind
                self._apply_live_entity(live)
            elif kind == "hpmp_update":
                rec["event"] = "hpmp_update"
                upd: dict[str, Any] = {"hp": int(live["hp"])}
                if live.get("mp") is not None:
                    upd["mp"] = int(live["mp"])
                self.state.update_player(**upd)
                self.state.set_connection(connected=True, logged_in=True)
            self._net_packets.append(rec)
            self.bus.publish("net_packet", rec)
            return rec
        rec = pkt.as_dict()
        ev = special_event_for(pkt.opcode)
        rec["event"] = ev
        if flow:
            rec["flow"] = flow
        self._net_packets.append(rec)
        self._ingest_stats["raw_packets"] += 1
        self._ingest_stats["last_packet_at"] = time.time()
        if ev == "captcha":
            self.log.info("[NET] Captcha packet detected (opcode 0x%04X)", pkt.opcode)
            self.notify_captcha_packet()
        elif ev == "char_selected":
            self.log.info("[NET] Char selected / channel switch (opcode 0x%04X)", pkt.opcode)
            self.notify_char_selected()
        elif ev == "game_entered":
            self.log.info("[NET] Map load success packet (opcode 0x%04X)", pkt.opcode)
            self.notify_game_entered()
        elif ev == "login_success":
            self.log.info("[NET] Login success packet (opcode 0x%04X)", pkt.opcode)
            self.bus.publish("login_success", rec)
        elif ev == "log_packet":
            self.log.debug("[NET] Log packet: %s", pkt.data[:200].hex())
        self.bus.publish("net_packet", rec)
        return rec

    def _handle_live_udp(self, payload: bytes) -> Optional[dict]:
        """Apply a live game UDP packet (player position updates)."""
        decoded = decode_live_udp(payload)
        if decoded is None:
            return None
        if decoded.get("kind") == "player_position":
            x = float(decoded["x"])
            y = float(decoded["y"])
            prev = self.state.get().player
            direction = decoded.get("direction")
            if direction not in (1, -1):
                if x > prev.x + 0.5:
                    direction = 1
                elif x < prev.x - 0.5:
                    direction = -1
                else:
                    direction = prev.direction or 1
            moving = bool(decoded.get("moving"))
            self._ingest_stats["live_udp"] = self._ingest_stats.get("live_udp", 0) + 1
            self._ingest_stats["last_packet_at"] = time.time()
            warp_info = self.lockmap.track_position(x, y, time.monotonic())
            if warp_info is not None:
                self._start_warp_candidate(warp_info)
            self.state.update_player(x=x, y=y, direction=int(direction), is_moving=moving,
                                     state_name="Moving" if moving else "Idle")
            self.state.set_connection(connected=True, logged_in=True)
            self._maybe_detect_map()
        return decoded

    # -- deferred map warp detection --------------------------------------
    WARP_CONFIRM_TIMEOUT = 1.8
    WARP_SLOW_SLOTS_TIMEOUT = 3.4

    def _start_warp_candidate(self, info: dict) -> None:
        """A large UDP position jump was seen: wait for map identification.

        Entity updates from the same map continuing = intra-map teleport/skill
        (no map change, no map reload).  A different map identified by the
        entity stream, or entity updates stopping (town maps have none), is a
        real map switch.
        """
        if self._warp_candidate is not None:
            return
        cand = dict(info)
        cand["since"] = time.monotonic()
        self._warp_candidate = cand
        self.ctx.extra["warp_pending"] = True
        # collect fresh entity slots for the new map; keep current map display
        # and monsters until the switch is confirmed.
        self._live_map_epoch += 1
        self._live_slots.clear()
        self._live_detect_sig.clear()
        self._live_detect_last = 0.0
        self.log.debug("[Map] Suspected large teleport (%.0f,%.0f → %.0f,%.0f) — waiting for map confirmation",
                       cand["exit"][0], cand["exit"][1], cand["entry"][0], cand["entry"][1])

    def _cancel_warp_candidate(self) -> None:
        self._warp_candidate = None
        self.ctx.extra["warp_pending"] = False

    def check_warp_timeout(self, now: float | None = None) -> None:
        """Confirm a pending warp when no entity-based map identification came."""
        cand = self._warp_candidate
        if cand is None:
            return
        now = time.monotonic() if now is None else float(now)
        elapsed = now - float(cand.get("since", now))
        if elapsed < self.WARP_CONFIRM_TIMEOUT:
            return
        # Some entity frames are arriving: give them time to fill 8 slots.
        if 0 < len(self._live_slots) < 8 and elapsed < self.WARP_SLOW_SLOTS_TIMEOUT:
            return
        if self._live_detect_busy and elapsed < self.WARP_SLOW_SLOTS_TIMEOUT:
            return
        self._confirm_warp(None, now)

    def prepare_chat_input(self) -> None:
        """Stop combat skill casting and movement before typing auto chat."""
        try:
            self.combat.pause_for_chat()
        except Exception as exc:  # noqa: BLE001
            self.log.debug("[Chat] pause combat failed: %s", exc)
        try:
            self.ctx.extra.pop("buff_cast_reserved", None)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.input.stop_move()
        except Exception:  # noqa: BLE001
            pass

    def _on_map_changed(self, old_key: str, new_key: str) -> None:
        if new_key and new_key != old_key:
            self._refresh_monster_identities(new_key)

    def _refresh_monster_identities(self, map_key: str) -> None:
        """Re-resolve monster template id/name once the current map is known."""
        st = self.state.get()
        if not st.monsters or not map_key:
            return
        changed = False
        updated: list[MonsterInfo] = []
        for m in st.monsters:
            tpl, label, _korean = self.monster_catalog.identity(map_key, m.slot)
            if tpl != m.monster_type or label != m.name:
                m.monster_type = tpl
                m.name = label
                changed = True
            info = self._live_slots.get(m.slot)
            if info is not None:
                info["template"] = tpl
                info["name"] = label
            updated.append(m)
        if changed:
            self.state.set_monsters(updated)

    def _monster_from_slot(self, info: dict, map_key: str = "") -> MonsterInfo:
        slot = int(info.get("slot", -1))
        map_key = map_key or self.state.get().map_key
        tpl, label, _korean = self.monster_catalog.identity(map_key, slot)
        x = float(info.get("x", 0.0))
        y = float(info.get("y", 0.0))
        return MonsterInfo(
            id=slot, name=label,
            hp=int(info.get("hp", 0)), max_hp=0, x=x, y=y, alive=True,
            is_fly=bool(info.get("fly_flag")) or self._is_monster_flying(x, y),
            monster_type=tpl, uid=int(info.get("uid", 0)), slot=slot,
            kind=int(info.get("entity_kind", 0)),
        )

    def _confirm_warp(self, key: Optional[str], now: float | None = None) -> None:
        cand = self._warp_candidate
        if cand is None:
            return
        self._warp_candidate = None
        self.ctx.extra["warp_pending"] = False
        old_key = str(cand.get("old_key", "") or "")
        if key is not None and key == old_key:
            # Same map: intra-map teleport / dash skill — not a map change.
            self.log.debug("[Map] Ignoring teleport within same map %s", key)
            return
        now = time.monotonic() if now is None else float(now)
        self.log.info("[Map] Confirmed map change: %s → %s",
                      old_key or "?", key or "unidentified")
        self.lockmap.apply_warp({
            "old_key": old_key,
            "exit": cand.get("exit", (0.0, 0.0)),
            "entry": cand.get("entry", (0.0, 0.0)),
            "t": now,
        })
        self._live_map_epoch += 1
        self._ingest_stats["live_warps"] = self._ingest_stats.get("live_warps", 0) + 1
        if key is None:
            # No entity updates arrived: town/unknown map — clear map & monsters.
            self._live_slots.clear()
            self._live_detect_sig.clear()
            self._live_detect_last = 0.0
            self.state.clear_monsters()
            if self.state.get().map_key:
                self._warp_skip_clear = True
                try:
                    self.state.set_map("")
                finally:
                    self._warp_skip_clear = False
            return
        # New map identified from fresh entity slots: keep those fresh slots
        # and monsters, replacing the old map state in one single map change.
        new_monsters = [self._monster_from_slot(info, key)
                        for info in list(self._live_slots.values())]
        self._warp_skip_clear = True
        try:
            self.state.set_monsters(new_monsters)
            if self.state.get().map_key != key:
                self.state.set_map(key)
            else:
                self.lockmap.note_map_identified(key)
        finally:
            self._warp_skip_clear = False

    def _apply_live_entity(self, ent: dict) -> Optional[MonsterInfo]:
        """Apply one decoded live entity update/clear (opcode 0x0038) to state."""
        slot = int(ent.get("slot", -1))
        if slot < 0 or slot > 63:
            return None
        kind = ent.get("kind")
        if kind == "entity_clear":
            self._live_slots.pop(slot, None)
            self._ingest_stats["live_clears"] = self._ingest_stats.get("live_clears", 0) + 1
            self.state.remove_monster(slot)
            self.bus.publish("live_entity", {"slot": slot, "cleared": True})
            return None
        if kind != "entity_update":
            return None
        map_key = self.state.get().map_key
        tpl, label, _korean = self.monster_catalog.identity(map_key, slot)
        uid = int(ent.get("uid", 0))
        ent_kind = int(ent.get("entity_kind", 0))
        x, y = float(ent["x"]), float(ent["y"])
        hp = int(ent.get("hp", 0) or 0)
        state = int(ent.get("state", 0))
        # State 2 is the flyer destination-move layout; remember it for the
        # slot so attack/hit states of the same flying monster stay flagged.
        prev = self._live_slots.get(slot) or {}
        fly_flag = bool(prev.get("fly_flag")) or bool(ent.get("is_fly_state")) or state == 2
        self._live_slots[slot] = {
            "slot": slot, "x": x, "y": y, "template": tpl, "name": label,
            "uid": uid, "entity_kind": ent_kind, "state": state,
            "hp": hp, "fly_flag": fly_flag, "t": time.time(),
        }
        m = MonsterInfo(
            id=slot, name=label,
            hp=hp, max_hp=0, x=x, y=y, alive=True,
            is_fly=fly_flag or self._is_monster_flying(x, y),
            monster_type=tpl, uid=uid, slot=slot, kind=ent_kind,
        )
        self._ingest_stats["live_entity_updates"] = self._ingest_stats.get("live_entity_updates", 0) + 1
        self._ingest_stats["last_packet_at"] = time.time()
        self.state.upsert_monster(m)
        self.state.set_connection(connected=True, logged_in=True)
        self.bus.publish("live_entity", {"slot": slot, "cleared": False, "x": x, "y": y,
                                         "template": tpl, "name": label, "uid": uid})
        self._maybe_detect_map()
        return m

    def _maybe_detect_map(self) -> None:
        """Kick off background map identification from live entity positions."""
        if self._live_detect_busy:
            return
        # Flying monsters hover above terrain and do not match map surfaces;
        # prefer grounded slots for identification (fall back to all slots
        # only when there are too few grounded entities on the map).
        ground = [(slot, info) for slot, info in self._live_slots.items()
                  if not info.get("fly_flag")]
        if len(ground) >= 6:
            candidates = ground
        elif len(self._live_slots) >= 8:
            candidates = list(self._live_slots.items())
        else:
            return
        now = time.time()
        sig = {slot: int(info.get("uid", 0)) for slot, info in candidates}
        if self._live_detect_sig:
            overlap = sum(1 for s, v in sig.items() if self._live_detect_sig.get(s) == v)
            if overlap >= max(4, len(sig) // 2):
                waiting_warp = self._warp_candidate is not None
                if self.state.get().map_key and not waiting_warp:
                    return
                if now - self._live_detect_last < (0.8 if waiting_warp else 3.0):
                    return
        self._live_detect_sig = dict(sig)
        self._live_detect_last = now
        points = [(float(info["x"]), float(info["y"]))
                  for _, info in candidates]
        self._live_detect_busy = True
        epoch = self._live_map_epoch
        threading.Thread(target=self._live_detect_worker, args=(points, epoch),
                         name="map-detect", daemon=True).start()

    def _live_detect_worker(self, points: list[tuple[float, float]],
                            epoch: int = 0) -> None:
        try:
            # Strict exact-column terrain match (legacy MapService.identify_map
            # matches any profile byte in the cell column, which can pick a
            # different map than the one the player is standing on).
            res = identify_map_strict(points, self.maps._map_files())
            if res is None:
                self.log.debug("[Map] Live map could not be identified yet (%d points)", len(points))
                return
            if epoch != self._live_map_epoch:
                self.log.debug("[Map] Ignoring stale identification result after map change")
                return
            key = res["key"]
            self.log.info("[Map] Live map identified: %s (%d/%d points matched, runner-up=%d)",
                          key, res["hits"], res["total"], res["second"])
            if self._warp_candidate is not None:
                if key == str(self._warp_candidate.get("old_key", "") or ""):
                    # Same map: false alarm (intra-map teleport/skill)
                    self._cancel_warp_candidate()
                    return
                self._confirm_warp(key)
                return
            if self.state.get().map_key != key:
                self.state.set_map(key)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("[Map] Live map detection failed: %s", exc)
        finally:
            self._live_detect_busy = False

    def _get_game_pid(self) -> int:
        title = str(self.config.item.autologin.get("al_game_window", "GhostOnlineVTC") or "")
        hwnd = u.find_window(title) if title else 0
        if not hwnd:
            return 0
        try:
            pid = wintypes.DWORD(0)
            u.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return int(pid.value)
        except Exception:
            return 0

    def _discover_game_endpoints(self) -> tuple[list[tuple[str, int]], set[int]]:
        """Find remote TCP endpoints of the running game process via netstat."""
        pid = self._get_game_pid()
        if not pid:
            return [], set()
        try:
            res = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True,
                                 text=True, timeout=4,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = res.stdout or ""
        except Exception:
            return [], set()
        eps: list[tuple[str, int]] = []
        ports: set[int] = set()
        for line in out.splitlines():
            parts = line.split()
            if len(parts) < 5 or parts[0].upper() != "TCP" or parts[-1] != str(pid):
                continue
            foreign = parts[2]
            if ":" not in foreign:
                continue
            ip, port_s = foreign.rsplit(":", 1)
            ip = ip.strip("[]")
            if ip in ("0.0.0.0", "*", "::", "::1", "127.0.0.1"):
                continue
            try:
                port = int(port_s)
            except ValueError:
                continue
            if (ip, port) not in eps:
                eps.append((ip, port))
            ports.add(port)
        return eps, ports

    def _on_capture_packet(self, info: net_capture.PacketInfo) -> None:
        if not info.payload:
            return
        if info.proto == "UDP":
            try:
                self._handle_live_udp(info.payload)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("live udp handler error: %s", exc)
            return
        direction = info.direction if info.direction in ("client", "server") else "server"
        flow = f"{info.src}:{info.sport} -> {info.dst}:{info.dport}"
        try:
            self.ingest_raw_packets(info.payload, direction=direction, flow=flow)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("live tcp handler error: %s", exc)

    def start_packet_capture(self, bpf: str = "", device: str = "") -> dict:
        with self.lock:
            cap = self.packet_capture
            if cap is not None and cap.is_alive():
                return {"ok": True, "running": True, **self.network_status()}
            endpoints, server_ports = self._discover_game_endpoints()
            self._capture_endpoints = endpoints
            if not bpf:
                bpf = str(self.config.item.general.get("capture_bpf", "") or "")
            if not bpf:
                if endpoints:
                    hosts: list[str] = []
                    for ip, _ in endpoints:
                        if ip not in hosts:
                            hosts.append(ip)
                    host_expr = " or ".join(f"host {h}" for h in hosts)
                    bpf = f"({host_expr}) and (tcp or udp)"
                else:
                    bpf = "(tcp or udp) and portrange 15000-16000"
            self.packet_decoder.reset()
            cap = net_capture.PacketCapture(on_packet=self._on_capture_packet,
                                            server_ports=server_ports or None)
            if not cap.open(device or None, bpf):
                return {"ok": False, "running": False,
                        "error": "Failed to open Npcap (check Npcap/wpcap.dll and admin rights)"}
            self.packet_capture = cap
            cap.start()
            self.log.info("[NET] Packet capture started (device=%s, filter=%s, endpoints=%s)",
                          cap.device, cap.bpf_filter, endpoints)
            return {"ok": True, "running": True, **self.network_status()}

    def stop_packet_capture(self) -> dict:
        with self.lock:
            cap = self.packet_capture
            self.packet_capture = None
        if cap is not None:
            try:
                cap.stop(timeout=2.0)
            except Exception:
                pass
            try:
                cap.close()
            except Exception:
                pass
            self.log.info("[NET] Packet capture stopped")
        return {"ok": True, "running": False, **self.network_status()}

    def network_status(self) -> dict:
        cap = self.packet_capture
        running = bool(cap is not None and cap.is_alive())
        return {
            "capture_running": running,
            "capture_device": getattr(cap, "device", None) if cap else None,
            "capture_bpf": getattr(cap, "bpf_filter", "") if cap else "",
            "capture_packets": int(getattr(cap, "total_packets", 0)) if cap else 0,
            "capture_payloads": int(getattr(cap, "payloads", 0)) if cap else 0,
            "capture_endpoints": [{"ip": ip, "port": port} for ip, port in self._capture_endpoints],
            "live_slots": len(self._live_slots),
            "decoder": dict(self.packet_decoder.stats),
            "ingest": dict(self._ingest_stats),
            "recent_packets": list(self._net_packets)[-20:],
        }

    # -- bot start / stop --------------------------------------------------
    def _compute_startup_flags(self) -> dict[str, bool]:
        """Startup gate flags for the sequence:
        auto chat -> buff -> return into working area -> cast skills."""
        chat_cfg = self.config.bot.chat
        try:
            messages = list(chat_cfg.get("messages", []) or [])
        except Exception:
            messages = []
        has_auto_chat = bool(chat_cfg.get("chat_enabled", False)) and any(
            bool(m.get("enabled", True)) and str(m.get("message", "") or "").strip()
            for m in messages)
        bot_cfg = self.config.bot.bot
        has_buffs = False
        if bool(bot_cfg.get("auto_buff", False)):
            for b in list(self.config.bot.buffs):
                if not bool(b.get("enabled", False)):
                    continue
                try:
                    if int(b.get("keycode", 0) or 0) > 0:
                        has_buffs = True
                        break
                except (TypeError, ValueError):
                    continue
        return {"chat": bool(has_auto_chat), "buff": bool(has_buffs)}

    def start_bot(self) -> bool:
        with self.lock:
            if self.bot_running:
                return False
            flags = self._compute_startup_flags()
            self.ctx.extra["startup"] = flags
            if flags.get("chat") or flags.get("buff"):
                self.log.info("[Startup] Start order: auto chat → buff → enter working area → cast skills")
            self.bot_running = True
            self._last_bot_start = time.time()
            self.combat.executed_count = 0
            self.combat._skill_ready_at.clear()
            self.combat.reset_keep_distance()
            self.chat.reset_state()
            self.heal.reset_state()
            # Every bot start re-applies all enabled buff skills immediately
            # (do not carry cooldowns across stop/start sessions).
            self.buff.reset_state()
            self.ctx.extra.pop(LAST_ATTACK_CAST, None)
            self.ctx.extra.pop(LAST_BUFF_CAST, None)
            self.item_buff.reset_exhausted()
            self.item_management.trigger_start_scheduled()
            for feat in (self.quest, self.shopping, self.captcha, self.auto_login):
                try:
                    feat.reset_cancel()
                except Exception:
                    pass
            self.ctx.extra["patrol_active"] = False
            self.state.update_player(state_name="Idle", dead=False, is_moving=False,
                                     target_id=0, target_hp=0, target_max_hp=0)
            p_start = self.state.get().player
            bot_cfg = self.config.bot.bot
            was_outside = self.combat._outside_working_area(p_start, bot_cfg)
            sx, sy = self.combat.set_start_position(
                self.state.get().map_key, p_start.x, p_start.y,
                bot=bot_cfg, nav=self.ctx.extra.get("navigator"))
            if was_outside:
                self.log.info("[Combat] Character is outside working area — using working area center "
                              "(standable point) as start position: (%.1f, %.1f)", sx, sy)
            else:
                self.log.info("[Combat] Saved start position: (%.1f, %.1f) — will return when outside working area",
                              sx, sy)
            self.lockmap.on_bot_start(self.state.get().map_key)
            if not self.simulate:
                # Live mode needs the packet decoder running to populate monsters/HP/MP
                cap = self.packet_capture
                if cap is None or not cap.is_alive():
                    try:
                        res = self.start_packet_capture()
                        if not res.get("ok", False):
                            self.log.warning("[NET] Failed to auto-start packet capture: %s",
                                             res.get("error", "unknown"))
                    except Exception as exc:  # noqa: BLE001
                        self.log.warning("[NET] Failed to auto-start packet capture: %s", exc)
                if not self.input.is_game_window_focused():
                    ok = self.window.focus_game_window()
                    self.log.info("[INFO] Game window not focused — auto-focusing: %s", "OK" if ok else "failed")
            self.log.info("[INFO] Bot components started")
            self.bus.publish("bot_state", {"running": True})
            return True

    def stop_bot(self) -> bool:
        with self.lock:
            if not self.bot_running:
                return False
            self.bot_running = False
            self.log.info("[INFO] Stopping bot — stopping all activities...")
            # Cancel every controller/feature workload and pending trigger so
            # nothing keeps moving/clicking/attacking after F10/Stop.
            for label, action in (
                ("lockmap", self.lockmap.on_bot_stop),
                ("patrol", self.patrol.stop_immediately),
                ("combat", self.combat.stop_immediately),
                ("buff", self.buff.reset_state),
                ("item_management", self.item_management.request_cancel),
                ("shopping", self.shopping.request_cancel),
                ("quest", self.quest.request_cancel),
                ("captcha", self.captcha.request_cancel),
                ("auto_login", self.auto_login.stop_sequence),
                ("party", self.party.clear_pending),
                ("fill_cashshop", self.fill_cashshop.clear_pending),
                ("revive_pet", self.revive_pet.clear_pending),
            ):
                try:
                    action()
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("[INFO] stop %s failed: %s", label, exc)
            try:
                self.ctx.extra["patrol_active"] = False
                self.ctx.extra.pop("startup", None)
                self.ctx.extra.pop(LAST_ATTACK_CAST, None)
                self.ctx.extra.pop(LAST_BUFF_CAST, None)
                self.input.stop_move()
                self.input.release_all_keys()
            except Exception:
                pass
            coord = self.coordinator
            coord.release_action()
            coord.set_quick_quest_active(False)
            coord.set_item_management_active(False)
            coord.set_chat_sending(False)
            coord.set_captcha_pending(False)
            coord.set_captcha_inputting(False)
            coord.disengage_critical_mode()
            try:
                self.state.update_player(state_name="Idle", is_moving=False,
                                         target_id=0, target_hp=0, target_max_hp=0)
            except Exception:
                pass
            self.log.info("[INFO] Bot stopped")
            self.bus.publish("bot_state", {"running": False})
            return True

    def toggle_bot(self) -> bool:
        if self.bot_running:
            self.stop_bot()
        else:
            self.start_bot()
        return self.bot_running

    # -- hotkeys -----------------------------------------------------------
    @staticmethod
    def _resolve_hotkeys(entries: list[tuple[int, int, str, Any]]):
        """Drop duplicate virtual-key codes so RegisterHotKey never hits error 1409.

        ``entries`` = [(slot, vk, name, callback)] in priority order (first wins).
        Returns (mapping {slot: (vk, callback)}, conflicts [(slot, name, vk, owner)]).
        """
        mapping: dict[int, tuple[int, Any]] = {}
        seen: dict[int, str] = {}
        conflicts: list[tuple[int, str, int, str]] = []
        for slot, vk, name, cb in entries:
            vk = int(vk or 0)
            if vk <= 0:
                continue
            if vk in seen:
                conflicts.append((slot, name, vk, seen[vk]))
                continue
            seen[vk] = name
            mapping[slot] = (vk, cb)
        return mapping, conflicts

    def refresh_hotkeys(self) -> None:
        if self.simulate or not u.IS_WINDOWS:
            return
        keys = self.config.bot.key_config
        # AutoLogin F8 is fixed and takes precedence over configurable hotkeys.
        entries = [
            (5, u.VK_F8, "auto_login", self._hotkey_auto_login),
            (1, int(keys.get("key_start_stop", 121)), "start_stop", self._hotkey_start_stop),
            (2, int(keys.get("key_item_manager", 122)), "item_manager", self._hotkey_item_manager),
            (3, int(keys.get("key_shopping", 120)), "shopping", self._hotkey_shopping),
            (4, int(keys.get("key_buff", 123)), "buff", self._hotkey_buff),
        ]
        mapping, conflicts = self._resolve_hotkeys(entries)
        for slot, name, vk, owner in conflicts:
            self.log.warning("[HOTKEY] Skipping hotkey %s (slot %d, code=0x%02X): conflicts with %s",
                             name, slot, vk, owner)
        self.hotkeys.set_hotkeys(mapping)
        self.bus.publish("hotkeys_updated", self.hotkey_state())

    def hotkey_state(self) -> dict[str, int]:
        keys = self.config.bot.key_config
        return {
            "start_stop": int(keys.get("key_start_stop", 121)),
            "item_manager": int(keys.get("key_item_manager", 122)),
            "shopping": int(keys.get("key_shopping", 120)),
            "buff": int(keys.get("key_buff", 123)),
            "auto_login": int(u.VK_F8),
        }

    def _hotkey_start_stop(self) -> None:
        self.log.info("[HOTKEY] Start/Stop Auto pressed")
        self.toggle_bot()

    def _hotkey_item_manager(self) -> None:
        self.log.info("[HOTKEY] Toggle Manager Item pressed (F11)")
        if not self.bot_running:
            self.log.info("[HOTKEY] Failed: Server not connected")
            return
        if not self.input.is_game_window_focused():
            self.log.info("[HOTKEY] Ignoring: Game window not focused")
            return
        self.log.info("[HOTKEY] Toggling Manager Item...")
        self.item_management.trigger_now()

    def _hotkey_shopping(self) -> None:
        self.log.info("[HOTKEY] Toggle Shopping pressed (F9)")
        if not self.input.is_game_window_focused():
            self.log.info("[HOTKEY] Ignoring: Game window not focused")
            return
        self.log.info("[HOTKEY] Triggering Shopping...")
        self.shopping.trigger_now()

    def _hotkey_buff(self) -> None:
        self.log.info("[HOTKEY] Toggle Buff pressed")
        self.buff.force_start_buff_thread()
        self.item_buff.reset_exhausted()

    def _hotkey_auto_login(self) -> None:
        self.log.info("[HOTKEY] Trigger AutoLogin pressed (F8)")
        self.log.info("[HOTKEY] Triggering AutoLogin...")
        self.auto_login.trigger_login()

    # -- config updates ----------------------------------------------------
    def apply_config(self, section: str, patch: dict[str, Any]) -> None:
        section = section.lower()
        if section == "bot":
            old_buffs = [dict(b) for b in self.config.bot.buffs]
            old_auto_buff = bool(self.config.bot.bot.get("auto_buff", False))
            self.config.apply_bot_patch(patch)
            new_buffs = [dict(b) for b in self.config.bot.buffs]
            new_auto_buff = bool(self.config.bot.bot.get("auto_buff", False))
            if old_buffs != new_buffs or old_auto_buff != new_auto_buff:
                # Buff table / toggle changed: forget old timers so newly
                # added, edited or re-enabled buffs cast right away.
                self.buff.reset_state()
                self.log.info("[Buff] Buff config changed — resetting buff cooldowns")
            self.refresh_hotkeys()
        elif section == "party":
            self.config.apply_party_patch(patch)
        elif section in ("item", "itemprocessor", "item_processor"):
            self.config.apply_item_patch(patch)
            self.vision.cc_path = str(self.config.item.general.get("cc_path", "data/images/"))
            self.window.title = str(self.config.item.autologin.get("al_game_window", "GhostOnlineVTC"))
            self.input.set_enable_chat_check(bool(self.config.item.general.get("enable_chat_check", True)))
            general_patch = patch.get("general") if isinstance(patch, dict) else None
            if isinstance(general_patch, dict) and "enable_item_management" in general_patch:
                enabled = bool(self.config.item.general.get("enable_item_management", False))
                self.log.info("[ItemProcessor] Automatic item processing: %s", "ON" if enabled else "OFF")
                if enabled and self.bot_running:
                    self.item_management.trigger_start_scheduled()
        elif section == "general":
            self.config.apply_general_patch(patch)
        else:
            raise ValueError(f"Unknown config section: {section}")
        self.bus.publish("config_updated", {"section": section})

    def save_profile(self, kind: str, name: str) -> str:
        if kind == "bot":
            out = self.config.save_bot_as(name)
            self.bus.publish("profile_saved", {"profile": "bot", "name": out})
            return out
        if kind == "party":
            out = self.config.save_party_as(name)
            self.bus.publish("profile_saved", {"profile": "party", "name": out})
            return out
        raise ValueError("kind must be bot or party")

    def load_profile(self, kind: str, name: str) -> bool:
        ok = self.config.load_bot(name) if kind == "bot" else self.config.load_party(name)
        if ok and kind == "bot":
            self.refresh_hotkeys()
        return ok

    def rename_profile(self, kind: str, old: str, new: str) -> Optional[str]:
        return self.config.rename_profile(kind, old, new)

    def delete_profile(self, kind: str, name: str) -> bool:
        return self.config.delete_profile(kind, name)

    # -- patrol helpers ----------------------------------------------------
    def patrol_snapshot(self, map_key: str) -> dict[str, Any]:
        if not map_key:
            map_key = self.state.get().map_key or "t1_s1"
        patrol = self.config.load_patrol(map_key)
        return {name: _to_plain_list(lst) for name, lst in patrol.lists.items()}

    def patrol_update_list(self, map_key: str, list_name: str, patch: dict[str, Any]) -> dict:
        patrol = self.config.update_patrol(map_key, list_name, patch)
        return {n: _to_plain_list(l) for n, l in patrol.lists.items()}

    def patrol_add_current(self, map_key: str, list_name: str = "default", dwell: int = 0) -> dict:
        st = self.state.get()
        if not st.map_key:
            raise ValueError("Not in a map")
        key = map_key or st.map_key
        patrol = self.config.load_patrol(key)
        if list_name not in patrol.lists:
            self.config.update_patrol(key, list_name, {})
            patrol = self.config.load_patrol(key)
        lst = patrol.lists[list_name]
        lst.setdefault("waypoints", []).append({"x": round(st.player.x, 1), "y": round(st.player.y, 1), "dwell": int(dwell)})
        self.config.save_patrol(key, patrol)
        return {n: _to_plain_list(l) for n, l in patrol.lists.items()}

    def patrol_delete_waypoint(self, map_key: str, list_name: str, index: int) -> dict:
        patrol = self.config.load_patrol(map_key)
        lst = patrol.lists.get(list_name)
        if lst is None:
            raise ValueError("List not found")
        wps = lst.get("waypoints", [])
        if 0 <= index < len(wps):
            wps.pop(index)
        self.config.save_patrol(map_key, patrol)
        return {n: _to_plain_list(l) for n, l in patrol.lists.items()}

    def patrol_activate(self, map_key: str, list_name: str) -> None:
        self.patrol.set_list(map_key, list_name)
        # Activating a list must also turn on waypoint patrol mode, otherwise
        # PatrolController stays disabled (patrol_use_waypoints=false default).
        if not bool(self.config.bot.patrol.get("patrol_use_waypoints", False)):
            self.config.apply_bot_patch({"patrol": {"patrol_use_waypoints": True}})
            self.bus.publish("config_updated", {"section": "bot"})
            self.log.info("[Patrol] Enabled waypoint monster hunting (list=%s, map=%s)", list_name, map_key)

    def patrol_delete_list(self, map_key: str, list_name: str) -> dict:
        patrol = self.config.patrol_delete_list(map_key, list_name)
        return {n: _to_plain_list(l) for n, l in patrol.lists.items()}

    def patrol_rename_list(self, map_key: str, old_name: str, new_name: str) -> dict:
        patrol = self.config.patrol_rename_list(map_key, old_name, new_name)
        return {n: _to_plain_list(l) for n, l in patrol.lists.items()}

    def set_safeplace(self, map_key: str = "", x: float | None = None, y: float | None = None) -> dict:
        st = self.state.get()
        key = map_key or st.map_key
        if not key:
            raise ValueError("Not in a map")
        if x is None or y is None:
            x, y = st.player.x, st.player.y
        self.config.set_safeplace(key, float(x), float(y))
        self.log.info("[SafePlace] Set at (%.1f, %.1f) for map %s", float(x), float(y), key)
        return {"map_key": key, "x": float(x), "y": float(y)}

    # -- events from packet capture / API debug ----------------------------
    def notify_char_selected(self) -> None:
        self.auto_login.notify_char_selected()

    def notify_game_entered(self) -> None:
        self.auto_login.notify_game_entered()

    def notify_captcha_packet(self) -> None:
        self.captcha.on_captcha_packet()

    def notify_disconnect(self) -> None:
        self.state.set_connection(connected=False, logged_in=False)
        if self.bot_running and bool(self.config.item.autologin.get("al_enabled", True)):
            self.log.info("[INFO] Detected TCP disconnect while authenticated - triggering AutoLogin")
            self.auto_login.trigger_login()

    def notify_chat(self, sender: str, message: str) -> None:
        self.state.emit_chat(sender, message)

    def notify_pet_die(self, session_id: int = 0) -> None:
        self.state.notify_pet_dead(session_id)

    def notify_player_dead(self) -> None:
        self.state.notify_player_dead(True)
        if self.bot_running:
            self.log.info("[INFO] Player dead — stopping bot")

    # -- chat helpers ------------------------------------------------------
    def chat_add(self, message: str, delay: float = 0.0, repeat: bool = False,
                 is_party_request: bool = False) -> int:
        if not self.started:
            pass
        return self.chat.add_to_queue(message, delay, repeat, is_party_request)

    def chat_remove(self, index: int) -> bool:
        return self.chat.remove_from_queue(index)

    def chat_clear(self) -> None:
        self.chat.clear_queue()

    # -- snapshot ----------------------------------------------------------
    def vision_ok(self) -> bool:
        try:
            import cv2  # noqa: F401
            import numpy  # noqa: F401
            return True
        except Exception:
            return False

    def _navigation_snapshot(self) -> dict[str, Any]:
        st = self.state.get()
        nav = self.navigator
        out: dict[str, Any] = {
            "available": nav is not None,
            "map_key": st.map_key or "",
            "warp_pending": self._warp_candidate is not None,
            "floor_count": len(nav.platforms) if nav is not None else 0,
            "player_floor_id": -1, "player_floor": "",
            "target_id": 0, "target_floor_id": -1, "target_floor": "",
            "same_floor": None, "target_is_fly": False,
        }
        if nav is None:
            return out
        p = st.player
        pid = nav.floor_at(p.x, p.y)
        out["player_floor_id"] = pid
        out["player_floor"] = nav.floor_label(pid)
        tid = int(p.target_id or 0)
        target = next((m for m in st.monsters if m.id == tid), None) if tid else None
        if target is not None:
            gid = nav.floor_at(target.x, target.y)
            out["target_id"] = tid
            out["target_floor_id"] = gid
            out["target_floor"] = nav.floor_label(gid)
            out["target_is_fly"] = bool(target.is_fly)
            out["same_floor"] = bool(pid >= 0 and pid == gid)
        return out

    def snapshot(self) -> dict[str, Any]:
        state = self.state.snapshot()
        map_key = state.get("map_key") or ""
        map_snap = self.maps.snapshot_for(map_key) if map_key else {"key": "", "available": False}
        return {
            "app": {
                "name": APP_NAME,
                "version": __version__,
                "simulate": self.simulate,
                "dry_run": self.dry_run,
                "started_at": self.started_at,
                "uptime": time.time() - self.started_at,
                "vision_ok": self.vision_ok(),
            },
            "bot_running": self.bot_running,
            "config": self.config.snapshot(),
            "state": state,
            "map": map_snap,
            "network": self.network_status(),
            "coordinator": self.coordinator.snapshot(),
            "features": {name: f.snapshot() for name, f in self.features.items()},
            "patrol": self.patrol.snapshot(),
            "lock_map": self.lockmap.snapshot(),
            "navigation": self._navigation_snapshot(),
            "chat_queue": self.chat.get_queue(),
            "window": {
                "title": self.window.title,
                "state": "focused" if self.simulate else self.window.get_current_state(),
                "hwnd": int(self.window.hwnd if not self.simulate else 0),
                "focused": True if self.simulate else self.window.is_focused(),
            },
            "executed_count": self.combat.executed_count,
            "hotkeys": self.hotkey_state(),
            "input_actions": list(self._input_actions)[-25:],
            "logs": self.ring_log.tail(0, 120),
        }


def _to_plain_list(lst) -> dict:
    out = {}
    for k, v in dict(lst).items():
        if k == "waypoints":
            out[k] = [dict(w) for w in v]
        else:
            out[k] = v
    return out
