"""In-memory game state received from the game (or the built-in simulator).

Field names mirror GhostCore's ``GameStateInfo`` / ``MonsterInfo`` /
``PartyUpdateInfo`` structs discovered in the binary.
"""
from __future__ import annotations

import copy
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Callable


@dataclass
class PlayerState:
    session_id: int = 0
    name: str = ""
    level: int = 0
    exp: int = 0
    hp: int = 0
    max_hp: int = 0
    mp: int = 0
    max_mp: int = 0
    fury: int = 0
    max_fury: int = 0
    x: float = 0.0
    y: float = 0.0
    is_moving: bool = False
    direction: int = 1  # +1 = right, -1 = left
    avatar_state: int = 0  # 0 normal, 1 transforming, 2 avatar active
    avatar_duration: int = 0  # seconds remaining
    target_id: int = 0
    target_hp: int = 0
    target_max_hp: int = 0
    dead: bool = False
    state_name: str = "Idle"
    pet_session_id: int = 0
    pet_hp: int = 0
    pet_max_hp: int = 0
    pet_dead: bool = False

    @property
    def hp_pct(self) -> float:
        return 100.0 * self.hp / self.max_hp if self.max_hp > 0 else 100.0

    @property
    def mp_pct(self) -> float:
        return 100.0 * self.mp / self.max_mp if self.max_mp > 0 else 100.0

    @property
    def fury_pct(self) -> float:
        return 100.0 * self.fury / self.max_fury if self.max_fury > 0 else 0.0

    @property
    def target_hp_pct(self) -> float:
        return 100.0 * self.target_hp / self.target_max_hp if self.target_max_hp > 0 else 0.0


@dataclass
class MonsterInfo:
    id: int = 0
    name: str = ""
    hp: int = 0
    max_hp: int = 0
    x: float = 0.0
    y: float = 0.0
    alive: bool = True
    is_boss: bool = False
    is_fly: bool = False
    monster_type: int = 0
    uid: int = 0          # live entity uid (packet 0x0038 +88)
    slot: int = -1        # live entity slot 0..31 (packet 0x0038 +16)
    kind: int = 0         # live entity kind (packet 0x0038 +92)

    @property
    def hp_pct(self) -> float:
        return 100.0 * self.hp / self.max_hp if self.max_hp > 0 else 0.0


@dataclass
class PartyMember:
    session_id: int = 0
    name: str = ""
    level: int = 0
    hp: int = 0
    max_hp: int = 0
    mp: int = 0
    max_mp: int = 0
    is_leader: bool = False
    slot: int = 0
    image_path: str = ""


@dataclass
class GameState:
    connected: bool = False
    logged_in: bool = False
    map_key: str = ""
    map_name: str = ""
    player: PlayerState = field(default_factory=PlayerState)
    monsters: list[MonsterInfo] = field(default_factory=list)
    party: list[PartyMember] = field(default_factory=list)
    party_in_party: bool = False
    in_game_since: float = 0.0
    last_heartbeat_ack: float = 0.0
    latency_ms: float = 0.0
    packets_sent: int = 0
    packets_recv: int = 0
    session_count: int = 0
    max_sessions: int = 0
    subscription_expiry: float = 0.0  # kept for UI compatibility, 0 = none
    game_window: str = "GhostOnlineVTC"


