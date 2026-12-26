"""Platform navigation graph - faithful port of GoC ``GhostCore.dll`` PathFinder.

Ported from the installed reference build (``C:\\Program Files\\ZTeam\\GoC``):
``PathFinder`` logic from ``GhostCore.dll`` plus the ``MapData`` builder from
``go_client.exe`` (map binary -> platforms, RVA 0x10A160 in the reference exe).

Pipeline (same as the original client):

1. **Platform extraction** (exe ``MainScreen`` map decode):
   * every non-empty cell of both layers produces line "entries":
     - terrain cells (type 1/2/3/7): one entry per contiguous run of profile
       columns with ``height <= 32``; points are ``(col*32+k, row*32+h)``,
     - type 4 cells: two vertical 32px segments (left/right cell edge),
     - type 5/6 cells: one horizontal 31px segment at ``row*32 + 1``;
   * entries of the same type are merged (union-find) when any pair of their
     endpoints is within ``sqrt(2.251)`` units;
   * each group's points are sorted (``(y, x)`` for type 4, ``(x, y)``
     otherwise), consecutive points closer than ``0.001`` are dropped and the
     polyline is split whenever the gap is ``>= 35`` units; every piece with at
     least two points becomes a platform (``x1``/``x2`` = first/last column,
     ``map[col] = row`` for every point, ``points`` = the polyline);
   * a ``(col, row) -> platform id`` table is built from those maps.

2. **Graph construction** (``PathFinder::BuildPlatformGraph``):
   * direct ``Walk`` edges to the platform at ``(x1-1, row)`` / ``(x2+1, row)``
     (with ``row-1``/``row+1`` fallback), cost 0.05;
   * physics simulation (``SimulateMove`` / ``SimulateDoubleJump``) with the
     exact action table (``Fall_L/R``, ``WalkDown_L/R``, ``JumpN_U/L/R``,
     ``JumpH_U/L/R`` + double-jump variants ``DJ_*``) and ``DownJump`` /
     ``DownJump_L/R`` drop-through edges for type-1 platforms;
   * results are aggregated per destination platform exactly like
     ``PathFinder::AggregateResults`` (sorted by take-off column, split into
     runs when the take-off column jumps by more than 2, min-cost trajectory
     per run, landing X range kept for the A* landing heuristic).

3. **Path search** (``PathFinder::FindPath``):
   * A* on platform edges with the original heuristic, walk polyline cost
     (``GetWalkCost``), direction-change penalties, the downward-path cost
     adjustments, a per-node expansion cap of 20 and up to 3 candidate paths
     sorted by total cost.

Legacy helpers (``platform_at``, ``floor_at`` ...) are kept for the bot
controllers and are implemented on top of the original platform data.
"""
from __future__ import annotations

import bisect
import heapq
import itertools
import math
from dataclasses import dataclass, field
from typing import Any, Optional

CELL_SIZE = 32.0
PROFILE_LEN = 32
INV_CELL = 1.0 / CELL_SIZE

# --- Physics simulation constants (GhostCore PathFinder::SimulateMove) -----
SIM_DT = 0.05
GRAVITY_PER_TICK = 120.0          # 2400 units/s^2 at dt 0.05
WALK_SPEED = 360.0                # base horizontal speed (355 legacy option)
FALL_SPEED = 288.0                # 0.8 * WALK_SPEED (Fall_L / Fall_R)
NORMAL_JUMP_VY = -800.0
HIGH_JUMP_VY = -1440.0
MAX_SIM_TIME = 2.0
MAX_DOUBLE_TIME = 3.0
JUMP_APEX_TIME_DIV = 2400.0
SUBSTEP_UNIT = 0.125              # up to 8 collision samples per world unit

# --- MapData builder constants (exe RVA 0x10A160) -------------------------
MERGE_DIST2 = 2.251               # endpoint merge threshold, squared
SPLIT_DIST = 35.0                 # polyline split gap
DEDUP_DIST = 0.001                # duplicate point threshold

# --- FindPath constants ---------------------------------------------------
MAX_NODE_VISITS = 20              # same platform may be expanded 20 times
MAX_PATH_CANDIDATES = 3
NEAR_DIST = 64.0                  # |sx-tx|<64 and |sy-ty|<64 -> trivial path
WALK_COST_SCALE = 0.005
HEURISTIC_DX_SCALE = 0.005
HEURISTIC_FALL_SCALE = 0.001
HEURISTIC_RISE_SCALE = 0.0075     # 1.5 * 0.005
PENALTY_SCALE = 0.005 * 0.6
DESC_UP_JUMP_BASE = 8.0
DESC_UP_JUMP_PER_UNIT = 0.008
DESC_UP_JUMP_FAR = 12.0
DESC_DROP_DISCOUNT = 0.05
DESC_DROP_MARGIN = 8.0
DESC_DESCENT_MARGIN = 16.0

# Legacy / presentation constants kept for other modules & tests.
JUMP_UP_SINGLE = 75.0
JUMP_UP_DOUBLE = 135.0
JUMP_UP_HIGH = 300.0
JUMP_DX_SINGLE = 150.0
JUMP_DX_DOUBLE = 220.0
JUMP_DX_HIGH = 300.0
MAX_FALL = 560.0
ROPE_X_TOL = 48.0
ROPE_Y_TOL = 48.0

ACTION_COST = {
    "jump": 0.7,
    "double_jump": 1.95,
    "high_jump": 1.6,
    "drop_down": 0.1,
    "fall_left": 0.3,
    "fall_right": 0.3,
    "walk": 0.05,
    "rope_up": 6.0,
    "rope_down": 1.5,
}


@dataclass(frozen=True)
class ActionProfile:
    """One row of the original PathFinder action table."""

    name: str
    vx: float            # direction multiplier (x WALK_SPEED)
    vy: float            # initial vertical velocity (px/s)
    cost: float          # base edge cost
    vertical_only: bool  # JumpN_U / JumpH_U: skipped in the fall column pass


# Order matters: AggregateResults emits edges in this table order.
ACTION_TABLE: tuple[ActionProfile, ...] = (
    ActionProfile("Fall_L", -0.8, 0.0, 0.3, False),
    ActionProfile("Fall_R", 0.8, 0.0, 0.3, False),
    ActionProfile("WalkDown_L", -1.0, 0.0, 0.1, False),
    ActionProfile("WalkDown_R", 1.0, 0.0, 0.1, False),
    ActionProfile("JumpN_U", 0.0, NORMAL_JUMP_VY, 0.8, True),
    ActionProfile("JumpH_U", 0.0, HIGH_JUMP_VY, 2.7, True),
    ActionProfile("JumpN_L", -1.0, NORMAL_JUMP_VY, 0.7, False),
    ActionProfile("JumpN_R", 1.0, NORMAL_JUMP_VY, 0.7, False),
    ActionProfile("JumpH_L", -1.0, HIGH_JUMP_VY, 2.6, False),
    ActionProfile("JumpH_R", 1.0, HIGH_JUMP_VY, 2.6, False),
)

