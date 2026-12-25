"""Monster identity catalog for live Ghost Online VTC maps.

The current 0x0038 entity frame does not include a monster template id:
the u32 at offset 64 is the monster's current HP (older builds read only
the low u16 and mistook it for a template).  A full-frame monster identity
is fixed by the map's ``data/Project/<map_key>.prj`` spawn table: entity
slot N corresponds to monster spawn entry N.  Each spawn entry contains a
7-digit template id (whose digits 1..4 encode the monster level) and a
Korean monster name.  Vietnamese display names are resolved by aligning the
spawn templates with the monster lists in ``zVietnam/Chart/tb_Worldmap.tbl``
(see scripts/tests for the same algorithm).
"""
from __future__ import annotations

import json
import logging
import os
import re
import struct
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

log = logging.getLogger("goc.monsters")

DEFAULT_GAME_DIRS = [
    Path(r"C:\VTCZone\Games\Ghost_Online_PC_VTC"),
    Path(r"C:\Mgame"),
]
PROJECT_SUBDIR = Path("data") / "Project"
WORLDMAP_TABLE = Path("zVietnam") / "Chart" / "tb_Worldmap.tbl"

# Spawn records store: template_id u32, flag (0x01 / 0xFF), float speed 1.0.
_PRJ_SPAWN_RE = re.compile(rb"[\x01\xff]\x00\x00\x80\x3f")
_KOREAN_RE = re.compile(r"[\uac00-\ud7a3]")


def _load_embedded_names() -> dict[int, str]:
    path = Path(__file__).with_name("monster_names.json")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {int(k): str(v) for k, v in raw.items()}
    except (OSError, ValueError, TypeError) as exc:
        log.debug("monster_names.json unavailable: %s", exc)
        return {}


# Fallback mapping generated from the current game tables; refreshed at
# runtime from the installed game files when they are available.
EMBEDDED_MONSTER_NAMES: dict[int, str] = _load_embedded_names()
MONSTER_NAMES: dict[int, str] = EMBEDDED_MONSTER_NAMES


def template_level(template: int) -> int:
    """Level digits are template[1:5] (e.g. 1005601 -> 56, 1014603 -> 146)."""
    s = str(int(template or 0))
    if len(s) < 5:
        return 0
    try:
        return int(s[1:5])
    except ValueError:
        return 0


def monster_name(template: int) -> str:
    """Static template id -> Vietnamese name fallback."""
    tpl = int(template or 0)
    if not tpl:
        return "Quái"
    return EMBEDDED_MONSTER_NAMES.get(tpl, f"Quái #{tpl}")


def parse_prj_monsters(data: bytes) -> list[dict[str, Any]]:
    """Extract monster spawn entries in slot order from a .prj binary.

    Each record has its CP949 Korean name at ``template_offset - 20`` and a
    7-digit template id followed by flag + float speed in the spawn array.
    """
    out: list[dict[str, Any]] = []
    for match in _PRJ_SPAWN_RE.finditer(data):
        off = match.start() - 4
        if off < 20:
            continue
        tpl = struct.unpack_from("<I", data, off)[0]
        if not (1_000_000 <= tpl <= 1_099_999):
            continue
        raw_name = data[off - 20:off].split(b"\0", 1)[0]
        try:
            korean = raw_name.decode("cp949")
        except UnicodeDecodeError:
            continue
        if not korean or not _KOREAN_RE.search(korean):
            continue
        out.append({
            "template": int(tpl),
            "korean": korean,
            "level": template_level(tpl),
        })
    return out


# ---------------------------------------------------------------------------
# Worldmap table (Ghost Online encrypted table format)
# ---------------------------------------------------------------------------

def _decode_table_string(raw: bytes) -> str:
    return bytes(c ^ 0x11 for c in raw[::-1]).decode("utf-8", "replace")


def _table_value(data: bytes, off: int, typ: int) -> tuple[Any, int]:
    if typ in (1, 2):
        return data[off], off + 1
    if typ in (3, 4):
        return struct.unpack_from("<H", data, off)[0], off + 2
    if typ == 5:
        return struct.unpack_from("<f", data, off)[0], off + 4
    if typ == 6:
        return struct.unpack_from("<I", data, off)[0], off + 4
    if typ == 7:
        length = struct.unpack_from("<H", data, off)[0]
        off += 2
        return _decode_table_string(data[off:off + length]), off + length
    raise ValueError(f"unsupported table column type {typ}")


