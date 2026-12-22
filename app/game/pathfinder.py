"""Platform / tile pathfinding (port of GhostCore::PathFinder).

The real map data (platforms, path edges, segments) is delivered by the server
in the original client.  This module accepts that data as dataclasses / dicts:

* ``MapData.platforms``: platform nodes (x, y range)
* ``MapData.edges``: explicit directed edges (action: walk / jump / double_jump /
  jump_down / fall)
* ``MapData.grid``: optional walkable tile grid for tile-based A* (used when
  ``enable_tile_pathfinding`` is on)

When no edges are supplied the graph builder connects platforms that are
reachable by walking / jumping based on the configured jump ranges.
"""
from __future__ import annotations

import heapq
import math
import time
from dataclasses import dataclass, field
from typing import Any, Optional

TILE_EMPTY = 0
TILE_WALKABLE = 1


@dataclass
class PlatformNode:
    id: int
    x1: float
    x2: float
    y: float
    attrs: int = 0

    @property
    def center_x(self) -> float:
        return (self.x1 + self.x2) / 2.0

    def contains(self, x: float) -> bool:
        return self.x1 <= x <= self.x2


@dataclass
class PlatformEdge:
    src: int
    dst: int
    action: str = "walk"  # walk, jump, double_jump, jump_down, fall
    x: float = 0.0
    y: float = 0.0

    def cost(self) -> float:
        return {"walk": 1.0, "jump": 1.6, "double_jump": 2.2, "jump_down": 1.3, "fall": 1.1}.get(self.action, 1.0)


@dataclass
class MapData:
    key: str = ""
    width: int = 0
    height: int = 0
    platforms: list[PlatformNode] = field(default_factory=list)
    edges: list[PlatformEdge] = field(default_factory=list)
    grid: Optional[list[list[int]]] = None
    tile_size: int = 32
    warp_gate_areas: list[dict] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "MapData":
        md = cls(key=str(data.get("key", "")))
        md.width = int(data.get("width", 0))
        md.height = int(data.get("height", 0))
        md.tile_size = int(data.get("tile_size", 32))
        for p in data.get("platforms", []):
            if isinstance(p, PlatformNode):
                md.platforms.append(p)
            elif isinstance(p, dict):
                md.platforms.append(PlatformNode(
                    id=int(p.get("id", 0)), x1=float(p.get("x1", 0)), x2=float(p.get("x2", 0)),
                    y=float(p.get("y", 0)), attrs=int(p.get("attrs", 0))))
        for e in data.get("edges", []):
            if isinstance(e, PlatformEdge):
                md.edges.append(e)
            elif isinstance(e, dict):
                md.edges.append(PlatformEdge(
                    src=int(e.get("src", 0)), dst=int(e.get("dst", 0)),
                    action=str(e.get("action", "walk")), x=float(e.get("x", 0)), y=float(e.get("y", 0))))
        md.grid = data.get("grid")
        md.warp_gate_areas = list(data.get("warp_gate_areas", []))
        return md


@dataclass
class SimResult:
    success: bool
    x: float
    y: float
    platform_id: int = -1
    duration: float = 0.0


@dataclass
class PathStep:
    action: str
    x: float
    y: float
    platform_id: int = -1