DOWN_JUMP_COST = 0.1
DOWN_JUMP_LR_COST = 0.2
DOWN_JUMP_LR_WEIGHT = 0.2
WALK_EDGE_COST = 0.05
DOUBLE_JUMP_BASE_COST = 1.3


def _legacy_action(raw: str) -> str:
    """Map an original PlatformEdge action name to the bot's action vocabulary."""
    if raw == "Walk":
        return "walk"
    if raw.startswith("DJ_"):
        return "double_jump"
    if raw.startswith("JumpN"):
        return "jump"
    if raw.startswith("JumpH"):
        return "high_jump"
    if raw.startswith("Fall_L") or raw.startswith("WalkDown_L"):
        return "fall_left"
    if raw.startswith("Fall_R") or raw.startswith("WalkDown_R"):
        return "fall_right"
    if raw.startswith("DownJump"):
        return "drop_down"
    return raw.lower()


def _raw_drift(raw: str) -> int:
    if raw.endswith("_L"):
        return -1
    if raw.endswith("_R"):
        return 1
    return 0


@dataclass
class NavPlatform:
    """One original PlatformNode (80-byte struct in GhostCore)."""

    id: int
    col_x1: int
    col_x2: int
    type: int = 1
    cell_rows: dict[int, int] = field(default_factory=dict)
    points: list[tuple[float, float]] = field(default_factory=list)
    edges: list["NavStep"] = field(default_factory=list)
    y: float = 0.0

    @property
    def x1(self) -> float:
        """Left pixel edge of the platform (column x1 * 32)."""
        return self.col_x1 * CELL_SIZE

    @property
    def x2(self) -> float:
        """Right pixel edge of the platform ((column x2 + 1) * 32)."""
        return (self.col_x2 + 1) * CELL_SIZE

    @property
    def center_x(self) -> float:
        return (self.x1 + self.x2) * 0.5

    def contains_x(self, x: float, margin: float = 0.0) -> bool:
        return self.x1 - margin <= x <= self.x2 + margin

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x1": self.x1, "x2": self.x2, "y": self.y,
                "type": self.type}


@dataclass
class NavStep:
    """One original PlatformEdge (88-byte struct) plus resolved helpers."""

    dst: int
    action: str                    # legacy vocabulary (jump, fall_left, walk...)
    raw_action: str                # original action string (JumpN_L, DJ_...)
    cost: float = 0.0
    takeoff_col: int = -1          # edge +0x2c
    land_col: int = -1             # edge +0x30
    x_min: float = 0.0             # edge +0x34 (chosen landing X after FindPath)
    x_max: float = 0.0             # edge +0x38
    waypoints: list[tuple[float, float]] = field(default_factory=list)
    src: int = -1
    land_x: float = 0.0
    land_y: float = 0.0
    gap: float = 0.0
    rope_x: float = 0.0
    drift: int = 0

    @property
    def takeoff_x(self) -> float:
        return self.takeoff_col * CELL_SIZE + CELL_SIZE * 0.5

    def clone(self) -> "NavStep":
        return NavStep(
            dst=self.dst, action=self.action, raw_action=self.raw_action,
            cost=self.cost, takeoff_col=self.takeoff_col, land_col=self.land_col,
            x_min=self.x_min, x_max=self.x_max, waypoints=self.waypoints,
            src=self.src, land_x=self.land_x, land_y=self.land_y,
            gap=self.gap, rope_x=self.rope_x, drift=self.drift)

    def as_dict(self) -> dict[str, Any]:
        return {
            "src": self.src, "dst": self.dst, "action": self.action,
            "raw_action": self.raw_action,
            "takeoff_x": round(self.takeoff_x, 1),
            "land_x": round(self.land_x, 1),
            "gap": round(self.gap, 1), "rope_x": round(self.rope_x, 1),
        }


@dataclass
class SimResult:
    """Original SimResult (80 bytes): trajectory simulation result."""

    platform: int = -1
    col: int = -1
    from_col: int = -1
    action: str = ""
    cost: float = 0.0
    points: list[tuple[float, float]] = field(default_factory=list)
    y: float = 0.0


@dataclass
class _Rope:
    x: float
    y_top: float
    y_bottom: float