def parse_worldmap_names(data: bytes) -> dict[tuple[int, int], list[tuple[Optional[int], str]]]:
    """Return {(theme, stage): [(level, vietnamese_name), ...]} from tb_Worldmap.tbl."""
    if len(data) < 40 or not data.startswith(b"Ghost\x00\x00\x00"):
        return {}
    off = 12
    # timestamp is a NUL-terminated ASCII string
    end = data.find(b"\x00", off)
    if end < 0:
        return {}
    off = end + 1
    ncols = struct.unpack_from("<I", data, off)[0]
    off += 4
    types = list(struct.unpack_from(f"<{ncols}I", data, off))
    off += 4 * ncols
    nrows = struct.unpack_from("<I", data, off)[0]
    off += 4
    names: list[str] = []
    for _ in range(ncols):
        length = struct.unpack_from("<H", data, off)[0]
        off += 2
        names.append(_decode_table_string(data[off:off + length]))
        off += length
    result: dict[tuple[int, int], list[tuple[Optional[int], str]]] = {}
    for _ in range(nrows):
        try:
            vals = []
            for typ in types:
                value, off = _table_value(data, off, typ)
                vals.append(value)
        except (struct.error, ValueError, IndexError):
            break
        row = dict(zip(names, vals))
        monsters: list[tuple[Optional[int], str]] = []
        for i in range(1, 6):
            raw = row.get(f"Monster_{i}", "") or ""
            if not raw:
                continue
            m = re.match(r"^\[LV(\d+|\?+)\]\s*(.+)$", str(raw))
            lv = int(m.group(1)) if m and m.group(1).isdigit() else None
            label = (m.group(2) if m else str(raw)).strip()
            monsters.append((lv, label))
        if monsters:
            result[(int(row.get("Theme", 0) or 0), int(row.get("Stage", 0) or 0))] = monsters
    return result


# ---------------------------------------------------------------------------
# Vietnamese name resolution
# ---------------------------------------------------------------------------

def build_vietnamese_name_map(
    project_dir: Path,
    worldmap_path: Path,
    base: Optional[dict[int, str]] = None,
) -> dict[int, str]:
    """Build template_id -> Vietnamese monster name from PRJ + Worldmap tables."""
    names = dict(base if base is not None else EMBEDDED_MONSTER_NAMES)
    if not project_dir.is_dir() or not worldmap_path.is_file():
        return names
    try:
        worldmap = parse_worldmap_names(worldmap_path.read_bytes())
    except OSError:
        return names
    maps: dict[tuple[int, int], tuple[list[int], dict[int, str]]] = {}
    korean_of: dict[int, str] = {}
    for prj in sorted(project_dir.glob("t*_s*.prj")):
        m = re.match(r"^t(\d+)_s(\d+)$", prj.stem)
        if not m:
            continue
        try:
            entries = parse_prj_monsters(prj.read_bytes())
        except OSError:
            continue
        if not entries:
            continue
        uid: list[int] = []
        korean: dict[int, str] = {}
        for ent in entries:
            tpl = int(ent["template"])
            if tpl not in uid:
                uid.append(tpl)
                korean[tpl] = str(ent.get("korean", ""))
                korean_of[tpl] = korean[tpl]
        maps[(int(m.group(1)), int(m.group(2)))] = (uid, korean)
    id2vn: dict[int, str] = {}
    for _ in range(8):
        changed = False
        for key, (uid, korean) in maps.items():
            entries = worldmap.get(key)
            if not entries:
                continue
            lv_count: dict[int, int] = {}
            for tpl in uid:
                lv = template_level(tpl)
                lv_count[lv] = lv_count.get(lv, 0) + 1
            for tpl in uid:
                lv = template_level(tpl)
                if lv_count.get(lv, 0) == 1:
                    candidates = [label for wlv, label in entries if wlv == lv]
                    if len(candidates) == 1 and tpl not in id2vn:
                        id2vn[tpl] = candidates[0]
                        changed = True
            if len(uid) == len(entries) and [template_level(t) for t in uid] == [wlv for wlv, _ in entries]:
                for tpl, (_, label) in zip(uid, entries):
                    if tpl not in id2vn:
                        id2vn[tpl] = label
                        changed = True
        if not changed:
            break
    # Carry names across templates sharing the same Korean source name.
    kr2vi: dict[str, dict[str, int]] = {}
    for tpl, vn in id2vn.items():
        kr = korean_of.get(tpl, "")
        if kr:
            bucket = kr2vi.setdefault(kr, {})
            bucket[vn] = bucket.get(vn, 0) + 1
    for tpl, kr in korean_of.items():
        if tpl in id2vn or not kr:
            continue
        bucket = kr2vi.get(kr) or {}
        if len(bucket) == 1:
            id2vn[tpl] = next(iter(bucket))
    # Level fallback when the whole game has exactly one name for that level.
    level_names: dict[int, set[str]] = {}
    for entries in worldmap.values():
        for lv, label in entries:
            if lv is not None:
                level_names.setdefault(lv, set()).add(label)
    for tpl, kr in korean_of.items():
        if tpl in id2vn:
            continue
        lv = template_level(tpl)
        candidates = level_names.get(lv) or set()
        if len(candidates) == 1:
            id2vn[tpl] = next(iter(candidates))
    names.update(id2vn)
    return names


