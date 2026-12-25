"""Configuration model and INI persistence compatible with the GoC file formats.

Files written/read (relative to the project root):
    config.ini              app settings (language, last profiles)
    configs/bot_*.ini       bot profile  ([Bot] [Heal] [Patrol] [KeyConfig] [Chat])
    configs/party_*.ini     party profile ([Party])
    item_processor.ini      item processor / shopping / detection / items / autologin
    safeplace.ini           [Maps] map_key=x,y
    patrol/<map_key>.ini    patrol waypoint lists ([List:<name>])
"""
from __future__ import annotations

import configparser
import copy
import io
import logging
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from .paths import ROOT

log = logging.getLogger("goc.config")


class Cfg(dict):
    """dict with attribute access, used for config sections."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as exc:  # pragma: no cover - attribute error path
            raise AttributeError(item) from exc

    def __setattr__(self, key: str, value: Any) -> None:
        self[key] = value

    def copy(self) -> "Cfg":  # type: ignore[override]
        return Cfg(copy.deepcopy(dict(self)))


# ---------------------------------------------------------------------------
# Defaults (mirroring the GoC reference configuration)
# ---------------------------------------------------------------------------

DEFAULT_BOT: dict[str, Any] = {
    "auto_attack": True, "auto_fury": True, "fury_skill_points": 5,
    "double_jump": True, "backing_away": True, "lazy_mode": False,
    "face_target": True, "facing_tolerance": 12, "auto_loot": True,
    "ignore_fly_monster": False, "allow_attack_while_jumping": False,
    "enable_tile_pathfinding": False, "auto_buff": True, "target_mode": 3,
    # Only Smart target mode exists (3 kept for compatibility).  Within
    # +/-smart_x_threshold px of the player, the side with more monsters wins.
    "smart_x_threshold": 100.0,
    "min_range": 120, "attack_range": 200,
    "working_min_x": 0, "working_min_y": 0, "working_max_x": 2143, "working_max_y": 9768,
    "selected_avatar": 0, "highest_hit_y": 131, "lowest_hit_y": 80,
    "higher_threshold": 31, "lower_threshold": 31, "sequential_skill": True,
    "return_to_original_location": False, "return_to_previous_map": False,
    "priority_boss": False, "overcome_obstacles": False, "reduce_monster_update": False,
    "fix_location_after_login": False, "enable_auto_avatar": False,
    "avatar_reset_start_hour": 17, "avatar_reset_end_hour": 24,
    "avatar_reset_threshold_minutes": 2, "return_delay": 0,
    "return_tolerance_x": 48, "return_tolerance_y": 49,
    "enable_fast_key": False,
    # Tự động focus lại cửa sổ game khi bot đang chạy mà game bị mất focus
    "auto_focus": True,
    # 0 = all monster types; otherwise a live monster template id (see live_protocol.MONSTER_NAMES)
    "monster_filter": 0,
    # Normal (basic) attack when no skill is ready — off by default (skills only)
    "enable_normal_attack": False,
    # Jumping/double-jump/jump-down in movement — off by default (walk left/right only)
    "enable_jump": False,
    # Special "keep distance" skill: when the target gets closer than
    # min_range, cast this skill then hold position and spam attack skills for
    # keep_distance_hold seconds (default 6s) without moving.  Facing can be
    # toward or away from the monster.
    "keep_distance_enabled": False,
    "keep_distance_keycode": 0,
    "keep_distance_cooldown": 10.0,
    "keep_distance_hold": 6.0,
    "keep_distance_facing": "toward",
}

DEFAULT_SKILL: dict[str, Any] = {
    "key": "C", "keycode": 67, "cooldown": 1.0, "enabled": True,
    "aoe_min_x": 0, "aoe_max_x": 0, "aoe_min_y": 0, "aoe_max_y": 0,
    "hits": 1, "targets": 1,
}
DEFAULT_BUFF: dict[str, Any] = {
    "key": " ", "keycode": 49, "cooldown": 180.0, "enabled": True,
}
DEFAULT_SKILLS = [
    dict(DEFAULT_SKILL, key="C", keycode=67, cooldown=1.0),
    dict(DEFAULT_SKILL, key="X", keycode=88, cooldown=2.0),
    dict(DEFAULT_SKILL, key="Z", keycode=90, cooldown=2.0),
    dict(DEFAULT_SKILL, key="N", keycode=78, cooldown=1.0),
]
DEFAULT_BUFFS = [
    dict(DEFAULT_BUFF, key=" ", keycode=49, cooldown=180.0, enabled=True),
    dict(DEFAULT_BUFF, key=" ", keycode=50, cooldown=180.0, enabled=True),
]

DEFAULT_HEAL: dict[str, Any] = {
    "hp_heal1_enabled": True, "hp_heal1_key": " ", "hp_heal1_keycode": 33, "hp_heal1_trigger": 50.0,
    "hp_heal2_enabled": True, "hp_heal2_key": " ", "hp_heal2_keycode": 36, "hp_heal2_trigger": 50.0,
    "hp_heal3_enabled": False, "hp_heal3_key": " ", "hp_heal3_keycode": 0, "hp_heal3_trigger": 75.0,
    "mp_heal1_enabled": True, "mp_heal1_key": " ", "mp_heal1_keycode": 34, "mp_heal1_trigger": 56.6,
    "mp_heal2_enabled": False, "mp_heal2_key": " ", "mp_heal2_keycode": 34, "mp_heal2_trigger": 50.0,
    "mp_heal3_enabled": False, "mp_heal3_key": " ", "mp_heal3_keycode": 0, "mp_heal3_trigger": 75.0,
    "fill_cash_shop_hp_enabled": False, "fill_cash_shop_hp_trigger": 50.0,
    "fill_cash_shop_hp_interval": 30, "fill_cash_shop_hp_items": [],
    "fill_cash_shop_mp_enabled": False, "fill_cash_shop_mp_trigger": 50.0,
    "fill_cash_shop_mp_interval": 30, "fill_cash_shop_mp_items": [],
    "pet_heal_enabled": False, "pet_heal_key": " ", "pet_heal_keycode": 0,
    "pet_heal_trigger_hp": 100,
    "pet_revive_enabled": False, "pet_revive_item_icon": "",
}

DEFAULT_PATROL: dict[str, Any] = {
    "patrol_use_waypoints": False, "patrol_loop_cycle": True,
    "patrol_sweep_mode": True, "patrol_killall_goal_pct": 75,
}
DEFAULT_KEYS: dict[str, Any] = {
    # Ghost Online: normal jump = Up arrow (1x = jump, 2x = double jump).
    # key_jump stores the Ctrl modifier held for high jump (Ctrl+Up) and
    # drop-down (Ctrl+Down); legacy default Ctrl=17.
    "key_jump": 17, "key_normal_attack": 32, "key_fury": 96,
    "key_start_stop": 121, "key_item_manager": 122, "key_shopping": 120,
    # F12 (0x7B) = toggle buff hotkey, matching the GoC UI default.  The legacy
    # reference config stored 119 (F8), which collides with the fixed AutoLogin
    # hotkey F8 (0x77), so load() migrates it.
    "key_buff": 123, "key_pet_action": 221, "key_loot": 0,
}
DEFAULT_CHAT_MESSAGE: dict[str, Any] = {
    "enabled": True, "message": "", "delay": 60, "repeat": False,
    "is_party_request": False,
}
DEFAULT_CHAT: dict[str, Any] = {"chat_enabled": False}

DEFAULT_PARTY: dict[str, Any] = {
    "party_auto_accept": True, "party_accept_all": False, "party_auto_party": True,
    "party_always_leader": False, "use_blacklist": False, "party_by_magic_word": True,
    "party_magic_word": "pt", "party_whitelist": "", "party_blacklist": "",
    "party_by_list": False, "party_accept_only": "", "party_exp_share_type": 0,
    "party_drop_share_type": 0, "party_priority_list": "",
    "party_use_priority_list": False,
}

DEFAULT_GENERAL: dict[str, Any] = {
    "language": 1,
    "last_bot_config": "bot_s365_[#0] default",
    "last_party_config": "party_s0_default",
}

DEFAULT_ITEM_GENERAL: dict[str, Any] = {
    "enable_item_management": False,
    "interval_minutes": 10, "enable_trash_items": True, "enable_use_fragments": True,
    "enable_buff_items": False, "inventory_key_code": 73, "quest_key_code": 85,
    "map_key_code": 77, "avatar_key_code": 115, "quick_quest_interval_seconds": 10,
    "enable_quick_quest": True, "selected_quest": "", "enable_chat_check": True,
    "cc_path": "data/images/",
}
DEFAULT_ITEM_SHOPPING: dict[str, Any] = {
    "enable_shopping": False, "buy_hp_item_id": "spend/hp/8820131.png",
    "buy_hp_quantity": 0, "buy_mp_item_id": "spend/mana/8810111.png",
    "buy_mp_quantity": 0, "shopping_use_safe_place": False,
    "shopping_interval_minutes": 60, "shopping_debug": False,
    "shopping_use_cancel_as_confirm": False,
}
DEFAULT_ITEM_DETECTION: dict[str, Any] = {
    "detection_threshold": 0.7, "item_detection_threshold": 0.4, "max_retry_count": 3,
}
DEFAULT_ITEM_ITEMS: dict[str, Any] = {
    "used_items": [], "trash_items": [], "drop_items": [], "buff_items": [],
    "color_verify_items": [],
}
DEFAULT_AUTOLOGIN: dict[str, Any] = {
    "al_enabled": True, "al_channel_index": 0, "al_character_index": 0,
    "al_launcher1_process": "VTCZone.exe", "al_launcher2_process": "GhostOnlineVTC.exe",
    "al_game_process": "", "al_game_window": "GhostOnlineVTC",
}

# ---------------------------------------------------------------------------
# Value coercion helpers
# ---------------------------------------------------------------------------


def _parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on", "y")


def coerce_like(default: Any, value: Any) -> Any:
    """Coerce *value* to the type of *default*."""
    if isinstance(default, bool):
        return _parse_bool(value)
    if isinstance(default, int):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return default
    if isinstance(default, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return default
    if isinstance(default, list):
        if isinstance(value, list):
            return value
        if value is None:
            return []
        return [v.strip() for v in str(value).split(",") if v.strip()]
    if default is None:
        return value
    return "" if value is None else str(value)


def _section_from_parser(cp: configparser.ConfigParser, section: str, defaults: dict[str, Any]) -> Cfg:
    out = Cfg(copy.deepcopy(defaults))
    if not cp.has_section(section):
        return out
    for key, raw in cp.items(section):
        if key in defaults:
            out[key] = coerce_like(defaults[key], raw)
    return out


def _write_kv(buf: io.StringIO, key: str, value: Any) -> None:
    if isinstance(value, bool):
        sval = "true" if value else "false"
    elif isinstance(value, float):
        sval = ("%g" % value)
    elif isinstance(value, list):
        sval = ",".join(str(v) for v in value)
    else:
        sval = str(value)
    buf.write(f"{key}={sval}\n")


def _write_section(buf: io.StringIO, name: str, data: dict[str, Any], order: list[str] | None = None) -> None:
    buf.write(f"[{name}]\n")
    keys = list(order) if order else list(data.keys())
    for key in keys:
        if key in data:
            _write_kv(buf, key, data[key])
    buf.write("\n")


def _new_cp() -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    cp.optionxform = str  # preserve case
    return cp


def _read_cp(path: Path) -> configparser.ConfigParser:
    cp = _new_cp()
    if path.is_file():
        try:
            cp.read_string(path.read_text(encoding="utf-8-sig", errors="replace"))
        except configparser.Error as exc:  # pragma: no cover
            log.warning("Failed to parse %s: %s", path, exc)
    return cp


def _split_items(raw: str) -> list[str]:
    return [s.strip() for s in str(raw).split(",") if s.strip()]


# ---------------------------------------------------------------------------
# Bot / Party / Item profiles
# ---------------------------------------------------------------------------


def default_bot_profile() -> Cfg:
    profile = Cfg()
    profile.bot = Cfg(copy.deepcopy(DEFAULT_BOT))
    profile.heal = Cfg(copy.deepcopy(DEFAULT_HEAL))
    profile.patrol = Cfg(copy.deepcopy(DEFAULT_PATROL))
    profile.key_config = Cfg(copy.deepcopy(DEFAULT_KEYS))
    profile.chat = Cfg(copy.deepcopy(DEFAULT_CHAT))
    profile.chat.messages = []
    profile.skills = [Cfg(s) for s in copy.deepcopy(DEFAULT_SKILLS)]
    profile.buffs = [Cfg(b) for b in copy.deepcopy(DEFAULT_BUFFS)]
    return profile


def load_bot_profile(path: Path, name: str | None = None) -> Cfg:
    cp = _read_cp(path)
    profile = default_bot_profile()
    profile.name = name or path.stem

    # [Bot] scalar fields
    for key, raw in (cp.items("Bot") if cp.has_section("Bot") else []):
        if key in DEFAULT_BOT:
            profile.bot[key] = coerce_like(DEFAULT_BOT[key], raw)
    # Single target-selection mode: Smart (normalise legacy Follow/Best/
    # Closest/Segment values from older config files).
    profile.bot["target_mode"] = 3

    # indexed skills and buffs
    skills: dict[int, dict[str, Any]] = {}
    buffs: dict[int, dict[str, Any]] = {}
    for key, raw in (cp.items("Bot") if cp.has_section("Bot") else []):
        m = re.match(r"skill_(\d+)_(\w+)$", key)
        if m and m.group(2) in DEFAULT_SKILL:
            idx, field = int(m.group(1)), m.group(2)
            skills.setdefault(idx, dict(DEFAULT_SKILL))
            skills[idx][field] = coerce_like(DEFAULT_SKILL[field], raw)
            continue
        m = re.match(r"buff_(\d+)_(\w+)$", key)
        if m and m.group(2) in DEFAULT_BUFF:
            idx, field = int(m.group(1)), m.group(2)
            buffs.setdefault(idx, dict(DEFAULT_BUFF))
            buffs[idx][field] = coerce_like(DEFAULT_BUFF[field], raw)
    if skills:
        profile.skills = [Cfg(skills[i]) for i in sorted(skills)]
    if buffs:
        profile.buffs = [Cfg(buffs[i]) for i in sorted(buffs)]

    profile.heal = _section_from_parser(cp, "Heal", DEFAULT_HEAL)
    profile.patrol = _section_from_parser(cp, "Patrol", DEFAULT_PATROL)
    profile.key_config = _section_from_parser(cp, "KeyConfig", DEFAULT_KEYS)

    chat = Cfg(copy.deepcopy(DEFAULT_CHAT))
    messages: dict[int, dict[str, Any]] = {}
    if cp.has_section("Chat"):
        for key, raw in cp.items("Chat"):
            if key == "chat_enabled":
                chat["chat_enabled"] = _parse_bool(raw)
                continue
            m = re.match(r"chat_(\d+)_(\w+)$", key)
            if m and m.group(2) in DEFAULT_CHAT_MESSAGE:
                idx, field = int(m.group(1)), m.group(2)
                messages.setdefault(idx, dict(DEFAULT_CHAT_MESSAGE))
                messages[idx][field] = coerce_like(DEFAULT_CHAT_MESSAGE[field], raw)
    chat.messages = [Cfg(messages[i]) for i in sorted(messages)]
    profile.chat = chat
    return profile


def serialize_bot_profile(profile: Cfg) -> str:
    name = profile.get("name", "")
    buf = io.StringIO()
    buf.write(f"# Bot Configuration: {name}\n\n[Bot]\n")
    for key in DEFAULT_BOT:
        if key in profile.bot:
            _write_kv(buf, key, profile.bot[key])
    for i, sk in enumerate(profile.skills):
        for field_name in DEFAULT_SKILL:
            if field_name in sk:
                _write_kv(buf, f"skill_{i}_{field_name}", sk[field_name])
    for i, bf in enumerate(profile.buffs):
        for field_name in DEFAULT_BUFF:
            if field_name in bf:
                _write_kv(buf, f"buff_{i}_{field_name}", bf[field_name])
    buf.write("\n")

    _write_section(buf, "Heal", profile.heal, order=list(DEFAULT_HEAL.keys()))
    _write_section(buf, "Patrol", profile.patrol, order=list(DEFAULT_PATROL.keys()))
    _write_section(buf, "KeyConfig", profile.key_config, order=list(DEFAULT_KEYS.keys()))

    buf.write("[Chat]\n")
    _write_kv(buf, "chat_enabled", profile.chat.get("chat_enabled", False))
    for i, msg in enumerate(profile.chat.get("messages", [])):
        for field_name in DEFAULT_CHAT_MESSAGE:
            if field_name in msg:
                _write_kv(buf, f"chat_{i}_{field_name}", msg[field_name])
    buf.write("\n")
    return buf.getvalue()


def default_party() -> Cfg:
    return Cfg(copy.deepcopy(DEFAULT_PARTY))


def load_party_profile(path: Path, name: str | None = None) -> Cfg:
    cp = _read_cp(path)
    party = _section_from_parser(cp, "Party", DEFAULT_PARTY)
    party.name = name or path.stem
    return party


def serialize_party_profile(party: Cfg) -> str:
    buf = io.StringIO()
    buf.write(f"# Party Configuration: {party.get('name', '')}\n\n")
    _write_section(buf, "Party", party, order=list(DEFAULT_PARTY.keys()))
    return buf.getvalue()


def default_item_processor() -> Cfg:
    item = Cfg()
    item.general = Cfg(copy.deepcopy(DEFAULT_ITEM_GENERAL))
    item.shopping = Cfg(copy.deepcopy(DEFAULT_ITEM_SHOPPING))
    item.detection = Cfg(copy.deepcopy(DEFAULT_ITEM_DETECTION))
    item.items_cfg = Cfg(copy.deepcopy(DEFAULT_ITEM_ITEMS))
    item.autologin = Cfg(copy.deepcopy(DEFAULT_AUTOLOGIN))
    return item


def load_item_processor(path: Path) -> Cfg:
    cp = _read_cp(path)
    item = default_item_processor()
    item.general = _section_from_parser(cp, "General", DEFAULT_ITEM_GENERAL)
    item.shopping = _section_from_parser(cp, "Shopping", DEFAULT_ITEM_SHOPPING)
    item.detection = _section_from_parser(cp, "Detection", DEFAULT_ITEM_DETECTION)
    item.autologin = _section_from_parser(cp, "AutoLogin", DEFAULT_AUTOLOGIN)

    items = Cfg(copy.deepcopy(DEFAULT_ITEM_ITEMS))
    if cp.has_section("Items"):
        for key, raw in cp.items("Items"):
            if key in DEFAULT_ITEM_ITEMS:
                items[key] = _split_items(raw)
    item.items_cfg = items
    return item


def serialize_item_processor(item: Cfg) -> str:
    buf = io.StringIO()
    buf.write("# Item Processor Configuration\n\n")
    _write_section(buf, "General", item.general, order=list(DEFAULT_ITEM_GENERAL.keys()))

    shopping = Cfg(item.shopping)
    buf.write("[Shopping]\n")
    for key in DEFAULT_ITEM_SHOPPING:
        if key in shopping:
            _write_kv(buf, key, shopping[key])
    buf.write("\n")

    _write_section(buf, "Detection", item.detection, order=list(DEFAULT_ITEM_DETECTION.keys()))

    buf.write("[Items]\n")
    for key in DEFAULT_ITEM_ITEMS:
        val = item.items_cfg.get(key, [])
        sval = ",".join(val) if isinstance(val, list) else str(val)
        buf.write(f"{key}={sval}\n")
    buf.write("\n")

    _write_section(buf, "AutoLogin", item.autologin, order=list(DEFAULT_AUTOLOGIN.keys()))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Patrol / Safe place files
# ---------------------------------------------------------------------------

PATROL_LIST_DEFAULTS: dict[str, Any] = {
    "working_min_x": -300.0, "working_max_x": 300.0,
    "working_min_y": -100.0, "working_max_y": 100.0,
    "use_attack_range": False, "attack_on_move": False,
}


def load_patrol_file(path: Path, map_key: str) -> Cfg:
    """Parse ``patrol/<map>.ini`` into {map_key, lists: {name: Cfg}}."""
    cp = _read_cp(path)
    result = Cfg(map_key=map_key, lists={})
    for section in cp.sections():
        if not section.lower().startswith("list:"):
            continue
        name = section.split(":", 1)[1].strip() or "default"
        lst = Cfg(copy.deepcopy(PATROL_LIST_DEFAULTS))
        lst["name"] = name
        lst["waypoints"] = []
        waypoints: dict[int, dict[str, Any]] = {}
        for key, raw in cp.items(section):
            m = re.match(r"(\d+)_(\w+)$", key)
            if m:
                idx, field = int(m.group(1)), m.group(2)
                if field in ("x", "y", "dwell"):
                    waypoints.setdefault(idx, {"x": 0.0, "y": 0.0, "dwell": 0})
                    if field == "dwell":
                        waypoints[idx]["dwell"] = coerce_like(0, raw)
                    else:
                        waypoints[idx][field] = coerce_like(0.0, raw)
                continue
            if key in PATROL_LIST_DEFAULTS:
                lst[key] = coerce_like(PATROL_LIST_DEFAULTS[key], raw)
        lst["waypoints"] = [Cfg(waypoints[i]) for i in sorted(waypoints)]
        result.lists[name] = lst
    if not result.lists:
        default = Cfg(copy.deepcopy(PATROL_LIST_DEFAULTS))
        default["name"] = "default"
        default["waypoints"] = []
        result.lists["default"] = default
    return result


def serialize_patrol_file(map_key: str, patrol: Cfg) -> str:
    buf = io.StringIO()
    buf.write(f"# Patrol waypoints for map {map_key}\n\n")
    for name, lst in patrol.lists.items():
        buf.write(f"[List:{name}]\n")
        for key in PATROL_LIST_DEFAULTS:
            if key in lst:
                _write_kv(buf, key, lst[key])
        for i, wp in enumerate(lst.get("waypoints", [])):
            _write_kv(buf, f"{i}_x", wp.get("x", 0.0))
            _write_kv(buf, f"{i}_y", wp.get("y", 0.0))
            _write_kv(buf, f"{i}_dwell", int(wp.get("dwell", 0)))
        buf.write("\n")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# ConfigStore
# ---------------------------------------------------------------------------


class ConfigStore:
    """Thread-safe holder of all configuration + file persistence."""

    def __init__(self, root: Path | None = None, bus=None) -> None:
        self.root = Path(root or ROOT)
        self.configs_dir = self.root / "configs"
        self.patrol_dir = self.root / "patrol"
        self.lock = threading.RLock()
        self.bus = bus

        self.general: Cfg = Cfg(copy.deepcopy(DEFAULT_GENERAL))
        self.bot_name: str = DEFAULT_GENERAL["last_bot_config"]
        self.party_name: str = DEFAULT_GENERAL["last_party_config"]
        self.bot: Cfg = default_bot_profile()
        self.party: Cfg = default_party()
        self.item: Cfg = default_item_processor()
        self.safeplaces: Cfg = Cfg()

        self.configs_dir.mkdir(parents=True, exist_ok=True)
        self.patrol_dir.mkdir(parents=True, exist_ok=True)
        self.load()

    # -- paths ------------------------------------------------------------
    @property
    def config_ini(self) -> Path:
        return self.root / "config.ini"

    @property
    def item_ini(self) -> Path:
        return self.root / "item_processor.ini"

    @property
    def safeplace_ini(self) -> Path:
        return self.root / "safeplace.ini"

    def bot_path(self, name: str) -> Path:
        name = name if name.endswith(".ini") else name + ".ini"
        return self.configs_dir / name

    def party_path(self, name: str) -> Path:
        name = name if name.endswith(".ini") else name + ".ini"
        return self.configs_dir / name

    def patrol_path(self, map_key: str) -> Path:
        return self.patrol_dir / f"{map_key}.ini"

    # -- load / save ------------------------------------------------------
    def load(self) -> None:
        with self.lock:
            cp = _read_cp(self.config_ini)
            self.general = _section_from_parser(cp, "General", DEFAULT_GENERAL)
            self.bot_name = str(self.general.get("last_bot_config") or DEFAULT_GENERAL["last_bot_config"])
            self.party_name = str(self.general.get("last_party_config") or DEFAULT_GENERAL["last_party_config"])

            if not self.bot_path(self.bot_name).is_file():
                available = self.list_bot_configs()
                if available:
                    self.bot_name = available[0]["name"]
                else:
                    self._write_bot_file(self.bot_name, default_bot_profile())
            self.bot = load_bot_profile(self.bot_path(self.bot_name), self.bot_name)
            # Legacy GoC reference configs stored key_buff=119 (VK_F8) while
            # AutoLogin always uses VK_F8 too -> RegisterHotKey fails with 1409.
            # Migrate the buff toggle to its intended default F12 (VK_F12=0x7B).
            if int(self.bot.key_config.get("key_buff", 0)) == 0x77:
                self.bot.key_config["key_buff"] = 0x7B
                self._write_bot_file(self.bot_name, self.bot)
                log.info("Migrated legacy key_buff hotkey from F8 (0x77) to F12 (0x7B) "
                         "because F8 is reserved for AutoLogin")

            if not self.party_path(self.party_name).is_file():
                available = self.list_party_configs()
                if available:
                    self.party_name = available[0]["name"]
                else:
                    self._write_party_file(self.party_name, default_party())
            self.party = load_party_profile(self.party_path(self.party_name), self.party_name)

            self.item = load_item_processor(self.item_ini)
            if not self.item_ini.is_file():
                self.save_item()
            self._load_safeplaces()
            self._notify("config_reloaded", None)

    def _load_safeplaces(self) -> None:
        self.safeplaces = Cfg()
        cp = _read_cp(self.safeplace_ini)
        if cp.has_section("Maps"):
            for map_key, raw in cp.items("Maps"):
                try:
                    x, y = [float(p.strip()) for p in raw.split(",")[:2]]
                    self.safeplaces[map_key] = Cfg(x=x, y=y)
                except ValueError:
                    continue

    def save_general(self) -> None:
        with self.lock:
            buf = io.StringIO()
            _write_section(buf, "General", self.general, order=list(DEFAULT_GENERAL.keys()))
            self.config_ini.write_text(buf.getvalue(), encoding="utf-8")

    def save_bot(self) -> None:
        with self.lock:
            self.bot.name = self.bot_name
            self._write_bot_file(self.bot_name, self.bot)
            self._notify("config_saved", {"profile": "bot", "name": self.bot_name})

    def _write_bot_file(self, name: str, profile: Cfg) -> None:
        prof = profile.copy()
        prof.name = name
        self.bot_path(name).write_text(serialize_bot_profile(prof), encoding="utf-8")

    def save_party(self) -> None:
        with self.lock:
            self.party.name = self.party_name
            self._write_party_file(self.party_name, self.party)
            self._notify("config_saved", {"profile": "party", "name": self.party_name})

    def _write_party_file(self, name: str, party: Cfg) -> None:
        p = party.copy()
        p.name = name
        self.party_path(name).write_text(serialize_party_profile(p), encoding="utf-8")

    def save_item(self) -> None:
        with self.lock:
            self.item_ini.write_text(serialize_item_processor(self.item), encoding="utf-8")
            self._notify("config_saved", {"profile": "item"})

    def save_safeplaces(self) -> None:
        with self.lock:
            buf = io.StringIO()
            buf.write("[Maps]\n")
            for map_key, pos in self.safeplaces.items():
                buf.write(f"{map_key}={pos.get('x', 0)}, {pos.get('y', 0)}\n")
            self.safeplace_ini.write_text(buf.getvalue(), encoding="utf-8")

    def _notify(self, topic: str, data: Any) -> None:
        if self.bus is not None:
            self.bus.publish(topic, data)

    # -- snapshots --------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            item = self.item
            return {
                "general": self.general.copy(),
                "bot_name": self.bot_name,
                "party_name": self.party_name,
                "bot": _to_plain(self.bot),
                "party": _to_plain(self.party),
                "item": {
                    "general": _to_plain(item.general),
                    "shopping": _to_plain(item.shopping),
                    "detection": _to_plain(item.detection),
                    "items": _to_plain(item.items_cfg),
                    "autologin": _to_plain(item.autologin),
                },
                "profiles": {
                    "bot": self.list_bot_configs(),
                    "party": self.list_party_configs(),
                },
                "safeplaces": {k: dict(v) for k, v in self.safeplaces.items()},
            }

    # -- profiles ---------------------------------------------------------
    def list_bot_configs(self) -> list[dict[str, Any]]:
        out = []
        if self.configs_dir.is_dir():
            for p in sorted(self.configs_dir.glob("bot_*.ini")):
                name = p.stem
                m = re.match(r"bot_s(\d+)_(.*)$", name)
                out.append({
                    "name": name,
                    "display": name,
                    "bot_name": m.group(2) if m else name,
                    "sub_type": m.group(1) if m else "",
                })
        return out

    def list_party_configs(self) -> list[dict[str, Any]]:
        out = []
        if self.configs_dir.is_dir():
            for p in sorted(self.configs_dir.glob("party_*.ini")):
                name = p.stem
                m = re.match(r"party_s(\d+)_(.*)$", name)
                out.append({
                    "name": name,
                    "display": name,
                    "party_name": m.group(2) if m else name,
                    "sub_type": m.group(1) if m else "",
                })
        return out

    def load_bot(self, name: str) -> bool:
        with self.lock:
            path = self.bot_path(name)
            if not path.is_file():
                return False
            self.bot_name = path.stem
            self.bot = load_bot_profile(path, self.bot_name)
            self.general["last_bot_config"] = self.bot_name
            self.save_general()
            self._notify("profile_loaded", {"profile": "bot", "name": self.bot_name})
            return True

    def load_party(self, name: str) -> bool:
        with self.lock:
            path = self.party_path(name)
            if not path.is_file():
                return False
            self.party_name = path.stem
            self.party = load_party_profile(path, self.party_name)
            self.general["last_party_config"] = self.party_name
            self.save_general()
            self._notify("profile_loaded", {"profile": "party", "name": self.party_name})
            return True

    def save_bot_as(self, name: str) -> str:
        with self.lock:
            clean = _sanitize_profile_name(name)
            if not clean.startswith("bot_"):
                clean = "bot_s365_" + clean if not clean.startswith("party_") else clean
            path = self.bot_path(clean)
            self._write_bot_file(path.stem, self.bot)
            self.bot_name = path.stem
            self.bot.name = self.bot_name
            self.general["last_bot_config"] = self.bot_name
            self.save_general()
            self._notify("profile_saved", {"profile": "bot", "name": self.bot_name})
            return self.bot_name

    def save_party_as(self, name: str) -> str:
        with self.lock:
            clean = _sanitize_profile_name(name)
            if not clean.startswith("party_"):
                clean = "party_s0_" + clean
            path = self.party_path(clean)
            self._write_party_file(path.stem, self.party)
            self.party_name = path.stem
            self.party.name = self.party_name
            self.general["last_party_config"] = self.party_name
            self.save_general()
            self._notify("profile_saved", {"profile": "party", "name": self.party_name})
            return self.party_name

    def rename_profile(self, kind: str, old: str, new: str) -> str | None:
        with self.lock:
            path_fn = self.bot_path if kind == "bot" else self.party_path
            old_path = path_fn(old)
            if not old_path.is_file():
                return None
            clean = _sanitize_profile_name(new)
            if not clean.lower().endswith(".ini"):
                clean = clean + ".ini"
            new_path = self.configs_dir / clean
            if old_path.resolve() == new_path.resolve():
                return new_path.stem
            old_path.rename(new_path)
            stem = new_path.stem
            if kind == "bot" and self.bot_name == old:
                self.load_bot(stem)
            elif kind == "party" and self.party_name == old:
                self.load_party(stem)
            self._notify("profile_renamed", {"profile": kind, "old": old, "new": stem})
            return stem

    def delete_profile(self, kind: str, name: str) -> bool:
        with self.lock:
            path_fn = self.bot_path if kind == "bot" else self.party_path
            p = path_fn(name)
            if not p.is_file():
                return False
            p.unlink()
            # fall back to another existing profile if the active one was deleted
            if kind == "bot" and self.bot_name == p.stem:
                remaining = self.list_bot_configs()
                if remaining:
                    self.load_bot(remaining[0]["name"])
                else:
                    self.bot_name = "bot_s365_default"
                    self.bot = default_bot_profile()
                    self._write_bot_file(self.bot_name, self.bot)
            if kind == "party" and self.party_name == p.stem:
                remaining = self.list_party_configs()
                if remaining:
                    self.load_party(remaining[0]["name"])
                else:
                    self.party_name = "party_s0_default"
                    self.party = default_party()
                    self._write_party_file(self.party_name, self.party)
            self._notify("profile_deleted", {"profile": kind, "name": name})
            return True

    # -- updates from API -------------------------------------------------
    def apply_general_patch(self, patch: dict[str, Any]) -> None:
        with self.lock:
            for k, v in patch.items():
                if k in DEFAULT_GENERAL:
                    self.general[k] = coerce_like(DEFAULT_GENERAL[k], v)
            self.save_general()
            self._notify("config_updated", {"section": "general"})

    def apply_bot_patch(self, patch: dict[str, Any]) -> None:
        with self.lock:
            if "bot" in patch and isinstance(patch["bot"], dict):
                _merge_into(self.bot.bot, DEFAULT_BOT, patch["bot"])
                # Only Smart target selection exists now.
                self.bot.bot["target_mode"] = 3
            if "heal" in patch and isinstance(patch["heal"], dict):
                _merge_into(self.bot.heal, DEFAULT_HEAL, patch["heal"])
            if "patrol" in patch and isinstance(patch["patrol"], dict):
                _merge_into(self.bot.patrol, DEFAULT_PATROL, patch["patrol"])
            if "keys" in patch and isinstance(patch["keys"], dict):
                _merge_into(self.bot.key_config, DEFAULT_KEYS, patch["keys"])
            if "skills" in patch and isinstance(patch["skills"], list):
                self.bot.skills = [
                    Cfg({**DEFAULT_SKILL, **{k: coerce_like(DEFAULT_SKILL[k], v) for k, v in item.items() if k in DEFAULT_SKILL}})
                    for item in patch["skills"]
                ]
            if "buffs" in patch and isinstance(patch["buffs"], list):
                self.bot.buffs = [
                    Cfg({**DEFAULT_BUFF, **{k: coerce_like(DEFAULT_BUFF[k], v) for k, v in item.items() if k in DEFAULT_BUFF}})
                    for item in patch["buffs"]
                ]
            if "chat" in patch and isinstance(patch["chat"], dict):
                ch = patch["chat"]
                if "chat_enabled" in ch:
                    self.bot.chat["chat_enabled"] = _parse_bool(ch["chat_enabled"])
                if "messages" in ch and isinstance(ch["messages"], list):
                    self.bot.chat["messages"] = [
                        Cfg({**DEFAULT_CHAT_MESSAGE, **{k: coerce_like(DEFAULT_CHAT_MESSAGE[k], v) for k, v in item.items() if k in DEFAULT_CHAT_MESSAGE}})
                        for item in ch["messages"]
                    ]
                else:
                    for k, v in ch.items():
                        if k in DEFAULT_CHAT:
                            self.bot.chat[k] = coerce_like(DEFAULT_CHAT[k], v)
            self.save_bot()
            self._notify("config_updated", {"section": "bot"})

    def apply_party_patch(self, patch: dict[str, Any]) -> None:
        with self.lock:
            _merge_into(self.party, DEFAULT_PARTY, patch)
            self.save_party()
            self._notify("config_updated", {"section": "party"})

    def apply_item_patch(self, patch: dict[str, Any]) -> None:
        with self.lock:
            if "general" in patch and isinstance(patch["general"], dict):
                _merge_into(self.item.general, DEFAULT_ITEM_GENERAL, patch["general"])
            if "shopping" in patch and isinstance(patch["shopping"], dict):
                _merge_into(self.item.shopping, DEFAULT_ITEM_SHOPPING, patch["shopping"])
            if "detection" in patch and isinstance(patch["detection"], dict):
                _merge_into(self.item.detection, DEFAULT_ITEM_DETECTION, patch["detection"])
            if "items" in patch and isinstance(patch["items"], dict):
                _merge_into(self.item.items_cfg, DEFAULT_ITEM_ITEMS, patch["items"])
            if "autologin" in patch and isinstance(patch["autologin"], dict):
                _merge_into(self.item.autologin, DEFAULT_AUTOLOGIN, patch["autologin"])
            self.save_item()
            self._notify("config_updated", {"section": "item"})

    # -- patrol -----------------------------------------------------------
    def load_patrol(self, map_key: str) -> Cfg:
        return load_patrol_file(self.patrol_path(map_key), map_key)

    def save_patrol(self, map_key: str, patrol: Cfg) -> None:
        with self.lock:
            self.patrol_path(map_key).write_text(serialize_patrol_file(map_key, patrol), encoding="utf-8")
            self._notify("patrol_saved", {"map_key": map_key})

    def update_patrol(self, map_key: str, list_name: str, patch: dict[str, Any]) -> Cfg:
        with self.lock:
            patrol = self.load_patrol(map_key)
            if list_name not in patrol.lists:
                lst = Cfg(copy.deepcopy(PATROL_LIST_DEFAULTS))
                lst["name"] = list_name
                lst["waypoints"] = []
                patrol.lists[list_name] = lst
            lst = patrol.lists[list_name]
            for k, v in patch.items():
                if k in PATROL_LIST_DEFAULTS:
                    lst[k] = coerce_like(PATROL_LIST_DEFAULTS[k], v)
                elif k == "waypoints" and isinstance(v, list):
                    lst["waypoints"] = [
                        Cfg(x=coerce_like(0.0, w.get("x", 0)), y=coerce_like(0.0, w.get("y", 0)),
                            dwell=coerce_like(0, w.get("dwell", 0)))
                        for w in v
                    ]
            self.save_patrol(map_key, patrol)
            return patrol

    def patrol_delete_list(self, map_key: str, list_name: str) -> Cfg:
        with self.lock:
            patrol = self.load_patrol(map_key)
            if list_name in patrol.lists and len(patrol.lists) > 1:
                patrol.lists.pop(list_name, None)
                self.save_patrol(map_key, patrol)
            return patrol

    def patrol_rename_list(self, map_key: str, old_name: str, new_name: str) -> Cfg:
        with self.lock:
            patrol = self.load_patrol(map_key)
            if old_name in patrol.lists and new_name and new_name != old_name:
                lst = patrol.lists.pop(old_name)
                lst["name"] = new_name
                patrol.lists[new_name] = lst
                self.save_patrol(map_key, patrol)
            return patrol

    def set_safeplace(self, map_key: str, x: float, y: float) -> None:
        with self.lock:
            self.safeplaces[map_key] = Cfg(x=float(x), y=float(y))
            self.save_safeplaces()
            self._notify("safeplace_updated", {"map_key": map_key, "x": float(x), "y": float(y)})


def _to_plain(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _to_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_to_plain(v) for v in obj]
    return obj


def _merge_into(target: dict, defaults: dict[str, Any], patch: dict[str, Any]) -> None:
    for key, value in patch.items():
        if key in defaults:
            target[key] = coerce_like(defaults[key], value)
        elif isinstance(value, dict) and isinstance(target.get(key), dict):
            target[key].update(value)


def _sanitize_profile_name(name: str) -> str:
    name = str(name).strip()
    name = re.sub(r'[\\/:*?"<>|]+', "_", name)
    return name[:120] or "default"