class PlatformNavigator:
    """Graph of GoC platforms + simulated jump/fall/drop transitions."""

    def __init__(self, decoded_map, build_edges: bool = True,
                 double_jump: bool = True) -> None:
        self.key = getattr(decoded_map, "key", "") or ""
        self.width = int(getattr(decoded_map, "width", 0) or 0)
        self.height = int(getattr(decoded_map, "height", 0) or 0)
        self._map = decoded_map
        self.double_jump = bool(double_jump)
        self.platforms: list[NavPlatform] = []
        self._cell_map: dict[tuple[int, int], int] = {}
        self._attrs = bytearray()
        self._heights = bytearray()
        self._prepare_heightfield()
        self._build_platforms()
        self.ropes = self._extract_ropes(decoded_map)
        self.edges: dict[int, list[NavStep]] = {p.id: p.edges for p in self.platforms}
        self.paths: list[tuple[float, list[NavStep]]] = []
        self._pathfinder_ready = False
        self._pf_cache: dict[str, Any] = {}
        if build_edges:
            self.build_platform_graph()

    # ------------------------------------------------------------------
    # Heightfield / raw attributes (GetRawAttr / GetHeightAt)
    # ------------------------------------------------------------------
    def _prepare_heightfield(self) -> None:
        w, h = self.width, self.height
        if w <= 0 or h <= 0:
            self._attrs = bytearray()
            self._heights = bytearray()
            return
        cells = w * h
        attrs = bytearray(cells)
        heights = bytearray(cells * PROFILE_LEN)
        layer_types = list(getattr(self._map, "layer_types", []) or [])
        layer_profiles = list(getattr(self._map, "layer_profiles", []) or [])
        while len(layer_types) < 2:
            layer_types.append(bytes(cells))
        while len(layer_profiles) < 2:
            layer_profiles.append(bytes(cells * PROFILE_LEN))
        t0s, t1s = layer_types[0], layer_types[1]
        p0s, p1s = layer_profiles[0], layer_profiles[1]
        for idx in range(cells):
            t0 = t0s[idx] if idx < len(t0s) else 0
            t1 = t1s[idx] if idx < len(t1s) else 0
            if t0 == 4 or t1 == 4:
                attr = 4
            elif 5 <= t0 <= 6:
                attr = t0
            elif 5 <= t1 <= 6:
                attr = t1
            elif t0 == 2 or t1 == 2:
                attr = 2
            elif t0 == 1 or t1 == 1:
                attr = 1
            else:
                attr = 0
            attrs[idx] = attr
            if t0 == attr:
                src = p0s
            elif t1 == attr:
                src = p1s
            else:
                src = p0s
            base = idx * PROFILE_LEN
            if base + PROFILE_LEN <= len(src):
                heights[base:base + PROFILE_LEN] = src[base:base + PROFILE_LEN]
        self._attrs = attrs
        self._heights = heights

    def get_raw_attr(self, col: int, row: int) -> int:
        """Raw cell attribute (GhostCore MapData raw-attr rule)."""
        if col < 0 or col >= self.width or row < 0 or row >= self.height:
            return 0
        attrs = self._attrs
        if not attrs:
            return 0
        return attrs[col * self.height + row]

    def get_height_at(self, col: int, row: int, xoff: int) -> int:
        """Surface height byte inside cell (col,row) at profile column xoff."""
        if col < 0 or col >= self.width or row < 0 or row >= self.height:
            return 0xFF
        if xoff < 0:
            xoff = 0
        elif xoff > 31:
            xoff = 31
        heights = self._heights
        if not heights:
            return 0xFF
        return heights[(col * self.height + row) * PROFILE_LEN + xoff]

    # ------------------------------------------------------------------
    # Platform extraction (go_client.exe MapData builder)
    # ------------------------------------------------------------------
    def _extract_entries(self) -> list[tuple[int, list[tuple[float, float]]]]:
        w, h = self.width, self.height
        layer_types = list(getattr(self._map, "layer_types", []) or [])
        layer_profiles = list(getattr(self._map, "layer_profiles", []) or [])
        while len(layer_types) < 2:
            layer_types.append(bytes(w * h))
        while len(layer_profiles) < 2:
            layer_profiles.append(bytes(w * h * PROFILE_LEN))
        entries: list[tuple[int, list[tuple[float, float]]]] = []
        for layer in range(2):
            types = layer_types[layer]
            profs = layer_profiles[layer]
            if len(types) < w * h:
                continue
            for col in range(w):
                base_col = col * h
                px0 = col * CELL_SIZE
                for row in range(h):
                    idx = base_col + row
                    t = types[idx]
                    if t == 0 or t == 0xFF:
                        continue
                    py0 = row * CELL_SIZE
                    if t == 4:
                        entries.append((4, [(px0, py0),
                                            (px0, py0 + CELL_SIZE)]))
                        entries.append((4, [(px0 + CELL_SIZE, py0),
                                            (px0 + CELL_SIZE, py0 + CELL_SIZE)]))
                    elif t == 5 or t == 6:
                        entries.append((t, [(px0, py0 + 1.0),
                                            (px0 + CELL_SIZE - 1.0, py0 + 1.0)]))
                    else:
                        pbase = idx * PROFILE_LEN
                        run: list[tuple[float, float]] = []
                        for k in range(PROFILE_LEN):
                            hv = profs[pbase + k]
                            if hv <= 32:
                                run.append((px0 + k, py0 + hv))
                            elif run:
                                entries.append((t, run))
                                run = []
                        if run:
                            entries.append((t, run))
        return entries

    @staticmethod
    def _group_entries(entries: list[tuple[int, list[tuple[float, float]]]]) -> list[list[int]]:
        """Union-find merge (same type, endpoint distance^2 <= 2.251).

        Returns member index lists ordered by root index ascending, members in
        ascending entry index (identical to the original O(n^2) scan but with
        a spatial hash so large maps stay fast).
        """
        n = len(entries)
        parent = list(range(n))

        def find(x: int) -> int:
            r = x
            while parent[r] != r:
                r = parent[r]
            while parent[x] != r:
                parent[x], x = r, parent[x]
            return r

        if n == 0:
            return []
        # Spatial hash: bucket -> list of (entry_idx, endpoint_x, endpoint_y, type)
        bucket_size = 2.0
        inv_bucket = 1.0 / bucket_size
        grid: dict[tuple[int, int], list[tuple[int, float, float, int]]] = {}
        for idx, (t, pts) in enumerate(entries):
            for (px, py) in (pts[0], pts[-1]):
                key = (int(math.floor(px * inv_bucket)), int(math.floor(py * inv_bucket)))
                grid.setdefault(key, []).append((idx, px, py, t))
        for i in range(n):
            t, pts = entries[i]
            fi, li = pts[0], pts[-1]
            cands: set[int] = set()
            for (ex, ey) in (fi, li):
                bx = int(math.floor(ex * inv_bucket))
                by = int(math.floor(ey * inv_bucket))
                for dx in (-1, 0, 1):
                    for dy in (-1, 0, 1):
                        cell = grid.get((bx + dx, by + dy))
                        if not cell:
                            continue
                        for (j, jx, jy, jt) in cell:
                            if j <= i or jt != t:
                                continue
                            ddx = jx - ex
                            ddy = jy - ey
                            if ddx * ddx + ddy * ddy <= MERGE_DIST2:
                                cands.add(j)
            for j in sorted(cands):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
        groups: dict[int, list[int]] = {}
        for k in range(n):
            groups.setdefault(find(k), []).append(k)
        return [groups[r] for r in sorted(groups)]

    def _build_platforms(self) -> None:
        w, h = self.width, self.height
        if w <= 0 or h <= 0:
            # Fallback for mocks that only provide platform metadata.
            for p in getattr(self._map, "platforms", []) or []:
                if float(p.x2) - float(p.x1) < 12.0:
                    continue
                pid = len(self.platforms)
                self.platforms.append(NavPlatform(
                    id=pid, col_x1=int(float(p.x1) // CELL_SIZE),
                    col_x2=max(int(float(p.x1) // CELL_SIZE),
                               int(float(p.x2) // CELL_SIZE) - 1),
                    type=1, y=float(p.y),
                    points=[(float(p.x1), float(p.y)), (float(p.x2), float(p.y))]))
            return
        entries = self._extract_entries()
        platforms: list[NavPlatform] = []
        for members in self._group_entries(entries):
            gtype = entries[members[0]][0]
            pts: list[tuple[float, float]] = []
            for m in members:
                pts.extend(entries[m][1])
            if gtype == 4:
                pts.sort(key=lambda p: (p[1], p[0]))
            else:
                pts.sort(key=lambda p: (p[0], p[1]))
            filtered: list[tuple[float, float]] = []

            def flush() -> None:
                nonlocal filtered
                if len(filtered) >= 2:
                    x1 = int(filtered[0][0] * INV_CELL)
                    x2 = int(filtered[-1][0] * INV_CELL)
                    cell_rows: dict[int, int] = {}
                    for (px, py) in filtered:
                        cell_rows[int(px * INV_CELL)] = int(py * INV_CELL)
                    platforms.append(NavPlatform(
                        id=len(platforms), col_x1=x1, col_x2=x2, type=gtype,
                        cell_rows=cell_rows, points=list(filtered)))
                filtered = []

            for p in pts:
                if filtered:
                    lx, ly = filtered[-1]
                    d = math.hypot(p[0] - lx, p[1] - ly)
                    if d <= DEDUP_DIST:
                        continue
                    if d < SPLIT_DIST:
                        filtered.append(p)
                        continue
                    flush()
                filtered.append(p)
            if len(filtered) >= 2:
                flush()
        self.platforms = platforms
        self._cell_map = {}
        for p in self.platforms:
            for col, row in p.cell_rows.items():
                self._cell_map[(col, row)] = p.id
        # cached surface y (GetPlatformY) used by heuristics / legacy helpers
        self._py: list[float] = []
        self._cx: list[float] = []
        self._walk_pref: list[Optional[tuple[list[float], list[float]]]] = []
        for p in self.platforms:
            p.y = self.get_platform_y(p.id)
            self._py.append(p.y)
            self._cx.append((p.col_x1 + p.col_x2) * 16.0)
            self._walk_pref.append(self._build_walk_prefix(p.points))

    # ------------------------------------------------------------------
    # Original getters
    # ------------------------------------------------------------------
    def get_platform_at(self, col: int, row: int) -> int:
        return self._cell_map.get((col, row), -1)

    def get_platform_y(self, pid: int) -> float:
        """Platform surface height at the platform's centre column."""
        if pid < 0 or pid >= len(self.platforms):
            return 0.0
        p = self.platforms[pid]
        if not p.cell_rows:
            return 0.0
        mid = int((p.col_x1 + p.col_x2) / 2)
        keys = sorted(p.cell_rows)
        pos = bisect.bisect_left(keys, mid)
        if pos < len(keys) and keys[pos] == mid:
            row = p.cell_rows[keys[pos]]
        else:
            row = p.cell_rows[keys[0]]
        hv = self.get_height_at(mid, row, 16)
        h = 16.0 if hv == 0xFF else float(hv)
        return row * CELL_SIZE + h

    def heuristic(self, a: int, b: int) -> float:
        """PathFinder::Heuristic: horizontal gap + weighted vertical gap."""
        if a == b:
            return 0.0
        if not (0 <= a < len(self.platforms) and 0 <= b < len(self.platforms)):
            return 0.0
        dy = self._py[a] - self._py[b]
        dx = abs(self._cx[b] - self._cx[a]) * HEURISTIC_DX_SCALE
        if dy > 0:
            return dx + dy * HEURISTIC_FALL_SCALE
        return dx + (-dy) * HEURISTIC_RISE_SCALE

    @staticmethod
    def _build_walk_prefix(pts: list[tuple[float, float]]) -> Optional[tuple[list[float], list[float]]]:
        """Prefix arc-length table for O(log n) GetWalkCost (x-monotonic only)."""
        if len(pts) < 2:
            return None
        xs = [p[0] for p in pts]
        for i in range(len(xs) - 1):
            if xs[i] > xs[i + 1]:
                return None
        pref = [0.0] * len(pts)
        acc = 0.0
        for i in range(len(pts) - 1):
            dx = pts[i + 1][0] - pts[i][0]
            dy = pts[i + 1][1] - pts[i][1]
            if dx > 0.001:
                acc += math.sqrt(dx * dx + dy * dy)
            elif dx > 0.0:
                acc += dx
            pref[i + 1] = acc
        return xs, pref

    def _walk_cost_slow(self, pts: list[tuple[float, float]], lo: float, hi: float) -> float:
        total = 0.0
        for i in range(len(pts) - 1):
            x1, y1 = pts[i]
            x2, y2 = pts[i + 1]
            if lo > x2:
                continue
            if x1 > hi:
                break
            s = x1 if x1 > lo else lo
            e = x2 if x2 < hi else hi
            if e <= s:
                continue
            dx = x2 - x1
            dy = y2 - y1
            ov = e - s
            if dx > 0.001:
                total += math.sqrt(dx * dx + dy * dy) * ov / dx
            else:
                total += ov
        fx = pts[0][0]
        if fx > lo:
            total += fx - lo
        lx = pts[-1][0]
        if hi > lx:
            total += hi - lx
        return total * WALK_COST_SCALE

    def get_walk_cost(self, pid: int, a: float, b: float) -> float:
        """Arc length along the platform polyline between X=a and X=b."""
        if pid < 0 or pid >= len(self.platforms):
            return 0.0
        if abs(a - b) < 0.1:
            return 0.0
        if a > b:
            hi, lo = a, b
        else:
            hi, lo = b, a
        pts = self.platforms[pid].points
        if len(pts) < 2:
            return (hi - lo) * WALK_COST_SCALE
        cache = self._walk_pref[pid] if pid < len(self._walk_pref) else None
        if cache is None:
            return self._walk_cost_slow(pts, lo, hi)
        xs, pref = cache
        x0 = xs[0]
        xl = xs[-1]
        if lo >= xl:
            return (hi - xl) * WALK_COST_SCALE
        if hi <= x0:
            return (x0 - lo) * WALK_COST_SCALE

        def s_at(x: float) -> float:
            if x <= x0:
                return x - x0
            if x >= xl:
                return pref[-1] + (x - xl)
            i = bisect.bisect_right(xs, x) - 1
            if i < 0:
                return x - x0
            if i >= len(xs) - 1:
                return pref[-1] + (x - xl)
            dx = xs[i + 1] - xs[i]
            if dx <= 0.0:
                return pref[i]
            return pref[i] + (pref[i + 1] - pref[i]) * (x - xs[i]) / dx

        return (s_at(hi) - s_at(lo)) * WALK_COST_SCALE

    def find_closest_platform(self, x: float, y: float) -> int:
        best, best_d = -1, 1e6
        for p in self.platforms:
            d = 1e6
            for (px, py) in p.points:
                dx = px - x
                dy = py - y
                v = dx * dx + dy * dy
                if v < d:
                    d = v
            if best_d > d:
                best, best_d = p.id, d
        return best

    # ------------------------------------------------------------------
    # Physics simulation (SimulateMove / SimulateDoubleJump)
    # ------------------------------------------------------------------
    def simulate_move(self, col: int, row: int, vx: float, vy: float,
                      yoff: float, ignore_pid: int) -> SimResult:
        if self.width <= 0 or self.height <= 0:
            return SimResult()
        w, h = self.width, self.height
        x = col * CELL_SIZE + 16.0
        y = row * CELL_SIZE + yoff
        dx = vx * SIM_DT
        vyc = vy
        elapsed = 0.0
        points: list[tuple[float, float]] = [(x, y)]
        while True:
            vyc += GRAVITY_PER_TICK
            dy = vyc * SIM_DT
            steps = int(math.ceil(math.hypot(dx, dy) * SUBSTEP_UNIT))
            if steps < 1:
                steps = 1
            tx0, ty0 = x, y
            inv_steps = 1.0 / steps
            landed = None
            for i in range(1, steps + 1):
                frac = i * inv_steps
                nx = tx0 + dx * frac
                ny = ty0 + dy * frac
                c2 = int(nx * INV_CELL)
                r2 = int(ny * INV_CELL)
                if c2 < 0 or c2 >= w or r2 < 0 or r2 >= h:
                    return SimResult()
                attr = self.get_raw_attr(c2, r2)
                if 4 <= attr <= 6:
                    return SimResult()
                if attr == 2 and vyc < 0.0:
                    return SimResult()
                if vyc > 0.0:
                    pid = self._cell_map.get((c2, r2), -1)
                    if pid != -1 and pid != ignore_pid:
                        off = int(nx - c2 * CELL_SIZE)
                        if off < 0:
                            off = 0
                        elif off > 31:
                            off = 31
                        hh = self.get_height_at(c2, r2, off)
                        if hh != 0xFF:
                            sy = r2 * CELL_SIZE + hh
                            prev_ny = ty0 + dy * ((i - 1) * inv_steps)
                            if sy >= prev_ny and ny >= sy:
                                landed = (pid, c2, nx, sy)
                                break
            if landed is not None:
                pid, c2, lx, sy = landed
                points.append((lx, sy))
                return SimResult(platform=pid, col=c2, points=points, y=sy)
            x += dx
            y += dy
            points.append((x, y))
            if y > h * CELL_SIZE:
                return SimResult()
            elapsed += SIM_DT
            if elapsed >= MAX_SIM_TIME:
                return SimResult()

    def simulate_double_jump(self, col: int, row: int, vx: float,
                             vy0: float, vy_second: float, yoff: float) -> SimResult:
        # Note: the original second impulse fires at elapsed >= -vy0/2400.
        if self.width <= 0 or self.height <= 0:
            return SimResult()
        w, h = self.width, self.height
        x = col * CELL_SIZE + 16.0
        y = row * CELL_SIZE + yoff
        dx = vx * SIM_DT
        vyc = vy0
        threshold = (-vy0) / JUMP_APEX_TIME_DIV
        switched = False
        elapsed = 0.0
        points: list[tuple[float, float]] = [(x, y)]
        while True:
            if not switched and elapsed >= threshold:
                vyc = vy_second
                switched = True
            vyc += GRAVITY_PER_TICK
            dy = vyc * SIM_DT
            steps = int(math.ceil(math.hypot(dx, dy) * SUBSTEP_UNIT))
            if steps < 1:
                steps = 1
            tx0, ty0 = x, y
            inv_steps = 1.0 / steps
            landed = None
            for i in range(1, steps + 1):
                frac = i * inv_steps
                nx = tx0 + dx * frac
                ny = ty0 + dy * frac
                c2 = int(nx * INV_CELL)
                r2 = int(ny * INV_CELL)
                if c2 < 0 or c2 >= w or r2 < 0 or r2 >= h:
                    return SimResult()
                attr = self.get_raw_attr(c2, r2)
                if 4 <= attr <= 6:
                    return SimResult()
                if attr == 2 and vyc < 0.0:
                    return SimResult()
                if vyc > 0.0:
                    pid = self._cell_map.get((c2, r2), -1)
                    if pid != -1:
                        off = int(nx - c2 * CELL_SIZE)
                        if off < 0:
                            off = 0
                        elif off > 31:
                            off = 31
                        hh = self.get_height_at(c2, r2, off)
                        if hh != 0xFF:
                            sy = r2 * CELL_SIZE + hh
                            prev_ny = ty0 + dy * ((i - 1) * inv_steps)
                            if sy >= prev_ny and ny >= sy:
                                landed = (pid, c2, nx, sy)
                                break
            if landed is not None:
                pid, c2, lx, sy = landed
                points.append((lx, sy))
                return SimResult(platform=pid, col=c2, points=points, y=sy)
            x += dx
            y += dy
            points.append((x, y))
            if y > h * CELL_SIZE:
                return SimResult()
            elapsed += SIM_DT
            if elapsed >= MAX_DOUBLE_TIME:
                return SimResult()

    # ------------------------------------------------------------------
    # Graph construction
    # ------------------------------------------------------------------
    def _walk_waypoints(self, c1: int, r1: int, c2: int, r2: int) -> list[tuple[float, float]]:
        def pt(c: int, r: int) -> tuple[float, float]:
            hv = self.get_height_at(c, r, 16)
            h = 16.0 if hv == 0xFF else float(hv)
            return (c * CELL_SIZE + 16.0, r * CELL_SIZE + h - 3.0)
        return [pt(c1, r1), pt(c2, r2)]

    @staticmethod
    def _new_edge(dst: int, raw_action: str, cost: float, takeoff_col: int,
                  land_col: int, land_x: float, points: list[tuple[float, float]]) -> NavStep:
        return NavStep(
            dst=dst, action=_legacy_action(raw_action), raw_action=raw_action,
            cost=cost, takeoff_col=takeoff_col, land_col=land_col,
            x_min=land_x, x_max=land_x, waypoints=list(points),
            land_x=land_x, drift=0)

    def _add_walk_edge(self, p: NavPlatform, col: int, row: int, ncol: int,
                       nrow: int, npid: int) -> None:
        land_x = ncol * CELL_SIZE + 16.0
        e = self._new_edge(npid, "Walk", WALK_EDGE_COST, col, ncol, land_x,
                           self._walk_waypoints(col, row, ncol, nrow))
        e.src = p.id
        p.edges.append(e)

    def aggregate_results(self, results: list[SimResult], platform: NavPlatform,
                          action: str, weight: float) -> None:
        """PathFinder::AggregateResults (per-destination edge creation)."""
        if not results:
            return
        groups: dict[int, list[SimResult]] = {}
        for r in results:
            groups.setdefault(r.platform, []).append(r)
        for dst in sorted(groups):
            g = groups[dst]
            g.sort(key=lambda r: r.from_col)

            def start_edge(r: SimResult) -> NavStep:
                lx = r.col * CELL_SIZE + 16.0
                return NavStep(
                    dst=dst, action=_legacy_action(action), raw_action=action,
                    cost=r.cost if r.cost > 0 else weight,
                    takeoff_col=r.from_col, land_col=r.col,
                    x_min=lx, x_max=lx, waypoints=list(r.points),
                    src=platform.id, land_x=lx, drift=_raw_drift(action))

            r0 = g[0]
            edge = start_edge(r0)
            prev_from = r0.from_col
            for r in g[1:]:
                if r.from_col > prev_from + 2:
                    platform.edges.append(edge)
                    edge = start_edge(r)
                else:
                    cx = r.col * CELL_SIZE + 16.0
                    if cx < edge.x_min:
                        edge.x_min = cx
                    if cx > edge.x_max:
                        edge.x_max = cx
                    if r.cost < edge.cost:
                        edge.cost = r.cost
                        edge.waypoints = list(r.points)
                prev_from = r.from_col
            platform.edges.append(edge)

    def build_platform_graph(self) -> None:
        """PathFinder::BuildPlatformGraph."""
        speed = WALK_SPEED
        if len(self._py) != len(self.platforms):
            self._py = [0.0] * len(self.platforms)
            self._cx = [0.0] * len(self.platforms)
        for p in self.platforms:
            p.edges.clear()
            p.y = self.get_platform_y(p.id)
            self._py[p.id] = p.y
            self._cx[p.id] = (p.col_x1 + p.col_x2) * 16.0
        for p in self.platforms:
            pid = p.id
            pm = p.cell_rows
            x1, x2 = p.col_x1, p.col_x2
            # ---- direct Walk edges to the adjacent columns ---------------
            row = pm.get(x1)
            if row is not None and x1 - 1 >= 0:
                npid = -1
                nrow = row
                for rr in (row, row - 1, row + 1):
                    q = self._cell_map.get((x1 - 1, rr))
                    if q is not None:
                        npid, nrow = q, rr
                        break
                if npid != -1 and npid != pid:
                    self._add_walk_edge(p, x1, row, x1 - 1, nrow, npid)
            row = pm.get(x2)
            if row is not None:
                npid = -1
                nrow = row
                for rr in (row, row - 1, row + 1):
                    q = self._cell_map.get((x2 + 1, rr))
                    if q is not None:
                        npid, nrow = q, rr
                        break
                if npid != -1 and npid != pid:
                    self._add_walk_edge(p, x2, row, x2 + 1, nrow, npid)

            def drop_penalty(cur_row: int, res: SimResult) -> float:
                lr = self.platforms[res.platform].cell_rows.get(res.col)
                if lr is not None and lr < cur_row:
                    return (cur_row - lr) * 0.3
                return 0.0

            # ---- column pass: Fall_L/R, WalkDown_L/R ---------------------
            col_results: list[SimResult] = []
            for col in sorted(pm.keys()):
                row = pm[col]
                hv = self.get_height_at(col, row, 16)
                yoff = (hv - 1.0) if hv != 0xFF else -2.0
                for prof in ACTION_TABLE:
                    name = prof.name
                    if prof.vertical_only:
                        continue
                    if "_L" in name and col != x1:
                        continue
                    if "_R" in name and col != x2:
                        continue
                    if "Fall" not in name and "WalkDown" not in name:
                        continue
                    res = self.simulate_move(col, row, speed * prof.vx, prof.vy,
                                             yoff, pid)
                    if res.platform == -1 or res.platform == pid:
                        continue
                    res.action = name
                    res.from_col = col
                    res.cost = prof.cost + drop_penalty(row, res)
                    col_results.append(res)
            for prof in ACTION_TABLE:
                if prof.vertical_only:
                    continue
                if "Fall" not in prof.name and "WalkDown" not in prof.name:
                    continue
                self.aggregate_results(
                    [r for r in col_results if r.action == prof.name],
                    p, prof.name, prof.cost)

            # ---- column pass: jumps + double jumps -----------------------
            jump_results: list[SimResult] = []
            jump_profiles = [pr for pr in ACTION_TABLE if "Jump" in pr.name]
            for col in range(x1, x2 + 1):
                row = pm.get(col)
                if row is None:
                    continue
                hv = self.get_height_at(col, row, 16)
                yoff = (hv - CELL_SIZE - 1.0) if hv != 0xFF else -2.0
                for prof in jump_profiles:
                    if prof.vx > 0 and col == x2:
                        continue
                    if prof.vx <= 0 and col == x1:
                        continue
                    res = self.simulate_move(col, row, speed * prof.vx, prof.vy,
                                             yoff, -1)
                    single_ok = res.platform != -1 and res.platform != pid
                    if single_ok:
                        res.action = prof.name
                        res.from_col = col
                        res.cost = prof.cost + drop_penalty(row, res)
                        jump_results.append(res)
                    if self.double_jump:
                        vy2 = (NORMAL_JUMP_VY if prof.vy == NORMAL_JUMP_VY
                               else HIGH_JUMP_VY)
                        dres = self.simulate_double_jump(
                            col, row, speed * prof.vx, prof.vy, vy2, yoff)
                        if dres.platform == -1 or dres.platform == pid:
                            continue
                        if single_ok and dres.platform == res.platform:
                            continue
                        dres.action = "DJ_" + prof.name
                        dres.from_col = col
                        dres.cost = (DOUBLE_JUMP_BASE_COST + prof.cost * 0.5
                                     + drop_penalty(row, dres) * 0.5)
                        jump_results.append(dres)
            for prof in jump_profiles:
                self.aggregate_results(
                    [r for r in jump_results if r.action == prof.name],
                    p, prof.name, prof.cost)
                if self.double_jump:
                    self.aggregate_results(
                        [r for r in jump_results if r.action == "DJ_" + prof.name],
                        p, "DJ_" + prof.name,
                        DOUBLE_JUMP_BASE_COST + prof.cost * 0.5)

            # ---- DownJump drop-through (type 1 platforms only) -----------
            if p.type == 1:
                self._build_down_jump_edges(p, speed)

    def _build_down_jump_edges(self, p: NavPlatform, speed: float) -> None:
        pid = p.id
        pm = p.cell_rows
        x1, x2 = p.col_x1, p.col_x2
        # source surface y is taken from the platform's first column
        r_src = pm.get(x1)
        src_sy = 0.0
        if r_src is not None:
            h_src = self.get_height_at(x1, r_src, 16)
            src_sy = r_src * CELL_SIZE + (16.0 if h_src == 0xFF else float(h_src))
        results: list[SimResult] = []
        for col in range(x1, x2 + 1):
            row = pm.get(col)
            if row is None:
                continue
            hv = self.get_height_at(col, row, 16)
            yoff = (hv + 2.0) if hv != 0xFF else 12.0
            res = self.simulate_move(col, row, 0.0, 0.0, yoff, pid)
            if res.platform == -1 or res.platform == pid:
                continue
            dp = self.platforms[res.platform]
            r_dst = dp.cell_rows.get(res.col)
            if r_dst is None:
                continue
            h_dst = self.get_height_at(res.col, r_dst, 16)
            dst_sy = r_dst * CELL_SIZE + (16.0 if h_dst == 0xFF else float(h_dst))
            res.action = "DownJump"
            res.from_col = col
            res.cost = DOWN_JUMP_COST + abs(dst_sy - src_sy) * 0.001
            results.append(res)
        self.aggregate_results(results, p, "DownJump", DOWN_JUMP_COST)

        lr_results: list[SimResult] = []
        for col in range(x1, x2 + 1):
            row = pm.get(col)
            if row is None:
                continue
            hv = self.get_height_at(col, row, 16)
            yoff = (hv + 2.0) if hv != 0xFF else 12.0
            for dname, ddir in (("DownJump_L", -1.0), ("DownJump_R", 1.0)):
                res = self.simulate_move(col, row, speed * ddir, 0.0, yoff, pid)
                if res.platform == -1 or res.platform == pid:
                    continue
                res.action = dname
                res.from_col = col
                res.cost = DOWN_JUMP_LR_COST
                lr_results.append(res)
        self.aggregate_results([r for r in lr_results if r.action == "DownJump_L"],
                               p, "DownJump_L", DOWN_JUMP_LR_WEIGHT)
        self.aggregate_results([r for r in lr_results if r.action == "DownJump_R"],
                               p, "DownJump_R", DOWN_JUMP_LR_WEIGHT)

    # ------------------------------------------------------------------
    # Public control API (Init / Rebuild / SetDoubleJump)
    # ------------------------------------------------------------------
    def rebuild(self) -> None:
        if self._map is not None:
            self.build_platform_graph()

    def set_double_jump(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self.double_jump:
            return
        self.double_jump = enabled
        if self._map is not None:
            self.build_platform_graph()

    def double_jump_enabled(self) -> bool:
        return self.double_jump

    # ------------------------------------------------------------------
    # Path search (PathFinder::FindPath)
    # ------------------------------------------------------------------
    def _find_path_raw(self, sx: float, sy: float, tx: float, ty: float,
                       allow_jump: bool = True, allow_double_jump: bool = True,
                       avoid: Optional[set[tuple[int, int, str]]] = None) -> bool:
        """Original FindPath; results are stored in ``self.paths``."""
        self.paths = []
        if not self.platforms:
            return False
        if abs(sx - tx) < NEAR_DIST and abs(sy - ty) < NEAR_DIST:
            return True
        sc = int(sx * INV_CELL)
        sr = int(sy * INV_CELL)
        start = self.get_platform_at(sc, sr)
        if start == -1:
            start = self.get_platform_at(sc, sr + 1)
        if start == -1:
            start = self.get_platform_at(sc, sr - 1)
        gc = int(tx * INV_CELL)
        gr = int(ty * INV_CELL)
        goal = self.get_platform_at(gc, gr)
        if goal == -1:
            goal = self.get_platform_at(gc, gr + 1)
        if goal == -1:
            goal = self.get_platform_at(gc, gr - 1)
        if start == -1 or goal == -1:
            return False
        start_y = self._py[start]
        goal_y = self._py[goal]
        desc = goal_y > start_y + DESC_DESCENT_MARGIN
        goal_cx = self._cx[goal]
        py = self._py
        cx = self._cx
        platforms = self.platforms
        walk_cost = self.get_walk_cost

        def heur(a: int, b: int) -> float:
            if a == b:
                return 0.0
            dy = py[a] - py[b]
            dx = abs(cx[b] - cx[a]) * HEURISTIC_DX_SCALE
            if dy > 0:
                return dx + dy * HEURISTIC_FALL_SCALE
            return dx + (-dy) * HEURISTIC_RISE_SCALE

        h0 = heur(start, goal)
        counter = itertools.count(1)
        # node = (platform_id, x, g, path_tuple, parent_node, incoming_edge)
        root = (start, sx, 0.0, (start,), None, None)
        # heap entries: (f, seq, g, node)
        heap: list[tuple[float, int, float, Any]] = [(h0, 0, 0.0, root)]
        visits: dict[int, int] = {}
        while heap:
            _, _, _, cur = heapq.heappop(heap)
            cid = cur[0]
            if visits.get(cid, 0) >= MAX_NODE_VISITS:
                continue
            visits[cid] = visits.get(cid, 0) + 1
            cur_x = cur[1]
            cur_g = cur[2]
            if cid == goal:
                total = cur_g + walk_cost(cid, cur_x, tx)
                edges: list[NavStep] = []
                node = cur
                while node[4] is not None:
                    e = node[5].clone()
                    e.land_x = node[1]
                    e.x_min = node[1]
                    edges.append(e)
                    node = node[4]
                edges.reverse()
                self.paths.append((total, edges))
                if len(self.paths) >= MAX_PATH_CANDIDATES:
                    self.paths.sort(key=lambda t: t[0])
                    return True
                continue
            cur_path = cur[3]
            cy = py[cid]
            for e in platforms[cid].edges:
                dst = e.dst
                if dst in cur_path:
                    continue
                raw = e.raw_action
                if not allow_jump and raw.startswith(("Jump", "DJ_", "DownJump")):
                    continue
                if not allow_double_jump and raw.startswith("DJ_"):
                    continue
                if avoid and (cid, dst, e.action) in avoid:
                    continue
                takeoff_x = e.takeoff_col * CELL_SIZE + 16.0
                nx = e.x_min
                if e.x_max > nx:
                    cand = e.x_max if e.x_max <= goal_cx else goal_cx
                    if cand > nx:
                        nx = cand
                g = cur_g + walk_cost(cid, cur_x, takeoff_x) + e.cost
                if ((goal_cx > cur_x and takeoff_x > cur_x)
                        or (cur_x > goal_cx and cur_x > takeoff_x)):
                    pen = min(abs(goal_cx - cur_x),
                              abs(takeoff_x - cur_x)) * PENALTY_SCALE
                    g = max(cur_g, g - pen)
                if desc:
                    dy = py[dst]
                    if "Jump" in raw and "Down" not in raw and raw != "DownJump":
                        far_from_start = (start_y - DESC_DROP_MARGIN) > dy
                        if cy - DESC_DROP_MARGIN > dy:
                            g += (cy - dy) * DESC_UP_JUMP_PER_UNIT + DESC_UP_JUMP_BASE
                        elif far_from_start:
                            g += DESC_UP_JUMP_FAR
                    elif dy > cy + DESC_DROP_MARGIN:
                        g = max(0.0, g - DESC_DROP_DISCOUNT)
                nf = g + heur(dst, goal)
                heapq.heappush(heap, (nf, next(counter), g,
                                      (dst, nx, g, cur_path + (dst,), cur, e)))
        if self.paths:
            self.paths.sort(key=lambda t: t[0])
            return True
        return False

    def _finalize_steps(self, steps: list[NavStep]) -> list[NavStep]:
        """Fill execution helpers (land_y / gap / drift) on returned steps."""
        for e in steps:
            if e.raw_action == "Walk":
                sy = self.platform_y_at(e.dst, e.land_x)
                if sy is None and 0 <= e.dst < len(self.platforms):
                    sy = self.platforms[e.dst].y
                e.land_y = float(sy) if sy is not None else 0.0
            elif e.waypoints:
                e.land_y = float(e.waypoints[-1][1])
            else:
                sy = self.platform_y_at(e.dst, e.land_x)
                e.land_y = float(sy) if sy is not None else 0.0
            src_y = self.platform_y_at(e.src, e.takeoff_x)
            if src_y is None:
                src_y = self.platforms[e.src].y if 0 <= e.src < len(self.platforms) else 0.0
            e.gap = float(src_y) - e.land_y
            e.land_x = e.x_min
        return steps

    def find_path(self, sx: float, sy: float, tx: float, ty: float,
                  allow_jump: bool = True, allow_double_jump: bool = True,
                  avoid: Optional[set[tuple[int, int, str]]] = None
                  ) -> list[NavStep]:
        """A* over the platform graph; returns the cheapest path's steps.

        ``allow_jump`` / ``allow_double_jump`` / ``avoid`` are optional bot
        filters on top of the original search (the original PathFinder has no
        such parameters; double jump is a graph-build flag instead).
        """
        ok = self._find_path_raw(sx, sy, tx, ty,
                                 allow_jump=allow_jump,
                                 allow_double_jump=allow_double_jump,
                                 avoid=avoid)
        if not ok or not self.paths:
            return []
        cost, edges = self.paths[0]
        return self._finalize_steps(list(edges))

    def find_path_tile(self, sx: int, sy: int, tx: int, ty: int) -> bool:
        """PathFinder::FindPathTile (cell coordinates)."""
        return self._find_path_raw(
            sx * CELL_SIZE + 16.0, sy * CELL_SIZE + 16.0,
            tx * CELL_SIZE + 16.0, ty * CELL_SIZE + 16.0)

    def get_all_paths(self) -> list[tuple[float, list[NavStep]]]:
        return self.paths

    # ------------------------------------------------------------------
    # Legacy helpers used by controllers / UI (pixel geometry)
    # ------------------------------------------------------------------
    def platform_y_at(self, pid: int, x: float) -> Optional[float]:
        """Platform surface y at pixel X (interpolated along the polyline)."""
        if pid < 0 or pid >= len(self.platforms):
            return None
        p = self.platforms[pid]
        if p.type == 4:
            # type-4 rails are vertical rope/vine markers, not standable floor
            return None
        pts = p.points
        if not pts:
            return p.y
        if len(pts) < 2:
            return p.y
        x0 = pts[0][0]
        xl = pts[-1][0]
        if x <= x0:
            return pts[0][1]
        if x >= xl:
            return pts[-1][1]
        if x0 == xl:
            return p.y
        lo, hi = 0, len(pts) - 1
        # non-type-4 points are sorted by (x, y) -> x is non-decreasing
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if pts[mid][0] <= x:
                lo = mid
            else:
                hi = mid
        (ax, ay), (bx, by) = pts[lo], pts[hi]
        if bx == ax:
            return ay
        if x <= ax:
            return ay
        if x >= bx:
            return by
        return ay + (by - ay) * (x - ax) / (bx - ax)

    def platform_at(self, x: float, y: float, y_tol: float = 28.0,
                    x_margin: float = 10.0) -> int:
        """Return the platform whose surface at X is nearest to (x, y)."""
        best, best_d = -1, float("inf")
        for p in self.platforms:
            if p.type == 4:
                continue
            if not p.contains_x(x, x_margin):
                continue
            cx = min(max(x, p.x1), p.x2)
            sy = self.platform_y_at(p.id, cx)
            if sy is None:
                continue
            d = abs(sy - y)
            if d <= y_tol and d < best_d:
                best, best_d = p.id, d
        return best

    def nearest_platform(self, x: float, y: float) -> int:
        best, best_d = -1, float("inf")
        for p in self.platforms:
            if p.type == 4:
                continue
            dx = 0.0
            if x < p.x1:
                dx = p.x1 - x
            elif x > p.x2:
                dx = x - p.x2
            cx = min(max(x, p.x1), p.x2)
            sy = self.platform_y_at(p.id, cx)
            if sy is None:
                sy = p.y
            d = math.hypot(dx, (sy - y) * 0.5)
            if d < best_d:
                best, best_d = p.id, d
        return best

    def floor_at(self, x: float, y: float, y_tol: float = 34.0) -> int:
        pid = self.platform_at(x, y, y_tol=y_tol)
        if pid < 0:
            pid = self.nearest_platform(x, y)
        return pid

    def floor_label(self, floor_id: int) -> str:
        p = self.platforms[floor_id] if 0 <= floor_id < len(self.platforms) else None
        if p is None:
            return "?"
        return f"#{p.id} (y≈{p.y:.0f})"

    def floor_y(self, floor_id: int) -> Optional[float]:
        p = self.platforms[floor_id] if 0 <= floor_id < len(self.platforms) else None
        return p.y if p is not None else None

    def same_floor(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        f1 = self.floor_at(x1, y1)
        f2 = self.floor_at(x2, y2)
        return f1 >= 0 and f1 == f2

    def snapshot(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "platforms": len(self.platforms),
            "floors": len(self.platforms),
            "ropes": len(self.ropes),
            "edges": sum(len(v) for v in self.edges.values()),
            "double_jump": self.double_jump,
        }

    # ------------------------------------------------------------------
    # Rope metadata (kept for display / legacy callers)
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_ropes(decoded_map) -> list[_Rope]:
        """Find vertical runs of marker type 4 (climbable rope/vine cells)."""
        cells: set[tuple[int, int]] = set()
        for m in getattr(decoded_map, "markers", []) or []:
            if getattr(m, "type", 0) == 4 and getattr(m, "layer", 0) == 0:
                cells.add((int(m.col), int(m.row)))
        if not cells:
            for m in getattr(decoded_map, "markers", []) or []:
                if getattr(m, "type", 0) == 4:
                    cells.add((int(m.col), int(m.row)))
        by_col: dict[int, list[int]] = {}
        for col, row in cells:
            by_col.setdefault(col, []).append(row)
        ropes: list[_Rope] = []
        for col, rows in sorted(by_col.items()):
            rows.sort()
            start = prev = rows[0]
            for r in rows[1:] + [None]:
                if r is not None and r == prev + 1:
                    prev = r
                    continue
                if prev - start + 1 >= 2:
                    ropes.append(_Rope(x=col * CELL_SIZE + CELL_SIZE * 0.5,
                                       y_top=start * CELL_SIZE,
                                       y_bottom=(prev + 1) * CELL_SIZE))
                if r is not None:
                    start = prev = r
        return ropes
