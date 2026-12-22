"""Platform navigation graph built from decoded Ghost Online maps.

Ported from the latest GoC ``GhostCore.dll`` ``PathFinder``:

* terrain height is read from the map cell ``profile[32]`` byte array
  (per-pixel surface height inside each 32x32 cell, column-major cell index),
* every transition is discovered by **simulating the character physics** on that
  height field (no static geometric guesswork):
    - walking off an edge / walk down (gravity),
    - normal jump, double jump (second impulse at apex), high jump (Ctrl+Up),
    - drop down through a platform (Ctrl+Down),
  with the constants taken from the binary action profiles:
    * simulation dt 0.05s, gravity +120 velocity units per tick (2400 u/s²),
    * walk speed 360 u/s, fall speed 288 u/s,
    * normal jump vy = -800, high jump vy = -1440,
    * max simulation time 2.0s (3.0s for double jump),
* jumps start one tile above the terrain surface (height - 32 - 1) like the
  original simulator; falls start at the surface (height - 1); drop-down starts
  just below it (height + 2) and ignores the source platform,
* terrain cell attribute priority and marker blocking mirror ``GetRawAttr`` /
  ``GetHeightAt`` (type 4/5/6 markers abort a trajectory, type 2 blocks moving
  upward, type 1 is a one-way platform),
* ropes/vines (marker type 4 vertical runs) remain as explicit climb edges.
"""
from __future__ import annotations

import heapq
import math
from dataclasses import dataclass, field
from typing import Any, Optional

CELL_SIZE = 32.0
PROFILE_LEN = 32
INV_CELL = 1.0 / CELL_SIZE

# Physics constants (GhostCore.dll BuildPlatformGraph / SimulateMove / SimulateDoubleJump)
SIM_DT = 0.05
GRAVITY_PER_TICK = 120.0          # 2400 units/s^2
WALK_SPEED = 360.0
FALL_SPEED = 288.0                # profile vx 0.8 * 360
NORMAL_JUMP_VY = -800.0
HIGH_JUMP_VY = -1440.0
MAX_SIM_TIME = 2.0
MAX_DOUBLE_TIME = 3.0
JUMP_APEX_TIME_DIV = 2400.0
SUBSTEP_UNIT = 0.125              # up to 8 collision samples per world unit

# Legancy / presentation constants kept for other modules & tests.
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
    "rope_up": 6.0,
    "rope_down": 1.5,
}


@dataclass
class NavPlatform:
    id: int
    x1: float
    x2: float
    y: float
    row: int = -1
    layer: int = 0
    surface_x0: int = -1
    surface_ys: list[float] = field(default_factory=list)

    @property
    def center_x(self) -> float:
        return (self.x1 + self.x2) * 0.5

    def contains_x(self, x: float, margin: float = 0.0) -> bool:
        return self.x1 - margin <= x <= self.x2 + margin

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "x1": self.x1, "x2": self.x2, "y": self.y}


@dataclass
class NavStep:
    src: int
    dst: int
    action: str
    takeoff_x: float
    land_x: float
    gap: float = 0.0
    rope_x: float = 0.0
    cost: float = 0.0
    land_y: float = 0.0
    waypoints: list[tuple[float, float]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "src": self.src, "dst": self.dst, "action": self.action,
            "takeoff_x": round(self.takeoff_x, 1), "land_x": round(self.land_x, 1),
            "gap": round(self.gap, 1), "rope_x": round(self.rope_x, 1),
        }


@dataclass
class _Rope:
    x: float
    y_top: float
    y_bottom: float


@dataclass
class _SimResult:
    platform: int
    x: float
    y: float
    takeoff_x: float
    gap: float
    points: list[tuple[float, float]]