class PathFinder:
    MAX_JUMP_RANGE = 160.0
    MAX_JUMP_HEIGHT = 90.0
    MAX_DOUBLE_JUMP_RANGE = 260.0
    MAX_FALL = 400.0

    def __init__(self, logger=None) -> None:
        self.log = logger
        self.map_data: Optional[MapData] = None
        self.tile_mode = False
        self.graph: dict[int, list[PlatformEdge]] = {}
        self._platforms: dict[int, PlatformNode] = {}
        self._last_path: list[PlatformEdge] = []

    # -- setup ------------------------------------------------------------
    def init(self, map_data: Optional[MapData | dict], tile_mode: bool = False) -> None:
        self.tile_mode = bool(tile_mode)
        if isinstance(map_data, dict):
            map_data = MapData.from_dict(map_data)
        self.map_data = map_data
        self.graph = {}
        self._platforms = {}
        if map_data is not None:
            self._platforms = {p.id: p for p in map_data.platforms}
            self.build_platform_graph()

    def build_platform_graph(self) -> None:
        if self.map_data is None:
            self.graph = {}
            return
        graph: dict[int, list[PlatformEdge]] = {p.id: [] for p in self.map_data.platforms}
        if self.map_data.edges:
            for e in self.map_data.edges:
                if e.src in graph and e.dst in graph:
                    graph[e.src].append(e)
        else:
            # auto-connect platforms by plausible jump distances
            plats = self.map_data.platforms
            for a in plats:
                for b in plats:
                    if a.id == b.id:
                        continue
                    dx = 0.0
                    if b.x2 < a.x1:
                        dx = a.x1 - b.x2
                    elif b.x1 > a.x2:
                        dx = b.x1 - a.x2
                    dy = b.y - a.y
                    action = None
                    if dy > 0:
                        if dy <= self.MAX_FALL and dx <= self.MAX_JUMP_RANGE:
                            action = "fall"
                    elif -dy <= self.MAX_JUMP_HEIGHT:
                        if dx <= self.MAX_JUMP_RANGE:
                            action = "walk" if (dy == 0 and dx == 0) else "jump"
                        elif dx <= self.MAX_DOUBLE_JUMP_RANGE:
                            action = "double_jump"
                    if action:
                        tx = min(max(a.center_x, b.x1), b.x2)
                        graph[a.id].append(PlatformEdge(a.id, b.id, action, tx, b.y))
        self.graph = graph

    # -- helpers ----------------------------------------------------------
    def get_all_paths(self) -> list[tuple[float, list[PlatformEdge]]]:
        out: list[tuple[float, list[PlatformEdge]]] = []
        for src, edges in self.graph.items():
            for e in edges[:50]:
                out.append((e.cost(), [e]))
        return out

    def get_platform_at(self, x: float, y: float, tolerance: float = 40.0) -> int:
        best, best_d = -1, float("inf")
        for p in self._platforms.values():
            if p.x1 - 8 <= x <= p.x2 + 8:
                d = abs(p.y - y)
                if d <= tolerance and d < best_d:
                    best, best_d = p.id, d
        return best

    def find_closest_platform(self, x: float, y: float) -> int:
        best, best_d = -1, float("inf")
        for p in self._platforms.values():
            dx = 0.0
            if x < p.x1:
                dx = p.x1 - x
            elif x > p.x2:
                dx = x - p.x2
            d = math.hypot(dx, p.y - y)
            if d < best_d:
                best, best_d = p.id, d
        return best

    def get_platform_y(self, platform_id: int) -> float:
        p = self._platforms.get(platform_id)
        return p.y if p else 0.0

    def get_height_at(self, x: float, y: float) -> int:
        pid = self.get_platform_at(x, y)
        return 0 if pid < 0 else int(self.get_platform_y(pid))

    def get_raw_attr(self, x: int, y: int) -> int:
        if self.map_data is None or not self.map_data.grid:
            return 0
        if 0 <= y < len(self.map_data.grid) and 0 <= x < len(self.map_data.grid[y]):
            return int(self.map_data.grid[y][x])
        return 0

    def get_walk_cost(self, x: int, y: int, nx: int, ny: int) -> float:
        return 1.0 + (0.5 if self.get_raw_attr(nx, ny) != TILE_WALKABLE else 0.0)

    @staticmethod
    def heuristic(ax: float, ay: float, bx: float, by: float) -> float:
        return math.hypot(bx - ax, by - ay)

    # -- platform graph A* ------------------------------------------------
    def find_path(self, sx: float, sy: float, tx: float, ty: float) -> list[PlatformEdge]:
        if not self._platforms:
            return []
        start = self.get_platform_at(sx, sy)
        if start < 0:
            start = self.find_closest_platform(sx, sy)
        goal = self.get_platform_at(tx, ty)
        if goal < 0:
            goal = self.find_closest_platform(tx, ty)
        if start < 0 or goal < 0:
            return []
        if start == goal:
            return []
        open_heap: list[tuple[float, int]] = [(self.heuristic(sx, sy, tx, ty), start)]
        came_from: dict[int, tuple[int, PlatformEdge]] = {}
        g_score: dict[int, float] = {start: 0.0}
        closed: set[int] = set()
        while open_heap:
            _, cur = heapq.heappop(open_heap)
            if cur in closed:
                continue
            closed.add(cur)
            if cur == goal:
                path: list[PlatformEdge] = []
                node = goal
                while node in came_from:
                    prev, edge = came_from[node]
                    path.append(edge)
                    node = prev
                path.reverse()
                self._last_path = path
                return path
            for edge in self.graph.get(cur, []):
                if edge.dst in closed:
                    continue
                nxt = self._platforms.get(edge.dst)
                if nxt is None:
                    continue
                step_cost = edge.cost() * (1.0 + math.hypot(nxt.center_x - self._platforms[cur].center_x,
                                                             nxt.y - self._platforms[cur].y) / 300.0)
                tentative = g_score.get(cur, float("inf")) + step_cost
                if tentative < g_score.get(edge.dst, float("inf")):
                    g_score[edge.dst] = tentative
                    came_from[edge.dst] = (cur, edge)
                    f = tentative + self.heuristic(nxt.center_x, nxt.y, tx, ty) / 300.0
                    heapq.heappush(open_heap, (f, edge.dst))
        return []

    def find_path_tile(self, sx: int, sy: int, tx: int, ty: int) -> list[tuple[int, int]]:
        if self.map_data is None or not self.map_data.grid:
            return []
        grid = self.map_data.grid
        h = len(grid)
        w = len(grid[0]) if h else 0
        if not (0 <= sx < w and 0 <= sy < h and 0 <= tx < w and 0 <= ty < h):
            return []

        def walkable(x: int, y: int) -> bool:
            return grid[y][x] == TILE_WALKABLE

        if not walkable(tx, ty):
            # find closest walkable target tile
            best = None
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    nx, ny = tx + dx, ty + dy
                    if 0 <= nx < w and 0 <= ny < h and walkable(nx, ny):
                        d = dx * dx + dy * dy
                        if best is None or d < best[0]:
                            best = (d, nx, ny)
            if best is None:
                return []
            tx, ty = best[1], best[2]
        if not walkable(sx, sy):
            return []
        open_heap = [(0.0, 0, sx, sy)]
        came: dict[tuple[int, int], tuple[int, int]] = {}
        g = {(sx, sy): 0.0}
        closed = set()
        while open_heap:
            _, c, x, y = heapq.heappop(open_heap)
            if (x, y) in closed:
                continue
            closed.add((x, y))
            if (x, y) == (tx, ty):
                path = [(x, y)]
                while (x, y) in came:
                    x, y = came[(x, y)]
                    path.append((x, y))
                path.reverse()
                return path
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nx, ny = x + dx, y + dy
                if not (0 <= nx < w and 0 <= ny < h) or not walkable(nx, ny):
                    continue
                nc = c + (1.0 if dy == 0 else 1.5)
                if nc < g.get((nx, ny), float("inf")):
                    g[(nx, ny)] = nc
                    came[(nx, ny)] = (x, y)
                    hcost = abs(tx - nx) + abs(ty - ny)
                    heapq.heappush(open_heap, (nc + hcost, nc, nx, ny))
        return []

    # -- movement simulation ---------------------------------------------
    def simulate_move(self, from_platform: int, x: float, dx: float,
                      double_jump: bool = False) -> SimResult:
        p = self._platforms.get(from_platform)
        if p is None:
            return SimResult(False, x, 0.0)
        limit = self.MAX_DOUBLE_JUMP_RANGE if double_jump else self.MAX_JUMP_RANGE
        nx = x + max(-limit, min(limit, dx))
        dest = self.get_platform_at(nx, p.y, tolerance=self.MAX_JUMP_HEIGHT if not double_jump else self.MAX_JUMP_HEIGHT * 2)
        if dest >= 0:
            dp = self._platforms[dest]
            return SimResult(True, nx, dp.y, dest, abs(dx) / 240.0 + 0.1)
        return SimResult(False, x, p.y, from_platform)

    def simulate_double_jump(self, from_platform: int, x: float, dx: float) -> SimResult:
        return self.simulate_move(from_platform, x, dx, double_jump=True)

    def is_stuck(self, history: list[tuple[float, float, float]], threshold_ms: int = 1500,
                 distance_threshold: float = 12.0) -> bool:
        """``history`` = [(t_monotonic, x, y)]; True if moved less than
        ``distance_threshold`` over ``threshold_ms``."""
        if len(history) < 2:
            return False
        now = history[-1]
        for t, x, y in history:
            if (now[0] - t) * 1000.0 >= threshold_ms:
                return math.hypot(now[1] - x, now[2] - y) < distance_threshold
        return False