class GameStateStore:
    """Thread-safe holder of the current GameState + simple event hooks."""

    def __init__(self, bus=None) -> None:
        self._lock = threading.RLock()
        self._state = GameState()
        self.bus = bus
        self._chat_listeners: list[Callable[[str, str], None]] = []
        self._monster_death_listeners: list[Callable[[int], None]] = []
        self._player_death_listeners: list[Callable[[], None]] = []
        self._map_change_listeners: list[Callable[[str, str], None]] = []
        self._pet_death_listeners: list[Callable[[int], None]] = []

    # -- snapshot ---------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return asdict(self._state)

    def get(self) -> GameState:
        with self._lock:
            return copy.deepcopy(self._state)

    # -- player -----------------------------------------------------------
    def update_player(self, **kwargs: Any) -> None:
        with self._lock:
            p = self._state.player
            for k, v in kwargs.items():
                if hasattr(p, k):
                    setattr(p, k, v)
            self._state.logged_in = p.session_id != 0 or self._state.logged_in
        self._publish("state_player", None)

    def set_target(self, target_id: int, hp: int = 0, max_hp: int = 0) -> None:
        with self._lock:
            self._state.player.target_id = int(target_id)
            self._state.player.target_hp = int(hp)
            self._state.player.target_max_hp = int(max_hp)
        self._publish("state_player", None)

    def notify_player_dead(self, dead: bool = True) -> None:
        with self._lock:
            was_dead = self._state.player.dead
            self._state.player.dead = dead
            listeners = list(self._player_death_listeners)
        if dead and not was_dead:
            for cb in listeners:
                try:
                    cb()
                except Exception:
                    pass
        self._publish("state_player", None)

    def notify_pet_dead(self, pet_session_id: int = 0) -> None:
        with self._lock:
            self._state.player.pet_dead = True
            self._state.player.pet_session_id = pet_session_id or self._state.player.pet_session_id
            listeners = list(self._pet_death_listeners)
        for cb in listeners:
            try:
                cb(pet_session_id)
            except Exception:
                pass
        self._publish("state_player", None)

    # -- monsters ---------------------------------------------------------
    def set_monsters(self, monsters: list[MonsterInfo]) -> None:
        with self._lock:
            self._state.monsters = list(monsters)
        self._publish("state_monsters", None)

    def upsert_monster(self, monster: MonsterInfo) -> None:
        with self._lock:
            for i, m in enumerate(self._state.monsters):
                if m.id == monster.id:
                    self._state.monsters[i] = monster
                    break
            else:
                self._state.monsters.append(monster)
        self._publish("state_monsters", None)

    def remove_monster(self, monster_id: int) -> None:
        with self._lock:
            before = len(self._state.monsters)
            self._state.monsters = [m for m in self._state.monsters if m.id != monster_id]
            existed = len(self._state.monsters) != before
            listeners = list(self._monster_death_listeners) if existed else []
        if not existed:
            return
        for cb in listeners:
            try:
                cb(monster_id)
            except Exception:
                pass
        self._publish("state_monsters", None)

    def clear_monsters(self) -> None:
        with self._lock:
            if not self._state.monsters:
                return
            self._state.monsters = []
        self._publish("state_monsters", None)

    # -- party ------------------------------------------------------------
    def set_party(self, members: list[PartyMember]) -> None:
        with self._lock:
            self._state.party = list(members)
            self._state.party_in_party = len(members) >= 1 and any(m.session_id != self._state.player.session_id for m in members) or len(members) > 1
        self._publish("state_party", None)

    def clear_party(self) -> None:
        with self._lock:
            self._state.party = []
            self._state.party_in_party = False
        self._publish("state_party", None)

    def add_party_member(self, member: PartyMember) -> None:
        with self._lock:
            self._state.party = [m for m in self._state.party if m.session_id != member.session_id]
            self._state.party.append(member)
            self._state.party_in_party = True
        self._publish("state_party", None)

    def update_party_hp(self, session_id: int, hp: int = 0, max_hp: int = 0,
                        mp: int = 0, max_mp: int = 0) -> bool:
        """Apply a PartyHPUpdate packet to one member (like the original hook)."""
        changed = False
        with self._lock:
            for m in self._state.party:
                if m.session_id == session_id:
                    if max_hp > 0:
                        m.max_hp = int(max_hp)
                    if hp > 0 or max_hp > 0:
                        m.hp = int(hp)
                    if max_mp > 0:
                        m.max_mp = int(max_mp)
                    if mp > 0 or max_mp > 0:
                        m.mp = int(mp)
                    changed = True
                    break
        if changed:
            self._publish("state_party", None)
        return changed

    def remove_party_member(self, session_id: int) -> None:
        with self._lock:
            self._state.party = [m for m in self._state.party if m.session_id != session_id]
            if len(self._state.party) < 2:
                self._state.party = []
                self._state.party_in_party = False
        self._publish("state_party", None)

    # -- map / session ----------------------------------------------------
    def set_map(self, map_key: str, map_name: str = "") -> None:
        with self._lock:
            old = self._state.map_key
            self._state.map_key = map_key
            self._state.map_name = map_name or map_key
            listeners = list(self._map_change_listeners) if old != map_key else []
        if listeners:
            for cb in listeners:
                try:
                    cb(old, map_key)
                except Exception:
                    pass
        self._publish("state_map", {"old": old, "new": map_key})

    def set_connection(self, **kwargs: Any) -> None:
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self._state, k):
                    setattr(self._state, k, v)
        self._publish("state_connection", None)

    # -- event ingestion --------------------------------------------------
    def emit_chat(self, sender: str, message: str) -> None:
        with self._lock:
            listeners = list(self._chat_listeners)
        for cb in listeners:
            try:
                cb(sender, message)
            except Exception:
                pass
        self._publish("chat", {"sender": sender, "message": message})

    def add_chat_listener(self, cb: Callable[[str, str], None]) -> None:
        with self._lock:
            self._chat_listeners.append(cb)

    def add_monster_death_listener(self, cb: Callable[[int], None]) -> None:
        with self._lock:
            self._monster_death_listeners.append(cb)

    def add_player_death_listener(self, cb: Callable[[], None]) -> None:
        with self._lock:
            self._player_death_listeners.append(cb)

    def add_map_change_listener(self, cb: Callable[[str, str], None]) -> None:
        with self._lock:
            self._map_change_listeners.append(cb)

    def add_pet_death_listener(self, cb: Callable[[int], None]) -> None:
        with self._lock:
            self._pet_death_listeners.append(cb)

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def distance(ax: float, ay: float, bx: float, by: float) -> float:
        return math.hypot(bx - ax, by - ay)

    def player_position(self) -> tuple[float, float]:
        with self._lock:
            return self._state.player.x, self._state.player.y

    def _publish(self, topic: str, data: Any) -> None:
        if self.bus is not None:
            self.bus.publish(topic, data)