_NAME_MAP_CACHE: dict[tuple[str, ...], dict[int, str]] = {}
_NAME_MAP_LOCK = threading.RLock()


def resolve_game_dirs(
    game_dirs: Optional[Iterable[str | Path]] = None,
    map_dirs: Optional[Iterable[str | Path]] = None,
) -> list[Path]:
    roots: list[Path] = []
    env = os.environ.get("GOC_GAME_DIR", "")
    if env:
        roots.extend(Path(p) for p in env.split(os.pathsep) if p)
    if game_dirs:
        roots.extend(Path(p) for p in game_dirs if p)
    for md in map_dirs or ():
        p = Path(md)
        # typical layout: <game>/data/Map
        if p.name.lower() == "map" and p.parent.name.lower() == "data":
            roots.append(p.parent.parent)
        elif p.name.lower() == "project" and p.parent.name.lower() == "data":
            roots.append(p.parent.parent)
    roots.extend(DEFAULT_GAME_DIRS)
    seen: set[str] = set()
    out: list[Path] = []
    for root in roots:
        try:
            key = str(root.expanduser().resolve()).lower()
        except OSError:
            key = str(root).lower()
        if key not in seen:
            seen.add(key)
            out.append(root)
    return out


class MonsterCatalog:
    """Resolve live entity slots to monster templates and Vietnamese names."""

    def __init__(self, game_dirs: Optional[Iterable[str | Path]] = None,
                 map_dirs: Optional[Iterable[str | Path]] = None) -> None:
        self.game_dirs = resolve_game_dirs(game_dirs, map_dirs)
        self._spawn_cache: dict[str, list[dict[str, Any]]] = {}
        self._names: Optional[dict[int, str]] = None
        self._lock = threading.RLock()

    def _prj_candidates(self, map_key: str) -> list[Path]:
        safe = re.sub(r"[^A-Za-z0-9_\-]", "", str(map_key or ""))
        if not safe:
            return []
        return [root / PROJECT_SUBDIR / f"{safe}.prj" for root in self.game_dirs]

    def spawns_for_map(self, map_key: str) -> list[dict[str, Any]]:
        key = str(map_key or "").strip().lower()
        if not key:
            return []
        with self._lock:
            cached = self._spawn_cache.get(key)
            if cached is not None:
                return cached
        spawns: list[dict[str, Any]] = []
        for path in self._prj_candidates(map_key):
            try:
                if path.is_file():
                    spawns = parse_prj_monsters(path.read_bytes())
                    break
            except OSError:
                continue
        with self._lock:
            self._spawn_cache[key] = spawns
        return spawns

    def template_name_map(self) -> dict[int, str]:
        if self._names is not None:
            return self._names
        game_root: Optional[Path] = None
        for root in self.game_dirs:
            if (root / PROJECT_SUBDIR).is_dir() and (root / WORLDMAP_TABLE).is_file():
                game_root = root
                break
        if game_root is None:
            self._names = dict(EMBEDDED_MONSTER_NAMES)
            return self._names
        try:
            cache_key = str(game_root.expanduser().resolve()).lower()
        except OSError:
            cache_key = str(game_root).lower()
        with _NAME_MAP_LOCK:
            cached = _NAME_MAP_CACHE.get((cache_key,))
            if cached is not None:
                self._names = cached
                return cached
            names: dict[int, str] = dict(EMBEDDED_MONSTER_NAMES)
            try:
                names = build_vietnamese_name_map(
                    game_root / PROJECT_SUBDIR, game_root / WORLDMAP_TABLE, names)
            except Exception as exc:  # noqa: BLE001
                log.debug("monster name map build failed for %s: %s", game_root, exc)
            _NAME_MAP_CACHE[(cache_key,)] = names
            self._names = names
            return names

    def identity(self, map_key: str, slot: int) -> tuple[int, str, str]:
        """Return (template_id, display_name, korean_name) for a live slot."""
        spawns = self.spawns_for_map(map_key)
        idx = int(slot)
        if idx < 0 or idx >= len(spawns):
            return 0, f"Quái slot {slot}", ""
        entry = spawns[idx]
        tpl = int(entry.get("template", 0))
        korean = str(entry.get("korean", ""))
        if not tpl:
            return 0, f"Quái slot {slot}", korean
        display = self.template_name_map().get(tpl)
        if not display:
            display = korean or f"Quái #{tpl}"
        return tpl, display, korean

    def clear_cache(self) -> None:
        with self._lock:
            self._spawn_cache.clear()
            self._names = None