class PlatformNavigator:
    """Graph of map platforms and simulated jump/fall/drop transitions."""

    def __init__(self, decoded_map, build_edges: bool = True) -> None:
        self.key = getattr(decoded_map, "key", "") or ""
        self.width = int(getattr(decoded_map, "width", 0) or 0)
        self.height = int(getattr(decoded_map, "height", 0) or 0)
        self._map = decoded_map
        self.platforms: list[NavPlatform] = []
        self._pixel_platforms: list[list[tuple[float, int]]] = []
        self._prepare_heightfield()
        self._build_height_platforms()
        self._by_id = {p.id: p for p in self.platforms}
        self.ropes = self._extract_ropes(decoded_map)
        self.edges: dict[int, list[NavStep]] = {p.id: [] for p in self.platforms}
        if build_edges:
            self._build_edges()

    # -- height field ------------------------------------------------------
    def _prepare_heightfield(self) -> None:
        w, h = self.width, self.height
        self._cell_count = w * h
        self._attrs = bytearray(w * h)
        self._heights = bytearray(w * h * PROFILE_LEN)
        layer_types = list(getattr(self._map, "layer_types", []) or [])
        layer_profiles = list(getattr(self._map, "layer_profiles", []) or [])
        while len(layer_types) < 2:
            layer_types.append(bytes(w * h))
        while len(layer_profiles) < 2:
            layer_profiles.append(bytes(w * h * PROFILE_LEN))
        t0s, t1s = layer_types[0], layer_types[1]
        p0s, p1s = layer_profiles[0], layer_profiles[1]
        attrs = self._attrs
        heights = self._heights
        for idx in range(w * h):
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
            # GetHeightAt: layer whose type matches the winning attr supplies
            # the profile; otherwise layer 0.
            if t0 == attr:
                src = p0s
            elif t1 == attr:
                src = p1s
            else:
                src = p0s
            base = idx * PROFILE_LEN
            if base + PROFILE_LEN <= len(src):
                heights[base:base + PROFILE_LEN] = src[base:base + PROFILE_LEN]

    def _build_height_platforms(self) -> None:
        """Group continuous terrain contour pixels into walkable platforms.

        GoC terrain is a height field: a slope descends/ascends across cell
        rows, with each cell profile providing surface heights for 32 pixel
        columns.  Grouping only horizontal cells of the same row splits one
        continuous floor into many "floors" (causing same-ground monsters to
        be treated as another tier and skipped while running past them).
        Here adjacent pixel surfaces are connected while their height change
        stays small (real slopes change 0-1 px per column).
        """
        w, h = self.width, self.height
        total_w = w * 32
        if total_w <= 0 or h <= 0:
            # Fallback for mocks that only provide platform metadata.
            for p in getattr(self._map, "platforms", []) or []:
                if float(p.x2) - float(p.x1) < 12.0:
                    continue
                self.platforms.append(NavPlatform(
                    id=len(self.platforms), x1=float(p.x1), x2=float(p.x2),
                    y=float(p.y), row=int(getattr(p, "row", -1)),
                    layer=int(getattr(p, "layer", 0))))
            self._pixel_platforms = [[] for _ in range(max(0, total_w))]
            return
        byx: list[list[float]] = [[] for _ in range(total_w)]
        attrs = self._attrs
        heights = self._heights
        for col in range(w):
            base_x = col * 32
            for row in range(h):
                idx = col * h + row
                if attrs[idx] not in (1, 2):
                    continue
                base = idx * PROFILE_LEN
                yrow = row * CELL_SIZE
                for off in range(32):
                    hv = heights[base + off]
                    if hv != 255:
                        byx[base_x + off].append(yrow + hv)
        pixel_platforms: list[list[tuple[float, int]]] = [[] for _ in range(total_w)]
        platforms: list[NavPlatform] = []
        active: list[tuple[NavPlatform, float]] = []
        walk_step = 8.0
        for x in range(total_w):
            surfaces = sorted(byx[x])
            used_active: set[int] = set()
            next_active: list[tuple[NavPlatform, float]] = []
            for y in surfaces:
                best_i = -1
                best_d = walk_step + 1.0
                for i, (plat, last_y) in enumerate(active):
                    if i in used_active:
                        continue
                    d = abs(y - last_y)
                    if d <= walk_step and d < best_d:
                        best_d = d
                        best_i = i
                if best_i >= 0:
                    used_active.add(best_i)
                    plat, _last_y = active[best_i]
                    plat.surface_ys.append(y)
                    plat.x2 = float(x + 1)
                    plat.y = plat.surface_ys[len(plat.surface_ys) // 2]
                    pixel_platforms[x].append((y, plat.id))
                    next_active.append((plat, y))
                else:
                    plat = NavPlatform(
                        id=len(platforms), x1=float(x), x2=float(x + 1),
                        y=float(y), row=-1, layer=0,
                        surface_x0=x, surface_ys=[float(y)],
                    )
                    platforms.append(plat)
                    pixel_platforms[x].append((y, plat.id))
                    next_active.append((plat, y))
            active = next_active
        # drop degenerate single-pixel platforms
        keep_ids = {p.id for p in platforms if len(p.surface_ys) >= 2}
        if len(keep_ids) != len(platforms):
            remap: dict[int, int] = {}
            kept: list[NavPlatform] = []
            for p in platforms:
                if p.id in keep_ids:
                    remap[p.id] = len(kept)
                    p.id = len(kept)
                    kept.append(p)
            for entries in pixel_platforms:
                for i, (y, pid) in enumerate(entries):
                    if pid in remap:
                        entries[i] = (y, remap[pid])
                entries[:] = [e for e in entries if e[1] in remap]
            platforms = kept
        self.platforms = platforms
        self._pixel_platforms = pixel_platforms

    def _attr_at(self, col: int, row: int) -> int:
        if col < 0 or col >= self.width or row < 0 or row >= self.height:
            return 0
        return self._attrs[col * self.height + row]

    def _height_at(self, col: int, row: int, xoff: int) -> int:
        if col < 0 or col >= self.width or row < 0 or row >= self.height:
            return 255
        off = 0 if xoff < 0 else (31 if xoff > 31 else xoff)
        return self._heights[(col * self.height + row) * PROFILE_LEN + off]

    def _surface_y(self, p: NavPlatform, x: float) -> float | None:
        """Exact terrain surface height of platform *p* at world x."""
        if p.surface_ys:
            px = int(math.floor(x))
            idx = px - p.surface_x0
            if idx < 0:
                idx = 0
            elif idx >= len(p.surface_ys):
                idx = len(p.surface_ys) - 1
            return float(p.surface_ys[idx])
        return p.y

    def platform_y_at(self, pid: int, x: float) -> float | None:
        p = self._by_id.get(pid)
        if p is None:
            return None
        return self._surface_y(p, x)

    # -- public API --------------------------------------------------------
    def platform_at(self, x: float, y: float, y_tol: float = 28.0,
                    x_margin: float = 10.0) -> int:
        """Return the platform whose exact terrain surface is nearest to (x, y)."""
        best, best_d = -1, float("inf")
        for p in self.platforms:
            if not p.contains_x(x, x_margin):
                continue
            sy = self._surface_y(p, min(max(x, p.x1), p.x2))
            if sy is None:
                continue
            d = abs(sy - y)
            if d <= y_tol and d < best_d:
                best, best_d = p.id, d
        return best

    def nearest_platform(self, x: float, y: float) -> int:
        """Closest platform by horizontal distance then vertical distance."""
        best, best_d = -1, float("inf")
        for p in self.platforms:
            dx = 0.0
            if x < p.x1:
                dx = p.x1 - x
            elif x > p.x2:
                dx = x - p.x2
            sy = self._surface_y(p, min(max(x, p.x1), p.x2))
            if sy is None:
                sy = p.y
            d = math.hypot(dx, (sy - y) * 0.5)
            if d < best_d:
                best, best_d = p.id, d
        return best

    def floor_at(self, x: float, y: float, y_tol: float = 34.0) -> int:
        """Return the floor/platform id the point (x, y) belongs to."""
        pid = self.platform_at(x, y, y_tol=y_tol)
        if pid < 0:
            pid = self.nearest_platform(x, y)
        return pid

    def floor_label(self, floor_id: int) -> str:
        p = self._by_id.get(floor_id)
        if p is None:
            return "?"
        return f"#{p.id} (y≈{p.y:.0f})"

    def floor_y(self, floor_id: int) -> float | None:
        p = self._by_id.get(floor_id)
        return p.y if p is not None else None

    def same_floor(self, x1: float, y1: float, x2: float, y2: float) -> bool:
        f1 = self.floor_at(x1, y1)
        f2 = self.floor_at(x2, y2)
        return f1 >= 0 and f1 == f2

    def find_path(self, sx: float, sy: float, tx: float, ty: float,
                  allow_jump: bool = True, allow_double_jump: bool = True,
                  avoid: Optional[set[tuple[int, int, str]]] = None
                  ) -> list[NavStep]:
        if not self.platforms:
            return []
        start = self.platform_at(sx, sy)
        if start < 0:
            start = self.nearest_platform(sx, sy)
        goal = self.platform_at(tx, ty, y_tol=34.0)
        if goal < 0:
            goal = self.nearest_platform(tx, ty)
        if start < 0 or goal < 0 or start == goal:
            return []
        dist: dict[int, float] = {start: 0.0}
        prev: dict[int, tuple[int, NavStep]] = {}
        heap: list[tuple[float, float, int]] = [(0.0, 0.0, start)]
        closed: set[int] = set()
        expansions = 0
        while heap and expansions < 200:
            _, cost, cur = heapq.heappop(heap)
            if cur in closed:
                continue
            closed.add(cur)
            expansions += 1
            if cur == goal:
                out: list[NavStep] = []
                node = goal
                while node in prev:
                    pnode, step = prev[node]
                    out.append(step)
                    node = pnode
                out.reverse()
                return out
            src_p = self._by_id[cur]
            for step in self.edges.get(cur, []):
                if step.action in ("jump", "double_jump", "high_jump", "drop_down") and not allow_jump:
                    continue
                if step.action == "double_jump" and not allow_double_jump:
                    continue
                if avoid and (step.src, step.dst, step.action) in avoid:
                    continue
                if step.dst in closed:
                    continue
                dst_p = self._by_id[step.dst]
                base = step.cost if step.cost > 0 else ACTION_COST.get(step.action, 50.0)
                step_cost = base + 0.005 * abs(step.land_x - step.takeoff_x)
                if step.dst == goal:
                    # Include the walk from the landing x to the target x.
                    step_cost += abs(step.land_x - tx) * 0.005
                nc = cost + step_cost
                if nc < dist.get(step.dst, float("inf")):
                    dist[step.dst] = nc
                    prev[step.dst] = (cur, step)
                    if step.dst == goal:
                        heur = abs(dst_p.y - ty) * 0.001
                    else:
                        nx = min(max(tx, dst_p.x1), dst_p.x2)
                        heur = math.hypot(nx - tx, dst_p.y - ty) * 0.01
                    heapq.heappush(heap, (nc + heur, nc, step.dst))
        return []

    def snapshot(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "platforms": len(self.platforms),
            "floors": len(self.platforms),
            "ropes": len(self.ropes),
            "edges": sum(len(v) for v in self.edges.values()),
        }

    # -- physics simulation (GhostCore SimulateMove / SimulateDoubleJump) --
    def _simulate(self, start_x: float, start_y: float, vx: float, vy0: float,
                  second_vy: Optional[float] = None, ignore_pid: int = -1,
                  max_time: float = MAX_SIM_TIME) -> _SimResult | None:
        w, h = self.width, self.height
        if w <= 0 or h <= 0:
            return None
        attrs = self._attrs
        heights = self._heights
        pixel_platforms = self._pixel_platforms
        vx_tick = vx * SIM_DT
        dt = SIM_DT
        two_phase = second_vy is not None
        threshold = (-vy0 / JUMP_APEX_TIME_DIV) if two_phase else 0.0
        switched = False
        x = float(start_x)
        y = float(start_y)
        vy = float(vy0)
        elapsed = 0.0
        points: list[tuple[float, float]] = [(x, y)]
        if two_phase:
            second_vy_f = float(second_vy)  # type: ignore[arg-type]
        while True:
            if two_phase and not switched and elapsed >= threshold:
                vy = second_vy_f
                switched = True
            vy += GRAVITY_PER_TICK
            dx = vx_tick
            dy = vy * dt
            steps = int(math.ceil(math.hypot(dx, dy) * SUBSTEP_UNIT))
            if steps < 1:
                steps = 1
            tick_x0 = x
            tick_y0 = y
            landed: tuple[int, float, float, float, float] | None = None
            inv_steps = 1.0 / steps
            for i in range(1, steps + 1):
                frac = i * inv_steps
                nx = tick_x0 + dx * frac
                ny = tick_y0 + dy * frac
                col = int(nx * INV_CELL)
                row = int(ny * INV_CELL)
                if col < 0 or col >= w or row < 0 or row >= h:
                    return None
                idx = col * h + row
                attr = attrs[idx]
                if 4 <= attr <= 6:
                    return None
                if attr == 2 and vy < 0.0:
                    return None
                if vy > 0.0:
                    off = int(nx - col * CELL_SIZE)
                    if off < 0:
                        off = 0
                    elif off > 31:
                        off = 31
                    hh = heights[idx * PROFILE_LEN + off]
                    if hh != 255:
                        sy = row * CELL_SIZE + float(hh)
                        pid = -1
                        pix = col * 32 + off
                        if 0 <= pix < len(pixel_platforms):
                            for py, ppid in pixel_platforms[pix]:
                                if abs(py - sy) < 0.01:
                                    if ppid != ignore_pid:
                                        pid = ppid
                                    break
                        if pid >= 0:
                            prev_y = tick_y0 + dy * ((i - 1) * inv_steps)
                            if not (sy < prev_y) and ny >= sy:
                                landed = (pid, nx, sy, col, row)
                                break
            if landed is not None:
                pid, lx, ly, _col, _row = landed
                points.append((lx, ly))
                gap = float(start_y - ly)
                return _SimResult(platform=pid, x=lx, y=ly,
                                  takeoff_x=start_x, gap=gap, points=points)
            x += dx
            y += dy
            points.append((x, y))
            if y > h * CELL_SIZE:
                return None
            elapsed += dt
            if elapsed >= max_time:
                return None

    # -- graph construction ------------------------------------------------
    def _add_edge(self, src: int, dst: int, action: str, takeoff_x: float,
                  land_x: float, gap: float = 0.0, rope_x: float = 0.0,
                  cost: float = 0.0, land_y: float = 0.0,
                  waypoints: Optional[list[tuple[float, float]]] = None) -> None:
        if src == dst:
            return
        edges = self.edges.setdefault(src, [])
        for e in edges:
            if e.dst == dst and e.action == action and abs(e.takeoff_x - takeoff_x) < 2.0:
                return
        edges.append(NavStep(src=src, dst=dst, action=action,
                             takeoff_x=round(float(takeoff_x), 2),
                             land_x=round(float(land_x), 2),
                             gap=round(float(gap), 2),
                             rope_x=round(float(rope_x), 2),
                             cost=round(float(cost), 3),
                             land_y=round(float(land_y), 2),
                             waypoints=list(waypoints or [])))

    def _platform_samples(self, p: NavPlatform) -> list[tuple[float, float]]:
        """Return [(world_x, surface_y)] sample points along platform *p*."""
        if not p.surface_ys:
            return []
        c1 = max(0, int(math.floor(p.x1 * INV_CELL)))
        c2 = min(self.width, int(math.ceil(p.x2 * INV_CELL)))
        out: list[tuple[float, float]] = []
        for col in range(c1, c2):
            cx = col * CELL_SIZE + 16.0
            if cx < p.x1 or cx > p.x2:
                continue
            sy = self._surface_y(p, cx)
            if sy is not None:
                out.append((cx, float(sy)))
        if not out:
            x = p.x1 + 8.0
            while x < p.x2:
                sy = self._surface_y(p, x)
                if sy is not None:
                    out.append((x, float(sy)))
                x += 16.0
        return out

    def _build_edges(self) -> None:
        self._build_rope_edges()
        for p in self.platforms:
            samples = self._platform_samples(p)
            if not samples:
                continue
            # --- fall / walk off edge ------------------------------------
            best_fall: dict[tuple[int, str], tuple[float, _SimResult, float]] = {}
            for side_samples, direction, action in (
                (samples[:1], -1, "fall_left"),
                (samples[-1:], 1, "fall_right"),
            ):
                sx, surf_y = side_samples[0]
                sy = surf_y - 1.0
                for speed, base_cost in ((FALL_SPEED, 0.3), (WALK_SPEED, 0.1)):
                    res = self._simulate(sx, sy, direction * speed, 0.0,
                                         ignore_pid=p.id, max_time=MAX_SIM_TIME)
                    if res is None or res.platform == p.id:
                        continue
                    key = (res.platform, action)
                    old = best_fall.get(key)
                    if old is None or base_cost < old[0]:
                        best_fall[key] = (base_cost, res, surf_y)
            for (dst, action), (cost, res, src_surface) in best_fall.items():
                self._add_edge(p.id, dst, action, res.takeoff_x, res.x,
                               gap=max(0.0, res.y - src_surface), cost=cost,
                               land_y=res.y, waypoints=res.points)

            # --- jump up (normal / double / high) -------------------------
            best_jump: dict[tuple[int, str], tuple[float, _SimResult, float]] = {}
            if len(samples) > 48:
                step_samples = samples[:2] + samples[2:-2:2] + samples[-2:]
            else:
                step_samples = samples
            for sx, surf_y in step_samples:
                # Original simulator starts jumps one tile above the surface.
                sy = surf_y - CELL_SIZE - 1.0
                src_surface = surf_y
                variants: list[tuple[str, float, float, Optional[float], float]] = []
                for direction in (-1.0, 1.0):
                    variants.append(("jump", direction * WALK_SPEED,
                                     NORMAL_JUMP_VY, None, 0.7))
                    variants.append(("double_jump", direction * WALK_SPEED,
                                     NORMAL_JUMP_VY, NORMAL_JUMP_VY, 1.95))
                    variants.append(("high_jump", direction * WALK_SPEED,
                                     HIGH_JUMP_VY, None, 1.6))
                variants.append(("jump", 0.0, NORMAL_JUMP_VY, None, 0.8))
                variants.append(("double_jump", 0.0, NORMAL_JUMP_VY,
                                 NORMAL_JUMP_VY, 2.0))
                variants.append(("high_jump", 0.0, HIGH_JUMP_VY, None, 2.5))
                for action, vx, vy0, second_vy, base_cost in variants:
                    res = self._simulate(
                        sx, sy, vx, vy0, second_vy=second_vy, ignore_pid=-1,
                        max_time=MAX_DOUBLE_TIME if second_vy is not None else MAX_SIM_TIME)
                    if res is None or res.platform == p.id:
                        continue
                    climb = max(0.0, src_surface - res.y) / CELL_SIZE
                    cost = base_cost + climb * 0.3
                    key = (res.platform, action)
                    old = best_jump.get(key)
                    if old is None or cost < old[0]:
                        best_jump[key] = (cost, res, src_surface)
            for (dst, action), (cost, res, src_surface) in best_jump.items():
                self._add_edge(p.id, dst, action, res.takeoff_x, res.x,
                               gap=max(0.0, src_surface - res.y), cost=cost,
                               land_y=res.y, waypoints=res.points)

            # --- drop down through platform (Ctrl+Down) -------------------
            best_drop: dict[int, tuple[float, _SimResult, float]] = {}
            for sx, surf_y in step_samples:
                sy = surf_y + 2.0
                res = self._simulate(sx, sy, 0.0, 0.0, ignore_pid=p.id,
                                     max_time=MAX_SIM_TIME)
                if res is None or res.platform == p.id:
                    continue
                if res.y <= surf_y + 1.0:
                    continue
                drop = abs(res.y - surf_y)
                cost = 0.1 + drop * 0.001
                old = best_drop.get(res.platform)
                if old is None or cost < old[0]:
                    best_drop[res.platform] = (cost, res, surf_y)
            for dst, (cost, res, src_surface) in best_drop.items():
                self._add_edge(p.id, dst, "drop_down", res.takeoff_x, res.x,
                               gap=max(0.0, res.y - src_surface), cost=cost,
                               land_y=res.y, waypoints=res.points)

    # -- ropes -------------------------------------------------------------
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

    def _build_rope_edges(self) -> None:
        plats = self.platforms
        for rope in self.ropes:
            tops: list[NavPlatform] = []
            bottoms: list[NavPlatform] = []
            for p in plats:
                if not p.contains_x(rope.x, ROPE_X_TOL):
                    continue
                sy = self._surface_y(p, min(max(rope.x, p.x1), p.x2))
                if sy is None:
                    sy = p.y
                if abs(sy - rope.y_top) <= ROPE_Y_TOL:
                    tops.append(p)
                if abs(sy - rope.y_bottom) <= ROPE_Y_TOL:
                    bottoms.append(p)
            for top in tops:
                for bot in bottoms:
                    if top.id == bot.id or top.y >= bot.y:
                        continue
                    gap = bot.y - top.y
                    up_takeoff = min(max(rope.x, bot.x1 + 6.0), bot.x2 - 6.0)
                    up_land = min(max(rope.x, top.x1 + 10.0), top.x2 - 10.0)
                    self._add_edge(bot.id, top.id, "rope_up",
                                   takeoff_x=up_takeoff, land_x=up_land,
                                   gap=gap, rope_x=rope.x,
                                   cost=ACTION_COST["rope_up"])
                    dn_takeoff = min(max(rope.x, top.x1 + 6.0), top.x2 - 6.0)
                    dn_land = min(max(rope.x, bot.x1 + 10.0), bot.x2 - 10.0)
                    self._add_edge(top.id, bot.id, "rope_down",
                                   takeoff_x=dn_takeoff, land_x=dn_land,
                                   gap=gap, rope_x=rope.x,
                                   cost=ACTION_COST["rope_down"])
